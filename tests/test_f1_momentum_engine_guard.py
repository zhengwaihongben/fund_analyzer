# -*- coding: utf-8 -*-
"""F1-3B: the engine's first-decision guard and later-decision retention.

The momentum coverage dimension answers "is there enough PIT history?".  A run
whose *first* real momentum decision has no usable instrument must abort with
``MomentumHistoryUnavailableError`` instead of producing an all-cash result; a
*later* decision with the same problem must skip the rebalance and keep the
existing positions.  ``ready_cash`` is a valid decision and is never confused
with missing data.

Batches: F1-B01…B07 (guard), F1-B14…B19 (retention), F1-B40…B44 (runner) and
F1-B48 (per-run flag).
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from fa.backtesting import run_backtest
from fa.backtesting import engine as engine_module
from fa.backtesting.data_access import DataAccess
from fa.backtesting.engine import (
    COVERAGE_ALL_INSUFFICIENT,
    COVERAGE_ALL_READY,
    COVERAGE_PARTIALLY_READY,
    HISTORY_INSUFFICIENT,
    MOMENTUM_INSUFFICIENT,
    MOMENTUM_READY_NON_POSITIVE,
    MOMENTUM_READY_POSITIVE,
    SIGNAL_READY_CASH,
    SIGNAL_READY_POSITIVE,
    SIGNAL_UNAVAILABLE,
    MomentumEvaluation,
    MomentumHistoryUnavailableError,
    MomentumInstrumentSignal,
    run_engine,
)
from fa.backtesting.models import (
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.data.database.repository import Repository
from fa.models.market_data import PricePoint, PriceSeries
from tests.fixtures.backtesting import (
    fx_series,
    price_point,
    trading_days,
    us_instrument,
)

DAYS = trading_days(140, start=date(2024, 10, 1))
START = date(2025, 1, 6)          # first US session of January
END = date(2025, 4, 9)
CAPITAL = 100_000.0


class GuardCase(unittest.TestCase):
    """A real SQLite store plus helpers to seed prices and build specs."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repository = Repository(Path(self._tmp.name) / "guard.sqlite")
        self.addCleanup(self.repository.close)
        self.access = DataAccess(self.repository)
        self.repository.save_fx(
            fx_series("USD", DAYS, {day: 7.0 for day in DAYS}))

    # ------------------------------------------------------------------ setup
    def seed(self, ticker: str = "AAA", *, count: int | None = None,
             base: float = 100.0, step: float = 1.0,
             publish: datetime | None = None) -> Instrument:
        instrument = us_instrument(ticker)
        days = DAYS if count is None else DAYS[:count]
        points = [price_point(day, base + index * step, ticker=ticker)
                  for index, day in enumerate(days)]
        if publish is not None:
            points = [
                PricePoint(
                    price_date=point.price_date,
                    close=point.close,
                    adj_close=point.adj_close,
                    available_at=publish,
                    availability_source=point.availability_source,
                    available_price_type=point.available_price_type,
                    used_price_type=point.used_price_type,
                    market=point.market,
                    currency=point.currency,
                    source=point.source,
                )
                for point in points
            ]
        self.repository.save_prices(PriceSeries.from_points(
            ticker, points, market="US", currency="USD", source="fixture"))
        return instrument

    def spec(self, *instruments: Instrument, start: date = START,
             end: date = END, frequency: str = "monthly", anchor: int = 1,
             window: int = 20) -> StrategySpec:
        return StrategySpec(
            spec_id="f1-3b",
            universe=instruments,
            weighting=Weighting.MOMENTUM,
            start=start,
            end=end,
            initial_capital=CAPITAL,
            rebalance=RebalanceRule(frequency=frequency, anchor=anchor),
            momentum_window=window,
            drift_threshold=0.0,
        )

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def insufficient(ticker: str = "AAA") -> MomentumInstrumentSignal:
        return MomentumInstrumentSignal(
            ticker=ticker, market="US", signal_state=MOMENTUM_INSUFFICIENT,
            history_status=HISTORY_INSUFFICIENT, visible_sessions=10,
            required_sessions=21, momentum=None, raw_weight=None)

    def unavailable(self, *tickers: str) -> MomentumEvaluation:
        return MomentumEvaluation(
            signals=tuple(self.insufficient(ticker) for ticker in tickers),
            coverage_state=COVERAGE_ALL_INSUFFICIENT,
            signal_state=SIGNAL_UNAVAILABLE,
            target_weights=None)

    def patch_sessions(self, fake_tail):
        """Patch the module-level evaluation, delegating to the real one."""
        real = engine_module.evaluate_momentum_signals
        seen: list[date] = []

        def fake(spec, data_access, session, **kwargs):
            seen.append(session)
            replacement = fake_tail(session)
            if replacement is not None:
                return replacement
            return real(spec, data_access, session, **kwargs)

        patcher = mock.patch.object(engine_module, "evaluate_momentum_signals",
                                    fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    # ------------------------------------------------------- F1-B01…F1-B07
    def test_b01_first_decision_without_history_aborts(self) -> None:
        instrument = self.seed(count=0)
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(self.spec(instrument), self.access)
        message = str(caught.exception)
        self.assertIn("Momentum 回測無法開始", message)
        self.assertIn("Decision date: 2025-01-06", message)
        self.assertIn("Momentum window: 20", message)
        self.assertIn("Required observations: 21", message)
        self.assertIn("回測已中止，沒有建立回測結果。", message)

    def test_b02_message_lists_every_instrument(self) -> None:
        """F1-B02."""
        aaa = self.seed("AAA", count=0)
        bbb = self.seed("BBB", count=0)
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(self.spec(aaa, bbb), self.access)
        message = str(caught.exception)
        self.assertIn("AAA (US): 0 / 21", message)
        self.assertIn("BBB (US): 0 / 21", message)

    def test_b03_rows_without_pit_visibility_are_reported(self) -> None:
        """F1-B03."""
        instrument = self.seed(publish=datetime(2099, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(self.spec(instrument), self.access)
        self.assertIn("no_pit_visible_records", str(caught.exception))

    def test_b04_short_history_aborts_at_the_first_decision(self) -> None:
        """F1-B04."""
        instrument = self.seed(count=10)
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(self.spec(instrument), self.access)
        self.assertIn("insufficient_history", str(caught.exception))

    def test_b05_one_ready_instrument_is_enough_to_run(self) -> None:
        """F1-B05."""
        aaa = self.seed("AAA")
        bbb = self.seed("BBB", count=10)
        result = run_engine(self.spec(aaa, bbb), self.access)
        self.assertTrue(result.trades)
        self.assertTrue(all(trade.ticker == "AAA" for trade in result.trades))
        self.assertTrue(any("momentum-excluded: BBB" in item
                            for item in result.anomalies))
        self.assertTrue(any("insufficient_history" in item
                            for item in result.anomalies))

    def test_b06_ready_but_non_positive_momentum_is_valid_cash(self) -> None:
        """F1-B06."""
        instrument = self.seed(base=300.0, step=-2.0)
        result = run_engine(self.spec(instrument), self.access)
        self.assertFalse(result.trades)
        self.assertAlmostEqual(result.equity_curve[-1].cash_base, CAPITAL, places=2)
        self.assertEqual(result.final_positions, ())

    def test_b07_the_guard_runs_only_at_a_real_rebalance_decision(self) -> None:
        """F1-B07."""
        instrument = self.seed()
        spec = self.spec(instrument, start=date(2025, 1, 1), frequency="weekly",
                         anchor=4)
        seen = self.patch_sessions(lambda session: None)
        result = run_engine(spec, self.access)
        self.assertTrue(result.equity_curve)
        self.assertEqual(seen[0], date(2025, 1, 3))     # Thursday is not the anchor day
        self.assertNotIn(date(2025, 1, 2), seen)

    # ------------------------------------------------------ F1-B14…F1-B19
    def _february_is(self, replacement):
        def tail(session: date):
            return replacement if session.month == 2 else None
        return tail

    def test_b14_later_all_insufficient_skips_the_rebalance(self) -> None:
        """F1-B14."""
        aaa = self.seed("AAA")
        bbb = self.seed("BBB", base=80.0, step=1.0)
        self.patch_sessions(self._february_is(self.unavailable("AAA", "BBB")))
        result = run_engine(self.spec(aaa, bbb), self.access)
        self.assertFalse([trade for trade in result.trades if trade.session.month == 2])
        self.assertTrue(any("momentum-decision-skipped: 2025-02-03" in item
                            for item in result.anomalies))
        self.assertTrue(any(item.startswith("momentum-excluded:")
                            for item in result.anomalies))

    def test_b15_later_all_insufficient_keeps_positions_and_cash(self) -> None:
        """F1-B15."""
        aaa = self.seed("AAA")
        spec = self.spec(aaa, end=date(2025, 2, 28))
        self.patch_sessions(self._february_is(self.unavailable("AAA")))
        result = run_engine(spec, self.access)
        self.assertTrue(result.trades)
        self.assertTrue(all(trade.session.month == 1 for trade in result.trades))
        self.assertFalse([trade for trade in result.trades
                          if trade.side == "sell"])
        self.assertGreater(result.final_positions[0].quantity, 0)
        self.assertGreater(result.equity_curve[-1].total_base, 0.0)
        february = [point for point in result.equity_curve
                    if point.session.month == 2]
        self.assertGreater(len(february), 10)
        self.assertEqual({round(point.cash_base, 2) for point in february},
                         {round(february[0].cash_base, 2)})

    def test_b16_a_later_decision_that_recovers_rebalances_again(self) -> None:
        """F1-B16."""
        aaa = self.seed("AAA")
        bbb = self.seed("BBB", base=80.0, step=1.0)
        self.patch_sessions(self._february_is(self.unavailable("AAA", "BBB")))
        result = run_engine(self.spec(aaa, bbb), self.access)
        self.assertTrue([trade for trade in result.trades if trade.session.month == 3])

    def test_b17_later_ready_cash_is_a_real_decision(self) -> None:
        """F1-B17."""
        aaa = self.seed("AAA")
        bbb = self.seed("BBB", base=80.0, step=1.0)
        cash = MomentumEvaluation(
            signals=(MomentumInstrumentSignal(
                ticker="AAA", market="US", signal_state=MOMENTUM_READY_NON_POSITIVE,
                history_status="sufficient", visible_sessions=21,
                required_sessions=21, momentum=-0.1, raw_weight=0.0),),
            coverage_state=COVERAGE_ALL_READY, signal_state=SIGNAL_READY_CASH,
            target_weights={})
        self.patch_sessions(self._february_is(cash))
        result = run_engine(self.spec(aaa, bbb, end=date(2025, 2, 28)),
                            self.access)
        self.assertTrue([trade for trade in result.trades
                         if trade.session.month == 2 and trade.side == "sell"])
        last = result.equity_curve[-1]
        self.assertAlmostEqual(last.holdings_base, 0.0, places=2)
        self.assertAlmostEqual(last.total_base, last.cash_base, places=2)

    def test_b18_later_partial_decision_still_calculates_ready_ones(self) -> None:
        """F1-B18."""
        aaa = self.seed("AAA")
        bbb = self.seed("BBB", base=80.0, step=1.0)
        partial = MomentumEvaluation(
            signals=(self.insufficient("BBB"),),
            coverage_state=COVERAGE_PARTIALLY_READY,
            signal_state=SIGNAL_READY_POSITIVE,
            target_weights={"AAA": 1.0})
        self.patch_sessions(self._february_is(partial))
        result = run_engine(self.spec(aaa, bbb, end=date(2025, 2, 28)),
                            self.access)
        february = [trade for trade in result.trades if trade.session.month == 2]
        self.assertTrue(february)
        self.assertTrue(any(trade.ticker == "AAA" for trade in february))
        self.assertEqual({position.ticker for position in result.final_positions},
                         {"AAA"})

    def test_b19_a_pending_order_still_executes_on_a_skipped_decision(self) -> None:
        """F1-B19."""
        aaa = self.seed("AAA")
        bbb = self.seed("BBB", base=80.0, step=1.0)
        def tail(session: date):
            return self.unavailable("AAA", "BBB") if session == date(2025, 1, 8) else None
        self.patch_sessions(tail)
        result = run_engine(self.spec(aaa, bbb, frequency="daily"), self.access)
        self.assertTrue([trade for trade in result.trades
                         if trade.session == date(2025, 1, 8)])
        self.assertTrue(any("momentum-decision-skipped: 2025-01-08" in item
                            for item in result.anomalies))

    # ------------------------------------------------------ F1-B40…F1-B44
    def test_b40_first_decision_ready_cash_is_persisted(self) -> None:
        """F1-B40."""
        instrument = self.seed(base=300.0, step=-2.0)
        run, created = run_backtest(self.spec(instrument), self.repository)
        self.assertTrue(created)
        self.assertEqual(run.trades, ())
        self.assertEqual(run.metrics.trades, 0)

    def test_b41_first_decision_partially_ready_is_persisted(self) -> None:
        """F1-B41."""
        aaa = self.seed("AAA", base=300.0, step=-2.0)
        bbb = self.seed("BBB", count=10)
        run, created = run_backtest(self.spec(aaa, bbb), self.repository)
        self.assertTrue(created)
        self.assertEqual(run.trades, ())

    def test_b42_a_guard_failure_is_not_converted_into_a_run(self) -> None:
        """F1-B42."""
        instrument = self.seed(count=0)
        with self.assertRaises(MomentumHistoryUnavailableError):
            run_backtest(self.spec(instrument), self.repository)
        self.assertEqual(self.repository.count_backtest_runs(), 0)

    def test_b43_guard_success_keeps_the_run_id_stable(self) -> None:
        """F1-B43."""
        instrument = self.seed(base=300.0, step=-2.0)
        first, created = run_backtest(self.spec(instrument), self.repository)
        second, created_again = run_backtest(self.spec(instrument), self.repository)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.run_id, second.run_id)

    def test_b44_calendar_fallback_is_still_refused(self) -> None:
        """F1-B44."""
        instrument = self.seed()
        spec = self.spec(instrument, start=date(2022, 12, 15),
                         end=date(2023, 1, 20), window=252)
        with self.assertRaises(ValueError) as caught:
            run_backtest(spec, self.repository)
        self.assertIn("日曆", str(caught.exception))
        self.assertEqual(self.repository.count_backtest_runs(), 0)

    def test_b48_the_flag_is_per_run_not_module_global(self) -> None:
        instrument = self.seed("AAA")
        run_engine(self.spec(instrument), self.access)
        with mock.patch.object(engine_module, "evaluate_momentum_signals",
                               lambda *args, **kwargs: self.unavailable("AAA")):
            with self.assertRaises(MomentumHistoryUnavailableError):
                run_engine(self.spec(instrument), self.access)


if __name__ == "__main__":                                    # pragma: no cover
    unittest.main()
