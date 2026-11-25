# -*- coding: utf-8 -*-
"""Build the F2 review archive from the committed tree.

Same convention as F1-3A/B/C/D/E and F1-5: a plain ``git archive`` of the
commit, unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read
a piped stream), plus the batch diff and a README at the ZIP root.  The SHA-256
lives in ``SHA256SUMS_F2.txt`` outside the archive.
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
TARGET = ROOT / "fund_analyzer_F2_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F2.txt"
PREVIOUS = "1f239f1"  # F1-5 digest commit

README = """F2 review package — 2026-11-24

Batch: F2 Rebalance & Trade Diagnostics — every evaluated rebalance day and
every attempted order is now persisted with the run, rendered in the report and
shown in two read-only GUI tabs.  Source commit {commit}; see
CHANGES_F2.diff for the diff since {previous}.

What to look at:
  fa/backtesting/models.py                RebalanceEvent / OrderEvent
  fa/backtesting/engine.py                event emission on every branch
  fa/backtesting/runner.py                events travel with the run
  fa/data/database/schema.py              Migration 005 (two additive tables)
  fa/data/database/repository.py          save / load the two tables
  fa/reporting/backtest_report.py         ## Rebalances and ## Orders
  fa/gui/formatting.py                    pure row builders
  fa/gui/backtest_window.py               「調倉事件」「訂單明細」 tabs
  tests/test_backtest_events.py           20 tests
  tests/test_migration_005.py             9 tests
  docs/development/v24_evidence/F2.md     design notes, status matrix, limits

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_backtest_events                  20 tests OK
  tests.test_migration_005                    9 tests OK
  tests.test_migration_004                    (re-scoped to v4) OK
  unittest discover -s tests -t .             {suite}
  compileall                                  exit 0
  git diff --check                            exit 0

Semantics worth checking in review:
  * One rebalance event per evaluated decision.  ``scheduled`` is the
    decision-day state and is replaced by the ``executed`` event of the same
    decision when the next session fills it, so a completed run contains no
    ``scheduled`` rows.  A decision whose execution would fall outside the grid
    stays ``skipped_end_of_grid``.
  * ``data_fingerprint`` no longer reads ``SCHEMA_VERSION``; it uses the frozen
    ``FINGERPRINT_SCHEMA_VERSION = 4`` so Migration 005 cannot rewrite any
    stored run id (F1-B37 unchanged, verified).
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F2_SUITE_LINE", "unittest discover: see F2.md")
    work = Path(tempfile.mkdtemp(prefix="f2-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F2.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F2.txt",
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
