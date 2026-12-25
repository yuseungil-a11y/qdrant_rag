"""4.4.0 - 저장소 이름 표시, "내 개인 저장소" 검색 화면, 설정의 모델 설치 확인.

실제 서버·config.json 없음: MCP 세션과 모델 확인은 가짜, 파일 위치 보기는 subprocess/셸 호출을 가짜로 막는다.
Tk 화면을 만들 수 없는 환경이면 화면 시험은 건너뛴다.
"""
import asyncio
import contextlib
import json
import sys
import tempfile
import tkinter as tk
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_gui_connect_and_usage import _NoThread, _walk  # noqa: E402

import my_storage  # noqa: E402
import ui_theme  # noqa: E402
import vision_models as vm  # noqa: E402

FAKE_URL = "https://rag.fake-host.test/mcp?key=Zz9FakeSecretForTest"


class PureTest(unittest.TestCase):
    def test_safe_local_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "보고서 1,2.txt"
            real.write_text("x", encoding="utf-8")
            self.assertEqual(my_storage.safe_local_source(str(real)), str(real))
            self.assertIsNone(my_storage.safe_local_source(str(tmp)))  # 폴더
            self.assertIsNone(my_storage.safe_local_source(str(real) + ".none"))
        for bad in (None, 3, "", "relative.txt", "..\\a.txt", "\\\\server\\share\\a.txt", "//server/share/a.txt",
                    "\\\\?\\C:\\a.txt", "C:a.txt", "C:\\a.txt:stream", "C:\\a\x00b", "텍스트 제목"):
            with mock.patch.object(my_storage.os.path, "isfile", return_value=True):
                self.assertIsNone(my_storage.safe_local_source(bad, "win32"), repr(bad))
        with mock.patch.object(my_storage.os.path, "isfile", return_value=True):
            self.assertIsNotNone(my_storage.safe_local_source("/Users/a/b.pdf", "darwin"))
            for bad in ("b.pdf", "~/b.pdf", "-R", "//host/b.pdf"):
                self.assertIsNone(my_storage.safe_local_source(bad, "darwin"), bad)

    def test_reveal_never_opens_the_file(self):
        with mock.patch.object(my_storage.os.path, "isfile", return_value=True), \
                mock.patch.object(my_storage.subprocess, "Popen") as popen:
            self.assertTrue(my_storage.reveal_file("/Users/a/$(x).sh", "darwin"))
            args, kwargs = popen.call_args
            self.assertEqual(args[0][:2], ["open", "-R"])
            self.assertFalse(kwargs.get("shell"))
            self.assertTrue(my_storage.reveal_file("/home/a/b.sh", "linux"))
            self.assertEqual(popen.call_args.args[0][0], "xdg-open")
            self.assertNotIn("b.sh", popen.call_args.args[0][1])  # 폴더만
        with mock.patch.object(my_storage, "_select_in_explorer", return_value=True) as select:
            self.assertFalse(my_storage.reveal_file("\\\\server\\share\\a.exe", "win32"))
            select.assert_not_called()

    def test_rows_and_copy(self):
        meta = {"source": "C:\\docs\\a.pdf", "project_code": "26-PRJ-0045", "doc_date": "2026-01-02",
                "chunk_index": 0}
        self.assertEqual(my_storage.result_row(meta), ("a.pdf", "26-PRJ-0045", "2026-01-02", "0"))
        image = {"source": "/x/b.pptx", "type": "image", "page": 3, "registered_at": "2026-03-04T10:00:00+09:00"}
        self.assertEqual(my_storage.result_row(image), ("b.pptx", "", "2026-03-04", "[이미지] p3"))
        entry = {"content": "본문", "metadata": meta}
        self.assertEqual(my_storage.copy_text(entry), "본문\n\n출처: C:\\docs\\a.pdf (청크 0)")
        self.assertTrue(my_storage.preview_text({"content": "c", "metadata": image}).startswith("[이미지]"))


class _FakeSession:
    calls: list = []
    result = None

    def __init__(self, *a):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def initialize(self):
        pass

    async def call_tool(self, name, args):
        _FakeSession.calls.append((name, args))
        return _FakeSession.result


@contextlib.asynccontextmanager
async def _fake_stream(url):
    yield (None, None)


def _result(data, error=False):
    return SimpleNamespace(isError=error, is_error=error, structuredContent=data, structured_content=data,
                           content=[SimpleNamespace(text=json.dumps(data, ensure_ascii=False))])


class GatewayCallTest(unittest.TestCase):
    def setUp(self):
        _FakeSession.calls = []
        self.patches = [mock.patch.object(register, "ClientSession", _FakeSession),
                        mock.patch.object(register, "streamablehttp_client", _fake_stream),
                        mock.patch.object(register, "MCP_URL", FAKE_URL)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_search_passes_project_code_and_keeps_order(self):
        entries = ["Results", '<entry><content>첫째</content><metadata>{"source": "a"}</metadata></entry>',
                   '<entry><content>둘째</content><metadata>{"source": "b"}</metadata></entry>']
        _FakeSession.result = _result({"result": entries})
        found = asyncio.run(register.search_my_storage("없는단어", "26-PRJ-0045"))
        self.assertEqual([e["content"] for e in found], ["첫째", "둘째"])  # 키워드로 거르지 않고 순서 유지
        self.assertEqual(_FakeSession.calls, [("qdrant_find_mine", {"query": "없는단어",
                                                                    "project_code": "26-PRJ-0045"})])
        asyncio.run(register.search_my_storage("q"))
        self.assertEqual(_FakeSession.calls[-1][1], {"query": "q"})

    def test_search_error_is_masked(self):
        _FakeSession.result = _result(f"boom {FAKE_URL}", error=True)
        with self.assertRaises(RuntimeError) as cm:
            asyncio.run(register.search_my_storage("q"))
        self.assertNotIn("Zz9FakeSecretForTest", str(cm.exception))

    def test_project_codes(self):
        _FakeSession.result = _result({"projects": [{"project_code": "A-1"}, {"project_code": None},
                                                    {"project_code": "B-2"}]})
        self.assertEqual(asyncio.run(register.list_my_project_codes()), ["A-1", "B-2"])
        self.assertEqual(_FakeSession.calls, [("qdrant_list_projects", {"store": "mine"})])


class MarkTest(unittest.TestCase):
    def status(self, running=True, state=vm.STATE_INSTALLED, models=(), message=""):
        return vm.ServerStatus("ollama", running, "m", state, list(models), message)

    def test_marks(self):
        self.assertEqual(vm.install_mark(self.status())[1], vm.MARK_OK)
        self.assertEqual(vm.install_mark(self.status(state=vm.STATE_MISSING))[0], "✗ 미설치")
        self.assertIn("확인 실패", vm.install_mark(self.status(False, vm.STATE_UNKNOWN))[0])
        self.assertIn("인증", vm.install_mark(self.status(True, vm.STATE_UNKNOWN, message="인증 필요"))[0])

    def test_ollama_tags(self):
        st = self.status(models=["moondream:latest", "gemma3:4b"])
        self.assertEqual(vm.install_mark(st, "moondream")[1], vm.MARK_OK)
        self.assertEqual(vm.install_mark(st, "gemma3:4b")[1], vm.MARK_OK)
        self.assertEqual(vm.install_mark(st, "gemma3")[1], vm.MARK_MISSING)  # gemma3 = gemma3:latest
        hint = vm.install_hint("ollama", "gemma3", st.models)
        self.assertIn("ollama pull gemma3", hint)
        self.assertIn("gemma3:4b", hint)
        self.assertNotIn("ollama pull", vm.install_hint("lmstudio", "x", []))


class GuiCase(unittest.TestCase):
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
            mock.patch.object(register, "MCP_URL", FAKE_URL),
            mock.patch.object(register, "write_config_file", return_value=True),
            mock.patch.dict(register.CONFIG, {}),
        ]
        for p in self.patches:
            p.start()
        self.app = gui.App(self.root)
        self.root.update_idletasks()
        # 여기부터의 작업 스레드 요청은 바로 실행한다(결과 전달은 실제 코드처럼 after로)
        self.jobs: list = []
        self.run_now = True

        def run_in_worker(win, job, on_done):
            self.jobs.append((job, on_done))
            if self.run_now:
                try:
                    result = job()
                except BaseException as e:  # noqa: BLE001
                    result = e
                on_done(result)

        self.app._run_in_worker = run_in_worker

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        self.root.destroy()

    def pump(self, seconds=1.2):
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            time.sleep(0.02)


class StoreNamesTest(GuiCase):
    def test_checked_names_under_icon(self):
        self.app.personal_store_var.set(True)
        self.app.shared_store_var.set(True)
        self.app.proposal_store_var.set(True)
        self.app._transfer_begin_for_status("처리 중")
        view = self.app.transfer_view
        expected = "개인 저장소\n공용 저장소\n전략기획실 자료저장소"
        self.assertEqual("\n".join(view._state["target_lines"]), expected)
        self.assertEqual(self.app.transfer.targets, "개인·공용·전략기획실 저장소")
        self.root.deiconify()
        self.root.geometry("900x900")
        self.root.update()
        for width in (900, 560):
            view.place(x=0, y=0, width=width, height=int(float(view.cget("height"))))
            self.root.update()
            view.redraw()
            item = view.find_withtag("target")[0]
            self.assertEqual(view.itemcget(item, "text"), expected)
            x0, y0, x1, y1 = view.bbox(item)
            self.assertGreaterEqual(x0, 0)
            self.assertLessEqual(x1, view.winfo_width() + 1)
            self.assertLessEqual(y1, view.winfo_height() + 1)
            view.place_forget()
        self.app.transfer_view.stop()

    def test_squeezed_view_keeps_names_inside(self):
        self.app.shared_store_var.set(True)
        self.app.proposal_store_var.set(True)
        self.app._transfer_begin_for_status("처리 중")
        view = self.app.transfer_view
        self.root.deiconify()
        self.root.geometry("900x900")
        self.root.update()
        for height in (ui_theme.px(100), ui_theme.px(88), ui_theme.px(70), ui_theme.px(46), ui_theme.px(36)):
            view.place(x=0, y=0, width=700, height=height)
            self.root.update()
            view.redraw()
            x0, y0, x1, y1 = view.bbox(view.find_withtag("target")[0])
            self.assertGreaterEqual(y0, -1, height)
            self.assertLessEqual(y1, view.winfo_height() + 1, height)
            self.assertLessEqual(x1, view.winfo_width() + 1, height)
            view.place_forget()
        view.stop()

    def test_single_and_non_upload(self):
        self.app.personal_store_var.set(False)
        self.app.shared_store_var.set(True)
        self.app._transfer_begin_for_status("처리 중")
        self.assertEqual(self.app.transfer_view._state["target_lines"], ["공용 저장소"])
        self.app._transfer_begin_for_status("위키 업로드 중")
        self.assertEqual(self.app.transfer_view._state["target_lines"], [])
        self.assertEqual(self.app.transfer_view._state["target"], "위키")
        self.app.transfer_view.stop()


class SearchTabTest(GuiCase):
    def open(self, codes=("A-1",), entries=(), search_error=None):
        async def fake_codes():
            if codes is None:
                raise RuntimeError("no tool")
            return list(codes)

        async def fake_search(query, code=None):
            self.searched.append((query, code))
            if search_error:
                raise RuntimeError(search_error)
            return list(entries)

        self.searched = []
        for p in (mock.patch.object(register, "list_my_project_codes", fake_codes),
                  mock.patch.object(register, "search_my_storage", fake_search)):
            p.start()
            self.patches.append(p)
        self.app.open_my_storage_popup()
        self.root.update_idletasks()
        return self.app.my_storage_widgets

    def test_tabs_and_codes(self):
        w = self.open()
        nb = w["notebook"]
        self.assertEqual([nb.tab(t, "text") for t in nb.tabs()], ["검색", "파일 목록"])
        self.assertEqual(list(w["code_box"].cget("values")), ["전체", "A-1"])

    def test_code_list_failure_leaves_all(self):
        w = self.open(codes=None)
        self.assertEqual(list(w["code_box"].cget("values")), ["전체"])

    def test_search_preview_copy_reveal(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "a.txt"
            real.write_text("x", encoding="utf-8")
            entries = [{"content": "있는 파일", "metadata": {"source": str(real), "chunk_index": 1}},
                       {"content": "없는 파일", "metadata": {"source": "\\\\evil\\share\\x.exe"}}]
            w = self.open(entries=entries)
            w["query"].insert(0, "예산")
            w["code_var"].set("A-1")
            self.assertTrue(w["query"].bind("<Return>"))
            w["search"]()
            self.assertEqual(self.searched, [("예산", "A-1")])
            self.assertEqual(len(w["tree"].get_children()), 2)
            self.assertIn("2건", w["status_var"].get())
            self.root.update()
            self.assertIn("있는 파일", w["preview"].get("1.0", "end"))
            self.assertEqual(str(w["reveal_btn"].cget("state")), "normal")
            w["copy_btn"].invoke()
            self.assertIn("출처: " + str(real), self.root.clipboard_get())
            w["tree"].selection_set(w["tree"].get_children()[1])
            self.root.update()
            self.assertEqual(str(w["reveal_btn"].cget("state")), "disabled")

    def test_zero_and_error(self):
        w = self.open()
        w["query"].insert(0, "x")
        w["search"]()
        self.assertIn("결과가 없습니다", w["status_var"].get())
        self.assertEqual(str(w["copy_btn"].cget("state")), "disabled")

    def test_error_masked(self):
        w = self.open(search_error=f"fail {FAKE_URL}")
        w["query"].insert(0, "x")
        w["search"]()
        self.assertIn("검색 실패", w["status_var"].get())
        self.assertNotIn("Zz9FakeSecretForTest", w["status_var"].get())

    def test_late_result_ignored_and_closed_window(self):
        w = self.open(entries=[{"content": "c", "metadata": {"source": "s"}}])
        self.run_now = False
        w["query"].insert(0, "old")
        w["search"]()
        w["search"]()
        (_j1, old_done), (_j2, new_done) = self.jobs[-2:]
        old_done([{"content": "old", "metadata": {"source": "old"}}])
        self.assertEqual(len(w["tree"].get_children()), 0)
        new_done([])
        self.assertIn("결과가 없습니다", w["status_var"].get())
        w["search"]()
        done = self.jobs[-1][1]
        w["window"].destroy()
        done([{"content": "c", "metadata": {}}])  # 닫힌 창에는 아무것도 하지 않음


class InstallCheckTest(GuiCase):
    def open_settings_keep_config(self):
        self.calls = []

        def fake_check(provider, url, model, api_key=""):
            self.calls.append((provider, url, model, api_key))
            return vm.ServerStatus(provider, True, model, vm.STATE_INSTALLED, [model])

        register.CONFIG["vision_model"] = "vlm"
        register.CONFIG["ocr_provider"] = "tesseract"
        for p in (mock.patch.object(vm, "check_status", fake_check),
                  mock.patch.object(register, "tesseract_status", return_value=(True, "설치됨"))):
            p.start()
            self.patches.append(p)
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_IMAGE)
        self.pump()
        return self.app.image_model_widgets["caption"], self.app.image_model_widgets["ocr"]

    def open_settings(self, models=("moondream:latest",), running=True):
        self.calls = []

        def fake_check(provider, url, model, api_key=""):
            self.calls.append((provider, url, model, api_key))
            if not running:
                return vm.ServerStatus(provider, False, model, vm.STATE_UNKNOWN, message="연결 안 됨")
            state = vm.STATE_INSTALLED if vm.model_in_list(provider, model, list(models)) else vm.STATE_MISSING
            return vm.ServerStatus(provider, True, model, state, list(models))

        register.CONFIG.update({"caption_provider": "ollama", "ollama_url": "http://localhost:11434/api/generate",
                                "vision_model": "moondream", "ocr_provider": "tesseract"})
        for p in (mock.patch.object(vm, "check_status", fake_check),
                  mock.patch.object(register, "TRANSLATE_MODEL", "gemma3:4b"),
                  mock.patch.object(register, "TRANSLATE_CAPTION", True),
                  mock.patch.object(register, "tesseract_status", return_value=(True, "설치됨"))):
            p.start()
            self.patches.append(p)
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_IMAGE)
        self.pump()
        return self.app.image_model_widgets["caption"], self.app.image_model_widgets["ocr"]

    def test_auto_check_marks_and_hint(self):
        cap, ocr = self.open_settings()
        self.assertEqual(cap["mark_label"].cget("text"), "✓ 설치됨")
        self.assertEqual(cap["translate_label"].cget("text"), "번역 모델 gemma3:4b: ✗ 미설치")
        self.assertIn("ollama pull gemma3:4b", cap["install_label"].cget("text"))
        cap["install_copy_btns"][0].invoke()
        self.assertEqual(self.root.clipboard_get(), "ollama pull gemma3:4b")
        self.assertEqual(ocr["mark_label"].cget("text"), "✓ 설치됨")
        self.assertEqual(list(cap["model_box"].cget("values")), ["moondream:latest"])

    def test_typing_is_debounced(self):
        cap, _ocr = self.open_settings()
        self.calls.clear()
        for text in ("l", "ll", "lla", "llava"):
            cap["model_var"].set(text)
        self.pump()
        self.assertEqual([c[2] for c in self.calls], ["llava"])
        self.assertEqual(cap["mark_label"].cget("text"), "✗ 미설치")
        self.assertIn("ollama pull llava", cap["install_label"].cget("text"))

    def test_program_off(self):
        cap, _ocr = self.open_settings(running=False)
        self.assertIn("확인 실패", cap["mark_label"].cget("text"))

    def test_unsaved_external_address_is_not_contacted(self):
        cap, _ocr = self.open_settings()
        cap["provider_var"].set("LM Studio")
        cap["provider_box"].event_generate("<<ComboboxSelected>>")
        self.pump()
        self.calls.clear()
        cap["url_entry"].delete(0, "end")
        cap["url_entry"].insert(0, "http://10.0.0.5:1234/v1")
        cap["model_var"].set("vlm")
        self.pump()
        self.assertEqual(self.calls, [])
        self.assertIn("자동 확인 안 함", cap["mark_label"].cget("text"))
        cap["url_entry"].delete(0, "end")
        cap["url_entry"].insert(0, "http://localhost:1234/v1")
        cap["model_var"].set("vlm2")
        self.pump()
        self.assertEqual(self.calls[-1], ("lmstudio", "http://localhost:1234/v1", "vlm2", ""))

    def test_unsaved_key_is_never_sent_automatically(self):
        register.CONFIG.update({"caption_provider": "lmstudio", "caption_url": "http://localhost:1234/v1",
                                "caption_api_key": "storedkey"})
        with mock.patch.dict(register.CONFIG, {}):
            cap, _ocr = self.open_settings_keep_config()
            self.assertIn(("lmstudio", "http://localhost:1234/v1", "vlm", "storedkey"), self.calls)
            self.calls.clear()
            cap["key_entry"].delete(0, "end")
            cap["key_entry"].insert(0, "typing-new-key")
            cap["model_var"].set("vlm2")
            self.pump()
            self.assertEqual(self.calls, [])
            self.assertIn("API 키를 바꿨습니다", cap["mark_label"].cget("text"))


if __name__ == "__main__":
    unittest.main()
