"""4.2.0 - 도움말 메뉴(사용 방법·VS Code 연결 안내)와 재디자인된 메인 화면을 실제 Tk 창으로 만들어 확인한다.

- 메뉴 항목, 사용 설명서에 적은 단추·항목 이름이 실제 화면 위젯 문구와 같은지
- 주소/명령 복사: 화면에는 ****만, 실제 값은 클립보드에만, 로그(app.log 로거·진행 로그)에 키가 남지 않는지
- 키가 없으면 복사 단추 비활성 + 설정 안내
- 안내 창 그림이 모두 열리는지(그림 파일을 못 찾았다는 문구가 없는지)

네트워크·config.json 없음: 시작 시 스레드(키 확인·업데이트 확인)와 self_update는 가짜로 막고, 저장소 주소는 시험
중에만 메모리에서 가짜 값으로 바꾼다. 시험 중 창이 잠깐 떴다 닫힌다. Tk 화면을 만들 수 없는 환경이면 건너뛴다.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import logging
import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import gui, register  # noqa: E402

FAKE_SECRET = "Zz9FakeSecretForTest"
FAKE_URL = f"https://rag.fake-host.test/mcp?key={FAKE_SECRET}"


class _NoThread:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def _texts(root):
    out = []
    for w in _walk(root):
        try:
            out.append(str(w.cget("text")))
        except tk.TclError:
            pass
        if isinstance(w, tk.Text):
            out.append(w.get("1.0", "end"))
    return out


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class GuiHelpTest(unittest.TestCase):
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
            mock.patch.object(gui, "DND_AVAILABLE", False),  # 시험 창은 tkdnd 없는 일반 Tk
            mock.patch.object(register, "MCP_URL", FAKE_URL),
            mock.patch.object(register, "MCP_URL_SHARED", ""),
            mock.patch.object(register, "write_config_file", return_value=True),  # config.json 쓰기 금지
            mock.patch.dict(register.CONFIG, {}),  # 시험 중 CONFIG 변경은 끝나면 되돌림
        ]
        for p in self.patches:
            p.start()
        self.capture = _Capture()
        logging.getLogger().addHandler(self.capture)
        self.app = gui.App(self.root)
        self.root.update_idletasks()

    def tearDown(self):
        for after_id in self.root.tk.call("after", "info"):  # 남은 예약(place_sash 등) 정리
            try:
                self.root.tk.call("after", "cancel", after_id)  # 명령 등록 해제는 destroy가 함
            except tk.TclError:
                pass
        logging.getLogger().removeHandler(self.capture)
        for p in reversed(self.patches):
            p.stop()
        try:
            self.root.clipboard_clear()
        except tk.TclError:
            pass
        self.root.destroy()

    def _menu_labels(self):
        menu = self.app.help_menu
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
                if menu.type(i) == "command"]

    def _toplevels(self):
        return [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]

    def test_title_and_menu(self):
        self.assertEqual(self.root.title(), f"유티정보 AI Vector 등록 프로그램 v{gui.APP_VERSION}")
        self.assertEqual(gui.APP_VERSION, "4.10.0")
        labels = self._menu_labels()
        for label in ("프로그램 사용 방법", "프로그램 소개", "프로그램 이력",
                      "VS Code의 Claude에 RAG 저장소 연결하기", "Claude 데스크톱에 RAG 저장소 연결하기",
                      "이미지 처리 모델 연결 방법", "업데이트 확인/설치"):
            self.assertIn(label, labels)
        # 데스크톱 항목은 VS Code 항목 바로 아래
        self.assertEqual(labels.index("Claude 데스크톱에 RAG 저장소 연결하기"),
                         labels.index("VS Code의 Claude에 RAG 저장소 연결하기") + 1)

    def test_manual_names_match_screen(self):
        # 사용 설명서에 [ ]·' '로 적은 이름이 메인 화면 위젯 문구에 실제로 있는지
        screen = "\n".join(_texts(self.root))
        for name in ("개인인증키 발급/재발급...", "설정...", "도움말", "개인 저장소에 등록", "공용 저장소에 등록",
                     "전략기획실 자료저장소 등록", "등록 대상 · 문서 정보", "벡터저장소 파일등록", "진행 · 결과",
                     "파일 선택...", "폴더 선택...", "업로드 중지", "이미지 처리(추출/OCR/캡션)", "ⓘ", "📅", "비우기",
                     "입력 이력 지우기", "사업명:", "프로젝트 코드:", "작성날짜:", "버전:", "태그:", "제목:",
                     "붙여넣기", "텍스트 등록", "삭제", "검색어:", "검색", "선택 항목 삭제",
                     "내 저장소 목록 보기...", "URL 위키에 업로드", "진행 상태 / 오류", "파일별 상태",
                     "벡터저장소 텍스트 등록", "내 개인 저장소 보기", "벡터저장소 파일 단위삭제",
                     "키워드로 검색해서 삭제", "위키 문서 등록", "URL 목록으로 위키 등록",
                     "VS Code 연결 방법", "Claude 데스크톱 연결", "매뉴얼"):
            self.assertIn(name, screen, name)

    # --- 4.6.0 머리말 아래 AI 연결 안내 줄 ---
    def test_ai_help_bar_texts_and_position(self):
        self.assertIn("[도움말]", self.app.ai_help_label.cget("text"))
        self.assertIn("AI", self.app.ai_help_label.cget("text"))
        # 문구의 [도움말]이 가리키는 머리말 단추가 실제로 있다
        self.assertIn("도움말", [b.cget("text") for b in _walk(self.root) if isinstance(b, tk.Button)])
        self.assertEqual(self.app.ai_help_links["connect"].cget("text"), "VS Code 연결 방법")
        self.assertEqual(self.app.ai_help_links["desktop"].cget("text"), "Claude 데스크톱 연결")
        self.assertEqual(self.app.ai_help_links["manual"].cget("text"), "매뉴얼")
        bar = self.app.ai_help_label.master
        self.assertIs(self.app.ai_help_links["connect"].master, bar)
        # 머리말(그라데이션 캔버스) 바로 다음, 키 상태 줄보다 위
        packed = self.root.pack_slaves()
        header = next(w for w in packed if isinstance(w, tk.Canvas))
        key_bar = self.app.personal_key_status_label.master
        self.assertEqual(packed.index(bar), packed.index(header) + 1)
        self.assertLess(packed.index(bar), packed.index(key_bar))
        # 안내 창 메서드를 그대로 쓴다(새 창 코드 없음) - 메뉴와 같은 메서드
        targets = {k: t for k, _text, t in gui.App.AI_HELP_LINKS}
        self.assertEqual(targets, {"connect": "_show_connect_vscode_help", "desktop": "_show_connect_desktop_help",
                                   "manual": "_show_usage_guide"})
        # 링크가 여는 메서드 = 같은 이름의 도움말 메뉴 항목 command(tkinter가 등록한 Tcl 명령 이름은 메서드 이름으로 끝남)
        menu = self.app.help_menu
        menu_cmds = {menu.entrycget(i, "label"): str(menu.entrycget(i, "command"))
                     for i in range(menu.index("end") + 1) if menu.type(i) == "command"}
        for label, key in (("VS Code의 Claude에 RAG 저장소 연결하기", "connect"),
                           ("Claude 데스크톱에 RAG 저장소 연결하기", "desktop"), ("프로그램 사용 방법", "manual")):
            self.assertTrue(menu_cmds[label].endswith(targets[key]), (label, menu_cmds[label]))

    def test_ai_help_links_and_menu_open_same_window(self):
        # 링크와 메뉴 항목이 실제로 같은 제목의 새 안내 창을 하나씩 연다
        menu = self.app.help_menu
        index = {menu.entrycget(i, "label"): i for i in range(menu.index("end") + 1) if menu.type(i) == "command"}
        for label, key in (("VS Code의 Claude에 RAG 저장소 연결하기", "connect"),
                           ("Claude 데스크톱에 RAG 저장소 연결하기", "desktop"), ("프로그램 사용 방법", "manual")):
            before = len(self._toplevels())
            self.app._open_help_link(key)
            self.root.update_idletasks()
            wins = self._toplevels()
            self.assertEqual(len(wins), before + 1, key)
            link_title = wins[-1].title()
            self.assertIn(label, link_title)
            menu.invoke(index[label])
            self.root.update_idletasks()
            wins = self._toplevels()
            self.assertEqual(len(wins), before + 2, label)
            self.assertEqual(wins[-1].title(), link_title)

    def test_ai_help_links_focus_visible(self):
        for link in self.app.ai_help_links.values():
            self.assertTrue(int(str(link.cget("takefocus"))))
            self.assertGreaterEqual(int(link.cget("highlightthickness")), 1)
            self.assertNotEqual(str(link.cget("highlightcolor")).lower(), str(link.cget("highlightbackground")).lower())

    def test_ai_help_links_open_guides(self):
        for key, method in (("connect", "_show_connect_vscode_help"), ("desktop", "_show_connect_desktop_help"),
                            ("manual", "_show_usage_guide")):
            link = self.app.ai_help_links[key]
            for seq in ("<Button-1>", "<Return>", "<space>"):
                self.assertTrue(link.bind(seq), seq)
            with mock.patch.object(self.app, method) as opener:
                self.assertEqual(self.app._open_help_link(key), "break")
            opener.assert_called_once_with()
        # 실제로 열리는 창 제목도 확인(새 창 코드가 아니라 기존 안내 창)
        self.app._open_help_link("manual")
        self.root.update_idletasks()
        self.assertIn("프로그램 사용 방법", self._toplevels()[-1].title())
        self.app._open_help_link("connect")
        self.root.update_idletasks()
        self.assertTrue(any("VS Code" in w.title() or "연결" in w.title() for w in self._toplevels()))

    def test_ai_help_link_external_url(self):
        url = "https://manual.example.test/utinfo_vdr"
        with mock.patch.object(gui.App, "AI_HELP_LINKS", (("manual", "매뉴얼", url),)), \
                mock.patch.object(gui.webbrowser, "open") as web_open:
            self.app._open_help_link("manual")
        web_open.assert_called_once_with(url)

    def test_ai_help_label_wraps_in_narrow_window(self):
        self.root.deiconify()
        self.root.geometry("640x500")
        self.root.update()
        bar = self.app.ai_help_label.master
        links_w = sum(w.winfo_reqwidth() for w in self.app.ai_help_links.values())
        self.assertLessEqual(int(self.app.ai_help_label.cget("wraplength")), max(bar.winfo_width() - links_w, 150))
        for link in self.app.ai_help_links.values():  # 링크가 창 안에 보인다
            self.assertTrue(link.winfo_ismapped())
            self.assertLessEqual(link.winfo_x() + link.winfo_width(), bar.winfo_width())
        self.root.withdraw()

    def test_usage_guide_opens_with_all_pictures(self):
        self.app._show_usage_guide()
        self.root.update_idletasks()
        wins = self._toplevels()
        self.assertEqual(len(wins), 1)
        win = wins[0]
        self.assertIn("프로그램 사용 방법", win.title())
        body = "\n".join(_texts(win))
        self.assertNotIn("그림 파일을 찾지 못했습니다", body)
        self.assertGreaterEqual(len(win._help_photos), 5)
        self.assertNotIn(FAKE_SECRET, body)

    # --- 4.3.0 이미지 처리 모델 ---
    def test_model_guide_opens_with_pictures_and_links(self):
        self.app._show_model_connect_guide()
        self.root.update_idletasks()
        win = self._toplevels()[0]
        self.assertIn("이미지 처리 모델 연결 방법", win.title())
        body = "\n".join(_texts(win))
        self.assertNotIn("그림 파일을 찾지 못했습니다", body)
        self.assertGreaterEqual(len(win._help_photos), 3)
        for word in ("Tesseract", "Ollama", "LM Studio", "Jan", "llama.cpp", "https://ollama.com/download",
                     "https://lmstudio.ai/download", "https://jan.ai/download",
                     "https://github.com/ggml-org/llama.cpp/releases", "ollama pull moondream", "PC 사양 안내",
                     "자주 나는 문제", "열기", "복사", "확인 필요"):
            self.assertIn(word, body, word)

    def test_settings_image_model_tab(self):
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_IMAGE)
        self.root.update_idletasks()
        win = self.app.settings_window
        nb = [w for w in _walk(win) if isinstance(w, gui.ttk.Notebook)][0]
        self.assertEqual(nb.tab(nb.select(), "text"), "이미지 처리 모델")
        w_ocr = self.app.image_model_widgets["ocr"]
        w_cap = self.app.image_model_widgets["caption"]
        # 기본값: 글자 읽기 = Tesseract, 그림 설명 = Ollama(moondream, localhost:11434)
        self.assertEqual(w_ocr["provider_var"].get(), "Tesseract")
        self.assertEqual(w_cap["provider_var"].get(), "Ollama")
        self.assertEqual(w_cap["url_entry"].get(), "http://localhost:11434")
        self.assertEqual(w_cap["model_var"].get(), "moondream")
        # 프로그램을 바꾸면 그 프로그램의 기본 주소
        for label, url in (("LM Studio", "http://localhost:1234/v1"), ("Jan", "http://127.0.0.1:1337/v1"),
                           ("llama.cpp (llama-server)", "http://127.0.0.1:8080/v1")):
            w_cap["provider_var"].set(label)
            w_cap["provider_box"].event_generate("<<ComboboxSelected>>")
            self.root.update_idletasks()
            self.assertEqual(w_cap["url_entry"].get(), url)
        # 잘못된 형식(계정정보): 연결 시험 안 함, 저장 막음
        w_cap["url_entry"].delete(0, "end")
        w_cap["url_entry"].insert(0, "http://u:p@10.0.0.5:1234/v1")
        w_cap["test_btn"].invoke()
        self.assertIn("계정", w_cap["status_label"].cget("text"))
        # 외부 주소: 확인창(기본 '아니요') - 아니요면 저장 안 함, 예면 저장
        w_cap["url_entry"].delete(0, "end")
        w_cap["url_entry"].insert(0, "http://10.0.0.5:1234/v1")
        w_cap["model_var"].set("vlm")
        with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            w_cap["save_btn"].invoke()
            ask.assert_called_once()
            self.assertEqual(ask.call_args.kwargs.get("default"), "no")
            self.assertIn("10.0.0.5:1234", ask.call_args.args[1])
            self.assertIn("암호화되지 않", ask.call_args.args[1])
        self.assertNotEqual(register.CONFIG.get("caption_url"), "http://10.0.0.5:1234/v1")
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True):
            w_cap["save_btn"].invoke()
        self.assertEqual(register.CONFIG.get("caption_url"), "http://10.0.0.5:1234/v1")
        # 이 PC 주소는 확인창 없이 저장
        w_cap["url_entry"].delete(0, "end")
        w_cap["url_entry"].insert(0, "http://localhost:1234/v1")
        with mock.patch.object(gui.messagebox, "askyesno") as ask:
            w_cap["save_btn"].invoke()
            ask.assert_not_called()

    def test_image_model_status_view(self):
        st = gui.vision_models.ServerStatus("ollama", True, "llava", gui.vision_models.STATE_MISSING, ["moondream:latest"])
        text, _c, hint, cmd = gui.App._image_model_status_view("ollama", st, "llava")
        self.assertIn("실행 중", text)
        self.assertIn("없음", text)
        self.assertEqual(cmd, "ollama pull llava")
        st = gui.vision_models.ServerStatus("jan", False, "m", gui.vision_models.STATE_UNKNOWN)
        text, _c, hint, cmd = gui.App._image_model_status_view("jan", st, "m")
        self.assertIn("꺼짐", text)
        self.assertIn("Local API Server", hint)
        self.assertEqual(cmd, "")

    def test_connect_help_masks_and_copies(self):
        self.app._show_connect_vscode_help()
        self.root.update_idletasks()
        win = self._toplevels()[0]
        body = "\n".join(_texts(win))
        self.assertNotIn(FAKE_SECRET, body)  # 화면 어디에도 키 원문 없음
        self.assertIn("https://rag.fake-host.test/mcp?key=****", body)
        self.assertIn("메신저·메일로 보내지 마세요", body)
        self.assertIn("클립보드 기록(Win+V)", body)
        self.assertLess(body.index("방법 A. VS Code 터미널"), body.index("방법 B. claude.ai"))
        self.assertIn("(확인 필요)", body)
        self.assertNotIn("권장", body)
        self.assertNotIn("권합니다", body)
        self.assertNotIn("그림 파일을 찾지 못했습니다", body)

        buttons = [w for w in _walk(win) if isinstance(w, tk.Button)]
        by_label = {}
        for b in buttons:
            by_label.setdefault(b.cget("text"), []).append(b)
        personal_addr, shared_addr = by_label["주소 복사"]
        self.assertEqual(str(personal_addr.cget("state")), "normal")
        self.assertEqual(str(shared_addr.cget("state")), "disabled")  # 공용 미설정 -> 비활성

        personal_addr.invoke()
        self.assertEqual(self.root.clipboard_get(), FAKE_URL)
        self.assertEqual(personal_addr.cget("text"), "복사됨!")
        by_label["명령 복사"][0].invoke()
        self.assertEqual(self.root.clipboard_get(),
                         f'claude mcp add --transport http --scope user utinfo-rag-personal "{FAKE_URL}"')
        if sys.platform == "win32":
            by_label["명령 복사(claude 명령이 없을 때)"][0].invoke()
            self.assertIn(FAKE_URL, self.root.clipboard_get())
        # 복사 후에도 화면·로그에 키 원문 없음
        self.assertNotIn(FAKE_SECRET, "\n".join(_texts(self.root)))
        self.assertFalse([line for line in self.capture.lines if FAKE_SECRET in line])
        queued = []
        while not self.app.msg_queue.empty():
            queued.append(self.app.msg_queue.get_nowait())
        self.assertFalse([q for q in queued if FAKE_SECRET in str(q)])

    # --- 4.6.0 Claude 데스크톱 안내 ---
    def test_connect_desktop_help(self):
        self.app._show_connect_desktop_help()
        self.root.update_idletasks()
        win = self._toplevels()[0]
        self.assertIn("Claude 데스크톱에 RAG 저장소 연결하기", win.title())
        body = "\n".join(_texts(win))
        self.assertNotIn(FAKE_SECRET, body)
        self.assertIn("https://rag.fake-host.test/mcp?key=****", body)
        self.assertIn("메신저·메일로 보내지 마세요", body)
        self.assertIn("(확인 필요)", body)
        self.assertIn("MCP 연동", body)
        self.assertIn("claude_desktop_config.json", body)
        self.assertIn("RAG 저장소(개인·공용) 주소는 이 탭에서 넣을 수 없습니다", body)
        for label in (t["label"] for t in gui.mcp_config_helper.SERVER_TEMPLATES.values()):
            self.assertIn(label, body)
        self.assertIn(gui.mcp_config_helper.restart_notice(), body)
        self.assertNotIn("claude mcp add", body)  # 터미널 명령 안내 없음
        self.assertNotIn("권장", body)
        self.assertNotIn("그림 파일을 찾지 못했습니다", body)
        buttons = [w for w in _walk(win) if isinstance(w, tk.Button)]
        labels = [b.cget("text") for b in buttons]
        self.assertNotIn("명령 복사", labels)
        addr = [b for b in buttons if b.cget("text") == "주소 복사"]
        self.assertEqual(len(addr), 2)
        self.assertEqual(str(addr[1].cget("state")), "disabled")  # 공용 미설정
        addr[0].invoke()
        self.assertEqual(self.root.clipboard_get(), FAKE_URL)
        self.assertNotIn(FAKE_SECRET, "\n".join(_texts(self.root)))
        self.assertFalse([line for line in self.capture.lines if FAKE_SECRET in line])
        # 'MCP 연동' 탭을 여는 단추
        open_btn = next(b for b in buttons if b.cget("text") == "설정 열기 (MCP 연동 탭)")
        with mock.patch.object(self.app, "open_settings_dialog") as opener:
            open_btn.invoke()
        opener.assert_called_once_with(initial_tab=gui.App._SETTINGS_TAB_MCP)

    def test_settings_mcp_tab_index(self):
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_MCP)
        self.root.update_idletasks()
        nb = [w for w in _walk(self.app.settings_window) if isinstance(w, gui.ttk.Notebook)][0]
        self.assertEqual(nb.tab(nb.select(), "text"), "MCP 연동")

    def test_no_key_disables_buttons(self):
        with mock.patch.object(register, "MCP_URL", "https://rag.fake-host.test/mcp"):
            self.app._show_connect_vscode_help()
        self.root.update_idletasks()
        win = self._toplevels()[0]
        buttons = [w for w in _walk(win) if isinstance(w, tk.Button)]
        copy_buttons = [b for b in buttons if "복사" in b.cget("text")]
        self.assertTrue(copy_buttons)
        self.assertTrue(all(str(b.cget("state")) == "disabled" for b in copy_buttons))
        self.assertIn("설정 열기...", [b.cget("text") for b in buttons])
        body = "\n".join(_texts(win))
        self.assertNotIn("메신저·메일로 보내지 마세요", body)  # 복사할 값이 없으니 경고도 없음


    # --- 4.2.0 업로드 중지 ---
    def _ancestors(self, widget):
        names = []
        while widget is not None:
            names.append(widget)
            widget = widget.master
        return names

    def test_stop_button_in_progress_card(self):
        b = self.app.stop_registration_button
        self.assertEqual(b.cget("text"), "업로드 중지")
        self.assertEqual(str(b.cget("state")), "disabled")  # 업로드 중이 아니면 비활성
        self.assertIn(self.app.progress_bar.master, self._ancestors(b))  # 진행 막대 옆

    def test_stop_confirm_and_double_click(self):
        event = self.app._new_upload_stop_event()
        self.assertEqual(str(self.app.stop_registration_button.cget("state")), "normal")
        with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            self.app.stop_registration()
        ask.assert_called_once()
        self.assertEqual(ask.call_args.kwargs["default"], "no")
        self.assertFalse(event.is_set())  # 취소하면 그대로 계속
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True) as ask:
            self.app.stop_registration()
            self.app.stop_registration()  # 연타
        ask.assert_called_once()  # 두 번째는 확인 창 없이 무시
        self.assertTrue(event.is_set())
        self.assertTrue(self.app.transfer.stop_requested)
        self.assertEqual(self.app.stop_registration_button.cget("text"), "중지하는 중…")
        self.assertEqual(str(self.app.stop_registration_button.cget("state")), "disabled")
        self.assertIn("중지하는 중…", self.app._STOP_CONFIRM_TEXT + self.app.STOP_BUTTON_STOPPING_TEXT)
        # 작업이 끝나면 다음 업로드를 바로 할 수 있게 초기화
        self.app._registration_running = False
        self.app._reset_stop_button()
        self.assertEqual(self.app.stop_registration_button.cget("text"), "업로드 중지")
        new_event = self.app._new_upload_stop_event()
        self.assertIsNot(new_event, event)
        self.assertFalse(new_event.is_set())

    def test_stop_confirmed_after_finish_is_ignored(self):
        event = self.app._new_upload_stop_event()

        def finish_during_dialog(*a, **kw):
            self.app._registration_running = False  # 확인 창을 띄운 사이 작업이 끝남
            return True

        with mock.patch.object(gui.messagebox, "askyesno", side_effect=finish_during_dialog):
            self.app.stop_registration()
        self.assertFalse(event.is_set())
        self.assertFalse(self.app.transfer.stop_requested)

    def test_stop_confirmed_after_new_run_does_not_touch_new_run(self):
        old = self.app._new_upload_stop_event()
        holder = {}

        def new_run_during_dialog(*a, **kw):
            holder["new"] = self.app._new_upload_stop_event()  # 사이에 새 업로드 시작
            return True

        with mock.patch.object(gui.messagebox, "askyesno", side_effect=new_run_during_dialog):
            self.app.stop_registration()
        self.assertFalse(old.is_set())
        self.assertFalse(holder["new"].is_set())

    def test_old_run_reset_does_not_disable_new_stop_button(self):
        old = self.app._new_upload_stop_event()
        new = self.app._new_upload_stop_event()
        self.app._reset_stop_button(old)  # 이전 작업이 늦게 예약한 초기화
        self.assertEqual(str(self.app.stop_registration_button.cget("state")), "normal")
        self.app._reset_stop_button(new)
        self.assertEqual(str(self.app.stop_registration_button.cget("state")), "disabled")

    def test_close_while_uploading(self):
        with mock.patch.object(self.root, "destroy") as destroy:
            self.app._on_close_request()  # 업로드 중이 아니면 바로 닫힘
            destroy.assert_called_once()
        event = self.app._new_upload_stop_event()
        with mock.patch.object(self.root, "destroy") as destroy, \
                mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            self.app._on_close_request()
            self.assertEqual(ask.call_args.kwargs["default"], "no")
            destroy.assert_not_called()
            self.assertFalse(event.is_set())
        with mock.patch.object(self.root, "destroy") as destroy, \
                mock.patch.object(gui.messagebox, "askyesno", return_value=True):
            self.app._on_close_request()
            self.assertTrue(event.is_set())  # 중지 요청 후 멈출 때까지 기다림
            destroy.assert_not_called()
            with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
                self.app._on_close_request()  # 멈추기 전에 또 닫기 -> 강제 닫기 확인
                self.assertEqual(ask.call_args.kwargs["default"], "no")
                destroy.assert_not_called()
            self.app._registration_running = False  # 작업 스레드가 멈춤
            deadline = __import__("time").monotonic() + 3
            while not destroy.called and __import__("time").monotonic() < deadline:
                self.root.update()
            destroy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
