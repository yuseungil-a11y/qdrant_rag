"""4.0.3(QA m4·m6·m7) - 업데이트 표시/클릭 흐름 단위 시험. 실제 창·네트워크 없이 App 메서드를 가짜 객체에 대고
호출한다(tk 위젯·messagebox·self_update는 mock).

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import importlib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_mask_secrets import FAKE_KEY, register  # noqa: E402


def _import_gui():
    """gui는 import 시 설치 폴더(소스 폴더)의 app.log에 루트 로거 핸들러를 단다 - 시험에서는 그 구성을 mock으로
    막고(로그 구성 자체는 test_log_masking에서 임시 폴더로 시험), 시험 환경에 없는 위키 업로드 의존성만 임시
    가짜 모듈로 채운다."""
    stubbed = []
    for name in ("mwclient", "bs4"):
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock(name=name)
            stubbed.append(name)
    try:
        with mock.patch.object(register, "configure_app_logging"), \
                mock.patch.object(register, "prepare_app_log_files"), \
                mock.patch.object(register, "install_log_secret_masking"):
            return importlib.import_module("gui")
    finally:
        for name in stubbed:
            sys.modules.pop(name, None)


gui = _import_gui()

UPDATE_OK = {"ok": True, "update_available": True, "message": "새 버전 있음", "latest_version": "4.0.9",
             "manifest_entry": {"version": "4.0.9"}, "method": "installer",
             "installer": {"version": "4.0.9", "mode": "update"}, "install_state": "installed", "blocked": None}
CHECK_FAILED = {"ok": False, "update_available": False, "message": f"업데이트 정보 확인 실패: url?key={FAKE_KEY}",
                "manifest_entry": None}


class FakeLabel:
    def __init__(self):
        self.opts = {"text": "", "fg": ""}

    def config(self, **kw):
        self.opts.update(kw)

    configure = config

    def cget(self, name):
        return self.opts[name]


def make_app():
    app = gui.App.__new__(gui.App)  # __init__(창 생성) 없이 메서드만 시험
    app.root = mock.Mock()
    app.app_update_label = FakeLabel()
    app._app_update_blinking = False
    app._app_update_blink_idx = 0
    app._app_update_manifest_entry = None
    app.busy = False
    app.logs = []
    app.log = app.logs.append
    return app


class UpdateIndicatorTests(unittest.TestCase):
    def setUp(self):
        self.mb = mock.patch.object(gui, "messagebox").start()
        self.addCleanup(mock.patch.stopall)

    def test_check_failure_keeps_previous_success(self):
        app = make_app()
        app._show_app_update_indicator(UPDATE_OK)
        self.assertTrue(app._app_update_blinking)
        app._show_app_update_indicator(CHECK_FAILED)
        # 직전 성공 결과·표시 유지 -> 클릭하면 설치 확인 창이 뜬다(예전엔 entry가 None이 돼 무반응)
        self.assertEqual(app._app_update_manifest_entry, UPDATE_OK["manifest_entry"])
        self.assertIn("새 버전 있음", app.app_update_label.cget("text"))
        self.mb.askyesno.return_value = False
        app._on_click_app_update_label()
        self.mb.askyesno.assert_called_once()

    def test_check_failure_without_previous_clears_indicator(self):
        app = make_app()
        app.app_update_label.config(text="▲ 새 버전 있음 (v4.0.9, 클릭해서 업데이트)")
        app._app_update_blinking = True
        app._show_app_update_indicator(CHECK_FAILED)
        self.assertEqual(app.app_update_label.cget("text"), "")
        self.assertFalse(app._app_update_blinking)
        self.assertIsNone(app._app_update_manifest_entry)

    def test_click_without_entry_rechecks(self):
        app = make_app()
        app.app_update_label.config(text="▲ 새 버전 있음 (v4.0.9, 클릭해서 업데이트)")
        with mock.patch.object(gui.App, "_on_menu_check_app_update") as recheck:
            app._on_click_app_update_label()
        recheck.assert_called_once()
        self.mb.askyesno.assert_not_called()

    def test_click_on_empty_label_does_nothing(self):
        app = make_app()
        with mock.patch.object(gui.App, "_on_menu_check_app_update") as recheck:
            app._on_click_app_update_label()
        recheck.assert_not_called()

    def test_recheck_flow_end_to_end(self):
        """표시만 남고 정보가 없는 상태에서 클릭 -> 재확인(스레드 대신 즉시 실행) -> 새 버전이면 설치 확인 창."""
        app = make_app()
        app.app_update_label.config(text="▲ 새 버전 있음 (v4.0.9, 클릭해서 업데이트)")
        app.root.after.side_effect = lambda ms, fn=None, *a: fn() if ms == 0 and fn else None

        class ImmediateThread:
            def __init__(self, target, daemon=None):
                self.target = target

            def start(self):
                self.target()

        self.mb.askyesno.return_value = False
        with mock.patch.object(gui.self_update, "check_for_app_update", return_value=dict(UPDATE_OK)), \
                mock.patch.object(gui.threading, "Thread", ImmediateThread):
            app._on_click_app_update_label()
        self.mb.askyesno.assert_called_once()

    def test_recheck_still_missing_shows_message(self):
        app = make_app()
        app._app_update_result = {"ok": True, "update_available": True, "manifest_entry": None}
        app._on_click_app_update_label(rechecked=True)
        self.mb.showinfo.assert_called_once()
        self.mb.askyesno.assert_not_called()

    def test_menu_failure_message_masked_and_mentions_kept_version(self):
        app = make_app()
        app._show_app_update_indicator(UPDATE_OK)
        app._app_update_menu_checking = True
        app._show_menu_app_update_result(dict(CHECK_FAILED))
        args = self.mb.showinfo.call_args[0]
        self.assertNotIn(FAKE_KEY, args[1])
        self.assertIn("v4.0.9", args[1])

    def test_install_failure_message_masked(self):
        app = make_app()
        app._show_app_update_install_result(False, f"다운로드 실패 https://dl.invalid/s.exe?key={FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, self.mb.showwarning.call_args[0][1])
        self.assertFalse(any(FAKE_KEY in line for line in app.logs))

    def test_menu_check_log_not_repeated(self):
        app = make_app()
        with mock.patch.object(gui.threading, "Thread"):
            app._on_menu_check_app_update()
            app._app_update_menu_checking = False
            app._on_menu_check_app_update()
        self.assertEqual(app.logs.count("[안내] 업데이트 확인 중..."), 1)


class KeyStatusTooltipTests(unittest.TestCase):
    def test_checking_resets_tooltip(self):
        app = make_app()
        app.personal_key_status_label = FakeLabel()
        app.shared_key_status_label = FakeLabel()
        app.proposal_key_status_label = FakeLabel()
        app._key_status_tooltips = {k: mock.Mock(text="이전 실패 사유") for k in ("개인", "공용", "전략기획실")}
        app._mark_key_status_checking("개인", "공용")
        self.assertEqual(app.personal_key_status_label.cget("text"), "개인키: 확인 중...")
        self.assertEqual(app._key_status_tooltips["개인"].text, "")
        self.assertEqual(app._key_status_tooltips["공용"].text, "")
        self.assertEqual(app._key_status_tooltips["전략기획실"].text, "이전 실패 사유")


if __name__ == "__main__":
    unittest.main()
