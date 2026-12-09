r"""
qdrant_register_gui.exe 자기 자신의 자동 업데이트 확인/설치.

mcp_config_helper.py의 MediaWiki MCP 서버 업데이트와 같은 방식(이 git 저장소 자체를
"최신 버전" 기준으로 삼음)을 이 프로그램 자신에도 적용한다.

2026-09-06부터 Windows 빌드가 onefile(단일 exe)에서 onedir(설치 폴더)로 바뀌었다
(qdrant_register_gui.spec 참고 - onefile의 실행 시점 압축해제가 일부 환경에서 불안정해서
매번 다른 파일이 빠진 것처럼 보이는 에러가 여러 PC/VM에서 재현됨). 그래서 자기업데이트도
"exe 파일 하나 교체"가 아니라 "설치 폴더 전체를 새 폴더로 통째 교체"하는 방식으로 바뀌었다.
실행 중인 프로그램이 자기 자신을 담은 폴더를 스스로 지울 수는 없다는 제약은 여전하므로:
    1) 새 배포판(zip)을 받아 해시 검증 후, 설치 폴더의 형제 폴더(<설치폴더명>_new)에 압축 해제
    2) 현재 설치 폴더와 새 폴더를 맞바꾸고 재실행하는 배치 스크립트를 임시 폴더에 생성
    3) 그 배치 스크립트를 별도 프로세스로 띄우고, 이 프로그램은 스스로 종료
    4) 배치 스크립트가 (실행 중인 exe가 폴더를 붙잡고 있어 폴더 이름 변경이 실패하는 동안
       재시도하며 "프로세스 종료 대기"를 구현) 폴더를 통째로 교체하고 새 버전을 다시 실행

주의: 이전(2.18.3 이전) onefile 버전을 쓰던 사용자는 이 방식 변경 이후 버전으로 자기업데이트를
통해 넘어올 수 없다(자기업데이트로 받은 zip 바이트를 그대로 exe로 착각해 실행하려 하면 깨짐).
그 사용자들은 최초 1회 GitHub에서 새 zip을 수동으로 받아 재설치해야 한다.

현재는 Windows onedir exe만 지원한다 - macOS는 이미 onedir(.app 번들)이라 방식이 또 다르고,
아직 이 자기-업데이트 기능의 대상이 아니다(소스에서 직접 실행 중일 때도 지원 안 함 - 그럴
땐 git pull로 업데이트하면 되므로).
"""
import hashlib
import logging
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import requests

# gui.py가 루트 로거에 파일 핸들러(설치 폴더의 app.log)를 달아두므로, 여기서는 그냥
# 이름만 있는 로거를 가져다 쓰면 자동으로 같은 파일에 남는다(2026-09-06, "_new 폴더만
# 생기고 교체 안 됨" 실패가 반복 보고돼 배치 스크립트가 뜨기도 전에 실패하는 경우까지
# 잡으려고 추가).
log = logging.getLogger(__name__)

APP_MANIFEST_URL = "https://raw.githubusercontent.com/yuseungil-a11y/qdrant_rag/main/releases/manifest.json"
RAW_BASE_URL = "https://raw.githubusercontent.com/yuseungil-a11y/qdrant_rag/main/"

# 3.4.1부터 배포 zip은 저장소 파일이 아니라 GitHub Release 첨부파일로 올릴 수 있다 - 이 경우
# manifest.windows.path가 https://github.com/.../releases/download/... 전체 URL이다(그 다운로드는
# GitHub CDN으로 302 리디렉션됨). 전체 URL은 아래 (scheme, 호스트, 포트, 경로 접두사)와 정확히
# 일치하는 것만 허용한다(resolve_download_url). 실제 신뢰 경계는 저장소 main의 manifest.json
# 무결성과 TLS이고, 이 검사는 그 manifest가 가리킬 수 있는 곳을 이 저장소의 Release로 좁히고
# 경로 우회(../ 등)로 다른 저장소의 파일을 받는 일을 막는 용도다.
ALLOWED_RELEASE = ("https", "github.com", None, "/yuseungil-a11y/qdrant_rag/releases/")
DOWNLOAD_TIMEOUT = (10, 60)  # (연결, 청크 사이 읽기) 초 - 파일 전체 시간 제한이 아니라 큰 파일도 안전
DOWNLOAD_LOG_STEP = 10 * 1024 * 1024


def _version_tuple(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in v.strip().split("."))
    except ValueError:
        return (0,)


_BAD_URL_CHARS = re.compile(r"[\x00-\x20\x7f-\uffff\\%?#@]")  # 제어문자/공백/비ASCII/백슬래시/퍼센트 인코딩/쿼리/프래그먼트/userinfo
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _check_path_segments(path: str, what: str) -> None:
    if _BAD_URL_CHARS.search(path):
        raise RuntimeError(f"허용되지 않은 문자가 들어 있는 {what}입니다: {path!r}")
    if any(seg in ("", ".", "..") or seg.endswith(".") for seg in path.strip("/").split("/")) or posixpath.normpath(path) != path.rstrip("/"):
        raise RuntimeError(f"허용되지 않은 경로 형식의 {what}입니다: {path!r}")


def resolve_download_url(path: str, raw_base_url: str | None = None, allowed_release=None) -> str:
    """manifest.windows.path -> 검증을 마친 최종 다운로드 URL(실제 요청에 쓰는 문자열은 항상
    이 반환값 그대로). http(s)://로 시작하면 전체 URL로 보고 scheme/호스트/포트/경로 접두사를
    정확히 비교하며(userinfo 불가, 경로의 '.', '..', 인코딩된 점, 백슬래시, 제어문자 거부),
    아니면 저장소 안의 상대경로로 보고 '..'/선행 '/'/'\\'/'%'/':' 등을 거부한다."""
    if not isinstance(path, str) or not path:
        raise RuntimeError("manifest.json의 path가 비어 있습니다")
    # 비ASCII는 전부 거부(정규식의 \uffff 범위로는 이모지 등 U+10000 이상 문자가 빠져나감)
    if not path.isascii():
        raise RuntimeError(f"허용되지 않은 문자가 들어 있는 경로입니다: {path!r}")
    # urlsplit은 탭/개행을 조용히 지우므로(WHATWG 규칙), 파싱 전에 원본 문자열 전체를 검사한다
    if _BAD_URL_CHARS.search(path.replace("?", "").replace("#", "").replace("@", "").replace("%", "")):
        raise RuntimeError(f"허용되지 않은 문자가 들어 있는 경로입니다: {path!r}")
    if path.lower().startswith(("http://", "https://")):
        scheme, host, port, prefix = ALLOWED_RELEASE if allowed_release is None else allowed_release
        parts = urlsplit(path)
        try:
            actual_port = parts.port
        except ValueError:
            raise RuntimeError(f"허용되지 않은 다운로드 주소입니다: {path}")
        if (parts.scheme != scheme or parts.hostname != host or actual_port != port
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or "@" in parts.netloc):
            raise RuntimeError(f"허용되지 않은 다운로드 주소입니다: {path}")
        _check_path_segments(parts.path, "다운로드 주소")
        if not parts.path.startswith(prefix) or not posixpath.normpath(parts.path).startswith(prefix.rstrip("/") + "/"):
            raise RuntimeError(f"허용되지 않은 다운로드 주소입니다: {path}")
        authority = host if port is None else f"{host}:{port}"
        return f"{scheme}://{authority}{parts.path}"
    if ":" in path or path.startswith("/"):
        raise RuntimeError(f"허용되지 않은 상대경로입니다: {path!r}")
    _check_path_segments(path, "상대경로")
    return (RAW_BASE_URL if raw_base_url is None else raw_base_url) + path


def normalize_sha256(value) -> str:
    """manifest의 sha256 -> 소문자 64자리 16진수. 없거나 형식이 틀리면 거부(항상 필수)."""
    text = str(value or "").strip().lower()
    if not _SHA256_RE.fullmatch(text):
        raise RuntimeError("manifest.json의 sha256이 없거나 형식이 올바르지 않아 업데이트를 받을 수 없습니다")
    return text


def download_verified(url: str, dest: Path, expected_hash: str) -> str:
    """resolve_download_url()이 돌려준 url을 스트리밍으로 dest에 저장하면서 sha256을 계산하고,
    기대값과 다르면 파일을 지우고 예외를 던진다. 리디렉션(GitHub Release -> CDN)은 따라가되,
    https로 시작한 요청이 http로 내려가는 것은 막는다. 반환: 실제 sha256."""
    expected_hash = normalize_sha256(expected_hash)
    digest = hashlib.sha256()
    size = 0
    next_log = DOWNLOAD_LOG_STEP
    try:
        with requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT, allow_redirects=True) as resp:
            resp.raise_for_status()
            if url.startswith("https://") and any(
                not r.url.startswith("https://") for r in [*resp.history, resp]
            ):
                raise RuntimeError("다운로드가 https가 아닌 주소로 넘어가 중단했습니다")
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    f.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if size >= next_log:
                        log.info("다운로드 중: %d MB", size // (1024 * 1024))
                        next_log += DOWNLOAD_LOG_STEP
        log.info("다운로드 완료: %d bytes", size)
        actual = digest.hexdigest()
        if actual != expected_hash:
            raise RuntimeError("다운로드한 파일의 해시가 일치하지 않습니다 (받은 파일이 손상되었을 수 있음)")
        log.info("해시 검증 통과: %s", actual)
        return actual
    except BaseException:
        Path(dest).unlink(missing_ok=True)
        raise


def fetch_update_zip(manifest_entry: dict, dest: Path, raw_base_url: str | None = None, allowed_release=None) -> str:
    """manifest 항목 하나로 검증->다운로드->해시 확인을 한 번에 수행(검증한 URL 그대로 요청)."""
    url = resolve_download_url(manifest_entry.get("path"), raw_base_url, allowed_release)
    expected = normalize_sha256(manifest_entry.get("sha256"))
    log.info("다운로드 시작: %s", url)
    return download_verified(url, dest, expected)


# 임시 폴더의 update.bat/kill 스크립트/디버그 로그/zip 이름은 설치 폴더 이름과 무관한 ASCII 고정
# 접두사를 쓴다 - 폴더 이름에 (, ), ', [, @ 등이 있으면 cmd가 따옴표 경로를 잘못 해석해 bat이
# 실행되지 않고 앱만 사라진 사례가 있었다(3.4.2 QA R1). bat/ps1은 PID를 붙여 충돌을 피하고,
# 디버그 로그는 다음 시작 때 안내창이 위치를 알 수 있도록 고정 이름으로 둔다.
_DEBUG_LOG_NAME = "utinfo_vdr_update_debug.log"


def _app_dir() -> Path:
    """현재 실행 중인 exe가 들어있는 설치 폴더(onedir 배포의 최상위 폴더)."""
    return Path(sys.executable).resolve().parent


def cleanup_stale_update_files() -> dict | None:
    """이전 업데이트에서 남은 <설치폴더>_old/<설치폴더>_update_failed.log 등을 프로그램 시작 시
    정리한다. 이 시점엔 이미 새(또는 복원된) 폴더로 실행 중이라 old 폴더를 잠글 프로세스가
    없으므로 안전하게 지울 수 있다(배치 스크립트의 삭제 재시도가 실패했거나 남은 부산물 등 대비).

    실패 로그(<설치폴더>_update_failed.log)가 있었다면 이전 업데이트가 실패해서 배치 스크립트가
    기존 프로그램을 복원·재실행한 것이므로, 조용히 지우지 않고 안내할 수 있게 내용을 읽어
    {"detail": 로그 내용, "debug_log": 자세한 단계 로그 경로}로 돌려준다(없으면 None). 호출부가
    이 값을 화면에 보여준다. 실패한 시도가 남긴 <설치폴더>_new 폴더는 다음 업데이트가 시작할 때
    다시 만들기 전에 지운다(_install_from_zip)."""
    if not (sys.platform == "win32" and getattr(sys, "frozen", False)):
        return None
    notice = None
    try:
        app_dir = _app_dir()
        old_dir = app_dir.with_name(app_dir.name + "_old")
        if old_dir.exists():
            shutil.rmtree(old_dir, ignore_errors=True)
        fail_log = app_dir.with_name(app_dir.name + "_update_failed.log")
        if fail_log.exists():
            try:
                detail = fail_log.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                detail = ""
            notice = {
                "detail": detail,
                "debug_log": str(Path(tempfile.gettempdir()) / _DEBUG_LOG_NAME),
            }
            fail_log.unlink(missing_ok=True)
        breadcrumb = app_dir.with_name(app_dir.name + "_update_debug_로그위치.txt")
        if breadcrumb.exists():
            breadcrumb.unlink(missing_ok=True)
    except Exception:
        pass  # 정리 실패해도 앱 실행 자체를 막을 이유는 없음
    return notice


def check_for_app_update(current_version: str) -> dict:
    """반환: {"ok": bool, "update_available": bool, "message": str, "manifest_entry": dict|None,
    "latest_version": str|None}
    - Windows에서 이 프로그램이 exe로 실행 중일 때만 의미가 있다(소스 실행/다른 OS는 대상 아님)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return {
            "ok": False, "update_available": False,
            "message": "자기 업데이트는 Windows exe 실행 시에만 지원됩니다.",
            "manifest_entry": None, "latest_version": None,
        }
    try:
        # raw.githubusercontent.com은 파일이 바뀐 뒤에도 몇 분간 CDN에 캐시된 이전 내용을
        # 돌려줄 수 있다(실측 확인) - 매번 다른 쿼리 문자열을 붙여 캐시를 우회한다.
        resp = requests.get(APP_MANIFEST_URL, params={"_": str(time.time())}, timeout=10)
        resp.raise_for_status()
        manifest = resp.json()
    except Exception as e:
        return {
            "ok": False, "update_available": False, "message": f"업데이트 정보 확인 실패: {e}",
            "manifest_entry": None, "latest_version": None,
        }

    entry = manifest.get("windows")
    latest_version = manifest.get("version")
    if not entry or not latest_version:
        return {
            "ok": False, "update_available": False, "message": "manifest.json에 Windows용 항목이 없습니다.",
            "manifest_entry": None, "latest_version": None,
        }

    update_available = _version_tuple(latest_version) > _version_tuple(current_version)
    message = f"새 버전 있음: v{latest_version}" if update_available else "최신 버전입니다."
    return {
        "ok": True, "update_available": update_available, "message": message,
        "manifest_entry": entry, "latest_version": latest_version,
    }


def download_and_apply_app_update(manifest_entry: dict) -> None:
    """새 배포판(zip)을 받아 해시 검증한 뒤, 설치 폴더 전체를 새 폴더로 맞바꿔서 재실행하는
    배치 스크립트를 띄우고 이 프로세스를 종료 준비 상태로 만든다(실제 종료는 호출부가
    root.destroy() 등으로 수행). 배치 스크립트가 폴더 교체+재실행을 담당하므로, 이 함수
    자체는 실행 중인 설치 폴더를 직접 건드리지 않는다(자기 자신이 들어있는 폴더를 통째로
    지우거나 옮길 수 없기 때문)."""
    if not (sys.platform == "win32" and getattr(sys, "frozen", False)):
        raise RuntimeError("자기 업데이트는 Windows exe 실행 시에만 지원됩니다.")

    unsafe = check_update_paths_safe()
    if unsafe:  # 다운로드 전에 거부 - 받은 뒤에야 막으면 76MB를 헛되이 받는다
        raise RuntimeError(unsafe)
    # 고유한 임시 파일 - 같은 이름의 파일을 미리 만들어 둔 다른 프로세스가 내용을 바꿔치기해도
    # 검증하지 않은 바이트를 풀지 않도록, 검증한 바로 그 파일에서만 압축을 푼다.
    fd, zip_name = tempfile.mkstemp(prefix="utinfo_vdr_update_", suffix=".zip")
    os.close(fd)
    zip_path = Path(zip_name)
    try:
        fetch_update_zip(manifest_entry, zip_path)
        _install_from_zip(zip_path)
    finally:
        zip_path.unlink(missing_ok=True)


# 업데이트 직전에 설치 폴더 안에서 실행 중인 이 프로그램의 프로세스를 종료한다. 종료 대상은
# "실행 파일 경로가 <설치폴더>\ 아래이고 이름이 허용 목록(이 프로그램 exe, mediawiki-mcp-server-
# windows.exe)에 있는 프로세스"뿐이다. 자손(ParentProcessId) 탐색은 PID 재사용 때문에 무관한 트리를
# 죽일 수 있어 쓰지 않는다(3.4.2 QA 치명 C1). 설치 폴더 밖의 같은 이름 프로세스, 설치 폴더 안의
# 다른 exe는 건드리지 않는다. 이 스크립트를 실행하는 PowerShell과 그 조상(update.bat의 cmd 등)은 제외.
# -DryRun이면 죽이지 않고 "WOULD-KILL"만 출력한다(검증용). 전체 실행에 시간 제한(40초)을 둔다.
_KILL_SCRIPT = r"""param([string]$AppDir, [string]$ExeName, [switch]$DryRun)
$ErrorActionPreference = 'SilentlyContinue'
$names = @($ExeName, 'mediawiki-mcp-server-windows.exe')
$job = Start-Job -ArgumentList $AppDir, $names, ([bool]$DryRun) -ScriptBlock {
    param([string]$AppDir, $names, [bool]$DryRun)
    $ErrorActionPreference = 'SilentlyContinue'
    $all = @(Get-CimInstance Win32_Process -OperationTimeoutSec 15)
    $keep = @{}
    $cur = $PID
    while ($cur -and -not $keep.ContainsKey([int]$cur)) {
        $keep[[int]$cur] = $true
        $p = $all | Where-Object { $_.ProcessId -eq $cur } | Select-Object -First 1
        if (-not $p) { break }
        $cur = $p.ParentProcessId
    }
    $prefix = $AppDir.TrimEnd('\') + '\'
    foreach ($p in $all) {
        if (-not $p.ExecutablePath) { continue }
        if (-not $p.ExecutablePath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
        if ($names -notcontains $p.Name) { continue }
        if ($keep.ContainsKey([int]$p.ProcessId)) { continue }
        if ($DryRun) {
            Write-Output ('WOULD-KILL ' + $p.ProcessId + ' ' + $p.ExecutablePath)
        } else {
            Write-Output ('stopping pid ' + $p.ProcessId + ' ' + $p.ExecutablePath)
            Stop-Process -Id $p.ProcessId -Force
        }
    }
}
if (Wait-Job $job -Timeout 40) { Receive-Job $job } else { Write-Output 'kill script timeout'; Stop-Job $job }
Remove-Job $job -Force
"""



# update.bat은 경로를 큰따옴표로 감싸지만, 지연 확장(!)/변수 확장(%)/캐럿(^)은 따옴표 안에서도 해석되고
# 폴더 이름은 따옴표 없이 echo에도 쓰인다 - 이런 문자가 설치 폴더나 임시 폴더 경로에 있으면 bat이
# 제대로 돌지 못해 앱이 말없이 사라질 수 있으므로 업데이트를 시작하기 전에 거부한다(M6).
_BAT_UNSAFE_CHARS = '^&!%;,="'


def check_update_paths_safe(app_dir: Path | None = None) -> str | None:
    """위험 문자가 있으면 사용자에게 보여줄 안내 문구를, 안전하면 None을 돌려준다."""
    app_dir = app_dir or _app_dir()
    bad = sorted({c for c in str(app_dir) if c in _BAT_UNSAFE_CHARS})
    if bad:
        return ("설치 폴더 이름에서 특수문자(%s)를 빼 주세요. 이 문자가 있으면 자동 업데이트 스크립트가 "
                "동작하지 못합니다(폴더: %s)." % (" ".join(bad), app_dir))
    bad = sorted({c for c in tempfile.gettempdir() if c in _BAT_UNSAFE_CHARS})
    if bad:
        return "임시 폴더 경로에 특수문자(%s)가 있어 자동 업데이트를 할 수 없습니다: %s" % (" ".join(bad), tempfile.gettempdir())
    return None


def _install_from_zip(zip_path: Path) -> None:
    app_dir = _app_dir()
    exe_name = Path(sys.executable).name
    unsafe = check_update_paths_safe(app_dir)
    if unsafe:
        raise RuntimeError(unsafe)
    if not ((app_dir / exe_name).is_file() and (app_dir / "_internal").is_dir()):
        raise RuntimeError(f"현재 설치 폴더 구성({exe_name} + _internal)이 예상과 달라 자동 업데이트를 하지 않습니다: {app_dir}")
    new_dir = app_dir.with_name(app_dir.name + "_new")
    old_dir = app_dir.with_name(app_dir.name + "_old")
    log.info("app_dir=%s new_dir=%s old_dir=%s tempdir=%s", app_dir, new_dir, old_dir, tempfile.gettempdir())
    if new_dir.exists():
        shutil.rmtree(new_dir, ignore_errors=True)
        if new_dir.exists():
            # 이전 시도(실패)가 남긴 폴더가 지워지지 않으면 그 위에 풀어 옛 파일이 섞이므로 중단
            raise RuntimeError(f"이전 업데이트가 남긴 폴더를 지우지 못했습니다. 직접 삭제 후 다시 시도하세요: {new_dir}")

    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(new_dir)
    log.info("압축 해제 완료: %s", new_dir)

    # 정상 배포판은 exe 본체+_internal이 압축 루트에 바로 있어야 하는데, 게시 과정에서
    # 폴더 자체(예: dist\utinfo_vdr 폴더 통째)를 압축해 "utinfo_vdr\utinfo_vdr.exe"처럼
    # 한 겹 더 감싸인 채 올라오는 실수가 실제로 있었다(2026-09-29 실사용 보고 - v3.3.0
    # 배포판이 이 상태로 게시돼 모든 사용자의 자기업데이트가 "배포판 구조가 예상과
    # 다름"으로 실패함). 루트에 exe가 없으면, 새로 풀린 폴더 바로 아래에 하위 폴더가
    # 정확히 하나만 있고 그 안에 exe가 있는지 확인해서 있으면 그 하위 폴더를 실제
    # 배포판 위치로 간주해 자동으로 보정한다 - 앞으로 같은 실수가 또 나도 자기업데이트가
    # 깨지지 않도록 방어.
    if not (new_dir / exe_name).exists():
        subdirs = [p for p in new_dir.iterdir() if p.is_dir()]
        if len(subdirs) == 1 and (subdirs[0] / exe_name).exists():
            log.info("배포판이 %s 하위 폴더에 한 겹 더 감싸여 있음 - 자동 보정", subdirs[0].name)
            nested = subdirs[0]
            for item in nested.iterdir():
                shutil.move(str(item), str(new_dir / item.name))
            nested.rmdir()
        else:
            shutil.rmtree(new_dir, ignore_errors=True)
            raise RuntimeError(f"받은 배포판 안에 {exe_name}이 없습니다 (배포판 구조가 예상과 다름)")

    # 배포 zip에는 exe 실행에 필요한 파일(exe 본체 + _internal)만 들어있고, config.json
    # (사용자가 설정 화면에서 저장한 Qdrant URL/키, 위키 계정 등)이나
    # mediawiki-mcp-server-windows.exe, incoming/, extracted_images/, extracted_text/처럼
    # "설치 폴더에 함께 놓이지만 배포판 자체엔 안 담기는" 파일들은 없다. 폴더를 통째로
    # 새 폴더와 맞바꾸면 이런 파일들이 구버전 폴더와 함께 통째로 사라지므로(구버전 폴더는
    # 성공 후 삭제됨), 교체하기 전에 새 폴더로 미리 복사해둔다(2026-09-06, 실제 배포 전
    # 설계 검토 중 발견 - 그대로 뒀으면 자기업데이트 한 번에 사용자의 저장된 설정이 통째로
    # 날아갈 뻔함).
    _PACKAGE_MANAGED_NAMES = {exe_name, "_internal"}
    if app_dir.exists():
        for item in app_dir.iterdir():
            if item.name in _PACKAGE_MANAGED_NAMES:
                continue
            dest = new_dir / item.name
            try:
                if item.is_dir():
                    shutil.copytree(item, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest)
            except Exception:
                pass  # 부가 파일 복사 실패가 업데이트 자체를 막을 이유는 아님(최선 노력)

    # 배치 스크립트: 실행 중인 exe가 든 폴더는 이 프로세스가 완전히 종료된 뒤에야 이름
    # 변경이 가능하다 - move가 성공할 때까지(최대 30초) 1초 간격으로 재시도해서 "프로세스
    # 종료 대기"를 구현한다(별도 PID 추적 없이 폴더 잠금 해제 자체를 신호로 씀). 폴더
    # 안에서 하나라도 파일이 열려 있으면 폴더 자체의 이름 변경도 막히는 경우가 있어,
    # 기존 단일 exe 교체 때와 동일한 재시도 전략을 그대로 폴더 단위로 적용한다.
    bat_path = Path(tempfile.gettempdir()) / f"utinfo_vdr_update_{os.getpid()}.bat"
    kill_script = Path(tempfile.gettempdir()) / f"utinfo_vdr_update_{os.getpid()}_kill.ps1"
    kill_script.write_text(_KILL_SCRIPT, encoding="utf-8-sig")  # BOM: PowerShell 5.1이 UTF-8로 읽게
    fail_log = app_dir.with_name(app_dir.name + "_update_failed.log")
    # 원인 불명 실패가 반복 보고돼(2026-09-06, 여러 차례 수정에도 "_new"만 남고 교체가
    # 안 되는 증상이 계속됨) 추측성 수정을 반복하는 대신, 각 단계를 타임스탬프와 함께
    # 임시폴더의 로그 파일에 남긴다 - 다음에 실패하면 이 로그로 정확히 어느 단계에서
    # 왜 막혔는지(예: move의 errorlevel) 바로 확인 가능하게 함. 매 실행마다 새로 씀.
    debug_log = Path(tempfile.gettempdir()) / _DEBUG_LOG_NAME
    # tempfile.gettempdir()는 표준 %TEMP%가 아니라, PC에 깔린 다른 유틸리티(예: 알집/반디집
    # 등 TEMP 환경변수를 자기 폴더로 재지정하는 프로그램)에 의해 완전히 다른 경로를 가리킬
    # 수 있다(2026-09-06, 개발 PC에서도 실제로 C:\Users\Public\Documents\ESTsoft\CreatorTemp로
    # 재지정된 것을 확인함) - 사용자가 "TEMP 폴더"를 짐작해서 찾기 어려우므로, 실제 경로를
    # 설치 폴더 바로 옆에 평문 텍스트로 남겨서 쉽게 찾을 수 있게 한다.
    breadcrumb = app_dir.with_name(app_dir.name + "_update_debug_로그위치.txt")
    try:
        breadcrumb.write_text(f"디버그 로그 위치:\n{debug_log}\n", encoding="utf-8")
    except Exception:
        pass
    # 주의(2026-09-06, 실제 검증 중 발견): `timeout /t N`은 표준입력이 콘솔이어야 동작하는데,
    # 이 배치는 콘솔 창 없이(CREATE_NO_WINDOW) 백그라운드 프로세스로 뜨는 부모(윈도우 서브
    # 시스템 GUI exe, console=False)에서 실행되어 콘솔 입력이 없다 - 그 상태에서 `timeout`은
    # "입력 리디렉션은 지원 안 함"으로 즉시 실패하고 대기 없이 곧장 다음 줄로 넘어간다. 그
    # 결과 "30초 재시도"가 실제로는 거의 대기 없이 30번을 순식간에 소진하고 포기해버려서,
    # 구버전 프로세스가 채 종료되기도 전에 이미 포기하는 사고가 났을 가능성이 높다(로컬에서
    # 직접 재현 확인: 프로세스 종료 직후에도 채 1초가 안 돼 giveup 로그가 생김). 콘솔 없이도
    # 안정적으로 대기하는 `ping -n <초+1> 127.0.0.1`로 교체 - 이 트릭은 콘솔 유무와 무관하게
    # 동작해 배치 스크립트에서 흔히 쓰인다.
    bat_content = (
        "@echo off\r\n"
        "chcp 65001 > nul\r\n"
        "setlocal enabledelayedexpansion\r\n"
        "set FAILSTAGE=\r\n"
        f'echo [%date% %time%] update.bat started, cwd=%cd% > "{debug_log}"\r\n'
        # 중요(2026-09-06, 실사용 중 재현/확정): 이 배치를 실행하는 cmd.exe가 "현재 작업
        # 디렉터리"로 설치 폴더 자신을 물려받으면(더블클릭으로 실행된 GUI exe의 기본
        # 작업 디렉터리가 자기 exe가 있는 폴더라 그대로 상속됨), Windows는 어떤 프로세스가
        # "현재 위치"로 쓰고 있는 폴더의 이름 변경(rename/move)을 거부한다 - 구버전
        # 프로세스를 완전히 종료해도 이 배치 스크립트 자신이 그 폴더를 붙잡고 있어 100%
        # 재현되는 구조적 실패였다(로컬 재현 테스트로 확정 - 다른 프로세스 없이도 이
        # 이유만으로 30초 내내 실패). 배치 시작하자마자 설치 폴더 밖(임시 폴더)으로
        # 작업 디렉터리를 옮겨서 이 문제를 원천 차단한다. subprocess.Popen(cwd=...)로도
        # 동일하게 옮기지만, 이 배치 파일이 다른 경로로 실행되는 경우까지 대비해 이중으로 둠.
        f'cd /d "{tempfile.gettempdir()}"\r\n'
        f'echo [%date% %time%] cwd moved to temp, now=%cd% >> "{debug_log}"\r\n'
        # 자연 종료(root.destroy() 이후 프로세스가 완전히 정리되기까지)를 그냥 기다리면
        # 수십 초까지 걸릴 수 있어(2026-09-06 실사용 보고 - 재현은 됐으나 정상적으로도
        # 20~30초가 걸림), 재시도에만 기대지 않고 시작하자마자 설치 폴더 안의 이 프로그램
        # 프로세스를 종료해서 첫 시도에 곧바로 성공하게 한다(앱 본체는 이 bat의 조상이라 종료 대상에서 제외되며, 앱이 스스로 종료되기를 기다린다).
        # 3.4.2: 이름만으로 죽이던 `taskkill /im`은 다른 폴더의 같은 이름 프로세스까지 죽이고,
        # `taskkill /pid`는 PID 재사용 위험이 있으며, ParentProcessId 자손 탐색은 무관한 트리를
        # 죽일 수 있다(QA C1). 그래서 PID/자손을 쓰지 않고 PowerShell 스크립트가 "실행 경로가
        # 설치 폴더 아래이고 이름이 허용 목록(exe, mediawiki-mcp-server-windows.exe)인" 프로세스만
        # 종료한다(배치/PowerShell 자신과 조상은 제외). 설치 폴더가 예상 구성이 아니면 건너뛴다.
        f'if not exist "{app_dir}\\{exe_name}" set FAILSTAGE=app_dir_invalid\r\n'
        f'if not exist "{app_dir}\\_internal" set FAILSTAGE=app_dir_invalid\r\n'
        "if defined FAILSTAGE (\r\n"
        "    %SystemRoot%\\System32\\PING.EXE -n 4 127.0.0.1 > nul\r\n"
        "    goto :giveup\r\n"
        ")\r\n"
        f'"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "{kill_script}" "{app_dir}" "{exe_name}" >> "{debug_log}" 2>&1\r\n'
        f'echo [%date% %time%] kill script errorlevel=!errorlevel! >> "{debug_log}"\r\n'
        f'if exist "{old_dir}" rmdir /s /q "{old_dir}" >nul 2>&1\r\n'
        f'if exist "{fail_log}" del /f /q "{fail_log}" >nul 2>&1\r\n'
        "set RETRIES=0\r\n"
        ":retry\r\n"
        f'move /y "{app_dir}" "{old_dir}" >nul 2>&1\r\n'
        "set MOVE1_ERR=!errorlevel!\r\n"
        f'echo [%date% %time%] move app_dir-^>old_dir attempt !RETRIES! errorlevel=!MOVE1_ERR! >> "{debug_log}"\r\n'
        "if !MOVE1_ERR! NEQ 0 (\r\n"
        "    set /a RETRIES+=1\r\n"
        "    if !RETRIES! GEQ 30 (\r\n"
        "        set FAILSTAGE=move_old_failed_after_30_retries\r\n"
        "        goto :giveup\r\n"
        "    )\r\n"
        "    %SystemRoot%\\System32\\PING.EXE -n 2 127.0.0.1 > nul\r\n"
        "    goto :retry\r\n"
        ")\r\n"
        f'echo [%date% %time%] move app_dir-^>old_dir SUCCEEDED after !RETRIES! retries >> "{debug_log}"\r\n'
        f'move /y "{new_dir}" "{app_dir}" >> "{debug_log}" 2>&1\r\n'
        f'echo [%date% %time%] move new_dir-^>app_dir errorlevel=!errorlevel! >> "{debug_log}"\r\n'
        f'if not exist "{app_dir}\\{exe_name}" (\r\n'
        f'    echo [%date% %time%] ERROR: new exe NOT found at app_dir after move >> "{debug_log}"\r\n'
        "    set FAILSTAGE=move_new_failed\r\n"
        "    goto :giveup\r\n"
        ")\r\n"
        f'echo [%date% %time%] confirmed: new exe exists at app_dir >> "{debug_log}"\r\n'
        # 방금 막 새로 생긴(인터넷에서 받은) 폴더/파일들을 백신(Windows Defender 등)이
        # 실시간으로 스캔 중일 수 있어, 교체 직후 곧바로 실행하면 그 스캔과 겹쳐 오류가
        # 날 수 있다(2026-09-06 실사용 보고) - 스캔이 끝날 시간을 벌기 위해 실행 전 대기.
        "%SystemRoot%\\System32\\PING.EXE -n 3 127.0.0.1 > nul\r\n"
        f'start "" "{app_dir}\\{exe_name}"\r\n'
        f'echo [%date% %time%] start issued for new exe >> "{debug_log}"\r\n'
        # {old_dir} 삭제도 방금 막 이름 바뀐 폴더라 백신 검사 등으로 아주 잠깐 잠길 수 있어
        # 재시도 없이 한 번만 시도하던 것을 최대 10초 재시도로 바꿈 - 그래도 실패하면
        # 기능상 문제는 없고(다음 실행 폴더는 이미 정상) 남은 폴더는 그냥 무시.
        "set DELRETRIES=0\r\n"
        ":delretry\r\n"
        f'rmdir /s /q "{old_dir}" >nul 2>&1\r\n'
        f'if exist "{old_dir}" (\r\n'
        "    set /a DELRETRIES+=1\r\n"
        "    if !DELRETRIES! LSS 10 (\r\n"
        "        %SystemRoot%\\System32\\PING.EXE -n 2 127.0.0.1 > nul\r\n"
        "        goto :delretry\r\n"
        "    )\r\n"
        ")\r\n"
        f'echo [%date% %time%] done, old_dir cleanup attempts=!DELRETRIES! >> "{debug_log}"\r\n'
        "goto :cleanup\r\n"
        ":giveup\r\n"
        # 실패하면 기존 프로그램을 복원해서 다시 실행한다(예전엔 복원만 하고 실행은 안 해서
        # 앱이 말없이 사라졌음). 다시 뜬 프로그램이 이 실패 로그를 읽어 사용자에게 안내한다.
        f'echo update failed ^(stage=!FAILSTAGE!^): install folder was still in use or could not be replaced > "{fail_log}"\r\n'
        f'echo [%date% %time%] GIVEUP stage=!FAILSTAGE!, restoring old_dir if app_dir is missing >> "{debug_log}"\r\n'
        f'if not exist "{app_dir}" if exist "{old_dir}" move /y "{old_dir}" "{app_dir}" >> "{debug_log}" 2>&1\r\n'
        f'if exist "{app_dir}\\{exe_name}" (\r\n'
        f'    echo [%date% %time%] restarting previous version >> "{debug_log}"\r\n'
        f'    start "" "{app_dir}\\{exe_name}"\r\n'
        ") else (\r\n"
        f'    echo [%date% %time%] ERROR: previous exe missing, cannot restart >> "{debug_log}"\r\n'
        ")\r\n"
        ":cleanup\r\n"
        f'del /f /q "{kill_script}" >nul 2>&1\r\n'
        'del "%~f0"\r\n'
    )
    bat_path.write_text(bat_content, encoding="utf-8")
    log.info("배치 스크립트 작성 완료: %s (디버그 로그: %s)", bat_path, debug_log)

    subprocess.Popen(
        [os.environ.get("ComSpec") or "cmd", "/c", str(bat_path)],
        creationflags=subprocess.CREATE_NO_WINDOW,
        close_fds=True,
        cwd=tempfile.gettempdir(),
    )
    log.info("배치 스크립트 프로세스 실행 요청 완료")
