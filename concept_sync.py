"""
4.8.0: 온톨로지 사용(개념 분류) - 게이트웨이(서버 4.28.0) 개념 도구 연동.

기본 "사용 안 함"(config.json의 concept_enabled가 JSON true일 때만). 이 모듈은 기능을 켠 경우에만 gui.py가 지연
import한다 - 꺼져 있으면 어휘 조회·태그 전송·대기열 파일 읽기·스레드 생성이 전혀 없다(4.7.x와 같은 요청 0회).

하는 일
- 저장소별 어휘 조회 qdrant_concept_vocabulary(store): 정상 / 서버 꺼짐(enabled=false) / 구버전 서버("Unknown tool") /
  api 불일치(api != 1) / 조회 실패(네트워크) / 주소 미설정을 구분해 저장소별로 캐시한다(정상·꺼짐·구버전·불일치 30분,
  조회 실패는 5분 - 일시적 끊김 뒤 너무 오래 분류를 못 하지 않게). 캐시가 살아 있으면 다시 조회하지 않는다.
- 등록이 끝난 문서의 텍스트 청크를 어휘로 분류(concept_extract) → qdrant_concept_tag(store, source, tags, model, vrev).
  한 호출은 max_tags_per_call(최대 200) 이하·인자 JSON 240KB 이하로 나눠 보내고, 저장소 키별 분당 20회를 넘지 않는다.
- 태그 응답의 rev가 보낸 vrev와 다르면 어휘 캐시를 지우고(다음 분류 때 다시 받음), 파일별로 쓴 vrev를 기억해 현재
  판보다 낮은 파일 수를 "재분류 가능"으로 보여 준다(자동 재분류는 하지 않음 - PC 부담).
- 실패 사유별 처리: rate_limited(retry_after)·graph_unavailable·busy·timeout·네트워크 끊김 → 대기열에 남겨 나중에
  재전송(지수 백오프, retry_after 준수, 재시작 뒤에도 이어서) / invalid_args·too_large·forbidden·disabled·error →
  버리고 사유만 표시(재시도 안 함).
- 개인 저장소("mine"): 새 개념 후보(new)를 묻지도 보내지도 않는다(서버 accept_new=false와 별개로 클라이언트도 고정).
  외부(인터넷·호스트 이름) LLM 주소면 개인 저장소 문서는 분류하지 않고 사유를 표시한다(이 PC·사내 주소만 허용).
- 설정 변경 즉시 반영: 조각(LLM 호출)마다 저장된 설정(host.settings()·host.allow_external())을 새로 읽어 점검 서명과
  비교하고, 달라졌으면 그 파일(과 같은 묶음의 남은 파일)을 멈추고 '재점검 필요'로 기록한다(남은 조각은 보내지 않음).
  개인 저장소의 외부 주소 검사도 조각마다 새로 읽은 설정으로 한다.
- 분류 실패·LLM 없음·서버 구버전·enabled=false는 등록을 막지 않는다(등록이 끝난 뒤 백그라운드에서만 동작, 예외는 모두
  여기서 잡는다).

보안
- 로그(app.log)·화면 진행 로그·오류 문구에는 문서 본문·프롬프트·키·개념 이름·파일 이름을 쓰지 않는다(숫자·사유 종류만).
- 대기열 파일(concept_queue.json, 설정 파일과 같은 폴더)에는 재전송에 필요한 source(파일 경로)·chunk_index·개념 이름이
  들어간다 - 서버로 다시 보내기 위한 로컬 데이터라 허용하되 본문은 넣지 않는다. 항목 수·태그 수·보관 기간·파일 크기
  상한을 두고, 가능한 범위에서 현재 사용자만 읽게 권한을 줄인다(POSIX 0600. Windows는 사용자 폴더 상속 권한).
  파일을 읽을 때는 어떤 깨짐·변조에도 빈 대기열로 시작하고, 항목마다 다시 검증해 어긋난 항목만 버린다. 대기 항목에는
  저장소 키 URL 지문(SHA-256 앞 12자리 - 키 값은 넣지 않음)을 넣어, 저장소 키가 바뀌면 예전 항목은 보내지 않고 버린다.
  분류 이력(files: 파일별 사용 어휘 판)은 90일이 지나면 지운다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import concept_extract as ce
import vision_models as vm

_log = logging.getLogger("concept_sync")

VOCAB_TOOL = "qdrant_concept_vocabulary"
TAG_TOOL = "qdrant_concept_tag"
API_VERSION = 1

STORE_MINE, STORE_SHARED, STORE_PROPOSAL = "mine", "shared", "proposal"
STORES = (STORE_MINE, STORE_SHARED, STORE_PROPOSAL)
# 등록 도구 -> 개념 도구의 store 값(register._STORE_TOOL_INFO와 같은 구분: 개인/공용/제안서(전략기획실) 저장소)
STORE_BY_TOOL = {"qdrant_store_mine": STORE_MINE, "qdrant-store": STORE_SHARED, "qdrant_store_proposal": STORE_PROPOSAL}
STORE_LABELS = {STORE_MINE: "개인", STORE_SHARED: "공용", STORE_PROPOSAL: "전략기획실"}

CACHE_SECONDS = 30 * 60
FAILED_CACHE_SECONDS = 5 * 60
CHECK_MAX_AGE = 30 * 60  # LLM 점검 결과를 분류 전에 다시 쓰는 최대 시간(넘으면 다시 점검)

MAX_TAGS_PER_CALL = 200
MAX_ARGS_BYTES = 256 * 1024  # 서버 상한
ARGS_BYTES_TARGET = 240 * 1024  # 여유를 두고 이보다 작게 나눈다(ASCII 이스케이프 기준 - 가장 크게 잡는 쪽)
MAX_SOURCE_CHARS = 500
MAX_CHUNK_INDEX = 100000
MAX_MODEL_CHARS = 64
CALLS_PER_MINUTE = 20  # 서버 키별 상한(어휘 조회도 함께 센다)
RATE_WINDOW = 60.0
MAX_CONSECUTIVE_SERVER_ERRORS = 3  # LLM 호출이 연속으로 이만큼 실패하면 그 파일은 그만둔다

V_OK = "ok"
V_DISABLED = "disabled"
V_OLD_SERVER = "old_server"
V_API_MISMATCH = "api_mismatch"
V_FAILED = "failed"
V_NOT_CONFIGURED = "not_configured"
VOCAB_STATE_SHORT = {
    V_OK: "정상", V_DISABLED: "서버 꺼짐", V_OLD_SERVER: "구버전 서버", V_API_MISMATCH: "api 불일치",
    V_FAILED: "조회 실패", V_NOT_CONFIGURED: "주소 미설정",
}
VOCAB_SKIP_REASONS = {
    V_DISABLED: "서버 개념 기능(온톨로지) 꺼짐(이 저장소는 미적용)",
    V_OLD_SERVER: "구버전 서버(게이트웨이에 개념 기능 없음)",
    V_API_MISMATCH: "서버 버전이 맞지 않음 – 프로그램 업데이트 필요",
    V_FAILED: "서버 개념 목록 조회 실패(네트워크)",
    V_NOT_CONFIGURED: "저장소 주소 미설정",
}
REASON_PRIVATE_EXTERNAL = "개인 저장소 문서는 외부 LLM 주소로 보내지 않음(이 PC·사내 주소만 허용)"
REASON_SOURCE_TOO_LONG = f"파일 경로가 너무 김({MAX_SOURCE_CHARS}자 초과)"
REASON_LLM_FAILED = "LLM 호출이 연속으로 실패함"
REASON_TOO_MANY_PENDING = "건너뜀(대기 과다 - 분류 대기 중인 조각이 너무 많음)"
MAX_PENDING_CHUNKS = 3000  # 메모리에 들고 있는 분류 대기 조각(본문) 합계 상한 - 넘는 파일은 본문을 보관하지 않고 건너뜀
MAX_VOCAB_ITEMS = 1000  # 어휘 응답에서 받는 개념 수 상한(이보다 많으면 앞 1000개만)

# 태그 전송 실패 사유(서버 고정 문구)
RETRY_REASONS = frozenset({"rate_limited", "graph_unavailable", "busy", "timeout"})
DISCARD_REASONS = frozenset({"invalid_args", "too_large", "forbidden", "disabled", "error"})
REASON_LABELS = {
    "rate_limited": "호출 한도 초과", "graph_unavailable": "서버 그래프 DB 연결 안 됨", "busy": "서버 바쁨",
    "timeout": "서버 시간 초과", "network": "네트워크 연결 실패", "not_found": "등록 문서를 아직 못 찾음",
    "invalid_args": "형식 오류", "too_large": "요청이 너무 큼", "forbidden": "권한 없음",
    "disabled": "서버 기능 꺼짐", "error": "서버 오류", "old_server": "구버전 서버", "unknown": "알 수 없는 응답",
    "attempts": "재시도 한도 초과", "not_configured": "저장소 주소 미설정",
    "store_changed": "저장소 키가 바뀜",
}

# 대기열 파일 상한
QUEUE_FILE_NAME = "concept_queue.json"
QUEUE_MAX_ITEMS = 200  # 묶음(호출 1회분) 수
QUEUE_MAX_TAGS = 5000  # 대기 중인 청크 태그 합계
QUEUE_MAX_AGE = 7 * 24 * 3600
QUEUE_MAX_ATTEMPTS = 8
QUEUE_MAX_FILE_ENTRIES = 1000  # 재분류 판단용 파일별 vrev 기록 수
QUEUE_FILE_MAX_AGE = 90 * 24 * 3600  # 분류 이력(files) 보관 기한
QUEUE_MAX_BYTES = 8 * 1024 * 1024
QUEUE_CLOCK_SKEW = 60.0  # created_at/at이 지금보다 이만큼 넘게 미래면 변조로 보고 버림
NOT_FOUND_MAX_ATTEMPTS = 3
BACKOFF_BASE = 30.0
BACKOFF_MAX = 3600.0
RETRY_AFTER_MAX = 3600.0


def store_for_tool(store_tool: str) -> str | None:
    return STORE_BY_TOOL.get(store_tool)


def safe_model_name(model) -> str:
    """서버 model 인자: 허용 문자([A-Za-z0-9._:/-])만 남기고 64자까지. 남는 게 없으면 "unknown"."""
    cleaned = re.sub(r"[^A-Za-z0-9._:/-]", "", str(model or ""))[:MAX_MODEL_CHARS]
    return cleaned or "unknown"


def _int_or(value, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _error_kind(exc) -> str:
    """register.ConceptToolError의 kind(없으면 network). 문구는 쓰지 않는다."""
    kind = getattr(exc, "kind", None)
    return kind if isinstance(kind, str) else "network"


def _default_call(store: str, tool: str, args: dict) -> dict:
    import register  # gui가 이미 불러 둔 모듈(이 모듈은 켠 경우에만 import됨)
    return register.call_concept_tool(store, tool, args)


def url_fingerprint(url: str) -> str:
    """저장소 키 URL의 짧은 지문(SHA-256 앞 12자리). 키 값 자체는 어디에도 저장하지 않는다. 주소가 없으면 ""."""
    if not url:
        return ""
    return hashlib.sha256(("concept-url:" + str(url)).encode("utf-8")).hexdigest()[:12]


def _default_url_fp(store: str) -> str:
    """지금 설정된 그 저장소 키 URL의 지문(주소 미설정이면 ""). 네트워크 없음."""
    import register
    url = getattr(register, register.CONCEPT_STORE_URLS.get(store, ""), "") or ""
    return "" if register._is_placeholder_url(url) else url_fingerprint(url)


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _reject_json_constant(name):
    raise ValueError("NaN/Infinity 거부")


# ---------------------------------------------------------------
# 어휘(저장소별, 30분 캐시)
# ---------------------------------------------------------------
@dataclass
class VocabInfo:
    store: str
    state: str
    fetched_at: float = 0.0
    rev: int = 0
    concepts: list = field(default_factory=list)  # [{"name", "aliases"}] - 화면·로그에 쓰지 않는다
    concept_count: int = 0
    max_concepts: int = ce.MAX_CONCEPTS_PER_CHUNK
    max_new: int = ce.MAX_NEW_PER_CHUNK
    max_tags: int = MAX_TAGS_PER_CALL
    accept_new: bool = False

    @property
    def usable(self) -> bool:
        return self.state == V_OK

    @property
    def ttl(self) -> float:
        return FAILED_CACHE_SECONDS if self.state == V_FAILED else CACHE_SECONDS

    def short(self) -> str:
        text = VOCAB_STATE_SHORT.get(self.state, self.state)
        if self.state == V_OK:
            text += f"(판 {self.rev}·개념 {self.concept_count})"
        return text


def parse_vocabulary(store: str, data, now: float) -> VocabInfo:
    """qdrant_concept_vocabulary 응답 -> VocabInfo. 형식이 이상하면 api 불일치로 본다."""
    if not isinstance(data, dict) or _int_or(data.get("api"), -1) != API_VERSION:
        return VocabInfo(store, V_API_MISMATCH, now)
    if data.get("enabled") is not True:
        return VocabInfo(store, V_DISABLED, now)
    concepts = []
    items = data.get("concepts")
    # 개념은 최대 MAX_VOCAB_ITEMS개, 이름·별칭은 이름 형식(2~50자, 제어·서식 문자 없음)을 통과한 것만 받는다
    for item in (items if isinstance(items, list) else [])[:MAX_VOCAB_ITEMS]:
        if isinstance(item, dict) and ce._valid_name(item.get("name")):
            aliases = item.get("aliases")
            concepts.append({"name": item["name"],
                             "aliases": [a for a in aliases if ce._valid_name(a)] if isinstance(aliases, list) else []})
    limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
    rev = _int_or(data.get("rev"), 0)
    return VocabInfo(
        store, V_OK, now, rev=max(rev, 0), concepts=concepts,
        concept_count=max(_int_or(data.get("concept_count"), len(concepts)), 0),
        max_concepts=min(max(_int_or(limits.get("max_concepts_per_chunk"), ce.MAX_CONCEPTS_PER_CHUNK), 0),
                         ce.MAX_CONCEPTS_PER_CHUNK),
        max_new=min(max(_int_or(limits.get("max_new_per_chunk"), ce.MAX_NEW_PER_CHUNK), 0), ce.MAX_NEW_PER_CHUNK),
        max_tags=min(max(_int_or(limits.get("max_tags_per_call"), MAX_TAGS_PER_CALL), 1), MAX_TAGS_PER_CALL),
        # 개인 저장소는 서버 값과 무관하게 새 후보를 보내지 않는다
        accept_new=data.get("accept_new") is True and store != STORE_MINE,
    )


class VocabCache:
    def __init__(self, call_fn, now_fn=time.time, before_call=None):
        self._call = call_fn
        self._now = now_fn
        self._before_call = before_call  # 호출 한도(분당 20회) 대기
        self._lock = threading.Lock()
        self._items: dict[str, VocabInfo] = {}

    def peek(self, store: str) -> VocabInfo | None:
        """캐시에 있는 값(만료 여부와 무관, 네트워크 없음) - 화면 표시용."""
        with self._lock:
            return self._items.get(store)

    def invalidate(self, store: str) -> None:
        with self._lock:
            self._items.pop(store, None)

    def put(self, info: VocabInfo) -> None:
        """4.8.4: 밖(concept_status - 메인 화면 서버 개념 기능(온톨로지) 상태 조회)에서 받은 결과를 넣는다. 이미 있는 값보다
        오래된 것이면 무시한다(분류용 조회 결과를 덮지 않게)."""
        if not isinstance(info, VocabInfo) or info.store not in STORES:
            return
        with self._lock:
            current = self._items.get(info.store)
            if current is None or current.fetched_at <= info.fetched_at:
                self._items[info.store] = info

    def get(self, store: str) -> VocabInfo:
        now = self._now()
        with self._lock:
            info = self._items.get(store)
            if info is not None and now - info.fetched_at < info.ttl:
                return info
        info, cacheable = self._fetch(store, now)
        if cacheable:
            with self._lock:
                self._items[store] = info
        return info

    def _fetch(self, store: str, now: float) -> tuple[VocabInfo, bool]:
        """(결과, 캐시할지). 호출 한도 대기 중에 꺼지면 조회하지 않고 조회 실패로 돌려준다(캐시하지 않음 - 다시 켰을 때
        5분 동안 '조회 실패'로 남지 않게)."""
        try:
            if self._before_call is not None and self._before_call(store) is False:
                return VocabInfo(store, V_FAILED, now), False
            data = self._call(store, VOCAB_TOOL, {"store": store})
        except Exception as e:  # noqa: BLE001 - 어떤 실패도 분류만 건너뛴다
            kind = _error_kind(e)
            state = {"unknown_tool": V_OLD_SERVER, "not_configured": V_NOT_CONFIGURED}.get(kind, V_FAILED)
            return VocabInfo(store, state, now), True
        return parse_vocabulary(store, data, now), True


# ---------------------------------------------------------------
# 호출 한도(저장소 키별 분당 20회)
# ---------------------------------------------------------------
class RateLimiter:
    def __init__(self, limit: int = CALLS_PER_MINUTE, window: float = RATE_WINDOW, now_fn=time.monotonic,
                 sleep_fn=time.sleep):
        self.limit, self.window = limit, window
        self._now, self._sleep = now_fn, sleep_fn
        self._lock = threading.Lock()
        self._calls: dict[str, list[float]] = {}
        self._blocked_until: dict[str, float] = {}

    def block(self, store: str, seconds: float) -> None:
        """서버가 retry_after를 주면 그 시간 동안 이 저장소로는 보내지 않는다."""
        with self._lock:
            self._blocked_until[store] = max(self._blocked_until.get(store, 0.0), self._now() + max(seconds, 0.0))

    def wait_time(self, store: str) -> float:
        with self._lock:
            now = self._now()
            calls = [t for t in self._calls.get(store, []) if now - t < self.window]
            self._calls[store] = calls
            wait = max(self._blocked_until.get(store, 0.0) - now, 0.0)
            if len(calls) >= self.limit:
                wait = max(wait, calls[0] + self.window - now)
            return wait

    def acquire(self, store: str, should_stop=None) -> bool:
        """보낼 수 있을 때까지 기다린 뒤 호출 1회를 기록한다. should_stop()이 참이 되면 False."""
        while True:
            wait = self.wait_time(store)
            if wait <= 0:
                with self._lock:
                    self._calls.setdefault(store, []).append(self._now())
                return True
            if should_stop is not None and should_stop():
                return False
            self._sleep(min(wait, 1.0))


# ---------------------------------------------------------------
# 태그 만들기·나누기
# ---------------------------------------------------------------
def make_tag(chunk_index: int, result: ce.ExtractResult, vocab: VocabInfo, send_new: bool) -> dict:
    tags = result.tags[:vocab.max_concepts]
    new = list(result.new[:vocab.max_new]) if send_new else []
    return {"chunk_index": chunk_index, "concepts": [t.name for t in tags],
            "evidence_ok": [bool(t.evidence_ok) for t in tags], "new": new}


def tag_args(store: str, source: str, tags: list, model: str, vrev: int) -> dict:
    return {"store": store, "source": source, "tags": tags, "model": model, "vrev": vrev}


def args_bytes(args: dict) -> int:
    """인자 JSON 크기(ASCII 이스케이프 기준 - UTF-8 그대로보다 크거나 같아 가장 보수적)."""
    return len(json.dumps(args, ensure_ascii=True, separators=(",", ":")))


def split_tags(store: str, source: str, tags: list, model: str, vrev: int,
               max_per_call: int = MAX_TAGS_PER_CALL, max_bytes: int = ARGS_BYTES_TARGET) -> list[list]:
    """tags를 호출 1회분 묶음으로 나눈다(개수 max_per_call 이하, 인자 JSON max_bytes 이하)."""
    max_per_call = max(1, min(max_per_call, MAX_TAGS_PER_CALL))
    base = args_bytes(tag_args(store, source, [], model, vrev))
    batches, current, size = [], [], base
    for tag in tags:
        tag_size = len(json.dumps(tag, ensure_ascii=True, separators=(",", ":"))) + 1
        if current and (len(current) >= max_per_call or size + tag_size > max_bytes):
            batches.append(current)
            current, size = [], base
        current.append(tag)
        size += tag_size
    if current:
        batches.append(current)
    return batches


# ---------------------------------------------------------------
# 대기열 파일
# ---------------------------------------------------------------
class TagQueue:
    """재전송 대기열 + 파일별 사용 어휘 판(vrev). 파일 형식:
    {"version": 1, "items": [{"id", "store", "source", "tags", "model", "vrev", "attempts", "nf", "next_at",
     "reason", "created_at", "ufp"}], "files": [{"store", "source", "vrev", "at"}]}
    ufp: 넣을 때의 저장소 키 URL 지문(키 값 아님). 4.8.0 정식 배포 전 시험본이 만든 지문 없는 항목은 읽을 때 버린다."""

    VERSION = 1

    def __init__(self, path: Path, now_fn=time.time):
        self.path = Path(path)
        self._now = now_fn
        self._lock = threading.RLock()
        self.items: list[dict] = []
        self.files: dict[tuple[str, str], dict] = {}
        self.dropped = 0  # 상한으로 버린 묶음 수(이번 실행)
        self._load()

    # -- 읽기·쓰기 --
    def _load(self):
        """어떤 깨짐·변조에도 예외 없이 끝낸다: 파일을 못 읽으면 빈 대기열, 항목이 어긋나면 그 항목만 버린다.
        경고에는 예외 종류만 남긴다(내용·파일 이름 없음)."""
        try:
            self._load_unchecked()
        except Exception as e:  # noqa: BLE001 - 깨진 파일은 빈 대기열로 시작(다음 저장 때 덮어씀)
            self.items, self.files = [], {}
            _log.warning("개념 분류 대기열 파일을 읽지 못해 비우고 시작합니다(%s)", type(e).__name__)

    def _load_unchecked(self):
        if not self.path.exists() or self.path.stat().st_size > QUEUE_MAX_BYTES:
            return
        data = json.loads(self.path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)
        if not isinstance(data, dict):
            return
        now = self._now()
        items, files = data.get("items"), data.get("files")
        for item in items if isinstance(items, list) else []:
            clean = self._clean_item(item, now)
            if clean is not None:
                self.items.append(clean)
        for entry in files if isinstance(files, list) else []:
            if not isinstance(entry, dict):
                continue
            store, source, vrev, at = entry.get("store"), entry.get("source"), entry.get("vrev"), entry.get("at")
            if (store in STORES and isinstance(source, str) and 1 <= len(source) <= MAX_SOURCE_CHARS
                    and isinstance(vrev, int) and not isinstance(vrev, bool) and vrev >= 0
                    and _finite_number(at) and 0 <= at <= now + QUEUE_CLOCK_SKEW):
                self.files[(store, source)] = {"vrev": vrev, "at": float(at)}
        self._apply_limits()

    @staticmethod
    def _clean_tag(tag) -> dict | None:
        if not isinstance(tag, dict):
            return None
        idx, concepts, evidence, new = tag.get("chunk_index"), tag.get("concepts"), tag.get("evidence_ok"), tag.get("new")
        if not (isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx <= MAX_CHUNK_INDEX):
            return None
        if not (isinstance(concepts, list) and len(concepts) <= ce.MAX_CONCEPTS_PER_CHUNK
                and all(ce._valid_name(c) for c in concepts)):
            return None
        if not (isinstance(evidence, list) and len(evidence) == len(concepts)
                and all(isinstance(e, bool) for e in evidence)):
            return None
        if not (isinstance(new, list) and len(new) <= ce.MAX_NEW_PER_CHUNK and all(ce._valid_name(n) for n in new)):
            return None
        return {"chunk_index": idx, "concepts": list(concepts), "evidence_ok": list(evidence), "new": list(new)}

    @classmethod
    def _clean_item(cls, item, now: float) -> dict | None:
        """파일에서 읽은 항목을 다시 검증해 알려진 키만 담은 새 dict로(어긋나면 None - 그 항목만 버림)."""
        if not isinstance(item, dict):
            return None
        store, source, tags = item.get("store"), item.get("source"), item.get("tags")
        if store not in STORES or not (isinstance(source, str) and 1 <= len(source) <= MAX_SOURCE_CHARS):
            return None
        if not (isinstance(tags, list) and 1 <= len(tags) <= MAX_TAGS_PER_CALL):
            return None
        vrev, attempts, nf = item.get("vrev"), item.get("attempts"), item.get("nf", 0)
        for value in (vrev, attempts, nf):
            if not isinstance(value, int) or isinstance(value, bool):
                return None
        if vrev < 0 or not (0 <= attempts < QUEUE_MAX_ATTEMPTS) or not (0 <= nf <= NOT_FOUND_MAX_ATTEMPTS):
            return None
        next_at, created_at = item.get("next_at"), item.get("created_at")
        if not (_finite_number(next_at) and _finite_number(created_at) and created_at <= now + QUEUE_CLOCK_SKEW):
            return None
        ufp = item.get("ufp")
        if not (isinstance(ufp, str) and re.fullmatch(r"[0-9a-f]{12}", ufp)):
            return None  # 저장소 키 지문 없음(예전 형식)·형식 오류 - 어느 저장소로 갈지 확인할 수 없어 버림
        clean_tags = []
        for tag in tags:
            clean = cls._clean_tag(tag)
            if clean is None:
                return None
            clean_tags.append(clean)
        item_id = item.get("id")
        reason = item.get("reason")
        return {"id": item_id if isinstance(item_id, str) and re.fullmatch(r"[0-9a-f]{1,32}", item_id)
                else uuid.uuid4().hex[:12],
                "store": store, "source": source, "tags": clean_tags, "model": safe_model_name(item.get("model")),
                "vrev": vrev, "attempts": attempts, "nf": nf, "next_at": float(next_at), "created_at": float(created_at),
                "reason": reason if isinstance(reason, str) and len(reason) <= 32 else "", "ufp": ufp}

    def save(self) -> bool:
        with self._lock:
            files = sorted(({"store": s, "source": src, "vrev": v["vrev"], "at": v["at"]}
                            for (s, src), v in self.files.items()), key=lambda e: e["at"])
            data = {"version": self.VERSION, "items": self.items, "files": files}
            tmp = self.path.with_name(self.path.name + ".tmp")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                _restrict(tmp)
                os.replace(tmp, self.path)
                _restrict(self.path)
                return True
            except Exception as e:  # noqa: BLE001 - 저장 실패는 이번 실행 메모리에만 남김
                _log.warning("개념 분류 대기열 파일을 저장하지 못했습니다(%s)", type(e).__name__)
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
                return False

    def _apply_limits(self):
        now = self._now()
        before = len(self.items)
        self.items = [i for i in self.items if now - float(i["created_at"]) <= QUEUE_MAX_AGE
                      and i["attempts"] < QUEUE_MAX_ATTEMPTS]
        self.items.sort(key=lambda i: float(i["created_at"]))
        while len(self.items) > QUEUE_MAX_ITEMS or (self.items and self.tag_count() > QUEUE_MAX_TAGS):
            self.items.pop(0)  # 가장 오래된 것부터 버림
        self.dropped += before - len(self.items)
        for key in [k for k, v in self.files.items() if now - v["at"] > QUEUE_FILE_MAX_AGE]:
            self.files.pop(key, None)  # 분류 이력은 90일만 보관
        if len(self.files) > QUEUE_MAX_FILE_ENTRIES:
            for key, _v in sorted(self.files.items(), key=lambda kv: kv[1]["at"])[:len(self.files)
                                                                                 - QUEUE_MAX_FILE_ENTRIES]:
                self.files.pop(key, None)

    # -- 대기열 --
    def tag_count(self) -> int:
        return sum(len(i["tags"]) for i in self.items)

    def __len__(self) -> int:
        with self._lock:
            return len(self.items)

    def add(self, store, source, tags, model, vrev, reason, delay, attempts=1, nf=0, ufp="") -> dict:
        """ufp: 지금 저장소 키 URL 지문(url_fingerprint). 재전송 때 그 저장소의 지문과 다르면 보내지 않고 버린다."""
        with self._lock:
            now = self._now()
            item = {"id": uuid.uuid4().hex[:12], "store": store, "source": source, "tags": tags, "model": model,
                    "vrev": int(vrev), "attempts": attempts, "nf": nf, "next_at": now + delay, "reason": reason,
                    "created_at": now, "ufp": ufp}
            self.items.append(item)
            self._apply_limits()
            self.save()
            return item

    def reschedule(self, item: dict, reason: str, delay: float, nf: int | None = None) -> bool:
        """재전송 실패: 시도 수를 올리고 다음 시각을 정한다. 한도를 넘으면 지우고 False."""
        with self._lock:
            item["attempts"] += 1
            item["reason"] = reason
            item["next_at"] = self._now() + delay
            if nf is not None:
                item["nf"] = nf
            if item["attempts"] >= QUEUE_MAX_ATTEMPTS:
                self._remove(item)
                self.save()
                return False
            self.save()
            return True

    def remove(self, item: dict):
        with self._lock:
            self._remove(item)
            self.save()

    def _remove(self, item: dict):
        self.items = [i for i in self.items if i.get("id") != item.get("id")]

    def due(self) -> dict | None:
        with self._lock:
            now = self._now()
            ready = [i for i in self.items if float(i["next_at"]) <= now]
            return min(ready, key=lambda i: float(i["next_at"])) if ready else None

    def next_due_at(self) -> float | None:
        with self._lock:
            return min((float(i["next_at"]) for i in self.items), default=None)

    def clear(self):
        with self._lock:
            self.items = []
            self.save()

    # -- 파일별 어휘 판 --
    def record_file(self, store: str, source: str, vrev: int):
        with self._lock:
            self.files[(store, source)] = {"vrev": int(vrev), "at": self._now()}
            self._apply_limits()
            self.save()

    def reclass_count(self, current_revs: dict[str, int]) -> int:
        with self._lock:
            return sum(1 for (store, _src), v in self.files.items()
                       if store in current_revs and v["vrev"] < current_revs[store])


def _restrict(path: Path):
    """현재 사용자만 읽고 쓰게(POSIX 0600). Windows의 os.chmod는 읽기 전용 표시만 바꾸므로 사용자 폴더 상속 권한에
    맡긴다(설치 폴더는 %LOCALAPPDATA% 아래 - 다른 일반 사용자는 읽을 수 없음)."""
    if os.name == "nt":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------
# 분류·전송 작업
# ---------------------------------------------------------------
@dataclass
class Job:
    """등록이 끝난 파일 하나·저장소 하나의 분류 작업. chunks: {chunk_index: 본문} (메모리에만)."""
    store: str
    source: str
    name: str  # 화면 표시용 파일 이름(로그에는 쓰지 않음)
    chunks: dict
    truncated: bool = False


@dataclass
class Host:
    """gui.py가 넘기는 접근 함수들(시험에서는 가짜). log는 화면 진행 로그(본문·이름 없이 숫자만 넘긴다)."""
    enabled: Callable[[], bool]
    settings: Callable[[], vm.RoleSettings]
    allow_external: Callable[[], bool]
    threshold: Callable[[], float] = lambda: vm.CONCEPT_DEFAULT_THRESHOLD
    get_check: Callable[[], object] = lambda: None
    set_check: Callable[[object], None] = lambda check: None
    busy: Callable[[], bool] = lambda: False
    log: Callable[[str], None] = lambda msg: None
    refresh: Callable[[], None] = lambda: None
    check_fn: Callable = None  # vm.concept_check 대역(시험용)
    complete_fn: Callable = None  # LLM 생성 함수 대역(시험용)


def file_skip_reason(check, signature, vocab: VocabInfo | None, store: str, settings: vm.RoleSettings) -> str:
    """이 파일·저장소를 지금 분류할 수 없으면 사유(화면용, 이름 없음), 할 수 있으면 ""."""
    reason = ce.skip_reason(check, None, signature)
    if reason != ce.REASON_NO_VOCAB:
        return reason
    if vocab is None:
        return ce.REASON_NO_VOCAB
    if not vocab.usable:
        return VOCAB_SKIP_REASONS.get(vocab.state, ce.REASON_NO_VOCAB)
    if store == STORE_MINE and vm.host_scope(settings.url) == vm.SCOPE_PUBLIC:
        return REASON_PRIVATE_EXTERNAL
    return ce.skip_reason(check, vocab.concepts, signature)


@dataclass
class RunStats:
    files: int = 0
    classified_files: int = 0
    chunks: int = 0
    done: int = 0
    fail_format: int = 0
    fail_server: int = 0
    truncated: int = 0
    sent: int = 0
    queued: int = 0
    discarded: int = 0
    skipped: dict = field(default_factory=dict)  # 사유 -> 파일 수


class ConceptSync:
    """저장소별 어휘 캐시·호출 한도·대기열·백그라운드 작업(동시 1개)."""

    def __init__(self, queue_path: Path, call_fn=None, now_fn=time.time, sleep_fn=None, limiter: RateLimiter = None,
                 url_fp_fn=None):
        self._call = call_fn or _default_call
        self._url_fp_fn = url_fp_fn or _default_url_fp  # 저장소 -> 지금 키 URL 지문(시험에서는 가짜)
        self._now = now_fn
        # _stop_event: shutdown()용. 지금 앱은 종료 때 부르지 않는다(작업 스레드는 daemon이라 프로세스와 함께 끝남) -
        # 끄기는 host.enabled()와 stop_current()로 처리하고, shutdown()은 시험·향후 종료 처리용으로 남겨 둔다.
        self._stop_event = threading.Event()
        self._sleep = sleep_fn or (lambda s: self._stop_event.wait(s))
        self.limiter = limiter or RateLimiter(sleep_fn=self._sleep)
        # 어휘 조회 전 호출 한도 대기: 기다리는 동안 꺼지면 조회하지 않는다(꺼진 상태에서 호출 0회)
        self.cache = VocabCache(self._call, now_fn, before_call=lambda store: self.limiter.acquire(
            store, should_stop=lambda: not self._enabled()))
        self.queue = TagQueue(queue_path, now_fn)
        self._lock = threading.Lock()
        self._jobs: list[list[Job]] = []
        self._active_chunks = 0  # 지금 분류 중인 묶음의 조각 수(메모리 상한 계산용)
        # 4.10.0: 서버에 알리는 분류 진행(저장소별 조각 수) - 남은 조각 / [분류됨, 실패](프로그램 실행 후 누적)
        self._active_left: dict[str, int] = {}
        self._totals: dict[str, list[int]] = {}
        self._running = False
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._host: Host | None = None
        self._extractor = None
        self.current_revs: dict[str, int] = {}
        self.last_discard = ""  # 마지막 폐기 사유(화면용 짧은 문구)
        self.last_summary = ""  # 마지막 분류 요약(숫자만)
        self.prefetch_stores: list[str] = []

    # -- 바깥에서 부르는 것 --
    @property
    def running(self) -> bool:
        return self._running

    def submit(self, jobs: list[Job], host: Host) -> None:
        """등록이 끝난 파일들을 백그라운드 분류에 넘긴다(바로 돌아옴)."""
        jobs = [j for j in jobs if j.chunks]
        accepted, over = [], []
        with self._lock:
            self._host = host
            # 메모리 상한: 대기 중(+분류 중) 조각 합계가 MAX_PENDING_CHUNKS를 넘게 되는 파일은 본문을 들고 있지 않고 건너뜀
            pending = self._active_chunks + sum(len(j.chunks) for batch in self._jobs for j in batch)
            for job in jobs:
                if pending + len(job.chunks) > MAX_PENDING_CHUNKS:
                    over.append(job)
                    continue
                pending += len(job.chunks)
                accepted.append(job)
            if accepted:
                self._jobs.append(accepted)
        if over:
            for job in over:
                ce.SKIPPED.add(job.name, REASON_TOO_MANY_PENDING)
                job.chunks = {}  # 본문은 보관하지 않음
            self._log(f"[개념 분류] 건너뜀: {REASON_TOO_MANY_PENDING} (파일 {len(over)}개 - 등록은 정상 완료, "
                      "설정 > 온톨로지 사용 탭에서 목록 확인)")
        self._start(host)

    def start_background(self, host: Host, prefetch: list[str] | None = None) -> None:
        """앱 시작 점검 뒤: 저장소별 어휘를 미리 확인하고(캐시), 대기열을 재전송한다."""
        with self._lock:
            self._host = host
            self.prefetch_stores = [s for s in (prefetch or []) if s in STORES]
        self._start(host)

    def stop_current(self, skip_reason: str = "") -> None:
        """끄기·설정 저장: 진행 중인 LLM 결과는 버리고 다음 확인 지점에서 끝낸다. 아직 분류하지 않은 작업(메모리)은
        버리고(skip_reason을 주면 그 파일들을 그 사유로 '건너뜀' 목록에 남김), 대기열은 파일에 그대로 둔다."""
        with self._lock:
            dropped = [job for batch in self._jobs for job in batch]
            self._jobs.clear()
        ex = self._extractor
        if ex is not None:
            ex.stop()
        self._wake.set()
        if skip_reason and dropped:
            for job in dropped:
                ce.SKIPPED.add(job.name, skip_reason)
            self._log(f"[개념 분류] 건너뜀: {skip_reason} (파일 {len(dropped)}개 - 등록은 정상 완료, "
                      "설정 > 온톨로지 사용 탭에서 목록 확인)")

    def shutdown(self) -> None:
        """작업 스레드를 끝낸다(대기 중인 sleep도 깨움). 앱은 종료 때 부르지 않는다 - __init__의 _stop_event 주석 참고."""
        self._stop_event.set()
        self.stop_current()

    # -- 상태 표시(네트워크 없음) --
    def store_states(self) -> list[tuple[str, VocabInfo]]:
        out = []
        for store in STORES:
            info = self.cache.peek(store)
            if info is not None:
                out.append((store, info))
        return out

    def known_revs(self) -> dict[str, int]:
        revs = {}
        for store, info in self.store_states():
            if info.usable:
                revs[store] = info.rev
        for store, rev in dict(self.current_revs).items():  # 작업 스레드가 쓰는 중일 수 있어 복사본으로
            revs[store] = max(rev, revs.get(store, 0))
        return revs

    def reclass_count(self) -> int:
        return self.queue.reclass_count(self.known_revs())

    def progress(self, store: str) -> tuple[int, int, int]:
        """4.10.0: (남은 조각, 분류된 조각, 실패한 조각) - 숫자만."""
        with self._lock:
            waiting = sum(len(j.chunks) for batch in self._jobs for j in batch if j.store == store)
            done, failed = self._totals.get(store, (0, 0))
            return waiting + self._active_left.get(store, 0), done, failed

    def _count_chunk(self, store: str, ok: bool):
        with self._lock:
            self._active_left[store] = max(0, self._active_left.get(store, 0) - 1)
            self._totals.setdefault(store, [0, 0])[0 if ok else 1] += 1

    def status_lines(self) -> list[str]:
        """상태 박스·툴팁용 짧은 줄(개념 이름·파일 이름·키 없음)."""
        lines = []
        states = self.store_states()
        if states:
            lines.append("서버: " + " · ".join(f"{STORE_LABELS[s]} {i.short()}" for s, i in states))
        pending = len(self.queue)
        if pending:
            lines.append(f"재전송 대기 {pending}건(청크 {self.queue.tag_count()}개)")
        reclass = self.reclass_count()
        if reclass:
            lines.append(f"재분류 가능 {reclass}개 파일(서버 개념 목록이 바뀜 – 다시 등록하면 새 목록으로 분류)")
        if self.last_discard:
            lines.append("최근 폐기: " + self.last_discard)
        if self._running:
            lines.append("개념 분류 진행 중(백그라운드)")
        elif self.last_summary:
            lines.append("최근 분류: " + self.last_summary)
        return lines

    def short_status(self) -> str:
        """메인 상태 줄에 붙일 아주 짧은 글(없으면 "")."""
        parts = []
        bad = [i for _s, i in self.store_states() if i.state in (V_OLD_SERVER, V_API_MISMATCH, V_FAILED)]
        if bad:
            parts.append("서버 " + VOCAB_STATE_SHORT[bad[0].state])
        elif self.store_states() and not any(i.usable for _s, i in self.store_states()):
            parts.append("서버 꺼짐")
        if len(self.queue):
            parts.append(f"대기 {len(self.queue)}건")
        reclass = self.reclass_count()
        if reclass:
            parts.append(f"재분류 가능 {reclass}")
        return ", ".join(parts)

    # -- 작업 스레드 --
    def _start(self, host: Host):
        with self._lock:
            if self._running:
                self._wake.set()
                return
            self._running = True
        self._stop_event.clear()
        thread = threading.Thread(target=self._run, name="concept-sync", daemon=True)
        self._thread = thread
        thread.start()

    def _enabled(self) -> bool:
        host = self._host
        try:
            return bool(host is not None and host.enabled() and not self._stop_event.is_set())
        except Exception:  # noqa: BLE001
            return False

    def _wait_not_busy(self) -> bool:
        """등록 중에는 분류를 멈춘다. 꺼지면 False."""
        while True:
            if not self._enabled():
                return False
            try:
                busy = self._host.busy()
            except Exception:  # noqa: BLE001
                busy = False
            if not busy:
                return True
            self._sleep(1.0)

    def _run(self):
        try:
            self._run_loop()
        except Exception as e:  # noqa: BLE001 - 어떤 오류도 등록·앱에 퍼지지 않게(이름만 기록)
            _log.warning("개념 분류 작업 오류(%s)", type(e).__name__)
        finally:
            with self._lock:
                self._running = False
                restart = bool(self._jobs) and self._enabled()
            self._safe_refresh()
            if restart:  # 끝나는 사이에 들어온 작업
                self._start(self._host)

    def _run_loop(self):
        with self._lock:
            prefetch, self.prefetch_stores = self.prefetch_stores, []
        for store in prefetch:
            if not self._enabled():
                return
            self.cache.get(store)
        self._safe_refresh()
        while True:
            if not self._wait_not_busy():
                return
            with self._lock:
                batch = self._jobs.pop(0) if self._jobs else None
                for job in batch or ():
                    self._active_left[job.store] = self._active_left.get(job.store, 0) + len(job.chunks)
            if batch is not None:
                with self._lock:
                    self._active_chunks = sum(len(j.chunks) for j in batch)
                try:
                    self._classify_batch(batch)
                finally:
                    with self._lock:
                        self._active_chunks = 0
                        self._active_left = {}
                    batch = None
                self._safe_refresh()
                continue
            item = self.queue.due()
            if item is not None:
                self._send_queued(item)
                self._safe_refresh()
                continue
            nxt = self.queue.next_due_at()
            with self._lock:
                if self._jobs:
                    continue
                if nxt is None:
                    return
            self._wake.clear()
            wait = min(max(nxt - self._now(), 0.5), 600.0)
            if self._wake.wait(wait) and not self._enabled():
                return

    def _safe_refresh(self):
        host = self._host
        if host is None:
            return
        try:
            host.refresh()
        except Exception:  # noqa: BLE001
            pass

    def _log(self, msg: str):
        try:
            self._host.log(msg)
        except Exception:  # noqa: BLE001
            pass

    # -- 분류 --
    def _ensure_check(self, settings, allow):
        """LLM 점검 결과: 지금 설정의 것이고 30분 안이면 그대로, 아니면 다시 점검(문서 없이 GET만)."""
        host = self._host
        sig = vm.concept_signature(settings, allow)
        check = host.get_check()
        fresh = (check is not None and getattr(check, "signature", None) == sig
                 and self._now() - float(getattr(check, "checked_at", 0) or 0) < CHECK_MAX_AGE)
        if not fresh:
            check_fn = host.check_fn or vm.concept_check
            try:
                check = check_fn(settings, allow)
            except Exception as e:  # noqa: BLE001
                check = vm.ConceptCheck(vm.STATUS_FAIL, "점검 실패", f"점검 중 오류({type(e).__name__})",
                                        self._now(), signature=sig)
            host.set_check(check)
        return check, sig

    def _current_settings(self):
        """저장된 설정을 지금 새로 읽어 (서명, 설정). 읽기에 실패하면 (None, None) - 호출 쪽은 '바뀜'으로 본다."""
        host = self._host
        try:
            settings = host.settings()
            return vm.concept_signature(settings, host.allow_external() is True), settings
        except Exception:  # noqa: BLE001
            return None, None

    @staticmethod
    def _skip(stats: RunStats, jobs, reason: str):
        for job in jobs:
            ce.SKIPPED.add(job.name, reason)
            stats.skipped[reason] = stats.skipped.get(reason, 0) + 1

    def _classify_batch(self, jobs: list[Job]):
        host = self._host
        stats = RunStats(files=len(jobs))
        settings = host.settings()
        allow = host.allow_external() is True
        check, sig = self._ensure_check(settings, allow)
        for pos, job in enumerate(jobs):
            if not self._wait_not_busy():
                break
            # 파일마다 저장된 설정을 새로 읽는다: 점검한 설정과 다르면 이 파일과 남은 파일은 '재점검 필요'
            current_sig, current = self._current_settings()
            if current_sig != sig:
                self._skip(stats, jobs[pos:], ce.REASON_RECHECK)
                break
            reason = REASON_SOURCE_TOO_LONG if not (1 <= len(job.source) <= MAX_SOURCE_CHARS) else ""
            vocab = None
            if not reason:
                reason = ce.skip_reason(check, None, sig)
                reason = "" if reason == ce.REASON_NO_VOCAB else reason
            if not reason:
                vocab = self.cache.get(job.store)
                reason = file_skip_reason(check, sig, vocab, job.store, current)
            if reason:
                self._skip(stats, [job], reason)
                continue
            outcome = self._classify_job(job, vocab, settings, allow, sig, stats)
            if outcome == "stopped" and (self._enabled() or self._current_settings()[0] != sig):
                # 켜진 채로 멈춤 = 설정 [저장]의 stop_current(점검 결과가 초기화됨), 또는 설정이 바뀜 - '재점검 필요'로 남김
                outcome = "recheck"
            if outcome == "recheck":
                self._skip(stats, jobs[pos:], ce.REASON_RECHECK)
                break
            if outcome == "stopped":
                break
        self._report(stats)

    def _classify_job(self, job: Job, vocab: VocabInfo, settings, allow, sig, stats: RunStats) -> str:
        """한 파일 분류·전송. 돌려주는 값: "done" / "stopped"(끄기·중지) / "recheck"(도중에 저장된 설정이 바뀜 -
        이 파일의 남은 조각은 LLM에 보내지 않고, 이미 분류한 조각의 태그도 서버에 보내지 않는다)."""
        host = self._host
        extractor = ce.ConceptExtractor(settings, allow_external=allow, threshold=host.threshold(),
                                        complete_fn=host.complete_fn)
        self._extractor = extractor
        send_new = vocab.accept_new and job.store != STORE_MINE
        words = ce.Vocabulary(vocab.concepts)
        tags, consecutive = [], 0
        indexes = sorted(i for i in job.chunks if isinstance(i, int) and 0 <= i <= MAX_CHUNK_INDEX)
        stats.chunks += len(indexes)
        stats.truncated += 1 if job.truncated else 0
        try:
            for idx in indexes:
                if not self._wait_not_busy():
                    extractor.stop()
                    return "stopped"
                # 조각마다 저장된 설정(외부 전송 허용·LLM 주소·모델·키)을 새로 읽어 점검한 설정과 비교한다 - 사용자가
                # 도중에 '외부 전송 허용'을 끄거나 주소를 바꿔 저장했으면 남은 조각을 예전 서버로 보내지 않는다.
                current_sig, current = self._current_settings()
                if current_sig != sig:
                    extractor.stop()
                    return "recheck"
                # 개인 저장소 본문은 외부 주소로 보내지 않는다(새로 읽은 설정 기준)
                if job.store == STORE_MINE and vm.host_scope(current.url) == vm.SCOPE_PUBLIC:
                    self._skip(stats, [job], REASON_PRIVATE_EXTERNAL)
                    return "done"
                result = extractor.extract(job.chunks[idx], words, accept_new=send_new)
                if result.ok:
                    self._count_chunk(job.store, True)
                    consecutive = 0
                    stats.done += 1
                    tags.append(make_tag(idx, result, vocab, send_new))
                    continue
                if result.error == ce.ERR_STOPPED:
                    return "stopped"
                if result.error in (ce.ERR_POLICY, ce.ERR_VOCAB):
                    self._skip(stats, [job], result.message or "분류할 수 없는 설정")
                    return "done"
                self._count_chunk(job.store, False)
                if result.error == ce.ERR_FORMAT:
                    stats.fail_format += 1
                    continue
                stats.fail_server += 1
                consecutive += 1
                if consecutive >= MAX_CONSECUTIVE_SERVER_ERRORS:
                    self._skip(stats, [job], REASON_LLM_FAILED)
                    break
        finally:
            self._extractor = None
        if tags:
            stats.classified_files += 1
            model = safe_model_name(settings.model)
            for batch in split_tags(job.store, job.source, tags, model, vocab.rev, vocab.max_tags):
                if not self._enabled():
                    return "stopped"  # 꺼짐: 아직 보내지 않은 태그는 보내지 않는다
                self._send(job.store, job.source, batch, model, vocab.rev, stats)
        return "done"

    # -- 전송 --
    def _send(self, store, source, tags, model, vrev, stats: RunStats | None = None,
              item: dict | None = None) -> str:
        """태그 한 묶음 전송. item이 있으면 대기열 재전송. 돌려주는 값: ok / retry / drop / stopped."""
        if not self.limiter.acquire(store, should_stop=lambda: not self._enabled()):
            return "stopped"  # 꺼짐 - 새 묶음은 보내지 않고, 대기열 항목은 파일에 그대로 둔다
        args = tag_args(store, source, tags, model, vrev)
        try:
            resp = self._call(store, TAG_TOOL, args)
        except Exception as e:  # noqa: BLE001
            kind = _error_kind(e)
            if kind == "unknown_tool":
                self.cache.invalidate(store)
                return self._discard("old_server", stats, item)
            if kind in ("network", "timeout"):
                return self._retry(kind, 0.0, args, stats, item)
            return self._discard("not_configured" if kind == "not_configured" else "error", stats, item)
        if not isinstance(resp, dict):
            return self._discard("unknown", stats, item)
        if resp.get("ok") is True:
            if stats is not None:
                stats.sent += 1
            if item is not None:
                self.queue.remove(item)
            self.queue.record_file(store, source, vrev)
            rev = resp.get("rev")
            if isinstance(rev, int) and not isinstance(rev, bool) and rev != vrev:
                self.cache.invalidate(store)  # 어휘가 바뀜 - 다음 분류 때 다시 받는다
                self.current_revs[store] = rev
            not_found = _int_or(resp.get("not_found"), 0)
            nf_done = int(item.get("nf", 0)) if item is not None else 0
            if not_found > 0 and nf_done < NOT_FOUND_MAX_ATTEMPTS:
                # 등록 직후 너무 빨리 보냈을 수 있음 - 같은 묶음을 잠시 뒤 한 번 더(같은 청크는 최신 요청이 이김)
                self.queue.add(store, source, tags, model, vrev, "not_found", BACKOFF_BASE * (nf_done + 1),
                               attempts=1, nf=nf_done + 1, ufp=self._url_fp(store))
                if stats is not None:
                    stats.queued += 1
            return "ok"
        reason = resp.get("reason") if isinstance(resp.get("reason"), str) else "unknown"
        if reason in RETRY_REASONS:
            retry_after = resp.get("retry_after")
            retry_after = float(retry_after) if isinstance(retry_after, (int, float)) and not isinstance(
                retry_after, bool) and retry_after == retry_after else 0.0
            retry_after = min(max(retry_after, 0.0), RETRY_AFTER_MAX)
            if reason == "rate_limited" and retry_after:
                self.limiter.block(store, retry_after)
            return self._retry(reason, retry_after, args, stats, item)
        return self._discard(reason if reason in DISCARD_REASONS else "unknown", stats, item)

    def _retry(self, reason, retry_after, args, stats, item) -> str:
        if item is None:
            delay = max(retry_after, BACKOFF_BASE)
            self.queue.add(args["store"], args["source"], args["tags"], args["model"], args["vrev"], reason, delay,
                           ufp=self._url_fp(args["store"]))
            if stats is not None:
                stats.queued += 1
            return "retry"
        delay = max(retry_after, min(BACKOFF_BASE * (2 ** item["attempts"]), BACKOFF_MAX))
        if not self.queue.reschedule(item, reason, delay):
            self.last_discard = f"{REASON_LABELS['attempts']}({REASON_LABELS.get(reason, reason)})"
            return "drop"
        return "retry"

    def _discard(self, reason, stats, item) -> str:
        self.last_discard = f"{REASON_LABELS.get(reason, reason)} – 재시도하지 않음"
        if stats is not None:
            stats.discarded += 1
        if item is not None:
            self.queue.remove(item)
        return "drop"

    def _url_fp(self, store: str) -> str:
        try:
            fp = self._url_fp_fn(store)
        except Exception:  # noqa: BLE001
            return ""
        return fp if isinstance(fp, str) else ""

    def _send_queued(self, item: dict) -> str:
        # 넣을 때와 저장소 키(URL)가 다르면 보내지 않고 버린다 - 개인 저장소 키를 바꿨을 때 예전 문서 경로·개념 이름이
        # 새 저장소로 가지 않게(지문이 비었거나 지금 주소가 없어도 버림)
        fp = item.get("ufp")
        if not fp or fp != self._url_fp(item["store"]):
            outcome = self._discard("store_changed", None, item)
        else:
            outcome = self._send(item["store"], item["source"], item["tags"], item["model"], item["vrev"], None, item)
        if outcome == "ok":
            self._log(f"[개념 분류] 대기열 재전송 성공: 남은 대기 {len(self.queue)}건")
        elif outcome == "drop":
            self._log(f"[개념 분류] 대기열 항목 1건 폐기({self.last_discard}): 남은 대기 {len(self.queue)}건")
        return outcome

    def _report(self, stats: RunStats):
        """화면 진행 로그(숫자·사유만 - 파일 이름·개념 이름·본문 없음)."""
        if stats.chunks:
            fails = []
            if stats.fail_format:
                fails.append(f"형식 {stats.fail_format}")
            if stats.fail_server:
                fails.append(f"LLM {stats.fail_server}")
            summary = (f"파일 {stats.classified_files}개, 청크 {stats.chunks}개 중 {stats.done}개 완료"
                       + (f", 실패 {stats.fail_format + stats.fail_server}({'·'.join(fails)})" if fails else "")
                       + (f", 일부 분류 {stats.truncated}개(파일당 앞 300청크)" if stats.truncated else "")
                       + f", 서버 전송 {stats.sent}묶음"
                       + (f", 재전송 대기 {stats.queued}" if stats.queued else "")
                       + (f", 폐기 {stats.discarded}" if stats.discarded else ""))
            self.last_summary = summary
            self._log("[개념 분류] " + summary)
        for reason, count in stats.skipped.items():
            self._log(f"[개념 분류] 건너뜀: {reason} (파일 {count}개 - 등록은 정상 완료, "
                      "설정 > 온톨로지 사용 탭에서 목록 확인)")


_MANAGER: ConceptSync | None = None
_MANAGER_LOCK = threading.Lock()


def get_manager(queue_path: Path | None = None) -> ConceptSync:
    """앱 전체에서 하나(켠 경우에만 처음 만들 때 대기열 파일을 읽는다)."""
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            if queue_path is None:
                import register
                queue_path = register.SCRIPT_DIR / QUEUE_FILE_NAME
            _MANAGER = ConceptSync(queue_path)
        return _MANAGER


def peek_manager() -> ConceptSync | None:
    return _MANAGER
