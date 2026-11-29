# -*- coding: utf-8 -*-
"""Read-only data-quality audit for the QDII database (QDII-D2 D2-11).

Sections: meta, counts, coverage, gaps, freshness, revisions, inputs,
provider health (offline) and optional vendor conflicts.  The database is
always opened with ``mode=ro``; there is no apply/write mode in this tool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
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
from fa.data.provider_health import provider_health  # noqa: E402
from fa.data.quality_checks import STALE_UNKNOWN, series_freshness  # noqa: E402
from fa.utils.calendars import calendar_for, get_calendar  # noqa: E402

DEFAULT_DATABASE = ROOT / "data" / "database" / "fund_analyzer.db"
RAW_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
RAW_HASH_INVALID = "raw_hash_invalid"
RAW_MISSING = "raw_missing"
RAW_ABSENT = "raw_absent"
RAW_ERROR_CODES = frozenset({RAW_HASH_INVALID, RAW_MISSING})
ORPHAN_REVISION = "orphan-revision-no-assets"
HEAD_MISSING = "head-revision-missing"
COUNT_TABLES = (
    "funds", "assets", "holdings_snapshots", "holdings_snapshot_revisions",
    "holdings", "market_prices", "fx_rates", "official_nav", "data_update_runs",
)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    for table in COUNT_TABLES:
        try:
            out[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        except sqlite3.Error:
            out[table] = -1
    return out


def _meta(conn: sqlite3.Connection, path: Path) -> dict[str, Any]:
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    foreign = [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")]
    try:
        version = int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0])
    except sqlite3.Error:
        version = 0
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "schema_version": version,
        "integrity": str(integrity),
        "foreign_key_check_rows": len(foreign),
        "journal_mode": str(conn.execute("PRAGMA journal_mode").fetchone()[0]),
    }


def _coverage_rows(conn: sqlite3.Connection, scope: str, *,
                   start: date | None, end: date | None) -> list[CoverageRow]:
    window = "" if start is None or end is None else " AND {col} BETWEEN ? AND ?"
    params: list[str] = []
    if start is not None and end is not None:
        params = [start.isoformat(), end.isoformat()]
    if scope == "price":
        sql = ("SELECT ticker AS key_name, market, currency, price_date AS day "
               "FROM market_prices WHERE 1 = 1")
        sql += window.format(col="price_date")
        sql += " ORDER BY ticker, price_date"
    else:
        sql = ("SELECT currency AS key_name, 'US' AS market, currency, rate_date AS day "
               "FROM fx_rates WHERE 1 = 1")
        sql += window.format(col="rate_date")
        sql += " ORDER BY currency, rate_date"
    buckets: dict[tuple[str, str, str], list[date]] = {}
    for row in conn.execute(sql, tuple(params)):
        day = date.fromisoformat(str(row["day"])[:10])
        buckets.setdefault((scope, str(row["key_name"]), str(row["market"] or "")),
                           []).append(day)
    rows: list[CoverageRow] = []
    for (row_scope, key, market), days in sorted(buckets.items()):
        unique = sorted(set(days))
        rows.append(CoverageRow(
            scope=row_scope, key=key, market=market, currency="",
            rows=len(days), first_date=unique[0], last_date=unique[-1],
            expected_sessions=len(unique), covered_sessions=len(unique),
            coverage=1.0, pit_visible_rows=len(unique), unknown_rows=0,
            last_available_at=None, status="good", missing_dates=(),
            duplicate_rows=len(days) - len(unique), stale_sessions=0))
    return rows


def _gap_rows(conn: sqlite3.Connection, *, start: date, end: date, as_of: date,
              ) -> list[dict[str, Any]]:
    window = CoverageWindow(start=start, end=end, as_of=as_of)
    rows = (_coverage_rows(conn, "price", start=start, end=end)
            + _coverage_rows(conn, "fx", start=start, end=end))
    gaps = detect_gaps(rows, window=window, calendar_for=calendar_for)
    return [{"scope": gap.scope, "key": gap.key, "kind": gap.kind,
             "severity": gap.severity, "missing_sessions": gap.missing_sessions,
             "first": gap.start.isoformat() if gap.start else None,
             "last": gap.end.isoformat() if gap.end else None} for gap in gaps]


def _freshness(conn: sqlite3.Connection, *, as_of: date) -> list[dict[str, Any]]:
    price_series, fx_series = [], []
    for row in conn.execute(
            "SELECT ticker, market, MAX(price_date) AS last_date "
            "FROM market_prices GROUP BY ticker, market"):
        price_series.append({"ticker": row["ticker"], "market": row["market"],
                             "last_date": date.fromisoformat(str(row["last_date"])[:10])})
    for row in conn.execute(
            "SELECT currency, MAX(rate_date) AS last_date FROM fx_rates GROUP BY currency"):
        fx_series.append({"currency": row["currency"],
                          "last_date": date.fromisoformat(str(row["last_date"])[:10])})
    rows = (list(series_freshness(price_series, scope="price", as_of=as_of,
                                  calendar_for=calendar_for))
            + list(series_freshness(fx_series, scope="fx", as_of=as_of,
                                    calendar_for=calendar_for)))
    return [{"scope": row.scope, "key": row.key,
             "last_date": row.last_date.isoformat() if row.last_date else None,
             "last_completed_session": (row.last_completed_session.isoformat()
                                        if row.last_completed_session else None),
             "lag_sessions": row.lag_sessions, "status": row.status,
             "reason": row.reason} for row in rows]


def _revisions(conn: sqlite3.Connection) -> dict[str, Any]:
    def scalar(sql: str) -> int:
        try:
            return int(conn.execute(sql).fetchone()[0] or 0)
        except sqlite3.Error:
            return 0

    orphan_revisions = scalar(
        "SELECT COUNT(*) FROM holdings_snapshot_revisions r "
        "WHERE NOT EXISTS (SELECT 1 FROM holdings_revision_assets a "
        "WHERE a.revision_id = r.revision_id)")
    missing_head = scalar(
        "SELECT COUNT(*) FROM holdings_snapshots h WHERE h.current_revision_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM holdings_snapshot_revisions r "
        "WHERE r.revision_id = h.current_revision_id)")
    reasons = []
    for table in ("price_revisions", "fx_revisions"):
        try:
            rows = conn.execute(
                f"SELECT reason, COUNT(*) AS n FROM {table} GROUP BY reason ORDER BY n DESC"
            ).fetchall()
            reasons.append({table: [{"reason": row["reason"], "count": int(row["n"])}
                                    for row in rows]})
        except sqlite3.Error:
            reasons.append({table: []})
    return {
        "holdings_revisions": scalar("SELECT COUNT(*) FROM holdings_snapshot_revisions"),
        "holdings_revision_assets": scalar("SELECT COUNT(*) FROM holdings_revision_assets"),
        "legacy_orphan_revisions": orphan_revisions,
        "head_missing_revision": missing_head,
        "issues": [
            {"code": ORPHAN_REVISION, "count": orphan_revisions},
            {"code": HEAD_MISSING, "count": missing_head},
        ],
        "reasons": {key: value for item in reasons for key, value in item.items()},
    }


def _provenance(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Raw payload hash/path checks per holdings revision (QD2-F1)."""
    out: list[dict[str, Any]] = []
    for row in conn.execute(
            "SELECT revision_id, fund_code, quarter, raw_payload_hash, raw_payload_path "
            "FROM holdings_snapshot_revisions ORDER BY fund_code, quarter, revision_no"):
        hash_value = (row["raw_payload_hash"] or "").strip()
        path_value = (row["raw_payload_path"] or "").strip()
        base = {"revision_id": row["revision_id"],
                "fund_code": row["fund_code"], "quarter": row["quarter"]}
        if not hash_value and not path_value:
            out.append({**base, "code": RAW_ABSENT, "detail": ""})
            continue
        if hash_value and not RAW_HASH_PATTERN.fullmatch(hash_value):
            out.append({**base, "code": RAW_HASH_INVALID,
                        "detail": f"raw_payload_hash={hash_value!r}"})
        if path_value:
            candidate = Path(path_value)
            resolved = candidate if candidate.is_absolute() else ROOT / candidate
            if not resolved.is_file():
                out.append({**base, "code": RAW_MISSING,
                            "detail": f"raw_payload_path={path_value}"})
    return out


def _inputs(conn: sqlite3.Connection) -> dict[str, Any]:
    def scalar(sql: str) -> int:
        try:
            return int(conn.execute(sql).fetchone()[0] or 0)
        except sqlite3.Error:
            return 0

    digest = hashlib.sha256()
    try:
        for row in conn.execute("SELECT * FROM estimation_inputs ORDER BY run_id, name"):
            digest.update(json.dumps([str(value) for value in tuple(row)],
                                     ensure_ascii=False, sort_keys=True).encode("utf-8"))
    except sqlite3.Error:
        pass
    return {
        "runs": scalar("SELECT COUNT(*) FROM estimation_runs"),
        "inputs": scalar("SELECT COUNT(*) FROM estimation_inputs"),
        "payload_digest_sha256": digest.hexdigest(),
    }


def _conflicts(conn: sqlite3.Connection, *, start: date, end: date,
               limit: int = 3) -> list[dict[str, Any]]:
    from fa.data.price_provider import fetch_price_bars
    from fa.data.quality_checks import detect_price_conflicts

    out: list[dict[str, Any]] = []
    tickers = [row[0] for row in conn.execute(
        "SELECT DISTINCT ticker FROM market_prices ORDER BY ticker LIMIT ?", (limit,))]
    for ticker in tickers:
        stored = {}
        for row in conn.execute(
                "SELECT price_date, close FROM market_prices "
                "WHERE ticker = ? AND price_date BETWEEN ? AND ?",
                (ticker, start.isoformat(), end.isoformat())):
            if row["close"] is not None:
                stored[(ticker, date.fromisoformat(str(row["price_date"])[:10]))] = float(
                    row["close"])
        try:
            fetch = fetch_price_bars(ticker, start, end)
        except Exception as exc:  # noqa: BLE001 - audit keeps going
            out.append({"ticker": ticker, "error": f"{type(exc).__name__}: {exc}"})
            continue
        vendor = {(ticker, bar.trading_date): float(bar.close) for bar in fetch.bars}
        for row in detect_price_conflicts(stored, vendor):
            out.append({"ticker": ticker, "day": row.day.isoformat(),
                        "stored": row.stored, "vendor": row.vendor,
                        "delta": row.delta, "tolerance": row.tolerance})
    return out


def _data_range(conn: sqlite3.Connection) -> tuple[date, date]:
    lows, highs = [], []
    for sql in ("SELECT MIN(price_date), MAX(price_date) FROM market_prices",
                "SELECT MIN(rate_date), MAX(rate_date) FROM fx_rates"):
        try:
            low, high = conn.execute(sql).fetchone()
            if low:
                lows.append(date.fromisoformat(str(low)[:10]))
            if high:
                highs.append(date.fromisoformat(str(high)[:10]))
        except sqlite3.Error:
            continue
    today = date.today()
    start = min(lows) if lows else today
    end = max(highs) if highs else today
    return start, end


def build_report(path: Path, *, start: date | None = None, end: date | None = None,
                 check_conflicts: bool = False) -> dict[str, Any]:
    conn = _connect(path)
    try:
        default_start, default_end = _data_range(conn)
        start = start or default_start
        end = end or default_end
        as_of = date.today()
        report: dict[str, Any] = {
            "meta": _meta(conn, path),
            "counts": _counts(conn),
            "window": {"start": start.isoformat(), "end": end.isoformat(),
                       "as_of": as_of.isoformat()},
            "coverage": {
                "price": [{"key": r.key, "market": r.market,
                           "last_date": r.last_date.isoformat() if r.last_date else None,
                           "rows": r.rows}
                          for r in _coverage_rows(conn, "price", start=start, end=end)],
                "fx": [{"key": r.key, "last_date": r.last_date.isoformat()
                        if r.last_date else None, "rows": r.rows}
                       for r in _coverage_rows(conn, "fx", start=start, end=end)],
            },
            "gaps": _gap_rows(conn, start=start, end=end, as_of=as_of),
            "freshness": _freshness(conn, as_of=as_of),
            "revisions": _revisions(conn),
            "provenance": _provenance(conn),
            "inputs": _inputs(conn),
            "provider_health": {
                "price": provider_health("price", database=path),
                "fx": provider_health("fx", database=path),
            },
            "conflicts": _conflicts(conn, start=start, end=end)
            if check_conflicts else [],
        }
    finally:
        conn.close()
    unknown = sum(1 for row in report["freshness"] if row["status"] == STALE_UNKNOWN)
    report["summary"] = {
        "frontier_unknown": unknown,
        "gaps": len(report["gaps"]),
        "conflicts": len(report["conflicts"]),
        "provenance_issues": len([issue for issue in report["provenance"]
                                  if issue["code"] in RAW_ERROR_CODES]),
    }
    return report


def _markdown(report: dict[str, Any]) -> str:
    meta = report["meta"]
    lines = [
        "# QDII data quality audit", "",
        f"- database: `{meta['path']}`",
        f"- bytes: {meta['bytes']}",
        f"- sha256: `{meta['sha256']}`",
        f"- schema_version: {meta['schema_version']}",
        f"- integrity: {meta['integrity']}",
        f"- foreign_key_check rows: {meta['foreign_key_check_rows']}",
        f"- journal_mode: {meta['journal_mode']}",
        "", "## Counts", "",
    ]
    lines += [f"- {table}: {count}" for table, count in report["counts"].items()]
    lines += ["", "## Gaps", ""]
    if not report["gaps"]:
        lines.append("- none")
    for gap in report["gaps"]:
        lines.append(f"- {gap['scope']} {gap['key']} {gap['kind']} "
                     f"{gap['severity']} missing={gap['missing_sessions']}")
    lines += ["", "## Freshness", ""]
    for row in report["freshness"]:
        lines.append(f"- {row['scope']} {row['key']} {row['status']} "
                     f"lag={row['lag_sessions']} {row['reason']}")
    lines += ["", "## Revisions", "",
              f"- orphan revisions: {report['revisions']['legacy_orphan_revisions']}",
              f"- head missing revision: {report['revisions']['head_missing_revision']}"]
    for issue in report["revisions"].get("issues", []):
        lines.append(f"- reason code `{issue['code']}`: {issue['count']}")
    lines += ["", "## Provenance", ""]
    if not report.get("provenance"):
        lines.append("- none")
    for issue in report.get("provenance", []):
        lines.append(f"- `{issue['code']}` {issue['fund_code']} {issue['quarter']} "
                     f"revision_id={issue['revision_id']} {issue['detail']}".rstrip())
    lines += ["", "## Coverage", ""]
    for scope in ("price", "fx"):
        rows = report["coverage"].get(scope, [])
        if not rows:
            lines.append(f"- {scope}: none")
        for row in rows:
            lines.append(f"- {scope} {row['key']} rows={row['rows']} "
                         f"last_date={row.get('last_date')}")
    lines += ["", "## Provider health", ""]
    for kind in ("price", "fx"):
        health = report["provider_health"].get(kind, {})
        lines.append(f"- {kind}: status={health.get('status')} "
                     f"last_success_at={health.get('last_success_at')} "
                     f"error_kind={health.get('error_kind')}")
    lines += ["", "## Conflicts", ""]
    if not report["conflicts"]:
        lines.append("- none")
    for conflict in report["conflicts"]:
        lines.append(f"- {conflict}")
    lines += ["", "## Inputs", ""]
    lines += [f"- {key}: {value}" for key, value in report["inputs"].items()]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QDII 資料品質稽核（只讀）")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--check-conflicts", action="store_true",
                        help="向 vendor 抓取並比對價格（會連網）")
    args = parser.parse_args(argv)

    if not args.database.exists():
        message = f"錯誤：資料庫不存在：{args.database}"
        if args.json:
            print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
        print(message, file=sys.stderr)
        return 2
    try:
        start = date.fromisoformat(args.start) if args.start else None
        end = date.fromisoformat(args.end) if args.end else None
    except ValueError:
        print("錯誤：--start/--end 需為 YYYY-MM-DD", file=sys.stderr)
        return 2
    report = build_report(args.database, start=start, end=end,
                          check_conflicts=args.check_conflicts)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(_markdown(report), encoding="utf-8", newline="\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        meta = report["meta"]
        print(f"資料庫：{meta['path']}")
        print(f"bytes={meta['bytes']} schema={meta['schema_version']} "
              f"integrity={meta['integrity']} fk={meta['foreign_key_check_rows']} "
              f"journal={meta['journal_mode']}")
        print("counts: " + " ".join(f"{k}={v}" for k, v in report["counts"].items()))
        print(f"gaps={report['summary']['gaps']} "
              f"freshness_unknown={report['summary']['frontier_unknown']} "
              f"conflicts={report['summary']['conflicts']} "
              f"provenance_issues={report['summary']['provenance_issues']}")
        for issue in report["provenance"]:
            print(f"  RAW {issue['code']} {issue['fund_code']} {issue['quarter']} "
                  f"revision_id={issue['revision_id']} {issue['detail']}".rstrip())
        for row in report["freshness"]:
            print(f"  {row['scope']} {row['key']}: {row['status']} "
                  f"lag={row['lag_sessions']} {row['reason']}")
        for issue in report["revisions"].get("issues", []):
            if issue["count"]:
                print(f"  REVISION {issue['code']}={issue['count']}")
    if report["summary"]["provenance_issues"]:
        print(f"AUDIT: FAILED（{report['summary']['provenance_issues']} 個 raw payload 問題）",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
