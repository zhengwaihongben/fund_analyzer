# -*- coding: utf-8 -*-
"""Multi-market session resolver and alignment helpers (Monitor-M6).

This module is deliberately additive: the US path delegates to
:func:`fa.market.session.resolve_session`, so every M1/M2/M5 behaviour (early
close, holidays, seven-state enum) is unchanged.  Other markets are resolved
from their own :class:`~fa.market.profiles.MarketProfile`; a lunch break is a
distinct phase (``LUNCH_BREAK``), never a silently merged regular session.

Rules that are load-bearing:

* exchange wall clock only — the machine timezone never participates;
* a market without a verified holiday table resolves to ``UNKNOWN``;
* a quote's freshness is looked up per market, never with the US 120 s limit;
* the reference price is always the previous *regular* close (or today's close
  after it completed), never a pre/post-market print;
* ``market_reference_instant`` returns the UTC instant of that close so FX can
  be aligned per market instead of one global US close.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from enum import Enum
from zoneinfo import ZoneInfo

from fa.data.providers import KIND_PRICE, PROVIDER_CAPABILITIES
from fa.market.profiles import (
    STATUS_BLOCKED,
    MarketProfile,
    get_market_profile,
    market_timezone,
)
from fa.market.quotes import (
    FRESHNESS_THRESHOLDS,
    MarketQuote,
    ReferencePrice,
    classify_quote,
)
from fa.market.session import (
    IDLE_REFRESH_SECONDS,
    DEFAULT_REFRESH_SECONDS,
    MarketSession,
    SessionState,
    resolve_session,
)
from fa.utils.calendars import calendar_coverage, get_calendar

#: Cross-market FX reference move that deserves a warning (6 hours).
FX_REFERENCE_SKEW_WARNING_SECONDS = 6 * 3600

ACTIVE_PHASES = frozenset({"PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE",
                           "POST_MARKET", "OVERNIGHT"})


class MarketPhase(str, Enum):
    """Phase of a market's trading day (``LUNCH_BREAK`` is M6-only)."""

    PRE_MARKET = "PRE_MARKET"
    REGULAR_SESSION = "REGULAR_SESSION"
    EARLY_CLOSE = "EARLY_CLOSE"
    LUNCH_BREAK = "LUNCH_BREAK"
    POST_MARKET = "POST_MARKET"
    # 23/5: the US venues add a 21:00-04:00 overnight session and a 20:00-21:00
    # industry pause.  Both are phases of an ordinary trading day, not CLOSED.
    OVERNIGHT = "OVERNIGHT"
    PAUSE = "PAUSE"
    CLOSED = "CLOSED"
    HOLIDAY = "HOLIDAY"
    UNKNOWN = "UNKNOWN"


_PHASE_TO_STATE = {
    MarketPhase.PRE_MARKET: SessionState.PRE_MARKET,
    MarketPhase.REGULAR_SESSION: SessionState.REGULAR_SESSION,
    MarketPhase.EARLY_CLOSE: SessionState.EARLY_CLOSE,
    MarketPhase.LUNCH_BREAK: SessionState.CLOSED,
    MarketPhase.POST_MARKET: SessionState.POST_MARKET,
    MarketPhase.OVERNIGHT: SessionState.OVERNIGHT,
    MarketPhase.PAUSE: SessionState.PAUSE,
    MarketPhase.CLOSED: SessionState.CLOSED,
    MarketPhase.HOLIDAY: SessionState.HOLIDAY,
    MarketPhase.UNKNOWN: SessionState.UNKNOWN,
}

#: Conservative fallback for blocked/unprofiled markets: never shorter than US.
_DEFAULT_FRESHNESS = {
    "PRE_MARKET": 300,
    "REGULAR_SESSION": 300,
    "EARLY_CLOSE": 300,
    "POST_MARKET": 300,
    "CLOSED": 86400,
    "HOLIDAY": 86400,
    "UNKNOWN": 900,
}

#: One minute of slack on top of the provider's declared quote delay (M6-E).
_DELAY_SLACK_SECONDS = 60

#: Markets whose regular-session window is derived from the provider's delay.
_DELAY_DERIVED_MARKETS = frozenset({"HK", "JP"})

#: Documented fallback when no price capability declares the market (M6-E):
#: the provider's 15-minute delay plus one minute of slack, kept identical to
#: the pre-M6 hard-coded value so behaviour does not change silently.
_FALLBACK_DELAY_MINUTES = 15


def _provider_delay_minutes(market: str) -> int | None:
    """Price provider's declared delay for ``market``, or ``None``."""
    for capability in PROVIDER_CAPABILITIES:
        if capability.kind == KIND_PRICE and market in capability.markets:
            return capability.delay_minutes
    return None


def freshness_threshold(market: str) -> dict[str, int]:
    """Per-market stale thresholds (seconds), derived from provider capability.

    M6-E: HK/JP regular-session limits are ``delay_minutes * 60 + 60``; they are
    never hard-coded.  A market with no declared price capability falls back to
    the documented 15-minute assumption (HK/JP) or the conservative defaults.
    """
    key = (market or "").upper()
    base = dict(_DEFAULT_FRESHNESS)
    if key == "US":
        return dict(FRESHNESS_THRESHOLDS)
    if key in _DELAY_DERIVED_MARKETS:
        delay = _provider_delay_minutes(key)
        if delay is None or delay <= 0:
            delay = _FALLBACK_DELAY_MINUTES
        base["REGULAR_SESSION"] = delay * 60 + _DELAY_SLACK_SECONDS
    return base


#: Per-market stale thresholds (seconds).  Kept as a public mapping for callers
#: that look a market up by name; the values are derived above, not literal.
MARKET_FRESHNESS_THRESHOLDS: dict[str, dict[str, int]] = {
    market: freshness_threshold(market) for market in ("US", "HK", "JP")
}


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC 或 exchange timezone）")
    return instant.astimezone(timezone.utc)


@dataclass(frozen=True)
class MultiMarketSession:
    """One resolved market session (all instants are UTC aware)."""

    market: str
    exchange_timezone: str
    session_date: date
    phase: MarketPhase
    session_state: SessionState
    session_open_at: datetime | None
    session_close_at: datetime | None
    is_holiday: bool
    is_early_close: bool
    is_lunch_break: bool
    resolved_at: datetime
    calendar_source: str
    calendar_verified: bool
    refresh_interval_seconds: int
    windows_utc: tuple[tuple[datetime, datetime], ...] = ()
    status: str = "live"
    #: 23/5: the trade date a quote in this phase belongs to (US only).  The
    #: 21:00-24:00 overnight book belongs to the *next* trade date.
    trade_date: date | None = None

    @property
    def is_active(self) -> bool:
        return self.phase.value in ACTIVE_PHASES

    def to_dict(self) -> dict:
        def _iso(value: datetime | None) -> str | None:
            return value.isoformat() if value is not None else None

        return {
            "market": self.market,
            "exchange_timezone": self.exchange_timezone,
            "session_date": self.session_date.isoformat(),
            "trade_date": (
                self.trade_date.isoformat() if self.trade_date is not None else None
            ),
            "session_state": self.session_state.value,
            "phase": self.phase.value,
            "session_open_at": _iso(self.session_open_at),
            "session_close_at": _iso(self.session_close_at),
            "is_holiday": self.is_holiday,
            "is_early_close": self.is_early_close,
            "is_lunch_break": self.is_lunch_break,
            "resolved_at": self.resolved_at.isoformat(),
            "calendar_source": self.calendar_source,
            "calendar_verified": self.calendar_verified,
            "refresh_interval_seconds": self.refresh_interval_seconds,
            "windows_utc": [
                [_iso(start), _iso(end)] for start, end in self.windows_utc
            ],
            "status": self.status,
        }


def _calendar_source(calendar, profile: MarketProfile, extra: str = "") -> str:
    years = sorted(int(year) for year in getattr(calendar, "supported_years", ()))
    span = f"{years[0]}-{years[-1]}" if years else "unknown"
    source = f"fa.utils.calendars.{type(calendar).__name__}({span})"
    source += f"+{profile.market.lower()}-session"
    if profile.has_lunch_break:
        source += "+lunch-break"
    if extra:
        source += f"+{extra}"
    return source


def _us_session(base: MarketSession, profile: MarketProfile) -> MultiMarketSession:
    phase = MarketPhase(base.session_state.value)
    return MultiMarketSession(
        market=profile.market,
        exchange_timezone=base.exchange_timezone,
        session_date=base.session_date,
        phase=phase,
        session_state=base.session_state,
        session_open_at=base.session_open_at,
        session_close_at=base.session_close_at,
        is_holiday=base.is_holiday,
        is_early_close=base.is_early_close,
        is_lunch_break=False,
        resolved_at=base.resolved_at,
        calendar_source=base.calendar_source,
        calendar_verified="unsupported-year:" not in base.calendar_source,
        refresh_interval_seconds=base.refresh_interval_seconds,
        trade_date=base.trade_date,
        status=profile.status,
    )


def _utc(day: date, wall: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, wall, tzinfo=tz).astimezone(timezone.utc)


def _effective_windows(
    profile: MarketProfile, day: date
) -> tuple[tuple[time, time], ...]:
    windows = list(profile.session_windows)
    early = profile.early_closes.get(day)
    if early is not None and windows:
        start, end = windows[-1]
        if start <= early < end:
            windows[-1] = (start, early)
    return tuple(windows)


def resolve_market_session(
    instant: datetime,
    market: str,
    *,
    calendar=None,
    now: datetime | None = None,
) -> MultiMarketSession:
    """Resolve ``market``'s session at ``instant`` (tz-aware, never local time)."""
    instant = _require_aware(instant, "resolve_market_session")
    profile = get_market_profile(market)
    if profile is None:
        raise ValueError(f"M6 不認識市場 {market!r}（沒有獨立時區/session 定義）")

    # The US path is the frozen M1 implementation — do not duplicate its rules.
    if profile.market == "US":
        return _us_session(
            resolve_session(instant, calendar=calendar, now=now), profile
        )

    if calendar is None:
        calendar = get_calendar(profile.calendar_market)
    resolved_at = now if now is not None else datetime.now(timezone.utc)
    resolved_at = _require_aware(resolved_at, "now")

    tz = ZoneInfo(profile.exchange_timezone)
    local = instant.astimezone(tz)
    day = local.date()
    wall = local.time()

    coverage = calendar_coverage(calendar, day, day)
    if not coverage.covered:
        extra = "calendar-fallback" if coverage.fallback_calendar else (
            f"unsupported-year:{day.year}")
        return MultiMarketSession(
            market=profile.market,
            exchange_timezone=profile.exchange_timezone,
            session_date=day,
            phase=MarketPhase.UNKNOWN,
            session_state=SessionState.UNKNOWN,
            session_open_at=None,
            session_close_at=None,
            is_holiday=False,
            is_early_close=False,
            is_lunch_break=False,
            resolved_at=resolved_at,
            calendar_source=_calendar_source(calendar, profile, extra),
            calendar_verified=False,
            refresh_interval_seconds=IDLE_REFRESH_SECONDS,
            status=profile.status,
        )

    source = _calendar_source(calendar, profile)
    if not calendar.is_trading_day(day):
        holidays = getattr(calendar, "holidays", {}) or {}
        is_holiday = day in holidays.get(day.year, frozenset())
        return MultiMarketSession(
            market=profile.market,
            exchange_timezone=profile.exchange_timezone,
            session_date=day,
            phase=MarketPhase.HOLIDAY if is_holiday else MarketPhase.CLOSED,
            session_state=(
                SessionState.HOLIDAY if is_holiday else SessionState.CLOSED),
            session_open_at=None,
            session_close_at=None,
            is_holiday=is_holiday,
            is_early_close=False,
            is_lunch_break=False,
            resolved_at=resolved_at,
            calendar_source=source,
            calendar_verified=True,
            refresh_interval_seconds=IDLE_REFRESH_SECONDS,
            status=profile.status,
        )

    windows = _effective_windows(profile, day)
    is_early = windows[-1][1] != profile.regular_close
    if is_early:
        source += f"+early-close:{day.isoformat()}"
    windows_utc = tuple(
        (_utc(day, start, tz), _utc(day, end, tz)) for start, end in windows
    )

    phase = MarketPhase.CLOSED
    open_at: datetime | None = None
    close_at: datetime | None = None

    pre = profile.pre_market
    if pre is not None and pre[0] <= wall < windows[0][0]:
        phase = MarketPhase.PRE_MARKET
        open_at, close_at = _utc(day, pre[0], tz), _utc(day, windows[0][0], tz)
    else:
        for index, (start, end) in enumerate(windows):
            if start <= wall < end:
                phase = MarketPhase.REGULAR_SESSION
                open_at, close_at = _utc(day, start, tz), _utc(day, end, tz)
                break
        else:
            for index in range(len(windows) - 1):
                if windows[index][1] <= wall < windows[index + 1][0]:
                    phase = MarketPhase.LUNCH_BREAK
                    open_at = _utc(day, windows[index + 1][0], tz)
                    close_at = _utc(day, windows[index + 1][1], tz)
                    break
            else:
                post = profile.post_market
                if (post is not None and windows[-1][1] <= wall < post[1]
                        and not is_early):
                    phase = MarketPhase.POST_MARKET
                    open_at = _utc(day, windows[-1][1], tz)
                    close_at = _utc(day, post[1], tz)

    state = _PHASE_TO_STATE[phase]
    refresh = (DEFAULT_REFRESH_SECONDS if phase.value in ACTIVE_PHASES
               else IDLE_REFRESH_SECONDS)
    return MultiMarketSession(
        market=profile.market,
        exchange_timezone=profile.exchange_timezone,
        session_date=day,
        phase=phase,
        session_state=state,
        session_open_at=open_at,
        session_close_at=close_at,
        is_holiday=False,
        is_early_close=is_early,
        is_lunch_break=phase is MarketPhase.LUNCH_BREAK,
        resolved_at=resolved_at,
        calendar_source=source,
        calendar_verified=True,
        refresh_interval_seconds=refresh,
        windows_utc=windows_utc,
        status=profile.status,
    )


def resolve_market_sessions(
    instant: datetime, markets, *, now: datetime | None = None
) -> dict[str, MultiMarketSession]:
    """Resolve several markets at the same instant (one dict, sorted keys)."""
    return {
        str(market): resolve_market_session(instant, str(market), now=now)
        for market in sorted({str(item) for item in markets if str(item)})
    }


def unknown_market_session(
    now: datetime, market: str, *, reason: str = "unknown-market"
) -> MultiMarketSession:
    """UNKNOWN session for a label with no independent definition."""
    return MultiMarketSession(
        market=str(market or "").upper() or "?",
        exchange_timezone=market_timezone(market),
        session_date=_require_aware(now, "now").date(),
        phase=MarketPhase.UNKNOWN,
        session_state=SessionState.UNKNOWN,
        session_open_at=None,
        session_close_at=None,
        is_holiday=False,
        is_early_close=False,
        is_lunch_break=False,
        resolved_at=_require_aware(now, "now"),
        calendar_source=f"m6-unknown-market:{reason}",
        calendar_verified=False,
        refresh_interval_seconds=IDLE_REFRESH_SECONDS,
        status=STATUS_BLOCKED,
    )


def quote_limits_for(market: str, session_state: str | None = None) -> dict[str, int]:
    """Stale thresholds for ``market`` (optionally narrowed to one state)."""
    profile = get_market_profile(market)
    key = profile.market if profile is not None else ""
    limits = dict(MARKET_FRESHNESS_THRESHOLDS.get(key, _DEFAULT_FRESHNESS))
    if session_state is not None:
        return {session_state: limits.get(session_state,
                                          limits["UNKNOWN"])}
    return limits


def classify_quote_for_market(
    quote: MarketQuote,
    *,
    session: MultiMarketSession,
    now: datetime,
    thresholds=None,
) -> MarketQuote:
    """Classify with the market's own thresholds (never the US 120 s rule)."""
    limits = quote_limits_for(session.market)
    if thresholds:
        limits.update(thresholds)
    return classify_quote(quote, session=session, now=now, thresholds=limits)


def reference_price_for(
    session: MultiMarketSession, *, calendar=None
) -> ReferencePrice | None:
    """Reference regular close for a multi-market session (§12.4).

    ``None`` when the market has no verified calendar — a reference price
    computed from a weekend-only rule would be a fabricated close.
    """
    if not session.calendar_verified:
        return None
    profile = get_market_profile(session.market)
    if profile is None:
        return None
    if calendar is None:
        calendar = get_calendar(profile.calendar_market)
    day = session.session_date
    phase = session.phase

    if phase is MarketPhase.PAUSE:
        # 20:00-21:00 on a trading day: today's regular close has printed.
        return ReferencePrice(
            session_date=day,
            price_date=day,
            reference_type="today_regular_close",
            is_last_known=False,
        )
    if phase is MarketPhase.OVERNIGHT:
        # 23/5: the 21:00-24:00 book belongs to the next trade date and its
        # reference is the close that has just printed; the after-midnight tail
        # still measures against the previous close.
        trade_date = session.trade_date
        if (trade_date is not None and trade_date > day
                and calendar.is_trading_day(day)):
            return ReferencePrice(
                session_date=day,
                price_date=day,
                reference_type="today_regular_close",
                is_last_known=False,
            )
        return ReferencePrice(
            session_date=day,
            price_date=calendar.previous_trading_day(day),
            reference_type="previous_regular_close",
            is_last_known=False,
        )
    if phase in (MarketPhase.PRE_MARKET, MarketPhase.REGULAR_SESSION,
                 MarketPhase.LUNCH_BREAK):
        return ReferencePrice(
            session_date=day,
            price_date=calendar.previous_trading_day(day),
            reference_type="previous_regular_close",
            is_last_known=False,
        )
    if phase in (MarketPhase.EARLY_CLOSE, MarketPhase.POST_MARKET):
        return ReferencePrice(
            session_date=day,
            price_date=day,
            reference_type="today_regular_close",
            is_last_known=False,
        )
    return ReferencePrice(
        session_date=day,
        price_date=calendar.previous_trading_day(day),
        reference_type="last_completed_close",
        is_last_known=True,
    )


def market_reference_instant(
    session: MultiMarketSession, *, calendar=None
) -> datetime | None:
    """UTC instant of the reference close used for this market's FX alignment."""
    reference = reference_price_for(session, calendar=calendar)
    if reference is None:
        return None
    profile = get_market_profile(session.market)
    if profile is None:
        return None
    close_wall = profile.early_closes.get(
        reference.price_date, profile.regular_close)
    tz = ZoneInfo(profile.exchange_timezone)
    return datetime.combine(reference.price_date, close_wall, tzinfo=tz).astimezone(
        timezone.utc)


def fx_reference_skew_seconds(reference_by_market) -> int | None:
    """Largest difference between per-market reference instants (seconds)."""
    instants = [value for value in (reference_by_market or {}).values()
                if isinstance(value, datetime)]
    if len(instants) < 2:
        return None
    return int((max(instants) - min(instants)).total_seconds())


__all__ = [
    "ACTIVE_PHASES",
    "FX_REFERENCE_SKEW_WARNING_SECONDS",
    "MARKET_FRESHNESS_THRESHOLDS",
    "MarketPhase",
    "MultiMarketSession",
    "classify_quote_for_market",
    "fx_reference_skew_seconds",
    "freshness_threshold",
    "market_reference_instant",
    "quote_limits_for",
    "reference_price_for",
    "resolve_market_session",
    "resolve_market_sessions",
    "unknown_market_session",
]
