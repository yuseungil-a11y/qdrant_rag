"""
4.8.4: 메인 화면 "서버 개념 기능(온톨로지)" 상태 줄 - 저장소별로 서버(게이트웨이)의 개념(온톨로지) 기능이 적용돼 있는지만 읽는다.

왜 별도 모듈인가
- 4.8.0 원칙: '온톨로지 사용'(이 PC의 로컬 분류)을 끈 상태에서는 concept_sync·concept_extract를 import하지 않는다(대기열
  파일 읽기·스레드·분류 관련 코드가 전혀 돌지 않게). 서버 기능 상태는 로컬 분류 설정과 무관한 읽기 전용 정보라 꺼져
  있어도 보여 주지만, 그 원칙을 깨지 않도록 표준 라이브러리만 쓰는 이 작은 모듈로 분리했다(concept_sync를 import하지
  않는다 - 이미 켜서 불려 있을 때만 sys.modules에서 꺼내 그 30분 캐시를 함께 쓴다).

하는 일
- 판단 근거: qdrant_concept_vocabulary(store) 응답의 enabled 값. true -> 사용 중, false -> 사용 안 함, 서버가 도구를
  모름(구버전 "Unknown tool")·api 불일치·응답 형식 오류·호출 실패·연결 불가 -> 확인 불가. 저장소 주소(키)가 없으면 호출하지
  않고 '서버 설정 필요'.
- 캐시: concept_sync 관리자가 이미 있으면 그 어휘 캐시(30분, 조회 실패 5분)를 먼저 본다. 없거나 만료면 이 모듈의 캐시
  (상태 값·시각·저장소 키 URL 지문만 - 개념 목록·키 값은 버림, 같은 30분/5분, 주소·키를 바꾸면 버림)를 보고, 그래도 없을 때만 조회한다. 조회 결과는 관리자가 있으면 그
  캐시에도 넣어(관리자는 같은 응답을 다시 받지 않음) 어휘 조회 호출 수가 늘지 않게 한다. 관리자가 있으면 그 호출 한도
  (저장소 키별 분당 20회)에도 한 번으로 센다(한도에 걸리면 기다리지 않고 이번에는 조회하지 않음).
- 네트워크 호출(get/refresh)은 작업 스레드에서만 부른다(짧은 시간 제한). 화면 표시용 peek는 네트워크 없음.

보안: 상태 값만 다룬다 - 키·주소·개념 이름·파일 이름은 돌려주거나 로그에 쓰지 않는다(예외 문구도 쓰지 않음).
"""
from __future__ import annotations

import hashlib
import sys
import threading
import time

VOCAB_TOOL = "qdrant_concept_vocabulary"  # concept_sync.VOCAB_TOOL과 같은 값
API_VERSION = 1

STORE_MINE, STORE_SHARED, STORE_PROPOSAL = "mine", "shared", "proposal"
STORES = (STORE_MINE, STORE_SHARED, STORE_PROPOSAL)
STORE_LABELS = {STORE_MINE: "개인", STORE_SHARED: "공용", STORE_PROPOSAL: "전략기획실"}
STORE_URL_ATTRS = {STORE_MINE: "MCP_URL", STORE_SHARED: "MCP_URL_SHARED", STORE_PROPOSAL: "MCP_URL_PROPOSAL"}

S_ON = "on"
S_OFF = "off"
S_UNKNOWN = "unknown"
S_NOT_CONFIGURED = "not_configured"
S_CHECKING = "checking"
STATE_TEXT = {
    S_ON: "사용 중", S_OFF: "사용 안 함", S_UNKNOWN: "확인 불가", S_NOT_CONFIGURED: "서버 설정 필요",
    S_CHECKING: "확인 중…",
}

CACHE_SECONDS = 30 * 60
FAILED_CACHE_SECONDS = 5 * 60
CALL_TIMEOUT = 10  # 초 - 상태 조회 한 번(연결·초기화 포함). 분류용 조회(60초)보다 짧게

# concept_sync.VocabInfo.state -> 이 모듈 상태
_VOCAB_STATE_MAP = {"ok": S_ON, "disabled": S_OFF, "not_configured": S_NOT_CONFIGURED,
                    "old_server": S_UNKNOWN, "api_mismatch": S_UNKNOWN, "failed": S_UNKNOWN}


def state_from_response(data) -> str:
    """qdrant_concept_vocabulary 응답 -> 상태. enabled가 JSON true/false일 때만 사용 중/사용 안 함."""
    if not isinstance(data, dict):
        return S_UNKNOWN
    api = data.get("api")
    if isinstance(api, bool) or api != API_VERSION:
        return S_UNKNOWN
    enabled = data.get("enabled")
    if enabled is True:
        return S_ON
    if enabled is False:
        return S_OFF
    return S_UNKNOWN


def _error_state(exc) -> tuple[str, bool]:
    """(상태, 오래 보관할지). register.ConceptToolError.kind만 본다(문구는 쓰지 않음)."""
    kind = getattr(exc, "kind", None)
    if kind == "not_configured":
        return S_NOT_CONFIGURED, True
    if kind == "unknown_tool":
        return S_UNKNOWN, True  # 구버전 서버 - 30분(concept_sync와 같음)
    return S_UNKNOWN, False  # 연결 불가·시간 초과·응답 오류 - 5분


def _default_call(store: str, tool: str, args: dict, timeout: float) -> dict:
    import register  # gui가 이미 불러 둔 모듈
    return register.call_concept_tool(store, tool, args, timeout=timeout)


def _default_configured(store: str) -> bool:
    """그 저장소 주소(키)가 설정돼 있는지(네트워크 없음, 주소는 돌려주지 않음)."""
    import register
    url = getattr(register, STORE_URL_ATTRS.get(store, ""), "") or ""
    return not register._is_placeholder_url(url)


def _default_url_fp(store: str) -> str:
    """지금 그 저장소 키 URL의 짧은 지문(키 값은 보관하지 않음). 저장소 주소·키를 바꾸면 이 모듈의 보관 값을 버리는 데 쓴다."""
    import register
    url = getattr(register, STORE_URL_ATTRS.get(store, ""), "") or ""
    return hashlib.sha256(("concept-status:" + url).encode("utf-8")).hexdigest()[:12]


def _default_manager():
    """concept_sync 관리자 - 이미 불려 있을 때만(이 함수는 import하지 않는다)."""
    module = sys.modules.get("concept_sync")
    if module is None:
        return None
    try:
        return module.peek_manager()
    except Exception:  # noqa: BLE001
        return None


class ServerConceptStatus:
    def __init__(self, call_fn=None, now_fn=time.time, configured_fn=None, manager_fn=None,
                 timeout: float = CALL_TIMEOUT, url_fp_fn=None):
        self._call = call_fn or _default_call
        self._now = now_fn
        self._configured = configured_fn or _default_configured
        self._manager = manager_fn or _default_manager
        self._url_fp = url_fp_fn or _default_url_fp
        self.timeout = timeout
        self._lock = threading.Lock()
        # store -> (상태, 조회 시각, 보관 시간, 저장소 키 URL 지문) - 지문이 지금과 다르면(주소·키 변경) 없는 것으로 본다
        self._items: dict[str, tuple[str, float, float, str]] = {}

    # -- 캐시(네트워크 없음) --
    def _manager_entry(self, store: str):
        """관리자 캐시의 (상태, 시각, 보관 시간) 또는 None."""
        try:
            manager = self._manager()
            info = manager.cache.peek(store) if manager is not None else None
            if info is None:
                return None
            return _VOCAB_STATE_MAP.get(info.state, S_UNKNOWN), float(info.fetched_at), float(info.ttl)
        except Exception:  # noqa: BLE001 - 표시용, 실패하면 없는 것으로
            return None

    def _entry(self, store: str):
        """둘 중 더 최근 것."""
        with self._lock:
            own = self._items.get(store)
        if own is not None:
            own = own[:3] if own[3] == self._fp(store) else None
        other = self._manager_entry(store)
        candidates = [e for e in (own, other) if e is not None]
        return max(candidates, key=lambda e: e[1]) if candidates else None

    def _fresh(self, store: str):
        entry = self._entry(store)
        if entry is not None and self._now() - entry[1] < entry[2]:
            return entry[0]
        return None

    def _fp(self, store: str) -> str:
        try:
            fp = self._url_fp(store)
        except Exception:  # noqa: BLE001
            return ""
        return fp if isinstance(fp, str) else ""

    def configured(self, store: str) -> bool:
        try:
            return bool(self._configured(store))
        except Exception:  # noqa: BLE001
            return False

    def peek(self, store: str) -> str | None:
        """화면 표시용(네트워크 없음): 주소 없음 -> 서버 설정 필요, 보관 중인 값(만료여도) -> 그 값, 없음 -> None."""
        if not self.configured(store):
            return S_NOT_CONFIGURED
        entry = self._entry(store)
        return entry[0] if entry is not None else None

    def needs_fetch(self, store: str) -> bool:
        return self.configured(store) and self._fresh(store) is None

    def invalidate(self, store: str) -> None:
        """4.9.0: 보관 값을 버린다(네트워크 없음) - 개인 저장소 개념 기능 선택(qdrant_concept_optin set)이 성공해 서버
        상태가 바뀌었을 때. 관리자(이미 불린 concept_sync)의 어휘 캐시도 함께 버려 다음 갱신 때 한 번 다시 묻는다."""
        with self._lock:
            self._items.pop(store, None)
        try:
            manager = self._manager()
            if manager is not None:
                manager.cache.invalidate(store)
        except Exception:  # noqa: BLE001
            pass

    # -- 조회(작업 스레드에서만) --
    def get(self, store: str) -> str:
        if store not in STORES:
            return S_UNKNOWN
        if not self.configured(store):
            return S_NOT_CONFIGURED
        fresh = self._fresh(store)
        if fresh is not None:
            return fresh
        return self._fetch(store)

    def refresh(self, stores) -> dict[str, str]:
        return {store: self.get(store) for store in stores if store in STORES}

    def _fetch(self, store: str) -> str:
        now = self._now()
        manager = self._manager()
        if manager is not None:
            try:
                # 관리자의 호출 한도에 한 번으로 센다. 한도에 걸리면 기다리지 않고 이번에는 조회하지 않는다(보관 안 함)
                if manager.limiter.acquire(store, should_stop=lambda: True) is False:
                    entry = self._entry(store)
                    return entry[0] if entry is not None else S_UNKNOWN
            except Exception:  # noqa: BLE001
                pass
        try:
            data = self._call(store, VOCAB_TOOL, {"store": store}, self.timeout)
        except Exception as e:  # noqa: BLE001 - 어떤 실패도 '확인 불가'(등록·분류 동작은 그대로)
            state, long_keep = _error_state(e)
            self._remember(store, state, now, CACHE_SECONDS if long_keep else FAILED_CACHE_SECONDS)
            return state
        state = state_from_response(data)
        # api 불일치·형식 오류도 concept_sync와 같이 30분 보관
        self._remember(store, state, now, CACHE_SECONDS)
        if manager is not None:
            self._share_with_manager(manager, store, data, now)
        return state

    def _remember(self, store: str, state: str, now: float, ttl: float):
        fp = self._fp(store)
        with self._lock:
            self._items[store] = (state, now, ttl, fp)

    @staticmethod
    def _share_with_manager(manager, store: str, data, now: float):
        """관리자(이미 불린 concept_sync)의 어휘 캐시에도 넣는다 - 분류할 때 같은 응답을 다시 받지 않게."""
        module = sys.modules.get("concept_sync")
        if module is None:
            return
        try:
            manager.cache.put(module.parse_vocabulary(store, data, now))
        except Exception:  # noqa: BLE001
            pass


_STATUS: ServerConceptStatus | None = None
_STATUS_LOCK = threading.Lock()


def get_status() -> ServerConceptStatus:
    global _STATUS
    with _STATUS_LOCK:
        if _STATUS is None:
            _STATUS = ServerConceptStatus()
        return _STATUS
