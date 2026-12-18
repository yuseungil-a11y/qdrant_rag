"""4.5.0 QA 최종 지적 회귀 시험(H2, M3, M4, L-a, L-c).

.docx는 시험 임시 폴더에서 python-docx로 직접 만든다. 네트워크 없음(가짜 MCP 세션), 휴지통 OS 호출은 가짜(임시 폴더 안).
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
from test_qa450_regressions import _Base  # noqa: E402
from test_gui_store_keys_retry import FakeVar, make_app  # noqa: E402
from test_upload_stop import _lines  # noqa: E402
import gui  # noqa: E402
import source_trash as st  # noqa: E402

try:
    import docx
    from docx.oxml import parse_xml
    HAVE_DOCX = True
except ImportError:  # pragma: no cover
    HAVE_DOCX = False

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


@unittest.skipUnless(HAVE_DOCX, "python-docx 없음")
class DocxExtractTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.dir = Path(self.tmpdir.name)

    def _save(self, d, name):
        p = self.dir / name
        d.save(str(p))
        return p

    def test_table_only(self):
        d = docx.Document()
        t = d.add_table(rows=2, cols=2)
        t.cell(0, 0).text = "계약금액 1억원"
        t.cell(1, 1).text = "중요 표 내용"
        text = register.read_docx(self._save(d, "t.docx"))
        self.assertIn("계약금액 1억원", text)
        self.assertIn("중요 표 내용", text)

    def test_document_order_and_nested(self):
        d = docx.Document()
        d.add_paragraph("첫 문단")
        t = d.add_table(rows=1, cols=2)
        t.cell(0, 0).text = "바깥 셀"
        inner = t.cell(0, 1).add_table(rows=1, cols=1)
        inner.cell(0, 0).text = "안쪽 표 셀"
        d.add_paragraph("마지막 문단")
        text = register.read_docx(self._save(d, "n.docx"))
        self.assertLess(text.index("첫 문단"), text.index("바깥 셀"))
        self.assertLess(text.index("바깥 셀"), text.index("안쪽 표 셀"))
        self.assertLess(text.index("안쪽 표 셀"), text.index("마지막 문단"))

    def test_merged_cell_not_duplicated(self):
        d = docx.Document()
        t = d.add_table(rows=2, cols=3)
        merged = t.cell(0, 0).merge(t.cell(1, 2))  # 가로·세로 병합(2x3 한 칸)
        merged.text = "병합된 제목"
        text = register.read_docx(self._save(d, "m.docx"))
        self.assertEqual(text.count("병합된 제목"), 1)

    def test_text_box_once(self):
        d = docx.Document()
        p = d.add_paragraph("본문")
        box = parse_xml(
            f'<w:r {W} xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
            'xmlns:v="urn:schemas-microsoft-com:vml">'
            '<mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><w:txbxContent><w:p><w:r><w:t>글상자 글</w:t>'
            '</w:r></w:p></w:txbxContent></w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape><v:textbox>'
            '<w:txbxContent><w:p><w:r><w:t>글상자 글</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict>'
            '</mc:Fallback></mc:AlternateContent></w:r>')
        p._p.append(box)
        text = register.read_docx(self._save(d, "box.docx"))
        self.assertIn("본문", text)
        self.assertEqual(text.count("글상자 글"), 1)

    def test_extra_extraction_error_falls_back_and_flags(self):
        d = docx.Document()
        d.add_paragraph("문단만")
        path = self._save(d, "x.docx")
        counter = {"stored": 0}
        token = register._STORED_COUNTER.set(counter)
        try:
            with mock.patch.object(register, "_docx_block_text", side_effect=ValueError("odd")):
                self.assertEqual(register.read_docx(path), "문단만")
        finally:
            register._STORED_COUNTER.reset(token)
        self.assertTrue(counter.get("docx_partial"))


@unittest.skipUnless(HAVE_DOCX, "python-docx 없음")
class H2NoTextTest(_Base):
    def _status(self, files):
        report, out = self._main(files)
        status, _n = st.summarize_run(report, register.classify_outcome)
        return report, status, out

    def test_picture_only_docx_and_img_only_html_kept(self):
        from PIL import Image
        png = self.dir / "p.png"
        Image.new("RGB", (60, 40), "red").save(png)
        d = docx.Document()
        d.add_picture(str(png))
        pic = self.dir / "pic.docx"
        d.save(str(pic))
        html = self.dir / "blank.html"
        html.write_text("<html><body><img src='a.png'></body></html>", encoding="utf-8")
        report, status, out = self._status([pic, html])
        for p in (pic, html):
            self.assertEqual(status[st._key(p)], st.FILE_NO_TEXT, p.name)
        retry, _ = st.retry_candidates(report["files"], status)
        self.assertEqual(retry, [])
        self.assertIn("글자를 뽑지 못해", out)

    def test_table_only_docx_now_registered(self):
        d = docx.Document()
        d.add_table(rows=1, cols=1).cell(0, 0).text = "표 안의 글"
        p = self.dir / "t.docx"
        d.save(str(p))
        _report, status, _out = self._status([p])
        self.assertEqual(status[st._key(p)], st.FILE_OK)
        sent = str(self.session.calls)
        self.assertIn("표 안의 글", sent)

    def test_corrupt_docx_failed(self):
        p = self.dir / "broken.docx"
        p.write_bytes(b"not a zip")
        _report, status, _out = self._status([p])
        self.assertEqual(status[st._key(p)], st.FILE_FAILED)

    def test_docx_partial_kept(self):
        d = docx.Document()
        d.add_paragraph("문단")
        p = self.dir / "part.docx"
        d.save(str(p))
        with mock.patch.object(register, "_docx_block_text", side_effect=ValueError("odd")):
            _report, status, _out = self._status([p])
        self.assertEqual(status[st._key(p)], st.FILE_KEEP_ORIGINAL)

    def test_empty_rules(self):
        blank_txt = self.dir / "blank.txt"
        blank_txt.write_text("   \n\t", encoding="utf-8")
        zero_docx = self.dir / "zero.docx"
        zero_docx.write_bytes(b"")
        empty_doc = docx.Document()
        empty_docx = self.dir / "nothing.docx"
        empty_doc.save(str(empty_docx))
        _report, status, _out = self._status([blank_txt, zero_docx, empty_docx])
        self.assertEqual(status[st._key(blank_txt)], st.FILE_EMPTY)
        self.assertEqual(status[st._key(zero_docx)], st.FILE_EMPTY)
        self.assertEqual(status[st._key(empty_docx)], st.FILE_NO_TEXT)  # 0바이트가 아닌 docx는 '빈 파일'로 단정 안 함


class M4UnsupportedTest(_Base):
    def test_folder_with_unsupported_kept_registered_moved(self):
        folder = self.dir / "drop"
        folder.mkdir()
        good = folder / "ok.txt"
        good.write_text(_lines(2), encoding="utf-8")
        for name, data in (("data.zip", b"PK\x03\x04"), ("old.xls", b"\xd0\xcf"), ("mail.eml", b"Subject: x"),
                           ("pic.gif", b"GIF89a"), ("photo.png", b"\x89PNG")):
            (folder / name).write_bytes(data)
        report, _out = self._main([folder])
        status, _n = st.summarize_run(report, register.classify_outcome)
        moved, recycle = self._bin()
        lines = st.trash_after_registration([folder], report["files"], status, st.Protected(),
                                            can_recycle=lambda p, s: None, recycle=recycle)
        self.assertEqual(moved, ["ok.txt"])
        self.assertTrue(folder.exists())
        self.assertIn("저장소에 아무것도 들어가지 않음", "\n".join(lines))
        retry, _ = st.retry_candidates(report["files"], status)
        self.assertEqual(retry, [])  # 다시 보내도 결과가 같음

    def test_confirm_lists_unsupported_counts(self):
        folder = self.dir / "drop2"
        folder.mkdir()
        (folder / "a.txt").write_text("x", encoding="utf-8")
        (folder / "b.zip").write_bytes(b"x")
        (folder / "c.zip").write_bytes(b"x")
        (folder / "d.png").write_bytes(b"x")
        app = make_app()
        app.process_images_var = FakeVar(False)
        app._trash_protected = lambda: st.Protected()
        with mock.patch.object(gui, "messagebox") as mb:
            mb.askyesnocancel.return_value = False
            app._confirm_trash_originals([folder])
            text = mb.askyesnocancel.call_args[0][1]
        self.assertIn("남길 파일", text)
        self.assertIn(".zip 2개", text)
        self.assertIn(".png 1개", text)
        self.assertIn("옮겨도 되는 파일만 하나씩", text)
        self.assertIn("파일 4개", text)


class LaTest(unittest.TestCase):
    def test_top_level_hwnd_safe(self):
        app = make_app()  # 가짜 root에는 winfo_id가 없음 -> 예외 없이 None
        self.assertIsNone(app._top_level_hwnd())


if __name__ == "__main__":
    unittest.main()
