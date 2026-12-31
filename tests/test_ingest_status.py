"""4.10.0 - 등록 진행 상태(ingest_status.py + gui + register.open_concept_session). 가짜 세션·가짜 시계만 쓴다(통신 없음)."""
import asyncio
import contextlib
import gc
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
import concept_guard  # noqa: E402
import ingest_status as ig  # noqa: E402

FAKE_KEY = "sk-FAKE-ingest-key-0123456789"
FAKE_URL = f"https://gw.test.invalid/mcp?key={FAKE_KEY}"


def status(store="mine", **over):
    data = {"ok": True, "store": store, "server_rev": 3, "since_start_sec": 100, "saved_chunks": 1234,
            "last_save_age_sec": 1, "linked_chunks_rule": 56, "tag_calls": 2, "tag_links": 7, "tag_rejected": 1,
            "tag_last_age_sec": -1, "concept_enabled": True, "feature_available": True}
    data.update(over)
    return data


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds
        await asyncio.sleep(0)


class FakeServer:
    """session_factory 대역. status/report는 dict·예외·callable(). 호출은 (시각, 저장소, 도구, 인자)로 남긴다."""

    def __init__(self, clock, status_resp=None, report_resp=None, tools=(ig.STATUS_TOOL, ig.REPORT_TOOL), open_error=None):
        self.clock, self.tools, self.open_error = clock, tools, open_error
        self.status_resp = status_resp
        self.report_resp = {"ok": True, "accepted": True} if report_resp is None else report_resp
        self.calls, self.opened, self.closed = [], [], 0

    @contextlib.asynccontextmanager
    async def __call__(self, store):
        self.opened.append((self.clock(), store))
        if self.open_error is not None:
            raise self.open_error
        try:
            yield SimpleNamespace(list_tool_names=self._names, call=lambda tool, args: self._call(store, tool, args))
        finally:
            self.closed += 1

    async def _names(self):
        return set(self.tools)

    async def _call(self, store, tool, args):
        self.calls.append((self.clock(), store, tool, dict(args)))
        resp = self.status_resp if tool == ig.STATUS_TOOL else self.report_resp
        if resp is None:
            resp = status(store)
        if callable(resp):
            resp = resp()
        if isinstance(resp, BaseException):
            raise resp
        return resp

    def times(self, tool):
        return [t for t, _s, name, _a in self.calls if name == tool]


def run_monitor(server, clock, stores=("mine",), seconds=60.0, values=None, monitor=None):
    monitor = monitor or ig.IngestMonitor("4.10.0", session_factory=server, now_fn=clock, sleep_fn=clock.sleep)
    end = clock.t + seconds
    run = monitor.start(stores, registering=lambda: clock.t < end, report_values=values)
    monitor.run(run)
    return monitor


class ParseTests(unittest.TestCase):
    def test_ok_and_no_record(self):
        kind, st, _ = ig.parse_status(status(), "mine")
        self.assertEqual((kind, st.saved, st.linked, st.rejected, st.concept_on), (ig.R_OK, 1234, 56, 1, True))
        self.assertIsNone(ig.parse_status(status(linked_chunks_rule=-1), "mine")[1].linked)

    def test_concept_on_needs_both_exact_true(self):
        for enabled, feature in ((True, False), (False, True), (1, True), (True, 1), (True, None)):
            data = status(concept_enabled=enabled, feature_available=feature)
            self.assertIs(ig.parse_status(data, "mine")[1].concept_on, False)

    def test_malformed(self):
        for data in (None, [], {}, {"ok": 1}, status(saved_chunks=True), status(saved_chunks="1"), status(saved_chunks=-1),
                     status(tag_rejected=1.0), status(linked_chunks_rule=-2), status(saved_chunks=10 ** 9 + 1),
                     status("shared"), {"ok": False, "reason": "\x1b[31mEVIL"}):
            self.assertEqual(ig.parse_status(data, "mine")[:2], (ig.R_ERROR, None), data)

    def test_rejections(self):
        for value, wait in ((0, 1), (-3, 1), (7, 7), (None, 60), (True, 60), (float("nan"), 60),
                            (float("inf"), 60), (1.2, 2), (10 ** 400, ig.MAX_RETRY_AFTER)):
            data = {"ok": False, "reason": "rate_limited", "retry_after": value}
            self.assertEqual(ig.parse_status(data, "mine"), (ig.R_RATE_LIMITED, None, wait))
        self.assertEqual(ig.parse_status({"ok": False, "reason": "forbidden"}, "mine")[0], ig.R_GIVE_UP)

    def test_report_args_exact_types(self):
        good = ("mine", 0, 10 ** 9, 3, True, "4.10.0-rc_1")
        self.assertEqual(ig.report_args(*good)["client_version"], "4.10.0-rc_1")
        for pos, bad in ((0, "x"), (1, True), (1, -1), (2, 10 ** 9 + 1), (3, 1.0), (4, 1), (4, None), (5, ""),
                         (5, "a" * 21), (5, "4.10.0\n"), (5, "버전"), (5, "a b"), (5, None)):
            args = list(good)
            args[pos] = bad
            self.assertIsNone(ig.report_args(*args), (pos, bad))

    def test_status_line_wording(self):
        st = ig.parse_status(status(), "mine")[1]
        none = ig.parse_status(status("shared", linked_chunks_rule=-1, concept_enabled=False), "shared")[1]
        line = ig.status_line([("mine", st), ("shared", none)], True)
        self.assertIn("개인: 서버 반영 1,234건, 개념 연결 56건, 분류 거절 1건 (개념 기능 사용 중)", line)
        self.assertIn("공용: 서버 반영 1,234건, 개념 연결 기록 없음, 분류 거절 1건", line)
        self.assertEqual(line.count("개념 기능 사용 중"), 1)
        self.assertIn("같은 키를 쓰는 모든 PC", line)
        self.assertNotIn("내 PC", line)
        self.assertIn("마지막 확인값", ig.status_line([("mine", st)], False))
        self.assertEqual(ig.status_line([], True), "")


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def assert_spacing(self, times, seconds):
        for a, b in zip(times, times[1:]):
            self.assertGreaterEqual(b - a, seconds)

    def test_polls_every_five_seconds_in_one_session_and_stops(self):
        server = FakeServer(self.clock)
        monitor = run_monitor(server, self.clock, seconds=60)
        times = server.times(ig.STATUS_TOOL)
        self.assertEqual((len(times), len(server.opened), server.closed), (12, 1, 1))
        self.assert_spacing(times, 5)
        self.assertLess(times[-1], 1060)  # 등록이 끝난 뒤에는 조회 없음
        self.assertEqual(server.times(ig.REPORT_TOOL), [])  # 보고할 값이 없으면 보내지 않음
        self.assertEqual(monitor.snapshot()[0][1].saved, 1234)

    def test_spacing_kept_across_registrations(self):
        server = FakeServer(self.clock)
        monitor = run_monitor(server, self.clock, seconds=2)
        run_monitor(server, self.clock, seconds=8, monitor=monitor)
        self.assertEqual(len(server.times(ig.STATUS_TOOL)), 2)
        self.assert_spacing(server.times(ig.STATUS_TOOL), 5)

    def test_old_server_and_rejections_hidden(self):
        cases = {"no_tool": dict(tools=("qdrant-find",)), "forbidden": dict(status_resp={"ok": False, "reason": "forbidden"}),
                 "unknown": dict(open_error=register.ConceptToolError("unknown_tool")),
                 "call_unknown": dict(status_resp=register.ConceptToolError("unknown_tool"))}
        for name, kw in cases.items():
            with self.subTest(name):
                server = FakeServer(self.clock, **kw)
                self.assertEqual(run_monitor(server, self.clock).snapshot(), [])
                self.assertEqual(len(server.opened), 1)
                self.assertLessEqual(len(server.calls), 1)

    def test_network_failure_bounded_reconnect(self):
        server = FakeServer(self.clock, open_error=OSError(f"refused {FAKE_URL}"))
        with self.assertNoLogs(level="INFO"):
            monitor = run_monitor(server, self.clock, seconds=3600)
        self.assertEqual(len(server.opened), ig.MAX_SESSIONS)
        self.assert_spacing([t for t, _s in server.opened], ig.RECONNECT_DELAY)
        self.assertEqual(monitor.snapshot(), [])

    def test_error_responses_bounded(self):
        server = FakeServer(self.clock, status_resp={"ok": False, "reason": "error"})
        self.assertEqual(run_monitor(server, self.clock, seconds=3600).snapshot(), [])
        self.assertEqual(len(server.calls), ig.MAX_FAILURES)

    def test_rate_limited_waits_and_gives_up(self):
        server = FakeServer(self.clock, status_resp={"ok": False, "reason": "rate_limited", "retry_after": 30})
        run_monitor(server, self.clock, seconds=3600)
        self.assertEqual(len(server.calls), ig.MAX_RATE_LIMITED)
        self.assert_spacing(server.times(ig.STATUS_TOOL), 30)
        server = FakeServer(self.clock, status_resp={"ok": False, "reason": "rate_limited", "retry_after": 0})
        run_monitor(server, self.clock, seconds=3600)
        self.assert_spacing(server.times(ig.STATUS_TOOL), 5)  # 0이어도 5초보다 자주 묻지 않음

    def test_report_only_on_change_min_15_seconds(self):
        values = lambda _s: (int(self.clock.t) % 1000, 0, 0, True)  # 1초마다 바뀜
        server = FakeServer(self.clock)
        run_monitor(server, self.clock, seconds=60, values=lambda s: values(s) if self.clock.t < 1060 else (0, 0, 0, True))
        times = server.times(ig.REPORT_TOOL)
        self.assertGreaterEqual(len(times), 4)
        self.assert_spacing(times, 15)
        same = FakeServer(self.clock)
        run_monitor(same, self.clock, seconds=60, values=lambda _s: (0, 5, 1, False))
        self.assertEqual([a for _t, _s, tool, a in same.calls if tool == ig.REPORT_TOOL],
                         [{"store": "mine", "queued": 0, "classified": 5, "failed": 1, "llm_ok": False,
                           "client_version": "4.10.0"}])

    def test_reports_continue_after_registration_until_queue_empty(self):
        def values(_store):
            left = max(0, 100 - int(self.clock.t - 1000))
            return left, 100 - left, 0, True
        server = FakeServer(self.clock)
        run_monitor(server, self.clock, seconds=10, values=values)
        self.assertLess(server.times(ig.STATUS_TOOL)[-1], 1010)
        last = [a for _t, _s, tool, a in server.calls if tool == ig.REPORT_TOOL][-1]
        self.assertEqual((last["queued"], last["classified"]), (0, 100))
        self.assert_spacing(server.times(ig.REPORT_TOOL), 15)
        self.assertEqual(len(server.opened), 1)

    def test_report_rejected_or_invalid_values_stop_reporting_only(self):
        server = FakeServer(self.clock, report_resp={"ok": False, "reason": "invalid_args"})
        monitor = run_monitor(server, self.clock, seconds=60, values=lambda _s: (1, 0, 0, True))
        self.assertEqual(len(server.times(ig.REPORT_TOOL)), 1)
        self.assertEqual(len(server.times(ig.STATUS_TOOL)), 12)
        self.assertTrue(monitor.snapshot())
        server = FakeServer(self.clock)
        run_monitor(server, self.clock, seconds=20, values=lambda _s: (True, 0, 0, True))
        self.assertEqual(server.times(ig.REPORT_TOOL), [])

    def test_report_rate_limited_stops_reports_even_if_status_ok(self):
        server = FakeServer(self.clock, report_resp={"ok": False, "reason": "rate_limited", "retry_after": 1})
        monitor = run_monitor(server, self.clock, seconds=300, values=lambda _s: (int(self.clock.t), 0, 0, True))
        self.assertEqual(len(server.times(ig.REPORT_TOOL)), ig.MAX_RATE_LIMITED)
        self.assert_spacing(server.times(ig.REPORT_TOOL), 15)
        self.assertEqual(len(server.times(ig.STATUS_TOOL)), 60)  # 조회는 끝까지 정상
        self.assertTrue(monitor.snapshot())

    def test_report_limit_survives_session_restart(self):
        fail_at = {8, 16}
        polls = []

        def status_resp():
            polls.append(1)
            return OSError("x") if len(polls) in fail_at else status()
        server = FakeServer(self.clock, status_resp=status_resp,
                            report_resp={"ok": False, "reason": "rate_limited", "retry_after": 1})
        run_monitor(server, self.clock, seconds=600, values=lambda _s: (int(self.clock.t), 0, 0, True))
        self.assertEqual(len(server.opened), 3)
        self.assertEqual(len(server.times(ig.REPORT_TOOL)), ig.MAX_RATE_LIMITED)

    def test_status_and_report_rejections_counted_separately(self):
        polls = []

        def status_resp():
            polls.append(1)
            return status() if len(polls) % 5 == 0 else {"ok": False, "reason": "rate_limited", "retry_after": 1}
        server = FakeServer(self.clock, status_resp=status_resp,
                            report_resp={"ok": False, "reason": "rate_limited", "retry_after": 1})
        run_monitor(server, self.clock, seconds=100, values=lambda _s: (int(self.clock.t), 0, 0, True))
        self.assertEqual((len(server.times(ig.STATUS_TOOL)), len(server.times(ig.REPORT_TOOL))), (20, 5))

    def test_retry_after_kept_across_registrations(self):
        limited = {"ok": False, "reason": "rate_limited", "retry_after": 60}
        server = FakeServer(self.clock, status_resp=limited, report_resp=limited)
        values = lambda _s: (0, int(self.clock.t), 0, True)
        monitor = ig.IngestMonitor("4.10.0", session_factory=server, now_fn=self.clock, sleep_fn=self.clock.sleep)
        for _ in range(8):  # 10초짜리 등록을 연달아
            end = self.clock.t + 10
            run = monitor.start(["mine"], registering=lambda: self.clock.t < end, report_values=values)
            timer = self.clock.t + 10

            async def sleep(seconds):
                await self.clock.sleep(seconds)
                run.stopped = run.stopped or self.clock.t >= timer
            monitor._sleep = sleep
            monitor.run(run)
        for tool in (ig.STATUS_TOOL, ig.REPORT_TOOL):
            self.assertEqual(len(server.times(tool)), 2, tool)
            self.assert_spacing(server.times(tool), 60)

    def _switch_store(self, left_after_switch):
        """mine 등록 뒤 분류가 남은 채 shared 등록을 시작한다."""
        switched = []

        def values(store):
            if store != "mine":
                return None
            left = max(0, (100 if not switched else left_after_switch) - int(self.clock.t - 1000))
            return left, 100 - left, 0, True
        server = FakeServer(self.clock)
        monitor = run_monitor(server, self.clock, seconds=10, values=lambda s: values(s) if self.clock.t < 1010 else None)
        switched.append(1)
        at = self.clock.t
        run_monitor(server, self.clock, stores=("shared",), seconds=20, values=values, monitor=monitor)
        return server, at

    def test_old_store_reports_continue_when_new_registration_changes_store(self):  # QA L-8
        server, at = self._switch_store(100)
        later = [(t, tool, a) for t, s, tool, a in server.calls if s == "mine" and t >= at]
        self.assertTrue(later)
        self.assertEqual({tool for _t, tool, _a in later}, {ig.REPORT_TOOL})  # 조회는 하지 않음
        self.assertEqual((later[-1][2]["queued"], later[-1][2]["classified"]), (0, 100))
        reports = [t for t, s, tool, _a in server.calls if s == "mine" and tool == ig.REPORT_TOOL]
        self.assert_spacing(reports, 15)
        self.assertTrue([1 for _t, s, tool, _a in server.calls if s == "shared" and tool == ig.STATUS_TOOL])

    def test_finished_or_rejected_store_not_carried_over(self):
        monitor = ig.IngestMonitor("4.11.0", session_factory=FakeServer(self.clock))
        first = monitor.start(["mine"], lambda: True, lambda _s: (0, 5, 0, True))
        monitor._sent["mine"] = (0, 5, 0, True)
        self.assertEqual(monitor.start(["shared"], lambda: True, lambda _s: (0, 5, 0, True)).stores, ["shared"])
        first = monitor.start(["mine"], lambda: True, lambda _s: (3, 5, 0, True))
        first.report_off.add("mine")
        self.assertEqual(monitor.start(["shared"], lambda: True, lambda _s: (3, 5, 0, True)).stores, ["shared"])

    def test_one_store_failure_does_not_affect_other(self):
        server = FakeServer(self.clock)
        real = server._call

        async def call(store, tool, args):
            if store == "shared":
                raise register.ConceptToolError("unknown_tool")
            return await real(store, tool, args)
        server._call = call
        monitor = run_monitor(server, self.clock, stores=("mine", "shared"), seconds=20)
        self.assertEqual([s for s, _st in monitor.snapshot()], ["mine"])

    def test_new_run_discards_old_results(self):
        monitor = ig.IngestMonitor("4.10.0", session_factory=FakeServer(self.clock), now_fn=self.clock,
                                   sleep_fn=self.clock.sleep)
        old = monitor.start(["mine"], registering=lambda: True)
        new = monitor.start(["mine"], registering=lambda: True)
        self.assertTrue(old.stopped)
        monitor.run(old)  # 멈춘 실행은 바로 끝남
        monitor._set(old, "mine", ig.parse_status(status(), "mine")[1])
        self.assertEqual(monitor.snapshot(), [])
        self.assertFalse(new.stopped)

    def test_module_is_light(self):
        text = Path(ig.__file__).read_text(encoding="utf-8")
        for name in ("import concept_sync", "import concept_extract", "logging", "print("):
            self.assertNotIn(name, text)


class RegisterSessionTests(unittest.TestCase):
    def test_one_session_many_calls_and_not_configured(self):
        log = []

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def initialize(self):
                log.append("init")

            async def list_tools(self, cursor=None):
                return SimpleNamespace(tools=[SimpleNamespace(name="b" if cursor else "a")],
                                       nextCursor=None if cursor else "1")

            async def call_tool(self, tool, args):
                log.append(tool)
                return SimpleNamespace(isError=tool == "bad", structuredContent={"ok": True},
                                       content=[SimpleNamespace(text="not found")])

        @contextlib.asynccontextmanager
        async def client(url):
            log.append("connect")
            yield None, None, None

        async def use():
            async with register.open_concept_session("mine", 5) as s:
                names = await s.list_tool_names()
                await s.call("x", {})
                await s.call("x", {})
                with self.assertRaises(register.ConceptToolError) as cm:
                    await s.call("bad", {})
                return names, cm.exception.kind

        with mock.patch.object(register, "streamablehttp_client", client), \
                mock.patch.object(register, "ClientSession", lambda r, w: Session()), \
                mock.patch.object(register, "MCP_URL", FAKE_URL):
            self.assertEqual(asyncio.run(use()), ({"a", "b"}, "tool_error"))
        self.assertEqual(log, ["connect", "init", "x", "x", "bad"])
        with mock.patch.object(register, "MCP_URL", ""), self.assertRaises(register.ConceptToolError) as cm:
            asyncio.run(use())
        self.assertEqual(cm.exception.kind, "not_configured")


class ConceptProgressTests(unittest.TestCase):
    def test_counts_per_store(self):
        concept_guard.install(self)
        import concept_sync
        manager = concept_sync._MANAGER
        job = concept_sync.Job("shared", "a", "a", {0: "x", 1: "y", 2: "z"})
        manager._jobs.append([job])
        self.assertEqual(manager.progress("shared"), (3, 0, 0))
        self.assertEqual(manager.progress("mine"), (0, 0, 0))
        manager._jobs.clear()
        manager._active_left["shared"] = 3
        manager._count_chunk("shared", True)
        manager._count_chunk("shared", False)
        self.assertEqual(manager.progress("shared"), (1, 1, 1))


class GuiTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        concept_guard.install(self)
        config = mock.patch.dict(register.CONFIG, {"concept_enabled": False})
        config.start()
        self.addCleanup(config.stop)
        body = tk.Frame(self.root)
        body.pack()
        self.app = app = gui.App.__new__(gui.App)
        app.root = self.root
        app.logs = []
        app.log = app.logs.append
        app.ingest_status_label = tk.Label(body)
        app._ingest_detail_frame = tk.Frame(body)
        app._ingest_detail_frame.pack(side="bottom")
        app._ingest_run = None
        app._registration_running = True
        app._registration_stop_event = threading.Event()

    def tearDown(self):
        self.app._registration_running = False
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

    def start(self, server, **urls):
        self.app._ingest_monitor = ig.IngestMonitor(gui.APP_VERSION, session_factory=server)
        urls = {"MCP_URL": FAKE_URL, "MCP_URL_SHARED": FAKE_URL, "MCP_URL_PROPOSAL": "", **urls}
        with mock.patch.multiple(register, **urls):
            self.app._start_ingest_status(True, False, True)

    def test_line_shown_then_kept_after_end_without_more_calls(self):
        server = FakeServer(time.monotonic)
        self.start(server)
        label = self.app.ingest_status_label
        self.pump(lambda: label.winfo_manager())
        self.assertIn("개인: 서버 반영 1,234건", label.cget("text"))
        self.assertEqual([s for _t, s in server.opened], ["mine"])  # 체크 안 함·주소 없는 저장소는 부르지 않음
        self.app._registration_running = False
        self.pump(lambda: server.closed)
        self.pump(lambda: "마지막 확인값" in label.cget("text"))
        self.pump(lambda: self.root.tk.call("after", "info") == "")  # 남은 타이머 없음
        self.assertEqual(len(server.calls), 1)
        self.assertNotIn(FAKE_KEY, label.cget("text"))
        self.assertEqual(self.app.logs, [])

    def test_old_server_hidden_and_silent(self):
        server = FakeServer(time.monotonic, tools=())
        self.start(server)
        self.pump(lambda: server.closed)
        self.app._registration_running = False
        self.pump(lambda: self.root.tk.call("after", "info") == "")
        self.assertFalse(self.app.ingest_status_label.winfo_manager())
        self.assertEqual(self.app.logs, [])

    def test_no_url_or_no_widget_makes_no_call(self):
        server = FakeServer(time.monotonic)
        self.start(server, MCP_URL="")
        self.assertEqual((server.opened, self.root.tk.call("after", "info")), ([], ""))
        app = gui.App.__new__(gui.App)
        app._start_ingest_status(True, True, True)  # 창 없이 만든 App

    def test_report_values_do_not_import_when_off(self):
        with mock.patch.dict(sys.modules):
            sys.modules.pop("concept_sync", None)
            sys.modules.pop("concept_extract", None)
            self.assertIsNone(self.app._ingest_report_values("mine"))
            register.CONFIG["concept_enabled"] = True
            self.assertIsNone(self.app._ingest_report_values("mine"))  # 켜졌지만 연동이 아직 불리지 않음
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)
        self.assertEqual(self.app._ingest_report_values("mine"), (0, 0, 0, False))


if __name__ == "__main__":
    unittest.main()
