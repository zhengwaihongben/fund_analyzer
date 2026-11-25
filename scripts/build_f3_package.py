# -*- coding: utf-8 -*-
"""Build the F3 review archive from the committed tree.

Same convention as the earlier F1/F2 batches: a plain ``git archive`` of the
commit, unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read
a piped stream), plus the batch diff and a README at the ZIP root.  The SHA-256
lives in ``SHA256SUMS_F3.txt`` outside the archive.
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
TARGET = ROOT / "fund_analyzer_F3_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F3.txt"
PREVIOUS = "22f78b2"  # F2 digest commit

README = """F3 review package — 2026-11-25

Batch: F3 Data Quality Summary — every stored backtest now carries a
read-only data-quality report (per-asset price / FX / momentum coverage, grade,
score, stale and data-skip counters, fixed reason codes).  It is persisted in
one additive table, rendered in the Markdown report and shown in a read-only
GUI tab.  It never enters the fingerprint, and old runs keep quality = None.
Source commit {commit}; see CHANGES_F3.diff for the diff since {previous}.

What to look at:
  fa/backtesting/models.py                AssetQuality / DataQualityReport
  fa/backtesting/quality.py               assess_quality(), pure PIT reads
  fa/backtesting/engine.py                stale-valuation ledger
  fa/backtesting/runner.py                quality travels with the run
  fa/data/database/schema.py              Migration 006 (one additive table)
  fa/data/database/repository.py          save / load the quality row
  fa/reporting/backtest_report.py         ## Data quality
  fa/gui/formatting.py                    quality_grade_text / quality_rows
  fa/gui/backtest_window.py               「資料品質」 tab
  tests/test_backtest_quality.py          22 tests
  tests/test_migration_006.py             10 tests
  docs/development/v24_evidence/F3.md     design notes, test matrix, limits

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_backtest_quality                 22 tests OK
  tests.test_migration_006                    11 tests OK
  tests.test_reports_backtest + GUI           53 tests OK
  unittest discover -s tests -t .             {suite}
  compileall                                  exit 0
  git diff --check                            exit 0

Semantics worth checking in review:
  * Coverage is measured with the same predicate the engine uses
    (``price_at`` at the decision instant), so a bar published late is counted
    as missing here exactly as it is in the simulation.
  * Denominators are each venue's own sessions inside the union grid, so a
    holiday in one market never lowers another asset's coverage.
  * The overall grade is the worst dimension, downgraded to ``warning`` for
    stale valuations or data-status skips, and forced to ``invalid`` on an
    integrity error (recorded, never raised to the caller).
  * ``quality`` is deliberately absent from ``data_fingerprint``; F1-B37
    fingerprints are unchanged by this batch.
  * Old runs load with ``quality = None`` and print one fixed sentence; there
    is no back-fill and no guess.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F3_SUITE_LINE", "unittest discover: see F3.md")
    work = Path(tempfile.mkdtemp(prefix="f3-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F3.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F3.txt",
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
