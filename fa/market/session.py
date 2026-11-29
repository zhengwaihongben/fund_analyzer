# -*- coding: utf-8 -*-
"""US market session resolver (Monitor-M1, spec §11 / §12).

One instant maps onto exactly one :class:`SessionState`.  The exchange wall
clock is always ``America/New_York`` (IANA DST); the caller's local timezone is
never consulted.  Holidays reuse the verified ``USCalendar`` table (2023–2026).
Early closes come from the built-in :data:`us_early_closes` table:

#: 來源：NYSE 1:00 p.m. early-close 公告（逐筆核對；未確認的年份寧可漏列）
#: https://www.nyse.com/markets/hours-calendars

Every early-close date carries both the date and the 13:00 close time.  A year
without table entries is **not** extrapolated: ``calendar_source`` records
``early-close-table-missing:<year>``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from zoneinfo import ZoneInfo

from fa.utils.calendars import CalendarCoverage, calendar_coverage, get_calendar

MARKET_US = "US"
EXCHANGE_TIMEZONE = "America/New_York"
PRE_MARKET_START = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE_AT = time(13, 0)
POST_MARKET_END = time(20, 0)

#: Normal refresh cadence (seconds).  CLOSED/HOLIDAY/UNKNOWN back off (D4).
DEFAULT_REFRESH_SECONDS = 60
IDLE_REFRESH_SECONDS = 300

#: NYSE early-close dates with their 1:00 p.m. close (2023–2026 only).
us_early_closes: dict[date, time] = {
    # 2023
    date(2023, 7, 3): EARLY_CLOSE_AT,      # Independence Day eve
    date(2023, 11, 24): EARLY_CLOSE_AT,    # day after Thanksgiving
    date(2023, 12, 22): EARLY_CLOSE_AT,    # Christmas eve (observed Friday)
    # 2024
    date(2024, 7, 3): EARLY_CLOSE_AT,
    date(2024, 11, 29): EARLY_CLOSE_AT,
    date(2024, 12, 24): EARLY_CLOSE_AT,
    # 2025
    date(2025, 7, 3): EARLY_CLOSE_AT,
    date(2025, 11, 28): EARLY_CLOSE_AT,
    date(2025, 12, 24): EARLY_CLOSE_AT,
    # 2026
    date(2026, 11, 27): EARLY_CLOSE_AT,
    date(2026, 12, 24): EARLY_CLOSE_AT,
}

_ACTIVE_STATES = frozenset({
    "PRE_MARKET",
    "REGULAR_SESSION",
    "EARLY_CLOSE",
    "POST_MARKET",
})


class SessionState(str, Enum):
    PRE_MARKET = "PRE_MARKET"
    REGULAR_SESSION = "REGULAR_SESSION"
    POST_MARKET = "POST_MARKET"
    CLOSED = "CLOSED"
    HOLIDAY = "HOLIDAY"
    EARLY_CLOSE = "EARLY_CLOSE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class MarketSession:
    """One resolved US session window (all instants are UTC aware)."""

    market: str
    exchange_timezone: str
    session_date: date
    session_state: SessionState
    session_open_at: datetime | None
    session_close_at: datetime | None
    is_holiday: bool
    is_early_close: bool
    resolved_at: datetime
    calendar_source: str
    refresh_interval_seconds: int

    def to_dict(self) -> dict:
        def _iso(value: datetime | None) -> str | None:
            return value.isoformat() if value is not None else None

        return {
            "market": self.market,
            "exchange_timezone": self.exchange_timezone,
            "session_date": self.session_date.isoformat(),
            "session_state": self.session_state.value,
            "session_open_at": _iso(self.session_open_at),
            "session_close_at": _iso(self.session_close_at),
            "is_holiday": self.is_holiday,
            "is_early_close": self.is_early_close,
            "resolved_at": self.resolved_at.isoformat(),
            "calendar_source": self.calendar_source,
            "refresh_interval_seconds": self.refresh_interval_seconds,
        }


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC 或 exchange timezone）")
    return instant


def _local_calendar_source(calendar) -> str:
    years = sorted(int(year) for year in getattr(calendar, "supported_years", ()))
    holiday_part = (
        f"fa.utils.calendars.USCalendar({years[0]}-{years[-1]})" if years else "USCalendar(unknown)"
    )
    early_years = sorted({day.year for day in us_early_closes})
    early_part = (
        f"us_early_closes({early_years[0]}-{early_years[-1]})"
        if early_years else "us_early_closes(unknown)"
    )
    return f"{holiday_part}+{early_part}"


def calendar_coverage_for(day: date, *, calendar=None) -> CalendarCoverage:
    """Verified-table coverage for a single exchange date (UI: 「日曆只到 2026」)."""
    if calendar is None:
        calendar = get_calendar(MARKET_US)
    return calendar_coverage(calendar, day, day)


def _utc_instant(day: date, wall: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, wall, tzinfo=tz).astimezone(timezone.utc)


def _state_window(
    state: SessionState, day: date, *, tz: ZoneInfo, close_at: time
) -> tuple[datetime | None, datetime | None]:
    if state is SessionState.PRE_MARKET:
        return _utc_instant(day, PRE_MARKET_START, tz), _utc_instant(day, REGULAR_OPEN, tz)
    if state is SessionState.REGULAR_SESSION:
        return _utc_instant(day, REGULAR_OPEN, tz), _utc_instant(day, close_at, tz)
    if state is SessionState.EARLY_CLOSE:
        # The state covers the post-early-close window [13:00, 16:00) itself.
        return _utc_instant(day, close_at, tz), _utc_instant(day, REGULAR_CLOSE, tz)
    if state is SessionState.POST_MARKET:
        return _utc_instant(day, close_at, tz), _utc_instant(day, POST_MARKET_END, tz)
    return None, None


def resolve_session(
    instant: datetime,
    *,
    market: str = MARKET_US,
    calendar=None,
    now: datetime | None = None,
) -> MarketSession:
    """Resolve the US session state for ``instant`` (tz-aware).

    ``now`` is only the source of ``resolved_at``; it never takes part in the
    session decision, so tests can pin a fixed instant.
    """
    instant = _require_aware(instant, "resolve_session")
    if market != MARKET_US:
        raise ValueError(f"M1 只支援美股 session（收到 {market!r}）")
    if calendar is None:
        calendar = get_calendar(MARKET_US)
    resolved_at = now if now is not None else datetime.now(timezone.utc)
    resolved_at = _require_aware(resolved_at, "now").astimezone(timezone.utc)

    tz = ZoneInfo(EXCHANGE_TIMEZONE)
    local = instant.astimezone(tz)
    day = local.date()
    wall = local.time()
    source = _local_calendar_source(calendar)

    coverage = calendar_coverage(calendar, day, day)
    if not coverage.covered:
        source = f"{source}+unsupported-year:{day.year}"
        return MarketSession(
            market=MARKET_US,
            exchange_timezone=EXCHANGE_TIMEZONE,
            session_date=day,
            session_state=SessionState.UNKNOWN,
            session_open_at=None,
            session_close_at=None,
            is_holiday=False,
            is_early_close=False,
            resolved_at=resolved_at,
            calendar_source=source,
            refresh_interval_seconds=IDLE_REFRESH_SECONDS,
        )

    if day.year not in {value.year for value in us_early_closes}:
        source = f"{source}+early-close-table-missing:{day.year}"

    if not calendar.is_trading_day(day):
        holidays = getattr(calendar, "holidays", {}) or {}
        is_holiday = day in holidays.get(day.year, frozenset())
        return MarketSession(
            market=MARKET_US,
            exchange_timezone=EXCHANGE_TIMEZONE,
            session_date=day,
            session_state=SessionState.HOLIDAY if is_holiday else SessionState.CLOSED,
            session_open_at=None,
            session_close_at=None,
            is_holiday=is_holiday,
            is_early_close=False,
            resolved_at=resolved_at,
            calendar_source=source,
            refresh_interval_seconds=IDLE_REFRESH_SECONDS,
        )

    early_at = us_early_closes.get(day)
    is_early = early_at is not None
    close_at = early_at or REGULAR_CLOSE

    if wall < PRE_MARKET_START:
        state = SessionState.CLOSED
    elif wall < REGULAR_OPEN:
        state = SessionState.PRE_MARKET
    elif wall < close_at:
        state = SessionState.REGULAR_SESSION
    elif is_early and wall < REGULAR_CLOSE:
        # Captain ruling A1 (2026-11-29): on a half day EARLY_CLOSE covers
        # [13:00, 16:00) — "the early close happened, the normal close has not
        # arrived yet".  The morning stays REGULAR_SESSION and 16:00 onward is
        # POST_MARKET, so both the 13:00 acceptance instant and the post-close
        # quotes keep their documented session state.
        state = SessionState.EARLY_CLOSE
    elif wall < POST_MARKET_END:
        state = SessionState.POST_MARKET
    else:
        state = SessionState.CLOSED

    open_at, close_instant = _state_window(state, day, tz=tz, close_at=close_at)
    refresh = (
        DEFAULT_REFRESH_SECONDS if state.value in _ACTIVE_STATES else IDLE_REFRESH_SECONDS
    )
    return MarketSession(
        market=MARKET_US,
        exchange_timezone=EXCHANGE_TIMEZONE,
        session_date=day,
        session_state=state,
        session_open_at=open_at,
        session_close_at=close_instant,
        is_holiday=False,
        is_early_close=is_early,
        resolved_at=resolved_at,
        calendar_source=source,
        refresh_interval_seconds=refresh,
    )


__all__ = [
    "DEFAULT_REFRESH_SECONDS",
    "EARLY_CLOSE_AT",
    "EXCHANGE_TIMEZONE",
    "IDLE_REFRESH_SECONDS",
    "MARKET_US",
    "MarketSession",
    "POST_MARKET_END",
    "PRE_MARKET_START",
    "REGULAR_CLOSE",
    "REGULAR_OPEN",
    "SessionState",
    "calendar_coverage_for",
    "resolve_session",
    "us_early_closes",
]
