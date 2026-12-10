"""4.1.0 보완(QA L1) - 메타정보 영역 탭 순서가 화면 순서(사업명 → 프로젝트 코드 → 문서유형 → 사업유형 …)와
같은지 tk_focusNext 순회로 확인한다. config.json은 읽거나 쓰지 않는다(CONFIG를 시험 중에만 메모리로 덮음).
시험 중 작은 창이 잠깐 떴다 닫힌다. Tk 화면을 만들 수 없는 환경이면 건너뛴다. 네트워크 없음.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import gui, register  # noqa: E402


class DocMetaTabOrderTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"Tk 사용 불가: {e}")
        self.root.geometry("700x300+0+0")  # tk_focusNext는 화면에 보이는(viewable) 위젯만 순회하므로 창을 띄운다
        self._patch = mock.patch.dict(register.CONFIG, {
            "last_project_name": "", "last_project_code": "", "last_doc_type": "", "last_biz_type": "",
            "project_name_history": [], "project_code_history": [], "tags_history": [],
            "doc_type_history": [], "biz_type_history": [],
        })
        self._patch.start()
        self.app = gui.App.__new__(gui.App)  # __init__(창 전체 생성) 없이 메타정보 영역만 만든다
        self.app._build_doc_meta_section(self.root, tk.Canvas(self.root))
        self.root.update()

    def tearDown(self):
        self._patch.stop()
        self.root.destroy()

    def _combo_for(self, var):
        for combo, _options_key, _history_key in self.app._doc_meta_combos:
            if combo.cget("textvariable") == str(var):
                return combo
        self.fail(f"{var} 콤보 없음")

    def test_tab_order_follows_screen_order(self):
        app = self.app
        expected = [self._combo_for(v) for v in (
            app.project_name_var, app.project_code_var, app.doc_type_var, app.biz_type_var)]
        order = [expected[0]]
        widget = expected[0]
        for _ in range(len(expected) - 1):
            widget = widget.tk_focusNext()
            order.append(widget)
        self.assertEqual([str(w) for w in order], [str(w) for w in expected])

    def test_layout_unchanged_code_right_of_name(self):
        # 화면 배치는 그대로 - 사업명 칸이 왼쪽, 프로젝트 코드 칸이 오른쪽
        name_combo = self._combo_for(self.app.project_name_var)
        code_combo = self._combo_for(self.app.project_code_var)
        self.assertLess(name_combo.winfo_rootx(), code_combo.winfo_rootx())


if __name__ == "__main__":
    unittest.main()
