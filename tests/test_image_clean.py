"""image_clean: 투명도 적용과 내용 없는 그림 거르기."""

import io
import unittest

try:
    from PIL import Image, ImageDraw

    import image_clean
except ImportError:  # 문서 라이브러리가 없는 파이썬
    image_clean = None


def png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def open_result(result):
    return Image.open(io.BytesIO(result[0])).convert("RGB")


@unittest.skipIf(image_clean is None, "Pillow/PyMuPDF 없음")
class PrepareImageTest(unittest.TestCase):
    def test_solid_color_is_skipped(self):
        self.assertIsNone(image_clean.prepare_image(png(Image.new("RGB", (300, 200), (90, 90, 90))), "png"))

    def test_black_shadow_with_alpha_is_skipped(self):
        img = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
        ImageDraw.Draw(img).rectangle((0, 0, 299, 199), fill=(0, 0, 0, 25))
        self.assertIsNone(image_clean.prepare_image(png(img), "png"))

    def test_plain_box_on_white_is_skipped(self):
        img = Image.new("RGB", (240, 140), "white")
        ImageDraw.Draw(img).rectangle((8, 8, 231, 131), fill=(76, 76, 76))
        self.assertIsNone(image_clean.prepare_image(png(img), "png"))

    def test_line_drawing_is_kept_unchanged(self):
        img = Image.new("RGB", (400, 300), "white")
        draw = ImageDraw.Draw(img)
        draw.rectangle((20, 20, 380, 280), outline="black", width=2)
        draw.line((20, 20, 380, 280), fill="black", width=2)
        data = png(img)
        self.assertEqual(image_clean.prepare_image(data, "png"), (data, "png"))

    def test_black_on_transparent_is_flattened_on_white(self):
        img = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
        ImageDraw.Draw(img).line((0, 0, 299, 199), fill=(0, 0, 0, 255), width=5)
        flat = open_result(image_clean.prepare_image(png(img), "png"))
        self.assertEqual(flat.getpixel((299, 0)), (255, 255, 255))
        self.assertEqual(flat.getpixel((150, 100)), (0, 0, 0))

    def test_white_on_transparent_is_kept_on_dark(self):
        img = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
        ImageDraw.Draw(img).line((0, 0, 299, 199), fill=(255, 255, 255, 255), width=8)
        flat = open_result(image_clean.prepare_image(png(img), "png"))
        self.assertEqual(flat.getpixel((299, 0)), (64, 64, 64))

    def test_unreadable_format_is_left_alone(self):
        self.assertEqual(image_clean.prepare_image(b"not an image", "wmf"), (b"not an image", "wmf"))


if __name__ == "__main__":
    unittest.main()
