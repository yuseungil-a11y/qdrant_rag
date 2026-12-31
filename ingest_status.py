"""
4.10.0: 등록 진행 상태 - 서버(게이트웨이 4.28.4+)에 실제로 반영된 수를 등록 중에 보여 준다.

concept_status·concept_optin처럼 표준 라이브러리만 쓰는 작은 모듈이다(4.8.0 원칙: 온톨로지 사용을 끄면 concept_sync·
concept_extract를 import하지 않음 - 분류 수는 gui가 이미 불린 관리자에서 꺼내 넘겨준다).

도구 규약(서버 4.28.4)
- qdrant_ingest_status(store) -> {ok, store, server_rev, since_start_sec, saved_chunks, last_save_age_sec, linked_chunks_rule
  (-1 = 기록 없음), tag_calls, tag_links, tag_rejected, tag_last_age_sec, concept_enabled, feature_available}. 키별 분당 40회.
- qdrant_ingest_report(store, queued, classified, failed, llm_ok, client_version) -> {ok, accepted}. 키별 분당 30회.
- 값은 '그 키를 쓰는 모든 PC'의 최근 24시간 합계다(서버를 다시 시작하면 0부터). 이 PC·이번 등록만의 수가 아니다.

호출 규칙
- status: 등록 중에만, 5초보다 자주 묻지 않는다(등록을 연달아 해도 앞 등록의 마지막 조회 시각부터 5초).
- report: 값이 바뀌었을 때만, 최소 15초 간격. 개념 분류는 등록이 끝난 뒤 돌기 때문에 분류가 남아 있는 동안은 등록 뒤에도
  보고만 이어 간다(status는 묻지 않음). 4.11.0: 그 사이 다른 저장소로 새 등록을 시작해도 앞 저장소의 보고는 이어진다.
- 저장소마다 MCP 세션 하나를 열어 두고 계속 쓴다. 끊기면 한 번의 등록에서 최대 MAX_SESSIONS번까지만 다시 연다.
- rate_limited면 retry_after(최소 1초)만큼 쉰다. 쉬는 시각은 저장소·도구별로 남겨 새 등록이나 세션 재시작 때도 지킨다. 조회와
  보고를 따로 세어 MAX_RATE_LIMITED번 이어서 거절되면 그 등록에서는 그 도구를 그만 부른다(무한 재시도 없음).
- 구버전 서버(도구 없음)·권한 없음·계속 실패는 조용히 숨긴다. 등록 결과에는 영향이 없다.

보안: 서버가 돌려준 글자는 쓰지 않는다(숫자·bool만 검사해 받음). 키·주소·저장소 이름·예외 문구를 보관하거나 기록하지 않는다.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from dataclasses import dataclass

STATUS_TOOL = "qdrant_ingest_status"
REPORT_TOOL = "qdrant_ingest_report"
STORES = ("mine", "shared", "proposal")

STATUS_INTERVAL = 5.0
REPORT_INTERVAL = 15.0
CALL_TIMEOUT = 10.0
RECONNECT_DELAY = 15.0
MAX_SESSIONS = 3        # 등록 한 번에 저장소당 여는 세션 수 상한
MAX_FAILURES = 3        # 서버 오류·형식 오류 누적 상한
MAX_RATE_LIMITED = 5    # 연속 rate_limited 상한(조회·보고 각각)
AFTER_LIMIT = 6 * 3600  # 등록이 끝난 뒤 보고만 이어 가는 최대 시간
TICK = 0.5
DEFAULT_RETRY_AFTER = 60
MAX_RETRY_AFTER = 3600

INT_MAX = 1_000_000_000
_VERSION_RE = re.compile(r"[0-9A-Za-z._\-]{1,20}")

R_OK, R_RATE_LIMITED, R_GIVE_UP, R_ERROR = "ok", "rate_limited", "give_up", "error"
_GIVE_UP_REASONS = ("forbidden", "invalid_args")
_HIDE, _DONE, _RECONNECT = "hide", "done", "reconnect"


@dataclass(frozen=True)
class IngestStatus:
    saved: int
    linked: int | None  # None = 서버에 기록 없음(-1)
    rejected: int
    tag_links: int
    concept_on: bool    # concept_enabled AND feature_available


def is_count(value) -> bool:
    return type(value) is int and 0 <= value <= INT_MAX


def _retry_after(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (
            isinstance(value, float) and not math.isfinite(value)):  # 아주 큰 int는 isfinite가 OverflowError를 냄
        return DEFAULT_RETRY_AFTER
    return int(max(1, min(math.ceil(value), MAX_RETRY_AFTER)))


def _rejection(data) -> tuple[str, int]:
    """ok가 정확히 true가 아닌 응답 -> (결과 종류, retry_after)."""
    reason = data.get("reason") if isinstance(data, dict) and data.get("ok") is False else None
    if reason == "rate_limited":
        return R_RATE_LIMITED, _retry_after(data.get("retry_after"))
    if isinstance(reason, str) and reason in _GIVE_UP_REASONS:
        return R_GIVE_UP, 0
    return R_ERROR, 0


def parse_status(data, store: str) -> tuple[str, IngestStatus | None, int]:
    if not isinstance(data, dict) or data.get("ok") is not True:
        kind, wait = _rejection(data)
        return kind, None, wait
    saved, linked = data.get("saved_chunks"), data.get("linked_chunks_rule")
    rejected, tag_links = data.get("tag_rejected"), data.get("tag_links")
    no_record = type(linked) is int and linked == -1
    if data.get("store") != store or not (is_count(saved) and is_count(rejected) and is_count(tag_links)
                                          and (no_record or is_count(linked))):
        return R_ERROR, None, 0
    on = data.get("concept_enabled") is True and data.get("feature_available") is True
    return R_OK, IngestStatus(saved, None if no_record else linked, rejected, tag_links, on), 0


def report_args(store: str, queued, classified, failed, llm_ok, client_version) -> dict | None:
    """서버 규약에 맞는 인자만 만든다(하나라도 어긋나면 None - 보내지 않음)."""
    if store not in STORES or not (is_count(queued) and is_count(classified) and is_count(failed)):
        return None
    if type(llm_ok) is not bool or not isinstance(client_version, str) or not _VERSION_RE.fullmatch(client_version):
        return None
    return {"store": store, "queued": queued, "classified": classified, "failed": failed, "llm_ok": llm_ok,
            "client_version": client_version}


# 화면 문구 -----------------------------------------------------------------
STORE_LABELS = {"mine": "개인", "shared": "공용", "proposal": "전략기획실"}
SCOPE_NOTE = "같은 키를 쓰는 모든 PC의 최근 24시간 합계"


def status_line(items: list[tuple[str, IngestStatus]], registering: bool) -> str:
    """한 줄 표시(없으면 ""). 이 PC만의 값으로 오해하지 않게 합계 범위를 항상 함께 적는다."""
    parts = []
    for store, st in items:
        linked = "기록 없음" if st.linked is None else f"{st.linked:,}건"
        text = (f"{STORE_LABELS[store]}: 서버 반영 {st.saved:,}건, 개념 연결 {linked}, 분류 거절 {st.rejected:,}건")
        parts.append(text + (" (개념 기능 사용 중)" if st.concept_on else ""))
    if not parts:
        return ""
    note = SCOPE_NOTE if registering else SCOPE_NOTE + ", 등록 중 마지막 확인값"
    return " / ".join(parts) + f" - {note}"


# 조회·보고 ------------------------------------------------------------------
def _default_session(store: str):
    import register  # gui가 이미 불러 둔 모듈
    return register.open_concept_session(store, CALL_TIMEOUT)


class Run:
    """등록 한 번. registering()은 그 등록이 아직 진행 중인지(작업 스레드에서 부름 - Tk를 건드리지 않는 함수)."""

    def __init__(self, stores, registering, report_values=None):
        self.stores = [s for s in stores if s in STORES]
        self.registering = registering
        self.report_values = report_values or (lambda store: None)
        self.stopped = False
        # 4.11.0: 앞 등록에서 분류가 남은 채 이번 등록에는 없는 저장소 - 조회 없이 남은 분류 보고만 이어 간다
        self.report_only: set[str] = set()
        self.limited: dict[tuple[str, str], int] = {}  # (도구, 저장소) -> 연속 rate_limited 수(세션을 다시 열어도 이어짐)
        self.report_off: set[str] = set()              # 이 등록에서 보고를 그만둔 저장소


class IngestMonitor:
    """앱에 하나. start()는 메인 스레드, run()은 작업 스레드(App._run_in_worker), snapshot()은 아무 데서나."""

    def __init__(self, client_version: str, session_factory=None, now_fn=time.monotonic, sleep_fn=asyncio.sleep):
        self.client_version = client_version
        self._factory = session_factory or _default_session
        self._now = now_fn
        self._sleep = sleep_fn
        self._current: Run | None = None
        self._items: dict[str, IngestStatus] = {}
        # 등록을 연달아 해도 간격을 지키도록 등록이 바뀌어도 남겨 둔다
        self._last_status: dict[str, float] = {}
        self._last_report: dict[str, float] = {}
        self._sent: dict[str, tuple] = {}
        self._blocked_until: dict[tuple[str, str], float] = {}  # (도구, 저장소) -> retry_after가 끝나는 시각

    def start(self, stores, registering, report_values=None) -> Run:
        previous = self._current
        self.stop()
        self._items = {}
        run = Run(stores, registering, report_values)
        if previous is not None:
            for store in previous.stores:
                if store not in run.stores and store not in previous.report_off and self._unreported(run, store):
                    run.stores.append(store)
                    run.report_only.add(store)
        self._current = run
        return run

    def _unreported(self, run: Run, store: str) -> bool:
        """이 저장소에 남은 분류나 아직 알리지 않은 값이 있는지(메모리 값만 봄)."""
        values = self._values(run, store)
        return values is not None and (values[0] > 0 or (store in self._sent and values != self._sent[store]))

    def stop(self):
        if self._current is not None:
            self._current.stopped = True

    def snapshot(self) -> list[tuple[str, IngestStatus]]:
        items = dict(self._items)
        return [(s, items[s]) for s in STORES if s in items]

    def run(self, run: Run) -> None:
        if run.stores:
            asyncio.run(self._run_all(run))

    async def _run_all(self, run: Run):
        await asyncio.gather(*(self._store_loop(run, s) for s in run.stores), return_exceptions=True)

    def _set(self, run: Run, store: str, status: IngestStatus | None):
        if run is not self._current:
            return  # 그사이 새 등록이 시작됨
        if status is None:
            self._items.pop(store, None)
        else:
            self._items[store] = status

    @staticmethod
    def _registering(run: Run) -> bool:
        try:
            return not run.stopped and bool(run.registering())
        except Exception:  # noqa: BLE001
            return False

    async def _store_loop(self, run: Run, store: str):
        outcome = _DONE
        for attempt in range(MAX_SESSIONS):
            if attempt:
                until = self._now() + RECONNECT_DELAY
                while self._now() < until and self._registering(run):
                    await self._sleep(TICK)
            if run.stopped or not (self._registering(run) or (store in run.report_only and not attempt)):
                return
            outcome = await self._session(run, store)
            if outcome != _RECONNECT:
                break
        if outcome != _DONE:
            self._set(run, store, None)

    async def _session(self, run: Run, store: str) -> str:
        outcome = None
        try:
            async with self._factory(store) as session:
                names = await asyncio.wait_for(session.list_tool_names(), CALL_TIMEOUT)
                if STATUS_TOOL not in names:
                    outcome = _HIDE
                else:
                    outcome = await self._poll(run, store, session, REPORT_TOOL in names)
        except Exception as e:  # noqa: BLE001 - 문구는 쓰지 않고 종류만 본다
            if outcome is None:  # 이미 결과가 정해졌으면 세션을 닫다가 난 오류는 무시
                kind = getattr(e, "kind", None)
                outcome = _HIDE if kind in ("unknown_tool", "not_configured") else _RECONNECT
        return outcome

    def _ready(self, tool: str, store: str) -> bool:
        """간격과 retry_after가 모두 지났는지. 앞 등록의 응답이 늦게 올 수 있어 부를 때마다 다시 계산한다."""
        last, interval = ((self._last_status, STATUS_INTERVAL) if tool == STATUS_TOOL
                          else (self._last_report, REPORT_INTERVAL))
        never = -math.inf
        return self._now() >= max(last.get(store, never) + interval, self._blocked_until.get((tool, store), never))

    def _limited(self, run: Run, tool: str, store: str, wait: int) -> bool:
        """rate_limited 한 번 기록. 연속 상한에 닿았으면 True."""
        key = (tool, store)
        self._blocked_until[key] = max(self._blocked_until.get(key, -math.inf), self._now() + wait)
        run.limited[key] = run.limited.get(key, 0) + 1
        return run.limited[key] >= MAX_RATE_LIMITED

    async def _poll(self, run: Run, store: str, session, has_report: bool) -> str:
        failures = 0
        ended_at = None
        while not run.stopped:
            registering = store not in run.report_only and self._registering(run)
            if registering and self._ready(STATUS_TOOL, store):
                self._last_status[store] = self._now()
                data = await asyncio.wait_for(session.call(STATUS_TOOL, {"store": store}), CALL_TIMEOUT)
                kind, status, wait = parse_status(data, store)
                if kind == R_OK:
                    run.limited.pop((STATUS_TOOL, store), None)
                    self._set(run, store, status)
                elif kind == R_RATE_LIMITED:
                    if self._limited(run, STATUS_TOOL, store, wait):
                        return _HIDE
                elif kind == R_GIVE_UP:
                    return _HIDE
                else:
                    failures += 1
                    if failures >= MAX_FAILURES:
                        return _HIDE
            can_report = has_report and store not in run.report_off
            values = self._values(run, store) if can_report else None
            changed = values is not None and values != self._sent.get(store)
            if changed and self._ready(REPORT_TOOL, store):
                self._last_report[store] = self._now()
                data = await asyncio.wait_for(
                    session.call(REPORT_TOOL, report_args(store, *values, self.client_version)), CALL_TIMEOUT)
                if isinstance(data, dict) and data.get("ok") is True:
                    run.limited.pop((REPORT_TOOL, store), None)
                    self._sent[store] = values
                    changed = False
                else:
                    kind, wait = _rejection(data)
                    if kind != R_RATE_LIMITED or self._limited(run, REPORT_TOOL, store, wait):
                        run.report_off.add(store)
                        can_report = False
            if not registering:
                ended_at = self._now() if ended_at is None else ended_at
                waiting = can_report and values is not None and (changed or values[0] > 0)
                if not waiting or self._now() - ended_at > AFTER_LIMIT:
                    return _DONE
            await self._sleep(TICK)
        return _DONE

    def _values(self, run: Run, store: str) -> tuple | None:
        """(queued, classified, failed, llm_ok) 또는 None(보고할 것 없음·규약에 안 맞음)."""
        try:
            values = run.report_values(store)
            if values is None or report_args(store, *values, self.client_version) is None:
                return None
            return tuple(values)
        except Exception:  # noqa: BLE001
            return None
