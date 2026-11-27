# -*- coding: utf-8 -*-
"""Build the G3 experiment-framework review archive from the committed tree.

Same convention as the earlier batches: a plain ``git archive`` of the commit,
unpacked with Python's ``tarfile``, plus the batch diff and a README at the ZIP
root.  The archive is written to ``dist/`` and its SHA-256 to
``docs/development/review_records/``.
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
TARGET = ROOT / "dist" / "fund_analyzer_G3_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_G3.txt"
PREVIOUS = "631c771"  # the G2 review-package digest commit

README = """G3 experiment-framework review package — 2026-11-27

Batch: G3 (Research Experiment Framework, parameter sweep).  A saved strategy
version can be swept along discrete axes; every variant is executed by the
existing run_strategy() and stored as an ordinary backtest run.  Backtest
semantics, data_fingerprint, run_id and FINGERPRINT_SCHEMA_VERSION are unchanged.

Source commit {commit}; see CHANGES_G3.diff for the diff since {previous}.

What to look at:
  fa/data/database/schema.py        MIGRATION_010 research_experiments +
                                    research_experiment_runs (schema 10)
  fa/data/database/repository.py    10 experiment methods (create/update/load/
                                    list/replace plan/status/run updates/counts)
  fa/application/experiments.py     expansion, dedupe, max_runs, preflight,
                                    sequential execution, cancel, results
  fa/application/strategies.py      StrategyInUse.experiment_count; delete is
                                    refused when experiments reference a strategy
  fa/gui/experiment_window.py       list, draft editor, preview, preflight,
                                    run/cancel, results table
  fa/gui/backtest_window.py         "建立實驗…" entry (needs a version link)
  tests/test_migration_010.py       10 tests
  tests/test_experiments.py         18 tests
  tests/test_experiment_runs.py     15 tests
  tests/test_gui_experiment_window.py 11 tests
  tests/test_strategies.py          +2 experiment-guard tests
  docs/technical_specification/G/04_g3_experiments.md
  docs/development/g_evidence/G3_experiments.md  acceptance G3-A01..A14

Verification (Python 3.10.9, Windows 11):
  tests.test_migration_010              10 tests OK
  tests.test_experiments                18 tests OK
  tests.test_experiment_runs            15 tests OK
  tests.test_gui_experiment_window      11 tests OK
  unittest discover -s tests -t .       {suite}
  compileall                            exit 0
  git diff --check                      exit 0
  production DB SHA-256                 1558619497…45a01d5 (unchanged)

Semantics worth checking in review:
  * Variants carry no strategy_version_id: a variant spec differs from every
    saved version, so linking it would falsify provenance.
  * Expansion order is fixed (momentum_window, rebalance_frequency,
    rebalance_anchor, drift_threshold, target_weights); duplicates are removed by
    canonical spec JSON with an explicit warning.
  * Over-limit plans are refused before anything is written.
  * Preflight writes pending variants in one transaction and freezes the
    definition (ExperimentFrozen afterwards).
  * Reuse is explicit: created=False becomes status "reused", not a failure.
  * Cancellation keeps finished variants; stop_on_error marks the rest skipped.
  * Experiment status completed_with_warnings means at least one variant run
    recorded engine anomalies, not that the batch failed.
  * The ZIP carries two attachments beyond the archive (CHANGES_G3.diff,
    README_G3.txt); every other file is byte-identical to git archive.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("G3_SUITE_LINE", "unittest discover: see the doc")
    work = Path(tempfile.mkdtemp(prefix="g3-pkg-"))
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_G3.diff", diff.replace("\r\n", "\n"))
            out.writestr(
                "README_G3.txt",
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
