"""4.3.0 - 이미지 처리 모델(vision_models.py + register 연결부) 단위 시험.

가짜 로컬 서버(127.0.0.1, 임의 포트)로 Ollama / LM Studio / Jan / llama.cpp(llama-server) API를 흉내 낸다 - 실제
프로그램·모델은 쓰지 않는다. 확인: 성공 / 꺼짐 / 모델 없음 / 서버 오류, 요청 형식(이미지 전달 방식), 기본값 호환(예전
config 키 ollama_url·vision_model), 주소 정책(외부 허용 + 외부 전송 표시·확인 문구, 계정정보 거부), 리디렉션 미추적, 환경 프록시 무시, 응답 크기 제한, 오류 문구에
이미지·키가 남지 않음, 글자 읽기 실패 시 Tesseract 대체, 업로드 중지.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import base64
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
import vision_models as vm  # noqa: E402

FAKE_KEY = "Sk-FakeKeyForTest-123"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class FakeModelServer:
    """kind: "ollama" 또는 "openai". models: 설치된 모델 이름. 요청은 self.requests에 (경로, 헤더, 본문) 기록."""

    def __init__(self, kind, models, reply="fake reply", prefix="/v1", require_key=None):
        self.kind, self.models, self.reply, self.prefix = kind, list(models), reply, prefix
        self.require_key = require_key
        self.requests = []
        self.fail_status = None  # 생성 요청에 돌려줄 오류 코드
        self.redirect = False
        self.big = False
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, obj=None, raw=None, headers=None):
                data = raw if raw is not None else json.dumps(obj).encode("utf-8")
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"null") if length else None
                server.requests.append((method, self.path, dict(self.headers), body))
                if server.redirect:
                    return self._send(302, {}, headers={"Location": "/elsewhere"})
                if server.require_key and self.headers.get("Authorization") != f"Bearer {server.require_key}":
                    return self._send(401, {"error": "unauthorized"})
                if server.big:
                    return self._send(200, raw=b'{"x":"' + b"a" * 5000 + b'"}')
                if server.kind == "ollama":
                    if method == "GET" and self.path == "/api/tags":
                        return self._send(200, {"models": [{"name": m, "model": m} for m in server.models]})
                    if method == "POST" and self.path == "/api/generate":
                        if body.get("model") not in server.models and f"{body.get('model')}:latest" not in server.models:
                            return self._send(404, {"error": f"model '{body.get('model')}' not found"})
                        if server.fail_status:
                            return self._send(server.fail_status, {"error": "boom " + json.dumps(body)})
                        return self._send(200, {"response": server.reply, "done": True})
                else:
                    if method == "GET" and self.path == server.prefix + "/models":
                        return self._send(200, {"object": "list", "data": [{"id": m} for m in server.models]})
                    if method == "POST" and self.path == server.prefix + "/chat/completions":
                        if server.fail_status:
                            # 요청 본문(이미지 포함)을 그대로 되돌려 주는 나쁜 서버 - 오류 문구에 남으면 안 된다
                            return self._send(server.fail_status, {"error": {"message": "bad " + json.dumps(body)}})
                        if body.get("model") not in server.models:
                            return self._send(404, {"error": {"message": "model not found"}})
                        return self._send(200, {"choices": [{"message": {"role": "assistant",
                                                                         "content": server.reply}}]})
                return self._send(404, {"error": "no route"})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}" + ("" if self.kind == "ollama" else self.prefix)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _dead_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PROVIDER_CASES = [
    ("ollama", "ollama", "/v1", "moondream:latest", "moondream"),
    ("lmstudio", "openai", "/v1", "qwen2.5-vl-7b-instruct", "qwen2.5-vl-7b-instruct"),
    ("jan", "openai", "/v1", "gemma-3-4b-it", "gemma-3-4b-it"),
    ("llamacpp", "openai", "/v1", "gemma-3-4b-it-Q4_K_M.gguf", "gemma-3-4b-it-Q4_K_M.gguf"),
]


class UrlPolicyTest(unittest.TestCase):
    def test_format_rules(self):
        for url in ("http://localhost:11434", "http://127.0.0.1:1234/v1", "http://[::1]:8080/v1",
                    "https://localhost:1337/v1", "http://LOCALHOST:11434/api/generate",
                    "http://10.0.0.5:11434", "http://gpu.utinfo.local:11434", "https://api.example.com/v1"):
            self.assertEqual(vm.validate_server_url(url), (True, ""), url)
        for url in ("http://user:pw@localhost:11434", "http://localhost@evil.com/", "ftp://localhost/",
                    "http://localhost:11434/?a=1", "http://localhost:11434/#x", "localhost:11434", "",
                    "http://localhost:99999", "http://:80/", "file:///c:/x"):
            ok, reason = vm.validate_server_url(url)
            self.assertFalse(ok, url)
            self.assertTrue(reason)

    def test_scope_and_labels(self):
        self.assertEqual(vm.host_scope("http://localhost:11434"), vm.SCOPE_LOCAL)
        self.assertEqual(vm.host_scope("http://127.0.0.5:1"), vm.SCOPE_LOCAL)
        self.assertEqual(vm.host_scope("http://192.168.0.10:11434"), vm.SCOPE_PRIVATE)
        self.assertEqual(vm.host_scope("http://gpu-server:11434"), vm.SCOPE_PUBLIC)  # 이름은 확신 못 함 -> 외부
        self.assertEqual(vm.host_scope("http://8.8.8.8/v1"), vm.SCOPE_PUBLIC)
        self.assertEqual(vm.host_scope("https://api.example.com/v1"), vm.SCOPE_PUBLIC)
        self.assertEqual(vm.transfer_label("http://localhost:11434"), "")
        self.assertEqual(vm.transfer_label("http://10.0.0.5:11434"), "10.0.0.5:11434 (외부 전송)")
        self.assertEqual(vm.external_save_warning("http://127.0.0.1:1234/v1"), "")
        w = vm.external_save_warning("http://api.example.com/v1")
        self.assertIn("api.example.com", w)
        self.assertIn("전송", w)
        self.assertIn("암호화되지 않", w)
        self.assertIn("https", w)
        w = vm.external_save_warning("https://10.0.0.5:8443/v1")
        self.assertIn("사내", w)
        self.assertNotIn("암호화되지 않", w)

    def test_scope_edge_cases_are_external(self):
        for url in ("http://0.0.0.0:11434", "http://localhost.:11434", "http://2130706433:11434",
                    "http://gpu-server:11434", "http://gpu.utinfo.local:11434", "http://0x7f.1:11434"):
            self.assertNotEqual(vm.host_scope(url), vm.SCOPE_LOCAL, url)
            self.assertNotEqual(vm.host_scope(url), vm.SCOPE_PRIVATE, url)
            self.assertIn("(외부 전송)", vm.transfer_label(url))
        self.assertEqual(vm.host_scope("http://172.20.1.1:1"), vm.SCOPE_PRIVATE)
        self.assertEqual(vm.host_scope("http://172.32.1.1:1"), vm.SCOPE_PUBLIC)
        self.assertEqual(vm.host_scope("http://169.254.1.1:1"), vm.SCOPE_PUBLIC)

    def test_pull_command_rejects_option_like_model(self):
        self.assertEqual(vm.model_pull_command("ollama", "-h"), "")
        self.assertEqual(vm.model_pull_command("ollama", "--insecure"), "")
        self.assertEqual(vm.model_pull_command("ollama", "llava; del x"), "")
        self.assertEqual(vm.model_pull_command("ollama", "qwen2.5vl:3b"), "ollama pull qwen2.5vl:3b")

    def test_error_preview_masks_bearer_and_key(self):
        raw = b'{"error": "boom Authorization: Bearer SECRETKEY123 api_key=abcdEF99 token: \"tok_777\""}'
        out = vm._safe_preview(raw, secrets=("SECRETKEY123",))
        for secret in ("SECRETKEY123", "abcdEF99", "tok_777"):
            self.assertNotIn(secret, out)
        self.assertIn("***", out)
        # 키 값만 단독으로 되돌려 주는 서버
        out = vm._safe_preview(b"invalid key Sk-OnlyValue-42", secrets=("Sk-OnlyValue-42",))
        self.assertNotIn("Sk-OnlyValue-42", out)
        # 잘려서 키 앞부분만 남는 경우도 없음
        out = vm._safe_preview(b"x" * 150 + b" Bearer LONGSECRETVALUE", limit=160, secrets=("LONGSECRETVALUE",))
        self.assertNotIn("LONGSECR", out)

    def test_http_error_with_echoed_key_is_masked(self):
        srv = FakeModelServer("openai", ["m"])
        srv.fail_status = 500
        try:
            orig = srv.httpd.RequestHandlerClass._send

            def echo_key(handler, status, obj=None, raw=None, headers=None):
                if status == 500:
                    obj = {"error": "auth header was " + str(handler.headers.get("Authorization"))}
                return orig(handler, status, obj, raw, headers)
            srv.httpd.RequestHandlerClass._send = echo_key
            with self.assertRaises(vm.ModelServerError) as cm:
                vm.describe_image(vm.RoleSettings("caption", "jan", srv.base, "m", api_key="SECRETKEY123"),
                                  PNG_BYTES, "image/png", "p")
            self.assertIn("HTTP 500", cm.exception.message)
            self.assertNotIn("SECRETKEY123", cm.exception.message)
        finally:
            srv.close()

    def test_invalid_request_never_sent(self):
        settings = vm.RoleSettings("caption", "lmstudio", "http://u:p@10.1.2.3:1234/v1", "m")
        with mock.patch.object(vm.requests.Session, "request") as req:
            with self.assertRaises(vm.ModelServerError) as cm:
                vm.describe_image(settings, PNG_BYTES, "image/png", "p")
            self.assertEqual(cm.exception.kind, vm.ERR_BLOCKED)
            req.assert_not_called()

    def test_status_check_sends_no_image(self):
        srv = FakeModelServer("ollama", ["moondream:latest"])
        try:
            vm.check_status("ollama", srv.base, "moondream")
            self.assertTrue(all(r[0] == "GET" and r[3] is None for r in srv.requests))
        finally:
            srv.close()


class DefaultsCompatTest(unittest.TestCase):
    def test_default_config_is_previous_behavior(self):
        cfg = dict(register.DEFAULT_CONFIG)
        cap = vm.role_settings(cfg, vm.ROLE_CAPTION)
        self.assertEqual((cap.provider, cap.url, cap.model), ("ollama", "http://localhost:11434", "moondream"))
        ocr = vm.role_settings(cfg, vm.ROLE_OCR)
        self.assertEqual(ocr.provider, "tesseract")

    def test_old_config_without_new_keys(self):
        old = {"ollama_url": "http://127.0.0.1:12345/api/generate", "vision_model": "llava"}  # 4.2.0 config.json
        cap = vm.role_settings(old, vm.ROLE_CAPTION)
        self.assertEqual((cap.provider, cap.url, cap.model), ("ollama", "http://127.0.0.1:12345", "llava"))
        self.assertEqual(vm.role_settings(old, vm.ROLE_OCR).provider, "tesseract")
        self.assertEqual(vm.role_settings({"caption_provider": "nope"}, vm.ROLE_CAPTION).provider, "ollama")

    def test_save_ollama_writes_old_keys(self):
        up = vm.config_updates_for(vm.ROLE_CAPTION, "ollama", "http://localhost:11434/", "moondream")
        self.assertEqual(up["ollama_url"], "http://localhost:11434/api/generate")
        self.assertEqual(up["vision_model"], "moondream")
        up = vm.config_updates_for(vm.ROLE_CAPTION, "jan", "http://127.0.0.1:1337/v1/", "m", "k")
        self.assertEqual((up["caption_provider"], up["caption_url"], up["caption_api_key"]),
                         ("jan", "http://127.0.0.1:1337/v1", "k"))

    def test_ollama_default_caption_request_unchanged(self):
        """기본 설정에서 Ollama로 보내는 요청 본문이 4.2.0과 같은지(model/prompt/images/stream)."""
        srv = FakeModelServer("ollama", ["moondream:latest"], reply=" a chart ")
        try:
            settings = vm.RoleSettings("caption", "ollama", srv.base, "moondream")
            self.assertEqual(vm.describe_image(settings, b"rawbytes", "", "PROMPT"), "a chart")
            body = srv.requests[-1][3]
            self.assertEqual(body, {"model": "moondream", "prompt": "PROMPT",
                                    "images": [base64.b64encode(b"rawbytes").decode()], "stream": False})
        finally:
            srv.close()


class ProviderMatrixTest(unittest.TestCase):
    def test_success_missing_and_down(self):
        for key, kind, prefix, installed, model in PROVIDER_CASES:
            with self.subTest(provider=key):
                srv = FakeModelServer(kind, [installed], reply="hello")
                try:
                    st = vm.check_status(key, srv.base, model)
                    self.assertTrue(st.running)
                    self.assertEqual(st.model_state, vm.STATE_INSTALLED)
                    self.assertTrue(st.usable)
                    self.assertIn(installed, st.models)
                    s = vm.RoleSettings("caption", key, srv.base, model)
                    self.assertEqual(vm.describe_image(s, PNG_BYTES, "image/png", "describe"), "hello")
                    body = srv.requests[-1][3]
                    if kind == "ollama":
                        self.assertEqual(body["images"], [base64.b64encode(PNG_BYTES).decode()])
                    else:
                        parts = body["messages"][0]["content"]
                        self.assertEqual(parts[0], {"type": "text", "text": "describe"})
                        self.assertEqual(parts[1]["image_url"]["url"],
                                         "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode())
                        self.assertFalse(body["stream"])
                    # 모델 없음
                    st = vm.check_status(key, srv.base, "not-installed-model")
                    self.assertTrue(st.running)
                    self.assertEqual(st.model_state, vm.STATE_MISSING)
                    with self.assertRaises(vm.ModelServerError) as cm:
                        vm.describe_image(vm.RoleSettings("caption", key, srv.base, "not-installed-model"),
                                          PNG_BYTES, "image/png", "x")
                    self.assertEqual(cm.exception.kind, vm.ERR_NOT_FOUND)
                    # 서버 오류
                    srv.fail_status = 500
                    with self.assertRaises(vm.ModelServerError) as cm:
                        vm.describe_image(s, PNG_BYTES, "image/png", "x")
                    self.assertEqual(cm.exception.kind, vm.ERR_HTTP)
                finally:
                    srv.close()
                # 꺼짐
                base = f"http://127.0.0.1:{_dead_port()}" + ("" if kind == "ollama" else prefix)
                st = vm.check_status(key, base, model)
                self.assertIs(st.running, False)
                self.assertEqual(st.running_text, "꺼짐")
                with self.assertRaises(vm.ModelServerError) as cm:
                    vm.describe_image(vm.RoleSettings("caption", key, base, model), PNG_BYTES, "image/png", "x")
                self.assertEqual(cm.exception.kind, vm.ERR_CONNECT)

    def test_ollama_tag_latest_matching(self):
        self.assertTrue(vm.model_in_list("ollama", "moondream", ["moondream:latest"]))
        self.assertFalse(vm.model_in_list("ollama", "qwen2.5vl", ["qwen2.5vl:7b"]))
        self.assertFalse(vm.model_in_list("lmstudio", "moondream", ["moondream:latest"]))

    def test_llamacpp_empty_model_uses_loaded(self):
        srv = FakeModelServer("openai", ["loaded.gguf"], reply="ok")
        try:
            st = vm.check_status("llamacpp", srv.base, "")
            self.assertTrue(st.usable)
            out = vm.describe_image(vm.RoleSettings("caption", "llamacpp", srv.base, ""), PNG_BYTES, "image/png", "p")
            self.assertEqual(out, "ok")
            self.assertEqual(srv.requests[-1][3]["model"], "loaded.gguf")
            st = vm.check_status("lmstudio", srv.base, "")
            self.assertEqual(st.model_state, vm.STATE_NOT_SELECTED)
        finally:
            srv.close()

    def test_api_key_header_and_auth_failure(self):
        srv = FakeModelServer("openai", ["m"], require_key=FAKE_KEY)
        try:
            st = vm.check_status("jan", srv.base, "m")  # 키 없이
            self.assertTrue(st.running)
            self.assertEqual(st.model_state, vm.STATE_UNKNOWN)
            self.assertNotIn(FAKE_KEY, st.summary())
            st = vm.check_status("jan", srv.base, "m", api_key=FAKE_KEY)
            self.assertTrue(st.usable)
            self.assertEqual(srv.requests[-1][2].get("Authorization"), f"Bearer {FAKE_KEY}")
        finally:
            srv.close()


class TransportSafetyTest(unittest.TestCase):
    def test_redirect_not_followed(self):
        srv = FakeModelServer("openai", ["m"])
        srv.redirect = True
        try:
            with self.assertRaises(vm.ModelServerError) as cm:
                vm.describe_image(vm.RoleSettings("caption", "lmstudio", srv.base, "m"), PNG_BYTES, "image/png", "p")
            self.assertEqual(cm.exception.kind, vm.ERR_REDIRECT)
            self.assertEqual(len(srv.requests), 1)
            self.assertFalse(any(r[1] == "/elsewhere" for r in srv.requests))
        finally:
            srv.close()

    def test_env_proxy_ignored(self):
        srv = FakeModelServer("ollama", ["moondream:latest"])
        bogus = f"http://127.0.0.1:{_dead_port()}"
        try:
            with mock.patch.dict(os.environ, {"HTTP_PROXY": bogus, "http_proxy": bogus, "ALL_PROXY": bogus,
                                              "NO_PROXY": "", "no_proxy": ""}):
                self.assertTrue(vm.check_status("ollama", srv.base, "moondream").usable)
        finally:
            srv.close()

    def test_response_size_limit(self):
        srv = FakeModelServer("openai", ["m"])
        srv.big = True
        try:
            with mock.patch.object(vm, "MAX_RESPONSE_BYTES", 1000):
                with self.assertRaises(vm.ModelServerError) as cm:
                    vm.list_models("lmstudio", srv.base)
            self.assertEqual(cm.exception.kind, vm.ERR_TOO_LARGE)
        finally:
            srv.close()

    def test_error_text_has_no_image_or_key(self):
        big_image = PNG_BYTES * 20
        b64 = base64.b64encode(big_image).decode()
        srv = FakeModelServer("openai", ["m"])
        srv.fail_status = 400
        try:
            with self.assertRaises(vm.ModelServerError) as cm:
                vm.describe_image(vm.RoleSettings("caption", "jan", srv.base, "m", api_key=FAKE_KEY),
                                  big_image, "image/png", "p")
            msg = cm.exception.message
            self.assertNotIn(b64[:60], msg)
            self.assertNotIn(FAKE_KEY, msg)
            self.assertLessEqual(len(msg), 200)
            self.assertNotIn(FAKE_KEY, repr(vm.RoleSettings("caption", "jan", "u", "m", api_key=FAKE_KEY)))
        finally:
            srv.close()


class RegisterIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.img = Path(self.tmp.name) / "a.png"
        self.img.write_bytes(PNG_BYTES)
        self.patches = [mock.patch.dict(register.CONFIG, {}),
                        mock.patch.object(register, "write_config_file", return_value=True)]
        for p in self.patches:
            p.start()
        register._IMAGE_MODEL_NOTICES.clear()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _out(self, fn, *a):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            result = fn(*a)
        return result, buf.getvalue()

    def test_default_ocr_is_tesseract(self):
        with mock.patch.object(register, "_tesseract_ocr", return_value="TESS") as t:
            self.assertEqual(register.ocr_image_detail(self.img), ("TESS", ""))
            t.assert_called_once()

    def test_vision_ocr_success_and_fallback(self):
        srv = FakeModelServer("openai", ["vlm"], reply="한글 글자")
        try:
            register.CONFIG.update({"ocr_provider": "lmstudio", "ocr_url": srv.base, "ocr_model": "vlm"})
            with mock.patch.object(register, "_tesseract_ocr", return_value="TESS") as t:
                self.assertEqual(register.ocr_image_detail(self.img), ("한글 글자", ""))
                t.assert_not_called()
        finally:
            srv.close()
        # 서버가 꺼짐 -> Tesseract 대체, 같은 사유 안내는 한 번만
        with mock.patch.object(register, "_tesseract_ocr", return_value="TESS"):
            (r1, out1) = self._out(register.ocr_image_detail, self.img)
            (r2, out2) = self._out(register.ocr_image_detail, self.img)
        self.assertEqual(r1, ("TESS", "Tesseract 대체"))
        self.assertEqual(r2, ("TESS", "Tesseract 대체"))
        self.assertIn("Tesseract로 대체", out1)
        self.assertIn("LM Studio", out1)
        self.assertEqual(out2, "")

    def test_stop_between_model_calls(self):
        event = threading.Event()
        event.set()
        token = register._STOP_EVENT.set(event)
        try:
            register.CONFIG.update({"ocr_provider": "jan", "ocr_url": "http://127.0.0.1:1/v1", "ocr_model": "m"})
            with mock.patch.object(vm, "describe_image") as d, \
                    mock.patch.object(register, "_tesseract_ocr", return_value="T") as t:
                with self.assertRaises(register.RegistrationStopped):
                    register.ocr_image_detail(self.img)
                with self.assertRaises(register.RegistrationStopped):
                    register.caption_image(self.img)
                with self.assertRaises(register.RegistrationStopped):
                    register.save_and_analyze_image(PNG_BYTES, "png", Path(self.tmp.name), "doc", 1, 1)
                d.assert_not_called()
                t.assert_not_called()
        finally:
            register._STOP_EVENT.reset(token)

    def test_stop_during_failed_ocr_does_not_fall_back(self):
        event = threading.Event()
        token = register._STOP_EVENT.set(event)

        def fail(*a, **kw):
            event.set()  # 모델 호출 중에 중지 요청이 들어옴
            raise vm.ModelServerError(vm.ERR_TIMEOUT, "시간 초과")
        try:
            register.CONFIG.update({"ocr_provider": "jan", "ocr_url": "http://127.0.0.1:1/v1", "ocr_model": "m"})
            with mock.patch.object(vm, "describe_image", side_effect=fail), \
                    mock.patch.object(register, "_tesseract_ocr", return_value="T") as t:
                with self.assertRaises(register.RegistrationStopped):
                    register.ocr_image_detail(self.img)
                t.assert_not_called()
        finally:
            register._STOP_EVENT.reset(token)

    def test_caption_other_provider_and_translation(self):
        srv = FakeModelServer("openai", ["vlm"], reply="A bar chart")
        try:
            register.CONFIG.update({"caption_provider": "llamacpp", "caption_url": srv.base, "vision_model": "vlm"})
            self.assertEqual(register.caption_image(self.img), "A bar chart")
            self.assertEqual(register.translate_to_korean("A bar chart"), "A bar chart")  # 같은 모델로 번역 요청
            self.assertEqual(srv.requests[-1][3]["model"], "vlm")
            self.assertIsInstance(srv.requests[-1][3]["messages"][0]["content"], str)
        finally:
            srv.close()

    def test_caption_down_is_silent(self):
        register.CONFIG.update({"ollama_url": f"http://127.0.0.1:{_dead_port()}/api/generate"})
        result, out = self._out(register.caption_image, self.img)
        self.assertEqual((result, out), ("", ""))

    def test_save_rules(self):
        before = dict(register.CONFIG)
        ok, msg = register.save_image_model_settings("caption", "ollama", "http://u:p@10.0.0.9:11434", "moondream")
        self.assertFalse(ok)
        self.assertIn("계정", msg)
        self.assertEqual(dict(register.CONFIG), before)
        register.write_config_file.assert_not_called()
        ok, msg = register.save_image_model_settings("caption", "jan", "https://gpu.example.com/v1", "vlm", "k")
        self.assertEqual((ok, msg), (True, ""))  # 외부 주소 허용(확인창은 GUI가 띄움)
        self.assertEqual(register.CONFIG["caption_url"], "https://gpu.example.com/v1")
        ok, msg = register.save_image_model_settings("caption", "lmstudio", "http://localhost:1234/v1/", "vlm", "k")
        self.assertEqual((ok, msg), (True, ""))
        self.assertEqual(register.CONFIG["caption_url"], "http://localhost:1234/v1")
        ok, msg = register.save_image_model_settings("caption", "ollama", "http://localhost:11434", "llava")
        self.assertTrue(ok)
        self.assertEqual(register.CONFIG["ollama_url"], "http://localhost:11434/api/generate")
        self.assertEqual(register.VISION_MODEL, "llava")
        ok, msg = register.save_image_model_settings("ocr", "jan", "http://127.0.0.1:1337/v1", "")
        self.assertFalse(ok)  # 모델을 고르지 않음
        ok, msg = register.save_image_model_settings("caption", "tesseract", "", "")
        self.assertFalse(ok)  # Tesseract는 그림 설명에 쓸 수 없음
        register.VISION_MODEL = register.CONFIG.get("vision_model", "moondream")

    def test_report_lines(self):
        srv = FakeModelServer("ollama", ["moondream:latest"])
        try:
            register.CONFIG.update({"ollama_url": srv.base + "/api/generate", "vision_model": "moondream"})
            with mock.patch.object(register, "tesseract_status", return_value=(True, "설치됨, 한국어 데이터 있음")):
                lines = register.image_model_report_lines()
            self.assertEqual(lines[0], "글자 읽기: Tesseract - 설치됨, 한국어 데이터 있음")
            self.assertEqual(lines[1], "그림 설명: Ollama (moondream) - 실행 중, 모델 설치됨 / 번역 모델 gemma3:4b 없음"
                                       " (ollama pull gemma3:4b 로 받으세요)")
            register.CONFIG.update({"vision_model": "llava"})
            with mock.patch.object(register, "tesseract_status", return_value=(False, "설치 안 됨")):
                lines = register.image_model_report_lines()
            self.assertIn("모델 없음", lines[1])
            self.assertIn("ollama pull llava", lines[1])
        finally:
            srv.close()
        register.CONFIG.update({"ollama_url": f"http://127.0.0.1:{_dead_port()}/api/generate"})
        with mock.patch.object(register, "tesseract_status", return_value=(True, "설치됨")):
            lines = register.image_model_report_lines()
        self.assertIn("꺼짐", lines[1])
        self.assertIn("그림 설명 없이", lines[1])
        self.assertNotIn("외부 전송", lines[1])

    def test_old_remote_ollama_url_still_used(self):
        """4.2.0 config의 원격 ollama_url은 확인창 없이 그대로 쓰고, 로그에 외부 전송만 표시한다."""
        register.CONFIG.update({"ollama_url": "http://192.168.10.20:11434/api/generate", "vision_model": "moondream"})
        cap = register.image_model_settings("caption")
        self.assertEqual(cap.url, "http://192.168.10.20:11434")
        seen = {}

        def fake_request(method, url, **kw):
            seen["url"] = url
            raise vm.ModelServerError(vm.ERR_CONNECT, "연결 안 됨")
        with mock.patch.object(vm, "_request_json", side_effect=fake_request), \
                mock.patch.object(register, "tesseract_status", return_value=(True, "설치됨")):
            self.assertEqual(register.caption_image(self.img), "")
            self.assertEqual(seen["url"], "http://192.168.10.20:11434/api/generate")
            lines = register.image_model_report_lines()
        self.assertIn("192.168.10.20:11434 (외부 전송)", lines[1])


if __name__ == "__main__":
    unittest.main()
