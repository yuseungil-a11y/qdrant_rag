r"""
Qdrant 문서 등록 GUI (+ wiki 문서 등록 통합)
- 탐색기에서 파일/폴더를 드래그 앤 드롭하면 register.py의 등록 로직을 그대로 실행
- 하단 "위키 문서 등록" 섹션에서는 같은 파일들을 wiki_upload.py로 MediaWiki에 자동 업로드
- register.py/wiki_upload.py가 print()로 찍는 진행 상태/오류 메시지를 하단 리스트박스에 그대로 표시

사전 설치:
    pip install tkinterdnd2

실행:
    python gui.py
"""
import asyncio
import calendar
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

# PyInstaller --windowed(콘솔 없음)로 빌드하면 sys.stdout/stderr가 None이 되어,
# register.py가 import 시점(config.json 로드 등)에 찍는 print()가 바로 죽는다.
# register import 전에 먼저 안전한 값으로 채워둔다.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_AVAILABLE = True
except ImportError:
    DND_AVAILABLE = False

import mcp_config_helper
import register
import self_update
import wiki_upload

# 자기업데이트 실패 원인을 추적하려고 처음엔 %TEMP% 기준 배치 스크립트 로그만 뒀는데,
# tempfile.gettempdir()가 PC마다 다른 곳(알집/반디집 등이 재지정한 폴더)을 가리킬 수 있어
# 사용자가 못 찾는 경우가 반복됐고, 심지어 파이썬 코드 쪽에서 배치 스크립트가 뜨기도 전에
# 실패하면 그 로그조차 안 남는 문제가 있었다(2026-09-06). 그래서 항상 같은 위치 -
# 설치 폴더 안(register.SCRIPT_DIR, config.json과 같은 자리) - 에 애플리케이션 로그를
# 남기도록 함. 여기엔 시작 정보, 자기업데이트 확인/설치 각 단계, 그리고 원래는 콘솔이
# 없어(sys.stderr가 devnull) 조용히 사라지던 예외들까지 잡아서 기록한다.
import datetime as _dt
import logging as _logging


def _prune_old_app_log(log_path: Path, max_age_days: int = 7) -> None:
    """실행할 때마다 로그 파일에서 max_age_days(기본 1주일)보다 오래된 줄은 지운다
    (사용자 요청: "log는 프로그램 실행할때 검사해서 1주일이전 로그는 자동 삭제해").
    RotatingFileHandler의 크기 기반 회전(2MB)과는 별개로 날짜 기준 정리를 추가한 것 -
    사용량이 적어 2MB를 채 못 채우는 경우에도 오래된 기록이 무한정 쌓이지 않게 함.
    4.0.3(QA m2): register.prepare_app_log_files()로 옮겨, app.log뿐 아니라 회전 백업(app.log.1, app.log.2 ...)
    까지 각각 정리하고 남는 줄의 키 값도 가린다(업그레이드 전 버전이 남긴 키 정리). 줄 단위 스트리밍,
    내용이 바뀐 파일만 임시 파일 -> os.replace로 원자적 교체, 실패해도 예외 없음(앱 실행을 막지 않음)."""
    try:
        register.prepare_app_log_files(log_path, max_age_days=max_age_days)
    except Exception:
        pass  # 정리 실패해도 앱 실행 자체를 막을 이유는 아님


_log_path = register.SCRIPT_DIR / "app.log"
_prune_old_app_log(_log_path)
# 4.0.3(QA M1): 구성은 register.configure_app_logging()으로 옮겼다 - 파일 핸들러 Formatter와 루트 로거의 모든
# 핸들러에 키 가림(register.mask_secrets)을 적용하고, 요청 URL(키 포함)을 INFO로 남기던 httpx/httpx2/httpcore
# 로거는 WARNING 이상만 남긴다(예전엔 app.log에 "HTTP Request: POST https://.../mcp?key=<키>"와 예외
# 트레이스백 속 키가 그대로 남았음).
try:
    register.configure_app_logging(_log_path)
except Exception:
    # 로그 파일 자체를 못 만들어도 앱 실행을 막을 이유는 아님 - 다른 핸들러가 있을 수 있으니 가림만은 적용
    try:
        register.install_log_secret_masking()
    except Exception:
        pass
app_logger = _logging.getLogger("gui")

APP_VERSION = "4.1.0"

# "도움말 > 프로그램 이력"(사용자 요청)에 보여줄 버전별 한 줄 요약 - 최신 버전이 위로
# 오도록 계속 맨 위에 추가해나간다. CHANGELOG.md의 상세 기술 설명과는 별개로, 사용자가
# 보기 편하게 한 줄씩 요약한 것(자세한 원인/수정 내용은 CHANGELOG.md 참고).
VERSION_HISTORY = [
    ("4.1.0", "파일등록 \"메타정보\"에 사업명·프로젝트 코드 입력 추가(입력 이력 드롭다운, 마지막 입력값 기억, 본문 머리말·검색용 정보에 함께 저장, 프로젝트 코드는 전각·소문자를 반각 대문자로 통일)"),
    ("4.0.3", "로그 파일(app.log)에 개인 키가 든 서버 주소가 남던 문제 수정(HTTP 요청 기록·오류 기록의 키 가림), 오류 안내 창의 키 가림, 키 가림 규칙 보완(놓치던 표기는 가리고 monkey=·sort_key= 같은 일반 문구는 그대로), 업데이트 확인이 실패해도 새 버전 표시를 누르면 반응하도록 수정, 개인인증키 창 '복사'를 반복하면 문구가 계속 붙던 문제 수정, 키 상태를 다시 확인할 때 이전 툴팁 초기화·업데이트 확인 메뉴를 연달아 누를 때 진행 로그 중복 안내 생략, 예전 버전이 남긴 로그 파일(app.log·app.log.1 등)의 키도 시작 시 가림, 로그 기록 중 오류가 프로그램 동작에 영향을 주지 않도록 안전화"),
    ("4.0.2", "상단 키 상태 문구가 길면 새 버전 표시가 화면에서 사라져 업데이트를 시작할 수 없던 문제 수정(업데이트 표시를 둘째 줄로 옮기고, 키 상태는 짧게 표시·전체 사유는 툴팁), 도움말 > 업데이트 확인/설치 메뉴 추가, 화면·로그에 보이는 오류 문구의 키 값 가림, 개인인증키 창의 긴 실패 사유로 버튼이 잘리던 문제 수정"),
    ("4.0.1", "개인인증키 창에서 이미 발급된 사용자가 \"발급\"을 누르면 그룹웨어 인증 후 기존 개인 저장소 URL을 표시·복사하고 설정에 자동 저장(서버 4.14.1 이상 필요, 구서버는 기존 안내 유지), 키 비활성(key_inactive) 안내 추가 - 4.0.0 폴더형 사용자가 설치형으로 전환되는 첫 버전"),
    ("4.0.0", "Windows 설치 프로그램 방식으로 전환 - 자동 업데이트가 서명 확인된 설치 파일을 받아 실행(폴더형 4.0.0은 v4.0.1 이후 버전이 게시되면 그 업데이트 때 설치형으로 자동 전환, 설정 유지)"),
    ("3.4.2", "자기업데이트 교체 실패 시 기존 프로그램을 복원·재실행하고 안내 표시, BOM이 붙은 config.json이 기본값으로 덮어써지던 문제 수정"),
    ("3.4.1", "자기업데이트가 GitHub Release에 올린 배포 파일도 받을 수 있게 변경(스트리밍 다운로드, 해시 검증 유지)"),
    ("3.4.0", "파일등록에 \"메타정보\" 입력(입력 이력, 달력 선택 포함) 추가, 서버 저장 오류를 성공으로 처리할 수 있던 문제 방어"),
    ("3.3.3", "\"이미지 처리\" 체크박스에 필요 프로그램(Tesseract/Ollama) 설치 안내 - 툴팁과, 항상 보이는 \"ⓘ\" 버튼(복사 가능한 팝업) 추가"),
    ("3.3.2", "개인인증키 발급/재발급 성공 시 상단 키 상태를 새 키로 자동 재확인"),
    ("3.3.1", "자기업데이트가 배포판 폴더 구조 문제로 실패하지 않도록 방어 로직 추가"),
    ("3.3.0", "상단에 \"개인인증키 발급/재발급\" 버튼 추가 - 그룹웨어 ID/PW로 직접 키 발급"),
    ("3.2.1", "파일등록 중 한 파일 오류로 전체가 멈추던 버그 수정, 오류 traceback을 app.log에 기록"),
    ("3.2.0", "\"내 개인 저장소 보기\" 추가 - 검색어 없이 내 저장소 파일 전체를 트리로 확인"),
    ("3.1.3", "파일등록 중지 버튼 추가 - 현재 파일 완료 후 안전하게 중단"),
    ("3.1.2", "상단에 파일등록 총 처리 시간 표시 추가"),
    ("3.1.1", "설정 화면에 위키 사이트 주소(wiki_site_url) 입력칸 추가 - 기존엔 없었음"),
    ("3.1.0", "상단 메뉴바 추가 - 도움말 > 프로그램 소개/프로그램 이력 메뉴 신설"),
    ("3.0.14", "Qdrant URL 설정칸에 진짜 플레이스홀더 UX 도입 (빈 값 + 회색 예시)"),
    ("3.0.13", "키 상태 \"정상\" 오판 버그 수정 - 미설정 저장소도 오탐 없이 정확히 판정"),
    ("3.0.12", "TaskGroup 예외 메시지가 실제 원인을 숨기던 문제 수정"),
    ("3.0.11", "자기업데이트 타깃용 버전 게시 (코드 변경 없음)"),
    ("3.0.10", "app.log 도입 + 실행 중 1분마다 자동 업데이트 재확인 기능 추가"),
    ("3.0.9", "자기업데이트 자체 테스트용 버전 게시 (코드 변경 없음)"),
    ("3.0.8", "자기업데이트 실패 원인 진단용 로깅 추가"),
    ("3.0.7", "자기업데이트 테스트용 버전 게시 (코드 변경 없음)"),
    ("3.0.6", "exe 중복 실행 방지 - 단일 인스턴스 잠금 추가"),
    ("3.0.5", "자기업데이트 중복 클릭 시 프로세스 중복 실행되던 버그 수정"),
    ("3.0.4", "자기업데이트 체감 대기시간 단축 (자기 프로세스 즉시 강제종료)"),
    ("3.0.3", "자기업데이트 테스트용 버전 게시 (코드 변경 없음)"),
    ("3.0.2", "자기업데이트 폴더 교체가 항상 실패하던 심각한 버그 수정 (CWD 잠금)"),
    ("3.0.1", "자기업데이트가 config.json 등 사용자 파일을 삭제하던 문제 수정"),
    ("3.0.0", "Windows 배포를 onefile에서 onedir로 전환 (실행 안정성 개선)"),
    ("2.18.3", "자기업데이트 직후 재실행 시 실패하던 문제 완화"),
    ("2.18.2", "청크 크기 조정(1500→1100자)으로 검색 품질 개선"),
    ("2.18.1", "파이썬 미설치 PC에서 pywintypes 오류로 죽던 문제 수정"),
    ("2.18.0", "파일 삭제/키워드 검색삭제를 체크박스 기반 단일 대상 방식으로 개편"),
    ("2.17.3", "\"제안서 자료 저장소\" UI 표기를 \"전략기획실 자료저장소\"로 변경"),
    ("2.17.2", "claude_desktop_config.json 저장이 일부 PC에서 반영 안 되던 문제 수정"),
    ("2.12.0", "저장소 접근 분리 정책에 맞춰 삭제/검색 라우팅 수정"),
    ("2.11.0", "세 번째 저장 대상 \"제안서 자료 저장소\" 추가"),
    ("2.10.0", "시작 시 개인/공용 저장소 키 상태 자동 확인 기능 추가"),
    ("2.9.x", "개인 저장소 파일 삭제 실패 버그 발견 및 수정"),
    ("2.8.x", "위키 로그인 편집 기능 추가, 텍스트 등록 로그 멈춤 버그 수정"),
    ("2.7.0", "설정 화면에서 개인/공용 Qdrant URL 편집 기능 추가"),
    ("2.6.x", "등록 영역 UI 개선, 키워드 검색 결과 필터링 개선"),
    ("2.5.x", "공용(팀 공유) 저장소 추가, 상태 표시줄 스피너 적용"),
]

# OS별 한글 표시가 자연스러운 기본 폰트 (없는 폰트를 지정해도 tkinter가 조용히
# 시스템 기본 폰트로 대체하긴 하지만, 지정 가능한 경우 더 자연스럽게 보이도록)
if sys.platform == "win32":
    KOREAN_FONT = "맑은 고딕"
elif sys.platform == "darwin":
    KOREAN_FONT = "Apple SD Gothic Neo"
else:
    KOREAN_FONT = "NanumGothic"

# 로그/검색 결과용 고정폭 폰트도 OS별로 실제 설치돼 있는 이름으로
if sys.platform == "win32":
    MONO_FONT = "Consolas"
elif sys.platform == "darwin":
    MONO_FONT = "Menlo"
else:
    MONO_FONT = "DejaVu Sans Mono"


class QueueWriter:
    """print()가 쓰는 내용을 줄 단위로 큐에 담아 GUI 스레드가 읽어가게 한다."""

    def __init__(self, q: queue.Queue):
        self.q = q
        self._buf = ""

    def write(self, s: str):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self.q.put(line)

    def flush(self):
        pass


class _Tooltip:
    """마우스를 올리면 잠깐 뒤 설명을 보여주는 단순 툴팁(사용자 요청: "이미지 처리 체크
    부분 적용하려면 어떤 프로그램을 설치해야 하는지 설명을 툴팁으로 반영"). tkinter에는
    툴팁이 기본 내장돼 있지 않아 <Enter>/<Leave>로 직접 구현 - 테두리 없는 작은
    Toplevel을 위젯 바로 아래에 띄우는 흔한 패턴."""

    def __init__(self, widget, text: str, delay_ms: int = 400):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self.tip_window: tk.Toplevel | None = None
        self._after_id: str | None = None
        widget.bind("<Enter>", self._schedule)
        widget.bind("<Leave>", self._hide)

    def _schedule(self, event=None):
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _show(self):
        if self.tip_window or not self.text:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.tip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(
            tw, text=self.text, justify="left", bg="#ffffe0", fg="#333333",
            relief="solid", borderwidth=1, font=(KOREAN_FONT, 9), wraplength=420,
        ).pack(ipadx=6, ipady=4)

    def _hide(self, event=None):
        if self._after_id:
            self.widget.after_cancel(self._after_id)
            self._after_id = None
        if self.tip_window:
            self.tip_window.destroy()
            self.tip_window = None


def _add_tooltip(widget, text: str) -> None:
    _Tooltip(widget, text)


def _shorten_text(text, limit: int) -> str:
    """화면 문구가 너무 길어 창 배치를 망가뜨리지 않게 limit자에서 말줄임(4.0.2, QA m3)."""
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[: max(limit - 1, 0)] + "…"


def parse_drop_paths(data: str) -> list[Path]:
    """tkinterdnd2가 넘기는 드롭 문자열 파싱. 공백 포함 경로는 {..}로 감싸져 온다."""
    paths, buf, in_brace = [], "", False
    for ch in data:
        if ch == "{":
            in_brace = True
            buf = ""
        elif ch == "}":
            in_brace = False
            paths.append(buf)
            buf = ""
        elif ch == " " and not in_brace:
            if buf:
                paths.append(buf)
                buf = ""
        else:
            buf += ch
    if buf:
        paths.append(buf)
    return [Path(p) for p in paths if p]


_PLACEHOLDER_FG = "#999999"
_ENTRY_NORMAL_FG = "black"


def _bind_entry_placeholder(entry: tk.Entry, placeholder: str) -> None:
    """Tkinter Entry는 HTML input의 placeholder 속성이 없어 직접 흉내낸다 - 비어있으면
    회색 예시 텍스트를 채워두고, 포커스를 얻으면 지우고, 아무것도 안 쓴 채 포커스를
    잃으면 다시 예시로 되돌린다. 예시가 표시된 상태인지는 entry._is_placeholder로
    표시해두고, 실제 값을 읽을 땐 반드시 _entry_real_value()를 통해서 읽어야
    플레이스홀더 텍스트가 실수로 저장되지 않는다(2026-09-06 사용자 요청 - 예전엔
    예시 URL을 입력칸 기본값으로 직접 채워둬서, 사용자가 key= 부분만 바꾸고 도메인은
    예시 그대로 저장하는 실수로 이어졌음)."""
    entry._is_placeholder = not entry.get()
    if entry._is_placeholder:
        entry.insert(0, placeholder)
        entry.config(fg=_PLACEHOLDER_FG)

    def on_focus_in(_event):
        if entry._is_placeholder:
            entry.delete(0, "end")
            entry.config(fg=_ENTRY_NORMAL_FG)
            entry._is_placeholder = False

    def on_focus_out(_event):
        if not entry.get():
            entry.insert(0, placeholder)
            entry.config(fg=_PLACEHOLDER_FG)
            entry._is_placeholder = True

    entry.bind("<FocusIn>", on_focus_in)
    entry.bind("<FocusOut>", on_focus_out)


def _entry_real_value(entry: tk.Entry) -> str:
    """플레이스홀더가 표시 중이면(사용자가 실제로 입력한 적 없으면) 빈 문자열로,
    아니면 실제 입력값을 반환한다."""
    if getattr(entry, "_is_placeholder", False):
        return ""
    return entry.get().strip()


def _work_area(widget, x: int, y: int) -> tuple[int, int, int, int]:
    """(x, y)가 속한 모니터의 작업 영역(왼, 위, 오른, 아래). Windows 외에는 주 화면 크기."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32")  # 별도 인스턴스 - 다른 코드의 argtypes에 영향 없음
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        monitor = user32.MonitorFromPoint(wintypes.POINT(x, y), 2)  # 가장 가까운 모니터
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            area = info.rcWork
            return area.left, area.top, area.right, area.bottom
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()


class _CalendarPopup(tk.Toplevel):
    """작성날짜 선택용 팝업 달력(일요일 시작). 날짜를 고르면 var에 YYYY-MM-DD를 넣고 닫는다.
    Esc, 팝업 바깥 클릭, 다른 창으로 전환하면 값을 바꾸지 않고 닫힌다."""

    def __init__(self, anchor: tk.Widget, var: tk.StringVar):
        super().__init__(anchor)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)  # 테두리 없는 창이 본 창 뒤에 가려지지 않게
        self.var = var
        value = var.get().strip()
        self.selected = (
            _dt.datetime.strptime(value, "%Y-%m-%d").date() if register.is_valid_doc_date(value) else None
        )
        shown = self.selected or _dt.date.today()
        self.year, self.month = shown.year, shown.month

        body = tk.Frame(self, relief="solid", bd=1)
        body.pack()
        header = tk.Frame(body)
        header.pack(fill="x", padx=4, pady=(4, 2))
        for text, months, side in (("«", -12, "left"), ("‹", -1, "left"), ("»", 12, "right"), ("›", 1, "right")):
            tk.Button(header, text=text, width=2, command=lambda m=months: self.move(m)).pack(side=side)
        self.title_label = tk.Label(header, font=(KOREAN_FONT, 10, "bold"))
        self.title_label.pack(side="left", expand=True)
        self.days_frame = tk.Frame(body)
        self.days_frame.pack(padx=4)
        footer = tk.Frame(body)
        footer.pack(fill="x", padx=4, pady=4)
        tk.Button(footer, text="오늘", command=lambda: self.choose(_dt.date.today().isoformat())).pack(side="left")
        tk.Button(footer, text="비우기", command=lambda: self.choose("")).pack(side="right")
        self._draw()
        self._place(anchor)

        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Button-1>", self._on_click)
        self.bind("<FocusOut>", lambda e: self.after(100, self._close_if_unfocused))
        self.deiconify()
        self.lift()
        self.focus_force()
        try:
            self.wait_visibility()
            self.grab_set()  # 앱 안의 바깥 클릭도 이 팝업으로 들어오게 함
        except tk.TclError:
            pass

    def _place(self, anchor):
        self.update_idletasks()
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        x, y = anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height() + 2
        left, top, right, bottom = _work_area(self, x, y)
        if y + height > bottom:
            y = anchor.winfo_rooty() - height - 2  # 아래에 자리가 없으면 버튼 위로
        x = max(left, min(x, right - width))
        y = max(top, min(y, bottom - height))
        self.geometry(f"+{x}+{y}")

    def move(self, months: int):
        index = self.year * 12 + self.month - 1 + months
        if 12 <= index < 10000 * 12:
            self.year, self.month = index // 12, index % 12 + 1
            self._draw()

    def _draw(self):
        for child in self.days_frame.winfo_children():
            child.destroy()
        self.title_label.config(text=f"{self.year}년 {self.month}월")
        for column, name in enumerate("일월화수목금토"):
            color = "#c0392b" if column == 0 else "#1f5fbf" if column == 6 else "#333333"
            tk.Label(self.days_frame, text=name, fg=color, width=3).grid(row=0, column=column)
        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(self.year, self.month)
        weeks += [[0] * 7] * (6 - len(weeks))  # 달을 넘겨도 팝업 높이가 안 바뀌게 항상 6주
        today = _dt.date.today()
        for row, week in enumerate(weeks, start=1):
            for column, day in enumerate(week):
                if not day:
                    tk.Button(self.days_frame, text="", width=3, relief="flat", state="disabled").grid(
                        row=row, column=column)
                    continue
                date = _dt.date(self.year, self.month, day)
                button = tk.Button(
                    self.days_frame, text=str(day), width=3, relief="flat",
                    command=lambda d=date: self.choose(d.isoformat()),
                )
                if date == self.selected:
                    button.config(bg="#2d7dd2", fg="white")
                elif date == today:
                    button.config(relief="solid", bd=1)
                button.grid(row=row, column=column)

    def choose(self, value: str):
        self.var.set(value)
        self.destroy()

    def _on_click(self, event):
        inside = (0 <= event.x_root - self.winfo_rootx() < self.winfo_width()
                  and 0 <= event.y_root - self.winfo_rooty() < self.winfo_height())
        if not inside:
            self.destroy()

    def _close_if_unfocused(self):
        if not self.winfo_exists():
            return
        try:
            focus = self.focus_get()
        except KeyError:  # ttk 콤보박스 목록처럼 tkinter가 모르는 위젯에 포커스가 간 경우
            focus = None
        if focus is None or not str(focus).startswith(str(self)):
            self.destroy()


class App:
    # 툴팁("ⓘ" 버튼 팝업과 공유)에 쓰는 "이미지 처리" 안내 - 한 군데만 고치면 되게 상수로 뺌.
    _IMAGE_PROCESSING_HELP_TEXT = (
        "OCR(이미지 속 글자 인식)\n"
        "  Tesseract 엔진 설치 필요(파이썬 패키지와 별도)\n"
        "  Windows: https://github.com/UB-Mannheim/tesseract/wiki 에서 설치\n"
        "  (설치 중 \"Additional language data\"에서 Korean 체크)\n"
        "  기본 경로(C:\\Program Files\\Tesseract-OCR\\)가 아니면 config.json의\n"
        "  tesseract_cmd에 실제 경로를 직접 지정해야 함\n\n"
        "이미지 캡션(의미 설명, 선택)\n"
        "  Ollama 설치: https://ollama.com/download\n"
        "  설치 후 모델 받기: ollama pull moondream\n"
        "  Ollama가 꺼져있거나 모델이 없어도 OCR 텍스트만으로 등록됨\n\n"
        "※ 둘 다 없어도 이미지 자체는 저장되고, 없는 기능만 건너뜁니다."
    )

    def __init__(self, root):
        self.root = root
        root.title(f"Qdrant 문서 등록 v{APP_VERSION}")
        root.geometry("820x1000")
        root.minsize(650, 500)

        # 상단 주 메뉴바(사용자 요청) - 지금은 "도움말 > 프로그램 소개" 하나뿐이지만,
        # 앞으로 메뉴가 늘어날 걸 대비해 tk.Menu 구조로 둠.
        menu_bar = tk.Menu(root)
        help_menu = tk.Menu(menu_bar, tearoff=0)
        help_menu.add_command(label="프로그램 소개", command=self._show_about_dialog)
        help_menu.add_command(label="프로그램 이력", command=self._show_version_history_dialog)
        # 4.0.2: 상단 업데이트 표시를 못 찾거나 안 보일 때의 대체 진입 경로(사용자 보고 - 키 상태
        # 문구가 길어 업데이트 표시가 화면 밖으로 밀려 업데이트를 시작할 방법이 없었음).
        help_menu.add_separator()
        help_menu.add_command(label="업데이트 확인/설치", command=self._on_menu_check_app_update)
        menu_bar.add_cascade(label="도움말", menu=help_menu)
        root.config(menu=menu_bar)

        # macOS의 일부 Tcl/Tk 빌드에서는 Entry/Text에 Command-c/v/x/a가
        # 기본 바인딩되어 있지 않아 붙여넣기가 먹지 않는 경우가 있어 명시적으로 등록
        for widget_class in ("Entry", "Text"):
            root.bind_class(widget_class, "<Command-c>", lambda e: e.widget.event_generate("<<Copy>>"))
            root.bind_class(widget_class, "<Command-v>", lambda e: e.widget.event_generate("<<Paste>>"))
            root.bind_class(widget_class, "<Command-x>", lambda e: e.widget.event_generate("<<Cut>>"))
            root.bind_class(widget_class, "<Command-a>", lambda e: e.widget.event_generate("<<SelectAll>>"))

        # 창을 스크롤해도 항상 보이도록 최상단에 고정하는 버전 표시줄
        version_bar = tk.Frame(root)
        version_bar.pack(side="top", fill="x", padx=10, pady=(4, 0))
        tk.Label(version_bar, text=f"v{APP_VERSION}", fg="#888888", font=(KOREAN_FONT, 8)).pack(side="right")
        tk.Button(version_bar, text="설정...", command=self.open_settings_dialog).pack(side="right", padx=(0, 8))
        # 명시적 사용자 요청("qdrant 벡터 등록 프로그램에서 개인저장소 인증키를 발급하는
        # 기능 추가" - 버튼위치는 상단 툴바, 팝업 하나에 발급/재발급 통합) - 그룹웨어
        # ID/PW로 본인 확인 후 게이트웨이(qdrant_mcp v4.10.0)의 /self-service/issue,
        # /self-service/regenerate를 호출해 개인 키를 자가발급/재발급 받는다.
        tk.Button(
            version_bar, text="개인인증키 발급/재발급...", command=self.open_self_service_key_dialog,
        ).pack(side="right", padx=(0, 8))

        # 명시적 사용자 요청("인증되지 않은 키로 접속할 때 ... 프로그램/GUI 시작 시 한 번",
        # "개인키, 공용키 구분해서 메시지 알려줘") - 개인/공용 저장소 키를 각각 별도로 표시.
        # 초기 텍스트는 "확인 중..."이고, _check_key_status_on_startup()이 백그라운드
        # 스레드에서 register.check_key_status()를 호출해 실제 결과로 갱신한다.
        self.personal_key_status_label = tk.Label(
            version_bar, text="개인키: 확인 중...", fg="#888888", font=(KOREAN_FONT, 8),
        )
        self.personal_key_status_label.pack(side="left")
        self.shared_key_status_label = tk.Label(
            version_bar, text="공용키: 확인 중...", fg="#888888", font=(KOREAN_FONT, 8),
        )
        self.shared_key_status_label.pack(side="left", padx=(8, 0))
        self.proposal_key_status_label = tk.Label(
            version_bar, text="전략기획실키: 확인 중...", fg="#888888", font=(KOREAN_FONT, 8),
        )
        self.proposal_key_status_label.pack(side="left", padx=(8, 0))
        # 4.0.2: 라벨에는 짧은 문구만 두고 전체 사유는 마우스오버 툴팁으로(키·URL은 가린 상태).
        self._key_status_tooltips = {
            "개인": _Tooltip(self.personal_key_status_label, ""),
            "공용": _Tooltip(self.shared_key_status_label, ""),
            "전략기획실": _Tooltip(self.proposal_key_status_label, ""),
        }

        # 사용자 요청: "UI 상단에 등록된 자료 총 처리 시간 표시해줘" - 등록 중엔 1초마다
        # 갱신되며 실시간으로 올라가고, 끝나면 그 시점 값에 멈춘 채로(다음 등록 시작 전까지)
        # 남아있는다. version_bar가 이미 복잡해서 따로 한 줄 둠.
        timing_bar = tk.Frame(root)
        timing_bar.pack(side="top", fill="x", padx=10, pady=(2, 0))

        # 명시적 사용자 요청: "업데이트 확인 버튼을 메인UI에 표기하고 실행할때 자동으로
        # 버전체크해서 버전이 다르면 애니메이션으로 표기해줘" - qdrant_register_gui.exe
        # 자기 자신의 버전 대상(명시적으로 재확인함: "qdrant_register_gui.exe를 원한거야").
        # Windows exe로 실행 중일 때만 의미 있음(self_update.py 참고) - 소스 실행/다른 OS는
        # 조용히 아무것도 표시하지 않는다. 클릭하면 업데이트 확인 결과에 따라 설치를 시작한다.
        # 4.0.2(사용자 보고): 예전엔 버전 표시줄 맨 끝(키 상태 라벨 다음)에 pack돼, 키 상태 문구가
        # 길면 공간이 없어 화면에서 사라졌다(tk pack은 먼저 pack된 위젯이 공간을 먼저 차지함).
        # 그래서 둘째 줄(처리 시간 줄)로 옮기고 그 줄에서 가장 먼저 pack해 최소 창 폭에서도 보이게 한다.
        # 화살표는 "⬆"(U+2B06)이 기본 한글 글꼴에 없어 네모로 보여서 "▲"로 바꿨다.
        self.app_update_label = tk.Label(
            timing_bar, text="", font=(KOREAN_FONT, 9, "bold"), cursor="hand2",
        )
        self.app_update_label.pack(side="right")
        self.app_update_label.bind("<Button-1>", lambda e: self._on_click_app_update_label())
        self._app_update_blinking = False
        self._app_update_blink_idx = 0
        self._app_update_manifest_entry = None

        self.elapsed_time_label = tk.Label(timing_bar, text="", fg="#888888", font=(KOREAN_FONT, 8))
        self.elapsed_time_label.pack(side="left")
        self._registration_running = False
        self._registration_start_time = 0.0
        self._registration_stop_event = threading.Event()

        # 등록/삭제 관련 섹션이 계속 늘어나도 진행 상태 로그가 항상 보이도록,
        # 아래쪽(진행률+로그)은 창에 고정하고 위쪽 콘텐츠만 스크롤되게 분리한다.
        # side="bottom"으로 먼저 pack하는 것부터 실제 화면 맨 아래에 붙으므로,
        # "보이는 순서"의 역순(로그 -> 라벨 -> 세부진행률 -> 진행률바)으로 pack한다.
        # 로그 영역은 expand=True를 주지 않고 높이를 고정해서, 위쪽 기능 섹션들이
        # 화면 대부분을 차지하도록 한다 (로그가 길어지면 로그 자체 스크롤바로 확인).
        list_frame = tk.Frame(root)
        list_frame.pack(side="bottom", fill="x", padx=10, pady=(0, 10))
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")
        self.listbox = tk.Listbox(list_frame, height=8, yscrollcommand=scrollbar.set, font=(MONO_FONT, 9))
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)

        tk.Label(root, text="진행 상태 / 오류").pack(side="bottom", anchor="w", padx=10, pady=(10, 0))

        detail_frame = tk.Frame(root)
        detail_frame.pack(side="bottom", fill="x", padx=10, pady=(2, 0))
        self.file_progress_label = tk.Label(detail_frame, text="파일 -/-", fg="#333333", anchor="w")
        self.file_progress_label.pack(side="left")
        self.unit_progress_label = tk.Label(detail_frame, text="", fg="#333333", anchor="w")
        self.unit_progress_label.pack(side="left", padx=(16, 0))

        progress_frame = tk.Frame(root)
        progress_frame.pack(side="bottom", fill="x", padx=10, pady=(8, 0))
        self.progress_bar = ttk.Progressbar(progress_frame, mode="determinate", maximum=100)
        self.progress_bar.pack(side="left", fill="x", expand=True)
        self.progress_label = tk.Label(progress_frame, text="0%", width=5, anchor="e")
        self.progress_label.pack(side="left", padx=(8, 0))

        # --- 여기부터는 스크롤 가능한 위쪽 영역 (등록/삭제 섹션들) ---
        scroll_outer = tk.Frame(root)
        scroll_outer.pack(side="top", fill="both", expand=True)
        canvas = tk.Canvas(scroll_outer, highlightthickness=0)
        outer_scrollbar = tk.Scrollbar(scroll_outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=outer_scrollbar.set)
        outer_scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        top = tk.Frame(canvas)
        canvas_window = canvas.create_window((0, 0), window=top, anchor="nw")
        top.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(canvas_window, width=e.width))
        # 마우스가 스크롤 영역 위에 있을 때만 휠 스크롤을 가로챈다 (하단 로그 리스트박스 등
        # 다른 위젯의 자체 휠 스크롤과 충돌하지 않도록 진입/이탈 시에만 bind_all).
        canvas.bind("<Enter>", lambda e: canvas.bind_all(
            "<MouseWheel>", lambda ev: canvas.yview_scroll(int(-1 * (ev.delta / 120)), "units")
        ))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))

        # --- Qdrant 문서 등록 (register.py, 벡터DB 등록 - AI가 내용을 검색/답변에 활용할 수 있게 함) ---
        qdrant_frame = tk.LabelFrame(top, text="벡터저장소 파일등록")
        qdrant_frame.pack(fill="x", padx=10, pady=(10, 0))

        # 개인/공용 체크박스는 파일/폴더/드래그앤드롭/텍스트 붙여넣기 등록 전부에 적용되는
        # 가장 중요한 설정이라 이 섹션 맨 위에 배치 (등록 전에 먼저 확인하게 함)
        target_frame = tk.Frame(qdrant_frame)
        target_frame.pack(fill="x", padx=5, pady=(5, 4))
        # 개인/공용은 서로 독립적인 체크박스 - 둘 다 체크하면 같은 내용을 두 저장소 모두에 등록.
        self.personal_store_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            target_frame, text="개인 저장소에 등록",
            variable=self.personal_store_var, font=(KOREAN_FONT, 10, "bold"),
        ).pack(side="left")
        # 공용 저장소는 팀 전체가 보게 되므로 실수로 올리는 일이 없도록 기본값은 항상 꺼짐
        self.shared_store_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            target_frame, text="공용 저장소에 등록",
            variable=self.shared_store_var, font=(KOREAN_FONT, 10, "bold"),
        ).pack(side="left", padx=(15, 0))
        # 명시적 사용자 요청("벡터 공용 저장소를 한개 더 만들고 싶어, 저장소 이름은
        # proposal_data") - 팀 공용 저장소(utinfo_docs)와는 별도인 두 번째 공용 저장소.
        # 마찬가지로 팀 전체가 보게 되므로 기본값은 항상 꺼짐.
        self.proposal_store_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            target_frame, text="전략기획실 자료저장소 등록",
            variable=self.proposal_store_var, font=(KOREAN_FONT, 10, "bold"),
        ).pack(side="left", padx=(15, 0))

        tk.Label(
            qdrant_frame,
            text="문서를 Qdrant 벡터DB에 등록해서 AI가 내용을 검색하고 답변에 활용할 수 있게 합니다",
            fg="#666666", anchor="w",
        ).pack(fill="x", padx=5, pady=(0, 0))

        self._build_doc_meta_section(qdrant_frame, canvas)

        self.drop_label = tk.Label(
            qdrant_frame,
            text="여기로 파일/폴더를 드래그 앤 드롭하면 Qdrant에 등록\n(여러 개 동시 선택 가능)",
            relief="ridge", bd=2, height=6, bg="#f5f5f5", fg="#333333",
            font=(KOREAN_FONT, 12), justify="center",
        )
        self.drop_label.pack(fill="x", padx=5, pady=5)

        btn_frame = tk.Frame(qdrant_frame)
        btn_frame.pack(fill="x", padx=5, pady=(0, 5))
        tk.Button(btn_frame, text="파일 선택...", command=self.browse_files).pack(side="left")
        tk.Button(btn_frame, text="폴더 선택...", command=self.browse_folder).pack(side="left", padx=5)
        # 사용자 요청: "등록 시간이 너무오래 걸리는 경우가 있어, 중지 버튼 만들어줘" - 등록
        # 중일 때만 활성화. 파일 단위로 멈추므로(register.py의 register_targets 참고) 클릭
        # 즉시 멈추지는 않고 현재 처리 중인 파일은 끝까지 마친 뒤 중단됨.
        self.stop_registration_button = tk.Button(
            btn_frame, text="중지", command=self.stop_registration, state="disabled", fg="#c0392b",
        )
        self.stop_registration_button.pack(side="left", padx=5)

        # GUI 기본값은 항상 꺼짐(체크 안 함) - 이미지 처리는 느리므로 필요할 때만 켜서 사용
        self.process_images_var = tk.BooleanVar(value=False)
        process_images_check = tk.Checkbutton(
            btn_frame, text="이미지 처리(추출/OCR/캡션)", variable=self.process_images_var,
        )
        process_images_check.pack(side="left", padx=10)
        _add_tooltip(process_images_check, self._IMAGE_PROCESSING_HELP_TEXT)
        # 사용자 요청: "하일라이트가 없어서 사용자가 알 수 없어 옆에 버튼 만들어서 팝업으로
        # 안내하고 텍스트는 복사 가능하게 해줘, 툴팁 기능은 유지하고" - 마우스를 올려야만
        # 보이는 툴팁은 그런 게 있는지 자체를 모르면 못 찾으므로, 항상 보이는 작은 버튼을
        # 추가해 같은 안내를 복사 가능한 팝업으로도 볼 수 있게 함(툴팁은 그대로 둠).
        tk.Button(
            btn_frame, text="ⓘ", width=2, command=self._show_image_processing_help,
        ).pack(side="left")

        self.status_label = tk.Label(btn_frame, text="● 대기 중", fg="#555555")
        self.status_label.pack(side="right")

        paste_frame = tk.LabelFrame(top, text="벡터저장소 텍스트 등록")
        paste_frame.pack(fill="x", padx=10, pady=(10, 0))

        paste_title_frame = tk.Frame(paste_frame)
        paste_title_frame.pack(fill="x", padx=5, pady=(5, 2))
        tk.Label(paste_title_frame, text="제목:").pack(side="left")
        self.paste_title_entry = tk.Entry(paste_title_frame)
        self.paste_title_entry.pack(side="left", fill="x", expand=True, padx=(5, 0))
        tk.Button(
            paste_title_frame, text="붙여넣기",
            command=lambda: self._paste_from_clipboard(self.paste_title_entry),
        ).pack(side="left", padx=(5, 0))

        paste_text_toolbar = tk.Frame(paste_frame)
        paste_text_toolbar.pack(fill="x", padx=5, pady=(2, 0))
        tk.Button(
            paste_text_toolbar, text="붙여넣기",
            command=lambda: self._paste_from_clipboard(self.paste_text),
        ).pack(side="right")

        paste_text_frame = tk.Frame(paste_frame)
        paste_text_frame.pack(fill="x", padx=5)
        paste_scrollbar = tk.Scrollbar(paste_text_frame)
        paste_scrollbar.pack(side="right", fill="y")
        self.paste_text = tk.Text(
            paste_text_frame, height=6, wrap="word", yscrollcommand=paste_scrollbar.set,
            relief="solid", bd=1,
        )
        self.paste_text.pack(side="left", fill="both", expand=True)
        paste_scrollbar.config(command=self.paste_text.yview)

        tk.Button(paste_frame, text="텍스트 등록", command=self.start_pasted_registration).pack(
            anchor="e", padx=5, pady=5
        )

        delete_frame = tk.LabelFrame(top, text="벡터저장소 파일 단위삭제(되돌릴 수 없음)", fg="#a33")
        delete_frame.pack(fill="x", padx=10, pady=(10, 0))

        delete_row = tk.Frame(delete_frame)
        delete_row.pack(fill="x", padx=5, pady=5)
        tk.Label(delete_row, text="삭제할 파일:").pack(side="left")
        self.delete_source_entry = tk.Entry(delete_row)
        self.delete_source_entry.pack(side="left", fill="x", expand=True, padx=(5, 5))
        tk.Button(delete_row, text="파일 선택...", command=self.browse_delete_source).pack(side="left")
        tk.Button(delete_row, text="삭제", fg="#a33", command=self.start_delete).pack(side="left", padx=(5, 0))

        # 명시적 사용자 요청: "키워드로 검색해서 삭제 기능은 벡터 저장소 체크 박스가 있는 것
        # 중 검색해서 삭제하는 기능은 어때, 단 체크박스는 한개만 되어 있어야 함" - 예전엔
        # "공용 전용"/"내 개인 전용" 두 섹션이 따로 있었는데(전략기획실 저장소는 검색할
        # 방법 자체가 없었음), 상단 개인/공용/전략기획실 체크박스 중 정확히 1개가 켜져 있을
        # 때 그 저장소 하나를 대상으로 검색/삭제하는 섹션 하나로 통합.
        search_frame = tk.LabelFrame(top, text="키워드로 검색해서 삭제 (되돌릴 수 없음)", fg="#a33")
        search_frame.pack(fill="x", padx=10, pady=(10, 0))
        tk.Label(
            search_frame,
            text="상단 개인/공용/전략기획실 체크박스 중 정확히 1개를 체크한 상태에서 검색/삭제됩니다",
            fg="#666666", anchor="w",
        ).pack(fill="x", padx=5, pady=(5, 0))

        search_row = tk.Frame(search_frame)
        search_row.pack(fill="x", padx=5, pady=5)
        tk.Label(search_row, text="검색어:").pack(side="left")
        self.search_entry = tk.Entry(search_row)
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(5, 5))
        self.search_entry.bind("<Return>", lambda e: self.start_search())
        tk.Button(search_row, text="검색", command=self.start_search).pack(side="left")

        search_result_frame = tk.Frame(search_frame)
        search_result_frame.pack(fill="x", padx=5)
        search_scrollbar = tk.Scrollbar(search_result_frame)
        search_scrollbar.pack(side="right", fill="y")
        self.search_listbox = tk.Listbox(
            search_result_frame, height=5, selectmode="extended",
            yscrollcommand=search_scrollbar.set, font=(MONO_FONT, 9),
        )
        self.search_listbox.pack(side="left", fill="both", expand=True)
        search_scrollbar.config(command=self.search_listbox.yview)
        self.search_results: list[dict] = []
        self.search_target: str | None = None  # 검색 당시 대상이었던 저장소("personal"/"shared"/"proposal")

        tk.Button(
            search_frame, text="선택 항목 삭제", fg="#a33", command=self.start_delete_selected,
        ).pack(anchor="e", padx=5, pady=5)

        # 명시적 사용자 요청("사용자 등록 윈도우 프로그램에서 내 개인 저장소만 보고 싶어") -
        # 위 검색/삭제 섹션은 검색어가 있어야 결과가 나오는 의미 기반 검색이라 "내가 뭘
        # 저장했는지" 전체를 검색어 없이 볼 방법이 없었다. 게이트웨이의 qdrant_list_mine을
        # 호출해서 파일(source)별로 묶어(텍스트 청크 수/이미지 수) 보여주는 팝업.
        my_storage_frame = tk.LabelFrame(top, text="내 개인 저장소 보기")
        my_storage_frame.pack(fill="x", padx=10, pady=(10, 0))
        tk.Button(
            my_storage_frame, text="내 저장소 목록 보기...", command=self.open_my_storage_popup,
        ).pack(anchor="w", padx=5, pady=5)

        # --- 위키 문서 등록 (wiki_upload.py, MediaWiki 자동 업로드) ---
        wiki_frame = tk.LabelFrame(top, text="위키 문서 등록")
        wiki_frame.pack(fill="x", padx=10, pady=(10, 0))

        self.wiki_drop_label = tk.Label(
            wiki_frame,
            text="여기로 파일/폴더를 드래그 앤 드롭하면 위키에 업로드\n(여러 개 동시 선택 가능)",
            relief="ridge", bd=2, height=4, bg="#f5f5f5", fg="#333333",
            font=(KOREAN_FONT, 11), justify="center",
        )
        self.wiki_drop_label.pack(fill="x", padx=5, pady=5)

        wiki_btn_frame = tk.Frame(wiki_frame)
        wiki_btn_frame.pack(fill="x", padx=5)
        tk.Button(wiki_btn_frame, text="파일 선택...", command=self.browse_wiki_files).pack(side="left")
        tk.Button(wiki_btn_frame, text="폴더 선택...", command=self.browse_wiki_folder).pack(side="left", padx=5)
        # 기본값은 항상 꺼짐(체크 안 함) - 첨부 업로드는 위키 서버 용량/속도 부담이 있어 필요할 때만 켜서 사용
        self.wiki_attach_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            wiki_btn_frame, text="첨부파일 업로드", variable=self.wiki_attach_var,
        ).pack(side="left", padx=(10, 0))

        wiki_category_row = tk.Frame(wiki_frame)
        wiki_category_row.pack(fill="x", padx=5, pady=5)
        tk.Label(wiki_category_row, text="현재 분류:").pack(side="left")
        self.wiki_category_var = tk.StringVar(value=wiki_upload.get_wiki_config()["wiki_category"])
        tk.Label(wiki_category_row, textvariable=self.wiki_category_var, fg="#0a5", anchor="w").pack(
            side="left", fill="x", expand=True, padx=(5, 5)
        )
        tk.Button(wiki_category_row, text="분류선택", command=self.choose_wiki_category).pack(side="left")
        tk.Button(wiki_category_row, text="분류텍스트 입력", command=self.type_wiki_category).pack(
            side="left", padx=(5, 0)
        )

        # --- URL 목록으로 위키 등록 (sites.txt 형식을 파일 대신 텍스트박스에 붙여넣기) ---
        site_frame = tk.LabelFrame(top, text="URL 목록으로 위키 등록")
        site_frame.pack(fill="x", padx=10, pady=(10, 0))

        site_label_row = tk.Frame(site_frame)
        site_label_row.pack(fill="x", padx=5, pady=(5, 0))
        tk.Label(
            site_label_row, text="제목 한 줄, URL 한 줄을 번갈아 붙여넣으세요 (빈 줄/# 주석은 무시됨)",
            fg="#666666", anchor="w",
        ).pack(side="left", fill="x", expand=True)
        tk.Button(
            site_label_row, text="붙여넣기",
            command=lambda: self._paste_from_clipboard(self.site_text),
        ).pack(side="right")

        site_text_frame = tk.Frame(site_frame)
        site_text_frame.pack(fill="x", padx=5, pady=(2, 5))
        site_scrollbar = tk.Scrollbar(site_text_frame)
        site_scrollbar.pack(side="right", fill="y")
        self.site_text = tk.Text(
            site_text_frame, height=8, wrap="word", yscrollcommand=site_scrollbar.set,
            relief="solid", bd=1,
        )
        self.site_text.pack(side="left", fill="both", expand=True)
        site_scrollbar.config(command=self.site_text.yview)

        site_category_row = tk.Frame(site_frame)
        site_category_row.pack(fill="x", padx=5, pady=(0, 5))
        tk.Label(site_category_row, text="분류:").pack(side="left")
        self.site_category_var = tk.StringVar(value=wiki_upload.SITE_UPLOAD_DEFAULT_CATEGORY)
        self.site_category_entry = tk.Entry(site_category_row, textvariable=self.site_category_var)
        self.site_category_entry.pack(side="left", fill="x", expand=True, padx=(5, 5))
        tk.Button(site_category_row, text="URL 위키에 업로드", command=self.start_site_upload).pack(side="left")

        # MCP 연동(PMS/그룹웨어/MediaWiki) 설정은 별도 섹션이 아니라 상단 "설정..." 버튼
        # 화면(탭)에 통합되어 있음 - open_settings_dialog() 참고.
        self.mcp_cfg_widgets: dict[str, dict] = {}

        if DND_AVAILABLE:
            self.drop_label.drop_target_register(DND_FILES)
            self.drop_label.dnd_bind("<<Drop>>", self.on_drop)
            self.wiki_drop_label.drop_target_register(DND_FILES)
            self.wiki_drop_label.dnd_bind("<<Drop>>", self.on_wiki_drop)
        else:
            self.drop_label.config(
                text="드래그 앤 드롭을 쓰려면 'pip install tkinterdnd2' 필요\n"
                     "(지금은 아래 버튼으로 파일/폴더를 선택하세요)"
            )
            self.wiki_drop_label.config(text="드래그 앤 드롭을 쓰려면 'pip install tkinterdnd2' 필요")

        self.msg_queue: queue.Queue[str] = queue.Queue()
        self.progress_queue: queue.Queue[dict] = queue.Queue()
        self.busy = False
        self._confirming_doc_meta = False
        self._status_base = ""
        self._spinner_idx = 0
        self.root.after(100, self.poll_queue)
        threading.Thread(target=self._check_key_status_on_startup, daemon=True).start()
        update_failure = self_update.cleanup_stale_update_files()
        # 4.0.0: 설치 프로그램 방식 업데이트의 결과 판정(마커)과 _update 정리, 설치 상태 안내.
        # 시작 시 안내창들은 한 콜백에서 순서대로 띄운다(겹쳐 뜨지 않게).
        startup_notices = []
        installer_result = self_update.process_pending_update(APP_VERSION)
        if installer_result and installer_result["result"] == "failure":
            startup_notices.append(lambda: self._show_installer_failure_notice(installer_result))
        elif installer_result:
            self.log(f"[안내] 업데이트 완료: v{installer_result['from_version']} -> v{APP_VERSION}")
        if getattr(sys, "frozen", False) and sys.platform == "win32":
            install_state = self_update.get_install_state()
            app_logger.info("설치 상태: %s", install_state)
            if install_state["state"] == "other_location":
                startup_notices.append(lambda: self._show_other_location_notice(install_state))
            elif self_update.should_show_bridge_notice():
                startup_notices.append(self._show_bridge_notice)
        threading.Thread(target=self._check_app_update_on_startup, daemon=True).start()
        if update_failure:
            self.root.after(500, lambda: self._show_update_failure_notice(update_failure))
        if startup_notices:
            self.root.after(600, lambda: [show() for show in startup_notices])
        if register.CONFIG_READ_FAILED:
            self.root.after(800, self._show_config_read_failure_notice)

    def _show_update_failure_notice(self, notice: dict):
        """이전 자동 업데이트가 폴더 교체에 실패해 배치 스크립트가 이 (기존) 프로그램을 다시
        실행한 경우, 말없이 예전 버전이 뜨면 이유를 알 수 없으므로 안내한다."""
        m = re.search(r"stage=([A-Za-z0-9_]+)", notice.get("detail") or "")
        stage = m.group(1) if m else ""
        if stage == "move_old_failed_after_30_retries":
            reason = "설치 폴더가 다른 프로그램에서 사용 중이라 새 버전으로 교체하지 못했고, "
            action = ("프로그램을 완전히 종료한 뒤(작업 관리자에서 utinfo_vdr.exe, mediawiki-mcp-server-windows.exe "
                      "종료) 다시 업데이트를 시도하세요.")
        elif stage == "move_new_failed":
            reason = "받은 새 버전 폴더를 설치 위치로 옮기지 못해(기존 폴더는 복원함) "
            action = ("탐색기/백신이 설치 폴더 주변을 열어 두고 있지 않은지 확인하고 프로그램을 완전히 종료한 뒤 "
                      "다시 업데이트를 시도하세요.")
        elif stage == "app_dir_invalid":
            reason = "현재 설치 폴더 구성(실행 파일/_internal)이 예상과 달라 안전을 위해 자동 교체를 건너뛰고 "
            action = "설치 폴더를 확인하거나 새 배포판을 직접 받아 설치하세요."
        else:
            reason = "새 버전으로 교체하지 못했고(원인 단계: %s) " % (stage or "알 수 없음")
            action = "프로그램을 완전히 종료한 뒤 다시 업데이트를 시도하세요."
        message = (
            "직전 자동 업데이트에 실패했습니다. %s기존 버전(v%s)을 다시 실행했습니다.\n\n%s\n\n상세 로그: %s"
            % (reason, APP_VERSION, action, notice["debug_log"])
        )
        self.log("[경고] 직전 자동 업데이트 실패 - 기존 버전을 다시 실행했습니다. 상세 로그: " + notice["debug_log"])
        if notice.get("detail"):
            self.log("[경고] " + notice["detail"].splitlines()[0])
        app_logger.warning("직전 자동 업데이트 실패 안내: %s", notice)
        messagebox.showwarning("자동 업데이트 실패", register.mask_secrets(message), parent=self.root)

    def _show_installer_failure_notice(self, notice: dict):
        """설치 프로그램 방식 업데이트가 끝나지 못하고 기존 버전이 다시 실행된 경우(시작 시 마커 판정).
        설치 파일은 _update에 보존돼 있으므로 직접 다시 실행하는 방법을 안내한다."""
        if notice.get("installer_exists"):
            action = ("프로그램을 종료한 뒤 아래 설치 파일을 직접 실행하면 다시 설치할 수 있습니다"
                      "(설정은 유지됩니다).\n설치 파일: %s" % notice["installer"])
        else:
            action = "프로그램을 완전히 종료했다가 다시 실행한 뒤 자동 업데이트를 다시 시도하세요."
        message = (
            "직전 자동 업데이트(v%s 설치)를 완료하지 못했습니다. 현재 v%s가 실행 중입니다.\n\n%s\n\n설치 로그: %s"
            % (notice["target_version"], APP_VERSION, action, notice.get("log") or "(없음)")
        )
        self.log("[경고] 직전 자동 업데이트(설치 프로그램) 실패 - 설치 로그: %s" % (notice.get("log") or "(없음)"))
        app_logger.warning("직전 설치 프로그램 업데이트 실패 안내: %s", notice)
        messagebox.showwarning("자동 업데이트 실패", register.mask_secrets(message), parent=self.root)

    def _show_other_location_notice(self, install_state: dict):
        message = (
            "이 프로그램은 다른 위치에 설치 프로그램으로도 설치되어 있습니다.\n\n"
            "지금 실행한 폴더: %s\n설치된 위치: %s\n\n"
            "설정이 섞이지 않도록 이 폴더에서는 자동 업데이트를 하지 않습니다. 시작 메뉴의 바로가기(설치된 쪽)를 "
            "사용하세요. 이 폴더의 설정(config.json)이 필요하면 프로그램을 모두 종료한 뒤 설치된 폴더로 복사하세요."
            % (install_state.get("app_dir"), install_state.get("registered_dir"))
        )
        self.log("[경고] 다른 위치에 설치형이 있어 이 폴더의 자동 업데이트를 중단합니다: %s" % install_state.get("registered_dir"))
        messagebox.showwarning("다른 위치에 설치됨", register.mask_secrets(message), parent=self.root)

    def _show_bridge_notice(self):
        """폴더형(zip) 4.x 첫 실행 1회 안내 - 다음 자동 업데이트부터 설치형으로 바뀐다는 설명."""
        messagebox.showinfo(
            "설치 방식 변경 안내",
            "v%s부터 이 프로그램은 Windows 설치 프로그램 방식으로 배포됩니다.\n\n"
            "지금은 압축 파일로 받은 '폴더형'이며, 이보다 높은 새 버전(v4.0.1 이후)이 게시되면 그 자동 업데이트 때\n"
            "설치 프로그램이 이 폴더에 그대로 설치되어 '설치형'으로 전환됩니다(그 전까지는 지금처럼 사용하면 됩니다).\n"
            "  • 설정(config.json)과 작업 파일은 그대로 유지됩니다.\n"
            "  • 시작 메뉴 바로가기가 생기고, Windows 설정 > 앱에서 제거할 수 있게 됩니다.\n"
            "  • 업데이트 중에는 프로그램이 잠시 종료됐다가 자동으로 다시 실행됩니다.\n\n"
            "이 폴더가 Program Files 아래이거나 경로가 너무 길면 전환할 수 없으니, 그 경우 안내에 따라 "
            "폴더를 옮기거나 새 설치 파일로 설치하세요.\n\n현재 폴더: %s"
            % (APP_VERSION, self_update._app_dir()),
            parent=self.root,
        )
        self_update.mark_bridge_notice_shown()

    def _show_config_read_failure_notice(self):
        self.log("[경고] config.json을 읽지 못해 기본값으로 실행 중입니다. 설정은 저장되지 않습니다 "
                 "(원본은 config.json.bak-* 로 백업, 파일은 건드리지 않음).")
        messagebox.showwarning(
            "config.json 읽기 실패",
            "config.json을 읽지 못해 이번 실행은 기본값으로 동작합니다.\n"
            "원본 파일은 그대로 두었고 같은 폴더에 config.json.bak-* 로 백업했습니다.\n"
            "JSON 문법을 고친 뒤 프로그램을 다시 실행하세요(그 전에는 설정을 저장해도 파일에 반영되지 않습니다).",
            parent=self.root,
        )

    def _log_config_saved(self, what: str, ok: bool = True):
        if not ok and not register.CONFIG_READ_FAILED:
            self.log(f"[경고] {what}은(는) 이번 실행에만 적용되고 config.json에는 저장하지 못했습니다: "
                     f"{register.CONFIG_LAST_WRITE_ERROR} (파일이 읽기 전용이거나 다른 프로그램이 잠그고 있는지 확인하세요)")
        elif register.CONFIG_READ_FAILED:
            self.log(f"[경고] {what}은(는) 이번 실행에만 적용되고 config.json에는 저장되지 않았습니다 "
                     "(config.json을 읽지 못한 상태 - 원본 보호)")
        else:
            self.log(f"[안내] {what}을(를) 저장했습니다 (config.json)")

    def _build_doc_meta_section(self, parent, canvas: tk.Canvas):
        """등록하는 문서에 함께 저장할 메타정보 입력 영역 - 파일/폴더/드래그앤드롭/텍스트
        붙여넣기 등록이 모두 같은 값을 쓴다."""
        frame = tk.LabelFrame(parent, text="메타정보")
        frame.pack(fill="x", padx=5, pady=(4, 0))
        frame.columnconfigure(1, weight=1, uniform="meta")
        frame.columnconfigure(3, weight=1, uniform="meta")

        def on_combo_wheel(event):
            # Combobox는 휠을 굴리면 선택값이 바뀐다 - 화면을 스크롤하다가 값이 모르게 바뀌지
            # 않도록 기본 동작을 막고 화면 스크롤만 한다.
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            return "break"

        def make_combo(row, column, label, options_key, history_key, last_key):
            tk.Label(frame, text=label).grid(row=row, column=column, sticky="w", padx=(5, 4), pady=2)
            last = register.CONFIG.get(last_key, "")
            var = tk.StringVar(value=last if isinstance(last, str) else "")
            combo = ttk.Combobox(
                frame, textvariable=var, values=register.get_dropdown_values(options_key, history_key), width=12,
            )
            combo.grid(row=row, column=column + 1, sticky="ew", padx=(0, 8), pady=2)
            combo.bind("<MouseWheel>", on_combo_wheel)
            combo.bind("<<ComboboxSelected>>", lambda e: self._remember_doc_meta_choice())
            self._doc_meta_combos.append((combo, options_key, history_key))
            return var

        def make_history_combo(parent_widget, var, history_key):
            # 기본 목록 없이 입력 이력만 드롭다운에 보여주는 콤보(태그/사업명/프로젝트 코드)
            combo = ttk.Combobox(parent_widget, textvariable=var, values=register.get_history(history_key), width=12)
            combo.bind("<MouseWheel>", on_combo_wheel)
            self._doc_meta_combos.append((combo, None, history_key))
            return combo

        def last_value(last_key):
            last = register.CONFIG.get(last_key, "")
            return last if isinstance(last, str) else ""

        self._doc_meta_combos: list[tuple[ttk.Combobox, str | None, str]] = []
        # 4.1.0: 사업명(넓게) + 프로젝트 코드 - 같은 사업 문서를 연속 등록하는 경우가 많아 마지막 값을
        # 기억한다. 한 셀(1~4열)에 별도 프레임으로 담아 아래 행들의 열 너비(uniform)에 영향을 주지 않게 함.
        tk.Label(frame, text="사업명:").grid(row=0, column=0, sticky="w", padx=(5, 4), pady=2)
        project_cell = tk.Frame(frame)
        project_cell.grid(row=0, column=1, columnspan=4, sticky="ew", padx=(0, 5), pady=2)
        self.project_name_var = tk.StringVar(value=last_value("last_project_name"))
        self.project_code_var = tk.StringVar(value=last_value("last_project_code"))
        # 탭 순서는 위젯 생성 순서를 따르므로 화면 순서(사업명 → 프로젝트 코드)대로 생성하고, 배치는
        # pack 호출 순서로 정한다(코드 칸을 먼저 오른쪽에 붙여야 창이 좁아져도 코드 칸이 남음).
        project_name_combo = make_history_combo(project_cell, self.project_name_var, "project_name_history")
        project_code_label = tk.Label(project_cell, text="프로젝트 코드:")
        project_code_combo = make_history_combo(project_cell, self.project_code_var, "project_code_history")
        project_code_combo.config(width=14)
        project_code_combo.pack(side="right")
        project_code_label.pack(side="right", padx=(8, 4))
        project_name_combo.pack(side="left", fill="x", expand=True)
        for combo in (project_name_combo, project_code_combo):
            combo.bind("<<ComboboxSelected>>", lambda e: self._remember_doc_meta_choice())

        self.doc_type_var = make_combo(
            1, 0, "문서유형:", "doc_type_options", "doc_type_history", "last_doc_type")
        self.biz_type_var = make_combo(
            1, 2, "사업유형:", "biz_type_options", "biz_type_history", "last_biz_type")

        tk.Label(frame, text="작성날짜:").grid(row=2, column=0, sticky="w", padx=(5, 4), pady=2)
        date_cell = tk.Frame(frame)
        date_cell.grid(row=2, column=1, sticky="ew", padx=(0, 8), pady=2)
        self.doc_date_var = tk.StringVar()
        self._calendar_popup: _CalendarPopup | None = None
        self.calendar_button = tk.Button(date_cell, text="📅", command=self.open_calendar, pady=0)
        self.calendar_button.pack(side="right", padx=(3, 0))
        tk.Entry(date_cell, textvariable=self.doc_date_var, width=10).pack(side="left", fill="x", expand=True)

        tk.Label(frame, text="버전:").grid(row=2, column=2, sticky="w", padx=(5, 4), pady=2)
        self.doc_version_var = tk.StringVar()
        tk.Entry(frame, textvariable=self.doc_version_var, width=12).grid(
            row=2, column=3, sticky="ew", padx=(0, 8), pady=2)

        tk.Label(frame, text="태그:").grid(row=3, column=0, sticky="w", padx=(5, 4), pady=2)
        self.doc_tags_var = tk.StringVar()
        tags_combo = make_history_combo(frame, self.doc_tags_var, "tags_history")
        tags_combo.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(0, 8), pady=2)
        tk.Button(frame, text="비우기", command=self.clear_doc_meta).grid(
            row=3, column=4, sticky="ew", padx=(0, 5), pady=2,
        )
        # 안내문과 버튼은 별도 프레임에 담아 위쪽 입력칸의 열 너비에 영향을 주지 않게 한다
        hint_row = tk.Frame(frame)
        hint_row.grid(row=4, column=0, columnspan=5, sticky="ew", padx=5, pady=(0, 3))
        history_button = tk.Button(hint_row, text="입력 이력 지우기", command=self.clear_doc_meta_history)
        history_button.pack(side="right")
        hint_label = tk.Label(
            hint_row,
            text="작성날짜: YYYY-MM-DD (비우면 파일 수정일)  ·  태그: 쉼표로 구분  ·  코드 예: 26-PRJ-0045",
            fg="#666666", font=(KOREAN_FONT, 8), anchor="w", justify="left",
        )
        hint_label.pack(side="left", fill="x", expand=True)
        # 4.1.0: 안내문이 길어져 창 최소 폭에서 잘리지 않도록 남는 폭에 맞춰 줄바꿈한다
        hint_row.bind("<Configure>", lambda e: hint_label.config(
            wraplength=max(e.width - history_button.winfo_reqwidth() - 10, 150)))

    def _remember_doc_meta_choice(self):
        register.save_last_doc_meta(
            self.doc_type_var.get().strip(), self.biz_type_var.get().strip(),
            project_name=self.project_name_var.get().strip(), project_code=self.project_code_var.get().strip(),
        )

    def open_calendar(self):
        if self._calendar_popup is not None and self._calendar_popup.winfo_exists():
            self._calendar_popup.lift()
            return
        self._calendar_popup = _CalendarPopup(self.calendar_button, self.doc_date_var)

    def _refresh_doc_meta_dropdowns(self):
        for combo, options_key, history_key in self._doc_meta_combos:
            values = (register.get_dropdown_values(options_key, history_key) if options_key
                      else register.get_history(history_key))
            combo.config(values=values)

    def clear_doc_meta_history(self):
        if not messagebox.askyesno(
            "입력 이력 지우기",
            "사업명/프로젝트 코드/문서유형/사업유형/태그의 입력 이력을 모두 지울까요?\n"
            "(문서유형/사업유형의 기본 목록은 유지되고, 지금 입력칸에 있는 값은 지우지 않습니다)",
        ):
            return
        register.clear_doc_meta_history()
        self._refresh_doc_meta_dropdowns()

    def _record_doc_meta_use(self, doc_meta: dict):
        """실제로 등록을 시작할 때만 호출 - 마지막 선택값과 입력 이력을 저장한다."""
        self._remember_doc_meta_choice()
        register.record_doc_meta_history(doc_meta)
        self._refresh_doc_meta_dropdowns()

    def clear_doc_meta(self):
        for var in (self.project_name_var, self.project_code_var, self.doc_type_var, self.biz_type_var,
                    self.doc_date_var, self.doc_version_var, self.doc_tags_var):
            var.set("")
        self._remember_doc_meta_choice()

    def _collect_doc_meta(self) -> dict | None:
        """등록 시작 시점의 메타정보를 UI 스레드에서 읽는다. 작성날짜 형식이 틀렸거나
        사용자가 확인창에서 "아니오"를 고르면 None(=등록하지 않음)."""
        values = {
            "project_name": self.project_name_var.get().strip(),
            "project_code": self.project_code_var.get().strip(),
            "doc_type": self.doc_type_var.get().strip(),
            "biz_type": self.biz_type_var.get().strip(),
            "doc_date": self.doc_date_var.get().strip(),
            "doc_version": self.doc_version_var.get().strip(),
            "tags": self.doc_tags_var.get().strip(),
        }
        if values["doc_date"] and not register.is_valid_doc_date(values["doc_date"]):
            self.log(f"[알림] 작성날짜 형식이 올바르지 않아 등록하지 않았습니다: {values['doc_date']}")
            messagebox.showwarning(
                "작성날짜 확인",
                "작성날짜는 YYYY-MM-DD 형식의 실제 날짜로 입력하세요 (예: 2026-11-20).\n"
                "비워두면 파일의 마지막 수정일이 저장됩니다.",
            )
            return None
        missing = [label for key, label in (("doc_type", "문서유형"), ("biz_type", "사업유형")) if not values[key]]
        if missing and not messagebox.askyesno(
            "메타정보 없음",
            f"비어 있는 항목: {', '.join(missing)}\n\n"
            "메타정보가 없으면 나중에 자료를 찾거나 분류하기 어렵습니다. 그대로 등록할까요?",
        ):
            return None
        return register.normalize_doc_meta(values)

    def _confirm_doc_meta(self) -> dict | None:
        """확인창이 떠 있는 동안에도 Tk 이벤트는 계속 처리되므로, 그 사이에 들어온 두 번째
        등록 요청이 확인창을 또 띄우거나 작업 두 개를 동시에 시작하지 않게 막는다."""
        if self._confirming_doc_meta:
            self.log("[알림] 다른 등록의 확인창이 열려 있어 이번 요청은 등록하지 않았습니다.")
            return None
        self._confirming_doc_meta = True
        try:
            doc_meta = self._collect_doc_meta()
        finally:
            self._confirming_doc_meta = False
        if doc_meta is not None and self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return None
        return doc_meta

    # 상태 표시줄을 정적 텍스트 대신 회전 스피너 + 색상으로 표시해, 처리 중인지 대기 중인지
    # 한눈에 구분되도록 한다. self.busy가 True인 동안 150ms마다 스스로 다시 예약해서 도는
    # 애니메이션이고, self.busy가 False가 되는 순간 다음 틱에서 스스로 멈추고 "대기 중"으로 복귀한다.
    _SPINNER_FRAMES = ["◐", "◓", "◑", "◒"]

    def set_status(self, text: str):
        """작업 시작 시 호출 - 상태 표시줄에 회전 스피너 애니메이션을 켠다."""
        self._status_base = text
        self._animate_status()

    def _animate_status(self):
        if not self.busy:
            self.status_label.config(text="● 대기 중", fg="#555555")
            return
        frame = self._SPINNER_FRAMES[self._spinner_idx % len(self._SPINNER_FRAMES)]
        self._spinner_idx += 1
        self.status_label.config(text=f"{frame} {self._status_base}", fg="#1a73e8")
        self.root.after(150, self._animate_status)

    def _check_key_status_on_startup(self):
        """프로그램 시작 시 한 번, 실제 등록/검색을 시도하기 전에 개인/공용 키가 유효한지
        미리 확인해서 상단에 표시한다(명시적 사용자 요청: "인증되지 않은 키로 접속할 때
        응답 API", "프로그램/GUI 시작 시 한 번", "개인키, 공용키 구분해서 메시지 알려줘").
        네트워크 요청(register.check_key_status)이 블로킹이라 백그라운드 스레드에서 돈다 -
        UI 갱신은 self.root.after(0, ...)로 메인 스레드에 넘기고, 로그는 self.log()가
        이미 스레드-세이프한 큐라 바로 써도 된다."""
        self._check_one_key_status(
            "개인", register.MCP_URL, self.personal_key_status_label,
        )
        # 공용/제안서 자료 저장소는 필수가 아니라 비워둘 수 있음(register.py DEFAULT_CONFIG
        # 참고) - 비어 있으면 확인 자체를 건너뛰고 "미설정"으로만 표시, 에러로 취급하지 않는다.
        if register.MCP_URL_SHARED:
            self._check_one_key_status(
                "공용", register.MCP_URL_SHARED, self.shared_key_status_label,
            )
        else:
            self.root.after(
                0,
                lambda: self._set_key_status("공용", self.shared_key_status_label, "공용키: 미설정", "#888888",
                                             "공용 저장소 URL이 설정되지 않았습니다(필수 아님, 설정에서 입력)."),
            )
        if register.MCP_URL_PROPOSAL:
            self._check_one_key_status(
                "전략기획실", register.MCP_URL_PROPOSAL, self.proposal_key_status_label,
            )
        else:
            self.root.after(
                0,
                lambda: self._set_key_status("전략기획실", self.proposal_key_status_label, "전략기획실키: 미설정",
                                             "#888888", "전략기획실 저장소 URL이 설정되지 않았습니다(필수 아님, 설정에서 입력)."),
            )

    def _mark_key_status_checking(self, *labels: str):
        """4.0.3(QA m7): 키 상태 라벨을 '확인 중...'으로 되돌릴 때 툴팁(직전 결과의 전체 사유)도 함께 비운다 -
        예전엔 라벨만 바뀌어 '확인 중...' 위에 마우스를 올리면 이전 실패 사유가 그대로 보였다."""
        widgets = {"개인": self.personal_key_status_label, "공용": self.shared_key_status_label,
                   "전략기획실": self.proposal_key_status_label}
        for label in labels:
            self._set_key_status(label, widgets[label], f"{label}키: 확인 중...", "#888888", "")

    def _set_key_status(self, label: str, status_widget: tk.Label, text: str, fg: str, tooltip: str):
        """상단 키 상태 라벨 갱신(메인 스레드에서 호출). 라벨에는 짧은 문구만, 전체 사유는 툴팁으로."""
        status_widget.config(text=text, fg=fg)
        tip = getattr(self, "_key_status_tooltips", {}).get(label)
        if tip is not None:
            tip.text = register.mask_secrets(tooltip)

    def _check_one_key_status(self, label: str, mcp_url: str, status_widget: tk.Label):
        result = register.check_key_status(mcp_url)
        if result["ok"]:
            self.log(f"[안내] {label} 저장소 키 인증 확인됨")
            self.root.after(
                0, lambda: self._set_key_status(label, status_widget, f"{label}키: ✓ 정상", "#2e7d32",
                                                f"{label} 저장소 키 인증 정상"),
            )
        else:
            # 4.0.2: 라벨에는 짧은 문구(short), 전체 사유는 툴팁·진행 로그로. 사유는 key= 값을 가린 뒤 표시
            # (requests 예외 메시지에 요청 URL이 그대로 들어가 키가 화면에 보이던 문제, QA m2).
            reason = register.mask_secrets(result.get("reason") or "알 수 없는 오류")
            short = result.get("short") or "인증 실패"
            self.log(f"[경고] {label} 저장소 키 인증 실패: {reason}")
            self.root.after(
                0, lambda: self._set_key_status(label, status_widget, f"{label}키: ✗ {short}", "#c0392b",
                                                f"{label} 저장소 키 인증 실패: {reason}"),
            )

    _APP_UPDATE_POLL_INTERVAL_MS = 60_000  # 실행 중에도 1분마다 새 버전 여부를 다시 확인(사용자 요청)

    def _check_app_update_on_startup(self):
        """프로그램 시작 시 한 번, qdrant_register_gui.exe 자신의 새 버전이 있는지 확인한다
        (명시적 사용자 요청: "업데이트 확인 버튼을 메인UI에 표기하고 실행할때 자동으로
        버전체크해서 버전이 다르면 애니메이션으로 표기해줘" - qdrant_register_gui.exe 대상
        임을 명시적으로 재확인함). Windows exe로 실행 중이 아니면(소스 실행/다른 OS)
        self_update.check_for_app_update()가 ok=False를 주므로 조용히 아무것도 표시 안 함.

        이후로도 실행 중에 1분마다 계속 다시 확인한다(사용자 요청: "실행중에도 1분에
        한번씩 버전체크 가능하도록") - 프로그램을 오래 켜둔 채로 있어도 그 사이 새로
        게시된 버전을 곧바로 감지할 수 있게 함. 업데이트 설치가 진행 중일 때는 건너뛴다."""
        try:
            result = self_update.check_for_app_update(APP_VERSION)
        except Exception:
            app_logger.exception("주기적 업데이트 확인 중 예외 발생")
            result = {"ok": False, "update_available": False, "message": "확인 실패", "manifest_entry": None}
        self.root.after(0, lambda: self._show_app_update_indicator(result))
        self.root.after(self._APP_UPDATE_POLL_INTERVAL_MS, self._schedule_next_app_update_check)

    def _schedule_next_app_update_check(self):
        if self.busy:
            # 업데이트 설치 등 다른 작업이 진행 중이면 이번 틱은 건너뛰고 다음 주기에 재시도
            self.root.after(self._APP_UPDATE_POLL_INTERVAL_MS, self._schedule_next_app_update_check)
            return
        threading.Thread(target=self._check_app_update_on_startup, daemon=True).start()

    def _show_app_update_indicator(self, result: dict):
        if self.busy and getattr(self, "_app_update_in_progress", False):
            return  # 설치 진행 중에는 확인 결과로 계획/라벨을 바꾸지 않는다
        if not result["ok"]:
            app_logger.info("업데이트 확인: 대상 아님/실패 - %s", register.mask_secrets(result.get("message")))
            # 4.0.3(QA m4): 예전엔 확인이 한 번 실패하면(일시적 네트워크 오류 등) 저장된 manifest entry만 None이
            # 되고 상단 '새 버전' 표시·깜박임은 남아, 눌러도 아무 반응이 없었다. 직전에 성공한 확인 결과가 있으면
            # 그대로 유지하고(표시도 그대로 - 클릭하면 그 결과로 설치 진행, 설치 파일은 받을 때 서명·해시를 다시
            # 검증함), 성공한 적이 없으면 표시·깜박임을 함께 정리한다.
            previous = getattr(self, "_app_update_result", None) or {}
            if previous.get("ok"):
                return
            self._app_update_manifest_entry = None
            self._app_update_result = result
            self._start_app_update_blink(False)
            self.app_update_label.config(text="", fg="#888888")
            return  # 대상이 아니거나(다른 OS/소스 실행) 확인 실패 - 메인 화면은 조용히 넘어감
        self._app_update_manifest_entry = result.get("manifest_entry")
        self._app_update_result = result
        app_logger.info("업데이트 확인: %s (현재 v%s, 방법=%s, 설치상태=%s)", result.get("message"), APP_VERSION,
                        result.get("method"), result.get("install_state"))
        if result.get("blocked"):
            # 자동 업데이트를 막은 이유(서명 검증 실패, 다른 위치 설치형 등) - 깜박이지 않고, 클릭하면 이유 표시.
            # 1분마다 같은 내용이 반복되므로 바뀌었을 때만 진행 로그에 남긴다.
            self._start_app_update_blink(False)
            self.app_update_label.config(text="⚠ 자동 업데이트 중단 (클릭해서 확인)", fg="#c0392b")
            if result["blocked"] != getattr(self, "_app_update_last_blocked", None):
                self._app_update_last_blocked = result["blocked"]
                self.log("[경고] " + result["blocked"])
            return
        self._app_update_last_blocked = None
        if result["update_available"]:
            if result.get("method") == "installer" and (result.get("installer") or {}).get("mode") == "convert":
                text = f"▲ 새 버전 있음 (v{result['latest_version']}, 클릭하면 설치형으로 전환·업데이트)"
            else:
                text = f"▲ 새 버전 있음 (v{result['latest_version']}, 클릭해서 업데이트)"
            self.app_update_label.config(text=text)
            self._start_app_update_blink(True)
            self.log(f"[안내] 새 버전이 있습니다: v{result['latest_version']} "
                     "(상단 표시 또는 도움말 > 업데이트 확인/설치)")
        else:
            self._start_app_update_blink(False)
            self.app_update_label.config(text="", fg="#888888")

    _APP_UPDATE_BLINK_COLORS = ["#e67e22", "#ffb74d"]

    def _start_app_update_blink(self, enable: bool):
        was_blinking = self._app_update_blinking
        self._app_update_blinking = enable
        if enable and not was_blinking:
            self._animate_app_update_blink()

    def _animate_app_update_blink(self):
        if not self._app_update_blinking:
            return
        self._app_update_blink_idx = (self._app_update_blink_idx + 1) % len(self._APP_UPDATE_BLINK_COLORS)
        self.app_update_label.config(fg=self._APP_UPDATE_BLINK_COLORS[self._app_update_blink_idx])
        self.root.after(500, self._animate_app_update_blink)

    def _on_click_app_update_label(self, rechecked: bool = False):
        """상단 업데이트 표시 클릭. rechecked=True는 방금 다시 확인한 결과로 불린 경우(메뉴/재확인 경로)."""
        result = getattr(self, "_app_update_result", None) or {}
        if result.get("blocked"):
            messagebox.showwarning("자동 업데이트 중단", register.mask_secrets(result["blocked"]), parent=self.root)
            return
        if not self._app_update_manifest_entry or not result.get("update_available"):
            # 4.0.3(QA m4): 표시가 보이는데 눌러도 아무 반응이 없던 문제 - 저장된 업데이트 정보가 없으면 지금 다시
            # 확인하고 결과를 안내한다(메뉴 '업데이트 확인/설치'와 같은 흐름). 표시가 비어 있으면(누를 것이 없음)
            # 그대로 둔다. 방금 다시 확인했는데도 정보가 없으면 안내 창으로 알린다(재확인 반복 방지).
            if rechecked:
                messagebox.showinfo(
                    "업데이트 확인/설치",
                    "새 버전 정보를 확인하지 못했습니다. 잠시 후 도움말 > 업데이트 확인/설치로 다시 시도하세요.",
                    parent=self.root,
                )
            elif self.app_update_label.cget("text"):
                self._on_menu_check_app_update()
            return
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        installer = result.get("installer") or {}
        if result.get("method") == "installer" and installer.get("mode") == "convert":
            question = (
                "새 버전(v%s) 설치 프로그램을 내려받아 이 폴더에 설치합니다. 이번 업데이트부터 '설치형'으로 "
                "전환됩니다(설정 유지, 시작 메뉴 바로가기와 Windows '앱' 목록의 제거 항목이 생김).\n\n"
                "설치 중에는 프로그램이 잠시 종료됐다가 자동으로 다시 실행됩니다.\n"
                "폴더: %s\n\n계속하시겠습니까?" % (installer.get("version"), self_update._app_dir())
            )
        elif result.get("method") == "installer":
            question = ("새 버전(v%s) 설치 프로그램을 내려받아 실행합니다. 설치 중에는 프로그램이 잠시 종료됐다가 "
                        "자동으로 다시 실행됩니다.\n계속하시겠습니까?" % installer.get("version"))
        else:
            question = ("새 버전을 내려받아 설치합니다. 설치가 끝나면 프로그램이 자동으로 재시작됩니다.\n"
                        "계속하시겠습니까?")
        if not messagebox.askyesno("업데이트 설치", question):
            return
        self._app_update_plan = result
        self._app_update_in_progress = True
        # 주의(2026-09-06, 실사용 중 발견): self.busy를 여기서 True로 세우지 않으면, 다운로드
        # 중(수 초~수십 초) 라벨을 다시 클릭했을 때 위 self.busy 체크가 통과해버려 두 번째
        # 업데이트 스레드가 동시에 시작될 수 있었다 - 각자 같은 "_new" 폴더에 압축을 풀고
        # 각자 배치 스크립트를 띄워 exe가 두 번 실행되는(프로세스 중복 실행) 사고로 이어짐.
        self.busy = True
        self._start_app_update_blink(False)
        self.app_update_label.config(text="다운로드 중...", fg="#888888")
        threading.Thread(target=self._run_app_update_install, daemon=True).start()

    _APP_UPDATE_MENU_LOG_INTERVAL_S = 30.0

    def _on_menu_check_app_update(self):
        """도움말 > 업데이트 확인/설치(4.0.2) - 상단 업데이트 표시의 대체 진입 경로. 지금 바로 새 버전을
        다시 확인하고, 새 버전이 있으면 상단 표시 클릭과 같은 흐름(_on_click_app_update_label)으로
        설치를 묻고, 없으면 "최신 버전입니다", 자동 업데이트가 막혀 있으면 그 사유를 보여준다."""
        if getattr(self, "_app_update_in_progress", False):
            messagebox.showinfo("업데이트 확인/설치", "업데이트 설치가 이미 진행 중입니다.", parent=self.root)
            return
        if getattr(self, "_app_update_menu_checking", False):
            return  # 확인 중 메뉴를 또 누름 - 결과가 곧 표시됨
        self._app_update_menu_checking = True
        # 4.0.3(QA m7): 짧은 시간에 반복해서 누르면 같은 안내가 진행 로그에 연달아 쌓였다 - 30초 안의 반복은 생략.
        now = time.monotonic()
        if now - getattr(self, "_app_update_menu_last_log", -1e9) >= self._APP_UPDATE_MENU_LOG_INTERVAL_S:
            self._app_update_menu_last_log = now
            self.log("[안내] 업데이트 확인 중...")

        def worker():
            try:
                result = self_update.check_for_app_update(APP_VERSION)
            except Exception as e:
                app_logger.exception("메뉴 업데이트 확인 중 예외 발생")
                result = {"ok": False, "update_available": False, "manifest_entry": None,
                          "message": f"업데이트 정보 확인 실패: {register.mask_secrets(e)}"}
            self.root.after(0, lambda: self._show_menu_app_update_result(result))

        threading.Thread(target=worker, daemon=True).start()

    def _show_menu_app_update_result(self, result: dict):
        self._app_update_menu_checking = False
        if getattr(self, "_app_update_in_progress", False):
            messagebox.showinfo("업데이트 확인/설치", "업데이트 설치가 이미 진행 중입니다.", parent=self.root)
            return
        self._show_app_update_indicator(result)  # 상단 표시·저장된 결과도 함께 최신으로
        if result.get("ok") and result.get("blocked"):
            messagebox.showwarning("자동 업데이트 중단", register.mask_secrets(result["blocked"]), parent=self.root)
        elif not result.get("ok"):
            message = "업데이트를 확인하지 못했습니다.\n\n%s" % register.mask_secrets(result.get("message") or "알 수 없는 이유")
            kept = getattr(self, "_app_update_result", None) or {}
            if kept.get("ok") and kept.get("update_available") and self._app_update_manifest_entry:
                # 4.0.3(QA m4): 직전에 확인된 새 버전 정보는 유지된다 - 그걸로 설치할 수 있음을 알린다.
                message += ("\n\n직전에 확인된 새 버전(v%s) 정보는 유지됩니다. 상단 '새 버전 있음' 표시를 눌러 "
                            "설치할 수 있습니다." % kept.get("latest_version"))
            messagebox.showinfo("업데이트 확인/설치", message, parent=self.root)
        elif result.get("update_available"):
            if self.busy:
                messagebox.showinfo(
                    "업데이트 확인/설치",
                    f"새 버전(v{result.get('latest_version')})이 있지만 다른 작업이 진행 중입니다.\n"
                    "작업이 끝난 뒤 다시 시도하세요.", parent=self.root,
                )
                return
            self._on_click_app_update_label(rechecked=True)
        else:
            messagebox.showinfo("업데이트 확인/설치", f"최신 버전입니다 (v{APP_VERSION}).", parent=self.root)

    def _run_app_update_install(self):
        plan = getattr(self, "_app_update_plan", None) or {}
        app_logger.info("자기업데이트 설치 시작: method=%s, manifest_entry=%s", plan.get("method"), plan.get("manifest_entry"))
        try:
            if plan.get("method") == "installer":
                # 설치 프로그램 방식(설치형 업데이트 또는 폴더형 -> 설치형 전환). zip 교체는 쓰지 않는다.
                setup_path = self_update.fetch_installer(plan["installer"])
                self.root.after(0, lambda: self.app_update_label.config(text="설치 프로그램 실행 중...", fg="#888888"))
                self_update.run_installer_and_exit(setup_path, plan["installer"], APP_VERSION)
                app_logger.info("설치 프로그램 실행됨 - 이 프로세스는 곧 종료됨(정상)")
                self.root.after(0, self.root.destroy)
                return
            # 4.0.0(QA M1): zip 교체 방식은 쓰지 않는다(서명 우회 통로). decide_app_update는 installer
            # 말고는 업데이트 방법을 내지 않으므로 여기까지 오면 비정상 - 업데이트하지 않는다.
            raise RuntimeError("업데이트 방법을 정하지 못했습니다. 잠시 후 다시 시도하세요.")
        except Exception as e:
            # app_logger.exception()으로 전체 트레이스백까지 app.log에 남긴다 - 원래는
            # console=False라 sys.stderr가 devnull로 가서 조용히 사라졌을 예외까지 잡음
            # (2026-09-06, 배치 스크립트 로그조차 안 남는 실사용 사례가 반복 보고돼 추가).
            app_logger.exception("자기업데이트 설치 실패(다운로드/압축해제/배치 준비 단계)")
            # except 블록이 끝나면 e가 지워져 lambda에서 참조하면 NameError. 4.0.3(QA m1): 다운로드 URL 등에 키가
            # 섞일 수 있어 화면(진행 로그·안내 창)에 넘기기 전에 가린다.
            err_msg = register.mask_secrets(e)
            self.root.after(0, lambda: self._show_app_update_install_result(False, err_msg))
            return

    def _show_app_update_install_result(self, success: bool, error: str):
        self.busy = False
        self._app_update_in_progress = False
        if success:
            return
        self.app_update_label.config(text="▲ 업데이트 설치 실패 (클릭해서 재시도)", fg="#c0392b")
        error = register.mask_secrets(error)
        self.log(f"[오류] 자동 업데이트 설치 실패: {error}")
        messagebox.showwarning("자동 업데이트 실패", f"자동 업데이트를 시작하지 못했습니다.\n\n{error}", parent=self.root)

    def _show_about_dialog(self):
        """상단 메뉴바 "도움말 > 프로그램 소개"(사용자 요청) - 이 프로그램이 뭘 하는
        도구인지 간단히 설명. 별도 창을 새로 만들지 않고 표준 messagebox로 충분히
        간단하게 처리."""
        messagebox.showinfo(
            "프로그램 소개",
            f"유티정보 벡터 등록 프로그램 v{APP_VERSION}\n\n"
            "문서를 Qdrant 벡터DB에 등록해서 AI가 내용을 검색하고 답변에\n"
            "활용할 수 있게 해주는 사내 도구입니다.\n\n"
            "주요 기능\n"
            "• 파일/폴더 드래그 앤 드롭으로 문서 일괄 등록\n"
            "  (PDF, Word, 한글, 엑셀, PPT, 이미지 등)\n"
            "• 개인 / 공용 / 전략기획실 세 저장소에 독립적으로\n"
            "  등록·검색·삭제\n"
            "• 텍스트 붙여넣기로 바로 등록\n"
            "• MediaWiki 문서·사이트 자동 업로드\n"
            "• 프로그램 자기 자신 자동 업데이트\n\n"
            "설정(오른쪽 위 \"설정...\" 버튼)에서 저장소 주소, 위키 계정,\n"
            "MCP 연동 정보를 관리할 수 있습니다.\n\n"
            "© 2026 유티정보(주). All rights reserved.",
            parent=self.root,
        )

    def _show_version_history_dialog(self):
        """상단 메뉴바 "도움말 > 프로그램 이력"(사용자 요청: "프로그램 소개 아래 팝업
        '프로그램 이력' 만들고, 각 버전별 내용 계속 기록해") - VERSION_HISTORY 목록을
        스크롤 가능한 읽기 전용 텍스트로 보여준다. 새 버전을 낼 때마다 VERSION_HISTORY
        맨 위에 한 줄 요약을 추가해나가는 걸 전제로 함(자세한 원인/수정 내용은
        CHANGELOG.md 참고)."""
        win = tk.Toplevel(self.root)
        win.title("프로그램 이력")
        win.geometry("560x480")
        win.transient(self.root)

        text_frame = tk.Frame(win)
        text_frame.pack(fill="both", expand=True, padx=10, pady=10)
        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(text_frame, wrap="word", yscrollcommand=scrollbar.set, font=(KOREAN_FONT, 10))
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)

        for version, summary in VERSION_HISTORY:
            text.insert("end", f"v{version}", ("version",))
            text.insert("end", f" - {summary}\n\n")
        text.tag_config("version", font=(KOREAN_FONT, 10, "bold"))
        text.config(state="disabled")  # 읽기 전용 - 사용자가 실수로 내용을 고칠 일 없게

        tk.Button(win, text="닫기", command=win.destroy).pack(pady=(0, 10))

    def _show_image_processing_help(self):
        """"이미지 처리" 체크박스 옆 "ⓘ" 버튼(사용자 요청: "하일라이트가 없어서 사용자가
        알 수 없어 옆에 버튼 만들어서 팝업으로 안내하고 텍스트는 복사가능하게 해줘, 툴팁
        기능은 유지하고") - 마우스를 올려야만 보이는 툴팁은 그런 안내가 있는지조차 모르면
        찾을 수 없어서, 항상 보이는 버튼으로 같은 내용을 복사 가능한 팝업으로도 제공한다
        (기존 툴팁은 그대로 유지, _IMAGE_PROCESSING_HELP_TEXT를 공유해서 둘이 항상
        같은 내용을 보여줌)."""
        win = tk.Toplevel(self.root)
        win.title("이미지 처리 안내")
        win.geometry("480x420")
        win.transient(self.root)

        btn_row = tk.Frame(win)
        btn_row.pack(side="bottom", fill="x", padx=10, pady=(0, 10))

        text_frame = tk.Frame(win)
        text_frame.pack(fill="both", expand=True, padx=10, pady=10)
        scrollbar = tk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(text_frame, wrap="word", height=14, yscrollcommand=scrollbar.set, font=(KOREAN_FONT, 10))
        text.insert("end", self._IMAGE_PROCESSING_HELP_TEXT)
        text.config(state="disabled")  # 편집은 막되 마우스 드래그+Ctrl+C 선택 복사는 계속 됨
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)

        def copy_all():
            self.root.clipboard_clear()
            self.root.clipboard_append(self._IMAGE_PROCESSING_HELP_TEXT)
            copy_button.config(text="복사됨!")
            self.root.after(1500, lambda: copy_button.config(text="전체 복사"))

        copy_button = tk.Button(btn_row, text="전체 복사", command=copy_all)
        copy_button.pack(side="left")
        tk.Button(btn_row, text="닫기", command=win.destroy).pack(side="right")

    def open_settings_dialog(self, initial_tab: int | None = None):
        """개인/공용/제안서 자료 저장소 MCP 서버 URL, 위키 로그인 계정/비밀번호를
        config.json 파일을 직접 열지 않고 GUI에서 등록/편집(명시적 사용자 요청:
        "윈도우 등록 프로그램에 저장소 편집 기능도 추가해")."""
        win = tk.Toplevel(self.root)
        win.title("설정")
        win.geometry("680x540")
        win.minsize(560, 400)
        win.transient(self.root)

        notebook = ttk.Notebook(win)
        notebook.pack(fill="both", expand=True, padx=10, pady=10)

        # --- 탭 1: Qdrant 저장소 URL ---
        qdrant_tab = tk.Frame(notebook)
        notebook.add(qdrant_tab, text="Qdrant 저장소")

        tk.Label(
            qdrant_tab, text="개인 저장소 URL (mcp_url):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(12, 0))
        personal_entry = tk.Entry(qdrant_tab)
        personal_entry.insert(0, register.CONFIG.get("mcp_url", ""))
        personal_entry.pack(fill="x", padx=10, pady=(2, 10))
        _bind_entry_placeholder(personal_entry, register.SAMPLE_MCP_URL)

        tk.Label(
            qdrant_tab, text="공용 저장소 URL (mcp_url_shared):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        shared_entry = tk.Entry(qdrant_tab)
        shared_entry.insert(0, register.CONFIG.get("mcp_url_shared", ""))
        shared_entry.pack(fill="x", padx=10, pady=(2, 10))
        _bind_entry_placeholder(shared_entry, register.SAMPLE_MCP_URL)

        tk.Label(
            qdrant_tab, text="전략기획실 자료저장소 URL (mcp_url_proposal):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        proposal_entry = tk.Entry(qdrant_tab)
        proposal_entry.insert(0, register.CONFIG.get("mcp_url_proposal", ""))
        proposal_entry.pack(fill="x", padx=10, pady=(2, 10))
        _bind_entry_placeholder(proposal_entry, register.SAMPLE_MCP_URL)

        def save_qdrant_urls():
            # 플레이스홀더가 표시된 상태(사용자가 실제로 입력한 적 없음)면 빈 문자열로
            # 취급해야 예시 텍스트가 실수로 저장되지 않는다(2026-09-06 사용자 요청).
            personal = _entry_real_value(personal_entry)
            shared = _entry_real_value(shared_entry)
            proposal = _entry_real_value(proposal_entry)
            if not personal:
                messagebox.showwarning("입력 필요", "개인 저장소 URL은 비워둘 수 없습니다.", parent=win)
                return
            ok = register.save_mcp_urls(personal, shared, proposal)
            self._log_config_saved("Qdrant 저장소 설정", ok)
            # register.save_mcp_urls()가 register.MCP_URL 등 전역값은 이미 즉시 갱신하지만,
            # 상단 "개인키/공용키/제안서키" 상태 표시줄은 시작할 때 한 번만 확인하고는 자동으로
            # 다시 확인하지 않아서, 저장 직후에는 여전히 예전 상태(또는 "미설정")로 남아있어
            # 마치 재시작해야만 반영되는 것처럼 보였다 - 저장 성공 시 바로 재확인해서 갱신한다.
            self._mark_key_status_checking("개인", "공용", "전략기획실")
            threading.Thread(target=self._check_key_status_on_startup, daemon=True).start()

        tk.Button(qdrant_tab, text="저장", command=save_qdrant_urls).pack(anchor="e", padx=10, pady=(4, 10))

        # --- 탭 2: 위키 문서 등록 로그인 (wiki_upload.py가 mwclient로 직접 로그인할 때 씀) ---
        wiki_tab = tk.Frame(notebook)
        notebook.add(wiki_tab, text="위키(문서등록)")

        wiki_cfg = wiki_upload.get_wiki_config()

        # 실사용 보고(2026-09-06): 위키 사이트 주소(wiki_site_url)를 바꿀 입력칸이 이 화면에
        # 아예 없었음 - 계정/비밀번호만 있고 주소는 config.json을 직접 열어야만 고칠 수
        # 있었음. wiki_path까지 함께 추가.
        tk.Label(
            wiki_tab, text="위키 사이트 주소 (wiki_site_url):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(12, 0))
        wiki_site_entry = tk.Entry(wiki_tab)
        wiki_site_entry.insert(0, wiki_cfg.get("wiki_site_url", ""))
        wiki_site_entry.pack(fill="x", padx=10, pady=(2, 10))

        tk.Label(
            wiki_tab, text="위키 경로 (wiki_path, 보통 그대로 두면 됨):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        wiki_path_entry = tk.Entry(wiki_tab)
        wiki_path_entry.insert(0, wiki_cfg.get("wiki_path", ""))
        wiki_path_entry.pack(fill="x", padx=10, pady=(2, 10))

        tk.Label(
            wiki_tab, text="위키 로그인 계정 (wiki_username):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(8, 0))
        wiki_user_entry = tk.Entry(wiki_tab)
        wiki_user_entry.insert(0, wiki_cfg.get("wiki_username", ""))
        wiki_user_entry.pack(fill="x", padx=10, pady=(2, 10))

        tk.Label(
            wiki_tab, text="위키 로그인 비밀번호 (wiki_password):", anchor="w", font=(KOREAN_FONT, 10),
        ).pack(fill="x", padx=10, pady=(0, 0))
        wiki_pw_row = tk.Frame(wiki_tab)
        wiki_pw_row.pack(fill="x", padx=10, pady=(2, 10))
        wiki_pw_entry = tk.Entry(wiki_pw_row, show="*")
        wiki_pw_entry.insert(0, wiki_cfg.get("wiki_password", ""))
        wiki_pw_entry.pack(side="left", fill="x", expand=True)
        wiki_pw_show_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            wiki_pw_row, text="표시", variable=wiki_pw_show_var,
            command=lambda: wiki_pw_entry.config(show="" if wiki_pw_show_var.get() else "*"),
        ).pack(side="left", padx=(6, 0))

        def save_wiki_login():
            site_url = wiki_site_entry.get().strip()
            if not site_url:
                messagebox.showwarning("입력 필요", "위키 사이트 주소는 비워둘 수 없습니다.", parent=win)
                return
            ok = wiki_upload.save_wiki_credentials(
                wiki_user_entry.get().strip(), wiki_pw_entry.get(),
                site_url=site_url, path=wiki_path_entry.get().strip(),
            )
            self._log_config_saved("위키 설정", ok)

        tk.Button(wiki_tab, text="저장", command=save_wiki_login).pack(anchor="e", padx=10, pady=(4, 10))

        # --- 탭 3: MCP 연동 (Claude 데스크톱 앱의 claude_desktop_config.json) ---
        # 명시적 사용자 요청: "config MCP를 연동하려면 비 개발자가 설정하기 너무 어려워
        # 각각의 모듈로 만들어서 바로 설정값만 입력해서 사용하고 싶어" - raw JSON을 직접
        # 편집하지 않고 서버별 값(URL/계정/키)만 입력하면 mcp_config_helper.py가 올바른
        # command/args/env 구조로 claude_desktop_config.json에 병합해준다.
        mcp_tab_outer = tk.Frame(notebook)
        notebook.add(mcp_tab_outer, text="MCP 연동")

        tk.Label(
            mcp_tab_outer,
            text="사내 MCP 서버 접속 정보를 입력하면 claude_desktop_config.json에 자동으로 반영합니다"
                 " (저장 후 Claude 데스크톱 앱을 재시작해야 적용됨)",
            fg="#c0392b", font=(KOREAN_FONT, 9, "bold"), anchor="w", wraplength=560, justify="left",
        ).pack(fill="x", padx=10, pady=(10, 5))

        # 탭 안 내용이 창보다 길어질 수 있어 자체 스크롤 캔버스로 감싼다.
        mcp_canvas = tk.Canvas(mcp_tab_outer, highlightthickness=0)
        mcp_scrollbar = tk.Scrollbar(mcp_tab_outer, orient="vertical", command=mcp_canvas.yview)
        mcp_canvas.configure(yscrollcommand=mcp_scrollbar.set)
        mcp_scrollbar.pack(side="right", fill="y")
        mcp_canvas.pack(side="left", fill="both", expand=True, padx=(10, 0))
        mcp_tab = tk.Frame(mcp_canvas)
        mcp_canvas_window = mcp_canvas.create_window((0, 0), window=mcp_tab, anchor="nw")
        mcp_tab.bind("<Configure>", lambda e: mcp_canvas.configure(scrollregion=mcp_canvas.bbox("all")))
        mcp_canvas.bind("<Configure>", lambda e: mcp_canvas.itemconfig(mcp_canvas_window, width=e.width))

        self.mcp_cfg_widgets = {}
        for server_key in mcp_config_helper.SERVER_TEMPLATES:
            self._build_mcp_server_section(mcp_tab, server_key)

        tk.Button(win, text="닫기", command=win.destroy).pack(anchor="e", padx=10, pady=(0, 10))

        if initial_tab is not None:
            notebook.select(initial_tab)

    @staticmethod
    def _mcp_status_text(is_saved: bool, has_value: bool, kind: str) -> tuple[str, str]:
        """입력칸에 보이는 값이 실제로 claude_desktop_config.json에 저장된 값인지, 아니면
        자동탐지/기본값이라 아직 저장 전인지 구분해서 보여줄 (문구, 색상)을 만든다.
        명시적 사용자 요청: "(예: '자동탐지됨 - 저장 필요' / '저장됨')를 추가해"."""
        if is_saved:
            return "✓ 저장됨", "#2e7d32"
        if has_value:
            label = "자동탐지됨 - 저장 필요" if kind == "exe" else "기본값 - 저장 필요"
            return label, "#e67e22"
        return "", "#888888"

    def _build_mcp_server_section(self, parent, server_key: str):
        """server_key(mcp_config_helper.SERVER_TEMPLATES의 키) 하나에 대한 입력 폼을 만든다.
        exe로 실행하는 서버(mediawiki/groupware)는 실행 파일 경로 입력칸도 함께 넣고, 흔한
        기본 경로에 있으면 자동으로 채워준다(register.py의 Tesseract/LibreOffice 자동탐지와
        동일한 패턴) - 실행 파일 자체는 이 프로그램이 만들지 않고 이미 설치돼 있다고 가정한다.
        각 입력칸 아래에는 그 값이 이미 저장된 값인지, 자동탐지/기본값이라 아직 저장 전인지
        보여주는 작은 상태 라벨을 붙인다."""
        template = mcp_config_helper.SERVER_TEMPLATES[server_key]
        existing = mcp_config_helper.get_existing_server_config(server_key)
        existing_env = existing.get("env", {})

        box = tk.LabelFrame(parent, text=template["label"])
        box.pack(fill="x", padx=5, pady=(0, 8))

        widgets = {"fields": {}, "field_status": {}}

        if template["kind"] == "exe":
            exe_row = tk.Frame(box)
            exe_row.pack(fill="x", padx=5, pady=(5, 0))
            tk.Label(exe_row, text="실행 파일:", width=14, anchor="w").pack(side="left")
            exe_entry = tk.Entry(exe_row)
            existing_exe = existing.get("command") or ""
            default_exe = existing_exe or mcp_config_helper.find_server_exe(template["exe_candidates"])
            if default_exe:
                exe_entry.insert(0, default_exe)
            exe_entry.pack(side="left", fill="x", expand=True, padx=(5, 5))
            tk.Button(
                exe_row, text="찾아보기...",
                command=lambda e=exe_entry: self._browse_mcp_exe(e),
            ).pack(side="left")
            # 라벨+입력칸+버튼만으로도 한 줄이 창 너비를 넘기기 쉬워, 상태 문구는 같은 줄이
            # 아니라 그 아래 별도 줄에 둔다(같은 줄에 넣었더니 창 오른쪽으로 잘려 보이던 문제).
            exe_status = tk.Label(box, anchor="w", font=(KOREAN_FONT, 8))
            exe_status.pack(fill="x", padx=(19 + 5, 5), pady=(0, 4))
            text, color = self._mcp_status_text(bool(existing_exe), bool(default_exe), "exe")
            exe_status.config(text=text, fg=color)
            widgets["exe_entry"] = exe_entry
            widgets["exe_status"] = exe_status

            # 실행 파일 자체(예: mediawiki-mcp-server)의 최신 버전을 qdrant_rag 저장소
            # manifest.json과 비교해서 업데이트할 수 있는 서버만 이 UI를 보여준다 - groupware처럼
            # "최신 버전"의 출처가 없는 서버는 manifest_key가 없어 자동으로 숨겨짐.
            if template.get("manifest_key"):
                update_row = tk.Frame(box)
                update_row.pack(fill="x", padx=5, pady=(0, 4))
                update_check_btn = tk.Button(
                    update_row, text="업데이트 확인",
                    command=lambda k=server_key: self._check_mcp_server_update(k),
                )
                update_check_btn.pack(side="left")
                update_install_btn = tk.Button(
                    update_row, text="업데이트 설치",
                    command=lambda k=server_key: self._install_mcp_server_update(k),
                    state="disabled",
                )
                update_install_btn.pack(side="left", padx=(6, 0))
                update_status = tk.Label(update_row, anchor="w", font=(KOREAN_FONT, 8))
                update_status.pack(side="left", padx=(6, 0))
                widgets["update_check_btn"] = update_check_btn
                widgets["update_install_btn"] = update_install_btn
                widgets["update_status"] = update_status
                widgets["update_manifest_entry"] = None
        else:
            npx_path = mcp_config_helper.find_npx()
            note = "Node.js/npx 확인됨" if npx_path else "Node.js/npx를 찾을 수 없음 - 설치 필요 (https://nodejs.org)"
            tk.Label(box, text=note, fg="#2e7d32" if npx_path else "#c0392b", anchor="w").pack(
                fill="x", padx=5, pady=(5, 2)
            )

        for env_key, disp_label, is_secret, default_value in template["fields"]:
            row = tk.Frame(box)
            row.pack(fill="x", padx=5, pady=(2, 0))
            tk.Label(row, text=f"{disp_label}:", width=14, anchor="w").pack(side="left")
            entry = tk.Entry(row, show="*" if is_secret else "")
            existing_value = existing_env.get(env_key) or ""
            # 이미 설정된 값이 있으면 그걸 우선하고, 없으면 사내 공통 기본 주소로 미리 채운다
            # (API 키처럼 사람마다 다른 값은 default_value가 빈 문자열이라 그냥 비워둠).
            entry.insert(0, existing_value or default_value)
            entry.pack(side="left", fill="x", expand=True, padx=(5, 5))
            if is_secret:
                show_var = tk.BooleanVar(value=False)
                tk.Checkbutton(
                    row, text="표시", variable=show_var,
                    command=lambda e=entry, v=show_var: e.config(show="" if v.get() else "*"),
                ).pack(side="left")
            widgets["fields"][env_key] = entry

            # 상태 문구도 exe와 동일하게 입력칸 줄이 아니라 그 아래 별도 줄에 둬서 창 너비를
            # 넘기지 않게 한다.
            status_label = tk.Label(box, anchor="w", font=(KOREAN_FONT, 8))
            status_label.pack(fill="x", padx=(19 + 5, 5), pady=(0, 2))
            text, color = self._mcp_status_text(bool(existing_value), bool(existing_value or default_value), "field")
            status_label.config(text=text, fg=color)
            widgets["field_status"][env_key] = status_label

        tk.Button(
            box, text="저장", command=lambda k=server_key: self._save_mcp_server(k),
        ).pack(anchor="e", padx=5, pady=(2, 5))

        self.mcp_cfg_widgets[server_key] = widgets

    def _browse_mcp_exe(self, entry: tk.Entry):
        # macOS 실행 파일은 보통 확장자가 없어 "*.exe" 필터가 의미 없으므로, Windows에서만
        # exe 필터를 앞세우고 macOS/Linux에서는 모든 파일을 기본으로 보여준다.
        if sys.platform == "win32":
            filetypes = [("실행 파일", "*.exe"), ("모든 파일", "*.*")]
        else:
            filetypes = [("모든 파일", "*.*")]
        file = filedialog.askopenfilename(title="MCP 서버 실행 파일 선택", filetypes=filetypes)
        if file:
            entry.delete(0, "end")
            entry.insert(0, file)

    def _save_mcp_server(self, server_key: str):
        template = mcp_config_helper.SERVER_TEMPLATES[server_key]
        widgets = self.mcp_cfg_widgets[server_key]

        field_values = {}
        for env_key, disp_label, _, _ in template["fields"]:
            value = widgets["fields"][env_key].get().strip()
            if not value:
                messagebox.showwarning("입력 필요", f"{disp_label} 값을 입력하세요.", parent=self.root)
                return
            field_values[env_key] = value

        exe_path = None
        if template["kind"] == "exe":
            exe_path = widgets["exe_entry"].get().strip()
            if not exe_path:
                messagebox.showwarning("입력 필요", "실행 파일 경로를 입력하거나 선택하세요.", parent=self.root)
                return
            if not Path(exe_path).exists():
                if not messagebox.askyesno(
                    "파일을 찾을 수 없음",
                    f"지정한 경로에 실행 파일이 없습니다:\n{exe_path}\n\n그래도 이 경로로 저장하시겠습니까?",
                    parent=self.root,
                ):
                    return

        try:
            saved_paths = mcp_config_helper.save_server_config(server_key, field_values, exe_path=exe_path)
        except Exception as e:
            self.log(f"[오류] {template['label']} MCP 설정 저장 실패: {e}")
            return

        # 방금 저장한 값들은 이제 "자동탐지/기본값"이 아니라 "저장된 값"이므로 상태 라벨을 갱신
        for env_key in widgets["field_status"]:
            widgets["field_status"][env_key].config(text="✓ 저장됨", fg="#2e7d32")
        if "exe_status" in widgets:
            widgets["exe_status"].config(text="✓ 저장됨", fg="#2e7d32")

        paths_text = ", ".join(str(p) for p in saved_paths)
        self.log(
            f"[안내] {template['label']} MCP 설정을 저장했습니다 ({len(saved_paths)}개 경로: {paths_text}). "
            "Claude 데스크톱 앱을 재시작해야 적용됩니다."
        )

    def _check_mcp_server_update(self, server_key: str):
        widgets = self.mcp_cfg_widgets[server_key]
        exe_path = widgets["exe_entry"].get().strip()
        widgets["update_check_btn"].config(state="disabled")
        widgets["update_status"].config(text="확인 중...", fg="#888888")
        threading.Thread(target=self._run_check_update, args=(server_key, exe_path), daemon=True).start()

    def _run_check_update(self, server_key: str, exe_path: str):
        result = mcp_config_helper.check_for_server_update(server_key, exe_path)
        self.root.after(0, lambda: self._show_update_check_result(server_key, result))

    def _show_update_check_result(self, server_key: str, result: dict):
        widgets = self.mcp_cfg_widgets[server_key]
        widgets["update_check_btn"].config(state="normal")
        widgets["update_manifest_entry"] = result.get("manifest_entry")
        if not result["ok"]:
            widgets["update_status"].config(text=result["message"], fg="#c0392b")
            widgets["update_install_btn"].config(state="disabled")
            return
        if result["update_available"]:
            widgets["update_status"].config(text=result["message"], fg="#e67e22")
            widgets["update_install_btn"].config(state="normal")
        else:
            widgets["update_status"].config(text=result["message"], fg="#2e7d32")
            widgets["update_install_btn"].config(state="disabled")

    def _install_mcp_server_update(self, server_key: str):
        widgets = self.mcp_cfg_widgets[server_key]
        manifest_entry = widgets.get("update_manifest_entry")
        if not manifest_entry:
            return
        exe_path = widgets["exe_entry"].get().strip()
        if not exe_path:
            messagebox.showwarning("입력 필요", "실행 파일 경로를 먼저 입력하거나 선택하세요.", parent=self.root)
            return
        widgets["update_install_btn"].config(state="disabled")
        widgets["update_check_btn"].config(state="disabled")
        widgets["update_status"].config(text="다운로드 중...", fg="#888888")
        threading.Thread(
            target=self._run_install_update, args=(server_key, manifest_entry, exe_path), daemon=True
        ).start()

    def _run_install_update(self, server_key: str, manifest_entry: dict, exe_path: str):
        try:
            mcp_config_helper.download_server_update(manifest_entry, exe_path)
        except Exception as e:
            # except 블록이 끝나면 e가 지워져 lambda에서 참조하면 NameError. 4.0.3(QA m1): 다운로드 URL 등에 키가
            # 섞일 수 있어 화면(진행 로그·안내 창)에 넘기기 전에 가린다.
            err_msg = register.mask_secrets(e)
            self.root.after(0, lambda: self._show_update_install_result(server_key, False, err_msg))
            return
        self.root.after(0, lambda: self._show_update_install_result(server_key, True, ""))

    def _show_update_install_result(self, server_key: str, success: bool, error: str):
        widgets = self.mcp_cfg_widgets[server_key]
        widgets["update_check_btn"].config(state="normal")
        if success:
            widgets["update_install_btn"].config(state="disabled")
            widgets["update_status"].config(text="✓ 설치 완료 - Claude 재시작 필요", fg="#2e7d32")
            self.log(f"[안내] {mcp_config_helper.SERVER_TEMPLATES[server_key]['label']} 실행 파일을 최신 버전으로 교체했습니다.")
        else:
            widgets["update_install_btn"].config(state="normal")
            widgets["update_status"].config(text="설치 실패", fg="#c0392b")
            self.log(f"[오류] {mcp_config_helper.SERVER_TEMPLATES[server_key]['label']} 업데이트 설치 실패: {error}")

    def log(self, msg: str):
        self.msg_queue.put(msg)

    def poll_queue(self):
        # 이 메서드는 100ms마다 스스로 재예약하는 방식으로 도는데, 안에서 예외가 나서 맨 아래
        # self.root.after(100, self.poll_queue) 줄에 도달 못 하면 재예약이 끊겨서 로그/진행률
        # 표시가 그 순간부터 앱을 재시작할 때까지 영구적으로 멈춘다 (실제로 이런 사례가 있었음 -
        # progress_queue에 dict가 아닌 값이 잘못 들어와 update_progress_display가 예외를 던진
        # 경우). 그래서 본문 전체를 try/finally로 감싸서, 무슨 일이 있어도 재예약만은 반드시
        # 일어나게 한다.
        try:
            try:
                while True:
                    line = self.msg_queue.get_nowait()
                    # 4.0.2(QA m2): self.log()와 stdout(QueueWriter) 어느 쪽으로 들어온 문구든 화면에 넣기 직전에
                    # key= 값을 가린다(예외 메시지·URL에 키가 섞여 들어오는 경로를 한 곳에서 막음).
                    self.listbox.insert("end", register.mask_secrets(line))
                    self.listbox.see("end")
            except queue.Empty:
                pass

            # 진행률은 짧은 시간에 여러 번 들어올 수 있어 마지막 값만 반영
            latest = None
            try:
                while True:
                    latest = self.progress_queue.get_nowait()
            except queue.Empty:
                pass
            if latest is not None:
                try:
                    self.update_progress_display(latest)
                except Exception:
                    pass
        finally:
            self.root.after(100, self.poll_queue)

    def update_progress_display(self, info: dict):
        file_index, file_total = info["file_index"], info["file_total"]
        unit_index, unit_total, unit_label = info["unit_index"], info["unit_total"], info["unit_label"]

        self.file_progress_label.config(text=f"파일 {file_index}/{file_total}")
        self.unit_progress_label.config(text=f"{unit_label} {unit_index}/{unit_total}" if unit_label else "")

        unit_frac = (unit_index / unit_total) if unit_total else 1.0
        overall_frac = ((file_index - 1) + unit_frac) / file_total if file_total else 0.0
        pct = round(min(max(overall_frac, 0.0), 1.0) * 100)
        self.progress_bar["value"] = pct
        self.progress_label.config(text=f"{pct}%")

    def on_drop(self, event):
        # 드롭 콜백 안에서 확인창을 띄우면 끌어온 쪽(탐색기)이 창을 닫을 때까지 멈추므로,
        # 콜백을 먼저 끝내고 등록을 시작한다.
        paths = parse_drop_paths(event.data)
        self.root.after(50, lambda: self.start_registration(paths))
        return event.action

    def browse_files(self):
        files = filedialog.askopenfilenames(title="등록할 파일 선택")
        if files:
            self.start_registration([Path(f) for f in files])

    def browse_folder(self):
        folder = filedialog.askdirectory(title="등록할 폴더 선택")
        if folder:
            self.start_registration([Path(folder)])

    def current_store_flags(self) -> tuple[bool, bool, bool]:
        return self.personal_store_var.get(), self.shared_store_var.get(), self.proposal_store_var.get()

    _STORE_TARGET_LABELS = {"personal": "개인", "shared": "공용", "proposal": "전략기획실"}

    def single_checked_store(self) -> str | None:
        """개인/공용/전략기획실 체크박스 중 정확히 1개만 켜져 있으면 그 이름
        ("personal"/"shared"/"proposal")을 돌려주고, 0개거나 2개 이상이면 None을 돌려준다
        (명시적 사용자 요청: "체크박스는 한개만 되어 있어야 함" - 파일 단위 삭제/키워드
        검색삭제가 어느 저장소를 대상으로 할지 상단 체크박스로 정하기 때문에, 이 기능들을
        쓸 때는 등록용 다중 체크와 달리 정확히 하나만 골라야 한다)."""
        personal, shared, proposal = self.current_store_flags()
        checked = [name for name, v in (("personal", personal), ("shared", shared), ("proposal", proposal)) if v]
        return checked[0] if len(checked) == 1 else None

    def start_registration(self, paths: list[Path]):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        if not paths:
            return
        personal, shared, proposal = self.current_store_flags()
        if not personal and not shared and not proposal:
            self.log("[알림] 저장소를 하나 이상 체크하세요.")
            return
        doc_meta = self._confirm_doc_meta()
        if doc_meta is None:
            return
        self.busy = True
        self.set_status("처리 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        self._registration_start_time = time.time()
        self._registration_running = True
        self._record_doc_meta_use(doc_meta)
        self._registration_stop_event.clear()
        self.stop_registration_button.config(state="normal")
        self._tick_elapsed_time()
        # tkinter 변수는 메인 스레드에서 읽고, 백그라운드 스레드에는 순수 값만 넘긴다
        process_images = self.process_images_var.get()
        threading.Thread(
            target=self.run_registration,
            args=(paths, process_images, personal, shared, proposal, doc_meta), daemon=True,
        ).start()

    def stop_registration(self):
        """상단 파일등록 영역의 "중지" 버튼(사용자 요청) - register.py의
        register_targets가 파일 단위로 이 이벤트를 확인해서, 현재 처리 중인 파일은 끝까지
        마치고 다음 파일 시작 전에 중단한다(즉시 중단은 아님 - 네트워크 저장 중간에 끊으면
        일부만 저장되는 문제가 생길 수 있어 파일 경계에서만 멈추게 함)."""
        if not self._registration_running:
            return
        self._registration_stop_event.set()
        self.stop_registration_button.config(state="disabled")
        self.log("[알림] 중지 요청됨 - 현재 처리 중인 파일을 마치는 대로 중단합니다.")

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        seconds = int(seconds)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}시간 {minutes}분 {seconds}초"
        if minutes:
            return f"{minutes}분 {seconds}초"
        return f"{seconds}초"

    def _tick_elapsed_time(self):
        """등록 진행 중 1초마다 스스로 재예약하며 경과 시간을 갱신한다. 등록이 끝나면
        (run_registration의 finally에서 self._registration_running = False로 바뀜) 다음
        틱에서 스스로 멈추고, 그 순간의 최종 값을 "완료:"로 표시한 채 남겨둔다(사용자
        요청: "등록된 자료 총 처리 시간 표시해줘")."""
        elapsed = time.time() - self._registration_start_time
        if self._registration_running:
            self.elapsed_time_label.config(text=f"처리 시간: {self._format_elapsed(elapsed)}")
            self.root.after(1000, self._tick_elapsed_time)
        else:
            self.elapsed_time_label.config(text=f"처리 시간(완료): {self._format_elapsed(elapsed)}")

    def run_registration(
        self, paths: list[Path], process_images: bool, personal: bool, shared: bool, proposal: bool,
        doc_meta: dict | None = None,
    ):
        register.PROCESS_IMAGES = process_images
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            self.log(f"이미지 처리: {'켜짐' if process_images else '꺼짐 (텍스트만 등록)'}")
            asyncio.run(
                register.main(
                    paths, progress_callback=self.progress_queue.put,
                    personal=personal, shared=shared, proposal=proposal,
                    stop_event=self._registration_stop_event, doc_meta=doc_meta,
                )
            )
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
            app_logger.exception("파일등록 실패(세션 설정 등 파일 루프 바깥 단계)")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self._registration_running = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))
            self.root.after(0, lambda: self.stop_registration_button.config(state="disabled"))

    def _paste_from_clipboard(self, widget):
        try:
            content = self.root.clipboard_get()
        except tk.TclError:
            return
        widget.insert(tk.INSERT, content)

    def start_pasted_registration(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        text = self.paste_text.get("1.0", "end").strip()
        if not text:
            self.log("[알림] 등록할 텍스트가 비어 있습니다.")
            return
        personal, shared, proposal = self.current_store_flags()
        if not personal and not shared and not proposal:
            self.log("[알림] 저장소를 하나 이상 체크하세요.")
            return
        title = self.paste_title_entry.get().strip()
        if not title:
            # 제목 없이 등록하면 "(직접 입력) 붙여넣은 시각" 형식으로 자동 생성되어, 나중에
            # 검색/삭제할 때 이게 무슨 내용인지 알아보기 어렵다 - 실수로 빈 채로 등록하는 것을
            # 막기 위해 확인창을 띄운다.
            proceed = messagebox.askyesno(
                "제목 없음",
                "제목을 입력하지 않으면 붙여넣은 시각으로 제목이 자동 생성됩니다\n"
                "(나중에 검색·삭제할 때 내용을 알아보기 어려울 수 있습니다).\n\n"
                "제목 없이 계속 등록하시겠습니까?",
            )
            if not proceed:
                return
        doc_meta = self._confirm_doc_meta()
        if doc_meta is None:
            return
        self.busy = True
        self.set_status("처리 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        self._record_doc_meta_use(doc_meta)
        threading.Thread(
            target=self.run_pasted_registration,
            args=(title, text, personal, shared, proposal, doc_meta), daemon=True,
        ).start()

    def run_pasted_registration(
        self, title: str, text: str, personal: bool, shared: bool, proposal: bool,
        doc_meta: dict | None = None,
    ):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            asyncio.run(
                register.register_pasted_text(
                    title, text, progress_callback=self.progress_queue.put,
                    personal=personal, shared=shared, proposal=proposal, doc_meta=doc_meta,
                )
            )
            self.root.after(0, lambda: self.paste_text.delete("1.0", "end"))
            self.root.after(0, lambda: self.paste_title_entry.delete(0, "end"))
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    def browse_delete_source(self):
        # 등록 때 파일 선택/드래그로 넘어가는 경로 형식(str(Path(...)))과 맞춰서
        # 여기서 고른 파일도 register.py가 저장한 source 값과 그대로 일치하게 한다.
        file = filedialog.askopenfilename(title="삭제할 파일 선택 (등록할 때와 같은 파일)")
        if file:
            self.delete_source_entry.delete(0, "end")
            self.delete_source_entry.insert(0, str(Path(file)))

    def start_delete(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        source = self.delete_source_entry.get().strip()
        if not source:
            self.log("[알림] 삭제할 파일을 선택하거나 경로를 입력하세요.")
            return
        target = self.single_checked_store()
        if target is None:
            self.log("[알림] 상단 개인/공용/전략기획실 체크박스 중 정확히 하나만 체크하세요.")
            return
        label = self._STORE_TARGET_LABELS[target]
        if not messagebox.askyesno(
            "삭제 확인",
            f"다음 파일에서 등록된 모든 내용(텍스트+이미지)을 {label} 저장소에서 삭제합니다.\n"
            "이 작업은 되돌릴 수 없습니다.\n\n" + source,
        ):
            return
        self.busy = True
        self.set_status("삭제 중")
        threading.Thread(target=self.run_delete, args=(source, target), daemon=True).start()

    def run_delete(self, source: str, target: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            if target == "personal":
                asyncio.run(register.delete_mine_by_source(source))
            elif target == "shared":
                asyncio.run(register.delete_by_source(source))
            else:
                asyncio.run(register.delete_proposal_by_source(source))
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    def start_search(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        query = self.search_entry.get().strip()
        if not query:
            self.log("[알림] 검색어를 입력하세요.")
            return
        target = self.single_checked_store()
        if target is None:
            self.log("[알림] 상단 개인/공용/전략기획실 체크박스 중 정확히 하나만 체크하세요.")
            return
        self.busy = True
        self.set_status("검색 중")
        threading.Thread(target=self.run_search, args=(query, target), daemon=True).start()

    def run_search(self, query: str, target: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            if target == "personal":
                results = asyncio.run(register.search_my_qdrant(query))
            elif target == "shared":
                results = asyncio.run(register.search_qdrant(query))
            else:
                results = asyncio.run(register.search_proposal_qdrant(query))
            self.search_target = target
            self.root.after(0, lambda: self.populate_search_results(results))
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    def populate_search_results(self, results: list[dict]):
        self.search_results = results
        self.search_listbox.delete(0, "end")
        label = self._STORE_TARGET_LABELS.get(self.search_target, "?")
        if not results:
            self.log(f"[알림] {label} 저장소 검색 결과가 없습니다.")
            return
        for r in results:
            meta = r.get("metadata", {})
            title = meta.get("title") or meta.get("source") or "(제목 없음)"
            if meta.get("type") == "image":
                loc = f" [이미지 p{meta.get('page')}-{meta.get('image_index')}]"
            elif meta.get("chunk_index") is not None:
                loc = f" [청크 {meta.get('chunk_index')}]"
            else:
                loc = ""
            snippet = (r.get("content") or "").replace("\n", " ").strip()[:60]
            self.search_listbox.insert("end", f"{title}{loc} — {snippet}")
        self.log(f"{label} 저장소 검색 결과 {len(results)}건 (목록에서 선택 후 '선택 항목 삭제')")

    def start_delete_selected(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        indices = self.search_listbox.curselection()
        if not indices:
            self.log("[알림] 삭제할 항목을 목록에서 선택하세요.")
            return
        selected = [self.search_results[i] for i in indices]
        label = self._STORE_TARGET_LABELS.get(self.search_target, "?")
        preview = "\n".join(
            f"- {r['metadata'].get('title') or r['metadata'].get('source') or '(제목 없음)'}" for r in selected[:10]
        )
        if len(selected) > 10:
            preview += f"\n... 외 {len(selected) - 10}건"
        if not messagebox.askyesno(
            "삭제 확인",
            f"{label} 저장소에서 선택한 {len(selected)}개 항목을 삭제합니다.\n"
            "이 작업은 되돌릴 수 없습니다.\n\n" + preview,
        ):
            return
        self.busy = True
        self.set_status("삭제 중")
        threading.Thread(target=self.run_delete_selected, args=(selected, self.search_target), daemon=True).start()

    def run_delete_selected(self, selected: list[dict], target: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            asyncio.run(self._delete_selected(selected, target))
            self.root.after(0, lambda: self.search_listbox.delete(0, "end"))
            self.search_results = []
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    @staticmethod
    async def _delete_selected(selected: list[dict], target: str) -> int:
        total = 0
        for item in selected:
            meta = item.get("metadata", {})
            if target == "personal":
                total += await register.delete_mine_by_metadata(meta)
            elif target == "shared":
                total += await register.delete_by_metadata(meta)
            else:
                total += await register.delete_proposal_by_metadata(meta)
        print(f"선택 삭제 완료: 총 {total}개 항목 삭제")
        return total

    def open_my_storage_popup(self):
        """명시적 사용자 요청("사용자 등록 윈도우 프로그램에서 내 개인 저장소만 보고
        싶어") - register.list_mine_qdrant()를 호출해 내 개인 저장소에 등록된 파일을
        소스별로(텍스트 청크 수/이미지 수/제목) 트리 형태로 보여준다. qdrant_mcp_gui.py의
        관리자 현황 팝업(Toplevel + Treeview + 백그라운드 스레드 + root.after(0, ...))과
        같은 패턴 - Tkinter는 스레드 세이프하지 않으므로 조회는 백그라운드에서, 위젯 갱신은
        반드시 메인 스레드에서."""
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return

        win = tk.Toplevel(self.root)
        win.title("내 개인 저장소")
        win.geometry("640x420")

        status_var = tk.StringVar(value="불러오는 중...")
        tk.Label(win, textvariable=status_var, fg="#555555").pack(anchor="w", padx=10, pady=(8, 0))

        tree_row = tk.Frame(win)
        tree_row.pack(fill="both", expand=True, padx=10, pady=8)
        tree_scroll = tk.Scrollbar(tree_row, orient="vertical")
        tree_scroll.pack(side="right", fill="y")
        tree = ttk.Treeview(
            tree_row, columns=("title", "text_chunks", "images"), show="tree headings",
            yscrollcommand=tree_scroll.set,
        )
        tree.heading("#0", text="파일(source)")
        tree.column("#0", width=280, anchor="w")
        tree.heading("title", text="제목")
        tree.column("title", width=160, anchor="w")
        tree.heading("text_chunks", text="텍스트 청크")
        tree.column("text_chunks", width=90, anchor="center")
        tree.heading("images", text="이미지")
        tree.column("images", width=70, anchor="center")
        tree.pack(side="left", fill="both", expand=True)
        tree_scroll.config(command=tree.yview)

        def fetch():
            try:
                data = asyncio.run(register.list_mine_qdrant())
                error = None
            except Exception as e:
                data, error = None, register.describe_exception(e)

            def apply():
                if error:
                    status_var.set(f"조회 실패: {error}")
                    return
                sources = data.get("sources") or []
                if not sources:
                    status_var.set(f"개인 저장소({data.get('collection') or '?'})에 등록된 파일이 없습니다.")
                    return
                for s in sources:
                    tree.insert(
                        "", "end", text=s.get("source", "?"),
                        values=(s.get("title") or "", s.get("text_chunks", 0), s.get("images", 0)),
                    )
                total_chunks = sum(s.get("text_chunks", 0) for s in sources)
                total_images = sum(s.get("images", 0) for s in sources)
                status_var.set(
                    f"개인 저장소({data.get('collection')}) - 파일 {len(sources)}개, "
                    f"텍스트 청크 {total_chunks}개, 이미지 {total_images}개"
                )

            self.root.after(0, apply)

        threading.Thread(target=fetch, daemon=True).start()

    def open_self_service_key_dialog(self):
        """명시적 사용자 요청("qdrant 벡터 등록 프로그램에서 개인저장소 인증키를 발급하는
        기능 추가" - 여러 차례 설계 검토 끝에 "버튼위치는 상단 툴바에 배치, 팝업하나에
        발급/재발급 구현"으로 확정) - 그룹웨어 ID/PW를 입력받아 register.py의
        issue_self_service_key()/regenerate_self_service_key()를 호출한다. 성공하면
        받은 키로 개인 저장소 URL을 조립해 화면에 표시(복사 가능)하고 config.json의
        mcp_url에 자동 저장 - 관리자가 미리 키를 만들어 배포하지 않아도 이 화면 하나로
        최초 접속까지 끝난다. 이미 발급된 사용자가 "발급"을 눌러 기존 키를 돌려받은 경우도
        같은 방식으로 표시·저장·상태 재확인한다."""
        win = tk.Toplevel(self.root)
        win.title("개인인증키 발급/재발급")
        win.geometry("460x320")
        # 4.0.2(QA m3): 저장 실패 사유 등 상태 문구가 길면 고정 크기 창에서 아래 버튼이 잘렸다 -
        # 문구는 말줄임(_shorten_text)하고, 창 크기 조절을 허용하며, 필요하면 높이를 자동으로 늘린다.
        win.resizable(True, True)
        win.minsize(460, 320)

        def fit_height():
            win.update_idletasks()
            need = win.winfo_reqheight()
            if win.winfo_height() < need:
                win.geometry(f"{win.winfo_width()}x{need}")

        def set_status(text: str):
            status_var.set(_shorten_text(register.mask_secrets(text), 220))
            fit_height()

        tk.Label(
            win, text="그룹웨어 ID/PW를 입력하세요", font=(KOREAN_FONT, 10, "bold"),
        ).pack(anchor="w", padx=12, pady=(12, 2))
        tk.Label(
            win,
            text="이미 발급받았다면 \"발급\"을 누르면 기존 키(URL)를 다시 보여주고 저장합니다.\n"
                 "\"재발급\"은 키를 바꿔야 할 때(유출 등)만 누르세요(기존 키 즉시 무효화).",
            fg="#666666", justify="left", wraplength=430,
        ).pack(anchor="w", padx=12, pady=(0, 8))

        form = tk.Frame(win)
        form.pack(fill="x", padx=12)
        tk.Label(form, text="ID:", width=6, anchor="w").grid(row=0, column=0, sticky="w", pady=3)
        id_entry = tk.Entry(form)
        id_entry.grid(row=0, column=1, sticky="ew", pady=3)
        tk.Label(form, text="PW:", width=6, anchor="w").grid(row=1, column=0, sticky="w", pady=3)
        pw_entry = tk.Entry(form, show="*")
        pw_entry.grid(row=1, column=1, sticky="ew", pady=3)
        form.columnconfigure(1, weight=1)

        show_pw_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            win, text="비밀번호 표시", variable=show_pw_var,
            command=lambda: pw_entry.config(show="" if show_pw_var.get() else "*"),
        ).pack(anchor="w", padx=12)

        status_var = tk.StringVar(value="")
        tk.Label(win, textvariable=status_var, fg="#555555", wraplength=430, justify="left").pack(
            anchor="w", padx=12, pady=(8, 4)
        )

        result_row = tk.Frame(win)
        result_row.pack(fill="x", padx=12, pady=(0, 8))
        result_entry = tk.Entry(result_row, state="readonly")
        result_entry.pack(side="left", fill="x", expand=True)

        # 4.0.3(QA m6): 예전엔 누를 때마다 상태 문구 뒤에 " (복사됨)"이 계속 덧붙었다 - 한 번만 붙이고 잠시 뒤 원래
        # 문구로 되돌린다(그 사이 상태 문구가 바뀌었으면 건드리지 않음).
        copied_suffix = " (복사됨)"
        copy_restore = {"after_id": None}

        def copy_result():
            self.root.clipboard_clear()
            self.root.clipboard_append(result_entry.get())
            if copy_restore["after_id"] is not None:
                try:
                    win.after_cancel(copy_restore["after_id"])
                except tk.TclError:
                    pass
            current = status_var.get()
            base = current[:-len(copied_suffix)] if current.endswith(copied_suffix) else current
            status_var.set(base + copied_suffix)

            def restore():
                copy_restore["after_id"] = None
                try:
                    if status_var.get() == base + copied_suffix:
                        status_var.set(base)
                except tk.TclError:
                    pass  # 창이 이미 닫힘

            try:
                copy_restore["after_id"] = win.after(2000, restore)
            except tk.TclError:
                copy_restore["after_id"] = None

        copy_button = tk.Button(result_row, text="복사", command=copy_result, state="disabled")
        copy_button.pack(side="left", padx=(6, 0))

        _REASON_MESSAGES = {
            "invalid_credentials": "ID 또는 비밀번호가 올바르지 않습니다(퇴사자는 발급 대상이 아닙니다).",
            "already_registered": "이미 발급된 사용자입니다. 키를 잃어버리셨다면 \"재발급\"을 눌러주세요.",
            "key_inactive": "이미 발급된 키가 비활성(사용 중지) 상태입니다. 관리자에게 문의하세요"
                            "(재발급해도 비활성 상태는 풀리지 않습니다).",
            "not_registered": "아직 발급받은 적이 없습니다. 먼저 \"발급\"을 눌러주세요.",
            "key_collision": "일시적인 오류입니다. 다시 시도해주세요.",
            "invalid_request": "입력값을 확인해주세요.",
            "rate_limited": "시도 횟수가 많아 잠시 제한되었습니다. 5분 뒤 다시 시도해주세요.",
            "db_error": "서버 DB 연결에 실패했습니다. 잠시 후 다시 시도해주세요.",
            "network_error": "서버에 연결할 수 없습니다.",
            "server_error": "서버 오류가 발생했습니다.",
        }

        def run_action(action_fn, label: str):
            empl_id = id_entry.get().strip()
            password = pw_entry.get()
            if not empl_id or not password:
                set_status("ID와 비밀번호를 모두 입력하세요.")
                return
            issue_button.config(state="disabled")
            regen_button.config(state="disabled")
            copy_button.config(state="disabled")
            set_status(f"{label} 처리 중...")

            def worker():
                try:
                    result = action_fn(empl_id, password)
                except Exception as e:
                    result = {"ok": False, "reason": "network_error", "detail": register.describe_exception(e)}

                def show_and_save_url(rag_key: str) -> tuple[bool, str]:
                    """신규발급/재발급 성공과 기존 키 표시가 공유하는 처리 - 전체 URL을 입력란에
                    표시(복사 가능)하고 config.json의 mcp_url에 자동 저장한 뒤 상단 "개인키" 상태를
                    재확인한다. 저장에 실패해도 URL은 입력란에 그대로 남아 복사할 수 있다.
                    반환값: (파일 저장 성공 여부, 실패 시 사유 문구). URL(키 포함)은 로그에 남기지 않는다."""
                    url = register.build_personal_mcp_url(rag_key)
                    result_entry.config(state="normal")
                    result_entry.delete(0, "end")
                    result_entry.insert(0, url)
                    result_entry.config(state="readonly")
                    copy_button.config(state="normal")
                    saved_ok = register.save_mcp_urls(url, register.MCP_URL_SHARED, register.MCP_URL_PROPOSAL)
                    if saved_ok:
                        fail_note = ""
                    elif register.CONFIG_READ_FAILED:
                        fail_note = "config.json을 읽지 못한 상태라 파일에는 저장 안 됨"
                    else:
                        # 4.0.2(QA m3): 저장 실패 사유(OS 오류 문구, 경로 포함)가 길면 창 버튼이 잘렸다 -
                        # 화면에는 줄여서 보여주고 전체 사유는 app.log에만 남긴다.
                        app_logger.warning("개인인증키 URL 설정 저장 실패: %s",
                                           register.mask_secrets(register.CONFIG_LAST_WRITE_ERROR))
                        fail_note = "config.json 저장 실패: %s" % _shorten_text(
                            register.mask_secrets(register.CONFIG_LAST_WRITE_ERROR), 80)
                    # 사용자 요청: "키 발급이 정상적으로 완료되면 새로고침해서 접속해" -
                    # register.save_mcp_urls()가 register.MCP_URL 전역값은 즉시 갱신하지만,
                    # 상단 "개인키" 상태 표시줄은 시작할 때 한 번만 확인하고는 자동으로 다시
                    # 확인하지 않아서 발급 직후에도 예전 상태로 남아있었다 - Qdrant 저장소
                    # 탭 저장 때와 동일하게, 키를 받으면 바로 재확인해서 갱신한다.
                    self._mark_key_status_checking("개인")
                    threading.Thread(target=self._check_key_status_on_startup, daemon=True).start()
                    return saved_ok, fail_note

                def apply():
                    issue_button.config(state="normal")
                    regen_button.config(state="normal")
                    if (not result.get("ok") and result.get("reason") == "already_registered"
                            and result.get("rag_key")):
                        # 이미 발급된 사용자 - 신서버는 본인 인증 후 기존 키를 함께 돌려준다.
                        # 사용자 결정: 신규발급·재발급 성공 때와 똑같이 전체 URL을 표시하고
                        # config.json에 자동 저장한 뒤 상단 키 상태를 재확인한다(키 자체는 불변).
                        user_name = result.get("user_name", "")
                        saved_ok, fail_note = show_and_save_url(result["rag_key"])
                        if saved_ok:
                            set_status(
                                f"{user_name}님, 이미 발급된 키입니다. 아래 URL이 설정에 저장되었습니다"
                                "(키는 바뀌지 않았습니다)."
                            )
                        else:
                            set_status(
                                f"{user_name}님, 이미 발급된 키입니다(키는 바뀌지 않았습니다). "
                                f"이번 실행에만 적용됩니다({fail_note}) - 아래 URL을 복사해 두세요."
                            )
                        self.log(f"[개인인증키] 기존 키 확인 - {user_name}"
                                 + ("" if saved_ok else " (설정 파일 저장 실패)"))
                    elif result.get("ok") and result.get("rag_key"):
                        user_name = result.get("user_name", "")
                        saved_ok, fail_note = show_and_save_url(result["rag_key"])
                        if saved_ok:
                            saved_note = "개인 저장소 URL이 저장되었습니다."
                        else:
                            saved_note = f"이번 실행에만 적용됩니다({fail_note})."
                        set_status(f"{user_name}님, {label} 완료 - {saved_note}")
                        self.log(f"[개인인증키] {label} 완료 - {user_name}")
                    else:
                        # 버그 수정 - 실패 시 status_var만 바뀌고 app.log/운영로그 어디에도
                        # 안 남아서, 실사용 중 "서버 오류" 원인(HTTP 상태코드 등 detail)을
                        # 재현 없이는 알아낼 방법이 없었다(2026-09-29 실사용 보고로 발견).
                        reason = result.get("reason", "unknown_error")
                        detail = result.get("detail")
                        if detail:
                            detail = register.mask_secrets(detail)
                        message = _REASON_MESSAGES.get(reason, f"실패: {reason}")
                        if detail:
                            message += f" ({detail})"
                        set_status(message)
                        app_logger.warning(
                            "개인인증키 %s 실패 - empl_id=%s reason=%s detail=%s",
                            label, empl_id, reason, detail,
                        )
                        self.log(f"[개인인증키] {label} 실패 - {reason}" + (f" ({detail})" if detail else ""))

                self.root.after(0, apply)

            threading.Thread(target=worker, daemon=True).start()

        btn_row = tk.Frame(win)
        btn_row.pack(fill="x", padx=12, pady=(4, 12))
        issue_button = tk.Button(
            btn_row, text="발급", command=lambda: run_action(register.issue_self_service_key, "발급"),
        )
        issue_button.pack(side="left")
        regen_button = tk.Button(
            btn_row, text="재발급(키 분실 시)", fg="#a33",
            command=lambda: run_action(register.regenerate_self_service_key, "재발급"),
        )
        regen_button.pack(side="left", padx=(8, 0))

    # --- 위키 문서 등록 ---

    def on_wiki_drop(self, event):
        self.start_wiki_upload(parse_drop_paths(event.data))

    def browse_wiki_files(self):
        files = filedialog.askopenfilenames(title="위키에 올릴 파일 선택")
        if files:
            self.start_wiki_upload([Path(f) for f in files])

    def browse_wiki_folder(self):
        folder = filedialog.askdirectory(title="위키에 올릴 폴더 선택")
        if folder:
            self.start_wiki_upload([Path(folder)])

    def choose_wiki_category(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        self.busy = True
        self.set_status("분류 조회 중")
        threading.Thread(target=self.run_fetch_wiki_categories, daemon=True).start()

    def run_fetch_wiki_categories(self):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        cats = None
        try:
            site = wiki_upload.get_wiki_site()
            cats = wiki_upload.list_wiki_categories(site)
        except Exception as e:
            self.log(f"[오류] 위키 분류 목록 조회 실패: {e}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))
        if cats is not None:
            self.root.after(0, lambda: self.show_wiki_category_picker(cats))

    def show_wiki_category_picker(self, categories: list[str]):
        win = tk.Toplevel(self.root)
        win.title("위키 분류 선택")
        win.geometry("300x400")
        tk.Label(win, text="목록에서 분류를 선택하세요 (더블클릭으로도 선택)").pack(anchor="w", padx=10, pady=(10, 5))

        frame = tk.Frame(win)
        frame.pack(fill="both", expand=True, padx=10)
        scrollbar = tk.Scrollbar(frame)
        scrollbar.pack(side="right", fill="y")
        listbox = tk.Listbox(frame, yscrollcommand=scrollbar.set)
        for c in categories:
            listbox.insert("end", c)
        listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=listbox.yview)

        def on_select():
            sel = listbox.curselection()
            if sel:
                self.wiki_category_var.set(listbox.get(sel[0]))
                win.destroy()

        tk.Button(win, text="선택", command=on_select).pack(pady=10)
        listbox.bind("<Double-Button-1>", lambda e: on_select())

    def type_wiki_category(self):
        value = simpledialog.askstring(
            "분류 입력", "적용할 분류명을 입력하세요:", initialvalue=self.wiki_category_var.get(), parent=self.root,
        )
        if value is not None and value.strip():
            self.wiki_category_var.set(value.strip())

    def start_wiki_upload(self, paths: list[Path]):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        if not paths:
            return
        self.busy = True
        self.set_status("위키 업로드 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        category = self.wiki_category_var.get().strip()
        upload_attachment = self.wiki_attach_var.get()
        threading.Thread(
            target=self.run_wiki_upload, args=(paths, category, upload_attachment), daemon=True
        ).start()

    def run_wiki_upload(self, paths: list[Path], category: str, upload_attachment: bool):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            wiki_upload.upload_paths_to_wiki(
                paths, category, progress_callback=self.progress_queue.put, upload_attachment=upload_attachment
            )
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))

    # --- URL 목록으로 위키 등록 ---

    def start_site_upload(self):
        if self.busy:
            self.log("[알림] 이미 처리 중입니다. 완료 후 다시 시도하세요.")
            return
        text = self.site_text.get("1.0", "end").strip()
        if not text:
            self.log("[알림] 제목/URL을 붙여넣으세요.")
            return
        self.busy = True
        self.set_status("URL 위키 업로드 중")
        self.progress_bar["value"] = 0
        self.progress_label.config(text="0%")
        self.file_progress_label.config(text="파일 -/-")
        self.unit_progress_label.config(text="")
        category = self.site_category_var.get().strip()
        threading.Thread(target=self.run_site_upload, args=(text, category), daemon=True).start()

    def run_site_upload(self, text: str, category: str):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.msg_queue)
        sys.stdout = writer
        sys.stderr = writer
        try:
            wiki_upload.upload_sites_to_wiki(text, category, progress_callback=self.progress_queue.put)
        except Exception as e:
            self.log(f"[오류] {register.describe_exception(e)}")
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            self.busy = False
            self.root.after(0, lambda: self.status_label.config(text="● 대기 중", fg="#555555"))


_single_instance_mutex = None  # 프로세스가 살아있는 동안 뮤텍스 핸들이 계속 참조돼야 하므로 전역에 보관


def _acquire_single_instance_lock() -> bool:
    """이미 실행 중인 인스턴스가 있으면 False, 없으면(=이 프로세스가 최초) True.
    Windows 전용(네임드 뮤텍스) - 다른 OS는 검사 없이 항상 True(실사용 보고 대상이
    Windows exe라 우선 Windows만 처리; macOS는 필요해지면 별도 방식 검토).

    2026-09-06 실사용 보고: exe를 더블클릭했는데 여러 개가 뜬다는 문제 - 이 프로그램에
    "이미 실행 중이면 막기" 장치가 아예 없어서, 창이 뜨기 전 잠깐 사이에 다시 더블클릭하면
    그대로 두 번째 프로세스가 시작되고 있었다. 프로세스 시작 시점에 이름 있는 뮤텍스를
    선점해서, 이미 있으면 안내만 하고 조용히 종료하도록 함."""
    if sys.platform != "win32":
        return True
    import ctypes
    global _single_instance_mutex
    ERROR_ALREADY_EXISTS = 183
    _single_instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "UtinfoVDR_SingleInstance_Mutex")
    return ctypes.windll.kernel32.GetLastError() != ERROR_ALREADY_EXISTS


def main():
    app_logger.info(
        "==== 시작: v%s, platform=%s, frozen=%s, exe=%s ====",
        APP_VERSION, sys.platform, getattr(sys, "frozen", False), sys.executable,
    )
    if not _acquire_single_instance_lock():
        app_logger.info("이미 다른 인스턴스가 실행 중 - 안내 후 종료")
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                "이미 실행 중입니다. 실행 중인 창을 확인해주세요.",
                "유티정보 벡터 등록 프로그램",
                0x40,  # MB_ICONINFORMATION
            )
        return
    root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()
    # Tkinter는 버튼 클릭 등 이벤트 콜백에서 발생한 예외를 기본적으로 그냥 stderr에 찍고
    # 넘어가는데, 이 앱은 console=False라 sys.stderr가 devnull이라 그 예외가 완전히
    # 조용히 사라진다 - app.log에는 남도록 재정의(2026-09-06, 원인 불명 실패가 반복
    # 보고돼 이런 "조용히 사라지는" 경로들을 최대한 없애기 위해 추가).
    root.report_callback_exception = lambda exc, val, tb: app_logger.error(
        "Tkinter 콜백에서 예외 발생", exc_info=(exc, val, tb)
    )
    App(root)
    root.mainloop()
    app_logger.info("==== 정상 종료 ====")


if __name__ == "__main__":
    main()
