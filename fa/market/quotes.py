# -*- coding: utf-8 -*-
"""Quote model, freshness thresholds and reference price (Monitor-M1 §12).

``quote_age_seconds`` deliberately ignores ``fetched_at``: a quote is only as
fresh as its exchange ``market_timestamp``.  CLOSED/HOLIDAY quotes stay
``last_known`` even when the age is inside the threshold; they are never shown
as ``fresh``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Iterable, Mapping

from fa.market.session import MarketSession, SessionState
from fa.utils.calendars import get_calendar

QUOTE_TYPES = ("trade", "minute_bar", "bid_ask", "provider_close")
QUALITY_STATUSES = ("fresh", "stale", "missing", "invalid", "last_known")

FRESHNESS_THRESHOLDS: dict[str, int] = {
    "PRE_MARKET": 900,
    "REGULAR_SESSION": 120,
    "EARLY_CLOSE": 300,
    "POST_MARKET": 300,
    # 23/5: the overnight session trades continuously, so a quote ages on the
    # same fifteen-minute scale as the pre-market.  The 20:00-21:00 industry
    # pause trades nothing and is as cold as a closed market.
    "OVERNIGHT": 900,
    "PAUSE": 86400,
    "CLOSED": 86400,
    "HOLIDAY": 86400,
    "UNKNOWN": 900,
}
#: Warn when the snapshot spans more than fifteen minutes of quotes.
QUOTE_SPREAD_WARNING_SECONDS = 900

#: Session states whose quotes are never "live" (D3/D7).  The overnight session
#: is deliberately absent (its book is live); the maintenance pause is a real
#: no-trading window, so its quotes stay "last known" like a closed market.
LAST_KNOWN_STATES = frozenset({"CLOSED", "HOLIDAY", "UNKNOWN", "PAUSE"})

#: Monitor-M3 (M3-03, ruling M3-Q3): FX freshness is independent of the equity
#: session.  A 5-minute FX bar is fresh for 15 minutes and stale after 2 hours;
#: daily FX points are never upgraded past ``stale`` by their provider.
FX_FRESHNESS_THRESHOLDS: dict[str, int] = {
    "fresh": 900,
    "stale": 7200,
}


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC）")
    return instant.astimezone(timezone.utc)


@dataclass(frozen=True)
class MarketQuote:
    ticker: str
    provider_symbol: str
    market: str
    currency: str
    price: float | None
    bid: float | None
    ask: float | None
    volume: float | None
    market_timestamp: datetime | None
    available_at: datetime | None
    fetched_at: datetime
    session_state: str
    quote_type: str
    provider: str
    quote_age_seconds: int | None
    quality_status: str

    def __post_init__(self) -> None:
        if self.quote_type not in QUOTE_TYPES:
            raise ValueError(f"未知的 quote_type: {self.quote_type!r}")
        if self.market_timestamp is not None:
            _require_aware(self.market_timestamp, "market_timestamp")
        _require_aware(self.fetched_at, "fetched_at")
        if self.available_at is not None:
            _require_aware(self.available_at, "available_at")
        if self.quality_status not in QUALITY_STATUSES:
            raise ValueError(f"未知的 quality_status: {self.quality_status!r}")


@dataclass(frozen=True)
class IntradayBar:
    ticker: str
    provider_symbol: str
    start: datetime
    end: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None
    session_state: str
    quote_type: str
    provider: str


@dataclass(frozen=True)
class ReferencePrice:
    session_date: date
    price_date: date
    reference_type: str
    is_last_known: bool


def quote_age_seconds(market_timestamp: datetime | None, *, now: datetime) -> int | None:
    """Age of a quote in seconds: ``now (UTC) - market_timestamp``.

    ``fetched_at`` never participates.  A missing timestamp yields ``None``.
    """
    if market_timestamp is None:
        return None
    now = _require_aware(now, "now")
    stamp = _require_aware(market_timestamp, "market_timestamp")
    return int((now - stamp).total_seconds())


def fx_quality_status(
    market_timestamp: datetime | None,
    *,
    now: datetime,
    thresholds: Mapping[str, int] | None = None,
) -> str:
    """FX freshness from the rate's own timestamp (M3-03, ruling M3-Q3).

    ``fresh`` inside ``FX_FRESHNESS_THRESHOLDS["fresh"]`` (900 s), ``stale``
    beyond it, and ``missing`` when there is no timestamp at all.  The function
    never returns ``fresh`` for something older than the threshold, and it
    never upgrades a daily FX close: callers that only have a daily point pass
    ``quality_status="stale"`` on the quote itself.
    """
    if market_timestamp is None:
        return "missing"
    limits = dict(FX_FRESHNESS_THRESHOLDS)
    if thresholds:
        limits.update(thresholds)
    age = quote_age_seconds(market_timestamp, now=now)
    if age is None:
        return "missing"
    if age <= limits["fresh"]:
        return "fresh"
    return "stale"


def classify_quote(
    quote: MarketQuote,
    *,
    session: MarketSession,
    now: datetime,
    thresholds: Mapping[str, int] | None = None,
) -> MarketQuote:
    """Return ``quote`` with ``session_state``/age/``quality_status`` filled in."""
    if quote.quote_type not in QUOTE_TYPES:
        raise ValueError(f"未知的 quote_type: {quote.quote_type!r}")
    now = _require_aware(now, "now")
    limits = dict(FRESHNESS_THRESHOLDS)
    if thresholds:
        limits.update(thresholds)
    state = session.session_state.value
    age = quote_age_seconds(quote.market_timestamp, now=now)

    if quote.price is None:
        status = "missing"
    elif quote.market_timestamp is None:
        status = "invalid"
    elif state in LAST_KNOWN_STATES:
        status = "last_known"
    elif age is not None and age < 0:
        status = "invalid"
    else:
        limit = limits.get(state, limits["UNKNOWN"])
        status = "stale" if age is not None and age > limit else "fresh"

    return replace(
        quote,
        session_state=state,
        quote_age_seconds=age,
        quality_status=status,
    )


def snapshot_time_range(
    quotes: Iterable[MarketQuote],
) -> tuple[datetime | None, datetime | None]:
    """Earliest/latest ``market_timestamp`` of the quotes (``None`` when empty)."""
    stamps = [q.market_timestamp for q in quotes if q.market_timestamp is not None]
    if not stamps:
        return None, None
    return min(stamps), max(stamps)


def timestamp_spread_warning(quotes: Iterable[MarketQuote]) -> str | None:
    """Human-readable warning when the snapshot spans too many minutes."""
    first, last = snapshot_time_range(quotes)
    if first is None or last is None:
        return None
    spread = int((last - first).total_seconds())
    if spread <= QUOTE_SPREAD_WARNING_SECONDS:
        return None
    return (
        f"報價時間跨度 {spread // 60} 分鐘，超過 {QUOTE_SPREAD_WARNING_SECONDS // 60} 分鐘，"
        "請確認是否為同一批資料"
    )


def reference_price(session: MarketSession, *, calendar=None) -> ReferencePrice:
    """Reference regular close for the session state (§12.4)."""
    if calendar is None:
        calendar = get_calendar("US")
    day = session.session_date
    state = session.session_state

    if state in (SessionState.PRE_MARKET, SessionState.REGULAR_SESSION):
        return ReferencePrice(
            session_date=day,
            price_date=calendar.previous_trading_day(day),
            reference_type="previous_regular_close",
            is_last_known=False,
        )
    if state in (SessionState.EARLY_CLOSE, SessionState.POST_MARKET):
        # A1: after 13:00 on a half day the reference is that same day's
        # regular close (13:00), just like the 16:00 close on a normal day.
        return ReferencePrice(
            session_date=day,
            price_date=day,
            reference_type="today_regular_close",
            is_last_known=False,
        )
    if state is SessionState.OVERNIGHT:
        # 23/5: the 21:00-24:00 book is labelled with the *next* trade date and
        # its reference is the 16:00 close that has just printed.  The
        # after-midnight tail still measures against the previous close, and a
        # Sunday/holiday evening has no same-day close to use.
        if session.trade_date > day and calendar.is_trading_day(day):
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
    if state is SessionState.PAUSE:
        # 20:00-21:00 on a trading day: the 16:00 close has printed and is the
        # last authoritative price; nothing trades until 21:00.
        return ReferencePrice(
            session_date=day,
            price_date=day,
            reference_type="today_regular_close",
            is_last_known=False,
        )
    # CLOSED / HOLIDAY / UNKNOWN degrade to the last completed regular close.
    reference_type = "last_completed_close"
    return ReferencePrice(
        session_date=day,
        price_date=calendar.previous_trading_day(day),
        reference_type=reference_type,
        is_last_known=True,
    )


__all__ = [
    "FRESHNESS_THRESHOLDS",
    "FX_FRESHNESS_THRESHOLDS",
    "LAST_KNOWN_STATES",
    "QUALITY_STATUSES",
    "QUOTE_SPREAD_WARNING_SECONDS",
    "QUOTE_TYPES",
    "IntradayBar",
    "MarketQuote",
    "ReferencePrice",
    "classify_quote",
    "fx_quality_status",
    "quote_age_seconds",
    "reference_price",
    "snapshot_time_range",
    "timestamp_spread_warning",
]
