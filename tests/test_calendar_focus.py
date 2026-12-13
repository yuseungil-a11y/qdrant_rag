"""4.4.3 - 작성날짜 달력(본 창 안의 Frame)과 텍스트 등록 카드의 붙여넣기 단추. 실제 마우스·키 입력은 보내지 않고
event_generate만 쓴다. 포커스는 root.focus_lastfor()로 확인한다(다른 프로그램이 전경이어도 결과가 같게).
"""
import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_connect_and_usage import _walk  # noqa: E402
from test_my_storage_and_install_check import GuiCase, gui  # noqa: E402


class CalendarTest(GuiCase):
    def setUp(self):
        super().setUp()
        self.root.deiconify()
        self.root.geometry("900x900")
        self.pump(0.8)  # 시작 직후의 지연 배치(분할선)가 끝난 뒤에 연다
        self.version = next(w for w in _walk(self.root) if isinstance(w, tk.Entry)
                            and str(w.cget("textvariable")) == str(self.app.doc_version_var))
        self.version.focus_force()
        self.root.update()

    def open(self):
        self.app.calendar_button.invoke()
        self.root.update()
        return self.app._calendar_popup

    def button(self, popup, text):
        return next(w for w in _walk(popup) if isinstance(w, tk.Button) and w.cget("text") == text)

    def bindings(self):
        return {seq: self.root.bind(seq) for seq in ("<ButtonPress>", "<Escape>", "<Configure>")}

    def press(self, widget):
        widget.event_generate("<ButtonPress-1>", x=3, y=3)
        widget.event_generate("<ButtonRelease-1>", x=3, y=3)
        self.root.update()

    def test_is_frame_inside_window_without_grab_or_focus_change(self):
        with mock.patch.object(tk.Misc, "focus_force") as force, mock.patch.object(tk.Misc, "grab_set") as grab:
            popup = self.open()
            force.assert_not_called()
            grab.assert_not_called()
        self.assertIsInstance(popup, tk.Frame)
        self.assertIs(popup.winfo_toplevel(), self.root)
        self.assertEqual(popup.winfo_manager(), "place")
        self.assertIsNone(self.root.grab_current())
        self.assertEqual(self.root.focus_lastfor(), self.version)
        self.assertEqual([w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)
                          and w.winfo_ismapped()], [])

    def test_all_ways_to_close_leave_focus_and_bindings(self):
        before = self.bindings()
        for action in ("15", "오늘", "비우기", "esc", "toggle", "outside"):
            popup = self.open()
            self.assertTrue(popup.winfo_exists(), action)
            if action == "esc":
                self.version.event_generate("<Escape>", when="now")
            elif action == "toggle":
                self.press(self.app.calendar_button)
                self.assertTrue(popup.winfo_exists())  # 단추 누름 자체는 바깥 클릭이 아님
                self.app.calendar_button.invoke()
            elif action == "outside":
                self.press(self.app.paste_title_entry)
            else:
                self.button(popup, action).invoke()
            self.root.update()
            self.assertFalse(popup.winfo_exists(), action)
            self.assertEqual(self.bindings(), before, action)
            if action != "outside":
                self.assertEqual(self.root.focus_lastfor(), self.version, action)
        self.assertEqual(self.app.doc_date_var.get(), "")

    def test_outside_click_reaches_the_widget(self):
        got = []
        self.app.paste_title_entry.bind("<ButtonPress-1>", lambda e: got.append(e.widget), add="+")
        popup = self.open()
        self.press(self.app.paste_title_entry)
        self.assertFalse(popup.winfo_exists())
        self.assertEqual(got, [self.app.paste_title_entry])
        self.assertEqual(self.root.focus_lastfor(), self.app.paste_title_entry)  # 클래스 바인딩이 그대로 동작

    def test_click_inside_keeps_open(self):
        popup = self.open()
        self.press(popup.title_label)
        self.press(popup)
        self.assertTrue(popup.winfo_exists())
        popup.destroy()

    def test_existing_window_bindings_survive(self):
        hits = []
        self.root.bind("<ButtonPress>", lambda e: hits.append("press"), add="+")
        popup = self.open()
        popup.destroy()
        self.press(self.version)
        self.assertEqual(hits, ["press"])

    def test_closes_on_resize_and_layout_change(self):
        popup = self.open()
        self.root.geometry("800x700")
        self.root.update()
        popup._watch()
        self.assertFalse(popup.winfo_exists())
        popup = self.open()
        with mock.patch.object(gui._CalendarPopup, "_layout_state", return_value=("moved",)):
            popup._watch()
        self.assertFalse(popup.winfo_exists())

    def test_stays_inside_window(self):
        for size in ("900x900", "640x560", "520x420"):
            self.root.geometry(size)
            self.pump(0.4)
            popup = self.open()
            x, y = popup.winfo_rootx() - self.root.winfo_rootx(), popup.winfo_rooty() - self.root.winfo_rooty()
            self.assertGreaterEqual(x, 0, size)
            self.assertGreaterEqual(y, 0, size)
            self.assertLessEqual(x + popup.winfo_width(), self.root.winfo_width(), size)
            self.assertLessEqual(y + popup.winfo_height(), self.root.winfo_height(), size)
            popup.destroy()


class PasteButtonTest(GuiCase):
    def test_single_paste_button_for_body(self):
        card = self.app.paste_text.master.master
        buttons = [w for w in _walk(card) if isinstance(w, tk.Button) and w.cget("text") == "붙여넣기"]
        self.assertEqual(len(buttons), 1)
        self.root.clipboard_clear()
        self.root.clipboard_append("붙여넣은 글")
        buttons[0].invoke()
        self.assertEqual(self.app.paste_text.get("1.0", "end").strip(), "붙여넣은 글")

    def test_title_entry_accepts_paste_event(self):
        self.assertEqual(self.app.paste_title_entry.winfo_class(), "Entry")
        self.root.clipboard_clear()
        self.root.clipboard_append("제목")
        self.app.paste_title_entry.event_generate("<<Paste>>")
        self.root.update()
        self.assertEqual(self.app.paste_title_entry.get(), "제목")
        self.assertTrue(self.root.bind_class("Entry", "<Command-v>"))


if __name__ == "__main__":
    unittest.main()
