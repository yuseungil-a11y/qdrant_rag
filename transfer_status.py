r"""
4.2.0: 데이터 송수신 시각화용 진행 상태 추적(화면 없음 - 시험 대상).

GUI는 기존처럼 작업 스레드가 progress_queue/msg_queue에 넣은 값을 메인 스레드(poll_queue)에서 꺼내고, 그 값을 이
추적기에 그대로 넘긴다. 등록 로직(register.py/wiki_upload.py)은 바꾸지 않았다 - 이미 보내고 있던 값만 해석한다.

- 진행률은 실제 값만: register.register_targets가 보내는 {"file_index","file_total","file_name","unit_index",
  "unit_total","unit_label"}로 계산한다(update_progress_display와 같은 식). 그런 값이 아직 없는 구간(서버 연결,
  목록 조회·검색·삭제처럼 단계별 개수를 알 수 없는 작업)은 fraction=None(불확정)으로 둔다.
- 단계(unit_label 기준): "페이지"/"슬라이드"/"시트" = 파일 읽기, "이미지" = 변환(이미지 분석), "저장"/"이미지 저장"/
  "업로드" = 전송, "완료" = 그 파일 완료. 텍스트를 청크로 나누는 단계는 따로 보고되지 않아(즉시 끝남) 읽기 다음에
  바로 전송으로 넘어간다.
- 위키 업로드는 파일마다 처리 후 진행 이벤트 한 번을 보내며, 결과는 그 이벤트의 "status"(done/skipped/failed)다.
- 파일별 상태·청크 수·실패는 기존 진행 로그 문구("등록 완료: <파일> (텍스트 N청크, 이미지 M개)", "[오류] <파일> 등록
  실패, ...", "건너뜀(...): <파일>")로 판단한다. 로그 줄은 GUI가 mask_secrets()로 가린 뒤 넘긴다.
  로그에는 파일 이름만 있으므로(다른 폴더의 같은 이름 파일 가능), 결과 로그가 파일마다 하나씩 처리 순서대로 온다는
  점을 이용해 "같은 이름 중 아직 결과 로그를 받지 않은 가장 앞 번호"에 반영한다. 이를 위해 register는 파일을 시작할
  때마다 진행 이벤트를 먼저 보낸다.
- 화면 문구에는 주소·키를 넣지 않는다(저장소는 "개인"/"공용" 같은 이름만).
"""
from __future__ import annotations

import re

OP_UPLOAD = "upload"      # 벡터 저장소 파일/텍스트 등록
OP_WIKI = "wiki"          # 위키 업로드(파일/URL)
OP_DELETE = "delete"
OP_SEARCH = "search"
OP_LIST = "list"          # 내 저장소 목록·위키 분류 조회
UPLOAD_OPS = (OP_UPLOAD, OP_WIKI)

UPLOAD_STAGES = ("파일 읽기", "변환/분할", "전송", "완료")
REQUEST_STAGES = ("요청 보내는 중", "완료")

FILE_WAITING = "waiting"
FILE_RUNNING = "running"
FILE_DONE = "done"
FILE_FAILED = "failed"
FILE_SKIPPED = "skipped"
# 4.2.0 업로드 중지: 중지 시점 파일이 일부만 저장됐는지 / 저장된 것이 없는지, 아직 시작하지 않은 파일
FILE_PARTIAL = "partial"
FILE_STOPPED_EMPTY = "stopped_empty"
FILE_NOT_STARTED = "not_started"
FILE_STATUS_LABELS = {FILE_WAITING: "대기", FILE_RUNNING: "진행", FILE_DONE: "완료", FILE_FAILED: "실패",
                      FILE_SKIPPED: "건너뜀", FILE_PARTIAL: "일부만 저장", FILE_STOPPED_EMPTY: "중지(저장 없음)",
                      FILE_NOT_STARTED: "시작 안 함"}

RESULT_SUCCESS = "success"
RESULT_PARTIAL = "partial"
RESULT_FAILED = "failed"
RESULT_STOPPED = "stopped"

_READ_LABELS = {"페이지", "슬라이드", "시트"}
_CONVERT_LABELS = {"이미지"}
_SEND_LABELS = {"저장", "이미지 저장", "업로드"}

_DONE_RE = re.compile(r"^등록 완료(?:\((?P<tag>[^)]*)\))?: (?P<name>.+?) \((?P<detail>[^()]*)\)\s*$")
# 4.3.0 자동 재전송: "[재시도 1/2] ..." 진행 줄, "[안내] 자동 재전송 결과: 재시도로 성공 N개 · 최종 실패 M개"
_RETRY_RE = re.compile(r"^\[재시도 (?P<r>\d+)/(?P<n>\d+)\]")
_RETRY_RESULT_RE = re.compile(r"^\[안내\] 자동 재전송 결과: 재시도로 성공 (?P<ok>\d+)개 · 최종 실패 (?P<fail>\d+)개")
_CHUNKS_RE = re.compile(r"텍스트 (\d+)청크")
_IMAGES_RE = re.compile(r"이미지 (\d+)개")
_FAILED_FILE_RE = re.compile(r"^\[오류\] (?P<name>.+?) 등록 실패, 건너뛰고")
_SKIPPED_RE = re.compile(r"^건너뜀\([^)]*\): (?P<name>.+)$")
_STOPPED_PREFIX = "[안내] 사용자 요청으로 등록을 중단"
_STOP_PARTIAL_RE = re.compile(r"^중지됨\(일부만 저장\): (?P<name>.+?) \(저장된 항목 (?P<n>\d+)개\)\s*$")
_STOP_EMPTY_RE = re.compile(r"^중지됨\(저장 안 됨\): (?P<name>.+)$")
_NOT_STARTED_RE = re.compile(r"^시작 안 함\(중지\): (?P<name>.+)$")
_NOT_STARTED_OMITTED_RE = re.compile(r"^\[안내\] 시작 안 함 파일 (\d+)개는 목록 생략")
_TOTAL_RE = re.compile(r"^총 (\d+)개 파일 등록 시작")
PARTIAL_NOTE = ("일부만 저장된 파일을 그대로 다시 등록하면 저장된 부분이 중복됩니다. '벡터저장소 파일 단위삭제'로 그 "
                "파일을 지운 뒤 다시 등록하세요(같은 파일의 예전 등록분도 함께 지워집니다).")
_ERROR_PREFIX = "[오류]"


def classify_error(text: str) -> tuple[str, str]:
    """오류 문구(이미 키를 가린 것) -> (원인, 다음 행동). 문구 자체는 화면에 그대로 옮기지 않는다."""
    t = text or ""
    low = t.lower()
    if "설정되지 않았습니다" in t:
        return ("저장소 주소(키)가 설정되지 않았습니다.", "위쪽 '설정...' 또는 '개인인증키 발급/재발급...'에서 먼저 설정하세요.")
    # 4.8.2: 파일을 못 읽은 오류("Package not found at …" 등)가 아래 404(서버 주소)로 분류되지 않게 먼저 본다
    if "파일을 읽지 못했습니다" in t or any(word in low for word in (
            "package not found at", "failed to open file", "no such file or directory")):
        return ("파일을 읽지 못했습니다.",
                "파일이 있는지 확인하세요. 클라우드(OneDrive 등)에만 있는 파일은 내려받은 뒤 다시 등록하세요.")
    if "401" in t or "unauthorized" in low or "인증 실패" in t:
        return ("저장소 키 인증에 실패했습니다.", "위쪽 '개인인증키 발급/재발급...'에서 키를 확인한 뒤 다시 시도하세요.")
    if "404" in t or "not found" in low:
        return ("서버 주소를 찾지 못했습니다(404).", "'설정...'의 저장소 주소가 맞는지 확인하세요.")
    if any(code in t for code in ("502", "503", "504")) or "bad gateway" in low or "service unavailable" in low:
        return ("서버가 잠시 응답하지 않습니다.", "잠시 뒤 다시 시도하고, 계속되면 담당자에게 알려 주세요.")
    if "unknown tool" in low:
        return ("서버가 이 기능을 지원하지 않는 버전입니다.", "담당자에게 서버 업데이트를 요청하세요.")
    if any(word in low for word in ("timeout", "timed out", "connecterror", "connection", "getaddrinfo",
                                    "name or service", "연결할 수 없", "연결 실패")):
        return ("서버에 연결하지 못했습니다.", "네트워크(사내망·VPN) 연결을 확인한 뒤 다시 시도하세요.")
    return ("작업 중 오류가 발생했습니다.", "아래 진행 로그의 [오류] 내용을 확인한 뒤 다시 시도하세요.")


def format_elapsed(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}시간 {minutes}분 {seconds}초"
    if minutes:
        return f"{minutes}분 {seconds}초"
    return f"{seconds}초"


class TransferTracker:
    """한 번에 하나의 작업(등록·조회·삭제 ...) 상태. 메인 스레드에서만 호출한다."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.op: str | None = None
        self.title = ""
        self.targets = ""
        self.active = False
        self.started_at = 0.0
        self.finished_at = 0.0
        self.file_total = 0
        self.files: dict[int, dict] = {}       # file_index -> {"name","status","chunks","images"[,"stored","logged"]}
        self.current_index = 0
        self.unit_index = 0
        self.unit_total = 0
        self.unit_label = ""
        self.stage = -1                          # UPLOAD_STAGES 위치(-1 = 아직 값 없음)
        self.errors: list[str] = []
        self.stopped = False
        self.result: dict | None = None
        self._extra_done: list[dict] = []        # 파일 번호 없이 끝난 항목(붙여넣은 텍스트 등)
        self.stop_requested = False              # 사용자가 [업로드 중지]를 눌렀음(실제 중지 여부는 stopped)
        self._omitted_not_started = 0            # 로그에서 이름을 생략한 "시작 안 함" 파일 수
        self.retry_round: tuple[int, int] | None = None  # 4.3.0 자동 재전송 진행(회차, 전체)
        self.retry_result: tuple[int, int] | None = None  # (재시도로 성공, 최종 실패)

    # --- 시작/끝 ---
    def begin(self, op: str, now: float, targets: str = "", title: str = ""):
        self.reset()
        self.op = op
        self.targets = targets
        self.title = title
        self.active = True
        self.started_at = now

    @property
    def stages(self) -> tuple[str, ...]:
        return UPLOAD_STAGES if self.op in UPLOAD_OPS else REQUEST_STAGES

    def current_stage_index(self) -> int:
        """화면에 강조할 단계 위치."""
        if not self.active and self.result is not None:
            return len(self.stages) - 1 if self.result["status"] in (RESULT_SUCCESS, RESULT_PARTIAL) else -1
        if self.op in UPLOAD_OPS:
            return self.stage
        return 0 if self.active else -1

    # --- 입력 ---
    def on_progress(self, info) -> bool:
        """progress_queue 값 하나. 형식이 맞지 않으면 무시(False)."""
        if not self.active or not isinstance(info, dict):
            return False
        try:
            index = int(info["file_index"])
            total = int(info["file_total"])
            unit_index = int(info.get("unit_index") or 0)
            unit_total = int(info.get("unit_total") or 0)
        except (KeyError, TypeError, ValueError):
            return False
        label = str(info.get("unit_label") or "")
        name = str(info.get("file_name") or f"파일 {index}")
        self.file_total = max(total, 0)
        # 앞 파일이 "완료" 이벤트 없이 다음 파일로 넘어갔으면 진행 중이던 것을 완료로 본다(실패/건너뜀은 로그로 덮음)
        for i, f in self.files.items():
            if i < index and f["status"] == FILE_RUNNING:
                f["status"] = FILE_DONE
        f = self.files.get(index)
        if f is None:
            f = {"name": name, "status": FILE_RUNNING, "chunks": None, "images": None}
            self.files[index] = f
        if isinstance(info.get("stored"), int):
            f["stored"] = info["stored"]         # 그 파일에서 실제로 저장에 성공한 항목 수(저장소 합계)
        self.current_index = index
        self.unit_index, self.unit_total, self.unit_label = unit_index, unit_total, label
        if label == "완료":
            if f["status"] == FILE_RUNNING:
                f["status"] = FILE_DONE
            self.stage = max(self.stage, 2)
        elif label in _READ_LABELS:
            self.stage = 0
        elif label in _CONVERT_LABELS:
            self.stage = 1
        elif label in _SEND_LABELS:
            self.stage = 2
            if self.op == OP_WIKI and label == "업로드" and f["status"] == FILE_RUNNING:
                # 위키는 파일 처리가 끝난 뒤에 결과와 함께 보고함
                result = info.get("status")
                f["status"] = result if result in (FILE_FAILED, FILE_SKIPPED) else FILE_DONE
        return True

    def on_log(self, line: str) -> bool:
        """진행 로그 한 줄(키 가린 상태)."""
        if not self.active or not isinstance(line, str):
            return False
        text = line.strip()
        m = _TOTAL_RE.match(text)
        if m:
            if not self.file_total:
                self.file_total = int(m.group(1))
            return True
        m = _STOP_PARTIAL_RE.match(text)
        if m:
            entry = self._entry_for(m.group("name"))
            entry["status"] = FILE_PARTIAL
            entry["stored"] = int(m.group("n"))
            self.stopped = True
            return True
        m = _STOP_EMPTY_RE.match(text)
        if m:
            self._entry_for(m.group("name"))["status"] = FILE_STOPPED_EMPTY
            self.stopped = True
            return True
        m = _NOT_STARTED_RE.match(text)
        if m:
            self._new_entry(m.group("name"))["status"] = FILE_NOT_STARTED  # 시작 전이라 진행 이벤트가 없음
            self.stopped = True
            return True
        m = _NOT_STARTED_OMITTED_RE.match(text)
        if m:
            self._omitted_not_started += int(m.group(1))
            return True
        m = _RETRY_RE.match(text)
        if m:
            self.retry_round = (int(m.group("r")), int(m.group("n")))
            self.stage = 2
            return True
        m = _RETRY_RESULT_RE.match(text)
        if m:
            self.retry_result = (int(m.group("ok")), int(m.group("fail")))
            return True
        m = _DONE_RE.match(text)
        if m and "재시도" in (m.group("tag") or "") and "일부 실패" in (m.group("tag") or ""):
            # 재전송했지만 일부 항목만 저장됨 - 성공으로 바꾸지 않는다(register도 최종 실패로 센다, QA M2)
            return True
        if m and "재시도" in (m.group("tag") or ""):
            # 자동 재전송으로 성공: 실패로 표시했던 같은 이름 파일을 완료로 바꾸고 그 파일의 오류는 결과 원인에서 뺀다
            for index in sorted(self.files):
                f = self.files[index]
                if f["name"] == m.group("name") and f["status"] == FILE_FAILED:
                    detail = m.group("detail")
                    chunks, images = _CHUNKS_RE.search(detail), _IMAGES_RE.search(detail)
                    f.update(status=FILE_DONE, chunks=int(chunks.group(1)) if chunks else 0,
                             images=int(images.group(1)) if images else 0, retried=True)
                    f.pop("stored", None)
                    err = f.pop("error", None)
                    if err in self.errors:
                        self.errors.remove(err)
                    return True
        if m:
            detail = m.group("detail")
            chunks = _CHUNKS_RE.search(detail)
            images = _IMAGES_RE.search(detail)
            entry = self._take_by_name(m.group("name"))
            if entry is None:
                entry = {"name": m.group("name"), "status": FILE_DONE, "chunks": None, "images": None}
                self._extra_done.append(entry)
            entry["status"] = FILE_DONE
            entry["chunks"] = int(chunks.group(1)) if chunks else 0
            entry["images"] = int(images.group(1)) if images else 0
            return True
        # 위키의 파일별 결과는 진행 이벤트의 status로만 정한다(이름으로 찾으면 로그가 이벤트보다 먼저 처리될 때
        # 같은 이름의 앞 파일에 반영됨). "[오류] <파일>: ..." 로그는 아래에서 원인 문구로만 모은다.
        if self.op == OP_WIKI and _SKIPPED_RE.match(text):
            return False
        m = _FAILED_FILE_RE.match(text)
        if m:
            entry = self._take_by_name(m.group("name"))
            if entry is not None:
                entry["status"] = FILE_FAILED
                entry["error"] = text
            self.errors.append(text)
            return True
        m = _SKIPPED_RE.match(text)
        if m:
            entry = self._take_by_name(m.group("name"))
            if entry is not None:
                entry["status"] = FILE_SKIPPED
            return True
        if text.startswith(_STOPPED_PREFIX):
            self.stopped = True
            return True
        if text.startswith(_ERROR_PREFIX):
            self.errors.append(text)
            return True
        return False

    def _entry_for(self, name: str) -> dict:
        """결과 로그를 반영할 항목. 없으면(진행 이벤트 없이 중지된 파일 등) 다음 번호로 새로 만든다."""
        return self._take_by_name(name) or self._new_entry(name)

    def _new_entry(self, name: str) -> dict:
        entry = {"name": name, "status": FILE_RUNNING, "chunks": None, "images": None, "logged": True}
        self.files[max(self.files, default=0) + 1] = entry
        return entry

    def _take_by_name(self, name: str) -> dict | None:
        """같은 이름 중 아직 결과 로그를 받지 않은 가장 앞 번호 항목을 골라 '받음'으로 표시."""
        for index in sorted(self.files):
            f = self.files[index]
            if f["name"] == name and not f.get("logged"):
                f["logged"] = True
                return f
        return None

    # --- 계산 ---
    def fraction(self) -> float | None:
        """실제 진행 비율(0~1). 알 수 없으면 None(불확정 표시)."""
        if not self.active or self.op not in UPLOAD_OPS or not self.file_total or not self.current_index:
            return None
        unit_frac = (self.unit_index / self.unit_total) if self.unit_total else 1.0
        value = ((self.current_index - 1) + unit_frac) / self.file_total
        return min(max(value, 0.0), 1.0)

    def counts(self) -> dict[str, int]:
        c = {key: 0 for key in FILE_STATUS_LABELS}
        for f in self.files.values():
            c[f["status"]] += 1
        for f in self._extra_done:
            c[f["status"]] += 1
        c[FILE_NOT_STARTED] += self._omitted_not_started
        if self.active:
            c[FILE_WAITING] = max(self.file_total - len(self.files) - self._omitted_not_started, 0)
        return c

    def file_rows(self) -> list[tuple[str, str]]:
        """(파일 이름, 상태) - 화면 목록용, 처리 순서대로."""
        rows = [(self.files[i]["name"], self.files[i]["status"]) for i in sorted(self.files)]
        rows += [(f["name"], f["status"]) for f in self._extra_done]
        return rows

    def caption(self) -> str:
        """진행 중 한 줄 설명(파일 이름·단계·실제 개수만, 주소 없음)."""
        if not self.active:
            return ""
        if self.stop_requested and self.op in UPLOAD_OPS:
            name = self.files.get(self.current_index, {}).get("name", "")
            where = f" ({name})" if name else ""
            return f"중지하는 중…{where} 보낸 요청의 응답을 기다린 뒤 멈춥니다"
        if self.op not in UPLOAD_OPS:
            return f"{self.title or '요청'} - 서버 응답을 기다리는 중"
        if self.retry_round and self.op == OP_UPLOAD:
            r, n = self.retry_round
            return f"재시도 {r}/{n} · 실패한 파일을 다시 보내는 중"
        if not self.current_index:
            return "저장소에 연결하는 중..." if self.op == OP_UPLOAD else "위키에 연결하는 중..."
        f = self.files.get(self.current_index, {})
        stage = UPLOAD_STAGES[self.stage] if 0 <= self.stage < len(UPLOAD_STAGES) else ""
        unit = ""
        if self.unit_label and self.unit_label != "완료" and self.unit_total:
            noun = "청크" if self.unit_label == "저장" else self.unit_label
            unit = f" {self.unit_index}/{self.unit_total} {noun}" if self.unit_label == "저장" else \
                f" {self.unit_label} {self.unit_index}/{self.unit_total}"
        return f"파일 {self.current_index}/{self.file_total} · {f.get('name', '')} · {stage}{unit}".rstrip(" ·")

    def finish(self, now: float) -> dict:
        """작업 끝 - 요약을 만들어 돌려준다(result에도 남김)."""
        self.active = False
        self.finished_at = now
        for f in self.files.values():
            if f["status"] == FILE_RUNNING:
                f["status"] = FILE_DONE if not self.errors else FILE_FAILED
        c = self.counts()
        rows = list(self.files.values()) + self._extra_done
        chunks = sum(f["chunks"] or 0 for f in rows)
        images = sum(f["images"] or 0 for f in rows)
        # 저장된 항목: 일부만 저장된 파일 포함. 실제 저장 수를 못 받은 항목은 완료 로그의 청크+이미지 수로 센다.
        stored = sum(f["stored"] if "stored" in f else (f["chunks"] or 0) + (f["images"] or 0) for f in rows)
        processed = sum(c[k] for k in (FILE_DONE, FILE_FAILED, FILE_SKIPPED, FILE_PARTIAL, FILE_STOPPED_EMPTY,
                                       FILE_NOT_STARTED))
        if self.stopped:
            status = RESULT_STOPPED
        elif self.errors and (self.op not in UPLOAD_OPS or c[FILE_DONE] == 0):
            status = RESULT_FAILED
        elif self.errors or c[FILE_FAILED]:
            status = RESULT_PARTIAL
        else:
            status = RESULT_SUCCESS
        cause, action = classify_error(self.errors[0]) if self.errors and status in (RESULT_FAILED, RESULT_PARTIAL) \
            else ("", "")
        self.result = {
            "status": status, "op": self.op, "files_done": c[FILE_DONE], "files_failed": c[FILE_FAILED],
            "files_skipped": c[FILE_SKIPPED], "files_total": max(self.file_total, processed),
            "files_partial": c[FILE_PARTIAL], "files_stopped_empty": c[FILE_STOPPED_EMPTY],
            "files_not_started": c[FILE_NOT_STARTED],
            "stop_requested": self.stop_requested,
            "chunks": chunks, "images": images, "stored": stored, "elapsed": max(now - self.started_at, 0.0),
            "cause": cause, "action": action,
            "retry_ok": (sum(1 for f in rows if f.get("retried")) if (self.retry_round or self.retry_result)
                         else None),
        }
        return self.result

    def summary_text(self) -> str:
        r = self.result
        if not r:
            return ""
        elapsed = format_elapsed(r["elapsed"])
        name = {RESULT_SUCCESS: "완료", RESULT_PARTIAL: "일부 실패", RESULT_FAILED: "실패",
                RESULT_STOPPED: "중지됨"}[r["status"]]
        if r["op"] in UPLOAD_OPS and r["status"] == RESULT_FAILED and not r["files_total"]:
            text = f"{name}: 파일 처리를 시작하기 전에 멈췄습니다 · 소요 {elapsed}"
        elif r["op"] in UPLOAD_OPS and r["status"] == RESULT_STOPPED:
            # 중지: 파일별 결과를 정확히(완료 / 일부만 저장 / 시작 안 함, 중지 시점 파일에 저장된 것이 없으면 따로)
            parts = [f"{name}: 완료 {r['files_done']}개", f"일부만 저장 {r['files_partial']}개",
                     f"시작 안 함 {r['files_not_started']}개"]
            if r["files_stopped_empty"]:
                parts.append(f"중지(저장 없음) {r['files_stopped_empty']}개")
            if r["files_failed"]:
                parts.append(f"실패 {r['files_failed']}개")
            if r["files_skipped"]:
                parts.append(f"건너뜀 {r['files_skipped']}개")
            if r["op"] == OP_UPLOAD:
                total_note = "(저장소 합계)" if "·" in self.targets else ""  # 대상 이름 "개인·공용 저장소"
                parts.append(f"저장된 항목 {r['stored']}개{total_note}")
                parts.append(f"완료 파일 텍스트 청크 {r['chunks']}개")
            parts.append(f"소요 {elapsed}")
            text = " · ".join(parts)
            if r["files_partial"]:
                text += "\n안내: " + PARTIAL_NOTE
        elif r["op"] in UPLOAD_OPS:
            parts = [f"{name}: 파일 {r['files_done']}/{r['files_total']}개"]
            if r["files_failed"]:
                parts.append(f"실패 {r['files_failed']}개")
            if r["files_skipped"]:
                parts.append(f"건너뜀 {r['files_skipped']}개")
            if r["op"] == OP_UPLOAD:
                parts.append(f"텍스트 청크 {r['chunks']}개")
                if r["images"]:
                    parts.append(f"이미지 {r['images']}개")
                if r.get("retry_ok") is not None:  # 4.3.0 자동 재전송을 했으면
                    parts.append(f"재시도로 성공 {r['retry_ok']}개 · 최종 실패 {r['files_failed']}개")
            parts.append(f"소요 {elapsed}")
            text = " · ".join(parts)
        else:
            text = f"{self.title or '요청'} {name} · 소요 {elapsed}"
        if r.get("stop_requested") and r["status"] == RESULT_SUCCESS:
            text += "\n중지를 요청했지만 그 전에 모든 파일 등록이 끝났습니다."
        if r["cause"]:
            text += f"\n원인: {r['cause']}  →  {r['action']}"
        return text
