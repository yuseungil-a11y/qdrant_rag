"""4.7.2 - 이미지 등록 진행 로그에 그림 설명 전체(영문 원문 + 한글 번역)를 보여 주는지.

모델 호출(OCR·캡션·번역)은 가짜, 네트워크·config.json 쓰기 없음.
"""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402

LONG_EN = ("A bar chart showing quarterly revenue of the company from 2021 to 2024, with the highest value in the "
           "fourth quarter of 2024 and a steady upward trend across all regions including Asia, Europe and North "
           "America, plus a small legend in the upper right corner explaining the colors.")
LONG_KO = ("2021년부터 2024년까지 회사의 분기별 매출을 보여 주는 막대 그래프로, 2024년 4분기에 가장 높은 값을 "
           "기록했으며 아시아, 유럽, 북미를 포함한 모든 지역에서 꾸준한 상승 추세를 보이고 오른쪽 위에 색 설명이 있습니다.")


def joined(lines: list[str], label: str) -> str:
    """label 줄과 이어지는 줄을 합쳐 원래 설명 문장으로 되돌린다."""
    out, on = [], False
    for line in lines:
        if line.startswith(f"      {label}: "):
            out.append(line[len(f"      {label}: "):])
            on = True
        elif on and line.startswith(register._CAPTION_LOG_CONT):
            out.append(line[len(register._CAPTION_LOG_CONT):])
        else:
            on = False
    return " ".join(out)


class CaptionLogLinesTest(unittest.TestCase):
    def test_original_and_translation_both_shown(self):
        lines = register.caption_log_lines("A cat on a sofa.", "소파 위의 고양이.")
        self.assertEqual(lines, ["      설명(원문): A cat on a sofa.", "      설명(한글): 소파 위의 고양이."])

    def test_original_only_when_no_translation(self):
        lines = register.caption_log_lines("A cat on a sofa.", "")
        self.assertEqual(lines, ["      설명(원문): A cat on a sofa."])

    def test_empty_caption_gives_no_lines(self):
        self.assertEqual(register.caption_log_lines("", ""), [])
        self.assertEqual(register.caption_log_lines(None, None), [])
        self.assertEqual(register.caption_log_lines("  \n ", ""), [])

    def test_long_caption_wrapped_without_loss(self):
        lines = register.caption_log_lines(LONG_EN, LONG_KO)
        self.assertGreater(len(lines), 4)  # 여러 줄로 나뉨
        for line in lines:
            self.assertLessEqual(register._display_width(line), register.CAPTION_LOG_WIDTH, line)
        self.assertEqual(joined(lines, "설명(원문)"), LONG_EN)  # 한 글자도 빠지지 않음
        self.assertEqual(joined(lines, "설명(한글)"), LONG_KO)

    def test_whitespace_collapsed(self):
        lines = register.caption_log_lines("A  cat\n\non\ta sofa.", "")
        self.assertEqual(lines, ["      설명(원문): A cat on a sofa."])

    def test_long_word_split_by_char(self):
        word = "x" * 200
        lines = register.caption_log_lines(word, "")
        self.assertEqual(joined(lines, "설명(원문)").replace(" ", ""), word)
        for line in lines:
            self.assertLessEqual(register._display_width(line), register.CAPTION_LOG_WIDTH)

    def test_very_long_caption_capped(self):
        text = "word " * 1000  # 5000자
        lines = register.caption_log_lines(text, "")
        body = joined(lines, "설명(원문)")
        self.assertTrue(body.endswith("…"))
        self.assertLessEqual(len(body), register.CAPTION_LOG_MAX_CHARS + 1)

    def test_secret_masked_before_wrapping(self):
        key = "A" * 150  # 한 줄 폭보다 긴 값 - 나뉜 조각에 키가 남으면 안 됨
        lines = register.caption_log_lines(f"url https://h/mcp?key={key} end", "")
        self.assertFalse(any("AAAA" in line for line in lines), lines)
        self.assertIn("key=***", joined(lines, "설명(원문)"))

    def test_continuation_lines_not_parsed_as_status(self):
        # 설명 내용이 진행 해석 문구처럼 보여도 이어지는 줄은 '|' 머리로 시작한다
        lines = register.caption_log_lines("x " * 40 + "[오류] a.pdf 등록 실패, 건너뛰고 다음 파일", "")
        for line in lines[1:]:
            self.assertTrue(line.strip().startswith("|"), line)


class SaveAndAnalyzePrintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_save(self, caption, caption_ko, translate=True):
        out = io.StringIO()
        with mock.patch.object(register, "ocr_image_detail", return_value=("", "")), \
                mock.patch.object(register, "caption_image", return_value=caption), \
                mock.patch.object(register, "translate_to_korean", return_value=caption_ko), \
                mock.patch.object(register, "TRANSLATE_CAPTION", translate), \
                contextlib.redirect_stdout(out):
            with self.assertNoLogs(level="DEBUG"):  # 설명 본문은 logging(app.log)으로 가지 않는다
                meta = register.save_and_analyze_image(b"\x89PNG", "png", Path(self.tmp.name), "doc", 1, 1)
        return out.getvalue().splitlines(), meta

    def test_prints_both(self):
        lines, meta = self.run_save(LONG_EN, LONG_KO)
        self.assertIn("캡션 성공", lines[0])
        self.assertIn("번역 성공", lines[0])
        self.assertEqual(joined(lines[1:], "설명(원문)"), LONG_EN)
        self.assertEqual(joined(lines[1:], "설명(한글)"), LONG_KO)
        self.assertEqual(meta["caption"], LONG_EN)  # 저장되는 값은 그대로

    def test_translation_off_prints_original_only(self):
        lines, _ = self.run_save("A cat.", "", translate=False)
        self.assertIn("번역 꺼짐", lines[0])
        self.assertEqual(lines[1:], ["      설명(원문): A cat."])

    def test_no_caption_no_description_line(self):
        lines, _ = self.run_save("", "")
        self.assertEqual(len(lines), 1)
        self.assertIn("캡션 없음", lines[0])


if __name__ == "__main__":
    unittest.main()
