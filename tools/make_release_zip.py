"""dist\\utinfo_vdr(onedir) -> 브리지/폴더형 배포 zip. tools\\build_release.ps1이 호출한다.

압축 루트에 utinfo_vdr.exe와 _internal이 바로 오게 만든다(폴더 한 겹 감싸지 않음 - 3.x 자기업데이트가
기대하는 구조). 허용목록(exe + _internal)만 담고, 경로 구분자는 '/'로 기록한다.
사용법: python tools\\make_release_zip.py <dist\\utinfo_vdr> <출력 zip>
"""
import hashlib
import os
import sys
import zipfile
from pathlib import Path

EXE = "utinfo_vdr.exe"


def main(src: str, out: str) -> None:
    src_dir = Path(src).resolve()
    out_path = Path(out).resolve()
    if not (src_dir / EXE).is_file() or not (src_dir / "_internal").is_dir():
        sys.exit(f"구성이 예상과 다릅니다({EXE} + _internal 필요): {src_dir}")
    extra = sorted(p.name for p in src_dir.iterdir() if p.name not in (EXE, "_internal"))
    if extra:
        sys.exit(f"허용되지 않은 항목이 있어 중단합니다(config.json 등 유출 방지): {', '.join(extra)}")
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.unlink(missing_ok=True)
    count = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(src_dir / EXE, EXE)
        count += 1
        for root, dirs, files in os.walk(src_dir / "_internal"):
            dirs.sort()
            for name in sorted(files):
                full = Path(root) / name
                zf.write(full, full.relative_to(src_dir).as_posix())
                count += 1
    os.replace(tmp, out_path)
    digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
    print(f"zip: {out_path} ({out_path.stat().st_size} bytes, {count} files)")
    print(f"sha256: {digest}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
