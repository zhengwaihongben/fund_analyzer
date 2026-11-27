# -*- coding: utf-8 -*-
"""Build the G1 data-management review archive from the committed tree.

Same convention as the earlier batches: a plain ``git archive`` of the commit,
unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read a piped
stream), plus the batch diff and a README at the ZIP root.  The archive is
written to ``dist/`` and its SHA-256 to ``docs/development/review_records/``.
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
TARGET = ROOT / "dist" / "fund_analyzer_G1_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_G1.txt"
PREVIOUS = "dc2b44c"  # the G0 review-package digest commit

README = """G1 data-management review package — 2026-11-27

Batch: G1 (Data Management & Coverage).  Read-only coverage inventory per
instrument and currency, gap detection with per-market calendars, a planned
incremental update through the existing Price/FX pipelines, Migration 008's
update log, and a four-tab Data Management window.

Source commit {commit}; see CHANGES_G1.diff for the diff since {previous}.

What to look at:
  fa/data/coverage.py                 CoverageRow/GapRow, per-market denominators,
                                      classify_status, detect_gaps, issue_kind
  fa/application/data_management.py   coverage_report, detect_gaps, plan_update,
                                      run_update (partial failure => ok=False)
  fa/data/database/schema.py          MIGRATION_008 data_update_runs
  fa/data/database/repository.py      append-only log + two read-only coverage readers
  fa/gui/data_management_window.py    four tabs, worker, confirm before write
  tests/test_coverage.py              17 tests (pure)
  tests/test_data_management.py       28 tests (service)
  tests/test_migration_008.py         11 tests
  tests/test_gui_data_management.py   13 tests
  docs/technical_specification/G/02_g1_data_management.md
  docs/development/g_evidence/G1_data_management.md   acceptance table, G1-A13

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_coverage                  17 tests OK
  tests.test_data_management           28 tests OK
  tests.test_migration_008             11 tests OK
  tests.test_migration_004..007        51 tests OK
  tests.test_gui_data_management       13 tests OK
  unittest discover -s tests -t .      {suite}
  compileall                            exit 0
  git diff --check                      exit 0
  production DB SHA-256                 1558619497…45a01d5 (unchanged)

Semantics worth checking in review:
  * Coverage and planning open the database with mode=ro; only run_update writes.
    Price denominators use the instrument's own market calendar, FX uses Mon-Fri
    (spec §5.2), so G1-A04 closes on 766 weekdays (735 is the US-session count).
  * Benchmarks are normalised (NDX/^NDX -> .NDX) and recorded in benchmarks_json.
  * rows != pit_visible: rows with availability_source=unknown never count.
  * plan_update supports missing / incremental / backfill; CNY is never planned.
  * run_update refuses to run without an explicit repository_path, logs every
    run to data_update_runs, and reports any skipped key as ok=False.
  * G1-A13 was executed on a copy of the production DB (GBP/CHF 18 -> 779,
    coverage 0.0230 -> 0.9936, 1522 inserted, 20 runs untouched); production
    itself was not written.
  * The ZIP carries two attachments beyond the archive (CHANGES_G1.diff,
    README_G1.txt); every other file is byte-identical to git archive.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("G1_SUITE_LINE", "unittest discover: see the doc")
    work = Path(tempfile.mkdtemp(prefix="g1-pkg-"))
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_G1.diff", diff.replace("\r\n", "\n"))
            out.writestr(
                "README_G1.txt",
                README.format(commit=head, previous=PREVIOUS, suite=suite)
                .replace("\r\n", "\n"))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    with zipfile.ZipFile(TARGET) as archive:
        names = archive.namelist()
        bad = archive.testzip()
        total = sum(item.file_size for item in archive.infolist())
    digest = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    SUMS.parent.mkdir(parents=True, exist_ok=True)
    SUMS.write_text(f"{digest}  {TARGET.name}\n", encoding="utf-8")
    print(f"commit={head}")
    print(f"entries={len(names)} bad={bad}")
    print(f"bytes={TARGET.stat().st_size} uncompressed={total}")
    print(f"sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
