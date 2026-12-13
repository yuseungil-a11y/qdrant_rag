"""4.4.2 - "벡터저장소 텍스트 등록" 카드: "본문:" 라벨, 메타정보 안내 문구와 실제 동작. 네트워크 없음."""
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_gui_update_indicator import register  # noqa: E402
from test_my_storage_and_install_check import GuiCase  # noqa: E402


class TextCardTest(GuiCase):
    def test_labels_and_note(self):
        card = self.app.paste_text.master.master
        self.assertIs(self.app.paste_meta_note.master, card)
        labels = []
        for frame in card.winfo_children():
            for child in frame.winfo_children():
                if child.winfo_class() == "Label":
                    labels.append(child.cget("text"))
        self.assertEqual(labels[-2:], ["제목:", "본문:"])
        note = self.app.paste_meta_note.cget("text")
        self.assertIn("텍스트 등록에도 함께 적용", note)
        self.assertIn("등록한 날짜", note)

    def test_note_wraps_in_narrow_window(self):
        self.root.deiconify()
        for width in (900, 560):
            self.root.geometry(f"{width}x800")
            self.root.update()
            note = self.app.paste_meta_note
            self.assertLessEqual(note.winfo_reqwidth(), note.winfo_width() + 4, width)


class NoteMatchesBehaviourTest(unittest.TestCase):
    def test_meta_applies_and_empty_date_is_today(self):
        context = register.text_doc_context("t", "본문", {"project_code": "a-1", "doc_type": "보고서"})
        self.assertEqual(context["metadata"]["doc_date"], datetime.now().strftime("%Y-%m-%d"))
        self.assertEqual(context["metadata"]["project_code"], "A-1")
        self.assertEqual(context["metadata"]["doc_type"], "보고서")


if __name__ == "__main__":
    unittest.main()
