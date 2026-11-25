# -*- coding: utf-8 -*-
"""Build the Stage F1-2 review archive from the committed tree.

``git archive`` output goes through Python (``tarfile``) rather than the
Windows-bundled ``tar.exe``, which cannot read the archive stream when
PowerShell pipelines it.
"""
from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "fund_analyzer_F1-2_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F1-2.txt"


def main() -> int:
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
        capture_output=True, text=True, check=True).stdout.strip()
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    work = Path(tempfile.mkdtemp(prefix="f1-2-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        built = subprocess.run(
            [sys.executable, "scripts/package_project.py", "--mode", "review"],
            cwd=work, capture_output=True, text=True)
        print(built.stdout.strip())
        if built.returncode != 0:
            print(built.stderr.strip())
            return built.returncode
        source = work / "dist" / "fund_analyzer_review.zip"
        if not source.exists():
            print("packager produced no archive")
            return 1
        shutil.copy2(source, TARGET)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with zipfile.ZipFile(TARGET) as archive:
        names = archive.namelist()
        bad = archive.testzip()
        total = sum(item.file_size for item in archive.infolist())
    digest = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    SUMS.write_text(f"{digest}  {TARGET.name}\n", encoding="utf-8")
    print(f"commit={commit}")
    print(f"entries={len(names)} bad={bad}")
    print(f"bytes={TARGET.stat().st_size} uncompressed={total}")
    print(f"sha256={digest}")
    for required in ("docs/development/v24_evidence/F1-1.md",
                     "docs/development/v24_evidence/F1-2.md",
                     "fa/backtesting/warmup.py",
                     "tests/test_f1_warmup.py"):
        print(f"present {required}: {required in names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
