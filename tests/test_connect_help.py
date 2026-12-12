"""4.2.0 - "VS Code의 Claude에 RAG 저장소 연결하기" 주소/명령 생성(connect_help) 단위 시험.
URL·명령 생성, 화면용 마스킹, 키 없음, 특수문자(셸 삽입 방지), 리소스 경로(frozen 포함). 네트워크 없음.

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import re
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import connect_help as ch  # noqa: E402

FAKE_KEY = "AbC123-_.~xyz"  # 시험용 가짜 값(실제 키 아님)
BASE = "https://rag.fake-host.test/mcp"
# PowerShell·bash 큰따옴표 안에서 특별한 뜻을 갖는 문자
SHELL_SPECIAL = set('$`"\\!;|<>(){}\'\n\r\t *')


def _quoted_url(command: str) -> str:
    m = re.search(r'"([^"]*)"$', command)
    assert m, command
    return m.group(1)


class ParseStoreUrlTest(unittest.TestCase):
    def test_plain_key(self):
        info = ch.parse_store_url(f"{BASE}?key={FAKE_KEY}", "personal")
        self.assertTrue(info.ok)
        self.assertEqual(info.url, f"{BASE}?key={FAKE_KEY}")
        self.assertEqual(info.display_url, f"{BASE}?key=****")
        self.assertEqual(info.server_name, "utinfo-rag-personal")

    def test_command_format(self):
        info = ch.parse_store_url(f"{BASE}?key={FAKE_KEY}", "personal")
        self.assertEqual(info.command(),
                         f'claude mcp add --transport http --scope user utinfo-rag-personal "{BASE}?key={FAKE_KEY}"')
        self.assertEqual(info.display_command(),
                         f'claude mcp add --transport http --scope user utinfo-rag-personal "{BASE}?key=****"')
        # bash에서 그대로 나눴을 때 인자가 기대대로 나뉘는지
        self.assertEqual(shlex.split(info.command())[-2:], ["utinfo-rag-personal", f"{BASE}?key={FAKE_KEY}"])

    def test_shared_name(self):
        info = ch.parse_store_url(f"{BASE}?key={FAKE_KEY}", "shared")
        self.assertIn("utinfo-rag-shared", info.command())

    def test_bundled_windows_command(self):
        info = ch.parse_store_url(f"{BASE}?key={FAKE_KEY}", "personal")
        cmd = info.command_bundled_windows()
        self.assertTrue(cmd.startswith("& (Get-ChildItem "))
        self.assertIn(r"anthropic.claude-code-*\resources\native-binary\claude.exe", cmd)
        self.assertTrue(cmd.endswith(f'mcp add --transport http --scope user utinfo-rag-personal "{BASE}?key={FAKE_KEY}"'))

    def test_not_set(self):
        for value in ("", "   ", None, 123, "https://example.com/mcp?key=REPLACE_ME",
                      "https://pms.utinfo.co.kr/mcp?key=발급키 입력"):
            info = ch.parse_store_url(value)
            self.assertFalse(info.ok, value)
            self.assertEqual(info.reason, ch.REASON_NOT_SET, value)
            self.assertEqual(info.command(), "")
            self.assertEqual(info.url, "")

    def test_no_key(self):
        for value in (BASE, f"{BASE}?key=", f"{BASE}?other=1"):
            info = ch.parse_store_url(value)
            self.assertFalse(info.ok)
            self.assertEqual(info.reason, ch.REASON_NO_KEY, value)

    def test_invalid(self):
        for value in ("ftp://h/mcp?key=a", "https://user:pw@h/mcp?key=a", "https://h/m p?key=a",
                      "https://h/$(calc)?key=a", "https://h/mcp?key=a&key=b", "https://h;rm/mcp?key=a",
                      "https://h/mcp?key=a\nb", "https://h/%2e%2e/mcp?key=a", "javascript:alert(1)"):
            info = ch.parse_store_url(value)
            self.assertFalse(info.ok, value)
            self.assertEqual(info.reason, ch.REASON_INVALID, value)

    def test_special_chars_are_encoded(self):
        # 셸 특수문자가 든 키(이미 인코딩된 것/안 된 것 모두)도 명령이 깨지거나 삽입되지 않아야 한다
        nasty = ['a$b', 'a`whoami`', 'a"b', "a'b", 'a;rm%20-rf%20~', 'a|b', 'a!b', 'a\\b', 'a(b)', 'a%24b',
                 '$(Get-Process)', 'a%26calc', '키값', 'a+b']
        for key in nasty:
            info = ch.parse_store_url(f"{BASE}?key={key}")
            self.assertTrue(info.ok, key)
            url = _quoted_url(info.command())
            self.assertFalse(SHELL_SPECIAL & set(url), (key, url))
            self.assertTrue(re.fullmatch(r"[A-Za-z0-9:/._~%?&=\-]+", url), url)
            self.assertNotIn("&", url.split("?key=", 1)[1], key)  # 값 안의 &는 인코딩됨
            self.assertEqual(len(shlex.split(info.command())), 9, key)

    def test_encoded_key_roundtrip(self):
        info = ch.parse_store_url(f"{BASE}?key=a%2Bb%3D")
        self.assertEqual(info.url, f"{BASE}?key=a%2Bb%3D")

    def test_other_params_kept_and_masked(self):
        info = ch.parse_store_url(f"{BASE}?api_key=zz9&key={FAKE_KEY}")
        self.assertTrue(info.ok)
        self.assertEqual(info.url, f"{BASE}?api_key=zz9&key={FAKE_KEY}")
        self.assertEqual(info.display_url, f"{BASE}?api_key=****&key=****")

    def test_port_and_http(self):
        info = ch.parse_store_url(f"http://127.0.0.1:8443/mcp?key={FAKE_KEY}")
        self.assertTrue(info.ok)
        self.assertEqual(info.display_url, "http://127.0.0.1:8443/mcp?key=****")

    def test_repr_has_no_key(self):
        info = ch.parse_store_url(f"{BASE}?key={FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, repr(info))
        self.assertNotIn(FAKE_KEY, str(info))
        self.assertNotIn(FAKE_KEY, info.display_url + info.display_command() + info.reason_text)

    def test_reason_text_has_no_value(self):
        for value in (f"https://h/m p?key={FAKE_KEY}", f"https://h/mcp?key={FAKE_KEY}&key=x"):
            info = ch.parse_store_url(value)
            self.assertNotIn(FAKE_KEY, info.reason_text + repr(info))

    def test_command_builders_reject_unsafe(self):
        with self.assertRaises(ValueError):
            ch.build_mcp_add_command("bad name", f"{BASE}?key=a")
        with self.assertRaises(ValueError):
            ch.build_mcp_add_command("ok", 'https://h/mcp?key=a"; calc; "')
        with self.assertRaises(ValueError):
            ch.build_bundled_windows_command("ok", "https://h/mcp?key=$(x)")

    def test_store_infos(self):
        infos = ch.store_infos({"mcp_url": f"{BASE}?key={FAKE_KEY}", "mcp_url_shared": ""})
        self.assertTrue(infos["personal"].ok)
        self.assertFalse(infos["shared"].ok)
        self.assertEqual(infos["shared"].reason, ch.REASON_NOT_SET)
        self.assertFalse(ch.store_infos(None)["personal"].ok)


class ResourcePathTest(unittest.TestCase):
    def test_source_run(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            path = ch.help_image_path("connect_b1_connectors.png")
        self.assertEqual(path, Path(ch.__file__).resolve().parent / "help_images" / "connect_b1_connectors.png")
        self.assertTrue(path.exists())

    def test_frozen_uses_meipass(self):
        fake = Path("C:/app/_internal") if sys.platform == "win32" else Path("/app/_internal")
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", str(fake), create=True):
            self.assertEqual(ch.help_image_path("x.png"), fake / "help_images" / "x.png")
            self.assertEqual(ch.asset_path("utinfo_ci_white_3x.png"), fake / "assets" / "utinfo_ci_white_3x.png")

    def test_rejects_paths(self):
        for name in ("../config.json", "..", "", "a/b.png", "a\\b.png" if sys.platform == "win32" else "a/../b"):
            with self.assertRaises(ValueError, msg=name):
                ch.help_image_path(name)
            with self.assertRaises(ValueError, msg=name):
                ch.asset_path(name)

    def test_all_referenced_images_exist(self):
        gui_src = (Path(ch.__file__).resolve().parent / "gui.py").read_text(encoding="utf-8")
        names = set(re.findall(r'picture\("([^"]+\.png)"\)', gui_src))
        names |= set(re.findall(r'asset_path\("([^"]+\.png)"\)', gui_src))
        self.assertGreaterEqual(len(names), 10)
        for name in names:
            folder = "assets" if name.startswith("utinfo_ci_") else "help_images"
            self.assertTrue((Path(ch.__file__).resolve().parent / folder / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
