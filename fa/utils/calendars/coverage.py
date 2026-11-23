# -*- coding: utf-8 -*-
"""Calendar coverage helpers for Stage F1 (2023–2026 verified holiday tables).

Two questions matter for a Momentum warm-up:

* which calendar years does a date range touch, and
* can every one of them be answered from a *verified* holiday table?

:func:`calendar_coverage` answers both.  A range that spills into a year without
a table is reported as a fallback: the plan must not promise "N trading seconds
of history" from a weekends-only rule.  The weekend-only :class:`FallbackCalendar`
is always a fallback, whatever the year.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from fa.utils.calendars import CalendarError, calendar_is_fallback


@dataclass(frozen=True)
class CalendarCoverage:
    """Whether ``start``–``end`` is fully covered by verified holiday tables."""

    market: str
    years: tuple[int, ...]
    supported_years: tuple[int, ...]
    unsupported_years: tuple[int, ...]
    #: ``True`` when the market has no holiday table at all (weekend-only).
    fallback_calendar: bool

    @property
    def covered(self) -> bool:
        return not self.unsupported_years and not self.fallback_calendar

    @property
    def status(self) -> str:
        return "covered" if self.covered else "calendar-fallback"

    def describe(self) -> str:
        if self.covered:
            return f"{self.market}: 日曆涵蓋 {self.years[0]}–{self.years[-1]}"
        if self.fallback_calendar:
            return f"{self.market}: 沒有經核實的市場假期表，無法承諾交易日數"
        years = ", ".join(str(year) for year in self.unsupported_years)
        return f"{self.market}: 日曆未收錄 {years} 年，無法承諾交易日數"


def years_between(start: date, end: date) -> tuple[int, ...]:
    """Every calendar year a date range touches (``start > end`` is an error)."""
    if end < start:
        raise CalendarError(f"日期範圍顛倒: {start} > {end}")
    return tuple(range(start.year, end.year + 1))


def calendar_coverage(calendar, start: date, end: date) -> CalendarCoverage:
    """Verified-table coverage of ``calendar`` for ``start``–``end``."""
    years = years_between(start, end)
    market = str(getattr(calendar, "market", "") or "")
    if calendar_is_fallback(calendar):
        return CalendarCoverage(
            market=market,
            years=years,
            supported_years=(),
            unsupported_years=years,
            fallback_calendar=True,
        )
    supported = frozenset(int(year) for year in getattr(calendar, "supported_years", ()))
    missing = tuple(year for year in years if year not in supported)
    present = tuple(year for year in years if year in supported)
    return CalendarCoverage(
        market=market,
        years=years,
        supported_years=present,
        unsupported_years=missing,
        fallback_calendar=False,
    )


__all__ = ["CalendarCoverage", "calendar_coverage", "years_between"]
