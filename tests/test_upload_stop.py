"""4.2.0 - 업로드 중지(협조적 취소) 단위 시험. 네트워크 없음: 가짜 MCP 세션(call_tool)으로 저장 요청을 흉내 낸다.

확인: 읽기 중 / 전송 중(묶음 사이) / 재시도 대기 중 / 파일 사이 중지, 중지 후 재업로드, 완료 직전 중지(경합),
개별 동시 저장(폴백) 중 중지, 붙여넣은 텍스트 중지, 중지 결과 로그(파일별 완료/일부만 저장/시작 안 함).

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
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
import transfer_status  # noqa: E402


def _ok():
    return SimpleNamespace(isError=False, content=[SimpleNamespace(text='{"stored": 1}')])


def _err(text="HTTP 503 Service Unavailable"):
    return SimpleNamespace(isError=True, content=[SimpleNamespace(text=text)])


class FakeSession:
    """call_tool 호출을 기록. on_call(n, name, args)로 n번째 호출 직전에 동작(중지 신호 등)을 끼울 수 있다."""

    def __init__(self, delay=0.0, respond=None, on_call=None):
        self.calls = []
        self.delay = delay
        self.respond = respond or (lambda n, name, args: _ok())
        self.on_call = on_call

    async def call_tool(self, name, args):
        n = len(self.calls) + 1
        self.calls.append((name, args))
        if self.on_call:
            self.on_call(n, name, args)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.respond(n, name, args)

    def stored_items(self):
        total = 0
        for name, args in self.calls:
            total += len(args["items"]) if "items" in args else 1
        return total


def _lines(n):
    # 한 줄이 길어 청크가 여러 개 나오게(줄 경계 청크)
    return "\n".join(f"{i:04d} " + "가나다라마바사 " * 20 for i in range(n))


class UploadStopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(register, "EXTRACTED_TEXT_DIR", self.dir / "dump"),
            mock.patch.object(register, "STORE_RETRY_DELAY", 2),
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

    def _register(self, session, files, event, store_tool="qdrant_store_mine"):
        return self._run(register.register_targets([(session, store_tool)], files, stop_event=event))

    # --- 파일 사이 ---
    def test_stop_between_files(self):
        files = [self._file("a.txt"), self._file("b.txt"), self._file("c.txt")]
        event = threading.Event()
        # a.txt의 (유일한) 묶음 전송 중에 중지 -> 보낸 요청은 끝까지 받고 a는 완료, b/c는 시작 안 함
        session = FakeSession(on_call=lambda n, name, args: event.set() if n == 1 else None)
        _, lines = self._register(session, files, event)
        self.assertEqual(len(session.calls), 1)
        self.assertIn("등록 완료: a.txt (텍스트 1청크)", lines)
        self.assertIn("시작 안 함(중지): b.txt", lines)
        self.assertIn("시작 안 함(중지): c.txt", lines)
        self.assertFalse([ln for ln in lines if ln.startswith("중지됨(")])
        self.assertTrue(any(ln.startswith("[안내] 사용자 요청으로 등록을 중단했습니다") and "시작 안 함 2개" in ln
                            for ln in lines))

    # --- 전송 중(묶음 사이) ---
    def test_stop_between_batches_partial(self):
        big = self._file("big.txt", lines=300)
        chunks = len(register.chunk_text(big.read_text(encoding="utf-8")))
        self.assertGreater(chunks, register.TEXT_BATCH_SIZE * 2)
        event = threading.Event()
        session = FakeSession(on_call=lambda n, name, args: event.set() if n == 1 else None)
        _, lines = self._register(session, [big, self._file("next.txt")], event)
        self.assertEqual(len(session.calls), 1)  # 둘째 묶음은 보내지 않음
        self.assertIn(f"중지됨(일부만 저장): big.txt (저장된 항목 {register.TEXT_BATCH_SIZE}개)", lines)
        self.assertIn("시작 안 함(중지): next.txt", lines)
        self.assertTrue(any("중복" in ln for ln in lines))  # 다시 등록 시 중복 안내

    def test_stop_counts_all_store_targets(self):
        # 저장소 두 곳(개인+공용)이면 첫 곳 묶음 2개 저장 후 중지 -> 저장된 항목은 합계
        big = self._file("big.txt", lines=300)
        event = threading.Event()
        session = FakeSession(on_call=lambda n, name, args: event.set() if n == 2 else None)
        _, lines = self._run(register.register_targets(
            [(session, "qdrant_store_mine"), (session, "qdrant-store")], [big], stop_event=event))
        self.assertEqual(len(session.calls), 2)
        self.assertIn(f"중지됨(일부만 저장): big.txt (저장된 항목 {register.TEXT_BATCH_SIZE * 2}개)", lines)

    # --- 재시도 대기 ---
    def test_stop_during_retry_wait_wakes_immediately(self):
        event = threading.Event()
        session = FakeSession(respond=lambda n, name, args: _err())
        threading.Timer(0.3, event.set).start()
        t0 = time.monotonic()
        _, lines = self._register(session, [self._file("a.txt")], event)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.5)  # 2초 대기를 다 채우지 않고 깨어남
        self.assertEqual(len(session.calls), 1)
        self.assertIn("중지됨(저장 안 됨): a.txt", lines)

    def test_stop_during_individual_fallback(self):
        # 배치 툴이 없는 서버(Unknown tool) -> 개별 동시 저장. 중지 후에는 새 요청을 보내지 않는다.
        big = self._file("big.txt", lines=80)
        event = threading.Event()

        def respond(n, name, args):
            return _err("Unknown tool: qdrant_store_mine_batch") if name.endswith("_batch") else _ok()

        def on_call(n, name, args):
            if n == 4:  # 배치 시도 1번 + 개별 3번째
                event.set()

        session = FakeSession(delay=0.05, respond=respond, on_call=on_call)
        _, lines = self._register(session, [big], event)
        individual = [c for c in session.calls if not c[0].endswith("_batch")]
        # 동시 전송 상한(UPLOAD_CONCURRENCY)까지는 이미 보낸 요청이므로 응답을 받는다 - 그 이상은 보내지 않음
        self.assertLessEqual(len(individual), register.UPLOAD_CONCURRENCY)
        partial = [ln for ln in lines if ln.startswith("중지됨(일부만 저장): big.txt")]
        self.assertEqual(partial, [f"중지됨(일부만 저장): big.txt (저장된 항목 {len(individual)}개)"])

    def test_stop_during_last_fallback_group_all_saved_is_complete(self):
        # 개별 저장(폴백)의 마지막 항목을 보내는 중에 중지 -> 남은 것이 없으므로 "일부만 저장"이 아니라 완료
        def respond(n, name, args):
            return _err("Unknown tool: qdrant_store_mine_batch") if name.endswith("_batch") else _ok()

        event = threading.Event()
        session = FakeSession(respond=respond, on_call=lambda n, name, args: event.set() if n == 2 else None)
        _, lines = self._register(session, [self._file("a.txt")], event)
        self.assertIn("등록 완료: a.txt (텍스트 1청크)", lines)
        self.assertFalse([ln for ln in lines if ln.startswith("중지됨(")])

    def test_same_name_files_in_different_folders(self):
        # 실제 register 진행 이벤트·로그를 GUI와 같은 순서(이벤트 먼저, 로그 나중)로 추적기에 넣는다
        files = []
        for folder, lines_count in (("d1", 3), ("d2", 40)):
            (self.dir / folder).mkdir()
            files.append(self._file(f"{folder}/same.txt", lines=lines_count))
        events = []
        _, lines = self._run(register.register_targets(
            [(FakeSession(), "qdrant_store_mine")], files, progress_callback=events.append))
        tracker = transfer_status.TransferTracker()
        tracker.begin(transfer_status.OP_UPLOAD, 0.0)
        for info in events:
            tracker.on_progress(info)
        for line in lines:
            tracker.on_log(line)
        chunks = [len(register.chunk_text(f.read_text(encoding="utf-8"))) for f in files]
        self.assertNotEqual(chunks[0], chunks[1])
        self.assertEqual([tracker.files[i]["chunks"] for i in (1, 2)], chunks)
        self.assertEqual([tracker.files[i]["stored"] for i in (1, 2)], chunks)

    # --- 읽기 중 ---
    def test_stop_while_reading(self):
        event = threading.Event()
        pages_seen = []

        def fake_processor(path, progress_callback=None):
            for page in range(1, 11):
                pages_seen.append(page)
                if page == 3:
                    event.set()
                register._report(progress_callback, page, 10, "페이지")
            return "본문", []

        session = FakeSession()
        with mock.patch.dict(register.TEXT_AND_IMAGE_PROCESSORS, {".fakepdf": fake_processor}):
            path = self.dir / "doc.fakepdf"
            path.write_bytes(b"x")
            _, lines = self._register(session, [path, self._file("b.txt")], event)
        self.assertEqual(pages_seen, [1, 2, 3])  # 3페이지 보고 지점에서 멈춤(나머지 안 읽음)
        self.assertEqual(session.calls, [])
        self.assertIn("중지됨(저장 안 됨): doc.fakepdf", lines)
        self.assertIn("시작 안 함(중지): b.txt", lines)

    def test_stop_before_start(self):
        event = threading.Event()
        event.set()
        session = FakeSession()
        _, lines = self._register(session, [self._file("a.txt"), self._file("b.txt")], event)
        self.assertEqual(session.calls, [])
        self.assertEqual([ln for ln in lines if ln.startswith("시작 안 함")],
                         ["시작 안 함(중지): a.txt", "시작 안 함(중지): b.txt"])

    # --- 경합 / 재업로드 ---
    def test_stop_after_finish_has_no_effect(self):
        event = threading.Event()
        session = FakeSession()
        _, lines = self._register(session, [self._file("a.txt")], event)
        event.set()  # 이미 끝난 뒤 중지 요청(확인 창을 띄운 사이 끝난 경우)
        self.assertIn("등록 완료: a.txt (텍스트 1청크)", lines)
        self.assertFalse([ln for ln in lines if "중지" in ln])

    def test_last_batch_in_flight_then_stop_completes(self):
        # 마지막 묶음을 보내는 중에 중지 -> 남은 묶음이 없으므로 파일은 완료로 끝난다(중복 저장 없음)
        event = threading.Event()
        session = FakeSession(on_call=lambda n, name, args: event.set())
        _, lines = self._register(session, [self._file("a.txt")], event)
        self.assertIn("등록 완료: a.txt (텍스트 1청크)", lines)
        self.assertFalse([ln for ln in lines if ln.startswith("중지됨(")])

    def test_reupload_after_stop(self):
        files = [self._file("a.txt"), self._file("b.txt")]
        first = threading.Event()
        session = FakeSession(on_call=lambda n, name, args: first.set())
        _, lines = self._register(session, files, first)
        self.assertIn("시작 안 함(중지): b.txt", lines)
        second = threading.Event()  # GUI는 업로드마다 새 Event를 만든다
        session2 = FakeSession()
        _, lines2 = self._register(session2, files, second)
        self.assertEqual(len(session2.calls), 2)
        self.assertFalse([ln for ln in lines2 if "중지" in ln])
        self.assertIsNone(register._STOP_EVENT.get())  # 작업이 끝나면 중지 신호 연결을 되돌림

    def test_no_event_works_as_before(self):
        session = FakeSession()
        _, lines = self._register(session, [self._file("a.txt")], None)
        self.assertIn("등록 완료: a.txt (텍스트 1청크)", lines)

    # --- 마무리 문구 ---
    def test_main_end_message_depends_on_stop(self):
        @contextlib.asynccontextmanager
        async def fake_client(url):
            yield (None, None)

        class FakeClientSession(FakeSession):
            def __init__(self, read, write):
                super().__init__()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def initialize(self):
                return None

        for stop, expected, absent in ((True, "작업을 중지했습니다.", "모든 작업 완료."),
                                       (False, "모든 작업 완료.", "작업을 중지했습니다.")):
            event = threading.Event()
            if stop:
                event.set()
            with mock.patch.object(register, "streamablehttp_client", fake_client), \
                    mock.patch.object(register, "ClientSession", FakeClientSession), \
                    mock.patch.object(register, "MCP_URL", "https://rag.fake-host.test/mcp?key=x"):
                _, lines = self._run(register.main([self._file("a.txt")], stop_event=event))
            self.assertIn(expected, lines)
            self.assertNotIn(absent, lines)

    # --- 붙여넣은 텍스트 ---
    def test_pasted_text_stop(self):
        event = threading.Event()
        session = FakeSession(on_call=lambda n, name, args: event.set() if n == 1 else None)

        @contextlib.asynccontextmanager
        async def fake_client(url):
            yield (None, None)

        class FakeClientSession:
            def __init__(self, read, write):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def initialize(self):
                return None

            call_tool = session.call_tool

        with mock.patch.object(register, "streamablehttp_client", fake_client), \
                mock.patch.object(register, "ClientSession", FakeClientSession), \
                mock.patch.object(register, "MCP_URL", "https://rag.fake-host.test/mcp?key=x"):
            result, lines = self._run(register.register_pasted_text(
                "메모", _lines(300), personal=True, stop_event=event))
        self.assertEqual(result, -1)
        self.assertEqual(len(session.calls), 1)
        self.assertIn(f"중지됨(일부만 저장): 메모 (저장된 항목 {register.TEXT_BATCH_SIZE}개)", lines)


if __name__ == "__main__":
    unittest.main()
