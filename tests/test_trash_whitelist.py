"""4.5.0 QA 4차 - 휴지통 이동 허용 목록(source_trash.trash_whitelist_reason)과 자동 재전송 성공 경로의 남김 표시(H5).

시험 파일은 임시 폴더에서 실제 라이브러리(python-docx, PyMuPDF, python-pptx, openpyxl)로 만든다. 휴지통 OS 호출은 가짜.
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
import source_trash as st  # noqa: E402

KO = "계약 금액 일억 원"


class WhitelistTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.dir = Path(self.tmpdir.name)

    def _f(self, name, data: bytes):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def _png(self):
        from PIL import Image
        p = self.dir / "img.png"
        Image.new("RGB", (200, 150), "red").save(p)
        return p

    def ok(self, p):
        self.assertIsNone(st.trash_whitelist_reason(p), p.name)

    def kept(self, p, part=""):
        why = st.trash_whitelist_reason(p)
        self.assertIsNotNone(why, p.name)
        if part:
            self.assertIn(part, why)

    # --- 빈 파일·텍스트 ---
    def test_zero_byte_any_type(self):
        for name in ("a.pptx", "b.xlsx", "c.png", "d.zip", "e.txt"):
            self.ok(self._f(name, b""))

    def test_text(self):
        self.ok(self._f("a.txt", KO.encode("utf-8")))
        self.ok(self._f("b.txt", KO.encode("cp949")))
        self.ok(self._f("c.md", KO.encode("utf-16")))
        self.kept(self._f("d.txt", bytes(range(128, 256)) * 3), "인코딩")

    # --- docx ---
    def _docx(self, build=None, name="a.docx"):
        import docx
        d = docx.Document()
        d.add_paragraph("본문")
        if build:
            build(d)
        p = self.dir / name
        d.save(str(p))
        return p

    def test_docx_plain_and_header_ok(self):
        self.ok(self._docx())
        self.ok(self._docx(lambda d: setattr(d.sections[0].header.paragraphs[0], "text", "머리글"), "h.docx"))

    def test_docx_picture_kept(self):
        png = self._png()
        self.kept(self._docx(lambda d: d.add_picture(str(png)), "pic.docx"), "등록되지 않는")

    def _add_entry(self, src: Path, name: str, data: bytes, dst_name: str, replace: dict | None = None) -> Path:
        dst = self.dir / dst_name
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
            for item in zin.infolist():
                content = zin.read(item.filename)
                if replace and item.filename in replace:
                    content = replace[item.filename](content)
                zout.writestr(item, content)
            if name:
                zout.writestr(name, data)
        return dst

    def test_docx_extra_parts_kept(self):
        base = self._docx()
        for part in ("word/charts/chart1.xml", "word/embeddings/oleObject1.bin", "word/diagrams/data1.xml",
                     "word/glossary/document.xml", "word/afchunk.mht", "word/activeX/activeX1.xml"):
            self.kept(self._add_entry(base, part, b"<x/>", part.replace("/", "_") + ".docx"), "등록되지 않는")

    def test_docx_custom_xml_with_text_kept(self):
        base = self._docx()
        self.kept(self._add_entry(base, "customXml/item9.xml", b"<root><v>secret text</v></root>", "cx.docx"))

    def test_docx_risky_tag_kept(self):
        base = self._docx()
        math = self._add_entry(base, "", b"", "math.docx", replace={
            "word/document.xml": lambda b: b.replace(b"</w:body>", b'<m:oMath xmlns:m="x"/></w:body>')})
        self.kept(math, "oMath")

    def test_docx_corrupt_fail_closed(self):
        self.kept(self._f("bad.docx", b"PK\x03\x04garbage"), "확인하지 못해")

    # --- pdf ---
    def _pdf(self, name, build=None, text=True):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), "PDF text")
        if build:
            build(doc, page)
        p = self.dir / name
        doc.save(str(p))
        doc.close()
        return p

    def test_pdf_text_only_ok(self):
        self.ok(self._pdf("t.pdf"))

    def test_pdf_kept_cases(self):
        import fitz
        png = self._png()
        self.kept(self._pdf("img.pdf", lambda d, p: p.insert_image(fitz.Rect(72, 100, 92, 115), filename=str(png))),
                  "그림")
        self.kept(self._pdf("annot.pdf", lambda d, p: p.add_text_annot((100, 100), "메모")), "주석")

        def widget(d, p):
            w = fitz.Widget()
            w.field_name, w.field_type, w.rect = "f1", fitz.PDF_WIDGET_TYPE_TEXT, fitz.Rect(72, 200, 200, 220)
            p.add_widget(w)
        self.kept(self._pdf("form.pdf", widget))
        self.kept(self._pdf("att.pdf", lambda d, p: d.embfile_add("a.txt", b"attached")), "첨부")
        self.kept(self._pdf("empty.pdf", text=False), "글자층")
        enc = self.dir / "enc.pdf"
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "secret")
        doc.save(str(enc), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
        doc.close()
        self.kept(enc, "암호")

    # --- 그 밖의 형식은 항상 남김 ---
    def test_other_formats_kept(self):
        from pptx import Presentation
        from pptx.util import Inches
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        group = slide.shapes.add_group_shape()
        group.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1)).text_frame.text = "그룹 안 글"
        pptx = self.dir / "group.pptx"
        prs.save(str(pptx))
        import openpyxl
        wb = openpyxl.Workbook()
        wb.active["A1"] = 1
        wb.active["A2"] = "=A1*2"
        xlsx = self.dir / "f.xlsx"
        wb.save(str(xlsx))
        for p in (pptx, xlsx, self._f("a.html", b"<p>x</p>"), self._png(), self._f("a.hwp", b"x"),
                  self._f("a.doc", b"x"), self._f("a.zip", b"PK")):
            self.kept(p, "원본 삭제 대상이 아니라")

    def test_exception_fails_closed(self):
        p = self._f("a.txt", b"hello")
        with mock.patch.object(st, "_trash_whitelist_reason", side_effect=RuntimeError("x")):
            self.kept(p, "확인하지 못해")

    # --- 계획에 반영 ---
    def test_plan_moves_only_whitelisted(self):
        folder = self.dir / "drop"
        folder.mkdir()
        txt = folder / "a.txt"
        txt.write_text("본문", encoding="utf-8")
        from pptx import Presentation
        deck = folder / "b.pptx"
        Presentation().save(str(deck))
        status = {st._key(txt): st.FILE_OK, st._key(deck): st.FILE_OK}
        moved = []

        def recycle(paths):
            for p in paths:
                moved.append(Path(p).name)
                Path(p).rename(self.dir / Path(p).name)
        lines = st.trash_after_registration([folder], [txt, deck], status, st.Protected(),
                                            can_recycle=lambda p, s: None, recycle=recycle)
        self.assertEqual(moved, ["a.txt"])
        self.assertTrue(deck.exists())
        self.assertIn("원본 삭제 대상이 아니라 남김", "\n".join(lines))


class H5RetryKeepMarksTest(unittest.TestCase):
    def _o(self, counter_extra=None):
        counter = {"stored": 0, "by_store": {"t": 0}, "failed_items": {"t": 1}, "uncertain": set()}
        counter.update(counter_extra or {})
        return {"path": Path("x.txt"), "counter": counter, "error": TimeoutError(), "tools": ["t"]}

    def test_resend_counter_marks_apply(self):
        for mark in st.KEEP_MARKS:
            report = {"files": [Path("x.txt")], "outcomes": [self._o()],
                      "retried_ok": {Path("x.txt"): {"stored": 3, mark: True}}}
            status, n = st.summarize_run(report, register.classify_outcome)
            self.assertEqual(status[st._key(Path("x.txt"))], st.FILE_KEEP_ORIGINAL, mark)
            self.assertEqual(n, 1)

    def test_first_counter_marks_apply(self):
        report = {"files": [Path("x.txt")], "outcomes": [self._o({"lossy_decode": True})],
                  "retried_ok": {Path("x.txt"): {"stored": 3}}}
        status, _ = st.summarize_run(report, register.classify_outcome)
        self.assertEqual(status[st._key(Path("x.txt"))], st.FILE_KEEP_ORIGINAL)

    def test_clean_resend_ok(self):
        report = {"files": [Path("x.txt")], "outcomes": [self._o()], "retried_ok": {Path("x.txt"): {"stored": 3}}}
        status, _ = st.summarize_run(report, register.classify_outcome)
        self.assertEqual(status[st._key(Path("x.txt"))], st.FILE_OK)

    def test_auto_retry_records_counter(self):
        """register.auto_retry_failed가 재전송 결과 counter(표시 포함)를 ok_paths에 넘긴다."""
        import asyncio
        import contextlib
        import io
        from test_upload_stop import _ok

        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.txt"
            f.write_bytes(bytes(range(128, 256)) * 3)  # 디코딩 손실 -> lossy_decode 표시

            class S:
                async def call_tool(self, name, args):
                    return _ok()

            async def open_sessions(stack, targets):
                return [(S(), tool) for tool, _u in targets]
            ok_paths = {}
            outcome = {"path": f, "counter": {"stored": 0, "by_store": {}, "failed_items": {"qdrant_store_mine": 1},
                                              "uncertain": set(), "error_kinds": {}},
                       "error": TimeoutError("t"), "tools": ["qdrant_store_mine"]}
            with mock.patch.object(register, "EXTRACTED_TEXT_DIR", Path(d) / "dump"), \
                    contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(register.auto_retry_failed([outcome], [("qdrant_store_mine", "u")], None,
                                                       open_sessions=open_sessions, delays=(0,), ok_paths=ok_paths))
            self.assertIn(f, ok_paths)
            status, _ = st.summarize_run({"files": [f], "outcomes": [outcome], "retried_ok": ok_paths},
                                         register.classify_outcome)
            self.assertEqual(status[st._key(f)], st.FILE_KEEP_ORIGINAL)


if __name__ == "__main__":
    unittest.main()
