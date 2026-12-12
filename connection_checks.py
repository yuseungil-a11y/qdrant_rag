"""
4.3.0: 설정 창·메인 화면의 "연결 확인"(정상/실패 표시)용 읽기 전용 점검. 네트워크를 쓰므로 작업 스레드에서 부른다.

- Qdrant 저장소: register.check_key_status를 그대로 쓴다(여기서는 키 없음 판정 qdrant_key_missing만).
- PMS(Redmine): GET <주소>/users/current.json (헤더 X-Redmine-API-Key) - 읽기 전용.
- MediaWiki: api.php에 로그인 토큰을 받아 action=login 으로 로그인만 확인(문서를 바꾸지 않음).
- 실행 파일: 존재·실행 가능 여부만(실행하지 않음).

안전: 타임아웃(기본 6초), 리디렉션은 같은 호스트(스킴·호스트·포트 동일)일 때만 최대 3번 따라간다(키를 다른 호스트로
보내지 않기 위해). 원인 문구에 키·비밀번호 원문을 넣지 않는다(예외 문구 대신 고정 문구 + 상태 코드만).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

TIMEOUT = 6.0

OK = "ok"
FAIL = "fail"
NOT_SET = "not_set"
INFO = "info"  # 일부만 확인됨(예: 실행 파일 확인됨 · 키 확인 불가)


@dataclass
class CheckResult:
    state: str
    text: str  # 화면 표시용 문구(키·비밀번호 없음)
    note: str = ""  # 작은 안내(예: http 암호화 안 됨)

    @property
    def ok(self) -> bool:
        return self.state == OK

    def display(self) -> str:
        prefix = {OK: "✓ 연결 정상", FAIL: "✗ 연결 실패", NOT_SET: "", INFO: ""}[self.state]
        if self.state == OK:
            return prefix + (f" ({self.text})" if self.text else "")
        if self.state == FAIL:
            return f"{prefix}: {self.text}"
        return self.text


COLORS = {OK: "#2e7d32", FAIL: "#c0392b", NOT_SET: "#888888", INFO: "#b26a00"}
CHECKING_TEXT = "확인 중…"
HTTP_NOTE = "http 주소라 암호화되지 않습니다(키·비밀번호가 그대로 전송됨)."


def _http_note(url: str) -> str:
    return HTTP_NOTE if (url or "").strip().lower().startswith("http://") else ""


def _same_origin(a: str, b: str) -> bool:
    pa, pb = urlsplit(a), urlsplit(b)
    return (pa.scheme, pa.hostname, pa.port) == (pb.scheme, pb.hostname, pb.port)


def _request(method: str, url: str, *, session=None, timeout=TIMEOUT, max_redirects=3, **kw):
    """리디렉션은 같은 호스트일 때만 따라간다. 다른 호스트로 넘기면 3xx 응답을 그대로 돌려준다."""
    s = session or requests.Session()
    current = url
    try:
        for _ in range(max_redirects + 1):
            resp = s.request(method, current, timeout=timeout, allow_redirects=False, **kw)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                nxt = urljoin(current, resp.headers["Location"])
                if not _same_origin(current, nxt):
                    return resp
                if resp.status_code == 303:
                    method = "GET"
                    kw.pop("data", None)
                    kw.pop("json", None)
                current = nxt
                continue
            return resp
        return resp
    finally:
        if session is None:
            s.close()


def _network_fail(e: Exception) -> CheckResult:
    if isinstance(e, requests.exceptions.SSLError):
        return CheckResult(FAIL, "보안 연결(인증서) 오류")
    if isinstance(e, requests.exceptions.Timeout):
        return CheckResult(FAIL, "서버 응답 없음(시간 초과)")
    if isinstance(e, requests.exceptions.InvalidURL) or isinstance(e, requests.exceptions.MissingSchema) \
            or isinstance(e, requests.exceptions.InvalidSchema):
        return CheckResult(FAIL, "주소 오류(형식을 확인하세요)")
    return CheckResult(FAIL, "서버 응답 없음(주소·네트워크·VPN 확인)")


def _status_fail(code: int, auth_codes=(401, 403)) -> CheckResult:
    if code in auth_codes:
        return CheckResult(FAIL, f"키/비밀번호 오류(HTTP {code})")
    if code == 404:
        return CheckResult(FAIL, "주소 오류(HTTP 404 - 주소를 확인하세요)")
    if 300 <= code < 400:
        return CheckResult(FAIL, f"주소 오류(다른 주소로 넘김, HTTP {code})")
    if code >= 500:
        return CheckResult(FAIL, f"서버 연결 실패(HTTP {code} - 잠시 뒤 다시)")
    return CheckResult(FAIL, f"서버 응답 오류(HTTP {code})")


def _valid_http_url(url: str) -> bool:
    try:
        p = urlsplit((url or "").strip())
        return p.scheme in ("http", "https") and bool(p.hostname)
    except ValueError:
        return False


# ---------------------------------------------------------------
# Qdrant 저장소(MCP 게이트웨이 URL ...?key=)
# ---------------------------------------------------------------
def qdrant_key_missing(url: str) -> bool:
    url = (url or "").strip()
    if not url or "REPLACE_ME" in url or "example.com" in url:
        return True
    try:
        keys = parse_qs(urlsplit(url).query, keep_blank_values=True).get("key")
    except ValueError:
        return True
    return not keys or not keys[0].strip()


# ---------------------------------------------------------------
# PMS (Redmine)
# ---------------------------------------------------------------
def check_redmine(base_url: str, api_key: str, timeout: float = TIMEOUT) -> CheckResult:
    base_url, api_key = (base_url or "").strip(), (api_key or "").strip()
    if not base_url or not api_key:
        return CheckResult(NOT_SET, "주소·API 키를 입력하면 확인합니다")
    if not _valid_http_url(base_url):
        return CheckResult(FAIL, "주소 오류(http:// 또는 https://로 시작해야 함)")
    url = base_url.rstrip("/") + "/users/current.json"
    try:
        resp = _request("GET", url, timeout=timeout, headers={"X-Redmine-API-Key": api_key,
                                                              "Accept": "application/json"})
    except Exception as e:  # noqa: BLE001
        return _network_fail(e)
    note = _http_note(base_url)
    if resp.status_code != 200:
        r = _status_fail(resp.status_code)
        r.note = note
        return r
    try:
        user = resp.json().get("user") or {}
    except Exception:
        return CheckResult(FAIL, "주소 오류(Redmine 응답이 아님 - 주소 끝 경로 확인)", note)
    if not isinstance(user, dict) or "id" not in user:
        return CheckResult(FAIL, "주소 오류(Redmine 응답이 아님)", note)
    return CheckResult(OK, "", note)


# ---------------------------------------------------------------
# MediaWiki 로그인(읽기 전용 확인)
# ---------------------------------------------------------------
def check_mediawiki(api_url: str, username: str, password: str, verify: bool = True,
                    timeout: float = TIMEOUT) -> CheckResult:
    api_url, username = (api_url or "").strip(), (username or "").strip()
    if not api_url or not username or not password or "REPLACE_ME" in (username + password):
        return CheckResult(NOT_SET, "미설정 - 주소·계정·비밀번호를 입력하면 확인합니다")
    if not _valid_http_url(api_url):
        return CheckResult(FAIL, "주소 오류(https://로 시작해야 함)")
    note = _http_note(api_url)
    s = requests.Session()
    try:
        try:
            r = _request("GET", api_url, session=s, timeout=timeout, verify=verify,
                         params={"action": "query", "meta": "tokens", "type": "login", "format": "json"})
            if r.status_code != 200:
                res = _status_fail(r.status_code, auth_codes=())
                res.note = note
                return res
            try:
                token = r.json()["query"]["tokens"]["logintoken"]
            except Exception:
                return CheckResult(FAIL, "주소 오류(위키 API 응답이 아님 - api.php 주소 확인)", note)
            r = _request("POST", api_url, session=s, timeout=timeout, verify=verify,
                         data={"action": "login", "lgname": username, "lgpassword": password,
                               "lgtoken": token, "format": "json"})
        except Exception as e:  # noqa: BLE001
            return _network_fail(e)
        if r.status_code != 200:
            res = _status_fail(r.status_code, auth_codes=())
            res.note = note
            return res
        try:
            result = (r.json().get("login") or {}).get("result")
        except Exception:
            return CheckResult(FAIL, "서버 응답 오류(로그인 결과를 읽지 못함)", note)
        if result == "Success":
            return CheckResult(OK, "", note)
        if result in ("Failed", "WrongPass", "WrongPluginPass", "NotExists", "Illegal", "EmptyPass"):
            return CheckResult(FAIL, "계정/비밀번호 오류", note)
        if result == "Throttled":
            return CheckResult(FAIL, "로그인 시도가 너무 많음 - 잠시 뒤 다시", note)
        return CheckResult(FAIL, f"로그인 실패({str(result)[:30]})", note)
    finally:
        s.close()


# ---------------------------------------------------------------
# 실행 파일
# ---------------------------------------------------------------
def check_executable(path: str) -> CheckResult:
    path = (path or "").strip()
    if not path:
        return CheckResult(NOT_SET, "실행 파일 경로 없음")
    if not os.path.isfile(path):
        return CheckResult(FAIL, "실행 파일 없음(경로 확인)")
    if not os.access(path, os.X_OK):
        return CheckResult(FAIL, "실행할 수 없는 파일")
    return CheckResult(OK, "실행 파일 확인됨")
