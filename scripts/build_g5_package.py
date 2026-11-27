"""Build the G5 review ZIP from ``git archive`` plus two companions.

The archive cannot contain its own digest, so the SHA-256 of the finished ZIP is
written to ``docs/development/review_records/SHA256SUMS_G5.txt`` in the repo.
"""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "dist" / "fund_analyzer_G5_review.zip"
PREVIOUS = "8792f82"
BATCH = "G5"
README_TEXT = """Fund Analyzer — G5 審查包
=========================

內容：以 `git archive` 由提交 {commit} 匯出的專案檔案，加上
`CHANGES_{batch}.diff`（相對 {previous} 的差異）與本說明。

本批範圍：
- fa/reporting/research_charts.py（純圖表資料層）
- fa/reporting/research_report.py（十段式 Markdown 報告）
- fa/application/research_reports.py（匯出委派）
- fa/gui/research_canvas.py（Tk Canvas 繪圖）
- fa/gui/experiment_window.py / validation_window.py / run_comparison_window.py
  三個新分頁與匯出按鈕
- tests/test_research_charts.py、tests/test_research_report.py、
  tests/test_gui_research_views.py
- docs/technical_specification/G/06_g5_visualization.md、
  docs/development/g_evidence/G5_visualization.md 與 G5 截圖
- scripts/g5_gui_demo.py

驗證：`Ran 1899 tests in 300.967s OK`（Python 3.10.9）、compileall 0、
`git diff --check` 0；正式資料庫未被寫入。

雜湊值不在壓縮檔內（避免自我參照）；SHA-256 記錄在
docs/development/review_records/SHA256SUMS_G5.txt。
"""


def _diff() -> bytes:
    result = subprocess.run(
        ["git", "diff", "--binary", f"{PREVIOUS}..HEAD"],
        cwd=ROOT, capture_output=True, check=True)
    return result.stdout


def _archive() -> dict[str, bytes]:
    result = subprocess.run(["git", "archive", "--format=tar", "HEAD"],
                            cwd=ROOT, capture_output=True, check=True)
    entries: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            entries[member.name] = handle.read()
    return entries


def _commit() -> str:
    result = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                            cwd=ROOT, capture_output=True, check=True, text=True)
    return result.stdout.strip()


def main() -> int:
    commit = _commit()
    entries = _archive()
    entries[f"CHANGES_{BATCH}.diff"] = _diff()
    entries[f"README_{BATCH}.txt"] = README_TEXT.format(
        commit=commit, batch=BATCH, previous=PREVIOUS).encode("utf-8")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])
    data = buffer.getvalue()
    TARGET.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    record = (ROOT / "docs" / "development" / "review_records"
              / f"SHA256SUMS_{BATCH}.txt")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f"{digest}  fund_analyzer_{BATCH}_review.zip\n",
                      encoding="utf-8", newline="")
    with zipfile.ZipFile(TARGET) as archive:
        bad = archive.testzip()
    print(f"entries={len(entries)} bytes={len(data)} "
          f"uncompressed={sum(len(v) for v in entries.values())}")
    print(f"testzip={bad} sha256={digest} commit={commit}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
