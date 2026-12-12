r"""
4.2.0: "도움말 > VS Code의 Claude에 RAG 저장소 연결하기" 안내 창의 설명용 그림(PNG)을 만든다.

- 실제 화면 캡처가 아니라 Pillow로 그린 단순 도식이다(제품 로고·실제 화면을 복제하지 않음). 단계 번호(빨간 원)와
  강조 테두리만 넣고, 그림 속 주소의 키는 항상 `****`로 가린다(실제 서버 주소도 넣지 않음).
- 그림마다 아래쪽에 "설명용 그림 - 실제 화면과 다를 수 있습니다"를 적는다.
- 한글 글꼴은 OS별 기본 글꼴(Windows 맑은 고딕, macOS Apple SD Gothic Neo, Linux 나눔고딕)을 찾고, 없으면 중단한다
  (깨진 그림을 만들지 않기 위해 기본 비트맵 글꼴로 대체하지 않음).

실행(저장소 루트에서): py -3.13 tools\make_help_images.py      -> help_images\*.png 덮어씀
결과 PNG는 저장소에 커밋하고, 빌드 때 qdrant_register_gui.spec이 _internal\help_images\로 함께 넣는다.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "help_images"

WIDTH = 720
BG = "#ffffff"
FRAME = "#9aa3ad"
TITLE_BAR = "#e9edf1"
TEXT = "#222222"
SUB = "#666666"
ACCENT = "#d64338"       # 단계 번호·강조 테두리
SOFT = "#f4f6f8"
BLUE = "#534ee1"
GREEN = "#1e8e3e"
DARK = "#1f1f1f"         # 편집기/터미널 배경(어두운 테마 느낌만)
DARK_TEXT = "#e6e6e6"
NOTE = "설명용 그림 - 실제 화면과 다를 수 있습니다"
MASKED_URL = "https://(서버 주소)/mcp?key=****"

_FONT_CANDIDATES = {
    "regular": [
        r"C:\Windows\Fonts\malgun.ttf",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    ],
    "bold": [
        r"C:\Windows\Fonts\malgunbd.ttf",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    ],
    "mono": [
        r"C:\Windows\Fonts\consola.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ],
}


def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_CANDIDATES[kind]:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    raise SystemExit(f"{kind} 글꼴을 찾지 못했습니다: {_FONT_CANDIDATES[kind]}")


F = {}


def _load_fonts():
    F.update({
        "title": _font("bold", 17), "h": _font("bold", 15), "t": _font("regular", 14),
        "s": _font("regular", 12), "b": _font("bold", 14), "badge": _font("bold", 15),
        "mono": _font("mono", 13), "mono_k": _font("regular", 13),
    })


def new_canvas(height: int):
    img = Image.new("RGB", (WIDTH, height), BG)
    return img, ImageDraw.Draw(img)


def window(d: ImageDraw.ImageDraw, box, title: str, dark: bool = False):
    x0, y0, x1, y1 = box
    d.rounded_rectangle(box, radius=8, fill=DARK if dark else BG, outline=FRAME, width=2)
    d.rounded_rectangle((x0, y0, x1, y0 + 30), radius=8, fill=TITLE_BAR, outline=FRAME, width=2)
    d.rectangle((x0 + 2, y0 + 20, x1 - 2, y0 + 30), fill=TITLE_BAR)
    d.line((x0, y0 + 30, x1, y0 + 30), fill=FRAME, width=2)
    for i, color in enumerate(("#c8ccd1", "#c8ccd1", "#c8ccd1")):  # 단순 원 3개(특정 OS 모양 아님)
        cx = x0 + 16 + i * 16
        d.ellipse((cx - 5, y0 + 10, cx + 5, y0 + 20), fill=color)
    d.text((x0 + 70, y0 + 6), title, font=F["s"], fill=SUB)


def badge(d: ImageDraw.ImageDraw, x: int, y: int, number: int):
    r = 13
    d.ellipse((x - r, y - r, x + r, y + r), fill=ACCENT)
    d.text((x, y), str(number), font=F["badge"], fill="white", anchor="mm")


def highlight(d: ImageDraw.ImageDraw, box, pad: int = 4):
    x0, y0, x1, y1 = box
    d.rounded_rectangle((x0 - pad, y0 - pad, x1 + pad, y1 + pad), radius=6, outline=ACCENT, width=3)


def button(d, box, text, primary=False):
    d.rounded_rectangle(box, radius=6, fill=BLUE if primary else SOFT, outline=BLUE if primary else FRAME, width=1)
    x0, y0, x1, y1 = box
    d.text(((x0 + x1) // 2, (y0 + y1) // 2), text, font=F["b"] if primary else F["t"],
           fill="white" if primary else TEXT, anchor="mm")


def footer(d: ImageDraw.ImageDraw, img: Image.Image):
    d.text((WIDTH - 12, img.height - 10), NOTE, font=F["s"], fill="#999999", anchor="rd")


def save(img: Image.Image, name: str):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    img.save(path, "PNG", optimize=True)
    print("저장:", path)


def _vscode_frame(d, height, title="VS Code"):
    window(d, (10, 10, WIDTH - 10, height), title)
    # 메뉴 줄
    d.rectangle((12, 42, WIDTH - 12, 66), fill="#f0f2f4")
    x = 22
    menus = ["파일", "편집", "선택", "보기", "이동", "실행", "터미널", "도움말"]
    pos = {}
    for m in menus:
        d.text((x, 46), m, font=F["s"], fill=TEXT)
        w = d.textlength(m, font=F["s"])
        pos[m] = (x, 46, x + w, 62)
        x += w + 18
    return pos


# --- 방법 A (기본): VS Code 터미널에 명령 붙여넣기 ---
def img_a1():
    img, d = new_canvas(400)
    pos = _vscode_frame(d, 370)
    tx0, ty0, tx1, ty1 = pos["터미널"]
    highlight(d, (tx0, ty0, tx1, ty1), pad=3)
    # 드롭다운
    dd = (int(tx0) - 4, 68, int(tx0) + 200, 138)
    d.rounded_rectangle(dd, radius=4, fill=BG, outline=FRAME)
    d.text((dd[0] + 12, 76), "새 터미널", font=F["t"], fill=TEXT)
    d.text((dd[0] + 96, 78), "Ctrl+Shift+`", font=F["s"], fill=SUB)
    highlight(d, (dd[0] + 6, 74, dd[2] - 6, 96), pad=1)
    badge(d, dd[2] + 20, 85, 1)
    d.text((dd[0] + 12, 106), "작업 실행...", font=F["t"], fill=SUB)
    # 편집 영역(빈 칸)
    d.text((40, 150), "(편집기 영역)", font=F["s"], fill="#aaaaaa")
    # 터미널 패널
    panel = (12, 190, WIDTH - 12, 368)
    d.rectangle(panel, fill=DARK)
    d.text((24, 198), "터미널", font=F["b"], fill=DARK_TEXT)
    d.line((24, 220, WIDTH - 24, 220), fill="#444444")
    d.text((24, 232), "PS C:\\Users\\user>", font=F["mono"], fill=DARK_TEXT)
    cmd1 = "claude mcp add --transport http --scope user"
    cmd2 = "  utinfo-rag-personal \"" + MASKED_URL + "\""
    d.text((24, 254), cmd1, font=F["mono"], fill="#ffd866")
    d.text((24, 274), cmd2, font=F["mono_k"], fill="#ffd866")
    highlight(d, (20, 252, WIDTH - 40, 294), pad=2)
    badge(d, WIDTH - 28, 272, 2)
    d.text((24, 306), "← 프로그램의 [명령 복사] 후 마우스 오른쪽 클릭(또는 Ctrl+V)으로 붙여넣기", font=F["s"], fill="#ff9e9e")
    d.text((24, 330), "Enter", font=F["b"], fill=DARK_TEXT)
    highlight(d, (22, 328, 70, 348), pad=2)
    badge(d, 92, 338, 3)
    d.text((110, 330), "→ 추가되었다는 (영어) 안내가 나오면 성공", font=F["s"], fill=DARK_TEXT)
    footer(d, img)
    save(img, "connect_a1_terminal.png")


# --- 방법 B-1 (확인 필요): claude.ai 설정 > 커넥터 > 사용자 지정 커넥터 추가 ---
def img_b1():
    img, d = new_canvas(400)
    window(d, (10, 10, WIDTH - 10, 370), "웹 브라우저 - claude.ai (확인 필요)")
    # 왼쪽: 설정 메뉴
    d.rectangle((12, 42, 200, 368), fill=SOFT)
    d.text((28, 54), "설정", font=F["title"], fill=TEXT)
    items = ["일반", "계정", "개인정보", "결제", "커넥터", "기타"]
    for i, name in enumerate(items):
        y = 92 + i * 36
        d.text((36, y), name, font=F["t"], fill=TEXT)
        if name == "커넥터":
            d.text((36 + d.textlength(name, font=F["t"]) + 6, y + 1), "(Connectors)", font=F["s"], fill=SUB)
            highlight(d, (28, y - 4, 188, y + 22))
            badge(d, 186, y + 9, 2)
    # 왼쪽 위 안내: 설정 여는 위치
    badge(d, 32, 345, 1)
    d.text((50, 337), "프로필 메뉴 → 설정", font=F["s"], fill=ACCENT)
    # 오른쪽: 커넥터 화면
    d.text((226, 54), "커넥터", font=F["title"], fill=TEXT)
    d.text((226, 82), "Claude가 다른 서비스의 정보를 쓸 수 있게 연결합니다.", font=F["s"], fill=SUB)
    for i in range(3):
        y = 116 + i * 44
        d.rounded_rectangle((226, y, WIDTH - 30, y + 34), radius=6, outline="#dde1e6", fill=BG)
        d.rounded_rectangle((236, y + 8, 254, y + 26), radius=4, fill="#dde1e6")
        d.text((266, y + 9), f"(이미 연결된 다른 커넥터 {i + 1})", font=F["s"], fill=SUB)
    bx = (226, 262, 520, 298)
    button(d, bx, "+ 사용자 지정 커넥터 추가")
    highlight(d, bx)
    badge(d, 536, 280, 3)
    d.text((226, 306), "(영문 화면: Add custom connector)", font=F["s"], fill=SUB)
    footer(d, img)
    save(img, "connect_b1_connectors.png")


# --- 방법 B-2 (확인 필요): 이름·주소 입력 ---
def img_b2():
    img, d = new_canvas(340)
    window(d, (10, 10, WIDTH - 10, 310), "웹 브라우저 - claude.ai (확인 필요)")
    d.rectangle((12, 42, WIDTH - 12, 308), fill="#eceff2")
    box = (90, 58, WIDTH - 90, 296)
    d.rounded_rectangle(box, radius=10, fill=BG, outline=FRAME, width=2)
    d.text((112, 74), "사용자 지정 커넥터 추가", font=F["title"], fill=TEXT)
    d.text((112, 112), "이름", font=F["b"], fill=TEXT)
    f1 = (112, 134, WIDTH - 112, 164)
    d.rounded_rectangle(f1, radius=5, outline=FRAME, fill=BG)
    d.text((122, 140), "utinfo-rag-personal", font=F["mono"], fill=TEXT)
    highlight(d, f1, pad=3)
    badge(d, WIDTH - 98, 149, 1)
    d.text((112, 178), "원격 MCP 서버 URL", font=F["b"], fill=TEXT)
    f2 = (112, 200, WIDTH - 112, 230)
    d.rounded_rectangle(f2, radius=5, outline=FRAME, fill=BG)
    d.text((122, 206), MASKED_URL, font=F["mono_k"], fill=TEXT)
    highlight(d, f2, pad=3)
    badge(d, WIDTH - 98, 215, 2)
    d.text((122, 236), "← 프로그램의 [주소 복사] 후 붙여넣기(Ctrl+V)", font=F["s"], fill=ACCENT)
    b = (WIDTH - 212, 256, WIDTH - 112, 286)
    button(d, b, "추가", primary=True)
    highlight(d, b, pad=3)
    badge(d, WIDTH - 236, 271, 3)
    button(d, (WIDTH - 320, 256, WIDTH - 224, 286), "취소")
    footer(d, img)
    save(img, "connect_b2_add_dialog.png")


def _claude_panel(d, box, title="Claude"):
    x0, y0, x1, y1 = box
    d.rectangle(box, fill="#fafafa", outline="#dde1e6")
    d.text((x0 + 12, y0 + 8), title + " (VS Code 오른쪽/왼쪽 패널)", font=F["b"], fill=TEXT)
    d.line((x0 + 8, y0 + 34, x1 - 8, y0 + 34), fill="#dde1e6")


# --- 연결 확인 1: /mcp ---
def img_c1():
    img, d = new_canvas(390)
    _vscode_frame(d, 360)
    d.text((30, 90), "(편집기 영역)", font=F["s"], fill="#aaaaaa")
    panel = (300, 68, WIDTH - 12, 358)
    _claude_panel(d, panel)
    # MCP 목록
    d.text((314, 112), "MCP 서버 목록", font=F["h"], fill=TEXT)
    rows = [("utinfo-rag-personal", "연결됨 (Connected)", GREEN, True),
            ("utinfo-rag-shared", "연결됨 (Connected)", GREEN, False)]
    for i, (name, status, color, hl) in enumerate(rows):
        y = 144 + i * 40
        d.rounded_rectangle((314, y, WIDTH - 26, y + 32), radius=5, fill=BG, outline="#dde1e6")
        d.ellipse((324, y + 11, 334, y + 21), fill=color)
        d.text((344, y + 7), name, font=F["mono"], fill=TEXT)
        d.text((WIDTH - 36, y + 8), status, font=F["s"], fill=color, anchor="ra")
        if hl:
            highlight(d, (314, y, WIDTH - 26, y + 32), pad=2)
            badge(d, 300, y + 16, 2)
    d.text((314, 236), "공용 저장소는 함께 등록했을 때만 보입니다.", font=F["s"], fill=SUB)
    # 입력칸
    inp = (314, 300, WIDTH - 26, 340)
    d.rounded_rectangle(inp, radius=8, fill=BG, outline=FRAME)
    d.text((326, 310), "/mcp", font=F["mono"], fill=TEXT)
    highlight(d, inp, pad=2)
    badge(d, 300, 320, 1)
    footer(d, img)
    save(img, "connect_c1_mcp_status.png")


# --- 연결 확인 2: 시험 질문 ---
def img_c2():
    img, d = new_canvas(330)
    window(d, (10, 10, WIDTH - 10, 300), "VS Code - Claude")
    _claude_panel(d, (12, 42, WIDTH - 12, 298))
    user = (WIDTH - 420, 92, WIDTH - 30, 128)
    d.rounded_rectangle(user, radius=10, fill="#e8f0fe")
    d.text((user[0] + 12, user[1] + 9), "내 저장소에서 회의록 관련 문서 찾아줘", font=F["t"], fill=TEXT)
    highlight(d, user, pad=3)
    badge(d, user[0] - 22, 110, 1)
    ans = (30, 146, WIDTH - 150, 240)
    d.rounded_rectangle(ans, radius=10, fill=SOFT)
    d.text((ans[0] + 12, ans[1] + 10), "utinfo-rag-personal 저장소를 검색했습니다.", font=F["t"], fill=TEXT)
    d.text((ans[0] + 12, ans[1] + 36), "• (내 저장소에 등록한 문서 제목 1)", font=F["s"], fill=SUB)
    d.text((ans[0] + 12, ans[1] + 58), "• (내 저장소에 등록한 문서 제목 2)", font=F["s"], fill=SUB)
    highlight(d, ans, pad=3)
    badge(d, ans[2] + 22, 193, 2)
    d.text((30, 256), "처음 쓸 때 도구 사용 허락을 물으면 허용을 누르세요.", font=F["s"], fill=ACCENT)
    footer(d, img)
    save(img, "connect_c2_try_search.png")


def main() -> int:
    _load_fonts()
    img_a1()
    img_b1()
    img_b2()
    img_c1()
    img_c2()
    return 0


if __name__ == "__main__":
    sys.exit(main())
