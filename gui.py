r"""
Qdrant 문서 등록 GUI (+ wiki 문서 등록 통합)
- 탐색기에서 파일/폴더를 드래그 앤 드롭하면 register.py의 등록 로직을 그대로 실행
- 하단 "위키 문서 등록" 섹션에서는 같은 파일들을 wiki_upload.py로 MediaWiki에 자동 업로드
- register.py/wiki_upload.py가 print()로 찍는 진행 상태/오류 메시지를 하단 리스트박스에 그대로 표시

사전 설치:
    pip install tkinterdnd2

실행:
    python gui.py
"""
import asyncio
import calendar
import math
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

# PyInstaller --windowed(콘솔 없음)로 빌드하면 sys.stdout/stderr가 None이 되어,
# register.py가 import 시점(config.json 로드 등)에 찍는 print()가 바로 죽는다.
# register import 전에 먼저 안전한 값으로 채워둔다.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_AVAILABLE = True
except ImportError:
    DND_AVAILABLE = False

import concept_optin  # 4.9.0: 내 개인 저장소 개념 기능 선택(표준 라이브러리만 - concept_sync는 불러오지 않음)
import concept_status  # 4.8.4: 서버 개념 기능(온톨로지) 상태(표준 라이브러리만 쓰는 작은 모듈 - concept_sync는 불러오지 않음)
import connect_help
import connection_checks
import ingest_status  # 4.10.0: 등록 진행 상태(표준 라이브러리만)
import mcp_config_helper
import register
import self_update
import my_storage
import quality_send  # 4.11.0: 점검 결과·피드백 보내기(서버 4.29.0+)
import search_quality  # 4.10.0: 검색 품질 점검
import source_trash
import transfer_status
import ui_theme
import vision_models
import wiki_upload
import window_layout

# 자기업데이트 실패 원인을 추적하려고 처음엔 %TEMP% 기준 배치 스크립트 로그만 뒀는데,
# tempfile.gettempdir()가 PC마다 다른 곳(알집/반디집 등이 재지정한 폴더)을 가리킬 수 있어
# 사용자가 못 찾는 경우가 반복됐고, 심지어 파이썬 코드 쪽에서 배치 스크립트가 뜨기도 전에
# 실패하면 그 로그조차 안 남는 문제가 있었다(2026-09-06). 그래서 항상 같은 위치 -
# 설치 폴더 안(register.SCRIPT_DIR, config.json과 같은 자리) - 에 애플리케이션 로그를
# 남기도록 함. 여기엔 시작 정보, 자기업데이트 확인/설치 각 단계, 그리고 원래는 콘솔이
# 없어(sys.stderr가 devnull) 조용히 사라지던 예외들까지 잡아서 기록한다.
import datetime as _dt
import logging as _logging


def _prune_old_app_log(log_path: Path, max_age_days: int = 7) -> None:
    """실행할 때마다 로그 파일에서 max_age_days(기본 1주일)보다 오래된 줄은 지운다
    (사용자 요청: "log는 프로그램 실행할때 검사해서 1주일이전 로그는 자동 삭제해").
    RotatingFileHandler의 크기 기반 회전(2MB)과는 별개로 날짜 기준 정리를 추가한 것 -
    사용량이 적어 2MB를 채 못 채우는 경우에도 오래된 기록이 무한정 쌓이지 않게 함.
    4.0.3(QA m2): register.prepare_app_log_files()로 옮겨, app.log뿐 아니라 회전 백업(app.log.1, app.log.2 ...)
    까지 각각 정리하고 남는 줄의 키 값도 가린다(업그레이드 전 버전이 남긴 키 정리). 줄 단위 스트리밍,
    내용이 바뀐 파일만 임시 파일 -> os.replace로 원자적 교체, 실패해도 예외 없음(앱 실행을 막지 않음)."""
    try:
        register.prepare_app_log_files(log_path, max_age_days=max_age_days)
    except Exception:
        pass  # 정리 실패해도 앱 실행 자체를 막을 이유는 아님


_log_path = register.SCRIPT_DIR / "app.log"
_prune_old_app_log(_log_path)
# 4.0.3(QA M1): 구성은 register.configure_app_logging()으로 옮겼다 - 파일 핸들러 Formatter와 루트 로거의 모든
# 핸들러에 키 가림(register.mask_secrets)을 적용하고, 요청 URL(키 포함)을 INFO로 남기던 httpx/httpx2/httpcore
# 로거는 WARNING 이상만 남긴다(예전엔 app.log에 "HTTP Request: POST https://.../mcp?key=<키>"와 예외
# 트레이스백 속 키가 그대로 남았음).
try:
    register.configure_app_logging(_log_path)
except Exception:
    # 로그 파일 자체를 못 만들어도 앱 실행을 막을 이유는 아님 - 다른 핸들러가 있을 수 있으니 가림만은 적용
    try:
        register.install_log_secret_masking()
    except Exception:
        pass
app_logger = _logging.getLogger("gui")

APP_VERSION = "4.11.0"

# 4.5.0: 상단 저장소 키 상태(저장소 체크·등록 시작 때 검사)
KEY_OK, KEY_NOT_SET, KEY_FAILED, KEY_CHECKING = "ok", "not_set", "failed", "checking"
# 4.2.0: 사용자에게 보이는 프로그램 이름(창 제목·머리말·안내 창). 내부 식별자(exe 이름 utinfo_vdr, 설치 AppId,
# 설정/로그 위치, 단일 실행 잠금 등)는 기존 설치·자동 업데이트 호환을 위해 바꾸지 않는다.
APP_DISPLAY_NAME = "유티정보 AI Vector 등록 프로그램"

# "도움말 > 프로그램 이력"(사용자 요청)에 보여줄 버전별 한 줄 요약 - 최신 버전이 위로
# 오도록 계속 맨 위에 추가해나간다. CHANGELOG.md의 상세 기술 설명과는 별개로, 사용자가
# 보기 편하게 한 줄씩 요약한 것(자세한 원인/수정 내용은 CHANGELOG.md 참고).
VERSION_HISTORY = [
    ("4.11.0", "'검색 품질 점검' 카드를 파일등록 바로 아래로 옮기고, 질문 목록을 엑셀(.xlsx) 파일로도 불러올 수 있게 함(입력 예시 표시, "
               "[예시 엑셀 내려받기]). 점검 결과(숫자만)와 결과 평가(맞음·부분·아님)를 원할 때만 서버로 보내는 기능 추가(기본 꺼짐, "
               "서버 4.29.0 이상, 구버전이면 숨김). 공용·전략기획실 자동 점검은 그 저장소에 등록한 기록이 있는 문서 제목만 쓰도록 바꿔 "
               "개인 저장소에만 등록한 문서 제목이 나가지 않게 함(4.10.0까지의 등록 기록은 구분이 없어 제외). 저장소를 바꿔 연달아 "
               "등록해도 앞 저장소의 개념 분류 진행 보고가 끊기지 않게 함"),
    ("4.10.0", "메인 화면 위쪽 상태 줄(키 상태·온톨로지 사용·서버 개념 기능(온톨로지)·개인 저장소 개념 기능 선택·처리 시간)을 가로로 "
               "모아 파일을 끌어다 놓는 영역이 더 위에 보이게 함(창이 좁으면 줄바꿈). 등록 중 진행 화면에 서버에 실제로 반영된 수"
               "(서버 반영·개념 연결·분류 거절, 같은 키를 쓰는 모든 PC의 최근 24시간 합계)를 표시(서버 4.28.4 이상, 구버전이면 숨김). "
               "'검색 품질 점검' 카드 추가: 등록한 문서 제목이나 내가 만든 질문으로 검색해 정답 문서가 몇 번째로 나오는지 재고 "
               "숫자만 CSV로 내보냄. 요청이 너무 잦아 서버가 쉬라고 한 동안에는 개인 저장소 개념 기능 체크를 누를 수 없게 함"),
    ("4.9.0", "메인 화면 '서버 개념 기능(온톨로지)' 줄 아래에 '내 개인 저장소에 개념 기능 사용' 체크 추가(서버 4.28.3 이상): 내 개인 "
              "저장소에 한해 서버의 개념(온톨로지) 기능을 직접 켜고 끔. 상태는 '사용 중(내 선택)'·'사용 중(관리자 지정)'(끌 수 "
              "없음)·'사용 중(관리자 전체 적용)'·'사용 안 함'으로 표시하고, 켜면 이후 새로 등록하는 문서부터 적용(이미 등록한 "
              "문서는 그대로). 개인 저장소를 체크했을 때만 보이며 구버전 서버에서는 숨김. 프로그램 시작·개인 저장소 체크 때 한 "
              "번 확인하고 체크를 바꿀 때만 서버에 보냄(바꾸지 못하면 서버 상태로 되돌리고 사유 표시). '온톨로지 사용'(이 PC의 "
              "LLM 분류)과는 별개"),
    ("4.8.5", "설정 > 온톨로지 사용 탭에 'LLM 서버(Ollama·LM Studio 등, 이 PC 권장·사내 서버 가능)가 필요하다'는 안내 추가. "
              "온톨로지 사용을 켜 둔 경우 파일 등록을 시작할 때마다 LLM 서버 연결을 한 번 가볍게 확인(모델 목록만, 문서는 "
              "보내지 않음)하고, 연결되지 않으면 메인 화면에 노랑 경고('LLM 연결 안 됨 – 이번 등록은 개념 분류를 건너뜁니다')와 "
              "진행 로그 한 줄을 표시한 뒤 그 등록의 개념 분류만 건너뜀. 등록은 그대로 하고 설정은 자동으로 끄지 않으며, "
              "연결이 회복되면 다음 등록 시작 때 경고가 사라짐"),
    ("4.8.4", "메인 화면 '온톨로지 사용' 줄 아래에 '서버 개념 기능(온톨로지)' 줄 추가: 체크한 저장소마다 서버에 개념(온톨로지) 기능이 "
              "적용돼 있는지 '사용 중'(초록)·'사용 안 함'(회색, 관리자 적용 요청 안내)·'확인 불가'(노랑)로 표시. 온톨로지 사용을 "
              "꺼 둬도 보이며, 프로그램 시작·저장소 체크 변경·등록 시작 때만 확인(30분 보관, 주소가 없는 저장소는 '서버 설정 필요')"),
    ("4.8.3", "XML 형식(HWPML)으로 저장된 .hwp 파일을 읽지 못하던 문제 수정"),
    ("4.8.2", "파일을 읽지 못한 오류(내려받지 않은 클라우드 파일 등)를 '서버 주소 404'로 잘못 안내하던 문제 수정"),
    ("4.8.1", "같은 말이 끝없이 반복되는 그림 설명·번역은 버리고, 한 문서 안의 똑같은 그림은 한 번만 등록"),
    ("4.8.0", "'개념 추출'의 화면 이름을 '온톨로지 사용'으로 변경, 게이트웨이(서버 4.28.0) 개념 기능과 연동: 켠 경우에만 등록이 "
              "끝난 문서를 저장소별 서버 개념 목록(30분 보관)으로 분류해 서버에 표시(실패하면 재전송 대기열·사유 표시, 서버가 "
              "구버전이거나 꺼져 있으면 분류만 건너뜀 - 등록은 그대로). 개인 저장소 문서는 외부 LLM 주소로 보내지 않고 새 개념 "
              "후보도 보내지 않음. 점검 뒤 다른 API 키로 바꾼 경우에도 '재점검 필요'로 처리. 기본은 계속 '사용 안 함'"),
    ("4.7.2", "이미지 등록 진행 로그의 '캡션 O/번역 O'를 '캡션 성공/번역 성공'으로 바꾸고, 만들어진 그림 설명 전체(영문 원문 + 한글 번역)를 잘림 없이 여러 줄로 진행 상태 목록에 표시"),
    ("4.7.1", "개념 추출에서 생각(추론)하는 모델(qwen3.5 등)을 고르면 [시험 추출]이 형식 오류로 실패하던 문제 수정, "
              "개념 추출 구역을 설정의 별도 탭('개념 추출', 이미지 처리 모델 탭 바로 뒤)으로 분리, 메인 화면 키 상태 줄 "
              "아래에 개념 추출 사용 여부·연결 상태 줄 추가(마우스를 올리면 설명, 누르면 개념 추출 탭 열림)"),
    ("4.7.0", "설정 > 이미지 처리 모델 탭에 '개념 추출' 구역 추가(기본 사용 안 함 - 켜지 않으면 점검·LLM 호출·서버 요청을 전혀 하지 않음): 이 PC의 LLM(기본 Ollama) 연결 상태를 색과 글자로 보여 주는 상태 박스, [점검]·[시험 추출], 문서 본문이 LLM으로 전송된다는 경고와 외부 주소 전송 허용(기본 꺼짐). 서버 개념 기능(온톨로지) 배포 전이라 켜도 실제 분류는 하지 않고 '건너뜀'으로만 기록"),
    ("4.6.0", "머리말 아래에 \"AI(Claude) 연결 방법은 [도움말]을 참고하세요\" 안내 줄과 [VS Code 연결 방법]·[Claude 데스크톱 연결]·[매뉴얼] 링크 추가, 도움말에 'Claude 데스크톱에 RAG 저장소 연결하기' 안내 추가"),
    ("4.5.1", "문서 속 그림을 꺼낼 때 투명도를 적용(PDF 그림자가 검은 그림으로 저장되던 문제 수정), 색이 거의 한 가지뿐인 그림과 빈 단색 상자는 건너뛰고 진행 로그에 개수 표시"),
    ("4.5.0", "새 Claude 데스크톱 앱(설정 위치 %LOCALAPPDATA%\\Claude-Data)에 MCP 연동·위키 계정 설정이 반영되지 않던 문제 수정(저장한 파일 위치와 Claude 완전 종료 후 재실행 안내 표시), 파일등록 카드에 \"등록 후 원본 삭제(휴지통으로 이동)\" 체크 추가(시작 전 확인, 휴지통으로만 옮기고 영구 삭제는 하지 않음, 옮기는 것은 등록에 성공한 일반 텍스트·마크다운·그림/개체 없는 .docx·글자만 있는 .pdf와 빈 파일뿐이고 그 밖의 형식·실패·일부만 저장된 파일은 원본을 남김, 중지·오류·전부 실패 시 하나도 옮기지 않음), 진행 화면에 [실패 파일 다시 시도] 추가(실패·중지로 시작 안 한 파일만 같은 저장소·메타정보로 다시 등록), 키가 미설정·실패인 저장소를 체크하거나 그 상태로 등록을 시작하면 알리고 체크 해제, .ppt/.doc 변환 실패가 '등록 완료(0청크)'로 보이던 문제 수정, .docx의 표·글상자·머리글·바닥글·각주·메모 글자도 등록, ANSI(CP949)·UTF-16 텍스트·HTML의 한글이 빠지던 문제 수정"),
    ("4.4.3", "작성날짜 달력을 연 뒤 다른 칸에 입력이 안 되던 문제(macOS) 수정: 달력을 별도 창이 아니라 화면 안에 띄움(바깥을 누르면 닫히면서 누른 칸이 바로 선택됨), \"벡터저장소 텍스트 등록\"의 [붙여넣기] 단추를 본문 줄 하나로 정리"),
    ("4.4.2", "\"벡터저장소 텍스트 등록\" 카드의 본문 줄에 \"본문:\" 표시를 넣고, 위 메타정보가 텍스트 등록에도 적용된다는 안내 추가"),
    ("4.4.1", "추출할 이미지 크기 기준을 [설정...] > \"이미지 처리 모델\"에서 선택하거나 직접 입력해 바꿀 수 있게 함(기본값은 그대로 페이지의 1/3 이상)"),
    ("4.4.0", "문서 속 그림은 페이지(A4) 넓이의 1/3 이상으로 배치된 것만 추출·분석(그림 파일 직접 등록은 항상 처리, config.json의 image_min_page_percent로 조정), \"내 개인 저장소\" 창에 검색 탭(사업 코드 선택·본문 미리보기·복사·파일 위치) 추가, 설정의 이미지 처리 모델에서 모델 설치 여부를 바로 표시, 진행 화면의 저장소 아이콘 아래에 체크한 저장소 이름 표시"),
    ("4.3.2", "(macOS) 매직마우스·트랙패드 두 손가락 스크롤이 안 되던 문제 수정"),
    ("4.3.1", "(macOS) 한글 입력 상태에서 Cmd+C/V/X/A가 안 되던 문제와 파란 단추 글씨가 안 보이던 문제 수정"),
    ("4.3.0", "이미지 처리 모델 선택 확대 - 글자 읽기(OCR)·그림 설명 각각 Tesseract/Ollama/LM Studio/Jan/llama.cpp 중 선택(기본값은 이전과 같음: 글자 읽기 Tesseract, 그림 설명 Ollama), 설정 > \"이미지 처리 모델\"에서 프로그램·서버 주소·모델 선택, 연결 시험, 실행·설치 상태와 받는 방법 안내, 업로드 시작 때 진행 로그에 사용 모델·상태 표시, 도움말 > \"이미지 처리 모델 연결 방법\" 안내 추가. 이 PC가 아닌 서버 주소(사내·인터넷)도 쓸 수 있으며, 저장할 때 확인창을 띄우고 설정 화면·진행 로그에 \"(외부 전송)\"으로 표시. 창 세로 길이를 작업 영역(작업 표시줄 제외)만큼 길게, 창 크기 조절·위/아래 경계 손잡이(●●●) 추가, 창 크기·위치·경계 위치를 다음 실행에 복원. 설정 창(Qdrant 저장소·위키·MCP 연동)과 메인 위키 카드에 연결 확인(확인 중… / ✓ 연결 정상 / ✗ 연결 실패: 원인 / 미설정) 표시, 위키 사이트 주소를 https:// 형식으로 표시, 키가 비어 있는 저장소는 \"미설정\"(회색)으로 표시, MCP 설정의 긴 항목 이름이 잘리던 문제 수정. 업로드 후 아무것도 저장되지 않은 실패 파일은 자동으로 최대 2번 다시 보냄(일부 저장·저장 여부 불확실·영구 오류는 중복 방지를 위해 안내만, 위키 제외). 위키 계정은 위키(문서등록) 탭 한 곳에서만 입력하고 Claude 데스크톱 MediaWiki 연결에도 함께 반영"),
    ("4.2.0", "프로그램 이름을 \"유티정보 AI Vector 등록 프로그램\"으로 변경, 회사 색상·로고를 쓴 밝은 카드형 화면(작은 화면·큰 배율 대응), 데이터 송수신 시각화(단계·진행 막대·흐름 그림·파일별 상태·완료 요약·실패 원인), [업로드 중지](파일 안에서도 멈춤, 결과에 완료/일부만 저장/시작 안 함 표시, 창 닫기도 같은 확인), 도움말 > \"프로그램 사용 방법\"·\"VS Code의 Claude에 RAG 저장소 연결하기\" 안내(설명용 그림, 내 저장소 주소·명령 복사 - 화면에는 키를 가려 표시)"),
    ("4.1.0", "파일등록 \"메타정보\"에 사업명·프로젝트 코드 입력 추가(입력 이력 드롭다운, 마지막 입력값 기억, 본문 머리말·검색용 정보에 함께 저장, 프로젝트 코드는 전각·소문자를 반각 대문자로 통일)"),
    ("4.0.3", "로그 파일(app.log)에 개인 키가 든 서버 주소가 남던 문제 수정(HTTP 요청 기록·오류 기록의 키 가림), 오류 안내 창의 키 가림, 키 가림 규칙 보완(놓치던 표기는 가리고 monkey=·sort_key= 같은 일반 문구는 그대로), 업데이트 확인이 실패해도 새 버전 표시를 누르면 반응하도록 수정, 개인인증키 창 '복사'를 반복하면 문구가 계속 붙던 문제 수정, 키 상태를 다시 확인할 때 이전 툴팁 초기화·업데이트 확인 메뉴를 연달아 누를 때 진행 로그 중복 안내 생략, 예전 버전이 남긴 로그 파일(app.log·app.log.1 등)의 키도 시작 시 가림, 로그 기록 중 오류가 프로그램 동작에 영향을 주지 않도록 안전화"),
    ("4.0.2", "상단 키 상태 문구가 길면 새 버전 표시가 화면에서 사라져 업데이트를 시작할 수 없던 문제 수정(업데이트 표시를 둘째 줄로 옮기고, 키 상태는 짧게 표시·전체 사유는 툴팁), 도움말 > 업데이트 확인/설치 메뉴 추가, 화면·로그에 보이는 오류 문구의 키 값 가림, 개인인증키 창의 긴 실패 사유로 버튼이 잘리던 문제 수정"),
    ("4.0.1", "개인인증키 창에서 이미 발급된 사용자가 \"발급\"을 누르면 그룹웨어 인증 후 기존 개인 저장소 URL을 표시·복사하고 설정에 자동 저장(서버 4.14.1 이상 필요, 구서버는 기존 안내 유지), 키 비활성(key_inactive) 안내 추가 - 4.0.0 폴더형 사용자가 설치형으로 전환되는 첫 버전"),
    ("4.0.0", "Windows 설치 프로그램 방식으로 전환 - 자동 업데이트가 서명 확인된 설치 파일을 받아 실행(폴더형 4.0.0은 v4.0.1 이후 버전이 게시되면 그 업데이트 때 설치형으로 자동 전환, 설정 유지)"),
    ("3.4.2", "자기업데이트 교체 실패 시 기존 프로그램을 복원·재실행하고 안내 표시, BOM이 붙은 config.json이 기본값으로 덮어써지던 문제 수정"),
    ("3.4.1", "자기업데이트가 GitHub Release에 올린 배포 파일도 받을 수 있게 변경(스트리밍 다운로드, 해시 검증 유지)"),
    ("3.4.0", "파일등록에 \"메타정보\" 입력(입력 이력, 달력 선택 포함) 추가, 서버 저장 오류를 성공으로 처리할 수 있던 문제 방어"),
    ("3.3.3", "\"이미지 처리\" 체크박스에 필요 프로그램(Tesseract/Ollama) 설치 안내 - 툴팁과, 항상 보이는 \"ⓘ\" 버튼(복사 가능한 팝업) 추가"),
    ("3.3.2", "개인인증키 발급/재발급 성공 시 상단 키 상태를 새 키로 자동 재확인"),
    ("3.3.1", "자기업데이트가 배포판 폴더 구조 문제로 실패하지 않도록 방어 로직 추가"),
    ("3.3.0", "상단에 \"개인인증키 발급/재발급\" 버튼 추가 - 그룹웨어 ID/PW로 직접 키 발급"),
    ("3.2.1", "파일등록 중 한 파일 오류로 전체가 멈추던 버그 수정, 오류 traceback을 app.log에 기록"),
    ("3.2.0", "\"내 개인 저장소 보기\" 추가 - 검색어 없이 내 저장소 파일 전체를 트리로 확인"),
    ("3.1.3", "파일등록 중지 버튼 추가 - 현재 파일 완료 후 안전하게 중단"),
    ("3.1.2", "상단에 파일등록 총 처리 시간 표시 추가"),
    ("3.1.1", "설정 화면에 위키 사이트 주소(wiki_site_url) 입력칸 추가 - 기존엔 없었음"),
    ("3.1.0", "상단 메뉴바 추가 - 도움말 > 프로그램 소개/프로그램 이력 메뉴 신설"),
    ("3.0.14", "Qdrant URL 설정칸에 진짜 플레이스홀더 UX 도입 (빈 값 + 회색 예시)"),
    ("3.0.13", "키 상태 \"정상\" 오판 버그 수정 - 미설정 저장소도 오탐 없이 정확히 판정"),
    ("3.0.12", "TaskGroup 예외 메시지가 실제 원인을 숨기던 문제 수정"),
    ("3.0.11", "자기업데이트 타깃용 버전 게시 (코드 변경 없음)"),
    ("3.0.10", "app.log 도입 + 실행 중 1분마다 자동 업데이트 재확인 기능 추가"),
    ("3.0.9", "자기업데이트 자체 테스트용 버전 게시 (코드 변경 없음)"),
    ("3.0.8", "자기업데이트 실패 원인 진단용 로깅 추가"),
    ("3.0.7", "자기업데이트 테스트용 버전 게시 (코드 변경 없음)"),
    ("3.0.6", "exe 중복 실행 방지 - 단일 인스턴스 잠금 추가"),
    ("3.0.5", "자기업데이트 중복 클릭 시 프로세스 중복 실행되던 버그 수정"),
    ("3.0.4", "자기업데이트 체감 대기시간 단축 (자기 프로세스 즉시 강제종료)"),
    ("3.0.3", "자기업데이트 테스트용 버전 게시 (코드 변경 없음)"),
    ("3.0.2", "자기업데이트 폴더 교체가 항상 실패하던 심각한 버그 수정 (CWD 잠금)"),
    ("3.0.1", "자기업데이트가 config.json 등 사용자 파일을 삭제하던 문제 수정"),
    ("3.0.0", "Windows 배포를 onefile에서 onedir로 전환 (실행 안정성 개선)"),
    ("2.18.3", "자기업데이트 직후 재실행 시 실패하던 문제 완화"),
    ("2.18.2", "청크 크기 조정(1500→1100자)으로 검색 품질 개선"),
    ("2.18.1", "파이썬 미설치 PC에서 pywintypes 오류로 죽던 문제 수정"),
    ("2.18.0", "파일 삭제/키워드 검색삭제를 체크박스 기반 단일 대상 방식으로 개편"),
    ("2.17.3", "\"제안서 자료 저장소\" UI 표기를 \"전략기획실 자료저장소\"로 변경"),
    ("2.17.2", "claude_desktop_config.json 저장이 일부 PC에서 반영 안 되던 문제 수정"),
    ("2.12.0", "저장소 접근 분리 정책에 맞춰 삭제/검색 라우팅 수정"),
    ("2.11.0", "세 번째 저장 대상 \"제안서 자료 저장소\" 추가"),
    ("2.10.0", "시작 시 개인/공용 저장소 키 상태 자동 확인 기능 추가"),
    ("2.9.x", "개인 저장소 파일 삭제 실패 버그 발견 및 수정"),
    ("2.8.x", "위키 로그인 편집 기능 추가, 텍스트 등록 로그 멈춤 버그 수정"),
    ("2.7.0", "설정 화면에서 개인/공용 Qdrant URL 편집 기능 추가"),
    ("2.6.x", "등록 영역 UI 개선, 키워드 검색 결과 필터링 개선"),
    ("2.5.x", "공용(팀 공유) 저장소 추가, 상태 표시줄 스피너 적용"),
]

# OS별 한글 표시가 자연스러운 기본 폰트 (없는 폰트를 지정해도 tkinter가 조용히
# 시스템 기본 폰트로 대체하긴 하지만, 지정 가능한 경우 더 자연스럽게 보이도록)
if sys.platform == "win32":
    KOREAN_FONT = "맑은 고딕"
elif sys.platform == "darwin":
    KOREAN_FONT = "Apple SD Gothic Neo"
else:
    KOREAN_FONT = "NanumGothic"

# 로그/검색 결과용 고정폭 폰트도 OS별로 실제 설치돼 있는 이름으로
if sys.platform == "win32":
    MONO_FONT = "Consolas"
elif sys.platform == "darwin":
    MONO_FONT = "Menlo"
else:
    MONO_FONT = "DejaVu Sans Mono"


class QueueWriter:
    """print()가 쓰는 내용을 줄 단위로 큐에 담아 GUI 스레드가 읽어가게 한다."""

    def __init__(self, q: queue.Queue):
        self.q = q
        self._buf = ""

    def write(self, s: str):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self.q.put(line)

    def flush(self):
        pass


class _Tooltip:
    """마우스를 올리면 잠깐 뒤 설명을 보여주는 단순 툴팁(사용자 요청: "이미지 처리 체크
    부분 적용하려면 어떤 프로그램을 설치해야 하는지 설명을 툴팁으로 반영"). tkinter에는
    툴팁이 기본 내장돼 있지 않아 <Enter>/<Leave>로 직접 구현 - 테두리 없는 작은
    Toplevel을 위젯 바로 아래에 띄우는 흔한 패턴."""

    def __init__(self, widget, text: str, delay_ms: int = 400):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self.tip_window: tk.Toplevel | None = None
        self._after_id: str | None = None
        widget.bind("<Enter>", self._schedule)
        widget.bind("<Leave>", self._hide)

    def _schedule(self, event=None):
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _show(self):
        if self.tip_window or not self.text:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.tip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(
            tw, text=self.text, justify="left", bg="#ffffe0", fg="#333333",
            relief="solid", borderwidth=1, font=(KOREAN_FONT, 9), wraplength=420,
        ).pack(ipadx=6, ipady=4)

    def set_text(self, text: str):
        """4.7.1: 설명 글자를 바꾼다. 떠 있는 창이 있으면 그 글자도 바로 바꾸고(빈 글자면 닫음), 없으면 다음에 뜰 때 적용."""
        self.text = text
        tw = self.tip_window
        if tw is None:
            return
        if not text:
            self._hide()
            return
        try:
            for child in tw.winfo_children():
                if isinstance(child, tk.Label):
                    child.config(text=text)
        except tk.TclError:  # 창이 이미 닫힘
            self.tip_window = None

    def _hide(self, event=None):
        if self._after_id:
            self.widget.after_cancel(self._after_id)
            self._after_id = None
        if self.tip_window:
            self.tip_window.destroy()
            self.tip_window = None


def _add_tooltip(widget, text: str) -> None:
    _Tooltip(widget, text)


def _shorten_text(text, limit: int) -> str:
    """화면 문구가 너무 길어 창 배치를 망가뜨리지 않게 limit자에서 말줄임(4.0.2, QA m3)."""
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[: max(limit - 1, 0)] + "…"


def parse_drop_paths(data: str) -> list[Path]:
    """tkinterdnd2가 넘기는 드롭 문자열 파싱. 공백 포함 경로는 {..}로 감싸져 온다."""
    paths, buf, in_brace = [], "", False
    for ch in data:
        if ch == "{":
            in_brace = True
            buf = ""
        elif ch == "}":
            in_brace = False
            paths.append(buf)
            buf = ""
        elif ch == " " and not in_brace:
            if buf:
                paths.append(buf)
                buf = ""
        else:
            buf += ch
    if buf:
        paths.append(buf)
    return [Path(p) for p in paths if p]


_PLACEHOLDER_FG = "#999999"
_ENTRY_NORMAL_FG = "black"


def _bind_entry_placeholder(entry: tk.Entry, placeholder: str) -> None:
    """Tkinter Entry는 HTML input의 placeholder 속성이 없어 직접 흉내낸다 - 비어있으면
    회색 예시 텍스트를 채워두고, 포커스를 얻으면 지우고, 아무것도 안 쓴 채 포커스를
    잃으면 다시 예시로 되돌린다. 예시가 표시된 상태인지는 entry._is_placeholder로
    표시해두고, 실제 값을 읽을 땐 반드시 _entry_real_value()를 통해서 읽어야
    플레이스홀더 텍스트가 실수로 저장되지 않는다(2026-09-06 사용자 요청 - 예전엔
    예시 URL을 입력칸 기본값으로 직접 채워둬서, 사용자가 key= 부분만 바꾸고 도메인은
    예시 그대로 저장하는 실수로 이어졌음)."""
    entry._is_placeholder = not entry.get()
    if entry._is_placeholder:
        entry.insert(0, placeholder)
        entry.config(fg=_PLACEHOLDER_FG)

    def on_focus_in(_event):
        if entry._is_placeholder:
            entry.delete(0, "end")
            entry.config(fg=_ENTRY_NORMAL_FG)
            entry._is_placeholder = False

    def on_focus_out(_event):
        if not entry.get():
            entry.insert(0, placeholder)
            entry.config(fg=_PLACEHOLDER_FG)
            entry._is_placeholder = True

    entry.bind("<FocusIn>", on_focus_in)
    entry.bind("<FocusOut>", on_focus_out)


def _entry_real_value(entry: tk.Entry) -> str:
    """플레이스홀더가 표시 중이면(사용자가 실제로 입력한 적 없으면) 빈 문자열로,
    아니면 실제 입력값을 반환한다."""
    if getattr(entry, "_is_placeholder", False):
        return ""
    return entry.get().strip()


class _CalendarPopup(tk.Frame):
    """작성날짜 선택용 달력(일요일 시작). 날짜를 고르면 var에 YYYY-MM-DD를 넣고 닫는다.
    Esc, 📅 다시 누르기, 바깥 클릭, 창 크기·스크롤·분할선 변화로 값을 바꾸지 않고 닫힌다.

    4.4.3: 별도 창(Toplevel)이 아니라 본 창 안에 place로 띄우는 Frame이다. 테두리 없는 창 + grab + 강제 포커스는
    닫은 뒤 본 창이 키보드 입력을 돌려받지 못할 수 있었다(macOS에서 보고). 그래서 키보드 포커스를 옮기지 않고
    grab도 쓰지 않는다 - 바깥 클릭은 누른 위젯에 그대로 전달된다. 바깥 클릭·Esc는 본 창 바인딩에 덧붙였다가
    닫을 때 덧붙인 것만 뗀다."""

    WATCH_MS = 100

    def __init__(self, anchor: tk.Widget, var: tk.StringVar):
        self.owner = anchor.winfo_toplevel()
        super().__init__(self.owner, relief="solid", bd=1)
        self.anchor_widget = anchor
        self.var = var
        value = var.get().strip()
        self.selected = (
            _dt.datetime.strptime(value, "%Y-%m-%d").date() if register.is_valid_doc_date(value) else None
        )
        shown = self.selected or _dt.date.today()
        self.year, self.month = shown.year, shown.month
        self._bindings: list[tuple[str, str]] = []
        self._watch_id = None

        header = tk.Frame(self)
        header.pack(fill="x", padx=4, pady=(4, 2))
        for text, months, side in (("«", -12, "left"), ("‹", -1, "left"), ("»", 12, "right"), ("›", 1, "right")):
            tk.Button(header, text=text, width=2, takefocus=0,
                      command=lambda m=months: self.move(m)).pack(side=side)
        self.title_label = tk.Label(header, font=(KOREAN_FONT, 10, "bold"))
        self.title_label.pack(side="left", expand=True)
        self.days_frame = tk.Frame(self)
        self.days_frame.pack(padx=4)
        footer = tk.Frame(self)
        footer.pack(fill="x", padx=4, pady=4)
        tk.Button(footer, text="오늘", takefocus=0,
                  command=lambda: self.choose(_dt.date.today().isoformat())).pack(side="left")
        tk.Button(footer, text="비우기", takefocus=0, command=lambda: self.choose("")).pack(side="right")
        self._draw()
        self._place()
        self.lift()

        self._add_binding("<ButtonPress>", self._on_press)
        self._add_binding("<Escape>", self._on_escape)
        self._layout = self._layout_state()
        self._watch_id = self.after(self.WATCH_MS, self._watch)

    def _place(self):
        """📅 단추 아래(자리가 없으면 위)에, 본 창 밖으로 잘리지 않게 놓는다."""
        self.update_idletasks()
        anchor, owner = self.anchor_widget, self.owner
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        left = anchor.winfo_rootx() - owner.winfo_rootx()
        top = anchor.winfo_rooty() - owner.winfo_rooty()
        y = top + anchor.winfo_height() + 2
        if y + height > owner.winfo_height():
            y = top - height - 2
        x = max(0, min(left, owner.winfo_width() - width))
        y = max(0, min(y, owner.winfo_height() - height))
        self.place(x=x, y=y)

    def _add_binding(self, sequence: str, handler):
        command = self.owner.register(handler)
        script = f'if {{"[{command} %W]" == "break"}} break\n'
        self.owner.tk.call("bind", str(self.owner), sequence, "+" + script)
        self._bindings.append((sequence, command))

    def _remove_bindings(self):
        """덧붙인 줄만 떼고 원래 바인딩은 그대로 둔다(파이썬 버전과 무관하게)."""
        for sequence, command in self._bindings:
            try:
                script = self.owner.tk.call("bind", str(self.owner), sequence)
                kept = "\n".join(line for line in str(script).split("\n") if command not in line)
                self.owner.tk.call("bind", str(self.owner), sequence, kept)
                self.owner.deletecommand(command)
            except tk.TclError:
                pass
        self._bindings = []

    def _inside(self, path: str, widget) -> bool:
        return path == str(widget) or path.startswith(str(widget) + ".")

    def _on_press(self, path: str):
        # 📅 단추는 단추의 command가 닫는다(다시 누르면 닫힘). 나머지 바깥 클릭은 닫기만 하고 그대로 전달
        if not self._inside(path, self) and path != str(self.anchor_widget):
            self.destroy()

    def _on_escape(self, path: str):
        self.destroy()

    def _layout_state(self) -> tuple:
        """달력 위치가 어긋나게 되는 변화(창 크기, 본문 스크롤, 분할선 이동)를 알아내기 위한 값."""
        state = [self.anchor_widget.winfo_rootx() - self.owner.winfo_rootx(),
                 self.anchor_widget.winfo_rooty() - self.owner.winfo_rooty()]
        widget = self.anchor_widget
        while widget is not None:
            state += [widget.winfo_width(), widget.winfo_height()]
            if widget is self.owner:
                break
            widget = widget.master
        return tuple(state)

    def _watch(self):
        self._watch_id = None
        try:
            if self._layout_state() != self._layout:
                self.destroy()
                return
            self._watch_id = self.after(self.WATCH_MS, self._watch)
        except tk.TclError:
            self.destroy()

    def destroy(self):
        if self._watch_id is not None:
            try:
                self.after_cancel(self._watch_id)
            except tk.TclError:
                pass
            self._watch_id = None
        self._remove_bindings()
        super().destroy()

    def move(self, months: int):
        index = self.year * 12 + self.month - 1 + months
        if 12 <= index < 10000 * 12:
            self.year, self.month = index // 12, index % 12 + 1
            self._draw()

    def _draw(self):
        for child in self.days_frame.winfo_children():
            child.destroy()
        self.title_label.config(text=f"{self.year}년 {self.month}월")
        for column, name in enumerate("일월화수목금토"):
            color = "#c0392b" if column == 0 else "#1f5fbf" if column == 6 else "#333333"
            tk.Label(self.days_frame, text=name, fg=color, width=3).grid(row=0, column=column)
        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(self.year, self.month)
        weeks += [[0] * 7] * (6 - len(weeks))  # 달을 넘겨도 팝업 높이가 안 바뀌게 항상 6주
        today = _dt.date.today()
        for row, week in enumerate(weeks, start=1):
            for column, day in enumerate(week):
                if not day:
                    tk.Button(self.days_frame, text="", width=3, relief="flat", state="disabled").grid(
                        row=row, column=column)
                    continue
                date = _dt.date(self.year, self.month, day)
                button = tk.Button(
                    self.days_frame, text=str(day), width=3, relief="flat",
                    command=lambda d=date: self.choose(d.isoformat()),
                )
                if date == self.selected:
                    button.config(bg="#2d7dd2", fg="white")
                elif date == today:
                    button.config(relief="solid", bd=1)
                button.grid(row=row, column=column)

    def choose(self, value: str):
        self.var.set(value)
        self.destroy()


class App:
    # 4.6.0: 머리말 아래 'AI 연결 안내' 줄. 문구의 [도움말]은 실제 메뉴/머리말 단추 이름과 같아야 한다.
    AI_HELP_TEXT = "ⓘ AI(Claude)에서 이 저장소를 쓰는 연결 방법은 [도움말]을 참고하세요."
    # (키, 링크 글자, 여는 곳). 여는 곳이 http(s) 주소면 기본 브라우저로 열고, 아니면 같은 이름의 App 메서드
    # (기존 도움말 안내 창)를 부른다 - 나중에 외부 매뉴얼 주소가 생기면 여기 값만 바꾸면 된다(_open_help_link).
    # 링크 글자는 [도움말] 메뉴의 해당 항목과 같은 창을 연다(메뉴 command와 같은 메서드 - 시험으로 대조).
    AI_HELP_LINKS = (
        ("connect", "VS Code 연결 방법", "_show_connect_vscode_help"),
        ("desktop", "Claude 데스크톱 연결", "_show_connect_desktop_help"),
        ("manual", "매뉴얼", "_show_usage_guide"),
    )

    # 4.5.0: 등록 후 원본 휴지통 이동
    TRASH_CHECK_TEXT = "등록 후 원본 삭제(휴지통으로 이동)"
    _TRASH_HELP_TEXT = (
        "켜면 이번 파일등록(끌어다 놓기·파일 선택·폴더 선택)이 끝난 뒤 놓은 파일·폴더를 휴지통으로 옮깁니다.\n"
        "• 시작할 때 한 번 확인합니다. 옮기는 것은 일반 텍스트(.txt)·마크다운(.md), 그림·개체 없는 .docx, 글자만 있는\n"
        "  .pdf, 빈 파일뿐이고, 그 밖의 형식(.pptx·.xlsx·.hwp·그림 파일 등)은 등록만 하고 원본은 남깁니다.\n"
        "• 등록에 실패했거나 중지로 처리되지 않은 파일은 남겨 [실패 파일 다시 시도]에 씁니다(성공하면 그때 같은 기준으로 옮김).\n"
        "• 영구 삭제는 하지 않습니다. 휴지통을 쓸 수 없는 위치(네트워크·이동식 드라이브 등)는 그대로 둡니다.\n"
        "• 업로드 중지·오류 중단·하나도 등록되지 않으면 아무것도 옮기지 않습니다.\n"
        "• 등록 한 번이 끝나면 이 체크는 다시 꺼집니다."
    )

    # 툴팁("ⓘ" 버튼 팝업과 공유)에 쓰는 "이미지 처리" 안내 - 한 군데만 고치면 되게 상수로 뺌.
    _IMAGE_PROCESSING_HELP_TEXT = (
        "처리하는 그림\n"
        "  문서에 배치된 크기가 페이지(A4) 넓이의 1/3(기본) 이상인 그림만 추출합니다.\n"
        "  그림 파일(.jpg/.png)을 직접 등록하면 크기와 상관없이 처리합니다.\n"
        "  바꾸려면 [설정...] > '이미지 처리 모델' > '추출할 이미지 크기'\n\n"
        "OCR(이미지 속 글자 인식)\n"
        "  Tesseract 엔진 설치 필요(파이썬 패키지와 별도)\n"
        "  Windows: https://github.com/UB-Mannheim/tesseract/wiki 에서 설치\n"
        "  (설치 중 \"Additional language data\"에서 Korean 체크)\n"
        "  기본 경로(C:\\Program Files\\Tesseract-OCR\\)가 아니면 config.json의\n"
        "  tesseract_cmd에 실제 경로를 직접 지정해야 함\n\n"
        "이미지 캡션(의미 설명, 선택)\n"
        "  Ollama 설치: https://ollama.com/download\n"
        "  설치 후 모델 받기: ollama pull moondream\n"
        "  Ollama가 꺼져있거나 모델이 없어도 OCR 텍스트만으로 등록됨\n\n"
        "다른 프로그램 쓰기(4.3.0)\n"
        "  [설정...] > '이미지 처리 모델'에서 글자 읽기·그림 설명 각각\n"
        "  Tesseract/Ollama/LM Studio/Jan/llama.cpp를 고르고 [연결 시험]\n"
        "  자세한 방법: [도움말] > '이미지 처리 모델 연결 방법'\n\n"
        "※ 둘 다 없어도 이미지 자체는 저장되고, 없는 기능만 건너뜁니다."
    )

    def __init__(self, root):
        self.root = root
        # 4.2.0: "밝은 카드형" 화면(ui_theme) - 위젯을 만들기 전에 기본 색·글꼴·ttk 스타일을 적용한다.
        # 위젯·변수·명령은 이전 화면과 1:1로 같고(배치와 모양만 바뀜), 크기는 화면 배율(ui_theme.px)로 환산한다.
        self._ui_scale = ui_theme.apply_theme(root, KOREAN_FONT)
        px = ui_theme.px
        root.title(f"{APP_DISPLAY_NAME} v{APP_VERSION}")
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        # 4.3.0: 기본 높이는 작업 영역(작업 표시줄을 뺀 화면) 높이에 맞춰 최대한 길게(window_layout). 처음에는 제목줄·
        # 메뉴줄 높이를 어림해 두고, 창이 뜬 뒤 실제 높이를 재서 창 아래 테두리·제목줄이 작업 영역 안에 들도록 다시
        # 맞춘다(_fit_default_window). 저장된 크기·위치가 있고 화면 안이면 그것을 복원한다. maxsize는 두지 않는다.
        self._work_area = window_layout.work_area(root)
        saved_state = window_layout.parse_state(register.CONFIG.get("window_state"))
        if saved_state and not window_layout.is_visible(saved_state, screen=(screen_w, screen_h)):
            saved_state = None
        self._saved_window_state = saved_state
        if saved_state:
            root.geometry(f"{saved_state['w']}x{saved_state['h']}+{saved_state['x']}+{saved_state['y']}")
            self._normal_geometry = (saved_state["w"], saved_state["h"], saved_state["x"], saved_state["y"])
        else:
            w, h, x, y = window_layout.default_geometry(self._work_area, px(860), px(60), px(8))
            root.geometry(f"{w}x{h}+{x}+{y}")
            self._normal_geometry = (w, h, x, y)
        root.minsize(min(px(620), screen_w - 40), min(px(440), self._work_area[3] - px(60)))
        root.resizable(True, True)
        root.bind("<Configure>", self._remember_normal_geometry, add="+")

        # 상단 주 메뉴바(사용자 요청) - 지금은 "도움말 > 프로그램 소개" 하나뿐이지만,
        # 앞으로 메뉴가 늘어날 걸 대비해 tk.Menu 구조로 둠.
        menu_bar = tk.Menu(root)
        help_menu = tk.Menu(menu_bar, tearoff=0)
        # 4.2.0: 재디자인된 화면 기준 사용 설명서(글 + 설명용 그림, VS Code 연결 안내와 같은 창)
        help_menu.add_command(label="프로그램 사용 방법", command=self._show_usage_guide)
        help_menu.add_command(label="프로그램 소개", command=self._show_about_dialog)
        help_menu.add_command(label="프로그램 이력", command=self._show_version_history_dialog)
        # 4.2.0: 등록한 저장소를 VS Code의 Claude(Claude Code 확장)에 연결하는 단계별 안내(그림 + 주소/명령 복사)
        help_menu.add_separator()
        help_menu.add_command(label="VS Code의 Claude에 RAG 저장소 연결하기", command=self._show_connect_vscode_help)
        # 4.6.0: Claude 데스크톱 앱 사용자용 안내(claude.ai 커넥터(확인 필요) + 'MCP 연동' 탭이 하는 일)
        help_menu.add_command(label="Claude 데스크톱에 RAG 저장소 연결하기", command=self._show_connect_desktop_help)
        # 4.3.0: 이미지 처리 모델(Tesseract/Ollama/LM Studio/Jan/llama.cpp) 설치·연결 안내
        help_menu.add_command(label="이미지 처리 모델 연결 방법", command=self._show_model_connect_guide)
        # 4.0.2: 상단 업데이트 표시를 못 찾거나 안 보일 때의 대체 진입 경로(사용자 보고 - 키 상태
        # 문구가 길어 업데이트 표시가 화면 밖으로 밀려 업데이트를 시작할 방법이 없었음).
        help_menu.add_separator()
        help_menu.add_command(label="업데이트 확인/설치", command=self._on_menu_check_app_update)
        menu_bar.add_cascade(label="도움말", menu=help_menu)
        root.config(menu=menu_bar)
        self.help_menu = help_menu

        # macOS의 일부 Tcl/Tk 빌드에서는 Entry/Text에 Command-c/v/x/a가
        # 기본 바인딩되어 있지 않아 붙여넣기가 먹지 않는 경우가 있어 명시적으로 등록
        for widget_class in ("Entry", "Text"):
            root.bind_class(widget_class, "<Command-c>", lambda e: e.widget.event_generate("<<Copy>>"))
            root.bind_class(widget_class, "<Command-v>", lambda e: e.widget.event_generate("<<Paste>>"))
            root.bind_class(widget_class, "<Command-x>", lambda e: e.widget.event_generate("<<Cut>>"))
            root.bind_class(widget_class, "<Command-a>", lambda e: e.widget.event_generate("<<SelectAll>>"))
        if sys.platform == "darwin":
            # 한글 입력 상태에서는 keysym이 '??'로 와서 위 바인딩이 맞지 않는다(글자는 e.char에 남음).
            edit_events = {"c": "<<Copy>>", "v": "<<Paste>>", "x": "<<Cut>>", "a": "<<SelectAll>>"}

            def on_command_key(e):
                if e.keysym == "??" and e.char.lower() in edit_events:
                    e.widget.event_generate(edit_events[e.char.lower()])
                    return "break"

            for widget_class in ("Entry", "Text", "TEntry", "TCombobox"):
                root.bind_class(widget_class, "<Command-KeyPress>", on_command_key)

        PAGE = ui_theme.PAGE_BG
        # 4.2.0: 파랑 -> 보라 그라데이션 머리말(제목 + 도움말·개인인증키·설정 단추). 단추는 오른쪽부터 붙는다.
        # 회사 CI(흰색, tools/make_logo_png.py로 만든 고해상도 PNG를 화면 배율에 맞춰 축소)
        self._header_logo = ui_theme.load_logo(connect_help.asset_path("utinfo_ci_white_3x.png"), px(38), master=root)
        header = ui_theme.GradientHeader(
            root, APP_DISPLAY_NAME, f"문서를 AI가 검색할 수 있게 벡터 저장소에 등록합니다 · v{APP_VERSION}",
            logo=self._header_logo)
        header.pack(side="top", fill="x")
        help_button = header.add_button("도움말", None)
        help_button.config(command=lambda b=help_button: help_menu.tk_popup(
            b.winfo_rootx(), b.winfo_rooty() + b.winfo_height()))
        header.add_button("설정...", self.open_settings_dialog)
        # 명시적 사용자 요청("qdrant 벡터 등록 프로그램에서 개인저장소 인증키를 발급하는
        # 기능 추가" - 버튼위치는 상단 툴바, 팝업 하나에 발급/재발급 통합) - 그룹웨어
        # ID/PW로 본인 확인 후 게이트웨이(qdrant_mcp v4.10.0)의 /self-service/issue,
        # /self-service/regenerate를 호출해 개인 키를 자가발급/재발급 받는다.
        header.add_button("개인인증키 발급/재발급...", self.open_self_service_key_dialog)

        # 4.6.0(사용자 요청: "프로그램 상단에 AI 연결방법은 도움말 참조 및 매뉴얼 링크 기능 만들어") - 머리말 바로
        # 아래 안내 한 줄 + 링크(AI_HELP_LINKS). 링크는 오른쪽부터 먼저 pack해 좁은 창에서도 보이게 하고, 안내 문구는
        # 남는 폭에 맞춰 줄바꿈한다(키 상태·업데이트 표시 줄은 그대로 그 아래).
        ai_help_bar = tk.Frame(root, bg=PAGE)
        ai_help_bar.pack(side="top", fill="x", padx=px(14), pady=(px(6), 0))
        self.ai_help_links = {}
        for key, text, _target in reversed(self.AI_HELP_LINKS):
            # Tab으로 옮겨 왔을 때 어느 링크인지 보이게 포커스 테두리(평소엔 배경색과 같아 안 보임)
            link = tk.Label(ai_help_bar, text=text, fg=ui_theme.ACCENT, bg=PAGE, cursor="hand2", takefocus=1,
                            font=(KOREAN_FONT, 9, "bold", "underline"), highlightthickness=1,
                            highlightcolor=ui_theme.ACCENT, highlightbackground=PAGE)
            link.pack(side="right", padx=(px(10), 0))
            for seq in ("<Button-1>", "<Return>", "<space>"):
                link.bind(seq, lambda e, k=key: self._open_help_link(k))
            self.ai_help_links[key] = link
        self.ai_help_label = tk.Label(
            ai_help_bar, text=self.AI_HELP_TEXT, fg=ui_theme.TEXT, bg=PAGE, font=(KOREAN_FONT, 9),
            anchor="w", justify="left")
        self.ai_help_label.pack(side="left", fill="x", expand=True)
        ai_help_bar.bind("<Configure>", lambda e: self.ai_help_label.config(wraplength=max(
            e.width - sum(w.winfo_reqwidth() + px(10) for w in self.ai_help_links.values()) - 4, 150)))

        # 창을 스크롤해도 항상 보이도록 최상단에 고정하는 상태 표시 영역.
        # 4.10.0(사용자 요청): 한 줄에 하나씩 쌓여 파일 끌어다 놓기 영역이 아래로 밀려나던 상태 줄들(업데이트 알림·키 상태·
        # 온톨로지 사용·서버 개념 기능(온톨로지)·개인 저장소 선택·처리 시간·버전)을 한 틀에 가로로 놓고, 창이 좁으면 다음 줄로
        # 넘긴다(ui_theme.FlowFrame). 새 상태 표시는 줄을 새로 만들지 말고 여기에 add()한다.
        flow = ui_theme.FlowFrame(root, gap_x=px(12), gap_y=px(1), bg=PAGE)
        flow.pack(side="top", fill="x", padx=px(14), pady=(px(4), px(4)))
        self.status_flow = flow

        # 명시적 사용자 요청: "업데이트 확인 버튼을 메인UI에 표기하고 실행할때 자동으로
        # 버전체크해서 버전이 다르면 애니메이션으로 표기해줘" - Windows exe로 실행 중일 때만 의미 있음.
        # 4.0.2(사용자 보고): 다른 문구가 길어도 가려지지 않게 맨 앞에 둔다(평소엔 글자가 없어 자리를 차지하지 않음).
        self.app_update_label = tk.Label(flow, text="", font=(KOREAN_FONT, 9, "bold"), cursor="hand2", bg=PAGE)
        flow.add(self.app_update_label, wrap=True)
        self.app_update_label.bind("<Button-1>", lambda e: self._on_click_app_update_label())
        self._app_update_blinking = False
        self._app_update_blink_idx = 0
        self._app_update_manifest_entry = None

        # 명시적 사용자 요청("인증되지 않은 키로 접속할 때 ... 프로그램/GUI 시작 시 한 번",
        # "개인키, 공용키 구분해서 메시지 알려줘") - 개인/공용 저장소 키를 각각 별도로 표시.
        # 초기 텍스트는 "확인 중..."이고, _check_key_status_on_startup()이 백그라운드
        # 스레드에서 register.check_key_status()를 호출해 실제 결과로 갱신한다.
        self.personal_key_status_label = tk.Label(
            flow, text="개인키: 확인 중...", fg="#888888", bg=PAGE, font=(KOREAN_FONT, 8),
        )
        flow.add(self.personal_key_status_label)
        self.shared_key_status_label = tk.Label(
            flow, text="공용키: 확인 중...", fg="#888888", bg=PAGE, font=(KOREAN_FONT, 8),
        )
        flow.add(self.shared_key_status_label)
        self.proposal_key_status_label = tk.Label(
            flow, text="전략기획실키: 확인 중...", fg="#888888", bg=PAGE, font=(KOREAN_FONT, 8),
        )
        flow.add(self.proposal_key_status_label)
        # 4.0.2: 라벨에는 짧은 문구만 두고 전체 사유는 마우스오버 툴팁으로(키·URL은 가린 상태).
        self._key_status_tooltips = {
            "개인": _Tooltip(self.personal_key_status_label, ""),
            "공용": _Tooltip(self.shared_key_status_label, ""),
            "전략기획실": _Tooltip(self.proposal_key_status_label, ""),
        }

        # 4.7.1(사용자 요청: "메인화면에 온톨로지 사용 유무와 연결상태 체크해") - 키 상태 바로 다음. 누르면
        # 설정 > '온톨로지 사용' 탭이 열리는 링크(4.6.0 안내 줄 링크와 같은 방식, 포커스 테두리 포함). 표시는 설정값과
        # 이미 받은 점검 결과만 읽는 순수 표시라 꺼져 있으면 점검·LLM 호출·서버 요청이 없다(_refresh_concept_main_status).
        self.concept_main_label = tk.Label(
            flow, text="온톨로지 사용: – 사용 안 함", fg=ui_theme.SUBTEXT, bg=PAGE, cursor="hand2", takefocus=1,
            font=(KOREAN_FONT, 8, "underline"), anchor="w", justify="left", highlightthickness=1,
            highlightcolor=ui_theme.ACCENT, highlightbackground=PAGE)
        flow.add(self.concept_main_label, wrap=True)
        # 줄에는 상태(색+기호+글자)와 엔진·범위·모델을 바로 보이고, 설명(뜻·사유·마지막 점검·해결 방법)은 기존
        # _Tooltip(테두리 없는 작은 창, focus·grab 없음)으로. 누르거나(창이 열림) 메인 창을 옮기면 바로 닫는다.
        self._concept_main_tooltip = _Tooltip(self.concept_main_label, "")
        for seq in ("<Button-1>", "<Return>", "<space>"):
            self.concept_main_label.bind(seq, self._on_concept_main_click)
        root.bind("<Configure>", lambda e: self._concept_main_tooltip._hide() if e.widget is root else None,
                  add="+")
        # 4.8.5: 등록 시작 때 LLM 연결 확인이 실패하면 상태 표시 영역 바로 아래에 보이는 경고 한 줄(평소엔 숨김 -
        # _refresh_concept_main_status가 _concept_bar 바로 뒤에 pack/pack_forget). 상태 문구만, 키·주소 없음.
        self._concept_bar = flow
        self._concept_warn_padx = px(14)
        self.concept_llm_warn_label = tk.Label(root, text="", fg=ui_theme.WARNING, bg=PAGE, font=(KOREAN_FONT, 8),
                                               anchor="w", justify="left")
        flow.bind("<Configure>", lambda e: self.concept_llm_warn_label.config(
            wraplength=max(e.width - 8, 150)), add="+")
        self._refresh_concept_main_status()
        self._build_server_concept_bar(flow)  # 4.8.4: 서버 개념 기능(온톨로지) 상태(온톨로지 사용 바로 다음)
        self._build_concept_optin_bar(flow)  # 4.9.0: 내 개인 저장소 개념 기능 선택(그 다음)

        # 사용자 요청: "UI 상단에 등록된 자료 총 처리 시간 표시해줘" - 등록 중엔 1초마다
        # 갱신되며 실시간으로 올라가고, 끝나면 그 시점 값에 멈춘 채로(다음 등록 시작 전까지) 남아있는다.
        self.elapsed_time_label = tk.Label(flow, text="", fg="#888888", bg=PAGE, font=(KOREAN_FONT, 8))
        flow.add(self.elapsed_time_label)
        flow.add(tk.Label(flow, text=f"v{APP_VERSION}", fg="#8a94a6", bg=PAGE, font=(KOREAN_FONT, 8)))
        self._registration_running = False
        self._registration_start_time = 0.0
        self._registration_stop_event = threading.Event()

        # 4.2.0: 위쪽(입력·기능 카드, 스크롤)과 아래쪽(진행·결과, 고정)을 위아래로 나누고 경계를 끌어서
        # 크기를 바꿀 수 있게 했다(작은 화면에서 로그/카드 비율 조절). 진행 상태 로그가 항상 보이는 구조는 그대로.
        # 4.3.0: 경계를 두껍게(px(8)) 하고, 아래 영역 맨 위에 점 3개 손잡이(커서 ↕)를 둬서 끌기 쉽게 했다. 창을 늘리면
        # 늘어난 높이가 위(입력 카드)와 아래(진행·로그)에 나뉜다(둘 다 stretch="always" - 로그·파일별 상태도 커짐).
        paned = tk.PanedWindow(root, orient="vertical", bg="#dfe5f0", bd=0, sashwidth=px(8), sashrelief="flat",
                               showhandle=False, sashcursor="sb_v_double_arrow")
        paned.pack(side="top", fill="both", expand=True)
        self.paned = paned
        scroll_outer = tk.Frame(paned, bg=PAGE)
        bottom_pane = tk.Frame(paned, bg=PAGE)
        paned.add(scroll_outer, stretch="always", minsize=px(110))
        paned.add(bottom_pane, stretch="always", minsize=px(150))
        self.sash_grip = self._build_sash_grip(bottom_pane, paned)
        self.sash_grip.pack(side="top", fill="x")

        # --- 아래 고정 영역: 진행 · 결과 카드 ---
        progress_card = ui_theme.RoundedCard(bottom_pane, "진행 · 결과", step="3", fill=True)
        progress_card.pack(fill="both", expand=True, padx=px(10), pady=(0, px(10)))
        pbody = progress_card.body
        # 4.2.0(데이터 송수신 시각화): 단계 표시 + 내 PC -> 저장소 흐름 애니메이션(작업 중에만 타이머)
        self.transfer = transfer_status.TransferTracker()
        self._transfer_token = 0
        self._transfer_finish_pending = False
        self._transfer_saved_progress = None
        self._transfer_file_rows: list = []
        self.transfer_view = ui_theme.TransferView(pbody, height=92)
        self.transfer_view.set_state(
            active=False, stages=list(transfer_status.UPLOAD_STAGES), stage=-1, target="저장소",
            idle_text="대기 중 - 파일을 끌어다 놓거나 [파일 선택...]을 누르면 등록이 시작됩니다",
        )

        progress_frame = tk.Frame(pbody)
        self.progress_bar = ttk.Progressbar(
            progress_frame, mode="determinate", maximum=100, style="Accent.Horizontal.TProgressbar",
        )
        self.progress_bar.pack(side="left", fill="x", expand=True)
        self.progress_label = tk.Label(progress_frame, text="0%", width=5, anchor="e", font=(KOREAN_FONT, 9, "bold"))
        self.progress_label.pack(side="left", padx=(8, 0))
        # 4.2.0: 진행 화면의 [업로드 중지](사용자 요청) - 등록(업로드) 중에만 활성화. 누르면 확인 후 작업 스레드에
        # 중지 신호(threading.Event)를 보내고, 작업은 다음 확인 지점(페이지·이미지, 묶음 전송 사이, 재시도 대기,
        # 다음 파일 시작 전)에서 스스로 멈춘다. 이미 보낸 요청은 응답을 기다린다(그동안 "중지하는 중…").
        # (예전 화면의 파일등록 카드 "중지" 버튼을 이 자리로 옮김 - 같은 위젯·같은 명령)
        self.stop_registration_button = ui_theme.make_button(
            progress_frame, self.STOP_BUTTON_TEXT, self.stop_registration, kind="danger", state="disabled",
        )
        self.stop_registration_button.pack(side="left", padx=(px(10), 0))
        _add_tooltip(self.stop_registration_button,
                     "등록(업로드) 중에만 누를 수 있습니다. 이미 저장된 분량은 서버에 남고, 결과에 파일별로 "
                     "완료 / 일부만 저장 / 시작 안 함이 표시됩니다.")
        # 4.5.0(사용자 요청): 파일등록이 끝난 뒤 실패한 파일(+ 업로드 중지·오류 중단으로 시작하지 않은 파일)만 같은 저장소·
        # 같은 메타정보로 다시 등록. 완료·일부러 건너뜀·일부만 저장된 파일은 다시 보내지 않는다.
        self._retry_state: dict | None = None
        self.retry_failed_button = ui_theme.make_button(
            progress_frame, self.RETRY_BUTTON_TEXT, self.retry_failed_files, state="disabled",
        )
        self.retry_failed_button.pack(side="left", padx=(px(6), 0))
        _add_tooltip(self.retry_failed_button,
                     "파일등록이 끝난 뒤 등록에 실패한 파일이 있으면 누를 수 있습니다. 실패한 파일과 중지·중단으로 시작하지 "
                     "않은 파일만 처음과 같은 저장소·메타정보로 다시 등록합니다(완료·건너뜀·일부만 저장된 파일은 제외).")

        detail_frame = tk.Frame(pbody)
        self.file_progress_label = tk.Label(detail_frame, text="파일 -/-", fg="#333333", anchor="w")
        self.file_progress_label.pack(side="left")
        self.unit_progress_label = tk.Label(detail_frame, text="", fg="#333333", anchor="w")
        self.unit_progress_label.pack(side="left", padx=(16, 0))
        # 파일별 상태 개수(색으로 구분): 대기/진행/완료/실패
        self.transfer_count_labels = {}
        for key in (transfer_status.FILE_FAILED, transfer_status.FILE_DONE,
                    transfer_status.FILE_RUNNING, transfer_status.FILE_WAITING):
            lbl = tk.Label(detail_frame, text="", fg=ui_theme.STATUS_COLORS[key], font=(KOREAN_FONT, 9, "bold"))
            lbl.pack(side="right", padx=(px(8), 0))
            self.transfer_count_labels[key] = lbl

        # 4.10.0: 서버에 실제로 반영된 수(서버 4.28.4 이상에서 등록 중에만 조회, 값이 없으면 숨김)
        self.ingest_status_label = tk.Label(pbody, text="", fg=ui_theme.SUBTEXT, anchor="w", justify="left",
                                            font=(KOREAN_FONT, 8))
        pbody.bind("<Configure>", lambda e: self.ingest_status_label.config(wraplength=max(e.width - 10, 200)), add="+")
        _add_tooltip(self.ingest_status_label, self._INGEST_STATUS_TIP)
        self._ingest_detail_frame = detail_frame
        self._ingest_monitor = ingest_status.IngestMonitor(APP_VERSION)
        self._ingest_run = None
        self.transfer_result_label = tk.Label(pbody, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9, "bold"))
        pbody.bind("<Configure>", lambda e: self.transfer_result_label.config(wraplength=max(e.width - 10, 200)),
                   add="+")

        lower = tk.Frame(pbody)
        files_frame = tk.Frame(lower)
        files_frame.pack(side="left", fill="y", padx=(0, px(8)))
        tk.Label(files_frame, text="파일별 상태", fg=ui_theme.SUBTEXT, anchor="w").pack(fill="x")
        self.transfer_file_tree = ttk.Treeview(files_frame, columns=("status",), show="tree", height=2,
                                               selectmode="none")
        self.transfer_file_tree.column("#0", width=px(170), stretch=True)
        self.transfer_file_tree.column("status", width=px(110), anchor="center", stretch=False)
        for key, color in ui_theme.STATUS_COLORS.items():
            self.transfer_file_tree.tag_configure(key, foreground=color)
        self.transfer_file_tree.pack(fill="y", expand=True)

        log_frame = tk.Frame(lower)
        log_frame.pack(side="left", fill="both", expand=True)
        tk.Label(log_frame, text="진행 상태 / 오류", fg=ui_theme.SUBTEXT, anchor="w").pack(fill="x")
        list_frame = tk.Frame(log_frame)
        list_frame.pack(fill="both", expand=True)
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")
        self.listbox = tk.Listbox(list_frame, height=2, yscrollcommand=scrollbar.set,
                                  font=(MONO_FONT, 9))
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)
        # 배치: 높이가 모자라면(작은 화면·큰 배율) 파일별 상태·로그를 먼저 보장하고 흐름 그림이 줄어들게,
        # 아래쪽 항목부터 side="bottom"으로 쌓는다(화면 순서는 그대로: 흐름 → 막대 → 개수 → 요약 → 목록·로그).
        lower.pack(side="bottom", fill="both", expand=True, pady=(px(4), 0))
        self.transfer_result_label.pack(side="bottom", fill="x", pady=(px(2), 0))
        detail_frame.pack(side="bottom", fill="x", pady=(px(2), 0))
        progress_frame.pack(side="bottom", fill="x", pady=(px(4), 0))
        self.transfer_view.pack(side="top", fill="x")

        # --- 여기부터는 스크롤 가능한 위쪽 영역 (등록/삭제 카드들) ---
        canvas = tk.Canvas(scroll_outer, highlightthickness=0, bg=PAGE)
        outer_scrollbar = tk.Scrollbar(scroll_outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=outer_scrollbar.set)
        if sys.platform == "darwin":
            # 기본 1단위는 창 높이의 1/10이라 delta를 그대로 곱하면 너무 빠르다
            canvas.configure(yscrollincrement=ui_theme.px(5))
        outer_scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        top = tk.Frame(canvas, bg=PAGE)
        canvas_window = canvas.create_window((0, 0), window=top, anchor="nw")
        top.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(canvas_window, width=e.width))
        # 마우스가 스크롤 영역 위에 있을 때만 휠 스크롤을 가로챈다 (하단 로그 리스트박스 등
        # 다른 위젯의 자체 휠 스크롤과 충돌하지 않도록 진입/이탈 시에만 bind_all).
        canvas.bind("<Enter>", lambda e: canvas.bind_all(
            "<MouseWheel>", lambda ev: canvas.yview_scroll(ui_theme.wheel_steps(ev.delta), "units")
        ))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))

        def card(title, step="", accent=ui_theme.ACCENT, subtitle=""):
            c = ui_theme.RoundedCard(top, title, step=step, accent=accent, subtitle=subtitle)
            c.pack(fill="x", padx=px(10), pady=(px(8), 0))
            return c.body

        # --- 카드 1: 등록 대상 + 문서 정보(메타정보) ---
        # 파일을 끌어다 놓거나 고르는 즉시 등록이 시작되므로(기존 동작), 저장소와 문서 정보는 파일보다 먼저 정한다.
        meta_body = card("등록 대상 · 문서 정보", step="1", subtitle="먼저 저장소를 고르고 문서 정보를 입력하세요")

        # 개인/공용 체크박스는 파일/폴더/드래그앤드롭/텍스트 붙여넣기 등록 전부에 적용되는
        # 가장 중요한 설정이라 맨 위에 배치 (등록 전에 먼저 확인하게 함)
        target_frame = tk.Frame(meta_body)
        target_frame.pack(fill="x", pady=(0, px(4)))
        # 개인/공용은 서로 독립적인 체크박스 - 둘 다 체크하면 같은 내용을 두 저장소 모두에 등록.
        self.personal_store_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            target_frame, text="개인 저장소에 등록",
            variable=self.personal_store_var, font=(KOREAN_FONT, 10, "bold"),
            command=lambda: self._on_store_checked("개인"),
        ).pack(side="left")
        # 공용 저장소는 팀 전체가 보게 되므로 실수로 올리는 일이 없도록 기본값은 항상 꺼짐
        self.shared_store_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            target_frame, text="공용 저장소에 등록",
            variable=self.shared_store_var, font=(KOREAN_FONT, 10, "bold"),
            command=lambda: self._on_store_checked("공용"),
        ).pack(side="left", padx=(15, 0))
        # 명시적 사용자 요청("벡터 공용 저장소를 한개 더 만들고 싶어, 저장소 이름은
        # proposal_data") - 팀 공용 저장소(utinfo_docs)와는 별도인 두 번째 공용 저장소.
        self.proposal_store_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            target_frame, text="전략기획실 자료저장소 등록",
            variable=self.proposal_store_var, font=(KOREAN_FONT, 10, "bold"),
            command=lambda: self._on_store_checked("전략기획실"),
        ).pack(side="left", padx=(15, 0))

        self._build_doc_meta_section(meta_body, canvas)

        # --- 카드 2: 파일 등록(끌어다 놓기 / 선택 = 등록 시작) ---
        qdrant_frame = card("벡터저장소 파일등록", step="2", subtitle="끌어다 놓거나 선택하면 바로 등록됩니다")
        self.drop_label = tk.Label(
            qdrant_frame,
            text="여기로 파일/폴더를 드래그 앤 드롭하면 Qdrant에 등록\n(여러 개 동시 선택 가능)",
            relief="flat", bd=0, bg=ui_theme.ACCENT_SOFT, fg=ui_theme.ACCENT,
            highlightthickness=2, highlightbackground="#a9b8ff",
            font=(KOREAN_FONT, 12), justify="center",
            height=5 if self._work_area[3] >= px(900) else 3,
            # 4.10.0: 낮은 화면에서는 영역을 낮춰 스크롤을 줄인다. 그래도 작업 영역이 대략 900px(배율 환산)보다 낮으면 첫
            # 화면에 다 들어오지 않는다(place_sash가 아래 진행·결과 카드를 우선함)
        )
        self.drop_label.pack(fill="x", pady=(0, px(8)))
        # 4.10.0: 카드 1에 있던 설명 줄 - 세로 공간을 줄이려고 툴팁으로 옮김
        _add_tooltip(self.drop_label, "문서를 Qdrant 벡터DB에 등록해서 AI가 내용을 검색하고 답변에 활용할 수 있게 합니다")

        btn_frame = tk.Frame(qdrant_frame)
        btn_frame.pack(fill="x")
        ui_theme.make_button(btn_frame, "파일 선택...", self.browse_files, kind="primary").pack(side="left")
        ui_theme.make_button(btn_frame, "폴더 선택...", self.browse_folder, kind="primary").pack(side="left", padx=5)
        # (4.2.0: 여기 있던 "중지" 버튼은 아래 '진행 · 결과' 카드의 [업로드 중지]로 옮김)

        # GUI 기본값은 항상 꺼짐(체크 안 함) - 이미지 처리는 느리므로 필요할 때만 켜서 사용
        self.process_images_var = tk.BooleanVar(value=False)
        process_images_check = tk.Checkbutton(
            btn_frame, text="이미지 처리(추출/OCR/캡션)", variable=self.process_images_var,
        )
        process_images_check.pack(side="left", padx=10)
        _add_tooltip(process_images_check, self._IMAGE_PROCESSING_HELP_TEXT)
        # 사용자 요청: 항상 보이는 작은 버튼으로 같은 안내를 복사 가능한 팝업으로도 제공(툴팁은 그대로 둠).
        tk.Button(
            btn_frame, text="ⓘ", width=2, command=self._show_image_processing_help,
        ).pack(side="left")

        self.status_label = tk.Label(btn_frame, text="● 대기 중", fg="#555555")
        self.status_label.pack(side="right")

        # 4.5.0(사용자 요청): 등록이 끝나면 끌어다 놓거나 선택한 원본을 휴지통으로 옮긴다. 기본은 꺼짐, 저장하지 않으며
        # 등록 한 번이 끝나면 다시 꺼진다(source_trash.py 안전 규칙 참고). 파일등록(끌어다 놓기·파일 선택·폴더 선택)에만 적용.
        trash_frame = tk.Frame(qdrant_frame)
        trash_frame.pack(fill="x", pady=(px(4), 0))
        self.trash_originals_var = tk.BooleanVar(value=False)
        self.trash_originals_check = tk.Checkbutton(
            trash_frame, text=self.TRASH_CHECK_TEXT, variable=self.trash_originals_var,
        )
        self.trash_originals_check.pack(side="left")
        _add_tooltip(self.trash_originals_check, self._TRASH_HELP_TEXT)

        # 4.10.0: 검색 품질 점검(search_quality.py) - 단추를 누르면 같은 카드 안에 펼쳐진다(새 창 없음)
        # 4.11.0(사용자 요청): 아래쪽에 있어 찾기 어렵다고 해 파일등록 바로 다음으로 옮김
        self._build_quality_section(card("검색 품질 점검"))

        paste_frame = card("벡터저장소 텍스트 등록")

        # 4.4.2: 메타정보 적용 범위 안내(창이 좁으면 줄바꿈). 작성날짜 기본값은 text_doc_context 참고.
        self.paste_meta_note = tk.Label(
            paste_frame, fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left",
            text="위 메타정보(사업명·프로젝트 코드·문서유형·태그 등)가 텍스트 등록에도 함께 적용됩니다. "
                 "작성날짜를 비우면 파일 수정일 대신 등록한 날짜가 들어갑니다.")
        self.paste_meta_note.pack(fill="x", pady=(0, px(4)))
        self.paste_meta_note.bind(
            "<Configure>", lambda e: e.widget.config(wraplength=max(e.width - 4, 200)))

        paste_title_frame = tk.Frame(paste_frame)
        paste_title_frame.pack(fill="x", pady=(0, 2))
        tk.Label(paste_title_frame, text="제목:").pack(side="left")
        self.paste_title_entry = tk.Entry(paste_title_frame)
        self.paste_title_entry.pack(side="left", fill="x", expand=True, padx=(5, 0), ipady=2)

        paste_text_toolbar = tk.Frame(paste_frame)
        paste_text_toolbar.pack(fill="x", pady=(2, 0))
        tk.Label(paste_text_toolbar, text="본문:").pack(side="left")
        tk.Button(
            paste_text_toolbar, text="붙여넣기",
            command=lambda: self._paste_from_clipboard(self.paste_text),
        ).pack(side="right")

        paste_text_frame = tk.Frame(paste_frame)
        paste_text_frame.pack(fill="x", pady=(2, 0))
        paste_scrollbar = tk.Scrollbar(paste_text_frame)
        paste_scrollbar.pack(side="right", fill="y")
        self.paste_text = tk.Text(
            paste_text_frame, height=6, wrap="word", yscrollcommand=paste_scrollbar.set,
        )
        self.paste_text.pack(side="left", fill="both", expand=True)
        paste_scrollbar.config(command=self.paste_text.yview)

        ui_theme.make_button(paste_frame, "텍스트 등록", self.start_pasted_registration, kind="primary").pack(
            anchor="e", pady=(px(6), 0)
        )

        delete_frame = card("벡터저장소 파일 단위삭제(되돌릴 수 없음)", accent=ui_theme.DANGER)

        delete_row = tk.Frame(delete_frame)
        delete_row.pack(fill="x")
        tk.Label(delete_row, text="삭제할 파일:").pack(side="left")
        self.delete_source_entry = tk.Entry(delete_row)
        self.delete_source_entry.pack(side="left", fill="x", expand=True, padx=(5, 5), ipady=2)
        tk.Button(delete_row, text="파일 선택...", command=self.browse_delete_source).pack(side="left")
        ui_theme.make_button(delete_row, "삭제", self.start_delete, kind="danger").pack(side="left", padx=(5, 0))

        # 명시적 사용자 요청: 상단 개인/공용/전략기획실 체크박스 중 정확히 1개가 켜져 있을
        # 때 그 저장소 하나를 대상으로 검색/삭제하는 섹션 하나로 통합.
        search_frame = card("키워드로 검색해서 삭제 (되돌릴 수 없음)", accent=ui_theme.DANGER)
        tk.Label(
            search_frame,
            text="상단 개인/공용/전략기획실 체크박스 중 정확히 1개를 체크한 상태에서 검색/삭제됩니다",
            fg=ui_theme.SUBTEXT, anchor="w",
        ).pack(fill="x")

        search_row = tk.Frame(search_frame)
        search_row.pack(fill="x", pady=px(5))
        tk.Label(search_row, text="검색어:").pack(side="left")
        self.search_entry = tk.Entry(search_row)
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(5, 5), ipady=2)
        self.search_entry.bind("<Return>", lambda e: self.start_search())
        tk.Button(search_row, text="검색", command=self.start_search).pack(side="left")

        search_result_frame = tk.Frame(search_frame)
        search_result_frame.pack(fill="x")
        search_scrollbar = tk.Scrollbar(search_result_frame)
        search_scrollbar.pack(side="right", fill="y")
        self.search_listbox = tk.Listbox(
            search_result_frame, height=5, selectmode="extended",
            yscrollcommand=search_scrollbar.set, font=(MONO_FONT, 9),
        )
        self.search_listbox.pack(side="left", fill="both", expand=True)
        search_scrollbar.config(command=self.search_listbox.yview)
        self.search_results: list[dict] = []
        self.search_target: str | None = None  # 검색 당시 대상이었던 저장소("personal"/"shared"/"proposal")

        ui_theme.make_button(search_frame, "선택 항목 삭제", self.start_delete_selected, kind="danger").pack(
            anchor="e", pady=(px(6), 0))

        # 명시적 사용자 요청("사용자 등록 윈도우 프로그램에서 내 개인 저장소만 보고 싶어") -
        # 게이트웨이의 qdrant_list_mine을 호출해서 파일(source)별로 묶어 보여주는 팝업.
        my_storage_frame = card("내 개인 저장소 보기")
        tk.Button(
            my_storage_frame, text="내 저장소 목록 보기...", command=self.open_my_storage_popup,
        ).pack(anchor="w")

        # --- 위키 문서 등록 (wiki_upload.py, MediaWiki 자동 업로드) ---
        wiki_frame = card("위키 문서 등록", accent=ui_theme.PURPLE)
        # 4.3.0: 위키 연결 상태(시작할 때 한 번, 설정 저장 후 다시 - "URL 목록으로 위키 등록" 카드와 공유)
        self.wiki_status_labels = []
        wiki_status = tk.Label(wiki_frame, text="위키: " + connection_checks.CHECKING_TEXT, anchor="w",
                               font=(KOREAN_FONT, 9, "bold"), fg="#888888")
        wiki_status.pack(fill="x", pady=(0, px(4)))
        self.wiki_status_labels.append(wiki_status)

        self.wiki_drop_label = tk.Label(
            wiki_frame,
            text="여기로 파일/폴더를 드래그 앤 드롭하면 위키에 업로드\n(여러 개 동시 선택 가능)",
            relief="flat", bd=0, height=4, bg=ui_theme.PAGE_BG, fg=ui_theme.PURPLE,
            highlightthickness=2, highlightbackground="#c5c9f0",
            font=(KOREAN_FONT, 11), justify="center",
        )
        self.wiki_drop_label.pack(fill="x", pady=(0, px(6)))

        wiki_btn_frame = tk.Frame(wiki_frame)
        wiki_btn_frame.pack(fill="x")
        tk.Button(wiki_btn_frame, text="파일 선택...", command=self.browse_wiki_files).pack(side="left")
        tk.Button(wiki_btn_frame, text="폴더 선택...", command=self.browse_wiki_folder).pack(side="left", padx=5)
        # 기본값은 항상 꺼짐(체크 안 함) - 첨부 업로드는 위키 서버 용량/속도 부담이 있어 필요할 때만 켜서 사용
        self.wiki_attach_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            wiki_btn_frame, text="첨부파일 업로드", variable=self.wiki_attach_var,
        ).pack(side="left", padx=(10, 0))

        wiki_category_row = tk.Frame(wiki_frame)
        wiki_category_row.pack(fill="x", pady=(px(5), 0))
        tk.Label(wiki_category_row, text="현재 분류:").pack(side="left")
        self.wiki_category_var = tk.StringVar(value=wiki_upload.get_wiki_config()["wiki_category"])
        tk.Label(wiki_category_row, textvariable=self.wiki_category_var, fg="#0a5", anchor="w").pack(
            side="left", fill="x", expand=True, padx=(5, 5)
        )
        tk.Button(wiki_category_row, text="분류선택", command=self.choose_wiki_category).pack(side="left")
        tk.Button(wiki_category_row, text="분류텍스트 입력", command=self.type_wiki_category).pack(
            side="left", padx=(5, 0)
        )

        # --- URL 목록으로 위키 등록 (sites.txt 형식을 파일 대신 텍스트박스에 붙여넣기) ---
        site_frame = card("URL 목록으로 위키 등록", accent=ui_theme.PURPLE)
        site_wiki_status = tk.Label(site_frame, text="위키: " + connection_checks.CHECKING_TEXT, anchor="w",
                                    font=(KOREAN_FONT, 9, "bold"), fg="#888888")
        site_wiki_status.pack(fill="x", pady=(0, px(4)))
        self.wiki_status_labels.append(site_wiki_status)

        site_label_row = tk.Frame(site_frame)
        site_label_row.pack(fill="x")
        tk.Label(
            site_label_row, text="제목 한 줄, URL 한 줄을 번갈아 붙여넣으세요 (빈 줄/# 주석은 무시됨)",
            fg=ui_theme.SUBTEXT, anchor="w",
        ).pack(side="left", fill="x", expand=True)
        tk.Button(
            site_label_row, text="붙여넣기",
            command=lambda: self._paste_from_clipboard(self.site_text),
        ).pack(side="right")

        site_text_frame = tk.Frame(site_frame)
        site_text_frame.pack(fill="x", pady=(2, 5))
        site_scrollbar = tk.Scrollbar(site_text_frame)
        site_scrollbar.pack(side="right", fill="y")
        self.site_text = tk.Text(
            site_text_frame, height=8, wrap="word", yscrollcommand=site_scrollbar.set,
        )
        self.site_text.pack(side="left", fill="both", expand=True)
        site_scrollbar.config(command=self.site_text.yview)

        site_category_row = tk.Frame(site_frame)
        site_category_row.pack(fill="x")
        tk.Label(site_category_row, text="분류:").pack(side="left")
        self.site_category_var = tk.StringVar(value=wiki_upload.SITE_UPLOAD_DEFAULT_CATEGORY)
        self.site_category_entry = tk.Entry(site_category_row, textvariable=self.site_category_var)
        self.site_category_entry.pack(side="left", fill="x", expand=True, padx=(5, 5), ipady=2)
        ui_theme.make_button(site_category_row, "URL 위키에 업로드", self.start_site_upload,
                             kind="primary").pack(side="left")
        tk.Frame(top, bg=PAGE, height=px(10)).pack(fill="x")  # 마지막 카드 아래 여백

        def place_sash():
            # 처음 열 때 아래 '진행 · 결과' 카드가 잘리지 않게 경계 위치를 카드 높이에 맞춘다(위쪽은 최소 높이 보장).
            try:
                root.update_idletasks()
                total = paned.winfo_height()
                # 목록·로그는 최소 높이(2줄)로 만들어 두고(좁을 때 흐름 그림·막대가 밀려나지 않게), 여유가 있으면
                # 몇 줄 더 보이도록 경계를 내린다(큰 화면 6줄, 작은 화면 4줄 정도)
                extra = px(60) if screen_h >= 900 else px(16)
                want = progress_card.body.winfo_reqheight() + progress_card.chrome_height() + px(12) + extra
                # 작은 화면(예: 1366x768에 배율 150%)에서는 아래 카드(로그 포함)를 우선 보여 주고 위쪽은 스크롤로 본다
                y = max(total - want, min(px(130), total // 2))
                # 4.10.0: 끌어다 놓기 영역이 잘리면 위 여유(extra)만큼은 위쪽에 양보한다
                drop_bottom = self.drop_label.winfo_rooty() + self.drop_label.winfo_height() - scroll_outer.winfo_rooty()
                if y < drop_bottom:
                    y = max(y, min(drop_bottom + px(6), total - want + extra))
                saved = self._saved_window_state
                if saved and saved.get("bottom"):  # 4.3.0: 지난번 경계 위치(아래 영역 높이) 복원
                    y = total - saved["bottom"]
                paned.sash_place(0, 0, min(max(y, px(110)), max(total - px(150), px(110))))
            except tk.TclError:
                pass

        def first_layout():
            if self._saved_window_state is None:
                self._fit_default_window()
            elif self._saved_window_state.get("zoomed") and sys.platform == "win32":
                try:
                    root.state("zoomed")
                except tk.TclError:
                    pass
            root.after(100, place_sash)
        root.after(100, first_layout)

        # MCP 연동(PMS/그룹웨어/MediaWiki) 설정은 별도 섹션이 아니라 상단 "설정..." 버튼
        # 화면(탭)에 통합되어 있음 - open_settings_dialog() 참고.
        self.mcp_cfg_widgets: dict[str, dict] = {}

        if DND_AVAILABLE:
            self.drop_label.drop_target_register(DND_FILES)
            self.drop_label.dnd_bind("<<Drop>>", self.on_drop)
            self.wiki_drop_label.drop_target_register(DND_FILES)
            self.wiki_drop_label.dnd_bind("<<Drop>>", self.on_wiki_drop)
        else:
            self.drop_label.config(
                text="드래그 앤 드롭을 쓰려면 'pip install tkinterdnd2' 필요\n"
                     "(지금은 아래 버튼으로 파일/폴더를 선택하세요)"
            )
            self.wiki_drop_label.config(text="드래그 앤 드롭을 쓰려면 'pip install tkinterdnd2' 필요")

        self.msg_queue: queue.Queue[str] = queue.Queue()
        self.progress_queue: queue.Queue[dict] = queue.Queue()
        self.busy = False
        self._confirming_doc_meta = False
        self._status_base = ""
        self._spinner_idx = 0
        self.root.after(100, self.poll_queue)
        threading.Thread(target=self._check_key_status_on_startup, daemon=True).start()
        self.root.after(300, self._check_wiki_main_status)  # 4.3.0: 위키 연결 상태(시작할 때 한 번)
        self._concept_startup_check()  # 4.7.0: 온톨로지 사용을 켠 경우에만 10초 뒤 점검(꺼져 있으면 아무것도 안 함)
        # 4.8.4: 서버 개념 기능(온톨로지) 상태(읽기 전용 - 온톨로지 사용 설정과 무관, 주소가 있는 저장소만 백그라운드로 한 번)
        self._refresh_server_concept_status()
        update_failure = self_update.cleanup_stale_update_files()
        # 4.0.0: 설치 프로그램 방식 업데이트의 결과 판정(마커)과 _update 정리, 설치 상태 안내.
        # 시작 시 안내창들은 한 콜백에서 순서대로 띄운다(겹쳐 뜨지 않게).
        startup_notices = []
        installer_result = self_update.process_pending_update(APP_VERSION)
        if installer_result and installer_result["result"] == "failure":
            startup_notices.append(lambda: self._show_installer_failure_notice(installer_result))
        elif installer_result:
            self.log(f"[안내] 업데이트 완료: v{installer_result['from_version']} -> v{APP_VERSION}")
        if getattr(sys, "frozen", False) and sys.platform == "win32":
            install_state = self_update.get_install_state()
            app_logger.info("설치 상태: %s", install_state)
            if install_state["state"] == "other_location":
                startup_notices.append(lambda: self._show_other_location_notice(install_state))
            elif self_update.should_show_bridge_notice():
                startup_notices.append(self._show_bridge_notice)
        threading.Thread(target=self._check_app_update_on_startup, daemon=True).start()
        if update_failure:
            self.root.after(500, lambda: self._show_update_failure_notice(update_failure))
        if startup_notices:
            self.root.after(600, lambda: [show() for show in startup_notices])
        if register.CONFIG_READ_FAILED:
            self.root.after(800, self._show_config_read_failure_notice)
        # 4.2.0: 업로드 중에 창을 닫으면 [업로드 중지]와 같은 확인·중지 흐름을 거친다
        self._close_after_stop = False
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_request)

    def _show_update_failure_notice(self, notice: dict):
        """이전 자동 업데이트가 폴더 교체에 실패해 배치 스크립트가 이 (기존) 프로그램을 다시
        실행한 경우, 말없이 예전 버전이 뜨면 이유를 알 수 없으므로 안내한다."""
        m = re.search(r"stage=([A-Za-z0-9_]+)", notice.get("detail") or "")
        stage = m.group(1) if m else ""
        if stage == "move_old_failed_after_30_retries":
            reason = "설치 폴더가 다른 프로그램에서 사용 중이라 새 버전으로 교체하지 못했고, "
            action = ("프로그램을 완전히 종료한 뒤(작업 관리자에서 utinfo_vdr.exe, mediawiki-mcp-server-windows.exe "
                      "종료) 다시 업데이트를 시도하세요.")
        elif stage == "move_new_failed":
            reason = "받은 새 버전 폴더를 설치 위치로 옮기지 못해(기존 폴더는 복원함) "
            action = ("탐색기/백신이 설치 폴더 주변을 열어 두고 있지 않은지 확인하고 프로그램을 완전히 종료한 뒤 "
                      "다시 업데이트를 시도하세요.")
        elif stage == "app_dir_invalid":
            reason = "현재 설치 폴더 구성(실행 파일/_internal)이 예상과 달라 안전을 위해 자동 교체를 건너뛰고 "
            action = "설치 폴더를 확인하거나 새 배포판을 직접 받아 설치하세요."
        else:
            reason = "새 버전으로 교체하지 못했고(원인 단계: %s) " % (stage or "알 수 없음")
            action = "프로그램을 완전히 종료한 뒤 다시 업데이트를 시도하세요."
        message = (
            "직전 자동 업데이트에 실패했습니다. %s기존 버전(v%s)을 다시 실행했습니다.\n\n%s\n\n상세 로그: %s"
            % (reason, APP_VERSION, action, notice["debug_log"])
        )
        self.log("[경고] 직전 자동 업데이트 실패 - 기존 버전을 다시 실행했습니다. 상세 로그: " + notice["debug_log"])
        if notice.get("detail"):
            self.log("[경고] " + notice["detail"].splitlines()[0])
        app_logger.warning("직전 자동 업데이트 실패 안내: %s", notice)
        messagebox.showwarning("자동 업데이트 실패", register.mask_secrets(message), parent=self.root)

    def _show_installer_failure_notice(self, notice: dict):
        """설치 프로그램 방식 업데이트가 끝나지 못하고 기존 버전이 다시 실행된 경우(시작 시 마커 판정).
        설치 파일은 _update에 보존돼 있으므로 직접 다시 실행하는 방법을 안내한다."""
        if notice.get("installer_exists"):
            action = ("프로그램을 종료한 뒤 아래 설치 파일을 직접 실행하면 다시 설치할 수 있습니다"
                      "(설정은 유지됩니다).\n설치 파일: %s" % notice["installer"])
        else:
            action = "프로그램을 완전히 종료했다가 다시 실행한 뒤 자동 업데이트를 다시 시도하세요."
        message = (
            "직전 자동 업데이트(v%s 설치)를 완료하지 못했습니다. 현재 v%s가 실행 중입니다.\n\n%s\n\n설치 로그: %s"
            % (notice["target_version"], APP_VERSION, action, notice.get("log") or "(없음)")
        )
        self.log("[경고] 직전 자동 업데이트(설치 프로그램) 실패 - 설치 로그: %s" % (notice.get("log") or "(없음)"))
        app_logger.warning("직전 설치 프로그램 업데이트 실패 안내: %s", notice)
        messagebox.showwarning("자동 업데이트 실패", register.mask_secrets(message), parent=self.root)

    def _show_other_location_notice(self, install_state: dict):
        message = (
            "이 프로그램은 다른 위치에 설치 프로그램으로도 설치되어 있습니다.\n\n"
            "지금 실행한 폴더: %s\n설치된 위치: %s\n\n"
            "설정이 섞이지 않도록 이 폴더에서는 자동 업데이트를 하지 않습니다. 시작 메뉴의 바로가기(설치된 쪽)를 "
            "사용하세요. 이 폴더의 설정(config.json)이 필요하면 프로그램을 모두 종료한 뒤 설치된 폴더로 복사하세요."
            % (install_state.get("app_dir"), install_state.get("registered_dir"))
        )
        self.log("[경고] 다른 위치에 설치형이 있어 이 폴더의 자동 업데이트를 중단합니다: %s" % install_state.get("registered_dir"))
        messagebox.showwarning("다른 위치에 설치됨", register.mask_secrets(message), parent=self.root)

    def _show_bridge_notice(self):
        """폴더형(zip) 4.x 첫 실행 1회 안내 - 다음 자동 업데이트부터 설치형으로 바뀐다는 설명."""
        messagebox.showinfo(
            "설치 방식 변경 안내",
            "v%s부터 이 프로그램은 Windows 설치 프로그램 방식으로 배포됩니다.\n\n"
            "지금은 압축 파일로 받은 '폴더형'이며, 이보다 높은 새 버전(v4.0.1 이후)이 게시되면 그 자동 업데이트 때\n"
            "설치 프로그램이 이 폴더에 그대로 설치되어 '설치형'으로 전환됩니다(그 전까지는 지금처럼 사용하면 됩니다).\n"
            "  • 설정(config.json)과 작업 파일은 그대로 유지됩니다.\n"
            "  • 시작 메뉴 바로가기가 생기고, Windows 설정 > 앱에서 제거할 수 있게 됩니다.\n"
            "  • 업데이트 중에는 프로그램이 잠시 종료됐다가 자동으로 다시 실행됩니다.\n\n"
            "이 폴더가 Program Files 아래이거나 경로가 너무 길면 전환할 수 없으니, 그 경우 안내에 따라 "
            "폴더를 옮기거나 새 설치 파일로 설치하세요.\n\n현재 폴더: %s"
            % (APP_VERSION, self_update._app_dir()),
            parent=self.root,
        )
        self_update.mark_bridge_notice_shown()

    def _show_config_read_failure_notice(self):
        self.log("[경고] config.json을 읽지 못해 기본값으로 실행 중입니다. 설정은 저장되지 않습니다 "
                 "(원본은 config.json.bak-* 로 백업, 파일은 건드리지 않음).")
        messagebox.showwarning(
            "config.json 읽기 실패",
            "config.json을 읽지 못해 이번 실행은 기본값으로 동작합니다.\n"
            "원본 파일은 그대로 두었고 같은 폴더에 config.json.bak-* 로 백업했습니다.\n"
            "JSON 문법을 고친 뒤 프로그램을 다시 실행하세요(그 전에는 설정을 저장해도 파일에 반영되지 않습니다).",
            parent=self.root,
        )

    def _log_config_saved(self, what: str, ok: bool = True):
        if not ok and not register.CONFIG_READ_FAILED:
            self.log(f"[경고] {what}은(는) 이번 실행에만 적용되고 config.json에는 저장하지 못했습니다: "
                     f"{register.CONFIG_LAST_WRITE_ERROR} (파일이 읽기 전용이거나 다른 프로그램이 잠그고 있는지 확인하세요)")
        elif register.CONFIG_READ_FAILED:
            self.log(f"[경고] {what}은(는) 이번 실행에만 적용되고 config.json에는 저장되지 않았습니다 "
                     "(config.json을 읽지 못한 상태 - 원본 보호)")
        else:
            self.log(f"[안내] {what}을(를) 저장했습니다 (config.json)")

    def _build_doc_meta_section(self, parent, canvas: tk.Canvas):
        """등록하는 문서에 함께 저장할 메타정보 입력 영역 - 파일/폴더/드래그앤드롭/텍스트
        붙여넣기 등록이 모두 같은 값을 쓴다."""
        px = ui_theme.px
        # 4.2.0: 카드("등록 대상 · 문서 정보") 안에 들어가므로 테두리 상자 대신 소제목 + 일반 프레임
        tk.Label(parent, text="메타정보", font=(KOREAN_FONT, 10, "bold"), anchor="w").pack(fill="x", pady=(px(8), 0))
        frame = tk.Frame(parent)
        frame.pack(fill="x", pady=(2, 0))
        frame.columnconfigure(1, weight=1, uniform="meta")
        frame.columnconfigure(3, weight=1, uniform="meta")

        def on_combo_wheel(event):
            # Combobox는 휠을 굴리면 선택값이 바뀐다 - 화면을 스크롤하다가 값이 모르게 바뀌지
            # 않도록 기본 동작을 막고 화면 스크롤만 한다.
            canvas.yview_scroll(ui_theme.wheel_steps(event.delta), "units")
            return "break"

        def make_combo(row, column, label, options_key, history_key, last_key):
            tk.Label(frame, text=label).grid(row=row, column=column, sticky="w", padx=(5, 4), pady=2)
            last = register.CONFIG.get(last_key, "")
            var = tk.StringVar(value=last if isinstance(last, str) else "")
            combo = ttk.Combobox(
                frame, textvariable=var, values=register.get_dropdown_values(options_key, history_key), width=12,
            )
            combo.grid(row=row, column=column + 1, sticky="ew", padx=(0, 8), pady=2)
            combo.bind("<MouseWheel>", on_combo_wheel)
            combo.bind("<<ComboboxSelected>>", lambda e: self._remember_doc_meta_choice())
            self._doc_meta_combos.append((combo, options_key, history_key))
            return var

        def make_history_combo(parent_widget, var, history_key):
            # 기본 목록 없이 입력 이력만 드롭다운에 보여주는 콤보(태그/사업명/프로젝트 코드)
            combo = ttk.Combobox(parent_widget, textvariable=var, values=register.get_history(history_key), width=12)
            combo.bind("<MouseWheel>", on_combo_wheel)
            self._doc_meta_combos.append((combo, None, history_key))
            return combo

        def last_value(last_key):
            last = register.CONFIG.get(last_key, "")
            return last if isinstance(last, str) else ""

        self._doc_meta_combos: list[tuple[ttk.Combobox, str | None, str]] = []
        # 4.1.0: 사업명(넓게) + 프로젝트 코드 - 같은 사업 문서를 연속 등록하는 경우가 많아 마지막 값을
        # 기억한다. 한 셀(1~4열)에 별도 프레임으로 담아 아래 행들의 열 너비(uniform)에 영향을 주지 않게 함.
        tk.Label(frame, text="사업명:").grid(row=0, column=0, sticky="w", padx=(5, 4), pady=2)
        project_cell = tk.Frame(frame)
        project_cell.grid(row=0, column=1, columnspan=4, sticky="ew", padx=(0, 5), pady=2)
        self.project_name_var = tk.StringVar(value=last_value("last_project_name"))
        self.project_code_var = tk.StringVar(value=last_value("last_project_code"))
        # 탭 순서는 위젯 생성 순서를 따르므로 화면 순서(사업명 → 프로젝트 코드)대로 생성하고, 배치는
        # pack 호출 순서로 정한다(코드 칸을 먼저 오른쪽에 붙여야 창이 좁아져도 코드 칸이 남음).
        project_name_combo = make_history_combo(project_cell, self.project_name_var, "project_name_history")
        project_code_label = tk.Label(project_cell, text="프로젝트 코드:")
        project_code_combo = make_history_combo(project_cell, self.project_code_var, "project_code_history")
        project_code_combo.config(width=14)
        project_code_combo.pack(side="right")
        project_code_label.pack(side="right", padx=(8, 4))
        project_name_combo.pack(side="left", fill="x", expand=True)
        for combo in (project_name_combo, project_code_combo):
            combo.bind("<<ComboboxSelected>>", lambda e: self._remember_doc_meta_choice())

        self.doc_type_var = make_combo(
            1, 0, "문서유형:", "doc_type_options", "doc_type_history", "last_doc_type")
        self.biz_type_var = make_combo(
            1, 2, "사업유형:", "biz_type_options", "biz_type_history", "last_biz_type")

        tk.Label(frame, text="작성날짜:").grid(row=2, column=0, sticky="w", padx=(5, 4), pady=2)
        date_cell = tk.Frame(frame)
        date_cell.grid(row=2, column=1, sticky="ew", padx=(0, 8), pady=2)
        self.doc_date_var = tk.StringVar()
        self._calendar_popup: _CalendarPopup | None = None
        self.calendar_button = tk.Button(date_cell, text="📅", command=self.open_calendar, pady=0)
        self.calendar_button.pack(side="right", padx=(3, 0))
        tk.Entry(date_cell, textvariable=self.doc_date_var, width=10).pack(side="left", fill="x", expand=True)

        tk.Label(frame, text="버전:").grid(row=2, column=2, sticky="w", padx=(5, 4), pady=2)
        self.doc_version_var = tk.StringVar()
        tk.Entry(frame, textvariable=self.doc_version_var, width=12).grid(
            row=2, column=3, sticky="ew", padx=(0, 8), pady=2)

        tk.Label(frame, text="태그:").grid(row=3, column=0, sticky="w", padx=(5, 4), pady=2)
        self.doc_tags_var = tk.StringVar()
        tags_combo = make_history_combo(frame, self.doc_tags_var, "tags_history")
        tags_combo.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(0, 8), pady=2)
        tk.Button(frame, text="비우기", command=self.clear_doc_meta).grid(
            row=3, column=4, sticky="ew", padx=(0, 5), pady=2,
        )
        # 안내문과 버튼은 별도 프레임에 담아 위쪽 입력칸의 열 너비에 영향을 주지 않게 한다
        hint_row = tk.Frame(frame)
        hint_row.grid(row=4, column=0, columnspan=5, sticky="ew", padx=5, pady=(0, 3))
        history_button = tk.Button(hint_row, text="입력 이력 지우기", command=self.clear_doc_meta_history)
        history_button.pack(side="right")
        hint_label = tk.Label(
            hint_row,
            text="작성날짜: YYYY-MM-DD (비우면 파일 수정일)  ·  태그: 쉼표로 구분  ·  코드 예: 26-PRJ-0045",
            fg="#666666", font=(KOREAN_FONT, 8), anchor="w", justify="left",
        )
        hint_label.pack(side="left", fill="x", expand=True)
        # 4.1.0: 안내문이 길어져 창 최소 폭에서 잘리지 않도록 남는 폭에 맞춰 줄바꿈한다
        hint_row.bind("<Configure>", lambda e: hint_label.config(
            wraplength=max(e.width - history_button.winfo_reqwidth() - 10, 150)))

    def _remember_doc_meta_choice(self):
        register.save_last_doc_meta(
            self.doc_type_var.get().strip(), self.biz_type_var.get().strip(),
            project_name=self.project_name_var.get().strip(), project_code=self.project_code_var.get().strip(),
        )

    def open_calendar(self):
        if self._calendar_popup is not None and self._calendar_popup.winfo_exists():
            self._calendar_popup.destroy()  # 📅를 다시 누르면 닫는다
            return
        self._calendar_popup = _CalendarPopup(self.calendar_button, self.doc_date_var)

    def _refresh_doc_meta_dropdowns(self):
        for combo, options_key, history_key in self._doc_meta_combos:
            values = (register.get_dropdown_values(options_key, history_key) if options_key
                      else register.get_history(history_key))
            combo.config(values=values)

    def clear_doc_meta_history(self):
        if not messagebox.askyesno(
            "입력 이력 지우기",
            "사업명/프로젝트 코드/문서유형/사업유형/태그의 입력 이력을 모두 지울까요?\n"
            "(문서유형/사업유형의 기본 목록은 유지되고, 지금 입력칸에 있는 값은 지우지 않습니다)",
        ):
            return
        register.clear_doc_meta_history()
        self._refresh_doc_meta_dropdowns()

    def _record_doc_meta_use(self, doc_meta: dict):
        """실제로 등록을 시작할 때만 호출 - 마지막 선택값과 입력 이력을 저장한다."""
        self._remember_doc_meta_choice()
        register.record_doc_meta_history(doc_meta)
        self._refresh_doc_meta_dropdowns()

    def clear_doc_meta(self):
        for var in (self.project_name_var, self.project_code_var, self.doc_type_var, self.biz_type_var,
                    self.doc_date_var, self.doc_version_var, self.doc_tags_var):
            var.set("")
        self._remember_doc_meta_choice()

    def _collect_doc_meta(self) -> dict | None:
        """등록 시작 시점의 메타정보를 UI 스레드에서 읽는다. 작성날짜 형식이 틀렸거나
        사용자가 확인창에서 "아니오"를 고르면 None(=등록하지 않음)."""
        values = {
            "project_name": self.project_name_var.get().strip(),
            "project_code": self.project_code_var.get().strip(),
            "doc_type": self.doc_type_var.get().strip(),
            "biz_type": self.biz_type_var.get().strip(),
            "doc_date": self.doc_date_var.get().strip(),
            "doc_version": self.doc_version_var.get().strip(),
            "tags": self.doc_tags_var.get().strip(),
        }
        if values["doc_date"] and not register.is_valid_doc_date(values["doc_date"]):
            self.log(f"[알림] 작성날짜 형식이 올바르지 않아 등록하지 않았습니다: {values['doc_date']}")
            messagebox.showwarning(
                "작성날짜 확인",
                "작성날짜는 YYYY-MM-DD 형식의 실제 날짜로 입력하세요 (예: 2026-11-20).\n"
                "비워두면 파일의 마지막 수정일이 저장됩니다.",
            )
            return None
        missing = [label for key, label in (("doc_type", "문서유형"), ("biz_type", "사업유형")) if not values[key]]
        if missing and not messagebox.askyesno(
            "메타정보 없음",
            f"비어 있는 항목: {', '.join(missing)}\n\n"
            "메타정보가 없으면 나중에 자료를 찾거나 분류하기 어렵습니다. 그대로 등록할까요?",
        ):
            return None
        return register.normalize_doc_meta(values)

    def _confirm_doc_meta(self) -> dict | None:
        """확인창이 떠 있는 동안에도 Tk 이벤트는 계속 처리되므로, 그 사이에 들어온 두 번째
        등록 요청이 확인창을 또 띄우거나 작업 두 개를 동시에 시작하지 않게 막는다."""
        if self._confirming_doc_meta:
            self.log("[알림] 다른 등록의 확인창이 열려 있어 이번 요청은 등록하지 않았습니다.")
            return None
        self._confirming_doc_meta = True
        try:
            doc_meta = self._collect_doc_meta()
        finally:
            self._confirming_doc_meta = False
        if doc_meta is not None and self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return None
        return doc_meta

    # 상태 표시줄을 정적 텍스트 대신 회전 스피너 + 색상으로 표시해, 처리 중인지 대기 중인지
    # 한눈에 구분되도록 한다. self.busy가 True인 동안 150ms마다 스스로 다시 예약해서 도는
    # 애니메이션이고, self.busy가 False가 되는 순간 다음 틱에서 스스로 멈추고 "대기 중"으로 복귀한다.
    _SPINNER_FRAMES = ["◐", "◓", "◑", "◒"]

    def set_status(self, text: str):
        """작업 시작 시 호출 - 상태 표시줄에 회전 스피너 애니메이션을 켠다.
        4.2.0: 같은 시점에 송수신 시각화(단계·흐름 애니메이션)도 시작한다(작업 종류는 상태 문구로 구분)."""
        self._status_base = text
        try:
            self._transfer_begin_for_status(text)
        except Exception:
            app_logger.exception("송수신 표시 시작 실패(작업은 계속)")
        self._animate_status()

    def _animate_status(self):
        if not self.busy:
            self.status_label.config(text="● 대기 중", fg="#555555")
            # 4.2.0: 작업 스레드가 끝났다 - 남은 진행 로그를 poll_queue가 다 읽은 뒤 요약을 낸다.
            self._transfer_finish_pending = True
            return
        frame = self._SPINNER_FRAMES[self._spinner_idx % len(self._SPINNER_FRAMES)]
        self._spinner_idx += 1
        self.status_label.config(text=f"{frame} {self._status_base}", fg="#1a73e8")
        self.root.after(150, self._animate_status)

    def _check_key_status_on_startup(self):
        """프로그램 시작 시 한 번, 실제 등록/검색을 시도하기 전에 개인/공용 키가 유효한지
        미리 확인해서 상단에 표시한다(명시적 사용자 요청: "인증되지 않은 키로 접속할 때
        응답 API", "프로그램/GUI 시작 시 한 번", "개인키, 공용키 구분해서 메시지 알려줘").
        네트워크 요청(register.check_key_status)이 블로킹이라 백그라운드 스레드에서 돈다 -
        UI 갱신은 self.root.after(0, ...)로 메인 스레드에 넘기고, 로그는 self.log()가
        이미 스레드-세이프한 큐라 바로 써도 된다."""
        self._check_one_key_status(
            "개인", register.MCP_URL, self.personal_key_status_label,
        )
        # 공용/제안서 자료 저장소는 필수가 아니라 비워둘 수 있음(register.py DEFAULT_CONFIG
        # 참고) - 비어 있으면 확인 자체를 건너뛰고 "미설정"으로만 표시, 에러로 취급하지 않는다.
        if register.MCP_URL_SHARED:
            self._check_one_key_status(
                "공용", register.MCP_URL_SHARED, self.shared_key_status_label,
            )
        else:
            self.root.after(
                0,
                lambda: self._set_key_status("공용", self.shared_key_status_label, "공용키: 미설정", "#888888",
                                             "공용 저장소 URL이 설정되지 않았습니다(필수 아님, 설정에서 입력).",
                                             state=KEY_NOT_SET, short="URL 미설정"),
            )
        if register.MCP_URL_PROPOSAL:
            self._check_one_key_status(
                "전략기획실", register.MCP_URL_PROPOSAL, self.proposal_key_status_label,
            )
        else:
            self.root.after(
                0,
                lambda: self._set_key_status("전략기획실", self.proposal_key_status_label, "전략기획실키: 미설정",
                                             "#888888", "전략기획실 저장소 URL이 설정되지 않았습니다(필수 아님, 설정에서 입력).",
                                             state=KEY_NOT_SET, short="URL 미설정"),
            )

    def _mark_key_status_checking(self, *labels: str):
        """4.0.3(QA m7): 키 상태 라벨을 '확인 중...'으로 되돌릴 때 툴팁(직전 결과의 전체 사유)도 함께 비운다 -
        예전엔 라벨만 바뀌어 '확인 중...' 위에 마우스를 올리면 이전 실패 사유가 그대로 보였다."""
        widgets = {"개인": self.personal_key_status_label, "공용": self.shared_key_status_label,
                   "전략기획실": self.proposal_key_status_label}
        for label in labels:
            self._set_key_status(label, widgets[label], f"{label}키: 확인 중...", "#888888", "", state=KEY_CHECKING)

    def _set_key_status(self, label: str, status_widget: tk.Label, text: str, fg: str, tooltip: str,
                        state: str | None = None, short: str = ""):
        """상단 키 상태 라벨 갱신(메인 스레드에서 호출). 라벨에는 짧은 문구만, 전체 사유는 툴팁으로.
        4.5.0: state(KEY_OK/KEY_NOT_SET/KEY_FAILED/KEY_CHECKING)를 기억해 저장소 체크·등록 시작 때 쓴다."""
        status_widget.config(text=text, fg=fg)
        tip = getattr(self, "_key_status_tooltips", {}).get(label)
        if tip is not None:
            tip.text = register.mask_secrets(tooltip)
        if state is not None:
            if not hasattr(self, "_key_states"):
                self._key_states = {}
            self._key_states[label] = (state, short)

    @staticmethod
    def _classify_key_result(result: dict) -> str:
        """register.check_key_status 결과 -> KEY_OK / KEY_NOT_SET(주소·키 비어 있음 - 다시 확인해도 같음) / KEY_FAILED."""
        if result.get("ok"):
            return KEY_OK
        if result.get("state") == "not_set":
            return KEY_NOT_SET
        return KEY_FAILED

    def _apply_key_result(self, label: str, status_widget: tk.Label, result: dict):
        """키 확인 결과를 상단 라벨·상태에 반영(메인 스레드)."""
        state = self._classify_key_result(result)
        if state == KEY_OK:
            self._set_key_status(label, status_widget, f"{label}키: ✓ 정상", "#2e7d32",
                                 f"{label} 저장소 키 인증 정상", state=KEY_OK)
        elif state == KEY_NOT_SET and result.get("short") == "미설정":
            # 4.3.0: 주소는 있지만 키가 비어 있음 - 실패(빨강)가 아니라 "미설정"(회색)
            self._set_key_status(label, status_widget, f"{label}키: 미설정", "#888888",
                                 f"{label} 저장소 키가 비어 있습니다(설정 안 함).", state=KEY_NOT_SET, short="미설정")
        else:
            # 4.0.2: 라벨에는 짧은 문구(short), 전체 사유는 툴팁·진행 로그로. 사유는 key= 값을 가린 뒤 표시
            # (requests 예외 메시지에 요청 URL이 그대로 들어가 키가 화면에 보이던 문제, QA m2).
            reason = register.mask_secrets(result.get("reason") or "알 수 없는 오류")
            short = result.get("short") or "인증 실패"
            self._set_key_status(label, status_widget, f"{label}키: ✗ {short}", "#c0392b",
                                 f"{label} 저장소 키 인증 실패: {reason}", state=state, short=short)

    def _check_one_key_status(self, label: str, mcp_url: str, status_widget: tk.Label):
        result = register.check_key_status(mcp_url)
        if result["ok"]:
            self.log(f"[안내] {label} 저장소 키 인증 확인됨")
        elif not (result.get("state") == "not_set" and result.get("short") == "미설정"):
            reason = register.mask_secrets(result.get("reason") or "알 수 없는 오류")
            self.log(f"[경고] {label} 저장소 키 인증 실패: {reason}")
        self.root.after(0, lambda: self._apply_key_result(label, status_widget, result))

    # ------------------------------------------------------------------
    # 4.5.0: 저장소를 체크했는데 그 저장소 키가 미설정·실패이면 알린다(체크 해제). 실패는 한 번 다시 확인한 뒤 알린다.
    # 등록 시작(파일·텍스트)도 같은 기준으로 막는다. 키가 정상인 저장소는 예전과 똑같이 동작.
    # ------------------------------------------------------------------
    _STORE_VAR_LABELS = (("personal", "개인"), ("shared", "공용"), ("proposal", "전략기획실"))

    def _store_var(self, label: str) -> tk.BooleanVar:
        return {"개인": self.personal_store_var, "공용": self.shared_store_var,
                "전략기획실": self.proposal_store_var}[label]

    def _store_status_widget(self, label: str) -> tk.Label:
        return {"개인": self.personal_key_status_label, "공용": self.shared_key_status_label,
                "전략기획실": self.proposal_key_status_label}[label]

    @staticmethod
    def _store_url(label: str) -> str:
        return {"개인": register.MCP_URL, "공용": register.MCP_URL_SHARED,
                "전략기획실": register.MCP_URL_PROPOSAL}[label] or ""

    def _key_state(self, label: str) -> tuple[str, str]:
        return getattr(self, "_key_states", {}).get(label, (KEY_CHECKING, ""))

    @staticmethod
    def _store_key_message(problems: list[tuple[str, str]], unchecked: bool) -> str:
        lines = []
        for label, state_text in problems:
            lines.append(f"• {label} 저장소 키: {state_text}")
        tail = "\n\n해당 저장소 체크를 해제했습니다." if unchecked else ""
        return ("선택한 저장소의 키를 쓸 수 없습니다.\n\n" + "\n".join(lines)
                + "\n\n[설정...] > [Qdrant 저장소]에서 키(주소)를 입력하거나 확인한 뒤 다시 체크하세요."
                + "\n(키가 없으면 상단의 [개인인증키 발급/재발급...]으로 개인 키를 받을 수 있습니다.)" + tail)

    @staticmethod
    def _key_state_text(state: str, short: str) -> str:
        if state == KEY_NOT_SET:
            return short or "미설정"
        return f"실패({short or '인증 실패'})"

    def _on_store_checked(self, label: str):
        """저장소 체크박스를 눌렀을 때(메인 스레드). 켤 때만 검사한다."""
        var = self._store_var(label)
        if not var.get():
            self._refresh_server_concept_status()  # 4.8.4: 저장소 선택이 바뀜
            return
        state, short = self._key_state(label)
        if state == KEY_NOT_SET:
            var.set(False)
            self._refresh_server_concept_status()
            self.log(f"[알림] {label} 저장소 키가 미설정이라 체크를 해제했습니다.")
            messagebox.showwarning("저장소 키 확인 필요",
                                   self._store_key_message([(label, self._key_state_text(state, short))], True),
                                   parent=self.root)
            return
        if state == KEY_FAILED:
            self._recheck_store_keys([label], lambda: self._after_store_recheck(label))
        self._refresh_server_concept_status()

    def _after_store_recheck(self, label: str):
        var = self._store_var(label)
        state, short = self._key_state(label)
        if state in (KEY_OK, KEY_CHECKING) or not var.get():
            return  # 다시 확인해 보니 정상이거나, 그사이 사용자가 체크를 끔
        var.set(False)
        self._refresh_server_concept_status()  # 4.8.4: 저장소 선택이 바뀜
        self.log(f"[알림] {label} 저장소 키 확인 실패로 체크를 해제했습니다.")
        messagebox.showwarning("저장소 키 확인 필요",
                               self._store_key_message([(label, self._key_state_text(state, short))], True),
                               parent=self.root)

    def _recheck_store_keys(self, labels: list[str], on_done):
        """실패로 표시된 키를 백그라운드에서 한 번 다시 확인하고(화면 멈춤 없음), 결과를 반영한 뒤 on_done()(메인 스레드)."""
        pending = getattr(self, "_key_recheck_pending", None)
        if pending is None:
            pending = self._key_recheck_pending = set()
        labels = [lb for lb in labels if lb not in pending]
        if not labels:
            return
        pending.update(labels)
        for lb in labels:
            self._set_key_status(lb, self._store_status_widget(lb), f"{lb}키: 다시 확인 중...", "#888888", "",
                                 state=KEY_CHECKING)
        urls = {lb: self._store_url(lb) for lb in labels}

        def work():
            results = {}
            for lb, url in urls.items():
                try:
                    results[lb] = register.check_key_status(url)
                except Exception as e:  # noqa: BLE001 - 확인 실패도 '실패'로 표시
                    results[lb] = {"ok": False, "reason": register.mask_secrets(str(e)), "short": "연결 실패",
                                   "state": "conn"}

            def finish():
                for lb, res in results.items():
                    pending.discard(lb)
                    self._apply_key_result(lb, self._store_status_widget(lb), res)
                on_done()
            self.root.after(0, finish)
        threading.Thread(target=work, daemon=True).start()

    def _ensure_checked_store_keys(self, proceed, labels: list[str] | None = None, uncheck: bool = True) -> bool:
        """등록 시작 전 검사(메인 스레드). 대상 저장소(labels, 없으면 체크된 저장소)가 모두 정상(또는 아직 확인 중)이면
        True(바로 진행). 실패가 있으면 먼저 한 번 다시 확인하고(QA L5 - 미설정이 함께 있어도), 그 뒤 미설정·여전히 실패가
        있으면 알리고 막는다(uncheck면 체크 해제). 모두 정상이 되면 proceed()를 부른다 - 이때도 지금 호출에는 False.
        uncheck=False는 [실패 파일 다시 시도](처음 등록의 저장소를 그대로 쓰므로 체크박스는 건드리지 않음)."""
        checked = labels if labels is not None else \
            [lb for _k, lb in self._STORE_VAR_LABELS if self._store_var(lb).get()]
        pending = getattr(self, "_key_recheck_pending", None) or set()
        if any(lb in pending for lb in checked):
            # 실패로 표시됐던 키를 다시 확인하는 중(상태는 '확인 중') - 결과가 나오기 전에는 시작하지 않는다
            self.log("[알림] 저장소 키를 다시 확인하는 중입니다. 잠시 후 다시 시도하세요.")
            return False
        not_set = [lb for lb in checked if self._key_state(lb)[0] == KEY_NOT_SET]
        failed = [lb for lb in checked if self._key_state(lb)[0] == KEY_FAILED]
        if not failed:
            if not_set:
                self._block_for_keys(not_set, uncheck)
                return False
            return True
        self.log(f"[안내] {', '.join(failed)} 저장소 키가 실패로 표시되어 한 번 다시 확인합니다.")

        def done():
            bad = [lb for lb in checked if self._key_state(lb)[0] in (KEY_FAILED, KEY_NOT_SET)]
            if bad:
                self._block_for_keys(bad, uncheck)
            else:
                proceed()
        self._recheck_store_keys(failed, done)
        return False

    def _block_for_keys(self, labels: list[str], uncheck: bool = True):
        problems = [(lb, self._key_state_text(*self._key_state(lb))) for lb in labels]
        if uncheck:
            for lb in labels:
                self._store_var(lb).set(False)
            self._refresh_server_concept_status()  # 4.8.4: 저장소 선택이 바뀜
        self.log(f"[알림] 저장소 키를 쓸 수 없어 등록을 시작하지 않았습니다: {', '.join(labels)}"
                 + (" (체크 해제)" if uncheck else ""))
        messagebox.showwarning("저장소 키 확인 필요", self._store_key_message(problems, uncheck), parent=self.root)

    _APP_UPDATE_POLL_INTERVAL_MS = 60_000  # 실행 중에도 1분마다 새 버전 여부를 다시 확인(사용자 요청)

    def _check_app_update_on_startup(self):
        """프로그램 시작 시 한 번, qdrant_register_gui.exe 자신의 새 버전이 있는지 확인한다
        (명시적 사용자 요청: "업데이트 확인 버튼을 메인UI에 표기하고 실행할때 자동으로
        버전체크해서 버전이 다르면 애니메이션으로 표기해줘" - qdrant_register_gui.exe 대상
        임을 명시적으로 재확인함). Windows exe로 실행 중이 아니면(소스 실행/다른 OS)
        self_update.check_for_app_update()가 ok=False를 주므로 조용히 아무것도 표시 안 함.

        이후로도 실행 중에 1분마다 계속 다시 확인한다(사용자 요청: "실행중에도 1분에
        한번씩 버전체크 가능하도록") - 프로그램을 오래 켜둔 채로 있어도 그 사이 새로
        게시된 버전을 곧바로 감지할 수 있게 함. 업데이트 설치가 진행 중일 때는 건너뛴다."""
        try:
            result = self_update.check_for_app_update(APP_VERSION)
        except Exception:
            app_logger.exception("주기적 업데이트 확인 중 예외 발생")
            result = {"ok": False, "update_available": False, "message": "확인 실패", "manifest_entry": None}
        self.root.after(0, lambda: self._show_app_update_indicator(result))
        self.root.after(self._APP_UPDATE_POLL_INTERVAL_MS, self._schedule_next_app_update_check)

    def _schedule_next_app_update_check(self):
        if self.busy:
            # 업데이트 설치 등 다른 작업이 진행 중이면 이번 틱은 건너뛰고 다음 주기에 재시도
            self.root.after(self._APP_UPDATE_POLL_INTERVAL_MS, self._schedule_next_app_update_check)
            return
        threading.Thread(target=self._check_app_update_on_startup, daemon=True).start()

    def _show_app_update_indicator(self, result: dict):
        if self.busy and getattr(self, "_app_update_in_progress", False):
            return  # 설치 진행 중에는 확인 결과로 계획/라벨을 바꾸지 않는다
        if not result["ok"]:
            app_logger.info("업데이트 확인: 대상 아님/실패 - %s", register.mask_secrets(result.get("message")))
            # 4.0.3(QA m4): 예전엔 확인이 한 번 실패하면(일시적 네트워크 오류 등) 저장된 manifest entry만 None이
            # 되고 상단 '새 버전' 표시·깜박임은 남아, 눌러도 아무 반응이 없었다. 직전에 성공한 확인 결과가 있으면
            # 그대로 유지하고(표시도 그대로 - 클릭하면 그 결과로 설치 진행, 설치 파일은 받을 때 서명·해시를 다시
            # 검증함), 성공한 적이 없으면 표시·깜박임을 함께 정리한다.
            previous = getattr(self, "_app_update_result", None) or {}
            if previous.get("ok"):
                return
            self._app_update_manifest_entry = None
            self._app_update_result = result
            self._start_app_update_blink(False)
            self.app_update_label.config(text="", fg="#888888")
            return  # 대상이 아니거나(다른 OS/소스 실행) 확인 실패 - 메인 화면은 조용히 넘어감
        self._app_update_manifest_entry = result.get("manifest_entry")
        self._app_update_result = result
        app_logger.info("업데이트 확인: %s (현재 v%s, 방법=%s, 설치상태=%s)", result.get("message"), APP_VERSION,
                        result.get("method"), result.get("install_state"))
        if result.get("blocked"):
            # 자동 업데이트를 막은 이유(서명 검증 실패, 다른 위치 설치형 등) - 깜박이지 않고, 클릭하면 이유 표시.
            # 1분마다 같은 내용이 반복되므로 바뀌었을 때만 진행 로그에 남긴다.
            self._start_app_update_blink(False)
            self.app_update_label.config(text="⚠ 자동 업데이트 중단 (클릭해서 확인)", fg="#c0392b")
            if result["blocked"] != getattr(self, "_app_update_last_blocked", None):
                self._app_update_last_blocked = result["blocked"]
                self.log("[경고] " + result["blocked"])
            return
        self._app_update_last_blocked = None
        if result["update_available"]:
            if result.get("method") == "installer" and (result.get("installer") or {}).get("mode") == "convert":
                text = f"▲ 새 버전 있음 (v{result['latest_version']}, 클릭하면 설치형으로 전환·업데이트)"
            else:
                text = f"▲ 새 버전 있음 (v{result['latest_version']}, 클릭해서 업데이트)"
            self.app_update_label.config(text=text)
            self._start_app_update_blink(True)
            self.log(f"[안내] 새 버전이 있습니다: v{result['latest_version']} "
                     "(상단 표시 또는 도움말 > 업데이트 확인/설치)")
        else:
            self._start_app_update_blink(False)
            self.app_update_label.config(text="", fg="#888888")

    _APP_UPDATE_BLINK_COLORS = ["#e67e22", "#ffb74d"]

    def _start_app_update_blink(self, enable: bool):
        was_blinking = self._app_update_blinking
        self._app_update_blinking = enable
        if enable and not was_blinking:
            self._animate_app_update_blink()

    def _animate_app_update_blink(self):
        if not self._app_update_blinking:
            return
        self._app_update_blink_idx = (self._app_update_blink_idx + 1) % len(self._APP_UPDATE_BLINK_COLORS)
        self.app_update_label.config(fg=self._APP_UPDATE_BLINK_COLORS[self._app_update_blink_idx])
        self.root.after(500, self._animate_app_update_blink)

    def _on_click_app_update_label(self, rechecked: bool = False):
        """상단 업데이트 표시 클릭. rechecked=True는 방금 다시 확인한 결과로 불린 경우(메뉴/재확인 경로)."""
        result = getattr(self, "_app_update_result", None) or {}
        if result.get("blocked"):
            messagebox.showwarning("자동 업데이트 중단", register.mask_secrets(result["blocked"]), parent=self.root)
            return
        if not self._app_update_manifest_entry or not result.get("update_available"):
            # 4.0.3(QA m4): 표시가 보이는데 눌러도 아무 반응이 없던 문제 - 저장된 업데이트 정보가 없으면 지금 다시
            # 확인하고 결과를 안내한다(메뉴 '업데이트 확인/설치'와 같은 흐름). 표시가 비어 있으면(누를 것이 없음)
            # 그대로 둔다. 방금 다시 확인했는데도 정보가 없으면 안내 창으로 알린다(재확인 반복 방지).
            if rechecked:
                messagebox.showinfo(
                    "업데이트 확인/설치",
                    "새 버전 정보를 확인하지 못했습니다. 잠시 후 도움말 > 업데이트 확인/설치로 다시 시도하세요.",
                    parent=self.root,
                )
            elif self.app_update_label.cget("text"):
                self._on_menu_check_app_update()
            return
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        installer = result.get("installer") or {}
        if result.get("method") == "installer" and installer.get("mode") == "convert":
            question = (
                "새 버전(v%s) 설치 프로그램을 내려받아 이 폴더에 설치합니다. 이번 업데이트부터 '설치형'으로 "
                "전환됩니다(설정 유지, 시작 메뉴 바로가기와 Windows '앱' 목록의 제거 항목이 생김).\n\n"
                "설치 중에는 프로그램이 잠시 종료됐다가 자동으로 다시 실행됩니다.\n"
                "폴더: %s\n\n계속하시겠습니까?" % (installer.get("version"), self_update._app_dir())
            )
        elif result.get("method") == "installer":
            question = ("새 버전(v%s) 설치 프로그램을 내려받아 실행합니다. 설치 중에는 프로그램이 잠시 종료됐다가 "
                        "자동으로 다시 실행됩니다.\n계속하시겠습니까?" % installer.get("version"))
        else:
            question = ("새 버전을 내려받아 설치합니다. 설치가 끝나면 프로그램이 자동으로 재시작됩니다.\n"
                        "계속하시겠습니까?")
        if not messagebox.askyesno("업데이트 설치", question):
            return
        self._app_update_plan = result
        self._app_update_in_progress = True
        # 주의(2026-09-06, 실사용 중 발견): self.busy를 여기서 True로 세우지 않으면, 다운로드
        # 중(수 초~수십 초) 라벨을 다시 클릭했을 때 위 self.busy 체크가 통과해버려 두 번째
        # 업데이트 스레드가 동시에 시작될 수 있었다 - 각자 같은 "_new" 폴더에 압축을 풀고
        # 각자 배치 스크립트를 띄워 exe가 두 번 실행되는(프로세스 중복 실행) 사고로 이어짐.
        self.busy = True
        self._start_app_update_blink(False)
        self.app_update_label.config(text="다운로드 중...", fg="#888888")
        threading.Thread(target=self._run_app_update_install, daemon=True).start()

    _APP_UPDATE_MENU_LOG_INTERVAL_S = 30.0

    def _on_menu_check_app_update(self):
        """도움말 > 업데이트 확인/설치(4.0.2) - 상단 업데이트 표시의 대체 진입 경로. 지금 바로 새 버전을
        다시 확인하고, 새 버전이 있으면 상단 표시 클릭과 같은 흐름(_on_click_app_update_label)으로
        설치를 묻고, 없으면 "최신 버전입니다", 자동 업데이트가 막혀 있으면 그 사유를 보여준다."""
        if getattr(self, "_app_update_in_progress", False):
            messagebox.showinfo("업데이트 확인/설치", "업데이트 설치가 이미 진행 중입니다.", parent=self.root)
            return
        if getattr(self, "_app_update_menu_checking", False):
            return  # 확인 중 메뉴를 또 누름 - 결과가 곧 표시됨
        self._app_update_menu_checking = True
        # 4.0.3(QA m7): 짧은 시간에 반복해서 누르면 같은 안내가 진행 로그에 연달아 쌓였다 - 30초 안의 반복은 생략.
        now = time.monotonic()
        if now - getattr(self, "_app_update_menu_last_log", -1e9) >= self._APP_UPDATE_MENU_LOG_INTERVAL_S:
            self._app_update_menu_last_log = now
            self.log("[안내] 업데이트 확인 중...")

        def worker():
            try:
                result = self_update.check_for_app_update(APP_VERSION)
            except Exception as e:
                app_logger.exception("메뉴 업데이트 확인 중 예외 발생")
                result = {"ok": False, "update_available": False, "manifest_entry": None,
                          "message": f"업데이트 정보 확인 실패: {register.mask_secrets(e)}"}
            self.root.after(0, lambda: self._show_menu_app_update_result(result))

        threading.Thread(target=worker, daemon=True).start()

    def _show_menu_app_update_result(self, result: dict):
        self._app_update_menu_checking = False
        if getattr(self, "_app_update_in_progress", False):
            messagebox.showinfo("업데이트 확인/설치", "업데이트 설치가 이미 진행 중입니다.", parent=self.root)
            return
        self._show_app_update_indicator(result)  # 상단 표시·저장된 결과도 함께 최신으로
        if result.get("ok") and result.get("blocked"):
            messagebox.showwarning("자동 업데이트 중단", register.mask_secrets(result["blocked"]), parent=self.root)
        elif not result.get("ok"):
            message = "업데이트를 확인하지 못했습니다.\n\n%s" % register.mask_secrets(result.get("message") or "알 수 없는 이유")
            kept = getattr(self, "_app_update_result", None) or {}
            if kept.get("ok") and kept.get("update_available") and self._app_update_manifest_entry:
                # 4.0.3(QA m4): 직전에 확인된 새 버전 정보는 유지된다 - 그걸로 설치할 수 있음을 알린다.
                message += ("\n\n직전에 확인된 새 버전(v%s) 정보는 유지됩니다. 상단 '새 버전 있음' 표시를 눌러 "
                            "설치할 수 있습니다." % kept.get("latest_version"))
            messagebox.showinfo("업데이트 확인/설치", message, parent=self.root)
        elif result.get("update_available"):
            if self.busy:
                messagebox.showinfo(
                    "업데이트 확인/설치",
                    f"새 버전(v{result.get('latest_version')})이 있지만 다른 작업이 진행 중입니다.\n"
                    "작업이 끝난 뒤 다시 시도하세요.", parent=self.root,
                )
                return
            self._on_click_app_update_label(rechecked=True)
        else:
            messagebox.showinfo("업데이트 확인/설치", f"최신 버전입니다 (v{APP_VERSION}).", parent=self.root)

    def _run_app_update_install(self):
        plan = getattr(self, "_app_update_plan", None) or {}
        app_logger.info("자기업데이트 설치 시작: method=%s, manifest_entry=%s", plan.get("method"), plan.get("manifest_entry"))
        try:
            if plan.get("method") == "installer":
                # 설치 프로그램 방식(설치형 업데이트 또는 폴더형 -> 설치형 전환). zip 교체는 쓰지 않는다.
                setup_path = self_update.fetch_installer(plan["installer"])
                self.root.after(0, lambda: self.app_update_label.config(text="설치 프로그램 실행 중...", fg="#888888"))
                self_update.run_installer_and_exit(setup_path, plan["installer"], APP_VERSION)
                app_logger.info("설치 프로그램 실행됨 - 이 프로세스는 곧 종료됨(정상)")
                self.root.after(0, self._destroy_root)
                return
            # 4.0.0(QA M1): zip 교체 방식은 쓰지 않는다(서명 우회 통로). decide_app_update는 installer
            # 말고는 업데이트 방법을 내지 않으므로 여기까지 오면 비정상 - 업데이트하지 않는다.
            raise RuntimeError("업데이트 방법을 정하지 못했습니다. 잠시 후 다시 시도하세요.")
        except Exception as e:
            # app_logger.exception()으로 전체 트레이스백까지 app.log에 남긴다 - 원래는
            # console=False라 sys.stderr가 devnull로 가서 조용히 사라졌을 예외까지 잡음
            # (2026-09-06, 배치 스크립트 로그조차 안 남는 실사용 사례가 반복 보고돼 추가).
            app_logger.exception("자기업데이트 설치 실패(다운로드/압축해제/배치 준비 단계)")
            # except 블록이 끝나면 e가 지워져 lambda에서 참조하면 NameError. 4.0.3(QA m1): 다운로드 URL 등에 키가
            # 섞일 수 있어 화면(진행 로그·안내 창)에 넘기기 전에 가린다.
            err_msg = register.mask_secrets(e)
            self.root.after(0, lambda: self._show_app_update_install_result(False, err_msg))
            return

    def _show_app_update_install_result(self, success: bool, error: str):
        self.busy = False
        self._app_update_in_progress = False
        if success:
            return
        self.app_update_label.config(text="▲ 업데이트 설치 실패 (클릭해서 재시도)", fg="#c0392b")
        error = register.mask_secrets(error)
        self.log(f"[오류] 자동 업데이트 설치 실패: {error}")
        messagebox.showwarning("자동 업데이트 실패", f"자동 업데이트를 시작하지 못했습니다.\n\n{error}", parent=self.root)

    def _show_about_dialog(self):
        """상단 메뉴바 "도움말 > 프로그램 소개"(사용자 요청) - 이 프로그램이 뭘 하는
        도구인지 간단히 설명. 별도 창을 새로 만들지 않고 표준 messagebox로 충분히
        간단하게 처리."""
        messagebox.showinfo(
            "프로그램 소개",
            f"{APP_DISPLAY_NAME} v{APP_VERSION}\n\n"
            "문서를 Qdrant 벡터DB에 등록해서 AI가 내용을 검색하고 답변에\n"
            "활용할 수 있게 해주는 사내 도구입니다.\n\n"
            "주요 기능\n"
            "• 파일/폴더 드래그 앤 드롭으로 문서 일괄 등록\n"
            "  (PDF, Word, 한글, 엑셀, PPT, 이미지 등)\n"
            "• 개인 / 공용 / 전략기획실 세 저장소에 독립적으로\n"
            "  등록·검색·삭제\n"
            "• 텍스트 붙여넣기로 바로 등록\n"
            "• MediaWiki 문서·사이트 자동 업로드\n"
            "• 프로그램 자기 자신 자동 업데이트\n\n"
            "설정(오른쪽 위 \"설정...\" 버튼)에서 저장소 주소, 위키 계정,\n"
            "MCP 연동 정보를 관리할 수 있습니다.\n\n"
            "© 2026 유티정보(주). All rights reserved.",
            parent=self.root,
        )

    def _show_version_history_dialog(self):
        """상단 메뉴바 "도움말 > 프로그램 이력"(사용자 요청: "프로그램 소개 아래 팝업
        '프로그램 이력' 만들고, 각 버전별 내용 계속 기록해") - VERSION_HISTORY 목록을
        스크롤 가능한 읽기 전용 텍스트로 보여준다. 새 버전을 낼 때마다 VERSION_HISTORY
        맨 위에 한 줄 요약을 추가해나가는 걸 전제로 함(자세한 원인/수정 내용은
        CHANGELOG.md 참고)."""
        win = tk.Toplevel(self.root)
        win.title("프로그램 이력")
        win.geometry("560x480")
        win.transient(self.root)

        text_frame = tk.Frame(win)
        text_frame.pack(fill="both", expand=True, padx=10, pady=10)
        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(text_frame, wrap="word", yscrollcommand=scrollbar.set, font=(KOREAN_FONT, 10))
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)

        for version, summary in VERSION_HISTORY:
            text.insert("end", f"v{version}", ("version",))
            text.insert("end", f" - {summary}\n\n")
        text.tag_config("version", font=(KOREAN_FONT, 10, "bold"))
        text.config(state="disabled")  # 읽기 전용 - 사용자가 실수로 내용을 고칠 일 없게

        tk.Button(win, text="닫기", command=win.destroy).pack(pady=(0, 10))

    # 4.2.0: "도움말 > VS Code의 Claude에 RAG 저장소 연결하기" - 비개발자 직원용 단계별 안내(글 + 설명용 그림).
    # 명령 문법은 Claude Code 2.1.346의 `claude mcp add --help`로 확인했다. claude.ai 화면 메뉴 이름은 직접 확인하지
    # 못해 "버전·언어에 따라 다를 수 있음"을 함께 적는다. 주소·명령은 connect_help가 설정값(mcp_url/mcp_url_shared)으로
    # 만들고, 화면에는 키를 가린 값만 보이며 실제 값은 클립보드에만 넣는다(로그에 남기지 않음).
    _CONNECT_HELP_KEY_WARNING = ("이 주소에는 본인 키가 들어 있으니 메신저·메일로 보내지 마세요. 복사한 내용은 Windows "
                                 "클립보드 기록(Win+V)에 남을 수 있습니다.")

    def _open_guide_window(self, title: str, subtitle: str):
        """4.2.0: 도움말 안내 창 공통 틀(그라데이션 머리말 + 스크롤되는 글·그림 + 닫기). 안내 내용을 채우는
        도우미(dict)를 돌려준다 - put(글, *태그), picture(그림 파일명), window(위젯), finish()."""
        px = ui_theme.px
        win = tk.Toplevel(self.root)
        win.title(f"{title} - {APP_DISPLAY_NAME}")
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{min(px(820), sw - 60)}x{min(px(780), sh - 130)}")
        win.minsize(min(px(560), sw - 60), min(px(380), sh - 130))
        win.transient(self.root)
        win._help_photos = []  # PhotoImage 참조 유지(지역 변수만 있으면 그림이 사라짐)

        win._header_logo = ui_theme.load_logo(connect_help.asset_path("utinfo_ci_white_3x.png"), px(32), master=win)
        header = ui_theme.GradientHeader(win, title, subtitle, height=56, logo=win._header_logo)
        header.pack(side="top", fill="x")
        btn_row = tk.Frame(win)
        btn_row.pack(side="bottom", fill="x", padx=10, pady=(4, 10))
        ui_theme.make_button(btn_row, "닫기", win.destroy, kind="primary", width=10).pack(side="right")

        text_frame = tk.Frame(win)
        text_frame.pack(fill="both", expand=True, padx=10, pady=(8, 0))
        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(
            text_frame, wrap="word", yscrollcommand=scrollbar.set, font=(KOREAN_FONT, 10),
            padx=14, pady=8, spacing1=2, spacing3=2, cursor="arrow", highlightthickness=0, bg="white",
        )
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)
        text.tag_config("h2", font=(KOREAN_FONT, 12, "bold"), foreground=ui_theme.ACCENT, spacing1=16, spacing3=4)
        text.tag_config("h3", font=(KOREAN_FONT, 10, "bold"), spacing1=8)
        text.tag_config("note", foreground="#777777", font=(KOREAN_FONT, 9))
        text.tag_config("warn", foreground=ui_theme.DANGER)
        text.tag_config("code", font=(MONO_FONT, 9), background="#f2f4f6")
        text.tag_config("step", lmargin1=8, lmargin2=28)
        text.tag_config("bullet", lmargin1=8, lmargin2=22)
        text.tag_config("center", justify="center")
        embedded: list[tk.Widget] = []

        def on_wheel(event):
            if sys.platform == "darwin":
                step = -event.delta
            else:
                step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
            text.yview_scroll(step, "units")
            return "break"

        def bind_wheel(widget):
            # 글 사이에 넣은 버튼 상자 위에서도 휠로 스크롤되게(기본은 Text 위에서만 됨)
            widget.bind("<MouseWheel>", on_wheel)
            widget.bind("<Button-4>", lambda e: text.yview_scroll(-1, "units"))
            widget.bind("<Button-5>", lambda e: text.yview_scroll(1, "units"))
            for child in widget.winfo_children():
                bind_wheel(child)

        def put(content, *tags):
            text.insert("end", content, tags)

        def picture(filename):
            try:
                path = connect_help.help_image_path(filename)
                photo = tk.PhotoImage(file=str(path), master=win)
            except Exception:
                put(f"(그림 파일을 찾지 못했습니다: {filename})\n", "note")
                return
            win._help_photos.append(photo)
            text.image_create("end", image=photo, padx=4, pady=6)
            put("\n", "center")

        def window(widget):
            embedded.append(widget)
            text.window_create("end", window=widget, padx=4, pady=6)
            put("\n")

        def finish():
            text.config(state="disabled")  # 읽기 전용(드래그 선택·Ctrl+C 복사는 됨)
            for widget in embedded:
                bind_wheel(widget)
            text.yview_moveto(0)

        return {"win": win, "text": text, "put": put, "picture": picture, "window": window, "finish": finish}

    def _show_connect_vscode_help(self):
        g = self._open_guide_window("VS Code의 Claude에 RAG 저장소 연결하기",
                                    "등록한 문서를 VS Code의 Claude가 찾아보게 연결합니다")
        win, put, picture = g["win"], g["put"], g["picture"]

        infos = connect_help.store_infos({
            "mcp_url": register.MCP_URL, "mcp_url_shared": register.MCP_URL_SHARED,
        })

        put("이 프로그램으로 등록한 문서를 VS Code의 Claude(Claude Code 확장)가 찾아볼 수 있게 연결하는 방법입니다.\n"
            "기본 방법은 방법 A(터미널 명령)입니다. 방법 B(claude.ai 커넥터)는 (확인 필요) 방법이며, 둘 중 하나만 하면 "
            "됩니다.\n")
        put("※ 그림은 실제 화면과 다를 수 있는 설명용 그림입니다. 메뉴 이름도 프로그램 버전·언어 설정에 따라 조금 다를 수 "
            "있습니다.\n", "note")

        # --- 1단계: 복사 ---
        put("1단계. 내 저장소 주소·명령 복사하기\n", "h2")
        put("아래 버튼은 이 프로그램 설정에 저장된 내 저장소 주소(본인 키 포함)를 복사합니다. 화면에는 키를 ****로 가려서 "
            "보여 줍니다. 복사한 뒤 방법 A 또는 B에서 붙여넣기(Ctrl+V, Mac은 Command+V)만 하면 됩니다.\n")
        g["window"](self._build_connect_copy_box(g["text"], infos, win))

        # --- 방법 A (기본) ---
        put("방법 A. VS Code 터미널에서 명령으로 등록하기 (기본 방법)\n", "h2")
        for line in (
            "① VS Code 위쪽 메뉴에서 '터미널' → '새 터미널'을 누릅니다(단축키 Ctrl+Shift+`).\n",
            "② 1단계의 [명령 복사]로 복사한 명령을 터미널에 붙여넣습니다(마우스 오른쪽 클릭 또는 Ctrl+V).\n",
            "③ Enter를 누릅니다. 추가되었다는 (영어) 안내가 나오면 성공입니다.\n",
        ):
            put(line, "step")
        picture("connect_a1_terminal.png")
        put("④ VS Code의 Claude 창을 닫았다가 다시 열거나, VS Code를 다시 시작합니다.\n", "step")
        put("명령 모양(키는 가림): ", "note")
        sample = infos["personal"].display_command() if infos["personal"].ok else \
            'claude mcp add --transport http --scope user utinfo-rag-personal "https://(서버 주소)/mcp?key=****"'
        put(sample + "\n", "code")
        put("--scope user는 '이 PC의 내 계정 전체에서 사용'이라는 뜻이라, VS Code에서 어느 폴더를 열어도 연결됩니다.\n",
            "note")

        put("터미널에 'claude' 명령을 찾을 수 없다고 나올 때\n", "h3")
        put("('claude' 용어가 cmdlet ... 이름으로 인식되지 않습니다 / command not found 같은 문구)\n", "note")
        put("VS Code에 Claude 확장만 설치된 PC는 터미널에서 claude 명령을 바로 쓸 수 없을 수 있습니다. 아래 중 하나를 "
            "하세요.\n")
        bullets = []
        if sys.platform == "win32":
            bullets.append(
                "• Windows: 1단계의 [명령 복사(claude 명령이 없을 때)]를 눌러 복사한 명령을 붙여넣습니다. VS Code 확장 안에 "
                "들어 있는 Claude 프로그램을 찾아 실행하는 명령입니다. PowerShell 터미널 전용이니, 터미널 오른쪽 위에 "
                "'powershell'이라고 보이는지 확인하세요.\n")
        bullets.append(
            "• Claude Code 명령줄 프로그램을 설치합니다: 안내 문서 https://code.claude.com/docs/en/setup 를 따라 설치한 뒤 "
            "VS Code를 다시 시작하고 ②부터 다시 합니다. 설치가 어려우면 사내 담당자에게 문의하세요.\n")
        for line in bullets:
            put(line, "bullet")

        # --- 방법 B (확인 필요) ---
        put("방법 B. claude.ai 웹사이트에 커넥터로 등록하기 (확인 필요)\n", "h2")
        put("아래 조건이 모두 맞아야 쓸 수 있으며, 이 프로그램에서는 확인하지 못한 방법입니다.\n", "warn")
        for line in (
            "• 사내 서버 주소가 외부(claude.ai 쪽)에서 접속 가능해야 합니다. 사내망에서만 열리면 연결되지 않습니다.\n",
            "• 본인 키가 든 주소가 claude.ai 계정에 저장됩니다.\n",
            "• VS Code의 Claude 확장이 claude.ai 구독 계정으로 로그인되어 있어야 합니다.\n",
        ):
            put(line, "bullet")
        for line in (
            "① 웹 브라우저에서 claude.ai에 로그인합니다. VS Code의 Claude에 로그인한 것과 같은 계정이어야 합니다.\n",
            "② 내 이름(프로필) 메뉴를 눌러 '설정'으로 들어갑니다.\n",
            "③ '커넥터'(영문 화면: Connectors)를 누릅니다.\n",
            "④ '사용자 지정 커넥터 추가'(영문 화면: Add custom connector)를 누릅니다.\n",
        ):
            put(line, "step")
        picture("connect_b1_connectors.png")
        for line in (
            "⑤ 이름 칸에 알아보기 쉬운 이름을 적습니다. 예: utinfo-rag-personal\n",
            "⑥ 주소(원격 MCP 서버 URL) 칸에 1단계의 [주소 복사]로 복사한 주소를 붙여넣습니다.\n",
            "⑦ '추가'를 누릅니다. 공용 저장소도 쓰려면 이름을 utinfo-rag-shared로 바꿔 한 번 더 추가합니다.\n",
        ):
            put(line, "step")
        picture("connect_b2_add_dialog.png")
        put("⑧ VS Code를 완전히 껐다가 다시 켭니다. 같은 claude.ai 계정으로 로그인한 VS Code의 Claude에서도 이 커넥터를 "
            "쓸 수 있습니다.\n", "step")
        put("참고: 사용자 지정 커넥터 메뉴는 요금제나 회사(팀) 계정 관리자 설정에 따라 보이지 않을 수 있습니다. 메뉴가 "
            "없으면 방법 A를 쓰세요.\n", "note")

        # --- 연결 확인 ---
        put("연결 확인하기\n", "h2")
        for line in (
            "① VS Code의 Claude 입력칸에 /mcp 를 입력하고 Enter를 누릅니다.\n",
            "② 목록에서 utinfo-rag-personal(방법 B에서는 커넥터에 붙인 이름)이 연결됨(Connected)으로 보이는지 "
            "확인합니다.\n",
        ):
            put(line, "step")
        picture("connect_c1_mcp_status.png")
        put("③ 시험 삼아 \"내 저장소에서 회의록 관련 문서 찾아줘\"처럼 물어봅니다. 처음 도구를 쓸 때 허락을 물으면 "
            "허용을 누릅니다.\n", "step")
        picture("connect_c2_try_search.png")

        # --- 자주 나는 문제 ---
        put("자주 나는 문제\n", "h2")
        for title, body in (
            ("401 (Unauthorized, 인증 실패)",
             "키가 틀렸거나, 재발급해서 예전 키가 더 이상 쓰이지 않는 경우입니다. 이 프로그램 위쪽의 "
             "'개인인증키 발급/재발급...'에서 키를 확인한 뒤 이 창을 다시 열어 새로 복사하고, 등록을 다시 하세요. "
             "방법 A는 먼저 터미널에서  claude mcp remove utinfo-rag-personal  을 실행해 지운 뒤 다시 추가합니다. "
             "방법 B는 claude.ai 커넥터 목록에서 지우고 다시 추가합니다."),
            ("404 (Not Found)",
             "주소가 틀린 경우입니다. 주소를 손으로 고치지 말고 1단계 버튼으로 다시 복사해서 등록하세요."),
            ("502 / 503",
             "서버가 잠시 멈췄거나 점검 중인 경우입니다. 잠시 뒤 다시 해 보고, 계속되면 담당자에게 알려 주세요."),
            ("목록에 안 보이거나 바뀐 게 없음",
             "VS Code를 완전히 껐다가 다시 켜세요. 방법 A로 등록한 것은 명령을 실행한 그 PC·그 사용자 계정에서만 "
             "보입니다. 이미 있다는 안내가 나오면 위 remove 명령으로 지운 뒤 다시 추가하세요."),
            ("커넥터가 연결 실패·끊김으로 보임",
             "claude.ai 설정 > 커넥터에서 해당 커넥터를 다시 연결하거나, 지운 뒤 다시 추가하세요. 이 프로그램 위쪽의 "
             "'개인키:' 상태가 정상(✓)인지도 확인하세요."),
        ):
            put("• " + title + "\n", "h3")
            put(body + "\n", "bullet")
        g["finish"]()

    # 4.6.0: "도움말 > Claude 데스크톱에 RAG 저장소 연결하기"(사용자 요청: "클로드 데스크톱 안내도 반영해").
    # 근거 있는 사실만 적는다: (1) [설정...] > 'MCP 연동' 탭은 mcp_config_helper.SERVER_TEMPLATES의 3개
    # (PMS_redmine/groupware/mediawiki)만 claude_desktop_config.json에 쓰고 RAG 저장소 주소 칸은 없다.
    # (2) 저장 위치·재시작 안내는 mcp_config_helper(find_claude_config_paths/restart_notice) 그대로.
    # (3) RAG 저장소를 데스크톱 앱에 붙이는 방법으로 이 프로그램에 있는 것은 VS Code 안내 방법 B와 같은 claude.ai
    # 커넥터 등록뿐이며, 이것도 확인하지 못한 방법이라 "(확인 필요)"로 표시한다. 설정 파일에 원격 주소를 직접 넣는
    # 방식은 이 프로그램이 지원하지 않고 근거도 없어 안내하지 않는다.
    # open_settings_dialog의 탭 순서: Qdrant 저장소, 위키(문서등록), MCP 연동, 이미지 처리 모델, 온톨로지 사용(4.7.1에서 분리)
    _SETTINGS_TAB_MCP = 2
    _SETTINGS_TAB_IMAGE = 3
    _SETTINGS_TAB_CONCEPT = 4

    def _show_connect_desktop_help(self):
        g = self._open_guide_window("Claude 데스크톱에 RAG 저장소 연결하기",
                                    "등록한 문서를 Claude 데스크톱 앱이 찾아보게 연결합니다")
        win, put, picture = g["win"], g["put"], g["picture"]
        infos = connect_help.store_infos({
            "mcp_url": register.MCP_URL, "mcp_url_shared": register.MCP_URL_SHARED,
        })
        tab_names = ", ".join(t["label"] for t in mcp_config_helper.SERVER_TEMPLATES.values())

        put("이 프로그램으로 등록한 문서를 Claude 데스크톱 앱(PC에 설치해서 쓰는 Claude 프로그램)이 찾아볼 수 있게 "
            "연결하는 방법입니다. VS Code에서 쓰려면 [도움말] > 'VS Code의 Claude에 RAG 저장소 연결하기'를 보세요.\n")
        put("먼저 알아 두세요\n", "h2")
        put(f"이 프로그램의 [설정...] > 'MCP 연동' 탭은 사내 MCP 서버({tab_names}) 연결만 Claude 데스크톱 설정 파일"
            "(claude_desktop_config.json)에 넣어 줍니다. RAG 저장소(개인·공용) 주소는 이 탭에서 넣을 수 없습니다.\n", "warn")
        put("그래서 지금 이 프로그램이 안내할 수 있는 방법은 아래 claude.ai 커넥터 등록 하나이며, 이 방법도 이 프로그램에서 "
            "확인하지 못한 (확인 필요) 방법입니다.\n")
        put("※ 그림은 실제 화면과 다를 수 있는 설명용 그림입니다. 메뉴 이름도 프로그램 버전·언어 설정에 따라 조금 다를 수 "
            "있습니다.\n", "note")

        # --- 1단계: 주소 복사 ---
        put("1단계. 내 저장소 주소 복사하기\n", "h2")
        put("아래 버튼은 이 프로그램 설정에 저장된 내 저장소 주소(본인 키 포함)를 복사합니다. 화면에는 키를 ****로 가려서 "
            "보여 줍니다.\n")
        g["window"](self._build_connect_copy_box(g["text"], infos, win, mode="desktop"))

        # --- 2단계: claude.ai 커넥터 (확인 필요) ---
        put("2단계. claude.ai 웹사이트에 커넥터로 등록하기 (확인 필요)\n", "h2")
        put("아래 조건이 모두 맞아야 쓸 수 있으며, 이 프로그램에서는 확인하지 못한 방법입니다.\n", "warn")
        for line in (
            "• 사내 서버 주소가 외부(claude.ai 쪽)에서 접속 가능해야 합니다. 사내망에서만 열리면 연결되지 않습니다.\n",
            "• 본인 키가 든 주소가 claude.ai 계정에 저장됩니다.\n",
            "• Claude 데스크톱 앱이 커넥터를 등록한 것과 같은 claude.ai 계정으로 로그인되어 있어야 합니다.\n",
        ):
            put(line, "bullet")
        for line in (
            "① 웹 브라우저에서 claude.ai에 로그인합니다. Claude 데스크톱 앱에 로그인한 것과 같은 계정이어야 합니다.\n",
            "② 내 이름(프로필) 메뉴를 눌러 '설정'으로 들어갑니다.\n",
            "③ '커넥터'(영문 화면: Connectors)를 누릅니다.\n",
            "④ '사용자 지정 커넥터 추가'(영문 화면: Add custom connector)를 누릅니다.\n",
        ):
            put(line, "step")
        picture("connect_b1_connectors.png")
        for line in (
            "⑤ 이름 칸에 알아보기 쉬운 이름을 적습니다. 예: utinfo-rag-personal\n",
            "⑥ 주소(원격 MCP 서버 URL) 칸에 1단계의 [주소 복사]로 복사한 주소를 붙여넣습니다.\n",
            "⑦ '추가'를 누릅니다. 공용 저장소도 쓰려면 이름을 utinfo-rag-shared로 바꿔 한 번 더 추가합니다.\n",
        ):
            put(line, "step")
        picture("connect_b2_add_dialog.png")
        quit_hint = ("Claude 메뉴 > 종료(⌘Q)" if sys.platform == "darwin" else
                     "창만 닫으면 트레이(작업 표시줄 오른쪽 아래)에 남아 있으니 트레이 아이콘 오른쪽 클릭 > 종료")
        put(f"⑧ Claude 데스크톱 앱을 완전히 끝낸 뒤({quit_hint}) 다시 실행합니다.\n", "step")
        put("참고: 같은 계정으로 로그인한 Claude 데스크톱 앱에 이 커넥터가 보이는지는 이 프로그램에서 확인하지 못했습니다. "
            "사용자 지정 커넥터 메뉴는 요금제나 회사(팀) 계정 관리자 설정에 따라 보이지 않을 수 있습니다. 메뉴가 없거나 "
            "연결되지 않으면 사내 담당자에게 문의하세요.\n", "note")

        # --- 확인 ---
        put("연결 확인하기\n", "h2")
        put("Claude 데스크톱 앱에서 \"내 저장소에서 회의록 관련 문서 찾아줘\"처럼 물어봅니다. 처음 도구를 쓸 때 허락을 "
            "물으면 허용을 누릅니다.\n", "step")

        # --- 'MCP 연동' 탭이 하는 일 ---
        put("참고: [설정...] > 'MCP 연동' 탭이 하는 일\n", "h2")
        put(f"{tab_names} 연결에 필요한 값(주소·계정·키)만 입력하고 저장하면 Claude 데스크톱 설정 파일"
            "(claude_desktop_config.json)에 반영합니다. 설정 파일을 직접 열어 고칠 필요가 없습니다.\n")
        if sys.platform == "win32":
            put("저장 위치(Windows): %LOCALAPPDATA%\\Claude-Data\\claude_...\\ 폴더가 있으면 그 안의 파일(새 Claude 데스크톱 "
                "앱이 읽는 파일)과 예전 위치(%APPDATA%\\Claude\\ 등)의 파일에 함께 저장합니다. 저장하면 뜨는 창에 실제로 "
                "저장한 경로가 나옵니다.\n", "note")
        elif sys.platform == "darwin":
            put("저장 위치(macOS): ~/Library/Application Support/Claude/claude_desktop_config.json\n", "note")
        put(mcp_config_helper.restart_notice() + "\n", "warn")
        put("위키 계정은 [설정...] > '위키(문서등록)' 탭 한 곳에서만 입력합니다. 저장하면 Claude 데스크톱의 MediaWiki "
            "연결에도 함께 반영됩니다(이 PC에 MediaWiki MCP 실행 파일이나 설정이 있을 때).\n", "note")
        open_btn = ui_theme.make_button(g["text"], "설정 열기 (MCP 연동 탭)",
                                        lambda: self.open_settings_dialog(initial_tab=self._SETTINGS_TAB_MCP),
                                        kind="ghost")
        g["window"](open_btn)

        # --- 자주 나는 문제 ---
        put("자주 나는 문제\n", "h2")
        for title, body in (
            ("401 (Unauthorized, 인증 실패)",
             "키가 틀렸거나, 재발급해서 예전 키가 더 이상 쓰이지 않는 경우입니다. 이 프로그램 위쪽의 "
             "'개인인증키 발급/재발급...'에서 키를 확인한 뒤 이 창을 다시 열어 새로 복사하고, claude.ai 커넥터 목록에서 "
             "지운 뒤 다시 추가하세요."),
            ("404 (Not Found)",
             "주소가 틀린 경우입니다. 주소를 손으로 고치지 말고 1단계 버튼으로 다시 복사해서 등록하세요."),
            ("502 / 503",
             "서버가 잠시 멈췄거나 점검 중인 경우입니다. 잠시 뒤 다시 해 보고, 계속되면 담당자에게 알려 주세요."),
            ("'MCP 연동'에 저장했는데 Claude 데스크톱에 바뀐 게 없음",
             mcp_config_helper.restart_notice()),
            ("'MCP 연동' 탭에 RAG 저장소 칸이 없음",
             "지금 버전은 RAG 저장소 주소를 Claude 데스크톱 설정 파일에 넣는 기능이 없습니다. 위 2단계(확인 필요)를 "
             "쓰거나, VS Code의 Claude를 쓰세요."),
        ):
            put("• " + title + "\n", "h3")
            put(body + "\n", "bullet")
        g["finish"]()

    def _open_help_link(self, key: str):
        """4.6.0: 머리말 아래 안내 줄 링크의 열기 동작을 한곳에 모음(AI_HELP_LINKS 참고)."""
        target = next(t for k, _text, t in self.AI_HELP_LINKS if k == key)
        if target.startswith(("http://", "https://")):
            webbrowser.open(target)
        else:
            getattr(self, target)()
        return "break"

    def _show_usage_guide(self):
        """4.2.0: 도움말 > 프로그램 사용 방법 - 재디자인된 화면 기준(버튼·항목 이름은 실제 화면 문구 그대로)."""
        g = self._open_guide_window("프로그램 사용 방법", f"{APP_DISPLAY_NAME} v{APP_VERSION}")
        put, picture = g["put"], g["picture"]

        logo = ui_theme.load_logo(connect_help.asset_path("utinfo_ci_navy_3x.png"), ui_theme.px(44),
                                  master=g["win"])
        if logo is not None:  # 밝은 배경에는 남보라(#31379e)로 칠한 CI
            g["win"]._help_photos.append(logo)
            g["text"].image_create("end", image=logo, padx=2, pady=4)
            put("\n")
        put("문서를 AI가 검색할 수 있게 벡터 저장소(Qdrant)에 등록하는 프로그램입니다. 위에서 아래로 "
            "1 → 2 → 3 순서로 쓰면 됩니다.\n")
        put("※ 그림은 설명용 그림으로, 실제 화면과 조금 다를 수 있습니다.\n", "note")

        put("화면 구성\n", "h2")
        picture("usage_01_overview.png")
        for line in (
            "① 맨 위 머리말: [개인인증키 발급/재발급...] · [설정...] · [도움말] 단추. 바로 아래 안내 줄의 "
            "[VS Code 연결 방법]은 'VS Code의 Claude에 RAG 저장소 연결하기'를, [Claude 데스크톱 연결]은 'Claude 데스크톱에 "
            "RAG 저장소 연결하기'를, [매뉴얼]은 이 '프로그램 사용 방법'을 엽니다([도움말] 메뉴와 같은 창)\n",
            "② 그 아래 줄: 개인키 · 공용키 · 전략기획실키 상태(✓ 정상이면 등록 가능)에 이어 온톨로지 사용 · "
            "서버 개념 기능(온톨로지) · 개인 저장소 개념 기능 선택 · 처리 시간 · 버전이 가로로 이어집니다(창이 좁으면 다음 "
            "줄로 넘어감). 새 버전이 있으면 맨 앞에 알림이 나옵니다\n",
            "③ 카드 1 '등록 대상 · 문서 정보'\n",
            "④ 카드 2 '벡터저장소 파일등록'\n",
            "⑤ 아래 고정 영역 3 '진행 · 결과'\n",
        ):
            put(line, "step")
        put("그 밖의 카드(텍스트 등록, 삭제, 내 저장소 보기, 위키)는 위쪽 영역을 스크롤해서 봅니다. 위쪽 카드 영역과 "
            "아래 '진행 · 결과' 사이의 경계(점 3개 손잡이 ●●●)를 마우스로 끌면 두 영역의 크기를 바꿀 수 있습니다. 창 "
            "가장자리를 끌어 창 크기도 바꿀 수 있고, 창 크기·위치·경계 위치는 다음 실행 때 그대로 열립니다.\n", "note")

        put("처음 한 번: 개인인증키 받기\n", "h2")
        put("① 머리말의 [개인인증키 발급/재발급...]을 누르고 그룹웨어 ID·비밀번호를 입력해 '발급'을 누릅니다.\n", "step")
        put("② 발급된 주소는 설정에 자동으로 저장됩니다. 위쪽 줄에 '개인키: ✓ 정상'이 보이면 준비 끝입니다.\n", "step")

        put("1. 등록 대상 · 문서 정보 입력\n", "h2")
        picture("usage_02_meta.png")
        for line in (
            "① 저장할 곳을 체크합니다: '개인 저장소에 등록'(기본), '공용 저장소에 등록', '전략기획실 자료저장소 등록'. "
            "여러 개를 체크하면 같은 내용이 모두에 저장됩니다.\n",
            "② 사업명을 입력합니다(선택).\n",
            "③ 프로젝트 코드를 입력합니다(선택, 예: 26-PRJ-0045 - 전각·소문자는 자동으로 반각 대문자로 바뀜). "
            "이어서 문서유형·사업유형을 고릅니다.\n",
            "④ 작성날짜는 📅 단추로 고르거나 YYYY-MM-DD로 적습니다(비우면 파일 수정일). 버전·태그(쉼표로 구분)도 "
            "적을 수 있습니다.\n",
            "⑤ 전에 입력한 값은 칸 오른쪽 ▼ 목록에 남습니다. [비우기]는 입력칸을, [입력 이력 지우기]는 목록을 지웁니다.\n",
        ):
            put(line, "step")
        put("문서유형·사업유형이 비어 있으면 등록 전에 확인 창이 뜹니다. 사업명·프로젝트 코드는 선택 항목입니다.\n", "note")
        put("위쪽 줄에서 키가 '미설정'이거나 실패(✗)로 표시된 저장소를 체크하면 알림이 뜨고 체크가 풀립니다(실패는 한 번 "
            "다시 확인한 뒤 알림). [설정...] > [Qdrant 저장소]에서 키를 입력한 뒤 다시 체크하세요.\n", "note")

        put("2. 파일 등록 (끌어다 놓기 / 선택)\n", "h2")
        picture("usage_03_drop.png")
        for line in (
            "① 탐색기에서 파일이나 폴더를 상자 안으로 끌어다 놓습니다(여러 개 가능).\n",
            "② 또는 [파일 선택...] / [폴더 선택...]을 누릅니다. 놓거나 고르는 즉시 등록이 시작됩니다"
            "(그래서 1단계를 먼저 합니다).\n",
            "③ 문서 속 그림 글자까지 등록하려면 등록 전에 '이미지 처리(추출/OCR/캡션)'를 켭니다(느려짐, ⓘ에 필요한 "
            "프로그램 안내).\n",
            "④ 그림은 문서에 배치된 크기가 페이지(A4) 넓이의 1/3(기본) 이상인 것만 처리합니다. 기준은 [설정...] > "
            "'이미지 처리 모델'에서 바꿉니다(작은 그림·로고는 건너뛰고 "
            "진행 상태 로그에 개수를 남김). 그림 파일을 직접 등록하면 항상 처리합니다.\n",
            "⑤ '등록 후 원본 삭제(휴지통으로 이동)'를 켜면 등록이 끝난 뒤 놓은 파일·폴더를 휴지통으로 옮깁니다(시작 전에 "
            "한 번 확인). 옮기는 것은 일반 텍스트(.txt)·마크다운(.md), 그림·개체 없는 .docx, 글자만 있는 .pdf, 빈 파일뿐이며 "
            "그 밖의 형식은 등록만 하고 원본은 남깁니다. 실패한 파일도 남깁니다. 영구 삭제는 하지 않으며, 휴지통을 "
            "쓸 수 없는 위치(네트워크·이동식 드라이브 등)는 그대로 둡니다. 등록 한 번이 끝나면 체크가 다시 꺼집니다.\n",
        ):
            put(line, "step")

        put("3. 진행 화면 보는 법\n", "h2")
        picture("usage_04_progress.png")
        for line in (
            "① 단계: 1. 파일 읽기 → 2. 변환/분할 → 3. 전송 → 4. 완료. 보라색 = 지금 단계, 초록색 = 끝난 단계, "
            "빨간색 = 실패한 단계.\n",
            "② 내 PC와 저장소 사이를 움직이는 점 = 지금 통신 중이라는 뜻입니다. 파랑 = 등록, 초록 = 받아오기(검색·목록), "
            "빨강 = 삭제, 남색 = 위키 업로드. 가운데 글자는 지금 파일과 처리한 개수(예: 전송 50/75 청크)입니다.\n",
            "③ 진행 막대와 % = 실제로 처리한 파일·페이지·청크 수로 계산한 값입니다. 막대가 좌우로 오가기만 하면 "
            "아직 개수를 알 수 없는 단계(서버 연결 중, 검색·목록 조회·삭제)라는 뜻입니다.\n",
            "④ 파일별 상태 색: 회색 대기 · 보라 진행 · 초록 완료 · 빨강 실패 · 주황 건너뜀(내용 없음 등). "
            "막대 아래 오른쪽에 상태별 개수, 오른쪽 '진행 상태 / 오류'에 자세한 기록이 남습니다.\n",
            "⑤ [업로드 중지]: 등록하는 동안에만 누를 수 있습니다. 아래 '업로드 중지하기'를 보세요.\n",
            "⑥ [실패 파일 다시 시도]: 파일등록이 끝난 뒤 실패한 파일이 있으면 켜집니다. 실패한 파일과 중지로 시작하지 않은 "
            "파일만 처음과 같은 저장소·메타정보로 다시 등록합니다(완료·건너뜀·일부만 저장된 파일은 제외).\n",
        ):
            put(line, "step")

        put("업로드 중지하기\n", "h2")
        for line in (
            "① 진행 막대 옆 [업로드 중지]를 누르고, 확인 창에서 '예'를 누릅니다.\n",
            "② 단추가 '중지하는 중…'으로 바뀝니다. 이미 서버로 보낸 묶음은 응답을 받은 뒤 멈추므로 몇 초~몇십 초 "
            "걸릴 수 있습니다(그동안 프로그램은 멈추지 않습니다). 문서를 읽는 중이면 다음 페이지·그림에서, 보내는 "
            "중이면 다음 묶음(25청크) 전에, 다시 시도하려고 기다리는 중이면 바로 멈춥니다.\n",
            "③ 멈추면 결과가 파일별로 나옵니다: 완료(모두 저장) · 일부만 저장(앞부분만 저장됨) · 시작 안 함. 중지 "
            "시점 파일을 읽기만 하고 아직 보내지 않았다면 '중지(저장 없음)'로 나옵니다.\n",
        ):
            put(line, "step")
        picture("usage_06_stopped.png")
        put("이미 저장된 분량은 지워지지 않고 서버에 남습니다. '일부만 저장'된 파일을 그대로 다시 등록하면 저장돼 "
            "있던 앞부분이 한 번 더 저장(중복)됩니다. 깨끗하게 다시 올리려면 '벡터저장소 파일 단위삭제'로 그 파일을 "
            "지운 뒤 등록하세요 - 이때 같은 파일을 예전에 정상 등록해 둔 내용도 함께 지워집니다(서버가 둘을 구분할 "
            "수 없어서, 이 프로그램이 일부 저장분만 골라 자동으로 지우지는 않습니다). '시작 안 함' 파일은 아무것도 "
            "저장되지 않았으니 그대로 다시 등록하면 됩니다.\n", "note")
        put("등록 중에 창을 닫으면 같은 확인 창이 뜨고, 업로드가 멈춘 뒤에 창이 닫힙니다.\n", "note")

        put("결과 확인\n", "h2")
        picture("usage_05_result.png")
        for line in (
            "① 끝나면 진행 막대 아래에 요약이 나옵니다. 예: '완료: 파일 3/3개 · 텍스트 청크 42개 · 소요 25초'. "
            "초록색 = 모두 완료, 주황색 = 일부 실패·중지됨, 빨간색 = 실패. 실패가 있으면 '원인: … → 다음 행동'이 "
            "함께 나오니 그대로 따라 하세요.\n",
            "② 파일별 상태 목록에서 어느 파일이 실패했는지 확인합니다(빨간색). 실패한 파일만 다시 등록하면 됩니다.\n",
            "③ 자동 재전송: 서버 응답 문제로 아무것도 저장되지 않은 파일은 끝난 뒤 자동으로 최대 2번(3초·10초 뒤) 다시 "
            "보냅니다. 진행 화면에 '재시도 1/2'가 보이고, 결과에 '재시도로 성공 N개 · 최종 실패 M개'가 나옵니다. 일부만 저장된 "
            "파일, 저장됐는지 알 수 없는 파일(응답을 못 받음), 다시 보내도 안 되는 오류(형식·암호·파일 없음·키 오류)는 중복을 "
            "막기 위해 자동으로 보내지 않고 로그에 이유를 남깁니다. [업로드 중지]를 누르면 재전송도 멈춥니다. 위키 업로드는 "
            "자동 재전송하지 않습니다.\n",
        ):
            put(line, "step")
        put("위쪽 줄의 '처리 시간(완료)'에 전체 걸린 시간이 남습니다.\n", "note")

        put("검색 품질 점검(선택)\n", "h2")
        picture("usage_07_quality.png")
        for line in (
            "① 파일등록 아래 카드의 [검색 품질 점검 열기]를 눌러 펼치고 저장소와 점검 방법을 고릅니다.\n",
            "② '내 질문으로 점검'은 예시처럼 '질문 | 정답 문서'를 적거나 엑셀·CSV·텍스트 파일을 불러옵니다.\n",
            "③ [점검 시작]을 누르면 결과가 아래에 나옵니다.\n",
            "④ 점검 결과(숫자만)와 결과 평가는 원할 때만 보냅니다. 확인란을 켜야 단추를 누를 수 있습니다(서버가 지원할 때만 "
            "보임).\n",
        ):
            put(line, "step")

        put("그 밖의 기능\n", "h2")
        for title, body in (
            ("벡터저장소 텍스트 등록", "파일 없이 글을 바로 등록합니다. '제목:'을 적고(Ctrl+V, Mac은 Command+V 가능), '본문:' 칸에 "
             "글을 붙여넣은 뒤([붙여넣기] 단추는 본문용) [텍스트 등록]. 1단계의 저장소·메타정보(사업명·프로젝트 코드·문서유형·"
             "태그 등)가 함께 적용되며, 작성날짜를 비우면 파일 수정일 대신 등록한 날짜가 들어갑니다."),
            ("내 개인 저장소 보기", "[내 저장소 목록 보기...]를 누르면 내 저장소에 등록된 파일과 청크·이미지 수를 "
             "보여 줍니다."),
            ("벡터저장소 파일 단위삭제(되돌릴 수 없음)", "[파일 선택...]으로 등록했던 파일을 고르고 [삭제]. 1단계 "
             "체크박스 중 정확히 하나만 체크된 저장소에서 지웁니다."),
            ("키워드로 검색해서 삭제 (되돌릴 수 없음)", "'검색어:'를 넣고 [검색] → 목록에서 지울 항목 선택 → "
             "[선택 항목 삭제]. 마찬가지로 체크박스는 하나만."),
            ("위키 문서 등록 / URL 목록으로 위키 등록", "파일을 '위키 문서 등록' 카드의 상자에 끌어다 놓거나 [파일 선택...]으로 사내 "
             "위키에 올립니다. URL 목록은 제목 한 줄·URL 한 줄을 번갈아 붙여넣고 [URL 위키에 업로드]."),
            ("내 개인 저장소 검색", "같은 창의 [검색] 탭에서 검색어를 넣고 Enter(또는 [검색]). '사업 코드'를 고르면 그 "
             "코드로 등록한 자료만 찾습니다(코드 없이 등록한 예전 문서는 빠짐). 결과는 관련도 순이며, 누르면 아래에 본문이 "
             "보입니다. [복사]는 본문과 출처를 복사하고, [파일 위치]는 원본 파일이 이 PC에 있을 때만 켜지며 폴더에서 "
             "선택해 보여줍니다(파일을 열지는 않음). 뜻이 비슷한 것을 찾는 검색이라 검색어가 그대로 없는 결과도 나올 수 "
             "있습니다."),
            ("설정...", "저장소 주소(개인·공용·전략기획실), 위키 계정(위키(문서등록) 탭 한 곳에서만 입력 - 저장하면 Claude 데스크톱의 "
             "MediaWiki 연결에도 함께 반영되고, Claude 앱을 재시작해야 적용), Claude 데스크톱 MCP 연동, 이미지 처리 모델(글자 읽기·"
             "그림 설명 프로그램), 온톨로지 사용을 탭별로 바꿉니다(탭 순서: Qdrant 저장소 · 위키(문서등록) · MCP 연동 · 이미지 "
             "처리 모델 · 온톨로지 사용). 이미지 처리 모델은 [도움말] > '이미지 처리 모델 연결 방법'을 보세요. "
             "'온톨로지 사용'(기본 꺼짐, 별도 탭)은 등록한 문서 조각을 LLM으로 회사 개념 목록에 분류하는 기능으로, "
             "[저장] → [시험 추출] 통과 뒤 [켜기]를 눌러야 동작합니다. 한 번 설정하고 켜면 config.json에 저장돼 프로그램을 "
             "다시 실행해도 유지됩니다(자세한 방법은 같은 도움말의 '온톨로지 사용' 절). "
             "입력을 마치거나 [저장]·[연결 확인]을 누르면 칸 아래에 '✓ 연결 정상' / '✗ 연결 실패: 원인'이 나옵니다(실패해도 "
             "저장은 됨, 비밀번호는 칸을 벗어날 때만 확인)."),
            ("온톨로지 사용 상태 줄 (4.7.1)", "위쪽 키 상태 바로 다음에 '온톨로지 사용: – 사용 안 함'(회색, 기본)이 보입니다. "
             "켜 두면 연결 상태(초록 ✓ 정상 / 주황 ! 주의 / 빨강 ✗ 실패 / 파랑 … 점검 중 / 회색 – 점검 전)와 "
             "엔진·범위·모델을 색과 기호로 바로 보여 줍니다. 마우스를 올리면 그 상태의 뜻·사유·마지막 점검 시각·해결 "
             "방법이 설명으로 뜨고, 누르면(또는 Tab으로 옮겨 Enter) 설정 > '온톨로지 사용' 탭이 열립니다. 꺼져 있으면 점검·LLM "
             "호출을 하지 않고 저장된 설정만 읽어 표시합니다."),
            ("LLM 서버 필요·등록 시작 연결 확인 (4.8.5)", "온톨로지 사용에는 LLM 서버가 필요합니다. 이 PC에 Ollama나 LM "
             "Studio 같은 LLM 프로그램을 설치해 실행해 두세요(이 PC 권장, 사내 LLM 서버도 쓸 수 있음). 켜 둔 동안에는 파일 "
             "등록을 시작할 때마다 LLM 서버 연결을 한 번 확인합니다(모델 목록만 묻고 문서는 보내지 않음, 등록은 기다리지 "
             "않음). 연결되지 않으면 위쪽 상태 표시 아래에 노랑 '⚠ LLM 연결 안 됨 – 이번 등록은 개념 분류를 "
             "건너뜁니다'가 보이고 진행 로그에도 한 줄 남습니다. 등록은 그대로 하고 설정은 자동으로 끄지 않으며, LLM을 다시 "
             "켜면 다음 등록 시작 때(또는 설정 탭 [점검]) 경고가 사라집니다."),
            ("서버 개념 기능(온톨로지) 상태 (4.8.4)", "'온톨로지 사용' 바로 다음의 '서버 개념 기능(온톨로지):' 표시는 체크한 저장소마다 서버(관리자)가 "
             "그 저장소에 개념(온톨로지) 기능을 적용해 두었는지 보여 줍니다: 초록 ✓ 사용 중 / 회색 – 사용 안 함(분류 결과를 "
             "보내도 쓰이지 않으니 관리자에게 적용 요청) / 노랑 ? 확인 불가(구버전 서버·연결 안 됨 - 등록·분류에는 영향 "
             "없음) / 회색 – 서버 설정 필요(저장소 주소 없음 - 확인하지 않음). '온톨로지 사용'(이 PC에서 분류할지)과는 별개라 "
             "꺼 둬도 보이며, 둘 다 켜져 있어야 분류 결과가 쓰입니다. 프로그램 시작·저장소 체크 변경·등록 시작 때만 "
             "확인합니다(30분 보관)."),
            ("내 개인 저장소에 개념 기능 사용 (4.9.0)", "'서버 개념 기능(온톨로지)' 다음의 체크는 서버가 내 개인 저장소에 개념 기능을 "
             "쓸지 내가 직접 정합니다(공용·전략기획실 저장소는 관리자가 정함). 켜면 이후 새로 등록하는 문서부터 적용되고 이미 "
             "등록한 문서에는 적용되지 않습니다. 상태: 사용 중(내 선택) / 사용 중(관리자 지정 - 관리자가 지정해 끌 수 없음) / "
             "사용 중(관리자 전체 적용 - 끌 수 있음) / 사용 안 함. 서버에서 개념 기능이 아직 쓰이지 않는 상태면 선택은 "
             "저장되지만 효과가 없다고 안내합니다. '온톨로지 사용'(이 PC에서 LLM으로 분류할지)과는 별개입니다. 개인 저장소를 "
             "체크하고 주소(키)가 있을 때만 보이며, 이 기능이 없는 구버전 서버에서는 보이지 않습니다. 프로그램 시작·개인 저장소 "
             "체크 때 한 번 확인하고, 체크를 바꿀 때만 서버에 보냅니다. 바꾸지 못하면(요청이 너무 잦음 등) 사유를 보여 주고 "
             "체크를 서버 상태로 되돌립니다(자동으로 다시 보내지 않음). 요청이 너무 잦아 서버가 쉬라고 한 동안에는 체크를 "
             "누를 수 없습니다(4.10.0)."),
            ("등록 진행 상태 - 서버 반영 수 (4.10.0)", "등록하는 동안 진행 막대 아래에 '개인: 서버 반영 N건, 개념 연결 N건, 분류 "
             "거절 N건'이 보입니다. 서버 반영은 저장된 조각 수, 개념 연결은 연결 건수(한 조각이 여러 개념에 연결되면 여러 건), "
             "분류 거절은 서버가 받아들이지 않은 분류 결과 수이며, 이 PC나 이번 등록만의 수가 아니라 같은 키를 쓰는 모든 PC의 최근 "
             "24시간 합계입니다. '(개념 기능 사용 중)'은 그 저장소에 서버 개념 기능(온톨로지)이 켜져 있고 실제로 쓰이는 "
             "상태일 때만 나옵니다. 5초 간격으로 확인하고 등록이 끝나면 멈추며 마지막 값이 남습니다. 서버 4.28.4보다 "
             "낮거나 확인할 수 없으면 보이지 않습니다(등록에는 영향 없음)."),
            ("검색 품질 점검 (4.10.0)", "파일등록 아래 '검색 품질 점검' 카드의 [검색 품질 점검 열기]를 누르면 펼쳐집니다. 저장소(개인·"
             "공용·전략기획실)를 고르고 [점검 시작]을 누르면 질문을 하나씩 검색해 정답 문서가 몇 번째로 나오는지 잽니다([중지] 가능, "
             "자동으로 실행되지 않음). '자동 점검'은 등록한 문서의 제목을 질문으로 쓰는 쉬운 점검이라 정확도가 높게 나옵니다. 공용·"
             "전략기획실은 이 PC에서 그 저장소에 등록한 기록이 있는 문서만 씁니다(개인 저장소에만 등록한 문서와 저장소 구분이 없는 "
             "4.10.0까지의 기록은 제외 - 포함하려고 다시 등록하면 중복 저장되니 '내 질문으로 점검'을 쓰세요). 결과는 recall@k(정답이 k번째 안에 나온 비율), MRR(1/순위의 평균), 결과 없음 수, 지연 "
             "시간이며 [CSV 내보내기...]에는 문항 번호·순위·결과 수·지연 시간 숫자만 들어갑니다(질문·문서 이름 없음)."),
            ("내 질문으로 점검 - 엑셀 불러오기 (4.11.0)", "'질문 | 정답 문서'(파일 이름 또는 문서 번호)를 한 줄에 하나씩 적거나 [질문 파일 "
             "불러오기...]로 엑셀(.xlsx)·CSV·텍스트 파일을 불러옵니다. 엑셀은 첫 시트의 1열에 질문, 2열에 정답 문서를 적고 첫 행의 "
             "머리글('질문')은 건너뜁니다(1MB, 500문항까지, 수식은 저장된 값만 읽음). [예시 엑셀 내려받기]로 양식을 받을 수 있습니다. "
             "[목록 저장(이 PC)]은 이 PC에만 저장합니다."),
            ("점검 결과·피드백 보내기 (4.11.0, 선택)", "끝까지 마친 점검 아래에 보내기 칸이 나옵니다(서버 4.29.0 이상에서만). 기본은 꺼짐이며, "
             "확인란을 켜고 단추를 누른 뒤 확인 창에서 '예'를 눌러야 한 번 보냅니다(자동 전송 없음). " + quality_send.SENT_ITEMS_TEXT + " "
             + quality_send.CONSENT_TEXT + " " + quality_send.SET_ID_TEXT + " " + quality_send.LOCAL_TEXT
             + " 점검을 마친 뒤 5분이 지나면 다시 점검해야 보낼 수 있습니다. 오류 문항이 10%를 넘은 점검 결과는 보내지 않으며, "
             "피드백은 점검 한 번에 한 번만 보낼 수 있습니다."),
            ("업데이트", "새 버전이 있으면 위쪽 상태 표시 맨 앞에 '▲ 새 버전 있음'이 깜박입니다. 누르면 설치됩니다. "
             "안 보이면 [도움말] > '업데이트 확인/설치'."),
            ("VS Code의 Claude에서 쓰기", "[도움말] > 'VS Code의 Claude에 RAG 저장소 연결하기'를 따라 하세요. 머리말 "
             "아래 안내 줄의 [VS Code 연결 방법]으로도 같은 창이 열립니다."),
            ("Claude 데스크톱에서 쓰기", "[도움말] > 'Claude 데스크톱에 RAG 저장소 연결하기'(안내 줄의 [Claude 데스크톱 "
             "연결])를 보세요. [설정...] > 'MCP 연동' 탭은 PMS·그룹웨어·MediaWiki 연결만 넣어 주며 RAG 저장소 주소 칸은 "
             "없습니다. RAG 저장소는 claude.ai 커넥터 등록(확인 필요) 방법만 안내합니다."),
        ):
            put("• " + title + "\n", "h3")
            put(body + "\n", "bullet")

        put("자주 나는 문제\n", "h2")
        for title, body in (
            ("'개인키: ✗ URL 미설정'", "[개인인증키 발급/재발급...]으로 키를 받으세요."),
            ("'개인키: ✗ 인증 실패' / 결과에 '키 인증에 실패'", "키가 바뀌었거나 틀렸습니다. [개인인증키 발급/재발급...]에서 "
             "다시 받으세요."),
            ("'연결 실패' / '서버에 연결하지 못했습니다'", "사내망·VPN 연결을 확인하고 잠시 뒤 다시 하세요."),
            ("'이미 처리 중입니다'", "앞 작업이 끝날 때까지 기다리세요(아래 '진행 · 결과'에서 확인)."),
            ("'정확히 하나만 체크하세요'", "삭제·검색은 1단계 체크박스를 하나만 켠 상태에서 합니다."),
            ("끌어다 놓기가 안 됨", "[파일 선택...] / [폴더 선택...] 단추를 쓰세요."),
            ("너무 오래 걸림", "'이미지 처리'가 켜져 있으면 느립니다. [업로드 중지]로 멈춘 뒤 끄고 다시 하세요."),
        ):
            put("• " + title + "\n", "h3")
            put(body + "\n", "bullet")
        g["finish"]()

    def _build_connect_copy_box(self, parent, infos: dict, win, mode: str = "vscode") -> tk.Frame:
        """안내 창 1단계의 주소/명령 복사 상자. 키가 든 실제 값은 클릭할 때 클립보드에만 넣는다(화면·로그에 쓰지 않음).
        4.6.0: mode="desktop"(Claude 데스크톱 안내)은 터미널 명령이 필요 없어 [주소 복사]만 둔다."""
        box = tk.Frame(parent, bg="white")

        def copy(button, value, label):
            if not value:
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(value)
            button.config(text="복사됨!")
            win.after(1500, lambda: button.winfo_exists() and button.config(text=label))

        for store in ("personal", "shared"):
            info = infos[store]
            frame = tk.LabelFrame(box, text=connect_help.STORE_LABELS[store], bg="white", font=(KOREAN_FONT, 10, "bold"),
                                  padx=8, pady=6)
            frame.pack(fill="x", pady=(0, 6))
            if info.ok:
                tk.Label(frame, text="주소: " + info.display_url, bg="white", fg="#333333", font=(MONO_FONT, 9),
                         anchor="w").pack(fill="x")
            else:
                if store == "shared" and info.reason == connect_help.REASON_NOT_SET:
                    hint = "공용 저장소 주소가 설정되지 않았습니다(쓰지 않으면 건너뛰어도 됩니다)."
                else:
                    hint = (info.reason_text + " 위쪽 '개인인증키 발급/재발급...' 또는 '설정...'에서 키(주소)를 먼저 "
                            "설정한 뒤 이 창을 다시 여세요.")
                tk.Label(frame, text=hint, bg="white", fg="#c0392b", font=(KOREAN_FONT, 9), anchor="w",
                         justify="left", wraplength=620).pack(fill="x")
            row = tk.Frame(frame, bg="white")
            row.pack(fill="x", pady=(4, 0))
            state = "normal" if info.ok else "disabled"
            if mode == "desktop":
                buttons = [("주소 복사", info.url, "claude.ai 커넥터(확인 필요)의 원격 MCP 서버 URL 칸에 붙여넣을 주소")]
            else:
                buttons = [("명령 복사", info.command(), "방법 A(VS Code 터미널)에 붙여넣을 명령")]
                if sys.platform == "win32":
                    buttons.append(("명령 복사(claude 명령이 없을 때)", info.command_bundled_windows(),
                                    "claude 명령을 찾을 수 없을 때 PowerShell 터미널에 붙여넣을 명령"))
                buttons.append(("주소 복사", info.url, "방법 B(claude.ai 커넥터, 확인 필요)에 붙여넣을 주소"))
            for label, value, tip in buttons:
                b = tk.Button(row, text=label, state=state)
                b.config(command=lambda b=b, v=value, l=label: copy(b, v, l))
                b.pack(side="left", padx=(0, 6))
                _add_tooltip(b, tip)
            if info.ok:
                # 버튼 바로 옆(아래)에 경고 - 복사한 값에 본인 키가 들어 있음
                tk.Label(frame, text="⚠ " + self._CONNECT_HELP_KEY_WARNING, fg="#c0392b", bg="white",
                         font=(KOREAN_FONT, 9, "bold"), anchor="w", justify="left",
                         wraplength=620).pack(fill="x", pady=(4, 0))
            elif store == "personal":
                tk.Button(row, text="설정 열기...", command=self.open_settings_dialog).pack(side="left", padx=(6, 0))
        return box

    def _show_image_processing_help(self):
        """"이미지 처리" 체크박스 옆 "ⓘ" 버튼(사용자 요청: "하일라이트가 없어서 사용자가
        알 수 없어 옆에 버튼 만들어서 팝업으로 안내하고 텍스트는 복사가능하게 해줘, 툴팁
        기능은 유지하고") - 마우스를 올려야만 보이는 툴팁은 그런 안내가 있는지조차 모르면
        찾을 수 없어서, 항상 보이는 버튼으로 같은 내용을 복사 가능한 팝업으로도 제공한다
        (기존 툴팁은 그대로 유지, _IMAGE_PROCESSING_HELP_TEXT를 공유해서 둘이 항상
        같은 내용을 보여줌)."""
        win = tk.Toplevel(self.root)
        win.title("이미지 처리 안내")
        win.geometry("480x420")
        win.transient(self.root)

        btn_row = tk.Frame(win)
        btn_row.pack(side="bottom", fill="x", padx=10, pady=(0, 10))

        text_frame = tk.Frame(win)
        text_frame.pack(fill="both", expand=True, padx=10, pady=10)
        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(text_frame, wrap="word", height=14, yscrollcommand=scrollbar.set, font=(KOREAN_FONT, 10))
        text.insert("end", self._IMAGE_PROCESSING_HELP_TEXT)
        text.config(state="disabled")  # 편집은 막되 마우스 드래그+Ctrl+C 선택 복사는 계속 됨
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)

        def copy_all():
            self.root.clipboard_clear()
            self.root.clipboard_append(self._IMAGE_PROCESSING_HELP_TEXT)
            copy_button.config(text="복사됨!")
            self.root.after(1500, lambda: copy_button.config(text="전체 복사"))

        copy_button = tk.Button(btn_row, text="전체 복사", command=copy_all)
        copy_button.pack(side="left")
        tk.Button(btn_row, text="닫기", command=win.destroy).pack(side="right")

    def open_settings_dialog(self, initial_tab: int | None = None):
        """개인/공용/제안서 자료 저장소 MCP 서버 URL, 위키 로그인 계정/비밀번호를
        config.json 파일을 직접 열지 않고 GUI에서 등록/편집(명시적 사용자 요청:
        "윈도우 등록 프로그램에 저장소 편집 기능도 추가해")."""
        win = tk.Toplevel(self.root)
        win.title("설정")
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{min(ui_theme.px(720), sw - 40)}x{min(ui_theme.px(620), sh - 130)}")
        win.minsize(560, 400)
        win.transient(self.root)
        self.settings_window = win

        notebook = ttk.Notebook(win)
        notebook.pack(fill="both", expand=True, padx=10, pady=10)

        # --- 탭 1: Qdrant 저장소 URL ---
        qdrant_tab = tk.Frame(notebook)
        notebook.add(qdrant_tab, text="Qdrant 저장소")

        tk.Label(
            qdrant_tab, text="개인 저장소 URL (mcp_url):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(12, 0))
        personal_entry = tk.Entry(qdrant_tab)
        personal_entry.insert(0, register.CONFIG.get("mcp_url", ""))
        personal_entry.pack(fill="x", padx=10, pady=(2, 0))
        _bind_entry_placeholder(personal_entry, register.SAMPLE_MCP_URL)
        personal_check = self._make_check_labels(qdrant_tab)

        tk.Label(
            qdrant_tab, text="공용 저장소 URL (mcp_url_shared):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        shared_entry = tk.Entry(qdrant_tab)
        shared_entry.insert(0, register.CONFIG.get("mcp_url_shared", ""))
        shared_entry.pack(fill="x", padx=10, pady=(2, 0))
        _bind_entry_placeholder(shared_entry, register.SAMPLE_MCP_URL)
        shared_check = self._make_check_labels(qdrant_tab)

        tk.Label(
            qdrant_tab, text="전략기획실 자료저장소 URL (mcp_url_proposal):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        proposal_entry = tk.Entry(qdrant_tab)
        proposal_entry.insert(0, register.CONFIG.get("mcp_url_proposal", ""))
        proposal_entry.pack(fill="x", padx=10, pady=(2, 0))
        _bind_entry_placeholder(proposal_entry, register.SAMPLE_MCP_URL)
        proposal_check = self._make_check_labels(qdrant_tab)
        qdrant_rows = [("personal", personal_entry, *personal_check), ("shared", shared_entry, *shared_check),
                       ("proposal", proposal_entry, *proposal_check)]
        self.qdrant_check_rows = qdrant_rows
        for row in qdrant_rows:
            self._bind_auto_check(win, [row[1]], [row[1]], lambda r=row: self._check_qdrant_entries(win, [r]))

        def save_qdrant_urls():
            # 플레이스홀더가 표시된 상태(사용자가 실제로 입력한 적 없음)면 빈 문자열로
            # 취급해야 예시 텍스트가 실수로 저장되지 않는다(2026-09-06 사용자 요청).
            personal = _entry_real_value(personal_entry)
            shared = _entry_real_value(shared_entry)
            proposal = _entry_real_value(proposal_entry)
            if not personal:
                messagebox.showwarning("입력 필요", "개인 저장소 URL은 비워둘 수 없습니다.", parent=win)
                return
            ok = register.save_mcp_urls(personal, shared, proposal)
            self._log_config_saved("Qdrant 저장소 설정", ok)
            # register.save_mcp_urls()가 register.MCP_URL 등 전역값은 이미 즉시 갱신하지만,
            # 상단 "개인키/공용키/제안서키" 상태 표시줄은 시작할 때 한 번만 확인하고는 자동으로
            # 다시 확인하지 않아서, 저장 직후에는 여전히 예전 상태(또는 "미설정")로 남아있어
            # 마치 재시작해야만 반영되는 것처럼 보였다 - 저장 성공 시 바로 재확인해서 갱신한다.
            self._mark_key_status_checking("개인", "공용", "전략기획실")
            threading.Thread(target=self._check_key_status_on_startup, daemon=True).start()
            # 4.3.0: 저장 직후 각 칸을 시험해 칸 아래에 정상/실패 표시
            self._check_qdrant_entries(win, qdrant_rows, force=True)

        qdrant_btns = tk.Frame(qdrant_tab)
        qdrant_btns.pack(anchor="e", padx=10, pady=(4, 10))
        tk.Button(qdrant_btns, text="연결 확인",
                  command=lambda: self._check_qdrant_entries(win, qdrant_rows, force=True)).pack(side="left")
        tk.Button(qdrant_btns, text="저장", command=save_qdrant_urls).pack(side="left", padx=(6, 0))
        self._check_qdrant_entries(win, qdrant_rows)  # 창을 열 때 저장된 값도 한 번 확인

        # --- 탭 2: 위키 문서 등록 로그인 (wiki_upload.py가 mwclient로 직접 로그인할 때 씀) ---
        wiki_tab = tk.Frame(notebook)
        notebook.add(wiki_tab, text="위키(문서등록)")

        wiki_cfg = wiki_upload.get_wiki_config()
        # 4.3.0: 위키 계정은 이 탭 한 곳에서만 입력한다. 이 프로그램에는 없고 Claude 데스크톱 설정(mediawiki)에만 계정이
        # 있으면 그 값을 채워 보여 준다([저장]하면 이 프로그램에도 저장).
        claude_account = self._claude_wiki_account()
        prefilled_from_claude = False
        if wiki_upload.wiki_credentials_missing(wiki_cfg) and claude_account["username"] and claude_account["password"]:
            host, extra, err = wiki_upload.parse_wiki_site_input(claude_account["url"])
            if not err:
                wiki_cfg = dict(wiki_cfg, wiki_site_url=host, wiki_path=extra or wiki_cfg.get("wiki_path", ""),
                                wiki_username=claude_account["username"], wiki_password=claude_account["password"])
                prefilled_from_claude = True

        # 실사용 보고(2026-09-06): 위키 사이트 주소(wiki_site_url)를 바꿀 입력칸이 이 화면에
        # 아예 없었음 - 계정/비밀번호만 있고 주소는 config.json을 직접 열어야만 고칠 수
        # 있었음. wiki_path까지 함께 추가.
        tk.Label(
            wiki_tab, text="위키 사이트 주소 (wiki_site_url, 예: https://pms.utinfo.co.kr):", anchor="w",
            font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(12, 0))
        wiki_site_entry = tk.Entry(wiki_tab)
        wiki_site_entry.insert(0, wiki_upload.display_wiki_site(wiki_cfg.get("wiki_site_url", "")))
        wiki_site_entry.pack(fill="x", padx=10, pady=(2, 10))

        tk.Label(
            wiki_tab, text="위키 경로 (wiki_path, 보통 그대로 두면 됨):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        wiki_path_entry = tk.Entry(wiki_tab)
        wiki_path_entry.insert(0, wiki_cfg.get("wiki_path", ""))
        wiki_path_entry.pack(fill="x", padx=10, pady=(2, 10))

        tk.Label(
            wiki_tab, text="위키 로그인 계정 (wiki_username):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(8, 0))
        wiki_user_entry = tk.Entry(wiki_tab)
        wiki_user_entry.insert(0, wiki_cfg.get("wiki_username", ""))
        wiki_user_entry.pack(fill="x", padx=10, pady=(2, 10))

        tk.Label(
            wiki_tab, text="위키 로그인 비밀번호 (wiki_password):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        wiki_pw_row = tk.Frame(wiki_tab)
        wiki_pw_row.pack(fill="x", padx=10, pady=(2, 10))
        wiki_pw_entry = tk.Entry(wiki_pw_row, show="*")
        wiki_pw_entry.insert(0, wiki_cfg.get("wiki_password", ""))
        wiki_pw_entry.pack(side="left", fill="x", expand=True)
        wiki_pw_show_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            wiki_pw_row, text="표시", variable=wiki_pw_show_var,
            command=lambda: wiki_pw_entry.config(show="" if wiki_pw_show_var.get() else "*"),
        ).pack(side="left", padx=(6, 0))

        wiki_check = self._make_check_labels(wiki_tab)
        claude_sync_label = tk.Label(wiki_tab, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9),
                                     fg=ui_theme.SUBTEXT, wraplength=600)
        claude_sync_label.pack(fill="x", padx=10)
        if prefilled_from_claude:
            claude_sync_label.config(text="Claude 데스크톱 설정에 있던 위키 계정을 불러왔습니다. [저장]하면 이 프로그램에도 "
                                          "저장됩니다.", fg="#b26a00")
        else:
            claude_sync_label.config(text="이 계정은 Claude 데스크톱의 MediaWiki 연결에도 함께 쓰입니다(저장할 때 반영).")
        wiki_entries = (wiki_site_entry, wiki_path_entry, wiki_user_entry, wiki_pw_entry)
        self.wiki_settings_widgets = {"site": wiki_site_entry, "path": wiki_path_entry, "user": wiki_user_entry,
                                      "password": wiki_pw_entry, "check_label": wiki_check[0],
                                      "check_note": wiki_check[1], "claude_label": claude_sync_label}

        def check_wiki(force=False):
            host, _extra, err = wiki_upload.parse_wiki_site_input(wiki_site_entry.get())
            if err:
                wiki_check[0].config(text="✗ " + err, fg=connection_checks.COLORS[connection_checks.FAIL])
                wiki_check[1].config(text="")
                return
            cfg = self._wiki_cfg_from_entries(*wiki_entries)
            if wiki_upload.wiki_credentials_missing(cfg):
                wiki_check[0].config(text="미설정 - 계정·비밀번호를 입력하면 확인합니다", fg="#888888")
                return
            self._start_check(win, wiki_check[0], wiki_check[1], self._wiki_check_job(cfg), sig_key="wiki",
                              values=self._wiki_signature_values(cfg), force=force)

        # 계정 잠금 방지: 비밀번호 칸은 칸을 벗어날 때만, 나머지는 1초 멈춤에도
        self._bind_auto_check(win, wiki_entries[:3], wiki_entries, check_wiki)

        def save_wiki_login():
            host, path, moved, err = wiki_upload.resolve_site_and_path(wiki_site_entry.get(), wiki_path_entry.get())
            if err:
                messagebox.showwarning("위키 사이트 주소", err, parent=win)
                return
            decision = self._decide_claude_wiki_sync(win, host, path, wiki_user_entry.get().strip(), wiki_pw_entry.get())
            if decision == "use_claude":  # Claude 설정의 계정을 이 프로그램에도 씀
                acct = self._claude_wiki_account()
                c_host, c_path, _m, c_err = wiki_upload.resolve_site_and_path(acct["url"], path)
                if not c_err:
                    host, path = c_host, c_path
                for entry, value in ((wiki_user_entry, acct["username"]), (wiki_pw_entry, acct["password"])):
                    entry.delete(0, "end")
                    entry.insert(0, value)
                moved = path != wiki_path_entry.get().strip()
            if moved:
                # 주소에 경로까지 붙여 넣은 경우(예: https://pms.utinfo.co.kr/mediawiki/) - 경로 칸으로 옮긴다
                wiki_path_entry.delete(0, "end")
                wiki_path_entry.insert(0, path)
                self.log(f"[안내] 위키 주소에 붙어 있던 경로({path})를 위키 경로 칸으로 옮겼습니다.")
            wiki_site_entry.delete(0, "end")
            wiki_site_entry.insert(0, f"https://{host}")
            ok = wiki_upload.save_wiki_credentials(
                wiki_user_entry.get().strip(), wiki_pw_entry.get(),
                site_url=host, path=path,  # config에는 4.2.0처럼 호스트만 저장
            )
            self._log_config_saved("위키 설정", ok)
            self._sync_claude_wiki(decision, host, path, wiki_user_entry.get().strip(), wiki_pw_entry.get(),
                                   claude_sync_label)
            # 메인 위키 카드도 같은 확인 결과로 갱신(같은 값이면 한 번만 시도 - 끝나면 양쪽에 반영)
            self._check_wiki_main_status()
            check_wiki()

        wiki_btns = tk.Frame(wiki_tab)
        wiki_btns.pack(anchor="e", padx=10, pady=(4, 10))
        tk.Button(wiki_btns, text="연결 확인", command=lambda: check_wiki(force=True)).pack(side="left")
        tk.Button(wiki_btns, text="저장", command=save_wiki_login).pack(side="left", padx=(6, 0))
        check_wiki()  # 창을 열 때 저장된 값 확인(같은 값으로 이미 확인했으면 그 결과만 표시)

        # --- 탭 3: MCP 연동 (Claude 데스크톱 앱의 claude_desktop_config.json) ---
        # 명시적 사용자 요청: "config MCP를 연동하려면 비 개발자가 설정하기 너무 어려워
        # 각각의 모듈로 만들어서 바로 설정값만 입력해서 사용하고 싶어" - raw JSON을 직접
        # 편집하지 않고 서버별 값(URL/계정/키)만 입력하면 mcp_config_helper.py가 올바른
        # command/args/env 구조로 claude_desktop_config.json에 병합해준다.
        mcp_tab_outer = tk.Frame(notebook)
        notebook.add(mcp_tab_outer, text="MCP 연동")

        tk.Label(
            mcp_tab_outer,
            text="사내 MCP 서버 접속 정보를 입력하면 claude_desktop_config.json에 자동으로 반영합니다"
                 " (저장 후 Claude 데스크톱 앱을 재시작해야 적용됨)",
            fg="#c0392b", font=(KOREAN_FONT, 9, "bold"), anchor="w", wraplength=560, justify="left",
        ).pack(fill="x", padx=10, pady=(10, 5))

        # 탭 안 내용이 창보다 길어질 수 있어 자체 스크롤 캔버스로 감싼다.
        mcp_canvas = tk.Canvas(mcp_tab_outer, highlightthickness=0)
        mcp_scrollbar = tk.Scrollbar(mcp_tab_outer, orient="vertical", command=mcp_canvas.yview)
        mcp_canvas.configure(yscrollcommand=mcp_scrollbar.set)
        mcp_scrollbar.pack(side="right", fill="y")
        mcp_canvas.pack(side="left", fill="both", expand=True, padx=(10, 0))
        mcp_tab = tk.Frame(mcp_canvas)
        mcp_canvas_window = mcp_canvas.create_window((0, 0), window=mcp_tab, anchor="nw")
        mcp_tab.bind("<Configure>", lambda e: mcp_canvas.configure(scrollregion=mcp_canvas.bbox("all")))
        mcp_canvas.bind("<Configure>", lambda e: mcp_canvas.itemconfig(mcp_canvas_window, width=e.width))

        self.mcp_cfg_widgets = {}
        for server_key in mcp_config_helper.SERVER_TEMPLATES:
            self._build_mcp_server_section(mcp_tab, server_key)

        # --- 탭 4 (4.3.0): 이미지 처리 모델(글자 읽기 / 그림 설명) ---
        self._build_image_model_tab(notebook, win)
        # --- 탭 5 (4.7.1): 온톨로지 사용 - 예전에는 이미지 처리 모델 탭 안의 구역이었음(동작·설정 키는 그대로) ---
        self._build_concept_tab(notebook, win)

        tk.Button(win, text="닫기", command=win.destroy).pack(anchor="e", padx=10, pady=(0, 10))

        if initial_tab is not None:
            notebook.select(initial_tab)

    # ------------------------------------------------------------------
    # 4.3.0: 설정 > "이미지 처리 모델" (글자 읽기 / 그림 설명 각각 프로그램·주소·모델 선택, 연결 시험, 상태 안내)
    # 통신(모델 목록·연결 시험·Tesseract 확인)은 작업 스레드에서 하고, 결과는 큐로 받아 Tk 메인 스레드(after)에서만
    # 화면에 반영한다. 이 PC가 아닌 서버 주소는 저장 전에 확인창(기본 '아니요')을 띄우고 "(외부 전송)"으로 표시한다.
    # ------------------------------------------------------------------
    _ROLE_TITLES = {
        vision_models.ROLE_OCR: "글자 읽기 (OCR - 그림 속 글자를 글로 옮김)",
        vision_models.ROLE_CAPTION: "그림 설명 (캡션 - 그림이 무엇을 뜻하는지 설명)",
    }

    def _build_image_model_tab(self, notebook, win):
        outer = tk.Frame(notebook)
        notebook.add(outer, text="이미지 처리 모델")
        tk.Label(
            outer,
            text="문서 속 그림을 처리할 프로그램과 모델을 고릅니다. 서버 주소가 이 PC(localhost)가 아니면 문서 속 "
                 "그림이 그 서버로 전송되므로(외부 전송), 저장할 때 한 번 더 확인합니다.",
            fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", wraplength=640, justify="left",
        ).pack(fill="x", padx=10, pady=(8, 2))
        top_row = tk.Frame(outer)
        top_row.pack(fill="x", padx=10, pady=(0, 4))
        ui_theme.make_button(top_row, "매뉴얼 열기 (이미지 처리 모델 연결 방법)", self._show_model_connect_guide,
                             kind="ghost").pack(side="left")

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = tk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True, padx=(10, 0))
        body = tk.Frame(canvas)
        body_window = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(body_window, width=e.width))

        self.image_model_widgets = {}
        self.image_size_widgets = self._build_image_size_section(body)
        for role in (vision_models.ROLE_OCR, vision_models.ROLE_CAPTION):
            self._build_image_model_section(body, role, win)

    def _build_concept_tab(self, notebook, win):
        """4.7.1: 설정 > '온톨로지 사용' 탭(이미지 처리 모델 탭 바로 뒤). 내용은 _build_concept_section 그대로이며,
        탭을 만들거나 바꿀 때 개념 모듈(concept_extract)을 import하지 않는다(별도 창·grab·focus 처리 없음)."""
        outer = tk.Frame(notebook)
        notebook.add(outer, text="온톨로지 사용")
        intro = tk.Label(
            outer,
            text="등록한 문서 조각을 LLM으로 회사 개념 목록에 분류하는 기능입니다(기본 꺼짐). [저장] → [시험 추출] 통과 "
                 "→ [켜기] 순서로 켭니다. 저장한 설정과 켜기/끄기 상태는 config.json에 저장돼 프로그램을 다시 실행해도 "
                 "유지됩니다.",
            fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left", wraplength=600)
        intro.pack(fill="x", padx=10, pady=(8, 2))

        def wrap_intro(e, lb=intro):  # 창 폭에 맞춰 줄바꿈(글자 잘림 방지), 2px 이하 차이는 무시
            value = max(e.width - 8, 200)
            if abs(int(lb.cget("wraplength") or 0) - value) > 2:
                lb.config(wraplength=value)

        intro.bind("<Configure>", wrap_intro)
        top_row = tk.Frame(outer)
        top_row.pack(fill="x", padx=10, pady=(0, 4))
        ui_theme.make_button(top_row, "매뉴얼 열기 (이미지 처리 모델 연결 방법 - 온톨로지 사용 절)",
                             self._show_model_connect_guide, kind="ghost").pack(side="left")

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = tk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True, padx=(10, 0))
        body = tk.Frame(canvas)
        body_window = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(body_window, width=e.width))
        self._build_concept_section(body, win)  # 4.7.0: 온톨로지 사용(기본 사용 안 함)

    # 4.4.1: "추출할 이미지 크기" 선택지 (표시 이름, 페이지 대비 %). 마지막은 직접 입력.
    _IMAGE_SIZE_PRESETS = (
        ("제한 없음", 0.0), ("페이지의 1/4 이상", 25.0), ("페이지의 1/3 이상 (기본)", 100 / 3),
        ("페이지의 1/2 이상", 50.0), ("페이지의 2/3 이상", 200 / 3),
    )
    _IMAGE_SIZE_CUSTOM = "직접 입력"

    def _build_image_size_section(self, parent) -> dict:
        frame = tk.LabelFrame(parent, text="추출할 이미지 크기", font=(KOREAN_FONT, 10, "bold"), padx=10, pady=6)
        frame.pack(fill="x", padx=(0, 10), pady=(4, 8))

        current = register.IMAGE_MIN_PAGE_PERCENT
        preset = next((name for name, value in self._IMAGE_SIZE_PRESETS
                       if abs(value - current) <= register.IMAGE_PERCENT_TOLERANCE), None)
        if current == 0:
            preset = self._IMAGE_SIZE_PRESETS[0][0]
        elif preset == self._IMAGE_SIZE_PRESETS[0][0]:  # 0에 아주 가까운 값은 "제한 없음"이 아님
            preset = None

        row = tk.Frame(frame)
        row.pack(fill="x")
        choice_var = tk.StringVar(value=preset or self._IMAGE_SIZE_CUSTOM)
        box = ttk.Combobox(row, textvariable=choice_var, state="readonly", width=24,
                           values=[name for name, _v in self._IMAGE_SIZE_PRESETS] + [self._IMAGE_SIZE_CUSTOM])
        box.pack(side="left")
        entry = tk.Entry(row, width=8, justify="right")
        entry.pack(side="left", padx=(8, 2))
        tk.Label(row, text="%").pack(side="left")

        btn_row = tk.Frame(frame)
        btn_row.pack(fill="x", pady=(6, 2))
        save_btn = ui_theme.make_button(btn_row, "저장", None, kind="primary")
        save_btn.pack(side="left")
        status = tk.Label(btn_row, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9))
        status.pack(side="left", fill="x", expand=True, padx=(8, 0))
        status.bind("<Configure>", lambda e: status.config(wraplength=max(e.width - 4, 150)))

        note = tk.Label(
            frame, fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left",
            text="문서에서 보이는(배치된) 크기가 페이지 넓이의 이 비율 이상인 그림만 추출합니다. Excel은 A4 넓이가 "
                 "기준입니다. 직접 고른 그림 파일은 크기와 상관없이 항상 처리합니다. 저장하면 다음 업로드부터 적용됩니다.")
        note.pack(fill="x")
        note.bind("<Configure>", lambda e: note.config(wraplength=max(e.width - 4, 200)))

        def show_value(name: str):
            value = dict(self._IMAGE_SIZE_PRESETS).get(name)
            entry.config(state="normal")
            if value is not None:
                entry.delete(0, "end")
                entry.insert(0, f"{round(value, 2):g}")
                entry.config(state="readonly")

        show_value(choice_var.get())
        if preset is None:
            entry.delete(0, "end")
            entry.insert(0, str(int(current)) if current == int(current) else repr(current))

        def save(_event=None):
            value = dict(self._IMAGE_SIZE_PRESETS).get(choice_var.get())
            if value is None:
                value = register.check_min_page_percent_input(entry.get())
                if value is None:
                    status.config(text="저장하지 않음 - 0~100 사이의 숫자를 입력하세요", fg=ui_theme.DANGER)
                    return
            ok = register.save_image_min_percent(value)
            status.config(text="저장했습니다. 다음 업로드부터 적용됩니다." if ok
                          else "파일에 저장하지 못했습니다(이번 실행에만 적용)",
                          fg=ui_theme.SUCCESS if ok else ui_theme.DANGER)
            self._log_config_saved(f"추출할 이미지 크기({register.image_size_rule_label(value)})", ok)

        def on_choice(_event=None):
            show_value(choice_var.get())
            status.config(text="")

        box.bind("<<ComboboxSelected>>", on_choice)
        entry.bind("<Return>", save)
        save_btn.config(command=save)
        return {"frame": frame, "choice_var": choice_var, "box": box, "entry": entry, "save_btn": save_btn,
                "status": status}

    def _build_image_model_section(self, parent, role: str, win):
        saved = register.image_model_settings(role)
        keys = list(vision_models.provider_keys_for(role))
        labels = [vision_models.provider_label(k) for k in keys]
        frame = tk.LabelFrame(parent, text=self._ROLE_TITLES[role], font=(KOREAN_FONT, 10, "bold"), padx=10, pady=6)
        frame.pack(fill="x", padx=(0, 10), pady=(4, 8))
        frame.columnconfigure(1, weight=1)

        tk.Label(frame, text="프로그램:", anchor="w").grid(row=0, column=0, sticky="w", pady=2)
        provider_var = tk.StringVar(value=vision_models.provider_label(saved.provider))
        provider_box = ttk.Combobox(frame, textvariable=provider_var, values=labels, state="readonly", width=28)
        provider_box.grid(row=0, column=1, sticky="w", pady=2)

        url_label = tk.Label(frame, text="서버 주소:", anchor="w")
        url_label.grid(row=1, column=0, sticky="w", pady=2)
        url_entry = tk.Entry(frame)
        url_entry.grid(row=1, column=1, sticky="ew", pady=2)
        default_btn = ui_theme.make_button(frame, "기본값", None)
        default_btn.grid(row=1, column=2, sticky="w", padx=(6, 0))

        model_label = tk.Label(frame, text="모델:", anchor="w")
        model_label.grid(row=2, column=0, sticky="nw", pady=2)
        model_var = tk.StringVar(value=saved.model)
        model_cell = tk.Frame(frame)
        model_cell.grid(row=2, column=1, sticky="ew", pady=2)
        model_box = ttk.Combobox(model_cell, textvariable=model_var, values=[], width=30)
        model_box.pack(side="top", fill="x")
        _add_tooltip(model_box, "목록에는 이 프로그램에 설치된 모델만 나옵니다. 목록에 없는 이름을 직접 적어도 "
                                "설치 여부를 바로 확인합니다.")
        # 4.4.0: 고른 모델의 설치 여부(그림 설명 + Ollama면 번역 모델도)
        mark_label = tk.Label(model_cell, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9, "bold"),
                              wraplength=360)
        mark_label.pack(side="top", fill="x")
        translate_label = tk.Label(model_cell, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9, "bold"),
                                   wraplength=360)
        refresh_btn = ui_theme.make_button(frame, "설치 목록 불러오기", None)
        refresh_btn.grid(row=2, column=2, sticky="nw", padx=(6, 0))

        key_label = tk.Label(frame, text="API 키(선택):", anchor="w")
        key_label.grid(row=3, column=0, sticky="w", pady=2)
        key_entry = tk.Entry(frame, show="*")
        key_entry.grid(row=3, column=1, sticky="ew", pady=2)
        _add_tooltip(key_entry, "LM Studio·Jan·llama-server에서 API 키(인증)를 켠 경우에만 넣습니다. 비워 두면 키 없이 "
                                "연결합니다. 키는 화면·로그에 보이지 않습니다.")

        btn_row = tk.Frame(frame)
        btn_row.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 2))
        test_btn = ui_theme.make_button(btn_row, "연결 시험", None, kind="primary")
        test_btn.pack(side="left")
        save_btn = ui_theme.make_button(btn_row, "저장", None)
        save_btn.pack(side="left", padx=(6, 0))

        status_label = tk.Label(frame, text="상태: [연결 시험]을 누르면 확인합니다", anchor="w", fg=ui_theme.SUBTEXT,
                                justify="left", wraplength=600)
        status_label.grid(row=5, column=0, columnspan=3, sticky="w", pady=(2, 0))
        hint_label = tk.Label(frame, text="", anchor="w", fg=ui_theme.TEXT, justify="left", wraplength=600,
                              font=(KOREAN_FONT, 9))
        hint_label.grid(row=6, column=0, columnspan=3, sticky="w")
        hint_row = tk.Frame(frame)
        hint_row.grid(row=7, column=0, columnspan=3, sticky="w", pady=(2, 0))
        copy_btn = ui_theme.make_button(hint_row, "명령 복사", None)
        install_label = tk.Label(frame, text="", anchor="w", fg=ui_theme.WARNING, justify="left", wraplength=600,
                                 font=(KOREAN_FONT, 9))
        install_row = tk.Frame(frame)
        install_copy_btns = [ui_theme.make_button(install_row, "복사", None) for _ in range(2)]
        if role == vision_models.ROLE_OCR:
            tk.Label(frame, text="비전 모델을 고르면 실패할 때 Tesseract로 대신 읽습니다(진행 상태 로그에 표시). 한글 인식 "
                                 "품질은 모델마다 다르니 몇 개 문서로 먼저 시험해 보세요.",
                     fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left",
                     wraplength=600).grid(row=8, column=0, columnspan=3, sticky="w", pady=(4, 0))
        else:
            tk.Label(frame, text="그림 설명은 영어로 만든 뒤 한글로 번역해 함께 저장합니다(Ollama는 번역 모델 "
                                 f"{register.TRANSLATE_MODEL}, 다른 프로그램은 같은 모델로 번역).",
                     fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left",
                     wraplength=600).grid(row=8, column=0, columnspan=3, sticky="w", pady=(4, 0))

        state = {"provider": saved.provider, "busy": False, "mark_seq": 0, "mark_after": None}
        w = {
            "frame": frame, "provider_box": provider_box, "provider_var": provider_var, "url_entry": url_entry,
            "url_label": url_label, "model_box": model_box, "model_var": model_var, "key_entry": key_entry,
            "test_btn": test_btn, "save_btn": save_btn, "refresh_btn": refresh_btn, "default_btn": default_btn,
            "status_label": status_label, "hint_label": hint_label, "copy_btn": copy_btn, "state": state,
            "mark_label": mark_label, "translate_label": translate_label, "install_label": install_label,
            "install_copy_btns": install_copy_btns,
        }
        self.image_model_widgets[role] = w

        def current_provider() -> str:
            label = provider_var.get()
            for k in keys:
                if vision_models.provider_label(k) == label:
                    return k
            return keys[0]

        def set_entry(entry, value):
            entry.config(state="normal")
            entry.delete(0, "end")
            entry.insert(0, value)

        def show_fields(provider: str, initial: bool = False):
            is_server = vision_models.is_server_provider(provider)
            same = provider == saved.provider
            if is_server:
                url_label.config(text="서버 주소:")
                set_entry(url_entry, saved.url if same else vision_models.default_url(provider))
                default_btn.config(state="normal")
                model_box.config(state="normal")
                refresh_btn.config(state="normal")
                if not initial:
                    model_var.set(saved.model if same else "")
                model_box.config(values=[])
                key_ok = provider != "ollama"
                set_entry(key_entry, saved.api_key if (same and key_ok) else "")
                key_entry.config(state="normal" if key_ok else "disabled")
            else:  # Tesseract: 서버 대신 실행 파일 경로
                url_label.config(text="Tesseract 경로:")
                set_entry(url_entry, str(register.CONFIG.get("tesseract_cmd", "")))
                default_btn.config(state="disabled")
                model_var.set("")
                model_box.config(state="disabled")
                refresh_btn.config(state="disabled")
                set_entry(key_entry, "")
                key_entry.config(state="disabled")
            status_label.config(text="상태: [연결 시험]을 누르면 확인합니다", fg=ui_theme.SUBTEXT)
            hint_label.config(text="")
            copy_btn.pack_forget()
            state["provider"] = provider
            schedule_mark()

        # ---- 4.4.0: 모델 설치 확인(바꾸면 바로, 입력 중에는 잠깐 기다렸다가) ----
        _mark_colors = {vision_models.MARK_OK: ui_theme.SUCCESS, vision_models.MARK_MISSING: ui_theme.DANGER,
                        vision_models.MARK_UNKNOWN: ui_theme.WARNING}

        def show_install_help(items):
            """items: [(모델, 설치 안내, 명령)] - 미설치 모델의 받는 방법."""
            if not items:
                install_label.grid_forget()
                install_row.grid_forget()
                return
            install_label.config(text="\n".join(hint for _m, hint, _c in items))
            install_label.grid(row=9, column=0, columnspan=3, sticky="w", pady=(4, 0))
            commands = [(model, cmd) for model, _h, cmd in items if cmd]
            for i, button in enumerate(install_copy_btns):
                button.pack_forget()
                if i < len(commands):
                    model, cmd = commands[i]
                    label = f"복사: {cmd}"
                    button.config(text=label, command=lambda b=button, c=cmd, t=label:
                                  self._copy_to_clipboard(b, c, t))
                    button.pack(side="left", padx=(0, 6))
            if commands:
                install_row.grid(row=10, column=0, columnspan=3, sticky="w", pady=(2, 0))
            else:
                install_row.grid_forget()

        def show_mark(label, mark, prefix=""):
            text, kind = mark
            label.config(text=prefix + text, fg=_mark_colors[kind])

        def schedule_mark(delay: int = 600):
            state["mark_seq"] += 1  # 진행 중인 확인 결과는 버린다
            if state["mark_after"] is not None:
                win.after_cancel(state["mark_after"])
            state["mark_after"] = win.after(delay, check_mark)
            mark_label.config(text="", fg=ui_theme.SUBTEXT)
            translate_label.pack_forget()
            show_install_help([])

        def check_mark():
            state["mark_after"] = None
            if not frame.winfo_exists():
                return
            seq = state["mark_seq"]
            provider = current_provider()
            translate = register.TRANSLATE_MODEL if (
                role == vision_models.ROLE_CAPTION and provider == "ollama" and register.TRANSLATE_CAPTION) else ""
            if vision_models.is_server_provider(provider):
                url = vision_models.normalize_base_url(provider, url_entry.get())
                if not vision_models.validate_server_url(url)[0]:
                    show_mark(mark_label, ("! 확인 실패 (서버 주소를 확인하세요)", vision_models.MARK_UNKNOWN))
                    return
                is_saved = provider == saved.provider and url == saved.url
                # 저장하지 않은 외부 주소에는 자동으로 요청을 보내지 않는다([연결 시험]을 눌렀을 때만).
                # 자동 확인에는 저장된 API 키만, 저장된 주소에만 쓴다. 입력 중인(저장 전) 키는 보내지 않는다.
                if not is_saved and vision_models.is_external(url):
                    show_mark(mark_label, ("저장 전 외부 주소는 자동 확인 안 함 - [연결 시험]을 누르세요",
                                           vision_models.MARK_UNKNOWN))
                    return
                stored_key = saved.api_key if provider == saved.provider else ""
                if key_entry.get() != stored_key:
                    show_mark(mark_label, ("API 키를 바꿨습니다 - [저장]하거나 [연결 시험]을 누르면 확인합니다",
                                           vision_models.MARK_UNKNOWN))
                    return
                model, api_key = model_var.get().strip(), stored_key if is_saved else ""
                job = lambda: vision_models.check_status(provider, url, model, api_key)  # noqa: E731
            else:
                model, job = "", register.tesseract_status
            mark_label.config(text="확인 중…", fg=ui_theme.SUBTEXT)
            self._run_in_worker(win, job, lambda result: apply_mark(seq, provider, model, translate, result))

        def apply_mark(seq, provider, model, translate, result):
            if seq != state["mark_seq"] or not frame.winfo_exists():
                return  # 그 사이 설정을 바꿨거나 창이 닫힘
            if isinstance(result, BaseException):
                show_mark(mark_label, (f"! 확인 실패 ({type(result).__name__})", vision_models.MARK_UNKNOWN))
                return
            if not vision_models.is_server_provider(provider):
                ok, text = result
                show_mark(mark_label, ("✓ 설치됨", vision_models.MARK_OK) if ok
                          else (f"✗ 미설치 ({text[:80]})", vision_models.MARK_MISSING))
                show_install_help([] if ok else [("tesseract", "Tesseract 설치: "
                                                  + vision_models.PROVIDERS[provider].download_url, "")])
                return
            apply_models(result)
            show_mark(mark_label, vision_models.install_mark(result, model))
            missing = [model] if vision_models.install_mark(result, model)[1] == vision_models.MARK_MISSING \
                and model else []
            if translate:
                mark = vision_models.install_mark(result, translate)
                show_mark(translate_label, mark, f"번역 모델 {translate}: ")
                translate_label.pack(side="top", fill="x")
                if mark[1] == vision_models.MARK_MISSING and translate not in missing:
                    missing.append(translate)
            show_install_help([(m, vision_models.install_hint(provider, m, result.models),
                                vision_models.model_pull_command(provider, m)) for m in missing])

        def apply_models(result):
            model_box.config(values=result.models)

        model_var.trace_add("write", lambda *_: schedule_mark())
        url_entry.bind("<KeyRelease>", lambda e: schedule_mark(900))
        key_entry.bind("<KeyRelease>", lambda e: schedule_mark(900))
        model_box.bind("<<ComboboxSelected>>", lambda e: schedule_mark(0))

        provider_box.bind("<<ComboboxSelected>>", lambda e: show_fields(current_provider()))
        default_btn.config(command=lambda: (set_entry(url_entry, vision_models.default_url(current_provider())),
                                            schedule_mark(0)))
        show_fields(saved.provider, initial=True)

        def run_check(fill_models: bool):
            if state["busy"]:
                return
            provider = current_provider()
            if vision_models.is_server_provider(provider):
                url = vision_models.normalize_base_url(provider, url_entry.get())
                ok, reason = vision_models.validate_server_url(url)
                if not ok:
                    status_label.config(text="상태: 시험하지 않음 - " + reason, fg=ui_theme.DANGER)
                    return
                model, api_key = model_var.get().strip(), key_entry.get()
                job = lambda: vision_models.check_status(provider, url, model, api_key)  # noqa: E731
            else:
                job = register.tesseract_status
            state["busy"] = True
            test_btn.config(state="disabled")
            refresh_btn.config(state="disabled")
            status_label.config(text="상태: 확인하는 중…", fg=ui_theme.SUBTEXT)
            self._run_in_worker(win, job, lambda result: apply_result(provider, result, fill_models))

        def apply_result(provider, result, fill_models):
            if not frame.winfo_exists():
                return
            state["busy"] = False
            test_btn.config(state="normal")
            if vision_models.is_server_provider(state["provider"]):
                refresh_btn.config(state="normal")
            if provider != state["provider"]:
                return  # 확인하는 사이에 프로그램을 바꿈 - 예전 결과는 버린다
            if isinstance(result, BaseException):
                status_label.config(text=f"상태: 확인 실패({type(result).__name__})", fg=ui_theme.DANGER)
                return
            text, color, hint, cmd = self._image_model_status_view(provider, result, model_var.get().strip())
            dest = vision_models.transfer_label(url_entry.get()) if vision_models.is_server_provider(provider) else ""
            if dest:
                text += f"\n전송 대상: {dest}"
            status_label.config(text=text, fg=color)
            hint_label.config(text=hint)
            if isinstance(result, vision_models.ServerStatus) and result.models:
                model_box.config(values=result.models)
                if fill_models and not model_var.get().strip() and len(result.models) == 1:
                    model_var.set(result.models[0])
            if cmd:
                copy_btn.config(text="명령 복사", command=lambda: self._copy_to_clipboard(copy_btn, cmd, "명령 복사"))
                copy_btn.pack(side="left")
            else:
                copy_btn.pack_forget()

        def save():
            provider = current_provider()
            if vision_models.is_server_provider(provider):
                url = vision_models.normalize_base_url(provider, url_entry.get())
                valid, _reason = vision_models.validate_server_url(url)
                warning = vision_models.external_save_warning(url) if valid else ""
                unchanged = provider == saved.provider and url == saved.url
                if warning and not unchanged and not messagebox.askyesno(
                        "외부 서버로 이미지 전송", warning, icon="warning", default="no", parent=win):
                    return
                ok, msg = register.save_image_model_settings(
                    role, provider, url_entry.get(), model_var.get(), key_entry.get())
            else:
                ok, msg = register.save_image_model_settings(role, provider, "", "", "",
                                                             tesseract_cmd=url_entry.get())
            if msg:
                messagebox.showwarning("저장하지 않음", msg, parent=win)
                return
            saved.provider = provider
            saved.url = vision_models.normalize_base_url(provider, url_entry.get()) if \
                vision_models.is_server_provider(provider) else ""
            saved.model = model_var.get().strip()
            saved.api_key = key_entry.get() if provider not in ("ollama", "tesseract") else ""
            schedule_mark(0)
            self._log_config_saved(f"이미지 처리 모델({vision_models.ROLE_LABELS[role]}: "
                                   f"{vision_models.provider_label(provider)}"
                                   + (f" / {saved.model}" if saved.model else "") + ")", ok)

        test_btn.config(command=lambda: run_check(False))
        refresh_btn.config(command=lambda: run_check(True))
        save_btn.config(command=save)

    @staticmethod
    def _image_model_status_view(provider: str, result, model: str) -> tuple[str, str, str, str]:
        """연결 시험 결과 -> (상태 문구, 색, 안내 문구, 복사할 명령)."""
        p = vision_models.PROVIDERS[provider]
        if not vision_models.is_server_provider(provider):
            ok, text = result
            hint = "" if ok and "한국어 데이터 있음" in text else (
                "설치: " + p.download_url + " (설치 중 'Additional language data'에서 Korean 체크). 다른 폴더에 "
                "설치했으면 위 경로 칸에 tesseract.exe 위치를 적고 저장하세요.")
            return f"상태: Tesseract - {text}", ui_theme.SUCCESS if ok else ui_theme.DANGER, hint, ""
        st = result
        text = f"상태: 프로그램 {st.running_text} · 모델 {st.model_text}" + (f" - {st.message}" if st.message else "")
        if st.usable:
            return text, ui_theme.SUCCESS, "", ""
        if st.running is False:
            return text, ui_theme.DANGER, ("프로그램이 꺼져 있거나 주소·포트가 다릅니다. " + p.start_hint
                                           + " 설치가 안 되어 있으면 " + p.download_url), ""
        if st.running is None:
            return text, ui_theme.WARNING, "주소를 확인하세요.", ""
        if st.model_state == vision_models.STATE_MISSING:
            cmd = vision_models.model_pull_command(provider, model)
            hint = "선택한 모델이 설치되어 있지 않습니다. " + (
                f"명령 프롬프트에서  {cmd}  를 실행해 받으세요." if cmd else p.model_hint)
            if st.models:
                hint += " 설치된 모델은 [모델] 목록에서 고를 수 있습니다."
            return text, ui_theme.WARNING, hint, cmd
        if st.model_state == vision_models.STATE_NOT_SELECTED:
            return text, ui_theme.WARNING, "[설치 목록 불러오기] 후 모델을 고르세요." + (
                "" if st.models else " 설치된 모델이 없습니다. " + p.model_hint), ""
        return text, ui_theme.WARNING, "모델 설치 여부를 확인하지 못했습니다(API 키가 필요한 설정인지 확인).", ""

    # ------------------------------------------------------------------
    # 4.7.0: 설정 > "온톨로지 사용" 구역(기본 사용 안 함). 4.7.1부터 이미지 처리 모델 탭에서 분리한 별도 탭 "온톨로지 사용" 안에
    # 만든다(_build_concept_tab). 별도 창·grab·focus 처리는 하지 않는다. 상태 판정은
    # vision_models.concept_status_view(순수 함수), 점검은 vision_models.concept_check(GET 모델 목록만),
    # [시험 추출]만 concept_extract를 import한다(버튼을 눌렀을 때). 키·문서 본문은 화면·로그에 쓰지 않는다.
    # ------------------------------------------------------------------
    _CONCEPT_BOX_COLORS = {  # (띠·기호 색, 연한 배경)
        vision_models.STATUS_OK: (ui_theme.SUCCESS, ui_theme.SUCCESS_SOFT),
        vision_models.STATUS_WARN: (ui_theme.WARNING, ui_theme.WARNING_SOFT),
        vision_models.STATUS_FAIL: (ui_theme.DANGER, ui_theme.DANGER_SOFT),
        vision_models.STATUS_OFF: (ui_theme.SUBTEXT, ui_theme.NEUTRAL_SOFT),
        vision_models.STATUS_CHECKING: (ui_theme.BRAND, ui_theme.ACCENT_SOFT),
    }

    def _concept_state(self) -> dict:
        """온톨로지 사용 실행 상태(마지막 점검 결과 등). 창 없이 만든 시험용 App에서도 쓰도록 필요할 때 만든다."""
        state = self.__dict__.get("_concept_state_dict")
        if state is None:
            state = {"check": None, "checking": False}
            self.__dict__["_concept_state_dict"] = state
        return state

    _CONCEPT_MAIN_OFF_TIP = ("사용 안 함 - 온톨로지 사용은 기본 꺼짐입니다. 꺼져 있으면 점검·LLM 호출·서버 요청을 하지 않습니다.\n"
                             "(옆의 '서버 개념 기능(온톨로지)' 표시는 서버에 적용 여부만 묻는 별개의 표시입니다.)\n"
                             "켜려면: 설정 > 온톨로지 사용 탭에서 [저장] → [시험 추출] 통과 → [켜기] (이 줄을 누르면 열림)\n"
                             "LLM 서버(이 PC의 Ollama·LM Studio 등 권장, 사내 LLM 서버도 가능)가 실행 중이어야 합니다.")
    _CONCEPT_MAIN_MEANINGS = {  # 툴팁 첫 줄: 상태가 무슨 뜻인지
        vision_models.STATUS_OK: "정상 - LLM 서버와 모델을 확인했습니다. 등록이 끝난 문서를 개념 분류할 수 있는 상태입니다.",
        vision_models.STATUS_WARN: "주의 - 연결은 됐지만 그대로는 쓸 수 없는 부분이 있습니다(모델 없음·외부 주소 허용 필요 등).",
        vision_models.STATUS_FAIL: "실패 - LLM 서버에 연결하지 못했거나 이 설정을 쓸 수 없습니다. 등록은 그대로 하고 개념 "
                                   "분류만 건너뜁니다.",
        vision_models.STATUS_CHECKING: "점검 중 - LLM 서버 실행·모델 설치를 확인하고 있습니다(문서는 보내지 않음).",
        vision_models.STATUS_OFF: "점검 전 - 켜져 있지만 아직 점검 결과가 없습니다(시작 10초 뒤 자동으로 한 번 점검).",
    }

    def _concept_main_view(self) -> tuple[str, str, str]:
        """4.7.1: 메인 화면 온톨로지 사용 줄의 (줄 글자, 색, 툴팁 설명). 줄에는 상태(기호+글자)와 엔진·범위·모델을 바로
        보이고, 툴팁은 설명(뜻·사유·마지막 점검·해결 방법)만. 설정값과 이미 받은 점검 결과(설정 탭 상태 박스와 같은
        _concept_state, vision_models.concept_status_view)만 읽는 순수 표시 - 점검·LLM 호출·서버 요청·개념 모듈
        import를 하지 않는다. 꺼져 있으면 설정값도 읽지 않는다. 키·주소 경로·문서 내용은 넣지 않는다."""
        if not vision_models.concept_enabled(register.CONFIG):
            return "온톨로지 사용: – 사용 안 함", ui_theme.SUBTEXT, self._CONCEPT_MAIN_OFF_TIP
        state = self._concept_state()
        settings = register.image_model_settings(vision_models.ROLE_CONCEPT)
        check = state["check"]
        # 설정 탭 current_check와 같은 규칙: 지금 저장된 설정에 대한 점검 결과만 쓴다(다르면 '점검 전' - QA L-1)
        saved_sig = vision_models.concept_signature(settings, vision_models.concept_allow_external(register.CONFIG))
        if check is not None and check.signature != saved_sig:
            check = None
        kind, lines = vision_models.concept_status_view(enabled=True, settings=settings, check=check,
                                                        checking=state["checking"])
        text = "온톨로지 사용: " + " · ".join([lines[0], lines[1], lines[2]])  # 상태 / 엔진·범위 / 모델
        short, sync_lines = self._concept_sync_status()
        if short:
            text += " · " + short  # 4.8.0: 서버 연동 상태(구버전·대기 N건·재분류 가능 N 등)
        tip = [self._CONCEPT_MAIN_MEANINGS.get(kind, "")]
        if len(lines) > 4:
            tip.append("사유: " + lines[4])
        tip.append(lines[3])  # 마지막 점검: 시각
        tip += sync_lines
        if kind == vision_models.STATUS_OK:
            tip.append("조치: 추가로 할 일은 없습니다.")
            return text, self._CONCEPT_BOX_COLORS[kind][0], "\n".join(t for t in tip if t)
        fixes = []
        headline = check.headline if check is not None else ""
        if kind == vision_models.STATUS_WARN:
            if headline == "모델 없음":
                cmd = vision_models.model_pull_command(settings.provider, settings.model)
                fixes.append(f"모델을 설치하세요{f'(예: {cmd})' if cmd else ''}. 또는 설정에서 [설치 목록 불러오기]로 "
                             "설치된 모델을 고르세요.")
            elif headline == "모델을 고르세요":
                fixes.append("설정에서 [설치 목록 불러오기]로 모델을 고르고 [저장]하세요.")
            elif "외부" in headline:
                fixes.append("이 PC 주소를 쓰거나, 설정에서 '외부 주소로 문서 내용 전송 허용'을 켜고 https 주소를 쓰세요.")
        elif kind == vision_models.STATUS_FAIL:  # 서버 실행 확인 등은 실패일 때만(QA M-1)
            if headline.startswith("LLM 서버") or headline.startswith("응답 없음") or headline == "연결 확인 불가":
                fixes.append("LLM 프로그램(예: Ollama)이 실행 중인지, 설정의 서버 주소·포트가 맞는지 확인하세요.")
            elif headline == "인증 실패":
                fixes.append("서버에 API 키(토큰)를 켰다면 설정의 API 키 칸을 확인하세요.")
            elif headline == "모델 목록을 읽지 못함":  # QA L-2
                fixes.append("설정의 프로그램(서버 종류: Ollama / OpenAI 호환)이 실제 서버와 맞는지, 서버 주소와 API 키가 "
                             "맞는지 확인하세요.")
            elif "외부" in headline or headline == "주소 형식 오류":
                fixes.append("이 PC 주소를 쓰거나, 설정에서 '외부 주소로 문서 내용 전송 허용'을 켜고 https 주소를 쓰세요.")
        if kind != vision_models.STATUS_CHECKING:
            fixes.append("설정 > 온톨로지 사용 탭에서 [점검]으로 다시 확인할 수 있습니다(이 줄을 누르면 열림).")
        tip += ["해결 방법: " + f for f in fixes]
        return text, self._CONCEPT_BOX_COLORS[kind][0], "\n".join(t for t in tip if t)

    @staticmethod
    def _concept_sync_status() -> tuple[str, list[str]]:
        """4.8.0: 서버 연동 상태(짧은 글, 줄 목록). 켠 뒤 연동 모듈이 이미 불려 있을 때만 메모리 값을 읽는다
        (import·네트워크·파일 읽기 없음). 개념 이름·파일 이름·키는 없다."""
        module = sys.modules.get("concept_sync")
        manager = module.peek_manager() if module is not None else None
        if manager is None:
            return "", []
        try:
            return manager.short_status(), manager.status_lines()
        except Exception:  # noqa: BLE001 - 표시 실패는 무시
            return "", []

    @staticmethod
    def _concept_stop_current(recheck: bool = False):
        """4.8.0: 진행 중인 백그라운드 분류를 멈춘다([끄기]·[저장]). 연동 모듈이 이미 불려 있고 관리자가 있을 때만
        (꺼진 상태로 한 번도 안 켰으면 import·관리자 생성 없음). recheck=True면 아직 분류하지 않은 파일을
        '재점검 필요'로 건너뜀 목록에 남긴다."""
        module = sys.modules.get("concept_sync")
        manager = module.peek_manager() if module is not None else None
        if manager is None:
            return
        try:
            manager.stop_current(module.ce.REASON_RECHECK if recheck else "")
        except Exception as e:  # noqa: BLE001 - 멈추기 실패가 설정 저장을 막지 않게
            app_logger.warning("개념 분류 중지 실패(%s)", type(e).__name__)

    def _on_concept_main_click(self, _event=None):
        """4.7.1: 메인 화면 온톨로지 사용 줄을 누르면(또는 Enter/Space) 설명 툴팁을 닫고 설정 > 온톨로지 사용 탭을 연다."""
        tooltip = self.__dict__.get("_concept_main_tooltip")
        if tooltip is not None:
            tooltip._hide()
        self._open_concept_settings()
        return "break"

    def _refresh_concept_main_status(self):
        """메인 화면 온톨로지 사용 줄 갱신(Tk 메인 스레드에서만). 줄이 없거나(시험용 App) 창이 닫혔으면 아무것도 안 함.
        4.8.5: 그 아래 'LLM 연결 안 됨' 경고 줄도 함께 보이거나 숨긴다."""
        label = self.__dict__.get("concept_main_label")
        if label is None:
            return
        try:
            if not label.winfo_exists():
                return
            text, color, tip = self._concept_main_view()
            label.config(text=text, fg=color)
            self._render_concept_llm_warning()
        except tk.TclError:
            return
        tooltip = self.__dict__.get("_concept_main_tooltip")
        if tooltip is not None:
            tooltip.set_text(tip)  # 떠 있는 설명 창도 갱신(QA L-4)

    # ------------------------------------------------------------------
    # 4.8.4: 메인 화면 "서버 개념 기능(온톨로지)" 줄 - 체크한 저장소마다 서버(게이트웨이)에 개념(온톨로지) 기능이 적용돼 있는지.
    # 판단은 concept_status(qdrant_concept_vocabulary 응답의 enabled, 30분 보관 - 켜서 concept_sync가 있으면 그 캐시를
    # 함께 씀). '온톨로지 사용'(이 PC의 로컬 분류) 설정과 무관한 읽기 전용 조회라 꺼져 있어도 표시하되, 주소(키)가 없는
    # 저장소는 조회하지 않고 '서버 설정 필요'. 조회는 시작·저장소 체크 변경·등록 시작 때만 작업 스레드 하나로(폴링 없음).
    # 줄·툴팁에는 상태만 쓴다(키·주소·개념 이름·파일 이름 없음). 확인 불가여도 등록·분류 동작은 바꾸지 않는다.
    # ------------------------------------------------------------------
    _SERVER_CONCEPT_STYLE = {  # 상태 -> (기호, 색)
        concept_status.S_ON: ("✓", ui_theme.SUCCESS),
        concept_status.S_OFF: ("–", ui_theme.SUBTEXT),
        concept_status.S_UNKNOWN: ("?", ui_theme.WARNING),
        concept_status.S_NOT_CONFIGURED: ("–", ui_theme.SUBTEXT),
        concept_status.S_CHECKING: ("…", ui_theme.SUBTEXT),
    }
    SERVER_CONCEPT_OFF_SHORT = "관리자에게 적용 요청 필요"  # 4.10.0: 화면에는 짧게, 전체 설명은 툴팁(아래 문구)
    SERVER_CONCEPT_OFF_NOTICE = ("이 저장소에는 서버에서 개념 기능이 적용되지 않아 분류 결과를 보내도 사용되지 않습니다. "
                                 "관리자에게 적용을 요청하세요.")
    _SERVER_CONCEPT_TIP = (
        "서버 개념 기능(온톨로지): 저장소(서버)에 회사 개념 목록(온톨로지)이 적용돼 있는지입니다. 관리자가 서버에서 저장소별로 "
        "적용합니다.\n"
        "온톨로지 사용(바로 앞 표시): 이 PC에서 등록한 문서를 LLM으로 개념 분류할지입니다(설정 > 온톨로지 사용 탭, 기본 꺼짐).\n"
        "두 가지가 모두 켜져 있어야 분류 결과가 서버에서 쓰입니다. 이 표시는 서버 상태를 읽기만 하며 등록·분류 동작은 "
        "바꾸지 않습니다.\n"
        "확인 시점: 프로그램 시작, 저장소 체크 변경, 등록 시작 때(결과는 30분 보관, 확인하지 못한 경우는 5분 뒤 다시 확인).")
    _SERVER_CONCEPT_MEANINGS = {
        concept_status.S_ON: "서버에서 이 저장소에 개념 기능이 적용돼 있습니다.",
        concept_status.S_OFF: SERVER_CONCEPT_OFF_NOTICE,
        concept_status.S_UNKNOWN: "서버가 이 기능이 없는 구버전이거나 연결하지 못했습니다. 등록·분류 동작에는 영향이 없습니다.",
        concept_status.S_NOT_CONFIGURED: "이 저장소의 주소(키)가 설정되지 않아 확인하지 않았습니다. [설정...] > Qdrant 저장소에서 "
                                         "입력하세요.",
        concept_status.S_CHECKING: "서버에 확인하고 있습니다(문서는 보내지 않음).",
    }
    _SERVER_CONCEPT_STORE_VARS = (("personal_store_var", concept_status.STORE_MINE),
                                  ("shared_store_var", concept_status.STORE_SHARED),
                                  ("proposal_store_var", concept_status.STORE_PROPOSAL))

    def _build_server_concept_bar(self, flow):
        """상태 표시 영역(flow)에서 온톨로지 사용 바로 다음(+ '사용 안 함'일 때만 보이는 짧은 안내). 저장소마다 색이 달라야
        해서 저장소별 글자 칸을 두고, 설명은 기존 _Tooltip(테두리 없는 작은 창, focus·grab 없음)으로 보인다."""
        page = ui_theme.PAGE_BG
        bar = tk.Frame(flow, bg=page)
        prefix = tk.Label(bar, text="서버 개념 기능(온톨로지):", fg=ui_theme.SUBTEXT, bg=page, font=(KOREAN_FONT, 8))
        prefix.pack(side="left")
        idle = tk.Label(bar, text="– 등록할 저장소를 고르면 표시", fg=ui_theme.SUBTEXT, bg=page, font=(KOREAN_FONT, 8))
        stores = {store: tk.Label(bar, text="", fg=ui_theme.SUBTEXT, bg=page, font=(KOREAN_FONT, 8))
                  for store in concept_status.STORES}
        notice = tk.Label(flow, text="", fg=ui_theme.SUBTEXT, bg=page, font=(KOREAN_FONT, 8), anchor="w", justify="left")
        flow.add(bar)
        flow.add(notice, wrap=True, visible=False)
        tooltips = [_Tooltip(w, self._SERVER_CONCEPT_TIP) for w in (prefix, idle, notice, *stores.values())]
        self.root.bind("<Configure>", lambda e: [t._hide() for t in tooltips] if e.widget is self.root else None, add="+")
        self.server_concept_widgets = {"bar": bar, "prefix": prefix, "idle": idle, "stores": stores,
                                       "notice": notice, "tooltips": tooltips, "flow": flow}
        self._render_server_concept_status()

    def _server_concept_run_state(self) -> dict:
        state = self.__dict__.get("_server_concept_run")
        if state is None:
            state = {"running": False, "rerun": False}
            self.__dict__["_server_concept_run"] = state
        return state

    def _server_concept_stores(self) -> list[str]:
        """체크한 저장소의 store 값(개인 저장소는 "mine"). 체크박스가 아직 없으면 빈 목록."""
        out = []
        for attr, store in self._SERVER_CONCEPT_STORE_VARS:
            var = self.__dict__.get(attr)
            try:
                if var is not None and var.get():
                    out.append(store)
            except tk.TclError:
                pass
        return out

    def _server_concept_view(self) -> tuple[list[tuple[str, str, str]], str, str]:
        """([(store, 줄 글자, 색)], 안내 줄, 툴팁). 보관 값만 읽는다(네트워크 없음)."""
        status = concept_status.get_status()
        running = self._server_concept_run_state()["running"]
        items, off, details = [], [], []
        for store in self._server_concept_stores():
            state = status.peek(store)
            if running and state != concept_status.S_NOT_CONFIGURED and status.needs_fetch(store):
                state = concept_status.S_CHECKING  # 이 저장소를 지금 조회하는 중
            elif state is None:
                # 조회 전(곧 시작)이거나, 호출 한도로 이번에는 조회하지 않았음
                state = concept_status.S_CHECKING if running else concept_status.S_UNKNOWN
            symbol, color = self._SERVER_CONCEPT_STYLE.get(state, ("?", ui_theme.WARNING))
            label = concept_status.STORE_LABELS[store]
            text = concept_status.STATE_TEXT.get(state, concept_status.STATE_TEXT[concept_status.S_UNKNOWN])
            items.append((store, f"{symbol} {text}({label})", color))
            details.append(f"• {label} 저장소: {text} - {self._SERVER_CONCEPT_MEANINGS.get(state, '')}")
            if state == concept_status.S_OFF:
                off.append(label)
        notice = ""
        if off:
            notice = self.SERVER_CONCEPT_OFF_SHORT if len(items) == 1 else \
                f"{'·'.join(off)}: {self.SERVER_CONCEPT_OFF_SHORT}"
        tip = self._SERVER_CONCEPT_TIP + ("\n\n" + "\n".join(details) if details else "")
        return items, notice, tip

    def _render_server_concept_status(self):
        """서버 개념 기능(온톨로지) 줄 다시 그리기(Tk 메인 스레드, 네트워크 없음). 줄이 없거나 창이 닫혔으면 아무것도 안 함."""
        widgets = self.__dict__.get("server_concept_widgets")
        if not isinstance(widgets, dict):
            return
        try:
            if not widgets["bar"].winfo_exists():
                return
            items, notice, tip = self._server_concept_view()
            for label in widgets["stores"].values():
                label.pack_forget()
            widgets["idle"].pack_forget()
            if not items:
                widgets["idle"].pack(side="left", padx=(4, 0))
            for store, text, color in items:
                widgets["stores"][store].config(text=text, fg=color)
                widgets["stores"][store].pack(side="left", padx=(4, 0))
            widgets["notice"].config(text=notice)
            (widgets["flow"].show if notice else widgets["flow"].hide)(widgets["notice"])
        except tk.TclError:
            return
        for tooltip in widgets["tooltips"]:
            tooltip.set_text(tip)

    def _refresh_server_concept_status(self):
        """시작·저장소 체크 변경·등록 시작 때(Tk 메인 스레드). 보관 값으로 바로 그리고, 보관 값이 없거나 만료된 저장소가
        있으면 작업 스레드 하나로 조회한 뒤 다시 그린다(조회 중에 또 부르면 끝난 뒤 한 번 더). 주소가 없는 저장소는
        조회하지 않는다. 줄이 없으면(창 없이 만든 시험용 App) 아무것도 하지 않는다.
        4.9.0: 내 개인 저장소 개념 기능 선택 줄도 함께(개인 저장소를 새로 체크했을 때만 get - 등록 시작 때는 조회 없음)."""
        self._refresh_concept_optin()
        if not isinstance(self.__dict__.get("server_concept_widgets"), dict):
            return
        status = concept_status.get_status()
        try:
            pending = [s for s in self._server_concept_stores() if status.needs_fetch(s)]
        except Exception:  # noqa: BLE001 - 표시 실패가 다른 동작을 막지 않게
            pending = []
        run = self._server_concept_run_state()
        if pending:
            if run["running"]:
                run["rerun"] = True
            else:
                self._start_server_concept_worker(pending)
        self._render_server_concept_status()

    def _start_server_concept_worker(self, stores: list[str]):
        """작업 스레드 하나에서 조회하고, 끝나면 Tk 메인 스레드에서 다시 그린다(기존 _run_in_worker - 작업 스레드는 Tk를
        건드리지 않음). 예외는 결과로만 넘어오고 무시한다(상태는 '확인 불가'로 남음 - 로그 없음)."""
        run = self._server_concept_run_state()
        run["running"], run["rerun"] = True, False
        status = concept_status.get_status()
        try:
            self._run_in_worker(self.root, lambda: status.refresh(stores),
                                lambda _result: self._server_concept_worker_done())
        except Exception:  # noqa: BLE001 - 스레드를 못 만들거나 창이 닫힘
            run["running"] = False

    def _server_concept_worker_done(self):
        run = self._server_concept_run_state()
        run["running"] = False
        if run["rerun"]:
            run["rerun"] = False
            self._refresh_server_concept_status()
        else:
            self._render_server_concept_status()

    # ------------------------------------------------------------------
    # 4.9.0: "내 개인 저장소에 개념 기능 사용" 체크(서버 4.28.3 도구 qdrant_concept_optin, concept_optin.py).
    # 사용자가 본인 개인 저장소에 한해 서버의 개념 기능을 켜고 끈다. '온톨로지 사용'(이 PC의 로컬 LLM 분류)과는 별개.
    # - 개인 저장소를 체크했고 그 주소(키)가 있을 때만 보이고 호출한다(공용·전략기획실 키로는 부르지 않음).
    # - get: 프로그램 시작·개인 저장소를 새로 체크했을 때 한 번(보관 값이 1분 안이면 다시 묻지 않음, 등록 시작 때는 묻지 않음).
    #   set: 사용자가 체크를 바꿀 때만(진행 중엔 체크 비활성 - 중복 클릭 방지). 폴링·자동 재시도 없음. 작업 스레드에서만.
    # - 화면 체크 상태는 항상 서버가 마지막으로 알려 준 enabled를 따른다(set 실패면 되돌림, 관리자 지정이면 켠 채 비활성).
    # - 구버전 서버(도구 없음)·개인 저장소 키가 아님(forbidden)이면 조용히 숨기고, 연결 실패 등은 '확인 불가'.
    # - 서버가 보낸 글자는 표시하지 않고 정해진 값만 고정 문구로 바꾼다. 키·주소·저장소 이름은 화면·로그에 없음.
    # ------------------------------------------------------------------
    CONCEPT_OPTIN_LABEL = "내 개인 저장소에 개념 기능 사용"
    CONCEPT_OPTIN_GUIDE = "(새로 등록하는 문서부터 적용)"  # 4.10.0: 화면에는 짧게, 전체 설명은 툴팁
    CONCEPT_OPTIN_NO_FEATURE = "서버에서 개념 기능이 아직 사용되지 않는 상태라 선택해도 효과가 없습니다(선택은 저장됩니다)."
    _CONCEPT_OPTIN_TIP = (
        "내 개인 저장소에 개념 기능 사용: 서버(관리자 쪽)가 내 개인 저장소에 회사 개념 목록(온톨로지) 기능을 쓸지 내가 "
        "직접 정합니다. 개인 저장소에만 적용되며 공용·전략기획실 저장소는 관리자가 정합니다.\n"
        "온톨로지 사용(앞쪽 표시)은 이 PC에서 등록한 문서를 LLM으로 개념 분류할지이고, 이 체크와는 별개입니다.\n"
        "켜면 이후 새로 등록하는 문서부터 적용되며 이미 등록한 문서에는 적용되지 않습니다.\n"
        "관리자 지정: 관리자가 내 저장소에 지정해 둔 상태라 끌 수 없습니다. 관리자 전체 적용: 관리자가 개인 저장소 전체에 "
        "켜 둔 상태로, 끌 수 있습니다.\n"
        "확인 시점: 프로그램 시작, 개인 저장소 체크 때(변경은 체크를 바꿀 때만 서버에 보냄).")
    _CONCEPT_OPTIN_SOURCE_TEXT = {"user": "사용 중(내 선택)", "admin_list": "사용 중(관리자 지정)",
                                  "admin_all": "사용 중(관리자 전체 적용)"}
    _CONCEPT_OPTIN_REASON_TEXT = {
        "forbidden": "이 키로는 개인 저장소 개념 기능을 바꿀 수 없습니다.",
        "invalid_args": "서버가 요청을 받아들이지 않았습니다(잘못된 요청).",
        "error": "서버 오류로 처리하지 못했습니다. 잠시 후 다시 시도하세요.",
    }

    def _build_concept_optin_bar(self, flow):
        """상태 표시 영역(flow)에서 서버 개념 기능(온톨로지) 다음(개인 저장소 체크·주소가 있을 때만 보임). 체크박스 + 상태
        글자 + 짧은 안내, 문제가 있을 때만 보이는 사유."""
        page = ui_theme.PAGE_BG
        bar = tk.Frame(flow, bg=page)
        var = tk.BooleanVar(self.root, value=False)
        check = tk.Checkbutton(bar, text=self.CONCEPT_OPTIN_LABEL, variable=var, bg=page, activebackground=page,
                               font=(KOREAN_FONT, 8), pady=0, command=self._on_concept_optin_toggled)
        check.pack(side="left")
        status = tk.Label(bar, text="", fg=ui_theme.SUBTEXT, bg=page, font=(KOREAN_FONT, 8))
        status.pack(side="left", padx=(4, 0))
        guide = tk.Label(bar, text=self.CONCEPT_OPTIN_GUIDE, fg=ui_theme.SUBTEXT, bg=page, font=(KOREAN_FONT, 8))
        guide.pack(side="left")
        notice = tk.Label(flow, text="", fg=ui_theme.WARNING, bg=page, font=(KOREAN_FONT, 8), anchor="w", justify="left")
        flow.add(bar, visible=False)
        flow.add(notice, wrap=True, visible=False)
        tooltips = [_Tooltip(w, self._CONCEPT_OPTIN_TIP) for w in (check, status, guide, notice)]
        self.root.bind("<Configure>", lambda e: [t._hide() for t in tooltips] if e.widget is self.root else None, add="+")
        self.concept_optin_var = var
        self.concept_optin_widgets = {"bar": bar, "check": check, "status": status, "guide": guide, "notice": notice,
                                      "tooltips": tooltips, "flow": flow}
        self._render_concept_optin()

    def _concept_optin_run_state(self) -> dict:
        state = self.__dict__.get("_concept_optin_run")
        if state is None:
            state = {"getting": False, "setting": False, "desired": None, "prev_selected": False, "wait_job": None}
            self.__dict__["_concept_optin_run"] = state
        return state

    def _concept_optin_selected(self) -> bool:
        var = self.__dict__.get("personal_store_var")
        try:
            return bool(var is not None and var.get())
        except tk.TclError:
            return False

    @staticmethod
    def _concept_optin_wait_text(seconds: int) -> str:
        return f"{seconds}초" if seconds < 120 else f"약 {math.ceil(seconds / 60)}분({seconds}초)"

    def _concept_optin_problem_text(self, problem, op) -> str:
        what = "변경" if op == "set" else "확인"
        if problem.kind == concept_optin.K_REJECTED:
            if problem.reason == "rate_limited":
                wait = self._concept_optin_wait_text(max(1, int(problem.retry_after or 1)))
                text = f"요청이 너무 잦아 {what}하지 못했습니다. {wait} 후 다시 시도하세요."
            else:
                text = self._CONCEPT_OPTIN_REASON_TEXT.get(problem.reason, self._CONCEPT_OPTIN_REASON_TEXT["error"])
        else:
            text = f"서버에 연결하지 못해 {what}하지 못했습니다."
        if op == "set":
            text += " 체크를 서버의 마지막 상태로 되돌렸습니다."
        return text

    def _concept_optin_view(self) -> dict:
        """{visible, checked, enabled(체크박스 누를 수 있는지), status, color, notice}. 보관 값만(네트워크 없음)."""
        hidden = {"visible": False, "checked": False, "enabled": False, "status": "", "color": ui_theme.SUBTEXT,
                  "notice": ""}
        optin = concept_optin.get_optin()
        if not self._concept_optin_selected() or not optin.configured():
            return hidden
        snap = optin.snapshot()
        if snap["support"] in (concept_optin.K_UNSUPPORTED, "forbidden"):
            return hidden  # 구버전 서버·개인 저장소 키가 아님 - 조용히 숨김
        run = self._concept_optin_run_state()
        known, problem = snap["known"], snap["problem"]
        notices = []
        if run["setting"]:
            view = {"checked": bool(run["desired"]), "enabled": False, "status": "변경 중…", "color": ui_theme.SUBTEXT}
        elif known is None:
            if run["getting"] or problem is None:
                view = {"checked": False, "enabled": False, "status": "확인 중…", "color": ui_theme.SUBTEXT}
            else:
                view = {"checked": False, "enabled": False, "status": "확인 불가", "color": ui_theme.WARNING}
        else:
            if known.enabled:
                status = self._CONCEPT_OPTIN_SOURCE_TEXT.get(known.source, "사용 중")
                color = ui_theme.SUCCESS
            else:
                status, color = "사용 안 함", ui_theme.SUBTEXT
            # 관리자 지정은 끌 수 없다(켠 채 비활성). 확인 중에는 누르지 못하게
            # 4.10.0(보안 L-2): 서버가 쉬라고 한 시간(retry_after)이 지나기 전에도 누르지 못하게
            can_click = (not (known.enabled and known.source == "admin_list") and not run["getting"]
                         and not optin.wait_seconds())
            view = {"checked": known.enabled, "enabled": can_click, "status": status, "color": color}
            if known.feature_available is False:
                notices.append(self.CONCEPT_OPTIN_NO_FEATURE)
        if problem is not None and not run["setting"]:
            notices.append(self._concept_optin_problem_text(problem, snap["problem_op"]))
        view.update(visible=True, notice=" ".join(notices))
        return view

    def _render_concept_optin(self):
        widgets = self.__dict__.get("concept_optin_widgets")
        if not isinstance(widgets, dict):
            return
        try:
            if not widgets["bar"].winfo_exists():
                return
            view = self._concept_optin_view()
            flow = widgets["flow"]
            if not view["visible"]:
                flow.hide(widgets["bar"])
                flow.hide(widgets["notice"])
                return
            self.concept_optin_var.set(view["checked"])
            widgets["check"].config(state="normal" if view["enabled"] else "disabled")
            widgets["status"].config(text=view["status"], fg=view["color"])
            widgets["notice"].config(text=view["notice"])
            flow.show(widgets["bar"])
            (flow.show if view["notice"] else flow.hide)(widgets["notice"])
            self._concept_optin_schedule_unlock()
        except tk.TclError:
            return
        for tooltip in widgets["tooltips"]:
            tooltip.set_text(self._CONCEPT_OPTIN_TIP)

    def _concept_optin_schedule_unlock(self):
        """4.10.0: retry_after가 끝나면 다시 그려 체크를 풀어 준다(타이머 하나, 서버 호출 없음)."""
        run = self._concept_optin_run_state()
        wait = concept_optin.get_optin().wait_seconds()
        if not wait or run["wait_job"] is not None:
            return

        def unlock():
            run["wait_job"] = None
            self._render_concept_optin()

        run["wait_job"] = self.root.after(min(wait, 60) * 1000, unlock)

    def _refresh_concept_optin(self):
        """프로그램 시작·저장소 체크 변경·등록 시작 때(_refresh_server_concept_status에서). 개인 저장소를 새로 체크했거나
        아직 확인한 적이 없을 때만 get 한 번(작업 스레드). 그 밖에는 보관 값으로 다시 그리기만 한다."""
        if not isinstance(self.__dict__.get("concept_optin_widgets"), dict):
            return
        run = self._concept_optin_run_state()
        optin = concept_optin.get_optin()
        try:
            selected = self._concept_optin_selected() and optin.configured()
            newly = selected and not run["prev_selected"]
            run["prev_selected"] = selected
            need = selected and not run["getting"] and not run["setting"] and optin.should_get(newly)
        except Exception:  # noqa: BLE001 - 표시 실패가 다른 동작을 막지 않게
            need = False
        if need:
            run["getting"] = True
            try:
                self._run_in_worker(self.root, optin.get, lambda _result: self._concept_optin_get_done())
            except Exception:  # noqa: BLE001
                run["getting"] = False
        self._render_concept_optin()

    def _concept_optin_get_done(self):
        self._concept_optin_run_state()["getting"] = False
        self._render_concept_optin()

    def _on_concept_optin_toggled(self):
        """체크박스를 눌렀을 때(Tk 메인 스레드). 서버가 마지막으로 알려 준 상태와 다를 때만 set 한 번(작업 스레드)."""
        run = self._concept_optin_run_state()
        optin = concept_optin.get_optin()
        known = optin.snapshot()["known"]
        try:
            desired = bool(self.concept_optin_var.get())
        except (tk.TclError, AttributeError):
            return
        blocked = (run["setting"] or run["getting"] or known is None or not self._concept_optin_selected()
                   or (known.enabled and known.source == "admin_list") or optin.wait_seconds() > 0)
        if blocked or desired == known.enabled:
            self._render_concept_optin()  # 체크를 서버 상태로 되돌림
            return
        run["setting"], run["desired"] = True, desired
        self._render_concept_optin()
        try:
            self._run_in_worker(self.root, lambda: optin.set(desired), self._concept_optin_set_done)
        except Exception:  # noqa: BLE001 - 스레드를 못 만들거나 창이 닫힘
            run["setting"] = False
            self._render_concept_optin()

    def _concept_optin_set_done(self, result):
        run = self._concept_optin_run_state()
        run["setting"], run["desired"] = False, None
        if isinstance(result, concept_optin.OptinResult):
            if result.kind == concept_optin.K_OK:
                state = "사용 안 함" if not result.enabled else \
                    self._CONCEPT_OPTIN_SOURCE_TEXT.get(result.source, "사용 중")
                self.log(f"[안내] 내 개인 저장소 개념 기능: {state}")
                # 서버 개념 기능(온톨로지) 줄(4.8.4)도 보관 값을 버리고 다시 확인(개인 저장소 한 번)
                try:
                    concept_status.get_status().invalidate(concept_status.STORE_MINE)
                except Exception:  # noqa: BLE001
                    pass
                self._render_concept_optin()
                self._refresh_server_concept_status()
                return
            if result.kind != concept_optin.K_UNSUPPORTED:
                self.log("[알림] 내 개인 저장소 개념 기능을 바꾸지 못했습니다(체크를 서버 상태로 되돌림).")
        self._render_concept_optin()

    # ------------------------------------------------------------------
    # 4.8.5: 등록 시작 때 LLM 연결 확인(사용자 요청: "온톨로지 기능을 쓰려면 LLM이 설치돼 있어야 한다는 안내… LLM 연결이
    # 안 되면…"). 논의 결과 설정을 자동으로 끄지는 않는다(일시적 문제로 꺼지면 시험 추출부터 다시 해야 하고, 조용히 꺼진
    # 걸 모를 수 있음). 대신:
    # - 온톨로지 사용이 켜져 있을 때만, 파일 등록 시작(_new_upload_stop_event)에서 vision_models.concept_check(설정 형식
    #   검사 + GET 모델 목록, 짧은 시간 제한 LIST_TIMEOUT - 문서 본문·시험 문장 없음, 모델 실행 없음)를 작업 스레드에서
    #   한 번 부른다. concept_extract·concept_sync는 import하지 않는다(4.8.0 원칙 - 꺼져 있으면 아무것도 안 함).
    # - 결과는 시작 점검·[점검]과 같은 자리(_concept_state()["check"])에 넣는다. 실패면 이번 등록이 끝난 뒤
    #   _concept_after_registration의 기존 판단(concept_extract.skip_reason - '점검 실패: …')이 LLM을 부르지 않고 그 파일들을
    #   '건너뜀' 목록에 남긴다(백그라운드 분류의 _ensure_check도 같은 결과를 30분 동안 그대로 씀 - 긴 시간 제한 반복 없음).
    # - 실패면 메인 화면 온톨로지 사용 줄 아래에 노랑 경고 한 줄 + 진행 로그 한 줄(상태 문구만 - 키·주소·모델 이름 없음).
    #   그 실패 결과가 지금 점검 결과로 남아 있는 동안만 보이고, 다음 확인(다음 등록 시작·[점검]·시작 점검)이 성공하거나
    #   설정을 [저장]·[끄기]하면 사라진다. 문서 등록 자체는 막지 않는다.
    # ------------------------------------------------------------------
    CONCEPT_LLM_REQUIRED_NOTICE = ("온톨로지 사용에는 LLM 서버가 필요합니다. 이 PC에 Ollama나 LM Studio 같은 LLM 프로그램을 "
                                   "설치해 실행해 두세요(이 PC 권장, 사내 LLM 서버도 쓸 수 있습니다). 켜 둔 동안에는 파일 "
                                   "등록을 시작할 때마다 LLM 서버 연결을 확인하고, 연결되지 않으면 그 등록의 개념 분류만 "
                                   "건너뜁니다(등록은 그대로, 설정은 자동으로 끄지 않음).")
    CONCEPT_LLM_DOWN_WARNING = ("⚠ LLM 연결 안 됨 – 이번 등록은 개념 분류를 건너뜁니다(등록은 그대로, 설정 유지 - 다음 등록 "
                                "시작 때 다시 확인)")
    CONCEPT_LLM_UNUSABLE_WARNING = ("⚠ LLM 사용 불가({headline}) – 이번 등록은 개념 분류를 건너뜁니다(등록은 그대로, 설정 "
                                    "유지 - 다음 등록 시작 때 다시 확인)")
    # 등록이 끝난 뒤 개념 분류 판단 전에 진행 중인 연결 확인을 기다리는 최대 시간(초, 등록 작업 스레드에서만 - UI 아님).
    # concept_check는 GET 한 번(LIST_TIMEOUT = 연결 3초 + 읽기 8초)이라 이 안에 끝난다. 대부분 등록이 이보다 길어 기다림 없음.
    CONCEPT_START_CHECK_WAIT = 15.0

    @staticmethod
    def _concept_connect_failure(check) -> bool:
        """LLM 서버에 닿지 못한 실패인지(꺼짐·시간 초과·연결 확인 불가). headline은 concept_check의 고정 문구."""
        headline = getattr(check, "headline", "") or ""
        return headline.startswith("LLM 서버") or headline.startswith("응답 없음") or headline == "연결 확인 불가"

    def _concept_llm_warning_text(self) -> str:
        """메인 화면 경고 줄 글자("" = 숨김). 설정값·이미 받은 결과만 읽는다(네트워크 없음). 켜져 있고, 등록 시작 확인에서
        실패한 결과가 지금 점검 결과로 그대로 남아 있을 때만."""
        if not vision_models.concept_enabled(register.CONFIG):
            return ""
        state = self._concept_state()
        failed = state.get("start_fail")
        if failed is None or state.get("check") is not failed:
            return ""
        if self._concept_connect_failure(failed):
            return self.CONCEPT_LLM_DOWN_WARNING
        return self.CONCEPT_LLM_UNUSABLE_WARNING.format(headline=getattr(failed, "headline", "") or "점검 실패")

    def _render_concept_llm_warning(self):
        """경고 줄 보이기/숨기기(Tk 메인 스레드). 줄이 없으면(창 없이 만든 시험용 App) 아무것도 안 함."""
        label = self.__dict__.get("concept_llm_warn_label")
        bar = self.__dict__.get("_concept_bar")
        if label is None or bar is None:
            return
        try:
            text = self._concept_llm_warning_text()
            label.config(text=text)
            if text:
                if not label.winfo_manager():
                    label.pack(side="top", fill="x", padx=self.__dict__.get("_concept_warn_padx", 14), after=bar)
            elif label.winfo_manager():
                label.pack_forget()
        except tk.TclError:
            pass

    def _concept_check_llm_on_start(self):
        """파일 등록 시작 때(Tk 메인 스레드, _new_upload_stop_event). 켜져 있을 때만 LLM 서버 연결을 작업 스레드에서 한 번
        확인하고 바로 돌아온다(UI 비차단). 꺼져 있거나, 메인 화면 줄이 없거나(창 없이 만든 시험용 App), 이미 확인 중이면
        아무것도 하지 않는다. 설정(켜기/끄기)은 절대 바꾸지 않는다."""
        if self.__dict__.get("concept_main_label") is None:
            return
        if not vision_models.concept_enabled(register.CONFIG):
            return
        state = self._concept_state()
        pending = state.get("start_pending")
        if pending is not None and not pending.is_set():
            return  # 앞 확인이 아직 진행 중(같은 시간 제한 안에 끝남) - 스레드를 더 만들지 않음
        settings = register.image_model_settings(vision_models.ROLE_CONCEPT)
        allow = vision_models.concept_allow_external(register.CONFIG)
        sig = vision_models.concept_signature(settings, allow)
        done_event = threading.Event()
        state["start_pending"] = done_event
        mark_checking = not state["checking"]
        if mark_checking:
            state["checking"] = True
        previous_fail = state.get("start_fail")

        def job():
            try:
                try:
                    check = vision_models.concept_check(settings, allow)
                except Exception as e:  # noqa: BLE001 - 예외 문구는 쓰지 않는다(종류만)
                    check = vision_models.ConceptCheck(vision_models.STATUS_FAIL, "연결 확인 불가",
                                                       f"점검 중 오류({type(e).__name__})", time.time(), signature=sig)
                # 확인하는 사이 설정을 [저장]으로 바꿨으면(서명이 다름) 그 결과는 쓰지 않는다(새 설정은 '재점검 필요')
                current = vision_models.concept_signature(register.image_model_settings(vision_models.ROLE_CONCEPT),
                                                          vision_models.concept_allow_external(register.CONFIG))
                applied = current == sig and getattr(check, "signature", None) == sig
                if applied:
                    state["check"] = check
                    state["start_fail"] = None if check.usable else check
                return check, applied
            finally:
                if mark_checking:
                    state["checking"] = False
                done_event.set()  # 등록 뒤 판단(_concept_after_registration)이 이 신호를 기다린다

        def done(result):
            if isinstance(result, tuple) and len(result) == 2:
                check, applied = result
                if applied and not check.usable:
                    what = "LLM 연결 안 됨" if self._concept_connect_failure(check) else f"LLM 사용 불가({check.headline})"
                    self.log(f"[개념 분류] 등록 시작 확인: {what} – 이번 등록은 개념 분류를 건너뜁니다(등록은 그대로, "
                             "온톨로지 사용 설정은 그대로 - 다음 등록 시작 때 다시 확인).")
                elif applied and previous_fail is not None:
                    self.log("[개념 분류] 등록 시작 확인: LLM 연결 회복 – 이번 등록부터 개념 분류를 다시 합니다.")
            self._refresh_concept_box_if_open()

        try:
            self._run_in_worker(self.root, job, done)
        except Exception:  # noqa: BLE001 - 스레드를 못 만들어도 등록은 그대로
            if mark_checking:
                state["checking"] = False
            done_event.set()
            return
        self._refresh_concept_main_status()  # '점검 중' 표시

    def _concept_wait_start_check(self):
        """등록 작업 스레드에서(UI 아님): 등록 시작 때 시작한 연결 확인이 아직 끝나지 않았으면 최대
        CONCEPT_START_CHECK_WAIT초 기다린다 - 그 결과로 이번 등록의 분류 여부를 정하게(못 기다리면 기존 점검 결과로)."""
        pending = self._concept_state().get("start_pending")
        if pending is not None and not pending.is_set():
            pending.wait(self.CONCEPT_START_CHECK_WAIT)

    def _concept_startup_check(self):
        """4.7.0: 온톨로지 사용을 켠 경우에만 시작 10초 뒤 백그라운드로 점검한다. 꺼져 있으면 아무것도 하지 않는다
        (타이머·스레드·네트워크·개념 모듈 import 없음)."""
        if not vision_models.concept_enabled(register.CONFIG):
            return
        self.root.after(10000, self._run_concept_check_background)

    def _run_concept_check_background(self):
        if not vision_models.concept_enabled(register.CONFIG):
            return
        settings = register.image_model_settings(vision_models.ROLE_CONCEPT)
        allow = vision_models.concept_allow_external(register.CONFIG)
        state = self._concept_state()
        state["checking"] = True
        self._refresh_concept_main_status()  # 4.7.1: 메인 줄 '점검 중'(after로 불린 Tk 메인 스레드)

        def done(result):
            state["checking"] = False
            if isinstance(result, vision_models.ConceptCheck):
                state["check"] = result
                if not result.usable:
                    self.log(f"[개념 분류] 점검: {result.headline} - 개념 분류만 건너뛰고 등록은 그대로 합니다.")
            # 4.8.0: 저장소별 서버 개념 목록 확인(30분 보관)과 재전송 대기열 처리를 백그라운드로(켠 경우에만)
            try:
                self._concept_start_sync()
            except Exception:  # noqa: BLE001 - 연동 시작 실패가 앱을 막지 않게
                app_logger.warning("개념 분류 연동 시작 실패")
            # 설정 화면이 열려 있으면 상태 박스를 새로 그린다(Tk 메인 스레드에서, 창이 닫혔으면 무시)
            self.root.after(0, self._refresh_concept_box_if_open)

        self._run_in_worker(self.root, lambda: vision_models.concept_check(settings, allow), done)

    def _refresh_concept_box_if_open(self):
        """4.7.0 QA L5: 열려 있는 설정 화면의 온톨로지 사용 상태 박스를 갱신한다. 창이 없거나 닫혔으면 아무것도 안 함.
        4.7.1: 메인 화면 온톨로지 사용 줄도 함께 갱신한다. 4.8.4: 서버 개념 기능(온톨로지) 줄도 보관 값으로 다시 그린다(네트워크 없음)."""
        self._refresh_concept_main_status()
        self._render_server_concept_status()
        widgets = self.__dict__.get("concept_widgets")
        refresh = widgets.get("refresh") if isinstance(widgets, dict) else None
        if refresh is None:
            return
        try:
            if widgets["frame"].winfo_exists():
                refresh()
        except tk.TclError:  # 창(또는 루트)이 이미 닫힘
            pass

    def _concept_host(self):
        """4.8.0: 연동 작업(concept_sync)이 쓰는 접근 함수들. 켠 경우에만 부른다(concept_sync를 import함)."""
        import concept_sync  # 켠 사용자만(지연 import)
        state = self._concept_state()

        def refresh():
            try:
                self.root.after(0, self._refresh_concept_box_if_open)
            except Exception:  # noqa: BLE001 - 창이 닫힘
                pass

        return concept_sync.Host(
            enabled=lambda: vision_models.concept_enabled(register.CONFIG),
            settings=lambda: register.image_model_settings(vision_models.ROLE_CONCEPT),
            allow_external=lambda: vision_models.concept_allow_external(register.CONFIG),
            threshold=lambda: vision_models.concept_threshold(register.CONFIG),
            get_check=lambda: state["check"],
            set_check=lambda check: state.__setitem__("check", check),
            busy=lambda: bool(self.__dict__.get("_registration_running")),  # 등록 중에는 분류 멈춤
            log=self.log,
            refresh=refresh,
        )

    @staticmethod
    def _concept_configured_stores() -> list[str]:
        """주소가 설정된 저장소(store 값). 키·주소는 돌려주지 않는다."""
        pairs = (("mine", register.MCP_URL), ("shared", register.MCP_URL_SHARED),
                 ("proposal", register.MCP_URL_PROPOSAL))
        return [store for store, url in pairs if not register._is_placeholder_url(url or "")]

    def _concept_start_sync(self):
        """4.8.0: 켠 경우에만 저장소별 어휘 확인·대기열 재전송을 백그라운드로 시작(꺼져 있으면 아무것도 안 함)."""
        if not vision_models.concept_enabled(register.CONFIG):
            return
        import concept_sync  # 켠 사용자만(지연 import)
        concept_sync.get_manager().start_background(self._concept_host(), self._concept_configured_stores())

    def _concept_after_registration(self, run_report: dict, aborted: bool, chunks: dict | None = None):
        """4.7.0/4.8.0: 파일 등록이 끝난 뒤(등록 작업 스레드). 꺼져 있으면 바로 끝(개념 모듈 import·네트워크 없음).
        켜져 있으면 등록에 성공한 파일의 텍스트 청크(chunks = register.CONCEPT_CHUNK_SINK로 모은 것)를 백그라운드 분류에
        넘긴다(concept_sync - 바로 돌아오므로 등록 시간은 그대로). 점검 전·재점검 필요·점검 실패면 분류하지 않고
        '건너뜀'으로 기록만 한다. 어느 경우에도 등록 결과에는 영향 없음."""
        if not vision_models.concept_enabled(register.CONFIG):
            return
        import concept_extract  # 켠 사용자만(지연 import)
        status, ok_count = source_trash.summarize_run(run_report or {}, register.classify_outcome)
        if aborted or not ok_count:
            return
        ok_states = (source_trash.FILE_OK, source_trash.FILE_KEEP_ORIGINAL)
        # 결과 키는 source_trash가 경로를 정규화한 값(normcase+abspath) - 같은 규칙으로 원래 파일 이름을 찾는다
        ok_paths = [p for p in (run_report.get("files") or []) if status.get(source_trash._key(p)) in ok_states]
        names = [Path(p).name for p in ok_paths]
        # 4.8.5: 등록 시작 때의 LLM 연결 확인이 아직 진행 중이면 잠깐 기다린다(이 작업 스레드에서만). 연결되지 않았으면 그
        # 결과가 아래 점검 결과가 되어 '점검 실패'로 건너뜀 - LLM을 부르지 않는다.
        self._concept_wait_start_check()
        # 점검 결과가 지금 저장된 설정에 대한 것이 아니면(점검 뒤 설정·키 변경) '재점검 필요'로 건너뜀
        saved_sig = vision_models.concept_signature(register.image_model_settings(vision_models.ROLE_CONCEPT),
                                                    vision_models.concept_allow_external(register.CONFIG))
        reason = concept_extract.skip_reason(self._concept_state()["check"], None, saved_sig)
        if reason == concept_extract.REASON_NO_VOCAB:
            reason = ""  # 점검은 통과 - 서버 개념 목록은 저장소별로 백그라운드에서 확인
        if reason:
            if names:
                concept_extract.SKIPPED.add_many(names, reason)
                self.log(f"[개념 분류] 건너뜀: {reason} (등록한 파일 {len(names)}개 - 등록은 정상 완료, "
                         "설정 > 온톨로지 사용 탭에서 목록 확인)")
            return
        jobs = self._concept_jobs(ok_paths, chunks or {})
        if jobs:
            import concept_sync  # 켠 사용자만(지연 import)
            concept_sync.get_manager().submit(jobs, self._concept_host())

    @staticmethod
    def _concept_jobs(ok_paths, chunks: dict) -> list:
        """등록에 성공한 파일의 (저장소, source)별 청크 -> concept_sync.Job 목록(그림만 있는 파일 등은 없음)."""
        import concept_sync
        truncated = chunks.get("_truncated") or set()
        by_source = {register.normalize_source(str(p)): Path(p).name for p in ok_paths}
        jobs = []
        for key, chunk_map in chunks.items():
            if not (isinstance(key, tuple) and len(key) == 2) or not chunk_map:
                continue
            store_tool, source = key
            store = concept_sync.store_for_tool(store_tool)
            if store is None or source not in by_source:
                continue
            jobs.append(concept_sync.Job(store, source, by_source[source], dict(chunk_map), key in truncated))
        return jobs

    def _build_concept_section(self, parent, win):
        role = vision_models.ROLE_CONCEPT
        saved = register.image_model_settings(role)
        keys = list(vision_models.CONCEPT_PROVIDER_KEYS)
        labels = [vision_models.provider_label(k) for k in keys]
        frame = tk.LabelFrame(parent, text="온톨로지 사용 (문서 조각을 회사 개념 목록으로 분류 - 기본 사용 안 함)",
                              font=(KOREAN_FONT, 10, "bold"), padx=10, pady=6)
        frame.pack(fill="x", padx=(0, 10), pady=(4, 8))

        def wrap_label(label, minimum=200):
            """폭에 맞춰 줄바꿈(글자 잘림 방지). pack(fill="x")로 둔 라벨에만 쓴다 - 받은 폭이 부모 폭으로 정해져
            줄바꿈 폭을 바꿔도 배치가 되풀이되지 않는다. 2px 이하 차이는 무시. 처음에는 600px로 줄바꿈해 두어
            긴 글이 한 줄 폭으로 창을 넓혔다가 조금씩 줄어드는 일(배치 반복)을 막는다."""
            label.config(wraplength=600)

            def on_configure(e, lb=label):
                value = max(e.width - 8, minimum)
                if abs(int(lb.cget("wraplength") or 0) - value) > 2:
                    lb.config(wraplength=value)

            label.bind("<Configure>", on_configure)
            return label

        wrap_label(tk.Label(
            frame, anchor="w", justify="left", fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9),
            text="등록이 끝난 문서 조각을 LLM이 읽고 서버가 정한 회사 개념 목록 안에서 골라 표시하는 기능입니다(검색 "
                 "보강용). 기본은 '사용 안 함'이며, 켜지 않으면 점검·LLM 호출·서버 요청을 전혀 하지 않습니다. 켜도 "
                 "등록 자체는 그대로이고, 점검에 실패하거나 서버(게이트웨이)가 구버전이거나 그 저장소에 개념 기능이 꺼져 "
                 "있으면 개념 분류만 건너뜁니다. 개인 저장소 문서는 외부 LLM 주소로 보내지 않습니다.")).pack(fill="x", pady=(0, 4))

        # 상태 박스: 왼쪽 색 띠 + 연한 배경 + 기호·글자(색 없이도 구분되게)
        box = tk.Frame(frame, bg=ui_theme.NEUTRAL_SOFT)
        box.pack(fill="x", pady=(0, 6))
        stripe = tk.Frame(box, width=4, bg=ui_theme.SUBTEXT)
        stripe.pack(side="left", fill="y")
        box_inner = tk.Frame(box, bg=ui_theme.NEUTRAL_SOFT)
        box_inner.pack(side="left", fill="both", expand=True, padx=8, pady=6)
        head_label = wrap_label(tk.Label(box_inner, anchor="w", justify="left", bg=ui_theme.NEUTRAL_SOFT,
                                         font=(KOREAN_FONT, 10, "bold")))
        head_label.pack(fill="x")
        body_label = wrap_label(tk.Label(box_inner, anchor="w", justify="left", bg=ui_theme.NEUTRAL_SOFT,
                                         fg=ui_theme.TEXT, font=(KOREAN_FONT, 9)))
        body_label.pack(fill="x")

        # 4.8.5: [켜기] 바로 위 - LLM 서버가 필요하다는 안내(켜는 순서 안내는 탭 머리말에 있어 여기서는 반복하지 않음)
        llm_notice = wrap_label(tk.Label(frame, text="ⓘ " + self.CONCEPT_LLM_REQUIRED_NOTICE, anchor="w",
                                         justify="left", fg=ui_theme.TEXT, font=(KOREAN_FONT, 9)))
        llm_notice.pack(fill="x", pady=(0, 4))

        toggle_row = tk.Frame(frame)
        toggle_row.pack(anchor="w", pady=(0, 6))
        enable_btn = ui_theme.make_button(toggle_row, "켜기", None, kind="primary")
        enable_btn.pack(side="left")
        disable_btn = ui_theme.make_button(toggle_row, "끄기", None)
        disable_btn.pack(side="left", padx=(6, 0))
        toggle_note = tk.Label(toggle_row, text="", anchor="w", fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9))
        toggle_note.pack(side="left", padx=(8, 0))

        fields = tk.Frame(frame)
        fields.pack(fill="x")
        fields.columnconfigure(1, weight=1)
        tk.Label(fields, text="프로그램:", anchor="w").grid(row=0, column=0, sticky="w", pady=2)
        provider_var = tk.StringVar(value=vision_models.provider_label(saved.provider))
        provider_box = ttk.Combobox(fields, textvariable=provider_var, values=labels, state="readonly", width=28)
        provider_box.grid(row=0, column=1, sticky="w", pady=2)

        tk.Label(fields, text="서버 주소:", anchor="w").grid(row=1, column=0, sticky="w", pady=2)
        url_entry = tk.Entry(fields)
        url_entry.grid(row=1, column=1, sticky="ew", pady=2)
        default_btn = ui_theme.make_button(fields, "기본값", None)
        default_btn.grid(row=1, column=2, sticky="w", padx=(6, 0))

        tk.Label(fields, text="모델:", anchor="w").grid(row=2, column=0, sticky="w", pady=2)
        model_var = tk.StringVar(value=saved.model)
        model_box = ttk.Combobox(fields, textvariable=model_var, values=[], width=30)
        model_box.grid(row=2, column=1, sticky="ew", pady=2)
        refresh_btn = ui_theme.make_button(fields, "설치 목록 불러오기", None)
        refresh_btn.grid(row=2, column=2, sticky="w", padx=(6, 0))

        tk.Label(fields, text="API 키(선택):", anchor="w").grid(row=3, column=0, sticky="w", pady=2)
        key_entry = tk.Entry(fields, show="*")
        key_entry.grid(row=3, column=1, sticky="ew", pady=2)

        scope_label = wrap_label(tk.Label(frame, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9, "bold")),
                                 minimum=150)
        scope_label.pack(fill="x")
        wrap_label(tk.Label(frame, text=vision_models.CONCEPT_KEY_NOTICE, anchor="w", justify="left",
                            fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9))).pack(fill="x")

        transfer_note = wrap_label(tk.Label(frame, text="⚠ " + vision_models.CONCEPT_TRANSFER_NOTICE, anchor="w",
                                            justify="left", fg=ui_theme.WARNING, font=(KOREAN_FONT, 9)))
        transfer_note.pack(fill="x", pady=(6, 2))
        allow_var = tk.BooleanVar(value=vision_models.concept_allow_external(register.CONFIG))
        allow_check = tk.Checkbutton(frame, text="외부 주소로 문서 내용 전송 허용 (기본 꺼짐, https만)",
                                     variable=allow_var)
        allow_check.pack(anchor="w")

        thr_row = tk.Frame(frame)
        thr_row.pack(anchor="w", pady=(4, 0))
        tk.Label(thr_row, text="신뢰도 기준(0~1, 이보다 낮은 개념은 버림):").pack(side="left")
        threshold_entry = tk.Entry(thr_row, width=6, justify="right")
        threshold_entry.insert(0, f"{vision_models.concept_threshold(register.CONFIG):g}")
        threshold_entry.pack(side="left", padx=(6, 0))

        btn_row = tk.Frame(frame)
        btn_row.pack(anchor="w", pady=(6, 2))
        check_btn = ui_theme.make_button(btn_row, "점검", None, kind="primary")
        check_btn.pack(side="left")
        trial_btn = ui_theme.make_button(btn_row, "시험 추출", None)
        trial_btn.pack(side="left", padx=(6, 0))
        save_btn = ui_theme.make_button(btn_row, "저장", None)
        save_btn.pack(side="left", padx=(6, 0))
        _add_tooltip(trial_btn, "프로그램에 들어 있는 짧은 시험 문장 하나로 추출해 봅니다. 실제 문서는 보내지 않습니다.")

        hint_label = wrap_label(tk.Label(frame, text="", anchor="w", justify="left", fg=ui_theme.TEXT,
                                         font=(KOREAN_FONT, 9)))
        hint_label.pack(fill="x")
        copy_btn = ui_theme.make_button(frame, "명령 복사", None)
        skipped_label = wrap_label(tk.Label(frame, text="", anchor="w", justify="left", fg=ui_theme.SUBTEXT,
                                            font=(KOREAN_FONT, 9)))
        skipped_label.pack(fill="x", pady=(4, 0))
        skipped_clear_btn = ui_theme.make_button(frame, "건너뛴 문서 목록 비우기", None)

        app_state = self._concept_state()
        local = {"provider": saved.provider, "busy": False, "trial": None, "last": None, "seq": 0}
        w = {"frame": frame, "box": box, "stripe": stripe, "head_label": head_label, "body_label": body_label,
             "enable_btn": enable_btn, "disable_btn": disable_btn, "provider_var": provider_var,
             "provider_box": provider_box, "url_entry": url_entry, "scope_label": scope_label,
             "model_var": model_var, "model_box": model_box, "key_entry": key_entry, "allow_var": allow_var,
             "threshold_entry": threshold_entry, "check_btn": check_btn, "trial_btn": trial_btn,
             "save_btn": save_btn, "hint_label": hint_label, "skipped_label": skipped_label, "state": local,
             "transfer_note": transfer_note, "llm_notice": llm_notice}
        self.concept_widgets = w

        def current_provider() -> str:
            label = provider_var.get()
            for k in keys:
                if vision_models.provider_label(k) == label:
                    return k
            return keys[0]

        def set_entry(entry, value):
            entry.config(state="normal")
            entry.delete(0, "end")
            entry.insert(0, value)

        def form_settings() -> vision_models.RoleSettings:
            provider = current_provider()
            return vision_models.RoleSettings(role, provider, vision_models.normalize_base_url(provider, url_entry.get()),
                                              model_var.get().strip(),
                                              "" if provider == "ollama" else key_entry.get())

        def saved_settings() -> vision_models.RoleSettings:
            return register.image_model_settings(role)

        def show_scope():
            url = url_entry.get().strip()
            scope = vision_models.host_scope(url)
            text = "범위: " + vision_models.CONCEPT_SCOPE_LABELS.get(scope, "외부")
            color = {vision_models.SCOPE_LOCAL: ui_theme.SUCCESS,
                     vision_models.SCOPE_PRIVATE: ui_theme.WARNING}.get(scope, ui_theme.DANGER)
            blocked = vision_models.concept_blocked_reason(url) if url else ""
            if blocked:
                text, color = "✗ " + blocked, ui_theme.DANGER
            elif scope == vision_models.SCOPE_PUBLIC:
                text += " (전송 허용을 켜야 쓰고, https만)"
            scope_label.config(text=text, fg=color)

        def current_check():
            """화면에 보일 점검 결과: 시험 추출/점검 결과 중 지금 입력값과 같은 설정에 대한 것만."""
            sig = vision_models.concept_signature(form_settings(), allow_var.get())
            for check in (local["last"], app_state["check"]):
                if check is not None and check.signature == sig:
                    return check
            return None

        def refresh_box(step: str = ""):
            if not frame.winfo_exists():
                return
            enabled = vision_models.concept_enabled(register.CONFIG)
            kind, lines = vision_models.concept_status_view(
                enabled=enabled, settings=form_settings(), check=current_check(),
                checking=local["busy"] or app_state["checking"], step=step)
            stripe_color, soft = self._CONCEPT_BOX_COLORS[kind]
            for widget in (box, box_inner, head_label, body_label):
                widget.config(bg=soft)
            stripe.config(bg=stripe_color)
            head_label.config(text=lines[0], fg=stripe_color)
            sync_lines = self._concept_sync_status()[1] if enabled else []  # 4.8.0: 서버 연동 상태
            body_label.config(text="\n".join(lines[1:] + sync_lines))
            toggle_note.config(text="현재: 사용 중" if enabled else "현재: 사용 안 함")
            disable_btn.config(state="normal" if enabled else "disabled")
            enable_btn.config(state="normal" if (not enabled and can_enable()) else "disabled")
            show_skipped()
            self._refresh_concept_main_status()  # 4.7.1: 점검 결과·켜기/끄기·저장이 메인 줄에도 보이게

        def can_enable() -> bool:
            """켜기: 저장된 설정으로 [시험 추출]을 통과했고 화면 입력이 저장값과 같을 때만."""
            trial = local["trial"]
            if trial is None or not trial.usable:
                return False
            saved_sig = vision_models.concept_signature(saved_settings(),
                                                        vision_models.concept_allow_external(register.CONFIG))
            form_sig = vision_models.concept_signature(form_settings(), allow_var.get())
            return trial.signature == saved_sig == form_sig

        def show_skipped():
            module = sys.modules.get("concept_extract")  # 켜지 않았으면 import하지 않는다
            items = module.SKIPPED.items() if module is not None else []
            if not items:
                skipped_label.config(text="")
                skipped_clear_btn.pack_forget()
                return
            names = ", ".join(item.name for item in items[-5:])
            more = f" 외 {len(items) - 5}개" if len(items) > 5 else ""
            skipped_label.config(text=f"개념 분류를 건너뛴 문서 {len(items)}개: {names}{more}\n"
                                      f"사유(마지막): {items[-1].reason}")
            skipped_clear_btn.pack(anchor="w", pady=(2, 0), after=skipped_label)

        def clear_skipped():
            module = sys.modules.get("concept_extract")
            if module is not None:
                module.SKIPPED.clear()
            show_skipped()

        def show_hint(check):
            text, cmd = "", ""
            if check is not None and check.headline == "모델 없음":
                cmd = vision_models.model_pull_command(current_provider(), model_var.get())
            if check is not None and check.kind == vision_models.STATUS_FAIL and check.headline.startswith("LLM 서버"):
                p = vision_models.PROVIDERS.get(current_provider())
                if p is not None and p.download_url:
                    text = "설치가 안 되어 있으면: " + p.download_url
            hint_label.config(text=text)
            if cmd:
                copy_btn.config(text=f"복사: {cmd}",
                                command=lambda: self._copy_to_clipboard(copy_btn, cmd, f"복사: {cmd}"))
                copy_btn.pack(anchor="w", pady=(2, 0), after=hint_label)
            else:
                copy_btn.pack_forget()

        def show_fields(provider: str, initial: bool = False):
            same = provider == saved.provider
            set_entry(url_entry, saved.url if same else vision_models.default_url(provider))
            if not initial:
                model_var.set(saved.model if same else "")
            model_box.config(values=[])
            key_ok = provider != "ollama"
            set_entry(key_entry, saved.api_key if (same and key_ok) else "")
            key_entry.config(state="normal" if key_ok else "disabled")
            default_btn.config(state="normal" if vision_models.default_url(provider) else "disabled")
            local["provider"] = provider
            on_change()

        def on_change(*_args):
            local["seq"] += 1  # 진행 중인 점검 결과는 화면에 덮어쓰지 않게(설정이 바뀜)
            show_scope()
            hint_label.config(text="")
            copy_btn.pack_forget()
            refresh_box()

        def run(trial: bool):
            if local["busy"]:
                return
            settings = form_settings()
            allow = allow_var.get() is True
            if trial:
                # [시험 추출]: 짧은 고정 문장을 보낸다(실제 문서 아님). 이 PC가 아닌 주소면 한 번 확인.
                if vision_models.is_external(settings.url) and not messagebox.askyesno(
                        "온톨로지 사용 시험", "이 PC가 아닌 LLM 서버로 프로그램에 들어 있는 시험 문장 1개를 보냅니다"
                                       "(실제 문서는 보내지 않음). 계속할까요?",
                        icon="warning", default="no", parent=win):
                    return
                threshold = vision_models.concept_threshold(register.CONFIG)

                def job():
                    import concept_extract  # [시험 추출]을 눌렀을 때만
                    return concept_extract.trial_extract(settings, allow, threshold=threshold)
            else:
                def job():
                    return vision_models.concept_check(settings, allow)
            local["busy"] = True
            seq = local["seq"]
            for b in (check_btn, trial_btn, refresh_btn):
                b.config(state="disabled")
            refresh_box("시험 추출" if trial else "서버 연결·모델 확인")
            self._run_in_worker(win, job, lambda result: done(seq, trial, result))

        def done(seq, trial, result):
            if not frame.winfo_exists():
                return
            local["busy"] = False
            for b in (check_btn, trial_btn, refresh_btn):
                b.config(state="normal")
            if isinstance(result, BaseException):
                result = vision_models.ConceptCheck(vision_models.STATUS_FAIL, "점검 실패",
                                                    f"점검 중 오류({type(result).__name__})", time.time(),
                                                    signature=vision_models.concept_signature(
                                                        form_settings(), allow_var.get()))
            if seq == local["seq"]:
                local["last"] = result
                if trial:
                    local["trial"] = result
                if result.signature == vision_models.concept_signature(
                        saved_settings(), vision_models.concept_allow_external(register.CONFIG)):
                    app_state["check"] = result  # 저장된 설정의 결과만 등록 후 판단에 쓴다
                if result.models:
                    model_box.config(values=result.models)
                show_hint(result)
            refresh_box()

        def save():
            provider = current_provider()
            url = vision_models.normalize_base_url(provider, url_entry.get())
            valid, reason = vision_models.validate_concept_url(url)
            if not valid:
                messagebox.showwarning("저장하지 않음", reason, parent=win)
                return
            try:
                threshold = float(threshold_entry.get().strip())
            except ValueError:
                threshold = -1.0
            if not (0.0 <= threshold <= 1.0):
                messagebox.showwarning("저장하지 않음", "신뢰도 기준은 0~1 사이 숫자로 입력하세요.", parent=win)
                return
            old = saved_settings()
            # '외부 전송 허용'을 새로 켜는 저장도 확인창을 띄운다(QA L6)
            newly_allowed = allow_var.get() is True and not vision_models.concept_allow_external(register.CONFIG)
            unchanged = provider == old.provider and url == old.url and not newly_allowed
            warning = vision_models.concept_save_warning(url)
            if warning and not unchanged and not messagebox.askyesno(
                    "LLM 서버로 문서 본문 전송", warning, icon="warning", default="no", parent=win):
                return
            ok, msg = register.save_concept_settings(provider, url, model_var.get(), key_entry.get(),
                                                     allow_var.get() is True, threshold)
            if msg:
                messagebox.showwarning("저장하지 않음", msg, parent=win)
                return
            saved.provider, saved.url, saved.model = provider, url, model_var.get().strip()
            saved.api_key = "" if provider == "ollama" else key_entry.get()
            app_state["check"] = None  # 설정이 바뀌었을 수 있어 등록 후 판단용 점검 결과는 초기화(재점검 필요)
            # 4.8.0(보안 S-M1): 진행 중인 백그라운드 분류도 멈춘다 - 남은 조각을 예전 설정(LLM 주소·외부 허용)으로 보내지
            # 않게. 아직 분류하지 않은 파일은 '재점검 필요'로 남긴다(연동 모듈이 불려 있을 때만, import 없음).
            self._concept_stop_current(recheck=True)
            self._log_config_saved(f"온톨로지 사용({vision_models.provider_label(provider)}"
                                   + (f" / {saved.model}" if saved.model else "") + ")", ok)
            refresh_box()

        def enable():
            if not can_enable():
                messagebox.showinfo("온톨로지 사용 켜기", "먼저 [저장]한 설정으로 [시험 추출]을 통과해야 켤 수 있습니다.",
                                    parent=win)
                return
            ok = register.set_concept_enabled(True)
            app_state["check"] = local["trial"]
            local["last"] = local["trial"]
            self._log_config_saved("온톨로지 사용 켬", ok)
            try:
                self._concept_start_sync()  # 4.8.0: 저장소별 서버 개념 목록 확인·대기열 재전송(백그라운드)
            except Exception:  # noqa: BLE001
                app_logger.warning("개념 분류 연동 시작 실패")
            refresh_box()

        def disable():
            ok = register.set_concept_enabled(False)
            self._log_config_saved("온톨로지 사용 끔", ok)
            self._concept_stop_current()  # 4.8.0: 진행 중인 분류는 다음 확인 지점에서 멈춤(대기열은 유지)
            refresh_box()

        provider_box.bind("<<ComboboxSelected>>", lambda e: show_fields(current_provider()))
        default_btn.config(command=lambda: (set_entry(url_entry, vision_models.default_url(current_provider())),
                                            on_change()))
        url_entry.bind("<KeyRelease>", on_change)
        url_entry.bind("<FocusOut>", on_change)  # 마우스로 붙여 넣은 경우
        key_entry.bind("<KeyRelease>", on_change)
        model_var.trace_add("write", on_change)
        allow_var.trace_add("write", on_change)
        check_btn.config(command=lambda: run(False))
        refresh_btn.config(command=lambda: run(False))
        trial_btn.config(command=lambda: run(True))
        save_btn.config(command=save)
        enable_btn.config(command=enable)
        disable_btn.config(command=disable)
        skipped_clear_btn.config(command=clear_skipped)
        w["refresh"] = refresh_box  # 시작 점검이 끝나면 _refresh_concept_box_if_open이 부른다
        show_fields(saved.provider, initial=True)

    def _run_in_worker(self, win, job, on_done):
        """job()을 작업 스레드에서 돌리고, 결과(또는 예외)를 Tk 메인 스레드에서 on_done(result)으로 넘긴다."""
        result_q: queue.Queue = queue.Queue()

        def worker():
            try:
                result_q.put(job())
            except BaseException as e:  # noqa: BLE001 - 결과로 넘겨 화면에 표시
                result_q.put(e)

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                result = result_q.get_nowait()
            except queue.Empty:
                if win.winfo_exists():
                    win.after(100, poll)
                return
            on_done(result)

        win.after(100, poll)

    def _copy_to_clipboard(self, button, value: str, label: str):
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        button.config(text="복사됨!")
        self.root.after(1500, lambda: button.winfo_exists() and button.config(text=label))

    # 4.3.0: 도움말 > 이미지 처리 모델 연결 방법. 링크·명령·포트는 2026-12-12 공식 문서/winget으로 확인한 것만 적고,
    # 확인하지 못한 내용(LM Studio/Jan 화면 메뉴 이름, 모델별 한글 품질 등)은 "확인 필요"로 표시한다.
    _MODEL_GUIDE_PROGRAMS = (
        ("tesseract", "Tesseract (글자 읽기 기본)", [
            ("설치 파일(UB Mannheim 빌드)", "https://github.com/UB-Mannheim/tesseract/wiki"),
        ], "winget install --id UB-Mannheim.TesseractOCR -e", [
            "설치 중 'Additional language data(download)'에서 Korean을 체크해야 한글을 읽습니다.",
            "기본 위치는 C:\\Program Files\\Tesseract-OCR\\tesseract.exe 입니다. 다른 곳에 설치했으면 [설정...] > "
            "'이미지 처리 모델' > 글자 읽기에서 Tesseract 경로를 적고 저장합니다.",
            "서버가 없어서 켤 필요가 없습니다. [연결 시험]은 설치 여부와 한국어 데이터를 확인합니다.",
        ]),
        ("ollama", "Ollama (그림 설명 기본)", [
            ("내려받기", "https://ollama.com/download"),
            ("모델 목록", "https://ollama.com/library"),
        ], "winget install --id Ollama.Ollama -e", [
            "설치하면 보통 자동으로 켜집니다(작업 표시줄 알림 영역의 Ollama 아이콘). 꺼져 있으면 명령 프롬프트에서 "
            "ollama serve 를 실행합니다.",
            "기본 주소: http://localhost:11434",
            "모델 받기: 명령 프롬프트에서 ollama pull moondream  (설정 화면에서 모델이 없을 때 [명령 복사]로 복사)",
        ]),
        ("lmstudio", "LM Studio", [
            ("내려받기", "https://lmstudio.ai/download"),
            ("서버(OpenAI 호환) 안내", "https://lmstudio.ai/docs/developer/openai-compat"),
            ("명령줄 도구 lms 안내", "https://lmstudio.ai/docs/cli"),
        ], "winget install --id ElementLabs.LMStudio -e", [
            "LM Studio에서 비전(이미지 입력) 모델을 검색해 내려받습니다. 화면 메뉴 이름은 버전에 따라 다를 수 있습니다"
            "(확인 필요).",
            "서버 켜기: LM Studio의 Developer 화면에서 서버를 시작하거나, 명령 프롬프트에서 lms server start",
            "기본 주소: http://localhost:1234/v1",
            "모델 목록에는 서버가 볼 수 있는 모델만 나옵니다. 안 보이면 모델을 먼저 불러오거나(lms load) 서버 설정의 "
            "JIT(필요할 때 불러오기)를 켭니다.",
            "서버 설정에서 인증(API Token)을 켰다면 그 토큰을 API 키 칸에 넣습니다(기본은 꺼져 있음).",
        ]),
        ("jan", "Jan", [
            ("내려받기", "https://jan.ai/download"),
            ("Local API Server 안내", "https://docs.jan.ai/desktop/api-server"),
        ], "winget install --id Jan.Jan -e", [
            "Jan에서 모델을 내려받습니다(llama.cpp 모델). 이미지 입력이 되는 비전 모델이어야 합니다 - 모델별 지원 "
            "여부는 확인 필요.",
            "서버 켜기: Jan 설정 > Local API Server에서 서버를 시작하고 Server Status가 실행 중인지 봅니다.",
            "기본 주소: http://127.0.0.1:1337/v1  (API 접두사를 바꿨다면 그에 맞게)",
            "API Key를 설정했다면 그 값을 API 키 칸에 넣습니다(설정 안 했으면 비워 둠).",
        ]),
        ("llamacpp", "llama.cpp (llama-server)", [
            ("내려받기(릴리스)", "https://github.com/ggml-org/llama.cpp/releases"),
            ("llama-server 안내", "https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md"),
            ("비전(멀티모달) 모델 목록", "https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md"),
        ], "winget install --id ggml.llamacpp -e", [
            "비전 모델로 서버 켜기(처음 실행 때 모델을 내려받음): llama-server -hf ggml-org/gemma-3-4b-it-GGUF --port 8080",
            "기본 주소(위 명령 기준): http://127.0.0.1:8080/v1  - 위 명령처럼 --port 8080으로 지정해 실행합니다. "
            "실행 창에 나오는 주소·포트와 설정을 맞추세요.",
            "llama-server는 켤 때 지정한 모델 하나만 씁니다. 모델 칸을 비워 두면 그 모델을 씁니다.",
        ]),
    )

    def _build_link_row(self, parent, win, label: str, url: str) -> tk.Frame:
        row = tk.Frame(parent, bg="white")
        tk.Label(row, text=label + ": ", bg="white", font=(KOREAN_FONT, 9, "bold")).pack(side="left")
        tk.Label(row, text=url, bg="white", fg=ui_theme.ACCENT, font=(MONO_FONT, 9)).pack(side="left")
        ui_theme.make_button(row, "열기", lambda: webbrowser.open(url)).pack(side="left", padx=(8, 0))
        copy_btn = ui_theme.make_button(row, "복사", None)
        copy_btn.config(command=lambda: self._copy_to_clipboard(copy_btn, url, "복사"))
        copy_btn.pack(side="left", padx=(4, 0))
        return row

    def _build_copy_command_row(self, parent, command: str) -> tk.Frame:
        row = tk.Frame(parent, bg="white")
        tk.Label(row, text=command, bg="#f2f4f6", font=(MONO_FONT, 9)).pack(side="left")
        btn = ui_theme.make_button(row, "명령 복사", None)
        btn.config(command=lambda: self._copy_to_clipboard(btn, command, "명령 복사"))
        btn.pack(side="left", padx=(8, 0))
        return row

    def _show_model_connect_guide(self):
        g = self._open_guide_window("이미지 처리 모델 연결 방법",
                                    "글자 읽기(OCR)·그림 설명에 쓸 프로그램을 설치하고 연결합니다")
        win, put, picture, window = g["win"], g["put"], g["picture"], g["window"]
        text = g["text"]

        put("'이미지 처리(추출/OCR/캡션)'를 켜고 등록하면 문서 속 그림마다 두 가지 일을 합니다.\n")
        put("• 글자 읽기(OCR): 그림 속 글자를 글로 옮깁니다. 기본은 Tesseract입니다.\n", "bullet")
        put("• 그림 설명(캡션): 그림이 무엇을 뜻하는지 설명합니다. 기본은 Ollama입니다.\n", "bullet")
        put("두 가지 모두 Tesseract(글자 읽기만)·Ollama·LM Studio·Jan·llama.cpp 중에서 따로 고를 수 있습니다. 아무것도 "
            "바꾸지 않으면 4.2.0과 똑같이 동작합니다.\n")
        put("서버 주소는 이 PC(localhost)뿐 아니라 사내·인터넷 주소도 쓸 수 있습니다. 이 PC가 아닌 주소를 고르면 문서 속 "
            "그림이 그 서버로 전송되므로, 저장할 때 확인창이 뜨고 설정 화면·진행 로그에 '(외부 전송)'으로 표시됩니다. "
            "회사 밖 서버로 보내도 되는 문서인지 먼저 확인하세요.\n", "warn")
        put("※ 그림은 설명용 그림으로, 실제 화면과 조금 다를 수 있습니다.\n", "note")

        put("전체 순서\n", "h2")
        picture("model_01_flow.png")
        for line in (
            "① 프로그램 설치 → ② 모델 받기 → ③ 서버 켜기 → ④ [설정...] > '이미지 처리 모델'에서 프로그램·주소·모델 "
            "고르기 → ⑤ [연결 시험] → ⑥ [저장]\n",
            "⑦ 파일을 등록하면 '진행 · 결과'의 진행 상태 로그 맨 앞에 쓰는 모델과 상태가 나옵니다.\n",
        ):
            put(line, "step")

        put("모델 설치 확인\n", "h2")
        put("설정 화면에서 프로그램이나 모델을 바꾸면(직접 입력 포함) 모델 칸 아래에 '✓ 설치됨' / '✗ 미설치' / "
            "'! 확인 실패'(프로그램이 꺼져 있음 등)가 바로 표시됩니다. Ollama 그림 설명은 번역 모델도 함께 확인합니다. "
            "미설치면 받는 방법(Ollama는 ollama pull 명령과 [복사])이 나옵니다. 모델을 자동으로 내려받지는 않습니다. "
            "저장하지 않은 외부 주소는 [연결 시험]을 눌러야 확인합니다.\n")

        put("설정 화면에서 고르고 시험하기\n", "h2")
        picture("model_02_settings.png")
        for line in (
            "① 프로그램: 목록에서 고릅니다. 서버 주소는 프로그램별 기본값이 들어갑니다([기본값]으로 되돌림).\n",
            "② [설치 목록 불러오기]: 그 프로그램에 설치된 모델 목록을 불러와 [모델]에서 고를 수 있게 합니다.\n",
            "③ [연결 시험]: '프로그램 실행 중/꺼짐', '모델 설치됨/없음/확인 불가'를 보여 줍니다. 없으면 받는 방법을 "
            "안내하고, Ollama는 받기 명령을 [명령 복사]로 복사할 수 있습니다.\n",
            "④ [저장]: 다음 그림부터 바로 적용됩니다(다시 시작할 필요 없음). 이 PC가 아닌 주소면 전송 대상과 함께 확인창이 "
            "뜹니다(기본 '아니요'). http 주소는 암호화되지 않으니(API 키 포함) 인터넷 주소는 https를 쓰세요.\n",
            "연결 시험·설치 목록 불러오기는 이미지를 보내지 않고 모델 목록만 묻습니다.\n",
        ):
            put(line, "step")
        put("등록할 때 진행 상태 로그\n", "h3")
        picture("model_03_log.png")
        put("그림마다 '이미지 추출: … (OCR 몇 자, 캡션 성공, 번역 성공)' 아래에 만들어진 설명 전체가 '설명(원문):'(영문)과 "
            "'설명(한글):'(번역, 번역을 켰을 때)로 나옵니다. 긴 설명은 잘리지 않게 여러 줄로 나뉘고 이어지는 줄은 '|'로 "
            "시작합니다. 설명은 이 목록에만 보이고 로그 파일(app.log)에는 남지 않습니다.\n", "note")
        put("글자 읽기에 비전 모델을 골랐는데 실패하면 Tesseract로 대신 읽고 로그에 '→ Tesseract로 대체'와 그림별 "
            "'(Tesseract 대체)'가 나옵니다. 그림 설명 프로그램이 꺼져 있으면 그림 설명 없이 계속 등록합니다.\n", "note")

        put("프로그램별 설치·연결\n", "h2")
        for _key, title, links, winget_cmd, notes in self._MODEL_GUIDE_PROGRAMS:
            put(title + "\n", "h3")
            box = tk.Frame(text, bg="white")
            for label, url in links:
                self._build_link_row(box, win, label, url).pack(anchor="w", pady=1)
            tk.Label(box, text="Windows 명령으로 설치(winget, 2026-12-12 확인):", bg="white",
                     font=(KOREAN_FONT, 9)).pack(anchor="w", pady=(4, 0))
            self._build_copy_command_row(box, winget_cmd).pack(anchor="w")
            window(box)
            for line in notes:
                put("• " + line + "\n", "bullet")

        put("추천 비전 모델과 받는 법\n", "h2")
        put("크기는 Ollama 모델 페이지(2026-12-12)에 나온 내려받기 크기입니다. 한글 글자 읽기·설명 품질은 이 프로그램에서 "
            "검증하지 않았습니다 - 쓰기 전에 몇 개 문서로 시험해 보세요(확인 필요).\n", "note")
        for name, size, desc in (
            ("moondream", "1.7GB", "가볍고 빠름(기본값). 영어 설명 위주"),
            ("gemma3 (4b)", "3.4GB", "이미지 입력 지원"),
            ("qwen2.5vl (3b / 7b)", "3.2GB / 6.0GB", "이미지 입력 지원"),
            ("llava (7b)", "4.7GB", "이미지 입력 지원"),
            ("llama3.2-vision (11b)", "7.8GB", "Meta Llama 비전 모델. 메모리가 넉넉한 PC용"),
        ):
            put(f"• {name}  -  {size}  -  {desc}\n", "bullet")
        put("Ollama에서 받기(예):\n")
        for cmd in ("ollama pull moondream", "ollama pull qwen2.5vl:3b", "ollama pull llama3.2-vision"):
            window(self._build_copy_command_row(text, cmd))
        put("llama.cpp는 위 '비전(멀티모달) 모델 목록'의 -hf 이름을 씁니다(예: ggml-org/gemma-3-4b-it-GGUF, "
            "ggml-org/Qwen2.5-VL-3B-Instruct-GGUF). 그 목록의 Llama 계열 비전 모델은 Llama 4 Scout(매우 큼)이며, "
            "Llama 3.2 Vision은 목록에 없습니다. LM Studio·Jan은 각 프로그램의 모델 검색에서 비전 모델을 고릅니다"
            "(확인 필요).\n", "bullet")

        put("PC 사양 안내\n", "h2")
        for line in (
            "• 모델 파일 크기보다 메모리(RAM, 그래픽 카드가 있으면 그 메모리)가 넉넉해야 합니다. 대략 모델 크기 + 몇 GB를 "
            "여유로 잡으세요(어림값, PC마다 다름).\n",
            "• 그래픽 카드(GPU)가 없으면 CPU로 처리해 그림 한 장에 수십 초 이상 걸릴 수 있습니다. 그림이 많은 문서는 "
            "가벼운 모델(moondream, 3b/4b급)부터 시험하세요.\n",
            "• 디스크: 모델 크기만큼 여유 공간이 필요합니다.\n",
        ):
            put(line, "bullet")

        put("온톨로지 사용 (4.7.0, 4.8.0에서 '개념 추출'에서 이름 변경, 기본 사용 안 함)\n", "h2")
        put("[설정...] > '온톨로지 사용' 탭('이미지 처리 모델' 탭 바로 오른쪽, 4.7.1부터 별도 탭)은 등록이 끝난 문서 조각을 "
            "LLM이 읽고 회사 개념 목록 안에서 골라 표시하는 기능입니다. 기본은 '사용 안 함'이며, 켜지 않으면 점검·LLM "
            "호출·서버 요청을 전혀 하지 않아 지금과 똑같이 동작합니다(메인 화면 '서버 개념 기능(온톨로지)' 상태 확인은 별개, 아래 참고).\n")
        put("켜면 문서 조각의 본문(글자 내용)이 설정한 LLM 서버로 전송됩니다. 기본 주소는 이 PC(Ollama, "
            "http://localhost:11434)입니다. 외부(인터넷·이름 주소)는 '외부 주소로 문서 내용 전송 허용'을 켠 경우에만 "
            "https로 씁니다. 링크 로컬·클라우드 메타데이터(169.254.x.x 등)·0.0.0.0·멀티캐스트 주소는 쓸 수 없습니다.\n",
            "warn")
        for line in (
            "① 프로그램·주소·모델 고르기 → ② [저장] → ③ [점검](서버 실행·모델 설치 확인, 문서는 보내지 않음) → "
            "④ [시험 추출](프로그램에 들어 있는 짧은 시험 문장 하나만 보냄) → ⑤ 통과하면 [켜기]\n",
            "한 번 [저장]한 설정과 [켜기]/[끄기] 상태는 config.json에 저장돼 프로그램을 다시 실행해도 유지됩니다(다시 켤 "
            "필요 없음). 켜 둔 경우 시작 10초 뒤 자동으로 한 번 점검합니다.\n",
            "LLM 서버 필요(4.8.5): 온톨로지 사용에는 LLM 서버가 있어야 합니다. 이 PC에 Ollama나 LM Studio 같은 LLM "
            "프로그램을 설치해 실행해 두세요(이 PC 권장, 사내 LLM 서버도 쓸 수 있습니다). 켜 둔 동안에는 파일 등록을 시작할 "
            "때마다 LLM 서버 연결을 한 번 확인합니다(모델 목록만 묻고 문서는 보내지 않으며, 등록은 기다리지 않고 바로 "
            "시작). 연결되지 않으면 메인 화면 위쪽 상태 표시 아래에 노랑 '⚠ LLM 연결 안 됨 – 이번 등록은 개념 분류를 "
            "건너뜁니다'와 진행 로그 한 줄이 나오고, 그 등록의 파일은 LLM을 부르지 않고 '점검 실패'로 건너뜁니다. 설정은 "
            "자동으로 끄지 않으므로 LLM을 다시 켜면 다음 등록 시작 때(또는 이 탭의 [점검]) 경고가 사라지고 다시 분류합니다. "
            "텍스트 붙여넣기 등록은 분류 대상이 아니라 확인하지 않습니다.\n",
            "메인 화면 키 상태 다음의 '온톨로지 사용:'에서 사용 여부와 연결 상태(색·기호·엔진·모델)를 바로 볼 수 있고, "
            "마우스를 올리면 뜻·사유·마지막 점검 시각·해결 방법이 설명으로 뜹니다. 그 줄을 누르면 이 탭이 열립니다.\n",
            "그 다음 '서버 개념 기능(온톨로지):'(4.8.4)은 이 PC 설정과 별개로, 체크한 저장소에 서버(관리자)가 개념 기능을 "
            "적용해 두었는지(초록 사용 중 / 회색 사용 안 함 / 노랑 확인 불가 / 회색 서버 설정 필요)를 보여 줍니다. '사용 안 "
            "함'인 저장소는 분류 결과를 보내도 서버에서 쓰이지 않으니 관리자에게 적용을 요청하세요. 온톨로지 사용을 꺼 둬도 "
            "표시되며, 프로그램 시작·저장소 체크 변경·등록 시작 때만 서버에 묻습니다(30분 보관, 문서는 보내지 않음).\n",
            "그 옆의 '내 개인 저장소에 개념 기능 사용' 체크(4.9.0, 서버 4.28.3 이상)는 서버가 내 개인 저장소에 개념 기능을 "
            "쓸지 내가 직접 정하는 것으로, 이 탭의 온톨로지 사용(이 PC의 LLM 분류)과는 별개입니다. 켜면 이후 새로 등록하는 "
            "문서부터 적용되며, 관리자 지정 저장소는 끌 수 없습니다(체크가 켜진 채 '관리자 지정').\n",
            "상태 박스: 초록 ✓ 정상 / 주황 ! 주의(모델 없음·외부 주소 허용 필요) / 빨강 ✗ 실패(서버 꺼짐·인증 실패·"
            "쓸 수 없는 주소) / 회색 – 사용 안 함·점검 전 / 파랑 … 점검 중. 엔진·범위(이 PC/사내/외부)·모델·마지막 "
            "점검 시각·사유를 함께 보여 주며 API 키와 문서 내용은 표시하지 않습니다.\n",
            "API 키는 config.json에 평문으로 저장됩니다. 점검에 실패하면 개념 분류만 건너뛰고 등록은 그대로 합니다.\n",
            "서버 연동(4.8.0): 켠 경우 등록이 끝난 뒤 백그라운드에서 저장소별 서버 개념 목록(30분 동안 다시 묻지 않음)으로 "
            "문서 조각을 분류해 서버에 표시합니다. 등록 시간은 그대로이고, 등록 중에는 분류를 잠시 멈춥니다. 파일당 앞 "
            "300조각까지, 그림 조각은 분류하지 않습니다. 파일 등록만 대상이며, 텍스트 붙여넣기 등록은 온톨로지 사용 "
            "대상이 아닙니다.\n",
            "분류 도중에 이 탭에서 설정을 [저장]하거나 [끄기]를 누르면 진행 중인 분류를 바로 멈춥니다. 저장한 설정이 "
            "점검한 설정과 다르면 남은 조각은 LLM으로 보내지 않고 '재점검 필요'로 남깁니다.\n",
            "서버가 구버전(개념 기능 없음)이거나 그 저장소에 개념 기능이 꺼져 있으면, 또는 LLM이 꺼져 있으면 분류만 "
            "건너뛰고 등록은 그대로 합니다(건너뛴 파일은 온톨로지 사용 탭에 목록 표시, 이 목록은 프로그램을 닫으면 지워짐).\n",
            "개인 저장소 문서는 외부(인터넷·이름 주소) LLM으로 보내지 않습니다(이 PC·사내 주소만). 개인 저장소에는 새 개념 "
            "후보도 보내지 않습니다.\n",
            "서버가 바쁘거나 잠시 연결되지 않으면 결과를 재전송 대기열(설정 파일과 같은 폴더의 concept_queue.json)에 두었다가 "
            "나중에 다시 보냅니다(프로그램을 다시 실행해도 이어서). 형식 오류·권한 없음 등 다시 보내도 안 되는 경우는 버리고 "
            "사유만 상태 박스에 보입니다. 저장소 주소(키)를 바꾸면 예전 주소로 보내려던 대기 항목은 버립니다. 서버 개념 "
            "목록이 바뀌면 '재분류 가능 N개 파일'로 알려 줍니다(자동으로 다시 분류하지는 않음 - 다시 등록하면 새 목록으로 "
            "분류).\n",
            "같은 파일(concept_queue.json)에는 '재분류 가능' 판단을 위해 분류한 파일의 경로와 사용한 개념 목록 판이 최대 "
            "90일 동안 남습니다(문서 본문은 넣지 않음). 프로그램을 제거할 때 '설정과 데이터도 함께 삭제'를 고르면 함께 "
            "지워집니다.\n",
        ):
            put(line, "step")

        put("자주 나는 문제\n", "h2")
        for title, body in (
            ("'프로그램 꺼짐'", "프로그램(서버)을 켜고, 설정의 주소·포트가 프로그램에 표시된 것과 같은지 보세요. llama-server는 "
             "실행 창의 주소를, LM Studio·Jan은 서버 화면의 주소를 확인합니다."),
            ("'모델 없음'", "모델을 받거나(Ollama: ollama pull <모델>) [설치 목록 불러오기]로 설치된 모델을 고르세요. "
             "LM Studio는 모델을 불러오거나 JIT를 켜야 목록에 보일 수 있습니다."),
            ("'모델 확인 불가' / 인증 필요(401·403)", "서버에 API 키(토큰)를 켰다면 API 키 칸에 넣으세요."),
            ("다른 PC(사내·인터넷) 서버에 연결이 안 됨", "이 프로그램은 보안을 위해 Windows·환경 변수의 프록시 설정을 쓰지 "
             "않고 서버에 직접 연결합니다. 프록시를 거쳐야만 인터넷에 나가는 회사망에서는 인터넷 주소의 모델 서버에 연결되지 "
             "않을 수 있습니다 - 사내 서버나 이 PC의 프로그램을 쓰거나 담당자에게 문의하세요. 서버 쪽 방화벽·접속 허용 주소"
             "(예: Ollama는 기본으로 이 PC에서만 접속을 받음)도 확인하세요."),
            ("'(외부 전송)' 표시", "그림이 이 PC 밖 서버로 전송된다는 뜻입니다. 원하지 않으면 설정에서 이 PC 주소"
             "(localhost)로 바꾸세요. "
             "회사 밖 서버로 보내도 되는 문서인지는 담당자에게 확인하세요."),
            ("그림 설명·글자가 비어 있음", "비전(이미지 입력) 모델이 아니거나 llama-server를 비전 모델 없이 켠 경우입니다. "
             "비전 모델로 다시 켜세요."),
            ("너무 느림", "가벼운 모델로 바꾸거나, '이미지 처리'를 끄고 등록하세요. [업로드 중지]는 그림 사이에서 멈춥니다"
             "(그림 하나를 처리하는 중이면 그 그림이 끝난 뒤 멈춤)."),
        ):
            put("• " + title + "\n", "h3")
            put(body + "\n", "bullet")
        btn_box = tk.Frame(text, bg="white")
        ui_theme.make_button(btn_box, "설정 열기 (이미지 처리 모델)", self._open_image_model_settings,
                             kind="primary").pack(side="left")
        ui_theme.make_button(btn_box, "설정 열기 (온톨로지 사용)", self._open_concept_settings,
                             kind="ghost").pack(side="left", padx=(6, 0))
        window(btn_box)
        g["finish"]()

    def _open_image_model_settings(self):
        self.open_settings_dialog(initial_tab=self._SETTINGS_TAB_IMAGE)

    def _open_concept_settings(self):
        self.open_settings_dialog(initial_tab=self._SETTINGS_TAB_CONCEPT)

    # ------------------------------------------------------------------
    # 4.3.0: 설정 창·메인 화면 "연결 확인" (확인 중… / ✓ 연결 정상 / ✗ 연결 실패: 원인 / 미설정)
    # 통신은 작업 스레드(타임아웃 6초), 결과는 Tk 메인 스레드에서만 반영하고, 창이 닫혔으면 버린다. 같은 값으로
    # 다시 시도하지 않고(계정 잠금 방지 - 값의 해시만 기억), 비밀번호 칸은 칸을 벗어날 때만 시도한다. 저장 동작은
    # 그대로(확인이 실패해도 저장됨). 화면·로그에 키·비밀번호 원문을 쓰지 않는다.
    # ------------------------------------------------------------------
    @staticmethod
    def _values_signature(values) -> str:
        import hashlib
        return hashlib.sha256("\x1f".join(str(v) for v in values).encode("utf-8")).hexdigest()

    def _make_check_labels(self, parent, padx=(10, 10)):
        label = tk.Label(parent, text="", anchor="w", justify="left", font=(KOREAN_FONT, 9, "bold"), wraplength=560)
        label.pack(fill="x", padx=padx, pady=(0, 0))
        note = tk.Label(parent, text="", anchor="w", justify="left", font=(KOREAN_FONT, 8), fg="#b26a00",
                        wraplength=560)
        note.pack(fill="x", padx=padx, pady=(0, 2))
        return label, note

    @staticmethod
    def _show_check_result(label, note, result, prefix=""):
        if not label.winfo_exists():
            return
        if isinstance(result, BaseException):
            result = connection_checks.CheckResult(connection_checks.FAIL, f"확인 중 오류({type(result).__name__})")
        label.config(text=prefix + result.display(), fg=connection_checks.COLORS.get(result.state, "#888888"))
        if note is not None and note.winfo_exists():
            note.config(text=result.note)

    def _start_check(self, win, label, note, job, sig_key=None, values=None, force=False, prefix="",
                     on_done=None):
        """job()을 작업 스레드에서 실행해 label에 결과 표시. sig_key/values: 같은 값이면(force가 아니면) 다시 시도하지 않고
        지난 결과를 그대로 보여 준다."""
        store = self.__dict__.setdefault("_check_memory", {})
        sig = self._values_signature(values) if values is not None else None
        waiters = self.__dict__.setdefault("_check_waiters", {})
        if sig_key is not None and not force:
            last = store.get(sig_key)
            if last is not None and last[0] == sig:
                if last[1] is not None:
                    self._show_check_result(label, note, last[1], prefix)
                    if on_done is not None:
                        on_done(last[1])
                else:  # 같은 값으로 확인 중 - 새로 시도하지 않고 끝나면 이 표시에도 결과를 넣는다
                    label.config(text=prefix + connection_checks.CHECKING_TEXT, fg="#888888")
                    waiters.setdefault((sig_key, sig), []).append((label, note, prefix, on_done))
                return False
        if sig_key is not None:
            store[sig_key] = (sig, None)
        label.config(text=prefix + connection_checks.CHECKING_TEXT, fg="#888888")
        if note is not None:
            note.config(text="")

        def done(result):
            if sig_key is not None and store.get(sig_key, (None,))[0] == sig and \
                    not isinstance(result, BaseException):
                store[sig_key] = (sig, result)
            for w_label, w_note, w_prefix, w_done in [(label, note, prefix, on_done)] + \
                    waiters.pop((sig_key, sig), []):
                self._show_check_result(w_label, w_note, result, w_prefix)
                if w_done is not None:
                    try:
                        w_done(result)
                    except tk.TclError:
                        pass
        self._run_in_worker(win, job, done)
        return True

    def _bind_auto_check(self, win, idle_entries, focus_entries, trigger):
        """입력을 마치고 칸을 벗어나거나(focus_entries 전부), 약 1초 멈췄을 때(idle_entries만 - 비밀번호 칸 제외) trigger()."""
        pending = {"id": None}

        def schedule(_e=None):
            if pending["id"] is not None:
                try:
                    win.after_cancel(pending["id"])
                except tk.TclError:
                    pass
            pending["id"] = win.after(1000, fire)

        def fire(_e=None):
            pending["id"] = None
            if win.winfo_exists():
                trigger()

        for entry in idle_entries:
            entry.bind("<KeyRelease>", schedule, add="+")
        for entry in focus_entries:
            entry.bind("<FocusOut>", fire, add="+")

    @staticmethod
    def _qdrant_result(r: dict) -> "connection_checks.CheckResult":
        cc = connection_checks
        if r.get("ok"):
            return cc.CheckResult(cc.OK, "")
        state, short = r.get("state"), r.get("short") or ""
        if state == "not_set":
            return cc.CheckResult(cc.NOT_SET, "키 없음 - 설정 안 함" if short == "미설정" else "미설정")
        if state == "auth":
            return cc.CheckResult(cc.FAIL, "인증 실패(키 오류 - 재발급이 필요할 수 있음)")
        if state == "addr":
            return cc.CheckResult(cc.FAIL, "주소 오류(HTTP 404 - 주소를 확인하세요)")
        return cc.CheckResult(cc.FAIL, "서버 연결 실패(서버 응답 없음·서버 오류 - 사내망/VPN 확인 후 잠시 뒤 다시)")

    def _check_qdrant_entries(self, win, rows, force=False):
        for key, entry, label, note in rows:
            if not entry.winfo_exists():
                continue
            url = _entry_real_value(entry)
            self._start_check(win, label, note, lambda u=url: self._qdrant_result(register.check_key_status(u)),
                              sig_key=f"qdrant:{key}", values=[url], force=force)

    def _wiki_cfg_from_entries(self, site_entry, path_entry, user_entry, pw_entry) -> dict:
        host, path, _moved, err = wiki_upload.resolve_site_and_path(site_entry.get(), path_entry.get())
        return {"wiki_site_url": host if not err else "", "wiki_path": path,
                "wiki_username": user_entry.get().strip(), "wiki_password": pw_entry.get()}

    def _wiki_check_job(self, cfg):
        return lambda: wiki_upload.check_wiki_login(cfg)

    def _wiki_signature_values(self, cfg):
        return [cfg.get("wiki_site_url"), cfg.get("wiki_path"), cfg.get("wiki_username"), cfg.get("wiki_password")]

    def _check_wiki_main_status(self, force=False):
        """메인 화면 위키 카드 2개(위키 문서 등록 / URL 목록으로 위키 등록)의 연결 상태 - 같은 결과를 공유."""
        labels = [lbl for lbl in getattr(self, "wiki_status_labels", []) if lbl.winfo_exists()]
        if not labels:
            return
        cfg = wiki_upload.get_wiki_config()
        if wiki_upload.wiki_credentials_missing(cfg):
            for lbl in labels:
                lbl.config(text="위키: 미설정 ([설정...] > 위키(문서등록)에서 계정 입력)", fg="#888888")
            return
        first, rest = labels[0], labels[1:]

        def mirror(result):
            for lbl in rest:
                self._show_check_result(lbl, None, result, prefix="위키: ")
        for lbl in rest:
            lbl.config(text="위키: " + connection_checks.CHECKING_TEXT, fg="#888888")
        self._start_check(self.root, first, None, self._wiki_check_job(cfg), sig_key="wiki",
                          values=self._wiki_signature_values(cfg), force=force, prefix="위키: ", on_done=mirror)

    # --- 4.3.0: 위키 계정 한 곳 입력(Claude 데스크톱 mediawiki 블록과 공유) ---
    @staticmethod
    def _claude_wiki_account() -> dict:
        try:
            return mcp_config_helper.mediawiki_account()
        except Exception:
            return {"url": "", "username": "", "password": ""}

    @staticmethod
    def _mediawiki_values_from_wiki() -> dict | None:
        cfg = wiki_upload.get_wiki_config()
        if wiki_upload.wiki_credentials_missing(cfg):
            return None
        return {"MEDIAWIKI_URL": wiki_upload.wiki_api_url(cfg), "MEDIAWIKI_USERNAME": cfg["wiki_username"],
                "MEDIAWIKI_PASSWORD": cfg["wiki_password"]}

    def _mediawiki_shared_text(self) -> str:
        values = self._mediawiki_values_from_wiki()
        base = "위키(문서등록) 탭의 계정을 함께 씁니다(여기서는 입력하지 않음)."
        if values is None:
            return base + "\n현재: 미설정 - [위키(문서등록)] 탭에서 주소·계정을 저장하세요."
        return base + f"\n주소: {values['MEDIAWIKI_URL']}\n계정: {values['MEDIAWIKI_USERNAME']}"

    def _decide_claude_wiki_sync(self, win, host, path, username, password) -> str:
        """저장 전에 Claude 설정 반영 방법을 정한다: "write"(이 계정으로 Claude도 갱신) / "use_claude"(Claude 쪽 계정을 씀) /
        "keep"(Claude 설정은 그대로). 양쪽에 서로 다른 계정이 이미 있으면 묻는다(기본: 변경 안 함)."""
        claude = self._claude_wiki_account()
        if not (claude["username"] and claude["password"]):
            return "write"
        api = wiki_upload.wiki_api_url({"wiki_site_url": host, "wiki_path": path})
        if (claude["username"], claude["password"], claude["url"]) == (username, password, api):
            return "write"  # 이미 같음(다시 써도 결과 같음)
        prev = wiki_upload.get_wiki_config()
        prev_set = not wiki_upload.wiki_credentials_missing(prev)
        was_in_sync = prev_set and (prev["wiki_username"], prev["wiki_password"]) == (claude["username"],
                                                                                     claude["password"])
        if not prev_set or was_in_sync:
            return "write"  # 한쪽만 있었거나, 원래 같던 계정을 이 탭에서 바꾼 경우
        answer = messagebox.askyesnocancel(
            "위키 계정이 서로 다름",
            "이 프로그램의 위키 계정과 Claude 데스크톱 설정(MediaWiki)의 계정이 서로 다릅니다.\n\n"
            f"이 화면: {username}\nClaude 설정: {claude['username']}\n\n"
            "예: 이 화면의 계정으로 Claude 설정도 바꿉니다.\n"
            "아니요: Claude 설정의 계정을 이 프로그램에도 씁니다.\n"
            "취소: Claude 설정은 바꾸지 않습니다(이 프로그램만 저장).",
            icon="warning", default="cancel", parent=win)
        return {True: "write", False: "use_claude"}.get(answer, "keep")

    def _sync_claude_wiki(self, decision, host, path, username, password, label):
        if decision != "write":
            text = "Claude 데스크톱 설정: 바꾸지 않음" if decision == "keep" else \
                "Claude 데스크톱 설정의 계정을 이 프로그램에도 저장했습니다(Claude 설정은 그대로)."
            label.config(text=text, fg=ui_theme.SUBTEXT)
            return
        api = wiki_upload.wiki_api_url({"wiki_site_url": host, "wiki_path": path})
        try:
            paths = mcp_config_helper.save_mediawiki_account(api, username, password)
        except Exception as e:  # noqa: BLE001 - 위키 설정 저장은 이미 끝남, Claude 쪽 결과만 따로 표시
            reason = "설정 파일을 읽지 못함(파일이 깨졌을 수 있음 - 건드리지 않음)" if "읽기 실패" in str(e) \
                else type(e).__name__
            label.config(text=f"Claude 데스크톱 설정: ✗ 반영 실패({reason})", fg=ui_theme.DANGER)
            self.log(f"[경고] Claude 데스크톱 설정(MediaWiki 계정) 반영 실패: {register.mask_secrets(str(e))[:200]}")
            return
        if paths is None:
            label.config(text="Claude 데스크톱 설정: 반영 안 함(이 PC에 MediaWiki MCP 실행 파일·설정이 없음)",
                         fg=ui_theme.SUBTEXT)
            return
        failed = getattr(paths, "failed", [])
        if failed:
            label.config(text=f"Claude 데스크톱 설정: 일부만 반영됨({len(paths)}곳 반영, {len(failed)}곳 실패 - 진행 로그 참고). "
                              "Claude 데스크톱 앱을 완전히 종료(트레이 포함)한 뒤 재시작해야 적용됩니다", fg=ui_theme.WARNING)
            for fpath, freason in failed:
                self.log(f"[경고] Claude 데스크톱 설정 반영 실패: {fpath} - {freason}")
        else:
            label.config(text="Claude 데스크톱 설정: ✓ 반영됨 - Claude 데스크톱 앱을 완전히 종료(트레이 포함)한 뒤 재시작해야 적용됩니다",
                         fg=ui_theme.SUCCESS)
        self.log(f"[안내] 위키 계정을 Claude 데스크톱 설정(MediaWiki)에도 반영했습니다({len(paths)}개 경로: "
                 f"{', '.join(mcp_config_helper.describe_saved_paths(paths))}).")
        self.log("[안내] " + mcp_config_helper.restart_notice())
        widgets = getattr(self, "mcp_cfg_widgets", {}).get("mediawiki")
        if widgets and widgets.get("shared_info") is not None and widgets["shared_info"].winfo_exists():
            widgets["shared_info"].config(text=self._mediawiki_shared_text())
            if widgets.get("exe_status") is not None and widgets["exe_status"].winfo_exists():
                # 4.5.0: 예전 위치에만 있던 블록이 이번 저장으로 Claude 앱이 읽는 파일에도 들어감
                text, color = self._mcp_status_text(
                    mcp_config_helper.server_config_location("mediawiki"), True, "exe")
                widgets["exe_status"].config(text=text, fg=color)

    def _mcp_check_job(self, server_key: str, values: dict, exe_path: str):
        cc = connection_checks
        if server_key == "PMS_redmine":
            return lambda: cc.check_redmine(values.get("REDMINE_BASE_URL", ""), values.get("REDMINE_API_KEY", ""))
        if server_key == "groupware":
            def job():
                r = cc.check_executable(exe_path)
                if not r.ok:
                    return r
                return cc.CheckResult(cc.INFO, "실행 파일 확인됨 · 키 확인 불가(그룹웨어 키를 안전하게 확인할 방법이 "
                                               "없어 Claude 앱에서 실제로 써 봐야 알 수 있습니다)")
            return job
        if server_key == "mediawiki":
            def job():
                r = cc.check_executable(exe_path)
                if not r.ok:
                    return r
                login = cc.check_mediawiki(values.get("MEDIAWIKI_URL", ""), values.get("MEDIAWIKI_USERNAME", ""),
                                           values.get("MEDIAWIKI_PASSWORD", ""))
                if login.state == cc.OK:
                    login.text = "실행 파일 확인됨 · 로그인 확인됨"
                elif login.state == cc.NOT_SET:
                    login.text = "실행 파일 확인됨 · " + login.text
                return login
            return job
        return lambda: cc.CheckResult(cc.NOT_SET, "")

    def _check_mcp_section(self, server_key: str, force=False):
        widgets = self.mcp_cfg_widgets.get(server_key)
        if not widgets or not widgets["check_label"].winfo_exists():
            return
        template = mcp_config_helper.SERVER_TEMPLATES[server_key]
        if server_key == "mediawiki":
            values = self._mediawiki_values_from_wiki() or {k: "" for k, *_ in template["fields"]}
            if "shared_info" in widgets:
                widgets["shared_info"].config(text=self._mediawiki_shared_text())
        else:
            values = {k: widgets["fields"][k].get().strip() for k, *_ in template["fields"]}
        exe_path = widgets["exe_entry"].get().strip() if "exe_entry" in widgets else ""
        required = [values[k] for k, *_ in template["fields"]] + ([exe_path] if "exe_entry" in widgets else [])
        if not force and not all(required):
            widgets["check_label"].config(text="필요한 칸을 모두 입력하면 연결을 확인합니다", fg="#888888")
            widgets["check_note"].config(text="")
            return
        sig_values = [server_key, exe_path] + [values[k] for k in sorted(values)]
        self._start_check(self.settings_window, widgets["check_label"], widgets["check_note"],
                          self._mcp_check_job(server_key, values, exe_path), sig_key=f"mcp:{server_key}",
                          values=sig_values, force=force, prefix="연결: ")

    @staticmethod
    def _mcp_status_text(is_saved, has_value: bool, kind: str) -> tuple[str, str]:
        """입력칸에 보이는 값이 실제로 claude_desktop_config.json에 저장된 값인지, 아니면
        자동탐지/기본값이라 아직 저장 전인지 구분해서 보여줄 (문구, 색상)을 만든다.
        명시적 사용자 요청: "(예: '자동탐지됨 - 저장 필요' / '저장됨')를 추가해".
        4.5.0: is_saved에 mcp_config_helper.server_config_location() 값도 받는다 - "legacy"(예전 위치에만 저장됨,
        새 Claude 앱은 못 읽음)는 "저장됨"으로 보이지 않게 따로 표시, "none"/"error"는 저장 안 됨으로 본다."""
        if is_saved == "legacy":
            return "예전 위치에만 저장됨 - Claude 앱이 읽는 파일에 다시 저장 필요", "#e67e22"
        if is_saved in ("none", "error"):
            is_saved = False
        if is_saved:
            return "✓ 저장됨", "#2e7d32"
        if has_value:
            label = "자동탐지됨 - 저장 필요" if kind == "exe" else "기본값 - 저장 필요"
            return label, "#e67e22"
        return "", "#888888"

    def _build_mcp_server_section(self, parent, server_key: str):
        """server_key(mcp_config_helper.SERVER_TEMPLATES의 키) 하나에 대한 입력 폼을 만든다.
        exe로 실행하는 서버(mediawiki/groupware)는 실행 파일 경로 입력칸도 함께 넣고, 흔한
        기본 경로에 있으면 자동으로 채워준다(register.py의 Tesseract/LibreOffice 자동탐지와
        동일한 패턴) - 실행 파일 자체는 이 프로그램이 만들지 않고 이미 설치돼 있다고 가정한다.
        각 입력칸 아래에는 그 값이 이미 저장된 값인지, 자동탐지/기본값이라 아직 저장 전인지
        보여주는 작은 상태 라벨을 붙인다."""
        template = mcp_config_helper.SERVER_TEMPLATES[server_key]
        existing = mcp_config_helper.get_existing_server_config(server_key)
        existing_env = existing.get("env", {})
        # 4.5.0: 블록이 Claude 앱이 읽는 파일(Claude-Data)에 있는지, 예전 위치에만 있는지
        location = mcp_config_helper.server_config_location(server_key) if existing else "none"

        box = tk.LabelFrame(parent, text=template["label"])
        box.pack(fill="x", padx=5, pady=(0, 8))

        widgets = {"fields": {}, "field_status": {}}

        if template["kind"] == "exe":
            exe_row = tk.Frame(box)
            exe_row.pack(fill="x", padx=5, pady=(0, 0))
            tk.Label(box, text="실행 파일:", anchor="w").pack(fill="x", padx=5, pady=(5, 0), before=exe_row)
            exe_entry = tk.Entry(exe_row)
            existing_exe = existing.get("command") or ""
            default_exe = existing_exe or mcp_config_helper.find_server_exe(template["exe_candidates"])
            if default_exe:
                exe_entry.insert(0, default_exe)
            exe_entry.pack(side="left", fill="x", expand=True, padx=(0, 5))
            tk.Button(
                exe_row, text="찾아보기...",
                command=lambda e=exe_entry: self._browse_mcp_exe(e),
            ).pack(side="left")
            # 라벨+입력칸+버튼만으로도 한 줄이 창 너비를 넘기기 쉬워, 상태 문구는 같은 줄이
            # 아니라 그 아래 별도 줄에 둔다(같은 줄에 넣었더니 창 오른쪽으로 잘려 보이던 문제).
            exe_status = tk.Label(box, anchor="w", font=(KOREAN_FONT, 8))
            exe_status.pack(fill="x", padx=5, pady=(0, 4))
            text, color = self._mcp_status_text(location if existing_exe else False, bool(default_exe), "exe")
            exe_status.config(text=text, fg=color)
            widgets["exe_entry"] = exe_entry
            widgets["exe_status"] = exe_status

            # 실행 파일 자체(예: mediawiki-mcp-server)의 최신 버전을 qdrant_rag 저장소
            # manifest.json과 비교해서 업데이트할 수 있는 서버만 이 UI를 보여준다 - groupware처럼
            # "최신 버전"의 출처가 없는 서버는 manifest_key가 없어 자동으로 숨겨짐.
            if template.get("manifest_key"):
                update_row = tk.Frame(box)
                update_row.pack(fill="x", padx=5, pady=(0, 4))
                update_check_btn = tk.Button(
                    update_row, text="업데이트 확인",
                    command=lambda k=server_key: self._check_mcp_server_update(k),
                )
                update_check_btn.pack(side="left")
                update_install_btn = tk.Button(
                    update_row, text="업데이트 설치",
                    command=lambda k=server_key: self._install_mcp_server_update(k),
                    state="disabled",
                )
                update_install_btn.pack(side="left", padx=(6, 0))
                update_status = tk.Label(update_row, anchor="w", font=(KOREAN_FONT, 8))
                update_status.pack(side="left", padx=(6, 0))
                widgets["update_check_btn"] = update_check_btn
                widgets["update_install_btn"] = update_install_btn
                widgets["update_status"] = update_status
                widgets["update_manifest_entry"] = None
        else:
            npx_path = mcp_config_helper.find_npx()
            note = "Node.js/npx 확인됨" if npx_path else "Node.js/npx를 찾을 수 없음 - 설치 필요 (https://nodejs.org)"
            tk.Label(box, text=note, fg="#2e7d32" if npx_path else "#c0392b", anchor="w").pack(
                fill="x", padx=5, pady=(5, 2)
            )

        if server_key == "mediawiki":
            # 4.3.0: 위키 계정은 "위키(문서등록)" 탭 한 곳에서만 입력 - 여기서는 읽기 전용으로 보여 준다(비밀번호 제외)
            info = tk.Label(box, text=self._mediawiki_shared_text(), anchor="w", justify="left", wraplength=560,
                            fg=ui_theme.SUBTEXT)
            info.pack(fill="x", padx=5, pady=(4, 2))
            widgets["shared_info"] = info
        for env_key, disp_label, is_secret, default_value in ([] if server_key == "mediawiki" else template["fields"]):
            # 4.3.0: 라벨을 입력칸 위 줄에 둬서 긴 라벨("Redmine 서버 주소", "계정 (예: User@BotName)")이 잘리지 않게
            tk.Label(box, text=f"{disp_label}:", anchor="w").pack(fill="x", padx=5, pady=(2, 0))
            row = tk.Frame(box)
            row.pack(fill="x", padx=5, pady=(0, 0))
            entry = tk.Entry(row, show="*" if is_secret else "")
            existing_value = existing_env.get(env_key) or ""
            # 이미 설정된 값이 있으면 그걸 우선하고, 없으면 사내 공통 기본 주소로 미리 채운다
            # (API 키처럼 사람마다 다른 값은 default_value가 빈 문자열이라 그냥 비워둠).
            entry.insert(0, existing_value or default_value)
            entry.pack(side="left", fill="x", expand=True, padx=(0, 5))
            if is_secret:
                show_var = tk.BooleanVar(value=False)
                tk.Checkbutton(
                    row, text="표시", variable=show_var,
                    command=lambda e=entry, v=show_var: e.config(show="" if v.get() else "*"),
                ).pack(side="left")
            widgets["fields"][env_key] = entry

            # 상태 문구도 exe와 동일하게 입력칸 줄이 아니라 그 아래 별도 줄에 둬서 창 너비를
            # 넘기지 않게 한다.
            status_label = tk.Label(box, anchor="w", font=(KOREAN_FONT, 8))
            status_label.pack(fill="x", padx=5, pady=(0, 2))
            text, color = self._mcp_status_text(location if existing_value else False,
                                                bool(existing_value or default_value), "field")
            status_label.config(text=text, fg=color)
            widgets["field_status"][env_key] = status_label

        # 4.3.0: 연결 확인 결과("저장됨" 표시와 별개)
        check_label, check_note = self._make_check_labels(box, padx=(5, 5))
        widgets["check_label"], widgets["check_note"] = check_label, check_note
        btns = tk.Frame(box)
        btns.pack(anchor="e", padx=5, pady=(2, 5))
        tk.Button(btns, text="연결 확인", command=lambda k=server_key: self._check_mcp_section(k, force=True)).pack(
            side="left")
        tk.Button(btns, text="저장", command=lambda k=server_key: self._save_mcp_server(k)).pack(
            side="left", padx=(6, 0))

        self.mcp_cfg_widgets[server_key] = widgets
        entries = list(widgets["fields"].items())
        idle = [e for k, e in entries if not any(f[0] == k and f[2] for f in template["fields"])]
        focus = [e for _k, e in entries] + ([widgets["exe_entry"]] if "exe_entry" in widgets else [])
        if "exe_entry" in widgets:
            idle.append(widgets["exe_entry"])
        self._bind_auto_check(self.settings_window, idle, focus, lambda k=server_key: self._check_mcp_section(k))
        self._check_mcp_section(server_key)  # 창을 열 때 저장된 값도 한 번 확인

    def _browse_mcp_exe(self, entry: tk.Entry):
        # macOS 실행 파일은 보통 확장자가 없어 "*.exe" 필터가 의미 없으므로, Windows에서만
        # exe 필터를 앞세우고 macOS/Linux에서는 모든 파일을 기본으로 보여준다.
        if sys.platform == "win32":
            filetypes = [("실행 파일", "*.exe"), ("모든 파일", "*.*")]
        else:
            filetypes = [("모든 파일", "*.*")]
        file = filedialog.askopenfilename(title="MCP 서버 실행 파일 선택", filetypes=filetypes)
        if file:
            entry.delete(0, "end")
            entry.insert(0, file)

    def _save_mcp_server(self, server_key: str):
        template = mcp_config_helper.SERVER_TEMPLATES[server_key]
        widgets = self.mcp_cfg_widgets[server_key]

        field_values = {}
        if server_key == "mediawiki":  # 4.3.0: 위키(문서등록) 탭의 계정을 함께 씀
            values = self._mediawiki_values_from_wiki()
            if values is None:
                messagebox.showwarning("위키 계정 필요", "먼저 [위키(문서등록)] 탭에서 위키 주소·계정·비밀번호를 저장하세요.",
                                       parent=self.root)
                return
            field_values = values
        for env_key, disp_label, _, _ in ([] if server_key == "mediawiki" else template["fields"]):
            value = widgets["fields"][env_key].get().strip()
            if not value:
                messagebox.showwarning("입력 필요", f"{disp_label} 값을 입력하세요.", parent=self.root)
                return
            field_values[env_key] = value

        exe_path = None
        if template["kind"] == "exe":
            exe_path = widgets["exe_entry"].get().strip()
            if not exe_path:
                messagebox.showwarning("입력 필요", "실행 파일 경로를 입력하거나 선택하세요.", parent=self.root)
                return
            if not Path(exe_path).exists():
                if not messagebox.askyesno(
                    "파일을 찾을 수 없음",
                    f"지정한 경로에 실행 파일이 없습니다:\n{exe_path}\n\n그래도 이 경로로 저장하시겠습니까?",
                    parent=self.root,
                ):
                    return

        try:
            saved_paths = mcp_config_helper.save_server_config(server_key, field_values, exe_path=exe_path,
                                                               merge_existing=(server_key == "mediawiki"))
        except Exception as e:
            self.log(f"[오류] {template['label']} MCP 설정 저장 실패: {e}")
            return

        # 방금 저장한 값들은 이제 "자동탐지/기본값"이 아니라 "저장된 값"이므로 상태 라벨을 갱신
        for env_key in widgets["field_status"]:
            widgets["field_status"][env_key].config(text="✓ 저장됨", fg="#2e7d32")
        if "exe_status" in widgets:
            widgets["exe_status"].config(text="✓ 저장됨", fg="#2e7d32")

        for fpath, freason in getattr(saved_paths, "failed", []):  # 4.3.0: 경로별 결과
            self.log(f"[경고] {template['label']} MCP 설정을 이 경로에는 저장하지 못했습니다: {fpath} - {freason}")
        described = mcp_config_helper.describe_saved_paths(saved_paths)
        self.log(f"[안내] {template['label']} MCP 설정을 저장했습니다 ({len(saved_paths)}개 경로: {', '.join(described)}).")
        self.log("[안내] " + mcp_config_helper.restart_notice())
        messagebox.showinfo(
            "MCP 설정 저장됨",
            f"{template['label']} 설정을 저장했습니다.\n\n저장한 파일:\n" + "\n".join(f"• {p}" for p in described)
            + "\n\n" + mcp_config_helper.restart_notice(),
            parent=self.root,
        )
        self._check_mcp_section(server_key)  # 4.3.0: 저장 직후 연결 확인(같은 값이면 지난 결과만 표시)

    def _check_mcp_server_update(self, server_key: str):
        widgets = self.mcp_cfg_widgets[server_key]
        exe_path = widgets["exe_entry"].get().strip()
        widgets["update_check_btn"].config(state="disabled")
        widgets["update_status"].config(text="확인 중...", fg="#888888")
        threading.Thread(target=self._run_check_update, args=(server_key, exe_path), daemon=True).start()

    def _run_check_update(self, server_key: str, exe_path: str):
        result = mcp_config_helper.check_for_server_update(server_key, exe_path)
        self.root.after(0, lambda: self._show_update_check_result(server_key, result))

    def _show_update_check_result(self, server_key: str, result: dict):
        widgets = self.mcp_cfg_widgets[server_key]
        widgets["update_check_btn"].config(state="normal")
        widgets["update_manifest_entry"] = result.get("manifest_entry")
        if not result["ok"]:
            widgets["update_status"].config(text=result["message"], fg="#c0392b")
            widgets["update_install_btn"].config(state="disabled")
            return
        if result["update_available"]:
            widgets["update_status"].config(text=result["message"], fg="#e67e22")
            widgets["update_install_btn"].config(state="normal")
        else:
            widgets["update_status"].config(text=result["message"], fg="#2e7d32")
            widgets["update_install_btn"].config(state="disabled")

    def _install_mcp_server_update(self, server_key: str):
        widgets = self.mcp_cfg_widgets[server_key]
        manifest_entry = widgets.get("update_manifest_entry")
        if not manifest_entry:
            return
        exe_path = widgets["exe_entry"].get().strip()
        if not exe_path:
            messagebox.showwarning("입력 필요", "실행 파일 경로를 먼저 입력하거나 선택하세요.", parent=self.root)
            return
        widgets["update_install_btn"].config(state="disabled")
        widgets["update_check_btn"].config(state="disabled")
        widgets["update_status"].config(text="다운로드 중...", fg="#888888")
        threading.Thread(
            target=self._run_install_update, args=(server_key, manifest_entry, exe_path), daemon=True
        ).start()

    def _run_install_update(self, server_key: str, manifest_entry: dict, exe_path: str):
        try:
            mcp_config_helper.download_server_update(manifest_entry, exe_path)
        except Exception as e:
            # except 블록이 끝나면 e가 지워져 lambda에서 참조하면 NameError. 4.0.3(QA m1): 다운로드 URL 등에 키가
            # 섞일 수 있어 화면(진행 로그·안내 창)에 넘기기 전에 가린다.
            err_msg = register.mask_secrets(e)
            self.root.after(0, lambda: self._show_update_install_result(server_key, False, err_msg))
            return
        self.root.after(0, lambda: self._show_update_install_result(server_key, True, ""))

    def _show_update_install_result(self, server_key: str, success: bool, error: str):
        widgets = self.mcp_cfg_widgets[server_key]
        widgets["update_check_btn"].config(state="normal")
        if success:
            widgets["update_install_btn"].config(state="disabled")
            widgets["update_status"].config(text="✓ 설치 완료 - Claude 재시작 필요", fg="#2e7d32")
            self.log(f"[안내] {mcp_config_helper.SERVER_TEMPLATES[server_key]['label']} 실행 파일을 최신 버전으로 교체했습니다.")
        else:
            widgets["update_install_btn"].config(state="normal")
            widgets["update_status"].config(text="설치 실패", fg="#c0392b")
            self.log(f"[오류] {mcp_config_helper.SERVER_TEMPLATES[server_key]['label']} 업데이트 설치 실패: {error}")

    def log(self, msg: str):
        self.msg_queue.put(msg)

    def poll_queue(self):
        # 이 메서드는 100ms마다 스스로 재예약하는 방식으로 도는데, 안에서 예외가 나서 맨 아래
        # self.root.after(100, self.poll_queue) 줄에 도달 못 하면 재예약이 끊겨서 로그/진행률
        # 표시가 그 순간부터 앱을 재시작할 때까지 영구적으로 멈춘다 (실제로 이런 사례가 있었음 -
        # progress_queue에 dict가 아닌 값이 잘못 들어와 update_progress_display가 예외를 던진
        # 경우). 그래서 본문 전체를 try/finally로 감싸서, 무슨 일이 있어도 재예약만은 반드시
        # 일어나게 한다.
        lines: list[str] = []
        events: list = []
        try:
            try:
                while True:
                    line = self.msg_queue.get_nowait()
                    # 4.0.2(QA m2): self.log()와 stdout(QueueWriter) 어느 쪽으로 들어온 문구든 화면에 넣기 직전에
                    # key= 값을 가린다(예외 메시지·URL에 키가 섞여 들어오는 경로를 한 곳에서 막음).
                    masked = register.mask_secrets(line)
                    lines.append(masked)
                    self.listbox.insert("end", masked)
                    self.listbox.see("end")
            except queue.Empty:
                pass

            # 진행률은 짧은 시간에 여러 번 들어올 수 있어 화면 숫자는 마지막 값만 반영
            # (4.2.0: 파일별 상태 추적을 위해 받은 값은 모두 송수신 추적기에 넘긴다)
            latest = None
            try:
                while True:
                    latest = self.progress_queue.get_nowait()
                    events.append(latest)
            except queue.Empty:
                pass
            if latest is not None:
                try:
                    self.update_progress_display(latest)
                except Exception:
                    pass
            # 4.2.0: 송수신 시각화 갱신(실패해도 로그/진행률 폴링은 계속)
            try:
                self._transfer_after_poll(lines, events)
            except Exception:
                app_logger.exception("송수신 표시 갱신 실패")
        finally:
            self.root.after(100, self.poll_queue)

    # ---------------- 4.2.0: 데이터 송수신 시각화 ----------------
    # 통신은 기존 작업 스레드가 그대로 하고, 여기 메서드는 모두 메인 스레드(poll_queue/after)에서만 불린다.
    # 진행률·개수는 transfer_status.TransferTracker가 실제로 받은 값으로만 계산한다(모르면 불확정 표시).
    _TRANSFER_STATUS_OPS = {
        "처리 중": (transfer_status.OP_UPLOAD, "등록", "up", ui_theme.BRAND),
        "위키 업로드 중": (transfer_status.OP_WIKI, "위키 업로드", "up", ui_theme.PURPLE),
        "URL 위키 업로드 중": (transfer_status.OP_WIKI, "URL 위키 업로드", "up", ui_theme.PURPLE),
        "삭제 중": (transfer_status.OP_DELETE, "삭제", "up", ui_theme.DANGER),
        "검색 중": (transfer_status.OP_SEARCH, "검색", "down", ui_theme.SUCCESS),
        "분류 조회 중": (transfer_status.OP_LIST, "위키 분류 조회", "down", ui_theme.SUCCESS),
    }

    # 흐름 그림의 저장소 아이콘 아래에 쓰는 이름(개인·공용·전략기획실 체크박스 순서)
    _STORE_DISPLAY_NAMES = ("개인 저장소", "공용 저장소", "전략기획실 자료저장소")

    def _checked_store_names(self) -> list[str]:
        return [name for flag, name in zip(self.current_store_flags(), self._STORE_DISPLAY_NAMES) if flag]

    def _transfer_target_text(self, op: str, title: str) -> str:
        """흐름 그림 오른쪽에 쓸 대상 이름(주소·키 없이 이름만)."""
        if op == transfer_status.OP_WIKI or "위키" in title:
            return "위키"
        if op == transfer_status.OP_UPLOAD:
            names = [label for flag, label in zip(self.current_store_flags(), ("개인", "공용", "전략기획실")) if flag]
            return "·".join(names) + " 저장소" if names else "저장소"
        target = self.single_checked_store() or self.search_target
        return f"{self._STORE_TARGET_LABELS.get(target, '')} 저장소".strip()

    def _transfer_begin_for_status(self, status_text: str):
        spec = self._TRANSFER_STATUS_OPS.get(status_text)
        if spec is None:
            return
        op, title, direction, color = spec
        target = self._transfer_target_text(op, title)
        # 벡터 저장소 등록은 체크된 저장소 이름을 아이콘 아래에 모두 적는다
        lines = self._checked_store_names() if op == transfer_status.OP_UPLOAD and target != "위키" else []
        self._transfer_begin(op, title, direction, color, target, lines)

    def _transfer_begin(self, op: str, title: str, direction: str, color: str, target: str,
                        target_lines: list[str] | None = None) -> int:
        self._transfer_token += 1
        self._transfer_finish_pending = False
        self.transfer.begin(op, time.time(), targets=target, title=title)
        self._transfer_saved_progress = None
        if op not in transfer_status.UPLOAD_OPS:
            # 조회·검색·삭제는 진행률 숫자를 쓰지 않으므로 끝나면 원래 막대 값으로 되돌린다
            self._transfer_saved_progress = (self.progress_bar["value"], self.progress_label.cget("text"))
        self._progress_indeterminate()
        self.transfer_result_label.config(text="")
        self._transfer_file_rows = []
        self.transfer_file_tree.delete(*self.transfer_file_tree.get_children())
        self.transfer_view.set_state(
            active=True, stages=list(self.transfer.stages), stage=self.transfer.current_stage_index(),
            target=target, target_lines=target_lines or [], direction=direction, color=color,
            caption=self.transfer.caption(), result=None,
        )
        self._transfer_refresh_counts()
        return self._transfer_token

    def _progress_indeterminate(self):
        if str(self.progress_bar.cget("mode")) != "indeterminate":
            self.progress_bar.config(mode="indeterminate")
            self.progress_bar.start(15)

    def _progress_determinate(self):
        if str(self.progress_bar.cget("mode")) == "indeterminate":
            self.progress_bar.stop()
            self.progress_bar.config(mode="determinate")

    def _transfer_after_poll(self, lines: list, events: list):
        tracker = self.transfer
        if tracker.active:
            changed = False
            for info in events:
                changed = tracker.on_progress(info) or changed
            for line in lines:
                changed = tracker.on_log(line) or changed
            if changed:
                self._transfer_refresh()
        if self._transfer_finish_pending and self.msg_queue.empty() and self.progress_queue.empty():
            self._transfer_finish()

    def _transfer_refresh(self):
        tracker = self.transfer
        self.transfer_view.set_state(active=tracker.active, stage=tracker.current_stage_index(),
                                     caption=tracker.caption())
        self._transfer_refresh_counts()
        rows = tracker.file_rows()[-300:]
        if rows != self._transfer_file_rows:
            tree = self.transfer_file_tree
            tree.delete(*tree.get_children())
            last = None
            for name, status in rows:
                last = tree.insert("", "end", text=name, values=(transfer_status.FILE_STATUS_LABELS[status],),
                                   tags=(status,))
            if last:
                tree.see(last)
            self._transfer_file_rows = rows

    def _transfer_refresh_counts(self):
        tracker = self.transfer
        show = tracker.op in transfer_status.UPLOAD_OPS
        counts = tracker.counts()
        for key, lbl in self.transfer_count_labels.items():
            lbl.config(text=f"● {transfer_status.FILE_STATUS_LABELS[key]} {counts.get(key, 0)}" if show else "")

    def _transfer_finish(self, token: int | None = None):
        if token is not None and token != self._transfer_token:
            return  # 그 사이 다른 작업이 시작됨
        self._transfer_finish_pending = False
        tracker = self.transfer
        if not tracker.active:
            return
        result = tracker.finish(time.time())
        self._progress_determinate()
        if self._transfer_saved_progress is not None:
            value, label = self._transfer_saved_progress
            self.progress_bar["value"] = value
            self.progress_label.config(text=label)
            self._transfer_saved_progress = None
        self._transfer_refresh()
        status = result["status"]
        color = {transfer_status.RESULT_SUCCESS: ui_theme.SUCCESS, transfer_status.RESULT_PARTIAL: ui_theme.WARNING,
                 transfer_status.RESULT_STOPPED: ui_theme.WARNING}.get(status, ui_theme.DANGER)
        summary = tracker.summary_text()
        self.transfer_result_label.config(text=summary, fg=color)
        self.transfer_view.set_state(
            active=False, stage=tracker.current_stage_index(), caption=summary.split("\n")[0],
            result=status,
        )

    def update_progress_display(self, info: dict):
        self._progress_determinate()  # 4.2.0: 실제 값이 들어왔으므로 불확정 표시를 끝낸다
        file_index, file_total = info["file_index"], info["file_total"]
        unit_index, unit_total, unit_label = info["unit_index"], info["unit_total"], info["unit_label"]

        self.file_progress_label.config(text=f"파일 {file_index}/{file_total}")
        self.unit_progress_label.config(text=f"{unit_label} {unit_index}/{unit_total}" if unit_label else "")

        unit_frac = (unit_index / unit_total) if unit_total else 1.0
        overall_frac = ((file_index - 1) + unit_frac) / file_total if file_total else 0.0
        pct = round(min(max(overall_frac, 0.0), 1.0) * 100)
        self.progress_bar["value"] = pct
        self.progress_label.config(text=f"{pct}%")

    def on_drop(self, event):
        # 드롭 콜백 안에서 확인창을 띄우면 끌어온 쪽(탐색기)이 창을 닫을 때까지 멈추므로,
        # 콜백을 먼저 끝내고 등록을 시작한다.
        paths = parse_drop_paths(event.data)
        self.root.after(50, lambda: self.start_registration(paths))
        return event.action

    def browse_files(self):
        files = filedialog.askopenfilenames(title="등록할 파일 선택")
        if files:
            self.start_registration([Path(f) for f in files])

    def browse_folder(self):
        folder = filedialog.askdirectory(title="등록할 폴더 선택")
        if folder:
            self.start_registration([Path(folder)])

    def current_store_flags(self) -> tuple[bool, bool, bool]:
        return self.personal_store_var.get(), self.shared_store_var.get(), self.proposal_store_var.get()

    _STORE_TARGET_LABELS = {"personal": "개인", "shared": "공용", "proposal": "전략기획실"}

    def single_checked_store(self) -> str | None:
        """개인/공용/전략기획실 체크박스 중 정확히 1개만 켜져 있으면 그 이름
        ("personal"/"shared"/"proposal")을 돌려주고, 0개거나 2개 이상이면 None을 돌려준다
        (명시적 사용자 요청: "체크박스는 한개만 되어 있어야 함" - 파일 단위 삭제/키워드
        검색삭제가 어느 저장소를 대상으로 할지 상단 체크박스로 정하기 때문에, 이 기능들을
        쓸 때는 등록용 다중 체크와 달리 정확히 하나만 골라야 한다)."""
        personal, shared, proposal = self.current_store_flags()
        checked = [name for name, v in (("personal", personal), ("shared", shared), ("proposal", proposal)) if v]
        return checked[0] if len(checked) == 1 else None

    def start_registration(self, paths: list[Path]):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        if not paths:
            return
        personal, shared, proposal = self.current_store_flags()
        if not personal and not shared and not proposal:
            self.log("[알림] 저장소를 하나 이상 체크하세요.")
            return
        # 4.5.0: 체크한 저장소 키가 미설정·실패면 막는다(실패는 한 번 다시 확인 후 정상이면 이어서 진행)
        if not self._ensure_checked_store_keys(lambda: self.start_registration(paths)):
            return
        personal, shared, proposal = self.current_store_flags()
        if not personal and not shared and not proposal:
            return
        doc_meta = self._confirm_doc_meta()
        if doc_meta is None:
            return
        trash_originals = self._confirm_trash_originals(paths) if self.trash_originals_var.get() else False
        if trash_originals is None:
            self.log("[알림] 등록을 취소했습니다(원본 휴지통 이동 확인에서 취소).")
            return
        self._record_doc_meta_use(doc_meta)
        # tkinter 변수는 메인 스레드에서 읽고, 백그라운드 스레드에는 순수 값만 넘긴다
        self._launch_registration(paths, self.process_images_var.get(), personal, shared, proposal, doc_meta,
                                  trash_originals)

    def _launch_registration(self, paths, process_images, personal, shared, proposal, doc_meta, trash_originals,
                             is_retry: bool = False):
        """새 파일등록 시작(일반 등록과 [실패 파일 다시 시도] 공통, 메인 스레드)."""
        self._clear_retry_state()  # 4.5.0: 새 등록이 시작되면 지난 실패 목록은 버린다
        self._main_hwnd = self._top_level_hwnd()  # 4.5.0(QA L3): 휴지통 경고 창이 메인 창 뒤에 숨지 않게
        self.trash_originals_check.config(state="disabled")  # 등록 중에는 바꾸지 못하게(끝나면 꺼진 채로 다시 켬)
        self.busy = True
        self.set_status("처리 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        self._registration_start_time = time.time()
        self._registration_running = True
        stop_event = self._new_upload_stop_event()
        self._start_ingest_status(personal, shared, proposal)
        self._tick_elapsed_time()
        threading.Thread(
            target=self.run_registration,
            args=(paths, process_images, personal, shared, proposal, doc_meta, stop_event, trash_originals, is_retry),
            daemon=True,
        ).start()

    # ------------------------------------------------------------------
    # 4.5.0: [실패 파일 다시 시도]
    # ------------------------------------------------------------------
    RETRY_BUTTON_TEXT = "실패 파일 다시 시도"

    def _top_level_hwnd(self):
        """Windows 메인 창(최상위) 핸들 - 다른 OS·실패면 None. 새 창을 만들지 않는다."""
        if sys.platform != "win32":
            return None
        try:
            import ctypes
            from ctypes import wintypes
            get_parent = ctypes.windll.user32.GetParent
            get_parent.argtypes = [wintypes.HWND]
            get_parent.restype = ctypes.c_void_p  # 64비트 핸들이 잘리지 않게(QA L-a)
            return get_parent(self.root.winfo_id()) or None
        except Exception:  # noqa: BLE001
            return None

    # 4.5.0(QA L4): busy(다른 작업 - 위키 업로드·삭제 등 포함)가 바뀔 때마다 [실패 파일 다시 시도] 상태를 맞춘다.
    @property
    def busy(self) -> bool:
        return getattr(self, "_busy", False)

    @busy.setter
    def busy(self, value: bool):
        self._busy = bool(value)
        root = getattr(self, "root", None)
        if root is not None:
            try:
                root.after(0, self._refresh_retry_button)  # 작업 스레드에서 바뀌어도 화면은 메인 스레드에서
            except (tk.TclError, RuntimeError):
                pass

    def _refresh_retry_button(self):
        """다시 시도할 파일이 있고 다른 작업 중이 아닐 때만 켠다."""
        button = getattr(self, "retry_failed_button", None)
        if button is None:
            return
        state = getattr(self, "_retry_state", None)
        try:
            if state and not self.busy:
                button.config(state="normal", text=f"{self.RETRY_BUTTON_TEXT} ({len(state['files'])})")
            elif state:
                button.config(state="disabled", text=f"{self.RETRY_BUTTON_TEXT} ({len(state['files'])})")
            else:
                button.config(state="disabled", text=self.RETRY_BUTTON_TEXT)
        except tk.TclError:
            pass

    def _clear_retry_state(self):
        self._retry_state = None
        self._refresh_retry_button()

    def _set_retry_state(self, state: dict | None, event: threading.Event | None = None):
        """등록이 끝난 뒤(메인 스레드) 다시 시도할 파일이 있으면 버튼을 켠다(busy가 풀린 뒤에만 켜짐 - busy setter가 다시
        맞춤). event = 끝난 작업의 중지 신호(세대 표시) - 그사이 새 등록이 시작됐으면(다른 신호) 무시."""
        if event is not None and event is not self._registration_stop_event:
            return
        self._retry_state = state if state and state.get("files") else None
        self._refresh_retry_button()

    def retry_failed_files(self):
        state = self._retry_state
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        if not state or not state.get("files"):
            return
        # 4.5.0(QA L4): 일반 등록과 같은 저장소 키 검사(처음 등록의 저장소 기준, 체크박스는 건드리지 않음)
        labels = [lb for flag, lb in zip(state["stores"], ("개인", "공용", "전략기획실")) if flag]
        if not self._ensure_checked_store_keys(self.retry_failed_files, labels=labels, uncheck=False):
            return
        state = self._retry_state
        if not state or self.busy:
            return
        files = [Path(f) for f in state["files"] if Path(f).exists()]
        missing = len(state["files"]) - len(files)
        if missing:
            self.log(f"[안내] 다시 시도할 파일 중 {missing}개는 원래 위치에 없어 제외합니다.")
        if not files:
            self.log("[알림] 다시 시도할 파일이 원래 위치에 없습니다.")
            self._clear_retry_state()
            return
        personal, shared, proposal = state["stores"]
        stores = [lb for flag, lb in ((personal, "개인"), (shared, "공용"), (proposal, "전략기획실")) if flag]
        self.log(f"[다시 시도] 실패한 파일 {len(files)}개를 처음과 같은 저장소({', '.join(stores)})·같은 메타정보로 "
                 f"다시 등록합니다: {source_trash._names(files, 20)}")
        if state.get("trash"):
            self.log("[다시 시도] 처음 등록 때 '등록 후 원본 휴지통 이동'을 켰으므로, 이번에 성공한 파일은 끝난 뒤 "
                     "같은 안전 규칙으로 휴지통으로 옮깁니다(시작 때 확인을 받았으므로 다시 묻지 않음).")
        self._launch_registration(files, state["process_images"], personal, shared, proposal, state["doc_meta"],
                                  bool(state.get("trash")), is_retry=True)

    @staticmethod
    def build_retry_state(paths, run_report: dict, aborted: bool, stores: tuple, doc_meta, process_images: bool,
                          trash: bool) -> tuple[dict | None, list[str]]:
        """끝난 등록 결과 -> (다시 시도 상태 또는 None, 로그 문구). 작업 스레드에서 호출(순수 함수).
        - 대상: 등록 실패 + 업로드 중지·오류 중단으로 시작 안 함(또는 시작했지만 저장된 것 없이 중지). 결정: 중지로
          처리되지 않은 파일도 "끝내지 못한 파일"이라 함께 넣는다(이미 끝난 파일은 넣지 않음 - 중복 저장 방지).
        - 제외: 완료, 빈 파일, 건너뜀(지원 안 함·이미지 처리 꺼짐), 글자를 뽑지 못함, 일부만 저장(다시 보내면 중복).
        - 세션 연결 단계에서 중단돼 파일 목록을 만들기 전이면, 놓은 항목에서 같은 기준으로 목록을 만든다."""
        report = dict(run_report or {})
        if not report.get("files") and aborted:
            report["files"] = register.collect_target_files(list(paths), verbose=False)
        status, _ok = source_trash.summarize_run(report, register.classify_outcome)
        retry, partial = source_trash.retry_candidates(report.get("files") or [], status)
        lines = []
        not_run = [f for f in retry if status.get(source_trash._key(f)) == source_trash.FILE_NOT_RUN]
        if retry:
            lines.append(f"[안내] 실패한 파일 {len(retry) - len(not_run)}개"
                         + (f", 중지·중단으로 처리하지 못한 파일 {len(not_run)}개" if not_run else "")
                         + "는 [실패 파일 다시 시도]로 같은 저장소·메타정보로 다시 등록할 수 있습니다.")
        if partial:
            lines.append(f"[안내] 일부만 저장된 파일 {len(partial)}개는 다시 보내면 중복되므로 [실패 파일 다시 시도] 대상에서 "
                         f"뺐습니다: {source_trash._names(partial, 20)} - 필요하면 '벡터저장소 파일 단위삭제' 후 다시 등록하세요.")
        if not retry:
            return None, lines
        return {"files": retry, "stores": tuple(stores), "doc_meta": doc_meta, "process_images": process_images,
                "trash": bool(trash)}, lines

    # ------------------------------------------------------------------
    # 4.5.0: 등록 후 원본 휴지통 이동
    # ------------------------------------------------------------------
    TRASH_LIST_MAX = 10

    def _confirm_trash_originals(self, paths: list[Path]):
        """시작 전 한 번 확인(표준 messagebox - 새 창·grab·focus_force 없음, macOS 포커스 문제 대응).
        True = 등록 후 휴지통 이동, False = 등록만(원본 유지), None = 등록 안 함.
        4.5.0(QA M1): 대상 확인 중 오류가 나도 등록은 막지 않는다 - 이번에는 원본을 옮기지 않고 등록만 한다."""
        try:
            return self._confirm_trash_originals_inner(paths)
        except Exception as e:  # noqa: BLE001
            app_logger.exception("원본 휴지통 이동 확인 중 오류")
            msg = (f"원본 휴지통 이동 대상을 확인하지 못했습니다({type(e).__name__}).\n\n이번 등록은 그대로 진행하지만 "
                   "원본은 휴지통으로 옮기지 않습니다.")
            self.log("[휴지통] " + msg.replace("\n\n", " "))
            try:  # 4.5.0(QA L-c): 로그만이 아니라 화면에도 알린다(표준 messagebox)
                messagebox.showwarning("원본 휴지통 이동 안 함", msg, parent=self.root)
            except Exception:  # noqa: BLE001
                pass
            return False

    def _confirm_trash_originals_inner(self, paths: list[Path]):
        protected = self._trash_protected()
        n_files = source_trash.count_files(paths)
        by_ext = source_trash.count_by_ext(paths, nonempty_only=True)  # 0바이트 파일은 옮기므로 '남길 파일'에서 뺌
        kept_by_ext = sorted(((ext, n) for ext, n in by_ext.items() if ext not in source_trash.TRASH_WHITELIST_EXTS),
                             key=lambda x: -x[1])
        n_kept = sum(n for _e, n in kept_by_ext)
        lines, refused = [], []
        for p in paths[:self.TRASH_LIST_MAX]:
            lines.append(f"• {p}")
        if len(paths) > self.TRASH_LIST_MAX:
            lines.append(f"  외 {len(paths) - self.TRASH_LIST_MAX}개")
        for p in paths:
            why = source_trash.refuse_reason(p, protected)
            if why:
                refused.append(f"• {p.name or p}: {why}")
        text = (f"등록이 끝나면 아래 원본 중 옮겨도 되는 파일만 휴지통으로 옮깁니다.\n\n대상 {len(paths)}개 항목"
                f"(파일 {n_files}개):\n" + "\n".join(lines)
                + "\n\n• 휴지통으로 옮기는 것은 다음뿐입니다: 일반 텍스트(.txt)·마크다운(.md), 그림·차트·개체가 없는 "
                  ".docx, 모든 쪽에 글자만 있는 .pdf(그림·주석·입력란·링크·첨부·암호 없음, 깨진 글자층 아님), 빈 파일(0바이트)."
                  "\n• 그 밖의 형식(.pptx·.xlsx·.hwp·.hwpx·.doc·.ppt·.html·그림 파일 등)은 등록만 하고 원본은 남깁니다."
                  "\n• 위 형식이라도 등록에 실패했거나 처리되지 않은 파일, 일부만 저장된 파일, 글자를 뽑지 못한 파일, 문자 "
                  "인코딩을 정확히 알 수 없는 파일은 남깁니다([실패 파일 다시 시도]로 성공하면 그때 같은 기준으로 옮김)."
                  "\n• 옮길 수 없는 파일이 든 폴더는 그대로 두고 옮겨도 되는 파일만 하나씩 옮깁니다. 폴더는 모든 파일을 "
                  "옮길 수 있을 때만 통째로 옮깁니다."
                  "\n• 휴지통으로 옮긴 원본은 '내 개인 저장소'의 [파일 위치]로 열 수 없습니다(휴지통에서 복원하면 다시 열림)."
                  "\n• 영구 삭제는 하지 않습니다. 휴지통을 쓸 수 없는 위치(네트워크·이동식 드라이브, 휴지통 끔, 너무 큰 항목)는 "
                  "그대로 둡니다."
                  "\n• 업로드 중지·오류 중단·하나도 등록되지 않으면 아무것도 옮기지 않습니다.")
        if n_kept:
            shown = ", ".join(f"{ext} {n}개" for ext, n in kept_by_ext[:8])
            if len(kept_by_ext) > 8:
                shown += f" 외 {len(kept_by_ext) - 8}종"
            text += f"\n\n형식 때문에 원본을 남길 파일 약 {n_kept}개: {shown}"
        if refused:
            text += "\n\n다음 항목은 옮기지 않습니다:\n" + "\n".join(refused[:self.TRASH_LIST_MAX])
            if len(refused) > self.TRASH_LIST_MAX:
                text += f"\n  외 {len(refused) - self.TRASH_LIST_MAX}개"
        text += ("\n\n예: 등록한 뒤 원본을 휴지통으로 옮김\n아니요: 등록만 하고 원본은 그대로 둠\n취소: 등록하지 않음")
        answer = messagebox.askyesnocancel("등록 후 원본 휴지통 이동", text, icon="warning", default="cancel",
                                           parent=self.root)
        if answer is None:
            return None
        if not answer:
            self.log("[안내] 이번 등록은 원본을 휴지통으로 옮기지 않습니다(확인 창에서 '아니요').")
        return bool(answer)

    @staticmethod
    def _trash_protected() -> "source_trash.Protected":
        frozen = getattr(sys, "frozen", False)
        exe_dir = None
        if frozen:
            exe = Path(sys.executable).resolve()
            exe_dir = exe.parents[2] if (exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents") \
                else exe.parent
        return source_trash.default_protected(
            app_dir=register.SCRIPT_DIR,
            data_dirs=[register.DEFAULT_INCOMING_DIR, register.IMAGES_DIR, register.EXTRACTED_TEXT_DIR],
            exe_dir=exe_dir, source_dir=None if frozen else Path(__file__).resolve().parent,
        )

    def _trash_after_run(self, paths: list[Path], run_report: dict, aborted: bool,
                         stop_event: threading.Event | None):
        """작업 스레드에서 등록이 끝난 직후 호출(아직 busy). 중지·오류 중단·성공 0개면 아무것도 옮기지 않는다."""
        stopped = bool(run_report.get("stopped")) or (stop_event is not None and stop_event.is_set())
        completed = run_report.get("completed") is True
        status, ok_count = source_trash.summarize_run(run_report, register.classify_outcome)
        skip = source_trash.decide_skip_all(stopped, aborted or not completed, ok_count,
                                            run_report.get("stores_missing") or ())
        if skip:
            self.log("[휴지통] " + skip)
            return
        self.log("[휴지통] 등록이 끝나 원본을 휴지통으로 옮깁니다...")

        def on_start(n):
            # 4.5.0(QA L3): 옮기는 동안 화면이 멈춘 것처럼 보이지 않게
            self.log(f"[휴지통] {n}개 항목을 휴지통으로 옮기는 중... (이때부터는 [업로드 중지]가 적용되지 않습니다)")
            self.root.after(0, lambda: setattr(self, "_status_base", f"휴지통 이동 중({n}개)"))

        lines = source_trash.trash_after_registration(paths, run_report.get("files") or [], status,
                                                      self._trash_protected(), hwnd=getattr(self, "_main_hwnd", None),
                                                      on_start=on_start)
        for line in lines:
            self.log(line)
        if stop_event is not None and stop_event.is_set():
            self.log("[휴지통] 휴지통 이동이 시작된 뒤 [업로드 중지]를 눌러 중지는 적용되지 않았습니다(결과는 위와 같음).")

    def _reset_trash_check(self):
        """등록 한 번이 끝나면 체크를 끄고 다시 누를 수 있게(메인 스레드)."""
        try:
            self.trash_originals_var.set(False)
            self.trash_originals_check.config(state="normal")
        except tk.TclError:
            pass

    STOP_BUTTON_TEXT = "업로드 중지"
    STOP_BUTTON_STOPPING_TEXT = "중지하는 중…"
    _STOP_CONFIRM_TEXT = (
        "업로드를 중지할까요?\n\n"
        "• 지금까지 서버에 저장된 분량(끝난 파일, 진행 중이던 파일의 앞부분)은 그대로 남습니다.\n"
        "• 이미 보낸 요청은 응답을 받은 뒤에 멈추므로 몇 초~몇십 초 걸릴 수 있습니다.\n"
        "• 끝나면 결과에 파일별로 '완료 / 일부만 저장 / 시작 안 함'이 표시됩니다."
    )

    def _new_upload_stop_event(self, concept_llm_check: bool = True) -> threading.Event:
        """업로드 시작 시 매번 새 중지 신호를 만든다(이전 작업의 늦은 중지 요청이 새 작업에 번지지 않게).
        concept_llm_check: 4.8.5 - 파일 등록이면 True(온톨로지 사용이 켜져 있을 때만 LLM 연결 확인). 텍스트 붙여넣기 등록은
        개념 분류 대상이 아니라 False."""
        self._registration_stop_event = threading.Event()
        self._registration_running = True
        self.stop_registration_button.config(state="normal", text=self.STOP_BUTTON_TEXT)
        self._clear_retry_state()  # 4.5.0: 새 등록(파일·텍스트)이 시작되면 [실패 파일 다시 시도] 초기화
        self._refresh_server_concept_status()  # 4.8.4: 등록 시작 때 한 번(30분 보관 값이 있으면 조회 없음)
        if concept_llm_check:
            try:
                self._concept_check_llm_on_start()  # 4.8.5: 켜져 있을 때만, 작업 스레드에서 한 번(바로 돌아옴)
            except Exception:  # noqa: BLE001 - 확인 실패가 등록 시작을 막지 않게
                app_logger.warning("등록 시작 LLM 연결 확인을 시작하지 못함")
        return self._registration_stop_event

    # ------------------------------------------------------------------
    # 4.10.0: 등록 진행 상태(ingest_status.py) - 등록 중에만 서버에 반영된 수를 5초마다 물어 진행 화면에 한 줄로 보인다.
    # 조회·보고는 작업 스레드(_run_in_worker) 하나에서, 화면은 1초 타이머로 메모리 값만 읽어 그린다. 구버전 서버·권한 없음·
    # 연결 실패면 줄을 보이지 않고 아무 문구도 남기지 않는다. 줄에는 숫자와 저장소 종류만 쓴다.
    # ------------------------------------------------------------------
    _INGEST_STATUS_TIP = (
        "서버가 알려 준 숫자입니다. 이 PC나 이번 등록만의 수가 아니라, 같은 키를 쓰는 모든 PC에서 최근 24시간 동안 저장된 "
        "합계입니다(서버를 다시 시작하면 0부터).\n"
        "• 서버 반영: 서버에 저장된 조각 수\n"
        "• 개념 연결: 서버가 조각을 개념과 연결한 건수. 조각 수가 아니며, 한 조각이 여러 개념에 연결되면 여러 건입니다"
        "(기록 없음 = 서버에 기록이 없음)\n"
        "• 분류 거절: 서버가 받아들이지 않은 개념 분류 결과 수\n"
        "등록하는 동안에만 5초 간격으로 확인하며, 끝난 뒤에는 마지막으로 확인한 값이 남습니다.")

    def _start_ingest_status(self, personal: bool, shared: bool, proposal: bool):
        """등록 시작 때(Tk 메인 스레드). 화면이 없거나(창 없이 만든 시험용 App) 주소가 있는 저장소가 없으면 아무것도 안 함."""
        if self.__dict__.get("ingest_status_label") is None:
            return
        configured = self._concept_configured_stores()
        checked = [s for flag, s in ((personal, "mine"), (shared, "shared"), (proposal, "proposal")) if flag]
        event = self._registration_stop_event  # 이번 등록의 표시 - 새 등록이 시작되면 다른 객체가 됨
        run = self._ingest_monitor.start(
            [s for s in checked if s in configured],
            registering=lambda: self._registration_running and self._registration_stop_event is event,
            report_values=self._ingest_report_values)
        self._ingest_run = run
        self._render_ingest_status()
        if not run.stores:
            return

        def tick():
            if self._ingest_run is run:
                self._render_ingest_status()
                if run.registering():
                    self.root.after(1000, tick)

        try:
            self._run_in_worker(self.root, lambda: self._ingest_monitor.run(run), lambda _result: tick())
            self.root.after(1000, tick)
        except Exception:  # noqa: BLE001 - 표시를 시작하지 못해도 등록은 그대로
            app_logger.warning("등록 진행 상태 확인을 시작하지 못함")

    def _ingest_report_values(self, store: str):
        """서버에 알릴 (남은 조각, 분류된 조각, 실패, LLM 정상 여부) - 작업 스레드에서 메모리 값만 읽는다. 온톨로지 사용을
        껐거나 연동 모듈이 아직 불리지 않았으면 None(보고하지 않음, import도 하지 않음)."""
        if not vision_models.concept_enabled(register.CONFIG):
            return None
        module = sys.modules.get("concept_sync")
        manager = module.peek_manager() if module is not None else None
        if manager is None:
            return None
        check = self._concept_state()["check"]
        return (*manager.progress(store), bool(check is not None and check.usable))

    def _render_ingest_status(self):
        label, run = self.ingest_status_label, self._ingest_run
        text = ingest_status.status_line(self._ingest_monitor.snapshot(), run.registering()) if run else ""
        try:
            label.config(text=text)
            if text and not label.winfo_manager():
                label.pack(side="bottom", fill="x", before=self._ingest_detail_frame)
            elif not text and label.winfo_manager():
                label.pack_forget()
        except tk.TclError:
            pass

    def _reset_stop_button(self, event: threading.Event | None = None):
        """작업 종료 후(메인 스레드) - 다음 업로드를 바로 할 수 있게 버튼을 원래대로.
        event: 끝난 작업의 중지 신호(세대 표시). 그 사이 새 업로드가 시작됐으면 새 작업의 버튼은 건드리지 않는다."""
        if event is not None and event is not self._registration_stop_event:
            return
        try:
            self.stop_registration_button.config(state="disabled", text=self.STOP_BUTTON_TEXT)
        except tk.TclError:
            pass

    def stop_registration(self):
        """'진행 · 결과' 카드의 [업로드 중지]. 확인 대화상자 → 중지 신호 → "중지하는 중…" → (작업이 멈추면)
        결과 화면. 실제로 멈추는 지점은 register.py의 "업로드 중지(협조적 취소)" 설명 참고."""
        event = self._registration_stop_event
        if not self._registration_running or event.is_set():
            return  # 업로드 중이 아니거나 이미 중지 요청함(연타 무시)
        if not messagebox.askyesno("업로드 중지", self._STOP_CONFIRM_TEXT, icon="warning", default="no",
                                   parent=self.root):
            return
        self._request_upload_stop(event)

    def _request_upload_stop(self, event: threading.Event) -> bool:
        # 확인 창을 띄운 사이에 작업이 끝났거나 새 작업이 시작됐으면(경합) 그 작업은 건드리지 않는다
        if not self._registration_running or event is not self._registration_stop_event:
            self.log("[알림] 중지하기 전에 등록이 이미 끝났습니다.")
            return False
        if event.is_set():
            return True
        self.log("[알림] 중지 요청됨 - 이미 보낸 요청의 응답을 받은 뒤 멈춥니다.")  # 작업 쪽 중지 기록보다 먼저 보이게
        event.set()
        self.transfer.stop_requested = True
        self.stop_registration_button.config(state="disabled", text=self.STOP_BUTTON_STOPPING_TEXT)
        self._status_base = "중지하는 중"
        self._transfer_refresh()
        return True

    # ------------------------------------------------------------------
    # 4.3.0: 창 크기·위치·경계 - 기본 높이 맞춤, 손잡이, 저장/복원
    # ------------------------------------------------------------------
    def _fit_default_window(self):
        """창이 뜬 뒤 실제 제목줄·메뉴줄·테두리 높이를 재서, 창 바깥(제목줄~아래 테두리)이 작업 영역에 딱 맞게 한다."""
        root = self.root
        try:
            root.update_idletasks()
            deco_top = root.winfo_rooty() - root.winfo_y()
            border = root.winfo_rootx() - root.winfo_x()
            if not (0 <= deco_top <= ui_theme.px(200) and 0 <= border <= ui_theme.px(40)):
                return  # 아직 창이 안 떴거나 값이 이상하면 처음 어림값 그대로
            w = root.winfo_width()
            _w, h, x, y = window_layout.default_geometry(self._work_area, w, deco_top, border)
            root.geometry(f"{w}x{h}+{x}+{y}")
            self._normal_geometry = (w, h, x, y)
        except tk.TclError:
            pass

    def _remember_normal_geometry(self, event=None):
        if event is not None and event.widget is not self.root:
            return
        try:
            if self.root.state() == "normal":
                self._normal_geometry = (self.root.winfo_width(), self.root.winfo_height(),
                                         self.root.winfo_x(), self.root.winfo_y())
        except tk.TclError:
            pass

    def _build_sash_grip(self, parent, paned) -> tk.Frame:
        """위/아래 경계 손잡이(점 3개, 커서 ↕). 끌면 경계(sash)가 따라 움직인다."""
        px = ui_theme.px
        grip = tk.Frame(parent, bg="#dfe5f0", height=px(14), cursor="sb_v_double_arrow")
        grip.pack_propagate(False)
        dots = tk.Canvas(grip, width=px(44), height=px(10), bg="#dfe5f0", highlightthickness=0,
                         cursor="sb_v_double_arrow")
        dots.place(relx=0.5, rely=0.5, anchor="center")
        for i in range(3):
            cx = px(8) + i * px(14)
            dots.create_oval(cx - px(3), px(2), cx + px(3), px(8), fill="#7a86a8", outline="")
        _add_tooltip(grip, "끌어서 위(입력)와 아래(진행·결과) 영역의 크기를 바꿉니다")
        drag = {"offset": 0}

        def press(event):
            try:
                drag["offset"] = event.y_root - grip.winfo_rooty() + px(8)  # 손잡이 안 누른 위치 유지(경계 두께 포함)
            except tk.TclError:
                drag["offset"] = 0

        def move(event):
            try:
                y = event.y_root - paned.winfo_rooty() - drag["offset"]
                total = paned.winfo_height()
                paned.sash_place(0, 0, min(max(y, px(110)), max(total - px(150), px(110))))
            except tk.TclError:
                pass

        for w in (grip, dots):
            w.bind("<ButtonPress-1>", press)
            w.bind("<B1-Motion>", move)
        return grip

    def _save_window_state(self):
        try:
            state = window_layout.capture_state(self.root, getattr(self, "paned", None))
            if state.get("zoomed") and getattr(self, "_normal_geometry", None):
                state["w"], state["h"], state["x"], state["y"] = self._normal_geometry
            if window_layout.parse_state(state) is None:
                return False
            return register.save_window_state(state)
        except Exception:
            app_logger.exception("창 상태 저장 실패")
            return False

    def _destroy_root(self):
        """창을 닫기 전에 크기·위치·경계를 저장한다(실패해도 닫기는 진행)."""
        self._save_window_state()
        self.root.destroy()

    def _on_close_request(self):
        """창 닫기(X). 업로드 중이면 [업로드 중지]와 같은 확인을 거쳐 중지한 뒤, 멈추면 닫는다."""
        if not self._registration_running:
            self._destroy_root()
            return
        if self._close_after_stop:
            if messagebox.askyesno(
                "강제로 닫기",
                "아직 보낸 요청의 응답을 기다리는 중입니다.\n지금 닫으면 마지막 묶음이 저장됐는지 확인할 수 "
                "없습니다. 그래도 닫을까요?", icon="warning", default="no", parent=self.root,
            ):
                self._destroy_root()
            return
        if not messagebox.askyesno(
            "업로드 중지 후 닫기", "업로드 중입니다. 중지하고 창을 닫을까요?\n\n" + self._STOP_CONFIRM_TEXT.split("\n\n", 1)[1],
            icon="warning", default="no", parent=self.root,
        ):
            return
        if not self._registration_running:
            self._destroy_root()
            return
        self._request_upload_stop(self._registration_stop_event)
        self._close_after_stop = True
        self.log("[알림] 업로드가 멈추면 창이 닫힙니다.")
        self._close_when_stopped()

    def _close_when_stopped(self):
        if self._registration_running:
            self.root.after(200, self._close_when_stopped)
        else:
            self.root.after(300, self._destroy_root)  # 작업 스레드의 마지막 화면 갱신 예약이 끝나도록 잠깐 둠

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        seconds = int(seconds)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}시간 {minutes}분 {seconds}초"
        if minutes:
            return f"{minutes}분 {seconds}초"
        return f"{seconds}초"

    def _tick_elapsed_time(self):
        """등록 진행 중 1초마다 스스로 재예약하며 경과 시간을 갱신한다. 등록이 끝나면
        (run_registration의 finally에서 self._registration_running = False로 바뀜) 다음
        틱에서 스스로 멈추고, 그 순간의 최종 값을 "완료:"로 표시한 채 남겨둔다(사용자
        요청: "등록된 자료 총 처리 시간 표시해줘")."""
        elapsed = time.time() - self._registration_start_time
        if self._registration_running:
            self.elapsed_time_label.config(text=f"처리 시간: {self._format_elapsed(elapsed)}")
            self.root.after(1000, self._tick_elapsed_time)
        else:
            self.elapsed_time_label.config(text=f"처리 시간(완료): {self._format_elapsed(elapsed)}")

    def run_registration(
        self, paths: list[Path], process_images: bool, personal: bool, shared: bool, proposal: bool,
        doc_meta: dict | None = None, stop_event: threading.Event | None = None, trash_originals: bool = False,
        is_retry: bool = False,
    ):
        """is_retry(4.5.0): [실패 파일 다시 시도]로 시작한 등록(paths = 다시 보낼 파일 목록). 동작은 같고 로그만 구분."""
        register.PROCESS_IMAGES = process_images
        if is_retry:
            self.log(f"[다시 시도] 파일 {len(paths)}개 등록 시작")
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        run_report: dict = {}
        aborted = False
        # 4.8.0: 온톨로지 사용을 켠 경우에만 저장에 성공한 텍스트 청크를 메모리에 모은다(꺼져 있으면 None - 4.7.x와 같음)
        concept_chunks = {} if vision_models.concept_enabled(register.CONFIG) else None
        sink_token = register.CONCEPT_CHUNK_SINK.set(concept_chunks)
        try:
            self.log(f"이미지 처리: {'켜짐' if process_images else '꺼짐 (텍스트만 등록)'}")
            asyncio.run(
                register.main(
                    paths, progress_callback=self.progress_queue.put,
                    personal=personal, shared=shared, proposal=proposal,
                    stop_event=stop_event, doc_meta=doc_meta, run_report=run_report,
                )
            )
        except Exception as e:
            aborted = True
            self.log(f"[오류] {register.describe_exception(e)}")
            app_logger.exception("파일등록 실패(세션 설정 등 파일 루프 바깥 단계)")
        finally:
            register.CONCEPT_CHUNK_SINK.reset(sink_token)
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            if trash_originals:
                try:
                    self._trash_after_run(paths, run_report, aborted, stop_event)
                except Exception:  # noqa: BLE001 - 등록 결과는 이미 끝남, 휴지통 단계 오류만 알림
                    app_logger.exception("원본 휴지통 이동 중 오류")
                    self.log("[휴지통] 오류로 휴지통 이동을 마치지 못했습니다(남은 원본은 그대로 있음 - 위 기록 참고).")
            try:
                self._concept_after_registration(run_report, aborted, concept_chunks)  # 꺼져 있으면 바로 끝
            except Exception as e:  # noqa: BLE001 - 개념 분류 오류는 등록 결과에 영향 없음
                # 4.8.0: 예외 문구·트레이스백에 본문·개념 이름이 섞일 수 있어 종류만 남긴다
                app_logger.warning("개념 분류 기록 중 오류(%s)", type(e).__name__)
            # 4.5.0: [실패 파일 다시 시도] 대상(실패 + 중지·중단으로 시작 안 함). 휴지통 설정도 함께 기억해, 다시 시도로
            # 성공한 파일은 그때 같은 규칙으로 옮긴다.
            retry_state = None
            try:
                retry_state, retry_lines = self.build_retry_state(
                    paths, run_report, aborted, (personal, shared, proposal), doc_meta, process_images,
                    trash_originals)
                for line in retry_lines:
                    self.log(line)
            except Exception:  # noqa: BLE001 - 다시 시도 목록을 못 만들어도 등록 결과에는 영향 없음
                app_logger.exception("실패 파일 목록 정리 중 오류")
            self.root.after(0, self._set_retry_state, retry_state, stop_event)
            self.root.after(0, self._reset_trash_check)
            self._registration_running = False  # busy보다 먼저 - 새 업로드의 값을 뒤늦게 덮지 않게
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))
            self.root.after(0, self._reset_stop_button, stop_event)

    def _paste_from_clipboard(self, widget):
        try:
            content = self.root.clipboard_get()
        except tk.TclError:
            return
        widget.insert(tk.INSERT, content)

    def start_pasted_registration(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        text = self.paste_text.get("1.0", "end").strip()
        if not text:
            self.log("[알림] 등록할 텍스트가 비어 있습니다.")
            return
        personal, shared, proposal = self.current_store_flags()
        if not personal and not shared and not proposal:
            self.log("[알림] 저장소를 하나 이상 체크하세요.")
            return
        # 4.5.0: 체크한 저장소 키가 미설정·실패면 막는다(파일등록과 같은 기준)
        if not self._ensure_checked_store_keys(self.start_pasted_registration):
            return
        personal, shared, proposal = self.current_store_flags()
        if not personal and not shared and not proposal:
            return
        title = self.paste_title_entry.get().strip()
        if not title:
            # 제목 없이 등록하면 "(직접 입력) 붙여넣은 시각" 형식으로 자동 생성되어, 나중에
            # 검색/삭제할 때 이게 무슨 내용인지 알아보기 어렵다 - 실수로 빈 채로 등록하는 것을
            # 막기 위해 확인창을 띄운다.
            proceed = messagebox.askyesno(
                "제목 없음",
                "제목을 입력하지 않으면 붙여넣은 시각으로 제목이 자동 생성됩니다\n"
                "(나중에 검색·삭제할 때 내용을 알아보기 어려울 수 있습니다).\n\n"
                "제목 없이 계속 등록하시겠습니까?",
            )
            if not proceed:
                return
        doc_meta = self._confirm_doc_meta()
        if doc_meta is None:
            return
        self.busy = True
        self.set_status("처리 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        self._record_doc_meta_use(doc_meta)
        self._registration_start_time = time.time()
        # 4.2.0: 붙여넣은 텍스트 등록도 [업로드 중지] 가능. 4.8.5: 텍스트 등록은 개념 분류 대상이 아니라 LLM 확인 안 함
        stop_event = self._new_upload_stop_event(concept_llm_check=False)
        self._start_ingest_status(personal, shared, proposal)
        self._tick_elapsed_time()
        threading.Thread(
            target=self.run_pasted_registration,
            args=(title, text, personal, shared, proposal, doc_meta, stop_event), daemon=True,
        ).start()

    def run_pasted_registration(
        self, title: str, text: str, personal: bool, shared: bool, proposal: bool,
        doc_meta: dict | None = None, stop_event: threading.Event | None = None,
    ):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            stored = asyncio.run(
                register.register_pasted_text(
                    title, text, progress_callback=self.progress_queue.put,
                    personal=personal, shared=shared, proposal=proposal, doc_meta=doc_meta,
                    stop_event=stop_event,
                )
            )
            if stored is not None and stored >= 0:  # 중지(-1)했으면 입력한 글을 지우지 않는다(다시 등록할 수 있게)
                self.root.after(0, lambda: self.paste_text.delete("1.0", "end"))
                self.root.after(0, lambda: self.paste_title_entry.delete(0, "end"))
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self._registration_running = False  # busy보다 먼저 - 새 업로드의 값을 뒤늦게 덮지 않게
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))
            self.root.after(0, self._reset_stop_button, stop_event)

    def browse_delete_source(self):
        # 등록 때 파일 선택/드래그로 넘어가는 경로 형식(str(Path(...)))과 맞춰서
        # 여기서 고른 파일도 register.py가 저장한 source 값과 그대로 일치하게 한다.
        file = filedialog.askopenfilename(title="삭제할 파일 선택 (등록할 때와 같은 파일)")
        if file:
            self.delete_source_entry.delete(0, "end")
            self.delete_source_entry.insert(0, str(Path(file)))

    def start_delete(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        source = self.delete_source_entry.get().strip()
        if not source:
            self.log("[알림] 삭제할 파일을 선택하거나 경로를 입력하세요.")
            return
        target = self.single_checked_store()
        if target is None:
            self.log("[알림] 상단 개인/공용/전략기획실 체크박스 중 정확히 하나만 체크하세요.")
            return
        label = self._STORE_TARGET_LABELS[target]
        if not messagebox.askyesno(
            "삭제 확인",
            f"다음 파일에서 등록된 모든 내용(텍스트+이미지)을 {label} 저장소에서 삭제합니다.\n"
            "이 작업은 되돌릴 수 없습니다.\n\n" + source,
        ):
            return
        self.busy = True
        self.set_status("삭제 중")
        threading.Thread(target=self.run_delete, args=(source, target), daemon=True).start()

    def run_delete(self, source: str, target: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            if target == "personal":
                asyncio.run(register.delete_mine_by_source(source))
            elif target == "shared":
                asyncio.run(register.delete_by_source(source))
            else:
                asyncio.run(register.delete_proposal_by_source(source))
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    def start_search(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        query = self.search_entry.get().strip()
        if not query:
            self.log("[알림] 검색어를 입력하세요.")
            return
        target = self.single_checked_store()
        if target is None:
            self.log("[알림] 상단 개인/공용/전략기획실 체크박스 중 정확히 하나만 체크하세요.")
            return
        self.busy = True
        self.set_status("검색 중")
        threading.Thread(target=self.run_search, args=(query, target), daemon=True).start()

    def run_search(self, query: str, target: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            if target == "personal":
                results = asyncio.run(register.search_my_qdrant(query))
            elif target == "shared":
                results = asyncio.run(register.search_qdrant(query))
            else:
                results = asyncio.run(register.search_proposal_qdrant(query))
            self.search_target = target
            self.root.after(0, lambda: self.populate_search_results(results))
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    def populate_search_results(self, results: list[dict]):
        self.search_results = results
        self.search_listbox.delete(0, "end")
        label = self._STORE_TARGET_LABELS.get(self.search_target, "?")
        if not results:
            self.log(f"[알림] {label} 저장소 검색 결과가 없습니다.")
            return
        for r in results:
            meta = r.get("metadata", {})
            title = meta.get("title") or meta.get("source") or "(제목 없음)"
            if meta.get("type") == "image":
                loc = f" [이미지 p{meta.get('page')}-{meta.get('image_index')}]"
            elif meta.get("chunk_index") is not None:
                loc = f" [청크 {meta.get('chunk_index')}]"
            else:
                loc = ""
            snippet = (r.get("content") or "").replace("\n", " ").strip()[:60]
            self.search_listbox.insert("end", f"{title}{loc} — {snippet}")
        self.log(f"{label} 저장소 검색 결과 {len(results)}건 (목록에서 선택 후 '선택 항목 삭제')")

    def start_delete_selected(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        indices = self.search_listbox.curselection()
        if not indices:
            self.log("[알림] 삭제할 항목을 목록에서 선택하세요.")
            return
        selected = [self.search_results[i] for i in indices]
        label = self._STORE_TARGET_LABELS.get(self.search_target, "?")
        preview = "\n".join(
            f"- {r['metadata'].get('title') or r['metadata'].get('source') or '(제목 없음)'}" for r in selected[:10]
        )
        if len(selected) > 10:
            preview += f"\n... 외 {len(selected) - 10}건"
        if not messagebox.askyesno(
            "삭제 확인",
            f"{label} 저장소에서 선택한 {len(selected)}개 항목을 삭제합니다.\n"
            "이 작업은 되돌릴 수 없습니다.\n\n" + preview,
        ):
            return
        self.busy = True
        self.set_status("삭제 중")
        threading.Thread(target=self.run_delete_selected, args=(selected, self.search_target), daemon=True).start()

    def run_delete_selected(self, selected: list[dict], target: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            asyncio.run(self._delete_selected(selected, target))
            self.root.after(0, lambda: self.search_listbox.delete(0, "end"))
            self.search_results = []
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    @staticmethod
    async def _delete_selected(selected: list[dict], target: str) -> int:
        total = 0
        for item in selected:
            meta = item.get("metadata", {})
            if target == "personal":
                total += await register.delete_mine_by_metadata(meta)
            elif target == "shared":
                total += await register.delete_by_metadata(meta)
            else:
                total += await register.delete_proposal_by_metadata(meta)
        print(f"선택 삭제 완료: 총 {total}개 항목 삭제")
        return total

    def open_my_storage_popup(self):
        """명시적 사용자 요청("사용자 등록 윈도우 프로그램에서 내 개인 저장소만 보고
        싶어") - register.list_mine_qdrant()를 호출해 내 개인 저장소에 등록된 파일을
        소스별로(텍스트 청크 수/이미지 수/제목) 트리 형태로 보여준다. qdrant_mcp_gui.py의
        관리자 현황 팝업(Toplevel + Treeview + 백그라운드 스레드 + root.after(0, ...))과
        같은 패턴 - Tkinter는 스레드 세이프하지 않으므로 조회는 백그라운드에서, 위젯 갱신은
        반드시 메인 스레드에서."""
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return

        win = tk.Toplevel(self.root)
        win.title("내 개인 저장소")
        w = min(ui_theme.px(760), win.winfo_screenwidth() - 60)
        h = min(ui_theme.px(580), win.winfo_screenheight() - 130)
        win.geometry(f"{w}x{h}")
        win.minsize(min(ui_theme.px(520), w), min(ui_theme.px(420), h))

        notebook = ttk.Notebook(win)
        notebook.pack(fill="both", expand=True, padx=6, pady=6)
        search_tab, list_tab = tk.Frame(notebook), tk.Frame(notebook)
        notebook.add(search_tab, text="검색")
        notebook.add(list_tab, text="파일 목록")
        self.my_storage_widgets = self._build_my_storage_search(search_tab, win)
        self.my_storage_widgets["notebook"] = notebook

        status_var = tk.StringVar(value="불러오는 중...")
        tk.Label(list_tab, textvariable=status_var, fg="#555555").pack(anchor="w", padx=10, pady=(8, 0))

        tree_row = tk.Frame(list_tab)
        tree_row.pack(fill="both", expand=True, padx=10, pady=8)
        tree_scroll = tk.Scrollbar(tree_row, orient="vertical")
        tree_scroll.pack(side="right", fill="y")
        tree = ttk.Treeview(
            tree_row, columns=("title", "text_chunks", "images"), show="tree headings",
            yscrollcommand=tree_scroll.set,
        )
        tree.heading("#0", text="파일(source)")
        tree.column("#0", width=280, anchor="w")
        tree.heading("title", text="제목")
        tree.column("title", width=160, anchor="w")
        tree.heading("text_chunks", text="텍스트 청크")
        tree.column("text_chunks", width=90, anchor="center")
        tree.heading("images", text="이미지")
        tree.column("images", width=70, anchor="center")
        tree.pack(side="left", fill="both", expand=True)
        tree_scroll.config(command=tree.yview)
        # 4.2.0: 목록 조회 동안 송수신 표시(저장소 -> 내 PC, 불확정 진행). 이 팝업은 busy를 쓰지 않으므로 직접 끝낸다.
        transfer_token = self._transfer_begin(
            transfer_status.OP_LIST, "내 저장소 목록 조회", "down", ui_theme.SUCCESS, "개인 저장소")

        def fetch():
            try:
                data = asyncio.run(register.list_mine_qdrant())
                error = None
            except Exception as e:
                data, error = None, register.describe_exception(e)

            def apply():
                if transfer_token == self._transfer_token:
                    if error:
                        self.transfer.on_log(f"[오류] {error}")
                    self._transfer_finish(transfer_token)
                if not win.winfo_exists():
                    return
                if error:
                    status_var.set(f"조회 실패: {error}")
                    return
                sources = data.get("sources") or []
                if not sources:
                    status_var.set(f"개인 저장소({data.get('collection') or '?'})에 등록된 파일이 없습니다.")
                    return
                for s in sources:
                    tree.insert(
                        "", "end", text=s.get("source", "?"),
                        values=(s.get("title") or "", s.get("text_chunks", 0), s.get("images", 0)),
                    )
                total_chunks = sum(s.get("text_chunks", 0) for s in sources)
                total_images = sum(s.get("images", 0) for s in sources)
                status_var.set(
                    f"개인 저장소({data.get('collection')}) - 파일 {len(sources)}개, "
                    f"텍스트 청크 {total_chunks}개, 이미지 {total_images}개"
                )

            self.root.after(0, apply)

        threading.Thread(target=fetch, daemon=True).start()

    def _build_my_storage_search(self, tab, win) -> dict:
        """4.4.0 "내 개인 저장소" > 검색 탭. 통신은 작업 스레드(_run_in_worker), 위젯은 메인 스레드.
        늦게 도착한 이전 검색 결과는 순번(seq)으로 버린다."""
        state = {"seq": 0, "entries": [], "path": None}

        query_row = tk.Frame(tab)
        query_row.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(query_row, text="검색어").pack(side="left")
        search_btn = ui_theme.make_button(query_row, "검색", None, kind="primary")
        search_btn.pack(side="right")
        query_entry = tk.Entry(query_row)
        query_entry.pack(side="left", fill="x", expand=True, padx=8)

        code_row = tk.Frame(tab)
        code_row.pack(fill="x", padx=10, pady=2)
        tk.Label(code_row, text="사업 코드").pack(side="left")
        code_var = tk.StringVar(value=my_storage.ALL_PROJECTS)
        code_box = ttk.Combobox(code_row, textvariable=code_var, values=[my_storage.ALL_PROJECTS],
                                state="readonly", width=24)
        code_box.pack(side="left", padx=8)
        code_hint = tk.Label(tab, text="사업 코드를 고르면 코드 없이 등록한 예전 문서는 결과에서 빠집니다",
                             fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 8), anchor="w", justify="left")
        code_hint.pack(fill="x", padx=10)
        code_hint.bind("<Configure>", lambda e: code_hint.config(wraplength=max(e.width - 4, 200)))

        status_var = tk.StringVar(value="검색어를 입력하고 Enter 또는 [검색]을 누르세요")
        status_label = tk.Label(tab, textvariable=status_var, fg=ui_theme.SUBTEXT, anchor="w", justify="left")
        status_label.pack(fill="x", padx=10, pady=(2, 0))
        status_label.bind("<Configure>", lambda e: status_label.config(wraplength=max(e.width - 4, 200)))

        paned = tk.PanedWindow(tab, orient="vertical", sashwidth=6, bd=0)

        # 아래 단추 줄을 먼저 붙여 창을 줄여도 잘리지 않게 한다
        btn_row = tk.Frame(tab)
        btn_row.pack(side="bottom", fill="x", padx=10, pady=(2, 8))
        reveal_btn = ui_theme.make_button(btn_row, "파일 위치", None)
        reveal_btn.pack(side="right")
        copy_btn = ui_theme.make_button(btn_row, "복사", None)
        copy_btn.pack(side="right", padx=(0, 6))
        reveal_btn.config(state="disabled")
        copy_btn.config(state="disabled")
        paned.pack(fill="both", expand=True, padx=10, pady=4)

        result_frame = tk.Frame(paned)
        columns = ("code", "date", "chunk")
        tree = ttk.Treeview(result_frame, columns=columns, show="tree headings", height=8, selectmode="browse")
        tree.heading("#0", text="파일")
        tree.column("#0", width=ui_theme.px(300), minwidth=ui_theme.px(120), stretch=True)
        for key, text, width in (("code", "사업 코드", 120), ("date", "날짜", 100), ("chunk", "청크", 90)):
            tree.heading(key, text=text)
            tree.column(key, width=ui_theme.px(width), anchor="center", stretch=False)
        tree_scroll = tk.Scrollbar(result_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

        preview_frame = tk.Frame(paned)
        tk.Label(preview_frame, text="본문 미리보기", fg=ui_theme.SUBTEXT, anchor="w").pack(fill="x")
        preview = tk.Text(preview_frame, wrap="word", height=8, font=(KOREAN_FONT, 10))
        preview_scroll = tk.Scrollbar(preview_frame, orient="vertical", command=preview.yview)
        preview.configure(yscrollcommand=preview_scroll.set, state="disabled")
        preview_scroll.pack(side="right", fill="y")
        preview.pack(side="left", fill="both", expand=True)

        paned.add(result_frame, minsize=ui_theme.px(90), stretch="always")
        paned.add(preview_frame, minsize=ui_theme.px(80), stretch="always")

        def show_preview(text: str):
            preview.config(state="normal")
            preview.delete("1.0", "end")
            preview.insert("1.0", text)
            preview.config(state="disabled")

        def selected_entry():
            selection = tree.selection()
            if not selection:
                return None
            index = tree.index(selection[0])
            return state["entries"][index] if index < len(state["entries"]) else None

        def on_select(_event=None):
            entry = selected_entry()
            state["path"] = None
            if entry is None:
                show_preview("")
                copy_btn.config(state="disabled")
                reveal_btn.config(state="disabled")
                return
            show_preview(my_storage.preview_text(entry))
            copy_btn.config(state="normal")
            state["path"] = my_storage.safe_local_source(entry["metadata"].get("source"))
            reveal_btn.config(state="normal" if state["path"] else "disabled")

        def set_status(text: str, color: str = ui_theme.SUBTEXT):
            status_var.set(text)
            status_label.config(fg=color)

        def search(_event=None):
            query = query_entry.get().strip()
            if not query:
                set_status("검색어를 입력하세요", ui_theme.WARNING)
                return "break"
            code = code_var.get()
            code = None if code == my_storage.ALL_PROJECTS else code
            state["seq"] += 1
            seq = state["seq"]
            state["entries"] = []
            tree.delete(*tree.get_children())
            on_select()
            set_status("검색 중…")
            self._run_in_worker(win, lambda: asyncio.run(register.search_my_storage(query, code)),
                                lambda result: show_results(seq, code, result))
            return "break"

        def show_results(seq: int, code: str | None, result):
            if seq != state["seq"] or not tree.winfo_exists():
                return  # 그 사이 새 검색을 했거나 창이 닫힘
            if isinstance(result, BaseException):
                reason = self._search_failure_text(result)
                set_status(f"검색 실패: {_shorten_text(reason, 200)}", ui_theme.DANGER)
                return
            state["entries"] = list(result)
            for entry in state["entries"]:
                name, code_text, date, chunk = my_storage.result_row(entry.get("metadata") or {})
                tree.insert("", "end", text=name, values=(code_text, date, chunk))
            if not state["entries"]:
                hint = "다른 검색어를 쓰거나 사업 코드를 '전체'로 바꿔 보세요" if code else "다른 검색어를 써 보세요"
                set_status(f"검색 결과가 없습니다. {hint}.", ui_theme.WARNING)
                return
            set_status(f"{len(state['entries'])}건 (관련도 순)")
            first = tree.get_children()[0]
            tree.selection_set(first)
            tree.focus(first)
            on_select()

        def copy():
            entry = selected_entry()
            if entry is not None:
                self._copy_to_clipboard(copy_btn, my_storage.copy_text(entry), "복사")

        def reveal():
            path = state["path"]
            if path and not my_storage.reveal_file(path):
                set_status("파일 위치를 열지 못했습니다(파일이 옮겨졌거나 지워졌을 수 있습니다)", ui_theme.WARNING)

        def codes_loaded(result):
            if not code_box.winfo_exists() or isinstance(result, BaseException):
                return  # 실패하면 "전체"만 남는다
            code_box.config(values=[my_storage.ALL_PROJECTS, *result])

        search_btn.config(command=search)
        copy_btn.config(command=copy)
        reveal_btn.config(command=reveal)
        query_entry.bind("<Return>", search)
        query_entry.bind("<KP_Enter>", search)
        tree.bind("<<TreeviewSelect>>", on_select)
        self._run_in_worker(win, lambda: asyncio.run(register.list_my_project_codes()), codes_loaded)
        query_entry.focus_set()
        return {"window": win, "query": query_entry, "code_var": code_var, "code_box": code_box, "tree": tree,
                "preview": preview, "status_var": status_var, "search_btn": search_btn, "copy_btn": copy_btn,
                "reveal_btn": reveal_btn, "search": search, "state": state}

    @staticmethod
    def _search_failure_text(error: BaseException) -> str:
        """4.10.0: 내 개인 저장소 검색 실패 안내. 서버 거절은 내부 종류 이름 대신 한국어로, 그 밖은 기존 설명 그대로."""
        if not isinstance(error, register.SearchCallError):
            return register.mask_secrets(register.describe_exception(error))
        if error.kind == "rate_limited":
            return f"요청이 너무 잦아 서버가 잠시 막았습니다. {error.retry_after or 60}초 뒤에 다시 검색하세요."
        if error.kind == "forbidden":
            return "이 키로는 개인 저장소를 검색할 수 없습니다. [설정...]의 저장소 주소를 확인하세요."
        return "서버가 검색을 처리하지 못했습니다. 잠시 뒤 다시 하세요."

    # ------------------------------------------------------------------
    # 4.10.0: 검색 품질 점검. 로직·지표·CSV는 search_quality(순수 함수), 검색은 register.quality_search(기존 검색 도구).
    # - [점검 시작]을 누를 때만 돈다(자동 실행 없음). 질문은 하나씩 차례로 보내고 [중지]로 멈춘다.
    # - 점검 중에는 busy로 다른 저장소 작업과 겹치지 않게 한다.
    # - 진행 로그·안내 문구에는 숫자와 저장소 종류만 쓴다(질문·문서 이름·키·저장소 이름·예외 문구 없음).
    # ------------------------------------------------------------------
    QUALITY_OPEN_TEXT, QUALITY_CLOSE_TEXT = "검색 품질 점검 열기", "검색 품질 점검 접기"
    _QUALITY_STORES = (("mine", "개인"), ("shared", "공용"), ("proposal", "전략기획실"))
    _QUALITY_NOTES = {
        "auto": "쉬운 점검: 등록한 문서의 제목을 그대로 질문으로 쓰므로 정확도가 실제보다 높게 나옵니다. 등록·검색이 제대로 "
                "되는지 빠르게 확인하는 용도입니다.",
        "auto_local": " 이 PC에서 이 저장소에 등록한 기록이 있는 문서만 씁니다. 개인 저장소에만 등록한 문서와 저장소 구분이 "
                      "없는 4.10.0까지의 등록 기록은 쓰지 않습니다.",
        "user": "한 줄에 하나씩 '질문 | 정답 문서'로 적습니다. 정답 문서는 파일 이름(확장자 생략 가능) 또는 파일 이름에 든 "
                "문서 번호입니다. 목록은 이 PC에만 저장하며, 서버에는 질문이 검색어로 하나씩 나갈 뿐 정답과 목록은 보내지 "
                "않습니다. 엑셀(.xlsx 첫 시트)·CSV 파일은 1열 질문, 2열 정답 문서입니다. #으로 시작하는 줄은 건너뛰므로, #으로 시작하는 질문은 앞에 \\를 "
                "붙입니다(파일에서 불러오면 자동).",
    }
    _QUALITY_ERRORS = {
        "not_configured": "이 저장소의 주소(키)가 설정되지 않았습니다. [설정...]에서 입력하세요.",
        "forbidden": "이 키로는 이 저장소를 검색할 수 없습니다.",
        "unknown_tool": "서버가 이 저장소 검색을 지원하지 않습니다.",
        "rate_limited": "서버의 요청 한도에 계속 걸려 중단했습니다. 잠시 뒤 다시 하세요.",
        "timeout": "서버가 제때 응답하지 않았습니다.",
        "errors": "검색 오류가 이어져 중단했습니다. 연결을 확인하세요.",
    }

    def _build_quality_section(self, parent):
        px = ui_theme.px
        head = tk.Frame(parent)
        head.pack(fill="x")
        open_btn = tk.Button(head, text=self.QUALITY_OPEN_TEXT, command=self._toggle_quality_panel)
        open_btn.pack(side="left")
        tk.Label(head, text="질문의 정답 문서가 몇 번째로 나오는지 잽니다", fg=ui_theme.SUBTEXT).pack(side="left", padx=px(8))
        panel = tk.Frame(parent)

        store_row = tk.Frame(panel)
        store_row.pack(fill="x", pady=(px(6), 0))
        tk.Label(store_row, text="점검할 저장소:").pack(side="left")
        store_var = tk.StringVar(self.root, value="mine")
        for value, label in self._QUALITY_STORES:
            tk.Radiobutton(store_row, text=label, value=value, variable=store_var,
                           command=self._refresh_quality_mode).pack(side="left", padx=(px(6), 0))
        tk.Label(store_row, text="상위 k:").pack(side="left", padx=(px(16), px(4)))
        k_var = tk.StringVar(self.root, value=str(search_quality.DEFAULT_K))
        k_box = tk.Spinbox(store_row, from_=1, to=search_quality.MAX_K, textvariable=k_var, width=4,
                           command=self._render_quality_result)
        k_box.pack(side="left")
        _add_tooltip(k_box, "정답 문서가 k번째 안에 나오면 맞은 것으로 셉니다. 서버가 한 번에 돌려주는 결과 수(보통 10여 건)보다 "
                            "크게 해도 값은 같습니다. 점검이 끝난 뒤 바꿔도 다시 계산합니다.")
        k_var.trace_add("write", lambda *_a: self._render_quality_result())

        mode_row = tk.Frame(panel)
        mode_row.pack(fill="x", pady=(px(2), 0))
        mode_var = tk.StringVar(self.root, value="auto")
        for value, label in (("auto", "자동 점검(등록한 문서 제목)"), ("user", "내 질문으로 점검")):
            tk.Radiobutton(mode_row, text=label, value=value, variable=mode_var,
                           command=self._refresh_quality_mode).pack(side="left", padx=(0, px(8)))
        count_frame = tk.Frame(mode_row)
        tk.Label(count_frame, text="최대 문항 수:").pack(side="left", padx=(0, px(4)))
        count_var = tk.StringVar(self.root, value=str(search_quality.DEFAULT_AUTO_COUNT))
        tk.Spinbox(count_frame, from_=1, to=search_quality.MAX_QUESTIONS, textvariable=count_var, width=5).pack(side="left")

        note = tk.Label(panel, text="", fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left")
        note.pack(fill="x", pady=(px(2), 0))

        user_frame = tk.Frame(panel)
        # 4.11.0: 입력 예시(직접 적는 형식 + 엑셀 2열)
        example = tk.Frame(user_frame)
        example.pack(fill="x", pady=(px(2), px(4)))
        small = (KOREAN_FONT, 9)
        tk.Label(example, text="입력 예시", font=(KOREAN_FONT, 9, "bold")).grid(row=0, column=0, sticky="nw", padx=(0, px(10)))
        tk.Label(example, text="\n".join(f"{q} | {d}" for q, d in search_quality.EXAMPLES), font=small, justify="left",
                 fg=ui_theme.SUBTEXT).grid(row=0, column=1, sticky="nw")
        tk.Label(example, text="엑셀 예시", font=(KOREAN_FONT, 9, "bold")).grid(row=1, column=0, sticky="nw", padx=(0, px(10)))
        table = tk.Frame(example, bg="#c9d1e0")  # 칸 사이 1px가 표 선으로 보인다
        table.grid(row=1, column=1, sticky="nw", pady=(px(3), 0))
        for r, cells in enumerate((("질문 (1열)", "정답 문서 (2열)"), *search_quality.EXAMPLES)):
            for c, cell in enumerate(cells):
                tk.Label(table, text=cell, font=small, anchor="w", padx=px(6), bg="#eef1f8" if r == 0 else "white").grid(
                    row=r, column=c, sticky="nsew", padx=(1 if c == 0 else 0, 1), pady=(1 if r == 0 else 0, 1))
        text_row = tk.Frame(user_frame)
        text_row.pack(fill="x")
        scrollbar = tk.Scrollbar(text_row)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(text_row, height=6, wrap="word", yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)
        file_row = tk.Frame(user_frame)
        file_row.pack(fill="x", pady=(px(3), 0))
        tk.Button(file_row, text="질문 파일 불러오기...", command=self._load_quality_file).pack(side="left")
        tk.Button(file_row, text="예시 엑셀 내려받기...", command=self._save_quality_example).pack(side="left", padx=(px(6), 0))
        tk.Button(file_row, text="목록 저장(이 PC)", command=self._save_quality_questions).pack(side="left", padx=(px(6), 0))

        run_row = tk.Frame(panel)
        run_row.pack(fill="x", pady=(px(6), 0))
        start_btn = ui_theme.make_button(run_row, "점검 시작", self.start_quality_check, kind="primary")
        start_btn.pack(side="left")
        stop_btn = ui_theme.make_button(run_row, "중지", self.stop_quality_check, kind="danger", state="disabled")
        stop_btn.pack(side="left", padx=(px(6), 0))
        export_btn = tk.Button(run_row, text="CSV 내보내기...", command=self.export_quality_csv, state="disabled")
        export_btn.pack(side="right")
        status = tk.Label(panel, text="", anchor="w", justify="left")
        status.pack(fill="x", pady=(px(4), 0))
        result = tk.Label(panel, text="", anchor="w", justify="left", font=(KOREAN_FONT, 10, "bold"))
        result.pack(fill="x")
        send = self._build_quality_send(panel)
        panel.bind("<Configure>", lambda e: [w.config(wraplength=max(e.width - 4, 200))
                                             for w in (note, status, result, send["note"], send["status"])])

        self._quality = {"running": False, "stop": None, "report": None, "loaded": False, "loading": False, "sending": False, "check": None,
                         "eval_closed": False, "feedback_closed": False, "set_ids": {}}
        self._quality_sender = quality_send.Sender()
        self.quality_widgets = {"open": open_btn, "panel": panel, "store": store_var, "k": k_var, "mode": mode_var,
                                "count": count_var, "count_frame": count_frame, "note": note, "user_frame": user_frame,
                                "text": text, "start": start_btn, "stop": stop_btn, "export": export_btn,
                                "status": status, "result": result, "run_row": run_row, "send": send}
        self._refresh_quality_mode()

    # -- 4.11.0: 점검 결과·피드백 보내기(quality_send.py). 확인란(기본 꺼짐)을 켜고, 누르고, 확인 창에서 '예'를 눌러야 한 번
    #    보낸다. 자동 전송·자동 재시도 없음. 끝까지 마친 점검이고 서버에 도구가 있을 때만 칸이 보인다. --
    _RATING_UNSET = "-"  # 빈 글자면 Tk 라디오단추가 모두 눌린 모양(tristate)이 된다

    def _build_quality_send(self, parent) -> dict:
        px = ui_theme.px
        frame = tk.Frame(parent)
        agree = tk.BooleanVar(self.root, value=False)
        check = tk.Checkbutton(frame, text="점검 결과·피드백을 서버로 보내기(선택)", variable=agree,
                               command=self._refresh_quality_send)
        check.pack(anchor="w", pady=(px(6), 0))
        note = tk.Label(frame, fg=ui_theme.SUBTEXT, font=(KOREAN_FONT, 9), anchor="w", justify="left",
                        text="\n".join((quality_send.SENT_ITEMS_TEXT, quality_send.CONSENT_TEXT,
                                         quality_send.SET_ID_TEXT + " " + quality_send.LOCAL_TEXT)))
        note.pack(fill="x")
        eval_row = tk.Frame(frame)
        eval_btn = tk.Button(eval_row, text="점검 결과 보내기...", command=self.send_quality_report, state="disabled")
        eval_btn.pack(side="left")
        feedback_row = tk.Frame(frame)
        rating = tk.StringVar(self.root, value=self._RATING_UNSET)
        tk.Label(feedback_row, text="검색 결과:").pack(side="left")
        radios = []
        for code, label in quality_send.RATINGS:
            radio = tk.Radiobutton(feedback_row, text=label, value=code, variable=rating, command=self._refresh_quality_send)
            radio.pack(side="left", padx=(px(4), 0))
            radios.append(radio)
        labels = [label for _code, label in quality_send.REASONS]
        reason = ttk.Combobox(feedback_row, values=labels, state="disabled", width=24)
        reason.set(labels[0])
        reason.pack(side="left", padx=(px(8), 0))
        feedback_btn = tk.Button(feedback_row, text="보내기...", command=self.send_quality_feedback, state="disabled")
        feedback_btn.pack(side="left", padx=(px(8), 0))
        status = tk.Label(frame, text="", anchor="w", justify="left")
        status.pack(side="bottom", fill="x", pady=(px(2), 0))
        return {"frame": frame, "agree": agree, "check": check, "note": note, "eval_row": eval_row, "eval": eval_btn,
                "feedback_row": feedback_row, "rating": rating, "radios": radios, "reason": reason,
                "feedback": feedback_btn, "status": status}

    def _reset_quality_send(self):
        """새 점검을 시작할 때: 동의·선택·보낸 표시를 처음 상태로."""
        self._quality.update(check=None, eval_closed=False, feedback_closed=False)
        s = self.quality_widgets["send"]
        s["agree"].set(False)
        s["rating"].set(self._RATING_UNSET)
        s["reason"].set(quality_send.REASONS[0][1])
        s["status"].config(text="")
        self._refresh_quality_send()

    def _refresh_quality_send(self):
        s, q = self.quality_widgets["send"], self._quality
        check = q["check"]
        if check is not None and self._quality_sender.fingerprint(check["store"]) != check["fingerprint"]:
            check = q["check"] = None  # 다른 저장소의 결과가 되므로 보내기 칸을 닫는다
            self._set_quality_status(quality_send.CHANGED_TEXT, ui_theme.WARNING)
        show = {tool: check is not None and self._quality_sender.visible(check["store"], tool)
                for tool in (quality_send.EVAL_TOOL, quality_send.FEEDBACK_TOOL)}
        if not any(show.values()):
            s["frame"].pack_forget()
            return
        s["frame"].pack(fill="x")
        for tool, row in ((quality_send.EVAL_TOOL, "eval_row"), (quality_send.FEEDBACK_TOOL, "feedback_row")):
            if show[tool]:
                s[row].pack(fill="x", pady=(ui_theme.px(4), 0))
            else:
                s[row].pack_forget()
        ready = s["agree"].get() and not q["sending"]
        problem = quality_send.eval_problem(q["report"])
        s["eval"].config(state="normal" if ready and not problem and not q["eval_closed"] else "disabled")
        choose = ready and not q["feedback_closed"]
        rating = s["rating"].get()
        for radio in s["radios"]:
            radio.config(state="normal" if choose else "disabled")
        if rating in (self._RATING_UNSET, "correct"):  # '맞음'에는 사유를 붙이지 않는다
            s["reason"].set(quality_send.REASONS[0][1])
        s["reason"].config(state="readonly" if choose and rating not in (self._RATING_UNSET, "correct") else "disabled")
        s["feedback"].config(state="normal" if choose and rating != self._RATING_UNSET else "disabled")

    def _quality_send_allowed(self, check: dict) -> bool:
        """저장소 주소(키)가 그대로이고 점검을 마친 지 5분이 지나지 않았는지. 아니면 안내하고 단추를 끈다."""
        q = self._quality
        if q["check"] is check and quality_send.too_old(check["finished"]):
            q["eval_closed"] = q["feedback_closed"] = True
            self.quality_widgets["send"]["status"].config(text=quality_send.TOO_OLD_TEXT, fg=ui_theme.WARNING)
        self._refresh_quality_send()
        return q["check"] is check and not q["sending"]

    def _send_quality(self, tool: str, make_args, what: str, closed: str):
        """확인 창 -> 작업 스레드에서 한 번 보내기. make_args는 '예'를 누른 뒤에만 부른다."""
        s, q = self.quality_widgets["send"], self._quality
        check = q["check"]
        if check is None or q["sending"] or q[closed] or not s["agree"].get():
            return
        if not self._quality_send_allowed(check) or q[closed]:
            return
        wait = self._quality_sender.wait_seconds(check["store"], tool)
        if wait:
            s["status"].config(text=quality_send.SendResult("rate_limited", wait).text, fg=ui_theme.WARNING)
            return
        what = f"대상 저장소: {dict(self._QUALITY_STORES)[check['store']]}\n{what}"
        message = "\n\n".join((what, quality_send.CONSENT_TEXT, quality_send.SET_ID_TEXT, "보낼까요?"))
        if not messagebox.askyesno("서버로 보내기 확인", message, default="no"):
            s["status"].config(text="보내지 않았습니다.", fg=ui_theme.SUBTEXT)
            return
        if not self._quality_send_allowed(check) or q[closed]:  # 확인 창이 떠 있는 동안 바뀌었거나 오래됨
            return
        args = make_args(check)
        if args is None:
            s["status"].config(text="값이 규칙에 맞지 않아 보내지 않았습니다.", fg=ui_theme.WARNING)
            return
        q["sending"] = True
        s["status"].config(text="보내는 중…", fg=ui_theme.SUBTEXT)
        self._refresh_quality_send()

        def done(result):
            q["sending"] = False
            if not isinstance(result, quality_send.SendResult):
                result = quality_send.SendResult(quality_send.K_UNKNOWN)
            if q["check"] is check:  # 그 사이 새 점검을 시작했으면 옛 결과의 표시는 남기지 않는다
                # 피드백은 서버가 받았는지 모르면 다시 보내지 않는다(두 번 세지 않게). 점검 결과는 서버가 같은 내용을 걸러 낸다
                if result.kind in quality_send.NO_RESEND or (
                        result.kind == quality_send.K_UNKNOWN and tool == quality_send.FEEDBACK_TOOL):
                    q[closed] = True
                s["status"].config(text=result.text,
                                   fg=ui_theme.SUCCESS if result.kind == quality_send.K_OK else ui_theme.WARNING)
                if result.kind == "forbidden":  # 보내기 칸이 사라지므로 이유는 위쪽 상태 줄에 남긴다
                    self._set_quality_status(result.text, ui_theme.WARNING)
            self._refresh_quality_send()

        try:
            self._run_in_worker(self.root, lambda: self._quality_sender.send(check["store"], tool, args,
                                                                                 check["fingerprint"]), done)
        except Exception as e:  # noqa: BLE001 - 스레드를 못 만듦
            done(e)

    def send_quality_report(self):
        report = self._quality["report"]
        if report is None or quality_send.eval_problem(report):
            return
        k = self._bounded_int(self.quality_widgets["k"].get(), search_quality.DEFAULT_K, search_quality.MAX_K)

        def make_args(check):
            key = "custom" if check["check"] == "custom" else f"auto.{check['store']}"
            set_id = search_quality.set_id_for(key, check["questions"], self._quality["set_ids"])
            return quality_send.eval_args(check["store"], check["check"], k, report.rows, set_id)

        self._send_quality(quality_send.EVAL_TOOL, make_args,
                           f"점검 결과 {len(report.rows)}문항의 숫자를 서버로 보냅니다.\n" + quality_send.SENT_ITEMS_TEXT
                           + "\n" + quality_send.LOCAL_TEXT,
                           "eval_closed")

    def send_quality_feedback(self):
        s = self.quality_widgets["send"]
        rating = s["rating"].get()
        reason = {label: code for code, label in quality_send.REASONS}.get(s["reason"].get())
        labels = dict(quality_send.RATINGS)
        if rating not in labels:
            return
        self._send_quality(quality_send.FEEDBACK_TOOL,
                           lambda check: quality_send.feedback_args(check["store"], rating, reason, 1),
                           f"결과 평가 '{labels[rating]}'({s['reason'].get()})를 서버로 보냅니다. 점검 한 번에 한 번만 보낼 수 "
                           "있습니다.", "feedback_closed")

    def _toggle_quality_panel(self):
        w = self.quality_widgets
        if w["panel"].winfo_manager():
            w["panel"].pack_forget()
            w["open"].config(text=self.QUALITY_OPEN_TEXT)
            return
        if not self._quality["loaded"]:  # 저장한 질문 목록은 처음 펼칠 때 한 번 읽는다
            self._quality["loaded"] = True
            questions, problem = search_quality.load_questions()
            w["text"].insert("1.0", search_quality.to_text(questions))
            if problem == search_quality.LOAD_DAMAGED:
                self._set_quality_status("저장된 질문 목록이 손상되어 읽지 못했습니다. 파일은 같은 폴더에 .bak으로 남겨 두었습니다.",
                                         ui_theme.WARNING)
            elif problem:
                self._set_quality_status("저장된 질문 목록을 읽지 못했습니다. 지금 [목록 저장(이 PC)]을 누르면 그 파일을 덮어씁니다.",
                                         ui_theme.WARNING)
        w["panel"].pack(fill="x")
        w["open"].config(text=self.QUALITY_CLOSE_TEXT)

    def _refresh_quality_mode(self):
        w = self.quality_widgets
        if w["mode"].get() == "auto":
            w["user_frame"].pack_forget()
            w["count_frame"].pack(side="left")
            local = self._QUALITY_NOTES["auto_local"] if w["store"].get() != "mine" else ""
            w["note"].config(text=self._QUALITY_NOTES["auto"] + local)
        else:
            w["count_frame"].pack_forget()
            w["user_frame"].pack(fill="x", before=w["run_row"])
            w["note"].config(text=self._QUALITY_NOTES["user"])

    def _set_quality_status(self, text: str, color: str = ui_theme.SUBTEXT):
        self.quality_widgets["status"].config(text=text, fg=color)

    def _quality_input_questions(self):
        """입력칸 -> 질문 목록. 형식 오류면 고정 문구를 보이고 None."""
        try:
            return search_quality.parse_text(self.quality_widgets["text"].get("1.0", "end"))
        except search_quality.QualityError as e:
            self._set_quality_status(str(e) + " 한 줄에 '질문 | 정답 문서'로 적어 주세요.", ui_theme.WARNING)
            return None

    def _load_quality_file(self):
        path = filedialog.askopenfilename(title="질문 파일 불러오기",
                                          filetypes=[("엑셀·CSV·텍스트", "*.xlsx *.csv *.txt"),
                                                     ("엑셀", "*.xlsx"), ("CSV·텍스트", "*.csv *.txt"),
                                                     ("모든 파일", "*.*")])
        if not path:
            return
        if self._quality["loading"]:
            return
        self._quality["loading"] = True
        self._set_quality_status("파일을 읽는 중…")

        def done(questions):
            self._quality["loading"] = False
            if not isinstance(questions, list):  # 예상한 오류만 고정 문구가 있다
                self._set_quality_status(str(questions) if isinstance(questions, search_quality.QualityError)
                                         else "파일을 읽지 못했습니다.", ui_theme.WARNING)
                return
            if not questions:  # 적어 둔 내용은 그대로 둔다
                self._set_quality_status("불러온 질문이 없습니다.", ui_theme.WARNING)
                return
            text = self.quality_widgets["text"]
            text.delete("1.0", "end")
            text.insert("1.0", search_quality.to_text(questions))
            self._set_quality_status(f"질문 {len(questions)}개를 불러왔습니다. [목록 저장(이 PC)]을 누르면 다음에도 쓸 수 있습니다.")

        try:  # 크거나 이상한 파일을 읽는 동안 화면이 멈추지 않게 작업 스레드에서
            self._run_in_worker(self.root, lambda: search_quality.read_file(path), done)
        except Exception as e:  # noqa: BLE001 - 스레드를 못 만듦
            done(e)

    def _save_quality_example(self):
        path = filedialog.asksaveasfilename(title="예시 엑셀 내려받기", defaultextension=".xlsx",
                                            initialfile="질문목록_예시.xlsx", filetypes=[("엑셀", "*.xlsx")])
        if not path:
            return
        try:
            search_quality.export_example(path)
        except search_quality.QualityError as e:
            self._set_quality_status(str(e), ui_theme.DANGER)
            return
        self._set_quality_status("예시 엑셀을 저장했습니다. 내용을 바꿔 저장한 뒤 [질문 파일 불러오기...]로 여세요.", ui_theme.SUCCESS)

    def _save_quality_questions(self):
        questions = self._quality_input_questions()
        if questions is None:
            return
        if not questions and not messagebox.askyesno(
                "질문 목록 비우기", "저장할 질문이 없습니다. 이 PC에 저장된 질문 목록을 비울까요?", default="no"):
            self._set_quality_status("저장하지 않았습니다.")
            return
        if search_quality.save_questions(questions):
            self._set_quality_status(f"질문 {len(questions)}개를 이 PC에 저장했습니다(서버로 보내지 않음).")
        else:
            self._set_quality_status("질문 목록을 저장하지 못했습니다.", ui_theme.DANGER)

    @staticmethod
    def _bounded_int(value: str, default: int, high: int) -> int:
        try:
            return max(1, min(int(value), high))
        except ValueError:
            return default

    def _quality_documents(self, store: str) -> tuple[list[tuple[str, str]], int]:
        """자동 점검용 ((source, title) 목록, 저장소 구분이 없어 뺀 기록 수) - 작업 스레드. 개인은 서버의 내 문서 목록,
        공용·전략기획실은 이 PC의 등록 기록 가운데 그 저장소에 저장한 문서만(4.11.0)."""
        if store == "mine":
            return register.quality_my_documents(), 0
        return search_quality.local_documents(register.EXTRACTED_TEXT_DIR, store, register.read_dump_header)

    def start_quality_check(self):
        if self.busy or self._quality["running"]:
            self._set_quality_status("이미 처리 중입니다. 완료 후 다시 시도하세요.", ui_theme.WARNING)
            return
        w = self.quality_widgets
        store, mode = w["store"].get(), w["mode"].get()
        if store not in self._concept_configured_stores():
            self._set_quality_status(self._QUALITY_ERRORS["not_configured"], ui_theme.WARNING)
            return
        questions = None
        if mode == "user":
            questions = self._quality_input_questions()
            if questions is None:
                return
            if not questions:
                self._set_quality_status("질문을 한 개 이상 적어 주세요.", ui_theme.WARNING)
                return
        elif store != "mine" and not messagebox.askyesno(
                "자동 점검 확인",
                f"이 PC에서 {dict(self._QUALITY_STORES)[store]} 저장소에 등록한 문서의 제목을 그 저장소에 검색어로 보냅니다.\n"
                "개인 저장소에만 등록한 문서와 저장소 구분이 없는 이전 등록 기록은 보내지 않습니다.\n\n계속할까요?", default="no"):
            self._set_quality_status("점검을 시작하지 않았습니다.")
            return
        count = self._bounded_int(w["count"].get(), search_quality.DEFAULT_AUTO_COUNT, search_quality.MAX_QUESTIONS)
        stop = threading.Event()
        progress = {"done": 0, "total": 0, "wait": 0}
        self._quality.update(running=True, stop=stop, report=None)
        self._reset_quality_send()
        found = {"questions": questions, "skipped": 0, "finished": quality_send.stamp(),
                 "fingerprint": self._quality_sender.fingerprint(store)}
        self.busy = True
        w["start"].config(state="disabled")
        w["stop"].config(state="normal")
        w["export"].config(state="disabled")
        w["result"].config(text="")

        def on_progress(done, total, wait):  # 작업 스레드 - 값만 바꾸고 화면은 tick이 그린다
            progress.update(done=done, total=total, wait=wait)

        def job():
            items = questions
            if items is None:
                documents, found["skipped"] = self._quality_documents(store)
                items = found["questions"] = search_quality.auto_questions(documents, count)
            progress["total"] = len(items)
            report = search_quality.run_check(items, lambda q: register.quality_search(store, q), stop, on_progress)
            found["finished"] = quality_send.stamp()
            if report.rows and not (report.stopped or report.aborted):
                self._quality_sender.find_tools(store)  # 보내기 칸을 보일지(도구 목록만 확인)
            return report

        def done(report):
            self._quality_done(report, store, "auto" if mode == "auto" else "custom", found)

        def tick():
            if self._quality["stop"] is not stop or not self._quality["running"]:
                return
            if stop.is_set():
                text = "중지하는 중… (보낸 검색의 응답을 받은 뒤 멈춥니다)"
            elif progress["wait"]:
                text = f"서버 요청 한도 - {progress['wait']}초 쉬었다가 이어 갑니다 ({progress['done']}/{progress['total']})"
            elif progress["total"]:
                text = f"점검 중… {progress['done']}/{progress['total']}"
            else:
                text = "문서 목록을 확인하는 중…"
            self._set_quality_status(text)
            self.root.after(300, tick)

        tick()
        try:
            self._run_in_worker(self.root, job, done)
        except Exception as e:  # noqa: BLE001 - 스레드를 못 만듦
            done(e)

    def stop_quality_check(self):
        if self._quality["running"]:
            self._quality["stop"].set()
            self.quality_widgets["stop"].config(state="disabled")

    def _quality_done(self, report, store: str, check: str, found: dict):
        w = self.quality_widgets
        self._quality["running"] = False
        self.busy = False
        w["start"].config(state="normal")
        w["stop"].config(state="disabled")
        if not isinstance(report, search_quality.Report):  # 문서 목록을 받지 못함 등(예외 문구는 쓰지 않음)
            reason = self._QUALITY_ERRORS.get(getattr(report, "kind", None), "서버에 연결하지 못했거나 처리 중 오류가 났습니다.")
            self._set_quality_status("점검하지 못했습니다. " + reason, ui_theme.DANGER)
            return
        self._quality["report"] = report
        skipped = (f"저장소 구분이 없는 이전 등록 기록 {found['skipped']}건은 제외했습니다. 이미 등록한 문서를 다시 등록하지 마세요"
                   f"({dict(self._QUALITY_STORES)[store]} 저장소에 중복 저장됩니다). '내 질문으로 점검'을 쓰세요.") \
            if found["skipped"] else ""
        if not report.total:
            self._set_quality_status("점검할 문서를 찾지 못했습니다. " + (
                skipped or "문서를 등록한 뒤 다시 하거나 '내 질문으로 점검'을 쓰세요."), ui_theme.WARNING)
            return
        text = f"{len(report.rows)}/{report.total}문항 점검"
        if report.errors:
            text += f", 오류 {report.errors}문항(지표와 CSV에서 제외)"
        if report.stopped:
            text = "중지했습니다. " + text
        elif report.aborted:
            text = f"{self._QUALITY_ERRORS[report.aborted]} {text}"
        else:
            text = "완료: " + text
        if skipped:
            text += ". " + skipped
        bad = report.stopped or report.aborted or report.errors
        self._set_quality_status(text, ui_theme.WARNING if bad else ui_theme.SUCCESS)
        w["export"].config(state="normal" if report.rows else "disabled")
        self._render_quality_result()
        if report.rows and not (report.stopped or report.aborted):  # 중지·중단한 점검은 보내지 않는다
            self._quality["check"] = {"store": store, "check": check, "questions": found["questions"],
                                      "finished": found["finished"], "fingerprint": found["fingerprint"]}
            w["send"]["status"].config(text=quality_send.eval_problem(report), fg=ui_theme.WARNING)
        self._refresh_quality_send()

    def _render_quality_result(self):
        report = self._quality["report"]
        if report is None or not report.rows:
            return
        k = self._bounded_int(self.quality_widgets["k"].get(), search_quality.DEFAULT_K, search_quality.MAX_K)
        s = search_quality.summarize(report.rows, k)
        self.quality_widgets["result"].config(text=(
            f"recall@{k} {s['recall'] * 100:.1f}% ({s['found']}/{s['n']}) · MRR {s['mrr']:.3f} · 결과 없음 {s['zero']}건 · "
            f"지연 평균 {s['avg_ms']:,.0f}ms, p95 {s['p95_ms']:,}ms(연결 시간 포함)"))

    def export_quality_csv(self):
        report = self._quality["report"]
        if report is None or not report.rows:
            return
        path = filedialog.asksaveasfilename(title="점검 결과 CSV 내보내기", defaultextension=".csv",
                                            initialfile="search_quality.csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            search_quality.export_csv(path, report.rows)
        except search_quality.QualityError as e:
            self._set_quality_status(str(e), ui_theme.DANGER)
            return
        self._set_quality_status(f"결과 {len(report.rows)}문항을 CSV로 저장했습니다(숫자만 - 질문·문서 이름 없음).",
                                 ui_theme.SUCCESS)

    def open_self_service_key_dialog(self):
        """명시적 사용자 요청("qdrant 벡터 등록 프로그램에서 개인저장소 인증키를 발급하는
        기능 추가" - 여러 차례 설계 검토 끝에 "버튼위치는 상단 툴바에 배치, 팝업하나에
        발급/재발급 구현"으로 확정) - 그룹웨어 ID/PW를 입력받아 register.py의
        issue_self_service_key()/regenerate_self_service_key()를 호출한다. 성공하면
        받은 키로 개인 저장소 URL을 조립해 화면에 표시(복사 가능)하고 config.json의
        mcp_url에 자동 저장 - 관리자가 미리 키를 만들어 배포하지 않아도 이 화면 하나로
        최초 접속까지 끝난다. 이미 발급된 사용자가 "발급"을 눌러 기존 키를 돌려받은 경우도
        같은 방식으로 표시·저장·상태 재확인한다."""
        win = tk.Toplevel(self.root)
        win.title("개인인증키 발급/재발급")
        win.geometry("460x320")
        # 4.0.2(QA m3): 저장 실패 사유 등 상태 문구가 길면 고정 크기 창에서 아래 버튼이 잘렸다 -
        # 문구는 말줄임(_shorten_text)하고, 창 크기 조절을 허용하며, 필요하면 높이를 자동으로 늘린다.
        win.resizable(True, True)
        win.minsize(460, 320)

        def fit_height():
            win.update_idletasks()
            need = win.winfo_reqheight()
            if win.winfo_height() < need:
                win.geometry(f"{win.winfo_width()}x{need}")

        def set_status(text: str):
            status_var.set(_shorten_text(register.mask_secrets(text), 220))
            fit_height()

        tk.Label(
            win, text="그룹웨어 ID/PW를 입력하세요", font=(KOREAN_FONT, 10, "bold"),
        ).pack(anchor="w", padx=12, pady=(12, 2))
        tk.Label(
            win,
            text="이미 발급받았다면 \"발급\"을 누르면 기존 키(URL)를 다시 보여주고 저장합니다.\n"
                 "\"재발급\"은 키를 바꿔야 할 때(유출 등)만 누르세요(기존 키 즉시 무효화).",
            fg="#666666", justify="left", wraplength=430,
        ).pack(anchor="w", padx=12, pady=(0, 8))

        form = tk.Frame(win)
        form.pack(fill="x", padx=12)
        tk.Label(form, text="ID:", width=6, anchor="w").grid(row=0, column=0, sticky="w", pady=3)
        id_entry = tk.Entry(form)
        id_entry.grid(row=0, column=1, sticky="ew", pady=3)
        tk.Label(form, text="PW:", width=6, anchor="w").grid(row=1, column=0, sticky="w", pady=3)
        pw_entry = tk.Entry(form, show="*")
        pw_entry.grid(row=1, column=1, sticky="ew", pady=3)
        form.columnconfigure(1, weight=1)

        show_pw_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            win, text="비밀번호 표시", variable=show_pw_var,
            command=lambda: pw_entry.config(show="" if show_pw_var.get() else "*"),
        ).pack(anchor="w", padx=12)

        status_var = tk.StringVar(value="")
        tk.Label(win, textvariable=status_var, fg="#555555", wraplength=430, justify="left").pack(
            anchor="w", padx=12, pady=(8, 4)
        )

        result_row = tk.Frame(win)
        result_row.pack(fill="x", padx=12, pady=(0, 8))
        result_entry = tk.Entry(result_row, state="readonly")
        result_entry.pack(side="left", fill="x", expand=True)

        # 4.0.3(QA m6): 예전엔 누를 때마다 상태 문구 뒤에 " (복사됨)"이 계속 덧붙었다 - 한 번만 붙이고 잠시 뒤 원래
        # 문구로 되돌린다(그 사이 상태 문구가 바뀌었으면 건드리지 않음).
        copied_suffix = " (복사됨)"
        copy_restore = {"after_id": None}

        def copy_result():
            self.root.clipboard_clear()
            self.root.clipboard_append(result_entry.get())
            if copy_restore["after_id"] is not None:
                try:
                    win.after_cancel(copy_restore["after_id"])
                except tk.TclError:
                    pass
            current = status_var.get()
            base = current[:-len(copied_suffix)] if current.endswith(copied_suffix) else current
            status_var.set(base + copied_suffix)

            def restore():
                copy_restore["after_id"] = None
                try:
                    if status_var.get() == base + copied_suffix:
                        status_var.set(base)
                except tk.TclError:
                    pass  # 창이 이미 닫힘

            try:
                copy_restore["after_id"] = win.after(2000, restore)
            except tk.TclError:
                copy_restore["after_id"] = None

        copy_button = tk.Button(result_row, text="복사", command=copy_result, state="disabled")
        copy_button.pack(side="left", padx=(6, 0))

        _REASON_MESSAGES = {
            "invalid_credentials": "ID 또는 비밀번호가 올바르지 않습니다(퇴사자는 발급 대상이 아닙니다).",
            "already_registered": "이미 발급된 사용자입니다. 키를 잃어버리셨다면 \"재발급\"을 눌러주세요.",
            "key_inactive": "이미 발급된 키가 비활성(사용 중지) 상태입니다. 관리자에게 문의하세요"
                            "(재발급해도 비활성 상태는 풀리지 않습니다).",
            "not_registered": "아직 발급받은 적이 없습니다. 먼저 \"발급\"을 눌러주세요.",
            "key_collision": "일시적인 오류입니다. 다시 시도해주세요.",
            "invalid_request": "입력값을 확인해주세요.",
            "rate_limited": "시도 횟수가 많아 잠시 제한되었습니다. 5분 뒤 다시 시도해주세요.",
            "db_error": "서버 DB 연결에 실패했습니다. 잠시 후 다시 시도해주세요.",
            "network_error": "서버에 연결할 수 없습니다.",
            "server_error": "서버 오류가 발생했습니다.",
        }

        def run_action(action_fn, label: str):
            empl_id = id_entry.get().strip()
            password = pw_entry.get()
            if not empl_id or not password:
                set_status("ID와 비밀번호를 모두 입력하세요.")
                return
            issue_button.config(state="disabled")
            regen_button.config(state="disabled")
            copy_button.config(state="disabled")
            set_status(f"{label} 처리 중...")

            def worker():
                try:
                    result = action_fn(empl_id, password)
                except Exception as e:
                    result = {"ok": False, "reason": "network_error", "detail": register.describe_exception(e)}

                def show_and_save_url(rag_key: str) -> tuple[bool, str]:
                    """신규발급/재발급 성공과 기존 키 표시가 공유하는 처리 - 전체 URL을 입력란에
                    표시(복사 가능)하고 config.json의 mcp_url에 자동 저장한 뒤 상단 "개인키" 상태를
                    재확인한다. 저장에 실패해도 URL은 입력란에 그대로 남아 복사할 수 있다.
                    반환값: (파일 저장 성공 여부, 실패 시 사유 문구). URL(키 포함)은 로그에 남기지 않는다."""
                    url = register.build_personal_mcp_url(rag_key)
                    result_entry.config(state="normal")
                    result_entry.delete(0, "end")
                    result_entry.insert(0, url)
                    result_entry.config(state="readonly")
                    copy_button.config(state="normal")
                    saved_ok = register.save_mcp_urls(url, register.MCP_URL_SHARED, register.MCP_URL_PROPOSAL)
                    if saved_ok:
                        fail_note = ""
                    elif register.CONFIG_READ_FAILED:
                        fail_note = "config.json을 읽지 못한 상태라 파일에는 저장 안 됨"
                    else:
                        # 4.0.2(QA m3): 저장 실패 사유(OS 오류 문구, 경로 포함)가 길면 창 버튼이 잘렸다 -
                        # 화면에는 줄여서 보여주고 전체 사유는 app.log에만 남긴다.
                        app_logger.warning("개인인증키 URL 설정 저장 실패: %s",
                                           register.mask_secrets(register.CONFIG_LAST_WRITE_ERROR))
                        fail_note = "config.json 저장 실패: %s" % _shorten_text(
                            register.mask_secrets(register.CONFIG_LAST_WRITE_ERROR), 80)
                    # 사용자 요청: "키 발급이 정상적으로 완료되면 새로고침해서 접속해" -
                    # register.save_mcp_urls()가 register.MCP_URL 전역값은 즉시 갱신하지만,
                    # 상단 "개인키" 상태 표시줄은 시작할 때 한 번만 확인하고는 자동으로 다시
                    # 확인하지 않아서 발급 직후에도 예전 상태로 남아있었다 - Qdrant 저장소
                    # 탭 저장 때와 동일하게, 키를 받으면 바로 재확인해서 갱신한다.
                    self._mark_key_status_checking("개인")
                    threading.Thread(target=self._check_key_status_on_startup, daemon=True).start()
                    return saved_ok, fail_note

                def apply():
                    issue_button.config(state="normal")
                    regen_button.config(state="normal")
                    if (not result.get("ok") and result.get("reason") == "already_registered"
                            and result.get("rag_key")):
                        # 이미 발급된 사용자 - 신서버는 본인 인증 후 기존 키를 함께 돌려준다.
                        # 사용자 결정: 신규발급·재발급 성공 때와 똑같이 전체 URL을 표시하고
                        # config.json에 자동 저장한 뒤 상단 키 상태를 재확인한다(키 자체는 불변).
                        user_name = result.get("user_name", "")
                        saved_ok, fail_note = show_and_save_url(result["rag_key"])
                        if saved_ok:
                            set_status(
                                f"{user_name}님, 이미 발급된 키입니다. 아래 URL이 설정에 저장되었습니다"
                                "(키는 바뀌지 않았습니다)."
                            )
                        else:
                            set_status(
                                f"{user_name}님, 이미 발급된 키입니다(키는 바뀌지 않았습니다). "
                                f"이번 실행에만 적용됩니다({fail_note}) - 아래 URL을 복사해 두세요."
                            )
                        self.log(f"[개인인증키] 기존 키 확인 - {user_name}"
                                 + ("" if saved_ok else " (설정 파일 저장 실패)"))
                    elif result.get("ok") and result.get("rag_key"):
                        user_name = result.get("user_name", "")
                        saved_ok, fail_note = show_and_save_url(result["rag_key"])
                        if saved_ok:
                            saved_note = "개인 저장소 URL이 저장되었습니다."
                        else:
                            saved_note = f"이번 실행에만 적용됩니다({fail_note})."
                        set_status(f"{user_name}님, {label} 완료 - {saved_note}")
                        self.log(f"[개인인증키] {label} 완료 - {user_name}")
                    else:
                        # 버그 수정 - 실패 시 status_var만 바뀌고 app.log/운영로그 어디에도
                        # 안 남아서, 실사용 중 "서버 오류" 원인(HTTP 상태코드 등 detail)을
                        # 재현 없이는 알아낼 방법이 없었다(2026-09-29 실사용 보고로 발견).
                        reason = result.get("reason", "unknown_error")
                        detail = result.get("detail")
                        if detail:
                            detail = register.mask_secrets(detail)
                        message = _REASON_MESSAGES.get(reason, f"실패: {reason}")
                        if detail:
                            message += f" ({detail})"
                        set_status(message)
                        app_logger.warning(
                            "개인인증키 %s 실패 - empl_id=%s reason=%s detail=%s",
                            label, empl_id, reason, detail,
                        )
                        self.log(f"[개인인증키] {label} 실패 - {reason}" + (f" ({detail})" if detail else ""))

                self.root.after(0, apply)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = tk.Frame(win)
        btn_row.pack(fill="x", padx=12, pady=(4, 12))
        issue_button = tk.Button(
            btn_row, text="발급", command=lambda: run_action(register.issue_self_service_key, "발급"),
        )
        issue_button.pack(side="left")
        regen_button = tk.Button(
            btn_row, text="재발급(키 분실 시)", fg="#a33",
            command=lambda: run_action(register.regenerate_self_service_key, "재발급"),
        )
        regen_button.pack(side="left", padx=(8, 0))

    # --- 위키 문서 등록 ---

    def on_wiki_drop(self, event):
        self.start_wiki_upload(parse_drop_paths(event.data))

    def browse_wiki_files(self):
        files = filedialog.askopenfilenames(title="위키에 올릴 파일 선택")
        if files:
            self.start_wiki_upload([Path(f) for f in files])

    def browse_wiki_folder(self):
        folder = filedialog.askdirectory(title="위키에 올릴 폴더 선택")
        if folder:
            self.start_wiki_upload([Path(folder)])

    def choose_wiki_category(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        self.busy = True
        self.set_status("분류 조회 중")
        threading.Thread(target=self.run_fetch_wiki_categories, daemon=True).start()

    def run_fetch_wiki_categories(self):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        cats = None
        try:
            site = wiki_upload.get_wiki_site()
            cats = wiki_upload.list_wiki_categories(site)
        except Exception as e:
            self.log(f"[오류] 위키 분류 목록 조회 실패: {e}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))
        if cats is not None:
            self.root.after(0, lambda: self.show_wiki_category_picker(cats))

    def show_wiki_category_picker(self, categories: list[str]):
        win = tk.Toplevel(self.root)
        win.title("위키 분류 선택")
        win.geometry("300x400")
        tk.Label(win, text="목록에서 분류를 선택하세요 (더블클릭으로도 선택)").pack(anchor="w", padx=10, pady=(10, 5))

        frame = tk.Frame(win)
        frame.pack(fill="both", expand=True, padx=10)
        scrollbar = tk.Scrollbar(frame)
        scrollbar.pack(side="right", fill="y")
        listbox = tk.Listbox(frame, yscrollcommand=scrollbar.set)
        for c in categories:
            listbox.insert("end", c)
        listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=listbox.yview)

        def on_select():
            sel = listbox.curselection()
            if sel:
                self.wiki_category_var.set(listbox.get(sel[0]))
                win.destroy()

        tk.Button(win, text="선택", command=on_select).pack(pady=10)
        listbox.bind("<Double-Button-1>", lambda e: on_select())

    def type_wiki_category(self):
        value = simpledialog.askstring(
            "분류 입력", "적용할 분류명을 입력하세요:", initialvalue=self.wiki_category_var.get(), parent=self.root,
        )
        if value is not None and value.strip():
            self.wiki_category_var.set(value.strip())

    def start_wiki_upload(self, paths: list[Path]):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        if not paths:
            return
        self.busy = True
        self.set_status("위키 업로드 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        category = self.wiki_category_var.get().strip()
        upload_attachment = self.wiki_attach_var.get()
        threading.Thread(
            target=self.run_wiki_upload, args=(paths, category, upload_attachment), daemon=True
        ).start()

    def run_wiki_upload(self, paths: list[Path], category: str, upload_attachment: bool):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            wiki_upload.upload_paths_to_wiki(
                paths, category, progress_callback=self.progress_queue.put, upload_attachment=upload_attachment
            )
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    # --- URL 목록으로 위키 등록 ---

    def start_site_upload(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        text = self.site_text.get("1.0", "end").strip()
        if not text:
            self.log("[알림] 제목/URL을 붙여넣으세요.")
            return
        self.busy = True
        self.set_status("URL 위키 업로드 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        category = self.site_category_var.get().strip()
        threading.Thread(target=self.run_site_upload, args=(text, category), daemon=True).start()

    def run_site_upload(self, text: str, category: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            wiki_upload.upload_sites_to_wiki(text, category, progress_callback=self.progress_queue.put)
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))


_single_instance_mutex = None  # 프로세스가 살아있는 동안 뮤텍스 핸들이 계속 참조돼야 하므로 전역에 보관


def _acquire_single_instance_lock() -> bool:
    """이미 실행 중인 인스턴스가 있으면 False, 없으면(=이 프로세스가 최초) True.
    Windows 전용(네임드 뮤텍스) - 다른 OS는 검사 없이 항상 True(실사용 보고 대상이
    Windows exe라 우선 Windows만 처리; macOS는 필요해지면 별도 방식 검토).

    2026-09-06 실사용 보고: exe를 더블클릭했는데 여러 개가 뜬다는 문제 - 이 프로그램에
    "이미 실행 중이면 막기" 장치가 아예 없어서, 창이 뜨기 전 잠깐 사이에 다시 더블클릭하면
    그대로 두 번째 프로세스가 시작되고 있었다. 프로세스 시작 시점에 이름 있는 뮤텍스를
    선점해서, 이미 있으면 안내만 하고 조용히 종료하도록 함."""
    if sys.platform != "win32":
        return True
    import ctypes
    global _single_instance_mutex
    ERROR_ALREADY_EXISTS = 183
    _single_instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "UtinfoVDR_SingleInstance_Mutex")
    return ctypes.windll.kernel32.GetLastError() != ERROR_ALREADY_EXISTS


def main():
    app_logger.info(
        "==== 시작: v%s, platform=%s, frozen=%s, exe=%s ====",
        APP_VERSION, sys.platform, getattr(sys, "frozen", False), sys.executable,
    )
    if not _acquire_single_instance_lock():
        app_logger.info("이미 다른 인스턴스가 실행 중 - 안내 후 종료")
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                "이미 실행 중입니다. 실행 중인 창을 확인해주세요.",
                APP_DISPLAY_NAME,
                0x40,  # MB_ICONINFORMATION
            )
        return
    root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()
    # Tkinter는 버튼 클릭 등 이벤트 콜백에서 발생한 예외를 기본적으로 그냥 stderr에 찍고
    # 넘어가는데, 이 앱은 console=False라 sys.stderr가 devnull이라 그 예외가 완전히
    # 조용히 사라진다 - app.log에는 남도록 재정의(2026-09-06, 원인 불명 실패가 반복
    # 보고돼 이런 "조용히 사라지는" 경로들을 최대한 없애기 위해 추가).
    root.report_callback_exception = lambda exc, val, tb: app_logger.error(
        "Tkinter 콜백에서 예외 발생", exc_info=(exc, val, tb)
    )
    App(root)
    root.mainloop()
    app_logger.info("==== 정상 종료 ====")


if __name__ == "__main__":
    main()
