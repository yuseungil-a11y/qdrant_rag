"""
4.3.0: 이미지 처리(글자 읽기 OCR / 그림 설명 캡션)에 쓰는 로컬 모델 프로그램 연결.

지원 프로그램
- Tesseract: 글자 읽기 전용(파이썬 pytesseract - register.py가 직접 호출, 여기서는 이름·안내만 둔다)
- Ollama: 자체 API. 모델 목록 GET /api/tags -> {"models":[{"name"}]}, 생성 POST /api/generate
  ({"model","prompt","images":[base64],"stream":false} -> {"response"}). 기본 주소 http://localhost:11434
- LM Studio / Jan / llama.cpp(llama-server): OpenAI 호환 API. 모델 목록 GET <기본주소>/models -> {"data":[{"id"}]},
  생성 POST <기본주소>/chat/completions (content 배열에 {"type":"image_url","image_url":{"url":"data:image/..;base64,.."}}).
  기본 주소는 /v1까지 포함해 저장한다(Jan은 API 접두사를 바꿀 수 있어서). LM Studio http://localhost:1234/v1,
  Jan http://127.0.0.1:1337/v1, llama-server는 안내 명령에 --port 8080을 넣어 http://127.0.0.1:8080/v1.
  (2026-12-12 공식 문서 확인. llama-server는 버전에 따라 기본 포트가 다를 수 있어 명령에 포트를 직접 지정하게 안내한다.)

이미지 유출 방지(보안)
- 서버 주소는 http/https면 이 PC·사내·인터넷 모두 허용한다(2026-12-12 사용자 결정 "외부 망도 허용"). 계정정보(user:pw@)·
  쿼리·잘못된 형식은 거부. 이 PC가 아닌 주소는 "외부 전송"으로 표시하고(설정 화면·업로드 로그), 설정 화면에서 저장할 때
  확인창을 띄운다(gui.py). 예전 config.json의 원격 ollama_url은 4.2.0처럼 그대로 쓴다(확인창 없이 로그 표시만).
- 연결 시험·모델 목록은 이미지 없이 GET만 보낸다.
- 리디렉션을 따라가지 않고(3xx는 오류), 환경 변수 프록시를 쓰지 않으며(trust_env=False), 응답 크기와 시간을 제한한다.
- 오류 문구에는 요청 본문(이미지)·API 키를 넣지 않는다. 서버 오류 본문은 짧게 자르고 긴 base64 같은 덩어리는 지운다.

4.7.0: 세 번째 역할 "개념 추출"(ROLE_CONCEPT, 기본 사용 안 함 - concept_enabled가 JSON true일 때만 켬)
- 등록한 문서 조각 본문을 LLM에 보내 회사 개념 목록(서버가 주는 통제 어휘) 안에서 고르게 한다. 엔진 틀(PROVIDERS·
  list_models·check_status·install_hint)은 그대로 쓰고, 개념 역할에만 다음을 더한다.
- 주소 정책 보강: 169.254.0.0/16·100.100.100.200·fd00:ec2::254(클라우드 메타데이터), 0.0.0.0/8, 멀티캐스트,
  브로드캐스트, IPv6 링크 로컬(fe80::/10), 위 IPv4를 담은 IPv6(::ffff:·NAT64 64:ff9b::/96·6to4 2002::/16·
  IPv4-compatible ::/96), 비표준 IP 표기(정수·8진·16진), 비ASCII 호스트는 거부. 외부(인터넷·호스트 이름) 주소는
  concept_allow_external이 JSON true일 때만, https만(concept_complete도 다시 검사).
- 오류 문구에 서버 오류 본문 미리보기(_safe_preview)를 쓰지 않는다(LLM 서버가 입력 본문을 되돌려줄 수 있음) -
  HTTP 상태와 고정 문구만. 생성 응답 크기 상한은 64KB.
- 개념 판정·추출 코드(concept_extract.py)는 기능을 켰을 때(또는 설정 화면의 [시험 추출]을 눌렀을 때)만 import한다.
  이 파일의 개념 관련 함수는 문서 본문 없이 설정값·GET 모델 목록만 다룬다(concept_complete 제외).
"""
from __future__ import annotations

import base64
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import requests

ROLE_OCR = "ocr"
ROLE_CAPTION = "caption"
ROLE_CONCEPT = "concept"  # 4.7.0
# 4.8.0: 개념 역할의 화면 이름 '개념 추출' -> '온톨로지 사용'(코드 식별자·설정 키는 그대로)
ROLE_LABELS = {ROLE_OCR: "글자 읽기", ROLE_CAPTION: "그림 설명", ROLE_CONCEPT: "온톨로지 사용"}

KIND_TESSERACT = "tesseract"
KIND_OLLAMA = "ollama"
KIND_OPENAI = "openai"


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    kind: str
    default_url: str
    download_url: str
    docs_url: str
    start_hint: str  # 프로그램(서버)이 꺼져 있을 때 켜는 방법 한 줄
    model_hint: str  # 모델이 없을 때 받는 방법 한 줄


PROVIDERS: dict[str, Provider] = {
    "tesseract": Provider(
        "tesseract", "Tesseract", KIND_TESSERACT, "",
        "https://github.com/UB-Mannheim/tesseract/wiki", "https://github.com/UB-Mannheim/tesseract/wiki",
        "Tesseract는 서버가 없습니다. 설치만 하면 됩니다(설치 중 Korean 언어 데이터 체크).",
        "설치 프로그램의 'Additional language data'에서 Korean을 체크해 다시 설치하세요.",
    ),
    "ollama": Provider(
        "ollama", "Ollama", KIND_OLLAMA, "http://localhost:11434",
        "https://ollama.com/download", "https://github.com/ollama/ollama/blob/main/docs/api.md",
        "Ollama 프로그램을 실행하세요(설치하면 보통 자동 실행, 안 되면 명령 프롬프트에서 ollama serve).",
        "명령 프롬프트에서 ollama pull <모델> 로 받으세요.",
    ),
    "lmstudio": Provider(
        "lmstudio", "LM Studio", KIND_OPENAI, "http://localhost:1234/v1",
        "https://lmstudio.ai/download", "https://lmstudio.ai/docs/developer/openai-compat",
        "LM Studio의 Developer 화면에서 서버를 켜세요(또는 명령 프롬프트에서 lms server start).",
        "LM Studio에서 비전(이미지) 모델을 검색해 내려받으세요(또는 lms get). 목록에 없으면 서버 설정의 "
        "JIT(필요할 때 불러오기)를 켜거나 모델을 먼저 불러오세요.",
    ),
    "jan": Provider(
        "jan", "Jan", KIND_OPENAI, "http://127.0.0.1:1337/v1",
        "https://jan.ai/download", "https://docs.jan.ai/desktop/api-server",
        "Jan의 설정 > Local API Server에서 서버를 시작하세요(Server Status가 실행 중인지 확인).",
        "Jan의 Hub에서 비전(이미지) 지원 모델을 내려받으세요.",
    ),
    "llamacpp": Provider(
        "llamacpp", "llama.cpp (llama-server)", KIND_OPENAI, "http://127.0.0.1:8080/v1",
        "https://github.com/ggml-org/llama.cpp/releases",
        "https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md",
        "명령 프롬프트에서 llama-server -hf ggml-org/gemma-3-4b-it-GGUF --port 8080 처럼 비전 모델로 서버를 켜세요.",
        "llama-server는 켤 때 지정한 모델 하나를 씁니다. 다른 모델을 쓰려면 -hf <모델>로 다시 켜세요.",
    ),
    # 4.7.0: 개념 추출 전용. vLLM·LocalAI·사내 LLM 등 OpenAI 호환 서버(주소는 /v1까지 직접 입력, 기본값 없음)
    "custom": Provider(
        "custom", "사용자 지정 (OpenAI 호환)", KIND_OPENAI, "",
        "", "",
        "LLM 서버가 켜져 있는지, 주소(…/v1까지)가 맞는지 서버 담당자에게 확인하세요.",
        "서버 담당자에게 쓸 수 있는 모델 이름을 확인하세요.",
    ),
}

OCR_PROVIDER_KEYS = ("tesseract", "ollama", "lmstudio", "jan", "llamacpp")
CAPTION_PROVIDER_KEYS = ("ollama", "lmstudio", "jan", "llamacpp")
CONCEPT_PROVIDER_KEYS = ("ollama", "lmstudio", "jan", "llamacpp", "custom")  # 4.7.0
DEFAULT_PROVIDER = {ROLE_OCR: "tesseract", ROLE_CAPTION: "ollama", ROLE_CONCEPT: "ollama"}

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SCOPE_LOCAL = "local"  # 이 PC
SCOPE_PRIVATE = "private"  # 사내(사설 IP 10/8, 172.16/12, 192.168/16, fc00::/7)
SCOPE_PUBLIC = "public"  # 인터넷이거나 알 수 없음(호스트 이름 포함)

MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # 응답 본문 상한(모델 목록·생성 결과 모두)
LIST_TIMEOUT = (3.0, 8.0)  # (연결, 읽기) 초 - 모델 목록·연결 시험
GENERATE_TIMEOUT = (5.0, 180.0)  # 이미지 설명/글자 읽기 한 번
TRANSLATE_TIMEOUT = (5.0, 60.0)
MAX_TOTAL_SECONDS = 300.0  # 한 요청의 응답 받기 전체 상한(조금씩 오래 흘러나오는 응답 방지)
CONCEPT_MAX_RESPONSE_BYTES = 64 * 1024  # 4.7.0: 개념 추출 생성 응답 상한(짧은 JSON만 받는다)
CONCEPT_TIMEOUT = TRANSLATE_TIMEOUT  # 4.7.0: (연결 5초, 응답 60초) - 글만 보내는 번역과 같은 값

# 오류 종류
ERR_BLOCKED = "blocked"
ERR_CONNECT = "connect"
ERR_TIMEOUT = "timeout"
ERR_REDIRECT = "redirect"
ERR_AUTH = "auth"
ERR_NOT_FOUND = "not_found"
ERR_HTTP = "http"
ERR_TOO_LARGE = "too_large"
ERR_BAD_RESPONSE = "bad_response"
ERR_NO_MODEL = "no_model"


class ModelServerError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


def provider_label(key: str) -> str:
    p = PROVIDERS.get(key)
    return p.label if p else str(key)


def provider_keys_for(role: str) -> tuple[str, ...]:
    if role == ROLE_CONCEPT:
        return CONCEPT_PROVIDER_KEYS
    return OCR_PROVIDER_KEYS if role == ROLE_OCR else CAPTION_PROVIDER_KEYS


def is_server_provider(key: str) -> bool:
    p = PROVIDERS.get(key)
    return p is not None and p.kind in (KIND_OLLAMA, KIND_OPENAI)


# ---------------------------------------------------------------
# 주소 검사·정리
# ---------------------------------------------------------------
def validate_server_url(url: str) -> tuple[bool, str]:
    """(허용 여부, 거부 사유). http/https + 호스트가 있는 주소(계정정보·쿼리 없이)만 허용. 이 PC 밖 주소도 허용."""
    url = (url or "").strip()
    if not url:
        return False, "서버 주소를 입력하세요."
    try:
        parts = urlsplit(url)
        port = parts.port  # 잘못된 포트면 ValueError
    except ValueError:
        return False, "서버 주소 형식이 올바르지 않습니다(예: http://localhost:11434)."
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False, "서버 주소는 http:// 또는 https:// 로 시작해야 합니다(예: http://localhost:11434)."
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return False, "서버 주소에 계정·비밀번호를 넣을 수 없습니다(키는 API 키 칸에 넣으세요)."
    if parts.query or parts.fragment:
        return False, "서버 주소에 ?, # 뒤 내용을 넣을 수 없습니다."
    host = (parts.hostname or "").lower()
    if not host or any(c in host for c in " \\/"):
        return False, "서버 주소 형식이 올바르지 않습니다(예: http://localhost:11434)."
    if port is not None and not (1 <= port <= 65535):
        return False, "포트 번호가 올바르지 않습니다."
    return True, ""


def url_host(url: str) -> str:
    """표시용 호스트[:포트] (계정정보·경로 없이)."""
    try:
        parts = urlsplit((url or "").strip())
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        return host + (f":{parts.port}" if parts.port else "")
    except ValueError:
        return ""


def host_scope(url: str) -> str:
    """이 PC / 사내 / 인터넷(또는 알 수 없음) 구분. DNS 조회 없이 주소 모양만 본다. 확실한 것만 이 PC·사내로 보고
    나머지(모든 호스트 이름, 0.0.0.0, 정수 표기 IP, localhost. 등)는 인터넷일 수 있는 외부로 본다."""
    import ipaddress
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return SCOPE_PUBLIC
    if host in LOCAL_HOSTS:
        return SCOPE_LOCAL
    if not re.fullmatch(r"[0-9a-f:.]+", host) or (":" not in host and host.count(".") != 3):
        return SCOPE_PUBLIC  # 호스트 이름이나 이상한 표기(정수 IP 등)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return SCOPE_PUBLIC
    if ip.is_loopback:
        return SCOPE_LOCAL
    private_nets = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
    if any(ip.version == n.version and ip in n for n in private_nets):
        return SCOPE_PRIVATE
    return SCOPE_PUBLIC


def is_external(url: str) -> bool:
    return host_scope(url) != SCOPE_LOCAL


def transfer_label(url: str) -> str:
    """로그·설정 화면용 전송 대상 표시. 이 PC면 "" (기존 표시 그대로)."""
    if not is_external(url):
        return ""
    return f"{url_host(url)} (외부 전송)"


def external_save_warning(url: str) -> str:
    """이 PC가 아닌 주소를 저장할 때 확인창 문구. 이 PC 주소면 ""."""
    if not is_external(url):
        return ""
    scope = host_scope(url)
    lines = [
        f"전송 대상: {url_host(url)} ({'사내(사설 IP) 주소' if scope == SCOPE_PRIVATE else '인터넷 주소일 수 있음'})",
        "",
        "이 주소는 내 PC가 아닙니다. 등록하는 문서 속 그림(이미지)이 이 서버로 전송됩니다.",
    ]
    if urlsplit(url.strip()).scheme == "http":
        lines.append("http 주소라 암호화되지 않습니다 - 이미지와 API 키(입력한 경우)가 그대로 네트워크로 전달됩니다.")
        if scope == SCOPE_PUBLIC:
            lines.append("인터넷 주소는 https 사용을 권장합니다.")
    lines += ["", "이 서버로 보내도 되는 문서인지 확인했습니까? 저장할까요?"]
    return "\n".join(lines)


def normalize_base_url(provider_key: str, url: str) -> str:
    """끝의 / 를 지우고, Ollama는 예전 설정처럼 /api/generate 까지 적힌 주소에서 기본 주소만 남긴다."""
    url = (url or "").strip().rstrip("/")
    p = PROVIDERS.get(provider_key)
    if p is not None and p.kind == KIND_OLLAMA and "/api/" in url + "/":
        url = (url + "/").split("/api/", 1)[0].rstrip("/")
    return url


def default_url(provider_key: str) -> str:
    p = PROVIDERS.get(provider_key)
    return p.default_url if p else ""


# ---------------------------------------------------------------
# 설정 읽기(config dict -> 역할별 설정). 예전 키(ollama_url / vision_model)와 호환.
# ---------------------------------------------------------------
@dataclass
class RoleSettings:
    role: str
    provider: str
    url: str  # 기본 주소(Ollama: http://host:port, OpenAI 호환: .../v1). Tesseract는 ""
    model: str
    api_key: str = field(default="", repr=False)

    @property
    def label(self) -> str:
        return provider_label(self.provider)


def role_settings(config: dict, role: str) -> RoleSettings:
    if role == ROLE_CONCEPT:  # 4.7.0: 개념 추출은 concept_* 키만 쓴다(그림 설명 설정과 따로 저장)
        provider = str(config.get("concept_provider") or DEFAULT_PROVIDER[ROLE_CONCEPT])
        if provider not in CONCEPT_PROVIDER_KEYS:
            provider = DEFAULT_PROVIDER[ROLE_CONCEPT]
        url = normalize_base_url(provider, str(config.get("concept_url") or "")) or default_url(provider)
        model = str(config.get("concept_model") or "").strip()
        api_key = "" if provider == "ollama" else str(config.get("concept_api_key") or "")
        return RoleSettings(role, provider, url, model, api_key)
    if role == ROLE_CAPTION:
        provider = str(config.get("caption_provider") or DEFAULT_PROVIDER[ROLE_CAPTION])
        if provider not in CAPTION_PROVIDER_KEYS:
            provider = DEFAULT_PROVIDER[ROLE_CAPTION]
        if provider == "ollama":
            # 4.2.0 이하 설정과 같은 값을 쓴다(ollama_url = .../api/generate 전체 주소)
            url = normalize_base_url("ollama", str(config.get("ollama_url") or "")) or default_url("ollama")
        else:
            url = normalize_base_url(provider, str(config.get("caption_url") or "")) or default_url(provider)
        model = str(config.get("vision_model") or "").strip()
        api_key = str(config.get("caption_api_key") or "")
    else:
        provider = str(config.get("ocr_provider") or DEFAULT_PROVIDER[ROLE_OCR])
        if provider not in OCR_PROVIDER_KEYS:
            provider = DEFAULT_PROVIDER[ROLE_OCR]
        if provider == "tesseract":
            url = ""
        else:
            url = normalize_base_url(provider, str(config.get("ocr_url") or "")) or default_url(provider)
        model = str(config.get("ocr_model") or "").strip()
        api_key = str(config.get("ocr_api_key") or "")
    if provider in ("ollama", "tesseract"):
        api_key = ""  # Ollama 로컬 API는 키를 쓰지 않는다
    return RoleSettings(role, provider, url, model, api_key)


def config_updates_for(role: str, provider: str, url: str, model: str, api_key: str = "") -> dict:
    """설정 화면 저장값 -> config.json에 쓸 키. 그림 설명 + Ollama는 예전 키(ollama_url/vision_model)에 쓴다."""
    url = normalize_base_url(provider, url)
    if role == ROLE_CONCEPT:
        return {"concept_provider": provider, "concept_url": url, "concept_model": model.strip(),
                "concept_api_key": "" if provider == "ollama" else api_key}
    if role == ROLE_CAPTION:
        updates = {"caption_provider": provider, "vision_model": model.strip()}
        if provider == "ollama":
            updates["ollama_url"] = url + "/api/generate"
            updates["caption_url"] = ""
            updates["caption_api_key"] = ""
        else:
            updates["caption_url"] = url
            updates["caption_api_key"] = api_key
        return updates
    updates = {"ocr_provider": provider, "ocr_model": model.strip()}
    if provider == "tesseract":
        updates.update({"ocr_url": "", "ocr_api_key": ""})
    else:
        updates["ocr_url"] = url
        updates["ocr_api_key"] = "" if provider == "ollama" else api_key
    return updates


# ---------------------------------------------------------------
# HTTP (리디렉션 X, 프록시 X, 크기·시간 제한)
# ---------------------------------------------------------------
_BLOB_RE = re.compile(r"[A-Za-z0-9+/=_-]{60,}")


_BEARER_RE = re.compile(r"(?i)(bearer|authorization|api[_-]?key|token)([\"']?\s*[:=]?\s*[\"']?\s*)[^\s\"',}]+")


def mask_secret_text(text: str, secrets=()) -> str:
    """오류 문구에서 API 키를 가린다: 넘겨받은 키 값 그대로 + Bearer/api_key/token 뒤의 값."""
    for secret in secrets:
        if secret and len(secret) >= 3:
            text = text.replace(secret, "***")
    return _BEARER_RE.sub(lambda m: m.group(1) + m.group(2) + "***", text)


def _safe_preview(raw: bytes, limit: int = 160, secrets=()) -> str:
    try:
        text = raw[:4000].decode("utf-8", "replace")
    except Exception:
        return ""
    try:
        import json as _json
        data = _json.loads(text)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                err = err.get("message")
            if isinstance(err, str) and err.strip():
                text = err
    except Exception:
        pass
    text = mask_secret_text(text, secrets)  # 자르기 전에 가린다(키 앞부분만 남는 일 방지)
    text = _BLOB_RE.sub("…", text).replace("\n", " ").strip()
    return mask_secret_text(text[:limit], secrets)


def _new_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # HTTP(S)_PROXY 등 환경 프록시·.netrc를 쓰지 않는다
    s.proxies = {}
    return s


def _request_json(method: str, url: str, *, json_body=None, api_key: str = "", timeout=LIST_TIMEOUT,
                  strict: bool = False, max_bytes: int | None = None):
    """strict(4.7.0, 개념 추출 역할): 차단 주소 보강 검사, 오류 문구에 서버 오류 본문 미리보기를 넣지 않음."""
    if max_bytes is None:
        max_bytes = MAX_RESPONSE_BYTES  # 호출할 때 읽는다(시험에서 상한을 바꿀 수 있게 - 기존 동작)
    ok, reason = validate_concept_url(url) if strict else validate_server_url(url)
    if not ok:
        raise ModelServerError(ERR_BLOCKED, reason)
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    session = _new_session()
    try:
        try:
            resp = session.request(method, url, json=json_body, headers=headers, timeout=timeout,
                                   allow_redirects=False, stream=True)
        except requests.exceptions.ConnectTimeout:
            raise ModelServerError(ERR_CONNECT, "연결 안 됨(응답 없음)") from None
        except requests.exceptions.ConnectionError:
            raise ModelServerError(ERR_CONNECT, "연결 안 됨(프로그램이 꺼져 있거나 주소·포트가 다름)") from None
        except requests.exceptions.Timeout:
            raise ModelServerError(ERR_TIMEOUT, "시간 초과") from None
        except requests.exceptions.TooManyRedirects:
            raise ModelServerError(ERR_REDIRECT, "다른 주소로 넘기려 해서 따라가지 않았습니다") from None
        except requests.exceptions.RequestException as e:
            raise ModelServerError(ERR_CONNECT, f"요청 실패({type(e).__name__})") from None
        try:
            body = bytearray()
            deadline = time.monotonic() + MAX_TOTAL_SECONDS
            try:
                for chunk in resp.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise ModelServerError(ERR_TOO_LARGE, "응답이 너무 큽니다")
                    if time.monotonic() > deadline:
                        raise ModelServerError(ERR_TIMEOUT, "시간 초과")
            except requests.exceptions.RequestException:
                raise ModelServerError(ERR_TIMEOUT, "응답을 끝까지 받지 못함(시간 초과 또는 연결 끊김)") from None
            status = resp.status_code
        finally:
            resp.close()
    finally:
        session.close()
    if 300 <= status < 400:
        raise ModelServerError(ERR_REDIRECT, f"다른 주소로 넘기려 해서 따라가지 않았습니다(HTTP {status})")
    if status in (401, 403):
        raise ModelServerError(ERR_AUTH, f"인증 필요(HTTP {status}) - API 키를 확인하세요")
    if status == 404:
        preview = "" if strict else _safe_preview(bytes(body), secrets=(api_key,))
        raise ModelServerError(ERR_NOT_FOUND, "찾을 수 없음(HTTP 404)" + (f": {preview}" if preview else ""))
    if status >= 400:
        preview = "" if strict else _safe_preview(bytes(body), secrets=(api_key,))
        raise ModelServerError(ERR_HTTP, f"HTTP {status}" + (f": {preview}" if preview else ""))
    try:
        import json as _json
        return _json.loads(bytes(body).decode("utf-8"))
    except Exception:
        raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음(JSON 아님)") from None


# ---------------------------------------------------------------
# 모델 목록·상태
# ---------------------------------------------------------------
def list_models(provider_key: str, base_url: str, api_key: str = "", role: str | None = None) -> list[str]:
    p = PROVIDERS[provider_key]
    base = normalize_base_url(provider_key, base_url)
    strict = role == ROLE_CONCEPT
    if p.kind == KIND_OLLAMA:
        data = _request_json("GET", base + "/api/tags", timeout=LIST_TIMEOUT, strict=strict)
        items = data.get("models") if isinstance(data, dict) else None
        key = "name"
    elif p.kind == KIND_OPENAI:
        data = _request_json("GET", base + "/models", api_key=api_key, timeout=LIST_TIMEOUT, strict=strict)
        items = data.get("data") if isinstance(data, dict) else None
        key = "id"
    else:
        return []
    if not isinstance(items, list):
        raise ModelServerError(ERR_BAD_RESPONSE, "모델 목록 형식을 알 수 없음")
    names = []
    for item in items:
        if isinstance(item, dict):
            name = item.get(key) or item.get("model") or item.get("name") or item.get("id")
            if isinstance(name, str) and name.strip() and name not in names:
                names.append(name.strip())
    return names


def model_in_list(provider_key: str, model: str, names: list[str]) -> bool:
    model = (model or "").strip()
    if not model:
        return False
    if model in names:
        return True
    if PROVIDERS[provider_key].kind == KIND_OLLAMA and ":" not in model:
        return f"{model}:latest" in names  # ollama pull moondream -> moondream:latest
    return False


STATE_INSTALLED = "installed"
STATE_MISSING = "missing"
STATE_UNKNOWN = "unknown"
STATE_NOT_SELECTED = "not_selected"
MODEL_STATE_TEXT = {STATE_INSTALLED: "설치됨", STATE_MISSING: "없음", STATE_UNKNOWN: "확인 불가",
                    STATE_NOT_SELECTED: "선택 안 함"}


@dataclass
class ServerStatus:
    provider: str
    running: bool | None  # True 실행 중 / False 꺼짐 / None 확인 불가(주소 차단 등)
    model: str
    model_state: str
    models: list[str] = field(default_factory=list)
    message: str = ""
    error: str = ""  # 4.7.0: 목록을 못 읽었을 때 오류 종류(ERR_*) - 개념 추출 상태 판정용

    @property
    def running_text(self) -> str:
        return {True: "실행 중", False: "꺼짐", None: "확인 불가"}[self.running]

    @property
    def model_text(self) -> str:
        return MODEL_STATE_TEXT.get(self.model_state, self.model_state)

    @property
    def usable(self) -> bool:
        return self.running is True and self.model_state == STATE_INSTALLED

    def summary(self) -> str:
        text = f"{self.running_text}, 모델 {self.model_text}"
        return text + (f" ({self.message})" if self.message else "")


def check_status(provider_key: str, base_url: str, model: str, api_key: str = "",
                 role: str | None = None) -> ServerStatus:
    """프로그램 실행 여부와 선택 모델 설치 여부. 네트워크를 쓰므로 작업 스레드에서 부른다.
    role=ROLE_CONCEPT(4.7.0)면 개념 추출용 주소 정책(차단 주소)과 오류 문구 규칙을 쓴다."""
    model = (model or "").strip()
    try:
        names = list_models(provider_key, base_url, api_key, role=role)
    except ModelServerError as e:
        if e.kind == ERR_BLOCKED:
            return ServerStatus(provider_key, None, model, STATE_UNKNOWN, message=e.message, error=e.kind)
        if e.kind in (ERR_CONNECT,):
            return ServerStatus(provider_key, False, model, STATE_UNKNOWN, message=e.message, error=e.kind)
        if e.kind == ERR_TIMEOUT:
            return ServerStatus(provider_key, None, model, STATE_UNKNOWN, message=e.message, error=e.kind)
        # 응답은 왔지만(인증 필요·형식 다름 등) 목록을 못 읽음 -> 실행 중, 모델 확인 불가
        return ServerStatus(provider_key, True, model, STATE_UNKNOWN, message=e.message, error=e.kind)
    if provider_key == "llamacpp" and not model:
        state = STATE_INSTALLED if names else STATE_MISSING
        msg = "" if names else "불러온 모델이 없습니다"
        return ServerStatus(provider_key, True, model, state, names, msg)
    if not model:
        return ServerStatus(provider_key, True, model, STATE_NOT_SELECTED, names, "모델을 고르세요")
    state = STATE_INSTALLED if model_in_list(provider_key, model, names) else STATE_MISSING
    return ServerStatus(provider_key, True, model, state, names)


# ---------------------------------------------------------------
# 4.4.0: 설정 화면의 "모델 설치 확인" 표시(check_status 결과를 그대로 해석)
# ---------------------------------------------------------------
MARK_OK = "ok"
MARK_MISSING = "missing"
MARK_UNKNOWN = "unknown"


def install_mark(status: ServerStatus, model: str | None = None) -> tuple[str, str]:
    """(표시 문구, 종류). model을 주면 같은 서버의 설치 목록에서 그 모델(예: Ollama 번역 모델)을 본다."""
    if status.running is False:
        return "! 확인 실패 (프로그램이 꺼져 있거나 주소·포트가 다름)", MARK_UNKNOWN
    if status.model_state == STATE_UNKNOWN:
        return "! 확인 실패" + (f" ({status.message[:80]})" if status.message else ""), MARK_UNKNOWN
    if model is None:
        state = status.model_state
    else:
        state = STATE_INSTALLED if model_in_list(status.provider, model, status.models) else STATE_MISSING
    if state == STATE_INSTALLED:
        return "✓ 설치됨", MARK_OK
    if state == STATE_NOT_SELECTED:
        return "모델을 고르세요", MARK_UNKNOWN
    return "✗ 미설치", MARK_MISSING


def other_tags(provider_key: str, model: str, names: list[str]) -> list[str]:
    """Ollama에서 같은 모델의 다른 태그(gemma3를 골랐는데 gemma3:4b만 있는 경우 안내용)."""
    if provider_key != "ollama" or not model:
        return []
    base = model.split(":", 1)[0]
    return [n for n in names if n.split(":", 1)[0] == base and n != model]


def install_hint(provider_key: str, model: str, names: list[str]) -> str:
    """미설치일 때 받는 방법. 프로그램이 모델을 자동으로 받지는 않는다."""
    cmd = model_pull_command(provider_key, model)
    hint = f"{model}: " + (f"명령 프롬프트에서  {cmd}  를 실행해 받으세요." if cmd else PROVIDERS[provider_key].model_hint)
    tags = other_tags(provider_key, model, names)
    if tags:
        hint += f" (설치된 태그: {', '.join(tags[:5])} - 태그까지 같아야 합니다)"
    return hint


# ---------------------------------------------------------------
# 생성(이미지 -> 글)
# ---------------------------------------------------------------
OCR_PROMPT = (
    "Transcribe all text that appears in this image exactly as written, keeping the original language "
    "(for example Korean or English) and line breaks. Output only the transcribed text without any explanation. "
    "If the image contains no text, output nothing."
)


def _openai_content(data) -> str:
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음") from None
    if isinstance(content, list):  # 일부 서버는 [{type:text,text:...}]로 준다
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if content is None:
        return ""
    if not isinstance(content, str):
        raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음")
    return content.strip()


def _resolve_model(settings: RoleSettings) -> str:
    if settings.model:
        return settings.model
    if settings.provider == "llamacpp":  # llama-server는 켤 때 지정한 모델 하나 - 비워 두면 그 모델을 쓴다
        names = list_models(settings.provider, settings.url, settings.api_key)
        if names:
            return names[0]
    raise ModelServerError(ERR_NO_MODEL, "모델이 선택되지 않았습니다")


def describe_image(settings: RoleSettings, image_bytes: bytes, mime: str, prompt: str,
                   timeout=GENERATE_TIMEOUT) -> str:
    """이미지와 지시문을 모델에 보내 글을 받는다. 실패하면 ModelServerError."""
    p = PROVIDERS.get(settings.provider)
    if p is None or p.kind not in (KIND_OLLAMA, KIND_OPENAI):
        raise ModelServerError(ERR_BAD_RESPONSE, "이미지 모델 프로그램이 아닙니다")
    base = normalize_base_url(settings.provider, settings.url)
    ok, reason = validate_server_url(base)
    if not ok:
        raise ModelServerError(ERR_BLOCKED, reason)
    model = _resolve_model(settings)
    b64 = base64.b64encode(image_bytes).decode("ascii")
    if p.kind == KIND_OLLAMA:
        data = _request_json("POST", base + "/api/generate", timeout=timeout,
                             json_body={"model": model, "prompt": prompt, "images": [b64], "stream": False})
        if not isinstance(data, dict):
            raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음")
        return str(data.get("response") or "").strip()
    body = {
        "model": model,
        "stream": False,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}],
    }
    return _openai_content(_request_json("POST", base + "/chat/completions", json_body=body,
                                         api_key=settings.api_key, timeout=timeout))


def generate_text(settings: RoleSettings, prompt: str, model: str | None = None, timeout=TRANSLATE_TIMEOUT) -> str:
    """글만 보내 글을 받는다(캡션 번역용). model을 주면 그 모델(예: Ollama 번역 모델)을 쓴다."""
    p = PROVIDERS[settings.provider]
    base = normalize_base_url(settings.provider, settings.url)
    use_model = (model or "").strip() or _resolve_model(settings)
    if p.kind == KIND_OLLAMA:
        data = _request_json("POST", base + "/api/generate", timeout=timeout,
                             json_body={"model": use_model, "prompt": prompt, "stream": False})
        if not isinstance(data, dict):
            raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음")
        return str(data.get("response") or "").strip()
    body = {"model": use_model, "stream": False, "messages": [{"role": "user", "content": prompt}]}
    return _openai_content(_request_json("POST", base + "/chat/completions", json_body=body,
                                         api_key=settings.api_key, timeout=timeout))


def model_pull_command(provider_key: str, model: str) -> str:
    """모델 받기 명령(복사용). 공식 명령이 확인된 Ollama만 준다."""
    model = (model or "").strip()
    if provider_key == "ollama" and model and not model.startswith("-") and \
            re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
        return f"ollama pull {model}"
    return ""


# ---------------------------------------------------------------
# 4.7.0: 개념 추출 역할 - 켜짐 판정, 주소 정책, 전송 경고, 생성 호출, 점검, 상태 박스 판정(순수 함수)
# ---------------------------------------------------------------
CONCEPT_DEFAULT_THRESHOLD = 0.5


def concept_enabled(config) -> bool:
    """개념 추출 사용 여부. config.json의 "concept_enabled"가 JSON true(파이썬 True)일 때만 켬.
    키 없음·false·문자열 "true"·숫자 1·깨진 설정(dict 아님)은 모두 꺼짐."""
    return isinstance(config, dict) and config.get("concept_enabled") is True


def concept_allow_external(config) -> bool:
    """외부(인터넷·호스트 이름) 주소로 문서 조각 본문 전송 허용. JSON true일 때만."""
    return isinstance(config, dict) and config.get("concept_allow_external") is True


def concept_threshold(config) -> float:
    """채택할 최소 신뢰도(0~1). 없거나 잘못된 값이면 0.5."""
    value = config.get("concept_threshold") if isinstance(config, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return CONCEPT_DEFAULT_THRESHOLD
    value = float(value)
    if value != value or not (0.0 <= value <= 1.0):  # NaN·범위 밖
        return CONCEPT_DEFAULT_THRESHOLD
    return value


# 서버 wiki_client._blocked_ip와 같은 목록(설계 8.6.1 보강 2)
_CONCEPT_BLOCKED_NETS = ("169.254.0.0/16", "100.100.100.200/32", "fd00:ec2::254/128", "0.0.0.0/8",
                         "255.255.255.255/32")


_NAT64_NET = "64:ff9b::/96"  # 4.7.0 QA L2: 끝 32비트에 IPv4를 넣는 주소들
_IPV4_COMPAT_NET = "::/96"  # IPv4-compatible(::a9fe:a9fe) - ::와 ::1은 제외하고 본다


def _embedded_ipv4(ip):
    """IPv6 주소 안에 들어 있는 IPv4(매핑 ::ffff:, NAT64 64:ff9b::/96, 6to4 2002::/16, IPv4-compatible ::/96).
    없으면 None."""
    import ipaddress
    if ip.version != 6:
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    plain = ipaddress.IPv6Address(int(ip))  # 영역 ID(%eth0) 제거
    if plain in ipaddress.ip_network(_NAT64_NET):
        return ipaddress.IPv4Address(int(plain) & 0xFFFFFFFF)
    if plain in ipaddress.ip_network(_IPV4_COMPAT_NET) and int(plain) > 1:
        return ipaddress.IPv4Address(int(plain) & 0xFFFFFFFF)
    return None


def _concept_blocked_ip(ip) -> bool:
    import ipaddress
    embedded = _embedded_ipv4(ip)
    if embedded is not None and _concept_blocked_ip(embedded):
        return True
    if ip.is_multicast or ip.is_unspecified:
        return True
    if ip.version == 6 and ip.is_link_local:  # fe80::/10 (IPv4 링크 로컬 169.254/16은 아래 목록)
        return True
    return any(ip.version == n.version and ip in n
               for n in (ipaddress.ip_network(x) for x in _CONCEPT_BLOCKED_NETS))


def concept_blocked_reason(url: str) -> str:
    """개념 추출에서 거부하는 주소면 사유, 아니면 "". 주소 모양만 본다(DNS 조회 없음)."""
    import ipaddress
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return "서버 주소 형식이 올바르지 않습니다."
    if not host:
        return "서버 주소 형식이 올바르지 않습니다."
    if not host.isascii():
        return "서버 주소에 한글 등 비ASCII 글자를 쓸 수 없습니다(국제 도메인은 xn-- 형식으로 입력)."
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if _concept_blocked_ip(ip):
            return ("이 주소(링크 로컬·클라우드 메타데이터·0.0.0.0·멀티캐스트·브로드캐스트, 이를 담은 IPv6 주소)는 "
                    "온톨로지 사용(개념 분류)에 쓸 수 없습니다.")
        return ""
    # 정수(2852039166)·8진(0251.0376...)·16진(0xa9.0xfe...) 같은 비표준 IP 표기는 운영체제가 IP로 해석할 수 있어 거부
    if re.fullmatch(r"[0-9.]+", host) or re.fullmatch(r"(0x[0-9a-f]*|[0-9]+)(\.(0x[0-9a-f]*|[0-9]+))*\.?", host):
        return "IP 주소는 점 4개로 구분한 표준 표기(예: 192.168.0.10)로 입력하세요."
    return ""


def validate_concept_url(url: str) -> tuple[bool, str]:
    """개념 추출용 주소 검사: 기존 validate_server_url + 차단 주소·비표준 IP·비ASCII 호스트 거부."""
    ok, reason = validate_server_url(url)
    if not ok:
        return ok, reason
    reason = concept_blocked_reason(url)
    return (False, reason) if reason else (True, "")


CONCEPT_SCOPE_LABELS = {SCOPE_LOCAL: "이 PC", SCOPE_PRIVATE: "사내", SCOPE_PUBLIC: "외부"}

POLICY_OK = "ok"
POLICY_INVALID = "invalid"  # 형식 오류·차단 주소 -> 실패(빨강)
POLICY_NEED_ALLOW = "need_allow"  # 외부 주소인데 전송 허용 안 함 -> 주의(주황)
POLICY_HTTP_PUBLIC = "http_public"  # 외부 주소인데 http -> 실패(빨강)


def concept_url_policy(url: str, allow_external: bool) -> tuple[str, str]:
    """(POLICY_*, 사유). 이 PC·사내는 허용, 외부는 allow_external(정확히 True)일 때만 https로만 허용."""
    ok, reason = validate_concept_url(url)
    if not ok:
        return POLICY_INVALID, reason
    if host_scope(url) == SCOPE_PUBLIC:
        if allow_external is not True:
            return POLICY_NEED_ALLOW, "외부 주소 – '외부 주소로 문서 내용 전송 허용'을 켜야 씁니다"
        if urlsplit(url.strip()).scheme != "https":
            return POLICY_HTTP_PUBLIC, "외부 주소는 https만 쓸 수 있습니다"
    return POLICY_OK, ""


def concept_save_warning(url: str) -> str:
    """개념 추출 주소를 저장할 때 확인창 문구(이미지용 external_save_warning과 별도). 이 PC 주소면 ""."""
    if not is_external(url):
        return ""
    scope = host_scope(url)
    lines = [
        f"전송 대상: {url_host(url)} ({'사내(사설 IP) 주소' if scope == SCOPE_PRIVATE else '외부(인터넷일 수 있는) 주소'})",
        "",
        "이 주소는 내 PC가 아닙니다. 온톨로지 사용을 켜면 등록한 문서 조각의 본문(글자 내용)이 이 LLM 서버로 전송됩니다.",
        "LLM 서버가 받은 본문을 기록(로그)으로 남길 수 있으니 서버 운영 정책을 확인하세요.",
    ]
    if urlsplit(url.strip()).scheme == "http":
        lines.append("http 주소라 암호화되지 않습니다 - 문서 본문과 API 키(입력한 경우)가 그대로 네트워크로 전달됩니다.")
    if scope == SCOPE_PUBLIC:
        lines.append("외부 주소는 '외부 주소로 문서 내용 전송 허용'을 켜고 https 주소일 때만 씁니다.")
    lines += ["", "이 서버로 문서 본문을 보내도 되는지 확인했습니까? 저장할까요?"]
    return "\n".join(lines)


CONCEPT_TRANSFER_NOTICE = (
    "온톨로지 사용을 켜면 등록한 문서 조각의 본문(글자 내용)이 아래 LLM 서버로 전송됩니다. 기본값인 이 PC(localhost) "
    "주소는 PC 밖으로 나가지 않지만, 사내·외부 주소를 쓰면 문서 본문이 그 서버로 갑니다. 외부 주소는 기본으로 막혀 "
    "있고 '외부 주소로 문서 내용 전송 허용'을 켠 경우에만 https로 씁니다. 문서 본문·API 키는 화면과 로그에 남기지 않습니다."
)
CONCEPT_KEY_NOTICE = "API 키는 config.json에 평문(암호화하지 않은 글자)으로 저장됩니다. config.json을 남과 공유하지 마세요."


def concept_complete(settings: RoleSettings, prompt: str, *, max_tokens: int = 400,
                     timeout=CONCEPT_TIMEOUT, allow_external: bool = False) -> str:
    """개념 추출 프롬프트(글만)를 보내 원문 응답을 받는다. 호출하는 쪽이 주소 정책을 먼저 확인하지만, 이 함수도
    concept_url_policy(외부 주소는 allow_external이 정확히 True이고 https일 때만)를 다시 검사한다(이중 방어).
    온도 0, 스트리밍 없음, 응답 64KB 상한, 오류 문구에 서버 오류 본문을 넣지 않는다."""
    p = PROVIDERS.get(settings.provider)
    if p is None or p.kind not in (KIND_OLLAMA, KIND_OPENAI):
        raise ModelServerError(ERR_BAD_RESPONSE, "온톨로지 사용(개념 분류)에 쓸 수 없는 프로그램입니다")
    base = normalize_base_url(settings.provider, settings.url)
    policy, reason = concept_url_policy(base, allow_external)
    if policy != POLICY_OK:
        raise ModelServerError(ERR_BLOCKED, reason)
    model = settings.model
    if not model and settings.provider == "llamacpp":
        names = list_models(settings.provider, base, settings.api_key, role=ROLE_CONCEPT)
        model = names[0] if names else ""
    if not model:
        raise ModelServerError(ERR_NO_MODEL, "모델이 선택되지 않았습니다")
    if p.kind == KIND_OLLAMA:
        data = _request_json("POST", base + "/api/generate", timeout=timeout, strict=True,
                             max_bytes=CONCEPT_MAX_RESPONSE_BYTES,
                             # think=False: qwen3.5 같은 추론 모델은 생각에 num_predict를 다 써 빈 답을 준다(4.7.1)
                             json_body={"model": model, "prompt": prompt, "stream": False, "format": "json",
                                        "think": False, "options": {"temperature": 0, "num_predict": max_tokens}})
        if not isinstance(data, dict):
            raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음")
        return str(data.get("response") or "")
    body = {"model": model, "stream": False, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}]}
    return _openai_content(_request_json("POST", base + "/chat/completions", json_body=body, strict=True,
                                         max_bytes=CONCEPT_MAX_RESPONSE_BYTES,
                                         api_key=settings.api_key, timeout=timeout))


STATUS_OK = "ok"  # 초록: 정상(서버 실행 중, 모델 있음)
STATUS_WARN = "warn"  # 주황: 주의(모델 없음·선택 안 함, 외부 주소 허용 필요, 시험 추출 형식 문제)
STATUS_FAIL = "fail"  # 빨강: 실패(서버 꺼짐·연결 실패·인증 실패·주소 거부)
STATUS_OFF = "off"  # 회색: 사용 안 함·점검 전
STATUS_CHECKING = "checking"  # 파랑: 점검 중
STATUS_ICONS = {STATUS_OK: "✓", STATUS_WARN: "!", STATUS_FAIL: "✗", STATUS_OFF: "–", STATUS_CHECKING: "…"}


@dataclass
class ConceptCheck:
    """개념 추출 점검 결과(문서 본문·키 없음)."""
    kind: str  # STATUS_OK / STATUS_WARN / STATUS_FAIL
    headline: str  # 상태 박스 첫 줄(기호 뒤)
    reason: str = ""  # 한 줄 사유
    checked_at: float = 0.0  # time.time()
    models: list[str] = field(default_factory=list)
    signature: tuple = ()  # 점검한 설정(엔진·주소·모델·외부 허용) - 설정이 바뀌면 결과를 다시 쓰지 않는다

    @property
    def usable(self) -> bool:
        return self.kind == STATUS_OK


def _key_fingerprint(api_key: str) -> str:
    """4.8.0(QA 보통 a): 키 값 자체 대신 짧은 지문(SHA-256 앞 12자리, 메모리에만). 키가 없으면 ""."""
    if not api_key:
        return ""
    import hashlib
    return hashlib.sha256(("concept-key:" + str(api_key)).encode("utf-8")).hexdigest()[:12]


def concept_signature(settings: RoleSettings, allow_external: bool) -> tuple:
    """점검 결과가 어떤 설정에 대한 것인지. 키는 값 대신 지문만 넣는다(4.8.0: 예전에는 입력 여부만 봐서, 저장하지
    않은 다른 키로 [점검]을 통과해도 저장된 설정의 결과로 인정되던 허점이 있었음)."""
    return (settings.provider, normalize_base_url(settings.provider, settings.url), settings.model,
            _key_fingerprint(settings.api_key), allow_external is True)


def concept_check(settings: RoleSettings, allow_external: bool, *, status_fn=None, now_fn=time.time) -> ConceptCheck:
    """점검 1~3단계: 설정 형식(주소 검증·차단 주소·범위·외부 허용) → LLM 서버 연결(GET 모델 목록, 문서 없음) → 모델 존재.
    게이트웨이 개념 기능 확인(4~5단계)은 서버 4.28.0 배포 뒤에 붙인다. 네트워크를 쓰므로 작업 스레드에서 부른다."""
    sig = concept_signature(settings, allow_external)
    now = now_fn()
    policy, reason = concept_url_policy(settings.url, allow_external)
    if policy == POLICY_INVALID:
        return ConceptCheck(STATUS_FAIL, "주소 형식 오류", reason, now, signature=sig)
    if policy == POLICY_HTTP_PUBLIC:
        return ConceptCheck(STATUS_FAIL, "외부 주소는 https만 가능", reason, now, signature=sig)
    if policy == POLICY_NEED_ALLOW:
        return ConceptCheck(STATUS_WARN, "외부 주소 – 전송 허용 필요", reason, now, signature=sig)
    status_fn = status_fn or check_status
    st = status_fn(settings.provider, settings.url, settings.model, settings.api_key, role=ROLE_CONCEPT)
    secrets = (settings.api_key,)
    if st.running is False:
        p = PROVIDERS.get(settings.provider)
        return ConceptCheck(STATUS_FAIL, "LLM 서버에 연결되지 않음",
                            "LLM 서버 꺼짐 – " + (p.start_hint if p else "프로그램을 실행하세요"), now, signature=sig)
    if st.running is None:
        if st.error == ERR_TIMEOUT:
            return ConceptCheck(STATUS_FAIL, "응답 없음(시간 초과)", "LLM 서버가 제때 응답하지 않았습니다", now,
                                signature=sig)
        return ConceptCheck(STATUS_FAIL, "연결 확인 불가", mask_secret_text(st.message, secrets), now, signature=sig)
    if st.model_state == STATE_UNKNOWN:
        if st.error == ERR_AUTH:
            return ConceptCheck(STATUS_FAIL, "인증 실패", "인증 실패 – API 키를 확인하세요", now, signature=sig)
        return ConceptCheck(STATUS_FAIL, "모델 목록을 읽지 못함", mask_secret_text(st.message, secrets), now,
                            signature=sig)
    if st.model_state == STATE_NOT_SELECTED:
        return ConceptCheck(STATUS_WARN, "모델을 고르세요", "[설치 목록 불러오기] 후 모델을 고르세요", now,
                            list(st.models), sig)
    if st.model_state == STATE_MISSING:
        return ConceptCheck(STATUS_WARN, "모델 없음", install_hint(settings.provider, settings.model, st.models), now,
                            list(st.models), sig)
    note = ""
    if host_scope(settings.url) != SCOPE_LOCAL and urlsplit(settings.url.strip()).scheme == "http":
        note = "http 주소라 문서 본문이 암호화되지 않고 전송됩니다"
    return ConceptCheck(STATUS_OK, "LLM 서버·모델 확인됨", note or "LLM 서버가 켜져 있고 모델이 설치되어 있습니다", now,
                        list(st.models), sig)


def concept_status_view(*, enabled: bool, settings: RoleSettings, check: ConceptCheck | None = None,
                        checking: bool = False, step: str = "") -> tuple[str, list[str]]:
    """상태 박스 내용(GUI와 분리한 순수 함수). (STATUS_*, 줄 목록). 키·주소 경로·문서 내용은 넣지 않는다.
    줄: 기호+상태 / 엔진·범위 / 모델 / 마지막 점검 / 한 줄 사유(있을 때)."""
    scope = CONCEPT_SCOPE_LABELS.get(host_scope(settings.url), "외부")
    engine_line = f"엔진: {provider_label(settings.provider)} · 범위: {scope}"
    model_line = "모델: " + (settings.model or "선택 안 함")
    secrets = (settings.api_key,)
    if checking:
        kind = STATUS_CHECKING
        first = "점검 중" + (f" ({step})" if step else "")
        reason = ""
    elif check is None:
        kind = STATUS_OFF
        first = "사용 안 함" if not enabled else "점검 전"
        reason = "" if enabled else "기능이 꺼져 있어 점검·LLM 호출을 하지 않습니다"
    else:
        kind = check.kind
        first = check.headline + ("" if enabled else " (기능은 꺼져 있음)")
        reason = check.reason
    when = "없음"
    if check is not None and check.checked_at and not checking:
        when = time.strftime("%m-%d %H:%M", time.localtime(check.checked_at))
    lines = [f"{STATUS_ICONS[kind]} {first}", engine_line, model_line, f"마지막 점검: {when}"]
    if reason:
        lines.append(mask_secret_text(" ".join(str(reason).split()), secrets))
    return kind, lines
