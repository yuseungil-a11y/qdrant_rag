"""4.5.0 QA 지적 회귀 시험(H1, M1, M2, L1, L2, L4~L7, L9).

네트워크 없음(가짜 MCP 세션), 휴지통 OS 호출은 가짜(시험 임시 폴더 안에서만 옮김). 실제 휴지통·실제 설정 파일은 쓰지 않는다.
실행: build\\venv-release\\Scripts\\python.exe -m unittest discover -s tests
"""
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402
from test_upload_stop import FakeSession, _lines, _ok  # noqa: E402
from test_gui_store_keys_retry import FAIL, NOT_SET, OK, SyncThread, make_app  # noqa: E402
import gui  # noqa: E402
import source_trash as st  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.dir = Path(self.tmpdir.name)
        self.session = FakeSession(respond=lambda n, name, args: _ok())
        session = self.session

        async def open_sessions(stack, targets):
            return [(session, tool) for tool, _url in targets]

        async def no_wait(delay):
            return False
        for p in (mock.patch.object(register, "EXTRACTED_TEXT_DIR", self.dir / "dump"),
                  mock.patch.object(register, "IMAGES_DIR", self.dir / "img"),
                  mock.patch.object(register, "STORE_RETRY_DELAY", 0),
                  mock.patch.object(register, "PROCESS_IMAGES", False),
                  mock.patch.object(register, "MCP_URL", "https://h.test/mcp?key=a"),
                  mock.patch.object(register, "MCP_URL_SHARED", ""),
                  mock.patch.object(register, "_open_store_sessions", open_sessions),
                  mock.patch.object(register, "_wait_retry_or_stop", no_wait)):
            p.start()
            self.addCleanup(p.stop)

    def _main(self, targets, **kw):
        report = {}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            asyncio.run(register.main(targets, run_report=report, **kw))
        return report, out.getvalue()

    def _bin(self):
        moved = []
        bin_dir = self.dir / "bin"
        bin_dir.mkdir(exist_ok=True)

        def recycle(paths):
            for p in paths:
                moved.append(Path(p).name)
                Path(p).rename(bin_dir / f"{len(moved)}_{Path(p).name}")
        return moved, recycle


class H1ConversionTest(_Base):
    """.ppt/.doc 변환·읽기 실패는 '실패'(남김·다시 시도), 완료로 보이지 않음. 건너뜀은 허용 목록만."""

    def _status(self, report):
        status, _ok_n = st.summarize_run(report, register.classify_outcome)
        return status

    def test_ppt_doc_without_libreoffice_failed_and_retryable(self):
        ppt, doc = self.dir / "발표.ppt", self.dir / "old.doc"
        ppt.write_bytes(b"\xd0\xcf\x11\xe0fake")
        doc.write_bytes(b"\xd0\xcf\x11\xe0fake")
        good = self.dir / "ok.txt"
        good.write_text(_lines(2), encoding="utf-8")

        def no_antiword(*a, **k):
            raise FileNotFoundError("antiword")
        with mock.patch.object(register, "SOFFICE_CMD", None), mock.patch.object(register.subprocess, "run", no_antiword):
            report, out = self._main([ppt, doc, good])
        status = self._status(report)
        self.assertEqual(status[st._key(ppt)], st.FILE_FAILED)
        self.assertEqual(status[st._key(doc)], st.FILE_FAILED)
        self.assertEqual(status[st._key(good)], st.FILE_OK)
        self.assertNotIn("등록 완료: 발표.ppt", out)
        self.assertIn("[오류] 발표.ppt 등록 실패", out)
        retry, _partial = st.retry_candidates(report["files"], status)
        self.assertEqual({p.name for p in retry}, {"발표.ppt", "old.doc"})

    def test_conversion_timeout_and_crash(self):
        ppt = self.dir / "a.ppt"
        ppt.write_bytes(b"x")

        def timeout(*a, **k):
            raise subprocess.TimeoutExpired(cmd="soffice", timeout=120)

        def crash(*a, **k):
            return subprocess.CompletedProcess(a, 1, b"", b"crash")  # 변환 파일 없음
        for fake in (timeout, crash):
            with mock.patch.object(register, "SOFFICE_CMD", "soffice"), \
                    mock.patch.object(register.subprocess, "run", fake):
                report, out = self._main([ppt])
            self.assertEqual(self._status(report)[st._key(ppt)], st.FILE_FAILED, fake.__name__)
            self.assertIn("[읽기 실패] a.ppt", out)

    def test_mixed_folder_ppt_failed_folder_not_trashed(self):
        folder = self.dir / "drop"
        folder.mkdir()
        (folder / "ok.txt").write_text(_lines(2), encoding="utf-8")
        ppt = folder / "deck.ppt"
        ppt.write_bytes(b"x")
        with mock.patch.object(register, "SOFFICE_CMD", None):
            report, _out = self._main([folder])
        status = self._status(report)
        moved, recycle = self._bin()
        st.trash_after_registration([folder], report["files"], status, st.Protected(),
                                    can_recycle=lambda p, s: None, recycle=recycle)
        self.assertEqual(moved, ["ok.txt"])
        self.assertTrue(folder.exists())
        self.assertTrue(ppt.exists())
        state, _ = gui.App.build_retry_state([folder], report, False, (True, False, False), None, False, True)
        self.assertEqual([p.name for p in state["files"]], ["deck.ppt"])

    def test_skip_allow_list(self):
        unsupported = self.dir / "x.xyz"
        unsupported.write_text("zz", encoding="utf-8")
        empty = self.dir / "empty.txt"
        empty.write_text("", encoding="utf-8")
        img = self.dir / "p.png"
        img.write_bytes(b"\x89PNG")
        report, out = self._main([unsupported, empty, img])
        status = self._status(report)
        for p in (unsupported, img):  # 저장된 것 없음 -> 남김(QA M4)
            self.assertEqual(status[st._key(p)], st.FILE_SKIPPED, p.name)
            self.assertNotIn(st.FILE_SKIPPED, st.TRASHABLE)
        self.assertEqual(status[st._key(empty)], st.FILE_EMPTY)  # 0바이트 -> 옮길 수 있음
        self.assertIn("건너뜀(지원하지 않는 형식): x.xyz", out)

    def test_unknown_zero_store_is_not_skipped(self):
        o = {"path": self.dir / "z.pdf", "error": None, "tools": ["t"],
             "counter": {"stored": 0, "by_store": {}, "failed_items": {}, "uncertain": set()}}
        status, _ = st.summarize_run({"files": [o["path"]], "outcomes": [o]}, register.classify_outcome)
        self.assertEqual(status[st._key(o["path"])], st.FILE_FAILED)

    def test_scanned_pdf_without_image_processing_kept(self):
        import fitz
        pdf = self.dir / "scan.pdf"
        doc = fitz.open()
        doc.new_page()
        doc.save(str(pdf))
        doc.close()
        report, out = self._main([pdf])
        status = self._status(report)
        self.assertEqual(status[st._key(pdf)], st.FILE_NO_TEXT)
        self.assertIn("원본 휴지통 이동을 켰어도 이 파일은 남깁니다", out)
        moved, recycle = self._bin()
        st.trash_after_registration([pdf], report["files"], status, st.Protected(),
                                    can_recycle=lambda p, s: None, recycle=recycle)
        self.assertEqual(moved, [])
        retry, _ = st.retry_candidates(report["files"], status)
        self.assertEqual(retry, [])


class M2ImageOriginalTest(_Base):
    def _png(self):
        from PIL import Image
        p = self.dir / "photo.png"
        Image.new("RGB", (64, 64), (200, 10, 10)).save(p)
        return p

    def _run_image(self, caption, ocr, b64):
        img = self._png()
        with mock.patch.object(register, "PROCESS_IMAGES", True), \
                mock.patch.object(register, "ocr_image", return_value=ocr), \
                mock.patch.object(register, "caption_image", return_value=caption), \
                mock.patch.object(register, "TRANSLATE_CAPTION", False), \
                mock.patch.object(register, "STORE_IMAGE_BASE64", b64):
            report, _out = self._main([img])
        status, n = st.summarize_run(report, register.classify_outcome)
        return status[st._key(img)], n

    def test_no_base64_keeps_original(self):
        self.assertEqual(self._run_image("a cat", "", False), (st.FILE_KEEP_ORIGINAL, 1))

    def test_no_caption_no_ocr_keeps_original(self):
        self.assertEqual(self._run_image("", "", True)[0], st.FILE_KEEP_ORIGINAL)

    def test_full_record_trashable(self):
        self.assertEqual(self._run_image("a cat", "text", True)[0], st.FILE_OK)


class M1SubstTest(unittest.TestCase):
    def test_ismount_error_is_kept_with_reason(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.txt"
            f.write_text("x", encoding="utf-8")
            with mock.patch.object(st.os.path, "ismount", side_effect=OSError(87, "bad")):
                why = st.refuse_reason(f, st.Protected())
            self.assertIn("확인하지 못해", why)

    @unittest.skipUnless(sys.platform == "win32", "Windows 전용")
    def test_drive_mismatch_kept(self):
        with mock.patch.object(st.os.path, "realpath", return_value=r"C:\real\a.txt"), \
                mock.patch.object(st.os.path, "abspath", return_value=r"S:\a.txt"), \
                mock.patch.object(st, "_win_volume_info") as vol:
            why = st.win_can_recycle(Path(r"S:\a.txt"), 1)
            vol.assert_not_called()
        self.assertIn("다른 드라이브", why)

    def test_confirm_error_registers_without_trash(self):
        app = make_app()
        app._trash_protected = mock.Mock(side_effect=OSError(87, "bad"))
        with mock.patch.object(gui, "messagebox") as mb:
            self.assertIs(app._confirm_trash_originals([Path("a.txt")]), False)
            mb.showwarning.assert_called_once()  # QA L-c: 화면에도 알림
            self.assertIn("옮기지 않습니다", mb.showwarning.call_args[0][1])
        self.assertTrue(any("옮기지 않습니다" in ln for ln in app.logs))

    @unittest.skipUnless(sys.platform == "win32", "Windows 전용")
    def test_not_64bit_kept(self):
        with mock.patch.object(st, "_is_64bit", return_value=False):
            self.assertIn("64비트", st.win_can_recycle(Path(tempfile.gettempdir()) / "a.txt", 1))
            with self.assertRaises(st.RecycleUnavailable):
                st.win_recycle([Path(tempfile.gettempdir()) / "nope.txt"])


class TrashPlanQaTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.dir = Path(self.tmpdir.name)
        self.moved = []

    def recycle(self, paths):
        bin_dir = self.dir / "bin"
        bin_dir.mkdir(exist_ok=True)
        for p in paths:
            self.moved.append(Path(p).name)
            Path(p).rename(bin_dir / f"{len(self.moved)}_{Path(p).name}")

    @unittest.skipUnless(sys.platform == "win32", "Windows 전용(\\\\?\\ 이름)")
    def test_trailing_space_collision_both_kept(self):
        d = self.dir / "d"
        d.mkdir()
        real = d / "a.txt"
        real.write_text("failed", encoding="utf-8")
        weird = "\\\\?\\" + str(d / "a.txt ")
        with open(weird, "w") as f:
            f.write("ok")
        try:
            entries = [Path(e.path) for e in os.scandir(d)]
            status = {st._key(p): (st.FILE_FAILED if p.name == "a.txt" else st.FILE_OK) for p in entries}
            st.trash_after_registration([d / "a.txt "], entries, status, st.Protected(),
                                        can_recycle=lambda p, s: None, recycle=self.recycle)
            st.trash_after_registration([d], entries, {st._key(real): st.FILE_OK}, st.Protected(),
                                        can_recycle=lambda p, s: None, recycle=self.recycle)
            self.assertEqual(self.moved, [])
            self.assertTrue(real.exists())
        finally:
            os.remove(weird)

    def test_changed_after_plan_kept(self):
        a = self.dir / "a.txt"
        a.write_text("x", encoding="utf-8")
        plan = st.build_plan([a], [a], st.Protected(), {st._key(a): st.FILE_OK})
        a.write_text("changed content", encoding="utf-8")
        report = st.execute_plan(plan, can_recycle=lambda p, s: None, recycle=self.recycle)
        self.assertEqual(self.moved, [])
        self.assertIn("바뀌어", report.kept[-1][1])

    def test_new_file_after_plan_folder_kept(self):
        d = self.dir / "d3"
        d.mkdir()
        a = d / "a.txt"
        a.write_text("x", encoding="utf-8")
        plan = st.build_plan([d], [a], st.Protected(), {st._key(a): st.FILE_OK})
        self.assertEqual(plan.items[0].kind, "folder")
        (d / "late.txt").write_text("late", encoding="utf-8")
        report = st.execute_plan(plan, can_recycle=lambda p, s: None, recycle=self.recycle)
        self.assertEqual(self.moved, [])
        self.assertTrue((d / "late.txt").exists())
        self.assertIn("새 파일", report.kept[-1][1])

    def test_duplicate_outcome_worst_wins(self):
        a = self.dir / "a.txt"
        ok = {"path": a, "counter": {"stored": 2, "by_store": {"t": 2}, "failed_items": {}}, "error": None,
              "tools": ["t"]}
        bad = {"path": a, "counter": {"stored": 0, "by_store": {"t": 0}, "failed_items": {"t": 1}},
               "error": TimeoutError(), "tools": ["t"]}
        for order in ([ok, bad], [bad, ok]):
            status, _ = st.summarize_run({"files": [a], "outcomes": order}, register.classify_outcome)
            self.assertEqual(status[st._key(a)], st.FILE_FAILED)

    def test_on_start_called(self):
        a = self.dir / "a.txt"
        a.write_text("x", encoding="utf-8")
        seen = []
        st.trash_after_registration([a], [a], {st._key(a): st.FILE_OK}, st.Protected(),
                                    can_recycle=lambda p, s: None, recycle=self.recycle, on_start=seen.append)
        self.assertEqual(seen, [1])

    def test_l7_public_and_appdata_refused(self):
        prot = st.default_protected()
        home = Path.home()
        for p in (home / "AppData" / "Roaming", home / "AppData" / "Local",
                  Path(os.environ.get("PUBLIC", r"C:\Users\Public"))):
            if p.exists():
                self.assertIsNotNone(st.refuse_reason(p, prot), p)

    def test_l6_missing_store_skips_all(self):
        self.assertIn("공용", st.decide_skip_all(False, False, 5, ["공용"]))


class L6RegisterTest(_Base):
    def test_run_report_records_missing_store(self):
        f = self.dir / "a.txt"
        f.write_text(_lines(2), encoding="utf-8")
        report, _ = self._main([f], personal=True, shared=True)  # 공용 주소 없음 -> 건너뜀
        self.assertEqual(report["stores_missing"], ["공용"])


class KeyRetryQaTest(unittest.TestCase):
    def setUp(self):
        self.app = make_app()
        for p in (mock.patch.object(gui.threading, "Thread", SyncThread),
                  mock.patch.object(register, "MCP_URL", "https://h.test/mcp?key=a"),
                  mock.patch.object(register, "MCP_URL_SHARED", "https://h.test/mcp?key=b"),
                  mock.patch.object(register, "MCP_URL_PROPOSAL", "")):
            p.start()
            self.addCleanup(p.stop)
        self.mb = mock.patch.object(gui, "messagebox").start()
        self.addCleanup(mock.patch.stopall)

    def _state(self, label, result):
        self.app._apply_key_result(label, self.app._store_status_widget(label), result)

    def test_l5_failed_rechecked_even_with_not_set(self):
        self._state("개인", FAIL)
        self._state("공용", NOT_SET)
        self.app.shared_store_var.set(True)
        with mock.patch.object(register, "check_key_status", return_value=OK) as chk:
            self.app._ensure_checked_store_keys(mock.Mock())
        chk.assert_called_once_with("https://h.test/mcp?key=a")
        self.assertTrue(self.app.personal_store_var.get())   # 다시 확인 후 정상 -> 유지
        self.assertFalse(self.app.shared_store_var.get())    # 미설정 -> 해제

    def test_l4_retry_runs_key_check_without_unchecking(self):
        f = Path(tempfile.gettempdir()) / "utvdr_retry_probe_does_not_matter.txt"
        self.app._retry_state = {"files": [f], "stores": (False, True, False), "doc_meta": None,
                                 "process_images": False, "trash": False}
        self._state("공용", NOT_SET)
        self.app.shared_store_var.set(True)
        self.app._launch_registration = mock.Mock()
        self.app.retry_failed_files()
        self.app._launch_registration.assert_not_called()
        self.assertTrue(self.app.shared_store_var.get())  # 다시 시도는 체크박스를 건드리지 않음
        self.mb.showwarning.assert_called_once()

    def test_l4_button_disabled_while_busy(self):
        app = self.app
        app._retry_state = {"files": [Path("a")], "stores": (True, False, False)}
        app.busy = True
        self.assertEqual(app.retry_failed_button.cget("state"), "disabled")
        app.busy = False
        self.assertEqual(app.retry_failed_button.cget("state"), "normal")
        app.busy = True  # 다른 작업(위키 업로드 등)
        app._set_retry_state({"files": [Path("a")]}, app._registration_stop_event)
        self.assertEqual(app.retry_failed_button.cget("state"), "disabled")


if __name__ == "__main__":
    unittest.main()
