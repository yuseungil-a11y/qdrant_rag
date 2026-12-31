"""4.11.0 - 점검 결과·피드백 보내기(quality_send.py)와 엑셀 읽기(xlsx_lite.py). 가짜 호출만 쓴다."""
import io
import sys
import tempfile
import traceback
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import quality_send as qs  # noqa: E402
import register  # noqa: E402
import search_quality as sq  # noqa: E402
import xlsx_lite  # noqa: E402

SECRET = "비밀내용"


def row(no=1, rank=1, results=10, latency=5):
    return SimpleNamespace(no=no, rank=rank, results=results, latency_ms=latency, question=SECRET)


class ArgsTests(unittest.TestCase):
    def test_eval_items_exact_keys(self):
        args = qs.eval_args("shared", "auto", 10, [row(), row(3, None, 0, 12.6), row(4, 2, 2, None)], "0a1b2c3d")
        self.assertEqual(args, {"store": "shared", "check": "auto", "k": 10, "set_id": "0a1b2c3d", "items": [
            {"question_no": 1, "rank_found": 1, "results": 10, "latency_ms": 5},
            {"question_no": 3, "rank_found": None, "results": 0, "latency_ms": 13},
            {"question_no": 4, "rank_found": 2, "results": 2, "latency_ms": None}]})
        self.assertIsNotNone(qs.eval_args("mine", "custom", 1000, [row(1_000_000, 1000, 10_000, 9_999_999)], None))

    def test_eval_rejects_out_of_range(self):
        ok = dict(store="mine", check="auto", k=10, rows=[row()], set_id=None)
        self.assertIsNotNone(qs.eval_args(**ok))
        for change in (dict(store="x"), dict(store=None), dict(check="user"), dict(k=0), dict(k=1001), dict(k=True),
                       dict(k=10.0), dict(rows=[]), dict(rows=[row(), row()]), dict(rows=[row(0)]), dict(rows=[row(True)]),
                       dict(rows=[row(1_000_001)]), dict(rows=[row(rank=0)]), dict(rows=[row(rank=1001, results=5000)]),
                       dict(rows=[row(rank=3, results=2)]), dict(rows=[row(results=-1)]), dict(rows=[row(results=10_001)]),
                       dict(rows=[row(latency=-1)]), dict(rows=[row(latency=10 ** 7)]), dict(rows=[row(latency=True)]),
                       dict(rows=[row(latency=float("nan"))]), dict(rows=[row(latency="5")]),
                       dict(rows=[row(i) for i in range(1, 10_002)]), dict(set_id="0A1B2C3D"), dict(set_id="0a1b2c3"),
                       dict(set_id="0a1b2c3d\n"), dict(set_id=12345678)):
            self.assertIsNone(qs.eval_args(**{**ok, **change}), change.keys())

    def test_feedback(self):
        self.assertEqual(qs.feedback_args("mine", "wrong", "other"),
                         {"store": "mine", "rating": "wrong", "reason": "other", "count": 1})
        self.assertIsNotNone(qs.feedback_args("mine", "correct", None, 20))
        for args in (("mine", "correct", "other"), ("mine", "bad", None), ("mine", "wrong", SECRET), ("x", "wrong", None),
                     ("mine", "wrong", None, 0), ("mine", "wrong", None, 21), ("mine", "wrong", None, True)):
            self.assertIsNone(qs.feedback_args(*args), args)

    def test_eval_problem(self):
        def report(rows, errors=0, **kw):
            return sq.Report(total=kw.pop("total", rows + errors), rows=[sq.Row(i, 1, 1, 1) for i in range(1, rows + 1)],
                             errors=errors, **kw)
        self.assertEqual(qs.eval_problem(report(9, 1)), "")  # 정확히 10%는 보냄
        self.assertIn("10%", qs.eval_problem(report(89, 11)))
        for bad in (report(5, stopped=True), report(5, aborted="errors"), report(5, total=6), report(0)):
            self.assertIn("끝까지", qs.eval_problem(bad))


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.reply, self.t, self.fp = [], {"ok": True, "accepted": True}, 100.0, "a"

        def call(store, tool, args):
            self.calls.append((store, tool))
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply
        self.sender = qs.Sender(call, lambda store: {qs.EVAL_TOOL, qs.FEEDBACK_TOOL, "x"}, lambda store: self.fp, lambda: self.t)

    def send(self, reply, tool=qs.EVAL_TOOL):
        self.reply = reply
        return self.sender.send("mine", tool, {}, self.fp)

    def test_only_accepted_is_ok(self):
        self.assertEqual(self.send({"ok": True, "accepted": True}).kind, "ok")
        for reply in ({"ok": True}, {"ok": 1, "accepted": True}, {}, None, "x"):
            self.assertEqual(self.send(reply).kind, "unknown")

    def test_rate_limited_blocks_that_tool_until_time_passes(self):
        for value, wait in ((0, 1), (1.2, 2), (None, 60), (10 ** 400, 24 * 3600)):
            self.assertEqual(qs.parse_response({"ok": False, "reason": "rate_limited", "retry_after": value}).retry_after, wait)
        self.assertEqual(self.send({"ok": False, "reason": "rate_limited", "retry_after": 42}).retry_after, 42)
        self.t += 41
        self.assertEqual(self.send({"ok": True, "accepted": True}).kind, "rate_limited")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.send({"ok": True, "accepted": True}, qs.FEEDBACK_TOOL).kind, "ok")
        self.t += 1
        self.assertEqual(self.send({"ok": True, "accepted": True}).kind, "ok")

    def test_changed_store_not_called(self):
        self.assertEqual(self.sender.send("mine", qs.EVAL_TOOL, {}, "other").kind, qs.K_CHANGED)
        self.assertEqual(self.calls, [])

    def test_too_old_uses_later_of_two_clocks(self):
        for mono, wall, old in ((300, 300, False), (301, 0, True), (0, 301, True), (10, -9999, False)):
            with mock.patch.object(qs, "stamp", return_value=(100.0 + mono, 1000.0 + wall)):
                self.assertIs(qs.too_old((100.0, 1000.0)), old)

    def test_visibility(self):
        self.assertFalse(self.sender.visible("mine", qs.EVAL_TOOL))  # 확인 전
        self.sender.find_tools("mine")
        self.sender.find_tools("shared")
        self.assertTrue(self.sender.visible("mine", qs.EVAL_TOOL))
        self.send(register.ConceptToolError("unknown_tool", SECRET), qs.FEEDBACK_TOOL)
        self.assertFalse(self.sender.visible("mine", qs.FEEDBACK_TOOL))
        self.assertTrue(self.sender.visible("mine", qs.EVAL_TOOL))
        self.send({"ok": False, "reason": "forbidden"})
        self.assertFalse(self.sender.visible("mine", qs.EVAL_TOOL))
        self.assertTrue(self.sender.visible("shared", qs.EVAL_TOOL))
        self.fp = "b"  # 키를 바꿈 - 다시 확인
        self.sender.find_tools("mine")
        self.assertTrue(self.sender.visible("mine", qs.EVAL_TOOL))

    def test_failures_do_not_leak_or_raise(self):
        with self.assertNoLogs(level="INFO"):
            for reply in (OSError(SECRET), register.ConceptToolError("timeout", SECRET),
                          {"ok": False, "reason": SECRET, "message": SECRET}):
                result = self.send(reply)
                self.assertNotIn(SECRET, repr(result) + result.text)
        self.assertEqual(result.kind, "error")
        broken = qs.Sender(tools_fn=mock.Mock(side_effect=OSError(SECRET)), fp_fn=lambda s: "")
        broken.find_tools("mine")
        self.assertFalse(broken.visible("mine", qs.EVAL_TOOL))

    def test_default_call_reuses_concept_tool(self):
        with mock.patch.object(register, "call_concept_tool", return_value={"ok": True, "accepted": True}) as call, \
                mock.patch.object(register, "MCP_URL", "https://gw.test.invalid/mcp?key=k"):
            self.assertEqual(qs.Sender().send("mine", qs.FEEDBACK_TOOL, {"a": 1}, qs.Sender().fingerprint("mine")).kind, "ok")
        self.assertEqual(call.call_args.args, ("mine", qs.FEEDBACK_TOOL, {"a": 1}))
        self.assertIs(call.call_args.kwargs["require_listed"], True)


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def workbook(sheet, strings=None, replace=None, extra=()):
    """xlsx_lite.build 결과의 부품을 바꿔 시험용 파일을 만든다."""
    parts = {"xl/worksheets/sheet1.xml": f'<worksheet xmlns="{MAIN}"><sheetData>{sheet}</sheetData></worksheet>'}
    if strings is not None:
        parts["xl/sharedStrings.xml"] = f'<sst xmlns="{MAIN}">{strings}</sst>'
    parts.update(replace or {})
    base = zipfile.ZipFile(io.BytesIO(xlsx_lite.build([("a", "b")])))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in base.namelist():
            z.writestr(name, parts.pop(name, None) or base.read(name))
        for name, data in (*parts.items(), *extra):
            z.writestr(name, data)
    return out.getvalue()


class XlsxTests(unittest.TestCase):
    def rows(self, raw, n=100):
        return [row[1:] for row in xlsx_lite.read_rows(raw, n)]

    def refused(self, raw):
        with self.assertRaises(xlsx_lite.XlsxError) as cm:
            self.rows(raw)
        self.assertNotIn(SECRET, "".join(traceback.format_exception(cm.exception)))
        return str(cm.exception)

    def test_cell_kinds(self):
        sheet = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1"><v>9</v></c></row>'
                 '<row r="2"/><row r="3"><c r="B3"><v>12345</v></c><c r="A3" t="inlineStr"><is><t>인라인</t></is></c></row>'
                 '<row r="4"><c r="A4" t="str"><f>CONCAT("x")</f><v>수식 값</v></c><c r="B4"><v>1.2345E4</v></c></row>'
                 '<row><c t="inlineStr"><is><t>위치 없음</t></is></c><c><v>2.5</v></c></row>'
                 '<row r="6"><c r="B6" t="e"><v>#N/A</v></c><c r="AA6"><v>1</v></c></row>')
        strings = '<si><t>질</t></si><si><r><t>정</t></r><r><t xml:space="preserve">답 _x0041_</t></r><rPh><t>후리</t></rPh></si>'
        self.assertEqual(self.rows(workbook(sheet, strings)),
                         [("질", "정답 A"), ("인라인", "12345"), ("수식 값", "12345"), ("위치 없음", "2.5")])
        self.assertEqual(len(self.rows(workbook(sheet, strings), 2)), 2)

    def test_dtd_and_bombs_refused(self):
        dtd = f'<!DOCTYPE x [<!ENTITY a "{SECRET}">]><worksheet xmlns="{MAIN}"><sheetData/></worksheet>'
        for part in ("xl/worksheets/sheet1.xml", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/sharedStrings.xml"):
            self.assertIn("DTD", self.refused(workbook("", "", {part: dtd})), part)
        big = workbook("", replace={"xl/worksheets/sheet1.xml": b" " * (xlsx_lite.MAX_PART_BYTES + 1)})
        self.assertLess(len(big), 100_000)
        self.assertIn("너무 큽니다", self.refused(big))
        self.assertIn("항목", self.refused(workbook("", extra=[(f"x{i}", "") for i in range(xlsx_lite.MAX_ENTRIES)])))
        # 적힌 크기를 속인 파일: 중앙 목록의 원래 크기를 10으로 바꿈
        info = zipfile.ZipFile(io.BytesIO(big)).getinfo("xl/worksheets/sheet1.xml")
        self.refused(big.replace(info.file_size.to_bytes(4, "little"), (10).to_bytes(4, "little")))

    def test_too_many_or_too_deep_elements_refused(self):
        self.assertIn("복잡", self.refused(workbook("<a>" * 100 + "</a>" * 100)))
        self.assertEqual(self.rows(workbook("<a>" * 60 + "</a>" * 60)), [])
        self.assertIn("복잡", self.refused(workbook("<row/>" * (xlsx_lite.MAX_ELEMENTS + 1))))

    def test_row_numbers(self):
        cell = '<c t="inlineStr"><is><t>a</t></is></c>'
        raw = workbook(f'<row r="2">{cell}</row><row r="5"/><row>{cell}</row><row r="x">{cell}</row>')
        self.assertEqual([row[0] for row in xlsx_lite.read_rows(raw, 9)], [2, 6, 7])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "q.xlsx")
            path.write_bytes(xlsx_lite.build([("질문 (1열)", "정답 문서 (2열)"), ("a", "b"), ("", ""), (SECRET, "")]))
            with self.assertRaises(sq.QualityError) as cm:
                sq.read_file(path)
        self.assertEqual(str(cm.exception), "엑셀 4행에 질문 또는 정답 문서가 없습니다.")

    def test_header_variants(self):
        with tempfile.TemporaryDirectory() as d:
            for header, count in (("질문", 1), ("질문 (1열)", 1), ("QUESTION", 1), ("질문(1열)", 1), ("질문 (예산)", 2),
                                  ("질문이 뭐야?", 2)):
                for name, raw in (("q.xlsx", xlsx_lite.build([(header, "정답 문서 (2열)"), ("a", "b")])),
                                  ("q.csv", f"{header},정답 문서 (2열)\na,b\n".encode())):
                    path = Path(d, name)
                    path.write_bytes(raw)
                    self.assertEqual(len(sq.read_file(path)), count, (header, name))

    def test_broken_files(self):
        self.refused(b"")
        self.refused(b"\xd0\xcf\x11\xe0" + b"x" * 100)  # 암호가 걸린 엑셀(OLE)
        self.refused(workbook('<row><c t="s"><v>5</v></c></row>', "<si><t>a</t></si>"))
        self.refused(workbook("<row><c></row>"))
        self.refused(workbook('<row><c t="inlineStr"><is><t>' + "가" * 40_000 + "</t></is></c></row>"))
        rel = "http://schemas.openxmlformats.org/"
        for target in ('Type="x/chartsheet" Target="worksheets/sheet1.xml"',
                       'Type="x/worksheet" Target="http://e.invalid/a" TargetMode="External"',
                       'Type="x/worksheet" Target="../../../secret"'):
            self.refused(workbook("", replace={"xl/_rels/workbook.xml.rels":
                f'<Relationships xmlns="{rel}package/2006/relationships"><Relationship Id="rId1" {target}/></Relationships>'}))

    def test_read_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "q.xlsx")
            path.write_bytes(xlsx_lite.build([(" Question ", "정답"), ("# 질문 | 하나", "12345"), ("둘\x01"[:1], "나.pdf")]))
            self.assertEqual(sq.read_file(path), [sq.Question("# 질문 | 하나", "12345"), sq.Question("둘", "나.pdf")])
            path.write_bytes(xlsx_lite.build([("머리글 없음", "가.pdf")]))
            self.assertEqual(len(sq.read_file(path)), 1)
            path.write_bytes(xlsx_lite.build([("질문", "정답")] + [(f"q{i}", "d") for i in range(sq.MAX_QUESTIONS)]))
            self.assertEqual(len(sq.read_file(path)), sq.MAX_QUESTIONS)
            for rows in ([(SECRET, "")], [("질문", "정답")] + [(f"q{i}", "d") for i in range(sq.MAX_QUESTIONS + 1)]):
                path.write_bytes(xlsx_lite.build(rows))
                with self.assertRaises(sq.QualityError) as cm:
                    sq.read_file(path)
                self.assertNotIn(SECRET, str(cm.exception))
            path.write_bytes(b"PK" + b"x" * (sq.MAX_FILE_BYTES + 1))
            with self.assertRaises(sq.QualityError):
                sq.read_file(path)
            old = Path(d, "q.xls")
            old.write_bytes(b"x")
            with self.assertRaises(sq.QualityError) as cm:
                sq.read_file(old)
            self.assertIn(".xlsx", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
