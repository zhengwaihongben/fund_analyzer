# -*- coding: utf-8 -*-
"""Build the Stage F1-3D review archive from the committed tree.

Convention (same as F1-3A/B/C): the archive is a plain ``git archive`` of the
commit, so every tracked file that is not export-ignored travels — including
``.gitattributes``, the earlier ``SHA256SUMS_F1-*`` files, the batch READMEs and
the ``data/*/.gitkeep`` placeholders.  ``git archive`` output is unpacked with
Python's ``tarfile`` because the Windows-bundled ``tar.exe`` cannot read a piped
stream.

The batch diff and a short README are added to the ZIP root.  The SHA-256 lives
in ``SHA256SUMS_F1-3D.txt`` outside the archive: a ZIP cannot contain its own
digest.
"""
from __future__ import annotations

import hashlib
import io
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "fund_analyzer_F1-3D_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F1-3D.txt"
PREVIOUS = "e6ddb21^"  # parent of the first F1-3D commit

README = """F1-3D review package — 2026-11-24

Batch: one strategy anchor for the momentum preflight and the engine, plus the
review fixes M1 (GUI wording for partial/non-momentum) and D1–D4 (evidence).
Source: commit {commit}; see CHANGES_F1-3D.diff for the diff since {previous}.

What to look at:
  docs/development/v24_evidence/F1-3D.md      decision, cases, F1-B26..B31, limits
  docs/development/v24_evidence/F1-3.md       F1-3 total evidence (now includes D)
  fa/backtesting/warmup.py                    strategy_anchor(), plan_warmup(anchor=...)
  fa/application/backtesting.py               preflight_momentum(): one anchor/instant
  fa/gui/backtest_window.py                   「資料預檢」 button/tab, three wordings, gate
  tests/test_f1_preflight_alignment.py        F1-B26..B31, F1-D02
  tests/test_gui_backtest_view.py             PreflightTests (7)

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_f1_preflight_alignment            8 tests OK
  tests.test_gui_backtest_view.PreflightTests  7 tests OK
  unittest discover -s tests -t .            1235 tests OK
  compileall                                  exit 0
  git diff --check                            exit 0

Limits: mixed-market momentum fingerprints change (old runs stay readable but
are not reused); the aligned preflight requires every instrument to be ready;
2025-01-09 is now a correct US market holiday.
"""


def main() -> int:
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
        capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(
        ["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
        capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    work = Path(tempfile.mkdtemp(prefix="f1-3d-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F1-3D.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F1-3D.txt",
                         README.format(commit=commit, previous=PREVIOUS)
                         .replace("\r\n", "\n"))
    finally:
        tarfile_extract_cleanup = work
        for path in sorted(tarfile_extract_cleanup.rglob("*"), reverse=True):
            pass
        import shutil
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
    for required in ("docs/development/v24_evidence/F1-3D.md",
                     "docs/development/v24_evidence/F1-3.md",
                     "fa/backtesting/warmup.py",
                     "tests/test_f1_preflight_alignment.py",
                     "CHANGES_F1-3D.diff",
                     "README_F1-3D.txt",
                     ".gitattributes",
                     "data/cache/.gitkeep"):
        print(f"present {required}: {required in names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
