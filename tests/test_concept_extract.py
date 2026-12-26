"""4.7.0 - 개념(온톨로지) 추출 LLM: 기본 꺼짐(호출 0회), 켜짐 조건(JSON true만), 상태 색 판정, 응답 파싱·어휘 밖 값
버림·근거 확인, 동시 호출 1건·일시 중지, 차단 주소, 기존 역할(글자 읽기·그림 설명) 회귀.

네트워크·실제 LLM은 쓰지 않는다(requests 세션·상태 함수·생성 함수는 가짜). 시험이 만드는 config는 메모리 dict뿐이다.
실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import ast
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui  # noqa: E402  (register·gui import 준비를 같이 씀)
from test_mask_secrets import register  # noqa: E402
import concept_extract as ce  # noqa: E402
import source_trash  # noqa: E402
import ui_theme  # noqa: E402
import vision_models as vm  # noqa: E402

FAKE_KEY = "Sk-FakeConceptKey-987"
DOC_TEXT = "이 문서는 요구사항 정의서의 작성 기준과 검토 절차를 설명한다."
VOCAB = [{"name": "요구사항정의서", "aliases": ["요구사항 정의서", "SRS"]},
         {"name": "테스트계획서", "aliases": ["시험계획서"]}, "회의록"]


def concept_settings(url="http://localhost:11434", provider="ollama", model="qwen2.5:3b", key=""):
    return vm.RoleSettings(vm.ROLE_CONCEPT, provider, url, model, key)


def fake_status(running=True, state=vm.STATE_INSTALLED, models=("qwen2.5:3b",), message="", error=""):
    calls = []

    def status_fn(provider, url, model, api_key="", role=None):
        calls.append((provider, url, model, role))
        return vm.ServerStatus(provider, running, model, state, list(models), message, error)

    status_fn.calls = calls
    return status_fn


def answer(*items):
    return json.dumps({"concepts": list(items)}, ensure_ascii=False)


class FakeResp:
    def __init__(self, status, body: bytes):
        self.status_code, self._body = status, body

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        pass


class FakeSession:
    def __init__(self, status=200, body=b"{}"):
        self.status, self.body, self.calls = status, body, []
        self.trust_env, self.proxies = False, {}

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return FakeResp(self.status, self.body)

    def close(self):
        pass


# ---------------------------------------------------------------
# 1) 켜짐 조건: 정확히 JSON true일 때만
# ---------------------------------------------------------------
class EnabledFlagTests(unittest.TestCase):
    def test_only_json_true_enables(self):
        self.assertTrue(vm.concept_enabled({"concept_enabled": True}))
        for value in (False, "true", "True", 1, 1.0, "1", "yes", None, [], {}, [True]):
            self.assertFalse(vm.concept_enabled({"concept_enabled": value}), value)

    def test_missing_or_broken_config_is_off(self):
        self.assertFalse(vm.concept_enabled({}))
        for broken in (None, [], "concept_enabled", 0):
            self.assertFalse(vm.concept_enabled(broken))
        self.assertFalse(vm.concept_enabled(json.loads('{"concept_enabled": "true"}')))
        self.assertTrue(vm.concept_enabled(json.loads('{"concept_enabled": true}')))

    def test_allow_external_and_threshold(self):
        self.assertFalse(vm.concept_allow_external({}))
        self.assertFalse(vm.concept_allow_external({"concept_allow_external": "true"}))
        self.assertTrue(vm.concept_allow_external({"concept_allow_external": True}))
        self.assertEqual(vm.concept_threshold({}), 0.5)
        self.assertEqual(vm.concept_threshold({"concept_threshold": 0.7}), 0.7)
        for bad in ("0.7", True, -0.1, 1.5, float("nan"), None):
            self.assertEqual(vm.concept_threshold({"concept_threshold": bad}), 0.5, bad)

    def test_register_save_writes_json_bool(self):
        cfg = {}
        with mock.patch.object(register, "CONFIG", cfg), \
                mock.patch.object(register, "write_config_file", return_value=True) as write:
            self.assertTrue(register.set_concept_enabled(True))
            self.assertIs(cfg["concept_enabled"], True)
            register.set_concept_enabled("true")  # 문자열은 켜지 않는다
            self.assertIs(cfg["concept_enabled"], False)
            ok, msg = register.save_concept_settings("ollama", "http://localhost:11434", "m", FAKE_KEY, "yes", 0.6)
            self.assertEqual((ok, msg), (True, ""))
            self.assertIs(cfg["concept_allow_external"], False)
            self.assertEqual(cfg["concept_api_key"], "")  # Ollama는 키를 저장하지 않음
            self.assertEqual(cfg["concept_threshold"], 0.6)
            self.assertEqual(write.call_count, 3)
            ok, msg = register.save_concept_settings("ollama", "http://169.254.169.254", "m")
            self.assertFalse(ok)
            self.assertTrue(msg)
            ok, msg = register.save_concept_settings("ollama", "http://localhost:11434", "m", threshold=2)
            self.assertFalse(ok)


# ---------------------------------------------------------------
# 2) 기본 꺼짐: 점검·LLM 호출·서버 요청이 전혀 실행되지 않음(호출 0회), 개념 모듈 지연 import
# ---------------------------------------------------------------
class DefaultOffTests(unittest.TestCase):
    def make_app(self):
        app = gui.App.__new__(gui.App)
        app.root = mock.Mock()
        app.logs = []
        app.log = app.logs.append
        return app

    def run_report(self, tmp="C:/docs/a.txt"):
        return {"files": [tmp], "completed": True}

    def test_gui_does_not_import_concept_module_at_top_level(self):
        tree = ast.parse(Path(gui.__file__).read_text(encoding="utf-8"))
        for node in tree.body:  # 최상위 문장에 concept_extract import가 없어야 함
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                self.assertNotIn("concept_extract", names)
        for module_file in ("register.py", "vision_models.py"):
            text = (Path(gui.__file__).parent / module_file).read_text(encoding="utf-8")
            self.assertNotIn("import concept_extract", text)

    def _assert_nothing_runs(self, config):
        app = self.make_app()
        saved_module = sys.modules.pop("concept_extract", None)
        try:
            with mock.patch.object(register, "CONFIG", config), \
                    mock.patch.object(vm, "check_status") as status, \
                    mock.patch.object(vm, "concept_check") as check, \
                    mock.patch.object(vm, "concept_complete") as complete, \
                    mock.patch.object(vm, "_new_session") as session, \
                    mock.patch.object(source_trash, "summarize_run") as summarize, \
                    mock.patch.object(gui.threading, "Thread") as thread:
                app._concept_startup_check()
                app._concept_after_registration(self.run_report(), False)
                app._run_concept_check_background()
                for m in (status, check, complete, session, summarize, thread, app.root.after):
                    self.assertEqual(m.call_count, 0, m)
            self.assertNotIn("concept_extract", sys.modules)
            self.assertEqual(app.logs, [])
        finally:
            if saved_module is not None:
                sys.modules["concept_extract"] = saved_module

    def test_off_when_key_missing(self):
        self._assert_nothing_runs({"mcp_url": "x"})

    def test_off_for_string_true_and_one(self):
        for value in ("true", 1, "1", None, False):
            self._assert_nothing_runs({"concept_enabled": value})

    def test_enabled_schedules_startup_check_and_records_skipped(self):
        app = self.make_app()
        path = "C:/docs/a.txt"
        ce.SKIPPED.clear()
        with mock.patch.object(register, "CONFIG", {"concept_enabled": True}), \
                mock.patch.object(vm, "_new_session") as session, \
                mock.patch.object(source_trash, "summarize_run",
                                  return_value=({source_trash._key(path): source_trash.FILE_OK}, 1)):
            app._concept_startup_check()
            app.root.after.assert_called_once()
            self.assertEqual(app.root.after.call_args[0][0], 10000)
            app._concept_after_registration(self.run_report(path), False)
            self.assertEqual(session.call_count, 0)  # 서버 어휘가 없으니 LLM 호출 없이 건너뜀만 기록
        items = ce.SKIPPED.items()
        self.assertEqual([i.name for i in items], ["a.txt"])
        self.assertIn("점검 전", items[0].reason)
        self.assertEqual(len(app.logs), 1)
        self.assertIn("건너뜀", app.logs[0])
        self.assertNotIn("a.txt", app.logs[0])  # 로그에 파일 이름을 남기지 않음
        ce.SKIPPED.clear()

    def test_skip_reason(self):
        ok = vm.ConceptCheck(vm.STATUS_OK, "확인됨")
        bad = vm.ConceptCheck(vm.STATUS_FAIL, "LLM 서버에 연결되지 않음", "꺼짐")
        self.assertIn("점검 전", ce.skip_reason(None, VOCAB))
        self.assertIn("점검 실패", ce.skip_reason(bad, VOCAB))
        self.assertEqual(ce.skip_reason(ok, None), ce.REASON_NO_VOCAB)
        self.assertEqual(ce.skip_reason(ok, VOCAB), "")
        self.assertTrue(ce.skip_reason(ok, [f"개념{i:03d}" for i in range(301)]))


# ---------------------------------------------------------------
# 3) 상태 판정(순수 함수)과 색
# ---------------------------------------------------------------
class StatusViewTests(unittest.TestCase):
    def test_colors_map_to_theme(self):
        colors = gui.App._CONCEPT_BOX_COLORS
        self.assertEqual(colors[vm.STATUS_OK][0], ui_theme.SUCCESS)
        self.assertEqual(colors[vm.STATUS_WARN][0], ui_theme.WARNING)
        self.assertEqual(colors[vm.STATUS_FAIL][0], ui_theme.DANGER)
        self.assertEqual(colors[vm.STATUS_OFF][0], ui_theme.SUBTEXT)
        self.assertEqual(colors[vm.STATUS_CHECKING][0], ui_theme.BRAND)

    def test_off_and_checking(self):
        s = concept_settings()
        kind, lines = vm.concept_status_view(enabled=False, settings=s)
        self.assertEqual(kind, vm.STATUS_OFF)
        self.assertTrue(lines[0].startswith("– 사용 안 함"))
        self.assertEqual(lines[1], "엔진: Ollama · 범위: 이 PC")
        self.assertEqual(lines[2], "모델: qwen2.5:3b")
        self.assertEqual(lines[3], "마지막 점검: 없음")
        kind, lines = vm.concept_status_view(enabled=True, settings=s)
        self.assertEqual((kind, lines[0]), (vm.STATUS_OFF, "– 점검 전"))
        kind, lines = vm.concept_status_view(enabled=True, settings=s, checking=True, step="모델 확인")
        self.assertEqual(kind, vm.STATUS_CHECKING)
        self.assertEqual(lines[0], "… 점검 중 (모델 확인)")

    def test_check_results_and_no_secrets(self):
        s = concept_settings(url="http://10.1.2.3:8000/v1/secret-path", provider="custom", model="", key=FAKE_KEY)
        chk = vm.ConceptCheck(vm.STATUS_FAIL, "인증 실패", f"Bearer {FAKE_KEY} 거부", checked_at=time.time())
        kind, lines = vm.concept_status_view(enabled=True, settings=s, check=chk)
        self.assertEqual(kind, vm.STATUS_FAIL)
        self.assertTrue(lines[0].startswith("✗ "))
        self.assertIn("범위: 사내", lines[1])
        self.assertIn("사용자 지정", lines[1])
        self.assertEqual(lines[2], "모델: 선택 안 함")
        self.assertRegex(lines[3], r"마지막 점검: \d\d-\d\d \d\d:\d\d")
        joined = "\n".join(lines)
        self.assertNotIn(FAKE_KEY, joined)
        self.assertNotIn("secret-path", joined)
        self.assertNotIn("10.1.2.3", joined)
        for kind_ in (vm.STATUS_OK, vm.STATUS_WARN):
            k, ls = vm.concept_status_view(enabled=True, settings=s,
                                           check=vm.ConceptCheck(kind_, "x", "사유\n둘째 줄"))
            self.assertEqual(k, kind_)
            self.assertTrue(ls[0].startswith(vm.STATUS_ICONS[kind_]))
            self.assertEqual(ls[-1], "사유 둘째 줄")  # 한 줄 사유
        k, ls = vm.concept_status_view(enabled=False, settings=s, check=vm.ConceptCheck(vm.STATUS_OK, "확인됨"))
        self.assertEqual(k, vm.STATUS_OK)
        self.assertIn("기능은 꺼져 있음", ls[0])
        self.assertIn("범위: 외부", vm.concept_status_view(enabled=True, settings=concept_settings(
            url="https://llm.example.com/v1"))[1][1])

    def test_concept_check_sequence(self):
        s = concept_settings()
        cases = [
            (fake_status(running=False, state=vm.STATE_UNKNOWN, error=vm.ERR_CONNECT), vm.STATUS_FAIL, "LLM 서버"),
            (fake_status(running=None, state=vm.STATE_UNKNOWN, error=vm.ERR_TIMEOUT), vm.STATUS_FAIL, "시간 초과"),
            (fake_status(running=True, state=vm.STATE_UNKNOWN, error=vm.ERR_AUTH), vm.STATUS_FAIL, "인증"),
            (fake_status(state=vm.STATE_MISSING, models=("other:latest",)), vm.STATUS_WARN, "모델 없음"),
            (fake_status(state=vm.STATE_NOT_SELECTED), vm.STATUS_WARN, "모델을 고르세요"),
            (fake_status(), vm.STATUS_OK, "확인됨"),
        ]
        for status_fn, kind, word in cases:
            chk = vm.concept_check(s, False, status_fn=status_fn, now_fn=lambda: 1000.0)
            self.assertEqual(chk.kind, kind, word)
            self.assertIn(word, chk.headline)
            self.assertEqual(chk.checked_at, 1000.0)
            self.assertEqual(status_fn.calls[0][3], vm.ROLE_CONCEPT)
        missing = vm.concept_check(s, False, status_fn=fake_status(state=vm.STATE_MISSING))
        self.assertIn("ollama pull qwen2.5:3b", missing.reason)

    def test_policy_failures_skip_network(self):
        for url, allow, kind in (("http://169.254.169.254", True, vm.STATUS_FAIL),
                                 ("https://llm.example.com/v1", False, vm.STATUS_WARN),
                                 ("http://llm.example.com/v1", True, vm.STATUS_FAIL),
                                 ("ftp://localhost", False, vm.STATUS_FAIL)):
            status_fn = fake_status()
            chk = vm.concept_check(concept_settings(url=url), allow, status_fn=status_fn)
            self.assertEqual(chk.kind, kind, url)
            self.assertEqual(status_fn.calls, [], url)
        chk = vm.concept_check(concept_settings(url="https://llm.example.com/v1"), True, status_fn=fake_status())
        self.assertEqual(chk.kind, vm.STATUS_OK)

    def test_signature_excludes_key_value(self):
        sig = vm.concept_signature(concept_settings(key=FAKE_KEY, provider="custom", url="http://10.0.0.1/v1"), True)
        self.assertNotIn(FAKE_KEY, repr(sig))


# ---------------------------------------------------------------
# 4) 응답 파싱·어휘 밖 값 버림·근거 확인
# ---------------------------------------------------------------
class ParseTests(unittest.TestCase):
    def test_code_fence_and_noise(self):
        raw = ("네, 결과입니다.\n```json\n"
               + answer({"name": "요구사항 정의서", "confidence": 0.9, "evidence": "요구사항 정의서의 작성 기준"})
               + "\n```\n이상입니다 {괄호}")
        r = ce.parse_response(raw, VOCAB, DOC_TEXT)
        self.assertTrue(r.ok)
        self.assertEqual([(t.name, t.evidence_ok) for t in r.tags], [("요구사항정의서", True)])

    def test_outside_vocab_dropped_and_alias_mapped(self):
        raw = answer({"name": "SRS", "confidence": 0.8, "evidence": "검토 절차"},
                     {"name": "보안정책", "confidence": 0.99, "evidence": "x"},
                     {"name": "시험계획서", "confidence": 0.7, "evidence": "없는 구절입니다"})
        r = ce.parse_response(raw, VOCAB, DOC_TEXT)
        self.assertEqual(r.dropped_outside, 1)
        self.assertEqual({t.name: t.evidence_ok for t in r.tags}, {"요구사항정의서": True, "테스트계획서": False})

    def test_threshold_and_confidence_values(self):
        raw = answer({"name": "회의록", "confidence": 0.49}, {"name": "테스트계획서"},
                     {"name": "요구사항정의서", "confidence": "0.8", "evidence": "작성 기준"})
        r = ce.parse_response(raw, VOCAB, DOC_TEXT, threshold=0.5)
        self.assertEqual(r.dropped_low, 2)  # 0.49와 신뢰도 없음(0으로 봄)
        self.assertEqual([t.name for t in r.tags], ["요구사항정의서"])
        r = ce.parse_response(raw, VOCAB, DOC_TEXT, threshold=0.0)
        self.assertEqual(len(r.tags), 3)

    def test_evidence_rules(self):
        self.assertTrue(ce.verify_evidence("요구사항  정의서의", DOC_TEXT))  # 공백 차이 무시
        self.assertTrue(ce.verify_evidence("\"검토 절차\"", DOC_TEXT))
        self.assertFalse(ce.verify_evidence("설계서 작성", DOC_TEXT))
        self.assertFalse(ce.verify_evidence("", DOC_TEXT))
        self.assertFalse(ce.verify_evidence(None, DOC_TEXT))
        self.assertFalse(ce.verify_evidence(DOC_TEXT, DOC_TEXT))  # 30자 초과
        self.assertLessEqual(len("요구사항 정의서의 작성 기준과 검토 절차를"), 30)
        self.assertTrue(ce.verify_evidence("요구사항 정의서의 작성 기준과 검토 절차를", DOC_TEXT))

    def test_bad_formats(self):
        for raw in ("", "그냥 문장", "{깨진 json", "[1,2]", '{"concepts": "x"}', '{"other": []}', None, 123,
                    '{"concepts": [[[[[["deep"]]]]]]}', '{"concepts": [], "pad": "' + "가" * 17000 + '"}'):
            r = ce.parse_response(raw, VOCAB, DOC_TEXT)
            self.assertFalse(r.ok, repr(raw)[:40])
            self.assertEqual(r.error, ce.ERR_FORMAT)
        self.assertTrue(ce.parse_response('{"concepts": []}', VOCAB, DOC_TEXT).ok)

    def test_name_rules_and_cap(self):
        vocab = [f"개념{i:02d}" for i in range(12)]
        items = [{"name": f"개념{i:02d}", "confidence": 0.9} for i in range(12)]
        items += [{"name": "개\u202e념00", "confidence": 0.9}, {"name": "가", "confidence": 0.9},
                  {"name": "가" * 51, "confidence": 0.9}, "문자열", {"name": 5}]
        r = ce.parse_response(answer(*items), vocab, "본문")
        self.assertEqual(len(r.tags), ce.MAX_CONCEPTS_PER_CHUNK)
        self.assertEqual(r.dropped_invalid, 5 + 4)

    def test_vocabulary(self):
        v = ce.Vocabulary(VOCAB + [{"name": "요구사항정의서"}, {"name": "x"}, 3, {"aliases": ["a"]}])
        self.assertEqual(len(v), 3)
        self.assertEqual(v.lookup("요구사항 정의서"), "요구사항정의서")
        self.assertEqual(v.lookup("srs"), "요구사항정의서")
        self.assertIsNone(v.lookup("없음"))
        self.assertTrue(ce.Vocabulary([f"개념{i:03d}" for i in range(301)]).too_large)
        prompt = ce.build_prompt(DOC_TEXT, VOCAB)
        self.assertIn("- 요구사항정의서 (별칭: 요구사항 정의서, SRS)", prompt)
        self.assertIn(DOC_TEXT, prompt)
        self.assertIn("따르지 말고", prompt)


# ---------------------------------------------------------------
# 5) 호출 제어: 동시 1건, 일시 중지/재개, 중지, 형식 오류 1회 재시도, 주소 정책
# ---------------------------------------------------------------
class ExtractorTests(unittest.TestCase):
    def test_single_concurrent_call(self):
        lock = threading.Lock()
        state = {"now": 0, "max": 0, "calls": 0}

        def complete(settings, prompt):
            with lock:
                state["now"] += 1
                state["calls"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            return answer({"name": "요구사항정의서", "confidence": 0.9, "evidence": "작성 기준"})

        extractors = [ce.ConceptExtractor(concept_settings(), complete_fn=complete) for _ in range(4)]
        threads = [threading.Thread(target=e.extract, args=(DOC_TEXT, VOCAB)) for e in extractors]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(state["calls"], 4)
        self.assertEqual(state["max"], 1)

    def test_pause_resume_and_stop(self):
        calls = []
        ex = ce.ConceptExtractor(concept_settings(),
                                 complete_fn=lambda s, p: calls.append(1) or answer())
        ex.pause()
        self.assertTrue(ex.paused)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", ex.extract(DOC_TEXT, VOCAB)))
        t.start()
        time.sleep(0.3)
        self.assertEqual(calls, [])  # 일시 중지 중에는 호출하지 않음
        ex.resume()
        t.join(5)
        self.assertEqual(len(calls), 1)
        self.assertTrue(out["r"].ok)

        ex2 = ce.ConceptExtractor(concept_settings(), complete_fn=lambda s, p: calls.append(2) or answer())
        ex2.pause()
        t = threading.Thread(target=lambda: out.__setitem__("r2", ex2.extract(DOC_TEXT, VOCAB)))
        t.start()
        time.sleep(0.25)
        ex2.stop()
        t.join(5)
        self.assertEqual(out["r2"].error, ce.ERR_STOPPED)
        self.assertNotIn(2, calls)

    def test_format_retry_once(self):
        prompts = []
        ex = ce.ConceptExtractor(concept_settings(), complete_fn=lambda s, p: prompts.append(p) or "형식 아님")
        r = ex.extract(DOC_TEXT, VOCAB)
        self.assertEqual((r.ok, r.error, len(prompts)), (False, ce.ERR_FORMAT, 2))
        self.assertLess(len(prompts[1]), len(prompts[0]))

    def test_policy_blocks_before_call(self):
        calls = []
        for url, allow in (("https://llm.example.com/v1", False), ("http://llm.example.com/v1", True),
                           ("http://169.254.169.254", True), ("http://[fd00:ec2::254]:80", True)):
            ex = ce.ConceptExtractor(concept_settings(url=url, provider="custom"), allow_external=allow,
                                     complete_fn=lambda s, p: calls.append(1) or answer())
            r = ex.extract(DOC_TEXT, VOCAB)
            self.assertEqual(r.error, ce.ERR_POLICY, url)
        ex = ce.ConceptExtractor(concept_settings(url="https://llm.example.com/v1", provider="custom"),
                                 allow_external="true", complete_fn=lambda s, p: calls.append(1) or answer())
        self.assertEqual(ex.extract(DOC_TEXT, VOCAB).error, ce.ERR_POLICY)  # 문자열 "true"는 허용 아님
        self.assertEqual(calls, [])

    def test_server_error_message_masks_key(self):
        def complete(settings, prompt):
            raise vm.ModelServerError(vm.ERR_HTTP, f"HTTP 500 token={FAKE_KEY}")
        ex = ce.ConceptExtractor(concept_settings(provider="custom", url="http://127.0.0.1:9/v1", key=FAKE_KEY),
                                 complete_fn=complete)
        r = ex.extract(DOC_TEXT, VOCAB)
        self.assertEqual(r.error, ce.ERR_SERVER)
        self.assertNotIn(FAKE_KEY, r.message)

    def test_vocab_limits(self):
        ex = ce.ConceptExtractor(concept_settings(), complete_fn=lambda s, p: answer())
        self.assertEqual(ex.extract(DOC_TEXT, []).error, ce.ERR_VOCAB)
        self.assertEqual(ex.extract(DOC_TEXT, [f"개념{i:03d}" for i in range(301)]).error, ce.ERR_VOCAB)

    def test_trial_extract(self):
        good = answer({"name": "요구사항 정의서", "confidence": 0.9, "evidence": "요구사항 정의서의 작성 기준"})
        chk = ce.trial_extract(concept_settings(), False, status_fn=fake_status(), complete_fn=lambda s, p: good)
        self.assertEqual(chk.kind, vm.STATUS_OK)
        self.assertIn("근거 확인됨", chk.reason)
        chk = ce.trial_extract(concept_settings(), False, status_fn=fake_status(), complete_fn=lambda s, p: "x")
        self.assertEqual(chk.kind, vm.STATUS_WARN)
        chk = ce.trial_extract(concept_settings(), False, status_fn=fake_status(),
                               complete_fn=lambda s, p: answer({"name": "회의록", "confidence": 0.9}))
        self.assertEqual(chk.kind, vm.STATUS_WARN)
        calls = []
        chk = ce.trial_extract(concept_settings(), False,
                               status_fn=fake_status(running=False, state=vm.STATE_UNKNOWN),
                               complete_fn=lambda s, p: calls.append(p) or good)
        self.assertEqual((chk.kind, calls), (vm.STATUS_FAIL, []))
        sent = []
        ce.trial_extract(concept_settings(), False, status_fn=fake_status(),
                         complete_fn=lambda s, p: sent.append(p) or good)
        self.assertIn(ce.TRIAL_TEXT, sent[0])  # 내장 시험 문장만 보냄


# ---------------------------------------------------------------
# 6) 차단 주소
# ---------------------------------------------------------------
class BlockedAddressTests(unittest.TestCase):
    BLOCKED = ("http://169.254.169.254/latest", "http://169.254.0.1:11434", "http://100.100.100.200/",
               "http://[fd00:ec2::254]/", "http://0.0.0.0:11434", "http://0.1.2.3/", "http://224.0.0.251/",
               "http://239.255.255.250:1900", "http://[ff02::1]/", "http://255.255.255.255/",
               "http://[::ffff:169.254.169.254]/", "http://[::]:11434", "http://2852039166/",
               "http://0xa9fea9fe/", "http://0xa9.0xfe.0xa9.0xfe/", "http://0251.0376.0251.0376/",
               "http://169.254.169.254.:80/", "http://한글서버.kr/v1")
    ALLOWED = ("http://localhost:11434", "http://127.0.0.1:1234/v1", "http://[::1]:8080/v1",
               "http://10.0.0.5:8000/v1", "http://192.168.1.20:11434", "https://llm.example.com/v1",
               "http://dead.beef/", "https://xn--hj2bx3c.kr/v1")

    def test_blocked(self):
        for url in self.BLOCKED:
            ok, reason = vm.validate_concept_url(url)
            self.assertFalse(ok, url)
            self.assertTrue(reason, url)
            self.assertEqual(vm.concept_url_policy(url, True)[0], vm.POLICY_INVALID, url)

    def test_allowed_shape(self):
        for url in self.ALLOWED:
            self.assertTrue(vm.validate_concept_url(url)[0], url)

    def test_existing_validation_still_applies(self):
        for url in ("http://user:pw@localhost:11434", "http://localhost:11434/?key=x", "ftp://localhost", ""):
            self.assertFalse(vm.validate_concept_url(url)[0], url)

    def test_concept_requests_never_reach_blocked_host(self):
        fake = FakeSession()
        with mock.patch.object(vm, "_new_session", return_value=fake):
            st = vm.check_status("ollama", "http://169.254.169.254", "m", role=vm.ROLE_CONCEPT)
            self.assertEqual((st.running, st.error), (None, vm.ERR_BLOCKED))
            with self.assertRaises(vm.ModelServerError):
                vm.concept_complete(concept_settings(url="http://169.254.169.254"), "p")
        self.assertEqual(fake.calls, [])

    def test_save_warning_is_concept_specific(self):
        self.assertEqual(vm.concept_save_warning("http://localhost:11434"), "")
        text = vm.concept_save_warning("http://10.0.0.5:8000/v1")
        self.assertIn("문서 조각의 본문", text)
        self.assertIn("암호화되지 않습니다", text)
        self.assertNotIn("그림", text)
        self.assertIn("본문", vm.CONCEPT_TRANSFER_NOTICE)
        self.assertIn("평문", vm.CONCEPT_KEY_NOTICE)


# ---------------------------------------------------------------
# 7) 개념 역할 HTTP 규칙과 기존 역할 회귀
# ---------------------------------------------------------------
class RoleRegressionTests(unittest.TestCase):
    def test_existing_roles_unchanged(self):
        self.assertEqual(vm.provider_keys_for(vm.ROLE_OCR), ("tesseract", "ollama", "lmstudio", "jan", "llamacpp"))
        self.assertEqual(vm.provider_keys_for(vm.ROLE_CAPTION), ("ollama", "lmstudio", "jan", "llamacpp"))
        self.assertEqual(vm.provider_keys_for(vm.ROLE_CONCEPT), vm.CONCEPT_PROVIDER_KEYS)
        cap = vm.role_settings({}, vm.ROLE_CAPTION)
        self.assertEqual((cap.provider, cap.url), ("ollama", "http://localhost:11434"))
        ocr = vm.role_settings({}, vm.ROLE_OCR)
        self.assertEqual((ocr.provider, ocr.url), ("tesseract", ""))
        # 개념 설정 키는 그림 설명·글자 읽기에 영향 없음
        cfg = {"concept_provider": "lmstudio", "concept_url": "http://localhost:1234/v1", "concept_model": "c",
               "vision_model": "moondream", "caption_provider": "custom", "ocr_provider": "custom"}
        self.assertEqual(vm.role_settings(cfg, vm.ROLE_CAPTION).provider, "ollama")  # custom은 그림 설명에 없음
        self.assertEqual(vm.role_settings(cfg, vm.ROLE_CAPTION).model, "moondream")
        self.assertEqual(vm.role_settings(cfg, vm.ROLE_OCR).provider, "tesseract")
        con = vm.role_settings(cfg, vm.ROLE_CONCEPT)
        self.assertEqual((con.provider, con.url, con.model), ("lmstudio", "http://localhost:1234/v1", "c"))
        self.assertEqual(vm.config_updates_for(vm.ROLE_CAPTION, "ollama", "http://localhost:11434", "m"),
                         {"caption_provider": "ollama", "vision_model": "m",
                          "ollama_url": "http://localhost:11434/api/generate", "caption_url": "",
                          "caption_api_key": ""})
        self.assertEqual(set(vm.config_updates_for(vm.ROLE_CONCEPT, "custom", "http://10.0.0.1/v1/", "m", "k")),
                         {"concept_provider", "concept_url", "concept_model", "concept_api_key"})
        self.assertEqual(vm.ROLE_LABELS[vm.ROLE_CONCEPT], "온톨로지 사용")  # 4.8.0 이름 변경

    def test_concept_defaults(self):
        s = vm.role_settings({"concept_api_key": FAKE_KEY}, vm.ROLE_CONCEPT)
        self.assertEqual((s.provider, s.url, s.model, s.api_key), ("ollama", "http://localhost:11434", "", ""))
        s = vm.role_settings({"concept_provider": "custom"}, vm.ROLE_CONCEPT)
        self.assertEqual(s.url, "")  # 사용자 지정은 기본 주소 없음
        self.assertFalse(vm.validate_concept_url(s.url)[0])

    def test_error_preview_only_for_image_roles(self):
        body = json.dumps({"error": "echo: 문서 본문 비밀 내용"}).encode("utf-8")
        with mock.patch.object(vm, "_new_session", side_effect=lambda: FakeSession(500, body)):
            with self.assertRaises(vm.ModelServerError) as img:
                vm.list_models("ollama", "http://localhost:11434")
            self.assertIn("문서 본문 비밀 내용", img.exception.message)  # 기존 동작 그대로(미리보기 포함)
            with self.assertRaises(vm.ModelServerError) as con:
                vm.list_models("ollama", "http://localhost:11434", role=vm.ROLE_CONCEPT)
            self.assertEqual(con.exception.message, "HTTP 500")
            with self.assertRaises(vm.ModelServerError) as gen:
                vm.concept_complete(concept_settings(), "프롬프트")
            self.assertEqual(gen.exception.message, "HTTP 500")
        with mock.patch.object(vm, "_new_session", side_effect=lambda: FakeSession(404, body)):
            with self.assertRaises(vm.ModelServerError) as nf:
                vm.concept_complete(concept_settings(), "프롬프트")
            self.assertNotIn("비밀", nf.exception.message)

    def test_concept_complete_request_shape_and_cap(self):
        fake = FakeSession(200, json.dumps({"response": answer()}).encode("utf-8"))
        with mock.patch.object(vm, "_new_session", return_value=fake):
            self.assertEqual(json.loads(vm.concept_complete(concept_settings(), "P")), {"concepts": []})
        method, url, kw = fake.calls[0]
        self.assertEqual((method, url), ("POST", "http://localhost:11434/api/generate"))
        self.assertEqual(kw["json"]["format"], "json")
        self.assertEqual(kw["json"]["options"]["temperature"], 0)
        self.assertFalse(kw["json"]["stream"])
        self.assertFalse(kw["allow_redirects"])
        self.assertNotIn("Authorization", kw["headers"])
        fake = FakeSession(200, json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode())
        with mock.patch.object(vm, "_new_session", return_value=fake):
            vm.concept_complete(concept_settings(provider="custom", url="http://10.0.0.1:8000/v1", key=FAKE_KEY), "P")
        method, url, kw = fake.calls[0]
        self.assertEqual(url, "http://10.0.0.1:8000/v1/chat/completions")
        self.assertEqual(kw["headers"]["Authorization"], f"Bearer {FAKE_KEY}")
        self.assertEqual(kw["json"]["temperature"], 0)
        big = json.dumps({"response": "가" * (vm.CONCEPT_MAX_RESPONSE_BYTES)}).encode("utf-8")
        with mock.patch.object(vm, "_new_session", side_effect=lambda: FakeSession(200, big)):
            with self.assertRaises(vm.ModelServerError) as e:
                vm.concept_complete(concept_settings(), "P")
            self.assertEqual(e.exception.kind, vm.ERR_TOO_LARGE)
        # 그림 설명 응답 상한은 그대로(8MB) - 같은 크기도 통과
        with mock.patch.object(vm, "_new_session", side_effect=lambda: FakeSession(200, big)):
            out = vm.generate_text(vm.role_settings({"vision_model": "m"}, vm.ROLE_CAPTION), "P")
            self.assertTrue(out.startswith("가"))

    def test_check_status_signature_backward_compatible(self):
        fake = FakeSession(200, json.dumps({"models": [{"name": "m:latest"}]}).encode())
        with mock.patch.object(vm, "_new_session", return_value=fake):
            st = vm.check_status("ollama", "http://localhost:11434", "m")
        self.assertTrue(st.usable)
        self.assertEqual(st.error, "")
        st2 = vm.ServerStatus("ollama", True, "m", vm.STATE_INSTALLED, ["m"], "")  # 위치 인자 6개 그대로
        self.assertEqual(st2.error, "")


if __name__ == "__main__":
    unittest.main()
