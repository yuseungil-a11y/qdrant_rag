"""
4.10.0: 검색 품질 점검 - 질문을 차례로 검색해 정답 문서가 몇 번째로 나오는지 재는 순수 로직(화면 없음, 표준 라이브러리만).

- 자동 점검: 이미 등록한 문서의 제목을 질문으로 쓴다(제목이 본문 머리말에도 들어가 있어 실제보다 높게 나오는 '쉬운 점검').
- 사용자 질문 점검: 질문과 정답 문서(파일 이름 또는 문서 번호). 목록은 이 PC의 파일에만 둔다 - 서버에는 검색할 질문만 하나씩
  검색어로 나가고, 정답 문서와 목록은 보내지 않는다.
- 검색 함수는 밖에서 받는다(gui가 register.quality_search를 넘김). 실패는 예외의 kind(정해진 종류)와 retry_after만 본다.
- 이 모듈이 만드는 예외·결과·CSV에는 질문·문서 이름·키를 넣지 않는다(숫자와 고정 문구만).
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import xlsx_lite

DEFAULT_K, MAX_K = 10, 100
DEFAULT_AUTO_COUNT, MAX_QUESTIONS = 30, 500
MAX_QUESTION_CHARS, MAX_EXPECTED_CHARS = 500, 300
MAX_FILE_BYTES = 1024 * 1024

CSV_HEADER = ("question_no", "rank_found", "results", "latency_ms")
MAX_RANK, MAX_RESULTS, MAX_LATENCY_MS = 1000, 10_000, 9_999_999
MAX_QUESTION_NO = 1_000_000

MAX_RATE_RETRIES = 3        # 질문 하나를 한도 때문에 다시 보내는 횟수
MAX_RATE_WAITS = 20         # 점검 한 번 전체에서
MAX_RETRY_AFTER = 600       # 이보다 오래 쉬라고 하면 중단
MAX_CONSECUTIVE_ERRORS = 5
FATAL_KINDS = ("not_configured", "forbidden", "unknown_tool")


class QualityError(Exception):
    """화면에 그대로 보여도 되는 고정 문구만 담는다."""


@dataclass(frozen=True)
class Question:
    question: str
    expected: str


@dataclass(frozen=True)
class Row:
    no: int
    rank: int | None
    results: int
    latency_ms: int


@dataclass
class Report:
    total: int
    rows: list[Row] = field(default_factory=list)
    errors: int = 0
    stopped: bool = False
    aborted: str = ""  # "rate_limited" / "errors" / FATAL_KINDS


# ---------------------------------------------------------------
# 정답 문서 비교
# ---------------------------------------------------------------
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def _norm(value) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split()).casefold()


def _clean(text) -> str:
    """제어문자(NUL·ESC 등)와 짝 없는 서로게이트를 빼고 공백을 하나로 줄인다."""
    text = " ".join(str(text or "").split())
    return " ".join("".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cs")).split())


def base_name(source) -> str:
    return re.split(r"[\\/]", str(source or "").rstrip("\\/"))[-1]


def matches(metadata: dict, expected: str) -> bool:
    """검색 결과 하나가 정답 문서인지: 파일 이름(확장자 생략 가능)·제목·전체 경로·항목 번호가 같거나, 숫자가 든 문서 번호가
    파일 이름·제목 안에 따로 떨어진 단어로 들어 있으면 정답."""
    want = _norm(expected)
    if not want or not isinstance(metadata, dict):
        return False
    source, title = _norm(metadata.get("source")), _norm(metadata.get("title"))
    name = _norm(base_name(metadata.get("source")))
    exact = {source, title, name, _norm(metadata.get("_id")), _EXT_RE.sub("", name), _EXT_RE.sub("", title)}
    if want in exact:
        return True
    if len(want) >= 3 and any(c.isdigit() for c in want):
        pattern = re.compile(r"(?<![0-9a-z])" + re.escape(want) + r"(?![0-9a-z])")
        return bool(pattern.search(name) or pattern.search(title))
    return False


def find_rank(results: list, expected: str) -> int | None:
    for i, item in enumerate(results[:MAX_RANK], 1):
        if isinstance(item, dict) and matches(item.get("metadata"), expected):
            return i
    return None


# ---------------------------------------------------------------
# 질문 만들기
# ---------------------------------------------------------------
def title_question(source, title) -> Question | None:
    """등록한 문서 하나 -> 제목 질문. 글자가 거의 없는 제목(번호뿐인 파일 등)은 쓰지 않는다."""
    source, title = str(source or ""), str(title or "")
    name = title or source if source.startswith("(직접 입력)") else base_name(source) or title
    name = _clean(unicodedata.normalize("NFC", name))
    text = " ".join(re.sub(r"_+", " ", _EXT_RE.sub("", name)).split())
    if sum(c.isalpha() for c in text) < 2 or len(name) > MAX_EXPECTED_CHARS:
        return None
    return Question(text[:MAX_QUESTION_CHARS], name)


def auto_questions(documents, limit: int) -> list[Question]:
    """documents: (source, title) 목록. 같은 이름은 한 번만, limit보다 많으면 목록 전체에서 고르게 뽑는다."""
    seen: dict[str, Question] = {}
    for source, title in documents:
        q = title_question(source, title)
        if q is not None:
            seen.setdefault(_norm(q.expected), q)
    items = [seen[key] for key in sorted(seen)]
    limit = max(1, min(int(limit), MAX_QUESTIONS))
    if len(items) <= limit:
        return items
    return [items[i * len(items) // limit] for i in range(limit)]


def local_documents(dump_dir, store: str, read_header) -> tuple[list[tuple[str, str]], int]:
    """이 PC의 등록 기록(register의 extracted_text/*.txt) 가운데 store에 저장한 문서만 -> ((source, title) 목록, 뺀 기록 수).
    뺀 기록 수는 저장소 구분이 없는 4.10.0 이전 기록 수다 - 개인 전용 문서일 수 있어 쓰지 않는다.
    read_header: register.read_dump_header."""
    documents, unknown = [], 0
    try:
        paths = sorted(Path(dump_dir).glob("*.txt"))
    except OSError:
        return [], 0
    for path in paths:
        header = read_header(path)
        if header is None:
            continue
        source, stores = header
        if store in stores:
            documents.append((source, ""))
        elif not stores:
            unknown += 1
    return documents, unknown


def _clean_pairs(pairs, places=None) -> list[Question]:
    """places: 오류 문구에 쓸 항목 위치(예: "엑셀 3행") - 없으면 "N번째 항목"."""
    out = []
    for i, (question, expected) in enumerate(pairs):
        place = places[i] if places else f"{i + 1}번째 항목"
        question, expected = _clean(question), _clean(expected)
        if not question or not expected:
            raise QualityError(f"{place}에 질문 또는 정답 문서가 없습니다.")
        if len(question) > MAX_QUESTION_CHARS or len(expected) > MAX_EXPECTED_CHARS:
            raise QualityError(f"{place}: 내용이 너무 깁니다(질문 {MAX_QUESTION_CHARS}자, 정답 문서 "
                               f"{MAX_EXPECTED_CHARS}자까지).")
        out.append(Question(question, expected))
        if len(out) > MAX_QUESTIONS:
            raise QualityError(f"질문은 {MAX_QUESTIONS}개까지 넣을 수 있습니다.")
    return out


_ESCAPED_HASH_RE = re.compile(r"\\+#")
_NEEDS_ESCAPE_RE = re.compile(r"\\*#")


def parse_text(text: str) -> list[Question]:
    """한 줄에 하나: 질문 | 정답 문서 (탭으로 나눠도 됨). 빈 줄과 #으로 시작하는 줄은 건너뜀. #으로 시작하는 질문은 \\#으로 적는다."""
    pairs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if _ESCAPED_HASH_RE.match(line):
            line = line[1:]
        question, _sep, expected = line.rpartition("\t" if "\t" in line else "|")
        pairs.append((question, expected))
    return _clean_pairs(pairs)


def to_text(questions) -> str:
    """입력칸 표시용. 마지막 구분자로 나누고 #으로 시작하는 질문은 앞에 \\를 붙이므로 parse_text로 되돌릴 수 있다."""
    lines = []
    for q in questions:
        question = "\\" + q.question if _NEEDS_ESCAPE_RE.match(q.question) else q.question
        lines.append(f"{question}\t{q.expected}" if "|" in q.expected else f"{question} | {q.expected}")
    return "\n".join(lines)


_HEADER_RE = re.compile(r"(?:질문|question)(?:\s*\(\s*1\s*열\s*\))?", re.IGNORECASE)  # 화면 예시의 "질문 (1열)"도


def _is_header(cell: str) -> bool:
    return _HEADER_RE.fullmatch(cell.strip()) is not None


# 입력 예시(화면·예시 엑셀)
EXAMPLES = (("OO시 ITS 제안 범위가 뭐야?", "OO시_ITS_제안서"), ("유지보수 SLA 기준", "12345"))


def export_example(path) -> None:
    """[예시 엑셀 내려받기]: 머리글과 예시 두 줄이 든 .xlsx."""
    data = xlsx_lite.build((("질문", "정답 문서"), *EXAMPLES))
    try:
        with open(path, "wb") as f:
            f.write(data)
    except OSError:
        raise QualityError("예시 파일을 저장하지 못했습니다(다른 프로그램에서 열려 있는지 확인하세요).") from None


def read_file(path) -> list[Question]:
    """질문 파일(.xlsx 첫 시트·.csv = 질문, 정답 문서 2열 / 그 밖 = 줄마다 질문 | 정답 문서). 글자 파일은 UTF-8(BOM 가능)·
    UTF-16(BOM)·CP949."""
    suffix = Path(path).suffix.lower()
    if suffix in (".xls", ".xlsm", ".xlsb"):
        raise QualityError("엑셀 파일은 .xlsx 형식만 읽습니다. 엑셀에서 'Excel 통합 문서(.xlsx)'로 저장해 주세요.")
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise QualityError("파일을 읽지 못했습니다.") from None
    if len(raw) > MAX_FILE_BYTES:
        raise QualityError("파일이 너무 큽니다(1MB 이하).")
    if suffix == ".xlsx":
        try:
            rows = xlsx_lite.read_rows(raw, MAX_QUESTIONS + 2)
        except xlsx_lite.XlsxError as e:
            raise QualityError(str(e)) from None
        if rows and _is_header(rows[0][1]):
            rows = rows[1:]
        return _clean_pairs([row[1:] for row in rows], [f"엑셀 {row[0]}행" for row in rows])
    encodings = ("utf-16",) if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp949")
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise QualityError("파일 글자 형식을 알 수 없습니다(UTF-8로 저장해 주세요).")
    if suffix != ".csv":
        return parse_text(text)
    try:
        rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
    except csv.Error:
        raise QualityError("CSV 형식 오류입니다.") from None
    if rows and _is_header(rows[0][0]):
        rows = rows[1:]
    if any(len(row) < 2 for row in rows):
        raise QualityError("CSV는 질문, 정답 문서 2열이어야 합니다.")
    return _clean_pairs((row[0], row[1]) for row in rows)


# ---------------------------------------------------------------
# 질문 목록 저장(이 PC에만)
# ---------------------------------------------------------------
def data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "utinfo_vdr"


def questions_path() -> Path:
    return data_dir() / "quality_questions.json"


def _write_private(path: Path, data: dict) -> bool:
    """현재 사용자만 읽게 저장한다: POSIX는 폴더 0700·파일 0600, Windows는 %LOCALAPPDATA%의 상속 권한(본인·관리자만)."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def save_questions(questions, path: Path | None = None) -> bool:
    return _write_private(Path(path or questions_path()), {
        "version": 1, "items": [{"question": q.question, "expected": q.expected} for q in questions]})


LOAD_DAMAGED, LOAD_UNREADABLE = "damaged", "unreadable"


def load_questions(path: Path | None = None) -> tuple[list[Question], str]:
    """(질문 목록, 문제). 파일이 없으면 ([], ""). 손상된 파일은 .bak으로 옮겨 남기고 LOAD_DAMAGED, 읽지 못했거나 옮기지 못하면
    그대로 두고 LOAD_UNREADABLE."""
    path = Path(path or questions_path())
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES * 4 + 1)
    except FileNotFoundError:
        return [], ""
    except OSError:
        return [], LOAD_UNREADABLE
    try:
        if len(raw) > MAX_FILE_BYTES * 4:
            raise ValueError
        items = json.loads(raw.decode("utf-8"))["items"]
        return _clean_pairs((str(i["question"]), str(i["expected"])) for i in items), ""
    except (ValueError, KeyError, TypeError, RecursionError, QualityError):
        pass
    backup = path.with_name(path.name + ".bak")
    if backup.exists():  # 먼저 남긴 백업을 덮어쓰지 않는다
        backup = path.with_name(f"{path.name}.{time.time_ns()}.bak")
    try:
        os.replace(path, backup)
    except OSError:
        return [], LOAD_UNREADABLE
    return [], LOAD_DAMAGED


# ---------------------------------------------------------------
# 4.11.0: 질문 목록 번호(set_id) - 서버로 보낼 때 같은 목록끼리 견주는 난수 8자리
# ---------------------------------------------------------------
_SET_ID_RE = re.compile(r"[0-9a-f]{8}")


def sets_path() -> Path:
    return data_dir() / "quality_sets.json"


def set_id_for(key: str, questions, remembered: dict, path: Path | None = None) -> str:
    """질문 목록의 번호. key("custom", "auto.shared" 등)마다 마지막 목록과 번호를 이 PC에만 두고, 목록이 조금이라도 다르면 새
    난수를 만든다. 번호는 질문과 무관하다(해시가 아님). 파일에 남기지 못하면 remembered(이번 실행 동안의 기억)만 쓴다.
    사용자가 보내기에 동의했을 때만 부른다."""
    path = Path(path or sets_path())
    items = [[q.question, q.expected] for q in questions]
    sets = {}
    try:
        if path.stat().st_size <= MAX_FILE_BYTES * 16:
            data = json.loads(path.read_text(encoding="utf-8"))["sets"]
            sets = {k: v for k, v in data.items() if isinstance(v, dict)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    for entry in (remembered.get(key), sets.get(key)):
        if entry and entry.get("items") == items and isinstance(entry.get("set_id"), str) \
                and _SET_ID_RE.fullmatch(entry["set_id"]):
            return entry["set_id"]
    remembered[key] = sets[key] = {"items": items, "set_id": secrets.token_hex(4)}
    _write_private(path, {"version": 1, "sets": sets})
    return sets[key]["set_id"]


# ---------------------------------------------------------------
# 점검 실행(작업 스레드) · 지표 · CSV
# ---------------------------------------------------------------
def run_check(questions, search_fn, stop_event: threading.Event, on_progress=None,
              clock=time.perf_counter) -> Report:
    """질문을 순서대로 하나씩 보낸다. on_progress(끝난 수, 전체, 한도 대기 초 또는 0)는 작업 스레드에서 불린다.
    오류가 난 질문은 지표·CSV에서 빠진다(결과 없음과 섞이지 않게)."""
    report = Report(total=len(questions))
    notify = on_progress or (lambda done, total, wait: None)
    consecutive = rate_waits = 0
    for no, q in enumerate(questions, 1):
        rate_tries = 0
        while True:
            if stop_event.is_set():
                report.stopped = True
                return report
            started = clock()
            try:
                results = list(search_fn(q.question))
            except Exception as e:  # noqa: BLE001 - 문구는 쓰지 않는다(질문·주소가 섞일 수 있음)
                kind = getattr(e, "kind", None)
                if kind == "rate_limited":
                    rate_tries += 1
                    rate_waits += 1
                    wait = max(1, int(getattr(e, "retry_after", None) or 1))
                    if rate_tries > MAX_RATE_RETRIES or rate_waits > MAX_RATE_WAITS or wait > MAX_RETRY_AFTER:
                        report.aborted = kind
                        return report
                    notify(no - 1, report.total, wait)
                    stop_event.wait(wait)
                    continue
                report.errors += 1
                consecutive += 1
                if kind in FATAL_KINDS or consecutive >= MAX_CONSECUTIVE_ERRORS:
                    report.aborted = kind if kind in FATAL_KINDS else "errors"
                    return report
                break
            latency = max(0, min(round((clock() - started) * 1000), MAX_LATENCY_MS))
            consecutive = 0
            report.rows.append(Row(no, find_rank(results, q.expected), min(len(results), MAX_RESULTS), latency))
            break
        notify(no, report.total, 0)
    return report


def summarize(rows, k: int) -> dict:
    """recall@k, MRR(결과 전체 기준, 못 찾으면 0), 결과 없음 수, 평균·p95 지연(ms). 문항이 없으면 값은 None."""
    n = len(rows)
    if not n:
        return {"n": 0, "recall": None, "mrr": None, "found": 0, "zero": 0, "avg_ms": None, "p95_ms": None}
    latencies = sorted(r.latency_ms for r in rows)
    found = sum(1 for r in rows if r.rank is not None and r.rank <= k)
    return {"n": n, "found": found, "recall": found / n,
            "mrr": sum(1 / r.rank for r in rows if r.rank is not None) / n,
            "zero": sum(1 for r in rows if r.results == 0),
            "avg_ms": sum(latencies) / n, "p95_ms": latencies[math.ceil(0.95 * n) - 1]}


def csv_text(rows) -> str:
    """머리글 4열 + 숫자만. 하나라도 범위를 벗어나면 만들지 않는다."""
    if not rows:
        raise QualityError("내보낼 결과가 없습니다.")
    seen = set()
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(CSV_HEADER)

    def ok(value, low, high):
        return type(value) is int and low <= value <= high

    for r in rows:
        if not (ok(r.no, 1, MAX_QUESTION_NO) and r.no not in seen and (r.rank is None or ok(r.rank, 1, MAX_RANK))
                and ok(r.results, 0, MAX_RESULTS) and ok(r.latency_ms, 0, MAX_LATENCY_MS)):
            raise QualityError("결과 값이 범위를 벗어나 내보내지 않았습니다.")
        seen.add(r.no)
        writer.writerow([r.no, "" if r.rank is None else r.rank, r.results, r.latency_ms])
    return out.getvalue()


def export_csv(path, rows) -> None:
    text = csv_text(rows)
    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    except OSError:
        raise QualityError("CSV 파일을 저장하지 못했습니다(다른 프로그램에서 열려 있는지 확인하세요).") from None
