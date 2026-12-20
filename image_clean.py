"""문서에서 꺼낸 그림 정리(4.5.1): 투명도 적용 + 내용 없는 그림(단색·그림자·빈 상자) 걸러내기.

PDF의 그림자 효과는 '검은 그림 + 투명도 마스크'라서 마스크를 빼고 꺼내면 새까만 그림이 된다. 투명 PNG도
OCR·설명 모델이 숨은 색(대개 검정)을 그대로 읽는다. 판단할 수 없는 그림(WMF 등)은 원래대로 둔다.
"""

import io

import fitz  # PyMuPDF
from PIL import Image, ImageChops

_WINDOW = 41          # 이 밝기 폭 안이면 '같은 색'
_UNIFORM = 0.999      # 채널마다 이 비율 이상이 같은 색이면 단색
_DIFF = 40            # 배경색과 이만큼 다르면 내용
_DARK = (64, 64, 64)  # 흰 글자·흰 선 그림(어두운 슬라이드용)을 합칠 배경


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _uniform(img: Image.Image) -> bool:
    total = img.width * img.height
    for band in img.split():
        hist = band.histogram()
        best = window = sum(hist[:_WINDOW])
        for i in range(_WINDOW, 256):
            window += hist[i] - hist[i - _WINDOW]
            best = max(best, window)
        if best < total * _UNIFORM:
            return False
    return True


def is_blank(img: Image.Image) -> bool:
    """RGB 그림이 (거의) 단색이거나, 바탕 위에 속이 빈 단색 상자 하나뿐이면 True."""
    if _uniform(img):
        return True
    corner = img.getpixel((0, 0))
    diff = ImageChops.difference(img, Image.new("RGB", img.size, corner)).convert("L")
    box = diff.point(lambda v: 255 if v > _DIFF else 0).getbbox()
    if not box:
        return True
    left, top, right, bottom = box
    dx, dy = (right - left) // 10, (bottom - top) // 10
    inner = img.crop((left + dx, top + dy, right - dx, bottom - dy))
    if inner.width < 8 or inner.height < 8 or not _uniform(inner):
        return False
    center = inner.getpixel((inner.width // 2, inner.height // 2))
    return max(abs(a - b) for a, b in zip(center, corner)) > _DIFF


def _on(background: tuple, rgba: Image.Image) -> Image.Image:
    canvas = Image.new("RGB", rgba.size, background)
    canvas.paste(rgba, (0, 0), rgba.getchannel("A"))
    return canvas


def _has_light_opaque_pixels(rgba: Image.Image) -> bool:
    opaque = rgba.getchannel("A").point(lambda v: 255 if v > 200 else 0)
    light = rgba.convert("L").point(lambda v: 255 if v >= 230 else 0)
    return ImageChops.multiply(opaque, light).histogram()[255] >= rgba.width * rgba.height * 0.01


def prepare_image(data: bytes, ext: str) -> tuple[bytes, str] | None:
    """처리할 (바이트, 확장자)를 돌려준다. 내용 없는 그림이면 None."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        transparent = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
        if transparent:
            rgba = img.convert("RGBA")
            transparent = rgba.getchannel("A").getextrema()[0] < 255
        if not transparent:
            return None if is_blank(img.convert("RGB")) else (data, ext)
        flat = _on((255, 255, 255), rgba)
        if is_blank(flat):
            if not _has_light_opaque_pixels(rgba):
                return None
            flat = _on(_DARK, rgba)
            if is_blank(flat):
                return None
        return _png(flat), "png"
    except Exception:  # noqa: BLE001 - 열 수 없는 형식은 손대지 않는다
        return data, ext


def pdf_image_bytes(doc, xref: int, smask: int) -> tuple[bytes, str]:
    """PDF 그림을 꺼낸다. 투명도 마스크(smask)가 있으면 RGBA PNG로 합친다."""
    base = doc.extract_image(xref)
    data, ext = base["image"], base.get("ext", "png")
    if not smask:
        return data, ext
    try:
        pix = fitz.Pixmap(doc, xref)
        if pix.alpha:
            pix = fitz.Pixmap(pix, 0)
        if pix.colorspace is None or pix.colorspace.n != 3:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        color = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        mask = Image.open(io.BytesIO(fitz.Pixmap(doc, smask).tobytes("png"))).convert("L")
        color.putalpha(mask.resize(color.size))
        return _png(color), "png"
    except Exception:  # noqa: BLE001 - 마스크를 못 합치면 원래 그림
        return data, ext
