"""4.2.0 - 위키 업로드의 파일별 상태·개수가 실제 결과와 같은지(네트워크 없음: 위키·스크랩 함수는 가짜).

진행 이벤트와 로그가 GUI에서 처리되는 두 가지 순서를 모두 확인한다.
  - 한 번의 폴링에 모두 들어온 경우: 이벤트 전부 -> 로그 전부
  - 폴링이 파일마다 나뉜 경우: 로그가 그 파일의 진행 이벤트보다 먼저 처리될 수 있음(작업 스레드는 로그를 먼저 남김)

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import contextlib
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mask_secrets import register  # noqa: E402,F401  (config.json 없이 import)
import transfer_status as ts  # noqa: E402


def _import_wiki_upload():
    """시험 환경에 없는 위키 의존성만 임시 가짜 모듈로 채워 import(위키 통신·스크랩은 어차피 mock)."""
    stubbed = []
    for name in ("mwclient", "bs4"):
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock(name=name)
            stubbed.append(name)
    try:
        return importlib.import_module("wiki_upload")
    finally:
        for name in stubbed:
            sys.modules.pop(name, None)


wiki_upload = _import_wiki_upload()


class _Recorder:
    """print와 progress_callback을 일어난 순서대로 기록."""

    def __init__(self):
        self.items = []
        self._buf = ""

    def write(self, text):
        self._buf += text
        *lines, self._buf = self._buf.split("\n")
        self.items.extend(("log", line) for line in lines if line)

    def flush(self):
        pass

    def progress(self, info):
        self.items.append(("event", info))


def _track(items, batched):
    tracker = ts.TransferTracker()
    tracker.begin(ts.OP_WIKI, 0.0)
    if batched:  # 이벤트 전부 -> 로그 전부
        items = sorted(items, key=lambda item: item[0] != "event")
    for kind, value in items:
        (tracker.on_progress if kind == "event" else tracker.on_log)(value)
    tracker.finish(1.0)
    return tracker


class WikiStatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

        def upload(site, title, text, category, attached=None):
            if "FAIL" in text:
                raise RuntimeError("503 Service Unavailable")

        self.patches = [
            mock.patch.object(wiki_upload, "get_wiki_config",
                              return_value={"wiki_username": "u", "wiki_site_url": "wiki.fake-host.test"}),
            mock.patch.object(wiki_upload, "get_wiki_site", return_value=mock.MagicMock()),
            mock.patch.object(wiki_upload, "extract_text", lambda p: p.read_text(encoding="utf-8")),
            mock.patch.object(wiki_upload, "upload_text_to_wiki", upload),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _files(self, *specs):
        paths = []
        for name, content in specs:
            path = self.dir / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(content, encoding="utf-8")
            paths.append(path)
        return paths

    def _record(self, func, *args):
        rec = _Recorder()
        with contextlib.redirect_stdout(rec):
            result = func(*args, progress_callback=rec.progress)
        return result, rec.items

    def _check(self, items, statuses, result_status, summary_start):
        for batched in (True, False):
            with self.subTest(batched=batched):
                t = _track(items, batched)
                self.assertEqual([s for _, s in t.file_rows()], statuses)
                r = t.result
                self.assertEqual(r["status"], result_status)
                self.assertEqual((r["files_done"], r["files_failed"], r["files_skipped"]),
                                 tuple(statuses.count(s) for s in (ts.FILE_DONE, ts.FILE_FAILED, ts.FILE_SKIPPED)))
                self.assertTrue(t.summary_text().startswith(summary_start), t.summary_text())

    def test_one_failed(self):
        files = self._files(("a.txt", "ok"), ("b.txt", "FAIL"), ("c.txt", "ok"))
        result, items = self._record(wiki_upload.upload_paths_to_wiki, files, "")
        self.assertEqual(result, (2, 3))
        self._check(items, [ts.FILE_DONE, ts.FILE_FAILED, ts.FILE_DONE], ts.RESULT_PARTIAL,
                    "일부 실패: 파일 2/3개 · 실패 1개")

    def test_all_failed(self):
        files = self._files(("a.txt", "FAIL"), ("b.txt", "FAIL"))
        _, items = self._record(wiki_upload.upload_paths_to_wiki, files, "")
        self._check(items, [ts.FILE_FAILED] * 2, ts.RESULT_FAILED, "실패: 파일 0/2개 · 실패 2개")

    def test_same_name_and_skip(self):
        files = self._files(("d1/same.txt", "ok"), ("d2/same.txt", "FAIL"), ("d3/same.txt", "  "))
        _, items = self._record(wiki_upload.upload_paths_to_wiki, files, "")
        self._check(items, [ts.FILE_DONE, ts.FILE_FAILED, ts.FILE_SKIPPED], ts.RESULT_PARTIAL,
                    "일부 실패: 파일 1/3개 · 실패 1개 · 건너뜀 1개")

    def test_url_upload_failed(self):
        def scrape(url):
            if "bad" in url:
                raise RuntimeError("404 Not Found")
            return "본문"

        with mock.patch.object(wiki_upload, "scrape_url_content", scrape):
            result, items = self._record(wiki_upload.upload_sites_to_wiki,
                                         "하나\nhttps://h.test/ok\n둘\nhttps://h.test/bad", "")
        self.assertEqual(result, (1, 2))
        self._check(items, [ts.FILE_DONE, ts.FILE_FAILED], ts.RESULT_PARTIAL, "일부 실패: 파일 1/2개 · 실패 1개")


if __name__ == "__main__":
    unittest.main()
