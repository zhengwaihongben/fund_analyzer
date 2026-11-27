# -*- coding: utf-8 -*-
"""Build the G4 validation review archive from the committed tree.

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
TARGET = ROOT / "dist" / "fund_analyzer_G4_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_G4.txt"
PREVIOUS = "fb86e27"  # the G3 review-package digest commit

README = """G4 validation review package — 2026-11-27

Batch: G4 (strategy validation: walk-forward, significance, robustness).  It
builds on the G3 experiment framework and the G2 version registry.  The engine,
the backtest metrics and the run identity are untouched: every variant, every
in-sample trial and every out-of-sample run goes through the existing
run_strategy() and is stored as an ordinary backtest run.

Source commit {commit}; see CHANGES_G4.diff for the diff since {previous}.

What to look at:
  fa/data/database/schema.py        MIGRATION_011 validation_studies,
                                    validation_folds, validation_trials (schema 11)
  fa/data/database/repository.py    study/fold/trial read-write methods
  fa/application/validation.py      fold planning, IS selection, OOS run,
                                    bootstrap / sign-flip / Benjamini-Hochberg
  fa/backtesting/runner.py          _grid promoted to strategy_grid()
  fa/application/experiments.py     expand_parameter_space() promoted
  fa/gui/validation_window.py       validation window (fold, summary,
                                    significance, sensitivity pages)
  fa/gui/backtest_window.py         「建立驗證…」 entry
  fa/gui/strategy_window.py         「建立驗證…」 on a version
  fa/gui/app.py                     「開啟策略驗證」
  tests/                            migration 011, plan, run, stats, GUI
  docs/technical_specification/G/05_g4_validation.md
  docs/development/g_evidence/G4_validation.md

Verification: {suite}

Honest boundaries:
  * Selection reads the training window only; the test window is executed once
    and may not change the selection.
  * Warm-up may only use pre-test data; a fold whose warm-up would start on or
    after the training start is marked failed, never silently padded.
  * OOS failures keep the in-sample run and metrics; the fold is failed and is
    excluded from significance.
  * Daily returns are treated as iid; fewer than 30 observations are marked
    insufficient_sample and are not claimed significant.
  * trials = every training variant across folds, not just the selected ones.
  * The demo evidence in this batch has 5 folds x 19 OOS observations, so all
    folds are insufficient_sample: that is reported as a fact.
  * The ZIP carries two attachments beyond the archive (CHANGES_G4.diff,
    README_G4.txt); every other file is byte-identical to git archive.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("G4_SUITE_LINE", "unittest discover: see the doc")
    work = Path(tempfile.mkdtemp(prefix="g4-pkg-"))
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_G4.diff", diff.replace("\r\n", "\n"))
            out.writestr(
                "README_G4.txt",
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
