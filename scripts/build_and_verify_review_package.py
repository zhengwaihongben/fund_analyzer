# -*- coding: utf-8 -*-
"""Build the review package and verify it in one go.

Steps: byte-compile the builder, build the ZIP, then re-verify every manifest
row against the archive contents, print the side-car digest file and the final
archive SHA-256 (the value to hand to the reviewer).
"""
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TARGET = ROOT / "dist" / "fund_analyzer_review_20261127.zip"
SIDE = ROOT / "dist" / "MANIFEST_SHA256.txt"


def main() -> int:
    code = subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "scripts"],
        cwd=ROOT, capture_output=True, text=True,
    )
    print(f"compileall={code.returncode}")
    if code.returncode:
        print(code.stdout, code.stderr)
        return 1

    build = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_project_review_package.py")],
        cwd=ROOT, capture_output=True, text=True,
    )
    print(build.stdout.strip())
    if build.returncode:
        print(build.stderr)
        return 1

    with zipfile.ZipFile(TARGET) as zf:
        manifest_bytes = zf.read("MANIFEST_SHA256.txt")
        manifest = manifest_bytes.decode("utf-8")
        rows = [row for row in manifest.strip().split("\r\n") if row]
        identical = len({row[66:] for row in rows}) == len(rows)
        bad = []
        widths = set()
        for row in rows:
            digest, size, name = row.split("  ", 2)
            widths.add(len(digest))
            data = zf.read(name)
            widths.add(len(hashlib.sha256(data).hexdigest()))
            if hashlib.sha256(data).hexdigest() != digest or len(data) != int(size):
                bad.append(name)
        names = [n for n in zf.namelist() if not n.endswith("/")]
        print(f"testzip={zf.testzip()} entries={len(names)} manifest_rows={len(rows)}")
        print(f"unique_names={identical} digest_widths={sorted(widths)} bad={bad[:5]}")
        print(f"manifest_sha256={hashlib.sha256(manifest_bytes).hexdigest()}")
        readme_header = zf.read("PACKAGE_README.md").decode("utf-8").splitlines()[2]
        print(f"readme_header={readme_header}")
        db_bytes = zf.read("data/database/fund_analyzer.db")
        print(f"db_sha256={hashlib.sha256(db_bytes).hexdigest()} db_bytes={len(db_bytes)}")
    archive = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    print("---- side car ----")
    print(SIDE.read_text(encoding="utf-8").strip())
    print(f"archive_sha256={archive}")
    print(f"archive_bytes={TARGET.stat().st_size}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
