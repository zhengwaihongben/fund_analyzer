# -*- coding: utf-8 -*-
"""Build the Stage F1-3B review archive from the committed tree.

Same flow as ``build_f1_2_package.py`` (``git archive`` → Python ``tarfile``,
because the Windows ``tar.exe`` cannot read a piped archive), with the commit
diff and a short README added inside the extracted tree before packaging.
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
TARGET = ROOT / "fund_analyzer_F1-3B_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F1-3B.txt"

REQUIRED = (
    "fa/backtesting/engine.py",
    "tests/test_f1_momentum_engine_guard.py",
    "docs/development/v24_evidence/F1-3B.md",
    "docs/technical_specification/V2/12_f1_momentum_engine_guard.md",
)


def main() -> int:
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
        capture_output=True, text=True, check=True).stdout.strip()
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    diff = subprocess.run(["git", "show", "--stat", "--patch", "HEAD"],
                          cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout
    work = Path(tempfile.mkdtemp(prefix="f1-3b-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        (ROOT / f"CHANGES_{commit}.diff").write_text(diff, encoding="utf-8")
        (ROOT / "README_F1-3B.txt").write_text(
            "Stage F1-3B review package\n"
            f"commit: {commit}\n"
            "changed files: fa/backtesting/engine.py (guard, flag, error),\n"
            "  tests/test_f1_momentum_engine_guard.py (new, 19 tests),\n"
            "  tests/test_backtest_engine.py and tests/test_backtest_pit_coverage.py\n"
            "  (two superseded expectations updated),\n"
            "  docs/development/v24_evidence/F1-3B.md (new evidence).\n"
            "scope: engine only; no preflight, DataAccess, GUI, cost or spec changes.\n",
            encoding="utf-8")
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
    for required in REQUIRED:
        print(f"present {required}: {required in names}")
    print(f"companion diff: CHANGES_{commit}.diff")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
