"""4.8.0 - 온톨로지 사용(개념 분류) 서버 연동(concept_sync), 가짜 게이트웨이로.

- 어휘 조회 상태: 정상 / 구버전("Unknown tool") / enabled=false / api 불일치 / 조회 실패 / 주소 미설정, 30분 캐시
- 태그 전송: 200개·256KB 분할, 모델 이름 정리, 저장소 키별 분당 20회
- 실패 사유: rate_limited(retry_after)·graph_unavailable·busy·timeout·네트워크 → 대기열 /
  invalid_args·too_large·forbidden·disabled·error → 폐기+사유 표시
- 어휘 판(rev) 변경 → 캐시 무효화·재분류 가능 표시, 대기열 재전송·재시작 후 이어서·지수 백오프·상한
- 개인 저장소: new 비전송, 외부 LLM 주소 차단
- 로그·진행 로그·오류 문구에 본문·개념 이름·파일 이름·키 없음, LLM 없음·연결 실패에도 등록은 정상
- 꺼짐: 연동 모듈 import·어휘 조회·태그 전송·대기열 파일 읽기 0회
- QA 보통(a): 점검 서명에 키 지문 - 저장하지 않은 다른 키의 점검 결과를 저장 설정의 결과로 쓰지 않음

네트워크·실제 LLM은 쓰지 않는다. 대기열 파일은 임시 폴더에만 만든다.
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import asyncio
import contextlib
import copy
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_concept_extract import DOC_TEXT, FAKE_KEY, answer, concept_settings  # noqa: E402
import concept_extract as ce  # noqa: E402
import concept_guard  # noqa: E402
import concept_sync as cs  # noqa: E402
import source_trash  # noqa: E402
import vision_models as vm  # noqa: E402

REV = 3036
SOURCE = "C:\\문서\\비밀사업_요구사항.txt"
NAME = "비밀사업_요구사항.txt"
CONCEPT_A = "요구사항정의서"
CONCEPT_B = "테스트계획서"
NEW_NAME = "인수시험절차"
VOCAB = [{"name": CONCEPT_A, "aliases": ["요구사항 정의서", "SRS"], "parent": "분석 산출물"},
         {"name": CONCEPT_B, "aliases": ["시험계획서"], "parent": None}]
GOOD = answer({"name": "요구사항 정의서", "confidence": 0.9, "evidence": "요구사항 정의서의 작성 기준"})
GOOD_NEW = json.dumps({"concepts": [{"name": "SRS", "confidence": 0.9, "evidence": "검토 절차"}],
                       "new": [NEW_NAME]}, ensure_ascii=False)
SENSITIVE = (DOC_TEXT, CONCEPT_A, CONCEPT_B, NEW_NAME, FAKE_KEY, NAME, "비밀사업")


def vocab_response(enabled=True, rev=REV, api=1, accept_new=True, max_tags=200):
    return {"api": api, "enabled": enabled, "rev": rev, "concept_count": len(VOCAB), "concepts": VOCAB,
            "limits": {"max_concepts_per_chunk": 8, "max_new_per_chunk": 3, "max_tags_per_call": max_tags},
            "accept_new": accept_new}


def tag_ok(rev=REV, not_found=0):
    return {"ok": True, "linked": 1, "unknown": 0, "pending_saved": 0, "not_found": not_found, "rev": rev}


class FakeGateway:
    """call_fn(store, tool, args) 대역. vocab: 저장소별 응답(dict) 또는 예외. tag: 응답 목록(순서대로, 다 쓰면 정상)."""

    def __init__(self, vocab=None, tags=None):
        self.vocab = vocab if vocab is not None else vocab_response()
        self.tags = list(tags or [])
        self.calls = []

    def __call__(self, store, tool, args):
        self.calls.append((store, tool, copy.deepcopy(args)))
        if tool == cs.VOCAB_TOOL:
            value = self.vocab.get(store, self.vocab) if isinstance(self.vocab, dict) and store in self.vocab \
                else self.vocab
            if isinstance(value, Exception):
                raise value
            return copy.deepcopy(value)
        value = self.tags.pop(0) if self.tags else tag_ok()
        if isinstance(value, Exception):
            raise value
        return value

    def tool_calls(self, tool):
        return [c for c in self.calls if c[1] == tool]


class Clock:
    def __init__(self, start=1_000_000.0):
        self.t = start

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(seconds, 0.01)


class _Base(unittest.TestCase):
    def setUp(self):
        concept_guard.install(self)  # 실제 게이트웨이 호출 금지·연동 관리자 격리(S-M3)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue_path = Path(self.tmp.name) / cs.QUEUE_FILE_NAME
        self.clock = Clock()
        self.logs = []
        self.state = {"check": None}
        self.complete_calls = []
        self.answer = GOOD
        # 저장소별 키 URL 지문(가짜 - 실제 주소를 읽지 않음). 바꾸면 '저장소 키 교체'
        self.url_fps = {s: cs.url_fingerprint("https://gw.example.org/mcp?key=" + s) for s in cs.STORES}
        ce.SKIPPED.clear()
        self.addCleanup(ce.SKIPPED.clear)

    def settings(self, url="http://localhost:11434", provider="ollama", model="qwen2.5:3b-instruct q4", key=""):
        return concept_settings(url=url, provider=provider, model=model, key=key)

    def make(self, gateway, settings=None, allow=False, check_kind=vm.STATUS_OK):
        settings = settings or self.settings()
        mgr = cs.ConceptSync(self.queue_path, call_fn=gateway, now_fn=self.clock, sleep_fn=self.clock.sleep,
                             limiter=cs.RateLimiter(now_fn=self.clock, sleep_fn=self.clock.sleep),
                             url_fp_fn=lambda store: self.url_fps.get(store, ""))

        def complete(s, prompt):
            self.complete_calls.append(prompt)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

        def check_fn(s, a):
            return vm.ConceptCheck(check_kind, "확인됨" if check_kind == vm.STATUS_OK else "LLM 서버에 연결되지 않음",
                                   "", self.clock(), signature=vm.concept_signature(s, a))

        self.check_fn_calls = 0

        def counted_check(s, a):
            self.check_fn_calls += 1
            return check_fn(s, a)

        self.enabled = True
        host = cs.Host(enabled=lambda: self.enabled, settings=lambda: settings, allow_external=lambda: allow,
                       get_check=lambda: self.state["check"], set_check=lambda c: self.state.__setitem__("check", c),
                       log=self.logs.append, check_fn=counted_check, complete_fn=complete)
        mgr._host = host
        return mgr

    def job(self, store="proposal", chunks=None, source=SOURCE):
        return cs.Job(store, source, NAME, chunks if chunks is not None else {0: DOC_TEXT, 1: DOC_TEXT})

    def assert_no_sensitive(self, texts):
        joined = "\n".join(texts)
        for word in SENSITIVE:
            self.assertNotIn(word, joined)


# ---------------------------------------------------------------
# 어휘 조회 상태와 30분 캐시
# ---------------------------------------------------------------
class VocabularyTests(_Base):
    def test_normal_classify_and_tag(self):
        gw = FakeGateway()
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal")])
        tags = gw.tool_calls(cs.TAG_TOOL)
        self.assertEqual(len(tags), 1)
        store, _tool, args = tags[0]
        self.assertEqual(store, "proposal")
        self.assertEqual(args["store"], "proposal")
        self.assertEqual(args["source"], SOURCE)
        self.assertEqual(args["vrev"], REV)
        self.assertEqual(args["model"], "qwen2.5:3b-instructq4")  # 허용 문자만
        self.assertEqual(args["tags"], [
            {"chunk_index": 0, "concepts": [CONCEPT_A], "evidence_ok": [True], "new": []},
            {"chunk_index": 1, "concepts": [CONCEPT_A], "evidence_ok": [True], "new": []}])
        self.assertEqual(gw.tool_calls(cs.VOCAB_TOOL)[0][2], {"store": "proposal"})
        self.assertIn("청크 2개 중 2개 완료", self.logs[-1])
        self.assertEqual(ce.SKIPPED.items(), [])
        self.assertIn("정상(판 3036·개념 2)", "\n".join(mgr.status_lines()))
        self.assert_no_sensitive(self.logs + mgr.status_lines())

    def test_new_candidates_only_when_accepted(self):
        self.answer = GOOD_NEW
        gw = FakeGateway()
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL)[0][2]["tags"][0]["new"], [NEW_NAME])
        self.assertIn('"new"', self.complete_calls[0])  # accept_new일 때만 프롬프트에 새 후보를 묻는다
        gw2 = FakeGateway(vocab_response(accept_new=False))
        self.complete_calls.clear()
        mgr2 = self.make(gw2)
        mgr2._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(gw2.tool_calls(cs.TAG_TOOL)[0][2]["tags"][0]["new"], [])
        self.assertNotIn('"new"', self.complete_calls[0])

    def _skip_case(self, vocab, word, short=None):
        gw = FakeGateway(vocab)
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal")])
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])
        self.assertEqual(self.complete_calls, [])  # LLM에 본문을 보내지 않음
        self.assertIn(word, ce.SKIPPED.items()[-1].reason)
        self.assertEqual(ce.SKIPPED.items()[-1].name, NAME)  # 화면 목록에만 이름
        self.assertTrue(any("건너뜀" in line and word in line for line in self.logs), self.logs)
        if short:
            self.assertIn(short, mgr.short_status())
        self.assert_no_sensitive(self.logs)
        return mgr, gw

    def test_old_server_unknown_tool(self):
        self._skip_case(register.ConceptToolError("unknown_tool", "Unknown tool: qdrant_concept_vocabulary"),
                        "구버전 서버", "서버 구버전 서버")

    def test_disabled(self):
        self._skip_case(vocab_response(enabled=False), "서버 개념 기능(온톨로지) 꺼짐", "서버 꺼짐")

    def test_api_mismatch(self):
        self._skip_case(vocab_response(api=2), "서버 버전이 맞지 않음", "api 불일치")
        ce.SKIPPED.clear()
        self._skip_case({"enabled": True}, "서버 버전이 맞지 않음")  # api 없음도 불일치

    def test_lookup_failure_and_short_cache(self):
        mgr, gw = self._skip_case(register.ConceptToolError("network", "connect failed key=abc"),
                                  "조회 실패", "서버 조회 실패")
        mgr._classify_batch([self.job("proposal")])
        self.assertEqual(len(gw.tool_calls(cs.VOCAB_TOOL)), 1)  # 5분 안에는 다시 묻지 않음
        self.clock.t += cs.FAILED_CACHE_SECONDS + 1
        mgr._classify_batch([self.job("proposal")])
        self.assertEqual(len(gw.tool_calls(cs.VOCAB_TOOL)), 2)

    def test_not_configured(self):
        self._skip_case(register.ConceptToolError("not_configured"), "주소 미설정")

    def test_thirty_minute_cache(self):
        gw = FakeGateway()
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal")])
        self.clock.t += cs.CACHE_SECONDS - 60
        mgr._classify_batch([self.job("proposal")])
        self.assertEqual(len(gw.tool_calls(cs.VOCAB_TOOL)), 1)  # 만료 전 재조회 없음
        self.clock.t += 120
        mgr._classify_batch([self.job("proposal")])
        self.assertEqual(len(gw.tool_calls(cs.VOCAB_TOOL)), 2)
        mgr._classify_batch([self.job("mine")])  # 저장소별 캐시
        self.assertEqual([c[0] for c in gw.tool_calls(cs.VOCAB_TOOL)], ["proposal", "proposal", "mine"])

    def test_parse_vocabulary_limits_and_mine(self):
        info = cs.parse_vocabulary("mine", vocab_response(accept_new=True), 1.0)
        self.assertTrue(info.usable)
        self.assertFalse(info.accept_new)  # 개인 저장소는 서버 값과 무관
        info = cs.parse_vocabulary("proposal", dict(vocab_response(), limits={"max_tags_per_call": 999,
                                                                            "max_concepts_per_chunk": 20}), 1.0)
        self.assertEqual((info.max_tags, info.max_concepts), (200, 8))
        self.assertEqual(cs.parse_vocabulary("proposal", vocab_response(rev=True), 1.0).rev, 0)


# ---------------------------------------------------------------
# 나누기·모델 이름·호출 한도
# ---------------------------------------------------------------
class SplitAndLimitTests(_Base):
    def test_split_by_count(self):
        tags = [{"chunk_index": i, "concepts": [CONCEPT_A], "evidence_ok": [True], "new": []} for i in range(450)]
        batches = cs.split_tags("proposal", SOURCE, tags, "m", REV)
        self.assertEqual([len(b) for b in batches], [200, 200, 50])
        self.assertEqual(sum(batches, []), tags)
        self.assertEqual([len(b) for b in cs.split_tags("proposal", SOURCE, tags, "m", REV, 100)],
                         [100, 100, 100, 100, 50])
        self.assertEqual(max(len(b) for b in cs.split_tags("proposal", SOURCE, tags, "m", REV, 999)), 200)

    def test_split_by_size(self):
        long = "가" * 50
        tags = [{"chunk_index": i, "concepts": [long + str(j) for j in range(8)], "evidence_ok": [True] * 8,
                 "new": [long] * 3} for i in range(200)]
        batches = cs.split_tags("proposal", "가" * 500, tags, "m", REV)
        self.assertGreater(len(batches), 1)
        for batch in batches:
            args = cs.tag_args("proposal", "가" * 500, batch, "m", REV)
            self.assertLessEqual(cs.args_bytes(args), cs.ARGS_BYTES_TARGET)
            self.assertLessEqual(len(json.dumps(args, ensure_ascii=False).encode("utf-8")), cs.MAX_ARGS_BYTES)
        self.assertEqual(sum(batches, []), tags)

    def test_classify_sends_in_server_sized_batches(self):
        gw = FakeGateway(vocab_response(max_tags=2))
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal", {i: DOC_TEXT for i in range(5)})])
        self.assertEqual([len(c[2]["tags"]) for c in gw.tool_calls(cs.TAG_TOOL)], [2, 2, 1])

    def test_model_name(self):
        self.assertEqual(cs.safe_model_name("qwen2.5:3b"), "qwen2.5:3b")
        self.assertEqual(cs.safe_model_name("hf.co/org/모델 이름"), "hf.co/org/")
        self.assertEqual(cs.safe_model_name("한글모델"), "unknown")
        self.assertEqual(cs.safe_model_name(""), "unknown")
        self.assertEqual(len(cs.safe_model_name("a" * 100)), 64)

    def test_rate_limit_twenty_per_minute(self):
        limiter = cs.RateLimiter(now_fn=self.clock, sleep_fn=self.clock.sleep)
        start = self.clock()
        for _ in range(20):
            limiter.acquire("proposal")
        self.assertEqual(self.clock(), start)  # 20회까지는 기다리지 않음
        limiter.acquire("proposal")
        self.assertGreaterEqual(self.clock() - start, 60.0)
        limiter.acquire("mine")  # 저장소(키)별로 따로 센다
        limiter.block("mine", 30)
        before = self.clock()
        limiter.acquire("mine")
        self.assertGreaterEqual(self.clock() - before, 30.0)

    def test_tag_calls_respect_rate_limit(self):
        gw = FakeGateway(vocab_response(max_tags=1))
        mgr = self.make(gw)
        start = self.clock()
        mgr._classify_batch([self.job("proposal", {i: DOC_TEXT for i in range(25)})])
        self.assertEqual(len(gw.tool_calls(cs.TAG_TOOL)), 25)
        self.assertGreaterEqual(self.clock() - start, 60.0)  # 어휘 1 + 태그 25 = 26회 -> 1분 넘게 걸림


# ---------------------------------------------------------------
# 실패 사유별 처리, 대기열
# ---------------------------------------------------------------
class FailureAndQueueTests(_Base):
    def run_with(self, response):
        gw = FakeGateway(tags=[response])
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        return mgr, gw

    def test_retry_reasons_go_to_queue(self):
        for reason in ("rate_limited", "graph_unavailable", "busy", "timeout"):
            self.queue_path.unlink(missing_ok=True)
            resp = {"ok": False, "reason": reason}
            if reason == "rate_limited":
                resp["retry_after"] = 120
            mgr, _gw = self.run_with(resp)
            self.assertEqual(len(mgr.queue), 1, reason)
            item = mgr.queue.items[0]
            self.assertEqual(item["reason"], reason)
            self.assertGreaterEqual(item["next_at"] - self.clock(), 120 if reason == "rate_limited" else 30)
            self.assertEqual(mgr.last_discard, "")
            self.assertIn("재전송 대기 1건", "\n".join(mgr.status_lines()))
            self.assertIn("대기 1건", mgr.short_status())
            self.assertTrue(self.queue_path.exists())
            if reason == "rate_limited":
                self.assertGreaterEqual(mgr.limiter.wait_time("proposal"), 119)

    def test_network_and_timeout_errors_go_to_queue(self):
        for kind in ("network", "timeout"):
            self.queue_path.unlink(missing_ok=True)
            mgr, _gw = self.run_with(register.ConceptToolError(kind, "boom key=zzz"))
            self.assertEqual([i["reason"] for i in mgr.queue.items], [kind])

    def test_discard_reasons_show_reason_only(self):
        for reason, label in (("invalid_args", "형식 오류"), ("too_large", "요청이 너무 큼"), ("forbidden", "권한 없음"),
                              ("disabled", "서버 기능 꺼짐"), ("error", "서버 오류"), ("weird", "알 수 없는 응답")):
            self.queue_path.unlink(missing_ok=True)
            mgr, gw = self.run_with({"ok": False, "reason": reason})
            self.assertEqual(len(mgr.queue), 0, reason)
            self.assertEqual(len(gw.tool_calls(cs.TAG_TOOL)), 1, reason)  # 재시도 없음
            self.assertIn(label, mgr.last_discard)
            self.assertIn("최근 폐기: " + label, "\n".join(mgr.status_lines()))
            self.assertIn("폐기 1", self.logs[-1])

    def test_unknown_tool_on_tag_discards_and_invalidates(self):
        mgr, _gw = self.run_with(register.ConceptToolError("unknown_tool", "Unknown tool: qdrant_concept_tag"))
        self.assertEqual(len(mgr.queue), 0)
        self.assertIn("구버전 서버", mgr.last_discard)
        self.assertIsNone(mgr.cache.peek("proposal"))

    def test_queue_resend_after_restart_with_backoff(self):
        mgr, _gw = self.run_with({"ok": False, "reason": "busy"})
        self.assertEqual(len(mgr.queue), 1)
        saved = json.loads(self.queue_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["items"][0]["tags"][0]["concepts"], [CONCEPT_A])  # 재전송용 로컬 데이터
        self.assertNotIn(DOC_TEXT, self.queue_path.read_text(encoding="utf-8"))  # 본문은 넣지 않음
        # 프로그램 재시작: 같은 파일로 새 관리자
        gw2 = FakeGateway(tags=[{"ok": False, "reason": "graph_unavailable"}, tag_ok()])
        mgr2 = self.make(gw2)
        self.assertEqual(len(mgr2.queue), 1)
        self.assertIsNone(mgr2.queue.due())  # 아직 시각 전
        self.clock.t += 31
        item = mgr2.queue.due()
        self.assertIsNotNone(item)
        self.assertEqual(mgr2._send_queued(item), "retry")
        self.assertEqual(item["attempts"], 2)
        self.assertGreaterEqual(item["next_at"] - self.clock(), cs.BACKOFF_BASE * 2)  # 지수 백오프(30 -> 60 -> 120초)
        self.clock.t = item["next_at"] + 1
        self.assertEqual(mgr2._send_queued(mgr2.queue.due()), "ok")
        self.assertEqual(len(mgr2.queue), 0)
        self.assertEqual(json.loads(self.queue_path.read_text(encoding="utf-8"))["items"], [])
        self.assertEqual(len(gw2.tool_calls(cs.VOCAB_TOOL)), 0)  # 재전송은 어휘를 다시 묻지 않음
        self.assertTrue(any("대기열 재전송 성공" in line for line in self.logs))
        self.assert_no_sensitive(self.logs)

    def test_attempt_limit_drops(self):
        mgr = self.make(FakeGateway(tags=[{"ok": False, "reason": "busy"}] * 20))
        mgr.queue.add("proposal", SOURCE, [{"chunk_index": 0, "concepts": [], "evidence_ok": [], "new": []}],
                      "m", REV, "busy", 0, attempts=cs.QUEUE_MAX_ATTEMPTS - 1, ufp=mgr._url_fp("proposal"))
        self.assertEqual(mgr._send_queued(mgr.queue.items[0]), "drop")
        self.assertEqual(len(mgr.queue), 0)
        self.assertIn("재시도 한도 초과", mgr.last_discard)

    def test_queue_limits_and_corrupt_file(self):
        q = cs.TagQueue(self.queue_path, self.clock)
        tag = {"chunk_index": 0, "concepts": [CONCEPT_A], "evidence_ok": [True], "new": []}
        for _ in range(cs.QUEUE_MAX_ITEMS + 5):
            q.add("proposal", SOURCE, [tag], "m", REV, "busy", 30)
        self.assertEqual(len(q), cs.QUEUE_MAX_ITEMS)
        q.clear()
        q.add("proposal", SOURCE, [tag] * cs.QUEUE_MAX_TAGS, "m", REV, "busy", 30)
        q.add("proposal", SOURCE, [tag] * 10, "m", REV, "busy", 30)
        self.assertLessEqual(q.tag_count(), cs.QUEUE_MAX_TAGS)
        self.clock.t += cs.QUEUE_MAX_AGE + 1
        self.assertEqual(len(cs.TagQueue(self.queue_path, self.clock)), 0)  # 오래된 항목은 버림
        self.queue_path.write_text("{깨진", encoding="utf-8")
        self.assertEqual(len(cs.TagQueue(self.queue_path, self.clock)), 0)

    def test_not_found_resends_later(self):
        mgr, _gw = self.run_with(tag_ok(not_found=1))
        self.assertEqual([(i["reason"], i["nf"]) for i in mgr.queue.items], [("not_found", 1)])


# ---------------------------------------------------------------
# 어휘 판 변경
# ---------------------------------------------------------------
class RevisionTests(_Base):
    def test_rev_change_invalidates_and_marks_reclassify(self):
        gw = FakeGateway(tags=[tag_ok(rev=REV + 1)])
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertIsNone(mgr.cache.peek("proposal"))  # 다음 분류 때 다시 받는다
        self.assertEqual(mgr.current_revs["proposal"], REV + 1)
        self.assertEqual(mgr.reclass_count(), 1)
        self.assertIn("재분류 가능 1개 파일", "\n".join(mgr.status_lines()))
        self.assertIn("재분류 가능 1", mgr.short_status())
        # 다시 받은 어휘(새 판)로 분류하면 재분류 대상에서 빠진다
        gw.vocab = vocab_response(rev=REV + 1)
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(len(gw.tool_calls(cs.VOCAB_TOOL)), 2)
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL)[-1][2]["vrev"], REV + 1)
        self.assertEqual(mgr.reclass_count(), 0)
        # 재시작해도 파일별 판은 남는다
        self.assertEqual(len(cs.TagQueue(self.queue_path, self.clock).files), 1)


# ---------------------------------------------------------------
# 개인 저장소 정책
# ---------------------------------------------------------------
class PersonalStoreTests(_Base):
    def test_mine_never_sends_new(self):
        self.answer = GOOD_NEW
        gw = FakeGateway(vocab_response(accept_new=True))  # 서버가 잘못 true를 줘도
        mgr = self.make(gw)
        mgr._classify_batch([self.job("mine", {0: DOC_TEXT})])
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL)[0][2]["tags"][0]["new"], [])
        self.assertNotIn('"new"', self.complete_calls[0])

    def test_mine_blocks_external_llm(self):
        ext = self.settings(url="https://llm.example.com/v1", provider="custom", key=FAKE_KEY)
        gw = FakeGateway()
        mgr = self.make(gw, settings=ext, allow=True)
        mgr._classify_batch([self.job("mine")])
        self.assertEqual(self.complete_calls, [])
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])
        self.assertEqual(ce.SKIPPED.items()[-1].reason, cs.REASON_PRIVATE_EXTERNAL)
        self.assert_no_sensitive(self.logs)
        # 같은 외부 주소라도 제안서 저장소는 (외부 허용을 켠 경우) 분류한다
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(len(self.complete_calls), 1)
        # 사내 주소는 개인 저장소도 허용
        mgr2 = self.make(FakeGateway(), settings=self.settings(url="http://10.0.0.5:8000/v1", provider="custom"))
        mgr2._classify_batch([self.job("mine", {0: DOC_TEXT})])
        self.assertEqual(len(self.complete_calls), 2)

    def test_file_skip_reason_function(self):
        s = self.settings(url="https://llm.example.com/v1", provider="custom")
        sig = vm.concept_signature(s, True)
        check = vm.ConceptCheck(vm.STATUS_OK, "확인됨", signature=sig)
        ok = cs.parse_vocabulary("mine", vocab_response(), 1.0)
        self.assertEqual(cs.file_skip_reason(check, sig, ok, "mine", s), cs.REASON_PRIVATE_EXTERNAL)
        self.assertEqual(cs.file_skip_reason(check, sig, ok, "proposal", s), "")


# ---------------------------------------------------------------
# LLM 없음·연결 실패, 로그 안전, 점검 재사용
# ---------------------------------------------------------------
class SafetyTests(_Base):
    def test_llm_down_skips_without_gateway_calls(self):
        gw = FakeGateway()
        mgr = self.make(gw, check_kind=vm.STATUS_FAIL)
        mgr._classify_batch([self.job("proposal")])
        self.assertEqual(gw.calls, [])
        self.assertIn("점검 실패", ce.SKIPPED.items()[-1].reason)

    def test_llm_errors_stop_file_without_sending(self):
        self.answer = vm.ModelServerError(vm.ERR_CONNECT, f"연결 실패 {FAKE_KEY} {DOC_TEXT}")
        gw = FakeGateway()
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal", {i: DOC_TEXT for i in range(10)})])
        self.assertEqual(len(self.complete_calls), cs.MAX_CONSECUTIVE_SERVER_ERRORS)
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])
        self.assertEqual(ce.SKIPPED.items()[-1].reason, cs.REASON_LLM_FAILED)
        self.assert_no_sensitive(self.logs + mgr.status_lines())

    def test_logs_and_app_log_have_no_body_names_or_keys(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda r: records.append(r.getMessage())
        root = logging.getLogger()
        root.addHandler(handler)
        old_level = root.level
        root.setLevel(logging.DEBUG)
        try:
            for responses in ([{"ok": False, "reason": "forbidden"}], [register.ConceptToolError("network", FAKE_KEY)],
                              [tag_ok(rev=REV + 5)]):
                gw = FakeGateway(tags=responses)
                mgr = self.make(gw, settings=self.settings(key=FAKE_KEY))
                mgr._classify_batch([self.job("proposal")])
            self.queue_path.write_text("{깨진", encoding="utf-8")
            cs.TagQueue(self.queue_path, self.clock)
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        self.assert_no_sensitive(records + self.logs + mgr.status_lines() + [mgr.short_status()])
        self.assertTrue(records)  # 깨진 대기열 경고는 남는다(이름·내용 없이)

    def test_stale_or_other_key_check_is_rechecked(self):
        gw = FakeGateway()
        s = self.settings(key=FAKE_KEY, provider="custom", url="http://10.0.0.5:8000/v1")
        mgr = self.make(gw, settings=s)
        other = self.settings(key="Other-Key-1", provider="custom", url="http://10.0.0.5:8000/v1")
        self.state["check"] = vm.ConceptCheck(vm.STATUS_OK, "확인됨", checked_at=self.clock(),
                                              signature=vm.concept_signature(other, False))
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(self.check_fn_calls, 1)  # 다른 키의 점검 결과는 쓰지 않고 다시 점검
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(self.check_fn_calls, 1)  # 30분 안·같은 설정이면 그대로
        self.clock.t += cs.CHECK_MAX_AGE + 1
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(self.check_fn_calls, 2)

    def test_signature_includes_key_fingerprint(self):
        a = vm.concept_signature(self.settings(provider="custom", url="http://10.0.0.1/v1", key=FAKE_KEY), False)
        b = vm.concept_signature(self.settings(provider="custom", url="http://10.0.0.1/v1", key="Other-Key-1"), False)
        self.assertNotEqual(a, b)
        self.assertNotIn(FAKE_KEY, repr(a))
        self.assertEqual(vm.concept_signature(self.settings(), False)[3], "")

    def test_disable_stops_before_sending(self):
        gw = FakeGateway()
        mgr = self.make(gw)

        def complete(s, prompt):
            self.enabled = False  # 첫 조각 분류 중에 사용자가 끔
            return GOOD

        mgr._host.complete_fn = complete
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT, 1: DOC_TEXT})])
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])

    def test_background_thread_end_to_end(self):
        gw = FakeGateway()
        mgr = self.make(gw)
        host = mgr._host
        mgr.submit([self.job("proposal", {0: DOC_TEXT})], host)
        mgr._thread.join(10)
        self.assertFalse(mgr.running)
        self.assertEqual(len(gw.tool_calls(cs.TAG_TOOL)), 1)


# ---------------------------------------------------------------
# QA·보안 후속(S-M1, L1~L4, 보안 낮음-4·5·7·9)
# ---------------------------------------------------------------
class SettingsChangeTests(_Base):
    """S-M1: 조각마다 저장된 설정을 새로 읽어, 점검한 설정과 다르면 남은 조각을 보내지 않고 '재점검 필요'."""

    def _dynamic(self, gw, first, allow=False):
        holder = {"s": first, "allow": allow}
        mgr = self.make(gw, settings=first, allow=allow)
        mgr._host.settings = lambda: holder["s"]
        mgr._host.allow_external = lambda: holder["allow"]
        return mgr, holder

    def test_url_change_mid_file_stops_remaining_chunks(self):
        gw = FakeGateway()
        mgr, holder = self._dynamic(gw, self.settings())

        def complete(s, prompt):
            self.complete_calls.append(prompt)
            holder["s"] = self.settings(url="http://10.0.0.9:8000/v1", provider="custom")  # 사용자가 주소를 바꿔 저장
            return GOOD

        mgr._host.complete_fn = complete
        mgr._classify_batch([self.job("proposal", {i: DOC_TEXT for i in range(5)}),
                             cs.Job("proposal", SOURCE + "2", "둘째.txt", {0: DOC_TEXT})])
        self.assertEqual(len(self.complete_calls), 1)  # 남은 조각·남은 파일은 LLM으로 보내지 않음
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])  # 이미 분류한 조각의 태그도 보내지 않음
        self.assertEqual([(i.name, i.reason) for i in ce.SKIPPED.items()],
                         [(NAME, ce.REASON_RECHECK), ("둘째.txt", ce.REASON_RECHECK)])
        self.assert_no_sensitive(self.logs)

    def test_allow_external_turned_off_mid_file(self):
        ext = self.settings(url="https://llm.example.com/v1", provider="custom", key=FAKE_KEY)
        gw = FakeGateway()
        mgr, holder = self._dynamic(gw, ext, allow=True)

        def complete(s, prompt):
            self.complete_calls.append(prompt)
            holder["allow"] = False  # '외부 전송 허용'을 끄고 저장
            return GOOD

        mgr._host.complete_fn = complete
        mgr._classify_batch([self.job("proposal", {i: DOC_TEXT for i in range(300)})])
        self.assertEqual(len(self.complete_calls), 1)
        self.assertEqual(ce.SKIPPED.items()[-1].reason, ce.REASON_RECHECK)

    def test_mine_external_check_uses_fresh_settings(self):
        # 개인 저장소: 도중에 외부 주소로 바뀌면(서명이 달라져) 남은 조각을 외부로 보내지 않는다
        gw = FakeGateway()
        mgr, holder = self._dynamic(gw, self.settings())

        def complete(s, prompt):
            self.complete_calls.append(prompt)
            holder["s"] = self.settings(url="https://llm.example.com/v1", provider="custom", key=FAKE_KEY)
            holder["allow"] = True
            return GOOD

        mgr._host.complete_fn = complete
        mgr._classify_batch([self.job("mine", {0: DOC_TEXT, 1: DOC_TEXT})])
        self.assertEqual(len(self.complete_calls), 1)
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])

    def test_settings_read_failure_counts_as_changed(self):
        gw = FakeGateway()
        mgr, _holder = self._dynamic(gw, self.settings())
        calls = {"n": 0}
        base = mgr._host.settings

        def flaky():
            calls["n"] += 1
            if calls["n"] > 2:  # 묶음 시작·파일 확인까지는 정상, 조각 확인에서 실패
                raise OSError("config")
            return base()

        mgr._host.settings = flaky
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(self.complete_calls, [])
        self.assertEqual(ce.SKIPPED.items()[-1].reason, ce.REASON_RECHECK)

    def test_unchanged_settings_still_classify_all(self):
        gw = FakeGateway()
        mgr, _holder = self._dynamic(gw, self.settings())
        mgr._classify_batch([self.job("proposal", {i: DOC_TEXT for i in range(3)})])
        self.assertEqual(len(self.complete_calls), 3)
        self.assertEqual(len(gw.tool_calls(cs.TAG_TOOL)), 1)

    def test_stop_current_with_reason_records_pending_jobs(self):
        mgr = self.make(FakeGateway())
        mgr._jobs.append([self.job("proposal"), cs.Job("shared", SOURCE, "둘째.txt", {0: DOC_TEXT})])
        mgr.stop_current(ce.REASON_RECHECK)
        self.assertEqual(mgr._jobs, [])
        self.assertEqual([i.reason for i in ce.SKIPPED.items()], [ce.REASON_RECHECK] * 2)
        self.assertIn("파일 2개", self.logs[-1])
        self.assert_no_sensitive(self.logs)
        ce.SKIPPED.clear()
        mgr._jobs.append([self.job("proposal")])
        mgr.stop_current()  # [끄기]: 사유 없이 버림(예전과 같음)
        self.assertEqual(ce.SKIPPED.items(), [])

    def test_stopped_while_enabled_marks_recheck(self):
        # [저장]의 stop_current가 진행 중인 파일을 멈추면(켜진 상태) 그 파일과 남은 파일은 '재점검 필요'
        gw = FakeGateway()
        mgr = self.make(gw)

        def complete(s, prompt):
            self.complete_calls.append(prompt)
            mgr.stop_current(ce.REASON_RECHECK)
            return GOOD

        mgr._host.complete_fn = complete
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT, 1: DOC_TEXT}),
                             cs.Job("proposal", SOURCE + "2", "둘째.txt", {0: DOC_TEXT})])
        self.assertEqual(len(self.complete_calls), 1)
        self.assertEqual(gw.tool_calls(cs.TAG_TOOL), [])
        self.assertEqual([i.reason for i in ce.SKIPPED.items()], [ce.REASON_RECHECK] * 2)


class VocabWaitStopTests(_Base):
    """L1: 어휘 조회 전 호출 한도 대기 중에 끄면 조회하지 않는다(조회 실패로, 캐시하지 않음)."""

    def test_disable_during_rate_wait_skips_vocab_call(self):
        gw = FakeGateway()

        def sleep(seconds):
            self.clock.sleep(seconds)
            self.enabled = False  # 기다리는 동안 사용자가 끔

        mgr = cs.ConceptSync(self.queue_path, call_fn=gw, now_fn=self.clock, sleep_fn=sleep,
                             limiter=cs.RateLimiter(now_fn=self.clock, sleep_fn=sleep),
                             url_fp_fn=lambda store: self.url_fps.get(store, ""))
        self.enabled = True
        mgr._host = cs.Host(enabled=lambda: self.enabled, settings=self.settings, allow_external=lambda: False)
        mgr.limiter.block("proposal", 3600)
        info = mgr.cache.get("proposal")
        self.assertEqual(info.state, cs.V_FAILED)
        self.assertEqual(gw.calls, [])  # 꺼진 상태에서 qdrant_concept_vocabulary를 부르지 않음
        self.assertIsNone(mgr.cache.peek("proposal"))  # 다시 켰을 때 5분 동안 '조회 실패'로 남지 않게
        self.assertLess(self.clock() - 1_000_000.0, 5)  # 1시간을 다 기다리지 않음


class QueueFileHardeningTests(_Base):
    """L2/L3/보안 낮음-1: 대기열 파일은 어떤 깨짐·변조에도 빈 대기열로 시작하고, 어긋난 항목만 버린다."""

    def valid_item(self, **over):
        item = {"id": "abc123", "store": "proposal", "source": SOURCE,
                "tags": [{"chunk_index": 0, "concepts": [CONCEPT_A], "evidence_ok": [True], "new": []}],
                "model": "m", "vrev": REV, "attempts": 1, "nf": 0, "next_at": self.clock(), "reason": "busy",
                "created_at": self.clock(), "ufp": self.url_fps["proposal"]}
        item.update(over)
        return item

    def load(self, data):
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        self.queue_path.write_text(text, encoding="utf-8")
        return cs.TagQueue(self.queue_path, self.clock)

    def test_wrong_container_types(self):
        for data in ({"files": 5, "items": 5}, {"items": "x", "files": {"a": 1}}, [1, 2], 5, "문자열", None,
                     {"items": [5, "x", None, []], "files": [5, None]}):
            q = self.load(data)
            self.assertEqual((len(q), q.files), (0, {}), data)

    def test_nan_infinity_and_huge_numbers_rejected(self):
        for text in ('{"items": [], "files": [], "x": NaN}', '{"items": [{"next_at": Infinity}]}',
                     '{"items": [], "files": [], "x": -Infinity}'):
            self.assertEqual(len(self.load(text)), 0, text)
        # 숫자 표기 1e999는 읽으면 inf - 그 항목만 버림
        text = json.dumps({"items": [self.valid_item(next_at=12345.5), self.valid_item()]}, ensure_ascii=False)
        q = self.load(text.replace("12345.5", "1e999", 1))
        self.assertEqual(len(q), 1)
        self.assertEqual(len(self.load('{"items": [], "files": [], "x": ' + "9" * 5000 + "}")), 0)

    def test_item_field_validation(self):
        bad = [
            {"attempts": -1}, {"attempts": cs.QUEUE_MAX_ATTEMPTS}, {"attempts": True}, {"attempts": 1.0},
            {"nf": -1}, {"nf": cs.NOT_FOUND_MAX_ATTEMPTS + 1}, {"vrev": -1}, {"vrev": "3"},
            {"next_at": "x"}, {"created_at": None}, {"created_at": self.clock() + 3600},
            {"source": ""}, {"source": "가" * (cs.MAX_SOURCE_CHARS + 1)}, {"source": 5}, {"store": "other"},
            {"tags": []}, {"tags": "x"}, {"tags": [5]},
            {"tags": [{"chunk_index": 0, "concepts": [CONCEPT_A], "evidence_ok": [True], "new": []}] * 201},
            {"tags": [{"chunk_index": -1, "concepts": [], "evidence_ok": [], "new": []}]},
            {"tags": [{"chunk_index": cs.MAX_CHUNK_INDEX + 1, "concepts": [], "evidence_ok": [], "new": []}]},
            {"tags": [{"chunk_index": True, "concepts": [], "evidence_ok": [], "new": []}]},
            {"tags": [{"chunk_index": 0, "concepts": ["가"], "evidence_ok": [True], "new": []}]},
            {"tags": [{"chunk_index": 0, "concepts": ["이름\u202e"], "evidence_ok": [True], "new": []}]},
            {"tags": [{"chunk_index": 0, "concepts": [CONCEPT_A], "evidence_ok": [], "new": []}]},
            {"tags": [{"chunk_index": 0, "concepts": [], "evidence_ok": [], "new": [5]}]},
            {"ufp": None}, {"ufp": "short"}, {"ufp": "Z" * 12},
        ]
        q = self.load({"items": [self.valid_item(**b) for b in bad] + [self.valid_item()]})
        self.assertEqual(len(q), 1)  # 어긋난 항목만 버리고 정상 항목은 남김
        item = q.items[0]
        self.assertEqual(set(item), {"id", "store", "source", "tags", "model", "vrev", "attempts", "nf", "next_at",
                                     "reason", "created_at", "ufp"})
        # 모델 이름은 허용 문자만, 모르는 키는 버림
        q = self.load({"items": [self.valid_item(model="모델 이름<script>", extra="x")]})
        self.assertEqual(q.items[0]["model"], "script")
        self.assertNotIn("extra", q.items[0])

    def test_items_without_url_fingerprint_dropped(self):
        old = self.valid_item()
        del old["ufp"]
        self.assertEqual(len(self.load({"items": [old]})), 0)

    def test_files_entry_validation(self):
        good = {"store": "proposal", "source": SOURCE, "vrev": REV, "at": self.clock()}
        entries = [dict(good, at="x"), dict(good, at=None), dict(good, at=-1.0),
                   dict(good, vrev=True), dict(good, vrev=-1), dict(good, source=""), dict(good, store="x"),
                   dict(good, at=self.clock() + 3600), good]
        q = self.load({"items": [], "files": entries})
        self.assertEqual(list(q.files), [("proposal", SOURCE)])

    def test_warning_has_only_exception_type(self):
        with self.assertLogs("concept_sync", level="WARNING") as logs:
            self.load("{" + CONCEPT_A)
        self.assertIn("JSONDecodeError", logs.output[0])
        self.assertNotIn(CONCEPT_A, "\n".join(logs.output))
        self.assertNotIn(str(self.queue_path), "\n".join(logs.output))

    def test_unexpected_error_inside_load_gives_empty_queue(self):
        self.load({"items": [self.valid_item()]})
        with mock.patch.object(cs.TagQueue, "_apply_limits", side_effect=RuntimeError("x")):
            q = cs.TagQueue(self.queue_path, self.clock)
        self.assertEqual((q.items, q.files), ([], {}))


class PendingMemoryLimitTests(_Base):
    """L4/보안 낮음-2: 메모리에 들고 있는 분류 대기 조각 합계 상한."""

    def test_over_limit_files_skipped_without_keeping_body(self):
        mgr = self.make(FakeGateway())
        mgr._start = lambda host: None  # 작업 스레드 없이 대기열 쌓임만 본다
        half = cs.MAX_PENDING_CHUNKS // 2
        a = cs.Job("proposal", SOURCE + "a", "가.txt", {i: DOC_TEXT for i in range(half)})
        b = cs.Job("proposal", SOURCE + "b", "나.txt", {i: DOC_TEXT for i in range(half)})
        c = cs.Job("proposal", SOURCE + "c", NAME, {0: DOC_TEXT})
        mgr.submit([a, b], mgr._host)
        mgr.submit([c], mgr._host)  # 합계 상한을 넘는 파일
        self.assertEqual([[j.name for j in batch] for batch in mgr._jobs], [["가.txt", "나.txt"]])
        self.assertEqual(c.chunks, {})  # 본문을 보관하지 않음
        self.assertEqual([(i.name, i.reason) for i in ce.SKIPPED.items()], [(NAME, cs.REASON_TOO_MANY_PENDING)])
        self.assertIn("대기 과다", self.logs[-1])
        self.assert_no_sensitive(self.logs)
        # 분류 중인 묶음도 센다
        mgr._jobs.clear()
        mgr._active_chunks = cs.MAX_PENDING_CHUNKS
        d = cs.Job("proposal", SOURCE + "d", "다.txt", {0: DOC_TEXT})
        mgr.submit([d], mgr._host)
        self.assertEqual(mgr._jobs, [])


class HistoryAndStoreKeyTests(_Base):
    def test_file_history_kept_ninety_days(self):
        q = cs.TagQueue(self.queue_path, self.clock)
        q.record_file("proposal", SOURCE, REV)
        self.clock.t += cs.QUEUE_FILE_MAX_AGE - 60
        self.assertEqual(len(cs.TagQueue(self.queue_path, self.clock).files), 1)
        self.clock.t += 120
        self.assertEqual(len(cs.TagQueue(self.queue_path, self.clock).files), 0)  # 90일이 지나면 지움

    def test_store_key_change_discards_queued_items(self):
        mgr, gw = self._queued_busy()
        item = mgr.queue.items[0]
        self.assertEqual(item["ufp"], self.url_fps["proposal"])
        self.assertNotIn("gw.example.org", self.queue_path.read_text(encoding="utf-8"))  # 키 URL 자체는 저장 안 함
        self.url_fps["proposal"] = cs.url_fingerprint("https://gw.example.org/mcp?key=new")  # 저장소 키 교체
        self.clock.t = item["next_at"] + 1
        self.assertEqual(mgr._send_queued(mgr.queue.due()), "drop")
        self.assertEqual(len(gw.tool_calls(cs.TAG_TOOL)), 1)  # 새 저장소로 보내지 않음(처음 1회뿐)
        self.assertEqual(len(mgr.queue), 0)
        self.assertIn("저장소 키가 바뀜", mgr.last_discard)
        self.assert_no_sensitive(self.logs + mgr.status_lines())

    def test_store_unconfigured_discards_queued_items(self):
        mgr, gw = self._queued_busy()
        self.url_fps["proposal"] = ""
        self.clock.t = mgr.queue.items[0]["next_at"] + 1
        self.assertEqual(mgr._send_queued(mgr.queue.due()), "drop")
        self.assertEqual(len(gw.tool_calls(cs.TAG_TOOL)), 1)

    def _queued_busy(self):
        gw = FakeGateway(tags=[{"ok": False, "reason": "busy"}])
        mgr = self.make(gw)
        mgr._classify_batch([self.job("proposal", {0: DOC_TEXT})])
        self.assertEqual(len(mgr.queue), 1)
        return mgr, gw

    def test_url_fingerprint(self):
        fp = cs.url_fingerprint("https://gw.example.org/mcp?key=" + FAKE_KEY)
        self.assertRegex(fp, r"^[0-9a-f]{12}$")
        self.assertEqual(cs.url_fingerprint(""), "")
        self.assertNotEqual(fp, cs.url_fingerprint("https://gw.example.org/mcp?key=other"))

    def test_known_revs_iterates_copy(self):
        mgr = self.make(FakeGateway())

        class Growing(dict):
            def items(self):
                for k, v in list(super().items()):
                    self[k + "x"] = v  # 순회 중 쓰기 흉내
                    yield k, v

        mgr.current_revs = Growing({"proposal": 5})
        self.assertEqual(mgr.known_revs(), {"proposal": 5})


class VocabParseLimitTests(unittest.TestCase):
    """보안 낮음-7: 어휘는 1000개까지, 이름·별칭은 이름 형식을 통과한 것만."""

    def test_limits_and_name_validation(self):
        concepts = [{"name": f"개념{i:04d}", "aliases": []} for i in range(1500)]
        info = cs.parse_vocabulary("proposal", dict(vocab_response(), concepts=concepts), 1.0)
        self.assertEqual(len(info.concepts), cs.MAX_VOCAB_ITEMS)
        odd = [{"name": "가"}, {"name": 5}, {"name": "이름\u200b숨김"}, {"name": "가" * 51}, "문자열",
               {"name": CONCEPT_A, "aliases": ["S", "SRS", 7, "별칭\u202e", "요구사항 정의서"]}]
        info = cs.parse_vocabulary("proposal", dict(vocab_response(), concepts=odd), 1.0)
        self.assertEqual(info.concepts, [{"name": CONCEPT_A, "aliases": ["SRS", "요구사항 정의서"]}])
        self.assertEqual(cs.parse_vocabulary("proposal", dict(vocab_response(), concepts="x"), 1.0).concepts, [])


# ---------------------------------------------------------------
# register: 청크 모으기·도구 호출
# ---------------------------------------------------------------
class RegisterHookTests(unittest.TestCase):
    def test_collect_only_with_sink(self):
        stored = [("머리\n본문0", {"chunk_index": 0}), ("머리\n본문1", {"chunk_index": 1})]
        register._concept_collect("qdrant-store", SOURCE, "머리\n", stored)  # sink 없음 - 아무것도 안 함
        sink = {}
        token = register.CONCEPT_CHUNK_SINK.set(sink)
        try:
            register._concept_collect("qdrant-store", SOURCE, "머리\n", stored)
            many = [(f"x{i}", {"chunk_index": i}) for i in range(register.CONCEPT_MAX_CHUNKS_PER_FILE + 10)]
            register._concept_collect("qdrant_store_mine", SOURCE, "", many)
        finally:
            register.CONCEPT_CHUNK_SINK.reset(token)
        self.assertEqual(sink[("qdrant-store", SOURCE)], {0: "본문0", 1: "본문1"})
        self.assertEqual(len(sink[("qdrant_store_mine", SOURCE)]), register.CONCEPT_MAX_CHUNKS_PER_FILE)
        self.assertIn(("qdrant_store_mine", SOURCE), sink["_truncated"])
        self.assertIsNone(register.CONCEPT_CHUNK_SINK.get())

    def _result(self, is_error=False, text="", structured=None):
        return SimpleNamespace(isError=is_error, content=[SimpleNamespace(text=text)] if text else [],
                               structuredContent=structured)

    def test_call_concept_tool(self):
        url = "https://gw.example.org/mcp?key=" + FAKE_KEY

        def run(result=None, exc=None):
            async def fake(u, tool, args):
                self.assertEqual(u, url)
                if exc:
                    raise exc
                return result
            with mock.patch.object(register, "MCP_URL_PROPOSAL", url), \
                    mock.patch.object(register, "_call_concept_tool_async", fake):
                return register.call_concept_tool("proposal", cs.VOCAB_TOOL, {"store": "proposal"})

        self.assertEqual(run(self._result(structured=vocab_response()))["rev"], REV)
        self.assertEqual(run(self._result(structured={"result": tag_ok()}))["ok"], True)
        self.assertEqual(run(self._result(text=json.dumps(tag_ok())))["linked"], 1)
        for result, exc, kind in ((self._result(True, "Unknown tool: qdrant_concept_vocabulary"), None, "unknown_tool"),
                                  (self._result(True, "권한 없음 key=" + FAKE_KEY), None, "tool_error"),
                                  (self._result(text="not json"), None, "bad_response"),
                                  (None, OSError("connect key=" + FAKE_KEY), "network"),
                                  (None, asyncio.TimeoutError(), "timeout")):
            with self.assertRaises(register.ConceptToolError) as e:
                run(result, exc)
            self.assertEqual(e.exception.kind, kind)
            self.assertNotIn(FAKE_KEY, e.exception.message)
            self.assertNotIn(FAKE_KEY, str(e.exception))
        with mock.patch.object(register, "MCP_URL", ""):
            with self.assertRaises(register.ConceptToolError) as e:
                register.call_concept_tool("mine", cs.VOCAB_TOOL, {"store": "mine"})
            self.assertEqual(e.exception.kind, "not_configured")


# ---------------------------------------------------------------
# GUI: 꺼짐 0회, 켜짐 흐름, 등록 정상
# ---------------------------------------------------------------
class GuiOffOnTests(unittest.TestCase):
    def setUp(self):
        concept_guard.install(self)  # 실제 게이트웨이 호출 금지·연동 관리자 격리(S-M3)

    def make_app(self):
        app = gui.App.__new__(gui.App)
        app.root = mock.Mock()
        app.logs = []
        app.log = app.logs.append
        return app

    def test_off_adds_no_requests_or_imports(self):
        app = self.make_app()
        saved = {m: sys.modules.pop(m, None) for m in ("concept_extract", "concept_sync")}
        try:
            for config in ({}, {"concept_enabled": "true"}, {"concept_enabled": 1}, {"concept_enabled": False}):
                with mock.patch.object(register, "CONFIG", config), \
                        mock.patch.object(register, "call_concept_tool") as call, \
                        mock.patch.object(register, "_call_concept_tool_async") as call_async, \
                        mock.patch.object(vm, "concept_check") as check, \
                        mock.patch.object(vm, "concept_complete") as complete, \
                        mock.patch.object(gui.threading, "Thread") as thread:
                    app._concept_startup_check()
                    app._run_concept_check_background()
                    app._concept_start_sync()
                    app._concept_after_registration({"files": ["C:/a.txt"], "completed": True}, False,
                                                    {("qdrant-store", "C:/a.txt"): {0: "x"}})
                    text, _color, _tip = app._concept_main_view()
                    self.assertEqual(text, "온톨로지 사용: – 사용 안 함")
                    for m in (call, call_async, check, complete, thread, app.root.after):
                        self.assertEqual(m.call_count, 0, (config, m))
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)
            self.assertEqual(app.logs, [])
        finally:
            for name, module in saved.items():
                if module is not None:
                    sys.modules[name] = module

    def test_gui_has_no_top_level_sync_import(self):
        text = Path(gui.__file__).read_text(encoding="utf-8")
        for line in text.splitlines():
            if not line.startswith((" ", "\t")):
                self.assertNotIn("import concept_sync", line)
        for module_file in ("register.py", "vision_models.py", "concept_extract.py"):
            self.assertNotIn("import concept_sync", (Path(gui.__file__).parent / module_file).read_text(
                encoding="utf-8"))

    def _run_registration(self, config, main_body, manager_error=None):
        app = self.make_app()
        app.msg_queue = mock.Mock()
        app.progress_queue = mock.Mock()
        app.root = mock.Mock()
        app._trash_after_run = mock.Mock()
        app.build_retry_state = mock.Mock(return_value=(None, []))
        seen = {}

        async def fake_main(paths, **kw):
            seen["sink"] = register.CONCEPT_CHUNK_SINK.get()
            main_body(kw["run_report"])

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(register, "CONFIG", config))
            stack.enter_context(mock.patch.object(register, "main", fake_main))
            stack.enter_context(mock.patch.object(
                source_trash, "summarize_run",
                return_value=({source_trash._key("C:/a.txt"): source_trash.FILE_OK}, 1)))
            if manager_error is not None:
                seen["get_manager"] = stack.enter_context(
                    mock.patch.object(cs, "get_manager", side_effect=manager_error))
            app.run_registration([Path("C:/a.txt")], False, False, False, True)
        return app, seen

    def test_registration_unchanged_when_off(self):
        app, seen = self._run_registration({}, lambda report: report.update({"files": ["C:/a.txt"]}))
        self.assertIsNone(seen["sink"])  # 꺼짐: 청크를 모으지 않음
        self.assertFalse(app._registration_running)
        self.assertIsNone(register.CONCEPT_CHUNK_SINK.get())

    def test_registration_ok_even_if_concept_fails(self):
        cfg = {"concept_enabled": True, "concept_model": "qwen2.5:3b"}
        with mock.patch.object(register, "CONFIG", cfg):
            sig = vm.concept_signature(register.image_model_settings(vm.ROLE_CONCEPT), False)

        def body(report):
            report.update({"files": ["C:/a.txt"]})
            register._concept_collect("qdrant_store_proposal", register.normalize_source("C:/a.txt"), "",
                                      [(DOC_TEXT, {"chunk_index": 0})])

        state = {"check": vm.ConceptCheck(vm.STATUS_OK, "확인됨", signature=sig), "checking": False}
        with mock.patch.object(gui.App, "_concept_state", lambda self_: state), \
                self.assertLogs("gui", level="WARNING") as logs:
            app2, seen = self._run_registration(cfg, body, manager_error=RuntimeError(f"boom {DOC_TEXT}"))
        self.assertEqual(seen["get_manager"].call_count, 1)  # 분류 작업을 넘기려다 실패
        self.assertNotIn(DOC_TEXT, "\n".join(logs.output))  # 예외 문구(본문)는 로그에 남기지 않음
        self.assertIn("RuntimeError", "\n".join(logs.output))
        self.assertEqual(seen["sink"], {("qdrant_store_proposal", register.normalize_source("C:/a.txt")):
                                        {0: DOC_TEXT}})
        self.assertFalse(app2._registration_running)  # 개념 쪽 오류가 나도 등록 흐름은 끝까지
        self.assertIsNone(register.CONCEPT_CHUNK_SINK.get())


if __name__ == "__main__":
    unittest.main()
