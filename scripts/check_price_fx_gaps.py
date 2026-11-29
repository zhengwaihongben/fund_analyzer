# -*- coding: utf-8 -*-
"""Check missing price/FX sessions in the database (QDII-D2 D2-12).

The database is opened read-only.  ``GAPS: OK`` means no error-severity
findings; warnings alone keep exit code 0 unless ``--fail-on-warning`` is set.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.data.coverage import (  # noqa: E402
    CoverageRow, CoverageWindow, detect_gaps, sessions_between,
)
from fa.utils.calendars import calendar_for  # noqa: E402

DEFAULT_DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn: sqlite3.Connection, scope: str, start: date, end: date) -> list[CoverageRow]:
    if scope == "price":
        sql = ("SELECT ticker AS key_name, market, price_date AS day FROM market_prices "
               "WHERE price_date BETWEEN ? AND ? ORDER BY ticker, price_date")
    else:
        sql = ("SELECT currency AS key_name, 'US' AS market, rate_date AS day FROM fx_rates "
               "WHERE rate_date BETWEEN ? AND ? ORDER BY currency, rate_date")
    buckets: dict[tuple[str, str], list[date]] = {}
    for row in conn.execute(sql, (start.isoformat(), end.isoformat())):
        day = date.fromisoformat(str(row["day"])[:10])
        buckets.setdefault((str(row["key_name"]), str(row["market"] or "")), []).append(day)
    calendar = calendar_for()
    expected = sessions_between(calendar, start, end)
    rows: list[CoverageRow] = []
    for (key, market), days in sorted(buckets.items()):
        stored = set(days)
        missing = tuple(day for day in expected if day not in stored)
        rows.append(CoverageRow(
            scope=scope, key=key, market=market, currency="",
            rows=len(days), first_date=min(days), last_date=max(days),
            expected_sessions=len(expected), covered_sessions=len(stored),
            coverage=(len(stored) / len(expected)) if expected else None,
            pit_visible_rows=len(stored), unknown_rows=0,
            last_available_at=None, status="good", missing_dates=missing,
            duplicate_rows=len(days) - len(stored), stale_sessions=0))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="價格/匯率缺口檢查（只讀 DB）")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--scope", choices=("price", "fx", "both"), default="both")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fail-on-warning", action="store_true")
    args = parser.parse_args(argv)

    if not args.database.exists():
        print(f"錯誤：資料庫不存在：{args.database}", file=sys.stderr)
        return 2
    try:
        start = date.fromisoformat(args.start) if args.start else None
        end = date.fromisoformat(args.end) if args.end else None
    except ValueError:
        print("錯誤：--start/--end 需為 YYYY-MM-DD", file=sys.stderr)
        return 2

    conn = _connect(args.database)
    try:
        if start is None or end is None:
            low, high = conn.execute(
                "SELECT MIN(price_date), MAX(price_date) FROM market_prices").fetchone()
            start = start or (date.fromisoformat(str(low)[:10]) if low else date.today())
            end = end or (date.fromisoformat(str(high)[:10]) if high else date.today())
        window = CoverageWindow(start=start, end=end, as_of=max(end, date.today()))
        rows: list[CoverageRow] = []
        if args.scope in ("price", "both"):
            rows += _rows(conn, "price", start, end)
        if args.scope in ("fx", "both"):
            rows += _rows(conn, "fx", start, end)
        gaps = detect_gaps(rows, window=window, calendar_for=calendar_for)
        out: list[dict[str, Any]] = [
            {"scope": gap.scope, "key": gap.key, "kind": gap.kind,
             "severity": gap.severity, "missing_sessions": gap.missing_sessions,
             "first": gap.start.isoformat() if gap.start else None,
             "last": gap.end.isoformat() if gap.end else None}
            for gap in gaps]
    finally:
        conn.close()

    errors = [row for row in out if row["severity"] == "error"]
    warnings = [row for row in out if row["severity"] == "warning"]
    if args.json:
        print(json.dumps({"window": {"start": start.isoformat(), "end": end.isoformat()},
                          "issues": out, "errors": len(errors),
                          "warnings": len(warnings)},
                         ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for row in out:
            print(f"{row['severity']:7} {row['scope']:5} {row['key']:10} {row['kind']:18} "
                  f"missing={row['missing_sessions']} {row['first']}…{row['last']}")
    failed = bool(errors) or (args.fail_on_warning and bool(warnings))
    stream = sys.stderr if args.json else sys.stdout
    print(f"GAPS: {len(out)} ISSUE(S)" if failed else "GAPS: OK",
          file=stream)
    if errors:
        return 1
    if args.fail_on_warning and warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
