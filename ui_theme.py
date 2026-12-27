r"""
4.2.0: "밝은 카드형" 화면 스타일(순수 tkinter/ttk + Canvas, 추가 의존성 없음).

추가 라이브러리(customtkinter 등)를 쓰지 않은 이유: tkinterdnd2(드래그 앤 드롭)는 tk 위젯에 붙고, 한글 IME 입력·
PyInstaller 번들·macOS 동작이 이미 검증된 기존 tk/ttk 위젯을 그대로 써야 기능 회귀 위험이 없다. 색·글꼴·여백은
옵션 DB(option_add)·ttk.Style·이름 있는 글꼴(TkDefaultFont 등)로 바꾸고, 둥근 카드·그라데이션 머리말·송수신
애니메이션만 Canvas로 그린다.

- 크기는 화면 배율(DPI)에 맞춰 px()로 환산한다(Tk가 DPI를 인식하는 환경에서 125%/150%일 때 잘리지 않게).
- macOS(Aqua)의 tk.Button은 배경색을 무시하고 기본 단추 모양으로 그려진다 - 기능은 같고 색만 다르다.
- TransferView는 메인 스레드에서만 그린다. 애니메이션 타이머(after)는 작업 중에만 돌고 stop()에서 취소한다.
"""
from __future__ import annotations

import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

# --- 색 ---
# 4.2.0: 유티정보 홈페이지(utinfo.co.kr) CSS 팔레트. 흰 글자 대비(WCAG): #5678ff 3.8:1, #534ee1 5.9:1, #4141b6 7.9:1,
# #31379e 9.7:1 - 그래서 흰 글자가 올라가는 단추·단계 표시는 #534ee1 이상 진한 색을 쓰고, #5678ff(주색)는 진행 막대·
# 흐름 점·테두리처럼 글자가 없는 곳에 쓴다. 머리말 그라데이션은 제목·로고가 있는 왼쪽을 진한 남보라로 둔다.
BRAND = "#5678ff"          # --primary
BRAND_DEEP = "#31379e"     # --primary-accent
BRAND_MUTED = "#534ee1"    # --primary-muted
PAGE_BG = "#f3f4ff"
CARD_BG = "#ffffff"
CARD_BORDER = "#e6e8ea"
CARD_SHADOW = "#e8eaf6"
TEXT = "#1e2124"
SUBTEXT = "#6d7882"
ACCENT = BRAND_MUTED       # 흰 글자를 얹는 주요 단추·글자 강조
ACCENT_HOVER = "#4141b6"
ACCENT_SOFT = "#ebedff"    # --primary-subtle
PURPLE = BRAND_DEEP        # 위키(남보라)
DANGER = "#d64338"
DANGER_SOFT = "#fbeceb"
SUCCESS = "#16a34a"
WARNING = "#d97706"
SUCCESS_SOFT = "#e8f6ee"  # 4.7.0: 상태 박스 연한 배경(개념 추출)
WARNING_SOFT = "#fdf3e6"
NEUTRAL_SOFT = "#f4f5f6"
NEUTRAL_BTN = "#f4f5f6"
NEUTRAL_BTN_HOVER = "#e6e8ea"
FIELD_BORDER = "#d4dae6"
GRADIENT = (BRAND_DEEP, BRAND)

STATUS_COLORS = {"waiting": "#9aa3ad", "running": BRAND_MUTED, "done": SUCCESS, "failed": DANGER, "skipped": WARNING,
                 # 4.2.0 업로드 중지: 일부만 저장(주황) / 중지됐지만 저장 없음·시작 안 함(회색 계열)
                 "partial": WARNING, "stopped_empty": SUBTEXT, "not_started": "#9aa3ad"}

_SCALE = 1.0


def px(value: float) -> int:
    """96dpi 기준 픽셀을 현재 화면 배율로 환산."""
    return int(round(value * _SCALE))


def apply_theme(root: tk.Misc, korean_font: str) -> float:
    """창 전체 기본 스타일. 위젯을 만들기 전에 한 번 호출한다. 화면 배율(1.0=100%)을 돌려준다."""
    global _SCALE
    try:
        _SCALE = max(root.winfo_fpixels("1i") / 96.0, 1.0)
    except tk.TclError:
        _SCALE = 1.0
    for name, size, weight in (("TkDefaultFont", 10, "normal"), ("TkTextFont", 10, "normal"),
                               ("TkMenuFont", 10, "normal"), ("TkHeadingFont", 10, "bold"),
                               ("TkTooltipFont", 9, "normal"), ("TkCaptionFont", 11, "bold")):
        try:
            tkfont.nametofont(name).configure(family=korean_font, size=size, weight=weight)
        except tk.TclError:
            pass
    opt = root.option_add
    opt("*Background", CARD_BG)
    opt("*Foreground", TEXT)
    opt("*Toplevel.Background", CARD_BG)
    opt("*selectBackground", ACCENT)
    opt("*selectForeground", "white")
    opt("*Button.relief", "flat")
    opt("*Button.borderWidth", 0)
    opt("*Button.background", NEUTRAL_BTN)
    opt("*Button.activeBackground", NEUTRAL_BTN_HOVER)
    opt("*Button.highlightThickness", 0)
    opt("*Button.padX", 10)
    opt("*Button.padY", 3)
    opt("*Button.cursor", "hand2")
    opt("*Button.disabledForeground", "#a0a8b5")
    for cls in ("Entry", "Text", "Listbox"):
        opt(f"*{cls}.relief", "flat")
        opt(f"*{cls}.borderWidth", 0)
        opt(f"*{cls}.highlightThickness", 1)
        opt(f"*{cls}.highlightBackground", FIELD_BORDER)
        opt(f"*{cls}.highlightColor", ACCENT)
    opt("*Entry.insertBackground", TEXT)
    opt("*Checkbutton.activeBackground", CARD_BG)
    opt("*Checkbutton.selectColor", CARD_BG)
    opt("*Checkbutton.highlightThickness", 0)
    opt("*LabelFrame.foreground", TEXT)
    opt("*Scrollbar.relief", "flat")
    opt("*Menu.relief", "flat")
    opt("*Menu.activeBackground", ACCENT_SOFT)
    opt("*Menu.activeForeground", TEXT)
    try:
        root.configure(background=PAGE_BG)
    except tk.TclError:
        pass

    style = ttk.Style(root)
    if sys.platform != "darwin" and "clam" in style.theme_names():
        style.theme_use("clam")
    style.configure(".", font=(korean_font, 10))
    style.configure("TCombobox", fieldbackground=CARD_BG, background=NEUTRAL_BTN, bordercolor=FIELD_BORDER,
                    lightcolor=CARD_BG, darkcolor=CARD_BG, arrowcolor=ACCENT, padding=px(3))
    style.map("TCombobox", bordercolor=[("focus", ACCENT)], fieldbackground=[("readonly", CARD_BG)])
    style.configure("Accent.Horizontal.TProgressbar", troughcolor=ACCENT_SOFT, background=BRAND,
                    bordercolor=ACCENT_SOFT, lightcolor=BRAND, darkcolor=BRAND, thickness=px(10))
    style.configure("TNotebook", background=CARD_BG, borderwidth=0)
    style.configure("TNotebook.Tab", padding=(px(12), px(5)))
    style.map("TNotebook.Tab", background=[("selected", CARD_BG)], foreground=[("selected", ACCENT)])
    style.configure("Treeview", rowheight=px(22), fieldbackground=CARD_BG, background=CARD_BG,
                    bordercolor=FIELD_BORDER)
    style.configure("Treeview.Heading", background=NEUTRAL_BTN, relief="flat")
    style.configure("TPanedwindow", background=PAGE_BG)
    return _SCALE


def wheel_steps(delta: int) -> int:
    """<MouseWheel> delta를 스크롤 단위로. Windows는 120의 배수, macOS(매직마우스/트랙패드)는 ±1~수십."""
    if sys.platform == "darwin":
        return -delta
    return int(-1 * (delta / 120))


def style_button(button: tk.Button, kind: str = "secondary") -> tk.Button:
    """주요(primary, 파랑)·위험(danger, 빨강 글자)·보조(secondary) 단추 색과 마우스 올림 효과."""
    colors = {
        "primary": (ACCENT, ACCENT_HOVER, "white"),
        "danger": (DANGER_SOFT, "#f9d4d4", DANGER),
        "secondary": (NEUTRAL_BTN, NEUTRAL_BTN_HOVER, TEXT),
        "ghost": (CARD_BG, ACCENT_SOFT, ACCENT),
    }[kind]
    base, hover, fg = colors
    if sys.platform == "darwin" and kind == "primary":
        fg = ACCENT  # Aqua 단추는 배경색을 무시해서 흰 글자가 안 보인다
    button.config(bg=base, activebackground=hover, fg=fg, activeforeground=fg)
    if kind == "primary":
        button.config(font=(tkfont.nametofont("TkDefaultFont").actual("family"), 10, "bold"),
                      padx=px(14), pady=px(5))

    def on_enter(_e):
        if str(button.cget("state")) != "disabled":
            button.config(bg=hover)

    def on_leave(_e):
        button.config(bg=base)

    button.bind("<Enter>", on_enter, add="+")
    button.bind("<Leave>", on_leave, add="+")
    return button


def make_button(parent, text: str, command=None, kind: str = "secondary", **kw) -> tk.Button:
    return style_button(tk.Button(parent, text=text, command=command, **kw), kind)


class RoundedCard(tk.Canvas):
    """둥근 모서리 카드. body(Frame)에 내용을 넣으면 카드 높이가 내용에 맞춰 바뀐다.
    title이 있으면 맨 위에 번호 배지 + 제목 줄을 둔다."""

    def __init__(self, parent, title: str = "", step: str = "", accent: str = ACCENT, subtitle: str = "",
                 radius: int = 12, pad: int = 14, bg: str = PAGE_BG, fill: bool = False):
        """fill=True: 카드가 받은 높이에 내용(body)을 맞춘다(창이 작으면 body 안의 배치 우선순위대로 줄어듦).
        기본(False)은 반대로 카드 높이가 내용에 맞춰 바뀐다."""
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, height=px(40))
        self._fill = fill
        self._radius = px(radius)
        self._pad = px(pad)
        self._accent = accent
        self.body = tk.Frame(self, bg=CARD_BG)
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        if title:
            head = tk.Frame(self.body, bg=CARD_BG)
            head.pack(fill="x", pady=(0, px(6)))
            if step:
                tk.Label(head, text=step, bg=accent, fg="white", font=(family, 9, "bold"), padx=px(7),
                         pady=0).pack(side="left", padx=(0, px(8)))
            self.title_label = tk.Label(head, text=title, bg=CARD_BG, fg=accent if accent == DANGER else TEXT,
                                        font=(family, 11, "bold"))
            self.title_label.pack(side="left")
            if subtitle:
                tk.Label(head, text=subtitle, bg=CARD_BG, fg=SUBTEXT).pack(side="left", padx=(px(8), 0))
            self.head = head
        self._win = self.create_window(self._pad, self._pad, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body)
        self.bind("<Configure>", self._on_resize)

    def chrome_height(self) -> int:
        """카드 테두리·안쪽 여백 높이(내용 높이에 더하면 카드 전체 높이)."""
        return 2 * self._pad + px(3)

    def _on_body(self, event):
        if self._fill:
            self._draw()
            return
        want = event.height + 2 * self._pad + px(3)
        if abs(int(float(self.cget("height"))) - want) > 1:
            self.configure(height=want)
        self._draw()

    def _on_resize(self, event):
        self.itemconfigure(self._win, width=max(event.width - 2 * self._pad, 10))
        if self._fill:
            self.itemconfigure(self._win, height=max(event.height - self.chrome_height(), 1))
        self._draw()

    def _draw(self):
        self.delete("card")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4 or h < 4:
            return
        r = self._radius
        self._round_rect(2, 3, w - 1, h - 1, r, fill=CARD_SHADOW, outline="")
        self._round_rect(1, 1, w - 2, h - 3, r, fill=CARD_BG, outline=CARD_BORDER)
        self.tag_lower("card")

    def _round_rect(self, x0, y0, x1, y1, r, **kw):
        points = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
                  x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return self.create_polygon(points, smooth=True, tags="card", **kw)


class FlowFrame(tk.Frame):
    """4.10.0: 위젯을 왼쪽부터 가로로 놓고, 폭이 모자라면 다음 줄로 넘기는 틀(상단 상태 줄용).

    pack/grid에는 줄바꿈이 없어 place로 놓고 틀의 높이를 직접 정한다. 줄 나눔은 각 위젯이 요청하는 크기로 계산하므로 화면
    배율·글꼴이 달라도 겹치지 않는다. wrap=True인 라벨은 한 줄보다 길면 틀 폭에 맞춰 글자를 줄바꿈한다. 위젯이 보이는지는
    show()/hide()로 바꾼다(순서는 add() 순서 그대로). 글자가 빈 라벨은 자리를 차지하지 않는다."""

    FALLBACK_WIDTH = 600  # 아직 화면에 놓이지 않아 폭을 모를 때

    def __init__(self, parent, gap_x: int = 12, gap_y: int = 1, **kw):
        super().__init__(parent, **kw)
        self._gap_x, self._gap_y = gap_x, gap_y
        self._items: list[tuple[tk.Widget, bool]] = []
        self._hidden: set[tk.Widget] = set()
        self._placed: dict[tk.Widget, tuple[int, int]] = {}
        self._height = 0
        self._job = None
        self.bind("<Configure>", self._schedule)

    def add(self, widget, wrap: bool = False, visible: bool = True):
        self._items.append((widget, wrap))
        # 글자가 바뀌어 요청 크기가 달라지면 place가 위젯 크기를 바꾸고 <Configure>가 온다 - 그때 다시 나눈다
        widget.bind("<Configure>", self._schedule, add="+")
        self._hidden.add(widget)
        if visible:
            self.show(widget)

    def show(self, widget):
        if widget in self._hidden:
            self._hidden.discard(widget)
            widget.place(x=0, y=0)
            self._placed[widget] = (0, 0)
        self._schedule()

    def hide(self, widget):
        if widget not in self._hidden:
            self._hidden.add(widget)
            self._placed.pop(widget, None)
            widget.place_forget()
        self._schedule()

    def visible_widgets(self) -> list:
        return [w for w, _wrap in self._items if w not in self._hidden]

    def _schedule(self, _event=None):
        if self._job is None:
            self._job = self.after_idle(self._layout)

    def destroy(self):
        if self._job is not None:
            self.after_cancel(self._job)
        self._job = "closed"  # 없어지는 동안 온 <Configure>가 다시 예약하지 않게
        super().destroy()

    def _layout(self):
        self._job = None
        width = self.winfo_width()
        if width <= 1:
            width = self.FALLBACK_WIDTH
        rows, row, x = [], [], 0
        for widget, wrap in self._items:
            if widget in self._hidden:
                continue
            if wrap and int(str(widget.cget("wraplength"))) != max(width - 8, 50):
                widget.config(wraplength=max(width - 8, 50))
            empty = isinstance(widget, tk.Label) and not widget.cget("text")
            w, h = (0, 0) if empty else (widget.winfo_reqwidth(), widget.winfo_reqheight())
            if row and x + w > width:
                rows.append(row)
                row, x = [], 0
            row.append((widget, x, h))
            x += w + self._gap_x if w else 0
        if row:
            rows.append(row)
        y = 0
        for row in rows:
            row_h = max(h for _w, _x, h in row)
            for widget, wx, h in row:
                pos = (wx, y + (row_h - h) // 2)
                if self._placed.get(widget) != pos:
                    self._placed[widget] = pos
                    widget.place(x=pos[0], y=pos[1])
            y += row_h + self._gap_y
        height = max(y - self._gap_y, 1)
        if height != self._height:
            self._height = height
            self.configure(height=height)


class GradientHeader(tk.Canvas):
    """파랑 -> 보라 그라데이션 머리말. 제목/부제는 캔버스 글자, 단추는 add_button()으로 오른쪽부터 붙인다."""

    def __init__(self, parent, title: str, subtitle: str, height: int = 62, logo: "tk.PhotoImage | None" = None):
        super().__init__(parent, height=px(height), highlightthickness=0, bd=0, bg=GRADIENT[0])
        self._title, self._subtitle = title, subtitle
        self._buttons: list[tk.Widget] = []
        self._logo = logo  # 참조 유지(지역 변수만 있으면 그림이 사라짐)
        self.bind("<Configure>", lambda e: self._draw())

    def add_button(self, text: str, command, kind: str = "header") -> tk.Button:
        b = tk.Button(self, text=text, command=command, bg="#ffffff", fg=ACCENT, activebackground=ACCENT_SOFT,
                      activeforeground=ACCENT, relief="flat", bd=0, padx=px(10), pady=px(3), cursor="hand2")
        self._buttons.append(b)
        self._draw()
        return b

    @staticmethod
    def _mix(a: str, b: str, t: float) -> str:
        ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
        br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
        return "#%02x%02x%02x" % (round(ar + (br - ar) * t), round(ag + (bg - ag) * t), round(ab + (bb - ab) * t))

    def _draw(self):
        self.delete("all")
        w, h = max(self.winfo_width(), 2), max(self.winfo_height(), 2)
        steps = 64
        for i in range(steps):
            x0 = int(w * i / steps)
            x1 = int(w * (i + 1) / steps) + 1
            self.create_rectangle(x0, 0, x1, h, outline="", fill=self._mix(GRADIENT[0], GRADIENT[1], i / (steps - 1)))
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        x = w - px(14)
        for b in self._buttons:
            self.create_window(x, h // 2, window=b, anchor="e")
            x -= b.winfo_reqwidth() + px(8)
        text_x = px(18)
        if self._logo is not None:
            self.create_image(px(16), h // 2, image=self._logo, anchor="w")
            text_x = px(16) + self._logo.width() + px(18)
            self.create_line(text_x - px(9), h // 2 - px(15), text_x - px(9), h // 2 + px(15), fill="#8f9cff")
        # 창이 좁으면(작은 화면·큰 배율) 제목/부제가 단추 밑으로 들어가지 않게 남는 폭에 맞춰 줄임(…)
        room = x - text_x - px(4)
        title_font = tkfont.Font(family=family, size=15, weight="bold")
        sub_font = tkfont.Font(family=family, size=9)
        self.create_text(text_x, h // 2 - px(9), text=_fit_text(self._title, title_font, room), anchor="w",
                         fill="white", font=title_font)
        self.create_text(text_x, h // 2 + px(13), text=_fit_text(self._subtitle, sub_font, room), anchor="w",
                         fill="white", font=sub_font)
        self._fonts = (title_font, sub_font)  # 참조 유지


def _fit_text(text: str, font: "tkfont.Font", width: int) -> str:
    """text가 width(픽셀)를 넘으면 뒤를 잘라 '…'를 붙인다. 공간이 거의 없으면 빈 문자열."""
    if width <= 0:
        return ""
    if font.measure(text) <= width:
        return text
    for cut in range(len(text) - 1, 0, -1):
        candidate = text[:cut].rstrip() + "…"
        if font.measure(candidate) <= width:
            return candidate
    return ""


def load_logo(path, height_px: int, master=None):
    """로고 PNG(투명 배경, 고해상도)를 height_px 높이로 줄여 PhotoImage로. Pillow가 없거나 실패하면 None
    (로고 없이 제목만 표시). SVG는 런타임에 다루지 않는다(tools/make_logo_png.py로 미리 만든 PNG).
    master: 그림을 쓸 창(같은 Tk 인터프리터에 만들어야 함 - 없으면 Tk 기본 루트)."""
    try:
        from PIL import Image, ImageTk
        img = Image.open(path).convert("RGBA")
        width = max(int(round(img.width * height_px / img.height)), 1)
        return ImageTk.PhotoImage(img.resize((width, height_px), Image.LANCZOS), master=master)
    except Exception:
        return None


class TransferView(tk.Canvas):
    """PC -> 저장소 데이터 흐름 애니메이션 + 단계 표시. state(dict)를 받아 다시 그린다.

    state: {"active": bool, "direction": "up"|"down", "color": str, "stages": [..], "stage": int,
            "target": "개인·공용" 등, "target_lines": [저장소 이름, ...](있으면 target 대신 아이콘 아래에 한 줄씩),
            "caption": str, "idle_text": str, "result": None|"success"|...}
    """

    TICK_MS = 50

    def __init__(self, parent, height: int = 100):
        super().__init__(parent, height=px(height), bg=CARD_BG, highlightthickness=0, bd=0)
        self._base_height = px(height)
        self._label_font = None
        self._state = {"active": False, "stages": [], "stage": -1, "caption": "", "target": "저장소",
                       "target_lines": [],
                       "direction": "up", "color": ACCENT, "idle_text": "", "result": None}
        self._phase = 0.0
        self._after_id = None
        self.bind("<Configure>", lambda e: self.redraw())

    def set_state(self, **state):
        self._state.update(state)
        # 저장소 이름이 여러 줄이면 아이콘 아래에 다 들어가도록 요청 높이를 늘린다
        lines = self._target_lines()
        want = self._base_height
        if len(lines) > 1:
            want = max(want, self._full_height(lines))
        if int(float(self.cget("height"))) != want:
            self.configure(height=want)
        if self._state["active"]:
            self._start()
        else:
            self.stop()
        self.redraw()

    def _start(self):
        if self._after_id is None:
            self._after_id = self.after(self.TICK_MS, self._tick)

    def stop(self):
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def destroy(self):
        self.stop()
        super().destroy()

    @property
    def animating(self) -> bool:
        return self._after_id is not None

    def _tick(self):
        self._after_id = None
        if not self._state["active"]:
            return
        try:
            if not self.winfo_exists():
                return
            self._phase = (self._phase + 0.035) % 1.0
            self._draw_packets()
            self._after_id = self.after(self.TICK_MS, self._tick)
        except tk.TclError:
            self._after_id = None

    # 이 높이보다 작게 눌리면(작은 화면에서 아래 목록·로그를 우선 보여 줄 때) PC/저장소 그림 없이 간단히 그린다
    COMPACT_BELOW = 84

    MIN_PATH_Y = 45  # 아이콘 위쪽이 단계 표시와 겹치지 않는 최소 경로 높이

    def _target_lines(self) -> list[str]:
        return list(self._state.get("target_lines") or []) or [self._state.get("target") or "저장소"]

    def _label_size(self, lines: list[str], weight: str = "normal") -> tuple[int, int]:
        """저장소 이름 묶음의 (폭, 높이) 픽셀 - 글꼴(OS·배율)에 따라 실제로 잰다."""
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        font = tkfont.Font(root=self, family=family, size=8, weight=weight)
        return max(font.measure(line) for line in lines), font.metrics("linespace") * len(lines)

    def _compact_lines(self, h: int) -> list[str]:
        """간단히 그릴 때: 높이가 모자라면 한 줄로 합친다."""
        lines = self._target_lines()
        if len(lines) > 1 and self._label_size(lines, "bold")[1] > h:
            return [" · ".join(lines)]
        return lines

    def _full_height(self, lines: list[str]) -> int:
        """PC/저장소 그림과 저장소 이름이 다 들어가는 최소 높이."""
        return px(self.MIN_PATH_Y) + px(16) + self._label_size(lines)[1] + px(2)

    def _compact(self) -> bool:
        limit = px(self.COMPACT_BELOW)
        lines = self._target_lines()
        if len(lines) > 1:
            limit = max(limit, self._full_height(lines))
        return 1 < self.winfo_height() < limit

    def _geometry(self):
        if self._compact():
            w, h = max(self.winfo_width(), 200), max(self.winfo_height(), 2)
            return w, h, px(14), w - px(14), max(min(px(36), h - px(8)), px(26))
        w, h = max(self.winfo_width(), 200), max(self.winfo_height(), 60)
        label_w, label_h = self._label_size(self._target_lines())
        # 긴 저장소 이름이 오른쪽에서, 여러 줄이 아래에서 잘리지 않게 아이콘 위치를 당긴다
        left_x, right_x = px(48), w - max(px(56), label_w // 2 + px(6))
        path_y = max(min(h // 2 + px(6), h - px(16) - label_h - px(2)), px(self.MIN_PATH_Y))
        return w, h, left_x, right_x, path_y

    def _path_ends(self, left_x, right_x):
        if self._compact():
            h = max(self.winfo_height(), 2)
            label_w = self._label_size(self._compact_lines(h), "bold")[0]
            return left_x + px(40), max(right_x - max(px(64), label_w + px(8)), left_x + px(60))
        return left_x + px(34), right_x - px(32)

    def redraw(self):
        self.delete("all")
        st = self._state
        w, h, left_x, right_x, path_y = self._geometry()
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        active = st["active"]
        compact = self._compact()
        icon_color = BRAND if active else "#a7b0bb"
        if compact:
            # 간단히: 양 끝은 글자만("내 PC" / 저장소 이름)
            self.create_text(left_x, path_y, text="내 PC", fill=icon_color, font=(family, 8, "bold"), anchor="w")
            lines = self._compact_lines(h)
            half = self._label_size(lines, "bold")[1] // 2
            self.create_text(right_x, max(min(path_y, h - half), half), text="\n".join(lines), fill=icon_color,
                             font=(family, 8, "bold"), anchor="e", justify="right", tags="target")
        if not compact:
            # 내 PC(모니터)
            self.create_rectangle(left_x - px(22), path_y - px(20), left_x + px(22), path_y + px(10),
                                  outline=icon_color, width=2, fill=ACCENT_SOFT if active else NEUTRAL_BTN)
            self.create_line(left_x, path_y + px(10), left_x, path_y + px(16), fill=icon_color, width=2)
            self.create_line(left_x - px(10), path_y + px(17), left_x + px(10), path_y + px(17), fill=icon_color, width=2)
            self.create_text(left_x, path_y + px(29), text="내 PC", fill=SUBTEXT, font=(family, 8))
            # 저장소(원통)
            rx = right_x
            top, bottom = path_y - px(20), path_y + px(14)
            fill = ACCENT_SOFT if active else NEUTRAL_BTN
            stroke = BRAND_DEEP if active else "#a7b0bb"
            self.create_rectangle(rx - px(20), top + px(5), rx + px(20), bottom - px(5), fill=fill, outline="")
            self.create_line(rx - px(20), top + px(5), rx - px(20), bottom - px(5), fill=stroke, width=2)
            self.create_line(rx + px(20), top + px(5), rx + px(20), bottom - px(5), fill=stroke, width=2)
            self.create_oval(rx - px(20), bottom - px(10), rx + px(20), bottom, fill=fill, outline=stroke, width=2)
            self.create_oval(rx - px(20), top, rx + px(20), top + px(10), fill=fill, outline=stroke, width=2)
            self.create_text(rx, path_y + px(16), text="\n".join(self._target_lines()), fill=SUBTEXT,
                             font=(family, 8), anchor="n", justify="center", tags="target")
        # 경로
        x0, x1 = self._path_ends(left_x, right_x)
        self.create_line(x0, path_y, x1, path_y, fill=FIELD_BORDER, width=px(3), dash=(px(6), px(5)), tags="path")
        # 단계
        stages = st.get("stages") or []
        if stages:
            n = len(stages)
            span = (x1 - x0)
            y = px(14)
            for i, name in enumerate(stages):
                cx = x0 + span * (i + 0.5) / n
                current = st.get("stage", -1)
                if st.get("result") == "failed" and i == max(current, 0):
                    color, txt_color = DANGER, "white"
                elif i < current or (i == current and i == n - 1 and not active):
                    color, txt_color = SUCCESS, "white"
                elif i == current:
                    color, txt_color = ACCENT, "white"
                else:
                    color, txt_color = "#e6e8ea", SUBTEXT
                label = f"{i + 1}. {name}"
                tw = tkfont.Font(family=family, size=8, weight="bold").measure(label) + px(16)
                self._pill(cx - tw / 2, y - px(9), cx + tw / 2, y + px(9), color)
                self.create_text(cx, y, text=label, fill=txt_color, font=(family, 8, "bold"))
                if i < n - 1:
                    nx = x0 + span * (i + 1.5) / n
                    ntw = tkfont.Font(family=family, size=8, weight="bold").measure(f"{i + 2}. {stages[i + 1]}") + px(16)
                    ax0, ax1 = cx + tw / 2 + px(4), nx - ntw / 2 - px(4)
                    if ax1 - ax0 > px(8):
                        self.create_line(ax0, y, ax1, y, fill=FIELD_BORDER, arrow="last", width=1)
        caption = st.get("caption") if active or st.get("result") else st.get("idle_text")
        if caption and (not compact or h >= path_y + px(20)):
            center = (x0 + x1) / 2
            room = x1 - x0
            if not compact:  # 저장소 이름과 겹치지 않는 폭까지만
                room = min(room, 2 * (right_x - self._label_size(self._target_lines())[0] / 2 - px(6) - center))
            self.create_text(center, path_y + (px(16) if compact else px(22)), text=caption,
                             fill=TEXT if active else SUBTEXT, font=(family, 9), width=max(room, 50))
        self._draw_packets()

    def _pill(self, x0, y0, x1, y1, color):
        r = (y1 - y0) / 2
        self.create_oval(x0, y0, x0 + 2 * r, y1, fill=color, outline=color)
        self.create_oval(x1 - 2 * r, y0, x1, y1, fill=color, outline=color)
        self.create_rectangle(x0 + r, y0, x1 - r, y1, fill=color, outline=color)

    def _draw_packets(self):
        self.delete("packet")
        st = self._state
        if not st["active"]:
            return
        _w, _h, left_x, right_x, path_y = self._geometry()
        x0, x1 = self._path_ends(left_x, right_x)
        count = 4
        r = px(5)
        for i in range(count):
            t = (self._phase + i / count) % 1.0
            if st.get("direction") == "down":
                t = 1.0 - t
            x = x0 + (x1 - x0) * t
            # 양 끝에서 작아졌다 커지게(흐르는 느낌)
            size = r * (0.55 + 0.45 * min(t, 1 - t) * 2)
            self.create_oval(x - size, path_y - size, x + size, path_y + size, fill=st.get("color") or ACCENT,
                             outline="", tags="packet")
