"""4.3.0(QA M1/L-c) - mcp_config_helper.save_server_config: 후보 경로마다 각자 읽어 병합, .bak 백업, 원자적 교체,
깨진 파일은 건드리지 않음, 경로별 결과. 임시 폴더의 가짜 설정 파일만 쓴다(실제 Claude 설정 파일 사용 안 함).

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402,F401
import mcp_config_helper as mch  # noqa: E402


class SaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.std = self.tmp / "Roaming" / "Claude" / "claude_desktop_config.json"
        self.pkg = self.tmp / "Packages" / "Claude_x" / "claude_desktop_config.json"
        for path in (self.std, self.pkg):
            path.parent.mkdir(parents=True)
        self.p = mock.patch.object(mch, "find_claude_config_paths", return_value=[self.std, self.pkg])
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def _write(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def _read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def test_each_path_merged_separately(self):
        self._write(self.std, {"mcpServers": {"a": {"command": "A"}}, "x": 1})
        self._write(self.pkg, {"mcpServers": {"b": {"command": "B"}}, "y": 2})  # Store판에만 있는 블록
        result = mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "u", "REDMINE_API_KEY": "k"})
        self.assertEqual(list(result), [self.std, self.pkg])
        self.assertEqual(result.failed, [])
        std, pkg = self._read(self.std), self._read(self.pkg)
        self.assertEqual(set(std["mcpServers"]), {"a", "PMS_redmine"})
        self.assertEqual(set(pkg["mcpServers"]), {"b", "PMS_redmine"})
        self.assertEqual((std["x"], pkg["y"]), (1, 2))
        # 백업(.bak)은 저장 전 내용, 임시 파일은 남지 않음
        self.assertEqual(set(self._read(self.pkg.with_name(self.pkg.name + ".bak"))["mcpServers"]), {"b"})
        self.assertFalse(self.std.with_name(self.std.name + ".tmp").exists())

    def test_broken_file_untouched_and_reported(self):
        self.std.write_text("{broken", encoding="utf-8")
        self._write(self.pkg, {"mcpServers": {}})
        result = mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "u", "REDMINE_API_KEY": "k"})
        self.assertEqual(list(result), [self.pkg])
        self.assertEqual(result.failed[0][0], self.std)
        self.assertIn("읽기 실패", result.failed[0][1])
        self.assertEqual(self.std.read_text(encoding="utf-8"), "{broken")
        self.assertFalse(self.std.with_name(self.std.name + ".bak").exists())

    def test_all_fail_raises(self):
        self.std.write_text("{broken", encoding="utf-8")
        self.pkg.write_text("[1]", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "u", "REDMINE_API_KEY": "k"})

    def test_missing_file_created(self):
        self._write(self.std, {"mcpServers": {}})
        result = mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "u", "REDMINE_API_KEY": "k"})
        self.assertIn(self.pkg, list(result))
        self.assertTrue(self.pkg.exists())

    def test_merge_keeps_user_values_over_template(self):  # QA L-c
        exe = str(self.tmp / "mw.exe")
        block = {"command": exe, "args": ["--z"], "env": {"LANG": "en_US.UTF-8", "EXTRA": "e",
                                                          "MEDIAWIKI_PASSWORD": "old"}}
        for path in (self.std, self.pkg):
            self._write(path, {"mcpServers": {"mediawiki": block}})
        mch.save_server_config("mediawiki", {"MEDIAWIKI_URL": "https://h/api.php", "MEDIAWIKI_USERNAME": "u",
                                             "MEDIAWIKI_PASSWORD": "new"}, exe_path=exe, merge_existing=True)
        env = self._read(self.pkg)["mcpServers"]["mediawiki"]["env"]
        self.assertEqual((env["LANG"], env["EXTRA"], env["MEDIAWIKI_PASSWORD"]), ("en_US.UTF-8", "e", "new"))
        self.assertEqual(env["NODE_OPTIONS"], "--input-type=module")  # 없던 고정값은 채움
        self.assertEqual(self._read(self.pkg)["mcpServers"]["mediawiki"]["args"], ["--z"])

    def test_mediawiki_read_failure_is_reported(self):  # QA L-d
        self.std.write_text("{broken", encoding="utf-8")
        with self.assertRaises(RuntimeError) as cm:
            mch.save_mediawiki_account("https://h/api.php", "u", "p")
        self.assertIn("읽기 실패", str(cm.exception))
        self.assertNotIn("p\"", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
