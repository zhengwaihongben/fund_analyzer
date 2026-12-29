# -*- coding: utf-8 -*-
"""Build a self-describing archive of the project for an outside review.

The archive is the tracked tree of the current commit, verbatim, plus two
generated companions and a copy of the production SQLite database (read
straight from the database, no temporary copy left behind):

* ``PACKAGE_README.md`` — one-page orientation: what the project is, how the
  tree is laid out, what each evidence document covers, how to run the tests.
* ``MANIFEST_SHA256.txt`` — SHA-256, byte size and path of every file packed.
* ``data/database/fund_analyzer.db`` — the live database (git-ignored) so the
  reviewer can inspect schema 7 and the stored runs without regenerating them.

Nothing is modified in the workspace: the script only reads, and writes the
ZIP plus ``MANIFEST_SHA256.txt`` beside it.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "dist" / "fund_analyzer_review_20261127.zip"
MANIFEST = ROOT / "dist" / "MANIFEST_SHA256.txt"
DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"
PACKAGE_README = "PACKAGE_README.md"


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "HEAD"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def _blob(name: str) -> bytes:
    return subprocess.run(
        ["git", "show", f"HEAD:{name}"], cwd=ROOT, capture_output=True, check=True,
    ).stdout


def _head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _database_facts() -> dict:
    uri = f"file:{DATABASE.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        counts = {}
        for table in tables:
            counts[table] = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        prices = conn.execute(
            "SELECT MIN(price_date), MAX(price_date), COUNT(*) FROM market_prices"
        ).fetchone()
        fx = conn.execute(
            "SELECT MIN(rate_date), MAX(rate_date), COUNT(*) FROM fx_rates"
        ).fetchone()
        nav = conn.execute("SELECT MIN(nav_date), MAX(nav_date) FROM official_nav").fetchone()
    finally:
        conn.close()
    return {
        "version": version,
        "tables": len(tables),
        "counts": counts,
        "prices": prices,
        "fx": fx,
        "nav": nav,
    }


def _readme(head: str, facts: dict, entries: int, size: int) -> str:
    counts = facts["counts"]
    price_first, price_last, price_rows = facts["prices"]
    fx_first, fx_last, fx_rows = facts["fx"]
    lines = [
        "# fund_analyzer — review package (2026-11-27)",
        "",
        f"Source commit `{head}`, {entries} files, {size} bytes.",
        "",
        "`MANIFEST_SHA256.txt` 對本包內每一個檔案（含 `MANIFEST_SHA256.txt` 自己）"
        "給出 SHA-256 與大小；ZIP 本身的雜湊無法寫進包內（檔案不能包含自己的雜湊），"
        "以交付訊息提供的值為準。",
        "",
        "## What this project is",
        "",
        "基金分析工具：QDII 基金淨值估算（PIT 持倉、多幣別、匯率）、單檔基金分析"
        "（風險指標、綜合報告），以及以 SQLite 保存資料的**回測引擎**"
        "（PIT 價格、成本模型、績效指標、資料品質、策略管理、回測比較）。"
        "入口：`fund_analyzer.py`（CLI）、`fund_analyzer_gui.py`（Tkinter GUI）。",
        "",
        "## How to read the tree",
        "",
        "| 路徑 | 內容 |",
        "| --- | --- |",
        "| `README.md` / `README.zh-TW.md` | 產品簡短概覽：五個模組、介面、資料新鮮度 |",
        "| `README_DETAILED.md` / `README_DETAILED.zh-TW.md` | 完整參考：功能、架構、GUI、資料基礎設施 |",
        "| `BACKTEST_GUIDE.md` | 回測使用手冊：參數意義、資料需求、常見錯誤 |",
        "| `docs/guides/document_index.md` | **文件索引**：規格、開發紀錄、審查證據的入口 |",
        "| `docs/technical_specification/V2/00…12*.md` | 技術規格（資料模型、儲存、回測引擎、GUI 整合…） |",
        "| `docs/development/*.md` | 開發與審查紀錄（V2.2.3 基線稽核、roadmap、資料覆蓋修正、補齊流程） |",
        "| `docs/development/v24_evidence/` | 每批次（V2.4 Stage A–E、F1–F7）的驗收證據與截圖 |",
        "| `docs/development/review_records/` | 各批次交付封裝的 checksum、README、diff |",
        "| `docs/guides/usage.md`、`docs/guides/troubleshooting.md` | 操作與疑難排解 |",
        "| `fa/` | 應用程式碼（`application/` 服務層、`backtesting/` 引擎、`data/` 資料層、`gui/`、`reporting/`、`models/`） |",
        "| `tests/` | `unittest` 測試套件（1611 tests）與 `fixtures/` |",
        "| `scripts/` | 封裝、驗收、稽核、資料補齊腳本 |",
        "| `config/` | 策略／執行設定範例 |",
        "| `data/database/fund_analyzer.db` | production SQLite（schema 見下） |",
        "",
        "## Database snapshot",
        "",
        f"`data/database/fund_analyzer.db`，schema version **{facts['version']}**，"
        f"{facts['tables']} 張表。",
        "",
        f"* `market_prices`：{price_rows} 列，{price_first} → {price_last}",
        f"* `fx_rates`：{fx_rows} 列，{fx_first} → {fx_last}",
        f"* `official_nav`：{counts.get('official_nav', 0)} 列，"
        f"{facts['nav'][0] or '—'} → {facts['nav'][1] or '—'}",
        f"* `strategy_backtest_runs`：{counts.get('strategy_backtest_runs', 0)} 筆、"
        f"`strategy_backtest_quality`：{counts.get('strategy_backtest_quality', 0)} 筆、"
        f"`strategy_definitions`：{counts.get('strategy_definitions', 0)} 筆",
        f"* `estimation_runs`：{counts.get('estimation_runs', 0)} 筆、"
        f"`holdings_snapshots`：{counts.get('holdings_snapshots', 0)} 筆",
        "",
        "這份快照對應的資料覆蓋並不完整（價格約兩年、匯率只有近數週），"
        "這是專案正在處理的問題，已在 `docs/development/backtest_data_coverage_fixes.md`"
        "與 `docs/development/backtest_auto_backfill.md` 中記錄。",
        "",
        "## How to verify",
        "",
        "Python 3.10（測試以此版本驗證；3.13 亦可，但 GUI 測試需 3.10）：",
        "",
        "```bash",
        "pip install -r requirements.txt",
        "python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py",
        "python -m unittest discover -s tests -t .      # 1611 tests, ~5 分鐘",
        "```",
        "",
        "GUI：`python fund_analyzer_gui.py`（或 `launch.vbs`）。CLI："
        "`python fund_analyzer.py <基金代碼> --start-date 2025-01-01`。",
        "",
        "## Integrity",
        "",
        "`MANIFEST_SHA256.txt` 列出每個檔案的 SHA-256、大小與路徑；"
        "`.git` 不在包內，因此以 manifest 取代 commit 歷史作為驗證依據。",
        "",
    ]
    return "\r\n".join(lines)


def main() -> int:
    head = _head()
    tracked = _tracked()
    facts = _database_facts()

    if PACKAGE_README in tracked:
        raise SystemExit(f"{PACKAGE_README} 已在版控中，拒絕覆蓋")
    entries: list[tuple[str, bytes]] = [(name, _blob(name)) for name in tracked]
    db_bytes = DATABASE.read_bytes()
    entries.append(("data/database/fund_analyzer.db", db_bytes))

    def _write(items: dict[str, bytes]) -> int:
        target_tmp = TARGET.with_suffix(".tmp")
        with zipfile.ZipFile(target_tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for name in sorted(items):
                zf.writestr(name, items[name])
        target_tmp.replace(TARGET)
        return len(TARGET.read_bytes())

    staged: dict[str, bytes] = dict(entries)
    staged[PACKAGE_README] = b""
    staged["MANIFEST_SHA256.txt"] = b""
    # The manifest lists every member including itself. Its own row is filled
    # after the archive exists, holding the same width as the placeholder so the
    # member length never moves. The README states no digest (a file cannot hold
    # its own), so one settle loop on the README size is enough.
    for _ in range(12):
        body_len = sum(len(data) for data in staged.values())
        readme = _readme(head, facts, len(staged), body_len).encode("utf-8")
        if readme == staged[PACKAGE_README]:
            break
        staged[PACKAGE_README] = readme
    else:
        raise SystemExit("README 大小在 12 輪內沒有收斂")
    body_len = sum(len(data) for data in staged.values())
    placeholder = "0" * 64
    rows = [
        f"{placeholder}  {len(data)}  {name}" for name, data in sorted(staged.items())
    ]
    staged["MANIFEST_SHA256.txt"] = ("\r\n".join(rows) + "\r\n").encode("utf-8")
    _write(staged)
    rows = [
        f"{hashlib.sha256(data).hexdigest()}  {len(data)}  {name}"
        for name, data in sorted(staged.items())
    ]
    manifest_bytes = ("\r\n".join(rows) + "\r\n").encode("utf-8")
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    print(f"manifest_sha256={manifest_digest}")
    # The placeholder and the real rows differ only in their first 64 bytes, so
    # the archive is rewritten member-by-member with the same lengths.
    patched = TARGET.with_suffix(".patched")
    with zipfile.ZipFile(TARGET) as src, zipfile.ZipFile(patched, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "MANIFEST_SHA256.txt":
                data = manifest_bytes
            dst.writestr(info, data)
    patched.replace(TARGET)
    MANIFEST.write_text(
        "\r\n".join([
            f"manifest_sha256 {manifest_digest}  MANIFEST_SHA256.txt",
            f"source_commit {head}",
            f"entries {len(staged)}",
            f"uncompressed {body_len}",
        ]) + "\r\n",
        encoding="utf-8", newline="",
    )
    with zipfile.ZipFile(TARGET) as zf:
        bad = zf.testzip()
        names = {info.filename for info in zf.infolist() if not info.is_dir()}
    raw = TARGET.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    missing = [name for name in tracked if name not in names]
    print(f"target={TARGET}")
    print(f"commit={head}")
    print(f"tracked={len(tracked)} entries={len(staged)} testzip={bad}")
    print(f"bytes={len(raw)} uncompressed={body_len}")
    print(f"sha256={digest}")
    print(f"missing_tracked={len(missing)} {missing[:5]}")
    print(f"extras={sorted(names - set(tracked))}")
    print(f"database={len(db_bytes)} B schema={facts['version']} tables={facts['tables']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
