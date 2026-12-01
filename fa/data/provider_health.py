# -*- coding: utf-8 -*-
"""Provider health from real evidence (QDII-D2 D2-05).

Health is answered from what the database can prove — the last update run, the
last stored bar and its lag — never from optimism.  Without evidence the status
is ``unknown`` and ``last_success_at`` stays ``None``; a failed probe can only
degrade the status, never raise it to ``ok``.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from fa.data.providers import KIND_FX, KIND_INTRADAY, KIND_PRICE, capabilities

HEALTH_STATES = ("ok", "degraded", "unknown")
ERROR_KINDS = ("timeout", "network", "http", "invalid-json", "no-data",
               "db-missing", "unknown")

DEFAULT_DATABASE = Path(__file__).resolve().parents[2] / "data" / "database" / "fund_analyzer.db"
PROVIDER_NAME = "yahoo"
STALE_LAG_SESSIONS = 2


def _error_kind(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".lower()
    for needle, kind in (
        ("timeout", "timeout"),
        ("timed out", "timeout"),
        ("connection", "network"),
        ("network", "network"),
        ("http", "http"),
        ("json", "invalid-json"),
    ):
        if needle in text:
            return kind
    return "unknown"


def _run_status(path: Path, kind: str) -> tuple[str | None, str | None, str | None]:
    """Return (last_success_at, last_error, error_kind) from update runs."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT status, finished_at, errors_json FROM data_update_runs "
            "WHERE kind = ? ORDER BY requested_at DESC LIMIT 20", (kind,)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    last_success_at = None
    last_error = None
    error_kind = None
    for status, finished_at, errors_json in rows:
        if str(status) == "ok" and last_success_at is None:
            last_success_at = finished_at
        elif last_error is None and str(status) != "ok":
            try:
                payload = json.loads(errors_json or "[]")
            except (TypeError, ValueError):
                payload = []
            text = str(payload) if payload else f"update run status={status}"
            last_error = text
            error_kind = _error_kind_text(text)
    return last_success_at, last_error, error_kind


def _error_kind_text(text: str) -> str:
    lowered = text.lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "timeout"
    if "http" in lowered:
        return "http"
    if "json" in lowered:
        return "invalid-json"
    if "no data" in lowered or "no-data" in lowered or "no bars" in lowered:
        return "no-data"
    return "unknown"


def _stored_last_date(path: Path, kind: str) -> tuple[date | None, str | None]:
    if kind == KIND_INTRADAY:
        # 盤中報價不落在研究資料庫（M2-06 獨立快取），因此主庫沒有可用證據。
        return None, None
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        if kind == KIND_FX:
            row = conn.execute("SELECT MAX(rate_date) FROM fx_rates").fetchone()
        else:
            row = conn.execute("SELECT MAX(price_date) FROM market_prices").fetchone()
        value = row[0] if row else None
        fetched = conn.execute(
            "SELECT MAX(fetched_at) FROM fx_rates" if kind == KIND_FX
            else "SELECT MAX(fetched_at) FROM market_prices").fetchone()
    except sqlite3.Error:
        return None, None
    finally:
        conn.close()
    stored = date.fromisoformat(value) if value else None
    return stored, (fetched[0] if fetched else None)


def _lag_sessions(last_date: date | None, as_of: date | None) -> int | None:
    if last_date is None or as_of is None:
        return None
    from fa.utils.calendars import get_calendar
    from fa.data.coverage import sessions_between
    try:
        calendar = get_calendar("US")
        start = last_date.fromordinal(last_date.toordinal() + 1)
        return len(sessions_between(calendar, start, as_of))
    except Exception:  # noqa: BLE001 - health must never raise
        return None


def provider_health(kind: str, *, database: Path | str | None = None,
                    probe: bool = False, timeout: float | None = None) -> dict:
    """Return one health record with a fixed key set (D2-05)."""
    now = datetime.now(timezone.utc)
    cap = capabilities(PROVIDER_NAME, kind)
    info: dict = {
        "provider": PROVIDER_NAME,
        "kind": kind,
        "status": "unknown",
        "capability": cap is not None,
        "delay_minutes": cap.delay_minutes if cap else None,
        "auth_required": cap.auth_required if cap else None,
        "checked_at": now.isoformat(timespec="seconds"),
        "last_success_at": None,
        "last_error": None,
        "error_kind": None,
        "stored_last_date": None,
        "lag_sessions": None,
        "notes": "",
    }
    if cap is None:
        info["notes"] = f"provider {PROVIDER_NAME} 未宣告 {kind} 能力"
        info["error_kind"] = "unknown"
        return info
    path = Path(database) if database is not None else DEFAULT_DATABASE
    if not path.exists():
        info["notes"] = "沒有可用的抓取證據（資料庫不存在）"
        info["error_kind"] = "db-missing"
        return info
    last_success_at, last_error, error_kind = _run_status(path, kind)
    stored, fetched_at = _stored_last_date(path, kind)
    info["stored_last_date"] = stored.isoformat() if stored else None
    info["last_success_at"] = last_success_at or fetched_at
    if last_error:
        info["last_error"] = last_error
        info["error_kind"] = error_kind
    lag = _lag_sessions(stored, now.date())
    info["lag_sessions"] = lag
    if stored is None:
        info["notes"] = "沒有可用的抓取證據（資料表沒有資料列）"
        return info
    if probe:
        _probe(info, kind, timeout)
    if info["error_kind"] not in (None, "unknown") or (lag is not None
                                                      and lag > STALE_LAG_SESSIONS):
        info["status"] = "degraded"
        if not info["notes"]:
            info["notes"] = ("最近一次抓取失敗" if info["error_kind"]
                             else f"落後 {lag} 個交易日")
    else:
        info["status"] = "ok"
        info["notes"] = "最近一次抓取成功" if not info["notes"] else info["notes"]
    return info


def _probe(info: dict, kind: str, timeout: float | None) -> None:
    try:
        if kind == KIND_FX:
            from fa.data.fx_provider import fetch_fx_bars
            fetch_fx_bars("USD")
        elif kind == KIND_INTRADAY:
            from fa.data.extended_hours_provider import fetch_intraday_bars
            fetch_intraday_bars(("AAPL",), fetched_at=datetime.now(timezone.utc))
        else:
            from fa.data.price_provider import fetch_price_bars
            fetch_price_bars("AAPL")
    except Exception as exc:  # noqa: BLE001 - probe failures become evidence
        info["last_error"] = f"probe: {type(exc).__name__}: {exc}"
        info["error_kind"] = _error_kind(exc)


def persisted_health(*, database: Path | str | None = None,
                     provider: str = PROVIDER_NAME,
                     kind: str = KIND_PRICE) -> dict | None:
    """Return the persisted ``(provider, kind)`` health row, if any (H5-06).

    This is a read-only peek at ``provider_health`` (schema 13).  A schema 12
    database, a missing row, or any SQLite error yields ``None`` instead of an
    exception: health is evidence, never a reason to fail an estimation.
    """
    path = Path(database) if database is not None else DEFAULT_DATABASE
    if not path.exists():
        return None
    conn = None
    row = None
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = 1")
        row = conn.execute(
            "SELECT provider, kind, health_state, consecutive_failures,"
            " last_success_at, last_failure_at, last_error_code"
            " FROM provider_health WHERE provider = ? AND kind = ?"
            " ORDER BY updated_at DESC LIMIT 1", (provider, kind)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()
    if row is None:
        return None
    return {
        "provider": str(row[0]),
        "kind": str(row[1]),
        "health_state": str(row[2]),
        "consecutive_failures": int(row[3] or 0),
        "last_success_at": row[4],
        "last_failure_at": row[5],
        "last_error_code": str(row[6] or ""),
    }


__all__ = ["DEFAULT_DATABASE", "ERROR_KINDS", "HEALTH_STATES",
           "persisted_health", "provider_health"]
