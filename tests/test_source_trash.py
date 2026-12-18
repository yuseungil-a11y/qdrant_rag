"""4.5.0 - 등록 후 원본 휴지통 이동(source_trash.py).

OS 호출은 가짜로 바꿔 넣는다: 가짜 휴지통은 시험용 임시 폴더 안의 "bin" 폴더로 옮기기만 한다. 이 시험은 자기 임시 폴더 밖의
어떤 것도 지우거나 옮기지 않는다. 실제 Windows 휴지통 이동 시험은 하나뿐이며 환경변수 UTVDR_REAL_RECYCLE_TEST=1일 때만
돈다(임시 파일 1개를 실제 휴지통으로 보내고 $Recycle.Bin의 $I 기록으로 확인 - 매번 휴지통에 쌓이지 않게 기본은 건너뜀).

실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402,F401
import source_trash as st  # noqa: E402


def make_junction(link: Path, target: Path) -> bool:
    """Windows 정션(관리자 권한 불필요) 또는 다른 OS의 심볼릭 링크. 만들 수 없으면 False."""
    try:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except (OSError, AttributeError):
        return False


class FakeBin:
    """가짜 휴지통: 시험 임시 폴더 안 bin/으로 옮긴다(기록만 남김)."""

    def __init__(self, root: Path, fail_names=()):
        self.dir = root / "bin"
        self.dir.mkdir()
        self.calls = []
        self.fail_names = set(fail_names)

    def recycle(self, paths):
        self.calls.append([Path(p) for p in paths])
        for i, p in enumerate(paths):
            if Path(p).name in self.fail_names:
                continue
            shutil.move(str(p), str(self.dir / f"{len(self.calls)}_{i}_{Path(p).name}"))

    @staticmethod
    def can(path, size):
        return None


class TrashTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.bin = FakeBin(self.tmp)
        self.protected = st.Protected(no_ancestor=[self.tmp / "home"], no_inside=[self.tmp / "app"])

    def tearDown(self):
        self.tmpdir.cleanup()

    def _file(self, rel, text="x"):
        p = self.work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def _status(self, mapping):
        return {st._key(p): s for p, s in mapping.items()}

    def _run(self, targets, files, status, can=None):
        return st.trash_after_registration(targets, files, self._status(status), self.protected,
                                           can_recycle=can or self.bin.can, recycle=self.bin.recycle)


class PlanTest(TrashTestBase):
    def test_folder_all_handled_trashed_as_folder(self):
        a, b = self._file("d/a.txt"), self._file("d/sub/b.md", "")
        folder = self.work / "d"
        lines = self._run([folder], [a, b], {a: st.FILE_OK, b: st.FILE_EMPTY})
        self.assertFalse(folder.exists())
        self.assertEqual(len(self.bin.calls), 1)
        self.assertEqual(self.bin.calls[0], [folder])
        text = "\n".join(lines)
        self.assertIn("이동함(폴더)", text)
        self.assertIn("빈 파일", text)  # 빈 파일도 함께 옮겼다고 명시

    def test_failed_files_kept_folder_kept_others_trashed(self):
        a, bad, nr = self._file("d/a.txt"), self._file("d/bad.pdf"), self._file("d/later.txt")
        folder = self.work / "d"
        lines = self._run([folder], [a, bad, nr], {a: st.FILE_OK, bad: st.FILE_FAILED, nr: st.FILE_NOT_RUN})
        self.assertTrue(folder.exists())
        self.assertFalse(a.exists())
        self.assertTrue(bad.exists())
        self.assertTrue(nr.exists())
        text = "\n".join(lines)
        self.assertIn("[실패 파일 다시 시도]에 쓰도록 남김", text)
        self.assertIn("폴더는 남김", text)

    def test_partial_kept(self):
        a = self._file("p.txt")
        self._run([a], [a], {a: st.FILE_PARTIAL})
        self.assertTrue(a.exists())
        self.assertEqual(self.bin.calls, [])

    def test_new_file_after_collection_kept(self):
        a = self._file("d/a.txt")
        new = self._file("d/new.txt")  # 등록 목록에 없음
        folder = self.work / "d"
        lines = self._run([folder], [a], {a: st.FILE_OK})
        self.assertTrue(new.exists())
        self.assertFalse(a.exists())
        self.assertTrue(folder.exists())
        self.assertIn("새로 생긴 파일", "\n".join(lines))

    def test_individual_files(self):
        a, b = self._file("a.txt"), self._file("b.txt")
        c = self._file("c.txt")  # 놓았지만 목록에 없음(예: 등록 전에 지워졌다 다시 생김)
        self._run([a, b, c], [a, b], {a: st.FILE_OK, b: st.FILE_FAILED})
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())
        self.assertTrue(c.exists())

    def test_junction_inside_folder_not_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        secret = outside / "keep.txt"
        secret.write_text("must stay", encoding="utf-8")
        a = self._file("d/a.txt")
        folder = self.work / "d"
        link = folder / "link"
        if not make_junction(link, outside):
            self.skipTest("정션/링크를 만들 수 없음")
        via_link = link / "keep.txt"  # register의 rglob은 이 경로로 모을 수 있다
        lines = self._run([folder], [a, via_link], {a: st.FILE_OK, via_link: st.FILE_OK})
        self.assertTrue(secret.exists())
        self.assertFalse(a.exists())
        self.assertTrue(folder.exists())  # 폴더 통째 이동 안 함
        for call in self.bin.calls:
            for p in call:
                self.assertNotIn("link", p.parts)
        self.assertIn("링크", "\n".join(lines))

    def test_dropped_link_itself_refused(self):
        outside = self.tmp / "outside2"
        outside.mkdir()
        (outside / "x.txt").write_text("x", encoding="utf-8")
        link = self.work / "lnk"
        if not make_junction(link, outside):
            self.skipTest("정션/링크를 만들 수 없음")
        self._run([link], [link / "x.txt"], {link / "x.txt": st.FILE_OK})
        self.assertTrue((outside / "x.txt").exists())
        self.assertEqual(self.bin.calls, [])

    def test_cannot_recycle_keeps_and_logs_reason(self):
        a = self._file("a.txt")
        lines = self._run([a], [a], {a: st.FILE_OK}, can=lambda p, s: "네트워크 드라이브라 남김")
        self.assertTrue(a.exists())
        self.assertEqual(self.bin.calls, [])
        self.assertIn("네트워크 드라이브라 남김", "\n".join(lines))

    def test_recycle_failure_reported_per_item(self):
        a, b = self._file("a.txt"), self._file("b.txt")
        self.bin.fail_names = {"b.txt"}
        lines = self._run([a, b], [a, b], {a: st.FILE_OK, b: st.FILE_OK})
        self.assertFalse(a.exists())
        self.assertTrue(b.exists())
        self.assertIn("옮기지 못함", "\n".join(lines))

    def test_recycle_exception_keeps(self):
        a = self._file("a.txt")

        def boom(paths):
            raise st.RecycleUnavailable("취소됨")
        lines = st.trash_after_registration([a], [a], self._status({a: st.FILE_OK}), self.protected,
                                           can_recycle=FakeBin.can, recycle=boom)
        self.assertTrue(a.exists())
        self.assertIn("취소됨", "\n".join(lines))

    def test_unsupported_os_keeps_everything(self):
        a = self._file("a.txt")
        with mock.patch.object(st, "platform_functions", return_value=(None, None)):
            plan = st.build_plan([a], [a], self.protected, self._status({a: st.FILE_OK}))
            report = st.execute_plan(plan)
        self.assertTrue(a.exists())
        self.assertIn("지원하지 않아", report.kept[0][1])


class RefuseTest(TrashTestBase):
    def test_protected_locations(self):
        home = self.tmp / "home"
        (home / "Desktop" / "proj").mkdir(parents=True)
        (self.tmp / "app" / "data").mkdir(parents=True)
        self.assertIsNotNone(st.refuse_reason(home, self.protected))                    # 홈 자체
        self.assertIsNotNone(st.refuse_reason(self.tmp, self.protected))                # 홈의 상위
        self.assertIsNone(st.refuse_reason(home / "Desktop" / "proj", self.protected))  # 하위는 허용
        self.assertIsNotNone(st.refuse_reason(self.tmp / "app" / "data", self.protected))  # 프로그램 폴더 안
        self.assertIsNotNone(st.refuse_reason(self.tmp / "app", self.protected))

    def test_default_protected_has_desktop_documents_downloads(self):
        prot = st.default_protected(app_dir=self.tmp / "app", data_dirs=[self.tmp / "app" / "incoming"],
                                    exe_dir=self.tmp / "app")
        home = Path.home()
        for sub in ("Desktop", "Documents", "Downloads"):
            self.assertIsNotNone(st.refuse_reason(home / sub, prot) if (home / sub).exists() else "x")
        self.assertIsNotNone(st.refuse_reason(home, prot))
        self.assertIsNotNone(st.refuse_reason(Path(home.anchor), prot))  # 드라이브 루트
        (self.tmp / "app").mkdir()
        cfg = self.tmp / "app" / "config.json"
        cfg.write_text("{}", encoding="utf-8")  # 시험 임시 폴더 안 가짜 파일(열지 않음)
        self.assertIsNotNone(st.refuse_reason(cfg, prot))

    def test_unc_refused(self):
        self.assertIn("네트워크", st.refuse_reason(Path(r"\\server\share\x"), self.protected))

    def test_missing_refused(self):
        self.assertIsNotNone(st.refuse_reason(self.work / "nope", self.protected))


class SummaryTest(unittest.TestCase):
    def _o(self, name, stored=0, error=None, stopped=False, read_failed=False, failed_items=None, skip=None,
           **flags):
        counter = {"stored": stored, "by_store": {"t": stored}, "failed_items": failed_items or {}, "uncertain": set()}
        if read_failed:
            counter["read_failed"] = True
        if skip:
            counter["skip_reason"] = skip
        counter.update(flags)
        o = {"path": Path(name), "counter": counter, "error": error, "tools": ["t"]}
        if stopped:
            o["stopped"] = True
        return o

    def test_statuses_and_retry_candidates(self):
        files = [Path(n) for n in ("ok.txt", "skip.xyz", "fail.txt", "readfail.docx", "part.txt", "stopped.txt",
                                   "notrun.txt", "retried.txt")]
        report = {"files": files, "retried_ok": {Path("retried.txt")}, "outcomes": [
            self._o("ok.txt", stored=3), self._o("skip.xyz", skip="unsupported"), self._o("fail.txt", error=TimeoutError("t")),
            self._o("readfail.docx", read_failed=True), self._o("part.txt", stored=2, failed_items={"t": 1}),
            self._o("stopped.txt", stopped=True), self._o("retried.txt", error=TimeoutError("t")),
        ]}
        status, ok = st.summarize_run(report, register.classify_outcome)
        get = lambda n: status[st._key(Path(n))]  # noqa: E731
        self.assertEqual(get("ok.txt"), st.FILE_OK)
        self.assertEqual(get("skip.xyz"), st.FILE_SKIPPED)
        self.assertEqual(get("fail.txt"), st.FILE_FAILED)
        self.assertEqual(get("readfail.docx"), st.FILE_FAILED)
        self.assertEqual(get("part.txt"), st.FILE_PARTIAL)
        self.assertEqual(get("stopped.txt"), st.FILE_NOT_RUN)
        self.assertEqual(get("notrun.txt"), st.FILE_NOT_RUN)
        self.assertEqual(get("retried.txt"), st.FILE_OK)
        self.assertEqual(ok, 2)
        retry, partial = st.retry_candidates(files, status)
        self.assertEqual([p.name for p in retry], ["fail.txt", "readfail.docx", "stopped.txt", "notrun.txt"])
        self.assertEqual([p.name for p in partial], ["part.txt"])

    def test_decide_skip_all(self):
        self.assertIn("중지", st.decide_skip_all(True, False, 5))
        self.assertIn("오류", st.decide_skip_all(False, True, 5))
        self.assertIn("하나도", st.decide_skip_all(False, False, 0))
        self.assertIsNone(st.decide_skip_all(False, False, 1))


@unittest.skipUnless(sys.platform == "win32", "Windows 전용")
class WindowsPrecheckTest(unittest.TestCase):
    """win_can_recycle - OS 호출(_win_volume_info·레지스트리)은 가짜. 실제로 아무것도 옮기지 않는다."""

    def _can(self, drive_type=3, nuke=None, max_mb=100, size=1, policy=None, vol=10 * 1024 ** 3, path=None):
        def reg(hive, subkey, name):
            if name == "NukeOnDelete":
                return nuke if "Volume" in subkey else None
            if name == "MaxCapacity":
                return max_mb
            if name == "NoRecycleFiles":
                return policy
            return None
        with mock.patch.object(st, "_win_volume_info", return_value=("X:\\", drive_type, "{g}", vol)), \
                mock.patch.object(st, "_win_reg_dword", side_effect=reg):
            return st.win_can_recycle(Path(path or tempfile.gettempdir()) / "a.txt", size)

    def test_fixed_ok(self):
        self.assertIsNone(self._can())

    def test_removable_network_refused(self):
        self.assertIn("이동식", self._can(drive_type=2))
        self.assertIn("네트워크", self._can(drive_type=4))

    def test_nuke_and_policy_refused(self):
        self.assertIn("바로 삭제", self._can(nuke=1))
        self.assertIn("정책", self._can(policy=1))

    def test_too_large_refused(self):
        self.assertIn("최대 크기", self._can(max_mb=1, size=2 * 1024 * 1024))
        self.assertIn("최대 크기", self._can(max_mb=None, size=10 * 1024 ** 3, vol=100 * 1024 ** 3))

    def test_unc_and_long_path_refused(self):
        self.assertIn("네트워크", st.win_can_recycle(Path(r"\\server\share\a.txt"), 1))
        long_path = Path(tempfile.gettempdir()) / ("x" * 300)
        self.assertIn("너무 길어", st.win_can_recycle(long_path, 1))

    def test_real_volume_info_of_temp_is_fixed(self):
        root, drive_type, _guid, size = st._win_volume_info(tempfile.gettempdir())  # 읽기만
        self.assertEqual(drive_type, 3, root)
        self.assertTrue(size)


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("UTVDR_REAL_RECYCLE_TEST") == "1",
                     "실제 휴지통 시험은 UTVDR_REAL_RECYCLE_TEST=1일 때만(Windows)")
class RealRecycleTest(unittest.TestCase):
    def test_one_temp_file_goes_to_recycle_bin(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "utvdr_recycle_probe.txt"
            f.write_text("utinfo_vdr recycle probe", encoding="utf-8")
            self.assertIsNone(st.win_can_recycle(f, f.stat().st_size))
            st.win_recycle([f])
            self.assertFalse(f.exists())
            self.assertTrue(_in_recycle_bin(f), "휴지통($Recycle.Bin)에서 기록을 찾지 못함")


def _in_recycle_bin(path: Path) -> bool:
    """$Recycle.Bin\\<SID>\\$I* 기록(원래 경로가 UTF-16으로 들어 있음)에서 찾는다 - 읽기만."""
    import subprocess
    sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout
    sid = sid.strip().split(",")[-1].strip('"')
    bin_dir = Path(path.anchor) / "$Recycle.Bin" / sid
    want = str(path).lower()
    for info in bin_dir.glob("$I*"):
        try:
            raw = info.read_bytes()
        except OSError:
            continue
        if len(raw) > 28 and raw[28:].decode("utf-16-le", "ignore").rstrip("\0").lower() == want:
            return True
    return False


if __name__ == "__main__":
    unittest.main()
