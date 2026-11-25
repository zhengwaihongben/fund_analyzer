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
from pathlib import Path

from fa.application.backtesting import inspect_data_coverage
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec, trading_days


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
        self.assertEqual(coverage.tradable_start, trading_days(self.days)[0])
        self.assertEqual(coverage.tradable_end, trading_days(self.days)[-1])

    def test_the_check_is_read_only(self):
        before = self.repository.count_backtest_runs()
        self._coverage()
        self.assertEqual(self.repository.count_backtest_runs(), before)
        self.assertEqual(self.repository.price_history_counts("LLY")["rows"], 60)


class WithoutFxTests(CoverageCase):
    def test_a_currency_without_rates_names_that_currency(self):
        self._delete("fx_rates", "currency = ?", ("USD",))
        coverage = self._coverage()
        self.assertIn("USD 沒有任何匯率資料", coverage.messages)
        # HKD is still covered, so the window remains tradable on that side.
        self.assertEqual(coverage.tradable_start, trading_days(self.days)[0])

    def test_missing_prices_on_every_instrument_yields_no_window(self):
        self._delete("market_prices", "1 = 1")
        coverage = self._coverage()
        self.assertIsNone(coverage.tradable_start)
        self.assertIsNone(coverage.tradable_end)
        self.assertIn("沒有任何標的同時具備價格與匯率資料", coverage.messages)

    def test_no_fx_at_all_yields_no_window(self):
        self._delete("fx_rates", "1 = 1")
        coverage = self._coverage()
        self.assertIsNone(coverage.tradable_start)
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

    def test_an_end_gap_names_the_last_tradable_day(self):
        last = trading_days(self.days)[-10]
        self._delete("fx_rates", "currency = ? AND rate_date > ?",
                     ("HKD", last.isoformat()))
        coverage = self._coverage()
        self.assertEqual(coverage.tradable_end, last)
        self.assertTrue(any(str(last) in message
                            for message in coverage.messages))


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
        self.assertIn("沒有任何標的同時具備價格與匯率資料", coverage.messages)
        self.assertTrue(any("沒有任何價格資料" in message
                            for message in coverage.messages))


if __name__ == "__main__":
    unittest.main()
