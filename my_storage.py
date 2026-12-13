"""
4.4.0: "내 개인 저장소" 검색 화면용 순수 함수(결과 표시 형식, 원본 파일 위치 확인·보기).

저장소에서 온 metadata(source 등)는 신뢰하지 않는다.
- 파일 위치는 "이 PC에 실제로 있는 절대 경로의 파일"만 인정한다(UNC·장치 경로·상대 경로·제어 문자 거부).
- 파일은 열거나 실행하지 않고, 탐색기/Finder에서 선택해 보여주기만 한다. 셸은 쓰지 않는다.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

ALL_PROJECTS = "전체"
MAX_PATH_LENGTH = 4096
_DRIVE_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def safe_local_source(source, platform: str | None = None) -> str | None:
    """source가 이 PC에 실제로 있는 파일의 안전한 절대 경로면 정리한 경로, 아니면 None."""
    platform = platform or sys.platform
    if not isinstance(source, str) or not source or len(source) > MAX_PATH_LENGTH:
        return None
    if any(ord(c) < 32 for c in source):
        return None
    if source.startswith(("\\\\", "//", "\\/", "/\\")):  # UNC, \\?\ 장치 경로
        return None
    if platform == "win32":
        # 드라이브 문자로 시작하는 절대 경로만. 그 뒤의 ':'(대체 데이터 스트림)와 따옴표 등은 거부
        if not _DRIVE_ABSOLUTE_RE.match(source) or any(c in source[2:] for c in ':"<>|*?'):
            return None
    elif not source.startswith("/"):
        return None
    try:
        path = os.path.normpath(source)
        return path if os.path.isfile(path) else None
    except (OSError, ValueError):
        return None


def reveal_file(path: str, platform: str | None = None) -> bool:
    """safe_local_source()를 통과한 파일을 폴더에서 선택해 보여준다(파일 자체는 열지 않음). 실패하면 False."""
    platform = platform or sys.platform
    checked = safe_local_source(path, platform)
    if checked is None:
        return False
    try:
        if platform == "win32":
            return _select_in_explorer(checked)
        if platform == "darwin":
            subprocess.Popen(["open", "-R", checked])  # -R: 열지 않고 Finder에서 보여주기
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(checked)])  # 폴더만 연다
        return True
    except Exception:
        return False


def _select_in_explorer(path: str) -> bool:
    """명령줄 해석을 거치지 않는 셸 API(SHOpenFolderAndSelectItems)로 탐색기에서 파일을 선택한다."""
    import ctypes

    shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong]
    initialized = ole32.CoInitialize(None) in (0, 1)
    try:
        pidl = shell32.ILCreateFromPathW(path)
        if not pidl:
            return False
        try:
            return shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0
        finally:
            shell32.ILFree(pidl)
    finally:
        if initialized:
            ole32.CoUninitialize()


def _one_line(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def is_image_result(metadata: dict) -> bool:
    return metadata.get("type") == "image" or bool(metadata.get("has_image"))


def file_name(metadata: dict) -> str:
    """결과 목록의 파일 이름(Windows·macOS 경로 구분자 모두). source가 없으면 제목."""
    source = _one_line(metadata.get("source"))
    name = re.split(r"[\\/]", source.rstrip("\\/"))[-1] if source else ""
    return name or _one_line(metadata.get("title")) or "(이름 없음)"


def chunk_label(metadata: dict) -> str:
    if is_image_result(metadata):
        page = metadata.get("page")
        return "[이미지]" + (f" p{_one_line(page)}" if page not in (None, "") else "")
    index = metadata.get("chunk_index")
    return _one_line(index) if index is not None else ""


def result_row(metadata: dict) -> tuple[str, str, str, str]:
    """(파일 이름, 사업 코드, 날짜, 청크 번호) - 날짜는 작성날짜, 없으면 등록일."""
    date = _one_line(metadata.get("doc_date")) or _one_line(metadata.get("registered_at"))[:10]
    return file_name(metadata), _one_line(metadata.get("project_code")), date, chunk_label(metadata)


def preview_text(entry: dict) -> str:
    metadata = entry.get("metadata") or {}
    prefix = "[이미지]\n" if is_image_result(metadata) else ""
    return prefix + str(entry.get("content") or "")


def copy_text(entry: dict) -> str:
    """[복사]: 본문 + 출처."""
    metadata = entry.get("metadata") or {}
    source = _one_line(metadata.get("source")) or _one_line(metadata.get("title")) or "(알 수 없음)"
    where = chunk_label(metadata)
    if where and not where.startswith("[이미지]"):
        where = f"청크 {where}"
    return f"{preview_text(entry)}\n\n출처: {source}" + (f" ({where})" if where else "")
