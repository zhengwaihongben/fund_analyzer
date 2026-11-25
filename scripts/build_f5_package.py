# -*- coding: utf-8 -*-
"""Build the F5 review archive from the committed tree.

Same convention as the earlier batches: a plain ``git archive`` of the commit,
unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read a piped
stream), plus the batch diff and a README at the ZIP root.  The SHA-256 lives in
``SHA256SUMS_F5.txt`` outside the archive.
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
TARGET = ROOT / "fund_analyzer_F5_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F5.txt"
PREVIOUS = "a839bc6"  # F4 close-out digest commit

README = """F5 review package — 2026-11-25

Batch: F5 performance analysis.  One new pure module derives analysis from a
persisted run: summary (capital, final value, net profit, total/benchmark/excess
return), benchmark comparison (beta, correlation, tracking error, information
ratio, up/down capture), exposure, the five deepest drawdown episodes and
20/60-session rolling windows.  The report gains four sections after
`## Performance`; the window gains two read-only tabs after 「指標」.
No schema, migration, fingerprint, run id or engine maths changed.
Source commit {commit}; see CHANGES_F5.diff for the diff since {previous}.

What to look at:
  fa/reporting/performance.py          dataclasses + analyze_performance(run)
  fa/reporting/backtest_report.py      four new sections, summary rows, limits
  fa/application/reporting.py          performance_report(run) delegate
  fa/gui/formatting.py                 performance/benchmark/exposure/
                                       drawdown/rolling row builders
  fa/gui/backtest_window.py            two read-only tabs + _fill_performance
  tests/test_performance.py            23 tests (formulas, edges, purity)
  tests/test_gui_performance.py        12 tests (tabs, rows, placeholders)
  docs/development/v24_evidence/F5.md  formula table, limits, delivery record
  docs/development/v24_evidence/F5/    performance.png, rolling.png

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_performance                      23 tests OK
  tests.test_gui_performance                  12 tests OK
  tests.test_reports_backtest                 14 tests OK
  tests.test_application_reporting             7 tests OK
  unittest discover -s tests -t .            {suite}
  compileall                                 exit 0
  git diff --check                           exit 0
  production DB SHA-256                      FA11DBC1…A42724 (unchanged)

Semantics worth checking in review:
  * Already-computed metrics are read from ``run.metrics``; only totals,
    benchmark statistics, exposure, episodes and rolling windows are derived.
  * Unavailable values are ``None`` and render as ``—``; the module never
    writes 0, NaN or infinity.
  * Benchmark statistics pair only sessions where both series have a usable
    daily return (``Aligned sessions``); nothing is interpolated.
  * ``analyze_performance`` imports no repository, sqlite3, engine or runner;
    the purity tests check both the source text and a patched
    ``Repository.__init__``.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F5_SUITE_LINE", "unittest discover: see F5.md")
    work = Path(tempfile.mkdtemp(prefix="f5-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F5.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F5.txt",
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
