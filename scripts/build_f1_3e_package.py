# -*- coding: utf-8 -*-
"""Build the Stage F1-3E review archive from the committed tree.

Convention (same as F1-3A/B/C/D): the archive is a plain ``git archive`` of the
commit, so every tracked file that is not export-ignored travels — including
``.gitattributes``, the earlier ``SHA256SUMS_F1-*`` files, the batch READMEs and
the ``data/*/.gitkeep`` placeholders.  ``git archive`` output is unpacked with
Python's ``tarfile`` because the Windows-bundled ``tar.exe`` cannot read a piped
stream.

The batch diff and a short README are added to the ZIP root.  The SHA-256 lives
in ``SHA256SUMS_F1-3E.txt`` outside the archive: a ZIP cannot contain its own
digest.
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
TARGET = ROOT / "fund_analyzer_F1-3E_review.zip"
SUMS = ROOT / "docs" / "development" / "review_records" / "SHA256SUMS_F1-3E.txt"
PREVIOUS = "e735ec1"  # F1-3D archive source

README = """F1-3E review package — 2026-11-24

Batch: F1-3E regression and acceptance — the 48-item inventory, the frozen
EQUAL/FIXED baseline constants, warm-up isolation, and the remaining
momentum/guard test gaps.  Source: commit {commit}; see CHANGES_F1-3E.diff for
the diff since {previous}.

What to look at:
  docs/development/v24_evidence/F1-3.md       B01..B48 inventory, baselines, results
  tests/test_f1_regression.py                 B31..B39, B46, B47 + v2.4.0 constants
  tests/test_f1_momentum_engine_guard.py      guard/retention/runner ids (tagged)
  tests/test_f1_momentum_eval.py              evaluation and price rules (tagged)
  tests/test_f1_momentum_observations.py      observation rules (tagged)
  scripts/build_f1_3e_package.py              reproducible packaging

Verification (Python 3.10.9, Windows 10 25H2):
  tests.test_f1_regression                     11 tests OK
  unittest discover -s tests -t .              {suite}
  compileall                                   exit 0
  git diff --check                             exit 0

Limits: the EQUAL/FIXED constants were captured on v2.4.0 (d3bf1d7); they are
comparable only for windows that avoid the 2025-01-09 holiday correction.

Digest: read SHA256SUMS_F1-3E.txt from the commit immediately after this
archive's source commit. The copy at the source commit was written before the
final archive, so it can hold an earlier value.
"""


def main() -> int:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", f"{PREVIOUS}..HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=True).stdout
    blob = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    suite = os.environ.get("F1E_SUITE_LINE", "unittest discover: see F1-3.md §5")
    work = Path(tempfile.mkdtemp(prefix="f1-3e-pkg-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
            archive.extractall(work)
        with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as out:
            for path in sorted(work.rglob("*")):
                if path.is_file():
                    out.write(path, path.relative_to(work).as_posix())
            out.writestr("CHANGES_F1-3E.diff", diff.replace("\r\n", "\n"))
            out.writestr("README_F1-3E.txt",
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
    for required in ("docs/development/v24_evidence/F1-3.md",
                     "tests/test_f1_regression.py",
                     "CHANGES_F1-3E.diff",
                     "README_F1-3E.txt",
                     ".gitattributes",
                     "SHA256SUMS_F1-3C.txt",
                     "SHA256SUMS_F1-3D.txt"):
        print(f"present {required}: {required in names}")
    print(f"absent SHA256SUMS_F1-3E.txt: {'SHA256SUMS_F1-3E.txt' not in names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
