# -*- coding: utf-8 -*-
"""F1-1 PIT root-cause audit (read-only).

Checks the production database for LLY price coverage and answers, at the
decision instant quoted in the error
``LLY: 在 2024-01-03T16:30:00-05:00 沒有可見的 PIT 價格``:

1. does the database hold LLY rows at all,
2. what date range do they cover,
3. what does ``prices_as_of()`` return at that instant,
4. did the row count or availability metadata explain it.

Nothing is written; the database is opened with ``mode=ro``.
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DB = ROOT / "data" / "database" / "fund_analyzer.db"
INSTANT = datetime(2024, 1, 3, 16, 30, tzinfo=timezone(timedelta(hours=-5)))


def ro() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def one(conn: sqlite3.Connection, sql: str, params=()):
    return conn.execute(sql, params).fetchone()


def main() -> int:
    if not DB.exists():
        print(f"database missing: {DB}")
        return 1
    print(f"db={DB} size={DB.stat().st_size}")
    with ro() as conn:
        total = one(conn, "SELECT COUNT(*) AS n FROM market_prices")["n"]
        span = one(conn, "SELECT MIN(price_date) AS lo, MAX(price_date) AS hi FROM market_prices")
        print(f"market_prices: rows={total} date_range={span['lo']}..{span['hi']}")

        lly = one(
            conn,
            "SELECT COUNT(*) AS n, MIN(price_date) AS lo, MAX(price_date) AS hi "
            "FROM market_prices WHERE ticker = 'LLY'",
        )
        print(f"LLY rows={lly['n']} date_range={lly['lo']}..{lly['hi']}")

        types = conn.execute(
            "SELECT price_type, COUNT(*) AS n, MIN(price_date) AS lo, MAX(price_date) AS hi "
            "FROM market_prices WHERE ticker = 'LLY' GROUP BY price_type"
        ).fetchall()
        for row in types:
            print(f"LLY price_type={row['price_type']} rows={row['n']} range={row['lo']}..{row['hi']}")

        availability = one(
            conn,
            "SELECT SUM(CASE WHEN available_at IS NULL THEN 1 ELSE 0 END) AS nulls, "
            "       COUNT(*) AS total, MIN(available_at) AS first_avail "
            "FROM market_prices WHERE ticker = 'LLY'",
        )
        print(
            "LLY availability: total={total} null={nulls} first_available_at={first_avail}".format(
                total=availability["total"], nulls=availability["nulls"],
                first_avail=availability["first_avail"],
            )
        )

        before = one(
            conn,
            "SELECT COUNT(*) AS n FROM market_prices WHERE ticker = 'LLY' AND price_date <= '2024-01-03'",
        )
        print(f"LLY rows with price_date <= 2024-01-03: {before['n']}")

        revisions = one(conn, "SELECT COUNT(*) AS n FROM price_revisions WHERE ticker = 'LLY'")
        print(f"LLY revisions rows: {revisions['n']}")

        earliest = conn.execute(
            "SELECT ticker, MIN(price_date) AS lo FROM market_prices GROUP BY ticker ORDER BY lo"
        ).fetchall()
        print("per-ticker first price_date:")
        for row in earliest:
            print(f"  {row['ticker']:<8} {row['lo']}")

    # Repository-level PIT query at the quoted instant.
    from fa.data.database.connection import connect
    from fa.data.database.repository import Repository

    repo = Repository(str(DB))
    try:
        for label, moment in (
            ("instant", INSTANT),
            ("instant-1us", INSTANT - timedelta(microseconds=1)),
            ("2024-01-04 close", datetime(2024, 1, 4, 16, 30, tzinfo=timezone(timedelta(hours=-5)))),
        ):
            series = repo.prices_as_of("LLY", moment)
            print(f"prices_as_of(LLY, {label}={moment.isoformat()}) -> {len(series.points)} points")
            if series.points:
                print("  first:", series.points[0].price_date, "last:", series.points[-1].price_date)
        full = repo.load_prices("LLY")
        print(f"load_prices(LLY) (non-PIT) -> {len(full.points)} points")
        if full.points:
            print("  full range:", full.points[0].price_date, "..", full.points[-1].price_date)
    finally:
        repo.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
