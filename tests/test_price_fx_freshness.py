# -*- coding: utf-8 -*-
"""QDII-D2 D2-07: price/FX freshness measured in market sessions."""
from __future__ import annotations

import unittest
from datetime import date

from fa.data.quality_checks import (
    STALE_FX,
    STALE_PRICE,
    STALE_UNKNOWN,
    FreshnessRow,
    series_freshness,
)
from fa.utils.calendars import get_calendar

CAL = get_calendar("US")


def _calendar_for(market=None):
    return CAL


class FreshnessTests(unittest.TestCase):
    def test_fresh_when_within_two_completed_sessions(self) -> None:
        rows = series_freshness(
            [{"ticker": "AAA", "last_date": date(2026, 11, 24)},
             {"ticker": "BBB", "last_date": date(2026, 11, 19)}],
            scope="price", as_of=date(2026, 11, 24),
            calendar_for=_calendar_for, max_lag_sessions=2)
        status = {row.key: (row.status, row.lag_sessions) for row in rows}
        self.assertEqual(status["AAA"], ("fresh", 0))
        self.assertEqual(status["BBB"], ("fresh", 2))
        self.assertEqual(rows[0].reason, "")

    def test_stale_beyond_the_threshold_uses_the_price_reason(self) -> None:
        rows = series_freshness(
            [{"ticker": "CCC", "last_date": date(2026, 11, 10)}],
            scope="price", as_of=date(2026, 11, 24),
            calendar_for=_calendar_for, max_lag_sessions=2)
        self.assertEqual(rows[0].status, "stale")
        self.assertEqual(rows[0].reason, STALE_PRICE)

    def test_fx_uses_the_fx_reason_and_currency_key(self) -> None:
        rows = series_freshness(
            [{"currency": "USD", "last_date": date(2026, 10, 1)}],
            scope="fx", as_of=date(2026, 11, 24), calendar_for=_calendar_for)
        self.assertEqual(rows[0].key, "USD")
        self.assertEqual(rows[0].reason, STALE_FX)

    def test_a_year_outside_the_calendar_is_unknown_not_fresh(self) -> None:
        rows = series_freshness(
            [{"ticker": "AAA", "last_date": date(2027, 1, 4)}],
            scope="price", as_of=date(2027, 1, 4), calendar_for=_calendar_for)
        self.assertEqual(rows[0].status, "unknown")
        self.assertEqual(rows[0].reason, STALE_UNKNOWN)
        self.assertIn("stale-unknown", {STALE_UNKNOWN, STALE_PRICE, STALE_FX})

    def test_missing_last_date_is_unknown(self) -> None:
        rows = series_freshness(
            [{"ticker": "AAA"}], scope="price", as_of=date(2026, 11, 24),
            calendar_for=_calendar_for)
        self.assertEqual(rows[0].status, "unknown")
        self.assertIsNone(rows[0].last_date)
        self.assertIsInstance(rows[0], FreshnessRow)


if __name__ == "__main__":
    unittest.main()
