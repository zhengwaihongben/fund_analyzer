# -*- coding: utf-8 -*-
"""Build the post-run gap-backfill review archive from the committed tree.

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
TARGET = ROOT / "dist" / "fund_analyzer_gap_backfill_review.zip"
SUMS = (ROOT / "docs" / "development" / "review_records"
        / "SHA256SUMS_gap_backfill.txt")
PREVIOUS = "03dd60b"  # the pre-run backfill commit

README = """Gap backfill review package — 2026-11-26

Batch: post-run gap backfill.  A finished run whose data quality is below
``warning`` now offers 「補齊本次缺口」: it builds a backfill plan from that
run's own quality record and downloads only the deficient assets, instead of
re-fetching the whole universe.

Source commit {commit}; see CHANGES_gap_backfill.diff for the diff since
{previous}.

What to look at:
  fa/application/data_backfill.py   gap_tickers, RunBackfillPlan,
                                    plan_backfill_for_run, required repo path,
                                    partial-failure sentence
  fa/gui/backtest_window.py         資料品質 tab button, _gap_line, start/result
  tests/test_data_backfill.py       23 tests (plans, guards, wording)
  tests/test_gui_backtest_view.py   59 tests incl. GapBackfillTests (5)
  docs/development/backtest_auto_backfill.md   §7 gap backfill, §8 limits

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_data_backfill              23 tests OK
  tests.test_gui_backtest_view          59 tests OK
  unittest discover -s tests -t .      {suite}
  compileall                            exit 0
  git diff --check                      exit 0

Semantics worth checking in review:
  * Only assets whose price/fx/momentum coverage is below 95 %, or whose
    excluded_reason is no_pit_price, enter the plan; universe order is kept.
  * A warning grade with every coverage at or above 95 % (stale valuations only)
    keeps the button disabled — backfill cannot lift it to good.
  * The benchmark is added only when the run carries benchmark-unavailable.
  * run_backfill() refuses to run without an explicit repository_path (P1-A);
    a partial failure never claims 「未變更既有資料」 (P1-B).
  * Nothing is re-run automatically and the stored run's quality is untouched.
  * The ZIP carries two attachments beyond the archive (CHANGES_gap_backfill.diff,
    README_gap_backfill.txt); every other file is byte-identical to git archive.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("GAP_SUITE_LINE", "unittest discover: see the doc")
    work = Path(tempfile.mkdtemp(prefix="gap-pkg-"))
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_gap_backfill.diff", diff.replace("\r\n", "\n"))
            out.writestr(
                "README_gap_backfill.txt",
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
