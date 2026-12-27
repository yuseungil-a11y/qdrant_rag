"""4.9.0 - 메인 화면 '내 개인 저장소에 개념 기능 사용' 체크(concept_optin.py + gui, 서버 도구 qdrant_concept_optin).

- get 응답 source 4종 표시, 구버전/미지원(tools/list에 없음·unknown tool·not found) 숨김, 네트워크 오류는 '확인 불가'
- set 성공 반영, 관리자 지정(admin_list)에서 끄기 시도 -> 켠 채 '관리자 지정', set 실패(rate_limited/forbidden/error/
  invalid_args/연결 실패)면 사유만 표시하고 서버의 마지막 enabled로 되돌림, retry_after 최소 1초, 자동 재시도 없음
- enabled는 정확히 bool로 전송, 개인 저장소를 체크하지 않았거나 주소가 없으면 호출 안 함, 폴링 없음, UI 비차단,
  중복 클릭 방지, 비밀 미노출, 온톨로지 사용 꺼짐이면 concept_sync·concept_extract import 없음, 비정상 응답 방어

가짜 서버(대역 함수)와 가짜 MCP 세션만 사용 - 실제 게이트웨이·config.json·개인키에 접근하지 않는다.
실행: 저장소 루트에서 python -m unittest discover -s tests
"""
import asyncio
import contextlib
import gc
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_gui_connect_and_usage import _texts  # noqa: E402
import concept_guard  # noqa: E402
import concept_optin as co  # noqa: E402
import concept_status as cst  # noqa: E402
import ui_theme  # noqa: E402

FAKE_URL_KEY = "sk-FAKE-optin-key-0123456789"
FAKE_URL = f"https://gw.test.invalid/mcp?key={FAKE_URL_KEY}"


def ok(enabled=True, source="user", feature=True):
    return {"ok": True, "enabled": enabled, "source": source, "feature_available": feature}


def fail(reason, retry_after=None):
    data = {"ok": False, "reason": reason}
    if retry_after is not None:
        data["retry_after"] = retry_after
    return data


class FakeOptinServer:
    """qdrant_concept_optin 대역. get_resp/set_resp는 dict·예외·callable(args)->dict. 호출 기록을 남긴다."""

    def __init__(self, get_resp=None, set_resp=None, block: threading.Event | None = None):
        self.get_resp = ok(False, "none") if get_resp is None else get_resp
        self.set_resp = set_resp
        self.calls = []
        self.block = block
        self.lock = threading.Lock()

    def __call__(self, store, tool, args, timeout):
        with self.lock:
            self.calls.append((store, tool, dict(args), timeout))
        if self.block is not None:
            self.block.wait(10)
        if args.get("action") == "set":
            resp = self.set_resp if self.set_resp is not None else ok(args["enabled"], "user" if args["enabled"] else "none")
        else:
            resp = self.get_resp
        if callable(resp) and not isinstance(resp, dict):
            resp = resp(args)
        if isinstance(resp, BaseException):
            raise resp
        return resp

    def actions(self):
        return [c[2].get("action") for c in self.calls]


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_optin(server, configured=True, clock=None, fp=None):
    fp = fp if fp is not None else {"v": "aaaaaaaaaaaa"}
    return co.ConceptOptin(call_fn=server, configured_fn=lambda: configured, url_fp_fn=lambda: fp["v"],
                           now_fn=clock or Clock())


# ---------------------------------------------------------------
# concept_optin 모듈
# ---------------------------------------------------------------
class OptinModuleTests(unittest.TestCase):
    def setUp(self):
        concept_guard.install(self)

    def test_parse_ok_four_sources(self):
        for source in ("admin_list", "user", "admin_all", "none"):
            r = co.parse_response(ok(source != "none", source, True))
            self.assertEqual((r.kind, r.source, r.enabled, r.feature_available),
                             (co.K_OK, source, source != "none", True))
        self.assertIs(co.parse_response(ok(True, "user", False)).feature_available, False)
        self.assertIsNone(co.parse_response({"ok": True, "enabled": True, "source": "user"}).feature_available)

    def test_parse_malformed_and_control_chars(self):
        bad = [None, [], "ok", {}, {"ok": 1, "enabled": True, "source": "user"}, {"ok": "true"},
               {"ok": True, "enabled": 1, "source": "user"}, {"ok": True, "enabled": "true", "source": "user"},
               {"ok": True, "enabled": None, "source": "user"}, {"ok": True, "enabled": True, "source": "USER"},
               {"ok": True, "enabled": True, "source": "user\x1b[31m"}, {"ok": True, "enabled": True, "source": 3},
               {"ok": True, "enabled": True}]
        for data in bad:
            self.assertEqual(co.parse_response(data).kind, co.K_UNKNOWN, data)
        # 모르는 사유(제어문자·긴 글자)는 'error'로만 - 서버 글자를 그대로 들고 다니지 않는다
        for reason in ("forbidden\r\nX", "\x00", "x" * 5000, None, 3, ["forbidden"]):
            r = co.parse_response({"ok": False, "reason": reason})
            self.assertEqual((r.kind, r.reason), (co.K_REJECTED, "error"), reason)
        self.assertEqual(co.parse_response(ok(True, "user", "yes")).feature_available, None)

    def test_retry_after_correction(self):
        cases = [(0, 1), (-5, 1), (1, 1), (30, 30), (3600, 3600), (1.2, 2), (None, 60), ("30", 60), (True, 60),
                 (False, 60), (float("inf"), 60), (float("nan"), 60), (10 ** 9, 24 * 3600)]
        for value, expected in cases:
            r = co.parse_response(fail("rate_limited", value) if value is not None else fail("rate_limited"))
            self.assertEqual(r.retry_after, expected, value)
        self.assertIsNone(co.parse_response(fail("forbidden", 30)).retry_after)

    def test_get_and_set_send_exact_args_to_personal_store(self):
        server = FakeOptinServer(get_resp=ok(False, "none"))
        optin = make_optin(server)
        self.assertEqual(optin.get().kind, co.K_OK)
        self.assertEqual(optin.set(True).enabled, True)
        optin.set(False)
        self.assertEqual(server.calls[0][:3], ("mine", co.TOOL, {"action": "get"}))
        self.assertEqual(server.calls[1][:3], ("mine", co.TOOL, {"action": "set", "enabled": True}))
        self.assertIs(server.calls[1][2]["enabled"], True)
        self.assertIs(server.calls[2][2]["enabled"], False)
        self.assertEqual(server.calls[0][3], co.CALL_TIMEOUT)
        self.assertLessEqual(co.CALL_TIMEOUT, 15)
        # bool이 아니면 보내지 않는다
        for bad in (1, 0, "true", None, 1.0):
            with self.assertRaises(TypeError):
                optin.set(bad)
        self.assertEqual(len(server.calls), 3)

    def test_not_configured_makes_no_call(self):
        server = FakeOptinServer()
        optin = make_optin(server, configured=False)
        self.assertFalse(optin.should_get(True))
        self.assertEqual(optin.get().kind, co.K_NOT_CONFIGURED)
        self.assertEqual(optin.set(True).kind, co.K_NOT_CONFIGURED)
        self.assertEqual(server.calls, [])

    def test_unsupported_detection(self):
        optin = make_optin(FakeOptinServer(get_resp=register.ConceptToolError("unknown_tool")))
        self.assertEqual(optin.get().kind, co.K_UNSUPPORTED)
        self.assertEqual(optin.snapshot()["support"], co.K_UNSUPPORTED)
        # 4.10.0(L-1): 종류가 unknown_tool이 아니면 본문에 무슨 글자가 있어도 '미지원'이 아니라 '확인 불가'
        for exc in (register.ConceptToolError("tool_error", "UNKNOWN TOOL: qdrant_concept_optin"),
                    register.ConceptToolError("network", "Tool Not Found"),
                    RuntimeError("unknown tool qdrant_concept_optin"), RuntimeError("404 not found"),
                    register.ConceptToolError("network", "connection refused"), register.ConceptToolError("timeout"),
                    register.ConceptToolError("bad_response"), OSError("x"), RuntimeError("boom")):
            optin = make_optin(FakeOptinServer(get_resp=exc))
            self.assertEqual(optin.get().kind, co.K_UNKNOWN, exc)
            self.assertIsNone(optin.snapshot()["support"])

    def test_set_failure_keeps_last_known(self):
        server = FakeOptinServer(get_resp=ok(True, "user"), set_resp=fail("rate_limited", 0))
        optin = make_optin(server)
        optin.get()
        r = optin.set(False)
        self.assertEqual((r.kind, r.reason, r.retry_after), (co.K_REJECTED, "rate_limited", 1))
        snap = optin.snapshot()
        self.assertTrue(snap["known"].enabled)  # 서버가 마지막으로 알려 준 값 그대로
        self.assertEqual(snap["problem_op"], "set")
        self.assertEqual(len(server.calls), 2)  # 자동 재시도 없음

    def test_get_forbidden_hides(self):
        optin = make_optin(FakeOptinServer(get_resp=fail("forbidden")))
        optin.get()
        self.assertEqual(optin.snapshot()["support"], "forbidden")

    def test_should_get_recheck_rules_and_key_change(self):
        clock = Clock()
        fp = {"v": "aaaaaaaaaaaa"}
        server = FakeOptinServer()
        optin = make_optin(server, clock=clock, fp=fp)
        self.assertTrue(optin.should_get(False))  # 확인한 적 없음
        optin.get()
        self.assertFalse(optin.should_get(False))  # 등록 시작 등 - 다시 묻지 않음
        self.assertFalse(optin.should_get(True))  # 1분 안에 다시 체크
        clock.t += co.RECHECK_SECONDS
        self.assertFalse(optin.should_get(False))  # 폴링 없음
        self.assertTrue(optin.should_get(True))
        fp["v"] = "bbbbbbbbbbbb"  # 주소·키 변경 -> 보관 값 버림
        self.assertIsNone(optin.snapshot()["known"])
        self.assertTrue(optin.should_get(False))
        # 기본 지문에는 키 값이 없다
        with mock.patch.object(register, "MCP_URL", FAKE_URL):
            self.assertRegex(co._default_url_fp(), r"^[0-9a-f]{12}$")
            self.assertNotIn(FAKE_URL_KEY, co._default_url_fp())
            self.assertTrue(co._default_configured())
        with mock.patch.object(register, "MCP_URL", "https://example.com/mcp?key=REPLACE_ME"):
            self.assertFalse(co._default_configured())

    def test_result_from_old_key_discarded(self):
        fp = {"v": "aaaaaaaaaaaa"}

        def call(store, tool, args, timeout):
            fp["v"] = "bbbbbbbbbbbb"  # 호출 중에 키가 바뀜
            return ok(True, "user")
        optin = make_optin(call, fp=fp)
        optin.get()
        self.assertIsNone(optin.snapshot()["known"])

    def test_default_call_uses_require_listed_and_short_timeout(self):
        seen = []

        def fake_call(store, tool, args, timeout=60, require_listed=False):
            seen.append((store, tool, args, timeout, require_listed))
            return ok(True, "admin_all")
        with mock.patch.object(register, "call_concept_tool", fake_call):
            optin = co.ConceptOptin(configured_fn=lambda: True, url_fp_fn=lambda: "")
            self.assertEqual(optin.get().source, "admin_all")
        self.assertEqual(seen, [("mine", co.TOOL, {"action": "get"}, co.CALL_TIMEOUT, True)])

    def test_module_does_not_import_sync_modules_and_no_logging(self):
        text = Path(co.__file__).read_text(encoding="utf-8")
        for name in ("import concept_sync", "import concept_extract", "import vision_models",
                     "from concept_sync", "from concept_extract", "logging"):
            self.assertNotIn(name, text)
        with mock.patch.dict(sys.modules):
            sys.modules.pop("concept_sync", None)
            sys.modules.pop("concept_extract", None)
            server = FakeOptinServer(get_resp=register.ConceptToolError("network", FAKE_URL))
            with self.assertNoLogs(level="DEBUG"):
                make_optin(server).get()
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)


# ---------------------------------------------------------------
# register.call_concept_tool(require_listed=True) - tools/list 확인(가짜 MCP 세션)
# ---------------------------------------------------------------
class _FakeSession:
    def __init__(self, tools_pages, calls):
        self.pages = tools_pages
        self.calls = calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def initialize(self):
        self.calls.append("initialize")

    async def list_tools(self, cursor=None):
        self.calls.append(("list_tools", cursor))
        idx = int(cursor) if cursor else 0
        names = self.pages[idx]
        nxt = str(idx + 1) if idx + 1 < len(self.pages) else None
        return SimpleNamespace(tools=[SimpleNamespace(name=n) for n in names], nextCursor=nxt)

    async def call_tool(self, tool, args):
        self.calls.append(("call_tool", tool, dict(args)))
        return SimpleNamespace(isError=False, structuredContent=ok(True, "user"), content=[])


class RegisterListedTests(unittest.TestCase):
    def run_with(self, pages):
        calls = []

        @contextlib.asynccontextmanager
        async def fake_client(url):
            calls.append("connect")
            yield (None, None, None)

        with mock.patch.object(register, "streamablehttp_client", fake_client), \
                mock.patch.object(register, "ClientSession", lambda r, w: _FakeSession(pages, calls)), \
                mock.patch.object(register, "MCP_URL", FAKE_URL):
            try:
                return register.call_concept_tool("mine", co.TOOL, {"action": "get"}, timeout=5,
                                                  require_listed=True), calls
            except register.ConceptToolError as e:
                return e, calls

    def test_listed_tool_is_called(self):
        result, calls = self.run_with([["qdrant_search"], ["qdrant_concept_optin"]])
        self.assertEqual(result, ok(True, "user"))
        self.assertIn(("call_tool", co.TOOL, {"action": "get"}), calls)
        self.assertEqual([c for c in calls if isinstance(c, tuple) and c[0] == "list_tools"],
                         [("list_tools", None), ("list_tools", "1")])

    def test_missing_tool_is_unknown_tool_without_call(self):
        result, calls = self.run_with([["qdrant_search", "qdrant_concept_vocabulary"]])
        self.assertIsInstance(result, register.ConceptToolError)
        self.assertEqual(result.kind, "unknown_tool")
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "call_tool" for c in calls))

    def test_guard_blocks_listed_path(self):
        calls = concept_guard.install(self)
        with mock.patch.object(register, "MCP_URL", FAKE_URL):
            # call_concept_tool 자체가 막혀 있음
            with self.assertRaises(concept_guard.GatewayLeak):
                register.call_concept_tool("mine", co.TOOL, {"action": "get"}, require_listed=True)
            with self.assertRaises(concept_guard.GatewayLeak):
                asyncio.run(register._call_concept_tool_listed_async(FAKE_URL, co.TOOL, {}))
        calls.clear()  # 의도한 호출 - 정리 단계에서 실패로 보지 않게


# ---------------------------------------------------------------
# gui - 체크박스·상태 줄·되돌림·호출 시점
# ---------------------------------------------------------------
class _OptinBarBase(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.withdraw()
        concept_guard.install(self)
        self.patches = [mock.patch.dict(register.CONFIG, {})]
        for p in self.patches:
            p.start()
        for key in [k for k in register.CONFIG if k.startswith("concept_")]:
            del register.CONFIG[key]  # 온톨로지 사용 꺼짐(기본)
        self.status_server = mock.Mock(side_effect=lambda store, tool, args, timeout: {
            "api": 1, "enabled": True, "rev": 1, "concept_count": 0, "concepts": []})

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        self.root.destroy()
        self.app = None
        # 지난 시험의 Tk 변수·위젯을 메인 스레드에서 정리(작업 스레드에서 GC되면 Tcl 호출이 메인 루프를 기다리며 멈출 수 있음)
        gc.collect()

    def make_app(self, optin, personal=True, shared=False, status=None):
        status = status or cst.ServerConceptStatus(call_fn=self.status_server, configured_fn=lambda s: True,
                                                   manager_fn=lambda: None)
        for p in (mock.patch.object(co, "_OPTIN", optin), mock.patch.object(cst, "_STATUS", status)):
            self.patches.append(p)
            p.start()
        app = gui.App.__new__(gui.App)
        app.root = self.root
        app.logs = []
        app.log = app.logs.append
        app.personal_store_var = tk.BooleanVar(self.root, value=personal)
        app.shared_store_var = tk.BooleanVar(self.root, value=shared)
        app.proposal_store_var = tk.BooleanVar(self.root, value=False)
        self.flow = ui_theme.FlowFrame(self.root)
        self.flow.pack(fill="x")
        app._build_server_concept_bar(self.flow)
        app._build_concept_optin_bar(self.flow)
        self.root.update_idletasks()
        self.app = app
        return app

    def wait(self, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            run = self.app._concept_optin_run_state()
            if not run["getting"] and not run["setting"] and not self.app._server_concept_run_state()["running"]:
                return
            time.sleep(0.01)
        self.fail("작업이 끝나지 않음")

    def start(self):
        self.app._refresh_server_concept_status()
        self.wait()

    def view(self):
        w = self.app.concept_optin_widgets
        return {"visible": bool(w["bar"].winfo_manager()), "checked": bool(self.app.concept_optin_var.get()),
                "state": str(w["check"].cget("state")), "status": w["status"].cget("text"),
                "color": w["status"].cget("fg"), "notice": w["notice"].cget("text")}

    def click(self):
        """체크박스를 누른 것과 같게(Tk가 값을 뒤집은 뒤 command 호출)."""
        self.app.concept_optin_widgets["check"].invoke()


class OptinBarTests(_OptinBarBase):
    def test_four_sources_display(self):
        cases = {"user": ("사용 중(내 선택)", True, "normal"), "admin_list": ("사용 중(관리자 지정)", True, "disabled"),
                 "admin_all": ("사용 중(관리자 전체 적용)", True, "normal"), "none": ("사용 안 함", False, "normal")}
        for source, (text, checked, state) in cases.items():
            with self.subTest(source=source):
                server = FakeOptinServer(get_resp=ok(source != "none", source))
                app = self.make_app(make_optin(server))
                self.start()
                v = self.view()
                self.assertTrue(v["visible"])
                self.assertEqual((v["status"], v["checked"], v["state"]), (text, checked, state))
                self.assertEqual(v["notice"], "")
                self.assertEqual(app.concept_optin_widgets["guide"].cget("text"), gui.App.CONCEPT_OPTIN_GUIDE)
                self.assertEqual(app.concept_optin_widgets["check"].cget("text"), "내 개인 저장소에 개념 기능 사용")
                self.assertEqual(server.actions(), ["get"])
                self.assertEqual(v["color"], ui_theme.SUCCESS if checked else ui_theme.SUBTEXT)
                self.flow.destroy()

    def test_feature_unavailable_notice(self):
        self.make_app(make_optin(FakeOptinServer(get_resp=ok(True, "user", False))))
        self.start()
        self.assertIn("효과가 없습니다", self.view()["notice"])

    def test_unsupported_hidden_silently(self):
        server = FakeOptinServer(get_resp=register.ConceptToolError("unknown_tool"))
        app = self.make_app(make_optin(server))
        self.start()
        self.assertFalse(self.view()["visible"])
        self.assertEqual(app.logs, [])

    def test_not_found_text_is_not_treated_as_old_server(self):  # 4.10.0 L-1
        server = FakeOptinServer(get_resp=register.ConceptToolError("tool_error", "collection not found"))
        self.make_app(make_optin(server))
        self.start()
        self.assertEqual((self.view()["visible"], self.view()["status"]), (True, "확인 불가"))

    def test_network_error_shows_unknown(self):
        server = FakeOptinServer(get_resp=register.ConceptToolError("network", f"refused {FAKE_URL}"))
        self.make_app(make_optin(server))
        self.start()
        v = self.view()
        self.assertTrue(v["visible"])
        self.assertEqual((v["status"], v["state"], v["color"]), ("확인 불가", "disabled", ui_theme.WARNING))
        self.assertIn("연결하지 못해 확인하지 못했습니다", v["notice"])
        self.click()  # 비활성이라 눌러도 아무것도 안 보냄
        self.assertEqual(server.actions(), ["get"])

    def test_set_success_reflects_and_refreshes_server_status(self):
        server = FakeOptinServer(get_resp=ok(False, "none"))
        app = self.make_app(make_optin(server))
        self.start()
        self.assertEqual(self.status_server.call_count, 1)
        self.click()
        self.assertEqual(self.view()["status"], "변경 중…")
        self.wait()
        v = self.view()
        self.assertEqual((v["checked"], v["status"], v["state"]), (True, "사용 중(내 선택)", "normal"))
        self.assertEqual(server.calls[-1][2], {"action": "set", "enabled": True})
        self.assertEqual(self.status_server.call_count, 2)  # 서버 개념 기능(온톨로지) 줄의 개인 저장소를 다시 확인
        self.assertEqual(app.logs, ["[안내] 내 개인 저장소 개념 기능: 사용 중(내 선택)"])
        # 끄기
        self.click()
        self.wait()
        self.assertEqual((self.view()["checked"], self.view()["status"]), (False, "사용 안 함"))
        self.assertEqual(server.actions(), ["get", "set", "set"])

    def test_admin_list_off_attempt_reverts(self):
        server = FakeOptinServer(get_resp=ok(True, "user"), set_resp=ok(True, "admin_list"))
        self.make_app(make_optin(server))
        self.start()
        self.click()  # 끄기 시도
        self.wait()
        v = self.view()
        self.assertEqual((v["checked"], v["status"], v["state"]), (True, "사용 중(관리자 지정)", "disabled"))
        self.assertIs(server.calls[-1][2]["enabled"], False)
        # 관리자 지정이면 비활성이라 다시 눌러도 보내지 않음
        self.app._on_concept_optin_toggled()
        self.assertEqual(server.actions(), ["get", "set"])

    def test_rate_limited_min_one_second_and_no_retry(self):
        clock = Clock()
        server = FakeOptinServer(get_resp=ok(False, "none"), set_resp=fail("rate_limited", 0))
        self.make_app(make_optin(server, clock=clock))
        self.start()
        self.click()
        self.wait()
        v = self.view()
        self.assertFalse(v["checked"])  # 되돌림
        self.assertEqual(v["status"], "사용 안 함")
        self.assertIn("1초 후 다시 시도하세요", v["notice"])
        self.assertIn("되돌렸습니다", v["notice"])
        end = time.monotonic() + 0.5
        while time.monotonic() < end:  # 자동 재시도 없음
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(server.actions(), ["get", "set"])
        # 4.10.0(L-2): 기다리는 동안 비활성 - 눌러도 보내지 않고, 시간이 지나면 타이머가 풀어 준다
        self.assertEqual(self.view()["state"], "disabled")
        self.click()
        self.app.concept_optin_var.set(True)
        self.app._on_concept_optin_toggled()
        self.assertFalse(self.view()["checked"])
        self.assertEqual(server.actions(), ["get", "set"])
        clock.t += 1
        end = time.monotonic() + 3
        while time.monotonic() < end and self.view()["state"] == "disabled":
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(self.view()["state"], "normal")
        # 하루 한도(3600초)
        server.set_resp = fail("rate_limited", 3600)
        self.click()
        self.wait()
        self.assertIn("약 60분(3600초) 후 다시 시도하세요", self.view()["notice"])
        clock.t += 3599
        self.app._render_concept_optin()
        self.assertEqual(self.view()["state"], "disabled")
        clock.t += 1
        self.app._render_concept_optin()
        self.assertEqual(self.view()["state"], "normal")
        self.assertEqual(server.actions(), ["get", "set", "set"])

    def test_rate_limited_get_not_repeated_until_wait_ends(self):  # 4.10.0 L-2
        clock, fp = Clock(), {"v": "aaaaaaaaaaaa"}
        optin = make_optin(FakeOptinServer(get_resp=fail("rate_limited", 300)), clock=clock, fp=fp)
        optin.get()
        clock.t += co.RECHECK_SECONDS + 1
        self.assertEqual(optin.wait_seconds(), 239)
        self.assertFalse(optin.should_get(True))
        clock.t += 239
        self.assertTrue(optin.should_get(True))
        optin.get()
        fp["v"] = "bbbbbbbbbbbb"  # 키를 바꾸면 옛 키의 대기는 버림
        self.assertEqual(optin.wait_seconds(), 0)

    def test_other_set_failures_revert(self):
        cases = {"forbidden": "바꿀 수 없습니다", "error": "서버 오류", "invalid_args": "잘못된 요청"}
        for reason, word in cases.items():
            with self.subTest(reason=reason):
                server = FakeOptinServer(get_resp=ok(True, "admin_all"), set_resp=fail(reason))
                app = self.make_app(make_optin(server))
                self.start()
                self.click()
                self.wait()
                v = self.view()
                self.assertEqual((v["checked"], v["status"]), (True, "사용 중(관리자 전체 적용)"))
                self.assertIn(word, v["notice"])
                self.assertTrue(v["visible"])
                self.flow.destroy()
        # 연결 실패도 되돌림
        server = FakeOptinServer(get_resp=ok(False, "none"), set_resp=register.ConceptToolError("timeout"))
        self.make_app(make_optin(server))
        self.start()
        self.click()
        self.wait()
        self.assertFalse(self.view()["checked"])
        self.assertIn("연결하지 못해 변경하지 못했습니다", self.view()["notice"])

    def test_not_personal_or_not_configured_no_call(self):
        server = FakeOptinServer()
        self.make_app(make_optin(server), personal=False, shared=True)
        self.start()
        self.assertFalse(self.view()["visible"])
        self.assertEqual(server.calls, [])
        server2 = FakeOptinServer()
        self.flow.destroy()
        self.make_app(make_optin(server2, configured=False))
        self.start()
        self.assertFalse(self.view()["visible"])
        self.assertEqual(server2.calls, [])

    def test_get_forbidden_hides(self):
        server = FakeOptinServer(get_resp=fail("forbidden"))
        self.make_app(make_optin(server))
        self.start()
        self.assertFalse(self.view()["visible"])

    def test_no_polling_and_selection_change(self):
        clock = Clock()
        server = FakeOptinServer(get_resp=ok(True, "user"))
        app = self.make_app(make_optin(server, clock=clock))
        app._key_states = {"공용": (gui.KEY_OK, ""), "개인": (gui.KEY_OK, "")}
        self.start()
        self.assertEqual(server.actions(), ["get"])
        # 등록 시작·공용 저장소 체크 변경·다시 그리기 - 조회 없음
        for _ in range(3):
            app._refresh_server_concept_status()
            self.wait()
        app.shared_store_var.set(True)
        app._on_store_checked("공용")
        self.wait()
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.02)
        self.assertEqual(server.actions(), ["get"])
        # 개인 저장소 해제 -> 숨김(호출 없음), 1분 안에 다시 체크 -> 보관 값
        app.personal_store_var.set(False)
        app._on_store_checked("개인")
        self.wait()
        self.assertFalse(self.view()["visible"])
        app.personal_store_var.set(True)
        app._on_store_checked("개인")
        self.wait()
        self.assertTrue(self.view()["visible"])
        self.assertEqual(server.actions(), ["get"])
        # 1분 지난 뒤 다시 체크 -> get 한 번
        app.personal_store_var.set(False)
        app._on_store_checked("개인")
        clock.t += co.RECHECK_SECONDS + 1
        app.personal_store_var.set(True)
        app._on_store_checked("개인")
        self.wait()
        self.assertEqual(server.actions(), ["get", "get"])
        # 남아 있는 예약 작업 없음(폴링 타이머 없음)
        self.root.update()
        self.assertEqual(self.root.tk.call("after", "info"), "")

    def test_ui_not_blocked_and_duplicate_click_prevented(self):
        gate = threading.Event()
        server = FakeOptinServer(get_resp=ok(False, "none"))
        self.make_app(make_optin(server))
        self.start()
        server.block = gate
        t0 = time.monotonic()
        self.click()
        self.assertLess(time.monotonic() - t0, 0.5)  # 서버가 응답하지 않아도 바로 돌아옴
        v = self.view()
        self.assertEqual((v["status"], v["state"], v["checked"]), ("변경 중…", "disabled", True))
        # 진행 중 클릭(비활성 위젯 invoke·직접 호출 모두) - 더 보내지 않음
        self.click()
        self.app.concept_optin_var.set(False)
        self.app._on_concept_optin_toggled()
        self.assertTrue(self.view()["checked"])  # 진행 중에는 보낸 값 그대로 보임
        gate.set()
        self.wait()
        self.assertEqual(server.actions(), ["get", "set"])
        self.assertEqual(self.view()["status"], "사용 중(내 선택)")

    def test_get_blocking_ui_not_blocked(self):
        gate = threading.Event()
        server = FakeOptinServer(get_resp=ok(True, "user"), block=gate)
        self.make_app(make_optin(server))
        t0 = time.monotonic()
        self.app._refresh_server_concept_status()
        self.assertLess(time.monotonic() - t0, 0.5)
        v = self.view()
        self.assertEqual((v["status"], v["state"]), ("확인 중…", "disabled"))
        self.click()  # 확인 중에는 보내지 않음
        gate.set()
        self.wait()
        self.assertEqual(server.actions(), ["get"])

    def test_no_secrets_and_tooltip_explains_difference(self):
        server = FakeOptinServer(get_resp=ok(True, "user"),
                                 set_resp=register.ConceptToolError("network", f"refused {FAKE_URL} personal_siy"))
        with mock.patch.object(register, "MCP_URL", FAKE_URL):
            app = self.make_app(make_optin(server))
            self.start()
            self.click()
            self.wait()
        tip = app.concept_optin_widgets["tooltips"][0].text
        for word in ("온톨로지 사용", "이 PC", "별개", "관리자 지정", "새로 등록하는 문서부터"):
            self.assertIn(word, tip)
        all_text = "\n".join(_texts(app.concept_optin_widgets["bar"])) + tip + "\n".join(app.logs)
        for secret in (FAKE_URL_KEY, "key=", "gw.test.invalid", "personal_siy", "refused"):
            self.assertNotIn(secret, all_text)

    def test_server_text_never_shown(self):
        evil = "\x1b[31mEVIL\r\nreason"
        server = FakeOptinServer(get_resp=ok(True, "user"),
                                 set_resp={"ok": False, "reason": evil, "retry_after": "x", "message": evil})
        app = self.make_app(make_optin(server))
        self.start()
        self.click()
        self.wait()
        all_text = "\n".join(_texts(app.concept_optin_widgets["bar"])) + "\n".join(app.logs)
        self.assertNotIn("EVIL", all_text)
        self.assertIn("서버 오류", self.view()["notice"])
        self.assertTrue(self.view()["checked"])

    def test_off_feature_does_not_import(self):
        with mock.patch.dict(sys.modules):
            sys.modules.pop("concept_sync", None)
            sys.modules.pop("concept_extract", None)
            server = FakeOptinServer(get_resp=ok(False, "none"))
            status = cst.ServerConceptStatus(call_fn=self.status_server, configured_fn=lambda s: True)
            self.make_app(make_optin(server), status=status)
            self.start()
            self.click()
            self.wait()
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)
        self.assertEqual(self.view()["status"], "사용 중(내 선택)")

    def test_methods_safe_without_widgets(self):
        app = gui.App.__new__(gui.App)
        app.root = mock.Mock()
        app._refresh_concept_optin()
        app._render_concept_optin()
        app.root.after.assert_not_called()

    def test_status_invalidate_drops_both_caches(self):
        manager = mock.Mock()
        status = cst.ServerConceptStatus(call_fn=self.status_server, configured_fn=lambda s: True,
                                         manager_fn=lambda: manager, now_fn=Clock())
        manager.cache.peek.return_value = None
        manager.limiter.acquire.return_value = True
        status.get("mine")
        self.assertFalse(status.needs_fetch("mine"))
        status.invalidate("mine")
        self.assertTrue(status.needs_fetch("mine"))
        manager.cache.invalidate.assert_called_once_with("mine")


class HelpAndVersionTests(unittest.TestCase):
    def test_version_and_docs(self):
        self.assertIn("4.9.0", [v for v, _s in gui.VERSION_HISTORY])
        source = Path(gui.__file__).read_text(encoding="utf-8")
        self.assertIn("내 개인 저장소에 개념 기능 사용 (4.9.0)", source)  # 프로그램 사용 방법
        self.assertIn("내 개인 저장소에 개념 기능 사용' 체크(4.9.0", source)  # 이미지 처리 모델 연결 방법(온톨로지 사용 절)
        root = Path(gui.__file__).resolve().parent
        self.assertIn("## 4.9.0", (root / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertIn("concept_optin.py", (root / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
