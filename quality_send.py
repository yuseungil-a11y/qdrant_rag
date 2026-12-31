"""
4.11.0: 검색 품질 점검 결과와 결과 평가(피드백)를 서버(게이트웨이 4.29.0+)로 보내는 부분. 표준 라이브러리만, 화면 없음.

도구 규약(서버 4.29.0)
- qdrant_eval_report(store, check, k, items, set_id): items는 문항마다 question_no·rank_found·results·latency_ms 네 숫자뿐.
  recall·MRR 같은 요약과 이름은 보내지 않는다(서버가 다시 계산).
- qdrant_feedback(store, rating, reason, count): 정해진 선택지뿐, 자유 글 없음.
- 성공 {ok: true, accepted: true}는 서버가 메모리에 받았다는 뜻이다(저장 완료 아님).
- 한도(키 하나당): 평가 분당 5회·하루 20회·10,000문항, 피드백 분당 10회·하루 100건.

규칙
- 사용자가 보내기에 동의하고 누를 때만 부른다. 자동 전송·자동 재시도 없음. rate_limited면 retry_after가 지날 때까지 누르더라도
  보내지 않는다.
- 구버전 서버(도구 없음)·권한 없음이면 보내기 단추를 숨긴다(Sender.visible).
- 질문·문서 이름·계정·저장소 이름·키는 인자·결과·예외 어디에도 넣지 않는다. 서버가 돌려준 글자는 쓰지 않는다.
"""
from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from dataclasses import dataclass

EVAL_TOOL, FEEDBACK_TOOL = "qdrant_eval_report", "qdrant_feedback"
STORES = ("shared", "proposal", "mine")
CHECKS = ("auto", "custom")
RATINGS = (("correct", "맞음"), ("partial", "부분"), ("wrong", "아님"))
REASONS = ((None, "사유 없음"), ("irrelevant", "질문과 관련 없는 문서"), ("outdated", "예전 판·오래된 내용"),
           ("incomplete", "내용이 일부만 나옴"), ("low_rank", "찾는 문서가 너무 아래에 있음"), ("other", "그 밖"))

MAX_K, MAX_ITEMS, MAX_QUESTION_NO = 1000, 10_000, 1_000_000
MAX_RANK, MAX_RESULTS, MAX_LATENCY_MS = 1000, 10_000, 9_999_999
MAX_COUNT = 20
_SET_ID_RE = re.compile(r"^[0-9a-f]{8}\Z")

CALL_TIMEOUT = 20
MAX_AGE = 300  # 초 - 점검을 마친 뒤 이 시간이 지나면 보내지 않는다(그 사이 서버 설정·문서가 바뀌었을 수 있음)
DEFAULT_RETRY_AFTER, MAX_RETRY_AFTER = 60, 24 * 3600

SENT_ITEMS_TEXT = ("보내는 항목: 문항 번호, 순위, 결과 수, 지연 시간, 점검 종류(자동/내 질문), k, 저장소 종류, 질문 목록에 붙인 난수 "
                   "번호. 피드백은 평가와 사유 선택만 보냅니다.")
CONSENT_TEXT = ("계정 이름, 질문, 문서 이름은 점검 결과·피드백에 담거나 함께 저장하지 않습니다. 다만 관리자가 접속 기록이나 "
                "사용자별 이용 통계와 비교하면 보낸 사람을 추정할 수 있습니다.")
SET_ID_TEXT = "같은 질문 목록의 점검 결과는 같은 PC로 묶여 보입니다."

LOCAL_TEXT = "번호를 다시 쓰려고 질문 목록과 정답 문서 이름을 이 PC에 저장합니다(서버로 보내지 않음)."
TOO_OLD_TEXT = "점검이 오래되었습니다. 다시 점검한 뒤 보내세요."
CHANGED_TEXT = "점검한 뒤 저장소 주소(키)가 바뀌어 보내지 않습니다. 다시 점검한 뒤 보내세요."

K_OK = "ok"
K_CHANGED = "changed"          # 점검 뒤 저장소 주소(키)가 바뀜 - 부르지 않음
K_UNSUPPORTED = "unsupported"  # 구버전 서버 - 숨김
K_UNKNOWN = "unknown"          # 시간 초과·끊김·형식 오류 - 서버가 받았는지 모름
_REASONS = ("invalid_args", "too_large", "forbidden", "disabled", "rate_limited", "busy", "error")
NO_RESEND = (K_OK, "invalid_args", "too_large", "forbidden", "disabled", K_UNSUPPORTED, K_CHANGED)  # 같은 내용을 다시 보내지 않음

RESULT_TEXT = {
    K_OK: "보냈습니다.",
    K_CHANGED: CHANGED_TEXT,
    "invalid_args": "서버가 형식이 맞지 않는다고 거절했습니다. 다시 보내지 않습니다.",
    "too_large": "문항이 너무 많아 서버가 받지 않았습니다. 다시 보내지 않습니다.",
    "forbidden": "이 저장소에는 보낼 권한이 없습니다.",
    "disabled": "서버가 받지 않는 상태입니다.",
    "busy": "서버가 지금은 받을 수 없습니다. 나중에 다시 누르세요.",
    "error": "서버에서 처리하지 못했습니다.",
    K_UNKNOWN: "응답을 확인하지 못했습니다. 서버가 받았을 수도 있습니다.",
}


@dataclass(frozen=True)
class SendResult:
    kind: str
    retry_after: int = 0

    @property
    def text(self) -> str:
        if self.kind == "rate_limited":
            return f"요청 한도를 넘었습니다. {self.retry_after}초 뒤에 다시 누르세요."
        return RESULT_TEXT.get(self.kind, "")


def _int_in(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _latency(value) -> int | None:
    """None 또는 반올림한 정수. 범위 밖·수가 아님 -> ValueError."""
    if value is None:
        return None
    if type(value) is float and math.isfinite(value):
        value = round(value)
    if not _int_in(value, 0, MAX_LATENCY_MS):
        raise ValueError
    return value


def eval_args(store, check, k, rows, set_id) -> dict | None:
    """점검 결과(search_quality.Row 목록) -> 도구 인자. 하나라도 규약과 다르면 None(보내지 않음)."""
    if store not in STORES or check not in CHECKS or not _int_in(k, 1, MAX_K):
        return None
    if set_id is not None and not (isinstance(set_id, str) and _SET_ID_RE.match(set_id)):
        return None
    if not rows or len(rows) > MAX_ITEMS:
        return None
    items, seen = [], set()
    for row in rows:
        if not _int_in(row.no, 1, MAX_QUESTION_NO) or row.no in seen or not _int_in(row.results, 0, MAX_RESULTS):
            return None
        if row.rank is not None and not (_int_in(row.rank, 1, MAX_RANK) and row.rank <= row.results):
            return None
        try:
            latency = _latency(row.latency_ms)
        except ValueError:
            return None
        seen.add(row.no)
        items.append({"question_no": row.no, "rank_found": row.rank, "results": row.results, "latency_ms": latency})
    return {"store": store, "check": check, "k": k, "items": items, "set_id": set_id}


def feedback_args(store, rating, reason, count=1) -> dict | None:
    if store not in STORES or rating not in [code for code, _t in RATINGS] or not _int_in(count, 1, MAX_COUNT):
        return None
    if reason not in [code for code, _t in REASONS] or (rating == "correct" and reason is not None):
        return None
    return {"store": store, "rating": rating, "reason": reason, "count": count}


def stamp() -> tuple[float, float]:
    """점검을 마친 시각. 절전 중에 멈추는 시계(macOS monotonic)와 사용자가 바꿀 수 있는 시계를 함께 둔다."""
    return time.monotonic(), time.time()


def too_old(finished: tuple[float, float]) -> bool:
    now = stamp()
    return max(now[0] - finished[0], now[1] - finished[1]) > MAX_AGE


def eval_problem(report) -> str:
    """점검 결과를 보내면 안 되는 이유(고정 문구), 보내도 되면 "". 오류 문항이 많이 빠지면 실제보다 좋게 보인다."""
    if report.stopped or report.aborted or len(report.rows) + report.errors != report.total or not report.rows:
        return "끝까지 마친 점검만 보낼 수 있습니다."
    if report.errors * 10 > report.total:
        return "오류 문항이 전체의 10%를 넘어 점검 결과를 보내지 않습니다."
    return ""


def _retry_after(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (
            isinstance(value, float) and not math.isfinite(value)):
        return DEFAULT_RETRY_AFTER
    return int(max(1, min(math.ceil(value), MAX_RETRY_AFTER)))


def parse_response(data) -> SendResult:
    if isinstance(data, dict):
        if data.get("ok") is True and data.get("accepted") is True:
            return SendResult(K_OK)
        if data.get("ok") is False:
            reason = data.get("reason")
            if not isinstance(reason, str) or reason not in _REASONS:
                reason = "error"
            return SendResult(reason, _retry_after(data.get("retry_after")) if reason == "rate_limited" else 0)
    return SendResult(K_UNKNOWN)


def _default_call(store: str, tool: str, args: dict) -> dict:
    import register  # gui가 이미 불러 둔 모듈
    return register.call_concept_tool(store, tool, args, timeout=CALL_TIMEOUT, require_listed=True)


def _default_tools(store: str) -> set:
    import register
    return register.list_store_tools(store, CALL_TIMEOUT)


def _default_fp(store: str) -> str:
    import register
    url = getattr(register, register.CONCEPT_STORE_URLS[store], "") or ""
    return hashlib.sha256(("quality-send:" + url).encode("utf-8")).hexdigest()[:12]


class Sender:
    """앱에 하나. find_tools·send는 작업 스레드에서, 나머지는 네트워크 없음. 저장소 주소(키)를 바꾸면 기억한 것도 새로 시작."""

    def __init__(self, call_fn=None, tools_fn=None, fp_fn=None, now_fn=time.monotonic):
        self._call = call_fn or _default_call
        self._list = tools_fn or _default_tools
        self._fp = fp_fn or _default_fp
        self._now = now_fn
        self._lock = threading.Lock()
        self._tools: dict[tuple, set] = {}          # (저장소, 지문) -> 서버에 있는 보내기 도구
        self._forbidden: set[tuple] = set()
        self._blocked_until: dict[tuple, float] = {}  # (저장소, 지문, 도구) -> retry_after가 끝나는 시각

    def fingerprint(self, store: str) -> str:
        """저장소 주소(키)의 짧은 지문 - 점검할 때와 보낼 때가 같은 저장소인지 비교용(화면·로그에 쓰지 않음)."""
        return self._fp(store)

    def _key(self, store: str) -> tuple:
        return store, self._fp(store)

    def find_tools(self, store: str) -> None:
        """서버에 보내기 도구가 있는지 확인(도구 목록만 받음 - 보내는 내용 없음). 실패하면 없는 것으로 보고 조용히 숨긴다."""
        key = self._key(store)
        try:
            tools = set(self._list(store)) & {EVAL_TOOL, FEEDBACK_TOOL}
        except Exception:  # noqa: BLE001 - 문구는 쓰지 않음
            tools = set()
        with self._lock:
            self._tools[key] = tools

    def visible(self, store: str, tool: str) -> bool:
        key = self._key(store)
        with self._lock:
            return tool in self._tools.get(key, ()) and key not in self._forbidden

    def wait_seconds(self, store: str, tool: str) -> int:
        key = (*self._key(store), tool)
        with self._lock:
            return max(0, math.ceil(self._blocked_until.get(key, -math.inf) - self._now())) \
                if key in self._blocked_until else 0

    def send(self, store: str, tool: str, args: dict, fingerprint: str) -> SendResult:
        """한 번만 보낸다(자동 재시도 없음). 쉬는 시간이 남았으면 부르지 않고 rate_limited, 점검할 때의 fingerprint와
        지금 저장소가 다르면 부르지 않고 changed."""
        if fingerprint != self._fp(store):
            return SendResult(K_CHANGED)
        wait = self.wait_seconds(store, tool)
        if wait:
            return SendResult("rate_limited", wait)
        key = self._key(store)
        try:
            result = parse_response(self._call(store, tool, args))
        except Exception as e:  # noqa: BLE001 - 종류만 본다(문구는 쓰지 않음)
            result = SendResult(K_UNSUPPORTED if getattr(e, "kind", None) == "unknown_tool" else K_UNKNOWN)
        with self._lock:
            if result.kind == "rate_limited":
                self._blocked_until[(*key, tool)] = self._now() + result.retry_after
            elif result.kind == "forbidden":
                self._forbidden.add(key)
            elif result.kind == K_UNSUPPORTED:
                self._tools.get(key, set()).discard(tool)
        return result
