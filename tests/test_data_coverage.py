# -*- coding: utf-8 -*-
"""修改 2: the pre-run stored-coverage warning.

The check is a *storage* question ("does the database contain these dates at
all"), not the engine's point-in-time question, so these tests seed real rows
and assert the returned window and messages.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from fa.application.backtesting import inspect_data_coverage
from fa.backtesting.models import Instrument
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import (
    build_store,
    make_spec,
    price_series,
    trading_days,
    us_instrument,
)


class CoverageCase(unittest.TestCase):
    days = 60

    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="coverage-"))
        self.db_path = self.tmpdir / "fund_analyzer.db"
        self.repository = Repository(self.db_path)
        build_store(self.repository, days=self.days)
        self.spec = make_spec(sessions=self.days)

    def tearDown(self):
        try:
            self.repository.close()
        finally:
            shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _coverage(self):
        return inspect_data_coverage(self.spec, repository_path=self.db_path)

    def _delete(self, table: str, where: str, params: tuple = ()) -> None:
        self.repository._conn.execute(
            f"DELETE FROM {table} WHERE {where}", params)
        self.repository._conn.commit()


class FullCoverageTests(CoverageCase):
    def test_a_fully_seeded_window_reports_no_messages(self):
        coverage = self._coverage()
        self.assertEqual(coverage.messages, ())
        self.assertTrue(coverage.complete)
        self.assertEqual(coverage.tradable_start, trading_days(self.days)[0])
        self.assertEqual(coverage.tradable_end, trading_days(self.days)[-1])

    def test_the_check_is_read_only(self):
        before = self.repository.count_backtest_runs()
        self._coverage()
        self.assertEqual(self.repository.count_backtest_runs(), before)


class RequiredPathTests(CoverageCase):
    def test_a_missing_path_is_rejected_before_opening_a_database(self):
        with self.assertRaises(ValueError):
            inspect_data_coverage(make_spec(sessions=self.days))


class WindowTests(CoverageCase):
    def test_the_window_is_clipped_to_the_requested_period(self):
        days = trading_days(self.days)
        spec = replace(self.spec, start=days[10], end=days[20])
        coverage = inspect_data_coverage(spec, repository_path=self.db_path)
        self.assertTrue(coverage.complete)
        self.assertEqual(coverage.messages, ())
        self.assertEqual(coverage.tradable_start, days[10])
        self.assertEqual(coverage.tradable_end, days[20])

    def test_a_window_entirely_outside_the_data_is_empty(self):
        days = trading_days(self.days)
        spec = replace(
            self.spec,
            start=days[-1].replace(year=days[-1].year + 2),
            end=days[-1].replace(year=days[-1].year + 2),
        )
        coverage = inspect_data_coverage(spec, repository_path=self.db_path)
        self.assertIsNone(coverage.tradable_start)
        self.assertIsNone(coverage.tradable_end)
        self.assertTrue(any("內沒有同時具備" in message
                            for message in coverage.messages))


class WithoutFxTests(CoverageCase):
    def test_a_currency_without_rates_names_that_currency(self):
        self._delete("fx_rates", "currency = ?", ("USD",))
        coverage = self._coverage()
        self.assertIn("USD 沒有任何匯率資料", coverage.messages)
        self.assertFalse(coverage.complete)
        # HKD is still covered, so a partial window remains for that side.
        self.assertEqual(coverage.tradable_start, trading_days(self.days)[0])

    def test_missing_prices_on_every_instrument_yields_no_window(self):
        self._delete("market_prices", "1 = 1")
        coverage = self._coverage()
        self.assertIsNone(coverage.tradable_start)
        self.assertIsNone(coverage.tradable_end)
        self.assertFalse(coverage.complete)
        self.assertIn("沒有任何標的同時具備價格與匯率資料", coverage.messages)

    def test_no_fx_at_all_yields_no_window(self):
        self._delete("fx_rates", "1 = 1")
        coverage = self._coverage()
        self.assertIsNone(coverage.tradable_start)
        self.assertFalse(coverage.complete)
        self.assertTrue(any("匯率資料" in message
                            for message in coverage.messages))


class StartGapTests(CoverageCase):
    def test_a_late_start_names_the_first_tradable_day(self):
        first = trading_days(self.days)[20]
        self._delete("market_prices",
                     "ticker = ? AND price_date < ?",
                     ("LLY", first.isoformat()))
        coverage = self._coverage()
        self.assertEqual(coverage.tradable_start, first)
        self.assertTrue(any(str(first) in message
                            for message in coverage.messages))

    def test_a_late_start_does_not_call_the_first_data_day_missing(self):
        first = trading_days(self.days)[10]
        self._delete("market_prices", "price_date < ?", (first.isoformat(),))
        coverage = self._coverage()
        self.assertEqual(coverage.tradable_start, first)
        self.assertTrue(any(f"{self.spec.start} 之前沒有" in message
                            for message in coverage.messages))
        self.assertTrue(any(f"最早有紀錄的日期是 {first}" in message
                            for message in coverage.messages))
        self.assertFalse(any(f"{first} 之前沒有" in message
                             for message in coverage.messages))

    def test_an_end_gap_names_the_last_tradable_day(self):
        last = trading_days(self.days)[-10]
        self._delete("fx_rates", "currency = ? AND rate_date > ?",
                     ("HKD", last.isoformat()))
        coverage = self._coverage()
        self.assertEqual(coverage.tradable_end, last)
        self.assertTrue(any(str(last) in message
                            for message in coverage.messages))


class DisjointTests(CoverageCase):
    def test_a_price_fx_gap_yields_no_window(self):
        days = trading_days(self.days)
        self._delete("fx_rates", "currency = ? AND rate_date > ?",
                     ("USD", days[20].isoformat()))
        self._delete("market_prices", "ticker = ? AND price_date < ?",
                     ("LLY", days[30].isoformat()))
        spec = make_spec(sessions=self.days, universe=(us_instrument(),))
        coverage = inspect_data_coverage(spec, repository_path=self.db_path)
        self.assertIsNone(coverage.tradable_start)
        self.assertIsNone(coverage.tradable_end)
        self.assertTrue(coverage.complete)
        self.assertTrue(any("沒有共同區間" in message
                            for message in coverage.messages))


class MarketFilterTests(CoverageCase):
    def test_a_price_on_another_venue_does_not_count(self):
        self._delete("market_prices", "ticker = ? AND market = ?", ("LLY", "US"))
        lse = Instrument(ticker="LLY", market="LSE", currency="GBP")
        self.repository.save_prices(
            price_series(lse, trading_days(10), base=100.0))
        coverage = self._coverage()
        self.assertFalse(coverage.complete)
        self.assertIn("LLY 沒有任何價格資料", coverage.messages)


class EmptyDatabaseTests(unittest.TestCase):
    def test_an_empty_database_reports_no_tradable_window(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="coverage-empty-"))
        try:
            path = tmpdir / "fund_analyzer.db"
            repository = Repository(path)
            repository.close()
            spec = make_spec(sessions=20)
            coverage = inspect_data_coverage(spec, repository_path=path)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        self.assertIsNone(coverage.tradable_start)
        self.assertIsNone(coverage.tradable_end)
        self.assertFalse(coverage.complete)
        self.assertIn("沒有任何標的同時具備價格與匯率資料", coverage.messages)
        self.assertTrue(any("沒有任何價格資料" in message
                            for message in coverage.messages))


if __name__ == "__main__":
    unittest.main()
