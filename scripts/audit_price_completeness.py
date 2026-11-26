# -*- coding: utf-8 -*-
"""Compare one vendor window of bars against one stored window (read-only).

Usage:
    python scripts/audit_price_completeness.py --ticker LLY --market US \
        --start 2024-11-18 --end 2025-11-18

The stored side is read from ``market_prices`` with a read-only connection;
the vendor side is fetched through the existing provider (network).  The script
prints the sessions the vendor has but the database lacks and never writes.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.data.price_provider import fetch_price_bars  # noqa: E402
from fa.utils.calendars import calendar_for  # noqa: E402

DEFAULT_DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stored vs vendor session audit.")
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--market", default="US")
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    parser.add_argument("--database", default=str(DEFAULT_DATABASE))
    return parser.parse_args(argv)


def stored_sessions(database: Path, ticker: str, market: str, start: date,
                    end: date) -> set[date]:
    uri = "file:" + database.resolve().as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    rows = conn.execute(
        "SELECT price_date FROM market_prices WHERE ticker = ? AND market = ?"
        " AND price_date BETWEEN ? AND ?",
        (ticker, market, start.isoformat(), end.isoformat()),
    ).fetchall()
    conn.close()
    return {date.fromisoformat(str(row[0])[:10]) for row in rows}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    fetch = fetch_price_bars(args.ticker, start, end)
    vendor = {bar.trading_date for bar in fetch.bars}
    stored = stored_sessions(Path(args.database), args.ticker, args.market, start, end)
    calendar = calendar_for(args.market, args.ticker)
    expected = {day for day in vendor | stored if calendar.is_trading_day(day)}
    missing = sorted(expected - stored)
    extra = sorted(stored - expected)
    print(f"ticker={args.ticker} market={args.market} window={start} .. {end}")
    print(f"vendor_symbol={fetch.symbol} vendor_error={fetch.error}")
    print(f"vendor_bars={len(vendor)} stored_rows={len(stored)} expected={len(expected)}")
    print(f"missing={len(missing)} first_missing={missing[0] if missing else None}"
          f" last_missing={missing[-1] if missing else None}")
    print(f"extra={len(extra)} first_extra={extra[0] if extra else None}")
    if missing:
        print("missing_days=" + ",".join(day.isoformat() for day in missing))
    if fetch.warnings:
        print("vendor_warnings=" + " | ".join(fetch.warnings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
