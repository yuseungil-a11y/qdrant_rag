"""4.5.0 - 저장소 키 상태 알림(체크 해제), 등록 시작 차단, [실패 파일 다시 시도], 등록 후 원본 휴지통 이동 연결부.

gui.App은 창 없이(__new__) 메서드만 시험한다: tk 변수·라벨·버튼은 가짜, root.after는 바로 실행, 스레드는 바로 실행,
messagebox는 mock. 네트워크 없음(register.check_key_status·MCP 세션은 가짜). 휴지통 OS 호출도 가짜(임시 폴더만).

실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
from test_upload_stop import FakeSession, _err, _lines  # noqa: E402
import gui  # noqa: E402
import source_trash  # noqa: E402


class FakeVar:
    def __init__(self, value=False):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class FakeWidget:
    def __init__(self):
        self.options = {}

    def config(self, **kw):
        self.options.update(kw)

    configure = config

    def cget(self, key):
        return self.options.get(key)


class FakeRoot:
    def after(self, _ms, fn=None, *args):
        if fn is not None:
            fn(*args)


class SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def make_app():
    app = gui.App.__new__(gui.App)
    app.root = FakeRoot()
    app.logs = []
    app.log = app.logs.append
    app.busy = False
    app.personal_store_var, app.shared_store_var, app.proposal_store_var = FakeVar(True), FakeVar(), FakeVar()
    app.personal_key_status_label = FakeWidget()
    app.shared_key_status_label = FakeWidget()
    app.proposal_key_status_label = FakeWidget()
    app._key_status_tooltips = {}
    app._registration_stop_event = threading.Event()
    app.retry_failed_button = FakeWidget()
    app._retry_state = None
    return app


OK = {"ok": True, "reason": None, "short": None}
FAIL = {"ok": False, "reason": "서버에 연결할 수 없습니다", "short": "연결 실패", "state": "conn"}
NOT_SET = {"ok": False, "reason": "키 없음", "short": "미설정", "state": "not_set"}


class StoreKeyTest(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.patches = [
            mock.patch.object(gui.threading, "Thread", SyncThread),
            mock.patch.object(register, "MCP_URL", "https://h.test/mcp?key=a"),
            mock.patch.object(register, "MCP_URL_SHARED", "https://h.test/mcp?key=b"),
            mock.patch.object(register, "MCP_URL_PROPOSAL", ""),
        ]
        for p in self.patches:
            p.start()
        self.mb = mock.patch.object(gui, "messagebox").start()
        self.addCleanup(mock.patch.stopall)

    def _state(self, label, result):
        self.app._apply_key_result(label, self.app._store_status_widget(label), result)

    def test_check_ok_store_no_alert(self):
        self._state("공용", OK)
        self.app.shared_store_var.set(True)
        self.app._on_store_checked("공용")
        self.assertTrue(self.app.shared_store_var.get())
        self.mb.showwarning.assert_not_called()

    def test_check_not_set_alerts_and_unchecks(self):
        self._state("공용", NOT_SET)
        self.app.shared_store_var.set(True)
        with mock.patch.object(register, "check_key_status") as chk:
            self.app._on_store_checked("공용")
            chk.assert_not_called()  # 미설정은 다시 확인하지 않음
        self.assertFalse(self.app.shared_store_var.get())
        msg = self.mb.showwarning.call_args[0][1]
        self.assertIn("Qdrant 저장소", msg)
        self.assertIn("체크를 해제", msg)

    def test_check_failed_rechecks_then_ok_keeps_checked(self):
        self._state("공용", FAIL)
        self.app.shared_store_var.set(True)
        with mock.patch.object(register, "check_key_status", return_value=OK) as chk:
            self.app._on_store_checked("공용")
        chk.assert_called_once_with("https://h.test/mcp?key=b")
        self.assertTrue(self.app.shared_store_var.get())
        self.mb.showwarning.assert_not_called()
        self.assertIn("정상", self.app.shared_key_status_label.cget("text"))

    def test_check_failed_still_failed_alerts(self):
        self._state("공용", FAIL)
        self.app.shared_store_var.set(True)
        with mock.patch.object(register, "check_key_status", return_value=FAIL):
            self.app._on_store_checked("공용")
        self.assertFalse(self.app.shared_store_var.get())
        self.assertIn("실패(연결 실패)", self.mb.showwarning.call_args[0][1])

    def test_uncheck_does_nothing(self):
        self._state("공용", NOT_SET)
        self.app.shared_store_var.set(False)
        self.app._on_store_checked("공용")
        self.mb.showwarning.assert_not_called()

    def test_url_not_set_store_alerts(self):
        self.app._set_key_status("전략기획실", self.app.proposal_key_status_label, "전략기획실키: 미설정", "#888", "",
                                 state=gui.KEY_NOT_SET, short="URL 미설정")
        self.app.proposal_store_var.set(True)
        self.app._on_store_checked("전략기획실")
        self.assertFalse(self.app.proposal_store_var.get())

    def test_start_blocked_by_not_set(self):
        self._state("개인", NOT_SET)
        proceed = mock.Mock()
        self.assertFalse(self.app._ensure_checked_store_keys(proceed))
        proceed.assert_not_called()
        self.assertFalse(self.app.personal_store_var.get())
        self.mb.showwarning.assert_called_once()

    def test_start_ok_proceeds_immediately(self):
        self._state("개인", OK)
        self.assertTrue(self.app._ensure_checked_store_keys(mock.Mock()))

    def test_start_failed_rechecked_ok_then_proceeds(self):
        self._state("개인", FAIL)
        proceed = mock.Mock()
        with mock.patch.object(register, "check_key_status", return_value=OK):
            self.assertFalse(self.app._ensure_checked_store_keys(proceed))
        proceed.assert_called_once()
        self.mb.showwarning.assert_not_called()

    def test_start_failed_rechecked_failed_blocks(self):
        self._state("개인", FAIL)
        proceed = mock.Mock()
        with mock.patch.object(register, "check_key_status", return_value=FAIL):
            self.app._ensure_checked_store_keys(proceed)
        proceed.assert_not_called()
        self.assertFalse(self.app.personal_store_var.get())

    def test_start_blocked_while_recheck_pending(self):
        self._state("개인", OK)
        self.app._key_recheck_pending = {"개인"}
        proceed = mock.Mock()
        self.assertFalse(self.app._ensure_checked_store_keys(proceed))
        proceed.assert_not_called()

    def test_start_registration_blocked_before_doc_meta(self):
        self._state("개인", NOT_SET)
        self.app._confirm_doc_meta = mock.Mock()
        self.app.start_registration([Path("a.txt")])
        self.app._confirm_doc_meta.assert_not_called()


class RetryButtonTest(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def _state(self, files):
        return {"files": files, "stores": (True, False, True), "doc_meta": {"doc_type": "설계서"},
                "process_images": True, "trash": True}

    def test_state_machine(self):
        app = self.app
        f = self.dir / "a.txt"
        f.write_text("x", encoding="utf-8")
        ev = app._registration_stop_event
        app._set_retry_state(self._state([f]), ev)
        self.assertEqual(app.retry_failed_button.cget("state"), "normal")
        self.assertIn("(1)", app.retry_failed_button.cget("text"))
        # 늦게 도착한 이전 작업 결과(다른 세대)는 무시
        app._registration_stop_event = threading.Event()
        app._set_retry_state(None, ev)
        self.assertEqual(app.retry_failed_button.cget("state"), "normal")
        # 실패 없음 -> 꺼짐
        app._set_retry_state(None, app._registration_stop_event)
        self.assertEqual(app.retry_failed_button.cget("state"), "disabled")
        # 새 등록 시작 -> 초기화
        app._set_retry_state(self._state([f]), app._registration_stop_event)
        app.stop_registration_button = FakeWidget()
        app._new_upload_stop_event()
        self.assertEqual(app.retry_failed_button.cget("state"), "disabled")
        self.assertIsNone(app._retry_state)

    def test_busy_click_ignored(self):
        f = self.dir / "a.txt"
        f.write_text("x", encoding="utf-8")
        self.app._retry_state = self._state([f])
        self.app.busy = True
        self.app._launch_registration = mock.Mock()
        self.app.retry_failed_files()
        self.app._launch_registration.assert_not_called()

    def test_retry_uses_same_stores_and_meta(self):
        f, gone = self.dir / "a.txt", self.dir / "gone.txt"
        f.write_text("x", encoding="utf-8")
        self.app._retry_state = self._state([f, gone])
        self.app._launch_registration = mock.Mock()
        self.app.retry_failed_files()
        args, kwargs = self.app._launch_registration.call_args
        self.assertEqual(args[0], [f])  # 없어진 파일은 제외
        self.assertEqual(args[1:7], (True, True, False, True, {"doc_type": "설계서"}, True))
        self.assertTrue(kwargs["is_retry"])

    def test_build_retry_state_only_failed_and_not_started(self):
        def o(name, stored=0, error=None, stopped=False):
            d = {"path": self.dir / name, "error": error, "tools": ["t"],
                 "counter": {"stored": stored, "by_store": {"t": stored}, "failed_items": {}, "uncertain": set(),
                             **({"skip_reason": "unsupported"} if name.endswith(".xyz") else {})}}
            if stopped:
                d["stopped"] = True
            return d
        files = [self.dir / n for n in ("ok.txt", "skip.xyz", "bad.txt", "stop.txt", "later.txt")]
        report = {"files": files, "outcomes": [o("ok.txt", 2), o("skip.xyz"), o("bad.txt", error=TimeoutError()),
                                               o("stop.txt", stopped=True)], "stopped": True, "completed": True}
        state, lines = gui.App.build_retry_state(files, report, False, (True, False, False), {"m": 1}, False, False)
        self.assertEqual([p.name for p in state["files"]], ["bad.txt", "stop.txt", "later.txt"])
        self.assertEqual(state["stores"], (True, False, False))
        self.assertEqual(state["doc_meta"], {"m": 1})
        self.assertIn("중지·중단으로 처리하지 못한 파일 2개", lines[0])

    def test_build_retry_state_session_failure_uses_dropped_items(self):
        a = self.dir / "d" / "a.txt"
        a.parent.mkdir()
        a.write_text("x", encoding="utf-8")
        state, _ = gui.App.build_retry_state([a.parent], {}, True, (True, False, False), None, False, False)
        self.assertEqual(state["files"], [a])

    def test_no_failure_no_state(self):
        state, _ = gui.App.build_retry_state([], {"files": [], "outcomes": []}, False, (True, False, False), None,
                                             False, False)
        self.assertIsNone(state)


class TrashGuiTest(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.file = self.dir / "a.txt"
        self.file.write_text("x", encoding="utf-8")
        self.report = {"files": [self.file], "completed": True, "stopped": False, "outcomes": [
            {"path": self.file, "error": None, "tools": ["t"],
             "counter": {"stored": 1, "by_store": {"t": 1}, "failed_items": {}, "uncertain": set()}}]}

    def test_no_trash_when_stopped_or_aborted(self):
        with mock.patch.object(source_trash, "trash_after_registration") as run:
            ev = threading.Event()
            ev.set()
            self.app._trash_after_run([self.file], self.report, False, ev)
            self.app._trash_after_run([self.file], self.report, True, None)
            self.app._trash_after_run([self.file], dict(self.report, completed=False), False, None)
            run.assert_not_called()
        self.assertEqual(sum("하나도 지우지 않았습니다" in ln for ln in self.app.logs), 3)

    def test_trash_called_with_status_when_ok(self):
        with mock.patch.object(source_trash, "trash_after_registration", return_value=["[휴지통] 결과"]) as run:
            self.app._trash_after_run([self.file], self.report, False, threading.Event())
        args = run.call_args[0]
        self.assertEqual(args[0], [self.file])
        self.assertEqual(args[2][source_trash._key(self.file)], source_trash.FILE_OK)

    def test_confirm_cancel_means_no_registration(self):
        app = self.app
        app._ensure_checked_store_keys = lambda proceed: True
        app._confirm_doc_meta = lambda: {}
        app.trash_originals_var = FakeVar(True)
        app._launch_registration = mock.Mock()
        app._record_doc_meta_use = mock.Mock()
        app.process_images_var = FakeVar(False)
        with mock.patch.object(gui, "messagebox") as mb:
            mb.askyesnocancel.return_value = None
            app.start_registration([self.file])
            app._launch_registration.assert_not_called()
            text = mb.askyesnocancel.call_args[0][1]
            self.assertIn("파일 1개", text)
            self.assertIn("실패", text)
            mb.askyesnocancel.return_value = False  # 아니요 = 등록만
            app.start_registration([self.file])
            self.assertFalse(app._launch_registration.call_args[0][6])
            mb.askyesnocancel.return_value = True
            app.start_registration([self.file])
            self.assertTrue(app._launch_registration.call_args[0][6])


class RunFlowTest(unittest.TestCase):
    """register.main(run_report)를 가짜 세션으로 돌려: 실패 파일만 다시 시도 대상, 건너뜀은 제외, 휴지통은 실패 파일을 남김."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.session = FakeSession(respond=self._respond)
        session = self.session

        async def open_sessions(stack, targets):
            return [(session, tool) for tool, _url in targets]

        async def no_wait(delay):
            return False
        for p in (mock.patch.object(register, "EXTRACTED_TEXT_DIR", self.dir / "dump"),
                  mock.patch.object(register, "STORE_RETRY_DELAY", 0),
                  mock.patch.object(register, "PROCESS_IMAGES", False),
                  mock.patch.object(register, "MCP_URL", "https://h.test/mcp?key=a"),
                  mock.patch.object(register, "_open_store_sessions", open_sessions),
                  mock.patch.object(register, "_wait_retry_or_stop", no_wait)):
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _respond(n, name, args):
        from test_upload_stop import _ok
        if "bad.txt" in str(args):
            return _err("HTTP 503 Service Unavailable")
        return _ok()

    def _main(self, targets, run_report):
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(register.main(targets, personal=True, run_report=run_report, doc_meta={"doc_type": "설계서"}))

    def test_failed_file_retry_and_trash_keep(self):
        folder = self.dir / "drop"
        folder.mkdir()
        for name in ("good.txt", "bad.txt"):
            (folder / name).write_text(_lines(2), encoding="utf-8")
        (folder / "unsupported.xyz").write_text("zz", encoding="utf-8")
        report = {}
        self._main([folder], report)
        self.assertTrue(report["completed"])
        status, ok = source_trash.summarize_run(report, register.classify_outcome)
        self.assertEqual(ok, 1)
        state, _lines_ = gui.App.build_retry_state([folder], report, False, (True, False, False),
                                                   {"doc_type": "설계서"}, False, True)
        self.assertEqual([p.name for p in state["files"]], ["bad.txt"])  # 건너뜀(.xyz)·완료는 제외
        self.assertTrue(state["trash"])

        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        moved = []

        def recycle(paths):
            for p in paths:
                moved.append(Path(p).name)
                Path(p).rename(bin_dir / Path(p).name)
        prot = source_trash.Protected()
        source_trash.trash_after_registration([folder], report["files"], status, prot,
                                              can_recycle=lambda p, s: None, recycle=recycle)
        self.assertEqual(sorted(moved), ["good.txt"])  # 지원하지 않는 형식은 저장된 것이 없어 남김(QA M4)
        self.assertTrue((folder / "bad.txt").exists())
        self.assertTrue((folder / "unsupported.xyz").exists())


if __name__ == "__main__":
    unittest.main()
