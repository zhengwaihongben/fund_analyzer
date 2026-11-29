# -*- coding: utf-8 -*-
"""Snapshot store for the Monitor-M5 contract (cache DB, not the product DB).

Snapshots live in their own sqlite file (``data/cache/monitor_snapshots.db``,
ruling M5-A) so that writing monitor history never touches
``data/database/fund_analyzer.db`` and never triggers a schema migration.

Contracts (spec §3.3):

* ``PRAGMA user_version = 1``; any other version or a corrupt file is moved
  aside as ``<name>.corrupt-<UTC stamp>`` and rebuilt -- the GUI/CLI must never
  crash because a cache file went bad.
* A store that does not exist yet reads as empty (``[]``/``None``/``0``).
* Only records whose ``snapshot_id`` is already valid and whose replacement
  would be invalid are refused (``would-clobber-valid``); everything else is an
  upsert, so re-saving the same snapshot updates it in place.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fa.analysis.monitor_snapshot import (
    canonical_json,
    coverage_bucket,
    digest_of,
    record_is_valid,
)

LOGGER = logging.getLogger(__name__)

MONITOR_SCHEMA_VERSION = 1

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "data" / "cache" / "monitor_snapshots.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS monitor_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    fund_code TEXT NOT NULL,
    session_date TEXT,
    market_state TEXT,
    snapshot_at TEXT NOT NULL,
    fetched_at TEXT,
    provider_status TEXT,
    coverage_ratio REAL,
    covered_weight REAL,
    coverage_bucket TEXT,
    known_nav_contribution REAL,
    covered_average_return REAL,
    fx_contribution REAL,
    holdings_snapshot_id TEXT,
    holdings_digest TEXT,
    quarter TEXT,
    holdings_scope TEXT,
    model_version TEXT,
    contract_version TEXT,
    quality_summary TEXT,
    warnings TEXT,
    payload TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    is_valid INTEGER NOT NULL DEFAULT 1,
    created_at TEXT,
    holdings_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_monitor_snapshots_fund
    ON monitor_snapshots (fund_code, snapshot_at);
CREATE INDEX IF NOT EXISTS idx_monitor_snapshots_session
    ON monitor_snapshots (session_date, market_state);

CREATE TABLE IF NOT EXISTS monitor_snapshot_holdings (
    snapshot_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    weight REAL,
    bucket TEXT,
    nav_contribution REAL,
    payload TEXT,
    PRIMARY KEY (snapshot_id, ticker),
    FOREIGN KEY (snapshot_id) REFERENCES monitor_snapshots (snapshot_id)
        ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_monitor_snapshot_holdings_ticker
    ON monitor_snapshot_holdings (ticker);
"""

_SUMMARY_COLUMNS = (
    "snapshot_id", "fund_code", "session_date", "market_state", "snapshot_at",
    "coverage_ratio", "coverage_bucket", "provider_status", "holdings_count",
    "is_valid",
)


class SnapshotStoreError(RuntimeError):
    """The snapshot store cannot be used (e.g. the path is a directory)."""


@dataclass(frozen=True)
class SaveResult:
    """Outcome of :func:`save_snapshot`."""

    saved: bool
    snapshot_id: str = ""
    updated: bool = False
    reason: str = ""
    is_valid: bool = True

    def to_dict(self) -> dict:
        return {
            "saved": self.saved,
            "snapshot_id": self.snapshot_id,
            "updated": self.updated,
            "reason": self.reason,
            "is_valid": self.is_valid,
        }


# --- filesystem / schema plumbing ----------------------------------------
def database_path(path: Any = None) -> Path:
    """Resolve the store path (default: ``data/cache/monitor_snapshots.db``)."""
    if path is None:
        return DEFAULT_PATH
    return Path(path)


def _close_quietly(conn: sqlite3.Connection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except sqlite3.Error:  # pragma: no cover - close() failing is unexpected
        LOGGER.debug("closing monitor snapshot store failed", exc_info=True)


def _discard_unusable(path: Path) -> None:
    """Move a corrupt store aside so the next connect starts clean.

    Mirrors :mod:`fa.data.intraday_repository`: unlink first (fast path), and
    only rename when the file cannot be removed (e.g. still open on Windows).
    A *directory* is never moved: that is a configuration error, not a corrupt
    cache, and moving it would silently "fix" the wrong problem.
    """
    if path.is_dir():
        raise SnapshotStoreError(
            "snapshot store path is a directory, refusing to discard: {}".format(path))
    try:
        path.unlink()
        return
    except FileNotFoundError:
        return
    except OSError:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        target = path.with_name("{}.corrupt-{}".format(path.name, stamp))
        LOGGER.warning("monitor snapshot store %s unusable, moving to %s", path, target)
        try:
            os.replace(str(path), str(target))
        except OSError as exc:
            raise sqlite3.DatabaseError(
                "cannot discard unusable monitor snapshot store {}: {}".format(
                    path, exc)) from exc


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _build_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    conn.execute("PRAGMA user_version = {}".format(MONITOR_SCHEMA_VERSION))
    conn.commit()


def _ensure_schema(path: Path) -> sqlite3.Connection:
    """Open the store, rebuilding it when it is corrupt or from another version."""
    if path.is_dir():
        raise SnapshotStoreError(
            "snapshot store path is a directory: {}".format(path))
    try:
        conn = _connect(path)
    except (sqlite3.Error, OSError):
        _discard_unusable(path)
        conn = _connect(path)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, MONITOR_SCHEMA_VERSION):
            raise sqlite3.DatabaseError(
                "unexpected monitor snapshot user_version={}".format(version))
        _build_schema(conn)
        return conn
    except (sqlite3.Error, OSError) as exc:
        LOGGER.warning("rebuilding monitor snapshot store %s: %s", path, exc)
        _close_quietly(conn)
        _discard_unusable(path)
        conn = _connect(path)
        _build_schema(conn)
        return conn


def _read_connection(path: Path) -> sqlite3.Connection | None:
    """Read-only-ish open; ``None`` when the store does not exist yet."""
    if not path.is_file():
        return None
    try:
        return _ensure_schema(path)
    except (sqlite3.Error, OSError):
        LOGGER.warning("cannot open monitor snapshot store %s", path, exc_info=True)
        return None


# --- value helpers --------------------------------------------------------
def _json_load(text: Any, default: Any = None) -> Any:
    if text in (None, ""):
        return default
    if isinstance(text, (list, dict)):
        return text
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _instant(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _summary_row(row: sqlite3.Row) -> dict:
    return {
        "snapshot_id": row["snapshot_id"],
        "fund_code": row["fund_code"],
        "session_date": row["session_date"],
        "market_state": row["market_state"],
        "snapshot_at": row["snapshot_at"],
        "coverage_ratio": _number(row["coverage_ratio"]),
        "coverage_bucket": row["coverage_bucket"],
        "provider_status": row["provider_status"],
        "holdings_count": int(row["holdings_count"] or 0),
        "is_valid": bool(row["is_valid"]),
        "warnings": _json_load(row["warnings"], []) or [],
    }


def _snapshot_value(record: dict, key: str, default: Any = None) -> Any:
    value = record.get(key)
    return default if value is None else value


# --- write path -----------------------------------------------------------
def save_snapshot(record: Any, path: Any = None) -> SaveResult:
    """Insert or update one snapshot record (never raises for bad records)."""
    if not isinstance(record, dict):
        return SaveResult(saved=False, reason="record is not a dict")
    snapshot_id = str(record.get("snapshot_id") or "").strip()
    if not snapshot_id:
        return SaveResult(saved=False, reason="snapshot_id is missing")
    fund_code = str(record.get("fund_code") or "").strip()
    if not fund_code:
        return SaveResult(saved=False, snapshot_id=snapshot_id,
                          reason="fund_code is missing")
    snapshot_at = str(record.get("snapshot_at") or "").strip()
    if not snapshot_at:
        return SaveResult(saved=False, snapshot_id=snapshot_id,
                          reason="snapshot_at is missing: refusing to store a "
                                 "snapshot without an observation instant")

    # Validity is recomputed from the record itself: a caller may hand in a
    # stale ``is_valid`` flag (M5-08d), and the store must not trust it.
    is_valid = record_is_valid(record)
    holdings = [row for row in record.get("holdings") or ()
                if isinstance(row, dict)]
    coverage = _number(record.get("coverage_ratio"))
    covered_weight = _number(record.get("covered_weight"))
    if covered_weight is None:
        covered_weight = sum(_number(row.get("weight")) or 0.0 for row in holdings
                             if str(row.get("bucket") or "") == "covered") / 100.0

    store = database_path(path)
    try:
        conn = _ensure_schema(store)
    except (sqlite3.Error, OSError, SnapshotStoreError) as exc:
        return SaveResult(saved=False, snapshot_id=snapshot_id, is_valid=is_valid,
                          reason="store unavailable: {}".format(exc))
    try:
        existing = conn.execute(
            "SELECT is_valid, coverage_ratio, holdings_count "
            "FROM monitor_snapshots WHERE snapshot_id = ?",
            (snapshot_id,)).fetchone()
        if existing is not None and bool(existing["is_valid"]) and not is_valid:
            stored_coverage = _number(existing["coverage_ratio"]) or 0.0
            degraded = (not holdings or
                        (coverage is not None and coverage < stored_coverage))
            if degraded:
                return SaveResult(
                    saved=False, snapshot_id=snapshot_id, is_valid=False,
                    reason="would-clobber-valid: an identical snapshot_id "
                           "({}) is already stored as valid and this write "
                           "would replace it with an invalid/degraded record"
                           .format(snapshot_id))
        updated = existing is not None
        created_at = str(record.get("created_at") or "").strip() or \
            datetime.now(timezone.utc).isoformat()
        payload = canonical_json(record)
        digest = digest_of(record)
        summary = record.get("quality_summary") or {}
        if not isinstance(summary, dict):
            summary = {}
        summary.setdefault("coverage_bucket", coverage_bucket(coverage))
        warnings = record.get("warnings") or []
        with conn:
            conn.execute(
                """
                INSERT INTO monitor_snapshots (
                    snapshot_id, fund_code, session_date, market_state,
                    snapshot_at, fetched_at, provider_status, coverage_ratio,
                    covered_weight, coverage_bucket, known_nav_contribution,
                    covered_average_return, fx_contribution,
                    holdings_snapshot_id, holdings_digest, quarter,
                    holdings_scope, model_version, contract_version,
                    quality_summary, warnings, payload, payload_digest,
                    is_valid, created_at, holdings_count
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    fund_code=excluded.fund_code,
                    session_date=excluded.session_date,
                    market_state=excluded.market_state,
                    snapshot_at=excluded.snapshot_at,
                    fetched_at=excluded.fetched_at,
                    provider_status=excluded.provider_status,
                    coverage_ratio=excluded.coverage_ratio,
                    covered_weight=excluded.covered_weight,
                    coverage_bucket=excluded.coverage_bucket,
                    known_nav_contribution=excluded.known_nav_contribution,
                    covered_average_return=excluded.covered_average_return,
                    fx_contribution=excluded.fx_contribution,
                    holdings_snapshot_id=excluded.holdings_snapshot_id,
                    holdings_digest=excluded.holdings_digest,
                    quarter=excluded.quarter,
                    holdings_scope=excluded.holdings_scope,
                    model_version=excluded.model_version,
                    contract_version=excluded.contract_version,
                    quality_summary=excluded.quality_summary,
                    warnings=excluded.warnings,
                    payload=excluded.payload,
                    payload_digest=excluded.payload_digest,
                    is_valid=excluded.is_valid,
                    created_at=excluded.created_at,
                    holdings_count=excluded.holdings_count
                """,
                (
                    snapshot_id,
                    fund_code,
                    _snapshot_value(record, "session_date"),
                    _snapshot_value(record, "market_state"),
                    snapshot_at,
                    _snapshot_value(record, "fetched_at"),
                    _snapshot_value(record, "provider_status"),
                    coverage,
                    covered_weight,
                    _snapshot_value(record, "coverage_bucket",
                                    coverage_bucket(coverage)),
                    _number(record.get("known_nav_contribution")),
                    _number(record.get("covered_average_return")),
                    _number(record.get("fx_contribution")),
                    _snapshot_value(record, "holdings_snapshot_id"),
                    _snapshot_value(record, "holdings_digest"),
                    _snapshot_value(record, "quarter"),
                    _snapshot_value(record, "holdings_scope"),
                    _snapshot_value(record, "model_version"),
                    _snapshot_value(record, "contract_version"),
                    canonical_json(summary),
                    canonical_json(warnings),
                    payload,
                    digest,
                    1 if is_valid else 0,
                    created_at,
                    len(holdings),
                ))
            conn.execute(
                "DELETE FROM monitor_snapshot_holdings WHERE snapshot_id = ?",
                (snapshot_id,))
            for row in holdings:
                conn.execute(
                    "INSERT OR REPLACE INTO monitor_snapshot_holdings "
                    "(snapshot_id, ticker, weight, bucket, nav_contribution, "
                    "payload) VALUES (?,?,?,?,?,?)",
                    (
                        snapshot_id,
                        str(row.get("ticker") or ""),
                        _number(row.get("weight")),
                        _snapshot_value(row, "bucket"),
                        _number(row.get("nav_contribution")),
                        canonical_json(row),
                    ))
        return SaveResult(saved=True, snapshot_id=snapshot_id, updated=updated,
                          is_valid=is_valid)
    except (sqlite3.Error, OSError) as exc:
        LOGGER.warning("saving monitor snapshot %s failed: %s", snapshot_id, exc)
        return SaveResult(saved=False, snapshot_id=snapshot_id, is_valid=is_valid,
                          reason="store write failed: {}".format(exc))
    finally:
        _close_quietly(conn)


# --- read path ------------------------------------------------------------
def load_snapshot(snapshot_id: str, path: Any = None) -> dict | None:
    """Full stored record (the JSON payload written by :func:`save_snapshot`)."""
    key = str(snapshot_id or "").strip()
    if not key:
        return None
    store = database_path(path)
    conn = _read_connection(store)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT payload FROM monitor_snapshots WHERE snapshot_id = ?",
            (key,)).fetchone()
    except sqlite3.Error:  # pragma: no cover - store just opened fine
        LOGGER.warning("reading monitor snapshot %s failed", key, exc_info=True)
        return None
    finally:
        _close_quietly(conn)
    if row is None:
        return None
    record = _json_load(row["payload"])
    return record if isinstance(record, dict) else None


def query_snapshots(path: Any = None, *, fund_code: str | None = None,
                    session_date: Any = None, since: Any = None,
                    until: Any = None, market_state: str | None = None,
                    min_coverage: float | None = None,
                    max_coverage: float | None = None,
                    valid_only: bool = False,
                    order: str = "asc",
                    limit: int | None = None) -> list[dict]:
    """Snapshot summaries, newest/oldest first, filtered by the given bounds."""
    store = database_path(path)
    conn = _read_connection(store)
    if conn is None:
        return []
    clauses: list[str] = []
    params: list[Any] = []
    if fund_code:
        clauses.append("fund_code = ?")
        params.append(str(fund_code))
    if session_date:
        clauses.append("session_date = ?")
        params.append(str(session_date))
    if market_state:
        clauses.append("market_state = ?")
        params.append(str(market_state))
    if valid_only:
        clauses.append("is_valid = 1")
    sql = ("SELECT {} , warnings FROM monitor_snapshots".format(
        ", ".join(_SUMMARY_COLUMNS)))
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        LOGGER.warning("querying monitor snapshots failed", exc_info=True)
        return []
    finally:
        _close_quietly(conn)

    since_at = _instant(since)
    until_at = _instant(until)
    summaries: list[dict] = []
    for row in rows:
        summary = _summary_row(row)
        moment = _instant(summary["snapshot_at"])
        if since_at is not None:
            if moment is None or moment < since_at:
                continue
        if until_at is not None:
            if moment is None or moment > until_at:
                continue
        ratio = summary["coverage_ratio"]
        if min_coverage is not None:
            if ratio is None or ratio < float(min_coverage):
                continue
        if max_coverage is not None:
            if ratio is None or ratio > float(max_coverage):
                continue
        summaries.append(summary)

    descending = str(order or "asc").strip().lower() in ("desc", "descending")
    summaries.sort(key=lambda item: (_instant(item["snapshot_at"]) or
                                     datetime.min.replace(tzinfo=timezone.utc),
                                     str(item["snapshot_id"])),
                   reverse=descending)
    if limit is not None and limit >= 0:
        summaries = summaries[:int(limit)]
    return summaries


def last_valid_snapshot(fund_code: str, path: Any = None) -> dict | None:
    """Most recent valid snapshot of ``fund_code`` (full record), else ``None``."""
    code = str(fund_code or "").strip()
    if not code:
        return None
    rows = query_snapshots(path, fund_code=code, valid_only=True, order="desc",
                           limit=1)
    if not rows:
        return None
    return load_snapshot(rows[0]["snapshot_id"], path)


def snapshot_count(path: Any = None, *, fund_code: str | None = None) -> int:
    """Number of stored snapshots (valid and invalid)."""
    store = database_path(path)
    conn = _read_connection(store)
    if conn is None:
        return 0
    try:
        if fund_code:
            row = conn.execute(
                "SELECT COUNT(*) FROM monitor_snapshots WHERE fund_code = ?",
                (str(fund_code),)).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) FROM monitor_snapshots").fetchone()
        return int(row[0] or 0)
    except sqlite3.Error:
        LOGGER.warning("counting monitor snapshots failed", exc_info=True)
        return 0
    finally:
        _close_quietly(conn)


__all__ = [
    "DEFAULT_PATH",
    "MONITOR_SCHEMA_VERSION",
    "SaveResult",
    "SnapshotStoreError",
    "database_path",
    "last_valid_snapshot",
    "load_snapshot",
    "query_snapshots",
    "save_snapshot",
    "snapshot_count",
]
