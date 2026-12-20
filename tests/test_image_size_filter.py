"""4.4.0 - 큰 그림만 처리(배치 넓이가 페이지(A4)의 1/3 이상). 실제 PDF/PPTX/XLSX/HWPX를 임시 폴더에 만들어 시험한다.

모델 호출(save_and_analyze_image)은 가짜, 네트워크·config.json 쓰기 없음. 문서 라이브러리(PyMuPDF 등)가 없는 파이썬에서는
건너뛴다(빌드 venv로 실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests).
"""
import contextlib
import importlib
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402

try:
    for _name in ("fitz", "pptx", "openpyxl", "PIL"):
        importlib.import_module(_name)
    HAVE_LIBS = not isinstance(register.fitz, mock.MagicMock)
except ImportError:
    HAVE_LIBS = False

THIRD = 100 / 3


def png(width, height, color=(200, 30, 30), alpha=False) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA" if alpha else "RGB", (width, height), color + ((128,) if alpha else ())).save(buf, "PNG")
    return buf.getvalue()


class SettingTest(unittest.TestCase):
    def test_default_is_one_third(self):
        self.assertAlmostEqual(register.DEFAULT_CONFIG["image_min_page_percent"], THIRD)
        self.assertAlmostEqual(register.DEFAULT_IMAGE_MIN_PAGE_PERCENT, THIRD)

    def test_parse(self):
        parse = register.parse_min_page_percent
        for value, expected in ((0, 0), ("0", 0), (50, 50), ("12.5", 12.5), (33.33, 33.33), (100, 100)):
            self.assertAlmostEqual(parse(value), expected, msg=repr(value))
        for bad in (None, "", "abc", -1, 101, float("nan"), float("inf"), True, False, [], {}, 10 ** 400):
            self.assertAlmostEqual(parse(bad), THIRD, msg=repr(bad)[:40])

    def test_missing_key_uses_default(self):
        with mock.patch.object(register, "CONFIG_PATH") as path:
            path.exists.return_value = True
            with mock.patch.object(register, "read_config_file", return_value={"mcp_url": ""}):
                config = register.load_config()
        self.assertAlmostEqual(register.parse_min_page_percent(config.get("image_min_page_percent")), THIRD)

    def test_boundary(self):
        for percent in (THIRD, 33.33):
            with mock.patch.object(register, "IMAGE_MIN_PAGE_PERCENT", percent):
                f = register._ImageSizeFilter()
                self.assertTrue(f.accept(1 / 3))
                self.assertTrue(f.accept(0.34))
                self.assertFalse(f.accept(0.33))
                self.assertFalse(f.accept(0.32))
                self.assertTrue(f.accept(None))  # 알 수 없으면 처리
                self.assertEqual((f.skipped, f.unknown), (2, 1))

    def test_zero_disables(self):
        with mock.patch.object(register, "IMAGE_MIN_PAGE_PERCENT", 0):
            f = register._ImageSizeFilter()
            self.assertTrue(f.accept(0.0001))
            self.assertEqual((f.skipped, f.unknown), (0, 0))

    def test_label(self):
        self.assertIn("1/3(33.33%)", register.image_size_rule_label(THIRD))
        self.assertIn("50% 이상", register.image_size_rule_label(50))
        self.assertEqual(register.image_size_rule_label(0), "크기 제한 없음")


class _DocCase(unittest.TestCase):
    percent = THIRD

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.taken: list[tuple] = []  # (page, (w, h))

        def fake_save(data, ext, out_dir, base, page, index):
            from PIL import Image

            self.taken.append((page, Image.open(io.BytesIO(data)).size))
            return {"page": page, "image_index": index}

        self.patches = [mock.patch.object(register, "save_and_analyze_image", side_effect=fake_save),
                        mock.patch.object(register, "PROCESS_IMAGES", True),
                        mock.patch.object(register, "IMAGE_MIN_PAGE_PERCENT", self.percent),
                        mock.patch.object(register, "IMAGES_DIR", self.dir / "img"),
                        # 시험 그림은 구분용 단색이라 4.5.1의 단색 건너뛰기를 끈다(test_image_clean에서 따로 확인)
                        mock.patch.object(register.image_clean, "is_blank", return_value=False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_processor(self, processor, path):
        self.taken.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            _text, meta = processor(path)
        self.assertEqual(len(meta), len(self.taken))
        return sorted(size[0] for _page, size in self.taken), out.getvalue()


@unittest.skipUnless(HAVE_LIBS, "문서 라이브러리 없음")
class PdfTest(_DocCase):
    # 픽셀 폭으로 어느 그림인지 구분한다
    def make(self, ratios, rotation=0, cropbox=False, alpha=False):
        fitz = register.fitz
        doc = fitz.open()
        for number, (pixels, ratio) in enumerate(ratios):
            page = doc.new_page(width=600, height=900)
            if cropbox:
                page.set_cropbox(fitz.Rect(50, 100, 550, 850))
            width, height = page.rect.width, page.rect.height
            page.insert_image(fitz.Rect(0, 0, width, height * ratio), keep_proportion=False,
                              stream=png(pixels, pixels, (number * 30, 10, 10), alpha=alpha))
            page.set_rotation(rotation)
        path = self.dir / "sample.pdf"
        doc.save(str(path))
        doc.close()
        return path

    def test_boundary_and_log(self):
        path = self.make([(101, 0.32), (102, 1 / 3), (103, 0.34), (104, 0.1)])
        sizes, out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [102, 103])
        self.assertIn("sample.pdf: 크기 기준 미달로 건너뛴 이미지 2개", out)
        self.assertNotIn("알 수 없어", out)

    def test_rotation_cropbox_alpha(self):
        for rotation in (0, 90, 180, 270):
            for cropbox in (False, True):
                for alpha in (False, True):
                    path = self.make([(101, 0.30), (102, 0.36)], rotation, cropbox, alpha)
                    sizes, _out = self.run_processor(register.process_pdf, path)
                    self.assertEqual(sizes, [102], (rotation, cropbox, alpha))

    def test_largest_placement_unused_resource_offpage(self):
        fitz = register.fitz
        doc = fitz.open()
        first = doc.new_page(width=600, height=900)
        xref = first.insert_image(fitz.Rect(0, 0, 60, 60), stream=png(101, 101))
        first.insert_image(fitz.Rect(0, 100, 600, 800), xref=xref, keep_proportion=False)  # 같은 그림을 크게 한 번 더
        # 대부분 페이지 밖에 놓인 그림: 보이는 부분만 센다
        first.insert_image(fitz.Rect(500, 0, 1100, 900), stream=png(102, 102, (1, 2, 3)), keep_proportion=False)
        second = doc.new_page(width=600, height=900)
        # 리소스 목록에만 있고 그려지지 않는 그림
        doc.xref_set_key(second.xref, "Resources", f"<< /XObject << /Unused {xref} 0 R >> >>")
        path = self.dir / "multi.pdf"
        doc.save(str(path))
        doc.close()
        sizes, out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [101])
        self.assertIn("건너뛴 이미지 1개", out)  # 그려지지 않은 리소스는 세지 않음

    def test_same_pixel_size_images(self):
        # 픽셀 크기가 같은 두 그림: 크게 놓인 것만 골라야 한다
        fitz = register.fitz
        doc = fitz.open()
        page = doc.new_page(width=600, height=900)
        page.insert_image(fitz.Rect(0, 0, 600, 500), stream=png(100, 100, (10, 20, 30)), keep_proportion=False)
        page.insert_image(fitz.Rect(0, 600, 60, 660), stream=png(100, 100, (200, 20, 30)), keep_proportion=False)
        path = self.dir / "same.pdf"
        doc.save(str(path))
        doc.close()
        sizes, out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [100])
        self.assertIn("건너뛴 이미지 1개", out)

    def test_drawn_but_not_located_is_processed(self):
        # 그리는 명령은 있는데 배치를 못 잡으면 "모름"으로 처리한다(리소스에만 있는 그림은 건너뜀)
        path = self.make([(101, 0.05)])
        with mock.patch.object(register.fitz.Page, "get_image_info", return_value=[]):
            sizes, out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [101])
        self.assertIn("처리 대상에 넣은 이미지 1개", out)

    def test_form_xobject_placement(self):
        fitz = register.fitz
        source = fitz.open()
        source.new_page(width=600, height=900).insert_image(fitz.Rect(0, 0, 600, 900), stream=png(101, 101),
                                                            keep_proportion=False)
        doc = fitz.open()
        page = doc.new_page(width=600, height=900)
        page.show_pdf_page(fitz.Rect(0, 0, 200, 300), source, 0)  # 1/9 크기로 배치
        path = self.dir / "form.pdf"
        doc.save(str(path))
        sizes, _out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [])

    def test_unknown_size_is_processed(self):
        path = self.make([(101, 0.05)])
        with mock.patch.object(register.fitz.Page, "get_image_info", side_effect=RuntimeError("boom")):
            sizes, out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [101])
        self.assertIn("배치 크기를 알 수 없어", out)


@unittest.skipUnless(HAVE_LIBS, "문서 라이브러리 없음")
class PdfNoLimitTest(PdfTest.__bases__[0]):
    percent = 0

    def test_zero_keeps_all(self):
        path = PdfTest.make(self, [(101, 0.01), (102, 0.5)])
        sizes, out = self.run_processor(register.process_pdf, path)
        self.assertEqual(sizes, [101, 102])
        self.assertNotIn("크기 기준", out)


@unittest.skipUnless(HAVE_LIBS, "문서 라이브러리 없음")
class PptxTest(_DocCase):
    SLIDE_W, SLIDE_H = 9_000_000, 6_000_000

    def make(self, build):
        from pptx import Presentation

        prs = Presentation()
        prs.slide_width, prs.slide_height = self.SLIDE_W, self.SLIDE_H
        build(prs)
        path = self.dir / "sample.pptx"
        prs.save(str(path))
        return path

    def picture(self, shapes, pixels, left, top, width, height):
        return shapes.add_picture(io.BytesIO(png(pixels, pixels, (pixels % 250, 5, 5))), left, top, width, height)

    def test_boundary_and_offslide(self):
        def build(prs):
            for pixels, ratio in ((101, 0.32), (102, 1 / 3), (103, 0.34)):
                slide = prs.slides.add_slide(prs.slide_layouts[6])
                self.picture(slide.shapes, pixels, 0, 0, self.SLIDE_W, int(self.SLIDE_H * ratio))
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            # 슬라이드 크기만 한 그림이지만 80%가 화면 밖
            self.picture(slide.shapes, 104, int(self.SLIDE_W * 0.8), 0, self.SLIDE_W, self.SLIDE_H)

        sizes, out = self.run_processor(register.process_pptx, self.make(build))
        self.assertEqual(sizes, [102, 103])
        self.assertIn("건너뛴 이미지 2개", out)

    def test_group_scaling(self):
        def build(prs):
            from pptx.util import Emu

            for pixels, scale in ((101, 0.25), (102, 3.0)):
                slide = prs.slides.add_slide(prs.slide_layouts[6])
                outer = slide.shapes.add_group_shape()
                group = outer.shapes.add_group_shape()  # 그룹 안의 그룹
                # 101은 그룹 좌표에서는 화면 크기, 102는 화면의 1/9 - 그룹 변환으로 실제 크기가 바뀐다
                side = 1.0 if scale < 1 else 1 / 3
                w, h = int(self.SLIDE_W * side), int(self.SLIDE_H * side)
                self.picture(group.shapes, pixels, 0, 0, Emu(w), Emu(h))
                for g in (group, outer):
                    xfrm = g._element.grpSpPr.get_or_add_xfrm()
                    xfrm.get_or_add_off().x = xfrm.off.y = 0
                    xfrm.get_or_add_ext()
                    child_off = xfrm.get_or_add_chOff()
                    child_off.x = child_off.y = 0
                    xfrm.get_or_add_chExt()
                    factor = scale if g is outer else 1.0
                    xfrm.chExt.cx, xfrm.chExt.cy = w, h
                    xfrm.ext.cx, xfrm.ext.cy = int(w * factor), int(h * factor)

        sizes, _out = self.run_processor(register.process_pptx, self.make(build))
        self.assertEqual(sizes, [102])

    def test_ppt_conversion_uses_same_rule(self):
        def build(prs):
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            self.picture(slide.shapes, 101, 0, 0, 1_000_000, 1_000_000)
            self.picture(slide.shapes, 102, 0, 0, self.SLIDE_W, self.SLIDE_H)

        converted_dir = self.dir / "converted"
        converted_dir.mkdir()
        converted = converted_dir / "old.pptx"
        converted.write_bytes(self.make(build).read_bytes())
        with mock.patch.object(register, "convert_with_libreoffice", return_value=converted):
            sizes, out = self.run_processor(register.process_ppt, self.dir / "old.ppt")
        self.assertEqual(sizes, [102])
        self.assertIn("old.ppt: 크기 기준 미달", out)


@unittest.skipUnless(HAVE_LIBS, "문서 라이브러리 없음")
class XlsxTest(_DocCase):
    A4_CX, A4_CY = 210 * 36000, 297 * 36000

    def image(self, pixels):
        from openpyxl.drawing.image import Image as XlImage

        return XlImage(io.BytesIO(png(pixels, pixels, (pixels % 250, 9, 9))))

    def test_one_cell_anchor_boundary(self):
        import openpyxl
        from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
        from openpyxl.drawing.xdr import XDRPositiveSize2D

        wb = openpyxl.Workbook()
        for pixels, ratio in ((101, 0.32), (102, 1 / 3), (103, 0.34)):
            ws = wb.create_sheet()
            img = self.image(pixels)
            img.anchor = OneCellAnchor(_from=AnchorMarker(col=0, row=0),
                                       ext=XDRPositiveSize2D(self.A4_CX, int(round(self.A4_CY * ratio))))
            ws.add_image(img)
        path = self.dir / "one.xlsx"
        wb.save(str(path))
        sizes, out = self.run_processor(register.process_xlsx, path)
        self.assertEqual(sizes, [102, 103])
        self.assertIn("건너뛴 이미지 1개", out)

    def test_two_cell_anchor_uses_cell_size(self):
        import openpyxl
        from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor

        wb = openpyxl.Workbook()
        ws = wb.active
        # 기본 열 64px(609600 EMU), 행 15pt(190500 EMU). 지정한 열·행 크기도 반영해야 한다
        ws.column_dimensions["A"].width = 40  # 280px
        ws.row_dimensions[1].height = 400
        for pixels, to_col, to_row in ((101, 3, 5), (102, 8, 30)):
            img = self.image(pixels)
            img.anchor = TwoCellAnchor(_from=AnchorMarker(col=0, row=0), to=AnchorMarker(col=to_col, row=to_row))
            ws.add_image(img)
        path = self.dir / "two.xlsx"
        wb.save(str(path))
        sizes, _out = self.run_processor(register.process_xlsx, path)
        self.assertEqual(sizes, [102])

    def test_zero_keeps_small(self):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.active.add_image(self.image(101), "A1")
        path = self.dir / "z.xlsx"
        wb.save(str(path))
        with mock.patch.object(register, "IMAGE_MIN_PAGE_PERCENT", 0):
            sizes, _out = self.run_processor(register.process_xlsx, path)
        self.assertEqual(sizes, [101])
        sizes, _out = self.run_processor(register.process_xlsx, path)
        self.assertEqual(sizes, [])


@unittest.skipUnless(HAVE_LIBS, "문서 라이브러리 없음")
class HwpxTest(_DocCase):
    PAGE_W, PAGE_H = 60000, 90000

    def make(self, pics, page=True, extra=()):
        """pics: (id, 픽셀, 크기 (w, h) 또는 None)."""
        ns = 'xmlns:hp="urn:hp" xmlns:hc="urn:hc" xmlns:hs="urn:hs"'
        body = f'<hp:pagePr width="{self.PAGE_W}" height="{self.PAGE_H}"/>' if page else ""
        items = ""
        for ident, _pixels, size in pics:
            sz = f'<hp:sz width="{size[0]}" height="{size[1]}"/>' if size else ""
            body += f'<hp:pic><hc:img binaryItemIDRef="{ident}"/>{sz}</hp:pic>'
        for ident, pixels in [(i, p) for i, p, _s in pics] + list(extra):
            items += f'<opf:item id="{ident}" href="BinData/bin{pixels}.png"/>'
        path = self.dir / "sample.hwpx"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("Contents/content.hpf", f'<opf:package xmlns:opf="urn:opf"><opf:manifest>{items}'
                                               "</opf:manifest></opf:package>")
            z.writestr("Contents/section0.xml", f"<hs:sec {ns}>{body}</hs:sec>")
            for ident, pixels in [(i, p) for i, p, _s in pics] + list(extra):
                z.writestr(f"BinData/bin{pixels}.png", png(pixels, pixels, (pixels % 250, 7, 7)))
        return path

    def test_boundary(self):
        w, h = self.PAGE_W, self.PAGE_H
        path = self.make([("a", 101, (w, int(h * 0.32))), ("b", 102, (w, h // 3)), ("c", 103, (w, int(h * 0.34)))])
        sizes, out = self.run_processor(register.process_hwpx, path)
        self.assertEqual(sizes, [102, 103])
        self.assertIn("건너뛴 이미지 1개", out)

    def test_a4_when_no_page_size(self):
        w, h = register._A4_HWPUNIT
        path = self.make([("a", 101, (w, int(h * 0.3))), ("b", 102, (w, int(h * 0.4)))], page=False)
        sizes, _out = self.run_processor(register.process_hwpx, path)
        self.assertEqual(sizes, [102])

    def test_corrupted_manifest_or_masterpage(self):
        for target in ("Contents/content.hpf", "Contents/masterpage0.xml"):
            w, h = self.PAGE_W, self.PAGE_H
            path = self.make([("a", 101, (w, int(h * 0.05)))])
            with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as z:
                z.writestr("Contents/masterpage0.xml", "<a>" + "x" * 500 + "</a>")
            with zipfile.ZipFile(path) as z:
                entries = [(i.filename, z.read(i.filename)) for i in z.infolist()]
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in entries:
                    z.writestr(name, data)
            with zipfile.ZipFile(path) as z:
                info = z.getinfo(target)
            raw = bytearray(path.read_bytes())
            start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
            raw[start:start + info.compress_size] = b"\xff" * info.compress_size
            path.write_bytes(bytes(raw))
            sizes, out = self.run_processor(register.process_hwpx, path)
            self.assertEqual(sizes, [101], target)
            self.assertIn("배치 크기 정보를 읽지 못했습니다", out, target)

    def test_stop_is_not_swallowed(self):
        path = self.make([("a", 101, (self.PAGE_W, self.PAGE_H))])
        with mock.patch.object(register, "_hwpx_image_ratios", side_effect=register.RegistrationStopped()):
            with self.assertRaises(register.RegistrationStopped):
                register.process_hwpx(path)

    def test_unknown_size_is_processed(self):
        path = self.make([("a", 101, None)], extra=[("bg", 102)])  # 크기 없음 / 그림 객체에서 안 쓰임
        sizes, out = self.run_processor(register.process_hwpx, path)
        self.assertEqual(sizes, [101, 102])
        self.assertIn("배치 크기를 알 수 없어", out)
        self.assertIn("이미지 2개", out)


if __name__ == "__main__":
    unittest.main()
