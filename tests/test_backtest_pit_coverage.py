# -*- coding: utf-8 -*-
"""F1-1 audit pins: coverage vs PIT visibility, and the momentum cash fallback.

These tests reproduce the two facts found by the Stage F1 root-cause audit on
the production database:

1. The reported failure at ``2024-01-03`` is **missing coverage**, not a PIT
   visibility defect: the stored prices simply start on 2024-11-18, so
   ``prices_as_of()`` legitimately returns nothing for an earlier instant while
   ``load_prices()`` (the non-PIT reader) returns rows for the stored range.
2. With the stored range beginning exactly at the backtest start, a momentum
   strategy has no warm-up and excludes every instrument — which currently
   yields an all-zero (cash) target silently, indistinguishable from "every
   momentum is non-positive".

Both tests pin today's behaviour so Stage F1-2/F1-3 can change it deliberately
(``no_historical_records`` vs ``no_pit_visible_records`` vs
``insufficient_history``, and an abort when every instrument is excluded).
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fa.backtesting.data_access import BacktestDataMissingError, DataAccess
from fa.backtesting.engine import MomentumHistoryUnavailableError
from fa.backtesting.engine import run_engine
from fa.backtesting.models import RebalanceRule, StrategySpec, Weighting
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import price_series, trading_days, us_instrument

UTC = timezone.utc
EST = timezone(timedelta(hours=-5))

#: First session the production database holds (``MIN(price_date)``).
COVERAGE_START = date(2024, 11, 18)
#: The instant quoted by the reported failure.
QUOTED_INSTANT = datetime(2024, 1, 3, 16, 30, tzinfo=EST)
#: Sessions seeded for the reproduction.
SESSIONS = trading_days(60, COVERAGE_START)


def _instrument():
    return us_instrument()


def _seed(repository: Repository) -> None:
    repository.save_prices(price_series(_instrument(), SESSIONS, base=100.0))


def _momentum_spec(*, start: date, end: date, window: int = 20) -> StrategySpec:
    return StrategySpec(
        spec_id="f1-audit",
        universe=(_instrument(),),
        weighting=Weighting.MOMENTUM,
        start=start,
        end=end,
        initial_capital=100_000.0,
        rebalance=RebalanceRule(frequency="monthly", anchor=1),
        momentum_window=window,
        drift_threshold=0.0,
    )


class _RepositoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "audit.db"
        self.repository = Repository(str(self.db_path))
        self.addCleanup(self.repository.close)
        _seed(self.repository)


class CoverageVersusVisibilityTests(_RepositoryCase):
    def test_prices_as_of_is_empty_before_the_first_stored_session(self) -> None:
        """The quoted instant precedes every stored row: nothing can be visible."""
        series = self.repository.prices_as_of("LLY", QUOTED_INSTANT)
        self.assertEqual(series.points, [])

    def test_load_prices_still_reports_the_stored_range(self) -> None:
        """The rows exist; they are simply later than the quoted instant."""
        full = self.repository.load_prices("LLY")
        self.assertEqual(len(full.points), len(SESSIONS))
        self.assertEqual(full.points[0].price_date, COVERAGE_START)
        self.assertGreater(full.points[0].available_at, QUOTED_INSTANT)

    def test_an_instant_inside_the_covered_range_is_visible(self) -> None:
        """Control: the same query at a covered instant returns rows."""
        last = SESSIONS[-1]
        instant = datetime.combine(last, datetime.min.time(), tzinfo=UTC) + timedelta(days=1)
        self.assertGreater(len(self.repository.prices_as_of("LLY", instant).points), 0)


class EngineCoverageFailureTests(_RepositoryCase):
    def test_engine_aborts_when_coverage_starts_after_the_backtest_start(self) -> None:
        """The reported error is a coverage gap surfaced at the first decision.

        F1-3B replaced the generic "no PIT price" message with the momentum
        history guard, so the failure now names the decision, the window and the
        per-ticker history status.
        """
        spec = _momentum_spec(start=date(2024, 1, 3), end=date(2024, 12, 31))
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(spec, DataAccess(self.repository))
        message = str(caught.exception)
        self.assertIn("Momentum 回測無法開始", message)
        self.assertIn("Decision date: 2024-01-03", message)
        self.assertIn("LLY (US): 0 / 21", message)
        # Rows exist in the store but were published long after the decision.
        self.assertIn("no_pit_visible_records", message)


class MomentumWithoutWarmupTests(_RepositoryCase):
    def test_first_decision_without_warm_up_aborts_instead_of_holding_cash(self) -> None:
        """Starting at the first stored session leaves no momentum history.

        Before F1-3 this produced a silent all-cash result that was
        indistinguishable from "all momentum ≤ 0"; F1-3B makes the very first
        decision abort with the dedicated error.
        """
        spec = _momentum_spec(start=SESSIONS[0], end=SESSIONS[-1])
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(spec, DataAccess(self.repository))
        message = str(caught.exception)
        self.assertIn("Required observations: 21", message)
        self.assertIn("LLY (US)", message)
        self.assertIn("回測已中止，沒有建立回測結果。", message)

if __name__ == "__main__":
    unittest.main()
