# -*- coding: utf-8 -*-
"""F1-3A: momentum signal evaluation and the two-dimension state model.

These tests cover F1-B08…F1-B13, the evaluation half of F1-B47, the
``history_status`` classification, and the typed-model facts behind F1-B45/B46.
They never run the engine loop: the evaluation must be a pure read.
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fa.backtesting.data_access import DataAccess
from fa.backtesting.engine import (
    COVERAGE_ALL_INSUFFICIENT,
    COVERAGE_ALL_READY,
    COVERAGE_PARTIALLY_READY,
    HISTORY_INSUFFICIENT,
    HISTORY_NO_PIT_VISIBLE,
    HISTORY_NO_RECORDS,
    HISTORY_SUFFICIENT,
    MOMENTUM_INSUFFICIENT,
    MOMENTUM_READY_NON_POSITIVE,
    MOMENTUM_READY_POSITIVE,
    SIGNAL_READY_CASH,
    SIGNAL_READY_POSITIVE,
    SIGNAL_UNAVAILABLE,
    MomentumEvaluation,
    MomentumInstrumentSignal,
    evaluate_momentum_signals,
)
from fa.backtesting.models import (
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.data.database.repository import Repository
from fa.models.market_data import MarketDataError, PricePoint, PriceSeries
from tests.fixtures.backtesting import START, price_series, trading_days, us_instrument

CONSTANT = 100.0


class MomentumEvaluationCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repository = Repository(Path(self._tmp.name) / "eval.sqlite")
        self.addCleanup(self.repository.close)
        self.access = DataAccess(self.repository)
        self.days = trading_days(60, start=START)
        self.session = self.days[40]

    # ------------------------------------------------------------------ setup
    def seed(self, ticker: str, *, count: int = 41, base: float = 100.0,
             step: float = 1.0, publish: datetime | None = None) -> Instrument:
        instrument = us_instrument(ticker)
        series = price_series(instrument, self.days[:count], base=base, step=step)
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
                for point in series.points
            ]
            series = PriceSeries.from_points(
                ticker, points, market=series.market, currency=series.currency,
                source=series.source)
        self.repository.save_prices(series)
        return instrument

    def spec(self, *instruments: Instrument, window: int = 20) -> StrategySpec:
        return StrategySpec(
            spec_id="f1-3a",
            universe=instruments,
            weighting=Weighting.MOMENTUM,
            start=self.days[0],
            end=self.days[-1],
            initial_capital=100_000.0,
            rebalance=RebalanceRule(frequency="monthly", anchor=1),
            momentum_window=window,
        )

    def evaluate(self, spec: StrategySpec) -> MomentumEvaluation:
        return evaluate_momentum_signals(spec, self.access, self.session)

    def by_ticker(self, evaluation: MomentumEvaluation):
        return {signal.ticker: signal for signal in evaluation.signals}

    # -------------------------------------------------------------- F1-B08…13
    def test_b08_all_insufficient_reports_unavailable(self) -> None:
        aaa = self.seed("AAA", count=10)
        bbb = self.seed("BBB", count=12)
        evaluation = self.evaluate(self.spec(aaa, bbb))
        self.assertEqual(evaluation.coverage_state, COVERAGE_ALL_INSUFFICIENT)
        self.assertEqual(evaluation.signal_state, SIGNAL_UNAVAILABLE)
        self.assertIsNone(evaluation.target_weights)
        for signal in evaluation.signals:
            self.assertEqual(signal.signal_state, MOMENTUM_INSUFFICIENT)
            self.assertEqual(signal.history_status, HISTORY_INSUFFICIENT)

    def test_b09_all_ready_all_negative_is_a_cash_signal(self) -> None:
        """F1-B09."""
        aaa = self.seed("AAA", step=-0.5)
        bbb = self.seed("BBB", step=-0.25)
        evaluation = self.evaluate(self.spec(aaa, bbb))
        self.assertEqual(evaluation.coverage_state, COVERAGE_ALL_READY)
        self.assertEqual(evaluation.signal_state, SIGNAL_READY_CASH)
        self.assertEqual(evaluation.target_weights, {"AAA": 0.0, "BBB": 0.0})
        self.assertTrue(all(
            signal.signal_state == MOMENTUM_READY_NON_POSITIVE
            for signal in evaluation.signals))

    def test_b10_zero_momentum_is_a_cash_signal(self) -> None:
        """F1-B10."""
        aaa = self.seed("AAA", step=0.0)
        evaluation = self.evaluate(self.spec(aaa))
        self.assertEqual(evaluation.signal_state, SIGNAL_READY_CASH)
        self.assertEqual(evaluation.target_weights, {"AAA": 0.0})

    def test_b11_positive_momentum_is_normalised(self) -> None:
        """F1-B11."""
        aaa = self.seed("AAA", step=2.0)
        bbb = self.seed("BBB", step=1.0)
        evaluation = self.evaluate(self.spec(aaa, bbb))
        self.assertEqual(evaluation.coverage_state, COVERAGE_ALL_READY)
        self.assertEqual(evaluation.signal_state, SIGNAL_READY_POSITIVE)
        weights = evaluation.target_weights
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=12)
        self.assertGreater(weights["AAA"], weights["BBB"])
        self.assertGreater(weights["BBB"], 0.0)

    def test_b12_partial_coverage_with_a_positive_signal(self) -> None:
        """F1-B12."""
        aaa = self.seed("AAA", step=2.0)
        bbb = self.seed("BBB", count=5)
        evaluation = self.evaluate(self.spec(aaa, bbb))
        self.assertEqual(evaluation.coverage_state, COVERAGE_PARTIALLY_READY)
        self.assertEqual(evaluation.signal_state, SIGNAL_READY_POSITIVE)
        self.assertEqual(evaluation.target_weights, {"AAA": 1.0, "BBB": 0.0})
        self.assertEqual(self.by_ticker(evaluation)["BBB"].signal_state,
                         MOMENTUM_INSUFFICIENT)

    def test_b13_partial_coverage_with_a_cash_signal(self) -> None:
        """F1-B13."""
        aaa = self.seed("AAA", step=-1.0)
        bbb = self.seed("BBB", count=5)
        evaluation = self.evaluate(self.spec(aaa, bbb))
        self.assertEqual(evaluation.coverage_state, COVERAGE_PARTIALLY_READY)
        self.assertEqual(evaluation.signal_state, SIGNAL_READY_CASH)
        self.assertEqual(evaluation.target_weights, {"AAA": 0.0, "BBB": 0.0})
        self.assertEqual(self.by_ticker(evaluation)["AAA"].signal_state,
                         MOMENTUM_READY_NON_POSITIVE)

    # --------------------------------------------------------- history status
    def test_no_rows_is_no_historical_records(self) -> None:
        aaa = self.seed("AAA")
        ghost = Instrument("ZZZ", "US", "USD")
        evaluation = self.evaluate(self.spec(aaa, ghost))
        signal = self.by_ticker(evaluation)["ZZZ"]
        self.assertEqual(signal.history_status, HISTORY_NO_RECORDS)
        self.assertEqual(signal.visible_sessions, 0)

    def test_rows_published_later_are_no_pit_visible_records(self) -> None:
        aaa = self.seed("AAA")
        later = datetime(2030, 1, 1, tzinfo=timezone.utc)
        bbb = self.seed("BBB", publish=later)
        evaluation = self.evaluate(self.spec(aaa, bbb))
        signal = self.by_ticker(evaluation)["BBB"]
        self.assertEqual(signal.history_status, HISTORY_NO_PIT_VISIBLE)
        self.assertEqual(signal.visible_sessions, 0)

    def test_short_visible_history_is_insufficient(self) -> None:
        aaa = self.seed("AAA", count=10)
        evaluation = self.evaluate(self.spec(aaa))
        signal = evaluation.signals[0]
        self.assertEqual(signal.history_status, HISTORY_INSUFFICIENT)
        # 10 seeded weekdays, minus 2025-01-09 (US market holiday).
        self.assertEqual(signal.visible_sessions, 9)
        self.assertEqual(signal.required_sessions, 21)
        self.assertEqual(signal.momentum, None)

    def test_ready_signal_reports_sufficient_history(self) -> None:
        aaa = self.seed("AAA")
        evaluation = self.evaluate(self.spec(aaa))
        signal = evaluation.signals[0]
        self.assertEqual(signal.history_status, HISTORY_SUFFICIENT)
        self.assertEqual(signal.signal_state, MOMENTUM_READY_POSITIVE)
        self.assertIsNotNone(signal.momentum)

    # ------------------------------------------------------- model invariants
    def test_illegal_state_combinations_are_rejected(self) -> None:
        signal = MomentumInstrumentSignal(
            ticker="AAA", market="US", signal_state=MOMENTUM_INSUFFICIENT,
            history_status=HISTORY_INSUFFICIENT, visible_sessions=5,
            required_sessions=21, momentum=None, raw_weight=None)
        with self.assertRaises(ValueError):
            MomentumEvaluation(signals=(signal,),
                               coverage_state=COVERAGE_ALL_INSUFFICIENT,
                               signal_state=SIGNAL_READY_CASH,
                               target_weights={"AAA": 0.0})
        with self.assertRaises(ValueError):
            MomentumEvaluation(signals=(signal,),
                               coverage_state=COVERAGE_ALL_READY,
                               signal_state=SIGNAL_UNAVAILABLE,
                               target_weights=None)

    def test_evaluation_is_a_pure_read(self) -> None:
        aaa = self.seed("AAA")
        before = self.repository.count_price_revisions("AAA")
        self.repository.count_backtest_runs()
        evaluation = self.evaluate(self.spec(aaa))
        self.assertEqual(self.repository.count_price_revisions("AAA"), before)
        self.assertEqual(self.repository.count_backtest_runs(), 0)
        self.assertEqual(evaluation.coverage_state, COVERAGE_ALL_READY)

    # ------------------------------------------------- B45/B46 typed facts
    def test_invalid_adjusted_close_cannot_enter_the_typed_model(self) -> None:
        with self.assertRaises(MarketDataError):
            PricePoint(price_date=date(2026, 1, 2), close=100.0, adj_close=0.0)
        with self.assertRaises(MarketDataError):
            PricePoint(price_date=date(2026, 1, 2), close=100.0,
                       adj_close=float("nan"))

    def test_absent_adjusted_close_uses_the_close(self) -> None:
        instrument = us_instrument("RAW")
        points = [
            PricePoint(
                price_date=day,
                close=100.0 + index,
                adj_close=None,
                available_at=_close_plus(day),
                availability_source="inferred",
                available_price_type="close",
                used_price_type="close",
                market="US",
                currency="USD",
            )
            for index, day in enumerate(self.days[:41])
        ]
        self.repository.save_prices(PriceSeries.from_points(
            "RAW", points, market="US", currency="USD", source="test"))
        evaluation = self.evaluate(self.spec(instrument))
        signal = evaluation.signals[0]
        self.assertEqual(signal.signal_state, MOMENTUM_READY_POSITIVE)
        self.assertGreater(signal.momentum, 0.0)


class MomentumPriceRuleTests(unittest.TestCase):
    """§5.3: an invalid ``adj_close`` must never fall back to ``close``."""

    @staticmethod
    def point(close: float, adj_close) -> PricePoint:
        return PricePoint(price_date=date(2026, 1, 2), close=close, adj_close=adj_close)

    def test_absent_adjusted_close_falls_back_to_close(self) -> None:
        """F1-B46."""
        from fa.backtesting.engine import _momentum_price

        self.assertEqual(_momentum_price(self.point(100.0, None)), 100.0)

    def test_valid_adjusted_close_wins(self) -> None:
        """F1-B45."""
        from fa.backtesting.engine import _momentum_price

        self.assertEqual(_momentum_price(self.point(100.0, 95.0)), 95.0)

    def test_zero_adjusted_close_drops_the_observation(self) -> None:
        """F1-B45."""
        from fa.backtesting.engine import _momentum_price

        point = PricePoint.__new__(PricePoint)
        object.__setattr__(point, "close", 100.0)
        object.__setattr__(point, "adj_close", 0.0)
        self.assertIsNone(_momentum_price(point))

    def test_non_finite_adjusted_close_drops_the_observation(self) -> None:
        """F1-B45."""
        from fa.backtesting.engine import _momentum_price

        for broken in (float("nan"), float("inf"), float("-inf")):
            point = PricePoint.__new__(PricePoint)
            object.__setattr__(point, "close", 100.0)
            object.__setattr__(point, "adj_close", broken)
            self.assertIsNone(_momentum_price(point), broken)


def _close_plus(day: date) -> datetime:
    from fa.data.price_pipeline import infer_availability

    return infer_availability(day, "US")[0]


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
