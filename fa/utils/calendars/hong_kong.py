# -*- coding: utf-8 -*-
"""Hong Kong (HKEX) calendar.

Holiday coverage is **2023–2026**; the lunar-calendar dates must be verified
against HKEX when a year is added.  Lunar New Year's Day 2023 fell on a Sunday,
so HKEX closed on the following Tuesday (25 January) instead of the Monday.
"""
from __future__ import annotations

from datetime import date, time, timedelta, timezone

from fa.utils.calendars.base import HolidayCalendar, _days

HOLIDAYS_HK: dict[int, frozenset[date]] = {
    2023: _days(
        2023,
        (1, 2),    # New Year's Day observed (1 January was a Sunday)
        (1, 23),   # Lunar New Year (24 January was a Tuesday holiday)
        (1, 24),
        (1, 25),   # Lunar New Year day 3 (compensation for the Sunday)
        (4, 5),    # Ching Ming
        (4, 7),    # Good Friday
        (4, 10),   # Easter Monday
        (5, 1),    # Labour Day
        (5, 26),   # Buddha's Birthday
        (6, 22),   # Tuen Ng
        (7, 1),    # HKSAR Establishment Day (a Saturday; no traded shift)
        (9, 30),   # Day after Mid-Autumn (Saturday)
        (10, 2),   # National Day observed (1 October was a Sunday)
        (10, 23),  # Chung Yeung
        (12, 25),  # Christmas
        (12, 26),  # Boxing Day
    ),
    2024: _days(
        2024,
        (1, 1),    # New Year's Day
        (2, 10),   # Lunar New Year (Saturday)
        (2, 12),   # Lunar New Year day 3
        (2, 13),   # Lunar New Year day 4
        (3, 29),   # Good Friday
        (4, 1),    # Easter Monday
        (4, 4),    # Ching Ming
        (5, 1),    # Labour Day
        (5, 15),   # Buddha's Birthday
        (6, 10),   # Tuen Ng
        (7, 1),    # HKSAR Establishment Day
        (9, 18),   # Day after Mid-Autumn
        (10, 1),   # National Day
        (10, 11),  # Chung Yeung
        (12, 25),  # Christmas
        (12, 26),  # Boxing Day
    ),
    2025: _days(
        2025,
        (1, 1),    # New Year's Day
        (1, 29),   # Lunar New Year
        (1, 30),
        (1, 31),
        (4, 4),    # Ching Ming
        (4, 18),   # Good Friday
        (4, 21),   # Easter Monday
        (5, 1),    # Labour Day
        (5, 5),    # Buddha's Birthday
        (7, 1),    # HKSAR Establishment Day
        (10, 1),   # National Day
        (10, 7),   # Day after Mid-Autumn
        (10, 29),  # Chung Yeung
        (12, 25),  # Christmas
        (12, 26),  # Boxing Day
    ),
    2026: _days(
        2026,
        (1, 1),
        (2, 17),   # Lunar New Year
        (2, 18),
        (2, 19),
        (4, 3),    # Good Friday
        (4, 6),    # Easter Monday / Ching Ming observed
        (5, 1),
        (5, 25),   # Buddha's Birthday
        (6, 19),   # Tuen Ng
        (7, 1),
        (9, 26),   # Day after Mid-Autumn
        (10, 1),
        (10, 19),  # Chung Yeung
        (12, 25),
        (12, 26),
    ),
}


class HongKongCalendar(HolidayCalendar):
    market = "HK"
    timezone_name = "Asia/Hong_Kong"
    close_time = time(16, 0)
    utc_offset_hours = 8.0
    holidays = HOLIDAYS_HK

    def tz_for(self, day: date) -> timezone:
        return timezone(timedelta(hours=8), "Asia/Hong_Kong")
