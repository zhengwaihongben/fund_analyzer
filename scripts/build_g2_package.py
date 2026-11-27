# -*- coding: utf-8 -*-
"""Build the G2 strategy-versioning review archive from the committed tree.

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
TARGET = ROOT / "dist" / "fund_analyzer_G2_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_G2.txt"
PREVIOUS = "410e570"  # the G1 review-package digest commit

README = """G2 strategy-versioning review package — 2026-11-27

Batch: G2 (Strategy Versioning & Runtime Snapshot).  Append-only strategy
versions, run-to-version linkage, and a read-only runtime snapshot accessor.
Backtest semantics, fingerprint and run_id are unchanged.

Source commit {commit}; see CHANGES_G2.diff for the diff since {previous}.

What to look at:
  fa/data/database/schema.py         MIGRATION_009 strategy_versions +
                                     current_version_id + strategy_version_id
  fa/data/database/repository.py     create/append/list/load version methods,
                                     count_runs_for_strategy/version, save/load
                                     backtest run carries strategy_version_id
  fa/application/strategies.py       StrategyVersion, update adds a version only
                                     when the canonical spec changes,
                                     restore_version, compare_versions,
                                     StrategyInUse, duplicate (v1 only)
  fa/application/strategy_runs.py    run_saved_version, runtime_snapshot
  fa/backtesting/models.py           BacktestRun.strategy_version_id (never in
                                     fingerprint/run_id)
  fa/backtesting/runner.py           run_backtest(..., strategy_version_id=…)
  fa/gui/strategy_window.py          version history, load/restore/compare/run,
                                     delete refused when runs reference it
  fa/gui/backtest_window.py          load_version, versioned save_as_strategy,
                                     _run_job passthrough, summary row
  tests/test_migration_009.py        11 tests
  tests/test_strategy_versions.py    16 tests
  tests/test_strategy_runs.py        7 tests
  tests/test_gui_strategy_window.py  24 tests (F6 + G2)
  tests/test_gui_backtest_view.py    +3 VersionLinkTests (edit clears the link)
  docs/technical_specification/G/03_g2_versioning.md
  docs/development/g_evidence/G2_versions.md   acceptance table G2-A01..A14

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_migration_009            11 tests OK
  tests.test_strategy_versions        16 tests OK
  tests.test_strategy_runs             7 tests OK
  tests.test_gui_strategy_window      24 tests OK
  unittest discover -s tests -t .     {suite}
  compileall                           exit 0
  git diff --check                     exit 0
  production DB SHA-256                1558619497…45a01d5 (unchanged)

Semantics worth checking in review:
  * strategy_versions is append-only: rows are never UPDATEd, only inserted.
  * update_strategy adds a version only when the canonical spec changes; a
    name/description-only change updates metadata without a new version.
  * Reuse: a second identical run returns created=False and does NOT rewrite the
    stored strategy_version_id.
  * strategy_version_id never enters data_fingerprint or run_id; FINGERPRINT_
    SCHEMA_VERSION stays 4 and EQUAL/FIXED fingerprints are unchanged.
  * Old runs keep NULL strategy_version_id; no backfill of run rows.
  * Deleting a strategy whose versions are referenced by runs raises
    StrategyInUse (no cascade).
  * Editing the form after loading a version clears the version link, so a run
    is never stamped with a version whose spec it did not use.
  * runtime_snapshot reads only spec_json.runtime (five keys); no new column.
  * The ZIP carries two attachments beyond the archive (CHANGES_G2.diff,
    README_G2.txt); every other file is byte-identical to git archive.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("G2_SUITE_LINE", "unittest discover: see the doc")
    work = Path(tempfile.mkdtemp(prefix="g2-pkg-"))
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_G2.diff", diff.replace("\r\n", "\n"))
            out.writestr(
                "README_G2.txt",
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
