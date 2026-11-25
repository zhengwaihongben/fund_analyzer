# -*- coding: utf-8 -*-
"""Build the F4 review archive from the committed tree.

Same convention as the earlier F1/F2/F3 batches: a plain ``git archive`` of the
commit, unpacked with Python's ``tarfile`` (the Windows ``tar.exe`` cannot read
a piped stream), plus the batch diff and a README at the ZIP root.  The SHA-256
lives in ``SHA256SUMS_F4.txt`` outside the archive.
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
TARGET = ROOT / "fund_analyzer_F4_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F4.txt"
PREVIOUS = "b17a8d8"  # F3 doc-revision digest commit

README = """F4 review package — 2026-11-25

Batch: F4 GUI parameter help and pre-run validation.  Every field label now
carries the engine's unit, the 「即時換算」 block shows the conversion of the
value actually typed, the anchor widget follows the rebalance frequency, and
two read-only tabs appear: 「執行前檢查」 (pure check_form()) and 「參數說明」.
submit() asks for confirmation when StrategySpec.warnings() is non-empty;
start_preflight() never opens a warning dialog because it is read-only.
Nothing in the calculation path changed.
Source commit {commit}; see CHANGES_F4.diff for the diff since {previous}.

What to look at:
  fa/gui/formatting.py                 pct_from_ratio / bps_from_ratio /
                                       pct_from_bps / anchor_text /
                                       weights_preview(_text)
  fa/application/backtesting.py        StrategyDescription, describe_strategy()
  fa/gui/backtest_window.py            labels, live preview, PreRunCheck,
                                       check_form(), anchor sync, submit flow
  tests/test_gui_backtest_help.py      35 tests (conversions, anchor, weights,
                                       check_form, submit, panel, help)
  tests/test_application_backtesting.py  DescribeStrategyTests (8 of 23)
  docs/development/v24_evidence/F4.md  design notes, test matrix, limits
  docs/development/v24_evidence/F4/    param_help.png, pre_run_check.png

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_gui_backtest_help                35 tests OK
  tests.test_application_backtesting          23 tests OK
  GUI suites (form/view/help/application)    115 tests OK
  unittest discover -s tests -t .            {suite}
  compileall                                 exit 0
  git diff --check                           exit 0
  production DB SHA-256                      unchanged

Semantics worth checking in review:
  * ``to_spec()`` is still the only authority; ``check_form()`` only wraps it.
    An invalid form returns one error and **no** facts, so the panel never
    shows half a configuration.
  * Warnings are not errors: they are shown, and they need one confirmation in
    ``submit()``; the preflight ignores them.
  * The GUI never converts the user's input — the previews are display-only.
  * ``anchor_text`` is the single place that explains anchor semantics; the
    engine's own rules (daily ⇒ no anchor, weekly 0–4, monthly/quarterly 1–31)
    are documented next to it.
  * A ttk.Entry silently ignores edits while ``state="disabled"``; that quirk
    made ``daily`` keep a stale anchor, so ``_sync_anchor()`` and
    ``_on_frequency_reset()`` enable the widget before rewriting it.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F4_SUITE_LINE", "unittest discover: see F4.md")
    work = Path(tempfile.mkdtemp(prefix="f4-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F4.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F4.txt",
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
