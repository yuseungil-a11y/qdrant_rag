r"""
4.2.0: 회사 CI(assets/utinfo_ci_white.svg, 유티정보 홈페이지의 흰색 로고 110x50)를 앱에서 쓸 PNG로 바꾼다.

- 실행 중인 앱은 SVG를 렌더하지 않는다(런타임 의존성 없음) - 이 스크립트로 만든 PNG를 저장소에 넣고 번들한다.
- 렌더는 PC에 있는 Edge/Chrome의 headless 스크린샷으로 한다(투명 배경). 결과는 Pillow로 확인한다.
- 만드는 파일(모양·비율 그대로, 색만 다름):
    assets/utinfo_ci_white_2x.png / _3x.png   흰색 원본 - 그라데이션 머리말 위
    assets/utinfo_ci_navy_2x.png  / _3x.png   #31379e로 칠한 것 - 밝은 배경 위
실행(저장소 루트에서): py -3.13 tools\make_logo_png.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "assets" / "utinfo_ci_white.svg"
NAVY = "#31379e"
BASE_W, BASE_H = 110, 50

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]


def find_browser() -> str:
    for b in BROWSERS:
        if Path(b).exists():
            return b
    for name in ("msedge", "google-chrome", "chromium", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    raise SystemExit("Edge/Chrome을 찾지 못했습니다.")


def render(svg_text: str, scale: int, out: Path, browser: str):
    w, h = BASE_W * scale, BASE_H * scale
    svg_scaled = svg_text.replace('width="110" height="50"', f'width="{w}" height="{h}"', 1)
    if svg_scaled == svg_text:
        raise SystemExit("SVG 크기 속성(width=110 height=50)을 찾지 못했습니다.")
    with tempfile.TemporaryDirectory() as tmp:
        html = Path(tmp) / "logo.html"
        html.write_text(
            "<!doctype html><html><head><style>html,body{margin:0;padding:0;background:transparent;overflow:hidden}"
            "svg{display:block}</style></head><body>" + svg_scaled + "</body></html>", encoding="utf-8")
        shot = Path(tmp) / "shot.png"
        subprocess.run([
            browser, "--headless", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
            "--default-background-color=00000000", f"--window-size={w},{h}", f"--screenshot={shot}",
            f"--user-data-dir={Path(tmp) / 'profile'}", html.as_uri(),
        ], check=True, timeout=60, capture_output=True)
        img = Image.open(shot).convert("RGBA")
        if img.size != (w, h):
            img = img.crop((0, 0, w, h))
        alpha = img.getchannel("A")
        if alpha.getextrema()[0] != 0:
            raise SystemExit("배경이 투명하지 않습니다(브라우저가 투명 배경을 지원하지 않음).")
        if alpha.getbbox() is None:
            raise SystemExit("로고가 그려지지 않았습니다.")
        img.save(out, "PNG", optimize=True)
        print("저장:", out, img.size, "그림 영역:", alpha.getbbox())


def main() -> int:
    svg = SRC.read_text(encoding="utf-8")
    navy = svg.replace('fill="white"', f'fill="{NAVY}"')
    browser = find_browser()
    for scale in (2, 3):
        render(svg, scale, REPO / "assets" / f"utinfo_ci_white_{scale}x.png", browser)
        render(navy, scale, REPO / "assets" / f"utinfo_ci_navy_{scale}x.png", browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
