"""self_update 4.0.0(설치 프로그램 방식) 단위 시험 - 네트워크/레지스트리/실제 설치 없이.

실행: python -m unittest discover -s tests -v   (저장소 루트에서, cryptography/requests 필요)
시험용 ed25519 키쌍은 매 실행마다 메모리에서 새로 만든다(파일로 저장하지 않음).
"""
import base64
import copy
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import self_update as su  # noqa: E402

PLACEHOLDER_KEY = "REPLACE_WITH_PUBLIC_KEY"  # 운영 공개키가 내장돼도 "자리표시자" 시험을 유지하기 위한 값
RELEASE_URL = "https://github.com/yuseungil-a11y/qdrant_rag/releases/download/v4.0.1/utinfo_vdr-4.0.1-setup.exe"
SHA = "ab" * 32


def make_key():
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    return key, pub


def make_manifest(key, version="4.0.1", inst_version="4.0.1", url=RELEASE_URL, sha=SHA, sign=True):
    m = {
        "version": version,
        "windows": {
            "path": "releases/windows/utinfo_vdr-4.0.0-win.zip",
            "sha256": "cd" * 32,
            "format": "zip",
            "installer": {"version": inst_version, "url": url, "sha256": sha, "format": "inno"},
        },
    }
    if sign:
        m["windows"]["installer"]["signature"] = base64.b64encode(key.sign(su.installer_signing_payload(m))).decode()
    return m


class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.key, self.pub = make_key()

    def test_valid(self):
        inst = su.validate_installer_entry(make_manifest(self.key), public_key_b64=self.pub)
        self.assertEqual(inst, {"version": "4.0.1", "url": RELEASE_URL, "sha256": SHA})

    def test_tampered_fields(self):
        for field, value in (("url", RELEASE_URL.replace("4.0.1-setup", "4.0.2-setup")),
                             ("sha256", "ef" * 32), ("version", "9.9.9")):
            m = make_manifest(self.key)
            m["windows"]["installer"][field] = value
            with self.assertRaises(su.InstallerEntryError) as cm:
                su.validate_installer_entry(m, public_key_b64=self.pub)
            self.assertEqual(cm.exception.kind, "bad_signature", field)
        m = make_manifest(self.key)
        m["version"] = "4.0.9"  # 최상위 version도 서명 대상
        with self.assertRaises(su.InstallerEntryError) as cm:
            su.validate_installer_entry(m, public_key_b64=self.pub)
        self.assertEqual(cm.exception.kind, "bad_signature")

    def test_wrong_key(self):
        _, other_pub = make_key()
        with self.assertRaises(su.InstallerEntryError) as cm:
            su.validate_installer_entry(make_manifest(self.key), public_key_b64=other_pub)
        self.assertEqual(cm.exception.kind, "bad_signature")

    def test_missing_or_malformed_signature(self):
        with self.assertRaises(su.InstallerEntryError) as cm:
            su.validate_installer_entry(make_manifest(self.key, sign=False), public_key_b64=self.pub)
        self.assertEqual(cm.exception.kind, "no_signature")
        for bad in ("@@@", base64.b64encode(b"x" * 63).decode(), ""):
            m = make_manifest(self.key)
            m["windows"]["installer"]["signature"] = bad
            with self.assertRaises(su.InstallerEntryError) as cm:
                su.validate_installer_entry(m, public_key_b64=self.pub)
            self.assertIn(cm.exception.kind, ("bad_signature", "no_signature"))

    @mock.patch.object(su, "MANIFEST_PUBLIC_KEY_B64", PLACEHOLDER_KEY)
    def test_placeholder_key_is_no_key(self):
        self.assertIsNone(su.load_public_key())  # 저장소의 내장 상수는 자리표시자
        with self.assertRaises(su.InstallerEntryError) as cm:
            su.validate_installer_entry(make_manifest(self.key))
        self.assertEqual(cm.exception.kind, "no_key")
        for bad in ("", "TODO", base64.b64encode(b"x" * 31).decode()):
            self.assertIsNone(su.load_public_key(bad))

    def test_pipe_in_field_rejected(self):
        m = make_manifest(self.key, sign=False)
        m["version"] = "4.0.1|x"
        with self.assertRaises(su.InstallerEntryError):
            su.installer_signing_payload(m)


class InstallerFieldTests(unittest.TestCase):
    def setUp(self):
        self.key, self.pub = make_key()

    def check_invalid(self, **kw):
        m = make_manifest(self.key, sign=kw.get("sha") != "", **kw)
        with self.assertRaises(su.InstallerEntryError) as cm:
            su.validate_installer_entry(m, public_key_b64=self.pub)
        self.assertEqual(cm.exception.kind, "invalid", kw)

    def test_url_rules(self):
        base = "https://github.com/yuseungil-a11y/qdrant_rag/releases/download/v4.0.1/"
        self.check_invalid(url=base + "utinfo_vdr-4.0.1-win.zip")          # .exe 아님
        self.check_invalid(url=base + "setup.exe.zip")
        self.check_invalid(url=base + ".exe")
        self.check_invalid(url="releases/windows/utinfo_vdr-4.0.1-setup.exe")  # 상대경로 불가
        self.check_invalid(url="https://evil.example/yuseungil-a11y/qdrant_rag/releases/x.exe")
        self.check_invalid(url="https://github.com/other/qdrant_rag/releases/download/v1/x.exe")
        self.check_invalid(url="https://github.com/yuseungil-a11y/qdrant_rag/releases/../../other/x.exe")
        self.check_invalid(url="http://github.com/yuseungil-a11y/qdrant_rag/releases/download/v1/x.exe")
        self.check_invalid(url=base + "x.exe?y=1")
        self.check_invalid(url="https://user@github.com/yuseungil-a11y/qdrant_rag/releases/download/v1/x.exe")
        self.check_invalid(url=base + "x%2e.exe")
        # 대문자 .EXE는 허용
        su.validate_installer_entry(make_manifest(self.key, url=base + "SETUP.EXE"), public_key_b64=self.pub)

    def test_sha_and_version_and_format(self):
        self.check_invalid(sha="")
        self.check_invalid(sha="zz" * 32)
        self.check_invalid(inst_version="4.0")
        self.check_invalid(inst_version="4.0.1-beta")
        m = make_manifest(self.key)
        m["windows"]["installer"]["format"] = "msi"
        with self.assertRaises(su.InstallerEntryError):
            su.validate_installer_entry(m, public_key_b64=self.pub)


class InstallStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name) / "앱 폴더"
        self.app.mkdir()
        (self.app / "utinfo_vdr.exe").write_bytes(b"x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_states(self):
        self.assertEqual(su.get_install_state(self.app, registered_dir=None)["state"], "portable")
        (self.app / "unins000.exe").write_bytes(b"x")
        # 레지스트리 없음 + unins000만 있음(복사된 폴더) -> 폴더형
        self.assertEqual(su.get_install_state(self.app, registered_dir=None)["state"], "portable")
        # 레지스트리 = 현재 폴더(끝 역슬래시, 대소문자 차이) -> 설치형
        self.assertEqual(su.get_install_state(self.app, registered_dir=str(self.app).upper() + "\\")["state"], "installed")
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        # 레지스트리가 다른 폴더를 가리키지만 그 폴더에 앱이 없음(지워진 설치) -> 폴더형
        self.assertEqual(su.get_install_state(self.app, registered_dir=str(other))["state"], "portable")
        (other / "utinfo_vdr.exe").write_bytes(b"x")
        self.assertEqual(su.get_install_state(self.app, registered_dir=str(other))["state"], "other_location")

    def test_registry_reader_mocked(self):
        (self.app / "unins000.exe").write_bytes(b"x")
        with mock.patch.object(su, "read_registered_install_dir", return_value=str(self.app) + "\\"):
            self.assertTrue(su.is_installed_mode(self.app))
        with mock.patch.object(su, "read_registered_install_dir", return_value=None):
            self.assertFalse(su.is_installed_mode(self.app))


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.key, self.pub = make_key()

    def decide(self, manifest, state, current="4.0.0", pub=None):
        return su.decide_app_update(manifest, current, {"state": state, "app_dir": "A", "registered_dir": "B"},
                                    public_key_b64=self.pub if pub is None else pub)

    def test_installer_paths(self):
        r = self.decide(make_manifest(self.key), "installed")
        self.assertTrue(r["update_available"])
        self.assertEqual((r["method"], r["installer"]["mode"]), ("installer", "upgrade"))
        r = self.decide(make_manifest(self.key), "portable")
        self.assertEqual((r["method"], r["installer"]["mode"]), ("installer", "convert"))
        # installer.version이 현재보다 높지 않으면 (최상위 version이 높아도) 업데이트 없음 - 브리지 반복 방지
        r = self.decide(make_manifest(self.key, version="4.0.1", inst_version="4.0.0"), "portable")
        self.assertFalse(r["update_available"])
        self.assertIsNone(r["method"])

    def test_bad_signature_blocks_without_zip_fallback(self):
        m = make_manifest(self.key)
        m["windows"]["installer"]["sha256"] = "ef" * 32
        for state in ("portable", "installed"):
            r = self.decide(m, state)
            self.assertFalse(r["update_available"])
            self.assertIsNone(r["method"])
            self.assertTrue(r["blocked"])

    @mock.patch.object(su, "MANIFEST_PUBLIC_KEY_B64", PLACEHOLDER_KEY)
    def test_no_key_blocks(self):
        r = su.decide_app_update(make_manifest(self.key), "3.4.2", {"state": "portable"})  # 내장 자리표시자 키
        self.assertFalse(r["update_available"])
        self.assertIn("공개키", r["blocked"])

    def test_no_installer_field(self):
        # QA M1: installer 항목이 없으면 폴더형도 zip 경로로 가지 않는다(설치형·폴더형 모두 blocked)
        m = {"version": "4.0.1", "windows": {"path": "releases/windows/a.zip", "sha256": SHA, "format": "zip"}}
        for state in ("portable", "installed"):
            r = self.decide(m, state)
            self.assertFalse(r["update_available"], state)
            self.assertIsNone(r["method"], state)
            self.assertIn("설치 프로그램 항목", r["blocked"], state)
            # 최상위 version이 현재보다 높지 않으면 조용히 최신(구 manifest 그대로인 정상 상태)
            r = self.decide(m, state, current="4.0.1")
            self.assertFalse(r["update_available"])
            self.assertIsNone(r["blocked"])

    @mock.patch.object(su, "MANIFEST_PUBLIC_KEY_B64", PLACEHOLDER_KEY)
    def test_no_installer_field_placeholder_key_is_no_key(self):
        # 공개키가 자리표시자인 개발 빌드: installer가 없어도 zip으로 가지 않고 no_key 사유로 막는다
        m = {"version": "4.0.1", "windows": {"path": "releases/windows/a.zip", "sha256": SHA, "format": "zip"}}
        for state in ("portable", "installed"):
            r = su.decide_app_update(m, "4.0.0", {"state": state})  # 내장 자리표시자 키
            self.assertFalse(r["update_available"])
            self.assertIsNone(r["method"])
            self.assertIn("공개키", r["blocked"])

    def test_m1_repro_installer_removed_from_signed_manifest(self):
        """QA M1 재현: 정상 서명된 manifest에서 installer 항목만 지우고 version/path를 바꾸면, 예전엔
        폴더형이 서명 확인 없는 zip 경로(method=zip)로 갔다. 이제는 blocked여야 한다."""
        m = make_manifest(self.key)
        su.validate_installer_entry(m, public_key_b64=self.pub)  # 원본은 정상 서명
        tampered = copy.deepcopy(m)
        del tampered["windows"]["installer"]
        tampered["version"] = "9.9.9"
        tampered["windows"]["path"] = "releases/windows/utinfo_vdr-9.9.9-win.zip"
        tampered["windows"]["sha256"] = "ee" * 32
        for current in ("4.0.0", "4.0.1"):
            r = self.decide(tampered, "portable", current=current)
            self.assertFalse(r["update_available"])
            self.assertIsNone(r["method"])
            self.assertNotEqual(r["method"], "zip")
            self.assertTrue(r["blocked"])

    def test_decide_never_returns_zip(self):
        manifests = [
            make_manifest(self.key),
            make_manifest(self.key, inst_version="4.0.0"),
            {"version": "5.0.0", "windows": {"path": "releases/windows/a.zip", "sha256": SHA, "format": "zip"}},
        ]
        for m in manifests:
            for state in ("portable", "installed", "other_location"):
                for pub in (self.pub, "TODO"):
                    r = self.decide(m, state, pub=pub)
                    self.assertNotEqual(r["method"], "zip", (m, state, pub))

    def test_zip_update_function_unreachable_in_4x(self):
        self.assertFalse(su.LEGACY_ZIP_UPDATE_ENABLED)
        with mock.patch.object(su.sys, "frozen", True, create=True), \
                mock.patch.object(su, "get_install_state", return_value={"state": "portable"}), \
                mock.patch.object(su, "fetch_update_zip", side_effect=AssertionError("다운로드되면 안 됨")):
            with self.assertRaises(RuntimeError) as cm:
                su.download_and_apply_app_update({"path": "releases/windows/a.zip", "sha256": SHA})
            self.assertIn("zip 교체", str(cm.exception))

    def test_other_location(self):
        r = self.decide(make_manifest(self.key), "other_location")
        self.assertFalse(r["update_available"])
        self.assertTrue(r["blocked"])

    def test_zip_path_refused_when_installed(self):
        with mock.patch.object(su.sys, "frozen", True, create=True), \
                mock.patch.object(su, "get_install_state", return_value={"state": "installed"}):
            with self.assertRaises(RuntimeError) as cm:
                su.download_and_apply_app_update({"path": "releases/windows/a.zip", "sha256": SHA})
            self.assertIn("zip 교체", str(cm.exception))


class CommandTests(unittest.TestCase):
    def test_command_exact(self):
        cmd = su.build_installer_command(r"C:\Users\u\벡터 앱\_update\utinfo_vdr-4.0.1-setup.exe",
                                         "C:\\Users\\u\\벡터 앱\\", r"C:\Users\u\벡터 앱\_update\setup-4.0.1.log")
        self.assertEqual(cmd, '"C:\\Users\\u\\벡터 앱\\_update\\utinfo_vdr-4.0.1-setup.exe" /SILENT /SUPPRESSMSGBOXES '
                              '/NORESTART /NOCANCEL /SP- /RELAUNCH=1 /DIR="C:\\Users\\u\\벡터 앱" '
                              '/LOG="C:\\Users\\u\\벡터 앱\\_update\\setup-4.0.1.log"')
        self.assertNotIn("NOCLOSEAPPLICATIONS", cmd)

    def test_command_rejects_quotes(self):
        with self.assertRaises(RuntimeError):
            su.build_installer_command('C:\\a"b\\s.exe', "C:\\x", "C:\\l.log")


class FakeProc:
    def __init__(self, exit_code=None):
        self.exit_code = exit_code

    def wait(self, timeout=None):
        if self.exit_code is None:
            raise subprocess.TimeoutExpired("setup", timeout)
        return self.exit_code


class RunInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name) / "벡터 등록 (테스트)"
        self.app.mkdir()
        (self.app / "utinfo_vdr.exe").write_bytes(b"x")
        self.upd = self.app / "_update"
        self.upd.mkdir()
        self.setup = self.upd / "utinfo_vdr-4.0.1-setup.exe"
        self.setup.write_bytes(b"installer-bytes")
        self.inst = {"version": "4.0.1", "sha256": hashlib.sha256(b"installer-bytes").hexdigest()}
        self.reg = mock.patch.object(su, "read_registered_install_dir", return_value=None)
        self.reg.start()

    def tearDown(self):
        self.reg.stop()
        self.tmp.cleanup()

    def run_it(self, popen):
        return su.run_installer_and_exit(self.setup, self.inst, "4.0.0", app_dir=self.app, popen=popen,
                                         early_exit_wait=0.01)

    def test_success_writes_marker_and_command(self):
        calls = []
        proc = self.run_it(lambda cmd, **kw: calls.append((cmd, kw)) or FakeProc(None))
        self.assertIsInstance(proc, FakeProc)
        cmd, kw = calls[0]
        self.assertIsInstance(cmd, str)
        self.assertTrue(cmd.startswith(f'"{self.setup}" /SILENT'))
        self.assertIn(f'/DIR="{self.app}"', cmd)
        marker = json.loads((self.upd / "pending.json").read_text(encoding="utf-8"))
        self.assertEqual(set(marker), {"target_version", "from_version", "installer", "log", "started_at"})
        self.assertEqual((marker["target_version"], marker["from_version"]), ("4.0.1", "4.0.0"))
        self.assertEqual(marker["log"], str(self.upd / "setup-4.0.1.log"))

    def test_popen_exception_removes_marker(self):
        def boom(cmd, **kw):
            raise OSError("blocked by policy")
        with self.assertRaises(RuntimeError):
            self.run_it(boom)
        self.assertFalse((self.upd / "pending.json").exists())
        self.assertTrue(self.setup.exists())

    def test_early_exit_removes_marker(self):
        with self.assertRaises(RuntimeError) as cm:
            self.run_it(lambda cmd, **kw: FakeProc(1))
        self.assertIn("종료코드 1", str(cm.exception))
        self.assertFalse((self.upd / "pending.json").exists())

    def test_hash_mismatch_refused_before_marker(self):
        self.setup.write_bytes(b"tampered")
        with self.assertRaises(RuntimeError):
            self.run_it(lambda cmd, **kw: self.fail("실행되면 안 됨"))
        self.assertFalse((self.upd / "pending.json").exists())

    def test_setup_outside_update_dir_refused(self):
        other = self.app / "utinfo_vdr-4.0.1-setup.exe"
        other.write_bytes(b"installer-bytes")
        with self.assertRaises(RuntimeError):
            su.run_installer_and_exit(other, self.inst, "4.0.0", app_dir=self.app,
                                      popen=lambda cmd, **kw: self.fail("실행되면 안 됨"))

    def test_forbidden_dir_preflight(self):
        with mock.patch.dict(os.environ, {"ProgramFiles": self.tmp.name}):
            with self.assertRaises(RuntimeError) as cm:
                self.run_it(lambda cmd, **kw: self.fail("실행되면 안 됨"))
        self.assertIn("Program Files", str(cm.exception))
        long_dir = Path(self.tmp.name) / ("x" * 160)
        long_dir.mkdir()
        (long_dir / "utinfo_vdr.exe").write_bytes(b"x")
        self.assertIn("너무 깁니다", su.check_installer_preflight(long_dir))
        self.assertIn("공간", su.check_installer_preflight(self.app, need_free=10**18))

    def test_mapped_network_drive_refused(self):
        # QA m3: GetDriveTypeW == DRIVE_REMOTE(매핑 네트워크 드라이브)면 거부
        with mock.patch.object(su, "_drive_type", return_value=su._DRIVE_REMOTE):
            self.assertIn("네트워크", su.check_installer_preflight(self.app))
        with mock.patch.object(su, "_drive_type", return_value=3):  # DRIVE_FIXED
            self.assertIsNone(su.check_installer_preflight(self.app, need_free=0))
        self.assertFalse(su._is_remote_drive("relative\\path"))
        if sys.platform == "win32":  # 실제 API: 시스템 드라이브는 로컬
            self.assertNotEqual(su._drive_type(os.environ.get("SystemDrive", "C:") + "\\"), su._DRIVE_REMOTE)

    def test_other_location_refused(self):
        other = Path(self.tmp.name) / "installed"
        other.mkdir()
        (other / "utinfo_vdr.exe").write_bytes(b"x")
        with mock.patch.object(su, "read_registered_install_dir", return_value=str(other)):
            with self.assertRaises(RuntimeError):
                self.run_it(lambda cmd, **kw: self.fail("실행되면 안 됨"))


class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name)
        self.upd = self.app / "_update"
        self.upd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write_marker(self, target="4.0.1"):
        inst = self.upd / f"utinfo_vdr-{target}-setup.exe"
        inst.write_bytes(b"x")
        (self.upd / "pending.json").write_text(json.dumps({
            "target_version": target, "from_version": "4.0.0", "installer": str(inst),
            "log": str(self.upd / f"setup-{target}.log"), "started_at": "2026-12-10T00:00:00"}), encoding="utf-8")
        return inst

    def test_success(self):
        inst = self.write_marker()
        (self.upd / "dl_abc.part").write_bytes(b"x")
        for i in range(5):
            p = self.upd / f"setup-4.0.{i}.log"
            p.write_text("log")
            os.utime(p, (time.time() - 100 + i, time.time() - 100 + i))
        r = su.process_pending_update("4.0.1", app_dir=self.app)
        self.assertEqual(r["result"], "success")
        self.assertFalse((self.upd / "pending.json").exists())
        self.assertFalse(inst.exists())
        self.assertFalse((self.upd / "dl_abc.part").exists())
        self.assertEqual(sorted(p.name for p in self.upd.glob("setup-*.log")),
                         ["setup-4.0.2.log", "setup-4.0.3.log", "setup-4.0.4.log"])

    def test_failure_keeps_installer(self):
        inst = self.write_marker()
        r = su.process_pending_update("4.0.0", app_dir=self.app)
        self.assertEqual((r["result"], r["installer_exists"]), ("failure", True))
        self.assertFalse((self.upd / "pending.json").exists())  # 안내는 한 번만
        self.assertTrue(inst.exists())                         # 재설치용 보존
        self.assertIsNone(su.process_pending_update("4.0.0", app_dir=self.app))
        self.assertTrue(inst.exists())

    def test_invalid_marker(self):
        (self.upd / "pending.json").write_text("{broken", encoding="utf-8")
        self.assertIsNone(su.process_pending_update("4.0.0", app_dir=self.app))
        self.assertFalse((self.upd / "pending.json").exists())

    def test_bridge_flag(self):
        (self.app / "utinfo_vdr.exe").write_bytes(b"x")
        with mock.patch.object(su, "read_registered_install_dir", return_value=None):
            self.assertTrue(su.should_show_bridge_notice(self.app))
            su.mark_bridge_notice_shown(self.app)
            self.assertFalse(su.should_show_bridge_notice(self.app))


class FetchTests(unittest.TestCase):
    """로컬 HTTP 서버 + 허용 접두사 주입(allowed_release 인자)으로 fetch_installer 시험."""

    @classmethod
    def setUpClass(cls):
        cls.payload = os.urandom(300_000)
        payload = cls.payload

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith(".exe"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *a):
                pass

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.allowed = ("http", "127.0.0.1", cls.port, "/yuseungil-a11y/qdrant_rag/releases/")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name) / "한글 앱"
        self.app.mkdir()
        (self.app / "utinfo_vdr.exe").write_bytes(b"x")

    def tearDown(self):
        self.tmp.cleanup()

    def url(self, name="utinfo_vdr-4.0.1-setup.exe"):
        return f"http://127.0.0.1:{self.port}/yuseungil-a11y/qdrant_rag/releases/download/v4.0.1/{name}"

    def test_download_ok(self):
        inst = {"version": "4.0.1", "url": self.url(), "sha256": hashlib.sha256(self.payload).hexdigest()}
        path = su.fetch_installer(inst, app_dir=self.app, allowed_release=self.allowed)
        self.assertEqual(path, self.app / "_update" / "utinfo_vdr-4.0.1-setup.exe")
        self.assertEqual(path.read_bytes(), self.payload)
        self.assertEqual(list((self.app / "_update").glob("*.part")), [])

    def test_hash_mismatch_cleans_part(self):
        inst = {"version": "4.0.1", "url": self.url(), "sha256": "00" * 32}
        with self.assertRaises(RuntimeError):
            su.fetch_installer(inst, app_dir=self.app, allowed_release=self.allowed)
        self.assertEqual(list((self.app / "_update").iterdir()), [])

    def test_non_exe_and_default_allowlist(self):
        inst = {"version": "4.0.1", "url": self.url("a.zip"), "sha256": "00" * 32}
        with self.assertRaises(RuntimeError):
            su.fetch_installer(inst, app_dir=self.app, allowed_release=self.allowed)
        # 기본 허용목록(github.com)으로는 로컬 주소 거부 - 제품 코드에 우회 경로 없음
        inst = {"version": "4.0.1", "url": self.url(), "sha256": hashlib.sha256(self.payload).hexdigest()}
        with self.assertRaises(RuntimeError):
            su.fetch_installer(inst, app_dir=self.app)


class SignToolTests(unittest.TestCase):
    def test_sign_tool_roundtrip_and_repo_refusal(self):
        sys.path.insert(0, str(Path(su.__file__).parent / "tools"))
        import sign_manifest
        with tempfile.TemporaryDirectory() as d:
            keydir = Path(d) / "keys"
            with mock.patch("builtins.print"):
                sign_manifest.main(["genkey", "--out-dir", str(keydir), "--no-passphrase"])
            pub = (keydir / sign_manifest.PUBLIC_KEY_NAME).read_text().strip()
            key, _ = make_key()
            m = make_manifest(key, sign=False)
            # sign은 windows.path의 브리지 zip이 manifest 기준 저장소에 실제로 있는지 확인한다(QA m6)
            (Path(d) / "releases" / "windows").mkdir(parents=True)
            (Path(d) / "releases" / "windows" / "utinfo_vdr-4.0.0-win.zip").write_bytes(b"zip")
            mpath = Path(d) / "releases" / "manifest.json"
            mpath.write_text(json.dumps(m), encoding="utf-8")
            with mock.patch("builtins.print"):
                sign_manifest.main(["sign", "--key", str(keydir / sign_manifest.PRIVATE_KEY_NAME),
                                    "--manifest", str(mpath), "--write"])
            signed = json.loads(mpath.read_text(encoding="utf-8"))
            su.validate_installer_entry(signed, public_key_b64=pub)
            with self.assertRaises(SystemExit):  # 저장소 안 키 폴더 거부
                sign_manifest.main(["genkey", "--out-dir", str(Path(su.__file__).parent / "keys_test"),
                                    "--no-passphrase"])
            self.assertFalse((Path(su.__file__).parent / "keys_test").exists())

    def test_sign_refuses_mismatch(self):
        """QA m6: 최상위 version != installer.version, windows.path 형식/존재/버전 문제면 --allow-mismatch 없이 서명 거부."""
        sys.path.insert(0, str(Path(su.__file__).parent / "tools"))
        import sign_manifest
        with tempfile.TemporaryDirectory() as d:
            keydir = Path(d) / "keys"
            with mock.patch("builtins.print"):
                sign_manifest.main(["genkey", "--out-dir", str(keydir), "--no-passphrase"])
            keyfile = str(keydir / sign_manifest.PRIVATE_KEY_NAME)
            win = Path(d) / "releases" / "windows"
            win.mkdir(parents=True)
            (win / "utinfo_vdr-4.0.0-win.zip").write_bytes(b"zip")
            mpath = Path(d) / "releases" / "manifest.json"
            key, _ = make_key()

            def bad(mutate):
                m = make_manifest(key, sign=False)
                mutate(m)
                return m

            cases = {
                "version": bad(lambda m: m.update(version="4.0.2")),
                "path_format": bad(lambda m: m["windows"].update(path="releases/windows/evil.zip")),
                "path_url": bad(lambda m: m["windows"].update(
                    path="https://github.com/yuseungil-a11y/qdrant_rag/releases/download/v4.0.0/utinfo_vdr-4.0.0-win.zip")),
                "path_missing": bad(lambda m: m["windows"].update(path="releases/windows/utinfo_vdr-3.9.9-win.zip")),
                "bridge_newer": bad(lambda m: m["windows"].update(path="releases/windows/utinfo_vdr-4.0.2-win.zip")),
                "zip_sha": bad(lambda m: m["windows"].update(sha256="")),
            }
            (win / "utinfo_vdr-4.0.2-win.zip").write_bytes(b"zip")  # 존재는 하지만 installer(4.0.1)보다 높음
            for name, m in cases.items():
                mpath.write_text(json.dumps(m), encoding="utf-8")
                with mock.patch("builtins.print"), self.assertRaises(SystemExit, msg=name):
                    sign_manifest.main(["sign", "--key", keyfile, "--manifest", str(mpath), "--write"])
                self.assertNotIn("signature", json.loads(mpath.read_text(encoding="utf-8"))["windows"]["installer"], name)
            # 의도한 경우 --allow-mismatch로 서명 가능
            mpath.write_text(json.dumps(cases["version"]), encoding="utf-8")
            with mock.patch("builtins.print"):
                sign_manifest.main(["sign", "--key", keyfile, "--manifest", str(mpath), "--write", "--allow-mismatch"])
            self.assertIn("signature", json.loads(mpath.read_text(encoding="utf-8"))["windows"]["installer"])


if __name__ == "__main__":
    unittest.main()
