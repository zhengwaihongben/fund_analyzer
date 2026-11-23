# -*- coding: utf-8 -*-
"""Valid momentum observations (Stage F1-3C).

One definition of "an observation the momentum window may count", shared by the
engine's decision evaluation and by the warm-up preflight, so the two can never
disagree about how many sessions a window holds.

Rules (spec 12, §5.3–§5.6):

* only rows whose ``price_date`` is a session of the instrument's own market
  count — a weekend/holiday row is excluded and reported;
* ``adj_close`` decides when present; an invalid one excludes the observation
  rather than falling back to ``close``;
* only a missing ``adj_close`` falls back to ``close`` (recorded once);
* duplicate dates are one observation — the repository's PIT choice wins;
* no interpolation, forward-fill or fabrication of any kind.

Nothing here reads the database or keeps state: callers pass the points that
``DataAccess.prices()`` already returned.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Sequence

from fa.utils.calendars.base import HolidayCalendar

NON_SESSION = "non-session"
INVALID_PRICE = "invalid-price"
DUPLICATE_DATE = "duplicate-date"


@dataclass(frozen=True)
class MomentumObservation:
    """One session's usable momentum price."""

    price_date: date
    value: float
    price_source: str          # "adj_close" or "close"


@dataclass(frozen=True)
class ObservationExclusion:
    """A row that was seen but may not be counted, and why."""

    price_date: date
    kind: str
    detail: str = ""


@dataclass(frozen=True)
class ObservationSet:
    """The usable observations of one instrument at one decision instant."""

    ticker: str
    market: str
    observations: tuple[MomentumObservation, ...]
    exclusions: tuple[ObservationExclusion, ...] = ()
    raw_fallback_dates: tuple[date, ...] = ()

    @property
    def count(self) -> int:
        return len(self.observations)

    def ready(self, required: int) -> bool:
        return self.count >= required

    def momentum(self, required: int) -> float | None:
        """``P[-1] / P[-required] - 1``, or ``None`` without enough history."""
        if required < 2 or self.count < required:
            return None
        start = self.observations[-required].value
        latest = self.observations[-1].value
        if start <= 0.0 or latest <= 0.0:
            return None
        return latest / start - 1.0


def required_observations(window: int | None) -> int:
    """``window + 1`` prices describe a ``window``-session momentum."""
    return int(window or 0) + 1


def _usable(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0.0:
        return None
    return number


def collect_observations(
    instrument,
    points: Iterable[Any],
    *,
    session: date,
    calendar: HolidayCalendar,
) -> ObservationSet:
    """Select the valid observations from ``points`` at ``session``.

    ``points`` must already be PIT-visible (``DataAccess.prices`` with the
    engine's decision instant); this function only enforces the date window, the
    session filter, price validity and one-row-per-date.
    """
    ticker = getattr(instrument, "ticker", "")
    market = getattr(instrument, "market", "")
    by_date: dict[date, Any] = {}
    exclusions: list[ObservationExclusion] = []
    for point in points:
        day = getattr(point, "price_date", None)
        if not isinstance(day, date):
            continue
        if day > session:                      # PIT read already stops at session
            continue
        if day in by_date:
            # The repository already chose the PIT version for a date; a second
            # row means an upstream duplicate, never a second observation.
            exclusions.append(ObservationExclusion(
                day, DUPLICATE_DATE, "同一交易日出現多筆價格，只計一次"))
            continue
        by_date[day] = point

    observations: list[MomentumObservation] = []
    raw_dates: list[date] = []
    for day in sorted(by_date):
        if not calendar.is_trading_day(day):
            exclusions.append(ObservationExclusion(
                day, NON_SESSION,
                f"{day.isoformat()} is not a {market} trading session"))
            continue
        point = by_date[day]
        adj_close = getattr(point, "adj_close", None)
        if adj_close is not None:
            value = _usable(adj_close)
            if value is None:
                exclusions.append(ObservationExclusion(
                    day, INVALID_PRICE, f"adj_close={adj_close!r}"))
                continue
            observations.append(MomentumObservation(day, value, "adj_close"))
            continue
        value = _usable(getattr(point, "close", None))
        if value is None:
            exclusions.append(ObservationExclusion(
                day, INVALID_PRICE, f"close={getattr(point, 'close', None)!r}"))
            continue
        observations.append(MomentumObservation(day, value, "close"))
        raw_dates.append(day)

    return ObservationSet(
        ticker=ticker,
        market=market,
        observations=tuple(observations),
        exclusions=tuple(exclusions),
        raw_fallback_dates=tuple(raw_dates),
    )


def observation_summary(observations: Sequence[MomentumObservation]) -> str:
    """Short ``first…last`` text used by messages and evidence."""
    if not observations:
        return "(none)"
    first = observations[0]
    last = observations[-1]
    return (f"{first.price_date.isoformat()}…{last.price_date.isoformat()} "
            f"({len(observations)} observations)")


__all__ = [
    "DUPLICATE_DATE",
    "INVALID_PRICE",
    "NON_SESSION",
    "MomentumObservation",
    "ObservationExclusion",
    "ObservationSet",
    "collect_observations",
    "observation_summary",
    "required_observations",
]
