# -*- coding: utf-8 -*-
"""B16: the common-base-currency conversion contract (pure, no DB, no Tk)."""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from fa.reporting import currency_conversion as conversion
from fa.reporting.currency_conversion import (BASE_CURRENCY, ConversionBasis,
                                              ConversionGap, ConvertedSeries,
                                              MissingFxError, RatePoint,
                                              RateTable, convert_totals,
                                              cross_rate, gap_summary, rate_on,
                                              require_basis)


def _table(currency: str, *pairs: tuple[date, float]) -> RateTable:
    return RateTable(currency, points=tuple(RatePoint(day, rate)
                                            for day, rate in pairs))


def _weekdays(count: int, start: date = date(2026, 1, 5)) -> tuple[date, ...]:
    days: list[date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return tuple(days)


class DirectionTests(unittest.TestCase):
    def test_usd_totals_use_the_rate_directly(self) -> None:
        result = convert_totals((date(2026, 11, 25),), (100.0,),
                                currency="USD",
                                tables={"USD": _table("USD",
                                                      (date(2026, 11, 25), 6.65))})
        self.assertAlmostEqual(result.totals[0], 665.0)
        self.assertEqual(result.basis.base_currency, BASE_CURRENCY)
        self.assertEqual(result.basis.currencies, ("USD",))

    def test_chf_totals_use_the_rate_directly(self) -> None:
        result = convert_totals((date(2026, 11, 25),), (100.0,),
                                currency="CHF",
                                tables={"CHF": _table("CHF",
                                                      (date(2026, 11, 25), 7.96))})
        self.assertAlmostEqual(result.totals[0], 796.0)

    def test_cny_totals_invert_the_target_rate(self) -> None:
        result = convert_totals((date(2026, 11, 25),), (100.0,),
                                currency="CNY", base_currency="USD",
                                tables={"USD": _table("USD",
                                                      (date(2026, 11, 25), 6.65))})
        self.assertAlmostEqual(result.totals[0], 100.0 / 6.65)

    def test_two_foreign_currencies_use_the_cross_rate(self) -> None:
        tables = {"USD": _table("USD", (date(2026, 11, 25), 6.65)),
                  "CHF": _table("CHF", (date(2026, 11, 25), 7.96))}
        self.assertAlmostEqual(
            cross_rate(currency="USD", base_currency="CHF",
                       session=date(2026, 11, 25), tables=tables),
            6.65 / 7.96)

    def test_the_same_currency_is_the_identity(self) -> None:
        result = convert_totals((date(2026, 11, 25),), (100.0,),
                                currency="USD", base_currency="USD",
                                tables={})
        self.assertEqual(result.totals, (100.0,))
        self.assertEqual(result.basis.gaps, ())
        self.assertEqual(result.basis.first_rate_date, date(2026, 11, 25))


class DateAlignmentTests(unittest.TestCase):
    def test_an_exact_date_wins_over_an_earlier_one(self) -> None:
        table = _table("USD", (date(2026, 11, 5), 7.0),
                       (date(2026, 11, 6), 7.1))
        self.assertEqual(rate_on(table, date(2026, 11, 6)).rate, 7.1)

    def test_fallback_uses_the_nearest_earlier_date(self) -> None:
        table = _table("USD", (date(2026, 11, 5), 7.0))
        point = rate_on(table, date(2026, 11, 9))       # Thu → Mon = 2 sessions
        self.assertIsNotNone(point)
        self.assertEqual(point.session, date(2026, 11, 5))

    def test_five_sessions_of_staleness_still_resolve(self) -> None:
        table = _table("USD", (date(2026, 11, 2), 7.0))
        self.assertIsNotNone(rate_on(table, date(2026, 11, 9)))   # 5 weekdays

    def test_six_sessions_of_staleness_are_missing(self) -> None:
        table = _table("USD", (date(2026, 11, 2), 7.0))
        self.assertIsNone(rate_on(table, date(2026, 11, 10)))     # 6 weekdays


class MissingRateTests(unittest.TestCase):
    def test_a_missing_currency_raises_an_actionable_error(self) -> None:
        with self.assertRaises(MissingFxError) as caught:
            convert_totals((date(2026, 11, 25),), (100.0,), currency="CHF",
                           tables={"CHF": RateTable("CHF")})
        message = str(caught.exception)
        self.assertIn("資料管理 → 更新", message)
        self.assertIn("缺失補齊", message)
        self.assertIn("CHF", message)

    def test_more_than_two_percent_missing_is_rejected(self) -> None:
        sessions = _weekdays(100)
        points = tuple(RatePoint(day, 7.0) for day in sessions[:90])
        with self.assertRaises(MissingFxError):
            convert_totals(sessions, tuple(100.0 for _ in sessions),
                           currency="USD",
                           tables={"USD": RateTable("USD", points=points)})

    def test_more_than_ten_missing_sessions_is_rejected(self) -> None:
        sessions = _weekdays(600)
        missing = set(sessions[:11])
        points = tuple(RatePoint(day, 7.0) for day in sessions
                       if day not in missing)
        with self.assertRaises(MissingFxError):
            convert_totals(sessions, tuple(100.0 for _ in sessions),
                           currency="USD",
                           tables={"USD": RateTable("USD", points=points)})

    def test_a_tolerated_gap_is_reported_and_dropped(self) -> None:
        sessions = _weekdays(400)
        absent = set(sessions[10:21])        # 11 FX days gone: 6 exceed the cap
        points = tuple(RatePoint(day, 7.0) for day in sessions
                       if day not in absent)
        result = convert_totals(sessions, tuple(100.0 for _ in sessions),
                                currency="USD",
                                tables={"USD": RateTable("USD", points=points)})
        self.assertEqual(len(result.sessions), 394)
        self.assertEqual(len(result.basis.gaps), 6)
        self.assertEqual(result.basis.gaps[0].session, sessions[15])
        summary = gap_summary(result.basis.gaps)
        self.assertIn("已排除 6 個缺少匯率的交易日", summary)
        self.assertIn(sessions[15].isoformat(), summary)

    def test_require_basis_rejects_an_unrecoverable_series(self) -> None:
        sessions = _weekdays(11)
        converted = ConvertedSeries(
            sessions=sessions, totals=tuple(1.0 for _ in sessions),
            basis=ConversionBasis(
                base_currency="CNY", currencies=("USD",),
                first_rate_date=sessions[0], last_rate_date=sessions[-1],
                max_staleness_sessions=conversion.MAX_STALENESS_SESSIONS,
                gaps=tuple(ConversionGap(day, "stale") for day in sessions)))
        with self.assertRaises(MissingFxError):
            require_basis(converted)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
