r"""
4.3.0: "도움말 > 이미지 처리 모델 연결 방법" 안내 창의 설명용 그림(PNG)을 만든다.

- make_help_images.py와 같은 방식: 실제 화면 캡처가 아니라 Pillow로 그린 단순 도식(제품 로고·실제 화면 복제 없음).
  단계 번호(빨간 원)·강조 테두리만 넣고, 그림마다 "설명용 그림 - 실제 화면과 다를 수 있습니다"를 적는다.
- 그림 속 주소는 이 PC 기본 주소(localhost)만, 키는 넣지 않는다.

실행(저장소 루트에서): py -3.13 tools\make_model_images.py      -> help_images\model_*.png 덮어씀
결과 PNG는 저장소에 커밋하고, 빌드 때 qdrant_register_gui.spec이 _internal\help_images\로 함께 넣는다.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import make_help_images as h  # noqa: E402

F = h.F


def img_flow():
    img, d = h.new_canvas(250)
    d.text((20, 16), "이미지 처리 모델 연결 - 전체 순서", font=F["title"], fill=h.TEXT)
    steps = [
        ("프로그램 설치", "Tesseract·Ollama·\nLM Studio·Jan·\nllama.cpp"),
        ("모델 받기", "비전(이미지)\n모델"),
        ("서버 켜기", "주소 확인\n(기본 localhost)"),
        ("설정에서 고르기", "[설정...] >\n이미지 처리 모델"),
        ("연결 시험·저장", "실행 중 ·\n모델 설치됨"),
    ]
    box_w, gap, x, y = 122, 16, 20, 66
    for i, (title, sub) in enumerate(steps, start=1):
        box = (x, y, x + box_w, y + 118)
        d.rounded_rectangle(box, radius=8, fill=h.SOFT, outline=h.FRAME, width=2)
        d.text((x + box_w // 2, y + 26), title, font=F["b"], fill=h.TEXT, anchor="mm")
        d.multiline_text((x + box_w // 2, y + 72), sub, font=F["s"], fill=h.SUB, anchor="mm", align="center",
                         spacing=3)
        h.badge(d, x + 6, y - 2, i)
        if i < len(steps):
            ax = x + box_w + 2
            d.line((ax, y + 59, ax + gap - 4, y + 59), fill=h.BLUE, width=3)
            d.polygon([(ax + gap - 2, y + 59), (ax + gap - 9, y + 54), (ax + gap - 9, y + 64)], fill=h.BLUE)
        x += box_w + gap
    d.text((20, 200), "⑥ 파일을 등록하면 진행 상태 로그 맨 앞에 쓰는 모델과 상태가 나옵니다.", font=F["s"], fill=h.TEXT)
    h.footer(d, img)
    h.save(img, "model_01_flow.png")


def img_settings():
    img, d = h.new_canvas(430)
    h.window(d, (10, 10, h.WIDTH - 10, 410), "설정")
    tabs = ["Qdrant 저장소", "위키(문서등록)", "MCP 연동", "이미지 처리 모델"]
    x = 24
    for t in tabs:
        w = d.textlength(t, font=F["s"]) + 20
        sel = t == "이미지 처리 모델"
        d.rectangle((x, 48, x + w, 72), fill=h.BG if sel else "#eef0f3", outline=h.FRAME)
        d.text((x + 10, 52), t, font=F["s"], fill=h.BLUE if sel else h.SUB)
        x += w + 4
    d.rounded_rectangle((24, 86, h.WIDTH - 24, 360), radius=6, outline=h.FRAME, width=1)
    d.text((36, 78), " 그림 설명 (캡션) ", font=F["b"], fill=h.TEXT)
    rows = [("프로그램:", "LM Studio   ▼"), ("서버 주소:", "http://localhost:1234/v1"),
            ("모델:", "(설치된 비전 모델)   ▼"), ("API 키(선택):", "")]
    y = 108
    boxes = {}
    for label, value in rows:
        d.text((40, y + 4), label, font=F["t"], fill=h.TEXT)
        box = (150, y, 520, y + 28)
        d.rectangle(box, fill="white", outline=h.FRAME)
        d.text((158, y + 5), value, font=F["mono_k"] if "http" not in value else F["mono"], fill=h.TEXT)
        boxes[label] = box
        y += 40
    h.button(d, (530, 148, 610, 176), "기본값")
    h.button(d, (530, 188, 680, 216), "설치 목록 불러오기")
    h.button(d, (40, 272, 140, 302), "연결 시험", primary=True)
    h.button(d, (150, 272, 220, 302), "저장")
    d.text((40, 314), "상태: 프로그램 실행 중 · 모델 설치됨", font=F["b"], fill=h.GREEN)
    d.text((40, 336), "없으면 받는 방법을 안내합니다(Ollama는 [명령 복사])", font=F["s"], fill=h.SUB)
    h.highlight(d, boxes["프로그램:"], pad=3)
    h.badge(d, 136, 122, 1)
    h.highlight(d, (530, 188, 680, 216), pad=3)
    h.badge(d, 694, 202, 2)
    h.highlight(d, (40, 272, 140, 302), pad=3)
    h.badge(d, 26, 287, 3)
    h.highlight(d, (150, 272, 220, 302), pad=3)
    h.badge(d, 236, 287, 4)
    d.text((24, 372), "이 PC가 아닌 주소는 저장할 때 확인창이 뜨고 '(외부 전송)'으로 표시됩니다.", font=F["s"], fill=h.ACCENT)
    h.footer(d, img)
    h.save(img, "model_02_settings.png")


def img_log():
    img, d = h.new_canvas(334)
    h.window(d, (10, 10, h.WIDTH - 10, 314), "진행 상태 / 오류")
    lines = [
        ("적용 메타: …", h.SUB),
        ("글자 읽기: Tesseract - 설치됨, 한국어 데이터 있음", h.TEXT),
        ("그림 설명: Ollama (moondream) - 실행 중, 모델 설치됨", h.TEXT),
        ("[1/3] 보고서.pdf 처리 중…", h.SUB),
        ("    이미지 추출: 보고서_p2_1.png (OCR 120자, 캡션 성공, 번역 성공)", h.TEXT),
        ("      설명(원문): A bar chart showing quarterly revenue from 2021 to", h.TEXT),
        ("        | 2024 with a steady upward trend.", h.TEXT),
        ("      설명(한글): 2021년부터 2024년까지 분기별 매출을 보여 주는 막대", h.TEXT),
        ("        | 그래프로, 꾸준한 상승 추세를 보입니다.", h.TEXT),
    ]
    y = 50
    for text, color in lines:
        d.text((26, y), text, font=F["mono_k"], fill=color)
        y += 26
    h.highlight(d, (22, 74, 560, 120), pad=3)
    h.badge(d, 580, 97, 1)
    h.footer(d, img)
    h.save(img, "model_03_log.png")


def main() -> int:
    h._load_fonts()
    img_flow()
    img_settings()
    img_log()
    return 0


if __name__ == "__main__":
    sys.exit(main())
