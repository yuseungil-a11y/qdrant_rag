"""4.3.0 - 실패 파일 자동 재전송 단위 시험. 네트워크 없음: 가짜 MCP 세션(call_tool)으로 저장 요청을 흉내 낸다.

확인: 아무것도 저장되지 않은 파일만 재전송(성공 시 "재시도로 성공"), 일부 저장·저장 여부 불확실(응답 유실)·영구 오류(파일 없음,
401)는 재전송 안 함, 저장소가 여러 곳이면 실패한 저장소에만 다시 보냄, 최대 2회, 중지하면 대기 중에도 즉시 중단,
진행 화면(transfer_status) "재시도 r/n"·결과 요약.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_upload_stop import FakeSession, _err, _lines, _ok  # noqa: E402
from test_mask_secrets import register  # noqa: E402
import transfer_status  # noqa: E402


class Flaky:
    """도구별·호출 순서별 응답. fail_until[tool] = 처음 N번은 오류."""

    def __init__(self, fail_first=0, raise_first=0, exc=None):
        self.fail_first, self.raise_first = fail_first, raise_first
        self.exc = exc or TimeoutError("read timeout")
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        n = len(self.calls)
        if n <= self.raise_first:
            raise self.exc
        if n <= self.fail_first:
            return _err("HTTP 503 Service Unavailable")
        return _ok()


class AutoRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(register, "EXTRACTED_TEXT_DIR", self.dir / "dump"),
            mock.patch.object(register, "STORE_RETRY_DELAY", 0),
            mock.patch.object(register, "PROCESS_IMAGES", False),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _file(self, name, lines=3):
        path = self.dir / name
        path.write_text(_lines(lines), encoding="utf-8")
        return path

    def _run(self, coro):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = asyncio.run(coro)
        return result, out.getvalue().splitlines()

    def _flow(self, first_sessions, files, retry_sessions, stop_event=None, delays=(0, 0)):
        """첫 등록 + 자동 재전송. retry_sessions: {tool: session}(재전송 때 새로 연 연결)."""
        async def go():
            outcomes = []
            stopped = await register.register_targets(first_sessions, files, stop_event=stop_event, outcomes=outcomes)
            opened = []

            async def open_sessions(stack, targets):
                opened.append([t for t, _ in targets])
                return [(retry_sessions[t], t) for t, _ in targets]
            targets = [(tool, "https://fake.test/mcp?key=x") for _s, tool in first_sessions]
            res = await register.auto_retry_failed(outcomes, targets, None, stop_event, open_sessions=open_sessions,
                                                   delays=delays)
            return stopped, res, outcomes, opened
        return self._run(go())

    def test_nothing_stored_is_retried_and_succeeds(self):
        down = FakeSession(respond=lambda n, name, args: _err("HTTP 503 Service Unavailable"))
        good = FakeSession()
        (stopped, (st2, ok, fail), outcomes, opened), lines = self._flow(
            [(down, "qdrant_store_mine")], [self._file("a.txt")], {"qdrant_store_mine": good})
        self.assertTrue(any("[오류] a.txt 등록 실패" in ln for ln in lines))
        self.assertEqual((ok, fail), (1, 0))
        self.assertEqual(opened, [["qdrant_store_mine"]])
        self.assertEqual(good.stored_items(), 1)
        self.assertIn("등록 완료(재시도 1/2): a.txt (텍스트 1청크)", lines)

    def test_partial_store_not_retried(self):
        # 첫 묶음 저장 후 둘째 묶음부터 계속 오류 -> 일부만 저장 -> 자동 재전송 안 함
        big = self._file("big.txt", lines=300)
        sess = FakeSession(respond=lambda n, name, args: _ok() if n == 1 else _err("HTTP 503"))
        retry = FakeSession()
        (_, (_, ok, fail), outcomes, opened), lines = self._flow([(sess, "qdrant_store_mine")], [big],
                                                                  {"qdrant_store_mine": retry})
        self.assertEqual(register.classify_outcome(outcomes[0])[0], register.NO_RETRY_PARTIAL)
        self.assertEqual(opened, [])
        self.assertEqual(retry.calls, [])
        self.assertTrue(any("일부 항목만 저장되어 자동 재전송하지 않습니다" in ln for ln in lines))

    def test_uncertain_not_retried(self):
        # 묶음 저장 호출이 시간 초과(응답 유실) -> 서버가 저장했을 수 있음 -> 재전송 안 함
        sess = Flaky(raise_first=1, exc=TimeoutError("read timeout"))
        retry = FakeSession()
        (_, (_, ok, fail), outcomes, opened), lines = self._flow([(sess, "qdrant_store_mine")], [self._file("a.txt")],
                                                                  {"qdrant_store_mine": retry})
        self.assertEqual(register.classify_outcome(outcomes[0])[0], register.NO_RETRY_UNCERTAIN)
        self.assertEqual((ok, fail), (0, 1))
        self.assertEqual(retry.calls, [])
        self.assertTrue(any("불확실" in ln for ln in lines))

    def test_connect_error_before_send_is_retried(self):
        class ConnectError(Exception):
            pass
        sess = Flaky(raise_first=1, exc=ConnectError("refused"))
        retry = FakeSession()
        (_, (_, ok, fail), outcomes, _o), lines = self._flow([(sess, "qdrant_store_mine")], [self._file("a.txt")],
                                                             {"qdrant_store_mine": retry})
        self.assertEqual((ok, fail), (1, 0))

    def test_permanent_errors_not_retried(self):
        missing = self.dir / "gone.txt"  # 등록 직전에 사라진 파일
        sess401 = FakeSession(respond=lambda n, name, args: _err("HTTP 401 Unauthorized: 등록되지 않은 키"))
        retry = FakeSession()
        (_, (_, ok, fail), outcomes, opened), lines = self._flow(
            [(sess401, "qdrant_store_mine")], [self._file("a.txt")], {"qdrant_store_mine": retry})
        self.assertEqual(register.classify_outcome(outcomes[0])[0], register.NO_RETRY_PERMANENT)
        self.assertEqual(retry.calls, [])
        out = {"path": missing, "counter": {}, "error": FileNotFoundError("gone"), "tools": ["qdrant_store_mine"]}
        self.assertEqual(register.classify_outcome(out)[0], register.NO_RETRY_PERMANENT)
        out["error"] = ValueError("암호가 걸린 문서")
        self.assertEqual(register.classify_outcome(out)[0], register.NO_RETRY_PERMANENT)

    def test_multi_store_retries_only_failed_store(self):
        good = FakeSession()
        down = FakeSession(respond=lambda n, name, args: _err("HTTP 503"))
        retry_good, retry_shared = FakeSession(), FakeSession()
        (_, (_, ok, fail), outcomes, opened), lines = self._flow(
            [(good, "qdrant_store_mine"), (down, "qdrant-store")], [self._file("a.txt")],
            {"qdrant_store_mine": retry_good, "qdrant-store": retry_shared})
        self.assertEqual(opened, [["qdrant-store"]])
        self.assertEqual(retry_good.calls, [])
        self.assertEqual(retry_shared.stored_items(), 1)
        self.assertEqual((ok, fail), (1, 0))

    def test_max_two_rounds_then_final_fail(self):
        down = FakeSession(respond=lambda n, name, args: _err("HTTP 503"))
        still_down = FakeSession(respond=lambda n, name, args: _err("HTTP 502"))
        (_, (st, ok, fail), _, opened), lines = self._flow([(down, "qdrant_store_mine")], [self._file("a.txt")],
                                                           {"qdrant_store_mine": still_down})
        self.assertEqual(len(opened), 2)
        self.assertEqual((st, ok, fail), (False, 0, 1))
        self.assertTrue(any(ln.startswith("[재시도 1/2]") for ln in lines))
        self.assertTrue(any(ln.startswith("[재시도 2/2]") for ln in lines))
        self.assertTrue(any("자동 재전송 후에도 실패: a.txt" in ln for ln in lines))

    def test_stop_during_retry_wait_is_immediate(self):
        down = FakeSession(respond=lambda n, name, args: _err("HTTP 503"))
        event = threading.Event()
        retry = FakeSession()
        threading.Timer(0.3, event.set).start()
        t0 = time.monotonic()
        (_, (st, ok, fail), _, opened), lines = self._flow([(down, "qdrant_store_mine")], [self._file("a.txt")],
                                                           {"qdrant_store_mine": retry}, stop_event=event,
                                                           delays=(30, 30))
        self.assertLess(time.monotonic() - t0, 5)
        self.assertTrue(st)
        self.assertEqual(retry.calls, [])
        self.assertTrue(any("자동 재전송을 중단" in ln for ln in lines))

    def test_tool_error_kinds(self):  # QA M3
        cases = (("Qdrant request timed out after 60s", register.NO_RETRY_UNCERTAIN),
                 ("HTTP 504 Gateway Timeout", register.NO_RETRY_UNCERTAIN),
                 ("HTTP 400 Bad Request: invalid metadata", register.NO_RETRY_PERMANENT),
                 ("권한이 없습니다", register.NO_RETRY_PERMANENT),
                 ("something odd happened", register.NO_RETRY_UNCERTAIN))
        for text, expected in cases:
            with self.subTest(text=text):
                sess = FakeSession(respond=lambda n, name, args, t=text: _err(t))
                retry = FakeSession()
                (_, (_, ok, fail), outcomes, opened), lines = self._flow(
                    [(sess, "qdrant_store_mine")], [self._file("a.txt")], {"qdrant_store_mine": retry})
                self.assertEqual(register.classify_outcome(outcomes[0])[0], expected)
                self.assertEqual(retry.calls, [])
                self.assertEqual((ok, fail), (0, 1))
        self.assertEqual(register.classify_tool_error("HTTP 503 Service Unavailable"), "transient")

    def test_retry_partial_stays_failed_on_screen(self):  # QA M2
        big = self._file("big.txt", lines=300)
        down = FakeSession(respond=lambda n, name, args: _err("HTTP 503"))
        # 재전송 때 첫 묶음만 저장되고 나머지는 계속 503 -> 일부 저장 -> 최종 실패
        half = FakeSession(respond=lambda n, name, args: _ok() if n == 1 else _err("HTTP 503"))
        (_, (st, ok, fail), _, _o), lines = self._flow([(down, "qdrant_store_mine")], [big],
                                                       {"qdrant_store_mine": half})
        self.assertEqual((ok, fail), (0, 1))
        self.assertTrue(any(ln.startswith("등록 완료(일부 실패, 재시도 1/2): big.txt") for ln in lines))
        t = transfer_status.TransferTracker()
        t.begin(transfer_status.OP_UPLOAD, 0.0, targets="개인 저장소")
        idx = 0
        for ln in lines + [f"[안내] 자동 재전송 결과: 재시도로 성공 {ok}개 · 최종 실패 {fail}개"]:
            if ln.startswith("[오류] big.txt 등록 실패"):
                idx += 1
                t.on_progress({"file_index": idx, "file_total": 1, "file_name": "big.txt", "unit_index": 0,
                               "unit_total": 1, "unit_label": ""})
            t.on_log(ln)
        r = t.finish(5.0)
        self.assertEqual((r["files_failed"], r["retry_ok"]), (fail, ok))
        self.assertIn(f"재시도로 성공 {ok}개 · 최종 실패 {fail}개", t.summary_text())

    def test_tracker_shows_retry_and_summary(self):
        t = transfer_status.TransferTracker()
        t.begin(transfer_status.OP_UPLOAD, 0.0, targets="개인 저장소")
        t.on_progress({"file_index": 1, "file_total": 2, "file_name": "a.txt", "unit_index": 0, "unit_total": 1,
                       "unit_label": ""})
        t.on_log("[오류] a.txt 등록 실패, 건너뛰고 계속 진행합니다: StoreFailed: 거부")
        t.on_progress({"file_index": 2, "file_total": 2, "file_name": "b.txt", "unit_index": 1, "unit_total": 1,
                       "unit_label": "완료"})
        t.on_log("등록 완료: b.txt (텍스트 1청크)")
        t.on_log("[재시도 1/2] 실패한 파일 1개를 3초 뒤 다시 보냅니다(아무것도 저장되지 않은 저장소에만).")
        self.assertIn("재시도 1/2", t.caption())
        t.on_log("등록 완료(재시도 1/2): a.txt (텍스트 2청크)")
        t.on_log("[안내] 자동 재전송 결과: 재시도로 성공 1개 · 최종 실패 0개")
        r = t.finish(10.0)
        self.assertEqual(r["status"], transfer_status.RESULT_SUCCESS)
        self.assertEqual((r["files_done"], r["files_failed"], r["retry_ok"]), (2, 0, 1))
        self.assertIn("재시도로 성공 1개 · 최종 실패 0개", t.summary_text())


if __name__ == "__main__":
    unittest.main()
