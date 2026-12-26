"""4.7.0 QA 후속(낮음 L1~L7·L9·L10, 보통 M1) - 개념 추출.

- L1: concept_complete가 외부 허용 여부·https를 스스로도 검사(이중 방어), 기존 호출 경로는 그대로
- L2: IPv6 링크 로컬·NAT64·6to4·IPv4-compatible 안에 든 차단 주소 거부
- L3: 근거 구절 최소 2자
- L4: 첫 '{'가 JSON이 아니면 다음 '{'부터 다시(시도 횟수 상한)
- L5: 시작 점검이 끝나면 열린 설정 화면 상태 박스 갱신(닫혔으면 무시)
- L6: '외부 전송 허용'만 새로 켜서 저장해도 확인창
- L7: ModelServerError 외 예외도 안전한 실패(예외 이름만)
- L9: 사용 방법 화면 설정 설명에 개념 추출(기본 꺼짐) 안내
- L10: 설정 화면 개념 추출 구역 흐름(숨긴 Tk 창, 네트워크는 가짜)
- M1: 점검 결과 설정이 저장 설정과 다르면 '재점검 필요', 저장하면 점검 결과 초기화

네트워크·실제 LLM·config.json 쓰기 없음. 실행: 저장소 루트에서 python -m unittest discover -s tests
"""
import json
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_concept_extract import (DOC_TEXT, FAKE_KEY, VOCAB, FakeSession, answer,  # noqa: E402
                                  concept_settings, fake_status)
from test_gui_connect_and_usage import _NoThread, _texts  # noqa: E402
import concept_extract as ce  # noqa: E402
import concept_guard  # noqa: E402
import source_trash  # noqa: E402
import vision_models as vm  # noqa: E402

EXT_URL = "https://llm.example.com/v1"
GOOD = answer({"name": "요구사항 정의서", "confidence": 0.9, "evidence": "요구사항 정의서의 작성 기준"})


def _sync_worker(win, job, on_done):
    """_run_in_worker 대역: 같은 스레드에서 바로 실행(결과나 예외를 on_done으로)."""
    try:
        result = job()
    except BaseException as e:  # noqa: BLE001
        result = e
    on_done(result)


# ---------------------------------------------------------------
# L1: concept_complete 이중 방어
# ---------------------------------------------------------------
class CompleteDoubleCheckTests(unittest.TestCase):
    def openai_session(self):
        return FakeSession(200, json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode())

    def test_external_needs_allow_true_and_https(self):
        s = concept_settings(provider="custom", url=EXT_URL, key=FAKE_KEY)
        for allow in (False, "true", 1, None):
            fake = self.openai_session()
            with mock.patch.object(vm, "_new_session", return_value=fake):
                with self.assertRaises(vm.ModelServerError) as e:
                    vm.concept_complete(s, "P", allow_external=allow)
            self.assertEqual(e.exception.kind, vm.ERR_BLOCKED, allow)
            self.assertEqual(fake.calls, [], allow)
        fake = self.openai_session()
        with mock.patch.object(vm, "_new_session", return_value=fake):
            with self.assertRaises(vm.ModelServerError):  # 외부 http는 허용해도 거부
                vm.concept_complete(concept_settings(provider="custom", url="http://llm.example.com/v1"), "P",
                                    allow_external=True)
            self.assertEqual(fake.calls, [])
            self.assertEqual(vm.concept_complete(s, "P", allow_external=True), "{}")
        self.assertEqual(fake.calls[0][1], EXT_URL + "/chat/completions")

    def test_default_keyword_keeps_local_and_private(self):
        for url, provider in (("http://localhost:11434", "ollama"), ("http://10.0.0.1:8000/v1", "custom")):
            body = (json.dumps({"response": "{}"}) if provider == "ollama"
                    else json.dumps({"choices": [{"message": {"content": "{}"}}]})).encode()
            fake = FakeSession(200, body)
            with mock.patch.object(vm, "_new_session", return_value=fake):
                self.assertEqual(vm.concept_complete(concept_settings(url=url, provider=provider), "P"), "{}")
            self.assertEqual(len(fake.calls), 1, url)

    def test_extractor_default_path_passes_allow(self):
        s = concept_settings(provider="custom", url=EXT_URL, key=FAKE_KEY)
        fake = FakeSession(200, json.dumps({"choices": [{"message": {"content": GOOD}}]},
                                           ensure_ascii=False).encode("utf-8"))
        with mock.patch.object(vm, "_new_session", return_value=fake):
            r = ce.ConceptExtractor(s, allow_external=True).extract(DOC_TEXT, VOCAB)
        self.assertTrue(r.ok)
        self.assertEqual(len(fake.calls), 1)
        # 정책 검사를 건너뛴 경로라도(직접 _call) 허용 안 함이면 concept_complete가 막는다
        ex = ce.ConceptExtractor(s, allow_external=False)
        fake = FakeSession(200, b"{}")
        with mock.patch.object(vm, "_new_session", return_value=fake):
            with self.assertRaises(vm.ModelServerError):
                ex._call("P")
        self.assertEqual(fake.calls, [])


# ---------------------------------------------------------------
# L2: IPv6 안에 든 차단 주소
# ---------------------------------------------------------------
class Ipv6EmbeddedBlockTests(unittest.TestCase):
    BLOCKED = ("http://[fe80::1]/", "http://[fe80::a9fe:a9fe]:11434/", "http://[febf:ffff::1]/",
               "http://[64:ff9b::a9fe:a9fe]/", "http://[64:ff9b::169.254.169.254]/",
               "http://[64:ff9b::6464:64c8]/", "http://[64:ff9b::0.0.0.1]/",
               "http://[2002:a9fe:a9fe::]/", "http://[2002:a9fe:a9fe:1::5]/", "http://[2002:e000:fb::]/",
               "http://[::a9fe:a9fe]/", "http://[::169.254.169.254]/", "http://[::ffff:100.100.100.200]/")
    ALLOWED = ("http://[::1]:8080/v1", "http://[64:ff9b::a00:5]/", "http://[2002:a00:5::]/",
               "http://[fd12:3456::1]/", "http://[fec0::1]/")

    def test_blocked(self):
        for url in self.BLOCKED:
            ok, reason = vm.validate_concept_url(url)
            self.assertFalse(ok, url)
            self.assertTrue(reason, url)
            self.assertEqual(vm.concept_url_policy(url, True)[0], vm.POLICY_INVALID, url)

    def test_allowed(self):
        for url in self.ALLOWED:
            self.assertTrue(vm.validate_concept_url(url)[0], url)

    def test_image_roles_unchanged(self):
        # 이미지 역할 주소 검사(validate_server_url)는 그대로 - 개념 역할만 거부
        self.assertTrue(vm.validate_server_url("http://[fe80::1]/")[0])


# ---------------------------------------------------------------
# L3: 근거 최소 길이, L4: JSON 재시도
# ---------------------------------------------------------------
class EvidenceAndJsonTests(unittest.TestCase):
    def test_evidence_min_two_chars(self):
        self.assertFalse(ce.verify_evidence("요", DOC_TEXT))
        self.assertFalse(ce.verify_evidence(" \"요\" ", DOC_TEXT))
        self.assertTrue(ce.verify_evidence("문서", DOC_TEXT))
        r = ce.parse_response(answer({"name": "회의록", "confidence": 0.9, "evidence": "이"}), VOCAB, DOC_TEXT)
        self.assertEqual([(t.name, t.evidence_ok) for t in r.tags], [("회의록", False)])

    def test_retry_from_next_brace(self):
        raw = "설명: {괄호} 와 {\"미완성\" 다음이 결과입니다\n" + answer(
            {"name": "SRS", "confidence": 0.8, "evidence": "검토 절차"})
        r = ce.parse_response(raw, VOCAB, DOC_TEXT)
        self.assertTrue(r.ok)
        self.assertEqual([t.name for t in r.tags], ["요구사항정의서"])
        self.assertEqual(ce.extract_json_object("{x} {\"a\": 1}"), {"a": 1})

    def test_attempt_cap(self):
        noise = "{x} " * ce.MAX_JSON_ATTEMPTS
        self.assertIsNone(ce.extract_json_object(noise + '{"concepts": []}'))
        self.assertEqual(ce.extract_json_object("{x} " * (ce.MAX_JSON_ATTEMPTS - 1) + '{"concepts": []}'),
                         {"concepts": []})
        started = time.monotonic()
        self.assertIsNone(ce.extract_json_object("{" * 60000 + '{"concepts": []}'))
        self.assertIsNone(ce.extract_json_object(('{"a": "' + "가" * 20000) * 20))
        self.assertLess(time.monotonic() - started, 2.0)

    def test_limits_still_apply(self):
        self.assertIsNone(ce.extract_json_object('{x} {"concepts": [[[[[["deep"]]]]]]}'))
        self.assertIsNone(ce.extract_json_object('{x} {"concepts": [], "pad": "' + "가" * 17000 + '"}'))


# ---------------------------------------------------------------
# L7: 그 밖의 예외도 안전한 실패
# ---------------------------------------------------------------
class ExtractorUnexpectedErrorTests(unittest.TestCase):
    def test_other_exception_returns_safe_result(self):
        def complete(settings, prompt):
            raise RuntimeError(f"echo {DOC_TEXT} {FAKE_KEY}")

        r = ce.ConceptExtractor(concept_settings(key=FAKE_KEY), complete_fn=complete).extract(DOC_TEXT, VOCAB)
        self.assertFalse(r.ok)
        self.assertEqual(r.error, ce.ERR_SERVER)
        self.assertIn("RuntimeError", r.message)
        self.assertNotIn(DOC_TEXT, r.message)
        self.assertNotIn(FAKE_KEY, r.message)

    def test_trial_extract_reports_failure(self):
        def complete(settings, prompt):
            raise ValueError("본문")
        chk = ce.trial_extract(concept_settings(), False, status_fn=fake_status(), complete_fn=complete)
        self.assertEqual(chk.kind, vm.STATUS_FAIL)
        self.assertIn("ValueError", chk.reason)
        self.assertNotIn("본문", chk.reason)


# ---------------------------------------------------------------
# M1: 점검 설정과 저장 설정 비교, L5: 시작 점검 뒤 상태 박스 갱신(창 없이)
# ---------------------------------------------------------------
class RecheckAndRefreshTests(unittest.TestCase):
    def setUp(self):
        concept_guard.install(self)  # 실제 게이트웨이 호출 금지·연동 관리자 격리(S-M3)

    def make_app(self):
        app = gui.App.__new__(gui.App)
        app.root = mock.Mock()
        app.logs = []
        app.log = app.logs.append
        app._run_in_worker = _sync_worker
        return app

    def test_skip_reason_signature(self):
        sig_a = vm.concept_signature(concept_settings(), False)
        sig_b = vm.concept_signature(concept_settings(model="other"), False)
        ok = vm.ConceptCheck(vm.STATUS_OK, "확인됨", signature=sig_a)
        self.assertEqual(ce.skip_reason(ok, VOCAB, sig_b), ce.REASON_RECHECK)
        self.assertEqual(ce.skip_reason(ok, VOCAB, sig_a), "")
        self.assertEqual(ce.skip_reason(ok, VOCAB), "")  # 서명을 안 주면 예전과 같음
        self.assertIn("점검 전", ce.skip_reason(None, VOCAB, sig_a))

    def test_after_registration_needs_recheck_when_settings_changed(self):
        app = self.make_app()
        path = "C:/docs/a.txt"
        cfg = {"concept_enabled": True, "concept_model": "qwen2.5:3b"}
        with mock.patch.object(register, "CONFIG", cfg):
            current = vm.concept_signature(register.image_model_settings(vm.ROLE_CONCEPT), False)
        old = vm.concept_signature(concept_settings(model="old-model"), False)
        ce.SKIPPED.clear()
        import concept_sync
        chunks = {("qdrant_store_proposal", register.normalize_source(path)): {0: DOC_TEXT}}
        try:
            # 4.8.0: 점검 뒤 설정이 바뀌었으면 '재점검 필요'로 건너뜀(분류 작업을 넘기지 않음)
            app._concept_state()["check"] = vm.ConceptCheck(vm.STATUS_OK, "확인됨", signature=old)
            with mock.patch.object(register, "CONFIG", cfg), \
                    mock.patch.object(concept_sync.ConceptSync, "submit") as submit, \
                    mock.patch.object(source_trash, "summarize_run",
                                      return_value=({source_trash._key(path): source_trash.FILE_OK}, 1)):
                app._concept_after_registration({"files": [path], "completed": True}, False, chunks)
            self.assertIn("재점검 필요", ce.SKIPPED.items()[-1].reason)
            submit.assert_not_called()
            # 지금 설정의 점검 결과면 건너뛰지 않고 백그라운드 분류로 넘긴다(서버 개념 목록은 저장소별로 그쪽에서 확인)
            ce.SKIPPED.clear()
            app._concept_state()["check"] = vm.ConceptCheck(vm.STATUS_OK, "확인됨", signature=current)
            with mock.patch.object(register, "CONFIG", cfg), \
                    mock.patch.object(concept_sync.ConceptSync, "submit") as submit, \
                    mock.patch.object(source_trash, "summarize_run",
                                      return_value=({source_trash._key(path): source_trash.FILE_OK}, 1)):
                app._concept_after_registration({"files": [path], "completed": True}, False, chunks)
            self.assertEqual(ce.SKIPPED.items(), [])
            jobs = submit.call_args[0][0]
            self.assertEqual([(j.store, j.source, j.name, j.chunks) for j in jobs],
                             [("proposal", register.normalize_source(path), "a.txt", {0: DOC_TEXT})])
        finally:
            ce.SKIPPED.clear()

    def test_startup_check_schedules_box_refresh(self):
        app = self.make_app()
        result = vm.ConceptCheck(vm.STATUS_OK, "확인됨")
        # 4.8.0(S-M3): 서버 연동 시작은 가짜로 - 실제 연동 관리자·저장소 주소로 어휘 조회를 시작하지 않게
        with mock.patch.object(register, "CONFIG", {"concept_enabled": True}), \
                mock.patch.object(vm, "concept_check", return_value=result), \
                mock.patch.object(gui.App, "_concept_start_sync") as start_sync:
            app._run_concept_check_background()
        start_sync.assert_called_once_with()
        self.assertIs(app._concept_state()["check"], result)
        self.assertFalse(app._concept_state()["checking"])
        app.root.after.assert_called_once_with(0, app._refresh_concept_box_if_open)

    def test_refresh_ignores_missing_or_closed_window(self):
        app = self.make_app()
        app._refresh_concept_box_if_open()  # 설정 화면을 연 적 없음
        refresh = mock.Mock()
        frame = mock.Mock()
        frame.winfo_exists.return_value = 0
        app.concept_widgets = {"frame": frame, "refresh": refresh}
        app._refresh_concept_box_if_open()
        refresh.assert_not_called()
        frame.winfo_exists.side_effect = tk.TclError("destroyed")
        app._refresh_concept_box_if_open()
        refresh.assert_not_called()
        frame.winfo_exists.side_effect, frame.winfo_exists.return_value = None, 1
        app._refresh_concept_box_if_open()
        refresh.assert_called_once()


# ---------------------------------------------------------------
# L10(+L5·L6·M1·L9): 설정 화면 온톨로지 사용 구역을 숨긴 Tk 창으로
# ---------------------------------------------------------------
class ConceptSettingsGuiTest(unittest.TestCase):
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
            del register.CONFIG[key]  # 시험 PC의 개념 설정이 섞이지 않게(patch.dict가 끝나면 되돌림)
        ce.SKIPPED.clear()
        self.app = gui.App(self.root)
        self.root.update_idletasks()
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_CONCEPT)
        self.root.update_idletasks()
        self.app._run_in_worker = _sync_worker  # 설정 화면을 연 뒤에만 동기 실행으로(다른 탭의 작업은 건드리지 않음)
        self.w = self.app.concept_widgets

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

    def set_url(self, url):
        entry = self.w["url_entry"]
        entry.delete(0, "end")
        entry.insert(0, url)
        # 숨긴 창에서는 키 이벤트가 전달되지 않을 수 있어, 같은 on_change에 연결된 모델 변수 쓰기로 갱신
        self.w["model_var"].set(self.w["model_var"].get())
        self.root.update_idletasks()

    def head(self):
        return self.w["head_label"].cget("text")

    def test_default_off_and_save_check_trial_enable_flow(self):
        w = self.w
        self.assertIn("기본 사용 안 함", w["frame"].cget("text"))
        self.assertTrue(self.head().startswith("– 사용 안 함"), self.head())
        self.assertIn("현재: 사용 안 함", [t for t in _texts(w["frame"]) if t.startswith("현재:")])
        self.assertEqual(str(w["enable_btn"].cget("state")), "disabled")
        self.assertIs(w["allow_var"].get(), False)
        self.assertEqual(w["url_entry"].get(), "http://localhost:11434")
        # 저장(이 PC 주소 - 확인창 없음)
        w["model_var"].set("qwen2.5:3b")
        with mock.patch.object(gui.messagebox, "askyesno") as ask:
            w["save_btn"].invoke()
            ask.assert_not_called()
        self.assertEqual(register.CONFIG.get("concept_model"), "qwen2.5:3b")
        self.assertIsNone(self.app._concept_state()["check"])
        # [점검]: 상태 함수만 가짜(문서 없음)
        with mock.patch.object(vm, "check_status", fake_status()):
            w["check_btn"].invoke()
        self.assertTrue(self.head().startswith("✓ LLM 서버·모델 확인됨"), self.head())
        self.assertIsNotNone(self.app._concept_state()["check"])
        self.assertEqual(str(w["enable_btn"].cget("state")), "disabled")  # 시험 추출 전에는 못 켬
        # [시험 추출] 통과 뒤 [켜기]
        with mock.patch.object(vm, "check_status", fake_status()), \
                mock.patch.object(vm, "concept_complete", return_value=GOOD) as complete:
            w["trial_btn"].invoke()
        self.assertEqual(complete.call_count, 1)
        self.assertIn(ce.TRIAL_TEXT, complete.call_args.args[1])
        self.assertTrue(self.head().startswith("✓ 사용 가능 (시험 추출 성공)"), self.head())
        self.assertEqual(str(w["enable_btn"].cget("state")), "normal")
        w["enable_btn"].invoke()
        self.assertIs(register.CONFIG.get("concept_enabled"), True)
        self.assertIn("현재: 사용 중", [t for t in _texts(w["frame"]) if t.startswith("현재:")])
        # 4.7.1: 메인 화면 온톨로지 사용 줄도 같은 점검 결과로 갱신
        self.assertIn("✓", self.app.concept_main_label.cget("text"))
        self.assertEqual(str(self.app.concept_main_label.cget("fg")), gui.ui_theme.SUCCESS)
        self.assertEqual(str(w["disable_btn"].cget("state")), "normal")
        # 저장하면 등록 후 판단용 점검 결과 초기화(M1)
        with mock.patch.object(gui.messagebox, "askyesno"):
            w["save_btn"].invoke()
        self.assertIsNone(self.app._concept_state()["check"])
        w["disable_btn"].invoke()
        self.assertIs(register.CONFIG.get("concept_enabled"), False)
        self.assertEqual(self.app.concept_main_label.cget("text"), "온톨로지 사용: – 사용 안 함")
        self.assertEqual(self.session.call_count, 0)

    def test_save_and_disable_stop_background_classification(self):
        """4.8.0 보안 S-M1: [저장]·[끄기]는 진행 중인 백그라운드 분류를 멈춘다(저장은 남은 파일을 '재점검 필요'로)."""
        import concept_sync
        mgr = concept_sync.peek_manager()  # concept_guard가 넣은 격리 관리자
        with mock.patch.object(mgr, "stop_current") as stop:
            self.w["model_var"].set("qwen2.5:3b")
            with mock.patch.object(gui.messagebox, "askyesno"):
                self.w["save_btn"].invoke()
            stop.assert_called_once_with(ce.REASON_RECHECK)
            stop.reset_mock()
            self.w["disable_btn"].config(state="normal")
            self.w["disable_btn"].invoke()
            stop.assert_called_once_with("")
        # 연동 모듈이 불려 있지 않으면(한 번도 켜지 않음) import·관리자 생성 없이 끝
        with mock.patch.dict(sys.modules):
            sys.modules.pop("concept_sync", None)
            gui.App._concept_stop_current(recheck=True)
            self.assertNotIn("concept_sync", sys.modules)
        self.assertEqual(self.session.call_count, 0)

    def test_external_allow_confirm_on_save(self):
        w = self.w
        self.set_url(EXT_URL)
        self.assertIn("범위: 외부", w["scope_label"].cget("text"))
        # 주소 변경: 확인창(아니요면 저장 안 함)
        with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            w["save_btn"].invoke()
            ask.assert_called_once()
            self.assertEqual(ask.call_args.kwargs.get("default"), "no")
        self.assertNotIn("llm.example.com", str(register.CONFIG.get("concept_url")))
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True):
            w["save_btn"].invoke()
        self.assertIn("llm.example.com", register.CONFIG.get("concept_url"))
        self.assertIs(register.CONFIG.get("concept_allow_external"), False)
        # 주소 그대로, '외부 전송 허용'만 새로 켜서 저장 - 확인창이 떠야 함(L6)
        w["allow_var"].set(True)
        with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            w["save_btn"].invoke()
            ask.assert_called_once()
        self.assertIs(register.CONFIG.get("concept_allow_external"), False)
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True) as ask:
            w["save_btn"].invoke()
            ask.assert_called_once()
        self.assertIs(register.CONFIG.get("concept_allow_external"), True)
        # 아무것도 안 바꾸고 다시 저장, 허용을 끄는 저장은 확인창 없음
        with mock.patch.object(gui.messagebox, "askyesno") as ask:
            w["save_btn"].invoke()
            w["allow_var"].set(False)
            w["save_btn"].invoke()
            ask.assert_not_called()
        self.assertIs(register.CONFIG.get("concept_allow_external"), False)
        self.assertEqual(self.session.call_count, 0)

    def test_startup_check_refreshes_open_box(self):
        register.CONFIG["concept_enabled"] = True
        sig = vm.concept_signature(register.image_model_settings(vm.ROLE_CONCEPT), False)
        result = vm.ConceptCheck(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "꺼짐", time.time(), signature=sig)
        self.assertFalse(self.head().startswith("✗"))
        with mock.patch.object(vm, "concept_check", return_value=result):
            self.app._run_concept_check_background()
        self.root.update()  # after(0)로 예약된 갱신 실행
        self.assertTrue(self.head().startswith("✗ LLM 서버에 연결되지 않음"), self.head())
        # 창을 닫은 뒤 끝난 점검은 무시(오류 없음)
        self.app.settings_window.destroy()
        self.root.update()
        with mock.patch.object(vm, "concept_check", return_value=result):
            self.app._run_concept_check_background()
        self.root.update()

    def test_manual_mentions_concept_setting(self):
        self.app.settings_window.destroy()
        self.app._show_usage_guide()
        self.root.update_idletasks()
        wins = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
        guide = [w for w in wins if "프로그램 사용 방법" in w.title()]
        self.assertEqual(len(guide), 1)
        body = "\n".join(_texts(guide[0]))
        self.assertIn("'온톨로지 사용'(기본 꺼짐, 별도 탭)", body)
        self.assertIn("[시험 추출] 통과 뒤 [켜기]", body)
        # 4.7.1: 탭 순서·재실행 유지·메인 화면 상태 줄 안내
        self.assertIn("이미지 처리 모델 · 온톨로지 사용", body)
        self.assertIn("다시 실행해도 유지", body)
        self.assertIn("온톨로지 사용 상태 줄", body)


if __name__ == "__main__":
    unittest.main()
