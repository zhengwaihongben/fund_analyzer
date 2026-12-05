# -*- coding: utf-8 -*-
"""US market session resolver (Monitor-M1, spec §11 / §12).

One instant maps onto exactly one :class:`SessionState`.  The exchange wall
clock is always ``America/New_York`` (IANA DST); the caller's local timezone is
never consulted.  Holidays reuse the verified ``USCalendar`` table (2023–2027).
Early closes come from the built-in :data:`us_early_closes` table:

#: 來源：NYSE 1:00 p.m. early-close 公告（逐筆核對；未確認的年份寧可漏列）
#: https://www.nyse.com/markets/hours-calendars

Every early-close date carries both the date and the 13:00 close time.  A year
without table entries is **not** extrapolated: ``calendar_source`` records
``early-close-table-missing:<year>``.

Nasdaq 23/5 (from 2026-12-06 21:00 ET)
--------------------------------------
The US venues run a 23-hour day: overnight 21:00-04:00, pre 04:00-09:30,
regular 09:30-16:00, post 16:00-20:00 and an industry-wide pause 20:00-21:00.
The rule is **gated per instant** by :data:`OVERNIGHT_EFFECTIVE_FROM`; anything
before it keeps the M1 answer bit-for-bit, because point-in-time backtests must
stay reproducible.  The official closing price is still the 16:00 auction, so
the NAV anchor does not move — only the "is a session running right now?" and
"which trade date does this timestamp belong to?" questions change.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from zoneinfo import ZoneInfo

from fa.config import US_OVERNIGHT_ENABLED, US_OVERNIGHT_FROM
from fa.utils.calendars import CalendarCoverage, calendar_coverage, get_calendar

MARKET_US = "US"
EXCHANGE_TIMEZONE = "America/New_York"
PRE_MARKET_START = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE_AT = time(13, 0)
POST_MARKET_END = time(20, 0)
#: 23/5：隔夜 session 的開盤壁鐘（ET）。11 月-3 月是 EST，其餘 EDT。
OVERNIGHT_START = time(21, 0)
#: 23/5：交易所維護空窗起點（= post-market 結束），PAUSE 覆蓋 [20:00, 21:00)。
PAUSE_START = POST_MARKET_END

#: Normal refresh cadence (seconds).  CLOSED/HOLIDAY/UNKNOWN back off (D4).
DEFAULT_REFRESH_SECONDS = 60
IDLE_REFRESH_SECONDS = 300


def _parse_overnight_from(text: str) -> datetime:
    """Parse ``FA_US_OVERNIGHT_FROM`` into the UTC instant 23/5 starts.

    Accepts a full ISO-8601 timestamp (a naive value is read as exchange wall
    clock) or a bare date, which means that day's 21:00 ET — the first
    overnight open.  A malformed value falls back to the documented
    ``2026-12-06 21:00 ET`` default instead of silently disabling the rule
    (the gate is the one thing that must never be lost by accident).
    """
    exchange = ZoneInfo(EXCHANGE_TIMEZONE)
    raw = str(text or "").strip()
    if "T" not in raw and " " not in raw:
        raw = f"{raw}T21:00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        parsed = datetime(2026, 12, 6, 21, 0)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=exchange)
    return parsed.astimezone(timezone.utc)


#: 23/5 生效瞬間（UTC）。早於此瞬間的 instant 完全走 M1 舊邏輯。
OVERNIGHT_EFFECTIVE_FROM = _parse_overnight_from(US_OVERNIGHT_FROM)

#: NYSE early-close dates with their 1:00 p.m. close (2023–2027 only).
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
    # 2027：4 July 是週日（07-05 為補假），依 2021 先例週五提前收盤；
    # 12-24 本身就是聖誕補假日，因此 2027 沒有聖誕夜早收。
    date(2027, 7, 2): EARLY_CLOSE_AT,      # Independence Day eve (holiday 07-05)
    date(2027, 11, 26): EARLY_CLOSE_AT,    # day after Thanksgiving
}

_ACTIVE_STATES = frozenset({
    "PRE_MARKET",
    "REGULAR_SESSION",
    "EARLY_CLOSE",
    "POST_MARKET",
    "OVERNIGHT",
})


class SessionState(str, Enum):
    PRE_MARKET = "PRE_MARKET"
    REGULAR_SESSION = "REGULAR_SESSION"
    POST_MARKET = "POST_MARKET"
    CLOSED = "CLOSED"
    HOLIDAY = "HOLIDAY"
    EARLY_CLOSE = "EARLY_CLOSE"
    UNKNOWN = "UNKNOWN"
    #: 23/5 隔夜 session（21:00-04:00 ET）。21:00-24:00 的成交歸下一個交易日。
    OVERNIGHT = "OVERNIGHT"
    #: 23/5 維護空窗（20:00-21:00 ET）：沒有交易，但也還沒到下一個交易日。
    PAUSE = "PAUSE"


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
            "trade_date": self.trade_date.isoformat(),
            "session_state": self.session_state.value,
            "session_open_at": _iso(self.session_open_at),
            "session_close_at": _iso(self.session_close_at),
            "is_holiday": self.is_holiday,
            "is_early_close": self.is_early_close,
            "resolved_at": self.resolved_at.isoformat(),
            "calendar_source": self.calendar_source,
            "refresh_interval_seconds": self.refresh_interval_seconds,
        }

    @property
    def trade_date(self) -> date:
        """Nasdaq 23/5 trade date this session belongs to.

        The overnight session that *opens* at 21:00 ET is labelled with the next
        trade date; its 00:00-04:00 tail keeps the date it actually trades in.
        The pause belongs to the session that opens right after it.

        Derived from :attr:`session_open_at` on purpose: ``MarketSession`` is a
        frozen 11-field record (``tests/test_market_session.py`` pins the field
        count), so the new datum is a read-only view rather than a twelfth
        dataclass field.  Before 23/5 this always equals ``session_date``.
        """
        if (
            self.session_state is SessionState.OVERNIGHT
            and self.session_open_at is not None
        ):
            opened = self.session_open_at.astimezone(
                ZoneInfo(EXCHANGE_TIMEZONE)).date()
            return opened + timedelta(days=1)
        if self.session_state is SessionState.PAUSE:
            return _next_trading_day(self.session_date)
        return self.session_date


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC 或 exchange timezone）")
    return instant


def _overnight_live(instant: datetime) -> bool:
    """True when 23/5 semantics apply to ``instant`` (never true for history)."""
    if not US_OVERNIGHT_ENABLED:
        return False
    return instant.astimezone(timezone.utc) >= OVERNIGHT_EFFECTIVE_FROM


def _next_trading_day(day: date, calendar=None) -> date:
    """First trading day strictly after ``day`` (weekend/holiday tolerant)."""
    if calendar is None:
        calendar = get_calendar(MARKET_US)
    cursor = day + timedelta(days=1)
    for _ in range(10):  # 超過一週沒有交易日只可能是日曆壞了，別無限迴圈
        if calendar.is_trading_day(cursor):
            return cursor
        cursor += timedelta(days=1)
    return cursor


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


def trade_date_for(instant: datetime, *, calendar=None) -> date:
    """Trade date that a timestamp taken at ``instant`` belongs to.

    Single source of truth: this delegates to :meth:`MarketSession.trade_date`
    so ``resolve_session()`` and ``trade_date_for()`` can never disagree.  That
    matters for the 23/5 boundary states: ``PAUSE`` already belongs to the next
    trading day, a Friday night belongs to no later day at all (``CLOSED``, no
    roll into next week), and the 00:00-04:00 overnight tail keeps its own
    exchange day.

    Before :data:`OVERNIGHT_EFFECTIVE_FROM` the answer is exactly the exchange
    calendar day — the pre-23/5 value every existing caller already assumed, so
    ``bar_trading_date`` keeps its old output for all history.
    """
    instant = _require_aware(instant, "trade_date_for")
    return resolve_session(instant, calendar=calendar).trade_date


def _utc_instant(day: date, wall: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, wall, tzinfo=tz).astimezone(timezone.utc)


def _state_window(
    state: SessionState,
    day: date,
    wall: time,
    *,
    tz: ZoneInfo,
    close_at: time,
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
    if state is SessionState.OVERNIGHT:
        if wall >= OVERNIGHT_START:
            # 21:00-24:00：今晚開的 session，服務下一個交易日。
            return (
                _utc_instant(day, OVERNIGHT_START, tz),
                _utc_instant(day + timedelta(days=1), PRE_MARKET_START, tz),
            )
        # 00:00-04:00：前一晚 21:00 開的 session 尾巴。
        return (
            _utc_instant(day - timedelta(days=1), OVERNIGHT_START, tz),
            _utc_instant(day, PRE_MARKET_START, tz),
        )
    if state is SessionState.PAUSE:
        return _utc_instant(day, PAUSE_START, tz), _utc_instant(day, OVERNIGHT_START, tz)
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

    overnight = _overnight_live(instant)
    next_day = day + timedelta(days=1)

    if not calendar.is_trading_day(day):
        # 23/5 唯一一個「開在非交易日上」的 session：週日 21:00 ET，服務週一。
        # 判準是 trade date 是否為交易日，不是 wall-clock 日曆日。
        overnight_open = (
            overnight and wall >= OVERNIGHT_START and calendar.is_trading_day(next_day)
        )
        if not overnight_open:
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
        state = SessionState.OVERNIGHT
        is_early = False
        close_at = REGULAR_CLOSE
    else:
        early_at = us_early_closes.get(day)
        is_early = early_at is not None
        close_at = early_at or REGULAR_CLOSE

        if wall < PRE_MARKET_START:
            # 00:00-04:00：23/5 的隔夜尾巴（前一晚 21:00 開的 session）。
            state = SessionState.OVERNIGHT if overnight else SessionState.CLOSED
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
        elif overnight and wall < OVERNIGHT_START and calendar.is_trading_day(next_day):
            # 23/5 維護空窗只存在「今晚 21:00 真的會開盤」的那些晚上，也就是
            # 週一至週四 20:00-20:59。週五晚上（本週最後一場已收，下次開盤是
            # 週日 21:00）與長假前一晚（隔天不是交易日，21:00 不會開）一律
            # CLOSED，否則 LAST_KNOWN/「維護空窗」文案會誤導。
            state = SessionState.PAUSE
        elif overnight and calendar.is_trading_day(next_day):
            # 21:00-24:00 的成交歸下一個交易日；週五晚上沒有下一個交易日。
            state = SessionState.OVERNIGHT
        else:
            state = SessionState.CLOSED

    open_at, close_instant = _state_window(state, day, wall, tz=tz, close_at=close_at)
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
    "OVERNIGHT_EFFECTIVE_FROM",
    "OVERNIGHT_START",
    "PAUSE_START",
    "POST_MARKET_END",
    "PRE_MARKET_START",
    "REGULAR_CLOSE",
    "REGULAR_OPEN",
    "SessionState",
    "calendar_coverage_for",
    "resolve_session",
    "trade_date_for",
    "us_early_closes",
]
