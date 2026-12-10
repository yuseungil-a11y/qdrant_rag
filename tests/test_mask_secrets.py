"""4.0.2 - 화면/로그 표시 전 키 값 가림(register.mask_secrets)과 키 상태 짧은 문구(check_key_status의
short) 단위 시험. 네트워크 없음(requests.get은 mock).

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _import_register():
    """register는 문서 파서(docx/fitz/openpyxl/pptx)를 최상위에서 import한다. 이 시험은 그 기능을 쓰지 않으므로,
    시험 환경(py -3.13 기본 설치)에 없는 파서만 임시 가짜 모듈로 채워 import한 뒤 sys.modules에서 다시 뺀다."""
    import importlib
    # register는 import 시 config.json이 없으면 소스 폴더에 기본값으로 만든다 - 이 시험이 만든 경우에만 지운다.
    config_path = Path(__file__).resolve().parent.parent / "config.json"
    config_existed = config_path.exists()
    stubbed = []
    for name in ("docx", "fitz", "openpyxl", "pptx", "pptx.enum", "pptx.enum.shapes"):
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock(name=name)
            stubbed.append(name)
    try:
        return importlib.import_module("register")
    finally:
        for name in stubbed:
            sys.modules.pop(name, None)
        if not config_existed and config_path.exists():
            config_path.unlink()


register = _import_register()

FAKE_KEY = "AbC123-_.~xyz"  # 시험용 가짜 값(실제 키 아님)


class MaskSecretsTests(unittest.TestCase):
    def test_requests_style_exception_message(self):
        msg = ("HTTPSConnectionPool(host='pms.example.invalid', port=443): Max retries exceeded with url: "
               f"/mcp?key={FAKE_KEY} (Caused by NewConnectionError('...'))")
        out = register.mask_secrets(msg)
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("/mcp?key=*** (Caused by", out)

    def test_multiple_params_and_names(self):
        out = register.mask_secrets(f"https://h/x?a=1&key={FAKE_KEY}&b=2 rag_key={FAKE_KEY}, API_KEY={FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("a=1&key=***&b=2", out)
        self.assertIn("rag_key=***", out)
        self.assertIn("API_KEY=***", out)

    def test_percent_encoded_and_quoted(self):
        out = register.mask_secrets(f"url='https://h/mcp?key%3D{FAKE_KEY}' \"key={FAKE_KEY}\"")
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("key%3D***'", out)
        self.assertIn('"key=***"', out)

    def test_no_secret_unchanged_and_none(self):
        text = "URL이 설정되지 않았습니다 (설정에서 실제 서버 주소를 입력하세요)"
        self.assertEqual(register.mask_secrets(text), text)
        self.assertEqual(register.mask_secrets(None), "")
        self.assertEqual(register.mask_secrets(ValueError("x key=abc")), "x key=***")

    def test_empty_value_not_touched(self):
        self.assertEqual(register.mask_secrets("key= 공백"), "key= 공백")

    def test_describe_exception_masks(self):
        out = register.describe_exception(ConnectionError(f"failed for https://h/mcp?key={FAKE_KEY}"))
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("ConnectionError", out)
        group = ExceptionGroup("grp", [OSError(f"key={FAKE_KEY}")])
        self.assertNotIn(FAKE_KEY, register.describe_exception(group))


class CheckKeyStatusShortTests(unittest.TestCase):
    def test_url_missing(self):
        r = register.check_key_status("")
        self.assertFalse(r["ok"])
        self.assertEqual(r["short"], "URL 미설정")

    def test_connection_error_masked(self):
        url = f"https://pms.example.invalid/mcp?key={FAKE_KEY}"
        with mock.patch.object(register.requests, "get", side_effect=ConnectionError(f"Max retries with url: {url}")):
            r = register.check_key_status(url)
        self.assertFalse(r["ok"])
        self.assertEqual(r["short"], "연결 실패")
        self.assertNotIn(FAKE_KEY, r["reason"])
        self.assertIn("key=***", r["reason"])

    def test_unauthorized(self):
        resp = mock.Mock(status_code=401)
        resp.json.return_value = {"error": "Unauthorized", "reason": "등록되지 않은 키입니다"}
        with mock.patch.object(register.requests, "get", return_value=resp):
            r = register.check_key_status("https://pms.example.invalid/mcp?key=x")
        self.assertEqual((r["ok"], r["short"], r["reason"]), (False, "인증 실패", "등록되지 않은 키입니다"))

    def test_ok(self):
        with mock.patch.object(register.requests, "get", return_value=mock.Mock(status_code=406)):
            r = register.check_key_status("https://pms.example.invalid/mcp?key=x")
        self.assertEqual(r, {"ok": True, "reason": None, "short": None})


if __name__ == "__main__":
    unittest.main()
