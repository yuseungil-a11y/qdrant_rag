"""releases/manifest.json의 설치 파일 항목(windows.installer)에 ed25519 서명을 만든다/확인한다.

서명 대상(정규 문자열, self_update.installer_signing_payload와 동일):
    version|windows.installer.version|windows.installer.url|windows.installer.sha256

비밀키는 절대 저장소 안에 두지 않는다 - 이 스크립트는 저장소 안 경로를 키 위치로 받으면 거부한다.

사용법:
  # 1) 키쌍 생성(최초 1회, 저장소 밖 폴더). 비밀키는 암호로 보호된 PEM(기본), 공개키 base64를 출력.
  py tools\\sign_manifest.py genkey --out-dir D:\\secure\\utinfo_vdr_signing
      -> 출력된 공개키 base64를 self_update.py의 MANIFEST_PUBLIC_KEY_B64에 넣고 빌드한다.

  # 2) 게시할 manifest에 서명 기록(installer 항목을 채운 뒤)
  py tools\\sign_manifest.py sign --key D:\\secure\\utinfo_vdr_signing\\manifest_signing_ed25519.pem --manifest releases\\manifest.json --write
      서명 전에 최상위 version == installer.version, windows.path가 실제로 있는
      releases/windows/utinfo_vdr-X.Y.Z-win.zip(버전 <= installer.version)인지 점검하고, 틀리면
      --allow-mismatch 없이는 서명하지 않는다.

  # 3) 확인(기본: self_update.py에 내장된 공개키로)
  py tools\\sign_manifest.py verify --manifest releases\\manifest.json [--pubkey <base64>]
"""
import argparse
import base64
import getpass
import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import self_update  # noqa: E402

PRIVATE_KEY_NAME = "manifest_signing_ed25519.pem"
PUBLIC_KEY_NAME = "manifest_signing_ed25519.pub.txt"


def _inside_repo(path: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(REPO_ROOT))
        return True
    except ValueError:
        return False


def _refuse_repo_path(path: Path, what: str) -> None:
    if _inside_repo(path):
        sys.exit(f"거부: {what}을(를) 저장소 안({path})에 둘 수 없습니다. 저장소 밖 경로를 지정하세요.")


def _public_b64(private_key) -> str:
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def _read_passphrase(env_name: str | None, confirm: bool) -> bytes | None:
    if env_name:
        value = os.environ.get(env_name)
        if not value:
            sys.exit(f"환경변수 {env_name}가 비어 있습니다.")
        return value.encode("utf-8")
    first = getpass.getpass("비밀키 암호(빈 값이면 암호 없음 - 권장하지 않음): ")
    if confirm:
        if getpass.getpass("암호 확인: ") != first:
            sys.exit("암호가 일치하지 않습니다.")
    return first.encode("utf-8") if first else None


def cmd_genkey(args) -> None:
    out_dir = Path(args.out_dir).resolve()
    _refuse_repo_path(out_dir, "키 폴더")
    out_dir.mkdir(parents=True, exist_ok=True)
    priv_path = out_dir / PRIVATE_KEY_NAME
    if priv_path.exists():
        sys.exit(f"이미 비밀키가 있습니다(덮어쓰지 않음): {priv_path}")
    passphrase = None if args.no_passphrase else _read_passphrase(args.passphrase_env, confirm=True)
    key = Ed25519PrivateKey.generate()
    enc = serialization.BestAvailableEncryption(passphrase) if passphrase else serialization.NoEncryption()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc)
    fd = os.open(str(priv_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    pub = _public_b64(key)
    (out_dir / PUBLIC_KEY_NAME).write_text(pub + "\n", encoding="ascii")
    print(f"비밀키: {priv_path}  ({'암호 보호' if passphrase else '암호 없음'})")
    print(f"공개키(base64, self_update.MANIFEST_PUBLIC_KEY_B64에 넣을 값): {pub}")


def _load_private(path: Path, passphrase_env: str | None):
    _refuse_repo_path(path, "비밀키")
    data = path.read_bytes()
    try:
        return serialization.load_pem_private_key(data, password=None)
    except TypeError:  # 암호 필요
        pass
    password = _read_passphrase(passphrase_env, confirm=False)
    return serialization.load_pem_private_key(data, password=password)


_BRIDGE_PATH_RE = re.compile(r"releases/windows/utinfo_vdr-([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})-win\.zip")


def check_manifest_consistency(manifest: dict, manifest_path: Path) -> list[str]:
    """서명 전 게시 실수 검사(QA m6). 문제 목록(빈 목록이면 통과)을 돌려준다.
    - 최상위 version == windows.installer.version (4.0.1~ 설계: 둘은 항상 같고, 구버전은 최상위 version이
      올라간 것을 보고 브리지 zip을 받는다)
    - windows.path는 실제로 있는 releases/windows/utinfo_vdr-X.Y.Z-win.zip 상대경로(브리지 zip은 고정이라
      버전이 installer.version과 다를 수 있으므로 형식·존재·'installer.version 이하'만 본다)."""
    problems = []
    windows = manifest.get("windows") if isinstance(manifest, dict) else None
    inst = windows.get("installer") if isinstance(windows, dict) else None
    if not isinstance(inst, dict):
        return ["windows.installer 항목이 없습니다"]
    top, inst_ver = manifest.get("version"), inst.get("version")
    if top != inst_ver:
        problems.append(f"최상위 version({top!r})과 windows.installer.version({inst_ver!r})이 다릅니다")
    path = windows.get("path")
    m = _BRIDGE_PATH_RE.fullmatch(path) if isinstance(path, str) else None
    if not m:
        problems.append(f"windows.path가 releases/windows/utinfo_vdr-X.Y.Z-win.zip 형식의 상대경로가 아닙니다: {path!r}")
    else:
        # manifest가 <저장소>/releases/manifest.json이면 그 저장소 기준, 아니면 이 도구가 든 저장소 기준
        base = manifest_path.resolve().parent.parent if manifest_path.resolve().parent.name == "releases" else REPO_ROOT
        if not (base / path).is_file():
            problems.append(f"windows.path가 가리키는 브리지 zip이 없습니다: {base / path}")
        if isinstance(inst_ver, str) and self_update._version_tuple(m.group(1)) > self_update._version_tuple(inst_ver):
            problems.append(f"브리지 zip 버전({m.group(1)})이 installer.version({inst_ver})보다 높습니다")
    try:
        self_update.normalize_sha256(windows.get("sha256"))
    except RuntimeError:
        problems.append("windows.sha256(브리지 zip 해시)이 없거나 형식이 틀립니다")
    return problems


def cmd_sign(args) -> None:
    manifest_path = Path(args.manifest)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    problems = check_manifest_consistency(manifest, manifest_path)
    if problems:
        text = "\n".join("  - " + p for p in problems)
        if not args.allow_mismatch:
            sys.exit("manifest 게시 형식 점검 실패(서명하지 않음). 의도한 것이면 --allow-mismatch:\n" + text)
        print("경고(--allow-mismatch로 계속): manifest 게시 형식 점검 문제\n" + text, file=sys.stderr)
    key = _load_private(Path(args.key).resolve(), args.passphrase_env)
    if not isinstance(key, Ed25519PrivateKey):
        sys.exit("ed25519 비밀키가 아닙니다.")
    payload = self_update.installer_signing_payload(manifest)
    signature = base64.b64encode(key.sign(payload)).decode("ascii")
    pub = _public_b64(key)
    manifest["windows"]["installer"]["signature"] = signature
    # 서명 직후 같은 코드로 검증(이 키의 공개키 기준 + 형식 검사). URL 허용 접두사도 같이 확인된다.
    self_update.validate_installer_entry(manifest, public_key_b64=pub)
    print("서명 대상:", payload.decode("utf-8"))
    print("signature:", signature)
    if pub != self_update.MANIFEST_PUBLIC_KEY_B64:
        print("경고: 이 키의 공개키가 self_update.py의 MANIFEST_PUBLIC_KEY_B64와 다릅니다. "
              "배포된 클라이언트는 이 서명을 거부합니다.", file=sys.stderr)
    if args.write:
        text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        manifest_path.write_text(text, encoding="utf-8", newline="\n")
        print(f"기록함: {manifest_path}")


def cmd_verify(args) -> None:
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8-sig"))
    try:
        inst = self_update.validate_installer_entry(manifest, public_key_b64=args.pubkey)
    except self_update.InstallerEntryError as e:
        sys.exit(f"검증 실패({e.kind}): {e}")
    print("검증 통과:", inst)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("genkey", help="ed25519 키쌍 생성(저장소 밖 폴더)")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--no-passphrase", action="store_true", help="암호 없이 저장(개발/시험용)")
    p.add_argument("--passphrase-env", help="암호를 읽을 환경변수 이름(대화형 입력 대신)")
    p.set_defaults(func=cmd_genkey)
    p = sub.add_parser("sign", help="manifest의 windows.installer에 서명")
    p.add_argument("--key", required=True, help="비밀키 PEM 경로(저장소 밖)")
    p.add_argument("--manifest", default=str(REPO_ROOT / "releases" / "manifest.json"))
    p.add_argument("--passphrase-env")
    p.add_argument("--write", action="store_true", help="manifest 파일에 signature를 기록")
    p.add_argument("--allow-mismatch", action="store_true",
                   help="version/installer.version 불일치, windows.path 형식·존재 문제가 있어도 서명(의도한 경우만)")
    p.set_defaults(func=cmd_sign)
    p = sub.add_parser("verify", help="manifest 서명 확인")
    p.add_argument("--manifest", default=str(REPO_ROOT / "releases" / "manifest.json"))
    p.add_argument("--pubkey", help="공개키 base64(생략 시 self_update.py 내장 키)")
    p.set_defaults(func=cmd_verify)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
