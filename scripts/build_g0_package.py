# -*- coding: utf-8 -*-
"""Build the G0 delivery archive (tracked files at HEAD + a diff/README pair)."""
from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "dist" / "fund_analyzer_G0_review.zip"
PREVIOUS = "5d10b92"

README = """Fund Analyzer — G0（文件凍結與基線）審查包
================================================

來源：git archive HEAD（G0 提交），加上本說明與 CHANGES_G0.diff。
基線提交（前一版）：{previous}

本批內容
--------
1. 文件結構整理
   * docs/README.md          -> docs/guides/document_index.md（改為相對路徑、補上缺漏文件）
   * docs/usage.md           -> docs/guides/usage.md
   * docs/troubleshooting.md -> docs/guides/troubleshooting.md
   * README.md / BACKTEST_GUIDE.md / scripts/build_project_review_package.py 的引用同步更新
2. G 階段文件骨架
   * docs/technical_specification/G/README.md（批次表、推進規則）
   * docs/technical_specification/G/01_g0_baseline.md（G0 規格與驗收標準 G0-A01…A06）
3. G0 證據
   * docs/development/g_evidence/G0_baseline.md（環境、1611 tests、資料基線、缺口實驗）
4. 唯讀稽核腳本
   * scripts/audit_data_coverage.py（資料庫全貌；mode=ro）
   * scripts/audit_price_completeness.py（廠商日線 vs 已存交易日；不寫資料庫）
5. 需要管理員權限的清理輔助
   * docs/guides/g0_cleanup_elevated.cmd（_tmp/_pytmp/.pytest_cache/pytest-cache-files-* 的 ACL 修復＋刪除）

沒有改動：fa/、tests/、資料庫 schema、data_fingerprint、run_id。

驗證
----
python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py   -> exit 0
python -m unittest discover -s tests -t .                                        -> 1611 tests OK
"""


def _git(*args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True)
    return result.stdout


def main() -> int:
    head = _git("rev-parse", "--short", "HEAD").decode().strip()
    tracked = _git("ls-tree", "-r", "--name-only", "HEAD").decode().split()
    archive = _git("archive", "--format=zip", "HEAD")
    diff = _git("diff", f"{PREVIOUS}..HEAD")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    staged = TARGET.with_suffix(".tmp")
    with zipfile.ZipFile(io.BytesIO(archive)) as source, \
            zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info, source.read(info.filename))
        target.writestr("README_G0.txt", README.format(previous=PREVIOUS))
        target.writestr("CHANGES_G0.diff", diff)
    staged.replace(TARGET)
    raw = TARGET.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    with zipfile.ZipFile(TARGET) as check:
        bad = check.testzip()
        entries = len(check.infolist())
        uncompressed = sum(info.file_size for info in check.infolist())
    print(f"head={head} tracked={len(tracked)} entries={entries}")
    print(f"bytes={len(raw)} uncompressed={uncompressed} testzip={bad}")
    print(f"sha256={digest}")
    print(f"target={TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
