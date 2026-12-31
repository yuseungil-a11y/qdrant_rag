r"""
4.2.0: "도움말 > 프로그램 사용 방법"의 설명 그림(help_images/usage_*.png)을 실제 화면으로 만든다.

- 소스를 임시 폴더로 복사해 가짜 config.json(가짜 주소·키)으로 창을 띄운다 - 저장소의 config.json은 읽지 않는다.
- 서버와 통신하지 않는다: 진행·결과 화면은 송수신 추적기에 시험용 진행 값·로그 문구를 직접 넣어 만든다.
  (키 상태 줄도 그림용 문구로 채움)
- 창을 캡처해 영역을 자르고 단계 번호(원)를 붙인다. 화면 배율(물리/논리 픽셀)은 자동 보정한다.
- Windows 전용(PIL.ImageGrab). 캡처하는 몇 초 동안 창이 맨 위에 뜬다.

실행(저장소 루트에서, 앱 의존성이 설치된 Python): python tools\make_usage_images.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "help_images"
BADGE = "#d64338"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="usage_img_"))
    try:
        for path in REPO.glob("*.py"):
            shutil.copy2(path, tmp / path.name)
        shutil.copytree(REPO / "assets", tmp / "assets")
        shutil.copytree(REPO / "help_images", tmp / "help_images")
        (tmp / "config.json").write_text(json.dumps({
            "mcp_url": "http://127.0.0.1:9/mcp?key=demo", "mcp_url_shared": "",
            "wiki_site_url": "wiki.invalid", "wiki_path": "/w/", "wiki_username": "", "wiki_password": "",
            "wiki_category": "사업자료", "last_project_name": "경영분야 AI Agent 구축", "last_project_code": "26-PRJ-0045",
            "last_doc_type": "요구사항", "last_biz_type": "SI 구축",
        }, ensure_ascii=False), encoding="utf-8")
        os.chdir(tmp)
        sys.path.insert(0, str(tmp))
        return run(tmp)
    finally:
        os.chdir(REPO)
        shutil.rmtree(tmp, ignore_errors=True)


def run(tmp: Path) -> int:
    import tkinter as tk
    from PIL import Image, ImageDraw, ImageFont, ImageGrab

    import gui
    import transfer_status as ts

    font = None
    for path in (r"C:\Windows\Fonts\malgunbd.ttf", "/System/Library/Fonts/AppleSDGothicNeo.ttc"):
        if Path(path).exists():
            font = ImageFont.truetype(path, 15)
            break

    root = gui.TkinterDnD.Tk() if gui.DND_AVAILABLE else tk.Tk()
    app = gui.App(root)
    root.geometry("860x1000+0+0")
    root.attributes("-topmost", True)

    def settle(ms=700):
        end = time.time() + ms / 1000
        while time.time() < end:
            root.update()
            time.sleep(0.02)

    def find(text, parent=None):
        parent = parent or root
        for w in parent.winfo_children():
            try:
                if w.cget("text") == text:
                    return w
            except tk.TclError:
                pass
            hit = find(text, w)
            if hit is not None:
                return hit
        return None

    def screen():
        full = ImageGrab.grab()
        return full, full.width / root.winfo_screenwidth()

    def box_of(w, pad=0):
        return (w.winfo_rootx() - pad, w.winfo_rooty() - pad,
                w.winfo_rootx() + w.winfo_width() + pad, w.winfo_rooty() + w.winfo_height() + pad)

    def shot(region, badges, name, max_w=760):
        """region: 논리 좌표 (x0,y0,x1,y1). badges: [(번호, 논리 x, 논리 y)]"""
        settle(300)
        full, f = screen()
        img = full.crop(tuple(int(v * f) for v in region)).convert("RGB")
        d = ImageDraw.Draw(img)
        r = int(13 * f)
        for number, x, y in badges:
            cx, cy = int((x - region[0]) * f), int((y - region[1]) * f)
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=BADGE, outline="white", width=max(int(2 * f), 1))
            d.text((cx, cy), str(number), fill="white", anchor="mm",
                   font=font.font_variant(size=int(15 * f)) if font else None)
        if img.width > max_w:
            img = img.resize((max_w, int(img.height * max_w / img.width)), Image.LANCZOS)
        OUT.mkdir(exist_ok=True)
        img.save(OUT / name, "PNG", optimize=True)
        print("저장:", OUT / name, img.size)

    settle(3000)  # 시작 때 키 확인(가짜 주소라 실패) 결과가 들어온 뒤에 지운다
    # 그림용 키 상태(통신하지 않음)
    app.personal_key_status_label.config(text="개인키: ✓ 정상", fg="#2e7d32")
    app.shared_key_status_label.config(text="공용키: 미설정", fg="#888888")
    app.proposal_key_status_label.config(text="전략기획실키: 미설정", fg="#888888")
    server = app.server_concept_widgets
    server["stores"]["mine"].config(text=f"✓ {gui.concept_status.STATE_TEXT[gui.concept_status.S_ON]}(개인)", fg="#2e7d32")
    optin = app.concept_optin_widgets
    optin["check"].config(state="normal")
    optin["status"].config(text="사용 안 함", fg="#888888")
    for widgets in (server, optin):
        widgets["flow"].hide(widgets["notice"])
    app.listbox.delete(0, "end")
    settle()

    # 1) 전체 구성
    header = [w for w in root.winfo_children() if w.winfo_class() == "Canvas"][0]
    card1 = find("등록 대상 · 문서 정보").master.master.master
    card2 = find("벡터저장소 파일등록").master.master.master
    card3 = app.transfer_view.master.master
    rx, ry = root.winfo_rootx(), root.winfo_rooty()
    whole = (rx, ry, rx + root.winfo_width(), ry + root.winfo_height())
    setting_btn = find("설정...")
    shot(whole, [
        (1, setting_btn.winfo_rootx() + setting_btn.winfo_width() // 2, setting_btn.winfo_rooty() + 40),
        (2, rx + root.winfo_width() - 34, app.personal_key_status_label.winfo_rooty() + 8),
        (3, card1.winfo_rootx() + card1.winfo_width() - 30, card1.winfo_rooty() + 24),
        (4, card2.winfo_rootx() + card2.winfo_width() - 30, card2.winfo_rooty() + 24),
        (5, card3.winfo_rootx() + card3.winfo_width() - 30, card3.winfo_rooty() + 24),
    ], "usage_01_overview.png")

    # 2) 등록 대상 · 문서 정보
    personal = find("개인 저장소에 등록")
    name_label = find("사업명:")
    code_label = find("프로젝트 코드:")
    clear_btn = find("비우기")
    shot(box_of(card1, 2), [
        (1, personal.winfo_rootx() - 2, personal.winfo_rooty() + 10),
        (2, name_label.winfo_rootx() - 4, name_label.winfo_rooty() + 10),
        (3, code_label.winfo_rootx() - 4, code_label.winfo_rooty() + 10),
        (4, app.calendar_button.winfo_rootx() + 40, app.calendar_button.winfo_rooty() + 10),
        (5, clear_btn.winfo_rootx() - 12, clear_btn.winfo_rooty() + 14),
    ], "usage_02_meta.png")

    # 3) 파일 등록
    file_btn = find("파일 선택...")
    img_check = find("이미지 처리(추출/OCR/캡션)")
    shot(box_of(card2, 2), [
        (1, app.drop_label.winfo_rootx() + 30, app.drop_label.winfo_rooty() + 30),
        (2, file_btn.winfo_rootx() + 4, file_btn.winfo_rooty() - 4),
        (3, img_check.winfo_rootx() + 4, img_check.winfo_rooty() - 4),
    ], "usage_03_drop.png")

    # 4) 진행 중(시험용 값 - 통신 없음)
    app._transfer_begin(ts.OP_UPLOAD, "등록", "up", gui.ui_theme.BRAND, "개인 저장소")
    files = ["회의록_1차.docx", "요구사항정의서.pdf", "설계서.pptx", "보고서.hwpx"]
    app.transfer.on_progress({"file_index": 1, "file_total": 4, "file_name": files[0], "unit_index": 1,
                              "unit_total": 1, "unit_label": "완료"})
    app.transfer.on_log("등록 완료: 회의록_1차.docx (텍스트 12청크)")
    info = {"file_index": 2, "file_total": 4, "file_name": files[1], "unit_index": 50, "unit_total": 75,
            "unit_label": "저장"}
    app.transfer.on_progress(info)
    app.update_progress_display(info)
    app._transfer_refresh()
    app.listbox.delete(0, "end")
    for line in ("총 4개 파일 등록 시작...", "등록 완료: 회의록_1차.docx (텍스트 12청크)"):
        app.listbox.insert("end", line)
    stop_btn = app.stop_registration_button
    stop_btn.config(state="normal")  # 업로드 중 모습(그림용)
    settle(900)
    tv = app.transfer_view
    shot(box_of(card3, 2), [
        (1, tv.winfo_rootx() + tv.winfo_width() // 2, tv.winfo_rooty() + 14),
        (2, tv.winfo_rootx() + 150, tv.winfo_rooty() + tv.winfo_height() // 2 + 6),
        (3, app.progress_bar.winfo_rootx() + 16, app.progress_bar.winfo_rooty() + 5),
        (4, app.transfer_file_tree.winfo_rootx() + app.transfer_file_tree.winfo_width() - 70,
         app.transfer_file_tree.winfo_rooty() - 10),
        (5, stop_btn.winfo_rootx() + stop_btn.winfo_width() - 4, stop_btn.winfo_rooty() - 2),
    ], "usage_04_progress.png")
    stop_btn.config(state="disabled")

    # 5) 결과
    app.transfer.on_progress({"file_index": 3, "file_total": 4, "file_name": files[2], "unit_index": 2,
                              "unit_total": 9, "unit_label": "슬라이드"})
    app.transfer.on_progress({"file_index": 4, "file_total": 4, "file_name": files[3], "unit_index": 1,
                              "unit_total": 1, "unit_label": "완료"})
    app.transfer.on_log("등록 완료: 요구사항정의서.pdf (텍스트 75청크, 이미지 2개)")
    app.transfer.on_log("등록 완료: 보고서.hwpx (텍스트 20청크)")
    app.transfer.on_log("[오류] 설계서.pptx 등록 실패, 건너뛰고 계속 진행합니다: ConnectError: 연결 실패")
    for line in ("등록 완료: 요구사항정의서.pdf (텍스트 75청크, 이미지 2개)",
                 "[오류] 설계서.pptx 등록 실패, 건너뛰고 계속 진행합니다: ConnectError: 연결 실패",
                 "등록 완료: 보고서.hwpx (텍스트 20청크)", "모든 작업 완료."):
        app.listbox.insert("end", line)
    app.update_progress_display({"file_index": 4, "file_total": 4, "file_name": files[3], "unit_index": 1,
                                 "unit_total": 1, "unit_label": "완료"})
    app.transfer.started_at = time.time() - 83
    app._transfer_finish()
    settle(900)
    shot(box_of(card3, 2), [
        (1, app.transfer_result_label.winfo_rootx() + 560, app.transfer_result_label.winfo_rooty() + 9),
        (2, app.transfer_file_tree.winfo_rootx() + app.transfer_file_tree.winfo_width() - 70,
         app.transfer_file_tree.winfo_rooty() - 10),
    ], "usage_05_result.png")

    # 6) 업로드 중지 결과(시험용 값 - 통신 없음)
    app._transfer_begin(ts.OP_UPLOAD, "등록", "up", gui.ui_theme.BRAND, "개인 저장소")
    names = ["회의록_1차.docx", "요구사항정의서.pdf", "설계서.pptx", "보고서.hwpx"]
    app.transfer.on_log("총 4개 파일 등록 시작...")
    app.transfer.on_progress({"file_index": 1, "file_total": 4, "file_name": names[0], "unit_index": 1,
                              "unit_total": 1, "unit_label": "완료"})
    app.transfer.on_log("등록 완료: 회의록_1차.docx (텍스트 12청크)")
    info = {"file_index": 2, "file_total": 4, "file_name": names[1], "unit_index": 25, "unit_total": 75,
            "unit_label": "저장"}
    app.transfer.on_progress(info)
    app.update_progress_display(info)
    app.transfer.stop_requested = True
    stop_lines = ["중지됨(일부만 저장): 요구사항정의서.pdf (저장된 항목 25개)", "시작 안 함(중지): 설계서.pptx",
                  "시작 안 함(중지): 보고서.hwpx",
                  "[안내] 사용자 요청으로 등록을 중단했습니다 (전체 4개 중 1개 처리 후 중지, 시작 안 함 2개)."]
    for line in stop_lines:
        app.transfer.on_log(line)
    app.listbox.delete(0, "end")
    for line in ["총 4개 파일 등록 시작...", "등록 완료: 회의록_1차.docx (텍스트 12청크)",
                 "[알림] 중지 요청됨 - 이미 보낸 요청의 응답을 받은 뒤 멈춥니다."] + stop_lines:
        app.listbox.insert("end", line)
    app.transfer.started_at = time.time() - 41
    app._transfer_finish()
    settle(900)
    import tkinter.font as tkfont
    first_line_w = tkfont.Font(root=root, font=app.transfer_result_label.cget("font")).measure(
        app.transfer_result_label.cget("text").split("\n")[0])
    shot(box_of(card3, 2), [
        (1, app.transfer_result_label.winfo_rootx() + first_line_w + 18, app.transfer_result_label.winfo_rooty() + 9),
        (2, app.transfer_file_tree.winfo_rootx() + app.transfer_file_tree.winfo_width() - 70,
         app.transfer_file_tree.winfo_rooty() - 10),
    ], "usage_06_stopped.png")

    # 7) 검색 품질 점검(시험용 값 - 통신 없음, 질문 목록은 임시 폴더)
    import quality_send
    import search_quality as sq
    sq.data_dir = lambda: tmp / "quality"
    app._toggle_quality_panel()
    w = app.quality_widgets
    w["mode"].set("user")
    app._refresh_quality_mode()
    w["text"].insert("1.0", sq.to_text([sq.Question(q, d) for q, d in sq.EXAMPLES]))
    app._quality_sender = quality_send.Sender(tools_fn=lambda store: {quality_send.EVAL_TOOL, quality_send.FEEDBACK_TOOL})
    app._quality_sender.find_tools("mine")
    app._quality_done(sq.Report(total=2, rows=[sq.Row(1, 1, 10, 120), sq.Row(2, 3, 10, 180)]), "mine", "custom",
                      {"questions": [], "skipped": 0, "finished": quality_send.stamp(),
                       "fingerprint": app._quality_sender.fingerprint("mine")})
    app.paned.sash_place(0, 0, app.paned.winfo_height() - 160)
    settle(900)
    card = w["panel"].master.master
    view = card.master
    while not (isinstance(view, tk.Canvas) and view.cget("yscrollcommand")):
        view = view.master
    view.yview_moveto((card.winfo_rooty() - view.winfo_rooty() + view.canvasy(0) - 6) / view.bbox("all")[3])
    settle(600)
    shot(box_of(card, 2), [
        (1, w["open"].winfo_rootx() + w["open"].winfo_width() + 8, w["open"].winfo_rooty() + 4),
        (2, w["text"].winfo_rootx() + w["text"].winfo_width() - 40, w["text"].winfo_rooty() - 14),
        (3, w["stop"].winfo_rootx() + w["stop"].winfo_width() + 16, w["stop"].winfo_rooty() + 14),
        (4, w["send"]["check"].winfo_rootx() + w["send"]["check"].winfo_width() + 12, w["send"]["check"].winfo_rooty() + 10),
    ], "usage_07_quality.png")
    root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())
