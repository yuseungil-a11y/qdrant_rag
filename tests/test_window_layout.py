"""4.3.0 - 메인 창 크기·위치·위/아래 경계: 기본 높이(작업 영역), 저장 값 검사·복원, 손잡이 끌기, 닫을 때 저장.

화면은 실제 Tk 창(잠깐 떴다 닫힘), 네트워크·config.json 쓰기 없음(write_config_file은 가짜). Tk를 쓸 수 없으면 건너뛴다.
실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import gui, register  # noqa: E402
from test_gui_connect_and_usage import _NoThread  # noqa: E402
import window_layout as wl  # noqa: E402


class PureTest(unittest.TestCase):
    def test_default_geometry_fills_work_area(self):
        # 1920x1040 작업 영역(작업 표시줄 40), 제목줄+메뉴 51, 테두리 8
        w, h, x, y = wl.default_geometry((0, 0, 1920, 1040), 860, 51, 8)
        self.assertEqual((w, y), (860, 0))
        self.assertEqual(y + 51 + h + 8, 1040)  # 창 아래 테두리가 작업 영역 바닥에 맞음
        # 배율 150%(논리 1280x? 작업 영역 1280x688, 제목줄 등도 커짐) - 화면 밖으로 안 나감
        w, h, x, y = wl.default_geometry((0, 0, 1280, 688), 1290, 77, 12)
        self.assertLessEqual(w, 1280 - 40)
        self.assertLessEqual(y + 77 + h + 12, 688)
        # 작업 표시줄이 위에 있는 경우(작업 영역 y=48)
        w, h, x, y = wl.default_geometry((0, 48, 1920, 1032), 860, 51, 8)
        self.assertEqual(y, 48)
        self.assertEqual(y + 51 + h + 8, 1080)

    def test_work_area_is_sane(self):
        x, y, w, h = wl.work_area()
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)

    def test_parse_state(self):
        ok = {"w": 900, "h": 1000, "x": 10, "y": 0, "zoomed": False, "bottom": 300}
        self.assertEqual(wl.parse_state(ok)["bottom"], 300)
        for bad in (None, "x", [], {"w": 900}, {"w": "900", "h": 1000, "x": 0, "y": 0},
                    {"w": 10, "h": 1000, "x": 0, "y": 0}, {"w": 900, "h": 10 ** 9, "x": 0, "y": 0},
                    {"w": True, "h": 1000, "x": 0, "y": 0}, {"w": float("nan"), "h": 1000, "x": 0, "y": 0}):
            self.assertIsNone(wl.parse_state(bad), bad)
        st = wl.parse_state({"w": 900, "h": 1000, "x": 0, "y": 0, "bottom": -5, "zoomed": "yes"})
        self.assertIsNone(st["bottom"])
        self.assertFalse(st["zoomed"])

    def test_visibility(self):
        monitors = [(0, 0, 1920, 1040), (1920, -400, 1080, 1880)]  # 오른쪽에 세로로 긴 모니터

        def monitor_at(x, y):
            for ax, ay, aw, ah in monitors:
                if ax <= x < ax + aw and ay <= y < ay + ah:
                    return (ax, ay, aw, ah)
            return None
        self.assertTrue(wl.is_visible({"x": 100, "y": 0, "w": 860, "h": 1000}, monitor_at))
        self.assertTrue(wl.is_visible({"x": 2000, "y": -380, "w": 860, "h": 1800}, monitor_at))  # 큰 모니터에서 더 길게
        self.assertFalse(wl.is_visible({"x": 5000, "y": 0, "w": 860, "h": 1000}, monitor_at))  # 분리된 모니터
        self.assertFalse(wl.is_visible({"x": 100, "y": -500, "w": 860, "h": 1000}, monitor_at))  # 제목줄이 화면 위 밖
        self.assertTrue(wl.is_visible({"x": 100, "y": 10, "w": 860, "h": 900}, None, screen=(1920, 1080))
                        if sys.platform != "win32" else True)


class GuiWindowTest(unittest.TestCase):
    def _make(self, window_state=None):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        cfg = {} if window_state is None else {"window_state": window_state}
        self.patches = [
            mock.patch.object(gui.threading, "Thread", _NoThread),
            mock.patch.object(gui.self_update, "cleanup_stale_update_files", return_value=None),
            mock.patch.object(gui.self_update, "process_pending_update", return_value=None),
            mock.patch.object(register, "CONFIG_READ_FAILED", False),
            mock.patch.object(gui, "DND_AVAILABLE", False),
            mock.patch.object(register, "MCP_URL", ""),
            mock.patch.object(register, "write_config_file", return_value=True),
            mock.patch.dict(register.CONFIG, cfg),
        ]
        for p in self.patches:
            p.start()
        if window_state is None:
            register.CONFIG.pop("window_state", None)
        self.app = gui.App(self.root)
        self._pump(600)

    def _pump(self, ms):
        import time
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.02)

    def tearDown(self):
        if not hasattr(self, "patches"):
            return
        for after_id in self.root.tk.call("after", "info"):
            try:
                self.root.tk.call("after", "cancel", after_id)
            except tk.TclError:
                pass
        for p in reversed(self.patches):
            p.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_default_fills_work_area_and_resizable(self):
        self._make()
        root = self.root
        ax, ay, aw, ah = self.app._work_area
        bottom = root.winfo_rooty() + root.winfo_height() + (root.winfo_rootx() - root.winfo_x())
        self.assertLessEqual(bottom, ay + ah + 2)  # 아래 테두리가 작업 영역 안
        self.assertGreaterEqual(root.winfo_y(), ay - 1)  # 제목줄이 위로 안 나감
        self.assertGreater(root.winfo_height(), ah - 200)  # 최대한 길게
        self.assertEqual(root.resizable(), (True, True))
        maxw, maxh = root.maxsize()
        self.assertGreaterEqual(maxh, ah)  # 세로 제한 없음(기본 maxsize = 화면보다 큼)
        self.assertEqual(self.app.paned.panecget(self.app.paned.panes()[1], "stretch"), "always")
        self.assertEqual(str(self.app.sash_grip.cget("cursor")), "sb_v_double_arrow")

    def test_grip_drag_moves_sash_and_growing_window_grows_both(self):
        self._make()
        paned, grip = self.app.paned, self.app.sash_grip
        before = paned.sash_coord(0)[1]
        y0 = grip.winfo_rooty() + 5
        grip.event_generate("<ButtonPress-1>", x=10, y=5, rootx=grip.winfo_rootx() + 10, rooty=y0)
        grip.event_generate("<B1-Motion>", x=10, y=-75, rootx=grip.winfo_rootx() + 10, rooty=y0 - 80)
        self._pump(100)
        self.assertLess(paned.sash_coord(0)[1], before - 40)
        # 창을 줄였다 늘리면 위·아래가 함께 커짐
        root = self.root
        root.geometry(f"{root.winfo_width()}x{root.winfo_height() - 200}")
        self._pump(300)
        top1 = paned.sash_coord(0)[1]
        low1 = paned.winfo_height() - top1
        log1 = self.app.listbox.winfo_height()
        root.geometry(f"{root.winfo_width()}x{root.winfo_height() + 200}")
        self._pump(300)
        top2 = paned.sash_coord(0)[1]
        low2 = paned.winfo_height() - top2
        self.assertGreater(top2, top1 + 30)
        self.assertGreater(low2, low1 + 30)
        self.assertGreater(self.app.listbox.winfo_height(), log1 + 20)

    def test_restore_saved_state_and_save_on_close(self):
        x, y = self.__class__._visible_xy()
        self._make({"w": 700, "h": 600, "x": x, "y": y, "bottom": 260})
        root = self.root
        self.assertEqual((root.winfo_width(), root.winfo_height()), (700, 600))
        self.assertEqual((root.winfo_x(), root.winfo_y()), (x, y))
        paned = self.app.paned
        self.assertAlmostEqual(paned.winfo_height() - paned.sash_coord(0)[1], 260, delta=4)
        root.geometry("720x620")
        self._pump(200)
        with mock.patch.object(register, "save_window_state", wraps=register.save_window_state) as save:
            self.app._on_close_request()
            state = save.call_args.args[0]
        self.assertEqual((state["w"], state["h"]), (720, 620))
        self.assertIn("bottom", register.CONFIG["window_state"])

    def test_bad_or_offscreen_state_falls_back(self):
        for bad in ({"w": "x"}, {"w": 700, "h": 600, "x": 99999, "y": 99999}, "garbage"):
            with self.subTest(bad=bad):
                self._make(bad)
                self.assertIsNone(self.app._saved_window_state)
                self.assertGreater(self.root.winfo_height(), 400)
                self.tearDown()
                del self.patches

    @unittest.skipUnless(sys.platform == "win32", "최대화(zoomed)는 Windows만")
    def test_zoomed_saves_normal_geometry(self):
        self._make()
        normal = (self.root.winfo_width(), self.root.winfo_height())
        self.root.state("zoomed")
        self._pump(300)
        self.assertEqual(self.root.state(), "zoomed")
        with mock.patch.object(register, "save_window_state", return_value=True) as save:
            self.app._save_window_state()
        st = save.call_args.args[0]
        self.assertTrue(st["zoomed"])
        self.assertEqual((st["w"], st["h"]), normal)
        self.root.state("normal")
        self._pump(300)
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), normal)

    @staticmethod
    def _visible_xy():
        ax, ay, aw, ah = wl.work_area()
        return ax + 50, ay + 20


if __name__ == "__main__":
    unittest.main()
