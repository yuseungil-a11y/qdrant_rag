r"""
4.5.0: 등록이 끝난 뒤 원본(끌어다 놓거나 선택한 파일·폴더)을 휴지통(Windows 휴지통 / macOS 휴지통)으로 옮긴다.

사용자 결정(바꾸지 않음):
  1. 휴지통으로만 옮긴다 - 영구 삭제는 절대 하지 않는다.
  2. (4.5.0 개발 중 사용자 결정 변경) 등록 실패·중지로 처리 안 된 파일은 옮기지 않고 남긴다([실패 파일 다시 시도]에 씀).
     (QA M4, 사용자 대신 내린 되돌릴 수 있는 결정) 옮기는 것은 내용이 저장된 파일(본문은 저장됐지만 안의 그림 일부를
     읽지 못한 파일 포함)과 정말 빈 파일(0바이트·빈 .txt/.md)뿐이다. 지원하지 않는 형식·이미지 처리가 꺼진 그림 파일·
     글자를 뽑지 못한 문서는 저장소에 아무것도 들어가지 않으므로 남긴다(그림 '저장' 실패는 일부만 저장 -> 남김).
     폴더는 모든 파일이 끝났을 때만 통째로 옮기고, 아니면 끝난 파일만 하나씩 옮긴 뒤 폴더(와 남은 파일)는 둔다.
  3. 파일등록(끌어다 놓기, 파일 선택, 폴더 선택)에만 적용. 위키 등록·텍스트 등록 등에는 쓰지 않는다.

안전 규칙(이 모듈이 지킨다 - gui.py는 "언제 부를지"만 정한다):
  - 휴지통 대신 영구 삭제가 될 수 있는 경우(네트워크·UNC 경로, SUBST·연결 드라이브처럼 실제 위치가 다른 드라이브, 이동식
    드라이브, 휴지통 끔, 휴지통 최대 크기보다 큰 항목, 너무 긴 경로)는 OS 함수를 부르기 전에 미리 걸러 원본을 그대로 두고
    사유를 남긴다(can_recycle). Windows에서는 혹시 미리 거르기가 틀려도 FOF_WANTNUKEWARNING으로 "영구 삭제" 경고 창이
    뜨게 해(조용히 지우지 않음) 마지막 안전장치로 둔다. 64비트가 아니면(구조체 배치 미확인) 아무것도 옮기지 않는다.
  - 드라이브 루트·마운트 지점, 사용자 홈, 바탕 화면/문서/다운로드, 공용 사용자 폴더, AppData(Roaming/Local) 자체(와 그
    상위), 이 프로그램 폴더와 데이터 폴더는 거부(refuse_reason). 바탕 화면 등의 하위 폴더는 괜찮다.
  - 등록할 파일 목록을 만든 뒤 폴더에 새로 생긴 파일, 계획을 세운 뒤 크기·수정 시각이 바뀐 파일은 남긴다(옮기기 직전에
    다시 확인, 폴더 통째 이동은 직전에 다시 살핀다).
  - 심볼릭 링크·정션(재분석 지점 중 다른 위치를 가리키는 것)은 따라가지 않는다: 폴더 안에 하나라도 있으면 폴더 통째 이동을
    하지 않고, 링크 아래가 아닌 일반 파일만 하나씩 옮긴다. 끌어다 놓은 항목 자체가 링크면 건너뛴다.
  - 이름 끝이 공백·마침표인 파일(Windows에서 다른 파일과 같은 경로로 해석될 수 있음)은 남기고, 그런 파일이 있는 폴더는
    통째로 옮기지 않는다. 경로가 겹치는 파일들은 모두 남긴다.
  - 옮긴 뒤 원래 위치에 남아 있는지 다시 확인해 실제 결과만 "이동함"으로 기록한다.

언제 부를지(중지·오류·하나도 등록 안 됨·체크한 저장소 일부를 건너뜀이면 아무것도 지우지 않음)는 gui.py가 정하고, 이
모듈은 decide_skip_all()로 판단 함수만 제공한다. OS 호출(recycle/can_recycle)은 시험에서 가짜로 바꿔 넣을 수 있다.
"""
from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

# 파일별 등록 결과(gui.py가 register 결과로 만든다)
FILE_OK = "ok"
FILE_KEEP_ORIGINAL = "ok_keep"  # 등록은 됐지만 원본이 유일한 사본(그림 파일을 경로로만 저장 등) - 남김
FILE_PARTIAL = "partial"
FILE_FAILED = "failed"
FILE_SKIPPED = "skipped"  # 일부러 건너뜀(지원하지 않는 형식·이미지 처리 꺼짐) - 저장된 것 없음 -> 남김(QA M4)
FILE_EMPTY = "empty"  # 정말 빈 파일(0바이트, 또는 일반 텍스트인데 내용 없음) - 잃을 것이 없어 옮김
FILE_NO_TEXT = "no_text"  # 저장할 글자·그림 없음(스캔 문서에 이미지 처리 꺼짐 등) - 남김
FILE_NOT_RUN = "not_run"  # 중지·중단으로 시작 안 함

# 같은 파일 결과가 여러 개면(같은 파일을 폴더와 따로 함께 놓음 등) 더 나쁜 쪽을 쓴다
_SEVERITY = {FILE_OK: 0, FILE_EMPTY: 0, FILE_SKIPPED: 1, FILE_KEEP_ORIGINAL: 2, FILE_NO_TEXT: 3, FILE_PARTIAL: 4, FILE_NOT_RUN: 5,
             FILE_FAILED: 6}
SUCCESS = (FILE_OK, FILE_KEEP_ORIGINAL)
TRASHABLE = (FILE_OK, FILE_EMPTY)  # 내용이 저장됐거나 정말 빈 파일만 옮긴다
SKIP_REASONS_ALLOWED = {"unsupported", "empty", "image_processing_off"}  # register.SKIP_REASONS_ALLOWED와 같음

_STATUS_TEXT = {FILE_PARTIAL: "일부만 저장", FILE_FAILED: "등록 실패", FILE_SKIPPED: "건너뜀(지원하지 않는 형식·이미지 처리 꺼짐)",
                FILE_EMPTY: "빈 파일",
                FILE_NOT_RUN: "시작 안 함(중지·중단)", FILE_NO_TEXT: "저장할 글자·그림 없음",
                FILE_KEEP_ORIGINAL: "원본이 유일한 사본"}
_KEEP_REASON = {
    FILE_FAILED: "등록 실패(읽기·변환 실패 포함) - [실패 파일 다시 시도]에 쓰도록 남김",
    FILE_NOT_RUN: "처리하지 않음(중지·중단) - [실패 파일 다시 시도]에 쓰도록 남김",
    FILE_PARTIAL: "일부만 저장됨(그림 저장 실패 포함) - 확인이 필요해 남김(다시 보내면 중복될 수 있어 자동 재시도 대상 아님)",
    FILE_NO_TEXT: "저장할 글자·그림이 없음(스캔 문서라면 '이미지 처리'를 켜고 다시 등록) - 남김",
    FILE_KEEP_ORIGINAL: "문서 안에 등록되지 않은 내용(그림 등)이 있어 원본을 남김(그림·차트·개체·노트·메모, 그림 파일 자체·설명 "
                        "미저장, 표·글상자 추출 실패, 문자 인코딩 손실 등 - 파일별 이유는 위 진행 기록 참고)",
    FILE_SKIPPED: "저장소에 아무것도 들어가지 않음(지원하지 않는 형식이거나 이미지 처리 꺼짐) - 남김",
}

LIST_MAX = 30  # 로그에 이름을 나열하는 최대 개수(나머지는 개수만)
BATCH_SIZE = 200  # Windows 휴지통 이동 한 번에 넘기는 최대 항목 수

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_REPARSE_NAME_SURROGATE_BIT = 0x20000000  # 심볼릭 링크·정션(마운트 지점) 등 "다른 이름을 가리키는" 재분석 지점


def _key(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def _real_key(p) -> str:
    try:
        return os.path.normcase(os.path.realpath(str(p)))
    except (OSError, ValueError):
        return _key(p)


def _is_within(child: str, parent: str) -> bool:
    """child(정규화 키)가 parent와 같거나 그 아래인가."""
    if child == parent:
        return True
    parent_sep = parent if parent.endswith(os.sep) else parent + os.sep
    return child.startswith(parent_sep)


def odd_name(name: str) -> bool:
    """이름 끝이 공백·마침표(Windows 경로 정규화로 다른 파일과 같은 경로가 될 수 있음)."""
    return name not in (".", "..") and name != name.rstrip(" .")


def is_link_like(path) -> bool:
    """심볼릭 링크 또는 Windows 정션/다른 위치를 가리키는 재분석 지점이면 True. OneDrive 클라우드 파일처럼 이름을
    가리키지 않는 재분석 지점은 일반 파일로 본다. 상태를 읽을 수 없으면 안전하게 True."""
    try:
        st = os.lstat(str(path))
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
        tag = getattr(st, "st_reparse_tag", 0)
        return bool(tag & _REPARSE_NAME_SURROGATE_BIT) or tag == 0
    return False


def _stamp(path) -> tuple | None:
    """(크기, 수정 시각 ns) - 계획을 세울 때와 옮기기 직전을 비교한다. 읽지 못하면 None."""
    try:
        st = os.lstat(str(path))
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


# ---------------------------------------------------------------
# 보호 위치
# ---------------------------------------------------------------
@dataclass
class Protected:
    """no_ancestor: 이 위치 자체나 그 상위는 거부(하위는 허용 - 바탕 화면·문서·다운로드·홈 등).
    no_inside: 이 위치 자체·상위·하위 모두 거부(프로그램 폴더·데이터 폴더·시스템 폴더).
    app_dir_files: 이 폴더 바로 아래의 프로그램 파일(config.json, app.log 등)은 거부."""
    no_ancestor: list = field(default_factory=list)
    no_inside: list = field(default_factory=list)
    app_dir_files: list = field(default_factory=list)  # [(폴더, {이름(소문자)}, (접두사,...))]


def _windows_known_folders() -> list[str]:
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    result = []
    for guid_text in ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",   # 바탕 화면
                      "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",   # 문서
                      "{374DE290-123F-4565-9164-39C4925E467B}",   # 다운로드
                      "{DFDF76A2-C82A-4D63-906A-5644AC457385}"):  # 공용 사용자 폴더(C:\Users\Public)
        try:
            u = uuid.UUID(guid_text)
            g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            out = ctypes.c_wchar_p()
            fn = ctypes.windll.shell32.SHGetKnownFolderPath
            fn.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
            if fn(ctypes.byref(g), 0, None, ctypes.byref(out)) == 0 and out.value:
                result.append(out.value)
            if out:
                ctypes.windll.ole32.CoTaskMemFree(out)
        except Exception:  # noqa: BLE001 - 못 구하면 ~/Desktop 등 기본 경로만으로
            pass
    return result


def default_protected(app_dir: Path | None = None, data_dirs=(), exe_dir: Path | None = None,
                      source_dir: Path | None = None) -> Protected:
    """현재 PC 기준 보호 위치. app_dir = register.SCRIPT_DIR(설정·로그가 있는 폴더), data_dirs = incoming·extracted_images·
    extracted_text 등, exe_dir = 실행 파일 폴더(macOS는 .app 묶음), source_dir = 소스로 실행 중일 때 소스 폴더."""
    home = Path.home()
    no_ancestor = [home, home / "Desktop", home / "Documents", home / "Downloads",
                   home / "AppData" / "Roaming", home / "AppData" / "Local"]
    for env in ("USERPROFILE", "HOME", "OneDrive", "OneDriveCommercial", "OneDriveConsumer", "PUBLIC", "APPDATA",
                "LOCALAPPDATA"):
        v = os.environ.get(env)
        if v:
            no_ancestor.append(Path(v))
    no_ancestor += [Path(p) for p in _windows_known_folders()]
    no_inside = [Path(d) for d in data_dirs if d]
    if exe_dir:
        no_inside.append(Path(exe_dir))
    if source_dir:
        no_inside.append(Path(source_dir))
    if sys.platform == "win32":
        no_ancestor.append(Path(os.environ.get("SystemDrive", "C:") + "\\Users\\Public"))
        for env in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            v = os.environ.get(env)
            if v:
                no_inside.append(Path(v))
    elif sys.platform == "darwin":
        no_inside += [Path(p) for p in ("/System", "/Library", "/usr", "/bin", "/sbin", "/etc")]
        no_ancestor += [Path("/Applications"), Path("/Users"), Path("/Volumes"), Path("/Users/Shared"),
                        home / "Library"]
    app_dir_files = []
    if app_dir:
        no_ancestor.append(Path(app_dir))
        app_dir_files.append((Path(app_dir), {"config.json", "db_config.json", "neo4j_config.json", "window_state.json"},
                              ("app.log", "config.json.", "utinfo_vdr")))
    return Protected(no_ancestor=no_ancestor, no_inside=no_inside, app_dir_files=app_dir_files)


def refuse_reason(path, protected: Protected) -> str | None:
    """이 원본을 휴지통으로 옮기면 안 되는 이유(없으면 None). 확인 중 오류가 나면 그 자체가 남기는 이유가 된다."""
    try:
        return _refuse_reason(path, protected)
    except Exception as e:  # noqa: BLE001 - 예: SUBST 경로에서 os.path.ismount가 WinError 87
        return f"위치를 확인하지 못해 남김({type(e).__name__})"


def _refuse_reason(path, protected: Protected) -> str | None:
    p = Path(path)
    raw = str(p)
    if raw.startswith("\\\\") or raw.startswith("//"):
        return "네트워크 경로(UNC)라 휴지통을 쓸 수 없음 - 영구 삭제가 될 수 있어 남김"
    if odd_name(p.name) or odd_name(os.path.basename(raw.rstrip("\\/"))):
        return "이름 끝이 공백·마침표라 다른 파일과 경로가 겹칠 수 있어 남김"
    if not os.path.lexists(raw):
        return "원본이 이미 없음"
    if is_link_like(p):
        return "링크(심볼릭 링크·정션)라 남김 - 링크를 따라가 다른 위치를 지우지 않도록"
    keys = {_key(p), _real_key(p)}
    absp = os.path.abspath(raw)
    if Path(absp).parent == Path(absp):
        return "드라이브(볼륨) 최상위라 남김"
    try:
        if os.path.ismount(absp):
            return "드라이브(볼륨) 최상위·마운트 지점이라 남김"
    except OSError as e:
        return f"드라이브 정보를 확인하지 못해 남김({type(e).__name__})"
    for prot in protected.no_ancestor:
        pk = {_key(prot), _real_key(prot)}
        if any(_is_within(b, a) for a in keys for b in pk):
            return f"보호 위치({prot})이거나 그 상위 폴더라 남김"
    for prot in protected.no_inside:
        pk = {_key(prot), _real_key(prot)}
        if any(_is_within(b, a) or _is_within(a, b) for a in keys for b in pk):
            return f"이 프로그램·시스템 폴더({prot})와 겹쳐 남김"
    for folder, names, prefixes in protected.app_dir_files:
        fk = {_key(folder), _real_key(folder)}
        for a in keys:
            parent = os.path.dirname(a)
            name = os.path.basename(a)
            if parent in fk and (name in names or name.startswith(prefixes)):
                return "이 프로그램의 설정·로그 파일이라 남김"
    return None


# ---------------------------------------------------------------
# 파일 목록 세기·폴더 살피기
# ---------------------------------------------------------------
def count_by_ext(targets, limit: int = 200000, nonempty_only: bool = False) -> dict:
    """확인 창 안내용 - 놓은 항목 안 파일의 확장자(소문자)별 개수. 너무 많으면 limit에서 멈춘다.
    nonempty_only: 0바이트 파일은 세지 않음(빈 파일은 형식과 무관하게 옮기므로 '남길 파일'에서 뺀다)."""
    counts: dict = {}
    seen = 0
    for t in targets:
        p = Path(t)
        try:
            it = p.rglob("*") if p.is_dir() else [p]
            for f in it:
                if seen >= limit:
                    return counts
                if f.is_file():
                    if nonempty_only and f.stat().st_size == 0:
                        continue
                    ext = f.suffix.lower() or "(확장자 없음)"
                    counts[ext] = counts.get(ext, 0) + 1
                    seen += 1
        except OSError:
            pass
    return counts


def count_files(targets) -> int:
    """확인 창에 보여 줄 대략의 파일 수(register.register_targets와 같은 기준 - 폴더는 그 아래 모든 파일)."""
    n = 0
    for t in targets:
        p = Path(t)
        try:
            if p.is_dir():
                n += sum(1 for f in p.rglob("*") if f.is_file())
            elif p.exists():
                n += 1
        except OSError:
            pass
    return n


@dataclass
class Scan:
    files: dict  # 정규화 키 -> Path (링크를 거치지 않고 닿는 일반 파일, 이름이 정상이고 키가 겹치지 않는 것)
    links: list  # 폴더 안에서 만난 링크·정션·알 수 없는 항목
    errors: list  # 읽지 못한 하위 항목
    total_size: int = 0
    odd: list = field(default_factory=list)       # 이름 끝 공백·마침표 또는 키가 겹친 항목
    odd_keys: set = field(default_factory=set)
    stamps: dict = field(default_factory=dict)    # 정규화 키 -> (크기, 수정 시각)


def scan_folder(root: Path) -> Scan:
    """링크·정션은 따라가지 않고 폴더 안 일반 파일을 모은다."""
    files, links, errors, odd, odd_keys, stamps = {}, [], [], [], set(), {}
    total = 0
    stack = [str(root)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as e:
            errors.append((d, type(e).__name__))
            continue
        for e in entries:
            if odd_name(e.name):
                odd.append(Path(e.path))
                odd_keys.add(_key(e.path))
                continue
            if is_link_like(e.path):
                links.append(Path(e.path))
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    k = _key(e.path)
                    if k in files:  # 다른 이름인데 같은 경로로 해석됨 - 둘 다 남긴다
                        odd.append(Path(e.path))
                        odd_keys.add(k)
                        continue
                    st = e.stat(follow_symlinks=False)
                    files[k] = Path(e.path)
                    stamps[k] = (st.st_size, st.st_mtime_ns)
                    total += st.st_size
                else:
                    links.append(Path(e.path))  # 장치 파일 등 알 수 없는 항목 - 통째 이동하지 않게
            except OSError as ex:
                errors.append((e.path, type(ex).__name__))
    for k in odd_keys:
        p = files.pop(k, None)
        if p is not None:
            odd.append(p)
            stamps.pop(k, None)
    return Scan(files=files, links=links, errors=errors, total_size=total, odd=odd, odd_keys=odd_keys, stamps=stamps)


# ---------------------------------------------------------------
# 계획 세우기
# ---------------------------------------------------------------
@dataclass
class Item:
    path: Path              # 휴지통으로 옮길 항목(폴더 통째 또는 파일 하나)
    target: Path            # 사용자가 놓은 원래 항목
    kind: str               # "folder" / "file"
    files: list             # 이 항목에 포함된(등록 대상이었던) 파일들
    size: int = 0
    stamps: dict = field(default_factory=dict)  # 계획 때의 (크기, 수정 시각) - 옮기기 직전에 다시 비교


@dataclass
class Plan:
    items: list = field(default_factory=list)
    kept: list = field(default_factory=list)       # [(경로, 사유)]
    notes: list = field(default_factory=list)      # 로그용 추가 안내


# ---------------------------------------------------------------
# 휴지통 이동 허용 목록(4.5.0 사용자 결정 - 이 함수 하나가 기준, 오류가 나면 남김)
# ---------------------------------------------------------------
TRASH_WHITELIST_EXTS = (".txt", ".md", ".docx", ".pdf")
NOT_WHITELISTED_REASON = "이 형식은 원본 삭제 대상이 아니라 남김(등록은 됨)"

# .docx 안에서 허용하는 부분(이 프로그램이 글자를 뽑는 부분과 글자 없는 서식·설정). 이 밖의 항목이 하나라도 있으면 남김.
_DOCX_ALLOWED_EXACT = {
    "[content_types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/stylesWithEffects.xml".lower(),
    "word/settings.xml", "word/websettings.xml", "word/fonttable.xml", "word/numbering.xml", "word/footnotes.xml",
    "word/endnotes.xml", "word/comments.xml", "word/commentsextended.xml", "word/commentsids.xml",
    "word/commentsextensible.xml", "word/people.xml",
}
_DOCX_ALLOWED_PREFIX = ("docprops/",)
# 정확한 이름 규칙(QA Low: 'word/headerEVIL/...' 같은 임의 경로를 허용하지 않음)
_DOCX_ALLOWED_RE = re.compile(
    r"^word/(?:header\d+\.xml|footer\d+\.xml|theme/theme\d+\.xml"
    r"|_rels/(?:document|header\d+|footer\d+|footnotes|endnotes|comments|settings|numbering|styles|fonttable)\.xml\.rels)$")
# 글자를 뽑는 XML 안에 이 요소가 있으면 남김(그림·개체·수식·삽입 문서·컨트롤 등 - 저장되지 않는 내용)
_DOCX_RISKY_TAGS = (b"<w:drawing", b"<w:object", b"<w:pict", b"<v:imagedata", b"<v:shape", b"<w:altChunk",
                    b"<m:oMath", b"<w:control", b"<w14:contentPart", b"<w:embed", b"<o:OLEObject", b"<w:subDoc",
                    # QA 5차: 등록하지 않는 부가 정보 - 변경 추적의 삭제 글, 필드 코드(HYPERLINK 주소 등), 하이퍼링크(주소는
                    # 관계 파일에만 있음)가 있으면 남긴다
                    b"<w:delText", b"<w:instrText", b"<w:hyperlink", b"<w:fldSimple")


def trash_whitelist_reason(path) -> str | None:
    """휴지통으로 옮겨도 되면 None, 아니면 남기는 이유. 허용: (a) 0바이트 파일(형식 무관), (b) 엄격하게 디코딩되는
    .txt/.md, (c) 표준 부분만 있고 그림·차트·개체·수식 등이 없는 .docx, (d) 글자층이 있고 그림·주석·양식·첨부·암호가
    없는 .pdf. 그 밖의 형식은 모두 남긴다. 판단 중 오류가 나면 남긴다(fail closed)."""
    try:
        return _trash_whitelist_reason(Path(path))
    except Exception as e:  # noqa: BLE001
        return f"원본 삭제 가능 여부를 확인하지 못해 남김({type(e).__name__})"


def _trash_whitelist_reason(p: Path) -> str | None:
    st_ = os.lstat(str(p))
    if st_.st_size == 0:
        return None
    ext = p.suffix.lower()
    if ext not in TRASH_WHITELIST_EXTS:
        return NOT_WHITELISTED_REASON
    if ext in (".txt", ".md"):
        import register
        _text, lossy = register.decode_text_bytes(p.read_bytes())
        return "문자 인코딩을 정확히 알 수 없어 남김" if lossy else None
    if ext == ".docx":
        return _docx_whitelist_reason(p)
    return _pdf_whitelist_reason(p)


def _empty_custom_xml(z, name: str) -> bool:
    """customXml(Word 기본 문서에도 있는 참고문헌 목록 등) 중 글자가 하나도 없는 것만 허용."""
    low = name.lower()
    if not low.startswith("customxml/"):
        return False
    if low.startswith("customxml/_rels/") or low.rsplit("/", 1)[-1].startswith("itemprops"):
        return True
    if not low.endswith(".xml"):
        return False
    from xml.etree import ElementTree as ET
    root = ET.fromstring(z.read(name))
    return not any((el.text or "").strip() or (el.tail or "").strip() for el in root.iter())


def _docx_whitelist_reason(p: Path) -> str | None:
    import zipfile
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        extra = [n for n in names if not n.endswith("/") and n.lower() not in _DOCX_ALLOWED_EXACT
                 and not n.lower().startswith(_DOCX_ALLOWED_PREFIX) and not _DOCX_ALLOWED_RE.match(n.lower())
                 and not _empty_custom_xml(z, n)]
        if extra:
            return f".docx 안에 등록되지 않는 부분({', '.join(extra[:3])}{' 등' if len(extra) > 3 else ''})이 있어 남김"
        for n in names:
            low = n.lower()
            if low == "word/document.xml" or (low.startswith(("word/header", "word/footer")) and low.endswith(".xml")) \
                    or low in ("word/footnotes.xml", "word/endnotes.xml", "word/comments.xml"):
                data = z.read(n)
                hit = next((t for t in _DOCX_RISKY_TAGS if t in data), None)
                if hit:
                    return f".docx 안에 등록되지 않는 내용({hit[1:].decode()})이 있어 남김"
    return None


PDF_GARBAGE_RATIO = 0.01   # 이상한 글자(사용자 정의 영역·대체 문자·제어 문자 등) 비율이 이보다 크면 남김
PDF_MIN_REAL_RATIO = 0.3   # 글자·숫자(한글 포함) 비율이 이보다 작으면 남김


def _pdf_char_kind(c: str) -> str:
    """"bad"(깨진 글자층의 흔적) / "real"(글자·숫자) / "other"(문장부호 등)."""
    import unicodedata
    o = ord(c)
    if 0xE000 <= o <= 0xF8FF or o >= 0xF0000 or c == "\ufffd":
        return "bad"
    cat = unicodedata.category(c)
    if cat in ("Cc", "Cf", "Co", "Cs", "Cn"):
        return "bad"
    return "real" if cat[0] in "LN" else "other"


def _pdf_whitelist_reason(p: Path) -> str | None:
    """글자만 있는 PDF인지(QA 5차): 모든 쪽에 진짜 글자층이 있고(빈 쪽·그림만·벡터 그림만인 쪽이 있으면 남김), 깨진 글자층
    (사용자 정의 영역·대체 문자·제어 문자 1% 초과, 글자·숫자 비율 30% 미만)이 아니며, 그림(인라인 그림 포함)·주석·입력란·
    링크·첨부·암호가 없어야 한다."""
    import fitz
    doc = fitz.open(str(p))
    try:
        if doc.needs_pass or doc.is_encrypted:
            return "암호가 걸린 PDF라 남김"
        if doc.page_count == 0:
            return "쪽이 없는 PDF라 남김"
        if doc.embfile_count() > 0:
            return "첨부 파일이 있는 PDF라 남김"
        if doc.is_form_pdf:
            return "양식(입력란)이 있는 PDF라 남김"
        total = bad = real = 0
        for page in doc:
            if page.get_images(full=True) or page.get_image_info():
                return "그림이 있는 PDF라 남김(그림은 원본에만 있을 수 있음)"
            if page.first_annot is not None or page.first_widget is not None:
                return "주석·입력란이 있는 PDF라 남김"
            if page.get_links():
                return "링크가 있는 PDF라 남김(링크 주소는 등록되지 않음)"
            text = page.get_text()
            if not text.strip():
                return f"글자층이 없는 쪽({page.number + 1}쪽)이 있는 PDF라 남김(그림·벡터 도형·빈 쪽일 수 있음)"
            for c in text:
                if c.isspace():
                    continue
                total += 1
                kind = _pdf_char_kind(c)
                if kind == "bad":
                    bad += 1
                elif kind == "real":
                    real += 1
        if total == 0:
            return "글자층이 없는 PDF라 남김"
        if bad / total > PDF_GARBAGE_RATIO or real / total < PDF_MIN_REAL_RATIO:
            return "글자층이 깨져 있는 PDF라 남김(글꼴 문자 정보 없음 등)"
    finally:
        doc.close()
    return None


def build_plan(targets, processed_files, protected: Protected, file_status: dict | None = None) -> Plan:
    """targets: 사용자가 놓은 항목, processed_files: 등록 때 모은 파일 목록(register_targets가 처리한 전체).
    file_status(정규화 키 -> FILE_*): 주면 완료·건너뜀(TRASHABLE) 파일만 옮기고, 그 밖의 파일은 남긴다
    (4.5.0 사용자 결정 변경 - 실패 파일은 [실패 파일 다시 시도]에 쓰도록 남김). 없으면 모두 옮길 수 있는 것으로 본다."""
    plan = Plan()
    collected: dict = {}
    poisoned: set = set()
    for f in processed_files:
        p = Path(f)
        k = _key(p)
        if odd_name(p.name) or (k in collected and str(collected[k]) != str(p)):
            poisoned.add(k)  # 이름 끝 공백·마침표 또는 같은 경로로 해석되는 다른 이름 - 그 경로는 모두 남김
            plan.kept.append((p, "이름 끝이 공백·마침표이거나 다른 파일과 경로가 겹쳐 남김"))
        collected.setdefault(k, p)
    trashable = {k: p for k, p in collected.items() if k not in poisoned}
    if file_status is not None:
        for k in list(trashable):
            st = file_status.get(k, FILE_NOT_RUN)
            if st not in TRASHABLE:
                plan.kept.append((trashable.pop(k), _KEEP_REASON.get(st, "등록 결과를 알 수 없어 남김")))
    # 4.5.0(사용자 결정, QA 4차): 허용 목록 - 여기 통과한 파일만 옮긴다(나머지는 등록만 하고 원본은 남김)
    for k in list(trashable):
        why = trash_whitelist_reason(trashable[k])
        if why:
            plan.kept.append((trashable.pop(k), why))
    seen_folders: list[str] = []
    ordered = sorted({_key(t): Path(t) for t in targets}.values(), key=lambda p: len(str(p)))
    for target in ordered:
        tk_ = _key(target)
        if any(_is_within(tk_, f) for f in seen_folders):
            continue  # 이미 다룬 폴더 안에 있는 항목(같은 것을 따로 놓음)
        reason = refuse_reason(target, protected)
        if reason:
            plan.kept.append((target, reason))
            continue
        if target.is_dir():
            seen_folders.append(tk_)
            _plan_folder(plan, target, collected, trashable)
        else:
            if tk_ not in collected:
                plan.kept.append((target, "등록 대상 목록에 없던 파일이라 남김"))
                continue
            if tk_ not in trashable:
                continue  # 위에서 사유와 함께 남김
            stamp = _stamp(target)
            plan.items.append(Item(path=target, target=target, kind="file", files=[target],
                                   size=stamp[0] if stamp else 0, stamps={tk_: stamp}))
    return plan


def _plan_folder(plan: Plan, folder: Path, collected: dict, trashable: dict):
    scan = scan_folder(folder)
    folder_key = _key(folder)
    current = scan.files
    new_files = [p for k, p in current.items() if k not in collected]
    kept_results = [p for k, p in current.items() if k in collected and k not in trashable]
    if not scan.links and not scan.errors and not scan.odd and not new_files and not kept_results:
        plan.items.append(Item(path=folder, target=folder, kind="folder", files=list(current.values()),
                               size=scan.total_size, stamps=dict(scan.stamps)))
        return
    # 폴더 통째로는 옮기지 않는다 - 처리가 끝난 일반 파일만 하나씩(링크 아래 파일은 이미 scan에서 빠짐)
    reasons = []
    if kept_results:
        reasons.append(f"등록 실패 등으로 남긴 파일 {len(kept_results)}개")
    if new_files:
        reasons.append(f"등록 목록을 만든 뒤 새로 생긴 파일 {len(new_files)}개")
        for p in new_files[:LIST_MAX]:
            plan.kept.append((p, "등록 목록을 만든 뒤 새로 생긴 파일(처리하지 않음)이라 남김"))
        if len(new_files) > LIST_MAX:
            plan.notes.append(f"새로 생긴 파일 {len(new_files) - LIST_MAX}개는 목록 생략(모두 남김)")
    if scan.links:
        reasons.append(f"링크·정션 {len(scan.links)}개")
        for p in scan.links[:LIST_MAX]:
            plan.kept.append((p, "링크·정션(따라가지 않음)이라 남김"))
    if scan.odd:
        reasons.append(f"이름 끝 공백·마침표 또는 경로가 겹치는 항목 {len(scan.odd)}개")
        for p in scan.odd[:LIST_MAX]:
            plan.kept.append((p, "이름 끝이 공백·마침표이거나 다른 파일과 경로가 겹쳐 남김"))
    if scan.errors:
        reasons.append(f"읽지 못한 하위 항목 {len(scan.errors)}개")
        for p, why in scan.errors[:LIST_MAX]:
            plan.kept.append((Path(p), f"읽지 못함({why})이라 남김"))
    plan.kept.append((folder, "폴더는 남김(" + ", ".join(reasons) + ") - 처리가 끝난 파일만 하나씩 휴지통으로"))
    for k, p in current.items():
        if k in trashable and k not in scan.odd_keys:
            stamp = scan.stamps.get(k)
            plan.items.append(Item(path=p, target=folder, kind="file", files=[p], size=stamp[0] if stamp else 0,
                                   stamps={k: stamp}))
    via_link = sum(1 for k in trashable if _is_within(k, folder_key) and k not in current)
    if via_link > 0:
        plan.notes.append(f"{folder}: 등록 목록에 있었지만 링크 아래이거나 이미 없어진 파일 {via_link}개는 건드리지 않음")


def recheck_item(item: Item) -> str | None:
    """옮기기 직전 다시 확인 - 계획 뒤 바뀌었으면 남기는 사유."""
    if item.kind == "file":
        if is_link_like(item.path):
            return "계획 뒤 링크로 바뀌었거나 없어져 남김"
        if _stamp(item.path) != item.stamps.get(_key(item.path)):
            return "계획을 세운 뒤 파일이 바뀌어(크기·수정 시각) 남김"
        return None
    if is_link_like(item.path):
        return "계획 뒤 폴더가 링크로 바뀌었거나 없어져 남김"
    scan = scan_folder(item.path)
    if scan.links or scan.errors or scan.odd:
        return "계획 뒤 폴더 안에 링크·읽지 못하는 항목이 생겨 남김"
    if set(scan.files) != set(item.stamps):
        return "계획 뒤 폴더 안 파일이 바뀌어(새 파일 생김·없어짐) 남김"
    if any(scan.stamps.get(k) != v for k, v in item.stamps.items()):
        return "계획 뒤 폴더 안 파일 내용이 바뀌어(크기·수정 시각) 남김"
    return None


# ---------------------------------------------------------------
# OS 호출 (Windows / macOS)
# ---------------------------------------------------------------
class RecycleUnavailable(Exception):
    pass


# Windows 상수
_DRIVE_TYPES = {0: "알 수 없는 드라이브", 1: "잘못된 경로", 2: "이동식 드라이브", 3: "고정 드라이브",
                4: "네트워크 드라이브", 5: "CD/DVD", 6: "RAM 디스크"}
_DRIVE_FIXED = 3
_MAX_PATH = 260
_DEFAULT_BIN_PERCENT = 5  # 휴지통 최대 크기를 모를 때 볼륨 크기의 이 비율로 보수적으로 본다


def _is_64bit() -> bool:
    import ctypes
    return ctypes.sizeof(ctypes.c_void_p) == 8


def _win_reg_dword(root, subkey: str, name: str):
    import winreg
    try:
        with winreg.OpenKey(root, subkey) as k:
            value, typ = winreg.QueryValueEx(k, name)
            return int(value) if typ == winreg.REG_DWORD else None
    except OSError:
        return None


def _win_volume_info(path: str):
    """(볼륨 루트, 드라이브 종류, 볼륨 GUID 또는 None, 볼륨 전체 크기 또는 None)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    buf = ctypes.create_unicode_buffer(1024)
    k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    if not k32.GetVolumePathNameW(path, buf, 1024):
        raise RecycleUnavailable("볼륨을 확인하지 못함")
    root = buf.value
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    drive_type = k32.GetDriveTypeW(root)
    guid = None
    vbuf = ctypes.create_unicode_buffer(64)
    k32.GetVolumeNameForVolumeMountPointW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    if k32.GetVolumeNameForVolumeMountPointW(root, vbuf, 64):
        v = vbuf.value  # \\?\Volume{GUID}\
        start, end = v.find("{"), v.find("}")
        if start >= 0 and end > start:
            guid = v[start:end + 1]
    total = ctypes.c_ulonglong(0)
    k32.GetDiskFreeSpaceExW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    size = total.value if k32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), None) else None
    return root, drive_type, guid, size


def win_can_recycle(path: Path, size: int) -> str | None:
    """Windows: 이 항목을 휴지통으로 옮길 수 있으면 None, 아니면(영구 삭제가 될 수 있으면) 사유."""
    import winreg
    if not _is_64bit():
        return "64비트가 아닌 실행 환경이라 휴지통 이동을 하지 않음(남김)"
    raw = os.path.abspath(str(path))
    if raw.startswith("\\\\"):
        return "네트워크 경로라 휴지통이 없음(영구 삭제될 수 있어 남김)"  # realpath 전에 - 끊긴 공유에서 오래 멈추지 않게
    if odd_name(os.path.basename(str(path).rstrip("\\/"))):
        return "이름 끝이 공백·마침표라 남김"
    try:
        real = os.path.realpath(str(path))
    except (OSError, ValueError) as e:
        return f"실제 위치를 확인하지 못해 남김({type(e).__name__})"
    if real.startswith("\\\\?\\UNC\\") or (real.startswith("\\\\") and not real.startswith("\\\\?\\")):
        return "네트워크 경로라 휴지통이 없음(영구 삭제될 수 있어 남김)"
    raw_drive = os.path.splitdrive(raw)[0].upper()
    real_drive = os.path.splitdrive(real[4:] if real.startswith("\\\\?\\") else real)[0].upper()
    if raw_drive != real_drive:
        # SUBST·연결 드라이브·다른 드라이브로 가는 정션 - 어느 드라이브의 휴지통 설정이 적용될지 확실하지 않음
        return f"실제 위치가 다른 드라이브({real_drive or '알 수 없음'})라 남김(SUBST·연결 드라이브 등)"
    if len(raw) >= _MAX_PATH - 1 or len(real) >= _MAX_PATH - 1:
        return "경로가 너무 길어 휴지통으로 옮길 수 없음(남김)"
    try:
        root, drive_type, guid, vol_size = _win_volume_info(real)
    except RecycleUnavailable as e:
        return f"{e}(남김)"
    if drive_type != _DRIVE_FIXED:
        return f"{_DRIVE_TYPES.get(drive_type, '알 수 없는 드라이브')}({root})라 휴지통이 없을 수 있음(영구 삭제될 수 있어 남김)"
    policies = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        if _win_reg_dword(hive, policies, "NoRecycleFiles") == 1:
            return "그룹 정책으로 휴지통이 꺼져 있음(영구 삭제될 수 있어 남김)"
    bitbucket = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket"
    nuke = max_mb = None
    if guid:
        nuke = _win_reg_dword(winreg.HKEY_CURRENT_USER, bitbucket + "\\Volume\\" + guid, "NukeOnDelete")
        max_mb = _win_reg_dword(winreg.HKEY_CURRENT_USER, bitbucket + "\\Volume\\" + guid, "MaxCapacity")
    if nuke is None:
        nuke = _win_reg_dword(winreg.HKEY_CURRENT_USER, bitbucket, "NukeOnDelete")
    if nuke == 1:
        return f"이 드라이브({root})의 휴지통 설정이 '바로 삭제'로 되어 있음(남김)"
    limit = max_mb * 1024 * 1024 if max_mb else None
    percent = None
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        percent = _win_reg_dword(hive, policies, "RecycleBinSize")
        if percent is not None:
            break
    if vol_size:
        if percent is not None:
            policy_limit = vol_size * percent // 100
            limit = policy_limit if limit is None else min(limit, policy_limit)
        if limit is None:
            limit = vol_size * _DEFAULT_BIN_PERCENT // 100
    if limit is None:
        return "휴지통 최대 크기를 확인하지 못함(남김)"
    if size > limit:
        return f"휴지통 최대 크기({limit // (1024 * 1024)}MB)보다 커서 영구 삭제될 수 있음(남김)"
    return None


def win_recycle(paths: list, hwnd: int | None = None) -> None:
    """SHFileOperationW(FO_DELETE + FOF_ALLOWUNDO)로 휴지통으로 옮긴다. FOF_WANTNUKEWARNING: 혹시 휴지통 대신 영구
    삭제가 되려 하면 경고 창으로 사용자에게 묻는다(조용히 지우지 않음 - FOF_NOERRORUI는 일부러 넣지 않음).
    hwnd = 메인 창 핸들(경고·사용 중 창이 메인 창 뒤에 숨지 않게). 아래 구조체 배치는 64비트 기준이라 그 밖에서는 거부."""
    import ctypes
    from ctypes import wintypes
    if not _is_64bit():
        raise RecycleUnavailable("64비트가 아닌 실행 환경")
    for p in paths:
        if odd_name(Path(p).name):
            raise RecycleUnavailable("이름 끝이 공백·마침표인 항목이 섞여 있음")

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p),
                    ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    if ctypes.sizeof(SHFILEOPSTRUCTW) != 56:  # x64 SDK 배치(8바이트 정렬) - 다르면 부르지 않는다
        raise RecycleUnavailable("SHFILEOPSTRUCTW 배치가 예상과 다름")
    FO_DELETE = 3
    FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_WANTNUKEWARNING = 0x4, 0x10, 0x40, 0x4000
    text = "\0".join(os.path.abspath(str(p)) for p in paths) + "\0\0"
    buf = ctypes.create_unicode_buffer(text, len(text) + 1)  # 목록 끝은 NUL 두 개(+ 여유 하나)
    op = SHFILEOPSTRUCTW(hwnd=hwnd or None, wFunc=FO_DELETE, pFrom=ctypes.cast(buf, ctypes.c_void_p), pTo=None,
                         fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_WANTNUKEWARNING)
    ole32 = ctypes.windll.ole32
    hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED (이미 초기화돼 있어도 무방)
    try:
        fn = ctypes.windll.shell32.SHFileOperationW
        fn.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
        rc = fn(ctypes.byref(op))
    finally:
        if hr in (0, 1):
            ole32.CoUninitialize()
    if op.fAnyOperationsAborted:
        raise RecycleUnavailable("휴지통 이동이 취소됨")
    if rc != 0:
        raise RecycleUnavailable(f"휴지통 이동 실패(코드 0x{rc:x})")


def mac_can_recycle(path: Path, size: int) -> str | None:
    """macOS: NSFileManager trashItemAtURL은 휴지통이 없는 볼륨에서 영구 삭제하지 않고 오류를 돌려주므로 여기서는
    따로 거르지 않는다(실제 동작은 macOS에서 확인하지 못함 - CHANGELOG 참고)."""
    return None


def mac_recycle(paths: list, hwnd: int | None = None) -> None:
    """NSFileManager.trashItemAtURL:resultingItemURL:error: (PyObjC 없이 ctypes로 Objective-C 런타임 호출)."""
    import ctypes
    import ctypes.util
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc") or "/usr/lib/libobjc.A.dylib")
    ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
    objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]
    send_addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value

    def msg(obj, sel, restype, argtypes=(), *args):
        fn = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(send_addr)
        return fn(obj, objc.sel_registerName(sel), *args)

    pool = objc.objc_autoreleasePoolPush()
    try:
        manager = msg(objc.objc_getClass(b"NSFileManager"), b"defaultManager", ctypes.c_void_p)
        failures = []
        for p in paths:
            s = msg(objc.objc_getClass(b"NSString"), b"stringWithUTF8String:", ctypes.c_void_p, (ctypes.c_char_p,),
                    os.path.abspath(str(p)).encode("utf-8"))
            url = msg(objc.objc_getClass(b"NSURL"), b"fileURLWithPath:", ctypes.c_void_p, (ctypes.c_void_p,), s)
            err = ctypes.c_void_p(None)
            ok = msg(manager, b"trashItemAtURL:resultingItemURL:error:", ctypes.c_byte,
                     (ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)), url, None,
                     ctypes.byref(err))
            if not ok:
                desc = "알 수 없는 오류"
                if err.value:
                    d = msg(err.value, b"localizedDescription", ctypes.c_void_p)
                    if d:
                        raw = msg(d, b"UTF8String", ctypes.c_char_p)
                        if raw:
                            desc = raw.decode("utf-8", "replace")
                failures.append(f"{Path(p).name}: {desc}")
        if failures:
            raise RecycleUnavailable("; ".join(failures[:5]))
    finally:
        objc.objc_autoreleasePoolPop(pool)


def platform_functions(hwnd: int | None = None):
    """(can_recycle, recycle(paths)) 또는 지원하지 않는 OS면 (None, None)."""
    if sys.platform == "win32":
        return win_can_recycle, (lambda paths: win_recycle(paths, hwnd))
    if sys.platform == "darwin":
        return mac_can_recycle, mac_recycle
    return None, None


# ---------------------------------------------------------------
# 실행·보고
# ---------------------------------------------------------------
@dataclass
class Report:
    trashed: list = field(default_factory=list)   # [Item]
    kept: list = field(default_factory=list)      # [(경로, 사유)]
    notes: list = field(default_factory=list)


def execute_plan(plan: Plan, can_recycle=None, recycle=None, hwnd: int | None = None, on_start=None) -> Report:
    """on_start(n): 실제로 옮기기 시작하기 직전(화면에 "휴지통 이동 중" 표시용)."""
    report = Report(kept=list(plan.kept), notes=list(plan.notes))
    if can_recycle is None and recycle is None:
        can_recycle, recycle = platform_functions(hwnd)
    if recycle is None:
        for item in plan.items:
            report.kept.append((item.path, "이 운영체제에서는 휴지통 이동을 지원하지 않아 남김"))
        return report
    ready = []
    for item in plan.items:
        try:
            why = can_recycle(item.path, item.size) if can_recycle else None
        except Exception as e:  # noqa: BLE001 - 확인 못 하면 안전하게 남김
            why = f"휴지통 사용 가능 여부를 확인하지 못함({type(e).__name__})"
        if why:
            report.kept.append((item.path, why))
        else:
            ready.append(item)
    if ready and on_start is not None:
        try:
            on_start(len(ready))
        except Exception:  # noqa: BLE001 - 화면 표시 실패가 이동을 막지 않게
            pass
    for start in range(0, len(ready), BATCH_SIZE):
        batch = []
        for it in ready[start:start + BATCH_SIZE]:
            try:
                changed = recheck_item(it)  # 옮기기 직전 다시 확인(크기·수정 시각·새 파일·링크)
            except Exception as e:  # noqa: BLE001
                changed = f"다시 확인하지 못해 남김({type(e).__name__})"
            if changed:
                report.kept.append((it.path, changed))
            else:
                batch.append(it)
        if not batch:
            continue
        error = None
        try:
            recycle([it.path for it in batch])
        except Exception as e:  # noqa: BLE001 - 결과는 아래에서 항목별로 다시 확인
            error = str(e) or type(e).__name__
        for it in batch:
            if os.path.lexists(str(it.path)):
                report.kept.append((it.path, f"휴지통으로 옮기지 못함({error or '원래 위치에 그대로 있음'})"))
            else:
                report.trashed.append(it)
    return report


# 등록은 됐지만 원본을 남겨야 하는 표시(register가 파일별 counter에 남김). 첫 시도와 자동 재전송 결과에 똑같이 쓴다.
KEEP_MARKS = ("original_only", "docx_partial", "lossy_decode", "unstored_content")


def has_keep_marks(counter: dict | None) -> bool:
    return bool(counter) and any(counter.get(m) for m in KEEP_MARKS)


def summarize_run(run_report: dict, classify) -> tuple[dict, int]:
    """register.main(run_report=...) 결과 -> (정규화 키 -> FILE_*, 등록 성공 파일 수).
    classify = register.classify_outcome (첫 값이 "ok"면 오류·실패 항목 없음).
      FILE_OK            실제로 저장된 것이 있고 실패 항목 없음(또는 자동 재전송으로 성공). 문서 안 그림 일부를 읽지
                         못했어도 본문이 저장됐으면 여기(그림 '읽기' 실패는 파일 실패로 보지 않음 - 그림 '저장' 실패는 PARTIAL).
      FILE_KEEP_ORIGINAL 저장됐지만 원본에만 남은 내용이 있음(counter의 original_only / docx_partial / lossy_decode /
                         unstored_content - 그림 파일을 경로로만 저장, 표 추출 실패, 인코딩 손실, 이미지 처리 꺼짐·그림 수 제한으로
                         처리하지 않은 그림, 차트·개체·노트·메모 등). 크기 기준으로 건너뛴 그림은 일부러 안 쓰는 것이라 해당 없음.
      FILE_EMPTY         정말 빈 파일(counter["skip_reason"] == "empty": 0바이트, 또는 .txt/.md인데 내용 없음) - 옮김.
      FILE_SKIPPED       지원하지 않는 형식·이미지 처리 꺼짐(저장된 것 없음) - 남김, 다시 시도 안 함.
      FILE_NO_TEXT       저장할 글자·그림 없음(counter["no_text"], 스캔 문서에 이미지 처리 꺼짐 등) - 남김, 다시 시도 안 함.
      FILE_FAILED        저장된 것 없이 오류·실패 항목으로 끝남, 읽기·변환 실패(read_failed), 사유를 모르는 "저장 0".
      FILE_PARTIAL       일부만 저장(오류·중지) - 다시 보내면 중복되므로 자동으로 다시 보내지 않는다.
      FILE_NOT_RUN       업로드 중지·오류 중단으로 시작하지 않았거나, 시작했지만 아무것도 저장되지 않은 채 중지됨.
    같은 파일 결과가 여러 개면 더 나쁜 쪽을 쓴다."""
    status: dict = {}
    retried = run_report.get("retried_ok") or ()
    retried_map = {}
    if isinstance(retried, dict):
        retried_map = {_key(p): c for p, c in retried.items()}
    else:
        retried_map = {_key(p): None for p in retried}

    def put(k, s):
        old = status.get(k)
        if old is None or _SEVERITY[s] > _SEVERITY[old]:
            status[k] = s

    for o in run_report.get("outcomes") or []:
        k = _key(o["path"])
        counter = o.get("counter") or {}
        stored = counter.get("stored", 0) or 0
        if k in retried_map:
            rc = retried_map[k] or {}
            # 4.5.0(QA H5): 자동 재전송으로 성공한 경우도 첫 시도·재전송 결과 모두에 같은 남김 표시 검사를 한다
            put(k, FILE_KEEP_ORIGINAL if (has_keep_marks(rc) or has_keep_marks(counter)) else FILE_OK)
            continue
        if o.get("stopped"):
            put(k, FILE_PARTIAL if stored > 0 else FILE_NOT_RUN)
            continue
        try:
            kind = classify(o)[0]
        except Exception:  # noqa: BLE001
            kind = "error"
        if kind == "ok":
            if stored > 0:
                put(k, FILE_KEEP_ORIGINAL if has_keep_marks(counter) else FILE_OK)
            elif counter.get("read_failed"):
                put(k, FILE_FAILED)
            elif counter.get("skip_reason") == "empty":
                put(k, FILE_EMPTY)
            elif counter.get("skip_reason") in SKIP_REASONS_ALLOWED:
                put(k, FILE_SKIPPED)
            elif counter.get("no_text"):
                put(k, FILE_NO_TEXT)
            else:
                put(k, FILE_FAILED)  # 사유를 모르는 "저장 0" - 건너뜀으로 보지 않는다(남기고 다시 시도 대상)
        else:
            put(k, FILE_PARTIAL if stored > 0 else FILE_FAILED)
    for f in run_report.get("files") or []:
        status.setdefault(_key(f), FILE_NOT_RUN)
    return status, sum(1 for v in status.values() if v in SUCCESS)


def retry_candidates(files, status: dict) -> tuple[list, list]:
    """[실패 파일 다시 시도] 대상(등록 실패 + 중지·중단으로 시작 안 함)과, 다시 보내지 않는 일부 저장 파일 목록.
    완료·건너뜀·저장할 내용 없음·원본 유일 사본은 어느 쪽에도 넣지 않는다. files 순서를 유지하고 중복은 뺀다."""
    retry, partial, seen = [], [], set()
    for f in files:
        k = _key(f)
        if k in seen:
            continue
        seen.add(k)
        st = status.get(k)
        if st in (FILE_FAILED, FILE_NOT_RUN):
            retry.append(Path(f))
        elif st == FILE_PARTIAL:
            partial.append(Path(f))
    return retry, partial


def decide_skip_all(stopped: bool, aborted: bool, success_count: int, stores_missing=()) -> str | None:
    """아무것도 지우지 않아야 하면 그 사유. 중지·예외 중단·성공 0개·체크한 저장소 일부를 실제로 쓰지 못함."""
    if stopped:
        return "업로드 중지를 눌러 원본을 하나도 지우지 않았습니다."
    if aborted:
        return "등록이 오류로 중단되어 원본을 하나도 지우지 않았습니다."
    if stores_missing:
        return (f"체크한 저장소 중 {', '.join(stores_missing)}에는 주소가 설정되지 않아 저장하지 못했으므로 원본을 하나도 "
                "지우지 않았습니다([설정...] > [Qdrant 저장소] 확인).")
    if success_count <= 0:
        return "등록에 성공한 파일이 하나도 없어(서버 연결 실패 등) 원본을 하나도 지우지 않았습니다."
    return None


def _names(paths, limit=LIST_MAX) -> str:
    names = [Path(p).name for p in paths]
    text = ", ".join(names[:limit])
    if len(names) > limit:
        text += f" 외 {len(names) - limit}개"
    return text


def format_report(report: Report, file_status: dict) -> list[str]:
    """진행 로그용 문구. file_status: 정규화 키(_key) -> FILE_* (등록 결과)."""
    lines = []
    total_files = 0
    for item in report.trashed:
        bad = [f for f in item.files if file_status.get(_key(f), FILE_SKIPPED) != FILE_OK]
        total_files += len(item.files)
        if item.kind == "folder":
            line = f"[휴지통] 이동함(폴더): {item.path} - 파일 {len(item.files)}개"
        else:
            line = f"[휴지통] 이동함: {item.path}"
        if bad:
            groups = {}
            for f in bad:
                groups.setdefault(file_status.get(_key(f), FILE_SKIPPED), []).append(f)
            detail = "; ".join(f"{_STATUS_TEXT.get(k, k)} {len(v)}개: {_names(v)}" for k, v in groups.items())
            line += f" (빈 파일도 함께 옮김 - {detail})"
        lines.append(line)
    for path, why in report.kept:
        lines.append(f"[휴지통] 남김: {path} - {why}")
    for note in report.notes:
        lines.append(f"[휴지통] 참고: {note}")
    lines.append("[휴지통] 기준: 등록에 성공한 파일 중 허용 목록에 드는 것만 옮깁니다 - 일반 텍스트(.txt)·마크다운(.md), "
                 "그림·차트·개체가 없는 .docx, 모든 쪽에 글자만 있는 .pdf(그림·주석·링크·입력란·첨부·암호 없음), 빈 파일(0바이트). 그 밖의 "
                 "형식은 등록만 하고 원본은 남기며, 등록 실패·시작 안 함·일부만 저장·글자를 뽑지 못함·인코딩 손실 파일도 남깁니다.")
    lines.append(f"[휴지통] 결과: {len(report.trashed)}개 항목(파일 {total_files}개)을 휴지통으로 옮김, "
                 f"{len(report.kept)}개 항목은 남김. 휴지통에서 복원할 수 있습니다.")
    return lines


def trash_after_registration(targets, processed_files, file_status: dict, protected: Protected,
                             can_recycle=None, recycle=None, hwnd: int | None = None, on_start=None) -> list[str]:
    """등록이 정상으로 끝났을 때(gui가 decide_skip_all로 확인한 뒤) 호출. 로그 문구 목록을 돌려준다.
    완료·건너뜀 파일만 옮기고 그 밖의 파일은 남긴다(build_plan)."""
    plan = build_plan(targets, processed_files, protected, file_status)
    report = execute_plan(plan, can_recycle=can_recycle, recycle=recycle, hwnd=hwnd, on_start=on_start)
    return format_report(report, file_status)
