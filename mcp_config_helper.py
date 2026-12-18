r"""
Claude 데스크톱 앱의 claude_desktop_config.json에 사내 MCP 서버(PMS_redmine/groupware/mediawiki)를
연동하기 위한 설정 도우미. 비개발자가 raw JSON을 직접 열어 command/args/env 구조를 편집하지
않아도, GUI에서 서버별 URL/계정/키 값만 입력하면 이 모듈이 올바른 구조로 claude_desktop_config.json에
병합해 저장한다.

지원 범위: 사내 자체 서버 3종(PMS_redmine, groupware, mediawiki)만 다룬다. github 등 다른 서버나
coworkUserFilesPath/preferences 같은 다른 최상위 설정은 절대 건드리지 않고 그대로 보존한다.

실제 MCP 서버 실행 파일(mediawiki-mcp-server-windows.exe, UTGroupwareMCP.exe) 자체는 이 모듈이
만들거나 포함하지 않는다 - 이미 별도로 빌드/배포된 실행 파일이 PC 어딘가에 있다고 가정하고,
흔한 기본 경로에 있으면 자동 인식하거나 사용자가 직접 경로를 지정하게 한다
(register.py의 find_tesseract/find_soffice와 동일한 패턴).
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import requests

import register

# mediawiki-mcp-server 실행 파일은 이 프로그램(Python) 코드가 아니라 별도 빌드된 Node.js
# 기반 바이너리라 자체 버전 정보가 없다 - 대신 qdrant_rag git 저장소에 실행 파일 자체와
# 해시값을 커밋해두고, 그 저장소를 "최신 버전"의 기준으로 삼는다(명시적 사용자 확인:
# "예, qdrant_rag 저장소에 그대로 커밋"). manifest.json만 먼저 가볍게 받아서 로컬 파일의
# sha256과 비교하고, 다를 때만 실제 실행 파일(수십MB)을 내려받는다.
MANIFEST_URL = "https://raw.githubusercontent.com/yuseungil-a11y/qdrant_rag/main/mcp_servers/manifest.json"
RAW_BASE_URL = "https://raw.githubusercontent.com/yuseungil-a11y/qdrant_rag/main/"


CONFIG_FILE_NAME = "claude_desktop_config.json"


def find_claude_config_path() -> Path:
    """읽기 우선 순위 1번 경로(로그 표시용). 저장은 find_claude_config_paths()의 모든 후보에 함께 한다.
    4.5.0: Windows에서 Claude-Data 폴더가 있으면 그쪽이 1번이다(새 Claude 데스크톱 앱이 실제로 읽는 파일)."""
    return find_claude_config_paths()[0]


def _claude_data_paths(localappdata: str) -> list[Path]:
    """4.5.0: 새 Claude 데스크톱 앱(Store 패키지 19.x 이후)은 설정을 %LOCALAPPDATA%\\Claude-Data\\claude_<id>\\
    claude_desktop_config.json에 두고 읽는다(그 폴더의 README.txt: %APPDATA%\\Claude 쪽 파일은 예전(legacy) 파일).
    claude_* 폴더가 있으면 파일이 아직 없어도 후보로 넣는다(저장할 때 새로 만듦). 폴더가 여러 개면 파일이 있는 것 중
    최근에 바뀐 것을 먼저, 그다음 파일이 없는 폴더(이름순)."""
    base = Path(localappdata) / "Claude-Data"
    if not base.is_dir():
        return []
    existing, missing = [], []
    for folder in sorted(base.glob("claude_*")):
        if not folder.is_dir():
            continue
        candidate = folder / CONFIG_FILE_NAME
        try:
            existing.append((candidate.stat().st_mtime, candidate)) if candidate.is_file() else missing.append(candidate)
        except OSError:
            missing.append(candidate)
    existing.sort(key=lambda item: -item[0])
    return [p for _m, p in existing] + missing


def find_claude_config_paths() -> list[Path]:
    """Claude 데스크톱 앱이 실제로 읽어들일 수 있는 claude_desktop_config.json 후보 경로
    전부(앞쪽일수록 읽기 우선). Windows Store 패키지형 설치는 AppData\\Local\\Packages\\Claude_*\\LocalCache\\
    Roaming\\Claude에도 같은 이름의 파일이 있는데, PC에 따라 이게 표준 %APPDATA%\\Claude
    경로와 하드링크로 같은 파일이기도 하고(확인된 사례 있음), 완전히 별도의 파일이기도
    하다(2026-09-05 실사용 중 발견 - 설정 화면에서 "저장됨"으로 나왔는데 실제로 사용자가
    확인한 Packages 쪽 파일은 그대로였음). 어느 쪽인지 매번 확실히 알 방법이 없으므로,
    존재하는 후보 모두에 저장해서 안전하게 동기화한다.
    4.5.0: 새 Claude 데스크톱 앱이 읽는 %LOCALAPPDATA%\\Claude-Data\\claude_*\\ 파일을 맨 앞(읽기 1순위)에 넣는다 -
    예전에는 이 파일을 몰라 'MCP 연동' 탭에서 저장해도 앱에는 "추가된 서버가 없습니다"로 나왔다.
    macOS는 같은 변화가 있는지 확인하지 못해(근거 없음) 예전 경로 그대로 둔다."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        localappdata = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        paths = _claude_data_paths(localappdata)
        legacy = Path(appdata) / "Claude" / CONFIG_FILE_NAME
        if legacy not in paths:
            paths.append(legacy)
        packages_dir = Path(localappdata) / "Packages"
        if packages_dir.is_dir():
            for pkg in packages_dir.glob("Claude_*"):
                candidate = pkg / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json"
                if candidate not in paths:
                    paths.append(candidate)
        return paths
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"]
    return [Path.home() / ".config" / "Claude" / "claude_desktop_config.json"]


def find_npx() -> str | None:
    """PMS_redmine처럼 npx로 실행하는 서버에 Node.js/npx가 설치돼 있는지 확인."""
    return shutil.which("npx")


def find_server_exe(candidates: list[str]) -> str | None:
    """exe로 직접 실행하는 서버(mediawiki/groupware)의 실행 파일을 흔한 기본 경로에서 탐색."""
    for c in candidates:
        if Path(c).exists():
            return c
    return None


# (env 키, 표시 라벨, 비밀값 여부) - 사용자가 GUI에서 입력하는 값만 여기 나열한다.
# command/args/fixed_env는 서버마다 고정이라 사용자가 몰라도 되게 여기서 관리한다.
SERVER_TEMPLATES: dict[str, dict] = {
    "PMS_redmine": {
        "label": "PMS (Redmine)",
        "kind": "npx",
        "command": "npx",
        # 주의(2026-09-05, 사용자와 논의 후 보류): @latest라 서드파티 개발자가 이 npm 패키지를
        # 내리거나 문제 있는 업데이트를 올리면 그대로 영향받는다. 필요해지면 버전 고정 또는
        # mediawiki-mcp-server처럼 mcp_servers/에 미러링(vendoring)하는 방식으로 전환 고려.
        "args": ["-y", "@chspower1/mcp-for-redmine@latest"],
        "fixed_env": {},
        # (env 키, 표시 라벨, 비밀값 여부, 기본값) - 기본값은 사내에서 공통으로 쓰는 고정 주소라
        # 사용자가 매번 직접 입력하지 않아도 되게 미리 채워둔다(API 키처럼 사람마다 다른 값만
        # 기본값을 비워둠).
        "fields": [
            ("REDMINE_BASE_URL", "Redmine 서버 주소", False, "http://pms.utinfo.co.kr:1177/redmine"),
            ("REDMINE_API_KEY", "API 키", True, ""),
        ],
    },
    "groupware": {
        "label": "그룹웨어",
        "kind": "exe",
        "exe_candidates": [r"C:\UTGroupwareMCP.exe"],
        "fixed_env": {},
        "fields": [
            ("GROUPWARE_API_KEY", "API 키", True, ""),
        ],
    },
    "mediawiki": {
        "label": "MediaWiki",
        "kind": "exe",
        # manifest.json에 이 키로 등록돼 있으면 "업데이트 확인" 버튼이 뜬다. groupware는
        # "최신 버전"의 출처가 없어(내부에서만 빌드) manifest에 없고, 자동 업데이트 대상도 아니다.
        "manifest_key": "mediawiki",
        # OS별로 실행 파일 형태가 다르다(Windows: .exe / macOS: 확장자 없는 유닉스 실행 파일,
        # dist/mac_mediawiki-mcp-server/ 하위에 배포됨) - 같은 dist 폴더 안에 양쪽이 섞여
        # 있어도 실행 중인 OS에 맞는 후보만 찾도록 분리한다. 이 프로그램과 같은 폴더에
        # 함께 배포되는 경우를 먼저 찾고, 없으면 예전부터 흔히 쓰던 고정 경로도 확인한다(하위 호환).
        "exe_candidates": (
            [
                str(register.SCRIPT_DIR / "mac_mediawiki-mcp-server" / "mediawiki-mcp-server"),
                str(register.SCRIPT_DIR / "mediawiki-mcp-server"),
                "/usr/local/bin/mediawiki-mcp-server",
            ]
            if sys.platform == "darwin"
            else [
                str(register.SCRIPT_DIR / "mediawiki-mcp-server-windows.exe"),
                r"C:\mediawiki-mcp-server-windows.exe",
            ]
        ),
        "fixed_env": {
            "NODE_OPTIONS": "--input-type=module",
            "LC_ALL": "ko_KR.UTF-8",
            "LANG": "ko_KR.UTF-8",
            "PYTHONIOENCODING": "utf-8",
        },
        "fields": [
            ("MEDIAWIKI_URL", "위키 API 주소", False, "https://pms.utinfo.co.kr/mediawiki/api.php"),
            ("MEDIAWIKI_USERNAME", "계정 (예: User@BotName)", False, ""),
            ("MEDIAWIKI_PASSWORD", "비밀번호", True, ""),
        ],
    },
}


def _read_config_file(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("최상위가 객체가 아님")
    return data


def _load_with_sources() -> tuple[dict, dict[str, Path], Path]:
    """(설정 dict, 서버 이름 -> 그 블록을 읽어 온 파일, 읽기 1순위 경로).
    4.5.0: 서버 블록마다 앞쪽 후보(Claude-Data 우선)에서 찾고, 없으면 뒤쪽(예전 %APPDATA%\\Claude, Packages) 값을 쓴다 -
    예전 위치에만 블록이 있던 PC에서도 입력칸이 비지 않고, 위키 저장이 "블록 없음"으로 오인하지 않게.
    최상위 다른 키는 1순위 파일 것(없으면 처음 읽은 파일 것). 1순위로 쓰는 첫 번째 '있는' 파일을 읽지 못하면
    RuntimeError(설정 없음으로 오인하지 않게, QA L-d). 그 뒤쪽 후보가 깨져 있으면 그 파일만 건너뛴다."""
    paths = find_claude_config_paths()
    primary = paths[0]
    base: dict | None = None
    servers: dict = {}
    sources: dict[str, Path] = {}
    for path in paths:
        if not path.exists():
            continue
        try:
            data = _read_config_file(path)
        except Exception as e:
            if base is None:
                # 메시지에 파일 내용은 넣지 않는다(키가 들어 있을 수 있음) - 예외 종류와 위치만
                raise RuntimeError(f"{path} 읽기 실패: {type(e).__name__}") from None
            continue
        if base is None:
            base = dict(data)
        file_servers = data.get("mcpServers")
        if isinstance(file_servers, dict):
            for key, block in file_servers.items():
                if key not in servers and isinstance(block, dict):
                    servers[key] = block
                    sources[key] = path
    result = base if base is not None else {}
    result["mcpServers"] = servers
    return result, sources, primary


def load_claude_config() -> dict:
    """claude_desktop_config.json 읽기(GUI 입력칸 채우기·상태 표시용). 4.5.0부터 Claude-Data 파일 우선, 서버 블록이
    거기 없으면 예전 위치 값으로 대신한다(_load_with_sources). 저장은 항상 모든 후보에 함께 한다(save_server_config)."""
    return _load_with_sources()[0]


def server_config_location(server_key: str) -> str:
    """4.5.0: 이 서버 블록이 어디에 있는지 - "primary"(Claude 앱이 읽는 1순위 파일에 있음) / "legacy"(예전 위치에만
    있음 - 다시 저장해야 앱에 보임) / "none"(없음) / "error"(1순위 파일을 읽지 못함)."""
    try:
        data, sources, primary = _load_with_sources()
    except RuntimeError:
        return "error"
    if server_key not in data["mcpServers"]:
        return "none"
    return "primary" if sources.get(server_key) == primary else "legacy"


def resolve_exe_path(server_key: str) -> str | None:
    """이미 claude_desktop_config.json에 저장된 실행 파일 경로가 있으면 그걸 쓰고, 없으면
    흔한 기본 경로에서 자동탐지한다. 둘 다 없으면 None(= 이 서버를 아직 설정해본 적 없음)."""
    template = SERVER_TEMPLATES[server_key]
    if template["kind"] != "exe":
        return None
    existing = get_existing_server_config(server_key)
    existing_exe = existing.get("command") or ""
    return existing_exe or find_server_exe(template.get("exe_candidates", []))


def get_existing_server_config(server_key: str) -> dict:
    """이미 설정돼 있으면 그 값을 돌려준다 (GUI 입력칸을 기존 값으로 미리 채울 때 사용).
    없으면 빈 dict."""
    try:
        data = load_claude_config()
    except RuntimeError:
        return {}
    return data.get("mcpServers", {}).get(server_key, {})


def restart_notice() -> str:
    """4.5.0: 저장 뒤 안내 - Claude 데스크톱 앱은 시작할 때만 설정 파일을 읽고, 창을 닫아도 트레이에 남아 있다."""
    if sys.platform == "darwin":
        return ("Claude 데스크톱 앱은 시작할 때만 이 설정을 읽습니다. 창만 닫지 말고 Claude 메뉴 > 종료(⌘Q)로 "
                "완전히 끝낸 뒤 다시 실행하세요.")
    return ("Claude 데스크톱 앱은 시작할 때만 이 설정을 읽습니다. 창만 닫으면 트레이(작업 표시줄 오른쪽 아래)에 남아 있으니, "
            "트레이 아이콘 오른쪽 클릭 > 종료(또는 작업 관리자에서 Claude 끝내기)로 완전히 끝낸 뒤 다시 실행하세요.")


def describe_saved_paths(paths) -> list[str]:
    """저장한 경로 목록을 표시용 문구 목록으로(어느 파일이 새 앱이 읽는 파일인지 표시). 값은 넣지 않는다."""
    has_data = any("Claude-Data" in str(p) for p in paths)
    parts = []
    for p in paths:
        if "Claude-Data" in str(p):
            tag = " (새 Claude 앱이 읽는 파일)"
        elif has_data:
            tag = " (예전 위치)"
        else:
            tag = ""
        parts.append(f"{p}{tag}")
    return parts


class SaveResult(list):
    """저장에 성공한 경로 목록(list) + 실패한 경로 .failed = [(경로, 사유)]. 4.2.0 호출부(len/반복)와 호환."""

    def __init__(self, saved=(), failed=()):
        super().__init__(saved)
        self.failed = list(failed)


def _build_entry(server_key: str, old_entry, field_values: dict[str, str], exe_path: str | None,
                 merge_existing: bool) -> dict:
    template = SERVER_TEMPLATES[server_key]
    old_entry = old_entry if (merge_existing and isinstance(old_entry, dict)) else None
    env = dict(template.get("fixed_env", {}))
    if old_entry is not None and isinstance(old_entry.get("env"), dict):
        # 4.3.0: 병합할 때는 기존 블록의 env 값이 템플릿 고정값보다 우선(사용자가 바꿔 둔 값 보존, QA L-c),
        # 입력한 계정 값(field_values)만 새 값으로 바꾼다
        env.update(old_entry["env"])
    env.update(field_values)
    if template["kind"] == "npx":
        entry = {"command": template["command"], "args": list(template["args"]), "env": env}
    else:
        if not exe_path:
            raise ValueError("실행 파일 경로가 필요합니다.")
        entry = {"command": exe_path, "env": env}
    if old_entry is not None:
        entry = {**old_entry, **entry}  # args 등 그 밖의 키도 보존
    return entry


def save_server_config(server_key: str, field_values: dict[str, str], exe_path: str | None = None,
                       merge_existing: bool = False) -> SaveResult:
    """field_values: 사용자가 입력한 (ENV_KEY -> 값) 중 이 서버의 fields에 해당하는 것만.
    exe_path: kind="exe" 서버일 때 실행 파일 경로 (자동탐지됐거나 사용자가 지정한 값) - 필수.
    이 서버 블록 하나만 만들거나 바꾸고, 다른 서버/다른 최상위 키는 절대 건드리지 않는다.

    find_claude_config_paths()의 모든 후보 경로에 저장한다(Windows Store판 Packages 경로가 표준 경로와 별도 파일인
    경우 대비, 2026-09-05). 4.3.0(QA M1): 예전에는 표준 경로 내용을 모든 후보에 그대로 덮어써 Store판 파일에만 있던 다른
    블록이 지워졌다 - 이제 경로마다 그 파일을 따로 읽어 이 블록만 병합하고, 저장 전에 <파일>.bak으로 백업한 뒤 같은
    폴더의 임시 파일에 써서 os.replace로 원자적으로 바꾼다. 읽을 수 없는(깨진) 파일은 건드리지 않고 failed에 남긴다.
    파일이 아직 없는 후보 경로(Packages\Claude_* 폴더가 있는 경우)에는 기존처럼 새로 만든다.
    반환: 저장 성공 경로 목록(SaveResult, .failed에 실패 경로와 사유). 모든 경로가 실패하면 RuntimeError.
    4.5.0: Claude-Data 파일(새 Claude 앱이 읽는 곳)도 후보에 들어간다. merge_existing일 때 그 파일에 블록이 아직 없으면
    다른 위치(예전 %APPDATA%\\Claude 등)에서 읽은 블록을 바탕으로 병합한다 - 옮겨 오면서 args·다른 env 값이 빠지지 않게."""
    saved, failed = [], []
    fallback_block = None
    if merge_existing:
        try:
            fallback_block = _load_with_sources()[0]["mcpServers"].get(server_key)
        except RuntimeError:
            fallback_block = None
    for path in find_claude_config_paths():
        try:
            if path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception as e:
                    failed.append((path, f"읽기 실패(파일이 깨졌거나 형식 오류 - 건드리지 않음): {type(e).__name__}"))
                    continue
                if not isinstance(data, dict):
                    failed.append((path, "형식 오류(최상위가 객체가 아님 - 건드리지 않음)"))
                    continue
            else:
                data = {}
            servers = data.get("mcpServers")
            if not isinstance(servers, dict):
                servers = {}
                data["mcpServers"] = servers
            old_entry = servers.get(server_key)
            if not isinstance(old_entry, dict):
                old_entry = fallback_block
            servers[server_key] = _build_entry(server_key, old_entry, field_values, exe_path, merge_existing)
            text = json.dumps(data, ensure_ascii=False, indent=2)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                shutil.copy2(path, path.with_name(path.name + ".bak"))
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            saved.append(path)
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001 - 경로별 결과로 보고
            failed.append((path, f"쓰기 실패: {type(e).__name__}"))
            try:
                tmp = path.with_name(path.name + ".tmp")
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
    if not saved:
        raise RuntimeError("저장하지 못했습니다: " + "; ".join(f"{p} - {r}" for p, r in failed))
    return SaveResult(saved, failed)


# ---------------------------------------------------------------
# 4.3.0: 위키 계정은 한 곳(설정 > 위키(문서등록) 탭)에서만 입력한다. 그 계정을 Claude 데스크톱 설정의 mediawiki 블록
# (MEDIAWIKI_URL/USERNAME/PASSWORD)에도 함께 반영한다 - 실행 파일이 설정돼 있거나 블록이 이미 있을 때만.
# ---------------------------------------------------------------
def mediawiki_account() -> dict:
    """Claude 설정의 mediawiki 계정 {"url","username","password"} (없으면 빈 값)."""
    env = (get_existing_server_config("mediawiki") or {}).get("env") or {}
    return {"url": str(env.get("MEDIAWIKI_URL") or ""), "username": str(env.get("MEDIAWIKI_USERNAME") or ""),
            "password": str(env.get("MEDIAWIKI_PASSWORD") or "")}


def mediawiki_target_exe() -> str | None:
    """Claude 설정에 반영할 대상이 있으면 실행 파일 경로(블록의 command 또는 자동탐지), 없으면 None."""
    existing = get_existing_server_config("mediawiki") or {}
    if existing.get("command"):
        return existing["command"]
    if existing:
        return None
    return find_server_exe(SERVER_TEMPLATES["mediawiki"]["exe_candidates"])


def mediawiki_block_exists() -> bool:
    return bool(get_existing_server_config("mediawiki"))


def save_mediawiki_account(api_url: str, username: str, password: str) -> list[Path] | None:
    """위키 탭 계정을 Claude 설정 mediawiki 블록에 반영. 반영 대상이 없으면(실행 파일도 블록도 없음) None - 새 블록을
    만들지 않는다. 다른 MCP 블록·이 블록의 다른 키는 보존(save_server_config merge_existing).
    설정 파일을 읽지 못하면(깨짐) RuntimeError - "설정 없음"으로 오인하지 않게(QA L-d)."""
    load_claude_config()  # 읽기 실패면 여기서 RuntimeError
    exe = mediawiki_target_exe()
    if not exe and not mediawiki_block_exists():
        return None
    if not exe:
        raise ValueError("Claude 설정의 mediawiki 블록에 실행 파일 경로가 없습니다(MCP 연동 탭에서 지정).")
    return save_server_config("mediawiki", {"MEDIAWIKI_URL": api_url, "MEDIAWIKI_USERNAME": username,
                                            "MEDIAWIKI_PASSWORD": password}, exe_path=exe, merge_existing=True)


def _file_sha256(path: str | Path) -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_for_server_update(server_key: str, current_exe_path: str) -> dict:
    """server_key의 실행 파일을 qdrant_rag 저장소의 manifest.json과 비교한다.
    반환: {"ok": bool, "update_available": bool, "message": str, "manifest_entry": dict|None}
    - ok=False면 확인 자체가 실패한 것(네트워크 오류 등)이라 update_available은 의미 없음.
    - manifest.json에 이 서버가 없으면(예: groupware) ok=False, message로 그 사실을 알린다."""
    template = SERVER_TEMPLATES[server_key]
    manifest_key = template.get("manifest_key")
    if not manifest_key:
        return {"ok": False, "update_available": False, "message": "이 서버는 자동 업데이트를 지원하지 않습니다.", "manifest_entry": None}

    os_key = "mac" if sys.platform == "darwin" else "windows"
    try:
        # raw.githubusercontent.com은 파일이 바뀐 뒤에도 몇 분간 CDN에 캐시된 이전 내용을
        # 돌려줄 수 있다(실측 확인) - 매번 다른 쿼리 문자열을 붙여 캐시를 우회한다.
        resp = requests.get(MANIFEST_URL, params={"_": str(time.time())}, timeout=10)
        resp.raise_for_status()
        manifest = resp.json()
    except Exception as e:
        return {"ok": False, "update_available": False, "message": f"업데이트 정보 확인 실패: {e}", "manifest_entry": None}

    entry = manifest.get(manifest_key, {}).get(os_key)
    if not entry:
        return {"ok": False, "update_available": False, "message": "manifest.json에 이 OS용 항목이 없습니다.", "manifest_entry": None}

    local_hash = _file_sha256(current_exe_path) if current_exe_path else None
    remote_hash = entry.get("sha256")
    if local_hash is None:
        return {"ok": True, "update_available": True, "message": "로컬에 실행 파일이 없습니다 - 새로 받을 수 있습니다.", "manifest_entry": entry}
    if local_hash == remote_hash:
        return {"ok": True, "update_available": False, "message": "최신 버전입니다.", "manifest_entry": entry}
    return {"ok": True, "update_available": True, "message": "새 버전이 있습니다.", "manifest_entry": entry}


def download_server_update(manifest_entry: dict, dest_path: str) -> None:
    """manifest_entry(check_for_server_update가 돌려준 것)가 가리키는 파일을 내려받아
    dest_path에 원자적으로 교체한다. dest_path가 Claude 데스크톱에 의해 실행 중이라
    잠겨 있으면 교체가 실패할 수 있는데, 이 경우 예외 메시지로 "Claude 데스크톱 앱을
    먼저 종료하라"는 안내가 나가도록 한다."""
    url = RAW_BASE_URL + manifest_entry["path"]
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    data = resp.content

    actual_hash = hashlib.sha256(data).hexdigest()
    expected_hash = manifest_entry.get("sha256")
    if expected_hash and actual_hash != expected_hash:
        raise RuntimeError(f"다운로드한 파일의 해시가 일치하지 않습니다 (받은 파일이 손상되었을 수 있음)")

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".update_", suffix=dest.suffix)
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(data)
        if sys.platform != "win32":
            os.chmod(tmp_name, 0o755)
        try:
            os.replace(tmp_name, dest)
        except PermissionError as e:
            raise PermissionError(
                "실행 파일을 교체할 수 없습니다 - Claude 데스크톱 앱이 이 파일을 사용 중일 수 있습니다. "
                "Claude 데스크톱 앱을 완전히 종료한 뒤 다시 시도하세요."
            ) from e
    finally:
        Path(tmp_name).unlink(missing_ok=True)
