"""4.5.0 QA 마지막 지적 회귀 시험(H3 문자 인코딩, M5 본문 밖·등록되지 않는 내용, Low 3건).

시험 파일은 임시 폴더에서 실제 인코딩·라이브러리로 만든다. 네트워크 없음(가짜 MCP 세션).
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
from test_qa450_regressions import _Base  # noqa: E402
from test_gui_store_keys_retry import FakeVar, make_app  # noqa: E402
import gui  # noqa: E402
import source_trash as st  # noqa: E402

KO = "계약 금액 일억 원 지급 조건"


class _Run(_Base):
    def _status(self, files, **kw):
        report, out = self._main(files, **kw)
        status, _n = st.summarize_run(report, register.classify_outcome)
        return status, out, str(self.session.calls)


class H3EncodingTest(_Run):
    def _write(self, name, data: bytes):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def test_decode_rules(self):
        cases = {
            "utf8": (KO.encode("utf-8"), False),
            "utf8sig": (KO.encode("utf-8-sig"), False),
            "cp949": (KO.encode("cp949"), False),
            "utf16bom": (KO.encode("utf-16"), False),
            "utf16le_nobom": ("abc 계약".encode("utf-16-le"), False),
            "utf32": (KO.encode("utf-32"), False),
        }
        for name, (raw, lossy) in cases.items():
            text, was_lossy = register.decode_text_bytes(raw)
            self.assertEqual(was_lossy, lossy, name)
            self.assertNotIn("\x00", text, name)
            self.assertIn("계약", text, name)
        _text, lossy = register.decode_text_bytes(bytes(range(128, 256)) * 3)
        self.assertTrue(lossy)

    def test_cp949_and_utf16_files_stored_correctly(self):
        a = self._write("ansi.txt", (KO + "\n").encode("cp949"))
        b = self._write("uni.txt", KO.encode("utf-16"))
        c = self._write("sig.md", KO.encode("utf-8-sig"))
        status, _out, sent = self._status([a, b, c])
        for p in (a, b, c):
            self.assertEqual(status[st._key(p)], st.FILE_OK, p.name)
        self.assertGreaterEqual(sent.count(KO), 3)
        self.assertNotIn("\\x00", sent)

    def test_hangul_only_cp949_not_empty(self):
        p = self._write("hangul.txt", "가나다".encode("cp949"))
        status, _out, _sent = self._status([p])
        self.assertEqual(status[st._key(p)], st.FILE_OK)

    def test_binary_garbage_kept(self):
        p = self._write("junk.txt", bytes(range(128, 256)) * 4)
        status, out, _sent = self._status([p])
        self.assertEqual(status[st._key(p)], st.FILE_KEEP_ORIGINAL)
        self.assertNotIn(st.FILE_KEEP_ORIGINAL, st.TRASHABLE)
        self.assertIn("인코딩", out)

    def test_html_cp949_with_and_without_meta(self):
        with_meta = self._write("m.html", ("<html><head><meta charset='euc-kr'></head><body><p>" + KO
                                           + "</p></body></html>").encode("cp949"))
        no_meta = self._write("n.html", ("<html><body><p>" + KO + "</p></body></html>").encode("cp949"))
        status, _out, sent = self._status([with_meta, no_meta])
        self.assertEqual(status[st._key(with_meta)], st.FILE_OK)
        self.assertEqual(status[st._key(no_meta)], st.FILE_OK)
        self.assertGreaterEqual(sent.count(KO), 2)


class M5DocxTest(_Run):
    def _docx(self):
        import docx
        return docx.Document()

    def test_header_footer_comment_extracted_and_labelled(self):
        d = self._docx()
        p = d.add_paragraph("본문")
        d.sections[0].header.paragraphs[0].text = "머리글 글"
        d.sections[0].footer.paragraphs[0].text = "바닥글 글"
        if hasattr(d, "add_comment"):
            d.add_comment(p.runs[0] if p.runs else p.add_run(""), text="메모 글", author="t")
        path = self.dir / "parts.docx"
        d.save(str(path))
        text = register.read_docx(path)
        self.assertIn("[머리글]\n머리글 글", text)
        self.assertIn("[바닥글]\n바닥글 글", text)
        if hasattr(d, "add_comment"):
            self.assertIn("메모 글", text)
        status, _out, _sent = self._status([path])
        self.assertEqual(status[st._key(path)], st.FILE_OK)

    def test_paragraph_plus_picture_kept(self):
        from PIL import Image
        png = self.dir / "p.png"
        Image.new("RGB", (100, 80), "red").save(png)
        d = self._docx()
        d.add_paragraph("설명")
        d.add_picture(str(png))
        path = self.dir / "pic.docx"
        d.save(str(path))
        status, out, _sent = self._status([path])
        self.assertEqual(status[st._key(path)], st.FILE_KEEP_ORIGINAL)
        self.assertIn("등록되지 않은 내용(그림)", out)

    def test_move_from_skipped_and_row_without_leading_space(self):
        from docx.oxml import parse_xml
        W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        d = self._docx()
        p = d.add_paragraph()
        p._p.append(parse_xml(f'<w:moveFrom {W} w:id="1" w:author="a"><w:r><w:t>옮기기 전</w:t></w:r></w:moveFrom>'))
        p._p.append(parse_xml(f'<w:moveTo {W} w:id="2" w:author="a"><w:r><w:t>옮긴 뒤</w:t></w:r></w:moveTo>'))
        t = d.add_table(rows=1, cols=2)
        t.cell(0, 1).text = "둘째 칸"
        path = self.dir / "mv.docx"
        d.save(str(path))
        text = register.read_docx(path)
        self.assertNotIn("옮기기 전", text)
        self.assertIn("옮긴 뒤", text)
        self.assertIn("\n둘째 칸", "\n" + text)
        self.assertFalse(any(line.startswith((" ", "|")) for line in text.splitlines()))


class M5OtherFormatsTest(_Run):
    def _png(self, size=(400, 300)):
        from PIL import Image
        png = self.dir / f"img{size[0]}.png"
        Image.new("RGB", size, (10, 200, 10)).save(png)
        return png

    def test_pptx_notes_kept(self):
        from pptx import Presentation
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "슬라이드 제목"
        slide.notes_slide.notes_text_frame.text = "발표자 노트 내용"
        path = self.dir / "n.pptx"
        prs.save(str(path))
        status, out, _sent = self._status([path])
        self.assertEqual(status[st._key(path)], st.FILE_KEEP_ORIGINAL)
        self.assertIn("슬라이드 노트", out)

    def test_pptx_picture_with_image_processing_off_kept(self):
        from pptx import Presentation
        from pptx.util import Inches
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = "그림 있는 슬라이드"
        slide.shapes.add_picture(str(self._png()), Inches(1), Inches(1))
        path = self.dir / "p.pptx"
        prs.save(str(path))
        status, _out, _sent = self._status([path])
        self.assertEqual(status[st._key(path)], st.FILE_KEEP_ORIGINAL)

    def test_xlsx_comment_kept_plain_ok(self):
        import openpyxl
        from openpyxl.comments import Comment
        wb = openpyxl.Workbook()
        wb.active["A1"] = "값"
        plain = self.dir / "plain.xlsx"
        wb.save(str(plain))
        wb.active["A1"].comment = Comment("셀 메모 내용", "t")
        commented = self.dir / "c.xlsx"
        wb.save(str(commented))
        status, _out, _sent = self._status([plain, commented])
        self.assertEqual(status[st._key(plain)], st.FILE_OK)
        self.assertEqual(status[st._key(commented)], st.FILE_KEEP_ORIGINAL)

    def test_pdf_image_rule_off_kept_size_filter_ok(self):
        import fitz
        path = self.dir / "img.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "PDF 본문 text")
        page.insert_image(fitz.Rect(72, 100, 112, 130), filename=str(self._png()))  # 작게 배치(크기 기준 미달)
        doc.save(str(path))
        doc.close()
        status, _out, _sent = self._status([path])  # 이미지 처리 꺼짐 -> 남김
        self.assertEqual(status[st._key(path)], st.FILE_KEEP_ORIGINAL)
        with mock.patch.object(register, "PROCESS_IMAGES", True):
            status2, _out2, _sent2 = self._status([path])  # 켜짐 + 크기 기준으로 건너뜀 -> 옮길 수 있음
        self.assertEqual(status2[st._key(path)], st.FILE_OK)

    def test_hwp_doc_ole_check(self):
        class FakeOle:
            def __init__(self, entries, data_size=0):
                self.entries, self.data_size = entries, data_size

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def listdir(self, streams=True, storages=True):
                return [e.split("/") for e in self.entries]

            def get_size(self, name):
                return self.data_size
        import olefile
        with mock.patch.object(olefile, "isOleFile", return_value=True):
            with mock.patch.object(olefile, "OleFileIO", return_value=FakeOle(["BodyText/Section0", "BinData/BIN0001.png"])):
                self.assertEqual(register.unstored_content(Path("a.hwp"), ".hwp"), ["그림·개체(BinData)"])
            with mock.patch.object(olefile, "OleFileIO", return_value=FakeOle(["WordDocument", "Data"], 100)):
                self.assertEqual(register.unstored_content(Path("a.doc"), ".doc"), ["그림·개체"])
            with mock.patch.object(olefile, "OleFileIO", return_value=FakeOle(["WordDocument"])):
                self.assertEqual(register.unstored_content(Path("a.doc"), ".doc"), [])


class LowConfirmTest(_Base):
    def test_zero_byte_unsupported_not_counted_as_kept(self):
        folder = self.dir / "z"
        folder.mkdir()
        (folder / "a.zip").write_bytes(b"")        # 0바이트 - 빈 파일로 옮김
        (folder / "b.zip").write_bytes(b"PK")      # 내용 있음 - 남김
        (folder / "c.txt").write_text("x", encoding="utf-8")
        app = make_app()
        app.process_images_var = FakeVar(False)
        app._trash_protected = lambda: st.Protected()
        with mock.patch.object(gui, "messagebox") as mb:
            mb.askyesnocancel.return_value = False
            app._confirm_trash_originals([folder])
            text = mb.askyesnocancel.call_args[0][1]
        self.assertIn(".zip 1개", text)
        self.assertIn("파일 3개", text)


if __name__ == "__main__":
    unittest.main()
