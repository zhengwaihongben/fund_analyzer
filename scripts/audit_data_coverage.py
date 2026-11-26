# -*- coding: utf-8 -*-
"""Read-only data-coverage audit (G0-3).

Prints a machine-readable summary of the working database: table counts, the
date range of every price ticker, every FX pair and the benchmarks, the PIT
metadata completeness, the research tables and the integrity check.  The
database is opened with ``mode=ro``; nothing is written.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"

TABLE_GROUPS = {
    "market": ("market_prices", "price_revisions", "fx_rates", "fx_revisions", "official_nav"),
    "research": (
        "strategy_backtest_runs",
        "strategy_backtest_metrics",
        "strategy_backtest_trades",
        "strategy_backtest_equity",
        "strategy_backtest_rebalances",
        "strategy_backtest_orders",
        "strategy_backtest_quality",
        "strategy_definitions",
    ),
    "estimation": ("estimation_runs", "estimation_inputs", "estimation_results"),
    "holdings": ("funds", "assets", "holdings_snapshots", "holdings"),
}


def main() -> int:
    raw = DATABASE.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    conn = sqlite3.connect(f"file:{DATABASE.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    print(f"database={DATABASE}")
    print(f"bytes={len(raw)} sha256={digest}")
    print(f"integrity={conn.execute('PRAGMA integrity_check').fetchone()[0]}")
    version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    tables = sorted(r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"))
    print(f"schema_version={version} tables={len(tables)}")
    for group, names in TABLE_GROUPS.items():
        counts = {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                  for name in names if name in tables}
        print(f"counts[{group}]={json.dumps(counts, sort_keys=True)}")
    prices = [dict(r) for r in conn.execute(
        "SELECT ticker, market, currency, COUNT(*) AS rows,"
        " MIN(price_date) AS first, MAX(price_date) AS last,"
        " SUM(CASE WHEN available_at IS NULL OR available_at = '' THEN 1 ELSE 0 END) AS no_available,"
        " SUM(CASE WHEN availability_source = 'unknown' THEN 1 ELSE 0 END) AS unknown_source"
        " FROM market_prices GROUP BY ticker, market, currency ORDER BY ticker")]
    print("market_prices=" + json.dumps(prices, ensure_ascii=False))
    fx = [dict(r) for r in conn.execute(
        "SELECT currency, base_currency, COUNT(*) AS rows, MIN(rate_date) AS first,"
        " MAX(rate_date) AS last,"
        " SUM(CASE WHEN available_at IS NULL OR available_at = '' THEN 1 ELSE 0 END) AS no_available,"
        " SUM(CASE WHEN availability_source = 'unknown' THEN 1 ELSE 0 END) AS unknown_source"
        " FROM fx_rates GROUP BY currency, base_currency ORDER BY currency")]
    print("fx_rates=" + json.dumps(fx, ensure_ascii=False))
    nav = [dict(r) for r in conn.execute(
        "SELECT fund_code, COUNT(*) AS rows, MIN(nav_date) AS first, MAX(nav_date) AS last"
        " FROM official_nav GROUP BY fund_code ORDER BY fund_code")]
    print("official_nav=" + json.dumps(nav, ensure_ascii=False))
    runs = [dict(r) for r in conn.execute(
        "SELECT model_version, look_ahead_status, COUNT(*) AS runs FROM strategy_backtest_runs"
        " GROUP BY model_version, look_ahead_status")]
    print("runs=" + json.dumps(runs, ensure_ascii=False))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
