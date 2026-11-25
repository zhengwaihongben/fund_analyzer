# -*- coding: utf-8 -*-
"""Build the Stage F1-4 review archive from the committed tree.

Same convention as F1-3A/B/C/D/E: a plain ``git archive`` of the commit, so
every tracked file that is not export-ignored travels — including
``.gitattributes``, the earlier ``SHA256SUMS_F1-*`` files, the batch READMEs and
the evidence screenshots.  ``git archive`` output is unpacked with Python's
``tarfile`` because the Windows-bundled ``tar.exe`` cannot read a piped stream.

The batch diff and a short README are added to the ZIP root.  The SHA-256 lives
in ``SHA256SUMS_F1-4.txt`` outside the archive: a ZIP cannot contain its own
digest.
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "fund_analyzer_F1-4_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F1-4.txt"
PREVIOUS = "a3e111d"  # F1-3E digest commit

README = """F1-4 review package — 2026-11-24

Batch: F1-4 GUI surfacing — the engine guard failure is shown as a readable
panel instead of a raw class name, the preflight states are translated, and the
previous run's numbers are cleared when a run fails.  Source: commit {commit};
see CHANGES_F1-4.diff for the diff since {previous}.

What to look at:
  fa/application/backtesting.py           re-exports the two exception types
  fa/gui/backtest_window.py               failure tab, guard panel, state text
  tests/test_gui_backtest_view.py         F14GuardTests (6 new tests)
  docs/development/v24_evidence/F1-4.md   before/after, evidence
  docs/development/v24_evidence/F1-4/     guard_failure.png
  scripts/f1_4_guard_demo.py              screenshot reproduction

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_gui_backtest_view                33 tests OK
  unittest discover -s tests -t .             {suite}
  compileall                                  exit 0
  git diff --check                            exit 0
  production data/database/fund_analyzer.db   unchanged

Limits: the guard panel prints the engine message verbatim (English field
names); it deliberately does not parse or reorder it.  The engine's message
format is the single source of truth.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F14_SUITE_LINE", "unittest discover: see F1-4.md")
    work = Path(tempfile.mkdtemp(prefix="f1-4-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F1-4.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F1-4.txt",
                         README.format(commit=head, previous=PREVIOUS, suite=suite)
                         .replace("\r\n", "\n"))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    with zipfile.ZipFile(TARGET) as archive:
        names = archive.namelist()
        bad = archive.testzip()
        total = sum(item.file_size for item in archive.infolist())
    digest = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    SUMS.write_text(f"{digest}  {TARGET.name}\n", encoding="utf-8")
    print(f"commit={head}")
    print(f"entries={len(names)} bad={bad}")
    print(f"bytes={TARGET.stat().st_size} uncompressed={total}")
    print(f"sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
