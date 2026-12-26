"""4.2.0 - 데이터 송수신 시각화용 진행 상태 추적(transfer_status) 단위 시험. 화면·네트워크 없음.

진행률은 등록 작업이 실제로 보낸 값으로만 계산하고, 값이 없거나 단계별 개수를 알 수 없는 작업은 불확정(None)
이어야 한다(가짜 퍼센트 금지).

실행: py -3.13 -m unittest discover -s tests -v   (저장소 루트에서)
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import transfer_status as ts  # noqa: E402


def ev(i, total, name, unit_i=0, unit_total=0, label=""):
    return {"file_index": i, "file_total": total, "file_name": name,
            "unit_index": unit_i, "unit_total": unit_total, "unit_label": label}


class FractionTest(unittest.TestCase):
    def test_none_before_first_event(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        self.assertIsNone(t.fraction())
        self.assertEqual(t.current_stage_index(), -1)
        self.assertEqual(t.caption(), "저장소에 연결하는 중...")

    def test_real_values_only(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_progress(ev(1, 2, "a.pdf", 5, 10, "페이지"))
        self.assertAlmostEqual(t.fraction(), 0.25)
        t.on_progress(ev(2, 2, "b.pdf", 1, 4, "저장"))
        self.assertAlmostEqual(t.fraction(), (1 + 0.25) / 2)
        t.on_progress(ev(2, 2, "b.pdf", 0, 0, "완료"))
        self.assertAlmostEqual(t.fraction(), 1.0)

    def test_non_upload_ops_are_indeterminate(self):
        for op in (ts.OP_DELETE, ts.OP_SEARCH, ts.OP_LIST):
            t = ts.TransferTracker()
            t.begin(op, 0.0, title="목록 조회")
            t.on_progress(ev(1, 1, "x", 1, 1, "저장"))  # 들어와도 퍼센트로 쓰지 않음
            self.assertIsNone(t.fraction(), op)
            self.assertEqual(t.stages, ts.REQUEST_STAGES)
            self.assertEqual(t.current_stage_index(), 0)
            self.assertIn("서버 응답을 기다리는 중", t.caption())

    def test_bad_events_ignored(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        for bad in (None, "x", {}, {"file_index": "a", "file_total": 2}, {"file_total": 1}):
            self.assertFalse(t.on_progress(bad))
        self.assertIsNone(t.fraction())

    def test_inactive_ignores_input(self):
        t = ts.TransferTracker()
        self.assertFalse(t.on_progress(ev(1, 1, "a")))
        self.assertFalse(t.on_log("등록 완료: a (텍스트 3청크)"))
        self.assertIsNone(t.fraction())


class StageTest(unittest.TestCase):
    def test_stage_mapping(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        for label, stage in (("페이지", 0), ("슬라이드", 0), ("시트", 0), ("이미지", 1), ("저장", 2),
                             ("이미지 저장", 2)):
            t.on_progress(ev(1, 1, "a", 1, 3, label))
            self.assertEqual(t.current_stage_index(), stage, label)
        t.on_progress(ev(1, 1, "a", 0, 0, "완료"))
        t.finish(5.0)
        self.assertEqual(t.current_stage_index(), len(ts.UPLOAD_STAGES) - 1)

    def test_caption_uses_counts_not_address(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0, targets="개인")
        t.on_progress(ev(1, 3, "설계서.pptx", 7, 20, "저장"))
        self.assertEqual(t.caption(), "파일 1/3 · 설계서.pptx · 전송 7/20 청크")
        t.on_progress(ev(1, 3, "설계서.pptx", 2, 9, "슬라이드"))
        self.assertEqual(t.caption(), "파일 1/3 · 설계서.pptx · 파일 읽기 슬라이드 2/9")
        self.assertNotIn("http", t.caption())


class LogAndResultTest(unittest.TestCase):
    def _three_files(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 100.0)
        t.on_progress(ev(1, 3, "a.pdf", 1, 1, "저장"))
        t.on_log("등록 완료: a.pdf (텍스트 12청크, 이미지 2개)")
        t.on_progress(ev(2, 3, "b.docx", 1, 2, "저장"))
        return t

    def test_success_summary(self):
        t = self._three_files()
        t.on_log("등록 완료: b.docx (텍스트 5청크)")
        t.on_progress(ev(3, 3, "c.txt", 1, 1, "저장"))
        t.on_log("등록 완료: c.txt (텍스트 1청크)")
        r = t.finish(165.0)
        self.assertEqual(r["status"], ts.RESULT_SUCCESS)
        self.assertEqual((r["files_done"], r["files_total"], r["chunks"], r["images"]), (3, 3, 18, 2))
        self.assertEqual(t.summary_text(), "완료: 파일 3/3개 · 텍스트 청크 18개 · 이미지 2개 · 소요 1분 5초")
        self.assertEqual([s for _, s in t.file_rows()], [ts.FILE_DONE] * 3)

    def test_partial_failure_and_skip(self):
        t = self._three_files()
        t.on_log("[오류] b.docx 등록 실패, 건너뛰고 다음 파일을 계속합니다: HTTP 503 Service Unavailable")
        t.on_progress(ev(3, 3, "c.txt", 0, 0, "페이지"))
        t.on_log("건너뜀(내용 없음): c.txt")
        r = t.finish(110.0)
        self.assertEqual(r["status"], ts.RESULT_PARTIAL)
        self.assertEqual((r["files_done"], r["files_failed"], r["files_skipped"]), (1, 1, 1))
        self.assertEqual(r["cause"], "서버가 잠시 응답하지 않습니다.")
        text = t.summary_text()
        self.assertTrue(text.startswith("일부 실패: 파일 1/3개 · 실패 1개 · 건너뜀 1개"), text)
        self.assertIn("원인: 서버가 잠시 응답하지 않습니다.", text)

    def test_counts_waiting_while_active(self):
        t = self._three_files()
        c = t.counts()
        self.assertEqual((c[ts.FILE_DONE], c[ts.FILE_RUNNING], c[ts.FILE_WAITING]), (1, 1, 1))

    def test_failed_before_any_file(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_log("[오류] 저장소 연결 실패: 401 Unauthorized (key=***)")
        r = t.finish(3.0)
        self.assertEqual(r["status"], ts.RESULT_FAILED)
        self.assertEqual(r["cause"], "저장소 키 인증에 실패했습니다.")
        self.assertTrue(t.summary_text().startswith("실패: 파일 처리를 시작하기 전에 멈췄습니다 · 소요 3초"))

    def test_running_file_failed_when_errors(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_progress(ev(1, 1, "a.pdf", 1, 4, "저장"))
        t.on_log("[오류] 연결이 끊어졌습니다: ConnectError")
        r = t.finish(1.0)
        self.assertEqual(r["status"], ts.RESULT_FAILED)
        self.assertEqual(t.file_rows(), [("a.pdf", ts.FILE_FAILED)])
        self.assertEqual(r["cause"], "서버에 연결하지 못했습니다.")

    def test_stopped(self):
        t = self._three_files()
        t.on_log("[안내] 사용자 요청으로 등록을 중단했습니다.")
        r = t.finish(101.0)
        self.assertEqual(r["status"], ts.RESULT_STOPPED)
        self.assertTrue(t.summary_text().startswith("중지됨:"))

    def test_text_entry_without_file_index(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_log("등록 완료(붙여넣은 텍스트): 회의 메모 (텍스트 4청크)")
        r = t.finish(2.0)
        self.assertEqual((r["status"], r["files_done"], r["chunks"]), (ts.RESULT_SUCCESS, 1, 4))

    def test_wiki_upload_marks_done(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_WIKI, 0.0)
        t.on_progress(ev(1, 2, "a.pdf", 1, 1, "업로드"))
        self.assertEqual(t.file_rows(), [("a.pdf", ts.FILE_DONE)])
        t.on_progress(ev(2, 2, "b.pdf", 1, 1, "업로드"))
        r = t.finish(4.0)
        self.assertEqual(r["status"], ts.RESULT_SUCCESS)
        text = t.summary_text()
        self.assertEqual(text, "완료: 파일 2/2개 · 소요 4초")  # 위키는 청크 수를 표시하지 않음

    def test_request_op_summary(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_LIST, 0.0, title="목록 조회")
        r = t.finish(2.4)
        self.assertEqual(r["status"], ts.RESULT_SUCCESS)
        self.assertEqual(t.summary_text(), "목록 조회 완료 · 소요 2초")
        t.begin(ts.OP_DELETE, 0.0, title="삭제")
        t.on_log("[오류] 404 Not Found")
        t.finish(1.0)
        self.assertIn("삭제 실패", t.summary_text())
        self.assertIn("원인: 서버 주소를 찾지 못했습니다(404).", t.summary_text())

    def test_unrecognized_log_ignored(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        self.assertFalse(t.on_log("임의 안내 문구"))


class StopResultTest(unittest.TestCase):
    """4.2.0 업로드 중지: register가 남기는 중지 결과 로그로 파일별 상태를 정확히 표시."""

    def _stopped_run(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_log("총 5개 파일 등록 시작...")
        t.on_progress(ev(1, 5, "a.txt", 1, 1, "저장"))
        t.on_log("등록 완료: a.txt (텍스트 3청크)")
        t.on_progress(ev(2, 5, "big.txt", 1, 4, "저장"))
        t.stop_requested = True
        self.assertTrue(t.caption().startswith("중지하는 중… (big.txt)"))
        t.on_log("중지됨(일부만 저장): big.txt (저장된 항목 25개)")
        for name in ("c.txt", "d.txt", "e.txt"):
            t.on_log(f"시작 안 함(중지): {name}")
        t.on_log("[안내] 사용자 요청으로 등록을 중단했습니다 (전체 5개 중 1개 처리 후 중지, 시작 안 함 3개).")
        return t

    def test_per_file_status(self):
        t = self._stopped_run()
        r = t.finish(12.0)
        self.assertEqual(r["status"], ts.RESULT_STOPPED)
        self.assertEqual((r["files_done"], r["files_partial"], r["files_not_started"]), (1, 1, 3))
        self.assertEqual(t.file_rows(), [("a.txt", ts.FILE_DONE), ("big.txt", ts.FILE_PARTIAL),
                                         ("c.txt", ts.FILE_NOT_STARTED), ("d.txt", ts.FILE_NOT_STARTED),
                                         ("e.txt", ts.FILE_NOT_STARTED)])
        text = t.summary_text()
        self.assertTrue(text.startswith("중지됨: 완료 1개 · 일부만 저장 1개 · 시작 안 함 3개 · 저장된 항목 28개 · 완료 파일 텍스트 청크 3개 · 소요 12초"),
                        text)
        self.assertIn("중복", text)  # 일부 저장분 재등록 안내

    def test_stopped_empty_and_unknown_file(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_log("총 2개 파일 등록 시작...")
        # 진행 이벤트가 오기 전에(읽기 시작 전) 중지된 파일도 항목이 생겨야 함
        t.on_log("중지됨(저장 안 됨): a.pdf")
        t.on_log("시작 안 함(중지): b.pdf")
        r = t.finish(1.0)
        self.assertEqual((r["files_stopped_empty"], r["files_not_started"], r["files_partial"]), (1, 1, 0))
        text = t.summary_text()
        self.assertIn("중지(저장 없음) 1개", text)
        self.assertNotIn("중복", text)

    def test_same_name_not_started_is_separate_row(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_progress(ev(1, 2, "readme.txt", 1, 1, "저장"))
        t.on_log("등록 완료: readme.txt (텍스트 1청크)")
        t.on_log("시작 안 함(중지): readme.txt")  # 다른 폴더의 같은 이름 파일
        t.finish(1.0)
        self.assertEqual(t.file_rows(), [("readme.txt", ts.FILE_DONE), ("readme.txt", ts.FILE_NOT_STARTED)])

    def test_omitted_not_started_counted(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_log("총 300개 파일 등록 시작...")
        t.on_log("시작 안 함(중지): x.txt")
        t.on_log("[안내] 시작 안 함 파일 99개는 목록 생략")
        r = t.finish(1.0)
        self.assertEqual(r["files_not_started"], 100)

    def test_stop_requested_but_finished(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_progress(ev(1, 1, "a.txt", 1, 1, "저장"))
        t.stop_requested = True
        t.on_log("등록 완료: a.txt (텍스트 1청크)")
        r = t.finish(1.0)
        self.assertEqual(r["status"], ts.RESULT_SUCCESS)
        self.assertIn("중지를 요청했지만 그 전에 모든 파일 등록이 끝났습니다", t.summary_text())

    def test_pasted_text_stop(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0)
        t.on_progress(ev(1, 1, "메모", 1, 3, "저장"))
        t.on_log("중지됨(일부만 저장): 메모 (저장된 항목 25개)")
        t.on_log("[안내] 사용자 요청으로 등록을 중단했습니다.")
        r = t.finish(1.0)
        self.assertEqual((r["status"], r["files_partial"]), (ts.RESULT_STOPPED, 1))


class SameNameTest(unittest.TestCase):
    """다른 폴더의 같은 이름 파일(d1/same.txt, d2/same.txt): 결과 로그가 처리 순서대로 각 행에 반영돼야 한다.
    GUI는 한 번의 폴링에서 진행 이벤트를 모두 반영한 뒤 로그를 반영하므로 그 순서로 넣는다."""

    def _events(self, targets="개인 저장소"):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0, targets=targets)
        t.on_progress(ev(1, 3, "same.txt", 0, 1))
        t.on_progress(ev(1, 3, "same.txt", 1, 1, "완료"))
        t.on_progress(ev(2, 3, "same.txt", 0, 1))
        return t

    def test_success(self):
        t = self._events()
        t.on_progress(ev(2, 3, "same.txt", 1, 1, "완료"))
        t.on_progress(ev(3, 3, "small.txt", 0, 1))
        for line in ("등록 완료: same.txt (텍스트 5청크)", "등록 완료: same.txt (텍스트 3청크)",
                     "등록 완료: small.txt (텍스트 1청크)"):
            t.on_log(line)
        self.assertEqual([f["chunks"] for f in t.files.values()], [5, 3, 1])
        self.assertEqual(t.finish(1.0)["chunks"], 9)

    def test_second_fails(self):
        t = self._events()
        t.on_log("등록 완료: same.txt (텍스트 5청크)")
        t.on_log("[오류] same.txt 등록 실패, 건너뛰고 계속 진행합니다: HTTP 503")
        t.finish(1.0)
        self.assertEqual([s for _, s in t.file_rows()], [ts.FILE_DONE, ts.FILE_FAILED])

    def test_second_stopped(self):
        for line, status in (("중지됨(일부만 저장): same.txt (저장된 항목 25개)", ts.FILE_PARTIAL),
                             ("중지됨(저장 안 됨): same.txt", ts.FILE_STOPPED_EMPTY)):
            t = self._events()
            t.on_log("등록 완료: same.txt (텍스트 5청크)")
            t.on_log(line)
            t.on_log("시작 안 함(중지): same.txt")
            t.finish(1.0)
            self.assertEqual([s for _, s in t.file_rows()], [ts.FILE_DONE, status, ts.FILE_NOT_STARTED])

    def test_stored_total_across_stores(self):
        t = ts.TransferTracker()
        t.begin(ts.OP_UPLOAD, 0.0, targets="개인·공용 저장소")
        t.on_progress({**ev(1, 2, "a.txt", 1, 1, "완료"), "stored": 6})
        t.on_log("등록 완료: a.txt (텍스트 3청크)")
        t.on_progress(ev(2, 2, "b.txt", 0, 1))
        t.on_log("중지됨(일부만 저장): b.txt (저장된 항목 25개)")
        self.assertEqual(t.finish(1.0)["stored"], 31)
        self.assertIn("저장된 항목 31개(저장소 합계)", t.summary_text())


class ClassifyAndFormatTest(unittest.TestCase):
    def test_classify(self):
        cases = {
            "저장소 주소가 설정되지 않았습니다": "저장소 주소(키)가 설정되지 않았습니다.",
            "HTTP 401": "저장소 키 인증에 실패했습니다.",
            "404 not found": "서버 주소를 찾지 못했습니다(404).",
            "pptx.exc.PackageNotFoundError: Package not found at '/a/b.pptx'": "파일을 읽지 못했습니다.",
            "pymupdf.FileDataError: Failed to open file '/a/b.pdf'.": "파일을 읽지 못했습니다.",
            "파일을 읽지 못했습니다(클라우드 전용): TimeoutError: [Errno 60] Operation timed out": "파일을 읽지 못했습니다.",
            "502 Bad Gateway": "서버가 잠시 응답하지 않습니다.",
            "Unknown tool: x": "서버가 이 기능을 지원하지 않는 버전입니다.",
            "ReadTimeout": "서버에 연결하지 못했습니다.",
            "getaddrinfo failed": "서버에 연결하지 못했습니다.",
            "뭔가 이상함": "작업 중 오류가 발생했습니다.",
            "": "작업 중 오류가 발생했습니다.",
        }
        for text, cause in cases.items():
            got, action = ts.classify_error(text)
            self.assertEqual(got, cause, text)
            self.assertTrue(action)

    def test_classify_output_has_no_input_text(self):
        cause, action = ts.classify_error("401 for https://h/mcp?key=SECRETVALUE")
        self.assertNotIn("SECRETVALUE", cause + action)
        self.assertNotIn("http", cause + action)

    def test_format_elapsed(self):
        self.assertEqual(ts.format_elapsed(-3), "0초")
        self.assertEqual(ts.format_elapsed(8.9), "8초")
        self.assertEqual(ts.format_elapsed(65), "1분 5초")
        self.assertEqual(ts.format_elapsed(3725), "1시간 2분 5초")


if __name__ == "__main__":
    unittest.main()
