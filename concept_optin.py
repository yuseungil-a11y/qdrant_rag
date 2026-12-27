"""
4.9.0: 메인 화면 "내 개인 저장소에 개념 기능 사용" 체크 - 서버(게이트웨이 4.28.3+) 도구 qdrant_concept_optin으로 사용자가
본인 개인 저장소에 한해 서버의 개념(온톨로지) 기능을 직접 켜고 끈다.

'온톨로지 사용'(이 PC에서 로컬 LLM으로 개념 분류를 돌리는지)과는 별개다 - 이 모듈은 서버가 내 개인 저장소에 개념 기능을
쓰는지만 묻고 바꾼다. 4.8.0 원칙(온톨로지 사용을 끄면 concept_sync·concept_extract를 import하지 않음)을 지키려고
concept_status.py처럼 표준 라이브러리만 쓰는 작은 모듈로 분리했다.

도구 규약(서버 4.28.3)
- 인자: {"action": "get"} 또는 {"action": "set", "enabled": <정확히 bool>}. 저장소 인자 없음(서버가 키로 본인 개인 저장소를 정함)
  -> 개인 저장소 키 URL(store="mine")로만 부른다. 공용·전략기획실 키로는 부르지 않는다.
- 성공: {ok: true, enabled, source, feature_available}. source = admin_list(관리자 지정, 끌 수 없음) / user(내 선택) /
  admin_all(관리자 전체 스위치, 끌 수 있음) / none(꺼짐).
- 실패: {ok: false, reason[, retry_after]} - reason = forbidden / rate_limited(+retry_after, 최소 1초로 보정) / invalid_args / error.
- 구버전 서버: ConceptToolError.kind가 unknown_tool일 때만(tools/list에 도구 없음 등) '미지원' -> 화면에서 조용히 숨긴다.
  4.10.0(보안 L-1): 오류 본문의 글자(not found 등)로는 판단하지 않는다. 그 밖의 호출 실패는 '확인 불가'.
- 4.10.0(보안 L-2): rate_limited를 받으면 retry_after가 지날 때까지 체크를 누를 수 없고 get도 하지 않는다(wait_seconds).

호출 시점(폴링 없음, 자동 재시도 없음): 프로그램 시작·개인 저장소를 새로 체크했을 때 get 한 번(보관 값이 RECHECK_SECONDS
안이면 다시 묻지 않음, 저장소 주소·키를 바꾸면 다시), 사용자가 체크를 바꿀 때만 set. 네트워크 호출은 작업 스레드에서만.

보안: 서버가 돌려준 글자(사유 문구 등)는 화면·로그에 쓰지 않는다 - 정해진 값만 골라 고정 문구로 바꾼다(제어문자·비정상 형식
방어). 키·주소·저장소 이름·계정은 돌려주거나 보관하지 않는다(주소는 짧은 지문만).
"""
from __future__ import annotations

import hashlib
import math
import threading
import time
from dataclasses import dataclass

TOOL = "qdrant_concept_optin"
STORE = "mine"  # 개인 저장소 키 URL(register.MCP_URL)
STORE_URL_ATTR = "MCP_URL"
CALL_TIMEOUT = 10  # 초 - 한 번(연결·초기화·tools/list 포함)
RECHECK_SECONDS = 60  # 개인 저장소 체크를 다시 켰을 때 이 시간 안에 확인한 값이 있으면 다시 묻지 않음(분당 10회 한도 보호)
DEFAULT_RETRY_AFTER = 60  # rate_limited인데 retry_after가 없거나 이상할 때
MAX_RETRY_AFTER = 24 * 3600

SOURCES = ("admin_list", "user", "admin_all", "none")
REASONS = ("forbidden", "rate_limited", "invalid_args", "error")

# 결과 종류
K_OK = "ok"                    # 서버가 상태를 알려 줌(enabled/source/feature_available)
K_REJECTED = "rejected"        # 서버가 ok:false로 거절(reason, retry_after)
K_UNSUPPORTED = "unsupported"  # 구버전 서버(도구 없음) - 숨김
K_UNKNOWN = "unknown"          # 연결·시간 초과·응답 형식 오류 - 확인 불가
K_NOT_CONFIGURED = "not_configured"  # 개인 저장소 주소(키) 없음 - 호출하지 않음


@dataclass(frozen=True)
class OptinResult:
    kind: str
    enabled: bool | None = None
    source: str | None = None
    feature_available: bool | None = None
    reason: str | None = None
    retry_after: int | None = None


def _retry_after(value) -> int:
    """정수(또는 유한한 수)만 받아 1초~하루로 보정. 0·음수 -> 1초, 없음·이상한 값 -> 60초."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_RETRY_AFTER
    if isinstance(value, float) and not math.isfinite(value):
        return DEFAULT_RETRY_AFTER
    return int(max(1, min(math.ceil(value), MAX_RETRY_AFTER)))


def parse_response(data) -> OptinResult:
    """서버 응답(dict) -> OptinResult. ok가 정확히 true/false가 아니거나 필드가 규약과 다르면 '확인 불가'."""
    if not isinstance(data, dict):
        return OptinResult(K_UNKNOWN)
    ok = data.get("ok")
    if ok is True:
        enabled = data.get("enabled")
        source = data.get("source")
        if not isinstance(enabled, bool) or not isinstance(source, str) or source not in SOURCES:
            return OptinResult(K_UNKNOWN)
        feature = data.get("feature_available")
        return OptinResult(K_OK, enabled=enabled, source=source,
                           feature_available=feature if isinstance(feature, bool) else None)
    if ok is False:
        reason = data.get("reason")
        if not isinstance(reason, str) or reason not in REASONS:
            reason = "error"  # 모르는 사유(제어문자·긴 글자 포함)는 표시하지 않고 '서버 오류'로
        retry = _retry_after(data.get("retry_after")) if reason == "rate_limited" else None
        return OptinResult(K_REJECTED, reason=reason, retry_after=retry)
    return OptinResult(K_UNKNOWN)


def _is_unsupported_error(exc) -> bool:
    """구버전 서버(도구 없음) 판단: register.ConceptToolError.kind만 본다(문구로 판단하지 않음)."""
    return getattr(exc, "kind", None) == "unknown_tool"


def _default_call(store: str, tool: str, args: dict, timeout: float) -> dict:
    import register  # gui가 이미 불러 둔 모듈
    return register.call_concept_tool(store, tool, args, timeout=timeout, require_listed=True)


def _default_configured() -> bool:
    import register
    url = getattr(register, STORE_URL_ATTR, "") or ""
    return not register._is_placeholder_url(url)


def _default_url_fp() -> str:
    import register
    url = getattr(register, STORE_URL_ATTR, "") or ""
    return hashlib.sha256(("concept-optin:" + url).encode("utf-8")).hexdigest()[:12]


class ConceptOptin:
    """개인 저장소 개념 기능 선택 상태. get/set은 작업 스레드에서만, snapshot·should_get은 네트워크 없음."""

    def __init__(self, call_fn=None, configured_fn=None, url_fp_fn=None, now_fn=time.monotonic,
                 timeout: float = CALL_TIMEOUT):
        self._call = call_fn or _default_call
        self._configured = configured_fn or _default_configured
        self._url_fp = url_fp_fn or _default_url_fp
        self._now = now_fn
        self.timeout = timeout
        self._lock = threading.Lock()
        self._known: OptinResult | None = None   # 서버가 마지막으로 알려 준 상태(K_OK)
        self._support: str | None = None         # None(모름) / "yes" / K_UNSUPPORTED / "forbidden"
        self._problem: OptinResult | None = None  # 마지막 호출의 문제(거절·확인 불가) - 성공하면 지움
        self._problem_op: str | None = None       # "get" / "set"
        self._checked_at: float | None = None
        self._blocked_until: float | None = None  # rate_limited의 retry_after가 끝나는 시각
        self._fp: str = ""

    # -- 네트워크 없음 --
    def configured(self) -> bool:
        try:
            return bool(self._configured())
        except Exception:  # noqa: BLE001
            return False

    def _current_fp(self) -> str:
        try:
            fp = self._url_fp()
        except Exception:  # noqa: BLE001
            return ""
        return fp if isinstance(fp, str) else ""

    def _drop_if_key_changed(self):
        fp = self._current_fp()
        with self._lock:
            if fp != self._fp:
                self._known = self._problem = None
                self._support = self._problem_op = self._checked_at = self._blocked_until = None
                self._fp = fp

    def snapshot(self) -> dict:
        """화면 표시용 {known, support, problem, problem_op}. 주소·키를 바꿨으면 보관 값을 버린 뒤 돌려준다."""
        self._drop_if_key_changed()
        with self._lock:
            return {"known": self._known, "support": self._support, "problem": self._problem,
                    "problem_op": self._problem_op}

    def _wait_seconds_locked(self) -> int:
        if self._blocked_until is None:
            return 0
        return max(0, math.ceil(self._blocked_until - self._now()))

    def wait_seconds(self) -> int:
        """서버가 쉬라고 한 시간(retry_after)이 남았으면 그 초, 아니면 0."""
        self._drop_if_key_changed()
        with self._lock:
            return self._wait_seconds_locked()

    def should_get(self, newly_selected: bool) -> bool:
        """get이 필요한지: 주소가 없으면 False. 확인한 적 없거나 주소·키가 바뀌었으면 True. 개인 저장소를 새로 체크했으면
        마지막 확인이 RECHECK_SECONDS보다 오래됐을 때만 True. 그 밖(등록 시작 등)에는 False - 폴링하지 않는다."""
        if not self.configured():
            return False
        self._drop_if_key_changed()
        with self._lock:
            if self._wait_seconds_locked():
                return False
            if self._checked_at is None:
                return True
            return bool(newly_selected) and self._now() - self._checked_at >= RECHECK_SECONDS

    # -- 작업 스레드에서만 --
    def get(self) -> OptinResult:
        return self._request({"action": "get"}, "get")

    def set(self, enabled) -> OptinResult:
        if type(enabled) is not bool:  # 1·"true"·None은 보내지 않는다(서버는 invalid_args)
            raise TypeError("enabled must be bool")
        return self._request({"action": "set", "enabled": enabled}, "set")

    def _request(self, args: dict, op: str) -> OptinResult:
        if not self.configured():
            return OptinResult(K_NOT_CONFIGURED)
        self._drop_if_key_changed()
        fp = self._fp
        try:
            data = self._call(STORE, TOOL, args, self.timeout)
        except Exception as e:  # noqa: BLE001 - 어떤 실패도 등록·분류 동작에 영향 없음(문구는 쓰지 않음)
            result = OptinResult(K_UNSUPPORTED if _is_unsupported_error(e) else K_UNKNOWN)
        else:
            result = parse_response(data)
        self._apply(result, op, fp)
        return result

    def _apply(self, result: OptinResult, op: str, fp: str):
        with self._lock:
            if fp != self._fp:
                return  # 호출 중에 주소·키가 바뀜 - 옛 키의 결과는 버린다
            self._checked_at = self._now()
            self._blocked_until = None if result.retry_after is None else self._now() + result.retry_after
            if result.kind == K_OK:
                self._known, self._support = result, "yes"
                self._problem = self._problem_op = None
            elif result.kind == K_UNSUPPORTED:
                self._support, self._known = K_UNSUPPORTED, None
                self._problem = self._problem_op = None
            elif result.kind == K_REJECTED and result.reason == "forbidden" and op == "get":
                self._support, self._known = "forbidden", None  # 개인 저장소 키가 아님 - 숨김
                self._problem = self._problem_op = None
            else:
                # set 실패·확인 불가: 서버가 마지막으로 알려 준 상태(_known)는 그대로 두고 문제만 기록
                self._problem, self._problem_op = result, op


_OPTIN: ConceptOptin | None = None
_OPTIN_LOCK = threading.Lock()


def get_optin() -> ConceptOptin:
    global _OPTIN
    with _OPTIN_LOCK:
        if _OPTIN is None:
            _OPTIN = ConceptOptin()
        return _OPTIN
