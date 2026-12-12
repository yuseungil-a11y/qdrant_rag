"""4.3.0 - 설정 창·메인 화면 "연결 확인"(connection_checks.py, register.check_key_status 구분, 위키 주소 https 표시).

가짜 로컬 서버(127.0.0.1)로 Redmine `/users/current.json`, MediaWiki api.php 로그인, Qdrant 게이트웨이 응답을 흉내 낸다 -
실제 서버에는 요청하지 않는다. 확인: 정상/키 오류/주소 오류/서버 응답 없음/5xx, 다른 호스트로 리디렉션 시 키 미전송,
결과 문구에 키·비밀번호 없음, 같은 값 재시도 안 함, 비밀번호 입력 중 시도 안 함, 위키 주소 정규화(https 표시·호스트 저장).

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import json
import tempfile
import socket
import sys
import threading
import tkinter as tk
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_gui_connect_and_usage import _NoThread  # noqa: E402
import connection_checks as cc  # noqa: E402
import wiki_upload  # noqa: E402

SECRET = "Zz9SecretValue-For-Test"
PASSWORD = "Pw!Secret#123"


class FakeServer:
    """routes: {(method, path): fn(handler, query, form) -> (status, obj, headers)}"""

    def __init__(self, routes):
        self.requests = []
        server = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self, method):
                parts = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode() if n else ""
                form = {k: v[0] for k, v in parse_qs(body).items()}
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                server.requests.append((method, parts.path, dict(self.headers), query, form))
                fn = routes.get((method, parts.path))
                status, obj, headers = fn(self, query, form) if fn else (404, {"error": "nope"}, {})
                data = json.dumps(obj).encode()
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _dead_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def redmine_routes(key):
    def current(h, q, f):
        if h.headers.get("X-Redmine-API-Key") != key:
            return 401, {}, {}
        return 200, {"user": {"id": 7, "login": "tester"}}, {}
    return {("GET", "/redmine/users/current.json"): current}


def wiki_routes(user, pw):
    def api_get(h, q, f):
        return 200, {"query": {"tokens": {"logintoken": "tok+\\"}}}, {}

    def api_post(h, q, f):
        ok = f.get("lgname") == user and f.get("lgpassword") == pw and f.get("lgtoken") == "tok+\\"
        return 200, {"login": {"result": "Success" if ok else "Failed", "reason": "bad pw " + f.get("lgpassword", "")}}, {}
    return {("GET", "/mediawiki/api.php"): api_get, ("POST", "/mediawiki/api.php"): api_post}


class ChecksTest(unittest.TestCase):
    def test_redmine(self):
        srv = FakeServer(redmine_routes(SECRET))
        try:
            r = cc.check_redmine(srv.base + "/redmine", SECRET)
            self.assertEqual(r.state, cc.OK)
            self.assertIn("암호화되지 않", r.note)  # http 주소 안내
            r = cc.check_redmine(srv.base + "/redmine", "wrong")
            self.assertEqual(r.state, cc.FAIL)
            self.assertIn("키/비밀번호 오류", r.text)
            r = cc.check_redmine(srv.base + "/nothere", SECRET)
            self.assertIn("주소 오류", r.text)
            self.assertEqual(cc.check_redmine("", SECRET).state, cc.NOT_SET)
            self.assertTrue(all(req[0] == "GET" for req in srv.requests))  # 읽기 전용
        finally:
            srv.close()
        r = cc.check_redmine(_dead_url() + "/redmine", SECRET)
        self.assertIn("서버 응답 없음", r.text)
        self.assertNotIn(SECRET, r.display() + r.note)

    def test_redirect_to_other_host_does_not_send_key(self):
        other = FakeServer(redmine_routes(SECRET))
        srv = FakeServer({("GET", "/redmine/users/current.json"):
                          lambda h, q, f: (302, {}, {"Location": other.base.replace("127.0.0.1", "localhost")
                                                     + "/redmine/users/current.json"})})
        try:
            r = cc.check_redmine(srv.base + "/redmine", SECRET)
            self.assertEqual(r.state, cc.FAIL)
            self.assertIn("다른 주소", r.text)
            self.assertEqual(other.requests, [])
        finally:
            srv.close()
            other.close()

    def test_same_host_redirect_followed(self):
        routes = redmine_routes(SECRET)
        routes[("GET", "/old/users/current.json")] = lambda h, q, f: (301, {}, {"Location": "/redmine/users/current.json"})
        srv = FakeServer(routes)
        try:
            self.assertEqual(cc.check_redmine(srv.base + "/old", SECRET).state, cc.OK)
        finally:
            srv.close()

    def test_mediawiki_login(self):
        srv = FakeServer(wiki_routes("bot@x", PASSWORD))
        try:
            api = srv.base + "/mediawiki/api.php"
            self.assertEqual(cc.check_mediawiki(api, "bot@x", PASSWORD).state, cc.OK)
            r = cc.check_mediawiki(api, "bot@x", "nope")
            self.assertEqual(r.state, cc.FAIL)
            self.assertIn("계정/비밀번호 오류", r.text)
            self.assertNotIn("nope", r.display())
            self.assertEqual(cc.check_mediawiki(api, "REPLACE_ME", "REPLACE_ME").state, cc.NOT_SET)
            r = cc.check_mediawiki(srv.base + "/wrong/api.php", "bot@x", PASSWORD)
            self.assertIn("주소 오류", r.text)
        finally:
            srv.close()

    def test_executable(self):
        self.assertEqual(cc.check_executable(sys.executable).state, cc.OK)
        self.assertEqual(cc.check_executable(r"C:\nope\none.exe").state, cc.FAIL)
        self.assertEqual(cc.check_executable("").state, cc.NOT_SET)

    def test_qdrant_states(self):
        self.assertEqual(register.check_key_status("https://h.test/mcp?key=")["short"], "미설정")
        self.assertEqual(register.check_key_status("https://h.test/mcp")["short"], "미설정")
        for code, short in ((500, "연결 실패"), (503, "연결 실패"), (404, "주소 오류"), (401, "인증 실패")):
            resp = mock.Mock(status_code=code)
            resp.json.return_value = {}
            with mock.patch.object(register.requests, "get", return_value=resp):
                r = register.check_key_status(f"https://h.test/mcp?key={SECRET}")
            self.assertFalse(r["ok"], code)
            self.assertEqual(r["short"], short)
            self.assertNotIn(SECRET, r["reason"])
        for code in (200, 400, 405, 406):
            with mock.patch.object(register.requests, "get", return_value=mock.Mock(status_code=code)):
                self.assertTrue(register.check_key_status(f"https://h.test/mcp?key={SECRET}")["ok"], code)


class WikiAddressTest(unittest.TestCase):
    def test_parse(self):
        P = wiki_upload.parse_wiki_site_input
        self.assertEqual(P("pms.utinfo.co.kr"), ("pms.utinfo.co.kr", "", ""))
        self.assertEqual(P("https://pms.utinfo.co.kr/"), ("pms.utinfo.co.kr", "", ""))
        self.assertEqual(P(" HTTPS://pms.utinfo.co.kr/mediawiki/ "), ("pms.utinfo.co.kr", "/mediawiki/", ""))
        self.assertEqual(P("https://pms.utinfo.co.kr/mediawiki/api.php"), ("pms.utinfo.co.kr", "/mediawiki/", ""))
        self.assertEqual(P("https://wiki.test:8443"), ("wiki.test:8443", "", ""))
        for bad in ("http://pms.utinfo.co.kr", "ftp://x", "", "https://u:p@h.test", "https://"):
            self.assertTrue(P(bad)[2], bad)
        self.assertIn("암호화", P("http://pms.utinfo.co.kr")[2])

    def test_display_and_host(self):
        for stored in ("pms.utinfo.co.kr", "https://pms.utinfo.co.kr", "https://pms.utinfo.co.kr/mediawiki/"):
            self.assertEqual(wiki_upload.wiki_host(stored), "pms.utinfo.co.kr")
            self.assertEqual(wiki_upload.display_wiki_site(stored), "https://pms.utinfo.co.kr")
        self.assertEqual(wiki_upload.wiki_api_url({"wiki_site_url": "pms.utinfo.co.kr", "wiki_path": "/mediawiki/"}),
                         "https://pms.utinfo.co.kr/mediawiki/api.php")

    def test_mwclient_gets_host_only(self):
        with mock.patch.object(wiki_upload.mwclient, "Site") as site:
            wiki_upload.get_wiki_site({"wiki_site_url": "https://pms.utinfo.co.kr/", "wiki_path": "/mediawiki/",
                                       "wiki_username": "u", "wiki_password": "p"})
        self.assertEqual(site.call_args.args[0], "pms.utinfo.co.kr")


class WikiAccountSyncTest(unittest.TestCase):
    """위키 계정 한 곳 입력: Claude 데스크톱 설정(mediawiki 블록) 반영. 가짜 설정 파일(임시 폴더)만 쓴다."""

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        self.tmp = Path(tempfile.mkdtemp())
        self.claude_path = self.tmp / "claude_desktop_config.json"
        self.exe = self.tmp / "mediawiki-mcp-server-windows.exe"
        self.exe.write_bytes(b"x")
        self.patches = [
            mock.patch.object(gui.threading, "Thread", _NoThread),
            mock.patch.object(gui.self_update, "cleanup_stale_update_files", return_value=None),
            mock.patch.object(gui.self_update, "process_pending_update", return_value=None),
            mock.patch.object(register, "CONFIG_READ_FAILED", False),
            mock.patch.object(gui, "DND_AVAILABLE", False),
            mock.patch.object(register, "MCP_URL", ""),
            mock.patch.object(register, "write_config_file", return_value=True),
            mock.patch.dict(register.CONFIG, {"wiki_site_url": "pms.utinfo.co.kr", "wiki_path": "/mediawiki/",
                                              "wiki_username": "REPLACE_ME", "wiki_password": "REPLACE_ME"}),
            mock.patch.object(gui.mcp_config_helper, "find_claude_config_paths", return_value=[self.claude_path]),
            mock.patch.object(gui.mcp_config_helper, "find_server_exe", return_value=None),
        ]
        for p in self.patches:
            p.start()
        self.app = gui.App(self.root)
        self.app._run_in_worker = lambda win, job, done: None

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        self.root.destroy()

    def _claude(self, env=None, other=True):
        data = {"mcpServers": {}, "otherTopKey": 1}
        if other:
            data["mcpServers"]["PMS_redmine"] = {"command": "npx", "env": {"REDMINE_API_KEY": "keep-me"}}
        if env is not None:
            data["mcpServers"]["mediawiki"] = {"command": str(self.exe), "args": ["--x"], "env": env}
        self.claude_path.write_text(json.dumps(data), encoding="utf-8")

    def _read(self):
        return json.loads(self.claude_path.read_text(encoding="utf-8"))

    def _open(self):
        self.app.open_settings_dialog(initial_tab=1)
        return self.app.wiki_settings_widgets

    def _set(self, w, user, pw):
        for key, value in (("user", user), ("password", pw)):
            w[key].delete(0, "end")
            w[key].insert(0, value)

    def _save(self, w):
        GuiChecksTest._click(self, w["check_label"].master, "저장")

    def test_prefill_from_claude_when_wiki_empty(self):
        self._claude({"MEDIAWIKI_URL": "https://pms.utinfo.co.kr/mediawiki/api.php", "MEDIAWIKI_USERNAME": "bot@c",
                      "MEDIAWIKI_PASSWORD": PASSWORD})
        w = self._open()
        self.assertEqual((w["user"].get(), w["password"].get()), ("bot@c", PASSWORD))
        self.assertIn("불러왔습니다", w["claude_label"].cget("text"))
        self.assertNotIn(PASSWORD, w["claude_label"].cget("text"))

    def test_write_preserves_other_blocks_and_keys(self):
        self._claude({"MEDIAWIKI_URL": "https://pms.utinfo.co.kr/mediawiki/api.php", "MEDIAWIKI_USERNAME": "bot@c",
                      "MEDIAWIKI_PASSWORD": "old", "LANG": "ko_KR.UTF-8", "EXTRA": "keep"})
        register.CONFIG.update({"wiki_username": "bot@c", "wiki_password": "old"})  # 원래 같은 계정
        w = self._open()
        self._set(w, "bot@c", PASSWORD)  # 비밀번호만 바꿈 -> 묻지 않고 반영
        with mock.patch.object(gui.messagebox, "askyesnocancel") as ask, \
                mock.patch.object(wiki_upload, "save_wiki_credentials", return_value=True):
            self._save(w)
            ask.assert_not_called()
        data = self._read()
        env = data["mcpServers"]["mediawiki"]["env"]
        self.assertEqual((env["MEDIAWIKI_USERNAME"], env["MEDIAWIKI_PASSWORD"], env["EXTRA"]), ("bot@c", PASSWORD, "keep"))
        self.assertEqual(env["MEDIAWIKI_URL"], "https://pms.utinfo.co.kr/mediawiki/api.php")
        self.assertEqual(data["mcpServers"]["mediawiki"]["args"], ["--x"])
        self.assertEqual(data["mcpServers"]["PMS_redmine"]["env"]["REDMINE_API_KEY"], "keep-me")
        self.assertEqual(data["otherTopKey"], 1)
        self.assertIn("재시작", w["claude_label"].cget("text"))

    def test_conflict_asks_and_default_keeps(self):
        self._claude({"MEDIAWIKI_URL": "https://pms.utinfo.co.kr/mediawiki/api.php", "MEDIAWIKI_USERNAME": "bot@c",
                      "MEDIAWIKI_PASSWORD": "pw-c"})
        register.CONFIG.update({"wiki_username": "bot@w", "wiki_password": "pw-w"})  # 서로 다른 계정
        w = self._open()
        before = self.claude_path.read_text(encoding="utf-8")
        with mock.patch.object(gui.messagebox, "askyesnocancel", return_value=None) as ask, \
                mock.patch.object(wiki_upload, "save_wiki_credentials", return_value=True) as save:
            self._save(w)
        self.assertEqual(ask.call_args.kwargs.get("default"), "cancel")
        self.assertNotIn("pw-w", ask.call_args.args[1])
        self.assertNotIn("pw-c", ask.call_args.args[1])
        self.assertEqual(self.claude_path.read_text(encoding="utf-8"), before)  # 변경 안 함
        self.assertEqual(save.call_args.args[0], "bot@w")
        # "아니요" -> Claude 쪽 계정을 이 프로그램에 저장
        with mock.patch.object(gui.messagebox, "askyesnocancel", return_value=False), \
                mock.patch.object(wiki_upload, "save_wiki_credentials", return_value=True) as save:
            self._save(w)
        self.assertEqual(save.call_args.args[:2], ("bot@c", "pw-c"))
        self.assertEqual(self.claude_path.read_text(encoding="utf-8"), before)

    def test_no_exe_no_block_creates_nothing(self):
        self._claude(None)
        w = self._open()
        self._set(w, "bot@w", PASSWORD)
        with mock.patch.object(wiki_upload, "save_wiki_credentials", return_value=True):
            self._save(w)
        self.assertNotIn("mediawiki", self._read()["mcpServers"])
        self.assertIn("반영 안 함", w["claude_label"].cget("text"))


class QaFixesTest(unittest.TestCase):
    def test_http_value_displayed_as_is(self):  # QA L2
        self.assertEqual(wiki_upload.display_wiki_site("http://pms.utinfo.co.kr"), "http://pms.utinfo.co.kr")

    def test_resolve_site_and_path_same_rule(self):  # QA L3
        R = wiki_upload.resolve_site_and_path
        self.assertEqual(R("https://h.test/mediawiki/", "/w/"), ("h.test", "/mediawiki/", True, ""))
        self.assertEqual(R("h.test", "/w/"), ("h.test", "/w/", False, ""))
        self.assertEqual(R("h.test", ""), ("h.test", "/", False, ""))
        self.assertTrue(R("http://h.test", "/w/")[3])

    def test_check_key_status_no_cross_host_redirect(self):  # QA L4
        calls = []

        def fake_get(url, **kw):
            calls.append((url, kw.get("allow_redirects")))
            if "h.test" in url and len(calls) == 1:
                return mock.Mock(status_code=307, headers={"Location": "https://evil.test/mcp?key=" + SECRET})
            return mock.Mock(status_code=406, headers={})
        with mock.patch.object(register.requests, "get", side_effect=fake_get):
            r = register.check_key_status(f"https://h.test/mcp?key={SECRET}")
        self.assertFalse(r["ok"])
        self.assertEqual(r["short"], "주소 오류")
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][1], False)
        calls.clear()

        def same_host(url, **kw):
            calls.append(url)
            if len(calls) == 1:
                return mock.Mock(status_code=307, headers={"Location": "/mcp/?key=" + SECRET})
            return mock.Mock(status_code=406, headers={})
        with mock.patch.object(register.requests, "get", side_effect=same_host):
            self.assertTrue(register.check_key_status(f"https://h.test/mcp?key={SECRET}")["ok"])
        self.assertTrue(calls[1].startswith("https://h.test/mcp/"))


class GuiChecksTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        self.patches = [
            mock.patch.object(gui.threading, "Thread", _NoThread),
            mock.patch.object(gui.self_update, "cleanup_stale_update_files", return_value=None),
            mock.patch.object(gui.self_update, "process_pending_update", return_value=None),
            mock.patch.object(register, "CONFIG_READ_FAILED", False),
            mock.patch.object(gui, "DND_AVAILABLE", False),
            mock.patch.object(register, "MCP_URL", ""),
            mock.patch.object(register, "write_config_file", return_value=True),
            mock.patch.dict(register.CONFIG, {"wiki_site_url": "pms.utinfo.co.kr", "wiki_path": "/mediawiki/",
                                              "wiki_username": "REPLACE_ME", "wiki_password": "REPLACE_ME"}),
            mock.patch.object(gui.mcp_config_helper, "get_existing_server_config", return_value={}),
            # 실제 Claude 데스크톱 설정 파일은 절대 건드리지 않는다
            mock.patch.object(gui.mcp_config_helper, "find_claude_config_paths",
                              return_value=[Path(tempfile.mkdtemp()) / "claude_desktop_config.json"]),
            mock.patch.object(gui.mcp_config_helper, "find_server_exe", return_value=None),
        ]
        for p in self.patches:
            p.start()
        self.app = gui.App(self.root)
        self.ran = []
        # 작업 스레드 대신 즉시 실행(가짜 결과) - 몇 번 시도했는지 센다
        self.app._run_in_worker = lambda win, job, done: (self.ran.append(job), done(
            cc.CheckResult(cc.FAIL, "가짜 실패")))

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        self.root.destroy()

    def test_main_wiki_status_unset(self):
        self.app._check_wiki_main_status()
        for lbl in self.app.wiki_status_labels:
            self.assertIn("미설정", lbl.cget("text"))
        self.assertEqual(len(self.app.wiki_status_labels), 2)

    def test_wiki_tab_https_display_and_save(self):
        self.app.open_settings_dialog(initial_tab=1)
        w = self.app.wiki_settings_widgets
        self.assertEqual(w["site"].get(), "https://pms.utinfo.co.kr")
        # http:// 는 저장 거부
        w["site"].delete(0, "end")
        w["site"].insert(0, "http://pms.utinfo.co.kr")
        with mock.patch.object(gui.messagebox, "showwarning") as warn, \
                mock.patch.object(wiki_upload, "save_wiki_credentials") as save:
            self._click(w["check_label"].master, "저장")
            warn.assert_called_once()
            save.assert_not_called()
        # 경로까지 붙여 넣음 -> 호스트만 저장, 경로 칸으로 이동
        w["site"].delete(0, "end")
        w["site"].insert(0, "https://pms.utinfo.co.kr/wiki2/api.php")
        w["user"].delete(0, "end")
        w["user"].insert(0, "bot@x")
        w["password"].delete(0, "end")
        w["password"].insert(0, PASSWORD)
        with mock.patch.object(wiki_upload, "save_wiki_credentials", return_value=True) as save:
            self._click(w["check_label"].master, "저장")
        kw = save.call_args.kwargs
        self.assertEqual((kw["site_url"], kw["path"]), ("pms.utinfo.co.kr", "/wiki2/"))
        self.assertEqual(w["site"].get(), "https://pms.utinfo.co.kr")
        n = len(self.ran)
        self.assertGreaterEqual(n, 1)
        # 같은 값으로는 다시 시도하지 않음(칸을 벗어나도)
        w["password"].event_generate("<FocusOut>")
        self.root.update()
        self.assertEqual(len(self.ran), n)
        self.assertNotIn(PASSWORD, w["check_label"].cget("text"))
        # 비밀번호 타자 중(KeyRelease)에는 시도 예약 안 함
        w["password"].insert("end", "x")
        w["password"].event_generate("<KeyRelease>")
        self.assertEqual(len(self.ran), n)

    def test_wiki_save_updates_main_cards(self):  # QA L1
        results = []
        self.app._run_in_worker = lambda win, job, done: results.append(done)  # 끝나는 시점을 시험이 정한다
        self.app.open_settings_dialog(initial_tab=1)
        w = self.app.wiki_settings_widgets
        for key, value in (("user", "bot@x"), ("password", PASSWORD)):
            w[key].delete(0, "end")
            w[key].insert(0, value)

        def fake_save(user, pw, site_url=None, path=None):
            register.CONFIG.update({"wiki_username": user, "wiki_password": pw, "wiki_site_url": site_url,
                                    "wiki_path": path})
            return True
        before = len(results)  # 창을 열 때 저장소 탭 확인 등
        with mock.patch.object(wiki_upload, "save_wiki_credentials", side_effect=fake_save):
            self._click(w["check_label"].master, "저장")
        self.assertEqual(len(results) - before, 1)  # 메인 카드·설정 탭이 같은 값 -> 로그인 시도는 한 번만
        results[-1](cc.CheckResult(cc.OK, ""))
        for lbl in self.app.wiki_status_labels:
            self.assertIn("✓ 연결 정상", lbl.cget("text"))
        self.assertIn("✓ 연결 정상", w["check_label"].cget("text"))

    def test_qdrant_tab_empty_key_not_tested(self):
        self.app.open_settings_dialog(initial_tab=0)
        rows = self.app.qdrant_check_rows
        entry, label = rows[1][1], rows[1][2]
        entry.delete(0, "end")
        entry.insert(0, "https://pms.test/mcp?key=")
        entry._is_placeholder = False  # 사용자가 입력한 상태
        self.app._check_qdrant_entries(self.app.settings_window, [rows[1]], force=True)
        # 미설정 판정도 작업 스레드 job으로 가지만 네트워크 없이 끝난다
        job = self.ran[-1]
        result = job()
        self.assertEqual(result.state, cc.NOT_SET)
        self.assertIn("키 없음", result.display())

    def test_mcp_labels_not_truncated(self):
        self.app.open_settings_dialog(initial_tab=2)
        texts = []

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)
        for wdg in walk(self.app.settings_window):
            if isinstance(wdg, tk.Label):
                texts.append(wdg.cget("text"))
                self.assertEqual(str(wdg.cget("width")), "0", wdg.cget("text"))  # 고정 폭(잘림) 없음
        self.assertIn("Redmine 서버 주소:", texts)
        # MediaWiki는 위키 탭 계정을 함께 씀 - 입력칸 없음, 읽기 전용 안내
        self.assertEqual(self.app.mcp_cfg_widgets["mediawiki"]["fields"], {})
        self.assertTrue(any("위키(문서등록) 탭의 계정을 함께 씁니다" in t for t in texts))
        for key in ("PMS_redmine", "groupware", "mediawiki"):
            self.assertIn("check_label", self.app.mcp_cfg_widgets[key])

    def _click(self, frame, text):
        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)
        top = frame.winfo_toplevel()
        for wdg in walk(top):
            if isinstance(wdg, tk.Button) and wdg.cget("text") == text and wdg.winfo_ismapped() is not None:
                if str(wdg.master.master) == str(frame) or wdg.master.master is frame:
                    wdg.invoke()
                    return
        raise AssertionError(f"단추 없음: {text}")


if __name__ == "__main__":
    unittest.main()
