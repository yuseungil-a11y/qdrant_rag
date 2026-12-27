"""4.10.0 - 검색 품질 점검(search_quality.py + register.quality_search + gui 카드), 상단 FlowFrame, 버전 표기.
가짜 검색 함수·가짜 세션만 쓰고 서버·실제 사용자 폴더에는 닿지 않는다."""
import contextlib
import gc
import json
import os
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
import search_quality as sq  # noqa: E402
import ui_theme  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
FAKE_KEY = "sk-FAKE-quality-key-0123456789"
FAKE_URL = f"https://gw.test.invalid/mcp?key={FAKE_KEY}"
SECRET_Q, SECRET_DOC = "비밀질문내용", "비밀문서이름"


def hit(source, title=""):
    return {"content": "x", "metadata": {"source": source, "title": title}}


class Fail(Exception):
    def __init__(self, kind, retry_after=None):
        super().__init__(f"{SECRET_Q} {FAKE_URL}")
        self.kind, self.retry_after = kind, retry_after


class FakeStop:
    """threading.Event 대역 - 기다린 시간만 적고 실제로 쉬지 않는다."""

    def __init__(self):
        self.on, self.waits = False, []

    def is_set(self):
        return self.on

    def set(self):
        self.on = True

    def wait(self, seconds):
        self.waits.append(seconds)


def questions(n):
    return [sq.Question(f"질문{i}", f"문서{i}.pdf") for i in range(1, n + 1)]


class MatchTests(unittest.TestCase):
    def test_matches(self):
        meta = {"source": "C:\\자료\\2026_보고서 DOC-12.pdf", "title": "연간 보고"}
        for want in ("2026_보고서 doc-12.PDF", "2026_보고서 DOC-12", "연간  보고", "C:\\자료\\2026_보고서 DOC-12.pdf", "DOC-12"):
            self.assertTrue(sq.matches(meta, want), want)
        for want in ("DOC-1", "OC-12", "보고서", "12", "", "다른.pdf"):
            self.assertFalse(sq.matches(meta, want), want)
        self.assertFalse(sq.matches(None, "x"))

    def test_mac_decomposed_names(self):
        import unicodedata
        self.assertTrue(sq.matches({"source": unicodedata.normalize("NFD", "/a/보고서.pdf")}, "보고서.pdf"))

    def test_rank_is_first_hit(self):
        self.assertEqual(sq.find_rank([hit("a.pdf"), "junk", hit("b.pdf"), hit("b.pdf")], "b"), 3)
        self.assertIsNone(sq.find_rank([hit("a.pdf")], "b"))
        self.assertIsNone(sq.find_rank([], "b"))


class QuestionTests(unittest.TestCase):
    def test_auto_questions(self):
        docs = [("C:\\d\\운영_매뉴얼.pdf", ""), ("/other/운영_매뉴얼.pdf", ""), ("123.pdf", ""),
                ("(직접 입력) abc", "회의 정리"), ("", "")]
        self.assertEqual(set(sq.auto_questions(docs, 10)), {sq.Question("운영 매뉴얼", "운영_매뉴얼.pdf"),
                                                            sq.Question("회의 정리", "회의 정리")})
        many = [(f"문서가{i:03}.pdf", "") for i in range(100)]
        picked = sq.auto_questions(many, 10)
        self.assertEqual((len(picked), len(set(picked))), (10, 10))
        self.assertEqual(sq.auto_questions(many, 10), picked)
        self.assertEqual(len(sq.auto_questions(many, 0)), 1)

    def test_local_documents(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.txt").write_text("=== 원본: C:\\x\\가.pdf ===\n본문", encoding="utf-8")
            Path(d, "b.txt").write_text("다른 형식\n", encoding="utf-8")
            Path(d, "c.txt").write_bytes(b"\xff\xfe\x00")
            self.assertEqual(sq.local_documents(d), [("C:\\x\\가.pdf", "")])
            self.assertEqual(sq.local_documents(Path(d, "none")), [])

    def test_parse_text_and_roundtrip(self):
        text = "# 주석\n\na | b 질문 | 문서.pdf\n탭 질문\t이름|바.pdf\n"
        items = sq.parse_text(text)
        self.assertEqual(items, [sq.Question("a | b 질문", "문서.pdf"), sq.Question("탭 질문", "이름|바.pdf")])
        self.assertEqual(sq.parse_text(sq.to_text(items)), items)

    def test_errors_never_contain_content(self):
        bad = (SECRET_Q, f"{SECRET_Q} |", f"| {SECRET_DOC}", SECRET_Q * 100 + " | x",
               "\n".join(f"{SECRET_Q} | {i}" for i in range(sq.MAX_QUESTIONS + 1)))
        for text in bad:
            with self.assertRaises(sq.QualityError) as cm:
                sq.parse_text(text)
            self.assertNotIn(SECRET_Q, str(cm.exception))
            self.assertNotIn(SECRET_DOC, str(cm.exception))

    def test_read_file(self):
        want = [sq.Question("질문, 하나", "문서.pdf")]
        cases = {"a.csv": '질문,정답 문서\r\n"질문, 하나",문서.pdf\r\n'.encode("utf-8-sig"),
                 "b.csv": '"질문, 하나",문서.pdf\n'.encode("cp949"),
                 "c.txt": "질문, 하나 | 문서.pdf".encode("utf-16"),
                 "d.txt": "질문, 하나\t문서.pdf\r\n".encode("utf-8")}
        with tempfile.TemporaryDirectory() as d:
            for name, raw in cases.items():
                Path(d, name).write_bytes(raw)
                self.assertEqual(sq.read_file(Path(d, name)), want, name)
            for name, raw in {"one.csv": b"a\n", "big.txt": b"a" * (sq.MAX_FILE_BYTES + 1), "bin.txt": b"\x81\xff\xff"}.items():
                Path(d, name).write_bytes(raw)
                with self.assertRaises(sq.QualityError):
                    sq.read_file(Path(d, name))
            with self.assertRaises(sq.QualityError) as cm:
                sq.read_file(Path(d, f"{SECRET_DOC}.csv"))
            self.assertNotIn(SECRET_DOC, "".join(traceback.format_exception(cm.exception)))

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "sub", "q.json")
            self.assertEqual(sq.load_questions(path), ([], ""))
            self.assertTrue(sq.save_questions(questions(3), path))
            self.assertTrue(sq.save_questions(questions(2), path))
            self.assertEqual(sq.load_questions(path), (questions(2), ""))
            self.assertEqual([p.name for p in path.parent.iterdir()], ["q.json"])
            if os.name == "posix":
                self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
            path.write_text("x", encoding="utf-8")
            self.assertFalse(sq.save_questions(questions(1), path / "x.json"))  # 파일 아래에는 폴더를 못 만듦

    def test_damaged_file_kept_as_backup(self):
        broken = ("{", "[]", '{"items": [1]}', '{"items": [{"question": "a"}]}', "[" * 200_000, "\x00")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "q.json")
            for text in broken:
                path.write_text(text, encoding="utf-8")
                self.assertEqual(sq.load_questions(path), ([], sq.LOAD_DAMAGED))
                self.assertFalse(path.exists())
            backups = [p.read_text(encoding="utf-8") for p in Path(d).glob("*.bak")]
            self.assertEqual(sorted(backups), sorted(broken))  # 앞선 백업도 남음
            path.write_text("{", encoding="utf-8")
            with mock.patch.object(sq.os, "replace", side_effect=OSError):
                self.assertEqual(sq.load_questions(path), ([], sq.LOAD_UNREADABLE))
            self.assertTrue(path.exists())

    def test_hash_questions_survive_and_control_chars_removed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "h.csv")
            path.write_text("# 해시 질문,a.pdf\n\\# 역슬래시,b.pdf\n보통,c.pdf\n", encoding="utf-8")
            items = sq.read_file(path)
            self.assertEqual([q.question for q in items], ["# 해시 질문", "\\# 역슬래시", "보통"])
            self.assertEqual(sq.parse_text(sq.to_text(items)), items)
        self.assertEqual(sq.parse_text("# 주석 | a.pdf"), [])
        self.assertEqual(sq.parse_text("질\x00문\x1b[31m 둘\x7f | 문\x00서.pdf"), [sq.Question("질문[31m 둘", "문서.pdf")])
        self.assertEqual(sq.title_question("보고\x1b서.pdf", ""), sq.Question("보고서", "보고서.pdf"))
        with self.assertRaises(sq.QualityError):
            sq.parse_text("\x00 | a.pdf")

    def test_stored_outside_repo(self):
        self.assertNotIn(REPO, sq.questions_path().parents)


class RunTests(unittest.TestCase):
    def test_in_order_and_metrics(self):
        sent, ticks = [], iter([0, 0.1, 1, 1.2, 2, 2.3, 3, 3.4])
        answers = {"질문1": [hit("문서1.pdf")], "질문2": [hit("x"), hit("문서2.pdf")], "질문3": [], "질문4": [hit("x")]}

        def search(q):
            sent.append(q)
            return answers[q]
        report = sq.run_check(questions(4), search, FakeStop(), clock=lambda: next(ticks))
        self.assertEqual(sent, ["질문1", "질문2", "질문3", "질문4"])
        self.assertEqual([(r.no, r.rank, r.results, r.latency_ms) for r in report.rows],
                         [(1, 1, 1, 100), (2, 2, 2, 200), (3, None, 0, 300), (4, None, 1, 400)])
        s = sq.summarize(report.rows, 1)
        self.assertEqual((s["recall"], s["mrr"], s["zero"], s["avg_ms"], s["p95_ms"]), (0.25, 0.375, 1, 250, 400))
        self.assertEqual(sq.summarize(report.rows, 10)["recall"], 0.5)
        self.assertIsNone(sq.summarize([], 10)["recall"])

    def test_rate_limit_waits_then_continues(self):
        for retry_after, waited in ((7, 7), (0, 1), (None, 1)):
            calls, stop, notes = [], FakeStop(), []

            def search(q):
                calls.append(q)
                if len(calls) == 2:
                    raise Fail("rate_limited", retry_after)
                return [hit("문서1.pdf")]
            report = sq.run_check(questions(3), search, stop, lambda *a: notes.append(a))
            self.assertEqual(calls, ["질문1", "질문2", "질문2", "질문3"])
            self.assertEqual((stop.waits, report.aborted, report.errors, len(report.rows)), ([waited], "", 0, 3))
            self.assertIn((1, 3, waited), notes)

    def test_rate_limit_never_retries_forever(self):
        calls = []

        def always(q):
            calls.append(q)
            raise Fail("rate_limited", 1)
        self.assertEqual(sq.run_check(questions(3), always, FakeStop()).aborted, "rate_limited")
        self.assertEqual(len(calls), sq.MAX_RATE_RETRIES + 1)
        seen = {}

        def twice(q):
            seen[q] = seen.get(q, 0) + 1
            if seen[q] < 3:
                raise Fail("rate_limited", 1)
            return []
        stop = FakeStop()
        self.assertEqual(sq.run_check(questions(100), twice, stop).aborted, "rate_limited")
        self.assertEqual(len(stop.waits), sq.MAX_RATE_WAITS)

        def long_wait(_q):
            raise Fail("rate_limited", sq.MAX_RETRY_AFTER + 1)
        stop = FakeStop()
        self.assertEqual(sq.run_check(questions(2), long_wait, stop).aborted, "rate_limited")
        self.assertEqual(stop.waits, [])

    def test_stop(self):
        stop, calls = FakeStop(), []

        def search(q):
            calls.append(q)
            stop.set()
            return []
        report = sq.run_check(questions(5), search, stop)
        self.assertEqual((report.stopped, len(report.rows), len(calls)), (True, 1, 1))
        event = threading.Event()  # 한도 대기 중 중지하면 바로 끝난다

        def limited(_q):
            threading.Timer(0.05, event.set).start()
            raise Fail("rate_limited", 300)
        started = time.monotonic()
        self.assertTrue(sq.run_check(questions(2), limited, event).stopped)
        self.assertLess(time.monotonic() - started, 5)

    def test_errors_excluded_and_abort(self):
        def second(q):
            if q == "질문2":
                raise Fail("timeout")
            return []
        report = sq.run_check(questions(3), second, FakeStop())
        self.assertEqual((report.errors, [r.no for r in report.rows], report.aborted), (1, [1, 3], ""))

        def fail(kind):
            def search(_q):
                raise Fail(kind)
            return search
        report = sq.run_check(questions(50), fail("network"), FakeStop())
        self.assertEqual((report.errors, report.aborted), (sq.MAX_CONSECUTIVE_ERRORS, "errors"))
        self.assertEqual(sq.run_check(questions(50), fail("forbidden"), FakeStop()).errors, 1)
        self.assertNotIn(SECRET_Q, repr(report))


class CsvTests(unittest.TestCase):
    def test_exact_format(self):
        rows = [sq.Row(1, 2, 10, 35), sq.Row(3, None, 0, 7)]
        self.assertEqual(sq.csv_text(rows), "question_no,rank_found,results,latency_ms\r\n1,2,10,35\r\n3,,0,7\r\n")
        with tempfile.TemporaryDirectory() as d:
            sq.export_csv(Path(d, "r.csv"), rows)
            self.assertEqual(Path(d, "r.csv").read_bytes(), sq.csv_text(rows).encode("ascii"))
            with self.assertRaises(sq.QualityError):
                sq.export_csv(Path(d), rows)

    def test_out_of_range_rejected(self):
        for row in (sq.Row(0, 1, 1, 1), sq.Row(True, 1, 1, 1), sq.Row(1, 0, 1, 1), sq.Row(1, 1001, 1, 1),
                    sq.Row(1, 1, -1, 1), sq.Row(1, 1, 1, 1.5), sq.Row(1, 1, 1, 10 ** 7), sq.Row(1, SECRET_DOC, 1, 1),
                    sq.Row(1, 1, "=1+1", 1)):
            with self.assertRaises(sq.QualityError) as cm:
                sq.csv_text([row])
            self.assertNotIn(SECRET_DOC, str(cm.exception))
        with self.assertRaises(sq.QualityError):
            sq.csv_text([sq.Row(1, 1, 1, 1)] * 2)
        with self.assertRaises(sq.QualityError):
            sq.csv_text([])


class RegisterSearchTests(unittest.TestCase):
    def search(self, reply=None, error=None, store="mine", url=FAKE_URL):
        self.called = []

        class Session:
            async def __aenter__(s):
                return s

            async def __aexit__(s, *exc):
                return False

            async def initialize(s):
                pass

            async def call_tool(s, tool, args):
                self.called.append((tool, args))
                return reply

        @contextlib.asynccontextmanager
        async def client(_url, **_kw):
            if error is not None:
                raise error
            yield None, None, None

        with mock.patch.object(register, "streamablehttp_client", client), \
                mock.patch.object(register, "ClientSession", lambda r, w: Session()), \
                mock.patch.multiple(register, MCP_URL=url, MCP_URL_SHARED=url, MCP_URL_PROPOSAL=url):
            return register.quality_search(store, SECRET_Q)

    @staticmethod
    def reply(data, is_error=False):
        return SimpleNamespace(isError=is_error, structuredContent=data,
                               content=[SimpleNamespace(type="text", text=json.dumps(data))])

    def failure(self, **kw):
        with self.assertRaises(register.SearchCallError) as cm:
            self.search(**kw)
        text = "".join(traceback.format_exception(cm.exception))
        self.assertNotIn(SECRET_Q, text)
        self.assertNotIn(FAKE_KEY, text)
        return cm.exception

    def test_uses_existing_tool_per_store(self):
        for store, tool in (("mine", "qdrant_find_mine"), ("shared", "qdrant-find"), ("proposal", "qdrant_find_proposal")):
            self.assertIsInstance(self.search(self.reply({"result": []}), store=store), list)
            self.assertEqual([t for t, _a in self.called], [tool])

    def test_rejections_are_not_empty_results(self):
        e = self.failure(reply=self.reply({"ok": False, "reason": "rate_limited", "retry_after": 0}))
        self.assertEqual((e.kind, e.retry_after), ("rate_limited", 1))
        e = self.failure(reply=self.reply({"result": {"ok": False, "reason": "forbidden"}}))
        self.assertEqual(e.kind, "forbidden")

    def test_transport_failures(self):
        def http(status, headers=None):
            e = Exception(f"{FAKE_URL} {SECRET_Q}")
            e.response = SimpleNamespace(status_code=status, headers=headers or {})
            return ExceptionGroup("g", [e])
        e = self.failure(error=http(429, {"retry-after": "11.2"}))
        self.assertEqual((e.kind, e.retry_after), ("rate_limited", 12))
        self.assertEqual(self.failure(error=http(403)).kind, "forbidden")
        self.assertEqual(self.failure(error=OSError(FAKE_URL)).kind, "network")
        self.assertEqual(self.failure(url="").kind, "not_configured")


class TkCase(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", after_id)
        self.root.destroy()
        self.app = None
        gc.collect()

    def pump(self, until, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if until():
                return
            time.sleep(0.01)
        self.fail("시간 초과")


class GuiTests(TkCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for p in (mock.patch.object(sq, "data_dir", lambda: self.dir),
                  mock.patch.multiple(register, MCP_URL=FAKE_URL, MCP_URL_SHARED="", MCP_URL_PROPOSAL="")):
            p.start()
            self.addCleanup(p.stop)
        self.app = app = gui.App.__new__(gui.App)
        app.root, app.busy, app.logs = self.root, False, []
        app.log = app.logs.append
        self.body = tk.Frame(self.root)
        self.body.pack()
        app._build_quality_section(self.body)
        self.w = app.quality_widgets

    def status(self):
        return self.w["status"].cget("text")

    def visible_text(self):
        out, todo = [], [self.body]
        while todo:
            x = todo.pop()
            todo += x.winfo_children()
            if isinstance(x, (tk.Label, tk.Button)):
                out.append(str(x.cget("text")))
        return "\n".join(out)

    def user_mode(self, text):
        self.w["mode"].set("user")
        self.app._refresh_quality_mode()
        self.w["text"].insert("1.0", text)

    def test_nothing_runs_until_start_and_no_new_window(self):
        with mock.patch.object(register, "quality_search") as search, \
                mock.patch.object(register, "quality_my_documents") as docs:
            self.app._toggle_quality_panel()
            for mode in ("user", "auto"):
                self.w["mode"].set(mode)
                self.app._refresh_quality_mode()
            self.root.update()
            self.app._toggle_quality_panel()
        search.assert_not_called()
        docs.assert_not_called()
        self.assertFalse(self.w["panel"].winfo_manager())
        self.assertFalse([x for x in self.root.winfo_children() if isinstance(x, tk.Toplevel)])

    def test_auto_check_shows_easy_note_and_exports_numbers_only(self):
        self.assertIn("쉬운 점검", self.w["note"].cget("text"))
        docs = [(f"C:\\x\\{SECRET_DOC}.pdf", ""), ("다른문서.pdf", "")]
        with mock.patch.object(register, "quality_my_documents", return_value=docs), \
                mock.patch.object(register, "quality_search", return_value=[hit(f"C:\\x\\{SECRET_DOC}.pdf")]) as search:
            self.app.start_quality_check()
            self.assertTrue(self.app.busy)
            self.assertEqual((self.w["start"].cget("state"), self.w["stop"].cget("state")), ("disabled", "normal"))
            self.pump(lambda: not self.app.busy)
        self.assertEqual({c.args[0] for c in search.call_args_list}, {"mine"})
        self.assertIn("recall@10 50.0% (1/2)", self.w["result"].cget("text"))
        self.w["k"].set("5")
        self.assertIn("recall@5", self.w["result"].cget("text"))
        path = self.dir / "r.csv"
        with mock.patch.object(gui.filedialog, "asksaveasfilename", return_value=str(path)):
            self.app.export_quality_csv()
        text = path.read_text(encoding="ascii")
        self.assertRegex(text, r"^question_no,rank_found,results,latency_ms\n(\d+,\d*,\d+,\d+\n){2}$")
        for secret in (SECRET_DOC, FAKE_KEY):
            self.assertNotIn(secret, self.visible_text())
        self.assertEqual(self.app.logs, [])

    def test_stop_button(self):
        gate, calls = threading.Event(), []

        def search(_store, q):
            calls.append(q)
            gate.wait(5)
            return []
        self.user_mode("\n".join(f"q{i} | d{i}" for i in range(5)))
        with mock.patch.object(register, "quality_search", search):
            self.app.start_quality_check()
            self.pump(lambda: calls)
            self.app.start_quality_check()  # 겹쳐 누름 - 새로 시작하지 않음
            self.app.stop_quality_check()
            gate.set()
            self.pump(lambda: not self.app.busy)
        self.assertEqual(len(calls), 1)
        self.assertIn("중지했습니다", self.status())
        self.assertEqual(self.w["start"].cget("state"), "normal")

    def test_failures_show_fixed_text(self):
        self.user_mode(f"{SECRET_Q} | {SECRET_DOC}")
        with mock.patch.object(register, "quality_search", side_effect=Fail("forbidden")):
            self.app.start_quality_check()
            self.pump(lambda: not self.app.busy)
        self.assertIn("이 키로는", self.status())
        self.w["mode"].set("auto")
        with mock.patch.object(register, "quality_my_documents", side_effect=OSError(FAKE_URL)):
            self.app.start_quality_check()
            self.pump(lambda: not self.app.busy)
        self.assertIn("점검하지 못했습니다", self.status())
        for secret in (SECRET_Q, SECRET_DOC, FAKE_KEY):
            self.assertNotIn(secret, self.visible_text())
        self.assertEqual(self.app.logs, [])

    def test_not_started_when_unconfigured_busy_or_bad_input(self):
        with mock.patch.object(self.app, "_run_in_worker") as run:
            self.w["store"].set("shared")
            self.app.start_quality_check()
            self.assertIn("설정되지 않았습니다", self.status())
            self.w["store"].set("mine")
            self.user_mode("구분자 없음")
            self.app.start_quality_check()
            self.w["text"].delete("1.0", "end")
            self.app.start_quality_check()
            self.app.busy = True
            self.app.start_quality_check()
        run.assert_not_called()

    def test_questions_saved_locally_and_reloaded(self):
        self.user_mode("질문 하나 | 문서.pdf")
        self.app._save_quality_questions()
        saved = ([sq.Question("질문 하나", "문서.pdf")], "")
        self.assertEqual(sq.load_questions(), saved)
        self.w["text"].delete("1.0", "end")
        with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            self.app._save_quality_questions()  # 빈 목록 - 확인에서 아니요
        ask.assert_called_once()
        self.assertEqual(sq.load_questions(), saved)
        self.app._toggle_quality_panel()
        self.assertEqual(self.w["text"].get("1.0", "end").strip(), "질문 하나 | 문서.pdf")

    def test_damaged_list_is_announced(self):
        sq.questions_path().write_text("{", encoding="utf-8")
        self.app._toggle_quality_panel()
        self.assertIn(".bak", self.status())

    def test_shared_auto_check_asks_first(self):
        register.MCP_URL_SHARED = register.MCP_URL_PROPOSAL = FAKE_URL  # setUp의 patch가 되돌림
        for store in ("shared", "proposal"):
            self.w["store"].set(store)
            self.app._refresh_quality_mode()
            self.assertIn("개인 저장소에만 등록한 문서 제목도 검색어로 이 저장소에 전송될 수 있습니다",
                          self.w["note"].cget("text"))
            with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask, \
                    mock.patch.object(self.app, "_run_in_worker") as run:
                self.app.start_quality_check()
                run.assert_not_called()
                self.assertFalse(self.app.busy)
                self.assertIn("개인 저장소에만 등록한 문서 제목도", ask.call_args.args[1])
                ask.return_value = True
                self.app.start_quality_check()
                run.assert_called_once()
            self.app._quality_done(sq.Report(total=0))
        with mock.patch.object(gui.messagebox, "askyesno") as ask, mock.patch.object(self.app, "_run_in_worker"):
            self.w["store"].set("mine")
            self.app.start_quality_check()
        ask.assert_not_called()

    def test_my_storage_failure_text_is_korean(self):
        for kind, want in (("rate_limited", "7초 뒤"), ("forbidden", "이 키로는"), ("tool_error", "처리하지 못했습니다")):
            text = self.app._search_failure_text(register.SearchCallError(kind, 7 if kind == "rate_limited" else None))
            self.assertIn(want, text)
            self.assertNotIn(kind, text)
            self.assertNotIn("SearchCallError", text)

    def test_no_toplevel_or_grab_in_quality_code(self):
        text = (REPO / "gui.py").read_text(encoding="utf-8")
        part = text[text.index("# 4.10.0: 검색 품질 점검. 로직"):text.index("def open_self_service_key_dialog")]
        for name in ("Toplevel", "grab_set", "focus_force", "self.log(", "print("):
            self.assertNotIn(name, part)


class FlowFrameTests(TkCase):
    def build(self, width):
        self.root.deiconify()
        self.root.geometry(f"{width}x300")
        flow = ui_theme.FlowFrame(self.root)
        flow.pack(fill="x")
        return flow

    def check(self, flow):
        self.root.update()
        self.root.update()
        boxes = [(w.winfo_x(), w.winfo_y(), w.winfo_x() + w.winfo_width(), w.winfo_y() + w.winfo_height())
                 for w in flow.visible_widgets()]
        for i, a in enumerate(boxes):
            self.assertLessEqual(a[2], flow.winfo_width())
            self.assertLessEqual(a[3], flow.winfo_height())
            for b in boxes[i + 1:]:
                self.assertFalse(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3], (a, b))
        return boxes

    def test_one_row_when_wide_wraps_when_narrow(self):
        flow = self.build(900)
        for i in range(5):
            flow.add(tk.Label(flow, text=f"상태 항목 번호 {i}"))
        boxes = self.check(flow)
        self.assertEqual(len({b[1] for b in boxes}), 1)
        one_row = flow.winfo_height()
        self.root.geometry("260x300")
        boxes = self.check(flow)
        self.assertGreater(len({b[1] for b in boxes}), 1)
        self.assertGreater(flow.winfo_height(), one_row)
        self.root.geometry("900x300")
        self.check(flow)
        self.assertEqual(flow.winfo_height(), one_row)

    def test_long_label_wraps_and_hide_show_reflows(self):
        flow = self.build(400)
        first = tk.Label(flow, text="짧음")
        long = tk.Label(flow, text="", justify="left")
        last = tk.Label(flow, text="끝")
        flow.add(first)
        flow.add(long, wrap=True, visible=False)
        flow.add(last)
        self.check(flow)
        small = flow.winfo_height()
        long.config(text="아주 긴 안내 문구 " * 20)
        flow.show(long)
        self.check(flow)
        self.assertGreater(flow.winfo_height(), small)
        self.assertEqual(flow.visible_widgets(), [first, long, last])  # 순서 유지
        flow.hide(long)
        self.check(flow)
        self.assertEqual(flow.winfo_height(), small)
        self.assertFalse(long.winfo_ismapped())


class ReleaseTextTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(gui.APP_VERSION, "4.10.0")
        for name in ("README.md", "CHANGELOG.md"):
            self.assertIn("4.10.0", (REPO / name).read_text(encoding="utf-8"), name)

    def test_server_concept_wording(self):
        import re
        for path in (*REPO.glob("*.py"), REPO / "README.md"):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"서버 개념 기능(?!\(온톨로지\))", text), path.name)


if __name__ == "__main__":
    unittest.main()
