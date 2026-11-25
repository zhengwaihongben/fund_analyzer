# -*- coding: utf-8 -*-
"""Build the F7 review archive from the committed tree.

Same convention as the earlier batches: a plain ``git archive`` of the commit,
unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read a piped
stream), plus the batch diff and a README at the ZIP root.  The SHA-256 lives in
``SHA256SUMS_F7.txt`` outside the archive.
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
TARGET = ROOT / "fund_analyzer_F7_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F7.txt"
PREVIOUS = "28c1710"  # F6 close-out digest commit

README = """F7 review package — 2026-11-25

Batch: F7 run comparison.  Two persisted backtest runs can now be compared
read-only (identity, summary, 13 metrics, normalised equity, data quality) and
exported as Markdown.  No migration, no schema change, no engine call, no
write: every number comes from the stored runs.

Source commit {commit}; see CHANGES_F7.diff for the diff since {previous}.

What to look at:
  fa/reporting/run_comparison.py       compare_runs(), eight-section renderer
  fa/application/reporting.py          compare_backtest_runs/render/export
  fa/gui/run_comparison_window.py      摘要/指標/權益/品質, 匯出 Markdown
  fa/gui/history_window.py             multi-select, 比較選取兩份, window lifetime
  fa/gui/formatting.py                 five pure comparison row builders
  tests/test_run_comparison.py         23 tests (rules, metrics, equity, purity)
  tests/test_gui_run_comparison.py     9 tests (tabs, export, close)
  tests/test_application_reporting.py  +4 tests (ids, read-only digest, export)
  tests/test_reports_history.py        +5 tests (multi-select, open/close)
  docs/development/v24_evidence/F7.md  design, rules, limits, delivery record
  docs/development/v24_evidence/F7/    comparison_window.png, exported_report.md

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_run_comparison              23 tests OK
  tests.test_gui_run_comparison           9 tests OK
  unittest discover -s tests -t .       {suite}
  compileall                             exit 0
  git diff --check                       exit 0
  production DB SHA-256                  34BC4232…40E91D (unchanged before/after)

Semantics worth checking in review:
  * Aligned sessions are the intersection of both equity curves, ascending;
    normalisation base is the first common session; differences are right-left.
  * Different base currency only warns (no FX conversion); different benchmark
    hides benchmark and excess returns instead of approximating them.
  * Quality and anomalies are copied from the stored runs; nothing is
    recomputed, and the comparison itself is never persisted.
  * Equity tables (window and Markdown) are capped at 200 rows and say how many
    were omitted.
  * The GUI imports the application service only; source checks assert it never
    imports a Repository, sqlite3 or the engine.
  * The ZIP carries two attachments beyond the archive (CHANGES_F7.diff,
    README_F7.txt); every other file is byte-identical to ``git archive``.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F7_SUITE_LINE", "unittest discover: see F7.md")
    work = Path(tempfile.mkdtemp(prefix="f7-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F7.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F7.txt",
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
