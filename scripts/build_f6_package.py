# -*- coding: utf-8 -*-
"""Build the F6 review archive from the committed tree.

Same convention as the earlier batches: a plain ``git archive`` of the commit,
unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read a piped
stream), plus the batch diff and a README at the ZIP root.  The SHA-256 lives in
``SHA256SUMS_F6.txt`` outside the archive.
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
TARGET = ROOT / "fund_analyzer_F6_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F6.txt"
PREVIOUS = "5c351e3"  # F5 close-out digest commit

README = """F6 review package — 2026-11-25

Batch: F6 strategy management.  Strategy specs can now be saved under a name,
loaded back into the form (cost sentinel preserved), duplicated, deleted and
compared field by field.  One additive table (Migration 007 → schema 7); no
engine maths, run id, fingerprint or existing table changed.

Source commit {commit}; see CHANGES_F6.diff for the diff since {previous}.

What to look at:
  fa/data/database/schema.py            MIGRATION_007 (strategy_definitions + index)
  fa/data/database/repository.py        list/load/insert/update/delete_strategy
  fa/application/strategies.py          CRUD, duplicate, compare_specs/strategies
  fa/gui/strategy_window.py             list, detail pane, comparison window
  fa/gui/backtest_window.py             儲存為策略…, 策略管理…, load_spec()
  fa/gui/app.py                         window registry wiring
  tests/test_strategies.py              26 tests (CRUD, sentinel, corrupt JSON, compare)
  tests/test_migration_007.py           10 tests (additive, idempotent, rollback)
  tests/test_gui_strategy_window.py     17 tests (save/load/copy/delete/compare)
  docs/development/v24_evidence/F6.md   design, rules, limits, delivery record
  docs/development/v24_evidence/F6/     strategy_list.png, comparison.png

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_strategies                    26 tests OK
  tests.test_migration_007                 10 tests OK
  tests.test_gui_strategy_window           17 tests OK
  unittest discover -s tests -t .         {suite}
  compileall                              exit 0
  git diff --check                        exit 0
  production DB SHA-256                   34BC4232…40E91D (schema 7 is the
                                          expected end state; tests isolated,
                                          hash unchanged before/after the suite)

Semantics worth checking in review:
  * A saved strategy is a ``StrategySpec`` only — no ``RunConfig``, no lags,
    no risk-free rate, no ``FA_BACKTEST_*``.  ``spec_id`` is preserved on
    load and duplicate.
  * Default costs round trip as the same ``COST_MODEL_DEFAULT`` sentinel
    (``"costs": null`` in JSON); an explicit ``CostModel()`` stays an object.
  * Deleting a definition never deletes a saved run; the two tables share no
    foreign key.
  * ``compare_specs`` is pure and opens no repository; the GUI imports the
    application service only (source-checked in the tests).
  * Migration 007 is additive: existing ``strategy_backtest_*`` row counts and
    a sha256 digest of their contents are compared before and after.
  * The ZIP carries two attachments beyond the archive (``CHANGES_F6.diff``,
    ``README_F6.txt``); every other file is byte-identical to ``git archive``.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F6_SUITE_LINE", "unittest discover: see F6.md")
    work = Path(tempfile.mkdtemp(prefix="f6-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F6.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F6.txt",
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
