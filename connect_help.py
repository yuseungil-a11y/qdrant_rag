r"""
4.2.0: "도움말 > VS Code의 Claude에 RAG 저장소 연결하기" 안내 창이 쓰는 순수 로직(화면 없음 - 시험 대상).

- 설정(config.json)의 개인/공용 저장소 주소(`mcp_url`/`mcp_url_shared`, 서버 주소와 본인 키가 함께 들어 있음)를
  검증해 클립보드용 URL과 `claude mcp add` 명령을 만든다. 서버 주소는 설정값에서만 가져오고 코드에 넣지 않는다.
- 화면 표시용으로는 키를 가린 주소(`?key=****`)만 쓴다. 실제 값이 든 문자열은 클립보드에만 넣고, 로그·예외 메시지에
  남기지 않는다(이 모듈은 로그를 남기지 않으며, 오류 사유 문구에도 주소·키를 넣지 않는다).
- 셸 삽입 방지: 주소를 다시 조립하면서 호스트·경로·쿼리를 허용 문자로 제한하고 키 값은 퍼센트 인코딩(RFC 3986
  unreserved 외 전부)한다. 그 결과 주소에는 PowerShell·bash 큰따옴표 안에서 특별한 뜻을 갖는 문자
  (`$`, 백틱, `"`, `\`, `!`, 공백 등)가 남지 않는다. 마지막에 명령 전체를 허용 문자 정규식으로 한 번 더 확인한다.
- 그림 등 리소스 경로는 PyInstaller frozen(onedir `_internal`, macOS .app 포함)에서도 동작하게 `sys._MEIPASS`를 쓴다.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

# 안내 창 그림 폴더(저장소의 help_images/, 빌드 시 _internal/help_images/로 들어감 - qdrant_register_gui.spec)
HELP_IMAGE_DIR_NAME = "help_images"

# claude mcp add에 쓸 서버 이름(영문 소문자·숫자·하이픈만 - 셸 안전)
SERVER_NAMES = {"personal": "utinfo-rag-personal", "shared": "utinfo-rag-shared"}
STORE_LABELS = {"personal": "개인 저장소", "shared": "공용 저장소"}

MASK = "****"

# 호스트: 영숫자·점·하이픈(+선택 포트). 경로: RFC 3986 unreserved + "/". 그 외 문자가 있으면 거부한다
# (퍼센트 인코딩된 경로도 거부 - 사내 서버 주소는 항상 단순한 형태이므로 애매한 입력은 받지 않는다).
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?(?::[0-9]{1,5})?")
_PATH_RE = re.compile(r"[A-Za-z0-9/._~\-]*")
_PARAM_NAME_RE = re.compile(r"[A-Za-z0-9._~\-]+")
_SERVER_NAME_RE = re.compile(r"[a-z0-9][a-z0-9\-]{0,63}")
# 조립이 끝난 URL/명령에 남아도 되는 문자 - 셸(PowerShell/bash/zsh) 큰따옴표 안에서 특별한 의미가 없는 것만.
_SAFE_URL_RE = re.compile(r"https?://[A-Za-z0-9.\-:/._~%?&=]+")
_KEY_MAX_LEN = 512

# 화면에 보여줄 수 있는 실패 사유(주소·키 값을 절대 넣지 않는 고정 문구만)
REASON_NOT_SET = "not_set"
REASON_INVALID = "invalid"
REASON_NO_KEY = "no_key"
REASON_MESSAGES = {
    REASON_NOT_SET: "주소가 설정되지 않았습니다.",
    REASON_INVALID: "설정된 주소 형식을 확인할 수 없습니다.",
    REASON_NO_KEY: "주소에 키(key=...)가 없습니다.",
}


class ConnectInfo:
    """한 저장소의 연결 정보. url/command 등 실제 키가 든 값은 repr에 나오지 않는다(실수로 로그에 남지 않게)."""

    __slots__ = ("store", "ok", "reason", "display_url", "_url", "server_name")

    def __init__(self, store: str, ok: bool, reason: str | None = None, display_url: str = "",
                 url: str = "", server_name: str = ""):
        self.store = store
        self.ok = ok
        self.reason = reason
        self.display_url = display_url
        self._url = url
        self.server_name = server_name

    @property
    def url(self) -> str:
        """키가 든 실제 주소 - 클립보드에만 넣을 것."""
        return self._url

    @property
    def reason_text(self) -> str:
        return REASON_MESSAGES.get(self.reason or "", "")

    def command(self) -> str:
        """`claude` 명령이 있는 PC용 명령(키 포함 - 클립보드 전용)."""
        return build_mcp_add_command(self.server_name, self._url) if self.ok else ""

    def command_bundled_windows(self) -> str:
        """`claude` 명령이 없는 Windows PC용 - VS Code 확장에 들어 있는 claude.exe를 찾아 실행(PowerShell 전용)."""
        return build_bundled_windows_command(self.server_name, self._url) if self.ok else ""

    def display_command(self) -> str:
        return build_mcp_add_command(self.server_name, self.display_url) if self.ok else ""

    def __repr__(self) -> str:  # 키가 든 _url은 절대 넣지 않는다
        return "ConnectInfo(store=%r, ok=%r, reason=%r, display_url=%r)" % (
            self.store, self.ok, self.reason, self.display_url)

    __str__ = __repr__


def _quote_component(value: str) -> str:
    """RFC 3986 unreserved(A-Z a-z 0-9 - . _ ~) 외 전부 퍼센트 인코딩(UTF-8)."""
    return quote(value, safe="-._~")


def parse_store_url(raw_url, store: str = "personal") -> ConnectInfo:
    """설정값(주소)을 검증하고 셸에 안전한 형태로 다시 조립한다. 실패 사유에는 값을 넣지 않는다."""
    server_name = SERVER_NAMES.get(store, "utinfo-rag")
    if not isinstance(raw_url, str) or not raw_url.strip():
        return ConnectInfo(store, False, REASON_NOT_SET, server_name=server_name)
    text = raw_url.strip()
    # 예전 기본값/예시(설정 화면 플레이스홀더)가 남아 있으면 미설정으로 본다(register._is_placeholder_url과 같은 기준
    # + 설정 화면 예시 문구 "발급키 입력").
    if "REPLACE_ME" in text or "example.com" in text or "발급키" in text:
        return ConnectInfo(store, False, REASON_NOT_SET, server_name=server_name)
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    try:
        parts = urlsplit(text)
        scheme = parts.scheme.lower()
        netloc = parts.netloc
    except ValueError:
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    if scheme not in ("https", "http") or not netloc or "@" in netloc:
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    if not _HOST_RE.fullmatch(netloc) or not _PATH_RE.fullmatch(parts.path or ""):
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    try:
        params = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    keys = [v for k, v in params if k == "key"]
    if len(keys) > 1:
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    if not keys or not keys[0]:
        return ConnectInfo(store, False, REASON_NO_KEY, server_name=server_name)
    key = keys[0]
    if len(key) > _KEY_MAX_LEN or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)

    query_real, query_masked = [], []
    for name, value in params:
        if not _PARAM_NAME_RE.fullmatch(name):
            return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
        if name == "key":
            query_real.append("key=" + _quote_component(value))
            query_masked.append("key=" + MASK)
        else:
            # 키 외 쿼리 값도 키일 수 있으므로(예: api_key=) 화면에서는 모두 가린다.
            query_real.append(name + "=" + _quote_component(value))
            query_masked.append(name + "=" + MASK)
    base = "%s://%s%s" % (scheme, netloc, parts.path or "")
    url = base + "?" + "&".join(query_real)
    display_url = base + "?" + "&".join(query_masked)
    if not _SAFE_URL_RE.fullmatch(url):  # 방어선 - 위 조립이 맞으면 항상 통과
        return ConnectInfo(store, False, REASON_INVALID, server_name=server_name)
    return ConnectInfo(store, True, None, display_url=display_url, url=url, server_name=server_name)


def _check_command_parts(server_name: str, url: str) -> None:
    if not _SERVER_NAME_RE.fullmatch(server_name or ""):
        raise ValueError("서버 이름 형식 오류")
    if not (_SAFE_URL_RE.fullmatch(url or "") or _is_masked_display(url)):
        raise ValueError("주소 형식 오류")  # 값은 넣지 않는다


def _is_masked_display(url: str) -> bool:
    return bool(url) and _SAFE_URL_RE.fullmatch(url.replace(MASK, "x")) is not None


def build_mcp_add_command(server_name: str, url: str) -> str:
    """`claude mcp add --transport http --scope user <이름> "<URL>"` (claude mcp add --help, Claude Code 2.1.346에서
    `--transport http`/`--scope user` 확인). 주소는 parse_store_url()이 만든 안전한 값만 받는다."""
    _check_command_parts(server_name, url)
    return 'claude mcp add --transport http --scope user %s "%s"' % (server_name, url)


# VS Code의 Claude 확장은 claude.exe를 자체 포함한다(확장 README: "It brings its own copy of Claude Code").
# Windows에서 확인한 위치: %USERPROFILE%\.vscode\extensions\anthropic.claude-code-<버전>-win32-x64\resources\native-binary\claude.exe
# 버전 폴더가 여러 개일 수 있어 가장 최근 것을 고른다. PowerShell 전용(VS Code Windows 기본 터미널).
BUNDLED_CLAUDE_PS_EXPR = (
    '& (Get-ChildItem "$env:USERPROFILE\\.vscode\\extensions\\anthropic.claude-code-*\\resources\\native-binary\\claude.exe"'
    " | Sort-Object LastWriteTime | Select-Object -Last 1).FullName"
)


def build_bundled_windows_command(server_name: str, url: str) -> str:
    _check_command_parts(server_name, url)
    return '%s mcp add --transport http --scope user %s "%s"' % (BUNDLED_CLAUDE_PS_EXPR, server_name, url)


def store_infos(config: dict) -> dict[str, ConnectInfo]:
    """config(dict)의 mcp_url/mcp_url_shared로 개인·공용 연결 정보를 만든다."""
    config = config or {}
    return {
        "personal": parse_store_url(config.get("mcp_url", ""), "personal"),
        "shared": parse_store_url(config.get("mcp_url_shared", ""), "shared"),
    }


def resource_base_dir() -> Path:
    """번들 리소스 기준 폴더 - frozen이면 PyInstaller 압축 해제/번들 폴더(onedir는 _internal, macOS .app은
    Contents/Frameworks 등 PyInstaller가 정한 곳 = sys._MEIPASS), 소스 실행이면 이 파일이 있는 폴더."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent


ASSET_DIR_NAME = "assets"  # 회사 CI PNG 등(빌드 시 _internal/assets/)


def asset_path(filename: str) -> Path:
    """assets/ 폴더의 번들 자원 경로(로고 PNG 등). 파일 이름에 경로 구분자는 받지 않는다."""
    if not filename or Path(filename).name != filename or filename in (".", ".."):
        raise ValueError("파일 이름 오류")
    return resource_base_dir() / ASSET_DIR_NAME / filename


def help_image_path(filename: str) -> Path:
    """안내 그림 파일 경로(존재 여부는 호출 측에서 확인). 파일 이름에 경로 구분자는 받지 않는다."""
    if not filename or Path(filename).name != filename or filename in (".", ".."):
        raise ValueError("그림 파일 이름 오류")
    return resource_base_dir() / HELP_IMAGE_DIR_NAME / filename
