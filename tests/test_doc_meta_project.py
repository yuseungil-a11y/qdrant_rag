"""4.1.0 - 메타정보 사업명(project_name)·프로젝트 코드(project_code) 단위 시험.
normalize/describe/build_header/_make_doc_context, 입력 이력·마지막 입력값 저장·이력 지우기.
config.json은 읽거나 쓰지 않는다(read_config_file/write_config_file을 메모리 dict로 대체). 네트워크 없음.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _import_register():
    """test_mask_secrets.py와 같은 방식 - 없는 문서 파서만 임시 가짜 모듈로 채워 import하고, 이 시험이
    import 중에 만든 config.json은 지운다(내용은 열지 않음)."""
    import importlib
    config_path = Path(__file__).resolve().parent.parent / "config.json"
    config_existed = config_path.exists()
    stubbed = []
    for name in ("docx", "fitz", "openpyxl", "pptx", "pptx.enum", "pptx.enum.shapes"):
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock(name=name)
            stubbed.append(name)
    try:
        return importlib.import_module("register")
    finally:
        for name in stubbed:
            sys.modules.pop(name, None)
        if not config_existed and config_path.exists():
            config_path.unlink()


register = _import_register()


class NormalizeDescribeTest(unittest.TestCase):
    def test_normalize_strips_and_keeps_project_fields(self):
        meta = register.normalize_doc_meta(
            {"project_name": "  경영분야 AI Agent 구축 ", "project_code": "\t26-PRJ-0045  "})
        self.assertEqual(meta, {"project_name": "경영분야 AI Agent 구축", "project_code": "26-PRJ-0045"})

    def test_normalize_omits_empty_project_fields(self):
        meta = register.normalize_doc_meta(
            {"project_name": "   ", "project_code": "", "doc_type": "제안서"})
        self.assertEqual(meta, {"doc_type": "제안서"})
        self.assertEqual(register.normalize_doc_meta({"project_name": None, "project_code": None}), {})

    def test_project_code_is_free_form(self):
        # 형식 강제 없음 - 예시와 다른 형식도 그대로 저장
        meta = register.normalize_doc_meta({"project_code": "U-250811-01 (구축)"})
        self.assertEqual(meta["project_code"], "U-250811-01 (구축)")

    def test_describe_includes_project_fields(self):
        text = register.describe_doc_meta(register.normalize_doc_meta(
            {"project_name": "경영분야 AI Agent 구축", "project_code": "26-PRJ-0045", "biz_type": "SI 구축"}))
        self.assertTrue(text.startswith("사업명: 경영분야 AI Agent 구축 | 코드: 26-PRJ-0045 | 사업: SI 구축"))
        self.assertIn("날짜: 자동", text)

    def test_describe_empty_unchanged(self):
        self.assertTrue(register.describe_doc_meta({}).startswith("입력 없음"))


class ProjectFieldNormalizeTest(unittest.TestCase):
    """4.1.0 보완: 프로젝트 코드 NFKC+대문자 정규화(서버 4.15.0 설계에 맞춘), 사업명·코드 공백 평탄화."""

    def test_code_fullwidth_and_lowercase(self):
        meta = register.normalize_doc_meta({"project_code": "\uff12\uff16-prj-\uff10\uff10\uff14\uff15"})
        self.assertEqual(meta["project_code"], "26-PRJ-0045")

    def test_code_mixed_fullwidth_letters(self):
        # 전각 영문(ｐｒｊ)·전각 하이픈(－)·소문자 혼합
        meta = register.normalize_doc_meta({"project_code": " 26\uff0d\uff50\uff52\uff4a-0045 "})
        self.assertEqual(meta["project_code"], "26-PRJ-0045")
        self.assertEqual(register.normalize_project_code("u-250811-01"), "U-250811-01")

    def test_code_already_normalized_unchanged(self):
        self.assertEqual(register.normalize_doc_meta({"project_code": "26-PRJ-0045"})["project_code"], "26-PRJ-0045")

    def test_code_internal_whitespace_flattened(self):
        meta = register.normalize_doc_meta({"project_code": "26-prj\n\t-0045\u3000a"})
        self.assertEqual(meta["project_code"], "26-PRJ -0045 A")

    def test_name_internal_whitespace_flattened_case_kept(self):
        meta = register.normalize_doc_meta({"project_name": "  경영분야\nAI\t\tAgent \r\n 구축 "})
        self.assertEqual(meta["project_name"], "경영분야 AI Agent 구축")
        # 사업명은 대소문자/전각을 바꾸지 않는다(코드만 NFKC+대문자)
        self.assertEqual(register.normalize_doc_meta({"project_name": "ai ＡＩ"})["project_name"], "ai ＡＩ")

    def test_whitespace_only_values_omitted(self):
        meta = register.normalize_doc_meta(
            {"project_name": "\n\t \u3000", "project_code": "\u3000\t", "doc_type": "제안서"})
        self.assertEqual(meta, {"doc_type": "제안서"})

    def test_other_fields_not_flattened(self):
        # 이번 보완 범위 밖 - doc_type/biz_type/doc_version은 기존 동작(앞뒤 strip만) 유지
        meta = register.normalize_doc_meta({"doc_type": "제안\n서", "biz_type": "si", "doc_version": "v\t1"})
        self.assertEqual(meta, {"doc_type": "제안\n서", "biz_type": "si", "doc_version": "v\t1"})

    def test_context_metadata_uses_normalized_values(self):
        ctx = register._make_doc_context(
            register.normalize_doc_meta({"project_name": "사업\nA", "project_code": "２６-prj-００４５"}),
            "a.pdf", "0" * 64, "2026-12-10")
        self.assertEqual(ctx["metadata"]["project_name"], "사업 A")
        self.assertEqual(ctx["metadata"]["project_code"], "26-PRJ-0045")


class BuildHeaderTest(unittest.TestCase):
    def test_header_labels_and_order(self):
        meta = register.normalize_doc_meta({
            "project_name": "경영분야 AI Agent 구축", "project_code": "26-PRJ-0045",
            "doc_type": "제안서", "biz_type": "SI 구축", "doc_version": "1.0", "tags": "AI, 경영",
        })
        header = register.build_header(meta, "2026-12-10", "제안서.pdf")
        self.assertEqual(
            header,
            "[사업명: 경영분야 AI Agent 구축 | 코드: 26-PRJ-0045 | 유형: 제안서 | 사업: SI 구축 | "
            "날짜: 2026-12-10 | 버전: 1.0 | 태그: AI, 경영 | 문서: 제안서.pdf]",
        )

    def test_only_project_fields_still_make_header(self):
        meta = register.normalize_doc_meta({"project_name": "울산 운영지원"})
        self.assertEqual(register.build_header(meta, "2026-01-02", "a.txt"),
                         "[사업명: 울산 운영지원 | 날짜: 2026-01-02 | 문서: a.txt]")
        meta = register.normalize_doc_meta({"project_code": "26-PRJ-0006"})
        self.assertEqual(register.build_header(meta, "", "a.txt"), "[코드: 26-PRJ-0006 | 문서: a.txt]")

    def test_no_input_no_header(self):
        self.assertEqual(register.build_header(register.normalize_doc_meta(
            {"project_name": " ", "project_code": ""}), "2026-01-02", "a.txt"), "")

    def test_long_project_name_clipped(self):
        name = "가" * 100
        header = register.build_header({"project_name": name}, "", "a.txt")
        clipped = "가" * (register.HEADER_PROJECT_NAME_MAX - 1) + "…"
        self.assertIn(f"사업명: {clipped} |", header)
        code = "C" * 100
        header = register.build_header({"project_code": code}, "", "a.txt")
        self.assertIn("코드: " + "C" * (register.HEADER_VALUE_MAX - 1) + "… |", header)

    def test_worst_case_header_within_limits(self):
        long = "가" * 500
        meta = {
            "project_name": long, "project_code": long, "doc_type": long, "biz_type": long,
            "doc_version": long, "tags": [long, long],
        }
        header = register.build_header(meta, "2026-12-10", long)
        self.assertLessEqual(len(header), register.HEADER_MAX)
        self.assertTrue(header.startswith("[사업명: ") and header.endswith("]"))
        self.assertNotIn("\n", header)
        # 본문 청크 크기가 양수로 남아야 함(머리말 + 줄바꿈 + 본문 <= HEADER_CHUNK_LIMIT)
        self.assertGreater(register.HEADER_CHUNK_LIMIT - len(header) - 1, 500)

    def test_newlines_in_project_name_flattened(self):
        header = register.build_header({"project_name": "가나\n다라"}, "", "a.txt")
        self.assertIn("사업명: 가나 다라", header)


class DocContextTest(unittest.TestCase):
    def test_make_doc_context_metadata_and_header(self):
        meta = register.normalize_doc_meta({"project_name": "사업 A", "project_code": "26-PRJ-0001"})
        ctx = register._make_doc_context(meta, "문서.txt", "abc", "2026-11-30")
        md = ctx["metadata"]
        self.assertEqual(md["project_name"], "사업 A")
        self.assertEqual(md["project_code"], "26-PRJ-0001")
        self.assertEqual(md["file_hash"], "abc")
        self.assertEqual(md["doc_date"], "2026-11-30")
        self.assertIn("registered_at", md)
        self.assertEqual(ctx["header"], "[사업명: 사업 A | 코드: 26-PRJ-0001 | 날짜: 2026-11-30 | 문서: 문서.txt]")

    def test_metadata_keeps_full_value_even_if_header_clips(self):
        name = "나" * 80
        ctx = register._make_doc_context({"project_name": name}, "a.txt", "h", "")
        self.assertEqual(ctx["metadata"]["project_name"], name)
        self.assertNotIn(name, ctx["header"])

    def test_text_doc_context_passes_project_fields(self):
        ctx = register.text_doc_context("붙여넣기", "본문", {"project_code": " 26-PRJ-0050 "})
        self.assertEqual(ctx["metadata"]["project_code"], "26-PRJ-0050")
        self.assertTrue(ctx["header"].startswith("[코드: 26-PRJ-0050 | 날짜: "))

    def test_file_doc_context_passes_project_fields(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "doc.txt"
            path.write_text("본문", encoding="utf-8")
            ctx = register.file_doc_context(path, {"project_name": "사업 B", "project_code": ""})
        self.assertEqual(ctx["metadata"]["project_name"], "사업 B")
        self.assertNotIn("project_code", ctx["metadata"])
        self.assertTrue(ctx["header"].startswith("[사업명: 사업 B | 날짜: "))


class _FakeConfigMixin:
    """config.json 대신 메모리 dict를 쓰게 한다 - CONFIG도 시험마다 복원."""

    def setUp(self):
        self.file_data: dict = {}
        self._patches = [
            mock.patch.dict(register.CONFIG, {}, clear=False),
            mock.patch.object(register, "read_config_file", side_effect=lambda: dict(self.file_data)),
            mock.patch.object(register, "write_config_file", side_effect=self._write),
        ]
        for p in self._patches:
            p.start()
        for key in ("project_name_history", "project_code_history", "tags_history",
                    "doc_type_history", "biz_type_history"):
            register.CONFIG[key] = []

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()

    def _write(self, data):
        self.file_data = dict(data)
        return True


class HistoryAndLastTest(_FakeConfigMixin, unittest.TestCase):
    def test_default_config_has_new_keys(self):
        for key, value in (("last_project_name", ""), ("last_project_code", ""),
                           ("project_name_history", []), ("project_code_history", [])):
            self.assertEqual(register.DEFAULT_CONFIG[key], value)

    def test_record_history_recent_first_dedup_and_limit(self):
        for i in range(register.HISTORY_LIMIT + 5):
            register.record_doc_meta_history({"project_name": f"사업{i}", "project_code": f"26-PRJ-{i:04d}"})
        register.record_doc_meta_history({"project_name": "사업3", "project_code": "26-PRJ-0003"})
        names = register.get_history("project_name_history")
        codes = register.get_history("project_code_history")
        self.assertEqual(len(names), register.HISTORY_LIMIT)
        self.assertEqual(names[0], "사업3")
        self.assertEqual(names.count("사업3"), 1)
        self.assertEqual(codes[0], "26-PRJ-0003")
        self.assertEqual(self.file_data["project_name_history"][0], "사업3")

    def test_record_history_skips_missing(self):
        register.record_doc_meta_history({"doc_type": "제안서"})
        self.assertEqual(register.get_history("project_name_history"), [])
        self.assertNotIn("project_name_history", self.file_data)

    def test_save_last_doc_meta_with_project_fields(self):
        register.save_last_doc_meta("제안서", "SI 구축", project_name="사업 A", project_code="26-PRJ-0045")
        self.assertEqual(self.file_data["last_project_name"], "사업 A")
        self.assertEqual(self.file_data["last_project_code"], "26-PRJ-0045")
        self.assertEqual(register.CONFIG["last_doc_type"], "제안서")
        # 비우기(빈 문자열)도 그대로 저장되어 다음 실행에 빈 칸으로 시작
        register.save_last_doc_meta("", "", project_name="", project_code="")
        self.assertEqual(self.file_data["last_project_name"], "")
        self.assertEqual(self.file_data["last_project_code"], "")

    def test_save_last_doc_meta_old_signature_keeps_project_fields(self):
        self.file_data = {"last_project_name": "기존", "last_project_code": "X"}
        register.save_last_doc_meta("제안서", "")
        self.assertEqual(self.file_data["last_project_name"], "기존")
        self.assertEqual(self.file_data["last_project_code"], "X")

    def test_history_and_last_use_normalized_code(self):
        meta = register.normalize_doc_meta({"project_name": "사업\tA", "project_code": "２６-prj-００４５"})
        register.record_doc_meta_history(meta)
        register.record_doc_meta_history(register.normalize_doc_meta({"project_code": "26-PRJ-0045"}))
        self.assertEqual(register.get_history("project_code_history"), ["26-PRJ-0045"])
        self.assertEqual(register.get_history("project_name_history"), ["사업 A"])
        # 콤보 선택/비우기 경로(save_last_doc_meta에 입력값 그대로 전달)도 같은 형태로 저장
        register.save_last_doc_meta("", "", project_name=" 사업\nA ", project_code="２６-prj-００４５")
        self.assertEqual(self.file_data["last_project_name"], "사업 A")
        self.assertEqual(self.file_data["last_project_code"], "26-PRJ-0045")

    def test_clear_history_includes_project_fields(self):
        register.record_doc_meta_history({"project_name": "사업 A", "project_code": "C1", "tags": ["t"]})
        register.save_last_doc_meta("", "", project_name="사업 A", project_code="C1")
        register.clear_doc_meta_history()
        for key in ("project_name_history", "project_code_history", "tags_history"):
            self.assertEqual(self.file_data[key], [])
            self.assertEqual(register.get_history(key), [])
        # 마지막 입력값(last_*)은 이력 지우기와 별개라 유지
        self.assertEqual(self.file_data["last_project_name"], "사업 A")


if __name__ == "__main__":
    unittest.main()
