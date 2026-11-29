# -*- coding: utf-8 -*-
"""Staleness and vendor-conflict checks for price/FX data (QDII-D2 D2-07/D2-09).

Freshness is measured in the *market's* trading sessions, never in calendar
days: a Friday bar checked on Monday is one session old (D-D ruling).  A date
range the calendar cannot cover is ``unknown`` — never ``fresh``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Mapping

from fa.config import PRICE_REVISION_TOLERANCE
from fa.data.coverage import sessions_between
from fa.utils.calendars import calendar_coverage

STALE_PRICE = "stale-price"
STALE_FX = "stale-fx"
STALE_UNKNOWN = "stale-unknown"
FRESH = "fresh"
STALE = "stale"
UNKNOWN = "unknown"
FRESHNESS_STATUSES = (FRESH, STALE, UNKNOWN)

DEFAULT_MAX_LAG_SESSIONS = 2
FX_REVISION_TOLERANCE = 1e-6
CONFLICT_LIMIT = 200


@dataclass(frozen=True)
class FreshnessRow:
    scope: str
    key: str
    last_date: date | None
    last_completed_session: date | None
    lag_sessions: int | None
    status: str
    reason: str


@dataclass(frozen=True)
class ConflictRow:
    scope: str
    key: str
    day: date
    stored: float
    vendor: float
    delta: float
    tolerance: float
    source: str = "vendor"


def _last_completed_session(calendar: Any, as_of: date) -> date | None:
    """The final session that has demonstrably finished at ``as_of``.

    ``as_of`` itself never counts: a bar for today can still be missing simply
    because the session is in progress or the download has not run yet.  This
    is what makes "2 missing sessions" mean two *completed* sessions (D2-07).
    """
    try:
        return calendar.previous_trading_day(as_of)
    except Exception:  # noqa: BLE001 - unknown coverage is a status, not a crash
        return None


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _key(row: Mapping[str, Any], scope: str) -> str:
    value = row.get("ticker") if scope == "price" else row.get("currency")
    if value is None:
        value = row.get("key") or ""
    return str(value)


def series_freshness(series, *, scope: str, as_of: date,
                     calendar_for: Callable[..., Any],
                     max_lag_sessions: int = DEFAULT_MAX_LAG_SESSIONS
                     ) -> tuple[FreshnessRow, ...]:
    """One freshness row per series; staleness measured in market sessions."""
    rows: list[FreshnessRow] = []
    for item in series:
        key = _key(item, scope)
        last_date = _as_date(item.get("last_date"))
        market = item.get("market") if scope == "price" else "US"
        try:
            calendar = calendar_for(market=market)
        except Exception:  # noqa: BLE001
            rows.append(FreshnessRow(scope, key, last_date, None, None,
                                     UNKNOWN, STALE_UNKNOWN))
            continue
        completed = _last_completed_session(calendar, as_of)
        if last_date is not None and completed is not None:
            try:
                span = calendar_coverage(
                    calendar, min(last_date, completed), max(last_date, completed))
            except Exception:  # noqa: BLE001 - coverage unknown is a status
                span = None
            if span is None or span.unsupported_years:
                rows.append(FreshnessRow(scope, key, last_date, completed, None,
                                         UNKNOWN, STALE_UNKNOWN))
                continue
        if last_date is None or completed is None:
            rows.append(FreshnessRow(scope, key, last_date, completed, None,
                                     UNKNOWN, STALE_UNKNOWN))
            continue
        try:
            if last_date > completed:
                lag = 0
            else:
                start = date.fromordinal(last_date.toordinal() + 1)
                lag = len(sessions_between(calendar, start, completed))
        except Exception:  # noqa: BLE001 - calendar does not cover this year
            rows.append(FreshnessRow(scope, key, last_date, completed, None,
                                     UNKNOWN, STALE_UNKNOWN))
            continue
        if lag > max_lag_sessions:
            reason = STALE_FX if scope == "fx" else STALE_PRICE
            rows.append(FreshnessRow(scope, key, last_date, completed, lag,
                                     STALE, reason))
        else:
            rows.append(FreshnessRow(scope, key, last_date, completed, lag,
                                     FRESH, ""))
    return tuple(rows)


def _conflict(scope: str, key: str, day: date, stored: float, vendor: float,
              tolerance: float) -> ConflictRow:
    return ConflictRow(scope=scope, key=key, day=day, stored=float(stored),
                       vendor=float(vendor), delta=float(vendor) - float(stored),
                       tolerance=tolerance)


def _conflicts(scope: str, stored: Mapping[tuple[str, date], float],
               vendor: Mapping[tuple[str, date], float], *,
               tolerance: float, limit: int) -> tuple[ConflictRow, ...]:
    rows: list[ConflictRow] = []
    for (key, day), vendor_value in vendor.items():
        if (key, day) not in stored:
            continue
        stored_value = stored[(key, day)]
        scale = max(abs(stored_value), abs(vendor_value), 1e-12)
        if abs(vendor_value - stored_value) <= tolerance * scale:
            continue
        rows.append(_conflict(scope, str(key), day, stored_value, vendor_value,
                              tolerance))
        if len(rows) >= limit:
            break
    rows.sort(key=lambda row: (row.key, row.day))
    return tuple(rows)


def detect_price_conflicts(stored: Mapping[tuple[str, date], float],
                           vendor: Mapping[tuple[str, date], float], *,
                           tolerance: float = PRICE_REVISION_TOLERANCE,
                           limit: int = CONFLICT_LIMIT) -> tuple[ConflictRow, ...]:
    """Bar values where the vendor disagrees beyond the revision tolerance."""
    return _conflicts("price", stored, vendor, tolerance=tolerance, limit=limit)


def detect_fx_conflicts(stored: Mapping[tuple[str, date], float],
                        vendor: Mapping[tuple[str, date], float], *,
                        tolerance: float = FX_REVISION_TOLERANCE,
                        limit: int = CONFLICT_LIMIT) -> tuple[ConflictRow, ...]:
    """FX rates where the vendor disagrees beyond the tolerance (D-E: 1e-6)."""
    return _conflicts("fx", stored, vendor, tolerance=tolerance, limit=limit)


__all__ = [
    "CONFLICT_LIMIT", "ConflictRow", "DEFAULT_MAX_LAG_SESSIONS", "FRESH",
    "FRESHNESS_STATUSES", "FX_REVISION_TOLERANCE", "FreshnessRow", "STALE",
    "STALE_FX", "STALE_PRICE", "STALE_UNKNOWN", "UNKNOWN",
    "detect_fx_conflicts", "detect_price_conflicts", "series_freshness",
]
