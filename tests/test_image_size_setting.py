"""4.4.1 - 설정 화면 "추출할 이미지 크기": 입력 검사, 저장·표시, 업로드 중 값 고정. 네트워크·config.json 쓰기 없음."""
import asyncio
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_my_storage_and_install_check import GuiCase  # noqa: E402

THIRD = 100 / 3


class InputTest(unittest.TestCase):
    def test_check_input(self):
        check = register.check_min_page_percent_input
        for text, value in (("0", 0), ("25", 25), (" 40.5 % ", 40.5), ("100", 100), ("33.33", 33.33)):
            self.assertAlmostEqual(check(text), value, msg=text)
        for bad in ("", "abc", "-1", "101", "nan", "inf", "1/3", "%"):
            self.assertIsNone(check(bad), bad)


class SnapshotTest(unittest.TestCase):
    def test_running_upload_keeps_start_value(self):
        seen = []

        async def fake_run(*a, **kw):
            seen.append(register.current_min_page_percent())
            with mock.patch.object(register, "write_config_file", return_value=True), \
                    mock.patch.dict(register.CONFIG, {}):
                register.save_image_min_percent(50)  # 업로드 중에 설정을 바꿈
            seen.append(register._ImageSizeFilter().percent)

        with mock.patch.object(register, "IMAGE_MIN_PAGE_PERCENT", THIRD), \
                mock.patch.object(register, "_run_main", fake_run), contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(register.main([]))
            self.assertEqual(seen, [THIRD, THIRD])
            self.assertEqual(register.current_min_page_percent(), 50)  # 다음 업로드부터


class SettingGuiTest(GuiCase):
    def open(self, percent):
        for p in (mock.patch.object(register, "IMAGE_MIN_PAGE_PERCENT", percent),
                  mock.patch.object(gui.App, "_run_in_worker", lambda *a: None)):
            p.start()
            self.patches.append(p)
        self.app._run_in_worker = lambda *a: None
        self.app.open_settings_dialog(initial_tab=gui.App._SETTINGS_TAB_IMAGE)
        self.root.update_idletasks()
        return self.app.image_size_widgets

    def choose(self, w, name):
        w["choice_var"].set(name)
        w["box"].event_generate("<<ComboboxSelected>>")
        self.root.update()

    def test_existing_values_are_shown(self):
        for percent, choice, text in ((0, "제한 없음", "0"), (25, "페이지의 1/4 이상", "25"),
                                      (33.33, "페이지의 1/3 이상 (기본)", "33.33"),
                                      (THIRD, "페이지의 1/3 이상 (기본)", "33.33"), (50, "페이지의 1/2 이상", "50"),
                                      (66.67, "페이지의 2/3 이상", "66.67"), (40, "직접 입력", "40"),
                                      (12.345, "직접 입력", "12.345"), (0.005, "직접 입력", "0.005")):
            w = self.open(percent)
            self.assertEqual((w["choice_var"].get(), w["entry"].get()), (choice, text), percent)
            self.app.settings_window.destroy()

    def test_save_preset_custom_and_invalid(self):
        w = self.open(THIRD)
        self.root.deiconify()
        self.choose(w, "페이지의 2/3 이상")
        w["save_btn"].invoke()
        self.assertEqual(register.CONFIG["image_min_page_percent"], 200 / 3)
        self.assertEqual(register.IMAGE_MIN_PAGE_PERCENT, 200 / 3)
        self.choose(w, "직접 입력")
        for bad in ("120", "abc", ""):
            w["entry"].delete(0, "end")
            w["entry"].insert(0, bad)
            w["save_btn"].invoke()
            self.assertIn("저장하지 않음", w["status"].cget("text"))
            self.assertEqual(register.CONFIG["image_min_page_percent"], 200 / 3)
        w["entry"].delete(0, "end")
        w["entry"].insert(0, "40")
        w["save_btn"].invoke()
        self.assertEqual(register.CONFIG["image_min_page_percent"], 40)

    def test_save_button_visible_in_small_window(self):
        w = self.open(THIRD)
        self.root.deiconify()
        win = self.app.settings_window
        win.geometry("480x420")
        self.root.update()
        button = w["save_btn"]
        self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), win.winfo_rootx() + win.winfo_width())
        self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), win.winfo_rooty() + win.winfo_height())


if __name__ == "__main__":
    unittest.main()
