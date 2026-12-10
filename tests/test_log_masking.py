"""4.0.3(QA M1) - app.log에 키가 남지 않는지: gui.py와 같은 구성(register.configure_app_logging)을 임시 폴더에
재현하고, httpx/httpx2 요청 로그(MockTransport - 실제 네트워크 없음)와 예외 트레이스백을 기록해 본다.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import datetime
import io
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import FAKE_KEY, register  # noqa: E402

URL = f"https://pms.example.invalid/mcp?key={FAKE_KEY}"
HTTP_LOGGERS = ("httpx", "httpx2", "httpcore", "httpcore2")


class AppLogMaskingTests(unittest.TestCase):
    def setUp(self):
        self.root = logging.getLogger()
        self.saved_handlers = list(self.root.handlers)
        self.saved_level = self.root.level
        self.saved_http_levels = {n: logging.getLogger(n).level for n in HTTP_LOGGERS}
        self.tmp = tempfile.TemporaryDirectory()
        self.log_path = Path(self.tmp.name) / "app.log"
        # configure 전에 이미 붙어 있던 다른 핸들러도 가림 필터를 받는지 확인용
        self.other_stream = io.StringIO()
        self.other_handler = logging.StreamHandler(self.other_stream)
        self.root.addHandler(self.other_handler)
        self.handler = register.configure_app_logging(self.log_path)

    def tearDown(self):
        for h in (self.handler, self.other_handler):
            self.root.removeHandler(h)
            h.close()
        self.root.handlers[:] = self.saved_handlers
        self.root.setLevel(self.saved_level)
        for n, level in self.saved_http_levels.items():
            logging.getLogger(n).setLevel(level)
        self.tmp.cleanup()

    def read_log(self) -> str:
        self.handler.flush()
        return self.log_path.read_text(encoding="utf-8")

    def test_configuration(self):
        self.assertIsInstance(self.handler.formatter, register.SecretMaskingFormatter)
        for h in self.root.handlers:
            self.assertTrue(any(isinstance(f, register.SecretMaskingFilter) for f in h.filters), h)
        for n in HTTP_LOGGERS:
            self.assertEqual(logging.getLogger(n).level, logging.WARNING, n)
        self.assertEqual(self.root.level, logging.INFO)

    def _post_with(self, module_name: str):
        mod = __import__(module_name)
        with mod.Client(transport=mod.MockTransport(lambda r: mod.Response(200))) as c:
            c.post(URL, json={})

    def test_httpx_request_log_not_in_app_log(self):
        for module_name in ("httpx", "httpx2"):
            with self.subTest(module_name):
                try:
                    self._post_with(module_name)
                except ImportError:
                    self.skipTest(f"{module_name} 미설치")
        text = self.read_log()
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn("HTTP Request", text)  # WARNING 미만이라 기록 자체가 안 됨

    def test_httpx_request_log_masked_even_if_level_lowered(self):
        # 수준 조정이 무력화돼도(누군가 INFO로 되돌려도) 가림 필터/Formatter가 키를 막는다.
        for n in HTTP_LOGGERS:
            logging.getLogger(n).setLevel(logging.INFO)
        for module_name in ("httpx", "httpx2"):
            try:
                self._post_with(module_name)
            except ImportError:
                pass
        text = self.read_log()
        self.assertIn("HTTP Request: POST", text)
        self.assertIn("/mcp?key=***", text)
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn(FAKE_KEY, self.other_stream.getvalue())

    def test_message_args_masked(self):
        logging.getLogger("gui").info("자기업데이트 설치 시작: manifest_entry=%s", {"url": URL, "rag_key": FAKE_KEY})
        text = self.read_log()
        self.assertNotIn(FAKE_KEY, text)
        self.assertIn("[INFO] gui: 자기업데이트 설치 시작", text)

    def test_exception_traceback_masked(self):
        def fail():
            raise ConnectionError(f"Max retries exceeded with url: {URL}")
        try:
            try:
                fail()
            except ConnectionError as e:
                raise RuntimeError(f"다운로드 실패 {URL}") from e
        except RuntimeError:
            logging.getLogger("gui").exception("자기업데이트 설치 실패(다운로드/압축해제/배치 준비 단계)")
            logging.getLogger("register").exception("파일 등록 실패: %s", Path("a.pdf"))
        try:
            raise ValueError(f"key={FAKE_KEY}")
        except ValueError:
            exc_info = sys.exc_info()
        # Tkinter report_callback_exception 경로(exc_info 튜플 직접 전달)
        logging.getLogger("gui").error("Tkinter 콜백에서 예외 발생", exc_info=exc_info)
        logging.getLogger("gui").warning("스택 %s", "확인", stack_info=True)
        text = self.read_log()
        self.assertIn("Traceback (most recent call last)", text)
        self.assertIn("ConnectionError: Max retries exceeded with url: /mcp?key=***", text.replace(
            "https://pms.example.invalid", ""))
        self.assertIn("RuntimeError: 다운로드 실패", text)
        self.assertIn("Stack (most recent call last)", text)
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn(FAKE_KEY, self.other_stream.getvalue())

    def test_filter_masks_record_fields(self):
        try:
            raise OSError(URL)
        except OSError:
            record = logging.getLogger("x").makeRecord(
                "x", logging.ERROR, __file__, 1, "url=%s", (URL,), sys.exc_info(), sinfo=f"Stack: {URL}")
        self.assertTrue(register.SecretMaskingFilter().filter(record))
        self.assertNotIn(FAKE_KEY, record.getMessage())
        self.assertNotIn(FAKE_KEY, record.exc_text)
        self.assertNotIn(FAKE_KEY, record.stack_info)
        self.assertNotIn(FAKE_KEY, logging.Formatter().format(record))

    def test_install_is_idempotent(self):
        register.install_log_secret_masking()
        register.install_log_secret_masking()
        count = sum(isinstance(f, register.SecretMaskingFilter) for f in self.handler.filters)
        self.assertEqual(count, 1)

    def test_unstringable_message_does_not_propagate(self):
        # QA 재검 m1: str()이 실패하는 객체를 메시지/인자로 넘겨도 호출 측으로 예외가 나오면 안 된다.
        class Bad:
            def __str__(self):
                raise RuntimeError("str fails")

            __repr__ = __str__

        saved = logging.raiseExceptions
        logging.raiseExceptions = False  # 배포판(windowed)과 같이 handleError 출력 생략
        try:
            lg = logging.getLogger("gui")
            lg.info(Bad())
            lg.info("값=%s", Bad())
            lg.info("인자 개수 불일치 %s %s", 1)
            try:
                raise ValueError(f"key={FAKE_KEY}")
            except ValueError:
                lg.exception(Bad())
        finally:
            logging.raiseExceptions = saved
        text = self.read_log()
        self.assertIn(register.SecretMaskingFilter.UNAVAILABLE_MESSAGE, text)
        self.assertNotIn(FAKE_KEY, text)

    def test_filter_never_raises_even_if_masking_fails(self):
        record = logging.getLogger("x").makeRecord("x", logging.INFO, __file__, 1, "m %s", (URL,), None,
                                                   sinfo=f"Stack: {URL}")
        with mock.patch.object(register, "mask_secrets", side_effect=RuntimeError("boom")):
            self.assertTrue(register.SecretMaskingFilter().filter(record))
        self.assertEqual(record.getMessage(), register.SecretMaskingFilter.UNAVAILABLE_MESSAGE)
        self.assertEqual(record.stack_info, register.SecretMaskingFilter.UNAVAILABLE_STACK)


class OldAppLogSanitizeTests(unittest.TestCase):
    """QA 재검 m2: 업그레이드 전 버전이 남긴 app.log / app.log.N의 키를 시작 시 가린다(+ 7일 넘은 줄 삭제)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log_path = self.dir / "app.log"

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _ts(days_ago: float = 0) -> str:
        return (datetime.datetime.now() - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S,000")

    def test_old_log_files_masked_and_pruned(self):
        recent, old = self._ts(), self._ts(30)
        self.log_path.write_text(
            f"{recent} [INFO] httpx: HTTP Request: POST {URL} \"HTTP/1.1 200 OK\"\n"
            f"{recent} [ERROR] gui: 실패\nTraceback (most recent call last):\n  ConnectionError: {URL}\n",
            encoding="utf-8")
        (self.dir / "app.log.1").write_text(
            f"{old} [INFO] httpx: HTTP Request: POST {URL}\n{recent} [INFO] gui: rag_key={FAKE_KEY}\n",
            encoding="utf-8")
        (self.dir / "app.log.2").write_bytes(f"{recent} [INFO] x: \xff bad key={FAKE_KEY}\r\n".encode("latin-1"))
        other = self.dir / "app.log.bak"  # 대상 아님
        other.write_text(f"key={FAKE_KEY}\n", encoding="utf-8")

        register.prepare_app_log_files(self.log_path)

        for name in ("app.log", "app.log.1", "app.log.2"):
            text = (self.dir / name).read_text(encoding="utf-8", errors="replace")
            self.assertEqual(sum(FAKE_KEY in line for line in text.splitlines()), 0, name)
        t0 = self.log_path.read_text(encoding="utf-8")
        self.assertIn("/mcp?key=***", t0)
        self.assertIn("Traceback (most recent call last)", t0)
        t1 = (self.dir / "app.log.1").read_text(encoding="utf-8")
        self.assertNotIn(old, t1)  # 7일 넘은 줄 삭제
        self.assertIn("rag_key=***", t1)
        self.assertTrue((self.dir / "app.log.2").read_bytes().endswith(b"\r\n"))  # 줄바꿈 보존
        self.assertIn(FAKE_KEY, other.read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         ["app.log", "app.log.1", "app.log.2", "app.log.bak"])  # 임시 파일 남지 않음

    def test_unchanged_file_not_rewritten(self):
        self.log_path.write_text(f"{self._ts()} [INFO] gui: key=***\n", encoding="utf-8")
        with mock.patch.object(register.os, "replace") as rep:
            register.prepare_app_log_files(self.log_path)
        rep.assert_not_called()
        self.assertEqual([p.name for p in self.dir.iterdir()], ["app.log"])

    def test_failure_does_not_raise(self):
        self.log_path.write_text(f"{self._ts()} [INFO] gui: key={FAKE_KEY}\n", encoding="utf-8")
        with mock.patch.object(register.os, "replace", side_effect=PermissionError("locked")):
            register.prepare_app_log_files(self.log_path)  # 예외 없음
        self.assertEqual([p.name for p in self.dir.iterdir()], ["app.log"])  # 임시 파일 정리
        register.prepare_app_log_files(self.dir / "missing" / "app.log")  # 폴더 없음도 예외 없음

    def test_large_file_streamed(self):
        line = f"{self._ts()} [INFO] httpx: HTTP Request: POST {URL} " + "x" * 200 + "\n"
        with open(self.log_path, "w", encoding="utf-8") as f:
            for _ in range(60_000):  # 약 20MB
                f.write(line)
        register.prepare_app_log_files(self.log_path)
        with open(self.log_path, encoding="utf-8") as f:
            self.assertFalse(any(FAKE_KEY in ln for ln in f))


if __name__ == "__main__":
    unittest.main()
