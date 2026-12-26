"""4.7.1 - 개념 추출 구역을 설정의 별도 탭으로 분리 + 메인 화면 개념 추출 상태 줄(설명 툴팁, 누르면 탭 열림).

- 탭 순서(이미지 처리 모델 바로 뒤), 이미지 처리 모델 탭에는 개념 추출 구역이 없음, 탭을 바꿔도 개념 모듈 import·호출 0회
- 개념 추출 탭 안내 줄은 창 폭에 맞춰 줄바꿈
- 메인 줄: 꺼짐 문구·회색, 켜짐이면 상태별 색·기호·엔진·모델, 툴팁 설명(뜻·사유·마지막 점검·해결 방법), 누르면 탭 열림
- 꺼져 있으면 표시만(점검·LLM 호출·서버 요청 0회), 키·주소 경로·문서 내용은 줄·툴팁에 없음

네트워크·실제 LLM·config.json 쓰기 없음. 실행: 저장소 루트에서 python -m unittest discover -s tests
"""
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_concept_extract import DOC_TEXT, FAKE_KEY  # noqa: E402
from test_gui_connect_and_usage import _NoThread, _texts, _walk  # noqa: E402
import concept_extract as ce  # noqa: E402
import concept_guard  # noqa: E402
import vision_models as vm  # noqa: E402

TAB_NAMES = ["Qdrant 저장소", "위키(문서등록)", "MCP 연동", "이미지 처리 모델", "온톨로지 사용"]


class _GuiBase(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        concept_guard.install(self)  # 실제 게이트웨이 호출 금지·연동 관리자 격리(S-M3)
        self.session = mock.Mock(side_effect=AssertionError("네트워크 호출 금지"))
        self.patches = [
            mock.patch.object(gui.threading, "Thread", _NoThread),
            mock.patch.object(gui.self_update, "cleanup_stale_update_files", return_value=None),
            mock.patch.object(gui.self_update, "process_pending_update", return_value=None),
            mock.patch.object(register, "CONFIG_READ_FAILED", False),
            mock.patch.object(gui, "DND_AVAILABLE", False),
            mock.patch.object(register, "MCP_URL", ""),
            mock.patch.object(register, "MCP_URL_SHARED", ""),
            mock.patch.object(register, "write_config_file", return_value=True),  # config.json 쓰기 금지
            mock.patch.dict(register.CONFIG, {}),
            mock.patch.object(vm, "_new_session", self.session),
        ]
        for p in self.patches:
            p.start()
        for key in [k for k in register.CONFIG if k.startswith("concept_")]:
            del register.CONFIG[key]  # 시험 PC의 개념 설정이 섞이지 않게
        ce.SKIPPED.clear()

    def make_app(self):
        self.app = gui.App(self.root)
        self.root.update_idletasks()
        return self.app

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

    def notebook(self):
        return [w for w in _walk(self.app.settings_window) if isinstance(w, gui.ttk.Notebook)][0]


# ---------------------------------------------------------------
# 탭 분리
# ---------------------------------------------------------------
class ConceptTabSplitTest(_GuiBase):
    def test_tab_order_and_selection(self):
        self.make_app()
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_CONCEPT)
        self.root.update_idletasks()
        nb = self.notebook()
        self.assertEqual([nb.tab(t, "text") for t in nb.tabs()], TAB_NAMES)
        self.assertEqual(gui.App._SETTINGS_TAB_IMAGE, 3)
        self.assertEqual(gui.App._SETTINGS_TAB_CONCEPT, 4)
        self.assertEqual(nb.tab(nb.select(), "text"), "온톨로지 사용")
        # 온톨로지 사용 구역은 '온톨로지 사용' 탭 안에 있고 '이미지 처리 모델' 탭 안에는 없다
        tabs = {nb.tab(t, "text"): nb.nametowidget(t) for t in nb.tabs()}
        concept_frame = self.app.concept_widgets["frame"]
        self.assertIn(concept_frame, list(_walk(tabs["온톨로지 사용"])))
        self.assertNotIn(concept_frame, list(_walk(tabs["이미지 처리 모델"])))
        image_texts = "\n".join(_texts(tabs["이미지 처리 모델"]))
        for word in ("온톨로지 사용 (", "시험 추출", "외부 주소로 문서 내용 전송 허용", "켜기"):
            self.assertNotIn(word, image_texts, word)
        concept_texts = "\n".join(_texts(tabs["온톨로지 사용"]))
        for word in ("온톨로지 사용 (", "시험 추출", "점검", "저장", "켜기", "끄기", "외부 주소로 문서 내용 전송 허용",
                     "신뢰도 기준", "다시 실행해도"):
            self.assertIn(word, concept_texts, word)
        # 이미지 처리 모델 탭 상수로 열면 이미지 탭
        self.app.settings_window.destroy()
        self.app._open_image_model_settings()
        self.root.update_idletasks()
        nb = self.notebook()
        self.assertEqual(nb.tab(nb.select(), "text"), "이미지 처리 모델")

    def test_switching_tabs_imports_nothing_when_off(self):
        saved = sys.modules.pop("concept_extract", None)
        try:
            with mock.patch.object(vm, "check_status") as status, \
                    mock.patch.object(vm, "concept_check") as check, \
                    mock.patch.object(vm, "concept_complete") as complete:
                self.make_app()
                self.app.open_settings_dialog()
                self.root.update_idletasks()
                nb = self.notebook()
                for _ in range(2):
                    for tab in nb.tabs():
                        nb.select(tab)
                        self.root.update()
                for m in (status, check, complete):
                    self.assertEqual(m.call_count, 0, m)
            self.assertNotIn("concept_extract", sys.modules)
            self.assertEqual(self.session.call_count, 0)
            self.assertEqual(self.app._concept_state()["check"], None)
        finally:
            if saved is not None:
                sys.modules["concept_extract"] = saved

    def test_intro_label_wraps_with_width(self):
        self.make_app()
        self.root.deiconify()
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_CONCEPT)
        win = self.app.settings_window
        nb = self.notebook()
        tab = nb.nametowidget(nb.tabs()[gui.App._SETTINGS_TAB_CONCEPT])
        intro = [w for w in tab.winfo_children()
                 if isinstance(w, tk.Label) and str(w.cget("text")).startswith("등록한 문서 조각을 LLM으로")][0]
        for geometry in ("900x600", "560x500"):
            win.geometry(geometry)
            for _ in range(3):
                self.root.update()
            self.assertLessEqual(abs(int(intro.cget("wraplength")) - max(intro.winfo_width() - 8, 200)), 2, geometry)
            self.assertLessEqual(intro.winfo_reqwidth(), tab.winfo_width() + 2, geometry)  # 잘림 없음

    def test_model_guide_points_to_concept_tab(self):
        self.make_app()
        self.app._show_model_connect_guide()
        self.root.update_idletasks()
        wins = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
        body = "\n".join(_texts(wins[0]))
        self.assertIn("[설정...] > '온톨로지 사용' 탭", body)
        self.assertIn("다시 실행해도 유지", body)
        self.assertIn("설정 열기 (온톨로지 사용)", body)
        self.assertNotIn("같은 탭 아래쪽 '온톨로지 사용' 구역", body)
        with mock.patch.object(self.app, "open_settings_dialog") as opener:
            self.app._open_concept_settings()
        opener.assert_called_once_with(initial_tab=gui.App._SETTINGS_TAB_CONCEPT)

    def test_skip_reason_points_to_tab(self):
        self.assertIn("설정 > 온톨로지 사용 탭", ce.REASON_RECHECK)
        self.assertIn("설정 > 온톨로지 사용 탭", ce.skip_reason(None, None))


# ---------------------------------------------------------------
# 메인 화면 온톨로지 사용 줄
# ---------------------------------------------------------------
class ConceptMainStatusTest(_GuiBase):
    def line(self):
        return self.app.concept_main_label.cget("text")

    def color(self):
        return str(self.app.concept_main_label.cget("fg"))

    def tip(self):
        return self.app._concept_main_tooltip.text

    def enable(self, **extra):
        register.CONFIG.update({"concept_enabled": True, "concept_model": "qwen2.5:3b", **extra})

    def saved_sig(self):
        return vm.concept_signature(register.image_model_settings(vm.ROLE_CONCEPT),
                                    vm.concept_allow_external(register.CONFIG))

    def chk(self, kind, headline, reason="", when=None, sig="saved"):
        return vm.ConceptCheck(kind, headline, reason, time.time() if when is None else when,
                               signature=self.saved_sig() if sig == "saved" else sig)

    def test_off_line_tooltip_and_no_calls(self):
        saved = sys.modules.pop("concept_extract", None)
        try:
            with mock.patch.object(vm, "check_status") as status, \
                    mock.patch.object(vm, "concept_check") as check, \
                    mock.patch.object(vm, "concept_complete") as complete, \
                    mock.patch.object(register, "image_model_settings",
                                      wraps=register.image_model_settings) as settings:
                self.make_app()
                for _ in range(3):
                    self.app._refresh_concept_main_status()
                self.root.update()
                self.assertEqual(self.line(), "온톨로지 사용: – 사용 안 함")
                self.assertEqual(self.color(), gui.ui_theme.SUBTEXT)
                self.assertIn("기본 꺼짐", self.tip())
                self.assertIn("설정 > 온톨로지 사용 탭", self.tip())
                for m in (status, check, complete):
                    self.assertEqual(m.call_count, 0, m)
                # 꺼져 있으면 개념 설정값도 읽지 않는다
                self.assertFalse([c for c in settings.call_args_list if c.args and c.args[0] == vm.ROLE_CONCEPT])
            self.assertNotIn("concept_extract", sys.modules)
            self.assertEqual(self.session.call_count, 0)
            pending = [self.root.tk.call("after", "info", a) for a in self.root.tk.call("after", "info")]
            self.assertFalse([p for p in pending if "concept" in str(p)])
        finally:
            if saved is not None:
                sys.modules["concept_extract"] = saved

    def test_on_states_colors_and_text(self):
        self.enable()
        app = self.make_app()
        now = time.time()
        cases = (
            (self.chk(vm.STATUS_OK, "LLM 서버·모델 확인됨", "", now), gui.ui_theme.SUCCESS, "✓", "정상 -"),
            (self.chk(vm.STATUS_WARN, "모델 없음", "설치 안 됨", now), gui.ui_theme.WARNING, "!", "주의 -"),
            (self.chk(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "꺼짐", now), gui.ui_theme.DANGER, "✗",
             "실패 -"),
        )
        for check, color, icon, meaning in cases:
            app._concept_state()["check"] = check
            app._refresh_concept_main_status()
            self.assertEqual(self.color(), color, check.headline)
            line = self.line()
            self.assertTrue(line.startswith(f"온톨로지 사용: {icon} {check.headline}"), line)
            self.assertIn("Ollama", line)
            self.assertIn("qwen2.5:3b", line)
            self.assertIn("이 PC", line)
            tip = self.tip()
            self.assertTrue(tip.startswith(meaning), tip)
            self.assertIn("마지막 점검: " + time.strftime("%m-%d %H:%M", time.localtime(now)), tip)
            if check.kind == vm.STATUS_OK:
                # QA M-1: 정상('LLM 서버·모델 확인됨')에는 해결 방법(서버 실행 확인 등)이 나오지 않는다
                self.assertNotIn("실행 중인지", tip)
                self.assertNotIn("해결 방법:", tip)
                self.assertIn("추가로 할 일은 없습니다", tip)
            else:
                self.assertIn("해결 방법:", tip)
            if check.reason:
                self.assertIn("사유: " + check.reason, tip)
        # 모델 없음 / 서버 꺼짐 해결 방법
        app._concept_state()["check"] = cases[1][0]
        app._refresh_concept_main_status()
        self.assertIn("ollama pull qwen2.5:3b", self.tip())
        app._concept_state()["check"] = cases[2][0]
        app._refresh_concept_main_status()
        self.assertIn("실행 중인지", self.tip())
        # 점검 중(파랑) / 점검 전(회색)
        app._concept_state()["checking"] = True
        app._refresh_concept_main_status()
        self.assertEqual(self.color(), gui.ui_theme.BRAND)
        self.assertIn("… 점검 중", self.line())
        self.assertTrue(self.tip().startswith("점검 중 -"))
        app._concept_state().update(checking=False, check=None)
        app._refresh_concept_main_status()
        self.assertEqual(self.color(), gui.ui_theme.SUBTEXT)
        self.assertIn("– 점검 전", self.line())
        self.assertTrue(self.tip().startswith("점검 전 -"))
        self.assertEqual(self.session.call_count, 0)

    def test_model_list_failure_fix(self):  # QA L-2
        self.enable()
        app = self.make_app()
        app._concept_state()["check"] = self.chk(vm.STATUS_FAIL, "모델 목록을 읽지 못함", "HTTP 404")
        app._refresh_concept_main_status()
        tip = self.tip()
        for word in ("API 키", "Ollama / OpenAI 호환", "서버 주소"):
            self.assertIn(word, tip, word)
        self.assertNotIn("실행 중인지", tip)

    def test_stale_check_shows_not_checked(self):  # QA L-1
        self.enable()
        app = self.make_app()
        changed = register.image_model_settings(vm.ROLE_CONCEPT)
        changed.model = "other-model"  # 점검 뒤 설정이 바뀐 경우
        other = vm.concept_signature(changed, False)
        self.assertNotEqual(other, self.saved_sig())
        for sig in (other, None):
            app._concept_state()["check"] = self.chk(vm.STATUS_OK, "LLM 서버·모델 확인됨", sig=sig)
            app._refresh_concept_main_status()
            self.assertIn("– 점검 전", self.line())
            self.assertEqual(self.color(), gui.ui_theme.SUBTEXT)
        app._concept_state()["check"] = self.chk(vm.STATUS_OK, "LLM 서버·모델 확인됨")
        app._refresh_concept_main_status()
        self.assertIn("✓", self.line())

    def test_open_tooltip_text_follows_status(self):  # QA L-4
        self.enable()
        app = self.make_app()
        self.root.deiconify()
        self.root.update()
        tooltip = app._concept_main_tooltip
        tooltip._show()
        shown = [w for w in tooltip.tip_window.winfo_children() if isinstance(w, tk.Label)][0]
        self.assertTrue(shown.cget("text").startswith("점검 전 -"))
        app._concept_state()["check"] = self.chk(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "꺼짐")
        app._refresh_concept_main_status()
        self.assertTrue(shown.cget("text").startswith("실패 -"), shown.cget("text"))
        self.assertEqual(shown.cget("text"), tooltip.text)
        # 창이 닫혀 있으면 글자만 바꾸고 오류 없음
        tooltip._hide()
        app._concept_state()["check"] = self.chk(vm.STATUS_OK, "LLM 서버·모델 확인됨")
        app._refresh_concept_main_status()
        self.assertIsNone(tooltip.tip_window)
        self.assertTrue(tooltip.text.startswith("정상 -"))

    def test_background_check_updates_line(self):
        self.enable()
        app = self.make_app()
        app._run_in_worker = lambda win, job, on_done: on_done(job())
        result = self.chk(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "꺼짐")
        with mock.patch.object(vm, "concept_check", return_value=result):
            app._run_concept_check_background()
        self.root.update()  # after(0)로 예약된 갱신
        self.assertTrue(self.line().startswith("온톨로지 사용: ✗ LLM 서버에 연결되지 않음"), self.line())
        self.assertEqual(self.color(), gui.ui_theme.DANGER)

    def test_no_secret_or_path_or_document(self):
        self.enable(concept_provider="custom", concept_url="https://llm.example.com/hidden-path/v1",
                    concept_api_key=FAKE_KEY, concept_allow_external=True)
        app = self.make_app()
        app._concept_state()["check"] = self.chk(vm.STATUS_FAIL, "인증 실패", f"키 {FAKE_KEY} 거부")
        self.assertIn("사유:", self.app._concept_main_view()[2])  # 사유 줄이 실제로 들어가는 경우에도
        app._refresh_concept_main_status()
        for text in (self.line(), self.tip()):
            self.assertNotIn(FAKE_KEY, text)
            self.assertNotIn("hidden-path", text)
            self.assertNotIn("llm.example.com", text)
            self.assertNotIn(DOC_TEXT, text)
        self.assertIn("API 키", self.tip())

    def test_click_opens_concept_tab_and_hides_tooltip(self):
        app = self.make_app()
        label = app.concept_main_label
        self.assertEqual(int(label.cget("takefocus")), 1)
        self.assertEqual(int(label.cget("highlightthickness")), 1)  # 포커스 테두리
        self.assertNotEqual(str(label.cget("highlightcolor")).lower(), str(label.cget("highlightbackground")).lower())
        for seq in ("<Button-1>", "<Return>", "<space>"):
            self.assertIn("_on_concept_main_click", label.bind(seq), seq)
        app._concept_main_tooltip._show()
        self.assertIsNotNone(app._concept_main_tooltip.tip_window)
        with mock.patch.object(app, "open_settings_dialog") as opener:
            self.assertEqual(app._on_concept_main_click(), "break")
        opener.assert_called_once_with(initial_tab=gui.App._SETTINGS_TAB_CONCEPT)
        self.assertIsNone(app._concept_main_tooltip.tip_window)  # 누르면 설명 툴팁은 닫힘
        # 실제로 열면 온톨로지 사용 탭이 선택된다
        app._on_concept_main_click()
        self.root.update_idletasks()
        nb = self.notebook()
        self.assertEqual(nb.tab(nb.select(), "text"), "온톨로지 사용")
        self.assertEqual(self.session.call_count, 0)

    def test_line_wraps_in_narrow_window(self):
        self.enable()
        app = self.make_app()
        app._concept_state()["check"] = vm.ConceptCheck(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "꺼짐", time.time())
        app._refresh_concept_main_status()
        self.root.deiconify()
        self.root.geometry("560x500")
        self.root.update()
        label = app.concept_main_label
        bar = label.master
        self.assertLessEqual(int(label.cget("wraplength")), max(bar.winfo_width() - 8, 150))
        self.assertLessEqual(label.winfo_reqwidth(), bar.winfo_width() + 2)  # 줄이 창 폭을 넘지 않음(잘림 없음)

    def test_tooltip_hides_when_main_window_moves(self):
        app = self.make_app()
        self.root.deiconify()
        self.root.update()
        app._concept_main_tooltip._show()
        self.assertIsNotNone(app._concept_main_tooltip.tip_window)
        self.root.event_generate("<Configure>", x=10, y=10, width=900, height=700)
        self.assertIsNone(app._concept_main_tooltip.tip_window)


if __name__ == "__main__":
    unittest.main()
