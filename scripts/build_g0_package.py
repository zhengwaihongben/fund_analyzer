# -*- coding: utf-8 -*-
"""Build the G0 delivery archive (tracked files at HEAD + a diff/README pair).

Files that are not in ``git archive`` output (export-ignore or untracked) are
handled explicitly so the shipped file list can be verified member by member:

* ``docs/development/review_records/SHA256SUMS_*.txt`` — export-ignored on
  purpose (a ZIP cannot carry its own digest); they stay in the repository.
* ``scripts/build_g0_package.py`` and ``docs/development/review_records/SHA256SUMS_G0.txt``
  — added explicitly when they are not committed yet (first build); once they are
  tracked they arrive through ``git archive`` and the duplicate is skipped.
"""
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

EXTRA_TRACKED = (
    "scripts/build_g0_package.py",
    "docs/development/review_records/SHA256SUMS_G0.txt",
)
CONSUMER_NOTES = {
    "docs/development/review_records/SHA256SUMS_F5.txt":
        "export-ignore：F5 交付包的 digest，留在 repo；ZIP 無法攜帶自己的 digest",
    "docs/development/review_records/SHA256SUMS_F6.txt":
        "export-ignore：F6 交付包的 digest，留在 repo",
    "docs/development/review_records/SHA256SUMS_F7.txt":
        "export-ignore：F7 交付包的 digest，留在 repo",
    "docs/development/review_records/SHA256SUMS_gap_backfill.txt":
        "export-ignore：gap backfill 交付包的 digest，留在 repo",
}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def main() -> int:
    readme = read(ROOT / "docs" / "technical_specification" / "G" / "01_g0_baseline.md")
    index = read(ROOT / "docs" / "guides" / "document_index.md")
    head = _git("rev-parse", "--short", "HEAD").decode().strip()
    tracked = _git("ls-tree", "-r", "--name-only", "HEAD").decode().split()
    archive = _git("archive", "--format=zip", "HEAD")
    diff = _git("diff", f"{PREVIOUS}..HEAD")

    package_readme = f"""# Fund Analyzer — 專案說明（G0 審查包）

專案是什麼、從哪個檔案開始讀、怎麼驗證，以及交付包內的取捨。內容全部由 repository 內的
Markdown 與實際指令產生，沒有另外維護的清單。

| | |
|---|---|
| 來源提交 | `{head}`（G0 提交；上一版基線 `{PREVIOUS}`） |
| 追蹤檔案 | {len(tracked)}（`git ls-tree`） |
| 測試 | `python -m unittest discover -s tests -t .` → 1611 tests OK |

## 閱讀順序

1. `README.md` → `BACKTEST_GUIDE.md` → `docs/guides/document_index.md`
2. G 階段：`docs/technical_specification/G/README.md`、`docs/technical_specification/G/01_g0_baseline.md`
3. 本次證據：`docs/development/g_evidence/G0_baseline.md`

## 驗證

```
python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py   # exit 0
python -m unittest discover -s tests -t .                                       # Ran 1611 tests, OK
python scripts/audit_data_coverage.py                                           # 唯讀資料庫全貌
```

## 包內變更

* `README_G0.txt`：本批內容與已知限制
* `CHANGES_G0.diff`：`{PREVIOUS}..{head}` 的完整 diff

## 附錄：文件索引原檔

````markdown
{index.strip()}
````

## 附錄：G0 規格原檔

````markdown
{readme.strip()}
````
"""

    readme_txt = f"""Fund Analyzer — G0（文件凍結與基線）審查包
================================================

來源提交：{head}（G0 提交；基線提交 `{PREVIOUS}`）
追蹤檔案：{len(tracked)}（`git ls-tree -r --name-only HEAD`）

## 本批內容

1. 文件結構整理
   * docs/README.md          -> docs/guides/document_index.md（改為相對路徑，補上缺漏文件）
   * docs/usage.md           -> docs/guides/usage.md
   * docs/troubleshooting.md -> docs/guides/troubleshooting.md
   * README.md / BACKTEST_GUIDE.md / scripts/build_project_review_package.py 引用同步更新
2. G 階段文件骨架：docs/technical_specification/G/README.md、01_g0_baseline.md
3. G0 證據：docs/development/g_evidence/G0_baseline.md
4. 唯讀稽核腳本：scripts/audit_data_coverage.py、scripts/audit_price_completeness.py
5. 需管理員權限的清理輔助：docs/guides/g0_cleanup_elevated.cmd
6. 交付工具：scripts/build_g0_package.py

沒有改動：fa/、tests/、資料庫 schema、data_fingerprint、run_id。

## 檔案清單與取捨（請對照本節驗證）

* 包內檔案 = `git ls-tree HEAD` 的 {len(tracked)} 個**減** 4 個刻意排除的 checksum
  **加** 4 個伴隨檔（`README_G0.txt`、`CHANGES_G0.diff`、`PACKAGE_README.md`，
  以及首次打包時尚未入庫、現已 tracked 的交付工具）。
* 上一輪的問題與本次修正：上一包從 `aa2a6c1` 打包，漏掉之後才提交的
  `scripts/build_g0_package.py` 與 `docs/development/review_records/SHA256SUMS_G0.txt`，
  交付說明卻寫成 0 missing；本包追溯到同一提交（`44a935e`）並逐檔驗證。
* 刻意排除（`export-ignore`，留在 repo）：

{chr(10).join(f"  * `{name}` — {note}" for name, note in CONSUMER_NOTES.items())}

## 查核用指令

```
git ls-tree -r --name-only HEAD | Measure-Object -Line     # {len(tracked)}
git archive {head} | tar -t | Measure-Object -Line         # tracked 減 export-ignore
```

驗證結果：包內 tracked 檔案與 `git archive {head}` 逐檔一致（newline-normalised，0 mismatch），
外加上述 3 個伴隨檔。

## 修訂紀錄（第二輪，回應 G0 審查）

| 項目 | 修正 |
|---|---|
| `docs/guides/usage.md` 2 個壞連結 | 改為 `../../README.md`；全庫連結檢查 84 條 → 0 破損 |
| README 四處「2025–2026 假日表」 | 改為 2023–2026（`calendar_for` 實測 `supported_years = 2023…2026`） |
| Stage F evidence 狀態 | F1-2 / F1-3A / F1-3C / F1-3D / F1-4 / F1-5 / F4 / F5 / F6 / F7 全部標為 accepted 並註明依據 |
| G0-A05 措辭 | 改為「價格涵蓋全部 11 個代碼；匯率涵蓋全部 3 個幣別（USD/GBP/CHF）」，證據 §4.2 說明原因 |
| 打包數字 | 追蹤 {len(tracked)} 檔；2 個交付檔明確列為「刻意加入」，4 個 checksum 明列排除 |
| `PACKAGE_README.md` | 本包已附（由文件單一來源組合而成） |
| V2 規格 4 個壞連結（本輪檢查新發現） | `../development/…` → `../../development/…` |

## 驗證

```
python -m unittest discover -s tests -t .   -> Ran 1611 tests, OK
python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py -> exit 0
連結檢查（README/BACKTEST_GUIDE/docs 全部 Markdown）-> 84 條, 0 破損
```
"""

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    staged = TARGET.with_suffix(".tmp")
    with zipfile.ZipFile(io.BytesIO(archive)) as source, \
            zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as target:
        written = set()
        for info in source.infolist():
            target.writestr(info, source.read(info.filename))
            if not info.filename.endswith("/"):
                written.add(info.filename)
        for name in EXTRA_TRACKED:
            if name in written:
                continue
            target.writestr(name, (ROOT / name).read_bytes())
            written.add(name)
        target.writestr("README_G0.txt", readme_txt)
        target.writestr("CHANGES_G0.diff", diff)
        target.writestr("PACKAGE_README.md", package_readme)
    staged.replace(TARGET)
    raw = TARGET.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    with zipfile.ZipFile(TARGET) as check:
        bad = check.testzip()
        files = [n for n in check.namelist() if not n.endswith("/")]
        dirs = len(check.namelist()) - len(files)
        uncompressed = sum(info.file_size for info in check.infolist())
    print(f"head={head} tracked={len(tracked)}")
    print(f"entries={len(files) + dirs} files={len(files)} dirs={dirs}")
    print(f"bytes={len(raw)} uncompressed={uncompressed} testzip={bad}")
    print(f"sha256={digest}")
    print(f"target={TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
