"""4.5.0 - 새 Claude 데스크톱 앱의 설정 파일(%LOCALAPPDATA%\\Claude-Data\\claude_*\\claude_desktop_config.json) 지원.

확인: Claude-Data 경로를 후보 맨 앞에 넣음(파일이 없어도 폴더가 있으면), 저장 시 Claude-Data 파일에 블록이 들어가고
preferences 등 다른 최상위 키·다른 서버 블록이 보존됨, 예전 경로(%APPDATA%\\Claude, Packages)에도 계속 저장, 깨진 파일은
건드리지 않음, 읽기는 Claude-Data 우선·블록 단위로 예전 위치 값 대신 씀(이전 PC), 위키 탭 저장 흐름(mediawiki 블록 존재
판정·실행 파일 경로·계정 반영)도 같은 규칙.

모든 경로는 임시 폴더(환경변수 APPDATA/LOCALAPPDATA와 홈을 임시 폴더로 바꿈) - 실제 Claude 설정 파일은 열지 않는다.
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402,F401
import mcp_config_helper as mch  # noqa: E402

NAME = "claude_desktop_config.json"


class ClaudeDataTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.roaming = self.tmp / "Roaming"
        self.local = self.tmp / "Local"
        self.legacy = self.roaming / "Claude" / NAME
        self.data_dir = self.local / "Claude-Data" / "claude_pzs8sxrjxfjjc"
        self.data = self.data_dir / NAME
        self.pkg = self.local / "Packages" / "Claude_abc" / "LocalCache" / "Roaming" / "Claude" / NAME
        self.patches = [
            mock.patch.object(mch.sys, "platform", "win32"),
            mock.patch.dict(os.environ, {"APPDATA": str(self.roaming), "LOCALAPPDATA": str(self.local)}),
            mock.patch.object(Path, "home", return_value=self.tmp / "home"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmpdir.cleanup()

    def _write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def _read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    # --- 경로 찾기 ---
    def test_paths_claude_data_first_even_without_file(self):
        self.data_dir.mkdir(parents=True)
        self.pkg.parent.parent.parent.parent.mkdir(parents=True)  # Packages\Claude_abc
        paths = mch.find_claude_config_paths()
        self.assertEqual(paths[0], self.data)
        self.assertIn(self.legacy, paths)
        self.assertIn(self.pkg, paths)
        self.assertEqual(mch.find_claude_config_path(), self.data)

    def test_paths_without_claude_data_unchanged(self):
        self.assertEqual(mch.find_claude_config_paths(), [self.legacy])

    def test_files_in_claude_data_are_ignored_not_folders(self):
        (self.local / "Claude-Data").mkdir(parents=True)
        (self.local / "Claude-Data" / "claude_notafolder").write_text("x", encoding="utf-8")
        (self.local / "Claude-Data" / "other").mkdir()
        self.assertEqual(mch.find_claude_config_paths(), [self.legacy])

    # --- 저장 ---
    def test_save_writes_claude_data_and_keeps_other_keys(self):
        prefs = {"theme": "dark", "nested": {"a": [1, 2]}}
        self._write(self.data, {"coworkUserFilesPath": "C:/x", "preferences": prefs})
        self._write(self.legacy, {"mcpServers": {"github": {"command": "gh"}}, "legacyKey": 1})
        result = mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "http://h", "REDMINE_API_KEY": "k"})
        self.assertEqual(list(result), [self.data, self.legacy])
        data = self._read(self.data)
        self.assertEqual(data["preferences"], prefs)
        self.assertEqual(data["coworkUserFilesPath"], "C:/x")
        self.assertEqual(list(data["mcpServers"]), ["PMS_redmine"])
        legacy = self._read(self.legacy)
        self.assertEqual(set(legacy["mcpServers"]), {"github", "PMS_redmine"})  # 예전 경로도 계속 저장
        self.assertEqual(legacy["legacyKey"], 1)
        # .bak 백업은 저장 전 내용, 임시 파일은 남지 않음
        self.assertNotIn("mcpServers", self._read(self.data.with_name(NAME + ".bak")))
        self.assertFalse(self.data.with_name(NAME + ".tmp").exists())

    def test_save_creates_file_in_existing_claude_data_folder(self):
        self.data_dir.mkdir(parents=True)
        mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "http://h", "REDMINE_API_KEY": "k"})
        self.assertIn("PMS_redmine", self._read(self.data)["mcpServers"])
        self.assertTrue(self.legacy.exists())

    def test_corrupt_claude_data_untouched_legacy_still_saved(self):
        self.data_dir.mkdir(parents=True)
        self.data.write_text("{broken", encoding="utf-8")
        result = mch.save_server_config("PMS_redmine", {"REDMINE_BASE_URL": "http://h", "REDMINE_API_KEY": "k"})
        self.assertEqual(list(result), [self.legacy])
        self.assertEqual(result.failed[0][0], self.data)
        self.assertEqual(self.data.read_text(encoding="utf-8"), "{broken")
        self.assertFalse(self.data.with_name(NAME + ".bak").exists())

    def test_read_failure_message_has_no_file_content(self):
        self.data_dir.mkdir(parents=True)
        self.data.write_text('{"mcpServers": {"x": {"env": {"KEY": "secret-value-123"}}} broken', encoding="utf-8")
        with self.assertRaises(RuntimeError) as cm:
            mch.load_claude_config()
        self.assertIn("읽기 실패", str(cm.exception))
        self.assertNotIn("secret-value-123", str(cm.exception))

    # --- 읽기: Claude-Data 우선, 블록 단위로 예전 위치 값 대신 ---
    def test_read_prefers_claude_data_then_falls_back_per_block(self):
        self._write(self.data, {"preferences": {}, "mcpServers": {"PMS_redmine": {"env": {"REDMINE_API_KEY": "new"}}}})
        self._write(self.legacy, {"mcpServers": {"PMS_redmine": {"env": {"REDMINE_API_KEY": "old"}},
                                                 "groupware": {"command": "C:/g.exe", "env": {}}}})
        self.assertEqual(mch.get_existing_server_config("PMS_redmine")["env"]["REDMINE_API_KEY"], "new")
        self.assertEqual(mch.get_existing_server_config("groupware")["command"], "C:/g.exe")
        self.assertEqual(mch.server_config_location("PMS_redmine"), "primary")
        self.assertEqual(mch.server_config_location("groupware"), "legacy")
        self.assertEqual(mch.server_config_location("mediawiki"), "none")
        self.assertIn("preferences", mch.load_claude_config())

    def test_location_error_when_primary_unreadable(self):
        self.data_dir.mkdir(parents=True)
        self.data.write_text("{broken", encoding="utf-8")
        self._write(self.legacy, {"mcpServers": {"groupware": {"command": "g"}}})
        self.assertEqual(mch.server_config_location("groupware"), "error")
        self.assertEqual(mch.get_existing_server_config("groupware"), {})

    def test_broken_legacy_file_is_skipped_for_fallback(self):
        self._write(self.data, {"mcpServers": {"PMS_redmine": {"env": {}}}})
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text("{broken", encoding="utf-8")
        self.assertIn("PMS_redmine", mch.load_claude_config()["mcpServers"])

    # --- 위키(mediawiki) 흐름 ---
    def test_wiki_block_only_in_legacy_is_detected_and_migrated(self):
        exe = str(self.tmp / "mediawiki-mcp-server-windows.exe")
        self._write(self.data, {"preferences": {"p": 1}})
        self._write(self.legacy, {"mcpServers": {"mediawiki": {
            "command": exe, "args": ["--keep"],
            "env": {"MEDIAWIKI_URL": "https://old/api.php", "MEDIAWIKI_USERNAME": "olduser",
                    "MEDIAWIKI_PASSWORD": "oldpw", "EXTRA": "e"}}}})
        # 블록 존재·실행 파일·계정 읽기가 예전 위치 값으로 대신됨(입력칸이 비지 않고 "블록 없음"으로 오인하지 않음)
        self.assertTrue(mch.mediawiki_block_exists())
        self.assertEqual(mch.mediawiki_target_exe(), exe)
        self.assertEqual(mch.mediawiki_account()["username"], "olduser")
        self.assertEqual(mch.server_config_location("mediawiki"), "legacy")
        # 위키 탭 저장 -> Claude-Data 파일에도 블록이 들어가고 args·다른 env는 보존, 계정만 새 값
        paths = mch.save_mediawiki_account("https://new/api.php", "newuser", "newpw")
        self.assertIn(self.data, list(paths))
        block = self._read(self.data)["mcpServers"]["mediawiki"]
        self.assertEqual(block["command"], exe)
        self.assertEqual(block["args"], ["--keep"])
        self.assertEqual(block["env"]["EXTRA"], "e")
        self.assertEqual((block["env"]["MEDIAWIKI_USERNAME"], block["env"]["MEDIAWIKI_PASSWORD"]),
                         ("newuser", "newpw"))
        self.assertEqual(block["env"]["NODE_OPTIONS"], "--input-type=module")
        self.assertEqual(self._read(self.data)["preferences"], {"p": 1})
        self.assertEqual(self._read(self.legacy)["mcpServers"]["mediawiki"]["env"]["MEDIAWIKI_USERNAME"], "newuser")
        self.assertEqual(mch.server_config_location("mediawiki"), "primary")

    def test_wiki_no_block_no_exe_creates_nothing(self):
        self._write(self.data, {"preferences": {}})
        with mock.patch.object(mch, "find_server_exe", return_value=None):
            self.assertIsNone(mch.save_mediawiki_account("https://h/api.php", "u", "p"))
        self.assertNotIn("mcpServers", self._read(self.data))

    def test_wiki_corrupt_claude_data_is_reported(self):
        self.data_dir.mkdir(parents=True)
        self.data.write_text("{broken", encoding="utf-8")
        self._write(self.legacy, {"mcpServers": {"mediawiki": {"command": "x", "env": {}}}})
        with self.assertRaises(RuntimeError):
            mch.save_mediawiki_account("https://h/api.php", "u", "p")
        self.assertEqual(self.data.read_text(encoding="utf-8"), "{broken")

    def test_exe_server_save_uses_given_exe_path(self):
        # MCP 연동 탭(그룹웨어 등) 저장: 입력칸의 실행 파일 경로가 Claude-Data 파일에 들어감
        self._write(self.data, {"preferences": {}})
        mch.save_server_config("groupware", {"GROUPWARE_API_KEY": "k"}, exe_path="C:/UTGroupwareMCP.exe")
        self.assertEqual(self._read(self.data)["mcpServers"]["groupware"]["command"], "C:/UTGroupwareMCP.exe")

    def test_describe_and_notice_have_no_values(self):
        lines = mch.describe_saved_paths([self.data, self.legacy])
        self.assertIn("새 Claude 앱이 읽는 파일", lines[0])
        self.assertIn("예전 위치", lines[1])
        self.assertIn("완전히", mch.restart_notice())


if __name__ == "__main__":
    unittest.main()
