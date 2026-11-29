# -*- coding: utf-8 -*-
"""List vendor/stored price conflicts for one ticker (QDII-D2 D2-09).

The database is opened read-only; the vendor side is a single Yahoo download.
Only disagreements beyond ``PRICE_REVISION_TOLERANCE`` are printed.  A missing
database is a usage error (exit 2); everything else exits 0 so the report can
be read by a human or a test without treating conflicts as a crash.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.config import PRICE_REVISION_TOLERANCE  # noqa: E402
from fa.data.price_provider import fetch_price_bars  # noqa: E402
from fa.data.quality_checks import detect_price_conflicts  # noqa: E402


def _parse_day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def stored_closes(path: Path, ticker: str, start: date, end: date) -> dict:
    """Read stored closes through a read-only connection."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT price_date, close FROM market_prices "
            "WHERE ticker = ? AND price_type IN ('close', 'adj_close') "
            "AND price_date BETWEEN ? AND ?",
            (ticker, start.isoformat(), end.isoformat())).fetchall()
    finally:
        conn.close()
    out: dict[tuple[str, date], float] = {}
    for price_date, close in rows:
        if close is None:
            continue
        out[(ticker, date.fromisoformat(str(price_date)[:10]))] = float(close)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="價格衝突稽核（只讀 DB）")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--market", default="")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--tolerance", type=float, default=PRICE_REVISION_TOLERANCE)
    args = parser.parse_args(argv)

    if not args.database.exists():
        print(f"錯誤：資料庫不存在：{args.database}", file=sys.stderr)
        return 2
    start, end = _parse_day(args.start), _parse_day(args.end)
    if start is None or end is None or start > end:
        print("錯誤：--start/--end 需為 YYYY-MM-DD 且 start <= end", file=sys.stderr)
        return 2
    try:
        stored = stored_closes(args.database, args.ticker, start, end)
        fetch = fetch_price_bars(args.ticker, start, end)
    except Exception as exc:  # noqa: BLE001 - 稽核不得因單次失敗炸掉
        print(f"錯誤：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    vendor = {}
    for bar in fetch.bars:
        vendor[(args.ticker, bar.trading_date)] = float(bar.close)
    conflicts = detect_price_conflicts(stored, vendor, tolerance=args.tolerance)
    if args.json:
        print(json.dumps(
            {"ticker": args.ticker, "stored": len(stored), "vendor": len(vendor),
             "tolerance": args.tolerance,
             "conflicts": [
                 {"key": row.key, "day": row.day.isoformat(), "stored": row.stored,
                  "vendor": row.vendor, "delta": row.delta,
                  "tolerance": row.tolerance}
                 for row in conflicts]},
            ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if fetch.error:
            print(f"vendor 錯誤：{fetch.error}")
        print(f"{args.ticker}: stored={len(stored)} vendor={len(vendor)} "
              f"tolerance={args.tolerance} conflicts={len(conflicts)}")
        for row in conflicts:
            print(f"  {row.key} {row.day} stored={row.stored} vendor={row.vendor} "
                  f"delta={row.delta:+.6g}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
