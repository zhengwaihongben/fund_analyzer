# -*- coding: utf-8 -*-
"""Momentum warm-up planning (Stage F1-2).

The warm-up window belongs to the strategy, not to its data: a momentum strategy
needs ``window + 1`` trading sessions of *its own market's* calendar before the
first decision, whether or not those sessions are inside ``StrategySpec.start``.
This module plans that window and inspects how much of it the database can
actually serve at the decision instant.

Three rules are load-bearing and were set by the Stage F1 review:

* the warm-up start is walked back **session by session on the instrument's own
  market calendar** (weekends *and* holidays), never by calendar days;
* the first *trading* date of ``backtest_start`` is only the latest possible
  decision; ``StrategySpec.start`` is never moved, and the warm-up only supplies
  history to the signal;
* a range that touches a year without a verified holiday table returns
  ``calendar-fallback`` and refuses to promise a session count — the weekend-only
  rule would otherwise turn an exchange holiday into a trading day.

Nothing here relaxes ``available_at``: the inspection counts rows and PIT-visible
rows so the caller can tell "the database holds no such history" from "the price
was not public yet".
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Sequence

from fa.backtesting.models import Instrument, StrategySpec
from fa.utils.calendars import (
    CalendarCoverage,
    CalendarError,
    HolidayCalendar,
    calendar_coverage,
    calendar_for,
)

# Preflight states, in increasing order of readiness.
NO_HISTORICAL_RECORDS = "no_historical_records"
NO_PIT_VISIBLE_RECORDS = "no_pit_visible_records"
INSUFFICIENT_HISTORY = "insufficient_history"
CALENDAR_FALLBACK = "calendar-fallback"
READY = "ready"

PREFLIGHT_STATES = (
    NO_HISTORICAL_RECORDS,
    NO_PIT_VISIBLE_RECORDS,
    INSUFFICIENT_HISTORY,
    CALENDAR_FALLBACK,
    READY,
)


@dataclass(frozen=True)
class WarmupPlan:
    """One instrument's warm-up window, expressed on its own market calendar."""

    ticker: str
    market: str
    first_session: date
    required_sessions: int
    warmup_start: date | None
    decision_start: date
    coverage: CalendarCoverage
    note: str = ""

    @property
    def ready(self) -> bool:
        """``True`` when the calendar could answer the whole span."""
        return self.coverage.covered and self.warmup_start is not None


@dataclass(frozen=True)
class InstrumentHistory:
    """What the database can serve for one instrument at the decision instant.

    ``historical_record_count`` counts every stored row for the span (whatever its
    availability), ``pit_visible_count`` those that were public at ``as_of`` and
    that the engine could therefore use, and ``pit_visible_in_warmup`` the subset
    on or after ``warmup_start`` — the only subset a momentum signal can use.
    """

    ticker: str
    market: str
    historical_record_count: int
    pit_visible_count: int
    pit_visible_in_warmup: int
    earliest_price_date: date | None
    earliest_available_at: datetime | None
    decision_start: date
    warmup_start: date | None
    required_sessions: int
    state: str
    message: str = ""

    @property
    def ready(self) -> bool:
        return self.state == READY


@dataclass(frozen=True)
class MomentumPreflight:
    """The whole strategy's readiness for a momentum run."""

    strategy_ready: bool
    required_sessions: int
    instruments: tuple[InstrumentHistory, ...]
    plans: tuple[WarmupPlan, ...]
    messages: tuple[str, ...] = ()
    anchor: date | None = None
    decision_instant: datetime | None = None

    @property
    def states(self) -> dict[str, str]:
        return {item.ticker: item.state for item in self.instruments}

    @property
    def ready_tickers(self) -> tuple[str, ...]:
        return tuple(item.ticker for item in self.instruments if item.ready)

    @property
    def blocked(self) -> bool:
        """``True`` when no instrument can produce a momentum signal at all."""
        return not self.ready_tickers


def required_sessions(spec: StrategySpec) -> int:
    """Sessions a momentum signal needs, ``window + 1``; 0 for other weightings."""
    window = spec.momentum_window
    if window is None:
        return 0
    return int(window) + 1


def _decision_calendar(instrument: Instrument) -> HolidayCalendar:
    return calendar_for(instrument.market, instrument.ticker)


def _first_trading_day(calendar: HolidayCalendar, start: date, end: date) -> date | None:
    day = start
    while day <= end:
        if calendar.is_trading_day(day):
            return day
        day = day + timedelta(days=1)
    return None


def strategy_anchor(spec: StrategySpec) -> date | None:
    """The strategy's first decision day: the earliest session of the union grid.

    The engine evaluates the union of every instrument's trading calendar, so the
    first decision it can take is the earliest session any market offers inside
    ``[spec.start, spec.end]``.  A single-market strategy gets exactly its own
    first session; a US+HK strategy gets the earlier of the two (the 2025 Lunar
    New Year case: Hong Kong closed 01-29…01-31 while the US trades, so the
    anchor is 01-29, not Hong Kong's 02-03).  Returns ``None`` when no market
    trades inside the range.
    """
    earliest: date | None = None
    for instrument in spec.universe:
        calendar = _decision_calendar(instrument)
        day = _first_trading_day(calendar, spec.start, spec.end)
        if day is not None and (earliest is None or day < earliest):
            earliest = day
    return earliest


def _last_trading_day_on_or_before(
        calendar: HolidayCalendar, day: date, floor: date) -> date | None:
    """The last session at or before ``day``, not earlier than ``floor``."""
    cursor = day
    while cursor >= floor:
        if calendar.is_trading_day(cursor):
            return cursor
        cursor = cursor - timedelta(days=1)
    return None


def _walk_back(calendar: HolidayCalendar, last: date, count: int) -> date | None:
    """The first of ``count`` sessions ending at ``last`` (inclusive)."""
    if count <= 0:
        return last
    day = last
    remaining = count
    while remaining > 0:
        if calendar.is_trading_day(day):
            remaining -= 1
            if remaining == 0:
                return day
        day = day - timedelta(days=1)
        if day.year < 2000:  # pragma: no cover - defensive, calendars always hit
            return None
    return last


def plan_warmup(
    spec: StrategySpec,
    instrument: Instrument,
    *,
    anchor: date | None = None,
) -> WarmupPlan:
    """Plan ``instrument``'s warm-up window on its own market calendar.

    ``anchor`` is the strategy-level first decision day
    (:func:`strategy_anchor`).  When given, the back-walk starts from that market's
    last session on or before the anchor — the same day the engine's decision
    instant belongs to.  ``anchor=None`` keeps the historical behaviour (the
    instrument's own first session) for callers that still need it.
    """
    calendar = _decision_calendar(instrument)
    count = required_sessions(spec)
    if anchor is None:
        decision = _first_trading_day(calendar, spec.start, spec.end)
    else:
        # Warm-up deliberately reaches before spec.start: the floor only
        # guards the walk, it never truncates the warm-up window.
        decision = _last_trading_day_on_or_before(
            calendar, anchor, date(2000, 1, 1))
        if decision is None:
            decision = _first_trading_day(calendar, anchor, spec.end)
    decision_start = decision if anchor is None else anchor
    if decision is None:
        # No session inside the range: report the start itself and let the
        # preflight say the range is unusable, rather than guessing a session.
        return WarmupPlan(
            ticker=instrument.ticker,
            market=instrument.market,
            first_session=spec.start,
            required_sessions=count,
            warmup_start=None,
            decision_start=spec.start if anchor is None else anchor,
            coverage=calendar_coverage(calendar, spec.start, spec.end),
            note="回測區間內沒有交易日",
        )
    warmup_start = _walk_back(calendar, decision, count)
    if warmup_start is None:
        coverage = calendar_coverage(calendar, spec.start, spec.end)
        return WarmupPlan(
            ticker=instrument.ticker,
            market=instrument.market,
            first_session=decision,
            required_sessions=count,
            warmup_start=None,
            decision_start=decision_start,
            coverage=coverage,
            note="無法在日曆上回溯足夠的交易日",
        )
    try:
        coverage = calendar_coverage(calendar, warmup_start, spec.end)
    except CalendarError:  # pragma: no cover - ranges are validated upstream
        coverage = calendar_coverage(calendar, decision, spec.end)
    return WarmupPlan(
        ticker=instrument.ticker,
        market=instrument.market,
        first_session=decision,
        required_sessions=count,
        warmup_start=warmup_start,
        decision_start=decision_start,
        coverage=coverage,
    )


def plan_warmups(spec: StrategySpec) -> tuple[WarmupPlan, ...]:
    """Plan every instrument against the strategy's single first decision day."""
    anchor = strategy_anchor(spec)
    return tuple(plan_warmup(spec, item, anchor=anchor) for item in spec.universe)


def warmup_payload(spec: StrategySpec, plans: Sequence[WarmupPlan]) -> dict[str, object]:
    """The warm-up block of the data fingerprint (Stage F1).

    Deliberately free of any instant or database bookkeeping: it records the
    *plan* (window, required sessions, warm-up start per instrument, coverage),
    which is what an engine change could silently move.
    """
    return {
        "role": "momentum_warmup",
        "window": int(spec.momentum_window or 0),
        "required_sessions": required_sessions(spec),
        "instruments": [
            {
                "ticker": plan.ticker,
                "market": plan.market,
                "decision_start": plan.decision_start.isoformat(),
                "warmup_start": (
                    plan.warmup_start.isoformat() if plan.warmup_start else None
                ),
                "required_sessions": plan.required_sessions,
                "calendar": plan.coverage.status,
                "calendar_years": list(plan.coverage.years),
            }
            for plan in plans
        ],
    }


__all__ = [
    "CALENDAR_FALLBACK",
    "INSUFFICIENT_HISTORY",
    "InstrumentHistory",
    "MomentumPreflight",
    "NO_HISTORICAL_RECORDS",
    "NO_PIT_VISIBLE_RECORDS",
    "PREFLIGHT_STATES",
    "READY",
    "WarmupPlan",
    "plan_warmup",
    "plan_warmups",
    "required_sessions",
    "warmup_payload",
]
