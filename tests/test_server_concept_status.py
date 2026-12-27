"""4.8.4 - 메인 화면 '서버 개념 기능(온톨로지)' 줄(concept_status.py + gui).

- enabled true/false/구버전("Unknown tool")/호출 실패/api 불일치 -> 사용 중/사용 안 함/확인 불가, 주소 없음 -> 호출 없이 '서버 설정 필요'
- 캐시 재사용(30분, 실패 5분), concept_sync 관리자 캐시 공유(조회 수가 늘지 않음), 호출 한도에 걸리면 조회 안 함
- 저장소 체크 변경·등록 시작·프로그램 시작 때 갱신, UI 스레드 비차단(조회 중에도 바로 돌아옴)
- 줄·툴팁·로그에 키·주소·개념 이름이 없음, 온톨로지 사용이 꺼져 있어도 concept_sync·concept_extract를 import하지 않음

가짜 서버(대역 함수)만 사용 - 실제 게이트웨이·config.json·개인키에 접근하지 않는다.
실행: 저장소 루트에서 python -m unittest discover -s tests
"""
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_concept_tab_and_main_status import _GuiBase  # noqa: E402
from test_gui_connect_and_usage import _texts  # noqa: E402
import concept_guard  # noqa: E402
import concept_status as cst  # noqa: E402
import concept_sync as cs  # noqa: E402
import ui_theme  # noqa: E402

FAKE_URL_KEY = "sk-FAKE-status-key-0123456789"
CONCEPT_NAME = "비밀개념이름"


def vocab(enabled=True, api=1):
    return {"api": api, "enabled": enabled, "rev": 3, "concept_count": 1,
            "concepts": [{"name": CONCEPT_NAME, "aliases": []}]}


class FakeServer:
    """저장소별 응답(dict 또는 예외)을 돌려주는 가짜 게이트웨이. 호출 기록·timeout을 남긴다."""

    def __init__(self, responses=None, block: threading.Event | None = None):
        self.responses = dict(responses or {})
        self.calls = []
        self.block = block
        self.lock = threading.Lock()

    def __call__(self, store, tool, args, timeout):
        with self.lock:
            self.calls.append((store, tool, dict(args), timeout))
        if self.block is not None:
            self.block.wait(10)
        resp = self.responses.get(store, vocab(True))
        if isinstance(resp, BaseException):
            raise resp
        return resp


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_status(server, clock=None, configured=("mine", "shared", "proposal"), manager=None):
    return cst.ServerConceptStatus(call_fn=server, now_fn=clock or Clock(),
                                   configured_fn=lambda store: store in configured,
                                   manager_fn=lambda: manager)


# ---------------------------------------------------------------
# concept_status 모듈
# ---------------------------------------------------------------
class StatusModuleTests(unittest.TestCase):
    def setUp(self):
        concept_guard.install(self)

    def test_enabled_true_false_and_failures(self):
        server = FakeServer({
            "mine": vocab(True),
            "shared": vocab(False),
            "proposal": register.ConceptToolError("unknown_tool", f"Unknown tool key={FAKE_URL_KEY}"),
        })
        status = make_status(server)
        self.assertEqual(status.get("mine"), cst.S_ON)
        self.assertEqual(status.get("shared"), cst.S_OFF)
        self.assertEqual(status.get("proposal"), cst.S_UNKNOWN)  # 구버전 서버
        for exc in (register.ConceptToolError("network", "conn refused"), register.ConceptToolError("timeout"),
                    register.ConceptToolError("bad_response"), RuntimeError("boom"), OSError("x")):
            st = make_status(FakeServer({"mine": exc}))
            self.assertEqual(st.get("mine"), cst.S_UNKNOWN, exc)
        for bad in (vocab(True, api=2), vocab(True, api=True), None, [], {"api": 1}, {"api": 1, "enabled": "true"},
                    {"api": 1, "enabled": 1}):
            st = make_status(FakeServer({"mine": bad}))
            self.assertEqual(st.get("mine"), cst.S_UNKNOWN, bad)
        # 개인 저장소 store 값은 mine, 인자는 store 하나뿐, 짧은 시간 제한
        self.assertEqual(server.calls[0][:3], ("mine", cst.VOCAB_TOOL, {"store": "mine"}))
        self.assertEqual(server.calls[0][3], cst.CALL_TIMEOUT)
        self.assertLessEqual(cst.CALL_TIMEOUT, 15)

    def test_not_configured_makes_no_call(self):
        server = FakeServer()
        status = make_status(server, configured=())
        self.assertEqual(status.get("mine"), cst.S_NOT_CONFIGURED)
        self.assertEqual(status.peek("mine"), cst.S_NOT_CONFIGURED)
        self.assertFalse(status.needs_fetch("mine"))
        self.assertEqual(status.refresh(["mine", "shared", "proposal", "bogus"]),
                         {"mine": cst.S_NOT_CONFIGURED, "shared": cst.S_NOT_CONFIGURED,
                          "proposal": cst.S_NOT_CONFIGURED})
        self.assertEqual(server.calls, [])

    def test_default_configured_uses_register_urls(self):
        with mock.patch.object(register, "MCP_URL", ""), \
                mock.patch.object(register, "MCP_URL_SHARED", "https://example.com/mcp?key=REPLACE_ME"), \
                mock.patch.object(register, "MCP_URL_PROPOSAL", f"https://gw.test.invalid/mcp?key={FAKE_URL_KEY}"):
            status = cst.ServerConceptStatus(call_fn=FakeServer(), manager_fn=lambda: None)
            self.assertFalse(status.configured("mine"))
            self.assertFalse(status.configured("shared"))
            self.assertTrue(status.configured("proposal"))

    def test_default_call_passes_short_timeout(self):
        seen = []

        def fake_call(store, tool, args, timeout=60):
            seen.append((store, tool, args, timeout))
            return vocab(False)

        with mock.patch.object(register, "call_concept_tool", fake_call):
            status = cst.ServerConceptStatus(configured_fn=lambda s: True, manager_fn=lambda: None)
            self.assertEqual(status.get("shared"), cst.S_OFF)
        self.assertEqual(seen, [("shared", cst.VOCAB_TOOL, {"store": "shared"}, cst.CALL_TIMEOUT)])

    def test_cache_reuse_30min_and_failure_5min(self):
        clock = Clock()
        server = FakeServer({"mine": vocab(True), "shared": register.ConceptToolError("network")})
        status = make_status(server, clock)
        status.get("mine")
        status.get("shared")
        self.assertEqual(len(server.calls), 2)
        clock.t += 4 * 60
        status.refresh(["mine", "shared"])
        self.assertEqual(len(server.calls), 2)  # 둘 다 보관 중
        clock.t += 2 * 60  # 6분: 실패만 다시
        self.assertTrue(status.needs_fetch("shared"))
        self.assertFalse(status.needs_fetch("mine"))
        status.refresh(["mine", "shared"])
        self.assertEqual([c[0] for c in server.calls], ["mine", "shared", "shared"])
        clock.t += 25 * 60  # 처음부터 31분: 정상도 다시
        status.refresh(["mine"])
        self.assertEqual([c[0] for c in server.calls], ["mine", "shared", "shared", "mine"])
        # 구버전 응답은 30분 보관(concept_sync와 같음)
        old = make_status(FakeServer({"mine": register.ConceptToolError("unknown_tool")}), clock)
        old.get("mine")
        clock.t += 10 * 60
        self.assertFalse(old.needs_fetch("mine"))
        # 보관 값만 남기고 개념 목록은 보관하지 않는다
        self.assertNotIn(CONCEPT_NAME, repr(status._items))

    def test_store_key_change_drops_own_cache(self):
        fp = {"mine": "aaaaaaaaaaaa"}
        server = FakeServer({"mine": vocab(True)})
        status = cst.ServerConceptStatus(call_fn=server, now_fn=Clock(), configured_fn=lambda s: True,
                                         manager_fn=lambda: None, url_fp_fn=lambda s: fp[s])
        status.get("mine")
        status.get("mine")
        self.assertEqual(len(server.calls), 1)
        fp["mine"] = "bbbbbbbbbbbb"  # 저장소 주소·키를 바꿈
        self.assertIsNone(status.peek("mine"))
        status.get("mine")
        self.assertEqual(len(server.calls), 2)
        # 기본 지문에는 키 값이 들어가지 않는다
        with mock.patch.object(register, "MCP_URL", f"https://gw.test.invalid/mcp?key={FAKE_URL_KEY}"):
            default_fp = cst._default_url_fp("mine")
        self.assertRegex(default_fp, r"^[0-9a-f]{12}$")
        self.assertNotIn(FAKE_URL_KEY, default_fp)

    def test_reuses_manager_cache_without_extra_call(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = Clock()
        sync_calls = []

        def sync_call(store, tool, args):
            sync_calls.append(store)
            return vocab(False) if store == "shared" else vocab(True)

        manager = cs.ConceptSync(Path(tmp.name) / cs.QUEUE_FILE_NAME, call_fn=sync_call, now_fn=clock,
                                 url_fp_fn=lambda s: "")
        manager.cache = cs.VocabCache(sync_call, clock)  # 호출 한도·켜짐 확인 없이(시험용)
        manager.cache.get("mine")
        manager.cache.get("shared")
        server = FakeServer()
        status = make_status(server, clock, manager=manager)
        self.assertEqual(status.refresh(["mine", "shared"]), {"mine": cst.S_ON, "shared": cst.S_OFF})
        self.assertEqual(server.calls, [])  # 관리자 캐시를 그대로 씀
        # 관리자 캐시가 없는 저장소는 조회하고, 그 결과를 관리자 캐시에도 넣는다(분류 때 다시 받지 않음)
        status.get("proposal")
        self.assertEqual([c[0] for c in server.calls], ["proposal"])
        info = manager.cache.peek("proposal")
        self.assertIsNotNone(info)
        self.assertEqual(info.state, cs.V_OK)
        manager.cache.get("proposal")
        self.assertEqual(sync_calls, ["mine", "shared"])  # 관리자는 proposal을 다시 묻지 않음
        # 관리자 캐시가 만료되면(30분) 다시 묻는다 - 한 번만
        clock.t += 31 * 60
        status.get("mine")
        status.get("mine")
        self.assertEqual([c[0] for c in server.calls], ["proposal", "mine"])
        # 관리자 상태 매핑: 서버 꺼짐 -> 사용 안 함, 구버전·실패·불일치 -> 확인 불가
        for vstate, expected in ((cs.V_DISABLED, cst.S_OFF), (cs.V_OLD_SERVER, cst.S_UNKNOWN),
                                 (cs.V_FAILED, cst.S_UNKNOWN), (cs.V_API_MISMATCH, cst.S_UNKNOWN),
                                 (cs.V_OK, cst.S_ON)):
            manager.cache.put(cs.VocabInfo("shared", vstate, clock.t + 1))
            self.assertEqual(status.peek("shared"), expected, vstate)

    def test_vocab_cache_put_does_not_overwrite_newer(self):
        cache = cs.VocabCache(lambda *a: vocab(True), Clock())
        cache.put(cs.VocabInfo("mine", cs.V_OK, 200.0))
        cache.put(cs.VocabInfo("mine", cs.V_DISABLED, 100.0))  # 더 오래된 값은 무시
        self.assertEqual(cache.peek("mine").state, cs.V_OK)
        cache.put(cs.VocabInfo("bogus", cs.V_OK, 300.0))
        cache.put("not-info")
        self.assertIsNone(cache.peek("bogus"))

    def test_rate_limited_manager_skips_call(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        manager = cs.ConceptSync(Path(tmp.name) / cs.QUEUE_FILE_NAME, call_fn=lambda *a: vocab(True),
                                 url_fp_fn=lambda s: "")
        manager.limiter.block("mine", 600)
        server = FakeServer()
        status = make_status(server, manager=manager)
        start = time.monotonic()
        self.assertEqual(status.get("mine"), cst.S_UNKNOWN)
        self.assertLess(time.monotonic() - start, 1.0)  # 기다리지 않음
        self.assertEqual(server.calls, [])
        self.assertTrue(status.needs_fetch("mine"))  # 보관하지 않음 - 다음 기회에 다시
        # 한도 안이면 한 번으로 센다
        status2 = make_status(server, manager=manager)
        status2.get("shared")
        self.assertEqual(len(manager.limiter._calls.get("shared", [])), 1)

    def test_module_does_not_import_sync_modules(self):
        text = (Path(cst.__file__)).read_text(encoding="utf-8")
        for name in ("import concept_sync", "import concept_extract", "import vision_models",
                     "from concept_sync", "from concept_extract"):
            self.assertNotIn(name, text)
        with mock.patch.dict(sys.modules):
            sys.modules.pop("concept_sync", None)
            sys.modules.pop("concept_extract", None)
            status = cst.ServerConceptStatus(call_fn=FakeServer(), configured_fn=lambda s: True)  # 기본 manager_fn
            self.assertEqual(status.get("mine"), cst.S_ON)
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)

    def test_no_logging(self):
        server = FakeServer({"mine": register.ConceptToolError("network", f"key={FAKE_URL_KEY}")})
        with self.assertNoLogs(level="DEBUG"):
            make_status(server).get("mine")


# ---------------------------------------------------------------
# gui - 줄 표시·갱신 시점·UI 스레드 비차단
# ---------------------------------------------------------------
class _BarBase(unittest.TestCase):
    def setUp(self):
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

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        self.root.destroy()

    def make_app(self, status, personal=True, shared=False, proposal=False):
        self.patches.append(mock.patch.object(cst, "_STATUS", status))
        self.patches[-1].start()
        app = gui.App.__new__(gui.App)
        app.root = self.root
        app.logs = []
        app.log = app.logs.append
        app.personal_store_var = tk.BooleanVar(self.root, value=personal)
        app.shared_store_var = tk.BooleanVar(self.root, value=shared)
        app.proposal_store_var = tk.BooleanVar(self.root, value=proposal)
        flow = ui_theme.FlowFrame(self.root)
        flow.pack(fill="x")
        app._build_server_concept_bar(flow)
        self.root.update_idletasks()
        self.app = app
        return app

    def visible(self):
        w = self.app.server_concept_widgets
        items = {store: (lb.cget("text"), lb.cget("fg")) for store, lb in w["stores"].items() if lb.winfo_manager()}
        notice = w["notice"].cget("text") if w["notice"].winfo_manager() else ""
        return items, notice

    def wait_worker(self, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if not self.app._server_concept_run_state()["running"]:
                return
            time.sleep(0.01)
        self.fail("상태 조회 작업이 끝나지 않음")


class BarTests(_BarBase):
    def test_states_colors_and_notice(self):
        server = FakeServer({"mine": vocab(True), "shared": vocab(False),
                             "proposal": register.ConceptToolError("unknown_tool")})
        app = self.make_app(make_status(server), personal=True, shared=True, proposal=True)
        app._refresh_server_concept_status()
        self.wait_worker()
        items, notice = self.visible()
        self.assertEqual(items["mine"], ("✓ 사용 중(개인)", ui_theme.SUCCESS))
        self.assertEqual(items["shared"], ("– 사용 안 함(공용)", ui_theme.SUBTEXT))
        self.assertEqual(items["proposal"], ("? 확인 불가(전략기획실)", ui_theme.WARNING))
        self.assertEqual(notice, "공용: " + gui.App.SERVER_CONCEPT_OFF_SHORT)
        self.assertIn(gui.App.SERVER_CONCEPT_OFF_NOTICE, app.server_concept_widgets["tooltips"][0].text)  # 전체 설명은 툴팁
        self.assertEqual(app.server_concept_widgets["prefix"].cget("text"), "서버 개념 기능(온톨로지):")
        # 저장소 하나만이면 안내 문구 그대로
        app.shared_store_var.set(True)
        app.personal_store_var.set(False)
        app.proposal_store_var.set(False)
        app._render_server_concept_status()
        items, notice = self.visible()
        self.assertEqual(list(items), ["shared"])
        self.assertEqual(notice, gui.App.SERVER_CONCEPT_OFF_SHORT)
        # 사용 중만이면 안내 줄 숨김
        app.shared_store_var.set(False)
        app.personal_store_var.set(True)
        app._render_server_concept_status()
        self.assertEqual(self.visible(), ({"mine": ("✓ 사용 중(개인)", ui_theme.SUCCESS)}, ""))

    def test_tooltip_explains_difference_and_has_no_secrets(self):
        server = FakeServer({"mine": vocab(False),
                             "shared": register.ConceptToolError("network", f"https://gw/mcp?key={FAKE_URL_KEY}")})
        with mock.patch.object(register, "MCP_URL", f"https://gw.test.invalid/mcp?key={FAKE_URL_KEY}"):
            app = self.make_app(make_status(server), personal=True, shared=True)
            app._refresh_server_concept_status()
            self.wait_worker()
        tip = app.server_concept_widgets["tooltips"][0].text
        for word in ("서버 개념 기능(온톨로지)", "온톨로지 사용", "이 PC", "두 가지가 모두", "30분"):
            self.assertIn(word, tip)
        all_text = "\n".join(_texts(app.server_concept_widgets["bar"])) + tip + "\n".join(app.logs)
        for secret in (FAKE_URL_KEY, "key=", "gw.test.invalid", CONCEPT_NAME):
            self.assertNotIn(secret, all_text)
        self.assertEqual(app.logs, [])  # 상태 조회는 진행 로그에 아무것도 쓰지 않음

    def test_no_store_and_not_configured(self):
        server = FakeServer()
        app = self.make_app(make_status(server, configured=("shared",)), personal=False)
        app._refresh_server_concept_status()
        items, _notice = self.visible()
        self.assertEqual(items, {})
        self.assertTrue(app.server_concept_widgets["idle"].winfo_manager())
        app.personal_store_var.set(True)
        app._refresh_server_concept_status()
        items, _ = self.visible()
        self.assertEqual(items, {"mine": ("– 서버 설정 필요(개인)", ui_theme.SUBTEXT)})
        self.assertFalse(app._server_concept_run_state()["running"])  # 조회 작업 자체가 없음
        self.assertEqual(server.calls, [])

    def test_ui_thread_not_blocked_and_single_worker(self):
        gate = threading.Event()
        server = FakeServer({"mine": vocab(True)}, block=gate)
        app = self.make_app(make_status(server))
        started = threading.active_count()
        t0 = time.monotonic()
        app._refresh_server_concept_status()
        self.assertLess(time.monotonic() - t0, 0.5)  # 서버가 응답하지 않아도 바로 돌아옴
        items, _ = self.visible()
        self.assertEqual(items["mine"][0], "… 확인 중…(개인)")
        # 조회 중에 다시 불러도 작업 스레드를 더 만들지 않고, 끝난 뒤 한 번 더 확인(보관 값이 있어 추가 호출 없음)
        app._refresh_server_concept_status()
        app._refresh_server_concept_status()
        self.assertLessEqual(threading.active_count(), started + 1)
        self.assertTrue(app._server_concept_run_state()["rerun"])
        gate.set()
        self.wait_worker()
        items, _ = self.visible()
        self.assertEqual(items["mine"], ("✓ 사용 중(개인)", ui_theme.SUCCESS))
        self.assertEqual(len(server.calls), 1)

    def test_store_switch_refreshes(self):
        server = FakeServer({"mine": vocab(True), "shared": vocab(False)})
        app = self.make_app(make_status(server))
        app._key_states = {"공용": (gui.KEY_OK, ""), "개인": (gui.KEY_OK, "")}
        app._refresh_server_concept_status()
        self.wait_worker()
        self.assertEqual([c[0] for c in server.calls], ["mine"])
        app.shared_store_var.set(True)
        app._on_store_checked("공용")  # 체크박스 command
        self.wait_worker()
        self.assertEqual([c[0] for c in server.calls], ["mine", "shared"])  # 개인은 보관 값 재사용
        items, notice = self.visible()
        self.assertEqual(set(items), {"mine", "shared"})
        self.assertTrue(notice)
        app.shared_store_var.set(False)
        app._on_store_checked("공용")  # 체크 해제도 갱신(조회 없음)
        self.wait_worker()
        items, notice = self.visible()
        self.assertEqual(set(items), {"mine"})
        self.assertEqual(notice, "")
        self.assertEqual(len(server.calls), 2)

    def test_store_unchecked_for_missing_key_refreshes(self):
        server = FakeServer()
        app = self.make_app(make_status(server, configured=()))
        app._key_states = {"공용": (gui.KEY_NOT_SET, "미설정")}
        app.shared_store_var.set(True)
        with mock.patch.object(gui.messagebox, "showwarning"):
            app._on_store_checked("공용")
        items, _ = self.visible()
        self.assertEqual(set(items), {"mine"})

    def test_registration_start_refreshes_once(self):
        server = FakeServer({"mine": vocab(True)})
        clock = Clock()
        app = self.make_app(make_status(server, clock))
        app.stop_registration_button = mock.Mock()
        app._clear_retry_state = mock.Mock()
        app._new_upload_stop_event()
        self.wait_worker()
        app._new_upload_stop_event()  # 30분 안 - 보관 값 재사용
        self.wait_worker()
        self.assertEqual(len(server.calls), 1)
        clock.t += 31 * 60
        app._new_upload_stop_event()
        self.wait_worker()
        self.assertEqual(len(server.calls), 2)

    def test_sync_refresh_redraws_without_network(self):
        server = FakeServer()
        app = self.make_app(make_status(server, configured=()))
        with mock.patch.object(gui.App, "_refresh_server_concept_status") as refresh:
            app._refresh_concept_box_if_open()  # concept_sync의 host.refresh 경로
        refresh.assert_not_called()
        self.assertEqual(server.calls, [])

    def test_off_feature_still_shows_and_does_not_import(self):
        server = FakeServer({"mine": vocab(True)})
        with mock.patch.dict(sys.modules):
            sys.modules.pop("concept_sync", None)
            sys.modules.pop("concept_extract", None)
            status = cst.ServerConceptStatus(call_fn=server, configured_fn=lambda s: True)
            app = self.make_app(status)
            app._refresh_server_concept_status()
            self.wait_worker()
            self.assertNotIn("concept_sync", sys.modules)
            self.assertNotIn("concept_extract", sys.modules)
        items, _ = self.visible()
        self.assertEqual(items["mine"], ("✓ 사용 중(개인)", ui_theme.SUCCESS))

    def test_methods_safe_without_widgets(self):
        app = gui.App.__new__(gui.App)
        app.root = mock.Mock()
        app._refresh_server_concept_status()
        app._render_server_concept_status()
        app.root.after.assert_not_called()


class FullAppStartupTests(_GuiBase):
    """프로그램 시작: 줄이 온톨로지 사용 줄 바로 아래에 있고, 주소가 없으면 조회 없이 '서버 설정 필요'."""

    def test_startup_line_without_server_config(self):
        status = cst.ServerConceptStatus(call_fn=FakeServer(), manager_fn=lambda: None)
        with mock.patch.object(register, "MCP_URL_PROPOSAL", ""), mock.patch.object(cst, "_STATUS", status), \
                mock.patch.object(gui.App, "_refresh_server_concept_status", autospec=True,
                                  side_effect=gui.App._refresh_server_concept_status) as refresh:
            app = self.make_app()
        self.assertGreaterEqual(refresh.call_count, 1)  # 시작 때 한 번
        w = app.server_concept_widgets
        stores = {s: lb.cget("text") for s, lb in w["stores"].items() if lb.winfo_manager()}
        self.assertEqual(stores, {"mine": "– 서버 설정 필요(개인)"})
        # 온톨로지 사용 바로 다음에 놓임
        shown = app.status_flow.visible_widgets()
        self.assertEqual(shown.index(w["bar"]), shown.index(app.concept_main_label) + 1)
        self.assertEqual(app.concept_main_label.cget("text"), "온톨로지 사용: – 사용 안 함")


if __name__ == "__main__":
    unittest.main()
