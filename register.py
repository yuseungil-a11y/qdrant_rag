r"""
로컬에서 실행하는 문서 등록 프로그램 (이미지 추출 + OCR 지원). Windows/macOS/Linux 공용 코드.
- 인자 없이 실행 -> 이 스크립트가 있는 폴더의 "incoming" 하위 폴더를 통째로 등록
- 특정 파일/폴더를 지정하면 그것만 등록
- PDF 안의 이미지는 별도 파일로 추출 저장 + OCR 텍스트를 함께 Qdrant에 등록

지원 파일 형식:
    PDF(.pdf), Word(.docx/.doc), 한글(.hwp/.hwpx), 엑셀(.xlsx),
    파워포인트(.pptx/.ppt), 텍스트(.txt/.md), HTML(.html/.htm), 이미지(.jpg/.jpeg/.png)

사용법:
    python register.py
    python register.py "문서.pdf"
    python register.py "C:\Docs\등록할문서들"      (Windows)
    python register.py "/Users/me/Docs/등록할문서들"  (macOS/Linux)

설정:
    이 스크립트와 같은 폴더의 config.json 에서 mcp_url 등을 읽어옵니다.
    파일이 없으면 최초 실행 시 기본값으로 자동 생성됩니다.

사전 설치:
    pip install pymupdf python-docx pyhwp mcp pytesseract pillow requests openpyxl python-pptx

OCR을 쓰려면 Tesseract 엔진 자체도 설치해야 합니다(파이썬 패키지와는 별도).
PATH에 있으면 자동으로 찾고, 없으면 config.json의 tesseract_cmd에 직접 경로를 지정하세요:
    - Windows: https://github.com/UB-Mannheim/tesseract/wiki 에서 설치파일 다운로드
      (설치 중 "Additional language data"에서 Korean 체크, 보통
      C:\Program Files\Tesseract-OCR\tesseract.exe 에 설치됨)
    - macOS: brew install tesseract tesseract-lang
    - Linux(Debian/Ubuntu 계열): sudo apt install tesseract-ocr tesseract-ocr-kor
    Tesseract가 없어도 스크립트는 동작합니다 - 이 경우 이미지는 저장되지만
    OCR 텍스트 없이 "페이지/파일명"만으로 등록됩니다.

이미지 "의미" 캡션(비전 모델)을 쓰려면:
    1) Ollama 설치: https://ollama.com/download
       (Windows: winget install Ollama.Ollama / macOS: brew install ollama)
    2) 모델 다운로드: ollama pull moondream
       (CPU 전용 PC 기준 가벼운 모델. GPU 있으면 llava, qwen2.5vl 등으로 교체 가능)
    Ollama가 꺼져 있거나 모델이 없어도 스크립트는 동작합니다 - 이 경우 캡션 없이
    OCR 텍스트(있으면)만으로 등록됩니다.
    4.3.0부터 그림 설명·글자 읽기 각각 Ollama / LM Studio / Jan / llama.cpp(llama-server)를 고를 수 있습니다
    (글자 읽기는 Tesseract 기본). 설정 > "이미지 처리 모델" 또는 config.json의 caption_provider/ocr_provider -
    vision_models.py 참고. 이 PC가 아닌 서버 주소는 로그에 "(외부 전송)"으로 표시합니다.

구버전 .doc/.ppt 지원(선택):
    antiword(.doc) 또는 LibreOffice(둘 다 변환용)가 설치되어 있으면 자동 사용됩니다.
    - macOS: brew install --cask libreoffice
    - Linux: sudo apt install libreoffice
    없으면 해당 파일은 건너뛰고 안내 메시지를 출력합니다.
"""
import asyncio
import base64
import contextvars
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from pathlib import Path

import certifi

# mcp(httpx2)가 기본으로 쓰는 truststore가 Python 3.14 + Windows 조합에서
# SSLContext.verify_mode 설정 시 무한 재귀에 빠지는 버그가 있음. SSL_CERT_FILE을
# 지정해 truststore 대신 certifi 인증서로 검증하도록 우회. (mcp import 전에 설정해야 함)
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

import docx
import fitz  # PyMuPDF
import openpyxl
import requests
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client as streamablehttp_client
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

import image_clean
import vision_models


class _SuppressSSETeardownNoise(logging.Filter):
    """mcp 라이브러리 자체 주석에 명시된 알려진 동작: 등록이 끝나고 연결을
    정리(취소)하는 순간 SSE 스트림에 마지막 이벤트가 도착하면 ClosedResourceError가
    나면서 'Error parsing SSE message'로 로그된다. 실제 데이터 등록에는 영향 없는
    타이밍성 노이즈라 이 메시지만 걸러낸다."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.getMessage() != "Error parsing SSE message"


logging.getLogger("mcp.client.streamable_http").addFilter(_SuppressSSETeardownNoise())

# hwp5(pyhwp)는 내부 파싱 진행 상황(타입 컴파일 등)을 INFO로, 문서에 알려지지 않은
# 서식 코드를 만나면 WARNING으로 아주 수다스럽게 찍는다 - 실사용 로그 확인 결과 hwp
# 파일 하나(밑줄 서식이 많은 문서)에서만 "undefined UnderlineStyle" 경고가 수백 줄
# 나왔다(2026-09-19). 전부 실제 등록 결과에는 영향 없는 무해한 내부 로그라, app.log의
# 2MB 용량 상한을 이 노이즈가 금방 채워서 정작 중요한 오류 traceback이 일찍 회전돼
# 사라지는 걸 막기 위해 hwp5 쪽은 ERROR 이상만 남기도록 낮춘다.
logging.getLogger("hwp5").setLevel(logging.ERROR)

# gui.py가 루트 로거에 파일 핸들러(설치 폴더의 app.log)를 달아두므로, 여기서 로그를
# 남기면 자동으로 같은 파일에 쌓인다. print()는 GUI 로그창(진행 상태/오류 리스트박스)
# 용이라 요약 문자열만 담지만, app.log에는 전체 traceback까지 남겨서 다음에 비슷한
# 실패가 나면 정확한 원인을 바로 찾을 수 있게 한다(2026-09-19 실사용 보고 - TaskGroup
# 예외가 나도 실제 traceback을 어디서도 찾을 수 없어 원인 특정이 어려웠음).
_log = logging.getLogger(__name__)

try:
    import pytesseract
    OCR_LIB_AVAILABLE = True
except ImportError:
    OCR_LIB_AVAILABLE = False

# ---------------------------------------------------------------
# 환경설정 (config.json에서 로드, 없으면 기본값으로 자동 생성)
# ---------------------------------------------------------------
if getattr(sys, "frozen", False):
    # PyInstaller onefile로 실행 중이면 __file__은 임시 압축 해제 폴더를 가리키므로,
    # config.json/incoming/extracted_images는 실제 exe가 있는 폴더 기준으로 잡는다.
    _exe_path = Path(sys.executable).resolve()
    if _exe_path.parent.name == "MacOS" and _exe_path.parent.parent.name == "Contents":
        # macOS .app 번들 안에서는 exe가 Contents/MacOS 깊숙이 있으므로,
        # 번들 내부가 아니라 .app이 놓인(사용자 눈에 보이는) 폴더를 기준으로 잡는다.
        # Windows exe와 동일하게 "실행 파일과 같은 경로"로 보이게 하기 위함.
        SCRIPT_DIR = _exe_path.parents[3]
    else:
        SCRIPT_DIR = _exe_path.parent
else:
    SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "config.json"

# 설정 화면 입력칸에 회색 예시로만 보여주는 샘플 URL(실제 값으로 저장되지 않음) - gui.py의
# Qdrant 저장소 탭에서 쓴다. 도메인은 사내 실제 도메인(pms.utinfo.co.kr)을 써서 형식이 더
# 와닿게 하고(2026-09-06 사용자 요청), key= 뒤는 "발급키 입력"이라는 한글 문구로 "여기를
# 실제 키로 통째로 바꿔야 한다"는 게 명확히 보이게 함. 이전엔 이 예시 URL 자체를
# DEFAULT_CONFIG 기본값으로 넣어뒀었는데, 그러면 사용자가 아무것도 안 바꾸고 저장해도
# "값이 있다"고 통과돼버려(빈 값 검사만으로는 못 잡음) - example.com처럼 실제 존재하는
# 도메인을 예시로 쓰면 심지어 "키 인증 정상"으로까지 오판되는 사고로 이어졌다(실사용 보고).
# 화면에는 플레이스홀더로만 보여주고 config.json의 실제 기본값은 빈 문자열로 둬서, 미설정
# 상태를 빈 값 검사 하나로 확실하게 판정할 수 있게 함.
SAMPLE_MCP_URL = "https://pms.utinfo.co.kr/mcp?key=발급키 입력"

# GUI "메타정보" 콤보박스의 기본 목록 - config.json의 doc_type_options/biz_type_options로 바꿀 수 있다.
DEFAULT_DOC_TYPE_OPTIONS = [
    "제안서", "제안요청서", "과업지시서", "요구사항", "설계서", "시험", "매뉴얼", "회의록", "보고서", "기타",
]
DEFAULT_BIZ_TYPE_OPTIONS = ["SI 구축", "유지보수(운영)", "컨설팅", "연구개발(R&D)", "사내업무", "기타"]

DEFAULT_CONFIG = {
    # 실제 서버 주소/키는 이 소스에 넣지 말고 config.json에서만 관리 (config.json은 git 추적 제외)
    "mcp_url": "",  # 개인 저장소 - 설정 화면에는 SAMPLE_MCP_URL이 예시로만 보임
    "mcp_url_shared": "",  # 공용(팀 공유) 저장소 - 개인과 별도 서버/키, 비워두면 등록 시 건너뜀
    "mcp_url_proposal": "",  # 제안서 자료 공용 저장소(proposal_data) - 비워두면 등록 시 건너뜀
    "ollama_url": "http://localhost:11434/api/generate",
    "vision_model": "moondream",  # GPU 있으면 llava, qwen2.5vl 등으로 교체 가능
    "translate_model": "gemma3:4b",  # 캡션(영어)을 한글로 번역할 때 쓰는 일반 텍스트 LLM
    "tesseract_cmd": r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    "process_images": "y",  # y: 이미지 추출/OCR/캡션 처리, n: 이미지는 건너뛰고 텍스트만 등록
    # 4.4.0: 문서에 배치된(화면에 보이는) 넓이가 페이지(A4) 넓이의 이 비율(%) 이상인 이미지만 처리.
    # 기본값은 1/3. 0이면 크기 제한 없음(4.3.x와 동일). 0~100 밖이거나 숫자가 아니면 기본값.
    "image_min_page_percent": 100 / 3,
    "store_image_base64": "y",  # y: 이미지 파일 자체를 base64로 인코딩해 Qdrant metadata에 함께 저장
    "translate_caption": "y",  # y: 영어 캡션을 한글로도 번역해서 함께 저장, n: 영어 캡션만 저장(더 빠름)
    # 4.3.0: 이미지 처리 모델(vision_models.py). 기본값은 4.2.0과 같은 동작(그림 설명=Ollama, 글자 읽기=Tesseract).
    # 그림 설명이 Ollama면 위 ollama_url/vision_model을 그대로 쓰고, 다른 프로그램이면 caption_url(.../v1)을 쓴다.
    "caption_provider": "ollama",  # ollama / lmstudio / jan / llamacpp
    "caption_url": "",  # 비우면 프로그램별 기본 주소
    "caption_api_key": "",  # LM Studio/Jan/llama-server에 API 키를 켠 경우만
    "ocr_provider": "tesseract",  # tesseract / ollama / lmstudio / jan / llamacpp (비전 모델 실패 시 Tesseract로 대체)
    "ocr_url": "",
    "ocr_model": "",
    "ocr_api_key": "",
    "doc_type_options": DEFAULT_DOC_TYPE_OPTIONS,  # 메타정보 "문서유형" 선택 목록
    "biz_type_options": DEFAULT_BIZ_TYPE_OPTIONS,  # 메타정보 "사업유형" 선택 목록
    "last_doc_type": "",  # GUI가 마지막 선택값을 기억하는 용도
    "last_biz_type": "",
    "last_project_name": "",  # 4.1.0: 사업명/프로젝트 코드 - 같은 사업 문서를 연속 등록하는 경우가 많아 기억
    "last_project_code": "",
    "doc_type_history": [],  # 실제 등록에 쓴 값(최근순) - 드롭다운에 기본 목록 뒤로 표시
    "biz_type_history": [],
    "tags_history": [],
    "project_name_history": [],  # 4.1.0: 기본 목록 없이 이력만 드롭다운에 표시(태그와 같은 방식)
    "project_code_history": [],
}

MAX_BASE64_IMAGE_BYTES = 5 * 1024 * 1024  # 이보다 큰 이미지는 용량 문제로 base64 저장 생략


# 4.0.3(QA m2·m3): 문자열 속 키 값(`key=<값>`류)을 가리는 정규식. 4.0.2판(단순 `key=`/`key%3D`)이 놓치던
# 형태와 과잉으로 가리던 형태를 함께 보완했다.
# - 키 이름: 단독 "key"(앞 글자가 영숫자/_가 아닐 때만 - monkey=, hotkey=, sort_key=, primary_key=, turkey= 는
#   가리지 않음) 또는 명시적인 키 이름(rag_key, api_key, api-key, access_key, secret_key ...). 이름의 각 글자가
#   퍼센트 인코딩(`%6B%65%79` = key, 이중 인코딩 `%256B`)돼 있어도 잡는다. 앞에 `%3F`(?)/`%26`(&) 같은 인코딩된
#   구분자가 붙어 있어도 경계로 본다.
# - 구분자: `=`, `:`(`key:v`, `{"key": "v"}`, `{'rag_key': 'v'}`), 퍼센트 인코딩(`%3D`, 이중 `%253D`, `%3A`).
#   앞뒤 공백(`key = v`, `key= v`)과 이름 뒤 닫는 따옴표·값 앞 여는 따옴표(`key="v"`)를 허용한다.
# - 값: URL 쿼리 값에 쓰이는 문자(영숫자, `-._~+/=`, 퍼센트 인코딩 `%XX` - 단 인코딩된 &·공백·따옴표·# 는 값의
#   끝으로 본다)까지만 가린다 - 뒤따르는 `]`, `|`, `;`, `)`, `,`, 따옴표 등은 보존한다(`[key=abc]` -> `[key=***]`).
#   값 문자가 하나도 없으면(`key=`, `key= 공백`) 건드리지 않는다.
# 키 노출 방지가 우선이므로 애매한 경우(`key=value.txt`, `Primary key: id`)는 가리는 쪽을 택했다.
def _enc_char_re(ch: str) -> str:
    """키 이름 한 글자 - 그대로이거나 퍼센트 인코딩(%XX, 이중 인코딩 %25XX)된 형태."""
    return "(?:%s|%%(?:25)*%02X)" % (re.escape(ch), ord(ch))


def _enc_word_re(word: str) -> str:
    return "".join(_enc_char_re(c) for c in word)


_SECRET_KEY_PREFIXES = ("rag", "api", "access", "secret", "private", "auth", "mcp", "client", "personal",
                        "shared", "proposal", "x_api", "x-api")
_SECRET_NAME_RE = "(?:(?:%s)%s)?%s" % (
    "|".join(_enc_word_re(p) for p in _SECRET_KEY_PREFIXES),
    "(?:%s|%s)" % (_enc_char_re("_"), _enc_char_re("-")),
    _enc_word_re("key"),
)
# 이름 앞 경계: 앞 글자가 영숫자/_가 아니거나, 바로 앞이 퍼센트 인코딩된 문자(%3F, %26, 이중 %253F 등)일 때.
_SECRET_BOUNDARY_RE = r"(?:(?<=%[0-9A-Fa-f]{2})|(?<=%25[0-9A-Fa-f]{2})|(?<![A-Za-z0-9_]))"
_SECRET_QUOTE_RE = r"""(?:["']|%(?:25)*2[27])"""
_SECRET_SEP_RE = r"(?:=|:|%(?:25)*3[DA])"
_SECRET_VALUE_RE = r"(?:[A-Za-z0-9\-._~+/=]|%(?!(?:25)*(?:2[02367]|3B))[0-9A-Fa-f]{2})+"
_SECRET_QUERY_RE = re.compile(
    r"(?i)(%s%s%s?\s*%s\s*%s?)%s" % (
        _SECRET_BOUNDARY_RE, _SECRET_NAME_RE, _SECRET_QUOTE_RE, _SECRET_SEP_RE, _SECRET_QUOTE_RE, _SECRET_VALUE_RE,
    )
)


def mask_secrets(text) -> str:
    """화면/로그에 보여주기 전에 문자열 속 `key=<값>`을 `key=***`로 가린다(4.0.2, QA m2 / 4.0.3에서 패턴 보완,
    위 _SECRET_QUERY_RE 설명 참고). requests/httpx 예외 메시지·로그에는 요청 URL(`.../mcp?key=<키>`)이 그대로
    들어가므로 화면 표시·app.log 기록 직전에 이 함수를 거친다. None은 빈 문자열."""
    if text is None:
        return ""
    return _SECRET_QUERY_RE.sub(lambda m: m.group(1) + "***", str(text))


class SecretMaskingFilter(logging.Filter):
    """4.0.3(QA M1): 로그 레코드가 핸들러에서 기록되기 전에 메시지·예외 트레이스백·stack_info의 키 값을 가린다.
    레코드 자체를 고쳐 쓰므로(msg/args, exc_text, stack_info) 같은 레코드를 받는 다른 핸들러에도 가린 값이 간다.
    핸들러 단위로 단다(로거 필터는 자식 로거에서 전파된 레코드에는 적용되지 않음). 항상 True(버리지 않음)."""

    _exc_formatter = logging.Formatter()

    # 4.0.3(QA m1): 필터는 Handler.handle()에서 emit()의 try 밖에서 불리므로, 여기서 예외가 나면 logger.info() 등을
    # 부른 코드까지 전파된다. 각 단계를 감싸 절대 예외를 던지지 않고, 가릴 수 없는 값은 고정 문구로 바꾼다
    # (원본을 그대로 두면 키가 남을 수 있으므로 "가리지 못한 원문"은 기록하지 않는다).
    UNAVAILABLE_MESSAGE = "<log message unavailable>"
    UNAVAILABLE_TRACEBACK = "<traceback unavailable>"
    UNAVAILABLE_STACK = "<stack info unavailable>"

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._mask_record(record)
        except Exception:
            try:
                record.msg, record.args = self.UNAVAILABLE_MESSAGE, None
                record.exc_info, record.exc_text, record.stack_info = None, None, None
            except Exception:
                pass
        return True

    def _mask_record(self, record: logging.LogRecord) -> None:
        try:
            masked = mask_secrets(record.getMessage())
        except Exception:
            # getMessage() 실패(인자 개수 불일치, str() 실패 객체 등) - msg만이라도 가려 보고, 그것도 안 되면 고정 문구
            try:
                masked = mask_secrets(record.msg)
            except Exception:
                masked = self.UNAVAILABLE_MESSAGE
        record.msg, record.args = masked, None
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = self._exc_formatter.formatException(record.exc_info)
            except Exception:
                record.exc_text = self.UNAVAILABLE_TRACEBACK
        if record.exc_text:
            try:
                record.exc_text = mask_secrets(record.exc_text)
            except Exception:
                record.exc_text = self.UNAVAILABLE_TRACEBACK
        if record.stack_info:
            try:
                record.stack_info = mask_secrets(record.stack_info)
            except Exception:
                record.stack_info = self.UNAVAILABLE_STACK


class SecretMaskingFormatter(logging.Formatter):
    """4.0.3(QA M1): format() 결과 전체(메시지 + formatException 트레이스백 + stack_info)를 마지막에 한 번 더
    가린다 - 필터를 거치지 않은 경로(포맷 중 생성되는 문자열 등)까지 막는 최종 방어선."""

    def format(self, record: logging.LogRecord) -> str:
        return mask_secrets(super().format(record))


# URL(키 포함)을 요청마다 INFO로 남기는 HTTP 라이브러리 로거 - app.log에 남길 이유가 없어 WARNING 이상만.
_NOISY_HTTP_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2")


def install_log_secret_masking(logger: logging.Logger | None = None) -> None:
    """4.0.3(QA M1): logger(기본 루트 로거)에 붙은 모든 핸들러에 SecretMaskingFilter를 달고(이미 있으면 생략),
    HTTP 라이브러리 로거 수준을 WARNING으로 올린다. 핸들러를 추가한 뒤에 호출할 것."""
    logger = logger or logging.getLogger()
    for handler in logger.handlers:
        if not any(isinstance(f, SecretMaskingFilter) for f in handler.filters):
            handler.addFilter(SecretMaskingFilter())
    for name in _NOISY_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


APP_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def _app_log_files(log_path: Path) -> list[Path]:
    """log_path(app.log)와 회전 백업(app.log.1, app.log.2 ...) - 같은 폴더의 다른 파일(임시 파일 등)은 제외."""
    pattern = re.compile(r"^%s(?:\.\d+)?$" % re.escape(log_path.name))
    try:
        return sorted(p for p in log_path.parent.iterdir() if pattern.match(p.name) and p.is_file())
    except OSError:
        return []


def _sanitize_log_file(path: Path, cutoff: datetime | None) -> bool:
    """로그 파일 하나를 줄 단위로 읽어(큰 파일도 스트리밍) cutoff보다 오래된 블록은 버리고 남는 줄은
    mask_secrets()로 가려 같은 폴더의 임시 파일에 쓴 뒤, 내용이 바뀐 경우에만 os.replace로 원자적으로 교체한다.
    각 줄은 "YYYY-MM-DD HH:MM:SS,fff [LEVEL] ..."로 시작하며, 타임스탬프 없는 후속 줄(트레이스백 등)은 직전 줄의
    판정을 따른다. 교체했으면 True. 실패하면 예외(호출 측에서 잡음) - 임시 파일은 지운다."""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    changed = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as out, \
                open(path, "r", encoding="utf-8", errors="replace", newline="") as src:
            keep_current_block = True
            for line in src:
                if cutoff is not None:
                    try:
                        keep_current_block = datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f") >= cutoff
                    except ValueError:
                        pass  # 타임스탬프 없는 후속 줄 - 직전 판정을 그대로 이어감
                if not keep_current_block:
                    changed = True
                    continue
                masked = mask_secrets(line)
                if masked != line:
                    changed = True
                out.write(masked)
        if changed:
            os.replace(tmp, path)
        return changed
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def prepare_app_log_files(log_path: Path, max_age_days: int | None = 7) -> None:
    """앱 시작 시 1회, 로그 핸들러를 달기 전에 app.log와 회전 백업(app.log.N) 각각을 정리한다(4.0.3, QA m2):
    max_age_days(기본 1주일)보다 오래된 줄 삭제 + 남는 줄의 키 값 가림(업그레이드 전 버전이 남긴 키 포함).
    내용이 바뀐 파일만 원자적으로 교체한다. 파일별로 실패해도 넘어가며 예외를 던지지 않는다(앱 시작을 막지 않음)."""
    try:
        cutoff = None
        if max_age_days is not None:
            from datetime import timedelta
            cutoff = datetime.now() - timedelta(days=max_age_days)
        files = _app_log_files(log_path)
    except Exception:
        return
    for path in files:
        try:
            _sanitize_log_file(path, cutoff)
        except Exception:
            pass  # 잠긴 파일(다른 인스턴스) 등 - 정리 실패해도 앱 실행을 막을 이유는 아님


def configure_app_logging(log_path: Path, max_bytes: int = 2_000_000, backup_count: int = 2) -> logging.Handler:
    """gui.py가 쓰는 app.log 구성(4.0.3에서 gui.py 모듈 최상위 코드를 옮겨 옴 - 시험에서 같은 구성을 재현하려고).
    루트 로거에 회전 파일 핸들러(키 가림 Formatter)를 달고 수준을 INFO로, 모든 루트 핸들러에 키 가림 필터를 단다.
    만든 핸들러를 돌려준다(실패하면 예외 - 호출 측에서 잡음)."""
    from logging.handlers import RotatingFileHandler
    handler = RotatingFileHandler(log_path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    handler.setFormatter(SecretMaskingFormatter(APP_LOG_FORMAT))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    install_log_secret_masking(root)
    return handler


def describe_exception(exc: BaseException) -> str:
    """mcp 클라이언트(anyio/asyncio TaskGroup 기반)가 내부에서 실패하면 진짜 원인이
    ExceptionGroup에 감싸인 채로 올라오는데, str()을 그대로 찍으면 "unhandled errors
    in a TaskGroup (1 sub-exception)"처럼 실제 원인이 안 보이는 메시지만 나온다
    (2026-09-06 실사용 보고 - 엑셀 업로드 중 오류 메시지가 이 형태로만 남아 원인 파악이
    안 됐음). ExceptionGroup을 재귀적으로 풀어서 실제 하위 예외 메시지까지 이어붙인다.
    4.0.2: 예외 메시지 속 key= 값은 mask_secrets()로 가려서 돌려준다."""
    if isinstance(exc, BaseExceptionGroup):
        inner = " | ".join(describe_exception(e) for e in exc.exceptions)
        return mask_secrets(f"{exc} -> {inner}")
    return mask_secrets(f"{type(exc).__name__}: {exc}")


def _is_tool_error(result) -> bool:
    """MCP 툴 호출 결과가 오류인지 판정한다. mcp 1.x는 isError, 2.x는 is_error라서 한쪽
    이름만 보면 다른 버전에서 서버 오류가 성공으로 처리된다."""
    return bool(getattr(result, "isError", False) or getattr(result, "is_error", False))


def _structured_content(result):
    """툴 결과의 구조화 응답 - mcp 1.x는 structuredContent, 2.x는 structured_content."""
    value = getattr(result, "structuredContent", None)
    return value if value is not None else getattr(result, "structured_content", None)


def parse_yn(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("y", "yes", "true", "1")


# config.json을 읽지 못한 채(BOM/문법 오류/잠김 등) 기본값으로 실행 중이면 True. 이 상태에서
# 기본값을 파일에 쓰면 사용자의 원본(서버 URL/키 등)이 사라지므로 write_config_file()이
# 쓰기를 거부한다(3.4.2 - BOM이 붙은 config.json이 wiki_upload.get_wiki_config()의 저장으로
# 통째로 기본값에 덮어써진 사고의 재발 방지).
CONFIG_READ_FAILED = False
CONFIG_LAST_WRITE_ERROR = ""  # 마지막 write_config_file 실패 사유(성공이면 빈 문자열)


DEFAULT_IMAGE_MIN_PAGE_PERCENT = DEFAULT_CONFIG["image_min_page_percent"]
# 정확히 1/3인 이미지가 부동소수점·단위(EMU/HWPUNIT) 반올림 때문에 빠지지 않게 하는 여유(%포인트).
# config에 33.33으로 적어도 정확히 1/3인 이미지는 포함된다.
IMAGE_PERCENT_TOLERANCE = 0.01


def parse_min_page_percent(value) -> float:
    """config.json의 image_min_page_percent. 0~100의 숫자(문자열 숫자 허용)가 아니면 기본값(1/3)."""
    if isinstance(value, bool) or value is None:
        return DEFAULT_IMAGE_MIN_PAGE_PERCENT
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_IMAGE_MIN_PAGE_PERCENT
    if not 0 <= number <= 100:  # nan/inf도 여기서 걸러짐
        return DEFAULT_IMAGE_MIN_PAGE_PERCENT
    return number


def check_min_page_percent_input(text) -> float | None:
    """설정 화면에 직접 입력한 값. 0~100의 숫자(끝의 % 허용)가 아니면 None(저장하지 않음)."""
    try:
        number = float(str(text).strip().removesuffix("%").strip())
    except ValueError:
        return None
    return number if 0 <= number <= 100 else None


def save_image_min_percent(percent: float) -> bool:
    """설정 화면 "추출할 이미지 크기" 저장. 다음 업로드부터 적용(진행 중인 업로드는 시작할 때 값 유지).
    False면 파일 저장은 안 됐지만 이번 실행에는 적용됨."""
    global IMAGE_MIN_PAGE_PERCENT
    percent = parse_min_page_percent(percent)
    CONFIG["image_min_page_percent"] = percent
    ok = write_config_file(CONFIG)
    IMAGE_MIN_PAGE_PERCENT = percent
    return ok


def read_config_file() -> dict:
    """config.json을 읽어 dict로 돌려준다. 메모장 등이 붙이는 UTF-8 BOM을 허용하고, 빈
    파일은 빈 설정으로 본다. 읽기/파싱 실패나 최상위가 객체가 아니면 예외를 던진다."""
    text = CONFIG_PATH.read_text(encoding="utf-8-sig")
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("최상위 값이 JSON 객체({...})가 아닙니다")
    return data


def _backup_unreadable_config() -> Path | None:
    """읽지 못한 config.json 원본을 config.json.bak-<시각>으로 복사해 둔다(같은 내용의 백업이
    이미 있으면 새로 만들지 않음). 실패해도 무시."""
    try:
        raw = CONFIG_PATH.read_bytes()
        for old in CONFIG_PATH.parent.glob(CONFIG_PATH.name + ".bak-*"):
            if old.read_bytes() == raw:
                return old
        backup = CONFIG_PATH.with_name(CONFIG_PATH.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        backup.write_bytes(raw)
        return backup
    except Exception as e:
        _log.warning("config.json 백업 실패: %s", e)
        return None


def write_config_file(data: dict) -> bool:
    """config.json 저장의 유일한 통로(BOM 없는 UTF-8, 임시 파일에 쓴 뒤 교체). 시작할 때
    config.json을 읽지 못했다면 원본 보호를 위해 쓰지 않고 False를 돌려준다."""
    if CONFIG_READ_FAILED:
        print("[경고] config.json을 읽지 못한 상태라 원본 보호를 위해 설정을 파일에 저장하지 않았습니다 "
              "(config.json을 고친 뒤 프로그램을 다시 실행하세요).")
        _log.warning("config.json 읽기 실패 상태 - 저장 건너뜀")
        return False
    global CONFIG_LAST_WRITE_ERROR
    CONFIG_LAST_WRITE_ERROR = ""
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    try:
        tmp.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
        # 읽기 전용 속성/백신·동기화 프로그램의 일시적 잠금이면 os.replace가 PermissionError를
        # 내므로 짧게 재시도한다. 끝내 실패하면 예외를 내지 않고 False를 돌려줘, 호출부(화면 저장
        # 버튼, 시작 시 기본값 채우기 등)가 크래시하지 않고 사용자에게 안내한 뒤 계속하게 한다.
        # 참고: 교체된 새 파일은 폴더의 기본 ACL을 물려받고 숨김/읽기전용 속성은 유지되지 않는다
        # (원본에 별도 ACL을 걸어 둔 경우 교체 후 사라질 수 있음 - 문서화된 제한).
        last_err = None
        for _ in range(5):
            try:
                os.replace(tmp, CONFIG_PATH)
                return True
            except PermissionError as e:
                last_err = e
                time.sleep(0.2)
        raise last_err
    except Exception as e:
        CONFIG_LAST_WRITE_ERROR = str(e)
        _log.warning("config.json 저장 실패: %s", e)
        print(f"[경고] config.json을 저장하지 못했습니다(이번 실행에만 적용): {e}")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def load_config() -> dict:
    global CONFIG_READ_FAILED
    if CONFIG_PATH.exists():
        try:
            data = read_config_file()
        except Exception as e:
            CONFIG_READ_FAILED = True
            backup = _backup_unreadable_config()
            print(f"[경고] config.json을 읽지 못해 이번 실행은 기본값으로 동작합니다(파일은 건드리지 않음): {e}"
                  + (f" / 원본 백업: {backup}" if backup else ""))
            _log.warning("config.json 읽기 실패: %s (백업: %s)", e, backup)
            data = {}
    else:
        data = {}
        write_config_file(DEFAULT_CONFIG)
        print(f"config.json이 없어 기본값으로 생성했습니다: {CONFIG_PATH}")
    return {**DEFAULT_CONFIG, **data}


def save_mcp_urls(mcp_url: str, mcp_url_shared: str, mcp_url_proposal: str = "") -> bool:
    """GUI의 설정 화면에서 개인/공용/제안서 자료 MCP 서버 URL을 수정했을 때 호출한다.
    config.json에 저장하고, 이미 로드되어 있는 MCP_URL/MCP_URL_SHARED/MCP_URL_PROPOSAL
    전역값도 즉시 갱신해 앱을 재시작하지 않아도 다음 등록/검색/삭제부터 바로 새 URL을 쓰게 한다."""
    global MCP_URL, MCP_URL_SHARED, MCP_URL_PROPOSAL
    CONFIG["mcp_url"] = mcp_url
    CONFIG["mcp_url_shared"] = mcp_url_shared
    CONFIG["mcp_url_proposal"] = mcp_url_proposal
    ok = write_config_file(CONFIG)
    MCP_URL = mcp_url
    MCP_URL_SHARED = mcp_url_shared
    MCP_URL_PROPOSAL = mcp_url_proposal
    return ok  # False면 파일 저장은 안 됐지만(읽기 실패 보호/쓰기 실패) 이번 실행에는 적용됨


def save_window_state(state: dict) -> bool:
    """4.3.0: 메인 창 크기·위치·위/아래 경계(window_layout.capture_state)를 config.json에 저장. 실패해도 예외 없이 False."""
    try:
        CONFIG["window_state"] = {k: state[k] for k in ("w", "h", "x", "y", "zoomed", "bottom") if k in state}
        return write_config_file(CONFIG)
    except Exception:
        _log.exception("창 상태 저장 실패")
        return False


def get_option_list(key: str) -> list[str]:
    """config.json의 선택 목록(doc_type_options/biz_type_options)을 읽는다. 키가 없거나
    목록 형태가 아니거나 비어 있으면 기본 목록을 쓴다."""
    value = CONFIG.get(key)
    if isinstance(value, list):
        items = [str(v).strip() for v in value if str(v).strip()]
        if items:
            return items
    return list(DEFAULT_CONFIG[key])


def _update_config_values(values: dict) -> None:
    """config.json에서 지정한 키만 바꾼다. 자동으로 호출되는 저장이라, config.json을 읽지
    못하는 상태(문법 오류 등)에서 기본값으로 덮어써 서버 URL을 날리지 않도록 파일을 다시
    읽어 해당 키만 갱신한다. 실패해도 등록에는 영향 없음."""
    CONFIG.update(values)
    try:
        data = read_config_file()
        if all(key in data and data[key] == value for key, value in values.items()):
            return
        data.update(values)
        write_config_file(data)
    except Exception as e:
        _log.warning("메타정보 입력값 저장 실패: %s", e)


def save_last_doc_meta(
    doc_type: str, biz_type: str, project_name: str | None = None, project_code: str | None = None,
) -> None:
    """문서유형/사업유형(4.1.0부터 사업명/프로젝트 코드 포함)의 마지막 선택값을 config.json에
    기억해둔다. project_name/project_code가 None이면 그 항목은 건드리지 않는다."""
    values = {"last_doc_type": doc_type, "last_biz_type": biz_type}
    # 등록 시 저장되는 이력(normalize_doc_meta 결과)과 같은 형태로 기억한다 - 콤보 선택/비우기로
    # 저장될 때도 다음 실행에 정규화된 값으로 시작하게 함
    if project_name is not None:
        values["last_project_name"] = normalize_project_name(project_name)
    if project_code is not None:
        values["last_project_code"] = normalize_project_code(project_code)
    _update_config_values(values)


HISTORY_LIMIT = 20  # 항목별로 기억하는 사용자 입력값 개수


def get_history(key: str) -> list[str]:
    value = CONFIG.get(key)
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v.strip() for v in value if isinstance(v, str) and v.strip()))[:HISTORY_LIMIT]


def get_dropdown_values(options_key: str, history_key: str) -> list[str]:
    """드롭다운 목록: 기본(설정) 목록 뒤에 사용자 입력값을 최근순으로."""
    return list(dict.fromkeys(get_option_list(options_key) + get_history(history_key)))


def record_doc_meta_history(doc_meta: dict) -> None:
    """실제로 등록을 시작할 때 호출한다. doc_meta는 normalize_doc_meta() 결과.
    기본 목록에 이미 있는 값은 이력에 넣지 않는다."""
    values = {}
    for history_key, value, base in (
        ("doc_type_history", doc_meta.get("doc_type"), get_option_list("doc_type_options")),
        ("biz_type_history", doc_meta.get("biz_type"), get_option_list("biz_type_options")),
        ("tags_history", ", ".join(doc_meta.get("tags", [])), []),
        ("project_name_history", doc_meta.get("project_name"), []),
        ("project_code_history", doc_meta.get("project_code"), []),
    ):
        if value and value not in base:
            values[history_key] = [value] + [v for v in get_history(history_key) if v != value][:HISTORY_LIMIT - 1]
    if values:
        _update_config_values(values)


def clear_doc_meta_history() -> None:
    _update_config_values({
        "doc_type_history": [], "biz_type_history": [], "tags_history": [],
        "project_name_history": [], "project_code_history": [],
    })


def check_key_status(mcp_url: str, timeout: float = 5.0) -> dict:
    """명시적 사용자 요청("클라이언트가 인증되지 않은 키로 접속할 때 응답 API 만들고 ...
    프로그램/GUI 시작 시 한 번" 확인) — 실제 MCP 초기화 핸드셰이크(ClientSession.initialize())를
    수행하지 않고, 게이트웨이에 가벼운 HTTP GET 요청 하나만 보내 키가 유효한지 미리 확인한다.

    새 서버 엔드포인트는 추가하지 않았다 — qdrant_mcp_scure.py의 KeyAuthMiddleware는 메서드에
    상관없이 모든 요청을 먼저 인증하므로, 키가 잘못됐으면 이 GET만으로도 이미 서버가 반환하고
    있던 401 JSON({"error": "Unauthorized", "reason": ...})이 그대로 온다 - 이 함수는 그 기존
    응답을 파싱하기만 한다(명시적 사용자 요청: "기존 401 응답을 클라이언트가 파싱"). 키가
    유효하면 요청이 그대로 마운트된 MCP 앱까지 통과하는데, 실제 세션 없이 보내는 GET이라
    401이 아닌 다른 상태코드(400/404/406 등)가 돌아올 수 있음 - 그래도 "401이 아니면 인증은
    통과한 것"이라는 판단 기준에는 문제 없다.

    반환: {"ok": bool, "reason": str|None, "short": str|None}
    - ok=True: 키가 유효함 (reason/short는 None)
    - ok=False: URL이 비어있거나(또는 옛날 플레이스홀더가 남아있거나) / 서버가 401을
      반환했거나(reason에 서버가 준 사유) / 네트워크 자체가 안 됐음(reason에 예외 메시지)
    - short(4.0.2): 상단 상태 라벨용 짧은 문구("URL 미설정"/"연결 실패"/"인증 실패"). 긴 사유가
      라벨에 그대로 들어가 표시줄의 업데이트 표시를 밀어내던 문제 대응 - 전체 사유는 툴팁/로그로.
    - reason은 mask_secrets()로 key= 값을 가린 상태다(예외 메시지에 요청 URL이 들어감, QA m2)."""
    # 2026-09-06부터 DEFAULT_CONFIG의 미설정 기본값이 빈 문자열로 바뀌어(설정 화면엔
    # register.SAMPLE_MCP_URL을 예시로만 플레이스홀더 표시) 새로 생성되는 config.json은
    # 빈 값 검사만으로 충분하다. 다만 이 변경 이전에 이미 생성된 config.json은 여전히
    # "https://example.com/mcp?key=REPLACE_ME"이거나, 거기서 키 부분만 실제 값으로 바꾸고
    # 도메인은 그대로 둔 채 저장된 경우(example.com은 실제 존재하는 도메인이라 GET에
    # 401이 아닌 응답을 반환해 "정상"으로 오판되는 사고로 이어졌음 - 실사용 보고로 발견)가
    # 남아있을 수 있어 하위 호환으로 계속 걸러낸다.
    if not mcp_url or "REPLACE_ME" in mcp_url or "example.com" in mcp_url:
        return {"ok": False, "reason": "URL이 설정되지 않았습니다 (설정에서 실제 서버 주소를 입력하세요)",
                "short": "URL 미설정", "state": "not_set"}
    import connection_checks
    if connection_checks.qdrant_key_missing(mcp_url):
        # 4.3.0: 주소는 있지만 key= 값이 비어 있음 - 실패가 아니라 "미설정"(회색)
        return {"ok": False, "reason": "키 없음 - 설정 안 함", "short": "미설정", "state": "not_set"}
    try:
        # 4.3.0: 리디렉션은 같은 호스트(스킴·호스트·포트)일 때만 따라간다 - 키가 든 주소를 다른 호스트로 보내지 않게
        url = mcp_url
        for _ in range(4):
            resp = requests.get(url, timeout=timeout, allow_redirects=False)
            location = getattr(resp, "headers", {}).get("Location") if resp.status_code in (301, 302, 303, 307, 308) \
                else None
            if not isinstance(location, str) or not location:
                break
            from urllib.parse import urljoin
            nxt = urljoin(url, location)
            if not connection_checks._same_origin(url, nxt):
                return {"ok": False, "reason": f"주소 오류(다른 호스트로 넘김, HTTP {resp.status_code})",
                        "short": "주소 오류", "state": "addr"}
            url = nxt
    except Exception as e:
        return {"ok": False, "reason": mask_secrets(f"서버에 연결할 수 없습니다: {e}"), "short": "연결 실패",
                "state": "conn"}
    code = resp.status_code
    if 300 <= code < 400:
        return {"ok": False, "reason": f"주소 오류(HTTP {code})", "short": "주소 오류", "state": "addr"}
    if code == 401:
        try:
            reason = resp.json().get("reason") or "인증 실패"
        except Exception:
            reason = "인증 실패"
        return {"ok": False, "reason": mask_secrets(reason), "short": "인증 실패", "state": "auth"}
    # 4.3.0: 401 말고는 모두 정상으로 보던 것을 바로잡음 - 서버 오류(5xx)는 "연결 실패", 404는 "주소 오류".
    # 세션 없이 보낸 GET에 MCP 앱이 주는 2xx/400/405/406은 인증을 통과한 것이므로 정상.
    if code >= 500:
        return {"ok": False, "reason": f"서버 연결 실패(HTTP {code})", "short": "연결 실패", "state": "conn"}
    if code == 404:
        return {"ok": False, "reason": "주소 오류(HTTP 404 - 주소를 확인하세요)", "short": "주소 오류", "state": "addr"}
    if not (200 <= code < 300 or code in (400, 405, 406)):
        return {"ok": False, "reason": f"서버 응답 오류(HTTP {code})", "short": "응답 오류", "state": "conn"}
    return {"ok": True, "reason": None, "short": None}


# 명시적 사용자 요청("qdrant 벡터 등록 프로그램에서 개인저장소 인증키를 발급하는 기능
# 추가" - 여러 차례 설계 검토 끝에 확정: 그룹웨어 ID/PW는 서버가 bcrypt로 검증하고,
# 키 값 자체는 클라이언트가 생성해서 보냄) - 게이트웨이(qdrant_mcp v4.10.0)의
# /mcp/self-service/issue, /mcp/self-service/regenerate를 호출해 개인 키를
# 자가발급/재발급 받는다. 호스트는 신규 사용자가 알 수 없는 정보라 상수로 내장해뒀다 -
# 이것만 있으면 admin이 키를 미리 만들어 배포하지 않아도 최초 실행부터 바로 발급받을
# 수 있다("최초 배포 시 키가 없어 접속이 안 되는 문제"의 해결책이기도 함).
#
# 경로가 최상위 /self-service/가 아니라 /mcp/self-service/ 밑인 이유(실사용 확인,
# 2026-09-29): 운영 Apache가 /mcp 하위 경로는 이미 게이트웨이로 프록시하지만
# /self-service/는 몰라서 Apache 자체 404로 막혔다("아파치 환경을 변경하기 어려워" -
# 기존에 이미 뚫려 있는 /mcp 프록시 규칙에 얹어가는 쪽으로 변경).
SELF_SERVICE_BASE_URL = "https://pms.utinfo.co.kr"


def _generate_client_key() -> str:
    """URL 쿼리 파라미터(?key=...)에 그대로 써도 안전한 무작위 키. 서버가
    db_key_exists()로 충돌 여부를 다시 검증하므로 여기서는 무작위성만 확보하면 된다."""
    import secrets
    return secrets.token_urlsafe(24)


# URL 비예약 문자(RFC 3986 unreserved)만 - 그대로 ?key= 쿼리에 넣어도 인코딩이 필요 없다.
# 자가발급 키(token_urlsafe)와 관리자 GUI 키(영숫자 10자) 모두 통과한다.
_SAFE_RAG_KEY_RE = re.compile(r"[A-Za-z0-9._~\-]{4,256}")


def build_personal_mcp_url(rag_key: str) -> str:
    """자가발급/재발급/기존 키 재표시 화면이 공통으로 쓰는 개인 저장소 MCP URL 조립.
    호스트는 SELF_SERVICE_BASE_URL 하나만 쓴다(새 호스트 상수를 만들지 않음).
    반환값에 키가 들어 있으므로 로그·예외 메시지에 남기지 말 것."""
    return f"{SELF_SERVICE_BASE_URL}/mcp?key={rag_key}"


def _sanitize_self_service_result(result) -> dict:
    """서버 응답을 그대로 넘기되, rag_key가 URL 쿼리에 그대로 넣어도 안전한 형식이 아니면
    (문자열이 아니거나 허용 외 문자 포함) 버린다 - already_registered 응답의 기존 키는
    관리자가 GUI로 만든 키일 수도 있어 형식을 한 번 더 확인한다. 키가 버려지면 화면은
    구서버 응답처럼(키 없이) 처리된다."""
    if not isinstance(result, dict):
        return {"ok": False, "reason": "server_error", "detail": "응답 형식 오류"}
    key = result.get("rag_key")
    if key is not None and not (isinstance(key, str) and _SAFE_RAG_KEY_RE.fullmatch(key)):
        result = dict(result)
        result.pop("rag_key", None)
    return result


def _self_service_call(action: str, empl_id: str, password: str, timeout: float = 10.0) -> dict:
    """/mcp/self-service/issue 또는 /mcp/self-service/regenerate(action) 공통 호출부. 키는 매
    시도마다 새로 생성해서 보내고, 서버가 "key_collision"을 반환하면(무작위 값이라
    극히 드묾) 최대 3회까지 새 키로 자동 재시도한다 - 사용자에게는 그 과정이 안 보임.
    :return: 서버 응답 그대로 전달({"ok": bool, "reason": str, "rag_key"?, "user_name"?})
      - already_registered 응답에도 서버(신버전)가 기존 키를 rag_key로 함께 주면 그대로
        보존해 넘긴다(구서버는 rag_key 없이 응답 - 호출부가 둘 다 처리).
      - 네트워크 자체가 안 됐으면 {"ok": False, "reason": "network_error", "detail": str}"""
    last_result = {"ok": False, "reason": "unknown_error"}
    for _ in range(3):
        rag_key = _generate_client_key()
        try:
            resp = requests.post(
                f"{SELF_SERVICE_BASE_URL}/mcp/self-service/{action}",
                json={"empl_id": empl_id, "password": password, "rag_key": rag_key},
                timeout=timeout,
            )
        except Exception as e:
            return {"ok": False, "reason": "network_error", "detail": str(e)}
        try:
            result = resp.json()
        except Exception:
            # 응답 본문 일부를 같이 남긴다 - HTML 404/502 페이지인지, 다른 오류 메시지인지
            # 구분이 안 되면 "서버 오류"라는 것만 알고 원인을 못 좁히는 문제가 실사용
            # 중 확인됨(2026-09-29). 100자만 남겨 로그가 너무 길어지는 것은 방지.
            body_preview = (resp.text or "")[:100].replace("\n", " ")
            return {"ok": False, "reason": "server_error", "detail": f"HTTP {resp.status_code}: {body_preview}"}
        result = _sanitize_self_service_result(result)
        if result.get("reason") != "key_collision":
            return result
        last_result = result
    return last_result


def issue_self_service_key(empl_id: str, password: str) -> dict:
    """그룹웨어 ID/PW로 개인인증키를 최초 발급받는다."""
    return _self_service_call("issue", empl_id, password)


def regenerate_self_service_key(empl_id: str, password: str) -> dict:
    """"키 분실 시 재발급" - 그룹웨어 ID/PW로 본인 확인 후 기존 키를 새 값으로 교체한다
    (예전 키는 그 즉시 무효화됨)."""
    return _self_service_call("regenerate", empl_id, password)


CONFIG = load_config()
MCP_URL = CONFIG["mcp_url"]
MCP_URL_SHARED = CONFIG.get("mcp_url_shared", "")
MCP_URL_PROPOSAL = CONFIG.get("mcp_url_proposal", "")
OLLAMA_URL = CONFIG["ollama_url"]
VISION_MODEL = CONFIG["vision_model"]
TRANSLATE_MODEL = CONFIG["translate_model"]
PROCESS_IMAGES = parse_yn(CONFIG["process_images"])
STORE_IMAGE_BASE64 = parse_yn(CONFIG["store_image_base64"])
IMAGE_MIN_PAGE_PERCENT = parse_min_page_percent(CONFIG.get("image_min_page_percent"))
TRANSLATE_CAPTION = parse_yn(CONFIG["translate_caption"])

# 1500 -> 1100: 실제 임베딩 모델(intfloat/multilingual-e5-large)의 토크나이저로 직접 측정한
# 결과, 한글 텍스트는 글자당 약 0.43토큰이라 1500자짜리 청크는 약 639토큰이 되는데, 이 모델은
# 512토큰까지만 처리하고 나머지는 조용히 잘라버린다(fastembed 내부 truncation) - 즉 긴 청크의
# 뒤쪽 약 20%는 임베딩(검색용 벡터)에 전혀 반영되지 않고 있었다(전체 임베딩과 앞부분 절반만
# 넣은 임베딩의 코사인 유사도가 0.99를 넘는 것으로 실측 확인 - 뒷부분이 벡터에 기여를
# 거의 못 한다는 뜻). 원문 자체는 그대로 저장되니 데이터 유실은 아니지만, 청크 뒷부분
# 내용만으로는 검색이 잘 안 걸리는 원인이었다. 512토큰 한도에 여유를 두고 1100자로 낮춰
# 잘림 없이 전체 내용이 임베딩에 반영되게 함(1100자 * 0.43 ≈ 473토큰, 512 이내).
CHUNK_SIZE = 1100
CHUNK_OVERLAP = 200

CAPTION_PROMPT = "Describe what this image shows and what information or meaning it conveys, in detail."
# 참고: moondream은 한국어 출력 품질이 낮아(예: 한 단어만 반환) 캡션은 영어로 생성합니다.
# 이미지 속 한국어 원문은 OCR(pytesseract, kor+eng)이 별도로 처리합니다.

DEFAULT_INCOMING_DIR = SCRIPT_DIR / "incoming"
IMAGES_DIR = SCRIPT_DIR / "extracted_images"
EXTRACTED_TEXT_DIR = SCRIPT_DIR / "extracted_text"  # Qdrant에 실제로 보낸 내용을 파일별로 남기는 폴더
IMAGE_EXTS = {".jpg", ".jpeg", ".png"}


def find_soffice() -> str | None:
    """구버전 .doc/.ppt 변환에 쓸 LibreOffice(soffice) 실행 파일을 찾는다 (Windows/macOS/Linux)."""
    exe = shutil.which("soffice") or shutil.which("soffice.bin")
    if exe:
        return exe
    for candidate in (
        # Windows
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        # macOS
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        # Linux (배포판/설치 방식에 따라 경로가 다양함)
        "/usr/bin/soffice",
        "/usr/local/bin/soffice",
        "/opt/libreoffice/program/soffice",
        "/snap/bin/libreoffice.soffice",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def find_tesseract(configured: str) -> str | None:
    """Tesseract 실행 파일을 찾는다 (Windows/macOS/Linux). config.json에 지정된 경로가
    실제로 존재하면 그걸 쓰고, 아니면 PATH -> OS별 흔한 설치 경로 순으로 자동 탐색한다."""
    if configured and Path(configured).exists():
        return configured
    exe = shutil.which("tesseract")
    if exe:
        return exe
    for candidate in (
        # Windows
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        # macOS (Homebrew: Apple Silicon vs Intel)
        "/opt/homebrew/bin/tesseract",
        "/usr/local/bin/tesseract",
        # Linux
        "/usr/bin/tesseract",
    ):
        if Path(candidate).exists():
            return candidate
    return None


SOFFICE_CMD = find_soffice()

TESSERACT_CMD = None
OCR_AVAILABLE = False


def apply_tesseract_cmd(configured: str):
    """Tesseract 실행 파일을 다시 찾아 적용한다(시작할 때, 설정 화면에서 경로를 저장했을 때)."""
    global TESSERACT_CMD, OCR_AVAILABLE
    TESSERACT_CMD = find_tesseract(configured)
    if OCR_LIB_AVAILABLE and TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
        OCR_AVAILABLE = True
    else:
        OCR_AVAILABLE = False


apply_tesseract_cmd(CONFIG["tesseract_cmd"])


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """줄(line) 경계를 지키면서 청크를 만든다. 예전에는 문자 수로만 뚝 잘라서(text[i:i+size])
    엑셀 행("셀1\\t셀2\\t셀3")이나 문장이 청크 중간에서 끊겨 검색 결과가 잘린 것처럼 보이는
    문제가 있었다 - 한 줄이 통째로 다음 청크로 넘어가더라도 절대 줄 중간을 자르지 않는다.
    단, 한 줄 자체가 size보다 긴 경우(줄바꿈 없는 매우 긴 문단 등)는 예외적으로 그 줄만
    문자 단위로 쪼갠다."""
    lines = []
    for line in text.split("\n"):
        if len(line) <= size:
            lines.append(line)
        else:
            for i in range(0, len(line), size):
                lines.append(line[i:i + size])

    chunks, i, n = [], 0, len(lines)
    while i < n:
        buf, length, j = [], 0, i
        while j < n:
            add_len = len(lines[j]) + (1 if buf else 0)
            if buf and length + add_len > size:
                break
            buf.append(lines[j])
            length += add_len
            j += 1
        chunks.append("\n".join(buf))
        if j >= n:
            break
        # 다음 청크는 문자 기준 overlap만큼 줄 단위로 되돌아가서 시작 (최소 한 줄은 전진)
        back_chars, k = 0, j
        while k > i and back_chars < overlap:
            k -= 1
            back_chars += len(lines[k]) + 1
        i = max(i + 1, k)
    return [c for c in chunks if c.strip()]


BASE64_MAX_SIDE = 1600  # Qdrant에 저장할 base64 이미지는 원본 대신 이 크기로 축소해서 용량 절약


def encode_image_base64(img_path: Path) -> str:
    """이미지를 (필요하면) 축소한 뒤 base64 문자열로 인코딩. 로컬에 저장된 원본 파일 자체는 그대로 둔다."""
    try:
        img = Image.open(img_path)
        fmt = img.format or "PNG"
        if max(img.size) > BASE64_MAX_SIDE:
            scale = BASE64_MAX_SIDE / max(img.size)
            new_size = (round(img.width * scale), round(img.height * scale))
            img = img.resize(new_size, Image.LANCZOS)

        buf = io.BytesIO()
        try:
            img.save(buf, format=fmt)
        except Exception:
            buf = io.BytesIO()
            fmt = "PNG"
            img.save(buf, format=fmt)
        data = buf.getvalue()

        if len(data) > MAX_BASE64_IMAGE_BYTES:
            print(f"    [base64 저장 생략] {img_path.name}: 축소 후에도 {len(data) / 1024 / 1024:.1f}MB (제한 {MAX_BASE64_IMAGE_BYTES / 1024 / 1024:.0f}MB 초과)")
            return ""
        return base64.b64encode(data).decode("utf-8")
    except Exception as e:
        print(f"    [base64 인코딩 실패] {img_path.name}: {e}")
        return ""


OCR_MAX_SIDE = 2000  # OCR은 300dpi 안팎이면 충분해서, 이보다 큰 이미지는 축소 후 OCR (정확도 손실은 미미, 속도는 크게 향상)
OCR_MIN_SIDE = 1600  # 해상도 낮은 이미지(특히 인포그래픽 속 작은 글자 라벨)는 업스케일해야 OCR 정확도가
# 크게 오름 - 예: 670x354짜리 인포그래픽은 원본으로 OCR하면 거의 다 깨지지만, 4배 키우면 대부분 정상 인식됨


def _tesseract_ocr(img_path: Path) -> str:
    if not OCR_AVAILABLE:
        return ""
    try:
        img = Image.open(img_path)
        longest_side = max(img.size)
        if longest_side < OCR_MIN_SIDE:
            scale = OCR_MIN_SIDE / longest_side
            new_size = (round(img.width * scale), round(img.height * scale))
            img = img.resize(new_size, Image.LANCZOS)
        elif longest_side > OCR_MAX_SIDE:
            scale = OCR_MAX_SIDE / longest_side
            new_size = (round(img.width * scale), round(img.height * scale))
            img = img.resize(new_size, Image.LANCZOS)
        return pytesseract.image_to_string(img, lang="kor+eng").strip()
    except Exception as e:
        print(f"    [OCR 실패] {img_path.name}: {e}")
        return ""


# ---------------------------------------------------------------
# 4.3.0: 이미지 처리 모델 선택(글자 읽기 / 그림 설명) - vision_models.py
# ---------------------------------------------------------------
def image_model_settings(role: str) -> "vision_models.RoleSettings":
    """지금 설정(CONFIG)의 역할별 프로그램·주소·모델. 설정 화면에서 저장하면 다음 이미지부터 바로 반영된다."""
    return vision_models.role_settings(CONFIG, role)


def save_image_model_settings(role: str, provider: str, url: str, model: str, api_key: str = "",
                              tesseract_cmd: str | None = None) -> tuple[bool, str]:
    """설정 화면 "이미지 처리 모델" 저장. (저장 성공, 안내 문구 - 있으면 저장 안 함). 이 PC 밖 주소의 확인창은
    호출하는 화면(gui.py)이 저장 전에 띄운다."""
    global OLLAMA_URL, VISION_MODEL
    if provider not in vision_models.provider_keys_for(role):
        return False, "고를 수 없는 프로그램입니다."
    if vision_models.is_server_provider(provider):
        url = vision_models.normalize_base_url(provider, url) or vision_models.default_url(provider)
        ok, reason = vision_models.validate_server_url(url)
        if not ok:
            return False, reason
        if role == vision_models.ROLE_CAPTION and not model.strip() and provider != "llamacpp":
            return False, "그림 설명에 쓸 모델을 고르세요."
        if role == vision_models.ROLE_OCR and not model.strip() and provider != "llamacpp":
            return False, "글자 읽기에 쓸 모델을 고르세요."
    updates = vision_models.config_updates_for(role, provider, url, model, api_key)
    if tesseract_cmd is not None:
        updates["tesseract_cmd"] = tesseract_cmd.strip()
    CONFIG.update(updates)
    written = write_config_file(CONFIG)
    OLLAMA_URL = CONFIG["ollama_url"]
    VISION_MODEL = CONFIG["vision_model"]
    if tesseract_cmd is not None:
        apply_tesseract_cmd(CONFIG["tesseract_cmd"])
    return written, ""


def save_concept_settings(provider: str, url: str, model: str, api_key: str = "", allow_external: bool = False,
                          threshold: float | None = None) -> tuple[bool, str]:
    """4.7.0: 설정 화면 "개념 추출" 저장(켜기/끄기는 set_concept_enabled). (저장 성공, 안내 문구 - 있으면 저장 안 함).
    이 PC 밖 주소의 확인창은 호출하는 화면(gui.py)이 저장 전에 띄운다. 키는 평문으로 저장된다(화면에 안내)."""
    if provider not in vision_models.CONCEPT_PROVIDER_KEYS:
        return False, "고를 수 없는 프로그램입니다."
    url = vision_models.normalize_base_url(provider, url) or vision_models.default_url(provider)
    ok, reason = vision_models.validate_concept_url(url)
    if not ok:
        return False, reason
    updates = vision_models.config_updates_for(vision_models.ROLE_CONCEPT, provider, url, model, api_key)
    updates["concept_allow_external"] = allow_external is True
    if threshold is not None:
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not (0.0 <= threshold <= 1.0):
            return False, "신뢰도 기준은 0~1 사이 숫자로 입력하세요."
        updates["concept_threshold"] = float(threshold)
    CONFIG.update(updates)
    return write_config_file(CONFIG), ""


def set_concept_enabled(enabled: bool) -> bool:
    """4.7.0: 개념 추출 켜기/끄기(JSON true/false로 저장). False면 파일 저장은 안 됐지만 이번 실행에는 적용."""
    CONFIG["concept_enabled"] = enabled is True
    return write_config_file(CONFIG)


def tesseract_status() -> tuple[bool, str]:
    """(사용 가능, 설명). 한국어 데이터(kor) 여부도 확인한다(실행 파일을 한 번 호출 - 작업 스레드에서)."""
    if not OCR_LIB_AVAILABLE:
        return False, "pytesseract/Pillow 없음"
    if not OCR_AVAILABLE:
        return False, "설치 안 됨(실행 파일을 찾지 못함)"
    try:
        langs = pytesseract.get_languages(config="")
    except Exception:
        return True, "설치됨(언어 확인 불가)"
    if "kor" in langs:
        return True, "설치됨, 한국어 데이터 있음"
    return True, "설치됨, 한국어 데이터 없음(영어만 인식 - 설치 때 Korean 체크 필요)"


def _vision_payload(img_path: Path) -> tuple[bytes, str]:
    """OpenAI 호환 서버에 보낼 (바이트, MIME). PNG/JPEG는 그대로, 그 밖의 형식은 PNG로 바꾼다."""
    suffix = img_path.suffix.lower()
    if suffix == ".png":
        return img_path.read_bytes(), "image/png"
    if suffix in (".jpg", ".jpeg"):
        return img_path.read_bytes(), "image/jpeg"
    img = Image.open(img_path)
    if img.mode not in ("RGB", "RGBA", "L", "LA"):
        img = img.convert("RGBA")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), "image/png"


def _describe_with_model(settings, img_path: Path, prompt: str) -> str:
    if settings.provider == "ollama":
        # 4.2.0 이하와 같은 요청(원본 바이트 그대로)
        return vision_models.describe_image(settings, img_path.read_bytes(), "", prompt)
    data, mime = _vision_payload(img_path)
    return vision_models.describe_image(settings, data, mime, prompt)


# 한 번의 등록(main) 안에서 같은 사유의 대체·실패 안내는 한 번만 자세히 쓴다(이미지마다 같은 줄이 쌓이지 않게)
_IMAGE_MODEL_NOTICES: set = set()


def _notice_once(key, message: str):
    if key in _IMAGE_MODEL_NOTICES:
        return
    _IMAGE_MODEL_NOTICES.add(key)
    print(message)


def ocr_image_detail(img_path: Path) -> tuple[str, str]:
    """(글자, 처리 방식 표시). 비전 모델을 골랐는데 실패하면 Tesseract로 대체하고 로그에 남긴다.
    표시: "" = 설정대로 처리, "Tesseract 대체" = 비전 모델 실패로 대체함."""
    settings = image_model_settings(vision_models.ROLE_OCR)
    if settings.provider == "tesseract":
        return _tesseract_ocr(img_path), ""
    _raise_if_stopped()
    try:
        return _describe_with_model(settings, img_path, vision_models.OCR_PROMPT), ""
    except vision_models.ModelServerError as e:
        reason = e.message
    except Exception as e:  # 이미지 파일 읽기·변환 실패 등
        reason = f"{type(e).__name__}"
    _raise_if_stopped()  # 중지 요청이면 대체 처리하지 않고 멈춘다
    _notice_once(("ocr_fallback", settings.provider, reason),
                 f"    [글자 읽기] {settings.label}({settings.model or '모델 미지정'}) 실패: {reason} "
                 f"→ Tesseract로 대체합니다" + ("" if OCR_AVAILABLE else "(Tesseract도 없어 글자 읽기 생략)"))
    return _tesseract_ocr(img_path), "Tesseract 대체"


def ocr_image(img_path: Path) -> str:
    return ocr_image_detail(img_path)[0]


# 4~200자 덩어리가 연달아 5번 이상 되풀이되면 모델이 같은 말에 갇힌 것으로 본다(4.8.1)
_REPEAT_LOOP = re.compile(r"(.{4,200}?)\1{4,}", re.DOTALL)


def is_repetitive_text(text: str) -> bool:
    """같은 말을 끝없이 반복한 글인지("가장받은 경우는 가장받은 경우는 …"). 기호만 되풀이되는 것(구분선 등)은 제외."""
    return any(re.search(r"\w", m.group(1)) for m in _REPEAT_LOOP.finditer(text or ""))


def is_cloud_only(path) -> bool:
    """OneDrive 등에만 있고 아직 내려받지 않은 파일인지(4.8.2). 알 수 없으면 False."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    # macOS SF_DATALESS / Windows FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS·OFFLINE
    return bool(getattr(st, "st_flags", 0) & 0x40000000
                or getattr(st, "st_file_attributes", 0) & (0x00400000 | 0x00001000))


def caption_image(img_path: Path) -> str:
    """설정된 프로그램(기본 Ollama)의 비전 모델로 이미지의 의미를 설명하는 캡션을 생성."""
    settings = image_model_settings(vision_models.ROLE_CAPTION)
    _raise_if_stopped()
    try:
        caption = _describe_with_model(settings, img_path, CAPTION_PROMPT)
        if is_repetitive_text(caption):
            print(f"    [캡션 생성 실패] {img_path.name}: 같은 말이 반복되는 설명이라 버림")
            return ""
        return caption
    except vision_models.ModelServerError as e:
        if e.kind == vision_models.ERR_CONNECT:
            # 프로그램이 꺼져 있음 - 조용히 건너뜀(시작할 때 상태를 이미 알렸고, 파일마다 반복 출력 방지)
            return ""
        _notice_once(("caption_fail", settings.provider, e.message),
                     f"    [캡션 생성 실패] {img_path.name}: {settings.label} - {e.message}")
        return ""
    except Exception as e:
        print(f"    [캡션 생성 실패] {img_path.name}: {type(e).__name__}")
        return ""


TRANSLATE_PROMPT_TEMPLATE = (
    "Translate the following English image caption into natural Korean. "
    "Reply with the Korean translation only, no explanation, no quotes:\n\n{text}"
)


def translate_to_korean(text: str) -> str:
    """영어 캡션을 한글로 번역한다. 그림 설명이 Ollama면 예전처럼 번역 전용 모델(TRANSLATE_MODEL)을, 다른
    프로그램이면 그림 설명에 쓰는 모델 자체에 번역을 맡긴다(그 프로그램에 번역 모델이 따로 있다고 가정할 수 없어서)."""
    if not text.strip():
        return ""
    settings = image_model_settings(vision_models.ROLE_CAPTION)
    _raise_if_stopped()
    try:
        translated = vision_models.generate_text(
            settings, TRANSLATE_PROMPT_TEMPLATE.format(text=text),
            model=TRANSLATE_MODEL if settings.provider == "ollama" else None)
        if is_repetitive_text(translated):
            print("    [캡션 번역 실패] 같은 말이 반복되는 번역이라 버림(영문 설명은 그대로 저장)")
            return ""
        return translated
    except vision_models.ModelServerError as e:
        if e.kind == vision_models.ERR_CONNECT:
            return ""
        _notice_once(("translate_fail", settings.provider, e.message), f"    [캡션 번역 실패] {e.message}")
        return ""
    except Exception as e:
        print(f"    [캡션 번역 실패] {type(e).__name__}")
        return ""


def image_model_report_lines() -> list[str]:
    """업로드 시작 때 진행 상태 로그에 남길 이미지 처리 모델 설정·상태(네트워크 확인 포함 - 작업 스레드에서)."""
    lines = []
    ocr = image_model_settings(vision_models.ROLE_OCR)
    tess_ok, tess_text = tesseract_status()
    if ocr.provider == "tesseract":
        lines.append(f"글자 읽기: Tesseract - {tess_text}")
    else:
        st = vision_models.check_status(ocr.provider, ocr.url, ocr.model, ocr.api_key)
        dest = vision_models.transfer_label(ocr.url)
        lines.append(f"글자 읽기: {ocr.label} ({ocr.model or '불러온 모델'})" + (f" → {dest}" if dest else "")
                     + f" - {st.summary()}"
                     f" / 실패하면 Tesseract로 대체(Tesseract: {tess_text})")
    cap = image_model_settings(vision_models.ROLE_CAPTION)
    st = vision_models.check_status(cap.provider, cap.url, cap.model, cap.api_key)
    dest = vision_models.transfer_label(cap.url)
    line = (f"그림 설명: {cap.label} ({cap.model or '불러온 모델'})" + (f" → {dest}" if dest else "")
            + f" - {st.summary()}")
    if st.running is False:
        line += " → 그림 설명 없이 진행합니다"
        if cap.provider == "ollama":
            line += " (ollama serve 로 실행하세요)"
    elif st.model_state == vision_models.STATE_MISSING:
        cmd = vision_models.model_pull_command(cap.provider, cap.model)
        line += " → 그림 설명이 비어 있을 수 있습니다" + (f" ({cmd} 로 받으세요)" if cmd else "")
    if (cap.provider == "ollama" and TRANSLATE_CAPTION and st.running and st.model_state != vision_models.STATE_UNKNOWN
            and not vision_models.model_in_list("ollama", TRANSLATE_MODEL, st.models)):
        cmd = vision_models.model_pull_command("ollama", TRANSLATE_MODEL)
        line += f" / 번역 모델 {TRANSLATE_MODEL} 없음" + (f" ({cmd} 로 받으세요)" if cmd else "")
    lines.append(line)
    return lines


MAX_IMAGES_PER_PAGE = 3  # 페이지/슬라이드/시트당 처리(추출+OCR+캡션)할 최대 이미지 수, 큰 순서대로
MAX_IMAGES_NO_PAGE = 10  # hwpx처럼 고정 페이지 개념이 없는 문서에서 처리할 전체 이미지 수 상한
MIN_IMAGE_SIDE = 80  # 이보다 작은 이미지(아이콘/장식용 라인 등)는 노이즈로 보고 건너뜀


def _report(progress_callback, unit_index: int, unit_total: int, unit_label: str):
    """파일 내부 진행률 콜백을 안전하게 호출. unit_label 예: "페이지"/"슬라이드"/"시트"/"이미지".
    콜백이 없거나 실패해도 등록 작업엔 영향 없음."""
    if progress_callback is None:
        return
    try:
        progress_callback(unit_index, unit_total, unit_label)
    except Exception:
        pass


# ---------------------------------------------------------------
# 4.4.0: 배치 크기 기준(큰 이미지만 처리). 픽셀 수가 아니라 문서에 배치된 넓이 / 페이지 넓이로 판정한다.
# 넓이를 알아낼 수 없으면(ratio None) 버리지 않고 처리하고 로그에 남긴다.
# ---------------------------------------------------------------
_EMU_PER_PIXEL = 9525
_EMU_PER_POINT = 12700
_A4_EMU_AREA = (210 * 36000) * (297 * 36000)
_A4_HWPUNIT = (59528, 84188)  # 210x297mm (1 HWPUNIT = 1/7200 inch)


# 업로드를 시작할 때 고정한 기준값(업로드 중 설정을 바꿔도 그 업로드에는 섞이지 않게)
_MIN_PERCENT_SNAPSHOT: contextvars.ContextVar = contextvars.ContextVar("register_min_page_percent", default=None)


def current_min_page_percent() -> float:
    pinned = _MIN_PERCENT_SNAPSHOT.get()
    return IMAGE_MIN_PAGE_PERCENT if pinned is None else pinned


def image_size_rule_label(percent: float | None = None) -> str:
    percent = current_min_page_percent() if percent is None else percent
    if percent <= 0:
        return "크기 제한 없음"
    if abs(percent - 100 / 3) <= IMAGE_PERCENT_TOLERANCE:
        return "페이지(A4) 넓이의 1/3(33.33%) 이상"
    if abs(percent - 200 / 3) <= IMAGE_PERCENT_TOLERANCE:
        return "페이지(A4) 넓이의 2/3(66.67%) 이상"
    return f"페이지(A4) 넓이의 {round(percent, 2):g}% 이상"


class _ImageSizeFilter:
    """파일 하나의 크기 기준 판정과 개수 집계."""

    def __init__(self):
        self.percent = current_min_page_percent()
        self.skipped = 0
        self.unknown = 0
        self.blank = 0
        self.duplicate = 0
        self._seen: set[bytes] = set()  # 이 파일에서 이미 처리하기로 한 그림의 지문(4.8.1)

    def first_time(self, data: bytes) -> bool:
        """이 파일에서 처음 나온 그림이면 기록하고 True, 같은 그림이면 세고 False."""
        key = hashlib.sha256(data).digest()
        if key in self._seen:
            self.duplicate += 1
            return False
        self._seen.add(key)
        return True

    def take(self, candidates: list, limit: int) -> tuple[list, bool]:
        """candidates [(넓이, 바이트, 확장자)](큰 순)에서 이미 처리한 그림을 빼고 limit개까지 고른다.
        반환 (고른 것, 한도 때문에 남은 것이 있는지). 한도에 밀린 그림은 기록하지 않아 다음 쪽에서 고를 수 있다."""
        selected, left_over = [], False
        for item in candidates:
            if len(selected) >= limit:
                if hashlib.sha256(item[1]).digest() not in self._seen:
                    left_over = True
                else:
                    self.duplicate += 1
            elif self.first_time(item[1]):
                selected.append(item)
        return selected, left_over

    @property
    def enabled(self) -> bool:
        return self.percent > 0

    def accept(self, ratio: float | None) -> bool:
        """ratio: 배치 넓이 / 페이지 넓이(모르면 None). 처리 대상이면 True."""
        if not self.enabled:
            return True
        if ratio is None:
            self.unknown += 1
            return True
        if ratio * 100 + IMAGE_PERCENT_TOLERANCE >= self.percent:
            return True
        self.skipped += 1
        return False

    def prepare(self, data: bytes, ext: str):
        """4.5.1: 투명도를 적용한 (바이트, 확장자). 내용 없는 그림이면 세고 None."""
        prepared = image_clean.prepare_image(data, ext)
        if prepared is None:
            self.blank += 1
            _mark_file("unstored_content", "내용 없는 그림(단색·그림자) 건너뜀")
        return prepared

    def report(self, file_name: str):
        if self.duplicate:
            print(f"    {file_name}: 같은 그림 {self.duplicate}개는 한 번만 등록")
        if self.blank:
            print(f"    {file_name}: 내용 없는 그림(단색·그림자) {self.blank}개 건너뜀")
        if self.skipped:
            print(f"    {file_name}: 크기 기준 미달로 건너뛴 이미지 {self.skipped}개")
        if self.unknown:
            print(f"    [안내] {file_name}: 배치 크기를 알 수 없어 크기 기준 없이 처리 대상에 넣은 이미지 {self.unknown}개")


def _pdf_image_invoked(page, img: tuple) -> bool:
    """이 그림을 그리는 명령(/이름 Do)이 페이지(또는 그림을 담은 Form)의 콘텐츠에 있는지. 확인할 수 없으면 True."""
    try:
        name, referencer = img[7], img[9]
        content = page.parent.xref_stream(referencer) if referencer else page.read_contents()
        for token in re.findall(rb"/([^\s/\[\]<>()]+)\s+Do(?![A-Za-z])", content):
            decoded = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), token)
            if decoded.decode("utf-8", "replace") == name:
                return True
        return False
    except Exception:
        return True


def _pdf_image_ratios(page, images: list) -> dict[int, float | None]:
    """페이지의 get_images() 항목별 xref -> 화면에 보이는 최대 배치 넓이 / 페이지 넓이.
    0.0은 화면에 보이지 않음(그리는 명령이 없거나 페이지 밖), None은 알 수 없음(그리는데 배치를 못 잡음 포함)."""
    try:
        # get_image_info의 bbox는 회전 전 좌표(CropBox 왼쪽 위가 원점), page.rect는 회전 후 좌표다.
        visible = page.rect * page.derotation_matrix
        visible.normalize()
        page_area = abs(visible.width * visible.height)
        if not page_area:
            return {img[0]: None for img in images}

        def ratio_of(bbox) -> float:
            x0, y0, x1, y1 = bbox
            width = min(x1, visible.x1) - max(x0, visible.x0)
            height = min(y1, visible.y1) - max(y0, visible.y0)
            return max(width, 0) * max(height, 0) / page_area

        # 1) 픽셀 크기로 대응(그림을 디코딩하지 않아 빠름). 같은 크기의 xref가 하나뿐이면 이것으로 확정
        by_size: dict[tuple, float] = {}
        for info in page.get_image_info():
            key = (info.get("width"), info.get("height"))
            by_size[key] = max(by_size.get(key, 0.0), ratio_of(info["bbox"]))
        same_size: dict[tuple, set] = {}
        for img in page.get_images(full=True):
            same_size.setdefault((img[2], img[3]), set()).add(img[0])
        def not_located(img) -> float | None:
            return None if _pdf_image_invoked(page, img) else 0.0

        result = {img[0]: by_size[(img[2], img[3])] if (img[2], img[3]) in by_size else not_located(img)
                  for img in images}

        # 2) 같은 크기의 그림이 여럿이고 그중 큰 배치가 있으면, 어느 그림인지 내용으로 가린다
        threshold = current_min_page_percent() - IMAGE_PERCENT_TOLERANCE
        ambiguous = [img for img in images
                     if len(same_size.get((img[2], img[3]), ())) > 1 and result[img[0]] is not None
                     and result[img[0]] * 100 >= threshold]
        if ambiguous:
            by_xref: dict[int, float] = {}
            for info in page.get_image_info(xrefs=True):
                xref = info.get("xref") or 0
                if xref:
                    by_xref[xref] = max(by_xref.get(xref, 0.0), ratio_of(info["bbox"]))
            for img in ambiguous:
                xref = img[0]
                if xref in by_xref:
                    result[xref] = by_xref[xref]
                else:  # 같은 내용의 그림이 다른 xref로 잡힌 경우
                    ratios = [ratio_of(r) for r in page.get_image_rects(xref)]
                    result[xref] = max(ratios) if ratios else not_located(img)
        return result
    except Exception as e:
        _log.warning("PDF 이미지 배치 크기 확인 실패: %s", e)
        return {img[0]: None for img in images}


# 4.7.2: 진행 로그(화면 목록)에 그림 설명 전체를 보여 줄 때의 규칙. 목록은 한 줄씩이고 줄바꿈·가로 스크롤이 없어
# 긴 줄은 오른쪽이 잘리므로, 일정 화면 폭(한글은 2칸)으로 나눠 여러 줄로 찍는다.
CAPTION_LOG_WIDTH = 76  # 한 줄 최대 화면 칸 수(들여쓰기·머리말 포함)
CAPTION_LOG_MAX_CHARS = 2000  # 비정상적으로 긴 설명만 이 글자 수에서 '…'로 줄인다(보통 길이는 자르지 않음)
_CAPTION_LOG_CONT = "        | "  # 이어지는 줄 머리. 진행 상황 해석(transfer_status)이 줄 앞부분을 문구로 오인하지 않게 한다


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _wrap_display(text: str, width: int) -> list[str]:
    """공백 기준으로 화면 폭 width 칸 안에 들어가게 나눈다. 한 단어가 폭보다 길면 글자 단위로 나눈다."""
    out: list[str] = []
    cur, cur_w = "", 0
    for word in text.split(" "):
        w = _display_width(word)
        if cur and cur_w + 1 + w <= width:
            cur, cur_w = cur + " " + word, cur_w + 1 + w
            continue
        if cur:
            out.append(cur)
            cur, cur_w = "", 0
        while w > width:  # 긴 단어(URL 등): 글자 단위로 자른다
            piece, piece_w = "", 0
            for ch in word:
                cw = _display_width(ch)
                if piece and piece_w + cw > width:
                    break
                piece, piece_w = piece + ch, piece_w + cw
            out.append(piece)
            word = word[len(piece):]
            w = _display_width(word)
        cur, cur_w = word, w
    if cur:
        out.append(cur)
    return out


def caption_log_lines(caption: str, caption_ko: str = "") -> list[str]:
    """그림 설명을 진행 로그용 줄 목록으로 만든다(4.7.2). 영문 원문은 `설명(원문):`, 번역이 있으면 `설명(한글):`로
    전부 보여 준다. 공백·줄바꿈은 한 칸으로 정리하고, 키 가림은 줄을 나누기 전에 한다(나뉜 조각에서 놓치지 않게)."""
    lines: list[str] = []
    for label, text in (("설명(원문)", caption), ("설명(한글)", caption_ko)):
        text = " ".join(mask_secrets(text).split())
        if not text:
            continue
        if len(text) > CAPTION_LOG_MAX_CHARS:
            text = text[:CAPTION_LOG_MAX_CHARS].rstrip() + "…"
        head = f"      {label}: "
        first_w = CAPTION_LOG_WIDTH - _display_width(head)
        rest_w = CAPTION_LOG_WIDTH - _display_width(_CAPTION_LOG_CONT)
        first = _wrap_display(text, first_w)[0]
        lines.append(head + first)
        remain = text[len(first):].lstrip(" ")
        if remain:
            lines.extend(_CAPTION_LOG_CONT + part for part in _wrap_display(remain, rest_w))
    return lines


def save_and_analyze_image(image_bytes: bytes, ext: str, img_out_dir: Path, base_name: str,
                            page: int | None, index: int) -> dict:
    """이미지 바이트를 파일로 저장하고 OCR+캡션까지 처리해서 register_images용 meta dict 생성."""
    img_out_dir.mkdir(parents=True, exist_ok=True)
    img_filename = f"{base_name}_p{page}_{index}.{ext}" if page is not None else f"{base_name}_{index}.{ext}"
    img_path = img_out_dir / img_filename
    img_path.write_bytes(image_bytes)

    # 4.3.0: 모델 호출 사이마다 업로드 중지를 확인한다(호출 하나가 길 수 있어서)
    _raise_if_stopped()
    ocr_text, ocr_note = ocr_image_detail(img_path)
    _raise_if_stopped()
    caption = caption_image(img_path)
    _raise_if_stopped()
    caption_ko = translate_to_korean(caption) if caption and TRANSLATE_CAPTION else ""
    ocr_suffix = f"({ocr_note})" if ocr_note else ""
    status = [
        f"OCR {len(ocr_text)}자{ocr_suffix}" if ocr_text else f"OCR 없음{ocr_suffix}",
        "캡션 성공" if caption else "캡션 없음",
        "번역 성공" if caption_ko else "번역 없음" if TRANSLATE_CAPTION else "번역 꺼짐",
    ]
    print(f"    이미지 추출: {img_filename} (" + ", ".join(status) + ")")
    # 4.7.2: 만들어진 설명 전체(영문 원문 + 한글 번역)를 진행 로그에 보여 준다. print(화면 목록)로만 내고
    # logging(app.log)에는 넣지 않는다.
    for line in caption_log_lines(caption, caption_ko):
        print(line)

    return {
        "page": page, "image_index": index, "image_path": str(img_path),
        "ocr_text": ocr_text, "caption": caption, "caption_ko": caption_ko,
    }


def process_pdf(path: Path, progress_callback=None) -> tuple[str, list[dict]]:
    """PDF에서 (본문 텍스트, 이미지 메타데이터 목록)을 함께 추출."""
    doc = fitz.open(str(path))
    total_pages = doc.page_count
    full_text = []
    images_meta = []
    img_out_dir = IMAGES_DIR / path.stem
    size_filter = _ImageSizeFilter()

    for page_num, page in enumerate(doc, start=1):
        full_text.append(page.get_text())

        if not PROCESS_IMAGES:
            try:
                if any(img[2] >= MIN_IMAGE_SIDE and img[3] >= MIN_IMAGE_SIDE for img in page.get_images(full=True)):
                    _mark_file("unstored_content", "그림(이미지 처리 꺼짐)")  # 4.5.0(QA M5)
            except Exception:  # noqa: BLE001 - 확인 실패도 원본은 남기는 쪽으로
                _mark_file("unstored_content", "그림 확인 실패")
            _report(progress_callback, page_num, total_pages, "페이지")
            continue

        # get_images(full=True) 튜플: (xref, smask, width, height, ...)
        # 너무 작은 이미지는 제외하고, 면적(width*height) 기준 큰 순서로
        # 페이지당 MAX_IMAGES_PER_PAGE장만 골라 처리 (캡션 생성이 느려서 제한)
        candidates = [img for img in page.get_images(full=True) if img[2] >= MIN_IMAGE_SIDE and img[3] >= MIN_IMAGE_SIDE]
        if size_filter.enabled and candidates:
            ratios = _pdf_image_ratios(page, candidates)
            # 비율 0은 이 페이지에 실제로 그려지지 않은 리소스라 "건너뜀" 개수에 넣지 않는다
            candidates = [img for img in {img[0]: img for img in candidates}.values()
                          if ratios[img[0]] != 0 and size_filter.accept(ratios[img[0]])]
        candidates.sort(key=lambda img: img[2] * img[3], reverse=True)
        if len(candidates) > MAX_IMAGES_PER_PAGE:
            _mark_file("unstored_content", "쪽당 그림 수 제한으로 처리하지 않은 그림")

        img_idx = 0
        for img in candidates:
            # 4.5.1: 내용 없는 그림은 쪽당 개수에 넣지 않는다(큰 그림자가 실제 도식의 자리를 차지하지 않게)
            if img_idx >= MAX_IMAGES_PER_PAGE:
                break
            try:
                data, ext = image_clean.pdf_image_bytes(doc, img[0], img[1])
            except Exception as e:
                print(f"    [이미지 추출 실패] p{page_num}: {e}")
                continue
            prepared = size_filter.prepare(data, ext)
            if prepared is None or not size_filter.first_time(prepared[0]):
                continue
            img_idx += 1
            meta = save_and_analyze_image(
                *prepared, img_out_dir, path.stem, page_num, img_idx,
            )
            images_meta.append(meta)
            # 페이지 하나에 느린 이미지(캡션)가 여러 장 있어도 이미지 단위로 실시간 갱신
            _report(progress_callback, img_idx, min(len(candidates), MAX_IMAGES_PER_PAGE), "이미지")

        _report(progress_callback, page_num, total_pages, "페이지")

    doc.close()
    size_filter.report(path.name)
    return "\n".join(full_text), images_meta


def iter_picture_shapes(shapes):
    """pptx 도형 목록을 순회하며 그림 도형만 뽑아낸다 (그룹 안에 중첩된 그림도 재귀적으로 포함)."""
    for shape, _transform in _iter_pictures_with_transform(shapes):
        yield shape


def _iter_pictures_with_transform(shapes, transform=(1.0, 1.0, 0.0, 0.0)):
    """(그림 도형, 슬라이드 좌표 변환 (sx, sy, tx, ty)). 그룹은 chOff/chExt -> off/ext 비율을 누적한다.
    그룹 변환을 알 수 없으면 변환은 None."""
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            yield shape, transform
        elif shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_pictures_with_transform(shape.shapes, _group_transform(shape, transform))


def _group_transform(group, parent):
    if parent is None:
        return None
    try:
        xfrm = group._element.grpSpPr.xfrm
        sx = xfrm.ext.cx / xfrm.chExt.cx
        sy = xfrm.ext.cy / xfrm.chExt.cy
        tx = xfrm.off.x - xfrm.chOff.x * sx
        ty = xfrm.off.y - xfrm.chOff.y * sy
    except (AttributeError, TypeError, ZeroDivisionError):
        return None
    psx, psy, ptx, pty = parent
    return (psx * sx, psy * sy, ptx + psx * tx, pty + psy * ty)


def _pptx_picture_ratio(shape, transform, slide_width, slide_height) -> float | None:
    """그림 도형이 슬라이드 안에서 차지하는 넓이 / 슬라이드 넓이. 알 수 없으면 None."""
    try:
        if transform is None or not slide_width or not slide_height:
            return None
        sx, sy, tx, ty = transform
        left, top, width, height = shape.left, shape.top, shape.width, shape.height
        if width is None or height is None:
            return None
        width, height = abs(width * sx), abs(height * sy)
        if left is None or top is None:
            return min(width * height / (slide_width * slide_height), 1.0)
        cx = tx + shape.left * sx + width / 2
        cy = ty + shape.top * sy + height / 2
        if 45 <= (shape.rotation % 180) < 135:  # 90도 가까이 돌린 그림은 가로·세로가 바뀌어 보인다
            width, height = height, width
        visible_w = min(cx + width / 2, slide_width) - max(cx - width / 2, 0)
        visible_h = min(cy + height / 2, slide_height) - max(cy - height / 2, 0)
        return max(visible_w, 0) * max(visible_h, 0) / (slide_width * slide_height)
    except Exception:
        return None


def process_pptx(path: Path, progress_callback=None, display_name: str | None = None) -> tuple[str, list[dict]]:
    """pptx에서 (본문 텍스트, 이미지 메타데이터 목록)을 함께 추출."""
    prs = Presentation(str(path))
    slides = list(prs.slides)
    total_slides = len(slides) or 1
    slides_text = []
    images_meta = []
    img_out_dir = IMAGES_DIR / path.stem
    size_filter = _ImageSizeFilter()

    for slide_num, slide in enumerate(slides, start=1):
        parts = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                parts.append(shape.text_frame.text)
            elif shape.has_table:
                for row in shape.table.rows:
                    parts.append("\t".join(cell.text for cell in row.cells))
        if parts:
            slides_text.append(f"[슬라이드 {slide_num}]\n" + "\n".join(parts))

        if not PROCESS_IMAGES:
            _report(progress_callback, slide_num, total_slides, "슬라이드")
            continue

        candidates = []
        for shape, transform in _iter_pictures_with_transform(slide.shapes):
            try:
                image = shape.image
                w, h = image.size
            except Exception as e:
                print(f"    [이미지 읽기 실패] 슬라이드{slide_num}: {e}")
                continue
            if w < MIN_IMAGE_SIDE or h < MIN_IMAGE_SIDE:
                continue
            if size_filter.enabled and not size_filter.accept(
                    _pptx_picture_ratio(shape, transform, prs.slide_width, prs.slide_height)):
                continue
            prepared = size_filter.prepare(image.blob, image.ext)
            if prepared is None:
                continue
            candidates.append((w * h, *prepared))
        candidates.sort(key=lambda c: c[0], reverse=True)
        top_images, left_over = size_filter.take(candidates, MAX_IMAGES_PER_PAGE)
        if left_over:
            _mark_file("unstored_content", "슬라이드당 그림 수 제한으로 처리하지 않은 그림")

        for idx, (_, blob, ext) in enumerate(top_images, start=1):
            meta = save_and_analyze_image(blob, ext, img_out_dir, path.stem, slide_num, idx)
            images_meta.append(meta)
            _report(progress_callback, idx, len(top_images), "이미지")

        _report(progress_callback, slide_num, total_slides, "슬라이드")

    size_filter.report(display_name or path.name)
    return "\n".join(slides_text), images_meta


def _xlsx_cells_size_emu(ws, anchor) -> tuple[float, float] | None:
    """두 셀 앵커(from~to)의 표시 크기(EMU) - 열 너비·행 높이로 계산(글꼴에 따른 오차가 있는 근삿값)."""
    start, end = anchor._from, anchor.to
    fmt = ws.sheet_format
    default_width = fmt.defaultColWidth
    default_col_px = default_width * 7 if default_width else (fmt.baseColWidth or 8) * 7 + 8
    widths = {}
    for dim in ws.column_dimensions.values():
        if dim.min is None or dim.max is None:
            continue
        if dim.hidden:
            px_width = 0
        elif dim.width:
            px_width = dim.width * 7
        else:
            continue
        for col in range(dim.min, min(dim.max, end.col + 1) + 1):
            widths[col - 1] = px_width

    def row_points(index: int) -> float:
        dim = ws.row_dimensions.get(index + 1)
        if dim is not None and dim.hidden:
            return 0
        if dim is not None and dim.height is not None:
            return dim.height
        return fmt.defaultRowHeight or 15

    if end.col - start.col > 20000 or end.row - start.row > 100000:
        return None
    width = sum(widths.get(c, default_col_px) * _EMU_PER_PIXEL for c in range(start.col, end.col))
    height = sum(row_points(r) * _EMU_PER_POINT for r in range(start.row, end.row))
    width += end.colOff - start.colOff
    height += end.rowOff - start.rowOff
    return max(width, 0), max(height, 0)


def _xlsx_image_ratio(ws, img) -> float | None:
    """시트 그림의 실제 표시 크기 / A4 넓이. 알 수 없으면 None."""
    try:
        anchor = img.anchor
        size = None
        ext = getattr(anchor, "ext", None)  # 한 셀/절대 위치 앵커
        if ext is not None and ext.width and ext.height:
            size = (ext.width, ext.height)
        if size is None and hasattr(anchor, "to"):
            # Excel이 저장한 파일은 그림 자체(xfrm)에 실제 표시 크기가 있다. 없으면 셀 크기로 계산
            try:
                xfrm_ext = anchor.pic.spPr.xfrm.ext
                if xfrm_ext.width and xfrm_ext.height:
                    size = (xfrm_ext.width, xfrm_ext.height)
            except AttributeError:
                pass
            if size is None:
                size = _xlsx_cells_size_emu(ws, anchor)
        if size is None:
            return None
        return size[0] * size[1] / _A4_EMU_AREA
    except Exception:
        return None


def process_xlsx(path: Path, progress_callback=None) -> tuple[str, list[dict]]:
    """xlsx에서 (본문 텍스트, 이미지 메타데이터 목록)을 함께 추출.
    이미지는 read_only 워크북에서 접근할 수 없어 이미지 처리가 켜져 있을 때만
    일반 모드로 다시 연다."""
    img_out_dir = IMAGES_DIR / path.stem
    images_meta = []

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        lines = []
        for ws in wb.worksheets:
            lines.append(f"[시트: {ws.title}]")
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) for c in row if c is not None]
                if cells:
                    lines.append("\t".join(cells))
        text = "\n".join(lines)
    finally:
        wb.close()

    if not PROCESS_IMAGES:
        _report(progress_callback, 1, 1, "시트")
        return text, images_meta

    size_filter = _ImageSizeFilter()
    wb_full = openpyxl.load_workbook(str(path), data_only=True)
    try:
        total_sheets = len(wb_full.worksheets) or 1
        for sheet_idx, ws in enumerate(wb_full.worksheets, start=1):
            candidates = []
            for img in getattr(ws, "_images", []):
                try:
                    data = img._data()
                    w, h = Image.open(io.BytesIO(data)).size
                except Exception as e:
                    print(f"    [이미지 읽기 실패] {ws.title}: {e}")
                    continue
                if w < MIN_IMAGE_SIDE or h < MIN_IMAGE_SIDE:
                    continue
                if size_filter.enabled and not size_filter.accept(_xlsx_image_ratio(ws, img)):
                    continue
                prepared = size_filter.prepare(data, "png")
                if prepared is None:
                    continue
                candidates.append((w * h, *prepared))
            candidates.sort(key=lambda c: c[0], reverse=True)
            top_images, left_over = size_filter.take(candidates, MAX_IMAGES_PER_PAGE)
            if left_over:
                _mark_file("unstored_content", "시트당 그림 수 제한으로 처리하지 않은 그림")

            for idx, (_, data, ext) in enumerate(top_images, start=1):
                meta = save_and_analyze_image(data, ext, img_out_dir, path.stem, sheet_idx, idx)
                images_meta.append(meta)
                _report(progress_callback, idx, len(top_images), "이미지")

            _report(progress_callback, sheet_idx, total_sheets, "시트")
    finally:
        wb_full.close()

    size_filter.report(path.name)
    return text, images_meta


def _mark_file(key: str, value=True):
    """4.5.0: 지금 등록 중인 파일의 결과 기록(counter)에 표시를 남긴다(등록 중이 아니면 - 위키 업로드 등 - 아무것도 안 함).
    read_failed = 파일을 읽거나 변환하지 못함(원본 휴지통 이동에서 남기고 [실패 파일 다시 시도] 대상),
    skip_reason = 일부러 건너뜀(unsupported / empty / image_processing_off - 이 목록만 '건너뜀'으로 인정),
    no_text = 저장할 글자·그림이 없음(스캔 문서에 이미지 처리 꺼짐 등 - 원본은 남김)."""
    counter = _STORED_COUNTER.get()
    if counter is not None:
        counter[key] = value


class FileReadFailed(Exception):
    """4.5.0: 파일을 읽거나 변환하지 못해 저장할 내용을 만들지 못함(.ppt/.doc 변환 도구 없음·변환 실패·시간 초과,
    문서 읽기 예외). 등록 실패로 기록된다(전에는 "건너뜀"/"등록 완료(0청크)"로 보여 성공처럼 보였음)."""


# 건너뜀 사유(이 밖의 "저장된 것 없음"은 실패 또는 남김으로 본다). 원본 휴지통 이동에서 옮길 수 있는 것은 "empty"(0바이트
# 파일이거나, 일반 텍스트 형식(.txt/.md)인데 내용이 정말 비어 있음)뿐이다 - 지원하지 않는 형식·이미지 처리 꺼짐은 저장소에
# 아무것도 들어가지 않았으므로 남긴다(4.5.0 QA M4).
SKIP_REASONS_ALLOWED = {"unsupported", "empty", "image_processing_off"}
# 텍스트만 읽는 형식(read_text_only가 처리)
TEXT_ONLY_EXTS = {".docx", ".doc", ".hwp", ".html", ".htm", ".txt", ".md"}
PLAIN_TEXT_EXTS = {".txt", ".md"}


def supported_exts(process_images: bool) -> set:
    """4.5.0: 이 설정으로 실제 내용을 저장할 수 있는 확장자(원본 휴지통 이동 확인 창의 '남길 파일' 안내용)."""
    exts = set(TEXT_ONLY_EXTS) | set(TEXT_AND_IMAGE_PROCESSORS)
    if process_images:
        exts |= set(IMAGE_EXTS)
    return exts


def _docx_tag(el) -> str:
    tag = el.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _docx_paragraph_text(p_el) -> str:
    """문단 글자 + 그 안의 글상자(text box) 글자. mc:Fallback(같은 글상자의 옛 형식 사본)은 중복이라 뺀다."""
    own: list[str] = []

    # 문단 자체 글자: 글상자 내용(txbxContent)과 Fallback은 제외하고 모은다
    def walk(el, out, in_box):
        for child in el:
            name = _docx_tag(child)
            if name in ("Fallback", "moveFrom", "del"):
                continue  # 옛 형식 사본·변경 추적의 '옮겨 간 원래 위치'·삭제 표시는 넣지 않는다(moveTo는 넣음)
            if name == "txbxContent":
                box = []
                for sub in child:
                    if _docx_tag(sub) == "p":
                        box.append(_docx_paragraph_text(sub))
                    elif _docx_tag(sub) == "tbl":
                        box.append(_docx_table_text(sub))
                boxes.append("\n".join(b for b in box if b.strip()))
                continue
            if name == "t" and child.text:
                out.append(child.text)
            elif name == "tab":
                out.append("\t")
            elif name in ("br", "cr"):
                out.append("\n")
            walk(child, out, in_box)
    boxes: list[str] = []
    walk(p_el, own, False)
    text = "".join(own)
    extra = [b for b in boxes if b.strip()]
    return "\n".join([text] + extra) if extra else text


def _docx_table_text(tbl_el) -> str:
    """표 글자(행마다 셀을 " | "로). 가로 병합 셀은 XML에 한 번만 있어 중복되지 않고, 세로 병합의 이어지는 칸은 비어 있다.
    중첩 표는 그 셀 안에서 문서 순서대로."""
    rows = []
    for tr in tbl_el:
        if _docx_tag(tr) != "tr":
            continue
        cells = []
        for tc in tr:
            if _docx_tag(tc) == "sdt":  # 내용 컨트롤로 감싼 셀
                inner = [c for c in tc.iter() if _docx_tag(c) == "tc"]
            elif _docx_tag(tc) == "tc":
                inner = [tc]
            else:
                continue
            for cell in inner:
                cells.append(_docx_block_text(cell).strip())
        cells = [c for c in cells if c]
        if cells:
            # 빈 셀은 빼고 잇는다 - 첫 칸이 비어 줄이 공백으로 시작하면 위키에서 미리 서식(pre) 블록으로 보인다
            rows.append(" | ".join(cells))
    return "\n".join(rows)


def _docx_block_text(container) -> str:
    """본문·셀·내용 컨트롤 안의 문단과 표를 문서 순서대로."""
    out = []
    for el in container:
        name = _docx_tag(el)
        if name == "p":
            out.append(_docx_paragraph_text(el))
        elif name == "tbl":
            out.append(_docx_table_text(el))
        elif name == "sdt":
            for sub in el:
                if _docx_tag(sub) == "sdtContent":
                    out.append(_docx_block_text(sub))
        elif name == "customXml":
            out.append(_docx_block_text(el))
    return "\n".join(t for t in out if t is not None)


def read_docx(path: Path) -> str:
    """4.5.0(QA M3): .docx 본문을 문서 순서대로(문단 + 표(중첩·병합 셀) + 글상자). 추가 추출에서 오류가 나면 문단만
    쓰고, 원본에만 남은 내용이 있을 수 있으므로 표시(docx_partial)해 원본 휴지통 이동에서 남긴다."""
    document = docx.Document(str(path))
    try:
        body = _docx_block_text(document.element.body)
    except Exception as e:  # noqa: BLE001 - 이상한 docx에서도 문단만은 등록(깊은 중첩의 RecursionError 포함)
        print(f"  [안내] {path.name}: 표·글상자 글자를 읽지 못해 문단만 등록합니다({type(e).__name__})")
        _mark_file("docx_partial")
        return "\n".join(p.text for p in document.paragraphs)
    try:
        extra = _docx_other_parts_text(document)
    except Exception as e:  # noqa: BLE001
        print(f"  [안내] {path.name}: 머리글·바닥글·각주·메모를 읽지 못했습니다({type(e).__name__}) - 원본은 남깁니다")
        _mark_file("docx_partial")
        extra = ""
    return body + ("\n\n" + extra if extra else "")


# 4.5.0(QA M5): 본문 밖 글(머리글·바닥글·각주·미주·메모)도 구분 표시를 붙여 함께 등록한다
_DOCX_PART_LABELS = (("/word/header", "머리글"), ("/word/footer", "바닥글"), ("/word/footnotes", "각주"),
                     ("/word/endnotes", "미주"), ("/word/comments", "메모"))


def _docx_other_parts_text(document) -> str:
    from docx.oxml import parse_xml
    sections: dict[str, list[str]] = {}
    for part in document.part.package.iter_parts():
        name = str(part.partname).lower()
        label = next((lb for prefix, lb in _DOCX_PART_LABELS if name.startswith(prefix)), None)
        if label is None or not name.endswith(".xml"):
            continue
        root = parse_xml(part.blob)
        items = []
        if _docx_tag(root) in ("footnotes", "endnotes", "comments"):
            for child in root:
                text = _docx_block_text(child).strip()
                if text:
                    items.append(text)
        else:
            text = _docx_block_text(root).strip()
            if text:
                items.append(text)
        bucket = sections.setdefault(label, [])
        for t in items:
            if t not in bucket:  # 같은 머리글이 여러 구역에 반복되면 한 번만
                bucket.append(t)
    out = []
    for _prefix, label in _DOCX_PART_LABELS:
        if sections.get(label):
            out.append(f"[{label}]\n" + "\n".join(sections[label]))
    return "\n\n".join(out)


def _zip_names(path: Path) -> list[str] | None:
    try:
        with zipfile.ZipFile(path) as z:
            return z.namelist()
    except Exception:  # noqa: BLE001
        return None


_A_T_RE = re.compile(rb"<a:t>([^<]*)</a:t>")


def unstored_content(path: Path, ext: str) -> list[str]:
    """4.5.0(QA M5): 이 파일 안에 등록되지 않는(저장소에 들어가지 않는) 내용이 있으면 그 종류 목록. 하나라도 있으면 등록은
    하되 원본 휴지통 이동에서 원본을 남긴다. 그림 규칙: 크기 기준(쪽 넓이의 1/3 미만)으로 건너뛴 그림은 일부러 안 쓰는
    것이라 상관없고, 이미지 처리가 꺼져서 처리하지 않은 그림은 '등록되지 않은 내용'으로 본다. .docx 그림은 처리하지 않는다."""
    reasons: list[str] = []
    if ext in (".docx", ".pptx", ".xlsx", ".hwpx"):
        names = _zip_names(path)
        if names is None:
            return ["압축 구조를 확인하지 못함"]
        low = [n.lower() for n in names]

        def has(prefix):
            return any(n.startswith(prefix) for n in low)
        root = {".docx": "word/", ".pptx": "ppt/", ".xlsx": "xl/"}.get(ext)
        if root:
            if has(root + "media/") and (ext == ".docx" or not PROCESS_IMAGES):
                reasons.append("그림" if ext == ".docx" else "그림(이미지 처리 꺼짐)")
            if has(root + "charts/"):
                reasons.append("차트")
            if has(root + "embeddings/"):
                reasons.append("포함된 개체(OLE 등)")
            if has(root + "diagrams/"):
                reasons.append("SmartArt")
        if ext == ".pptx":
            with zipfile.ZipFile(path) as z:
                for n in names:
                    if n.lower().startswith("ppt/notesslides/") and n.lower().endswith(".xml"):
                        if any(t.strip() for t in _A_T_RE.findall(z.read(n)) if not t.strip().isdigit()):
                            reasons.append("슬라이드 노트")
                            break
            if has("ppt/comments"):
                reasons.append("메모")
        if ext == ".xlsx" and has("xl/comments"):
            reasons.append("셀 메모")
        if ext == ".hwpx":
            bindata = [n for n in low if n.startswith("bindata/") and not n.endswith("/")]
            if bindata and not PROCESS_IMAGES:
                reasons.append("그림(이미지 처리 꺼짐)")
            if any(n.endswith(".ole") for n in bindata):
                reasons.append("포함된 개체(OLE 등)")
    elif ext in (".hwp", ".doc"):
        import olefile
        if olefile.isOleFile(str(path)):
            with olefile.OleFileIO(str(path)) as ole:
                entries = ["/".join(e) for e in ole.listdir(streams=True, storages=True)]
                if ext == ".hwp" and any(e.startswith("BinData") for e in entries):
                    reasons.append("그림·개체(BinData)")
                if ext == ".doc" and (("Data" in entries and ole.get_size("Data") > 0)
                                      or any(e.startswith("ObjectPool") for e in entries)):
                    reasons.append("그림·개체")
    return reasons


def convert_with_libreoffice(path: Path, target_ext: str) -> Path | None:
    """LibreOffice로 구버전 .doc/.ppt 등을 target_ext로 변환. 실패 시 None."""
    if not SOFFICE_CMD:
        return None
    out_dir = Path(tempfile.mkdtemp(prefix="lo_convert_"))
    try:
        subprocess.run(
            [SOFFICE_CMD, "--headless", "--convert-to", target_ext, "--outdir", str(out_dir), str(path)],
            capture_output=True, timeout=120,
        )
        converted = out_dir / f"{path.stem}.{target_ext}"
        if converted.exists():
            return converted
    except Exception as e:
        print(f"    [LibreOffice 변환 실패] {path.name}: {e}")
    shutil.rmtree(out_dir, ignore_errors=True)
    return None


def read_hwpx(path: Path) -> str:
    """hwpx(zip+xml)에서 본문 텍스트만 추출."""
    texts = []
    with zipfile.ZipFile(path) as z:
        section_files = sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n))
        for name in section_files:
            root = ET.fromstring(z.read(name))
            for elem in root.iter():
                if (elem.tag.endswith("}t") or elem.tag == "t") and elem.text:
                    texts.append(elem.text)
    return "\n".join(texts)


def _xml_local(tag) -> str:
    return tag.rsplit("}", 1)[-1]


def _hwpx_image_ratios(z: zipfile.ZipFile, names: list[str]) -> dict[str, float | None]:
    """BinData 항목 이름 -> 그 그림을 쓰는 그림 객체의 최대 표시 넓이 / 그 구역의 용지 넓이.
    그림 객체에서 쓰이지 않거나(채우기 배경 등) 크기를 모르면 None."""
    ids: dict[str, str] = {}  # binaryItemIDRef -> BinData 항목 이름
    for name in names:
        ids[Path(name).stem] = name
    try:
        for elem in ET.fromstring(z.read("Contents/content.hpf")).iter():
            href = (elem.get("href") or "").lstrip("./")
            if _xml_local(elem.tag) == "item" and elem.get("id") and href in names:
                ids[elem.get("id")] = href
    except (KeyError, ET.ParseError):
        pass

    best: dict[str, float] = {}
    unknown: set[str] = set()
    for part in z.namelist():
        if not re.match(r"Contents/(section|masterpage)\d+\.xml$", part):
            continue
        try:
            root = ET.fromstring(z.read(part))
        except ET.ParseError:
            continue
        page_w, page_h = _A4_HWPUNIT
        for elem in root.iter():
            if _xml_local(elem.tag) == "pagePr":
                try:
                    w, h = int(elem.get("width")), int(elem.get("height"))
                    if w > 0 and h > 0:
                        page_w, page_h = w, h
                except (TypeError, ValueError):
                    pass
                break
        for pic in root.iter():
            if _xml_local(pic.tag) != "pic":
                continue
            refs = [e.get("binaryItemIDRef") for e in pic.iter() if e.get("binaryItemIDRef")]
            sizes = {}
            for child in pic:
                local = _xml_local(child.tag)
                if local in ("sz", "curSz"):
                    try:
                        w, h = int(child.get("width")), int(child.get("height"))
                    except (TypeError, ValueError):
                        continue
                    if w > 0 and h > 0:
                        sizes[local] = (w, h)
            size = sizes.get("sz") or sizes.get("curSz")
            for ref in refs:
                name = ids.get(ref)
                if name is None:
                    continue
                if size is None:
                    unknown.add(name)
                    continue
                ratio = min(size[0] * size[1] / (page_w * page_h), 1.0)
                best[name] = max(best.get(name, 0.0), ratio)

    result: dict[str, float | None] = {}
    for name in names:
        ratio = best.get(name)
        # 크기를 모르는 배치가 있으면, 아는 배치가 기준을 넘지 않는 한 "알 수 없음"으로 본다
        if name in unknown and (ratio is None or ratio * 100 + IMAGE_PERCENT_TOLERANCE < current_min_page_percent()):
            ratio = None
        result[name] = ratio
    return result


def process_hwpx(path: Path, progress_callback=None) -> tuple[str, list[dict]]:
    """hwpx에서 (본문 텍스트, 이미지 메타데이터 목록)을 함께 추출.
    hwpx는 워드처럼 흐르는 문서라 고정된 "페이지"가 없어, 이미지는 page=None으로
    저장하고 문서 내 순서(image_index)만 부여한다."""
    text = read_hwpx(path)
    images_meta = []
    if not PROCESS_IMAGES:
        _report(progress_callback, 1, 1, "이미지")
        return text, images_meta

    img_out_dir = IMAGES_DIR / path.stem
    candidates = []
    size_filter = _ImageSizeFilter()
    with zipfile.ZipFile(path) as z:
        bindata_names = sorted(n for n in z.namelist() if n.startswith("BinData/") and not n.endswith("/"))
        ratios = {}
        if size_filter.enabled:
            try:
                ratios = _hwpx_image_ratios(z, bindata_names)
            except Exception as e:  # 손상된 content.hpf/masterpage 등 - 크기 모름으로 보고 처리(중지 예외는 BaseException)
                _log.warning("HWPX 그림 크기 확인 실패: %s: %s", path.name, e)
                print(f"    [안내] {path.name}: 그림 배치 크기 정보를 읽지 못했습니다({type(e).__name__})")
        for name in bindata_names:
            data = z.read(name)
            try:
                w, h = Image.open(io.BytesIO(data)).size
            except Exception:
                continue  # 폰트 등 이미지가 아닌 바이너리는 건너뜀
            if w < MIN_IMAGE_SIDE or h < MIN_IMAGE_SIDE:
                continue
            if size_filter.enabled and not size_filter.accept(ratios.get(name)):
                continue
            ext = Path(name).suffix.lstrip(".").lower() or "png"
            prepared = size_filter.prepare(data, ext)
            if prepared is None:
                continue
            candidates.append((w * h, *prepared))

    candidates.sort(key=lambda c: c[0], reverse=True)
    selected, left_over = size_filter.take(candidates, MAX_IMAGES_NO_PAGE)
    if left_over:
        _mark_file("unstored_content", "그림 수 제한으로 처리하지 않은 그림")
    for idx, (_, data, ext) in enumerate(selected, start=1):
        meta = save_and_analyze_image(data, ext, img_out_dir, path.stem, None, idx)
        images_meta.append(meta)
        _report(progress_callback, idx, len(selected) or 1, "이미지")

    size_filter.report(path.name)
    return text, images_meta


def read_doc(path: Path) -> str:
    try:
        out = subprocess.run(
            ["antiword", str(path)], capture_output=True, text=True, encoding="utf-8", errors="ignore"
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout
    except FileNotFoundError:
        pass

    converted = convert_with_libreoffice(path, "docx")
    if converted:
        try:
            return "\n".join(p.text for p in docx.Document(str(converted)).paragraphs)
        finally:
            shutil.rmtree(converted.parent, ignore_errors=True)

    print(f"  [읽기 실패] {path.name}: .doc을 읽지 못함 (antiword 또는 LibreOffice 설치 필요, 또는 변환 실패)")
    _mark_file("read_failed")
    return ""


def _is_xml_file(path: Path) -> bool:
    with open(path, "rb") as f:
        head = f.read(64)
    return head.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<?xml")


def read_hwpml(path: Path) -> str:
    """HWPML(한글의 XML 저장 형식, .hwp 이름으로도 배포됨) 본문 글자를 문서 순서대로 꺼낸다."""
    root = ET.fromstring(path.read_bytes())
    body = root.find("BODY")
    if root.tag != "HWPML" or body is None:
        raise ValueError("HWP도 HWPML도 아닌 XML 파일입니다")
    special = {"TAB": "\t", "LINEBREAK": "\n", "HYPEN": "-", "NBSPACE": " ", "FWSPACE": " "}
    out: list[str] = []

    def walk(element):
        if element.tag == "CHAR":
            out.append(element.text or "")
            for child in element:
                out.append(special.get(child.tag, ""))
                out.append(child.tail or "")
            return
        if element.tag == "P":
            out.append("\n")
        for child in element:  # 표·글상자 안의 문단도 문서 순서대로
            walk(child)

    walk(body)
    return "".join(out).strip()


def read_hwp(path: Path) -> str:
    """pyhwp를 라이브러리로 직접 호출 (exe로 빌드 시 sys.executable이 파이썬이 아니게 되므로
    'python -m hwp5.hwp5txt' 서브프로세스 대신 이 방식을 사용)."""
    from contextlib import closing

    from hwp5.hwp5txt import TextTransform
    from hwp5.xmlmodel import Hwp5File

    if _is_xml_file(path):
        return read_hwpml(path)

    transform = TextTransform().transform_hwp5_to_text
    tmp_path = Path(tempfile.mktemp(suffix=".txt"))
    try:
        with closing(Hwp5File(str(path))) as hwp5file, open(tmp_path, "wb") as dest:
            transform(hwp5file, dest)
        return tmp_path.read_text(encoding="utf-8", errors="ignore")
    finally:
        tmp_path.unlink(missing_ok=True)


def process_ppt(path: Path, progress_callback=None) -> tuple[str, list[dict]]:
    """구버전 .ppt는 LibreOffice로 .pptx 변환 후 process_pptx로 텍스트+이미지 함께 추출."""
    converted = convert_with_libreoffice(path, "pptx")
    if not converted:
        print(f"  [읽기 실패] {path.name}: .ppt 변환 불가 (LibreOffice 설치 필요, 또는 변환 실패·시간 초과)")
        _mark_file("read_failed")
        _report(progress_callback, 1, 1, "슬라이드")
        return "", []
    try:
        return process_pptx(converted, progress_callback=progress_callback, display_name=path.name)
    finally:
        shutil.rmtree(converted.parent, ignore_errors=True)


_HTML_BLOCK_TAGS = {
    "p", "div", "br", "li", "tr", "table", "section", "article",
    "header", "footer", "blockquote", "pre",
    "h1", "h2", "h3", "h4", "h5", "h6",
}


_HTML_CHARSET_RE = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-]+)""", re.IGNORECASE)


CP949_SUSPICIOUS_RATIO = 0.15  # 한글 음절·ASCII·흔한 문장부호가 아닌 글자(한자·자모 등) 비율이 이보다 크면 의심


def _cp949_suspicious(text: str) -> bool:
    """CP949로 풀린 글자가 실제 한국어인지 대략 본다. 한자가 조금 섞인 보통 한국어 문서(수 %)는 통과하고, 중국어(GB2312)·
    일본어(EUC-JP) 파일이 CP949로 풀린 경우(30~50%)는 걸린다. 한자가 아주 많은 한국어 문서도 걸릴 수 있는데, 그때는 원본을
    남길 뿐(등록은 됨) 이라 안전한 쪽이다."""
    import unicodedata
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return False
    odd = 0
    for c in chars:
        o = ord(c)
        if o < 0x80 or 0xAC00 <= o <= 0xD7A3:
            continue
        if unicodedata.category(c)[0] in "PS" and (o < 0x2E80 or 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF):
            continue
        odd += 1
    return odd / len(chars) > CP949_SUSPICIOUS_RATIO


def decode_text_bytes(raw: bytes, declared: str | None = None) -> tuple[str, bool]:
    """4.5.0(QA H3): 텍스트 파일 바이트 -> (글자, 손실 여부). 순서: BOM(utf-8-sig/utf-32/utf-16) -> 선언된 문자셋(html meta)
    -> 엄격한 UTF-8 -> 엄격한 CP949(EUC-KR 포함) -> BOM 없는 UTF-16(NUL이 많을 때) -> 그래도 안 되면 대체 문자(U+FFFD)로
    읽고 손실=True. 예전에는 utf-8 + errors="ignore"라 ANSI(CP949) 한글이 모두 빠지거나 UTF-16 파일이 NUL 글자로 저장됐다."""
    boms = ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
            (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"))
    for bom, enc in boms:
        if raw.startswith(bom):
            try:
                return raw.decode(enc), False
            except UnicodeDecodeError:
                return raw.decode(enc, errors="replace"), True
    candidates = []
    if declared:
        candidates.append(declared)
    candidates += ["utf-8", "cp949"]
    for enc in candidates:
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        if "\x00" in text:
            break  # NUL이 섞임 - 아래에서 UTF-16 등으로 다시 본다
        if enc == "cp949" and _cp949_suspicious(text):
            # 4.5.0(QA W4): GB2312·EUC-JP 등 다른 문자셋 파일이 CP949로 '엄격하게' 풀려 엉뚱한 한글·한자가 된 경우.
            # 등록은 그대로 하되 손실(원본 남김)로 표시한다.
            return text, True
        return text, False
    if raw.count(b"\x00") * 4 >= len(raw) > 0 and len(raw) % 2 == 0:
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                text = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            if "\x00" not in text:
                return text, False
    return raw.decode("utf-8", errors="replace").replace("\x00", "\ufffd"), True


def read_text_file(path: Path, html: bool = False) -> str:
    """텍스트 파일 읽기(decode_text_bytes). 손실이 있으면 등록은 하되 원본은 남기도록 표시(lossy_decode)."""
    raw = path.read_bytes()
    declared = None
    if html:
        m = _HTML_CHARSET_RE.search(raw[:4096])
        if m:
            declared = m.group(1).decode("ascii", "ignore").lower()
            if declared in ("euc-kr", "ks_c_5601-1987", "x-windows-949", "windows-949", "ksc5601"):
                declared = "cp949"
    text, lossy = decode_text_bytes(raw, declared)
    if lossy:
        print(f"  [안내] {path.name}: 문자 인코딩을 정확히 알 수 없어 일부 글자가 깨졌을 수 있습니다 - 원본은 남깁니다.")
        _mark_file("lossy_decode")
    return text


def read_html(path: Path) -> str:
    """HTML에서 태그/스크립트/스타일을 제거하고 실제로 보이는 본문 텍스트만 추출."""
    import lxml.html as lh

    # 바이트를 그대로 넘기면 lxml이 <meta charset>이 없는 파일에서 인코딩을 잘못
    # 추정해 한글이 깨진다. 미리 디코딩한 문자열을 넘겨 그 문제를 피한다(4.5.0: BOM·meta charset·UTF-8·CP949 순).
    raw_text = read_text_file(path, html=True)
    raw_text = re.sub(r"^\s*<\?xml[^>]*\?>", "", raw_text)  # 문자열에 인코딩 선언이 있으면 lxml이 거부
    tree = lh.fromstring(raw_text)
    for bad in tree.xpath("//script | //style"):
        bad.getparent().remove(bad)
    # text_content()는 블록 요소 경계에 줄바꿈을 넣어주지 않아 문단이 다 붙어버리므로,
    # 블록 태그 뒤에 직접 줄바꿈을 끼워 넣는다.
    for el in tree.iter():
        if el.tag in _HTML_BLOCK_TAGS:
            el.tail = (el.tail or "") + "\n"
    text = tree.text_content()
    # 여러 줄 공백을 하나로 정리해서 읽기 좋게
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def read_text_only(path: Path) -> str:
    """이미지 처리가 필요 없는 포맷(또는 텍스트만 필요한 호출)을 위한 텍스트 전용 추출.
    .pdf/.pptx/.ppt/.xlsx/.hwpx는 이미지까지 함께 뽑는 process_*() 함수를 register_file()에서 직접 사용."""
    ext = path.suffix.lower()
    if ext not in TEXT_ONLY_EXTS:
        _mark_file("skip_reason", "unsupported")  # 4.5.0: 지원하지 않는 형식(일부러 건너뜀)
        return ""
    try:
        if ext == ".docx":
            return read_docx(path)
        if ext == ".doc":
            return read_doc(path)
        if ext == ".hwp":
            return read_hwp(path)
        if ext in (".html", ".htm"):
            return read_html(path)
        if ext in (".txt", ".md"):
            return read_text_file(path)
    except Exception as e:
        print(f"  [읽기 실패] {path.name}: {e}")
        # 4.5.0: 파일 전체를 읽지 못함(내용 없음과 구분) - 원본 휴지통 이동에서 남기고 [실패 파일 다시 시도] 대상
        _mark_file("read_failed")
    return ""


# 텍스트/이미지를 하나씩 개별 호출로 저장하면 호출마다 서버에서 임베딩을 새로 계산해야 해서
# 느리다. 이 서버의 병목은 로컬 임베딩 모델(CPU 연산)이라 동시 요청을 늘려봐야 같은 CPU를
# 두고 경쟁만 할 뿐 별 도움이 안 되고, 오히려 여러 개를 한 번에 묶어 embed_documents()를
# 한 번만 호출하는 쪽(배치)이 훨씬 효과적이다. 그래서 BATCH_SIZE개씩 묶어
# qdrant_store_batch/qdrant_store_mine_batch(서버에서 임베딩+upsert를 한 번에 처리)로 보낸다.
# 이미지는 base64까지 실리면 항목당 최대 몇 MB가 될 수 있어 요청 본문이 과도하게 커지지
# 않도록 이미지 전용으로 훨씬 작은 배치 크기를 쓴다.
TEXT_BATCH_SIZE = 25
IMAGE_BATCH_SIZE = 3
UPLOAD_CONCURRENCY = 8  # 배치 툴이 없는 게이트웨이용 폴백: 개별 저장 호출을 이만큼 동시에 전송
STORE_MAX_RETRIES = 3  # 저장 실패 시 재시도 횟수 (배치 재시도 + 개별 폴백 재시도 각각에 적용)
STORE_RETRY_DELAY = 2  # 재시도 사이 대기 시간(초)


# ---------------------------------------------------------------
# 4.2.0: 업로드 중지(협조적 취소)
# ---------------------------------------------------------------
# GUI의 [업로드 중지]가 threading.Event를 set하면, 작업 스레드가 아래 지점에서 스스로 멈춘다(스레드를 강제로
# 죽이지 않는다): 파일 읽기/변환/OCR의 페이지·이미지 단위 진행 보고 때, 배치(묶음) 전송 사이, 재시도 대기
# (event.wait로 즉시 깨어남), 다음 파일을 시작하기 전. 이미 서버로 보낸 요청은 끊지 않고 응답(또는 시간 초과)을
# 기다린 뒤 멈춘다 - 그 묶음이 서버에 저장됐는지 모르는 채로 끊는 일을 막기 위해서다.
# 서버(qdrant_store*_batch)는 항목마다 새 id(uuid4)로 저장하고 덮어쓰지 않으므로, 중지 시점까지 저장된 묶음은
# 그대로 남는다(다시 등록하면 그만큼 중복된다 - 아래 register_targets의 안내 문구 참고).
_STOP_EVENT: contextvars.ContextVar = contextvars.ContextVar("register_stop_event", default=None)
# 지금 처리 중인 파일에서 실제로 서버 저장에 성공한 항목 수(저장소가 여러 곳이면 합계). 중지 시 "일부만 저장"
# 판단에 쓴다.
_STORED_COUNTER: contextvars.ContextVar = contextvars.ContextVar("register_stored_counter", default=None)


class RegistrationStopped(BaseException):
    """사용자가 업로드 중지를 요청함. 문서 처리 코드 곳곳의 `except Exception`(한 페이지·이미지 실패를 건너뛰는
    용도)에 삼켜지지 않도록 BaseException을 상속한다 - register_targets/register_pasted_text가 잡는다."""


def _stop_requested() -> bool:
    event = _STOP_EVENT.get()
    return event is not None and event.is_set()


def _raise_if_stopped():
    if _stop_requested():
        raise RegistrationStopped()


async def _wait_retry_or_stop(delay: float) -> bool:
    """재시도 전 대기. 중지 요청이 오면 즉시 깨어나 True(중지됨)를 돌려준다. 예외는 던지지 않는다
    (동시 저장(gather) 안에서도 안전하게 쓰려고)."""
    event = _STOP_EVENT.get()
    if event is None:
        await asyncio.sleep(delay)
        return False
    if event.is_set():
        return True
    return await asyncio.to_thread(event.wait, delay)


def _count_stored(n: int, store_tool: str | None = None):
    counter = _STORED_COUNTER.get()
    if counter is not None and n:
        counter["stored"] += n
        if store_tool is not None:  # 4.3.0: 저장소별 저장 수(자동 재전송 판정용)
            by_store = counter.setdefault("by_store", {})
            by_store[store_tool] = by_store.get(store_tool, 0) + n


# ---------------------------------------------------------------
# 4.3.0: 실패 파일 자동 재전송 - 판정 근거가 되는 저장소별 기록
# ---------------------------------------------------------------
# 저장 호출 구조(이 파일): _store_in_batches가 묶음 저장 툴(qdrant_store*_batch)을 부르고, 툴이 오류 결과(isError)를
# 돌려주면 같은 묶음을 STORE_MAX_RETRIES번 다시 보낸 뒤 항목별 저장(_call_store_with_retry, 항목마다 재시도)으로 넘어간다.
# 즉 기존 코드도 "툴 오류 결과 = 저장되지 않음"으로 보고 같은 내용을 다시 보내고 있다 - 자동 재전송도 같은 기준을 쓴다.
# 반대로 호출 자체가 예외(응답 유실·시간 초과·연결 끊김)로 끝나면 서버가 이미 저장했을 수 있어 "불확실"로 기록하고
# 자동 재전송하지 않는다. 단 요청을 보내기 전에 끊긴 것이 확실한 예외(연결 거부·이미 닫힌 연결)는 불확실로 보지 않는다.
def _store_counter_note(kind: str, store_tool: str, value=1):
    counter = _STORED_COUNTER.get()
    if counter is None:
        return
    if kind == "uncertain":
        counter.setdefault("uncertain", set()).add(store_tool)
    elif kind == "failed_items":
        d = counter.setdefault("failed_items", {})
        d[store_tool] = d.get(store_tool, 0) + value
    elif kind == "error":
        counter.setdefault("last_error", {})[store_tool] = str(value)[:300]


def _exception_leaves(exc: BaseException):
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _exception_leaves(inner)
    else:
        yield exc


def _not_sent_error(exc: BaseException) -> bool:
    """요청이 서버에 가지 않은 것이 확실한 예외(연결 거부, 이미 닫힌/끊어진 전송 통로)."""
    names = {"ConnectError", "ConnectionRefusedError", "ClosedResourceError", "BrokenResourceError"}
    leaves = list(_exception_leaves(exc))
    return bool(leaves) and all(type(e).__name__ in names for e in leaves)


_TRANSIENT_NAMES = {
    "ConnectError", "ConnectionRefusedError", "ConnectionResetError", "ConnectionAbortedError", "ConnectionError",
    "TimeoutError", "ReadTimeout", "WriteTimeout", "ConnectTimeout", "PoolTimeout", "TimeoutException",
    "RemoteProtocolError", "ReadError", "WriteError", "NetworkError", "ClosedResourceError", "BrokenResourceError",
    "EndOfStream", "McpError", "StoreFailed",
}
_PERMANENT_TEXT_RE = re.compile(r"\b401\b|Unauthorized|인증 실패|\b403\b|Forbidden", re.IGNORECASE)


def is_transient_error(exc: BaseException) -> bool:
    """일시적 오류(네트워크·서버 응답 문제)인지. 파일 형식·암호·손상·파일 없음·인증 실패(401) 등은 영구 오류."""
    if _PERMANENT_TEXT_RE.search(describe_exception(exc)):
        return False
    leaves = list(_exception_leaves(exc))
    return bool(leaves) and all(type(e).__name__ in _TRANSIENT_NAMES for e in leaves)


# 4.3.0(QA M3): 저장 툴이 돌려준 오류 결과(isError) 문구로 자동 재전송 여부를 정한다. 판정이 애매하면 재전송하지 않는다.
# - 시간 초과 계열: 서버(Qdrant 60초 시간 초과 등)가 늦게라도 저장했을 수 있음 -> 불확실(재전송 안 함)
# - 권한·입력값 오류: 다시 보내도 같음 -> 영구 오류(재전송 안 함)
# - 일시적 서버 오류(500/502/503/429, 연결 문제)만 재전송 대상
_TOOL_ERR_UNCERTAIN_RE = re.compile(r"time(d)?[ -]?out|시간 초과|deadline|\b504\b|gateway time", re.IGNORECASE)
_TOOL_ERR_PERMANENT_RE = re.compile(
    r"\b40[0134]\b|\b422\b|unauthori[sz]ed|forbidden|permission|권한|인증|invalid|validation|bad request|"
    r"not allowed|입력|형식|too large|\b413\b", re.IGNORECASE)
_TOOL_ERR_TRANSIENT_RE = re.compile(
    r"\b50[023]\b|\b429\b|service unavailable|bad gateway|internal server error|temporar|try again|"
    r"too many requests|connection|연결", re.IGNORECASE)


def classify_tool_error(message: str) -> str:
    """"uncertain" / "permanent" / "transient" / "unclear"(애매 - 재전송하지 않음)."""
    message = message or ""
    if _TOOL_ERR_UNCERTAIN_RE.search(message):
        return "uncertain"
    if _TOOL_ERR_PERMANENT_RE.search(message):
        return "permanent"
    if _TOOL_ERR_TRANSIENT_RE.search(message):
        return "transient"
    return "unclear"


def _note_tool_error(store_tool: str, message: str):
    counter = _STORED_COUNTER.get()
    if counter is None:
        return
    counter.setdefault("error_kinds", {}).setdefault(store_tool, set()).add(classify_tool_error(message))


class StoreFailed(Exception):
    """파일 내용을 만들었지만 어떤 저장소에도(또는 일부 저장소에) 한 항목도 저장하지 못함(서버가 저장 요청을 거부)."""

# 개인/공용 저장소는 서로 다른 MCP 서버(URL)일 수 있어 별도 연결이 필요하다.
# (store_tool, mcp_url) 튜플로 "어디에 어떤 툴로 저장할지"를 나타낸다.
StoreTarget = tuple[str, str]


# 저장 대상 툴 이름 -> (표시 이름, 배치 저장 툴 이름). 새 공용 저장소가 하나 더 생기면
# (명시적 사용자 요청: "벡터 공용 저장소를 한개 더 만들고 싶어, 저장소 이름은 proposal_data")
# resolve_store_targets()에 체크박스 인자 하나, 이 dict에 항목 하나만 추가하면 된다 -
# _target_label/store_targets_label/_store_in_batches 전부 이 dict 하나로 동작한다.
_STORE_TOOL_INFO = {
    "qdrant_store_mine": ("개인 저장소", "qdrant_store_mine_batch"),
    "qdrant-store": ("공용 저장소", "qdrant_store_batch"),
    "qdrant_store_proposal": ("제안서 자료 저장소", "qdrant_store_proposal_batch"),
}


def _is_placeholder_url(url: str) -> bool:
    """config.json의 mcp_url*이 DEFAULT_CONFIG 플레이스홀더("https://example.com/mcp?key=
    REPLACE_ME")에서 도메인은 그대로 두고 키 부분만 실제 값으로 바꾼 채 남아있는 실수를
    잡는다(2026-09-06 실사용 보고 - check_key_status는 이미 이렇게 고쳤는데, 실제 등록
    시도 시에도 똑같이 막아서 405 Method Not Allowed 같은 알아보기 힘든 에러 대신 여기서
    바로 명확한 안내를 준다)."""
    return not url or "REPLACE_ME" in url or "example.com" in url


def resolve_store_targets(personal: bool, shared: bool, proposal: bool = False) -> list[StoreTarget]:
    """체크박스 상태(개인/공용/제안서 자료)에 따라 실제로 저장을 수행할 대상 목록을 만든다.
    여러 개가 켜져 있으면 전부 포함(파일당 그만큼 여러 곳에 저장), 다 꺼져 있으면 빈 목록."""
    targets: list[StoreTarget] = []
    if personal:
        if _is_placeholder_url(MCP_URL):
            print("[오류] config.json의 개인 저장소 URL(mcp_url)이 아직 설정되지 않았습니다 "
                  "(설정 화면에서 실제 서버 주소를 입력하세요) - 개인 저장소 등록을 건너뜁니다.")
        else:
            targets.append(("qdrant_store_mine", MCP_URL))
    if shared:
        if _is_placeholder_url(MCP_URL_SHARED):
            print("[오류] config.json의 공용 저장소 URL(mcp_url_shared)이 아직 설정되지 않았습니다 "
                  "(설정 화면에서 실제 서버 주소를 입력하세요) - 공용 저장소 등록을 건너뜁니다.")
        else:
            targets.append(("qdrant-store", MCP_URL_SHARED))
    if proposal:
        if _is_placeholder_url(MCP_URL_PROPOSAL):
            print("[오류] config.json의 전략기획실 저장소 URL(mcp_url_proposal)이 아직 설정되지 않았습니다 "
                  "(설정 화면에서 실제 서버 주소를 입력하세요) - 전략기획실 저장소 등록을 건너뜁니다.")
        else:
            targets.append(("qdrant_store_proposal", MCP_URL_PROPOSAL))
    return targets


def _target_label(store_tool: str) -> str:
    return _STORE_TOOL_INFO.get(store_tool, (store_tool,))[0]


def store_targets_label(store_targets: list[StoreTarget]) -> str:
    return ", ".join(_target_label(tool) for tool, _ in store_targets) or "(없음)"


async def _call_store_with_retry(session: ClientSession, store_tool: str, info: str, metadata: dict) -> bool:
    """단일 항목 저장을 최대 STORE_MAX_RETRIES번 재시도. 성공하면 True를 반환하고,
    끝내 실패하면 어떤 항목이 실패했는지(제목/페이지) 알아볼 수 있게 로그를 남긴다."""
    message = ""
    for attempt in range(1, STORE_MAX_RETRIES + 1):
        try:
            result = await session.call_tool(store_tool, {"information": info, "metadata": metadata})
        except Exception as e:
            message = describe_exception(e)
            if not _not_sent_error(e):
                _store_counter_note("uncertain", store_tool)  # 서버가 저장했을 수도 있음
        else:
            if not _is_tool_error(result):
                return True
            message = "\n".join(b.text for b in result.content if hasattr(b, "text")) or str(result)
            _note_tool_error(store_tool, message)
        if attempt < STORE_MAX_RETRIES:
            if await _wait_retry_or_stop(STORE_RETRY_DELAY):
                return False  # 중지 요청 - 재시도하지 않음(호출한 쪽이 중지로 처리)
    label = metadata.get("title") or metadata.get("source") or "?"
    page = metadata.get("page")
    where = f"{label}" + (f" ({page}페이지)" if page is not None else "")
    print(f"[오류] {STORE_MAX_RETRIES}번 재시도했지만 저장 실패 - {where}: {message}")
    _store_counter_note("error", store_tool, message)
    return False


async def _store_group_individually(
    session: ClientSession, group: list[tuple[str, dict]], store_tool: str,
    progress_callback, unit_label: str, done: int, total: int,
) -> tuple[int, list[tuple[str, dict]]]:
    """배치 저장 툴이 없거나 배치 저장 자체가 실패한 경우의 폴백. 개별 저장 호출을
    UPLOAD_CONCURRENCY개씩 동시에 보내고, 항목마다 실패하면 재시도한다.
    반환: (갱신된 done 카운트, 실제로 저장 성공한 (information, metadata) 목록)."""
    sem = asyncio.Semaphore(UPLOAD_CONCURRENCY)
    lock = asyncio.Lock()
    succeeded: list[tuple[str, dict]] = []

    async def store_one(info: str, metadata: dict):
        nonlocal done
        async with sem:
            if _stop_requested():
                return  # 중지 요청 후에는 새 요청을 보내지 않는다(이미 보낸 요청은 응답까지 기다림)
            ok = await _call_store_with_retry(session, store_tool, info, metadata)
        async with lock:
            done += 1
            if ok:
                succeeded.append((info, metadata))
                _count_stored(1, store_tool)
            _report(progress_callback, done, total, unit_label)

    await asyncio.gather(*(store_one(info, metadata) for info, metadata in group))
    # 동시 저장이 모두 끝난(또는 건너뛴) 뒤에 중지 처리. 이 묶음이 전부 저장됐으면 여기서 멈추지 않는다 - 뒤에 남은
    # 묶음이 있으면 _store_in_batches가 다음 전송 전에 멈추고, 없으면 파일은 완료다.
    if len(succeeded) < len(group):
        _raise_if_stopped()
    return done, succeeded


async def _store_in_batches(
    session: ClientSession, records: list[tuple[str, dict]], store_tool: str, batch_size: int,
    progress_callback=None, unit_label: str = "저장",
) -> list[tuple[str, dict]]:
    """(information, metadata) 목록을 batch_size개씩 묶어 배치 저장 툴로 전송.
    게이트웨이가 아직 배치 툴을 지원하지 않으면("Unknown tool") 개별 동시 저장으로 자동 전환.

    배치 저장이 실패하면 같은 배치를 최대 STORE_MAX_RETRIES번 재시도하고, 그래도 실패하면
    그 배치만 항목별 저장(각 항목도 자체 재시도)으로 다시 시도한다 - 배치 안의 한 항목만
    문제여도 배치 전체가 죽는 걸 막기 위함. 반환값은 실제로 저장에 "성공"한 항목만 담으므로
    (덤프 파일도 이 반환값을 그대로 쓰기 때문에) 재시도 후에도 실패한 항목은 덤프에도,
    이후 조회 결과에도 남지 않는다 - 예전처럼 실패해도 성공한 것처럼 기록되지 않는다."""
    if not records:
        return []
    batch_tool = _STORE_TOOL_INFO.get(store_tool, (None, "qdrant_store_batch"))[1]
    total = len(records)
    use_batch = True
    done = 0
    succeeded: list[tuple[str, dict]] = []
    last_message = ""

    for start in range(0, total, batch_size):
        _raise_if_stopped()  # 묶음 전송 사이에서 중지
        group = records[start:start + batch_size]

        if use_batch:
            items = [{"information": info, "metadata": metadata} for info, metadata in group]
            batch_ok = False
            last_message = ""
            for attempt in range(1, STORE_MAX_RETRIES + 1):
                try:
                    result = await session.call_tool(batch_tool, {"items": items})
                except Exception as e:
                    if not _not_sent_error(e):
                        _store_counter_note("uncertain", store_tool)  # 응답 유실·시간 초과 - 저장됐을 수도 있음
                    _store_counter_note("error", store_tool, describe_exception(e))
                    raise
                if not _is_tool_error(result):
                    batch_ok = True
                    break
                last_message = "\n".join(b.text for b in result.content if hasattr(b, "text")) or str(result)
                if "Unknown tool" in last_message:
                    break
                _note_tool_error(store_tool, last_message)
                if attempt < STORE_MAX_RETRIES:
                    if await _wait_retry_or_stop(STORE_RETRY_DELAY):
                        raise RegistrationStopped()  # 재시도 대기 중 중지 - 이 묶음은 저장되지 않음

            if batch_ok:
                done = min(start + batch_size, total)
                succeeded.extend(group)
                _count_stored(len(group), store_tool)
                _report(progress_callback, done, total, unit_label)
                continue

            if "Unknown tool" in last_message:
                print(f"[안내] {batch_tool} 툴이 게이트웨이에 아직 없어 개별 동시 저장으로 전환합니다.")
                use_batch = False
            else:
                print(
                    f"[안내] 배치 저장을 {STORE_MAX_RETRIES}번 재시도했지만 실패해서 "
                    f"이 묶음({len(group)}개)은 항목별로 다시 시도합니다: {last_message}"
                )

        done, group_succeeded = await _store_group_individually(
            session, group, store_tool, progress_callback, unit_label, done, total
        )
        succeeded.extend(group_succeeded)

    failed_count = total - len(succeeded)
    if failed_count > 0 and not _stop_requested():
        _store_counter_note("failed_items", store_tool, failed_count)
        if use_batch and last_message:
            _store_counter_note("error", store_tool, last_message)
    if failed_count > 0:
        print(
            f"[안내] {unit_label}: 총 {total}개 중 {failed_count}개는 재시도 후에도 끝내 저장 실패 "
            f"(위 [오류] 로그에 어떤 항목인지 남아있습니다)"
        )

    return succeeded


# ---------------------------------------------------------------
# 문서 메타정보 (project_name/project_code/doc_type/biz_type/doc_date/doc_version/tags + 자동 항목)
# ---------------------------------------------------------------
# 머리말을 붙인 청크는 "머리말 + 줄바꿈 + 본문"이 이 글자 수 이내가 되도록 본문을 더 잘게
# 자른다(임베딩 모델의 512토큰 제한). 머리말이 없으면 기존 CHUNK_SIZE를 그대로 쓴다.
HEADER_CHUNK_LIMIT = 900
# 비정상적으로 긴 입력이 본문 청크 크기를 망가뜨리지 않도록 하는 머리말 상한
# (metadata에는 입력값을 자르지 않고 그대로 저장한다)
HEADER_VALUE_MAX = 30
HEADER_PROJECT_NAME_MAX = 40  # 4.1.0: 사업명은 길 수 있어 다른 단일 값보다 조금 넓게
HEADER_TAGS_MAX = 100
HEADER_TITLE_MAX = 80
HEADER_MAX = 300

_DOC_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def is_valid_doc_date(value: str) -> bool:
    """YYYY-MM-DD 형식이면서 실제로 존재하는 날짜인지 확인."""
    if not _DOC_DATE_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def normalize_project_name(value) -> str:
    """사업명: 앞뒤 공백을 없애고 값 안의 줄바꿈·탭 등 연속 공백을 단일 공백으로 평탄화한다."""
    return " ".join(str(value or "").split())


def normalize_project_code(value) -> str:
    """프로젝트 코드: 서버(4.15.0) 설계에 맞춘 규칙 - NFKC 변환(전각 숫자·영문 → 반각) 후 공백을
    평탄화하고 대문자로 통일한다. 예: "２６-prj-００４５" → "26-PRJ-0045". 형식은 강제하지 않는다."""
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).upper()


def normalize_doc_meta(doc_meta: dict | None) -> dict:
    """사용자가 입력한 메타정보를 정리한다. 빈 항목은 키 자체를 넣지 않는다.
    project_name/project_code는 값 안의 줄바꿈·탭을 단일 공백으로 평탄화하고, project_code는
    NFKC 변환 후 대문자로 통일한다(normalize_project_code). tags는 쉼표 구분 문자열이나 문자열 목록 모두 받아 목록으로 만든다."""
    result: dict = {}
    if not doc_meta:
        return result
    for key in ("project_name", "project_code", "doc_type", "biz_type", "doc_date", "doc_version"):
        value = str(doc_meta.get(key) or "").strip()
        # 4.1.0: 사업명은 공백 평탄화, 프로젝트 코드는 NFKC+대문자+공백 평탄화(이력·last 값도 이 결과를 씀)
        if key == "project_name":
            value = normalize_project_name(value)
        elif key == "project_code":
            value = normalize_project_code(value)
        if value:
            result[key] = value
    if "doc_date" in result and not is_valid_doc_date(result["doc_date"]):
        raise ValueError(f"작성날짜는 YYYY-MM-DD 형식이어야 합니다: {result['doc_date']!r}")
    tags = doc_meta.get("tags") or []
    if isinstance(tags, str):
        tags = tags.split(",")
    tags = list(dict.fromkeys(t for t in (str(tag).strip() for tag in tags if tag is not None) if t))
    if tags:
        result["tags"] = tags
    return result


def describe_doc_meta(user_meta: dict) -> str:
    """등록 시작 로그의 "적용 메타:" 뒤에 붙일 한 줄 요약 (user_meta는 normalize_doc_meta 결과)."""
    labels = (("project_name", "사업명"), ("project_code", "코드"), ("doc_type", "유형"), ("biz_type", "사업"),
              ("doc_date", "날짜"), ("doc_version", "버전"), ("tags", "태그"))
    parts = []
    for key, label in labels:
        if key in user_meta:
            value = ", ".join(user_meta[key]) if key == "tags" else user_meta[key]
            parts.append(f"{label}: {value}")
    if "doc_date" not in user_meta:
        parts.append("날짜: 자동(파일 수정일, 붙여넣은 텍스트는 등록일)")
    if not user_meta:
        parts.insert(0, "입력 없음")
    return " | ".join(parts)


def _clip(value: str, limit: int) -> str:
    value = " ".join(value.split())  # 줄바꿈 등을 없애 머리말이 항상 한 줄이 되게 함
    return value if len(value) <= limit else value[:limit - 1] + "…"


def build_header(user_meta: dict, doc_date: str, title: str) -> str:
    """본문 앞에 붙일 한 줄 머리말. 사용자가 아무것도 입력하지 않았으면 빈 문자열."""
    if not user_meta:
        return ""
    parts = []
    # 4.1.0: 사업명/프로젝트 코드는 문서를 구분하는 가장 큰 단위라 맨 앞에 둔다(머리말이 HEADER_MAX로
    # 잘릴 때도 뒤쪽 문서명부터 잘리고 이 둘은 남는다). "사업:"(사업유형)과 헷갈리지 않게 "사업명:"/"코드:".
    if "project_name" in user_meta:
        parts.append(f"사업명: {_clip(user_meta['project_name'], HEADER_PROJECT_NAME_MAX)}")
    if "project_code" in user_meta:
        parts.append(f"코드: {_clip(user_meta['project_code'], HEADER_VALUE_MAX)}")
    if "doc_type" in user_meta:
        parts.append(f"유형: {_clip(user_meta['doc_type'], HEADER_VALUE_MAX)}")
    if "biz_type" in user_meta:
        parts.append(f"사업: {_clip(user_meta['biz_type'], HEADER_VALUE_MAX)}")
    if doc_date:
        parts.append(f"날짜: {doc_date}")
    if "doc_version" in user_meta:
        parts.append(f"버전: {_clip(user_meta['doc_version'], HEADER_VALUE_MAX)}")
    if "tags" in user_meta:
        parts.append(f"태그: {_clip(', '.join(user_meta['tags']), HEADER_TAGS_MAX)}")
    parts.append(f"문서: {_clip(title, HEADER_TITLE_MAX)}")
    return "[" + _clip(" | ".join(parts), HEADER_MAX - 2) + "]"


def _make_doc_context(user_meta: dict, title: str, file_hash: str, fallback_date: str) -> dict:
    """문서 하나의 모든 청크(텍스트/이미지)에 공통으로 적용할 추가 metadata와 머리말."""
    metadata = dict(user_meta)
    metadata["file_hash"] = file_hash
    metadata["registered_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if "doc_date" not in metadata and fallback_date:
        metadata["doc_date"] = fallback_date
    return {
        "metadata": metadata,
        "header": build_header(user_meta, metadata.get("doc_date", ""), normalize_source(title)),
    }


def file_doc_context(path: Path, doc_meta: dict | None = None) -> dict:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    try:
        modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        modified = ""
    return _make_doc_context(normalize_doc_meta(doc_meta), path.name, digest.hexdigest(), modified)


def text_doc_context(title: str, text: str, doc_meta: dict | None = None) -> dict:
    return _make_doc_context(
        normalize_doc_meta(doc_meta), title, hashlib.sha256(text.encode("utf-8")).hexdigest(),
        datetime.now().strftime("%Y-%m-%d"),
    )


def normalize_source(value: str) -> str:
    """macOS(APFS/HFS+)는 한글 등 조합 가능한 유니코드를 NFD(분해형)로 반환하는 경우가 많은데,
    Windows/일반적으로 타이핑되는 문자열은 NFC(조합형)이다. 같은 파일이라도 등록한 OS에 따라
    source/title 문자열의 바이트가 달라질 수 있고, 이러면 qdrant_view_image/삭제처럼 source를
    정확히 일치시켜야 하는 조회가 조용히 실패한다 (겉보기엔 완전히 같은 문자열인데도).
    Qdrant에 쓰거나 Qdrant에서 조회할 때 쓰는 source/title은 항상 이 함수로 NFC 통일한다."""
    return unicodedata.normalize("NFC", value)


async def register_text_chunks_raw(
    sessions: list[tuple[ClientSession, str]], source: str, title: str, text: str, progress_callback=None,
    doc_context: dict | None = None,
) -> list[tuple[str, dict]]:
    """source/title을 직접 지정해서 텍스트를 등록 (파일이 아니라 붙여넣은 텍스트 등에도 재사용).
    sessions: [(session, store_tool), ...] - 체크된 저장 대상 전부(개인/공용)에 동일한 내용을 저장.
    반환값은 그 중 한 대상(보통 첫 번째, 즉 개인)의 저장 성공 목록을 대표로 사용 (덤프 파일용)."""
    if not text.strip():
        return []
    source = normalize_source(source)
    title = normalize_source(title)
    extra = doc_context["metadata"] if doc_context else {}
    header = doc_context["header"] if doc_context else ""
    prefix = f"{header}\n" if header else ""
    chunks = chunk_text(text, size=HEADER_CHUNK_LIMIT - len(prefix) if prefix else CHUNK_SIZE)
    records = [
        (prefix + chunk, {**extra, "source": source, "title": title, "type": "text", "chunk_index": idx})
        for idx, chunk in enumerate(chunks)
    ]
    result: list[tuple[str, dict]] = []
    for session, store_tool in sessions:
        stored = await _store_in_batches(session, records, store_tool, TEXT_BATCH_SIZE, progress_callback, "저장")
        if not result:
            result = stored
        _concept_collect(store_tool, source, prefix, stored)
    return result


# ---------------------------------------------------------------
# 4.8.0: 온톨로지 사용(개념 분류) - 등록이 끝난 텍스트 청크를 메모리에 모으는 곳과 게이트웨이 개념 도구 호출.
# 기능이 꺼져 있으면 CONCEPT_CHUNK_SINK는 기본값 None이라 _concept_collect는 아무것도 하지 않는다(네트워크 없음).
# ---------------------------------------------------------------
CONCEPT_CHUNK_SINK: contextvars.ContextVar = contextvars.ContextVar("register_concept_chunk_sink", default=None)
CONCEPT_MAX_CHUNKS_PER_FILE = 300  # 설계 8.5: 파일당 텍스트 청크 300개까지만 분류(넘으면 앞 300개, '일부 분류')


def _concept_collect(store_tool: str, source: str, prefix: str, stored: list) -> None:
    """저장에 성공한 텍스트 청크를 sink[(store_tool, source)][chunk_index] = 본문(머리말 제외)으로 모은다.
    sink(dict)는 gui.py가 온톨로지 사용을 켠 경우에만 등록 실행마다 새로 만들어 넣는다. 본문은 메모리에만 둔다."""
    sink = CONCEPT_CHUNK_SINK.get()
    if sink is None:
        return
    try:
        chunks = sink.setdefault((store_tool, source), {})
        for info, metadata in stored or ():
            idx = metadata.get("chunk_index") if isinstance(metadata, dict) else None
            if not isinstance(idx, int) or idx in chunks:
                continue
            if len(chunks) >= CONCEPT_MAX_CHUNKS_PER_FILE:
                sink.setdefault("_truncated", set()).add((store_tool, source))
                break
            text = str(info)
            chunks[idx] = text[len(prefix):] if prefix and text.startswith(prefix) else text
    except Exception:  # noqa: BLE001 - 모으기 실패가 등록을 막지 않게
        pass


CONCEPT_STORE_URLS = {"mine": "MCP_URL", "shared": "MCP_URL_SHARED", "proposal": "MCP_URL_PROPOSAL"}
CONCEPT_TOOL_TIMEOUT = 60  # 초 - 어휘 조회·태그 전송 한 번(연결·초기화 포함)의 상한


class ConceptToolError(Exception):
    """게이트웨이 개념 도구 호출 실패. kind: not_configured / unknown_tool / tool_error / bad_response / network /
    timeout. 문구에는 키를 넣지 않는다(mask_secrets) - 호출하는 쪽(concept_sync)은 kind만 화면·로그에 쓴다."""

    def __init__(self, kind: str, message: str = ""):
        super().__init__(kind)
        self.kind = kind
        self.message = mask_secrets(message or "")[:300]


async def _call_concept_tool_async(url: str, tool: str, args: dict):
    # 다른 게이트웨이 도구(qdrant_list_projects 등)와 같은 방식: 저장소 키 URL로 세션을 열고 call_tool
    async with streamablehttp_client(url) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool, args)


_CONCEPT_TOOL_NOT_LISTED = object()  # 4.9.0: tools/list에 그 도구가 없음(예외 대신 값으로 - 작업 그룹이 예외를 감싸지 않게)
_CONCEPT_LIST_MAX_PAGES = 5


async def _call_concept_tool_listed_async(url: str, tool: str, args: dict):
    """4.9.0: 같은 세션에서 tools/list로 그 도구가 있는지 먼저 보고, 있을 때만 부른다(구버전 서버 판단을 오류 문구에
    의존하지 않게). 없으면 _CONCEPT_TOOL_NOT_LISTED."""
    async with streamablehttp_client(url) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            cursor, found = None, False
            for _ in range(_CONCEPT_LIST_MAX_PAGES):
                listed = await (session.list_tools(cursor) if cursor else session.list_tools())
                if any(getattr(t, "name", None) == tool for t in (getattr(listed, "tools", None) or ())):
                    found = True
                    break
                cursor = getattr(listed, "nextCursor", None) or getattr(listed, "next_cursor", None)
                if not cursor:
                    break
            if not found:
                return _CONCEPT_TOOL_NOT_LISTED
            return await session.call_tool(tool, args)


def call_concept_tool(store: str, tool: str, args: dict, timeout: float = CONCEPT_TOOL_TIMEOUT,
                      require_listed: bool = False) -> dict:
    """4.8.0: 개념 도구(qdrant_concept_vocabulary / qdrant_concept_tag)를 store("mine"/"shared"/"proposal")의 저장소
    키 URL로 부르고 응답 dict를 돌려준다. 작업 스레드(이벤트 루프가 없는 스레드)에서만 부른다. 실패는 ConceptToolError.
    "Unknown tool"(4.27.x 이하 게이트웨이)은 kind="unknown_tool".
    4.9.0: require_listed=True면 tools/list에 도구가 없을 때도 kind="unknown_tool"(qdrant_concept_optin)."""
    url = globals().get(CONCEPT_STORE_URLS.get(store, ""), "") or ""
    if _is_placeholder_url(url):
        raise ConceptToolError("not_configured")
    try:
        coro = _call_concept_tool_listed_async(url, tool, args) if require_listed else \
            _call_concept_tool_async(url, tool, args)
        result = asyncio.run(asyncio.wait_for(coro, timeout))
    except (asyncio.TimeoutError, TimeoutError) as e:
        raise ConceptToolError("timeout") from e
    except Exception as e:  # noqa: BLE001 - 연결 실패(ExceptionGroup 포함)
        text = describe_exception(e)
        raise ConceptToolError("unknown_tool" if "Unknown tool" in text else "network", text) from e
    if result is _CONCEPT_TOOL_NOT_LISTED:
        raise ConceptToolError("unknown_tool")
    return _concept_tool_data(result)


def _concept_tool_data(result) -> dict:
    """도구 응답 -> dict. 도구 오류·dict가 아닌 응답은 ConceptToolError."""
    if _is_tool_error(result):
        message = "\n".join(block.text for block in result.content if hasattr(block, "text")) or str(result)
        raise ConceptToolError("unknown_tool" if "Unknown tool" in message else "tool_error", message)
    data = _structured_content(result)
    if isinstance(data, dict) and isinstance(data.get("result"), dict) and len(data) == 1:
        data = data["result"]  # FastMCP가 dict 반환을 {"result": {...}}로 감싸는 경우
    if not isinstance(data, dict):
        data = None
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    data = json.loads(block.text)
                    break
                except Exception:  # noqa: BLE001
                    pass
    if not isinstance(data, dict):
        raise ConceptToolError("bad_response")
    return data


class ConceptToolSession:
    """4.10.0: 열려 있는 MCP 세션 하나로 도구를 여러 번 부른다(ingest_status - 조회할 때마다 세션을 새로 열지 않게)."""

    def __init__(self, session: ClientSession):
        self._session = session

    async def list_tool_names(self) -> set[str]:
        names, cursor = set(), None
        for _ in range(_CONCEPT_LIST_MAX_PAGES):
            listed = await (self._session.list_tools(cursor) if cursor else self._session.list_tools())
            names.update(t.name for t in (getattr(listed, "tools", None) or ()))
            cursor = getattr(listed, "nextCursor", None) or getattr(listed, "next_cursor", None)
            if not cursor:
                break
        return names

    async def call(self, tool: str, args: dict) -> dict:
        return _concept_tool_data(await self._session.call_tool(tool, args))


@asynccontextmanager
async def open_concept_session(store: str, timeout: float):
    """4.10.0: store("mine"/"shared"/"proposal")의 저장소 키 URL로 세션을 열어 ConceptToolSession을 준다."""
    url = globals().get(CONCEPT_STORE_URLS.get(store, ""), "") or ""
    if _is_placeholder_url(url):
        raise ConceptToolError("not_configured")
    async with streamablehttp_client(url) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout)
            yield ConceptToolSession(session)


async def register_text_chunks(
    sessions: list[tuple[ClientSession, str]], path: Path, text: str, progress_callback=None,
    doc_context: dict | None = None,
) -> list[tuple[str, dict]]:
    """Qdrant에 실제로 보낸 (information, metadata) 목록을 그대로 반환 (덤프 파일 작성에 재사용)."""
    return await register_text_chunks_raw(sessions, str(path), path.name, text, progress_callback, doc_context)


async def register_images(
    sessions: list[tuple[ClientSession, str]], path: Path, images_meta: list[dict], progress_callback=None,
    doc_context: dict | None = None,
) -> list[tuple[str, dict]]:
    """Qdrant에 실제로 보낸 (information, metadata) 목록을 그대로 반환 (덤프 파일 작성에 재사용)."""
    source = normalize_source(str(path))
    title = normalize_source(path.name)
    records = []
    for meta in images_meta:
        if meta["page"] is not None:
            parts = [f"[{path.name} {meta['page']}페이지에 포함된 이미지]"]
        else:
            parts = [f"[{path.name} 이미지]"]
        if meta["caption"]:
            parts.append(f"설명: {meta['caption']}")
        if meta.get("caption_ko"):
            parts.append(f"설명(한글): {meta['caption_ko']}")
        if meta["ocr_text"]:
            parts.append(f"이미지 내 텍스트(OCR): {meta['ocr_text']}")
        if not meta["caption"] and not meta["ocr_text"]:
            parts.append("(캡션/OCR 텍스트 없음, 이미지 파일로만 저장됨)")
        if doc_context and doc_context["header"]:
            parts.insert(0, doc_context["header"])
        info = "\n".join(parts)

        metadata = {
            **(doc_context["metadata"] if doc_context else {}),
            "source": source, "title": title,
            "type": "image", "page": meta["page"],
            "image_index": meta["image_index"],
            "image_path": meta["image_path"],
            "caption": meta["caption"],
            "caption_ko": meta.get("caption_ko", ""),
        }
        if STORE_IMAGE_BASE64:
            img_b64 = encode_image_base64(Path(meta["image_path"]))
            if img_b64:
                metadata["image_base64"] = img_b64

        records.append((info, metadata))

    result: list[tuple[str, dict]] = []
    for session, store_tool in sessions:
        stored = await _store_in_batches(session, records, store_tool, IMAGE_BATCH_SIZE, progress_callback, "이미지 저장")
        if not result:
            result = stored
    return result


# 4.11.0: 등록 기록(extracted_text/*.txt) 머리말. 둘째 줄은 이 PC에서 그 문서를 실제로 저장한 저장소 종류("mine"/"shared"/
# "proposal"만 - 저장소 이름·주소 아님). 4.10.0까지의 기록에는 둘째 줄이 없다(구분 불명).
DUMP_SOURCE_RE = re.compile(r"=== 원본: (.+) ===")
# "none"은 저장했다가 모두 지운 문서(4.10.0까지의 구분 불명 기록과 다름).
DUMP_STORES_RE = re.compile(r"=== 저장소: (none|(?:mine|shared|proposal)(?:,(?:mine|shared|proposal))*) ===")
_DUMP_STORE_CODES = {"qdrant_store_mine": "mine", "qdrant-store": "shared", "qdrant_store_proposal": "proposal"}


def read_dump_header(path: Path) -> tuple[str, frozenset[str]] | None:
    """등록 기록 파일 -> (원본 표기, 저장소 종류). 저장소 줄이 없으면 빈 집합, 모두 지웠으면 {"none"}, 기록 형식이 아니면 None."""
    try:
        with open(path, encoding="utf-8") as f:
            source = DUMP_SOURCE_RE.fullmatch(f.readline(5000).rstrip("\r\n"))
            stores = DUMP_STORES_RE.fullmatch(f.readline(200).rstrip("\r\n"))
    except (OSError, UnicodeDecodeError):
        return None
    if source is None:
        return None
    return source.group(1), frozenset(stores.group(1).split(",")) if stores else frozenset()


def write_extraction_dump_raw(dump_name: str, source_label: str,
                               text_records: list[tuple[str, dict]], image_records: list[tuple[str, dict]],
                               by_store: dict | None = None):
    """dump_name(파일명으로 안전한 문자열)/source_label(원본 표기)을 직접 지정해서 덤프 파일 작성.
    by_store: 저장 툴별 저장 수(없으면 지금 처리 중인 파일의 기록) - 실제로 저장된 저장소만 머리말에 남긴다."""
    if not text_records and not image_records:
        return
    EXTRACTED_TEXT_DIR.mkdir(parents=True, exist_ok=True)
    dump_path = EXTRACTED_TEXT_DIR / f"{dump_name}.txt"
    source_label = " ".join(str(source_label).splitlines())  # 머리말이 줄바꿈으로 깨지거나 둘째 줄이 꾸며지지 않게
    if by_store is None:
        by_store = (_STORED_COUNTER.get() or {}).get("by_store") or {}
    stores = {_DUMP_STORE_CODES[tool] for tool, n in by_store.items() if n and tool in _DUMP_STORE_CODES}
    previous = read_dump_header(dump_path)
    if previous is not None and previous[0] == source_label:
        stores |= previous[1]  # 같은 문서를 다른 저장소에 이어서 등록한 경우 앞 기록도 유지
        if len(stores) > 1:
            stores.discard("none")
    lines = [f"=== 원본: {source_label} ==="]
    if stores:
        lines.append(f"=== 저장소: {','.join(sorted(stores))} ===")
    lines.append("")

    lines.append(f"--- 텍스트 청크 (총 {len(text_records)}개) ---")
    for chunk, metadata in text_records:
        lines.append(f"[청크 {metadata['chunk_index']}]")
        lines.append(chunk)
        lines.append("")

    lines.append(f"--- 이미지 (총 {len(image_records)}개) ---")
    for info, metadata in image_records:
        page = metadata["page"]
        loc = f"page={page}, index={metadata['image_index']}" if page is not None else f"index={metadata['image_index']}"
        lines.append(f"[이미지: {loc}] {metadata['image_path']}")
        lines.append(info)
        lines.append("")

    dump_path.write_text("\n".join(lines), encoding="utf-8")


def _forget_dump_store(source: str, store: str) -> None:
    """저장소에서 문서(source 전체)를 지운 뒤, 등록 기록 머리말에서 그 저장소를 뺀다(본문은 그대로). 실패해도 삭제 결과에는
    영향이 없고 기록만 예전대로 남는다."""
    try:
        paths = list(EXTRACTED_TEXT_DIR.glob("*.txt"))
    except OSError:
        return
    for path in paths:
        header = read_dump_header(path)
        if header is None or store not in header[1] or normalize_source(header[0]) != normalize_source(source):
            continue
        tmp = path.with_name(path.name + ".tmp")
        try:
            first, _old, body = path.read_text(encoding="utf-8").split("\n", 2)
            left = ",".join(sorted(header[1] - {store})) or "none"
            tmp.write_text(f"{first}\n=== 저장소: {left} ===\n{body}", encoding="utf-8")
            os.replace(tmp, path)
        except (OSError, ValueError):
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            _log.warning("등록 기록의 저장소 표시를 고치지 못함")


def write_extraction_dump(path: Path, text_records: list[tuple[str, dict]], image_records: list[tuple[str, dict]]):
    """이 파일에서 실제로 Qdrant에 등록된 내용을 사람이 읽기 좋은 텍스트 파일로 남긴다."""
    write_extraction_dump_raw(path.stem, str(path), text_records, image_records)


# 텍스트와 이미지를 함께 뽑아내는 포맷들 (이미지가 있으면 OCR+캡션까지 처리)
TEXT_AND_IMAGE_PROCESSORS = {
    ".pdf": process_pdf,
    ".pptx": process_pptx,
    ".ppt": process_ppt,
    ".xlsx": process_xlsx,
    ".hwpx": process_hwpx,
}


# 자동 재전송 중이면 "재시도 1/2" 같은 표시(완료 로그 머리에 붙임)
_RETRY_LABEL: contextvars.ContextVar = contextvars.ContextVar("register_retry_label", default="")


def _print_file_done(path: Path, detail: str):
    """파일 하나의 저장이 끝났을 때. 어떤 저장소에 한 항목도 저장하지 못했으면(서버가 모두 거부) 실패로 올리고, 일부 항목만
    실패했으면 "일부 실패"로 표시한다(일부 저장된 파일은 중복 위험 때문에 자동 재전송하지 않음)."""
    counter = _STORED_COUNTER.get() or {}
    failed = counter.get("failed_items") or {}
    by_store = counter.get("by_store") or {}
    empty = [tool for tool, n in failed.items() if n and not by_store.get(tool)]
    if empty:
        reasons = "; ".join(f"{_target_label(t)}: {mask_secrets((counter.get('last_error') or {}).get(t, ''))[:150]}"
                            for t in empty)
        raise StoreFailed(f"저장소가 저장 요청을 모두 거부함 ({reasons})")
    label = _RETRY_LABEL.get()
    if any(failed.values()):
        print(f"등록 완료(일부 실패{', ' + label if label else ''}): {path.name} ({detail})")
        print(f"[안내] {path.name}: 일부 항목만 저장되어 자동 재전송하지 않습니다(다시 보내면 저장된 부분이 중복됨). "
              "필요하면 '벡터저장소 파일 단위삭제'로 지운 뒤 다시 등록하세요.")
        counter["partial_items"] = True
        return
    print(f"등록 완료{f'({label})' if label else ''}: {path.name} ({detail})")


def _note_unstored(path: Path, ext: str):
    """4.5.0(QA M5): 등록되지 않는 내용이 있으면 표시하고 안내(원본 휴지통 이동에서 원본을 남김)."""
    try:
        reasons = unstored_content(path, ext)
    except Exception as e:  # noqa: BLE001 - 확인하지 못하면 남기는 쪽으로
        reasons = [f"확인 실패({type(e).__name__})"]
    counter = _STORED_COUNTER.get()
    if counter is not None and counter.get("unstored_content"):
        reasons.insert(0, counter["unstored_content"])
    if reasons:
        _mark_file("unstored_content", ", ".join(dict.fromkeys(reasons)))
        print(f"[안내] {path.name}: 문서 안에 등록되지 않은 내용({', '.join(dict.fromkeys(reasons))})이 있어 "
              "원본 휴지통 이동을 켰어도 원본을 남깁니다.")


async def register_file(
    sessions: list[tuple[ClientSession, str]], path: Path, progress_callback=None, doc_meta: dict | None = None,
):
    ext = path.suffix.lower()

    try:
        zero_byte = path.stat().st_size == 0
    except OSError:
        zero_byte = False
    if zero_byte:
        _mark_file("skip_reason", "empty")  # 4.5.0: 0바이트 파일(형식과 무관하게 정말 비어 있음)
        print(f"건너뜀(빈 파일): {path.name}")
        return

    if ext in TEXT_AND_IMAGE_PROCESSORS:
        text, images_meta = TEXT_AND_IMAGE_PROCESSORS[ext](path, progress_callback=progress_callback)
        _note_unstored(path, ext)
        if not text.strip() and not images_meta:
            # 4.5.0: 저장할 것이 없음 - "등록 완료(0청크)"로 성공처럼 보이지 않게
            if (_STORED_COUNTER.get() or {}).get("read_failed"):
                raise FileReadFailed(f"{path.name}: 읽기·변환 실패(저장할 내용 없음)")
            _mark_file("no_text")
            hint = " - 스캔(그림) 문서라면 '이미지 처리'를 켜고 다시 등록하세요" if not PROCESS_IMAGES else ""
            print(f"건너뜀(저장할 글자·그림 없음): {path.name}")
            print(f"[안내] {path.name}: 저장할 글자·그림이 없어 원본 휴지통 이동을 켰어도 이 파일은 남깁니다{hint}.")
            return
        # 해시는 실제로 저장할 내용이 있을 때만 계산한다
        doc_context = file_doc_context(path, doc_meta) if text.strip() or images_meta else None
        text_records = await register_text_chunks(sessions, path, text, progress_callback, doc_context)
        image_records = (
            await register_images(sessions, path, images_meta, progress_callback, doc_context)
            if images_meta else []
        )
        write_extraction_dump(path, text_records, image_records)
        _print_file_done(path, f"텍스트 {len(text_records)}청크, 이미지 {len(image_records)}개")
        return

    if ext in IMAGE_EXTS:
        if not PROCESS_IMAGES:
            _mark_file("skip_reason", "image_processing_off")
            print(f"건너뜀(이미지 처리 꺼짐): {path.name}")
            return
        _raise_if_stopped()
        ocr_text = ocr_image(path)
        _raise_if_stopped()
        caption = caption_image(path)
        _raise_if_stopped()
        caption_ko = translate_to_korean(caption) if caption and TRANSLATE_CAPTION else ""
        meta = [{
            "page": None, "image_index": 1, "image_path": str(path),
            "ocr_text": ocr_text, "caption": caption, "caption_ko": caption_ko,
        }]
        doc_context = file_doc_context(path, doc_meta)
        image_records = await register_images(sessions, path, meta, progress_callback, doc_context)
        # 4.5.0(QA M2): 그림 파일을 직접 등록했는데 그림 자체(base64)가 저장소에 들어가지 않았거나 설명·OCR 글자가 없으면
        # 저장소 기록은 원본 경로만 가리킨다 - 원본이 유일한 사본이라 휴지통 이동에서 남긴다.
        rec_meta = image_records[0][1] if image_records else {}
        if not rec_meta.get("image_base64"):
            _mark_file("original_only", "그림 자체(base64)가 저장되지 않음")
        elif not (caption or ocr_text):
            _mark_file("original_only", "설명·OCR 글자 없이 그림만 저장됨")
        write_extraction_dump(path, [], image_records)
        _print_file_done(path, f"이미지 {len(image_records)}개")
        return

    text = read_text_only(path)
    if ext in TEXT_ONLY_EXTS:
        _note_unstored(path, ext)
    if not text.strip():
        counter = _STORED_COUNTER.get() or {}
        if counter.get("read_failed"):
            raise FileReadFailed(f"{path.name}: 읽기 실패")
        if counter.get("skip_reason") == "unsupported":
            print(f"건너뜀(지원하지 않는 형식): {path.name}")
            print(f"[안내] {path.name}: 저장소에 아무것도 들어가지 않아 원본 휴지통 이동을 켰어도 이 파일은 남깁니다.")
            return
        if ext in PLAIN_TEXT_EXTS:
            _mark_file("skip_reason", "empty")  # 일반 텍스트인데 정말 비어 있음
            print(f"건너뜀(내용 없음): {path.name}")
            return
        # 4.5.0(QA H2): docx·hwp·html 등에서 글자를 하나도 뽑지 못함(그림·표만 있는 문서 등) - 내용이 없다고 단정하지 않는다
        _mark_file("no_text")
        print(f"건너뜀(저장할 글자·그림 없음): {path.name}")
        print(f"[안내] {path.name}: 글자를 뽑지 못해(그림만 있는 문서 등) 원본 휴지통 이동을 켰어도 이 파일은 남깁니다.")
        return
    doc_context = file_doc_context(path, doc_meta)
    text_records = await register_text_chunks(sessions, path, text, progress_callback, doc_context)
    write_extraction_dump(path, text_records, [])
    _print_file_done(path, f"텍스트 {len(text_records)}청크")


def collect_target_files(targets: list[Path], verbose: bool = True) -> list[Path]:
    """파일/폴더가 섞인 경로 목록 -> 실제 파일 목록(폴더는 그 아래 모든 파일). register_targets와 4.5.0 [실패 파일 다시
    시도](세션 연결 단계에서 중단돼 파일 목록을 만들기 전에 끝난 경우)가 같은 기준을 쓰게 따로 뺐다."""
    files = []
    for target in targets:
        if not target.exists():
            if verbose:
                print(f"경로가 존재하지 않습니다: {target}")
            continue
        if target.is_dir():
            sub_files = [f for f in target.rglob("*") if f.is_file()]
            if verbose:
                print(f"{target} 안 {len(sub_files)}개 파일 발견")
            files.extend(sub_files)
        else:
            files.append(target)
    return files


async def register_targets(
    sessions: list[tuple[ClientSession, str]], targets: list[Path], progress_callback=None, stop_event=None,
    doc_meta: dict | None = None, outcomes: list | None = None, run_report: dict | None = None,
):
    """파일/폴더가 섞인 경로 목록을 받아 실제 파일 목록으로 펼친 뒤 등록.
    run_report(4.5.0): 주면 ["files"]에 이번에 모은 파일 목록을 남긴다(등록 후 원본 휴지통 이동이 "처리한 파일"만 옮기게).
    stop_event(threading.Event)가 set되면 멈춘다. 4.2.0부터는 파일 경계뿐 아니라 파일 안(읽기/변환/OCR의
    페이지·이미지 단위, 묶음 전송 사이, 재시도 대기)에서도 멈춘다(협조적 취소 - 위 "업로드 중지" 설명 참고).
    중지 때문에 남은 작업을 두고 끝났으면 True를 돌려준다. 중지하면 파일별 결과를 로그로 남긴다(transfer_status가 해석):
      "중지됨(일부만 저장): <파일> (저장된 항목 N개)" / "중지됨(저장 안 됨): <파일>" / "시작 안 함(중지): <파일>"
    """
    files = collect_target_files(targets)

    if run_report is not None:
        run_report["files"] = list(files)
    if not files:
        print("등록할 파일이 없습니다.")
        return

    total = len(files)
    failed_files: list[str] = []
    print(f"총 {total}개 파일 등록 시작...")
    token = _STOP_EVENT.set(stop_event)
    try:
        for i, f in enumerate(files):
            if stop_event is not None and stop_event.is_set():
                _report_stopped(files, i, None, total)
                return True
            stopped_here = await _register_one_file(sessions, f, i, total, progress_callback, doc_meta, failed_files,
                                                    outcomes=outcomes)
            if stopped_here is not None:
                _report_stopped(files, i, stopped_here, total)
                return True
    finally:
        _STOP_EVENT.reset(token)

    if failed_files:
        print(f"[안내] {total}개 중 {len(failed_files)}개 파일 등록 실패(건너뜀): {', '.join(failed_files)}")


# 중지 시 "시작 안 함" 파일 이름을 이 개수까지만 로그에 한 줄씩 남긴다(나머지는 개수만)
STOPPED_LIST_MAX = 200


def _report_stopped(files: list[Path], index: int, stored_in_current: int | None, total: int):
    """중지 결과 로그. index = 중지된 파일 위치(stored_in_current가 None이면 그 파일은 시작 전)."""
    first_unstarted = index
    if stored_in_current is not None:
        name = files[index].name
        if stored_in_current > 0:
            print(f"중지됨(일부만 저장): {name} (저장된 항목 {stored_in_current}개)")
        else:
            print(f"중지됨(저장 안 됨): {name}")
        first_unstarted = index + 1
    rest = files[first_unstarted:]
    for f in rest[:STOPPED_LIST_MAX]:
        print(f"시작 안 함(중지): {f.name}")
    if len(rest) > STOPPED_LIST_MAX:
        print(f"[안내] 시작 안 함 파일 {len(rest) - STOPPED_LIST_MAX}개는 목록 생략")
    print(f"[안내] 사용자 요청으로 등록을 중단했습니다 (전체 {total}개 중 {index}개 처리 후 중지, "
          f"시작 안 함 {len(rest)}개).")
    if stored_in_current:
        print("[안내] 일부만 저장된 파일은 다시 등록하면 이미 저장된 부분이 한 번 더 저장(중복)됩니다. 깨끗하게 "
              "다시 올리려면 '벡터저장소 파일 단위삭제'로 그 파일을 지운 뒤 등록하세요(이 경우 같은 파일을 예전에 "
              "등록해 둔 내용도 함께 지워집니다).")


# ---------------------------------------------------------------
# 4.3.0: 실패 파일 자동 재전송(최대 2회). 아무것도 저장되지 않은 저장소에만 다시 보낸다.
# ---------------------------------------------------------------
AUTO_RETRY_DELAYS = (3, 10)  # 1차·2차 재전송 전 대기(초) - 업로드 중지(Event)로 즉시 깨어남

RETRY = "retry"
OK_RESULT = "ok"
NO_RETRY_PARTIAL = "partial"
NO_RETRY_UNCERTAIN = "uncertain"
NO_RETRY_PERMANENT = "permanent"


def classify_outcome(outcome: dict) -> tuple[str, list[str], str]:
    """파일 결과 -> (판정, 다시 보낼 저장소 툴 목록, 안내 문구).
    - 성공: 오류 없음 + 실패 항목 없음
    - 영구 오류(형식·암호·손상·파일 없음·401 등): 재전송 안 함
    - 저장소별로: 불확실(응답 유실·시간 초과로 끝난 저장 호출) -> 재전송 안 함 / 일부 저장(저장 수 > 0) -> 재전송 안 함 /
      저장 0 -> 그 저장소만 재전송. 저장이 다 끝난 저장소에는 다시 보내지 않는다."""
    counter = outcome.get("counter") or {}
    error = outcome.get("error")
    failed = counter.get("failed_items") or {}
    by_store = counter.get("by_store") or {}
    uncertain = counter.get("uncertain") or set()
    if outcome.get("stopped"):
        return NO_RETRY_PARTIAL, [], "중지됨"
    if error is None and not any(failed.values()):
        return OK_RESULT, [], ""
    if error is not None and not is_transient_error(error):
        return NO_RETRY_PERMANENT, [], describe_exception(error)
    retry_tools, notes = [], []
    kinds = counter.get("error_kinds") or {}
    permanent_only = True
    for tool in outcome.get("tools") or []:
        stored, failed_n = by_store.get(tool, 0), failed.get(tool, 0)
        tool_kinds = kinds.get(tool) or set()
        if tool in uncertain or "uncertain" in tool_kinds:
            permanent_only = False
            notes.append(f"{_target_label(tool)}: 저장 여부 불확실(응답 유실·시간 초과 - 서버가 늦게 저장했을 수 있음)")
        elif stored == 0 and (failed_n or error is not None) and "permanent" in tool_kinds:
            notes.append(f"{_target_label(tool)}: 다시 보내도 해결되지 않는 오류(권한·입력값)")
        elif stored == 0 and (failed_n or error is not None) and "unclear" in tool_kinds:
            permanent_only = False
            notes.append(f"{_target_label(tool)}: 오류 원인이 분명하지 않아 다시 보내지 않음")
        elif stored > 0 and (failed_n or error is not None):
            permanent_only = False
            notes.append(f"{_target_label(tool)}: 일부만 저장됨({stored}개)")
        elif stored == 0 and (failed_n or error is not None):
            permanent_only = False
            retry_tools.append(tool)
        # stored > 0 이고 실패 없음: 이 저장소는 끝남
    if retry_tools:
        return RETRY, retry_tools, "; ".join(notes)
    if notes and permanent_only:
        return NO_RETRY_PERMANENT, [], "; ".join(notes)
    if any("불확실" in n or "분명하지 않아" in n for n in notes):
        return NO_RETRY_UNCERTAIN, [], "; ".join(notes)
    return NO_RETRY_PARTIAL, [], "; ".join(notes)


async def auto_retry_failed(
    outcomes: list[dict], store_targets: list[StoreTarget], doc_meta: dict | None, stop_event=None,
    open_sessions=None, delays=AUTO_RETRY_DELAYS, ok_paths: dict | None = None,
) -> tuple[bool, int, int]:
    """첫 번째 등록이 끝난 뒤 실패 파일을 자동으로 다시 보낸다. (중지됨, 재시도로 성공 수, 최종 실패 수).
    open_sessions(stack, targets) -> [(session, tool)] 은 시험에서 가짜 세션을 넣기 위한 것(기본: MCP 연결을 새로 엶 -
    첫 연결이 끊겨 실패한 경우에도 다시 시도할 수 있게)."""
    pending: list[tuple[Path, list[str]]] = []
    final_fail = 0
    for o in outcomes:
        kind, tools, note = classify_outcome(o)
        name = o["path"].name
        if kind == RETRY:
            pending.append((o["path"], tools))
            if note:
                print(f"[안내] {name}: {note} - 그 저장소에는 다시 보내지 않습니다(중복 방지).")
        elif kind == NO_RETRY_PERMANENT:
            final_fail += 1
            print(f"[안내] {name}: 다시 보내도 해결되지 않는 오류라 자동 재전송하지 않습니다 - {note}")
        elif kind in (NO_RETRY_PARTIAL, NO_RETRY_UNCERTAIN) and o.get("error") is not None:
            final_fail += 1
            print(f"[안내] {name}: 자동 재전송하지 않습니다(중복 저장 위험) - {note}. 필요하면 '벡터저장소 파일 단위삭제'로 "
                  "지운 뒤 다시 등록하세요.")
    if not pending:
        return False, 0, final_fail
    if open_sessions is None:
        open_sessions = _open_store_sessions
    rounds = len(delays)
    retried_ok = 0
    token = _STOP_EVENT.set(stop_event)
    try:
        for r, delay in enumerate(delays, start=1):
            if not pending:
                break
            label = f"재시도 {r}/{rounds}"
            print(f"[{label}] 실패한 파일 {len(pending)}개를 {delay}초 뒤 다시 보냅니다(아무것도 저장되지 않은 저장소에만).")
            if await _wait_retry_or_stop(delay):
                print(f"[안내] 사용자 요청으로 자동 재전송을 중단했습니다(남은 {len(pending)}개는 실패로 남음).")
                return True, retried_ok, final_fail + len(pending)
            tools_needed = {t for _p, tools in pending for t in tools}
            targets = [(t, url) for t, url in store_targets if t in tools_needed]
            next_pending: list[tuple[Path, list[str]]] = []
            async with AsyncExitStack() as stack:
                try:
                    sessions = await open_sessions(stack, targets)
                except Exception as e:  # 연결 자체가 안 됨 - 이번 회차는 모두 실패, 다음 회차에 다시
                    print(f"[{label}] 저장소에 연결하지 못했습니다: {describe_exception(e)}")
                    continue
                for idx, (path, tools) in enumerate(pending):
                    if _stop_requested():
                        print(f"[안내] 사용자 요청으로 자동 재전송을 중단했습니다.")
                        return True, retried_ok, final_fail + len(pending) - idx + len(next_pending)
                    print(f"[{label}] {path.name} → {', '.join(_target_label(t) for t in tools)}")
                    subset = [(sess, tool) for sess, tool in sessions if tool in tools]
                    result: list = []
                    stopped_here = await _register_one_file(subset, path, idx, len(pending), None, doc_meta, [],
                                                            outcomes=result, retry_label=label)
                    if stopped_here is not None:
                        print(f"[안내] 사용자 요청으로 자동 재전송을 중단했습니다.")
                        return True, retried_ok, final_fail + len(pending) - idx + len(next_pending)
                    kind, again, note = classify_outcome(result[0])
                    if kind == OK_RESULT:
                        retried_ok += 1
                        if ok_paths is not None:
                            # 4.5.0: 재시도로 성공한 파일 -> 그 결과 기록(원본 휴지통 이동 판정용)
                            ok_paths[path] = result[0].get("counter") or {}
                    elif kind == RETRY:
                        next_pending.append((path, again))
                    else:
                        final_fail += 1
                        print(f"[안내] {path.name}: 더 이상 자동 재전송하지 않습니다 - {note}")
            pending = next_pending
    finally:
        _STOP_EVENT.reset(token)
    final_fail += len(pending)
    for path, _tools in pending:
        print(f"[안내] 자동 재전송 후에도 실패: {path.name}")
    return False, retried_ok, final_fail


async def _open_store_sessions(stack: AsyncExitStack, targets: list[StoreTarget]):
    sessions = []
    for tool, url in targets:
        mcp_streams = await stack.enter_async_context(streamablehttp_client(url))
        read, write = mcp_streams[0], mcp_streams[1]
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        sessions.append((session, tool))
    return sessions


async def _register_one_file(sessions, f: Path, i: int, total: int, progress_callback, doc_meta, failed_files,
                             outcomes: list | None = None, retry_label: str = ""):
    """파일 하나 등록. 중지되면 그 파일에서 저장에 성공한 항목 수(0 이상)를, 아니면 None을 돌려준다.
    4.3.0: outcomes에 파일별 결과(저장소별 저장 수·실패 항목·불확실 여부·오류)를 남긴다(자동 재전송 판정용).
    retry_label이 있으면 자동 재전송 중(진행 이벤트는 보내지 않고 로그만 - 첫 번째 진행의 파일 번호와 섞이지 않게)."""
    def _unit_progress(unit_index, unit_total, unit_label, i=i, f=f, stored=None):
        # 읽기/변환/OCR 단계의 진행 보고 지점에서 중지를 확인한다. 전송("저장"/"이미지 저장") 보고는 동시
        # 저장 작업 안에서도 불리므로 여기서 멈추지 않는다(전송은 묶음 사이에서 따로 확인).
        if unit_label in _STOP_CHECK_LABELS:
            _raise_if_stopped()
        if progress_callback is None:
            return
        try:
            info = {
                "file_index": i + 1, "file_total": total, "file_name": f.name,
                "unit_index": unit_index, "unit_total": unit_total, "unit_label": unit_label,
            }
            if stored is not None:
                info["stored"] = stored  # 이 파일에서 저장에 성공한 항목 수(저장소 합계)
            progress_callback(info)
        except Exception:
            pass

    counter = {"stored": 0, "by_store": {}, "failed_items": {}, "uncertain": set(), "last_error": {}}
    counter_token = _STORED_COUNTER.set(counter)
    label_token = _RETRY_LABEL.set(retry_label)
    outcome = {"path": f, "counter": counter, "error": None, "tools": [tool for _s, tool in sessions]}
    if outcomes is not None:
        outcomes.append(outcome)
    if retry_label:
        progress_callback = None
    _unit_progress(0, 1, "")  # 파일 시작 - 결과 로그보다 먼저 파일 번호를 알려야 같은 이름 파일이 구분된다
    try:
        _raise_if_stopped()
        await register_file(sessions, f, progress_callback=_unit_progress, doc_meta=doc_meta)
    except RegistrationStopped:
        outcome["stopped"] = True
        return counter["stored"]
    except Exception as e:
        outcome["error"] = e
        if retry_label:
            print(f"[재시도 실패] {f.name} ({retry_label}): {describe_exception(e)}")
            _log.warning("자동 재전송 실패: %s: %s", f, describe_exception(e))
            return None
        # 실사용 보고(2026-09-19): 파일 하나에서 예외(예: MCP 세션 TaskGroup 오류)가
        # 나면 여기서 try/except 없이 그대로 위로 전파돼 register_targets 전체가
        # 멈추고, 아직 처리 안 한 나머지 파일들은 시도조차 안 되고 있었다(37개 중 3번째
        # 파일에서 멈춘 사례). 한 파일의 실패가 배치 전체를 막지 않도록 여기서 잡아
        # 기록만 하고 다음 파일로 계속 진행한다.
        detail = describe_exception(e)
        if is_cloud_only(f):
            detail = f"파일을 읽지 못했습니다(클라우드에만 있고 이 PC에 내려받지 않은 파일): {detail}"
        print(f"[오류] {f.name} 등록 실패, 건너뛰고 계속 진행합니다: {detail}")
        _log.exception("파일 등록 실패: %s", f)  # app.log에 전체 traceback까지 남김
        failed_files.append(f.name)
        _unit_progress(1, 1, "", stored=counter["stored"])
        return None
    finally:
        _STORED_COUNTER.reset(counter_token)
        _RETRY_LABEL.reset(label_token)
    _unit_progress(1, 1, "완료", stored=counter["stored"])  # 세부 진행률을 못 받는 포맷(.doc/.txt 등)도 파일 완료 시 확실히 갱신
    return None


# 읽기/변환/OCR 단계 진행 보고(이 지점에서 중지 확인)
_STOP_CHECK_LABELS = {"페이지", "슬라이드", "시트", "이미지"}


async def main(*args, **kwargs):
    """_run_main을 이미지 크기 기준을 시작 시점 값으로 고정한 채 실행한다(파라미터는 _run_main과 같음)."""
    token = _MIN_PERCENT_SNAPSHOT.set(IMAGE_MIN_PAGE_PERCENT)
    try:
        return await _run_main(*args, **kwargs)
    finally:
        _MIN_PERCENT_SNAPSHOT.reset(token)


async def _run_main(
    targets: Path | list[Path], progress_callback=None,
    personal: bool = True, shared: bool = False, proposal: bool = False,
    stop_event=None, doc_meta: dict | None = None, run_report: dict | None = None,
):
    """personal/shared/proposal: 각각 개인/공용/제안서 자료 저장소 등록 여부. 여러 개가
    True면 같은 내용을 그만큼 여러 곳에 저장. stop_event는 register_targets에 그대로
    전달됨(4.2.0: 파일 안에서도 멈추는 협조적 취소).
    run_report(4.5.0, 선택): 결과를 남길 dict - files(모은 파일 목록), outcomes(파일별 결과), retried_ok(재시도로
    성공한 파일 집합), stopped(중지 여부), completed(끝까지 정상 진행했으면 True - 예외로 중단되면 남지 않음).
    gui.py가 "등록 후 원본 휴지통 이동"을 할지·무엇을 옮길지 정하는 데 쓴다."""
    if isinstance(targets, Path):
        targets = [targets]

    store_targets = resolve_store_targets(personal, shared, proposal)
    if not store_targets:
        print("[안내] 저장할 대상이 선택되지 않았습니다 (모든 저장소 체크 해제됨).")
        return
    print(f"등록 대상: {store_targets_label(store_targets)}")
    doc_meta = normalize_doc_meta(doc_meta)
    print(f"적용 메타: {describe_doc_meta(doc_meta)}")

    if not PROCESS_IMAGES:
        print("이미지 처리: config.json의 process_images=n 설정으로 꺼져 있음 (텍스트만 등록)")
    else:
        ocr_by_tesseract = image_model_settings(vision_models.ROLE_OCR).provider == "tesseract"
        if not OCR_LIB_AVAILABLE and ocr_by_tesseract:
            print("참고: pytesseract/Pillow가 없어 OCR 없이 이미지만 저장합니다. (pip install pytesseract pillow)")
        elif not OCR_AVAILABLE and ocr_by_tesseract:
            print(
                "참고: Tesseract 엔진을 찾을 수 없어 OCR 없이 진행합니다. "
                f"PATH에 없으면 config.json의 tesseract_cmd에 실제 설치 경로를 지정하세요. "
                f"(설정값: {CONFIG['tesseract_cmd']!r})"
            )

        print(f"이미지 크기 기준: {image_size_rule_label()}인 그림만 처리"
              + (" (문서에 배치된 크기 기준, 그림 파일 직접 등록은 항상 처리)" if current_min_page_percent() > 0 else ""))

        # 4.3.0: 설정된 이미지 처리 모델(글자 읽기 / 그림 설명)과 연결·설치 상태를 로그에 남긴다
        _IMAGE_MODEL_NOTICES.clear()
        try:
            for line in image_model_report_lines():
                print(line)
        except Exception as e:  # 상태 확인 실패가 등록 자체를 막지 않게
            print(f"참고: 이미지 처리 모델 상태를 확인하지 못했습니다({type(e).__name__})")

    if not SOFFICE_CMD:
        print("참고: LibreOffice가 없어 구버전 .ppt(및 antiword 없을 때 .doc)는 건너뜁니다.")

    outcomes: list[dict] = []
    retried_ok_paths: dict = {}
    if run_report is not None:
        # stores_missing(4.5.0, QA L6): 체크했지만 주소가 없어 건너뛴 저장소 - 그때는 원본을 하나도 옮기지 않는다
        used = {tool for tool, _url in store_targets}
        missing = [lb for flag, lb, tool in ((personal, "개인", "qdrant_store_mine"), (shared, "공용", "qdrant-store"),
                                             (proposal, "전략기획실", "qdrant_store_proposal")) if flag and tool not in used]
        run_report.update({"files": [], "outcomes": outcomes, "retried_ok": retried_ok_paths, "stopped": False,
                           "completed": False, "stores_missing": missing})
    async with AsyncExitStack() as stack:
        # mcp 버전에 따라 (read, write) 또는 (read, write, get_session_id)를 yield하므로 앞의 두 값만 쓴다
        sessions = await _open_store_sessions(stack, store_targets)
        stopped = await register_targets(
            sessions, targets, progress_callback=progress_callback, stop_event=stop_event, doc_meta=doc_meta,
            outcomes=outcomes, run_report=run_report,
        )
    # 4.3.0: 실패 파일 자동 재전송(아무것도 저장되지 않은 저장소에만, 최대 2회). 중지했으면 하지 않는다.
    if not stopped and any(classify_outcome(o)[0] != OK_RESULT for o in outcomes):
        stopped, retried_ok, final_fail = await auto_retry_failed(outcomes, store_targets, doc_meta, stop_event,
                                                                  ok_paths=retried_ok_paths)
        if retried_ok or final_fail:
            print(f"[안내] 자동 재전송 결과: 재시도로 성공 {retried_ok}개 · 최종 실패 {final_fail}개")

    if run_report is not None:
        run_report["stopped"] = bool(stopped)
        run_report["completed"] = True
    print("작업을 중지했습니다." if stopped else "모든 작업 완료.")
    print(f"추출된 이미지는 여기 저장됨: {IMAGES_DIR}")
    print(f"Qdrant에 등록된 내용(텍스트+이미지 설명)은 여기서 확인 가능: {EXTRACTED_TEXT_DIR}")


def _sanitize_filename(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    return name or "pasted_text"


async def register_pasted_text(
    title: str, text: str, progress_callback=None,
    personal: bool = True, shared: bool = False, proposal: bool = False,
    doc_meta: dict | None = None, stop_event=None,
) -> int:
    """탐색기 파일이 아니라 GUI에 직접 붙여넣은 텍스트를 Qdrant에 등록. 등록된 청크 수 반환.
    personal/shared/proposal: 각각 개인/공용/제안서 자료 저장소 등록 여부. 여러 개가 True면
    같은 내용을 그만큼 여러 곳에 저장. stop_event(4.2.0): 묶음 전송 사이·재시도 대기에서 중지."""
    title = title.strip() or datetime.now().strftime("붙여넣은 텍스트 %Y-%m-%d %H:%M:%S")
    source = f"(직접 입력) {title}"

    store_targets = resolve_store_targets(personal, shared, proposal)
    if not store_targets:
        print("[안내] 저장할 대상이 선택되지 않았습니다 (모든 저장소 체크 해제됨).")
        return 0
    doc_meta = normalize_doc_meta(doc_meta)
    print(f"적용 메타: {describe_doc_meta(doc_meta)}")
    doc_context = text_doc_context(title, text, doc_meta)

    # register_text_chunks_raw -> _store_in_batches -> _report는 progress_callback을
    # (unit_index, unit_total, unit_label) 3개 인자로 직접 호출한다 (register_targets가
    # 파일 등록에 쓰는 _unit_progress와 동일한 저수준 규약). GUI의 progress_callback은
    # {"file_index", "file_total", ...} 형태의 dict 하나를 기대하므로, register_targets와
    # 동일하게 여기서도 감싸서 규약을 맞춘다 - 안 감싸면 GUI 쪽 큐에 dict 대신 정수가 들어가
    # 진행률 표시가 깨지고, 그 여파로 로그 폴링 자체가 멈추는 문제가 있었다.
    def _unit_progress(unit_index, unit_total, unit_label):
        if progress_callback is None:
            return
        try:
            progress_callback({
                "file_index": 1, "file_total": 1, "file_name": title,
                "unit_index": unit_index, "unit_total": unit_total, "unit_label": unit_label,
            })
        except Exception:
            pass

    stop_token = _STOP_EVENT.set(stop_event)
    counter = {"stored": 0}
    counter_token = _STORED_COUNTER.set(counter)
    try:
        async with AsyncExitStack() as stack:
            sessions = []
            for tool, url in store_targets:
                mcp_streams = await stack.enter_async_context(streamablehttp_client(url))
                read, write = mcp_streams[0], mcp_streams[1]
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                sessions.append((session, tool))
            try:
                _raise_if_stopped()
                records = await register_text_chunks_raw(sessions, source, title, text, _unit_progress, doc_context)
            except RegistrationStopped:
                if counter["stored"]:
                    print(f"중지됨(일부만 저장): {title} (저장된 항목 {counter['stored']}개)")
                else:
                    print(f"중지됨(저장 안 됨): {title}")
                print("[안내] 사용자 요청으로 등록을 중단했습니다.")
                return -1
    finally:
        _STORED_COUNTER.reset(counter_token)
        _STOP_EVENT.reset(stop_token)

    write_extraction_dump_raw(_sanitize_filename(title), source, records, [], counter.get("by_store") or {})
    print(f"등록 완료({store_targets_label(store_targets)}): {title} (텍스트 {len(records)}청크)")
    return len(records)


async def _call_delete_tool(tool_name: str, args: dict, mcp_url: str) -> int:
    """게이트웨이의 삭제 툴(qdrant_delete/qdrant_delete_mine/qdrant_delete_proposal)을 호출해
    실제로 삭제된 개수를 반환하는 공통 저수준 헬퍼. 세 툴 다 {"deleted": N} 반환 형태가 동일하다.
    mcp_url은 호출부가 명시해야 한다 - 개인/공용/제안서 저장소가 서로 다른 키로 완전히
    분리(2026-09-04 정책: "개인은 개인만, 공용은 공용만, 제안서는 제안서만 접근")되어 있어서,
    예전처럼 항상 MCP_URL(개인 키)로 걸면 공용/제안서 삭제는 이제 권한 오류로 실패한다."""
    async with streamablehttp_client(mcp_url) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, args)

    if _is_tool_error(result):
        message = "\n".join(block.text for block in result.content if hasattr(block, "text")) or str(result)
        print(f"[오류] {message}")
        return 0

    # {"deleted": N}을 반환한다. FastMCP는 이를 structuredContent(dict)와 content(JSON 문자열
    # TextContent)로 함께 실어 보내므로, structuredContent를 우선 쓰고 없으면 content의 JSON
    # 문자열을 파싱하는 순서로 안전하게 꺼낸다.
    deleted = None
    structured = _structured_content(result)
    if isinstance(structured, dict):
        deleted = structured.get("deleted")
    if deleted is None:
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    deleted = json.loads(block.text).get("deleted")
                    break
                except Exception:
                    pass
    return deleted or 0


async def _call_qdrant_delete(args: dict) -> int:
    """게이트웨이의 qdrant_delete(팀 공유) 툴을 호출하는 저수준 헬퍼. 공용 저장소 전용 키
    (MCP_URL_SHARED)로 호출 - 개인 키는 이제 공용 저장소에 접근 권한이 없다."""
    if not MCP_URL_SHARED:
        print("[안내] config.json에 mcp_url_shared가 설정되지 않아 공용 저장소 작업을 건너뜁니다.")
        return 0
    return await _call_delete_tool("qdrant_delete", args, MCP_URL_SHARED)


async def delete_by_source(source: str) -> int:
    """source(등록 당시 파일 경로 또는 붙여넣은 텍스트의 source 문자열)에 해당하는 모든
    항목(텍스트+이미지)을 통째로 삭제한다. 실제로 삭제된 개수를 반환.
    되돌릴 수 없는 작업이므로 호출 전 UI 쪽에서 반드시 확인을 받아야 한다."""
    source = normalize_source(source)
    deleted = await _call_qdrant_delete({"source": source})
    if deleted == 0:
        print(f"삭제할 항목이 없습니다: source={source!r}과 일치하는 데이터가 없습니다.")
    else:
        print(f"삭제 완료: source={source!r}, {deleted}개 항목을 삭제했습니다.")
        _forget_dump_store(source, "shared")
    return deleted


_FIND_ENTRY_RE = re.compile(r"<entry><content>(.*?)</content><metadata>(.*?)</metadata></entry>", re.S)


def _keyword_filter(query: str, entries: list[dict]) -> list[dict]:
    """qdrant-find/qdrant_find_mine은 의미(벡터 유사도) 기반 검색이라 관련도 임계값이 없어,
    검색어와 전혀 무관해도 "그나마 가장 가까운" 결과를 항상 반환한다. "키워드로 검색"이라는
    이름에 맞게, 검색어의 각 단어가 실제로 본문 또는 제목에 (대소문자 무시하고) 포함된
    결과만 한 번 더 걸러서 남긴다."""
    tokens = [t.lower() for t in query.split() if t]
    if not tokens:
        return entries
    filtered = []
    for entry in entries:
        title = str(entry.get("metadata", {}).get("title", ""))
        haystack = f"{entry.get('content', '')} {title}".lower()
        if all(token in haystack for token in tokens):
            filtered.append(entry)
    return filtered


def list_store_tools(store: str, timeout: float) -> set[str]:
    """4.11.0: 저장소 키 URL의 서버에 있는 도구 이름(tools/list만 - 도구는 부르지 않음). 작업 스레드에서만."""
    async def names():
        async with open_concept_session(store, timeout) as session:
            return await session.list_tool_names()
    return asyncio.run(asyncio.wait_for(names(), timeout))


class SearchCallError(Exception):
    """4.10.0: 검색·목록 호출 실패(kind만 - 질문·주소가 섞일 수 있는 서버 문구는 담지 않음). kind: not_configured /
    rate_limited(+retry_after 초, 최소 1) / forbidden / timeout / network / tool_error."""

    def __init__(self, kind: str, retry_after: int | None = None):
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after


def _retry_after_seconds(value) -> int:
    """retry_after 값(수 또는 숫자 글자) -> 1초 이상 정수(소수점은 올림). 없거나 이상하면 60초."""
    try:
        return max(1, math.ceil(float(value)))
    except (TypeError, ValueError, OverflowError):
        return 60


def _search_rejection(result) -> SearchCallError | None:
    """서버가 {"ok": false, "reason": ...}로 거절했으면 그 예외, 아니면 None. 검색 결과(문자열 목록)와 구분하지 않으면
    거절이 '결과 없음'으로 보인다."""
    candidates = [_structured_content(result)]
    for block in getattr(result, "content", None) or ():
        try:
            candidates.append(json.loads(getattr(block, "text", "")))
        except (TypeError, ValueError):
            pass
    for data in candidates:
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            data = data["result"]
        if isinstance(data, dict) and data.get("ok") is False:
            reason = data.get("reason")
            if reason == "rate_limited":
                return SearchCallError("rate_limited", _retry_after_seconds(data.get("retry_after")))
            return SearchCallError("forbidden" if reason == "forbidden" else "tool_error")
    return None


async def _raw_find(tool_name: str, query: str, mcp_url: str, extra_args: dict | None = None,
                    raise_error: bool = False) -> list[dict]:
    """qdrant-find/qdrant_find_mine을 호출해서 [{"content": str, "metadata": dict}, ...]로
    파싱만 하고 반환 (키워드 필터링 없음 - search_qdrant/search_my_qdrant는 여기에
    _keyword_filter를 추가로 적용하고, delete_mine_by_source()처럼 정확한 source로 다시
    걸러 쓰는 경우는 이 원본 그대로를 쓴다). mcp_url은 _call_delete_tool과 동일한 이유로
    호출부가 명시(공용 검색은 MCP_URL_SHARED, 개인 검색은 MCP_URL)."""
    async with streamablehttp_client(mcp_url) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, {"query": query, **(extra_args or {})})

    if raise_error:
        rejection = _search_rejection(result)
        if rejection is not None:
            raise rejection
    if _is_tool_error(result):
        message = "\n".join(block.text for block in result.content if hasattr(block, "text")) or str(result)
        if raise_error:
            raise RuntimeError(mask_secrets(message))
        print(f"[검색 오류] {message}")
        return []

    raw = None
    structured = _structured_content(result)
    if isinstance(structured, dict):
        raw = structured.get("result")
    if raw is None:
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    raw = json.loads(block.text)
                    break
                except Exception:
                    pass
    if not raw:
        return []

    parsed = []
    for item in raw:
        if not isinstance(item, str):
            continue
        m = _FIND_ENTRY_RE.match(item.strip())
        if not m:
            continue  # 안내 문구("Results for the query ...") 등 entry 형식이 아닌 항목은 건너뜀
        content_text, meta_json = m.groups()
        try:
            metadata = json.loads(meta_json)
        except Exception:
            metadata = {}
        parsed.append({"content": content_text, "metadata": metadata})
    return parsed


async def search_qdrant(query: str) -> list[dict]:
    """qdrant-find로 검색해서 [{"content": str, "metadata": dict}, ...] 목록을 반환.
    삭제할 항목을 키워드로 찾아 고를 때 사용 (검색 자체는 아무것도 지우지 않음).
    공용 저장소 전용 키(MCP_URL_SHARED)로 호출 - 개인 키는 공용 저장소 접근 권한이 없다."""
    if not MCP_URL_SHARED:
        print("[안내] config.json에 mcp_url_shared가 설정되지 않아 공용 저장소 검색을 건너뜁니다.")
        return []
    parsed = await _raw_find("qdrant-find", query, MCP_URL_SHARED)
    return _keyword_filter(query, parsed)


async def delete_by_metadata(metadata: dict) -> int:
    """search_qdrant()로 얻은 metadata를 그대로 넘기면, source(+chunk_index 또는
    +page+image_index)로 정확히 그 항목 하나만 골라서 삭제한다. 파일 전체가 아니라
    검색으로 찾은 낱개 항목만 지우고 싶을 때 사용."""
    source = metadata.get("source")
    if not source:
        print("[오류] source가 없는 항목은 삭제할 수 없습니다.")
        return 0

    args = {"source": source}
    if metadata.get("type") == "image":
        if metadata.get("page") is not None:
            args["page"] = metadata["page"]
        if metadata.get("image_index") is not None:
            args["image_index"] = metadata["image_index"]
    elif metadata.get("chunk_index") is not None:
        args["chunk_index"] = metadata["chunk_index"]

    deleted = await _call_qdrant_delete(args)
    label = metadata.get("title") or source
    if deleted == 0:
        print(f"삭제할 항목이 없습니다: {label}")
    else:
        print(f"삭제 완료: {label} ({deleted}개)")
    return deleted


async def search_my_qdrant(query: str) -> list[dict]:
    """qdrant_find_mine으로 검색해서 [{"content": str, "metadata": dict}, ...] 목록을 반환.
    config.json의 mcp_url에 담긴 key 본인의 개인 저장소만 검색된다(다른 사람 데이터는
    애초에 안 보임). metadata에는 게이트웨이가 실어 보낸 point id가 "_id" 키로 들어있어,
    delete_mine_by_metadata()가 그 항목만 정확히 지울 때 쓴다."""
    parsed = await _raw_find("qdrant_find_mine", query, MCP_URL)
    return _keyword_filter(query, parsed)


async def search_my_storage(query: str, project_code: str | None = None) -> list[dict]:
    """4.4.0 "내 개인 저장소" 검색 화면: qdrant_find_mine 결과를 관련도 순 그대로 돌려준다(삭제용
    search_my_qdrant와 달리 키워드 필터를 걸지 않음). project_code를 주면 서버가 그 코드만 검색한다.
    도구 오류는 예외(RuntimeError)."""
    if not MCP_URL:
        raise RuntimeError("개인 저장소 URL이 설정되지 않았습니다")
    extra = {"project_code": project_code} if project_code else None
    return await _raw_find("qdrant_find_mine", query, MCP_URL, extra_args=extra, raise_error=True)


QUALITY_SEARCH_TOOLS = {"mine": ("qdrant_find_mine", "MCP_URL"), "shared": ("qdrant-find", "MCP_URL_SHARED"),
                        "proposal": ("qdrant_find_proposal", "MCP_URL_PROPOSAL")}
QUALITY_SEARCH_TIMEOUT = 60  # 초 - 검색 한 번(연결 포함)


def _run_search_call(coro, timeout: float):
    """검색·목록 코루틴을 작업 스레드에서 돌리고, 모든 실패를 종류만 남긴 SearchCallError로 바꾼다."""
    try:
        return asyncio.run(asyncio.wait_for(coro, timeout))
    except SearchCallError:
        raise
    except (asyncio.TimeoutError, TimeoutError):
        error = SearchCallError("timeout")
    except Exception as e:  # noqa: BLE001 - 연결 실패(ExceptionGroup 포함)
        error = SearchCallError("tool_error" if isinstance(e, RuntimeError) else "network")
        for leaf in _exception_leaves(e):
            response = getattr(leaf, "response", None)
            status = getattr(response, "status_code", None)
            if status == 429:
                error = SearchCallError("rate_limited", _retry_after_seconds(response.headers.get("retry-after")))
            elif status in (401, 403):
                error = SearchCallError("forbidden")
    raise error  # except 밖에서 올려 원래 예외(주소·질문이 섞일 수 있음)를 문맥으로 달지 않는다


def quality_search(store: str, query: str) -> list[dict]:
    """4.10.0 검색 품질 점검: 저장소 하나를 기존 검색 도구로 검색해 관련도 순 결과를 그대로 돌려준다(키워드 필터 없음)."""
    tool, attr = QUALITY_SEARCH_TOOLS[store]
    url = globals().get(attr) or ""
    if _is_placeholder_url(url):
        raise SearchCallError("not_configured")
    return _run_search_call(_raw_find(tool, query, url, raise_error=True), QUALITY_SEARCH_TIMEOUT)


def quality_my_documents() -> list[tuple[str, str]]:
    """4.10.0 검색 품질 점검: 개인 저장소에 등록된 문서의 (source, title) 목록(기존 qdrant_list_mine)."""
    if _is_placeholder_url(MCP_URL):
        raise SearchCallError("not_configured")
    data = _run_search_call(list_mine_qdrant(raise_error=True), QUALITY_SEARCH_TIMEOUT)
    sources = data.get("sources")
    return [(str(s.get("source") or ""), str(s.get("title") or ""))
            for s in (sources if isinstance(sources, list) else []) if isinstance(s, dict)]


async def list_my_project_codes() -> list[str]:
    """개인 저장소에 등록된 사업 코드 목록(qdrant_list_projects, store="mine"). 실패하면 예외."""
    if not MCP_URL:
        raise RuntimeError("개인 저장소 URL이 설정되지 않았습니다")
    async with streamablehttp_client(MCP_URL) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("qdrant_list_projects", {"store": "mine"})
    if _is_tool_error(result):
        message = "\n".join(block.text for block in result.content if hasattr(block, "text")) or str(result)
        raise RuntimeError(mask_secrets(message))
    data = _structured_content(result)
    if not (isinstance(data, dict) and "projects" in data):
        data = None
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    data = json.loads(block.text)
                    break
                except Exception:
                    pass
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        raise RuntimeError("사업 목록 응답 형식을 알 수 없습니다")
    codes = []
    for item in data["projects"]:
        code = item.get("project_code") if isinstance(item, dict) else None
        if isinstance(code, str) and code.strip() and code not in codes:
            codes.append(code)
    return codes


async def list_mine_qdrant(raise_error: bool = False) -> dict:
    """명시적 사용자 요청("사용자 등록 윈도우 프로그램에서 내 개인 저장소만 보고 싶어") -
    게이트웨이의 qdrant_list_mine을 호출해 본인 개인 저장소에 등록된 파일을 소스별로
    (텍스트 청크 수/이미지 수/제목) 나열한다. search_my_qdrant()는 검색어가 있어야 하는
    의미 기반 검색이라 "내가 뭘 저장했는지" 전체를 검색어 없이 볼 방법이 없었는데, 이
    함수는 그 용도(GUI의 "내 저장소 보기")로 쓴다. _call_delete_tool과 동일하게 dict
    반환값은 structuredContent를 우선 쓰고 없으면 content의 JSON 문자열을 파싱한다.
    :return: {"collection": str, "sources": [{"source", "title", "text_chunks", "images"}],
    "total_sources": int}. 실패 시 {"collection": None, "sources": [], "total_sources": 0}."""
    async with streamablehttp_client(MCP_URL) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("qdrant_list_mine", {})

    if raise_error and _is_tool_error(result):
        raise _search_rejection(result) or SearchCallError("tool_error")
    if _is_tool_error(result):
        message = "\n".join(block.text for block in result.content if hasattr(block, "text")) or str(result)
        print(f"[오류] {message}")
        return {"collection": None, "sources": [], "total_sources": 0}

    data = None
    structured = _structured_content(result)
    if isinstance(structured, dict) and "sources" in structured:
        data = structured
    if data is None:
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    data = json.loads(block.text)
                    break
                except Exception:
                    pass
    return data or {"collection": None, "sources": [], "total_sources": 0}


async def search_proposal_qdrant(query: str) -> list[dict]:
    """qdrant_find_proposal로 검색해서 [{"content": str, "metadata": dict}, ...] 목록을 반환.
    전략기획실 자료저장소 전용 키(MCP_URL_PROPOSAL)로 호출 - search_qdrant()의 전략기획실
    저장소 버전. entry 형식이 같은 공용 저장소와 동일해서 delete_proposal_by_metadata()가
    source(+chunk_index 또는 +page+image_index)로 그대로 삭제할 수 있다."""
    if not MCP_URL_PROPOSAL:
        print("[안내] config.json에 mcp_url_proposal이 설정되지 않아 전략기획실 저장소 검색을 건너뜁니다.")
        return []
    parsed = await _raw_find("qdrant_find_proposal", query, MCP_URL_PROPOSAL)
    return _keyword_filter(query, parsed)


async def delete_mine_by_source(source: str) -> int:
    """개인 저장소에서 source(파일 경로)에 해당하는 항목을 전부 삭제한다.
    게이트웨이의 qdrant_delete_mine이 이제 qdrant_delete와 동일하게 source 서버 사이드 정확
    필터를 지원하므로(예전엔 point_id만 받아서, 파일명으로 의미 기반 검색 → 결과 중 source
    일치하는 point_id 수집 → 삭제, 하는 최선 노력 우회를 썼었음 - 검색 limit 때문에 청크가
    많은 파일은 일부가 안 지워질 위험이 있었다), qdrant_delete와 완전히 동일하게 신뢰할 수
    있다 - 검색을 거치지 않고 바로 정확히 매칭되는 만큼만 지운다."""
    source = normalize_source(source)
    deleted = await _call_delete_tool("qdrant_delete_mine", {"source": source}, MCP_URL)
    if deleted == 0:
        print(f"개인 저장소: 삭제할 항목이 없습니다: {source!r}")
    else:
        print(f"개인 저장소: {deleted}개 항목 삭제: {source!r}")
        _forget_dump_store(source, "mine")
    return deleted


async def delete_proposal_by_source(source: str) -> int:
    """제안서 자료 공용 저장소(proposal_data)에서 source에 해당하는 항목을 전부 삭제한다.
    delete_mine_by_source()와 동일하게 qdrant_delete_proposal의 source 서버 사이드 정확
    필터를 그대로 호출 - 제안서 전용 키(MCP_URL_PROPOSAL)로 호출한다(2026-09-04 정책 변경:
    개인 키는 더 이상 named 공용 저장소에 자동으로 접근할 수 없음)."""
    if not MCP_URL_PROPOSAL:
        print("[안내] config.json에 mcp_url_proposal이 설정되지 않아 제안서 자료 저장소 작업을 건너뜁니다.")
        return 0
    source = normalize_source(source)
    deleted = await _call_delete_tool("qdrant_delete_proposal", {"source": source}, MCP_URL_PROPOSAL)
    if deleted == 0:
        print(f"제안서 자료 저장소: 삭제할 항목이 없습니다: {source!r}")
    else:
        print(f"제안서 자료 저장소: {deleted}개 항목 삭제: {source!r}")
        _forget_dump_store(source, "proposal")
    return deleted


async def delete_mine_by_metadata(metadata: dict) -> int:
    """search_my_qdrant()로 얻은 metadata를 그대로 넘기면, 그 안의 _id(point id)로
    본인 개인 저장소에서 정확히 그 항목 하나만 삭제한다."""
    point_id = metadata.get("_id")
    if not point_id:
        print("[오류] _id가 없는 항목은 삭제할 수 없습니다.")
        return 0

    async with streamablehttp_client(MCP_URL) as mcp_streams:
        read, write = mcp_streams[0], mcp_streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("qdrant_delete_mine", {"point_ids": [point_id]})

    if _is_tool_error(result):
        message = "\n".join(block.text for block in result.content if hasattr(block, "text")) or str(result)
        print(f"[오류] {message}")
        return 0

    deleted = None
    structured = _structured_content(result)
    if isinstance(structured, dict):
        deleted = structured.get("deleted")
    if deleted is None:
        for block in result.content:
            if hasattr(block, "text"):
                try:
                    deleted = json.loads(block.text).get("deleted")
                    break
                except Exception:
                    pass
    deleted = deleted or 0

    label = metadata.get("title") or metadata.get("source") or point_id
    if deleted == 0:
        print(f"삭제할 항목이 없습니다: {label}")
    else:
        print(f"삭제 완료(개인 저장소): {label}")
    return deleted


async def delete_proposal_by_metadata(metadata: dict) -> int:
    """search_proposal_qdrant()로 얻은 metadata를 그대로 넘기면, source(+chunk_index 또는
    +page+image_index)로 정확히 그 항목 하나만 전략기획실 자료저장소에서 골라서 삭제한다
    (delete_by_metadata()의 전략기획실 저장소 버전)."""
    source = metadata.get("source")
    if not source:
        print("[오류] source가 없는 항목은 삭제할 수 없습니다.")
        return 0
    if not MCP_URL_PROPOSAL:
        print("[안내] config.json에 mcp_url_proposal이 설정되지 않아 전략기획실 저장소 작업을 건너뜁니다.")
        return 0

    args = {"source": source}
    if metadata.get("type") == "image":
        if metadata.get("page") is not None:
            args["page"] = metadata["page"]
        if metadata.get("image_index") is not None:
            args["image_index"] = metadata["image_index"]
    elif metadata.get("chunk_index") is not None:
        args["chunk_index"] = metadata["chunk_index"]

    deleted = await _call_delete_tool("qdrant_delete_proposal", args, MCP_URL_PROPOSAL)
    label = metadata.get("title") or source
    if deleted == 0:
        print(f"삭제할 항목이 없습니다: {label}")
    else:
        print(f"삭제 완료(전략기획실 저장소): {label} ({deleted}개)")
    return deleted


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target_path = Path(sys.argv[1]).resolve()
    else:
        target_path = DEFAULT_INCOMING_DIR
        target_path.mkdir(exist_ok=True)
        print(f"인자 없이 실행됨 -> 기본 폴더 사용: {target_path}")

    asyncio.run(main(target_path))