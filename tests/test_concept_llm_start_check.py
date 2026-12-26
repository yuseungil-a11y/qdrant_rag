"""4.8.5 - 온톨로지 사용: LLM 서버 필요 안내 + 파일 등록 시작 때 LLM 연결 확인(자동으로 끄지 않음).

- 켜져 있을 때만 등록 시작에서 vision_models.concept_check를 작업 스레드로 한 번(꺼져 있으면 호출·스레드·import 없음)
- 연결 성공/실패/시간 초과/예외, UI 비차단(확인 중에도 바로 돌아옴, 스레드 하나), 설정은 그대로(set_concept_enabled 안 부름)
- 실패면 메인 화면 경고 줄(노랑)과 진행 로그 한 줄, 회복되면 경고가 사라짐, 키·주소·모델 이름 미노출
- 실패한 등록의 파일은 기존 '점검 실패'로 건너뜀(LLM·연동 제출 없음), 진행 중인 확인을 기다렸다가 판단(상한 있음)
- 텍스트 붙여넣기 등록은 확인하지 않음, 설정 탭 [켜기] 위 안내 문구, 도움말 2곳

가짜 점검 함수(대역)만 사용 - 실제 LLM·게이트웨이·config.json·개인키에 접근하지 않는다.
실행: 저장소 루트에서 python -m unittest discover -s tests
"""
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_concept_tab_and_main_status import _GuiBase  # noqa: E402
from test_gui_connect_and_usage import _texts  # noqa: E402
import concept_extract as ce  # noqa: E402
import concept_guard  # noqa: E402
import source_trash  # noqa: E402
import ui_theme  # noqa: E402
import vision_models as vm  # noqa: E402

FAKE_KEY = "sk-FAKE-llm-start-key-0123456789"
FAKE_HOST = "10.9.8.7"
FAKE_URL = f"http://{FAKE_HOST}:1234/v1"
FAKE_MODEL = "secret-model-name-x"


def enabled_config(**extra):
    cfg = {"concept_enabled": True}
    cfg.update(vm.config_updates_for(vm.ROLE_CONCEPT, "lmstudio", FAKE_URL, FAKE_MODEL, FAKE_KEY))
    cfg.update(extra)
    return cfg


def saved_sig():
    return vm.concept_signature(register.image_model_settings(vm.ROLE_CONCEPT),
                                vm.concept_allow_external(register.CONFIG))


class FakeCheck:
    """concept_check 대역: 결과 종류를 고르고, 호출 기록·막기(gate)를 지원한다."""

    def __init__(self, kind="ok", gate: threading.Event | None = None):
        self.kind = kind
        self.gate = gate
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, settings, allow):
        with self.lock:
            self.calls.append((settings.provider, allow))
        if self.gate is not None:
            self.gate.wait(10)
        sig = vm.concept_signature(settings, allow)
        now = time.time()
        reason_secret = f"{FAKE_URL}?key={FAKE_KEY} {FAKE_MODEL}"
        if self.kind == "ok":
            return vm.ConceptCheck(vm.STATUS_OK, "LLM 서버·모델 확인됨", "정상", now, [FAKE_MODEL], sig)
        if self.kind == "down":
            return vm.ConceptCheck(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "LLM 서버 꺼짐 " + reason_secret, now,
                                   signature=sig)
        if self.kind == "timeout":
            return vm.ConceptCheck(vm.STATUS_FAIL, "응답 없음(시간 초과)", reason_secret, now, signature=sig)
        if self.kind == "unknown":
            return vm.ConceptCheck(vm.STATUS_FAIL, "연결 확인 불가", reason_secret, now, signature=sig)
        if self.kind == "missing":
            return vm.ConceptCheck(vm.STATUS_WARN, "모델 없음", reason_secret, now, ["other"], sig)
        if self.kind == "raise":
            raise RuntimeError(reason_secret)
        raise AssertionError(self.kind)


class _Base(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        concept_guard.install(self)
        self.session = mock.Mock(side_effect=AssertionError("네트워크 호출 금지"))
        self.patches = [mock.patch.object(register, "CONFIG", enabled_config()),
                        mock.patch.object(register, "write_config_file", return_value=True),
                        mock.patch.object(vm, "_new_session", self.session)]
        for p in self.patches:
            p.start()
        ce.SKIPPED.clear()

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        ce.SKIPPED.clear()
        self.root.destroy()

    def patch(self, *args, **kwargs):
        p = mock.patch.object(*args, **kwargs)
        self.patches.append(p)
        return p.start()

    def make_app(self, fake: FakeCheck | None = None):
        if fake is not None:
            self.patch(vm, "concept_check", fake)
        app = gui.App.__new__(gui.App)
        app.root = self.root
        app.logs = []
        app.log = app.logs.append
        bar = tk.Frame(self.root)
        bar.pack(side="top", fill="x")
        app._concept_bar = bar
        app.concept_main_label = tk.Label(bar, text="")
        app.concept_main_label.pack(side="left")
        app.concept_llm_warn_label = tk.Label(self.root, text="", fg=ui_theme.WARNING)
        self.after_bar = tk.Frame(self.root)  # 다음 줄(서버 개념 기능 줄 자리)
        self.after_bar.pack(side="top", fill="x")
        app.stop_registration_button = mock.Mock()
        app._clear_retry_state = mock.Mock()
        self.app = app
        return app

    def wait_check(self, timeout=5.0):
        pending = self.app._concept_state().get("start_pending")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if pending is None or pending.is_set():
                # done 콜백(Tk 메인 스레드, 100ms 폴링)까지 처리
                for _ in range(30):
                    self.root.update()
                    time.sleep(0.01)
                return
            time.sleep(0.01)
        self.fail("LLM 연결 확인이 끝나지 않음")

    def warning(self):
        label = self.app.concept_llm_warn_label
        return label.cget("text") if label.winfo_manager() else ""


class StartCheckTests(_Base):
    def test_success_sets_check_and_no_warning(self):
        fake = FakeCheck("ok")
        app = self.make_app(fake)
        app._new_upload_stop_event()
        self.wait_check()
        self.assertEqual(len(fake.calls), 1)
        check = app._concept_state()["check"]
        self.assertTrue(check.usable)
        self.assertEqual(check.signature, saved_sig())
        self.assertEqual(self.warning(), "")
        self.assertEqual(app.logs, [])
        self.assertFalse(app._concept_state()["checking"])

    def test_connection_failure_warns_logs_and_keeps_setting(self):
        for kind in ("down", "timeout", "unknown", "raise"):
            with self.subTest(kind=kind):
                fake = FakeCheck(kind)
                app = self.make_app(fake)
                with mock.patch.object(register, "set_concept_enabled") as set_enabled:
                    app._new_upload_stop_event()
                    self.wait_check()
                set_enabled.assert_not_called()  # 자동으로 끄지 않음
                self.assertIs(register.CONFIG["concept_enabled"], True)
                self.assertEqual(self.warning(), gui.App.CONCEPT_LLM_DOWN_WARNING)
                self.assertIn("LLM 연결 안 됨", self.warning())
                self.assertIn("이번 등록은 개념 분류를 건너뜁니다", self.warning())
                self.assertEqual(app.concept_llm_warn_label.cget("fg"), ui_theme.WARNING)
                self.assertEqual(len(app.logs), 1)
                self.assertIn("LLM 연결 안 됨", app.logs[0])
                self.assertIn("설정은 그대로", app.logs[0])
                self.assertFalse(app._concept_state()["check"].usable)
                # 경고 줄은 온톨로지 사용 줄 바로 아래
                packed = self.root.pack_slaves()
                self.assertEqual(packed.index(app.concept_llm_warn_label), packed.index(app._concept_bar) + 1)
                app.concept_llm_warn_label.pack_forget()
                app._concept_bar.destroy()
                self.after_bar.destroy()

    def test_model_missing_shows_unusable_warning(self):
        app = self.make_app(FakeCheck("missing"))
        app._new_upload_stop_event()
        self.wait_check()
        self.assertIn("LLM 사용 불가(모델 없음)", self.warning())
        self.assertIn("이번 등록은 개념 분류를 건너뜁니다", self.warning())
        self.assertEqual(len(app.logs), 1)

    def test_no_secrets_in_warning_or_log(self):
        for kind in ("down", "unknown", "missing", "raise"):
            with self.subTest(kind=kind):
                app = self.make_app(FakeCheck(kind))
                app._new_upload_stop_event()
                self.wait_check()
                text = self.warning() + "\n".join(app.logs)
                for secret in (FAKE_KEY, "key=", FAKE_HOST, FAKE_URL, FAKE_MODEL):
                    self.assertNotIn(secret, text)
                # 화면 전체에도 키·주소는 없다(모델 이름은 4.7.1부터 온톨로지 사용 줄에 원래 보이는 값이라 제외)
                screen = "\n".join(_texts(self.root))
                for secret in (FAKE_KEY, "key=", FAKE_HOST, FAKE_URL):
                    self.assertNotIn(secret, screen)
                app._concept_bar.destroy()
                app.concept_llm_warn_label.destroy()
                self.after_bar.destroy()

    def test_recovery_clears_warning_on_next_start(self):
        fake = FakeCheck("down")
        app = self.make_app(fake)
        app._new_upload_stop_event()
        self.wait_check()
        self.assertTrue(self.warning())
        fake.kind = "ok"
        app._new_upload_stop_event()
        self.wait_check()
        self.assertEqual(self.warning(), "")
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(len(app.logs), 2)
        self.assertIn("회복", app.logs[1])
        self.assertTrue(app._concept_state()["check"].usable)

    def test_warning_hidden_after_save_or_disable(self):
        app = self.make_app(FakeCheck("down"))
        app._new_upload_stop_event()
        self.wait_check()
        self.assertTrue(self.warning())
        app._concept_state()["check"] = None  # 설정 [저장]과 같음(점검 결과 초기화)
        app._refresh_concept_main_status()
        self.assertEqual(self.warning(), "")
        app._concept_state()["check"] = app._concept_state()["start_fail"]
        app._refresh_concept_main_status()
        self.assertTrue(self.warning())
        register.CONFIG["concept_enabled"] = False  # [끄기]
        app._refresh_concept_main_status()
        self.assertEqual(self.warning(), "")

    def test_disabled_makes_no_call_thread_or_import(self):
        fake = FakeCheck("ok")
        app = self.make_app(fake)
        saved = {m: sys.modules.pop(m, None) for m in ("concept_extract", "concept_sync")}
        try:
            for config in ({}, {"concept_enabled": "true"}, {"concept_enabled": 1}, {"concept_enabled": False}):
                with mock.patch.object(register, "CONFIG", config), \
                        mock.patch.object(gui.threading, "Thread") as thread:
                    app._new_upload_stop_event()
                    app._concept_check_llm_on_start()
                    thread.assert_not_called()
                self.assertEqual(self.warning(), "")
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)
        finally:
            for name, module in saved.items():
                if module is not None:
                    sys.modules[name] = module
        self.assertEqual(fake.calls, [])
        self.assertEqual(app.logs, [])
        self.assertNotIn("start_pending", app._concept_state())

    def test_enabled_check_does_not_import_sync_modules(self):
        saved = {m: sys.modules.pop(m, None) for m in ("concept_extract", "concept_sync")}
        try:
            app = self.make_app(FakeCheck("down"))
            app._new_upload_stop_event()
            self.wait_check()
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)
        finally:
            for name, module in saved.items():
                if module is not None:
                    sys.modules[name] = module

    def test_ui_not_blocked_and_single_thread(self):
        gate = threading.Event()
        fake = FakeCheck("down", gate=gate)
        app = self.make_app(fake)
        try:
            t0 = time.monotonic()
            app._new_upload_stop_event()
            self.assertLess(time.monotonic() - t0, 0.5)  # LLM 서버가 응답하지 않아도 바로 돌아옴
            self.assertTrue(app._concept_state()["checking"])
            started = threading.active_count()
            app._new_upload_stop_event()  # 확인 중 - 스레드를 더 만들지 않음
            app._concept_check_llm_on_start()
            self.assertLessEqual(threading.active_count(), started)
        finally:
            gate.set()
        self.wait_check()
        self.assertEqual(len(fake.calls), 1)
        self.assertFalse(app._concept_state()["checking"])

    def test_text_registration_does_not_check(self):
        fake = FakeCheck("down")
        app = self.make_app(fake)
        app._new_upload_stop_event(concept_llm_check=False)
        self.root.update()
        self.assertEqual(fake.calls, [])
        self.assertNotIn("start_pending", app._concept_state())

    def test_start_check_failure_never_blocks_registration_start(self):
        app = self.make_app(FakeCheck("ok"))
        with mock.patch.object(gui.App, "_run_in_worker", side_effect=RuntimeError("no thread")):
            event = app._new_upload_stop_event()
        self.assertIsInstance(event, threading.Event)
        self.assertTrue(app._concept_state()["start_pending"].is_set())
        self.assertFalse(app._concept_state()["checking"])
        with mock.patch.object(gui.App, "_concept_check_llm_on_start", side_effect=RuntimeError("x")):
            event = app._new_upload_stop_event()
        self.assertIsInstance(event, threading.Event)

    def test_result_discarded_if_settings_changed_meanwhile(self):
        gate = threading.Event()
        app = self.make_app(FakeCheck("down", gate=gate))
        app._new_upload_stop_event()
        register.CONFIG.update(vm.config_updates_for(vm.ROLE_CONCEPT, "lmstudio", "http://127.0.0.1:1234/v1",
                                                     "other-model", ""))
        app._concept_state()["check"] = None  # [저장]
        gate.set()
        self.wait_check()
        self.assertIsNone(app._concept_state()["check"])
        self.assertEqual(self.warning(), "")
        self.assertEqual(app.logs, [])

    def test_methods_safe_without_widgets(self):
        app = gui.App.__new__(gui.App)
        app.root = mock.Mock()
        with mock.patch.object(vm, "concept_check") as check:
            app._concept_check_llm_on_start()
            app._render_concept_llm_warning()
            app._concept_wait_start_check()
        check.assert_not_called()
        app.root.after.assert_not_called()


class AfterRegistrationTests(_Base):
    PATH = "C:/docs/a.txt"

    def run_after(self, app):
        chunks = {("qdrant-store", register.normalize_source(self.PATH)): {0: "본문 조각"}}
        with mock.patch.object(source_trash, "summarize_run",
                               return_value=({source_trash._key(self.PATH): source_trash.FILE_OK}, 1)):
            app._concept_after_registration({"files": [self.PATH], "completed": True}, False, chunks)

    def test_failed_start_check_skips_without_llm_or_submit(self):
        app = self.make_app(FakeCheck("down"))
        app._new_upload_stop_event()
        self.wait_check()
        app.logs.clear()
        complete = self.patch(vm, "concept_complete")
        import concept_sync
        with mock.patch.object(concept_sync.ConceptSync, "submit") as submit:
            self.run_after(app)
        submit.assert_not_called()
        complete.assert_not_called()
        self.session.assert_not_called()
        items = ce.SKIPPED.items()
        self.assertEqual([i.name for i in items], ["a.txt"])
        self.assertTrue(items[0].reason.startswith("점검 실패"))
        self.assertEqual(len(app.logs), 1)
        self.assertNotIn("a.txt", app.logs[0])

    def test_successful_start_check_submits(self):
        app = self.make_app(FakeCheck("ok"))
        app._new_upload_stop_event()
        self.wait_check()
        import concept_sync
        with mock.patch.object(concept_sync.ConceptSync, "submit") as submit:
            self.run_after(app)
        submit.assert_called_once()
        self.assertEqual(ce.SKIPPED.items(), [])

    def test_waits_for_pending_check_then_skips(self):
        gate = threading.Event()
        app = self.make_app(FakeCheck("down", gate=gate))
        app._concept_state()["check"] = vm.ConceptCheck(vm.STATUS_OK, "사용 가능 (시험 추출 성공)", "", time.time(),
                                                        signature=saved_sig())  # 예전 점검은 통과
        app._new_upload_stop_event()
        threading.Timer(0.3, gate.set).start()
        import concept_sync
        t0 = time.monotonic()
        with mock.patch.object(concept_sync.ConceptSync, "submit") as submit:
            self.run_after(app)  # 등록 작업 스레드 자리(여기서 기다림 - UI 아님)
        self.assertGreaterEqual(time.monotonic() - t0, 0.2)
        submit.assert_not_called()
        self.assertTrue(ce.SKIPPED.items()[0].reason.startswith("점검 실패"))

    def test_wait_is_bounded(self):
        gate = threading.Event()
        app = self.make_app(FakeCheck("down", gate=gate))
        app._concept_state()["check"] = vm.ConceptCheck(vm.STATUS_OK, "확인됨", "", time.time(), signature=saved_sig())
        app._new_upload_stop_event()
        try:
            import concept_sync
            with mock.patch.object(gui.App, "CONCEPT_START_CHECK_WAIT", 0.2), \
                    mock.patch.object(concept_sync.ConceptSync, "submit") as submit:
                t0 = time.monotonic()
                self.run_after(app)
                self.assertLess(time.monotonic() - t0, 2.0)
            submit.assert_called_once()  # 못 기다린 경우는 기존 점검 결과로 판단
        finally:
            gate.set()
        self.wait_check()


class NoticeAndHelpTests(_GuiBase):
    def test_settings_tab_notice_near_enable(self):
        self.make_app()
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_CONCEPT)
        self.root.update_idletasks()
        notice = self.app.concept_widgets["llm_notice"]
        text = notice.cget("text")
        for word in ("LLM 서버가 필요합니다", "Ollama", "LM Studio", "이 PC 권장", "사내 LLM 서버"):
            self.assertIn(word, text)
        self.assertNotIn("[시험 추출]", text)  # 켜는 순서 안내(탭 머리말)와 중복하지 않음
        # [켜기] 버튼 줄 바로 위
        siblings = notice.master.pack_slaves()
        toggle_row = self.app.concept_widgets["enable_btn"].master
        self.assertEqual(siblings.index(toggle_row), siblings.index(notice) + 1)

    def test_main_warning_hidden_at_startup_and_order_kept(self):
        app = self.make_app()
        self.assertFalse(app.concept_llm_warn_label.winfo_manager())
        packed = app.root.pack_slaves()
        self.assertEqual(packed.index(app.server_concept_widgets["bar"]),
                         packed.index(app.concept_main_label.master) + 1)

    def test_help_texts_mention_llm_requirement(self):
        source = Path(gui.__file__).read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("LLM 서버 필요"), 2)  # 사용 방법·연결 방법 두 곳
        self.assertIn("4.8.5", [v for v, _s in gui.VERSION_HISTORY])


if __name__ == "__main__":
    unittest.main()
