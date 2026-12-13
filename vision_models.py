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
ROLE_LABELS = {ROLE_OCR: "글자 읽기", ROLE_CAPTION: "그림 설명"}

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
}

OCR_PROVIDER_KEYS = ("tesseract", "ollama", "lmstudio", "jan", "llamacpp")
CAPTION_PROVIDER_KEYS = ("ollama", "lmstudio", "jan", "llamacpp")
DEFAULT_PROVIDER = {ROLE_OCR: "tesseract", ROLE_CAPTION: "ollama"}

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SCOPE_LOCAL = "local"  # 이 PC
SCOPE_PRIVATE = "private"  # 사내(사설 IP 10/8, 172.16/12, 192.168/16, fc00::/7)
SCOPE_PUBLIC = "public"  # 인터넷이거나 알 수 없음(호스트 이름 포함)

MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # 응답 본문 상한(모델 목록·생성 결과 모두)
LIST_TIMEOUT = (3.0, 8.0)  # (연결, 읽기) 초 - 모델 목록·연결 시험
GENERATE_TIMEOUT = (5.0, 180.0)  # 이미지 설명/글자 읽기 한 번
TRANSLATE_TIMEOUT = (5.0, 60.0)
MAX_TOTAL_SECONDS = 300.0  # 한 요청의 응답 받기 전체 상한(조금씩 오래 흘러나오는 응답 방지)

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


def _request_json(method: str, url: str, *, json_body=None, api_key: str = "", timeout=LIST_TIMEOUT):
    ok, reason = validate_server_url(url)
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
                    if len(body) > MAX_RESPONSE_BYTES:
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
        preview = _safe_preview(bytes(body), secrets=(api_key,))
        raise ModelServerError(ERR_NOT_FOUND, "찾을 수 없음(HTTP 404)" + (f": {preview}" if preview else ""))
    if status >= 400:
        preview = _safe_preview(bytes(body), secrets=(api_key,))
        raise ModelServerError(ERR_HTTP, f"HTTP {status}" + (f": {preview}" if preview else ""))
    try:
        import json as _json
        return _json.loads(bytes(body).decode("utf-8"))
    except Exception:
        raise ModelServerError(ERR_BAD_RESPONSE, "응답 형식을 알 수 없음(JSON 아님)") from None


# ---------------------------------------------------------------
# 모델 목록·상태
# ---------------------------------------------------------------
def list_models(provider_key: str, base_url: str, api_key: str = "") -> list[str]:
    p = PROVIDERS[provider_key]
    base = normalize_base_url(provider_key, base_url)
    if p.kind == KIND_OLLAMA:
        data = _request_json("GET", base + "/api/tags", timeout=LIST_TIMEOUT)
        items = data.get("models") if isinstance(data, dict) else None
        key = "name"
    elif p.kind == KIND_OPENAI:
        data = _request_json("GET", base + "/models", api_key=api_key, timeout=LIST_TIMEOUT)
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


def check_status(provider_key: str, base_url: str, model: str, api_key: str = "") -> ServerStatus:
    """프로그램 실행 여부와 선택 모델 설치 여부. 네트워크를 쓰므로 작업 스레드에서 부른다."""
    model = (model or "").strip()
    try:
        names = list_models(provider_key, base_url, api_key)
    except ModelServerError as e:
        if e.kind == ERR_BLOCKED:
            return ServerStatus(provider_key, None, model, STATE_UNKNOWN, message=e.message)
        if e.kind in (ERR_CONNECT,):
            return ServerStatus(provider_key, False, model, STATE_UNKNOWN, message=e.message)
        if e.kind == ERR_TIMEOUT:
            return ServerStatus(provider_key, None, model, STATE_UNKNOWN, message=e.message)
        # 응답은 왔지만(인증 필요·형식 다름 등) 목록을 못 읽음 -> 실행 중, 모델 확인 불가
        return ServerStatus(provider_key, True, model, STATE_UNKNOWN, message=e.message)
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
