"""4.8.1 - 반복되는 그림 설명 버리기와 한 파일 안의 같은 그림 한 번만 처리."""

import unittest

try:
    import register
except ImportError:  # 문서 라이브러리가 없는 파이썬
    register = None


@unittest.skipIf(register is None, "register를 불러올 수 없음")
class RepetitiveTextTest(unittest.TestCase):
    def test_loop_is_detected(self):
        self.assertTrue(register.is_repetitive_text("슬라이드의 글은 \"" + "가장받은 경우는 " * 30 + "가"))
        self.assertTrue(register.is_repetitive_text("The bridge is blue. " * 6))

    def test_normal_text_and_separators_are_kept(self):
        self.assertFalse(register.is_repetitive_text(
            "The image features a large blue bridge. The bridge is the central focus. The bridge is blue."))
        self.assertFalse(register.is_repetitive_text("제목\n" + "-" * 60 + "\n본문"))
        self.assertFalse(register.is_repetitive_text(""))


@unittest.skipIf(register is None, "register를 불러올 수 없음")
class DuplicateImageTest(unittest.TestCase):
    def test_same_bytes_only_once(self):
        f = register._ImageSizeFilter()
        self.assertTrue(f.first_time(b"a"))
        self.assertFalse(f.first_time(b"a"))
        self.assertEqual(f.duplicate, 1)

    def test_item_beyond_limit_can_be_taken_later(self):
        f = register._ImageSizeFilter()
        a, b, c = (3, b"a", "png"), (2, b"b", "png"), (1, b"c", "png")
        self.assertEqual(f.take([a, a, b, c], 2), ([a, b], True))
        self.assertEqual(f.take([a, c], 2), ([c], False))
        self.assertEqual(f.duplicate, 2)


if __name__ == "__main__":
    unittest.main()
