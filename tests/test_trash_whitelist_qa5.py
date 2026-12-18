"""4.5.0 QA 5차 - 허용 목록 빈틈(W1 깨진 PDF 글자층, W2 글자 없는 쪽, W3 인라인 그림, W4 CP949로 잘못 풀린 다른 문자셋,
docx 이름 규칙 강화·필드/삭제 글/하이퍼링크). 시험 파일은 임시 폴더에서 PyMuPDF·python-docx로 만든다.
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
import source_trash as st  # noqa: E402

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


class _T(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.dir = Path(self.tmpdir.name)

    def kept(self, p, part=""):
        why = st.trash_whitelist_reason(p)
        self.assertIsNotNone(why, p.name)
        if part:
            self.assertIn(part, why)

    def ok(self, p):
        self.assertIsNone(st.trash_whitelist_reason(p), p.name)


class PdfTest(_T):
    def _save(self, doc, name):
        p = self.dir / name
        doc.save(str(p))
        doc.close()
        return p

    def test_w1_garbage_text_layer(self):
        import fitz
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "\ue001\ue002\ue003\ue004")  # 글꼴에 없는 글자 -> 점(·)으로만 남음
        self.kept(self._save(doc, "pua.pdf"), "깨져")
        # 실제 ToUnicode 없는 PDF는 사용자 정의 영역 글자를 돌려준다 - 판정 함수로 직접 확인
        self.assertEqual(st._pdf_char_kind("\ue001"), "bad")
        self.assertEqual(st._pdf_char_kind("\ufffd"), "bad")
        self.assertEqual(st._pdf_char_kind("\x07"), "bad")
        self.assertEqual(st._pdf_char_kind("가"), "real")
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "--- ... ;;; ,,, ''' --- ...")
        self.kept(self._save(doc, "punct.pdf"), "깨져")
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "Normal readable text 123, with punctuation.")
        self.ok(self._save(doc, "good.pdf"))

    def test_w2_every_page_needs_text(self):
        import fitz
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "page one text")
        sh = doc.new_page().new_shape()
        sh.draw_rect(fitz.Rect(100, 100, 400, 300))
        sh.finish(color=(0, 0, 0))
        sh.commit()
        self.kept(self._save(doc, "vector.pdf"), "2쪽")
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "page one")
        doc.new_page()  # 빈 쪽
        self.kept(self._save(doc, "blank2.pdf"), "글자층이 없는 쪽")
        doc = fitz.open()
        for i in range(2):
            doc.new_page().insert_text((72, 72), f"page {i + 1} text")
        self.ok(self._save(doc, "two.pdf"))

    def test_w3_inline_image(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "text with inline image")
        data = zlib.compress(bytes([255, 0, 0]) * 64 * 64)
        stream = b"q 300 0 0 300 100 300 cm BI /W 64 /H 64 /CS /RGB /BPC 8 /F /Fl ID " + data + b" EI Q"
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, stream)
        conts = page.get_contents()
        doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{c} 0 R" for c in conts + [xref]) + "]")
        p = self._save(doc, "inline.pdf")
        check = fitz.open(str(p))
        self.assertEqual(len(check[0].get_images(full=True)), 0)  # get_images로는 안 보이는 그림
        check.close()
        self.kept(p, "그림")

    def test_link_kept(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "see link")
        page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(72, 60, 200, 80), "uri": "https://example.invalid/x"})
        self.kept(self._save(doc, "link.pdf"), "링크")


class W4EncodingTest(_T):
    def test_foreign_cjk_lossy(self):
        samples = {
            "gb2312": "合同金额为一亿元，付款条件如下。交货期限为二零二六年十二月三十一日。".encode("gb2312"),
            "eucjp": "契約金額は一億円です。支払い条件は次のとおり。".encode("euc_jp"),
            "big5": "合約金額為一億元，付款條件如下。".encode("big5"),
        }
        for name, raw in samples.items():
            _text, lossy = register.decode_text_bytes(raw)
            self.assertTrue(lossy, name)
            p = self.dir / f"{name}.txt"
            p.write_bytes(raw)
            self.kept(p, "인코딩")

    def test_korean_with_some_hanja_ok(self):
        text = ("제1조(목적) 본 계약은 甲(발주자)과 乙(수급자) 간의 용역 계약에 관한 사항을 정함을 目的으로 한다. "
                "계약금액은 일억 원으로 하며 지급 조건은 별첨에 따른다.")
        for enc in ("cp949", "utf-8"):
            decoded, lossy = register.decode_text_bytes(text.encode(enc))
            self.assertFalse(lossy, enc)
            self.assertEqual(decoded, text)
        p = self.dir / "ko.txt"
        p.write_bytes(text.encode("cp949"))
        self.ok(p)

    def test_utf8_and_bom_unaffected(self):
        zh = "合同金额为一亿元，付款条件如下。"
        for raw in (zh.encode("utf-8"), zh.encode("utf-8-sig"), zh.encode("utf-16")):
            decoded, lossy = register.decode_text_bytes(raw)
            self.assertFalse(lossy)
            self.assertEqual(decoded, zh)


class DocxRulesTest(_T):
    def _docx(self, extra_xml=None, name="a.docx"):
        import docx
        from docx.oxml import parse_xml
        d = docx.Document()
        p = d.add_paragraph("본문")
        for x in extra_xml or []:
            p._p.append(parse_xml(x))
        path = self.dir / name
        d.save(str(path))
        return path

    def _rezip(self, src, name, data, dst):
        out = self.dir / dst
        with zipfile.ZipFile(src) as zi, zipfile.ZipFile(out, "w") as zo:
            for it in zi.infolist():
                zo.writestr(it, zi.read(it.filename))
            zo.writestr(name, data)
        return out

    def test_header_prefix_exact(self):
        base = self._docx()
        self.ok(base)
        for bad in ("word/headerEVIL/secret.bin", "word/header1.bin", "word/footer_x.xml", "word/theme/evil.bin",
                    "word/_rels/other.bin"):
            self.kept(self._rezip(base, bad, b"x", bad.replace("/", "_") + ".docx"), "등록되지 않는 부분")
        self.ok(self._rezip(base, "word/header3.xml", f"<w:hdr {W}/>".encode(), "h3.docx"))

    def test_fields_deletions_hyperlinks_kept(self):
        cases = {
            "instr.docx": [f'<w:r {W}><w:instrText> HYPERLINK "https://example.invalid/x" </w:instrText></w:r>'],
            "del.docx": [f'<w:del {W} w:id="1" w:author="a"><w:r><w:delText>지운 글</w:delText></w:r></w:del>'],
            "link.docx": [f'<w:hyperlink {W} w:anchor="x"><w:r><w:t>링크</w:t></w:r></w:hyperlink>'],
        }
        for name, xml in cases.items():
            self.kept(self._docx(xml, name), "등록되지 않는 내용")


if __name__ == "__main__":
    unittest.main()
