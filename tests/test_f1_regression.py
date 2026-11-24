# -*- coding: utf-8 -*-
"""F1-3E regression tests: fixed baselines and warm-up isolation.

The EQUAL/FIXED constants below were produced by running this exact fixture on
the ``v2.4.0`` tree (``d3bf1d7``) and on the current tree; both runs produced
identical payloads.  Pinning them here means any future change to the engine,
the cost model, the calendar or the fingerprint breaks the test immediately —
re-running the current code and "looking the same" would not.

F1-B31..B39, F1-B46, F1-B47.
"""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fa.backtesting.data_access import DataAccess
from fa.backtesting.engine import (
    MomentumHistoryUnavailableError,
    evaluate_momentum_signals,
    run_engine,
)
from fa.backtesting.models import CostModel, Instrument, RebalanceRule, StrategySpec
from fa.backtesting.momentum_observations import collect_observations, required_observations
from fa.backtesting.runner import run_backtest
from fa.data.database.repository import Repository
from fa.models.market_data import (
    AvailabilitySource,
    FxSeries,
    PricePoint,
    PriceSeries,
)
from fa.utils.calendars import calendar_for

START = date(2025, 2, 3)
END = date(2025, 3, 31)
NOW = datetime(2026, 1, 5, 22, 0, tzinfo=timezone.utc)

# Produced on d3bf1d7 (v2.4.0) and reproduced byte-for-byte on the current tree.
EQUAL_FINGERPRINT = "86165a2c163d21199a0c253724099e1b06bcb76b1c197e1044bf120a693d2d24"
EQUAL_RUN_ID = "04ec89c3fd25dfb398f46213407396b2c67b2258a557b2a54abe67a4f3c56c21"
EQUAL_EQUITY_SHA = "d5704d51a9d7958df6dacbd53e669e8611197046574597175928c1961b7f92ff"
EQUAL_TRADES_SHA = "6747c95c785132a9978a011b79db5a35ff9e0347816b9f5ed2196bb9bd5e520b"
EQUAL_FINAL_TOTAL = 1105569.71

FIXED_FINGERPRINT = EQUAL_FINGERPRINT
FIXED_RUN_ID = "f2dbcab532ae2f96020af0c9ee630b6215043a42c8b7c0bf4f78ca37a72e64a7"
FIXED_EQUITY_SHA = "aadd40d6646a3befba4c39af7308ce6127c23021083b5611c38a63b14083df85"
FIXED_TRADES_SHA = "e2f8e09e05c8e5c92d6e22e7f5334a14ba103742a9c00acacf2a1e4803117021"
FIXED_FINAL_TOTAL = 1105567.02


def trading_days(start: date, end: date, market: str = "US") -> list[date]:
    calendar = calendar_for(market)
    days = []
    cursor = start
    while cursor <= end:
        if calendar.is_trading_day(cursor):
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


DAYS = trading_days(START, END)


def _stamp(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 21, 15, tzinfo=timezone.utc)


def price_series(ticker: str, base: float, step: float, days: list[date] | None = None,
                 *, with_adjusted: bool = True) -> PriceSeries:
    points = []
    for index, day in enumerate(days or DAYS):
        close = base + step * index
        points.append(PricePoint(
            price_date=day,
            close=close,
            adj_close=close if with_adjusted else None,
            market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
            available_at=_stamp(day),
            availability_source=AvailabilitySource.INFERRED,
            market="US",
            currency="USD",
            available_price_type="close+adj_close" if with_adjusted else "close",
            used_price_type="close+adj_close" if with_adjusted else "close",
            source="fixture",
        ))
    return PriceSeries.from_points(ticker, points, market="US", currency="USD", source="fixture")


def fx_series(days: list[date] | None = None) -> FxSeries:
    points = []
    for day in days or DAYS:
        points.append(PricePoint(
            price_date=day,
            close=7.0,
            market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
            available_at=_stamp(day),
            availability_source=AvailabilitySource.INFERRED,
            available_price_type="fx_close",
            used_price_type="fx_close",
            source="fixture",
        ))
    return FxSeries.from_bars("USD", points, source="fixture", base_currency="CNY")


def make_spec(weighting: str, weights: dict[str, float] | None = None, *,
              start: date = START, end: date = END,
              momentum_window: int | None = None,
              rebalance: RebalanceRule | None = None) -> StrategySpec:
    return StrategySpec(
        spec_id="f1e-" + weighting,
        universe=[Instrument("AAA", "US", "USD"), Instrument("BBB", "US", "USD")],
        weighting=weighting,
        start=start,
        end=end,
        initial_capital=1_000_000.0,
        rebalance=rebalance or RebalanceRule(frequency="monthly", anchor=1),
        target_weights=weights or {},
        momentum_window=momentum_window,
        drift_threshold=0.0,
        costs=CostModel(),
    )


def equity_digest(values) -> str:
    return hashlib.sha256(repr([round(value, 6) for value in values]).encode()).hexdigest()


def trades_digest(trades) -> str:
    rows = [[t.session.isoformat(), t.ticker, round(t.quantity, 6), round(t.net_base, 6)] for t in trades]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


class _TempCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repository = Repository(Path(self._tmp.name) / "regression.db")
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.repository.close)

    def seed(self, days: list[date] | None = None, *, base_aaa: float = 100.0,
             step_aaa: float = 0.5, base_bbb: float = 50.0, step_bbb: float = 0.25,
             with_adjusted: bool = True) -> None:
        days = days or DAYS
        self.repository.save_prices(price_series("AAA", base_aaa, step_aaa, days, with_adjusted=with_adjusted))
        self.repository.save_prices(price_series("BBB", base_bbb, step_bbb, days, with_adjusted=with_adjusted))
        self.repository.save_fx(fx_series(days))


class FrozenBaselineTests(_TempCase):
    def _run(self, spec):
        run, created = run_backtest(spec, self.repository, now=NOW)
        self.assertTrue(created)
        return run

    def test_f1_b35_equal_strategy_matches_the_v240_baseline(self) -> None:
        """F1-B35 — EQUAL output is pinned to the v2.4.0 constant."""
        self.seed()
        run = self._run(make_spec("equal"))
        self.assertEqual(len(run.equity_curve), 40)
        self.assertEqual(equity_digest([p.total_base for p in run.equity_curve]), EQUAL_EQUITY_SHA)
        self.assertEqual(trades_digest(run.trades), EQUAL_TRADES_SHA)
        self.assertAlmostEqual(run.equity_curve[-1].total_base, EQUAL_FINAL_TOTAL, places=2)

    def test_f1_b36_fixed_strategy_matches_the_v240_baseline(self) -> None:
        """F1-B36 — FIXED output is pinned to the v2.4.0 constant."""
        self.seed()
        run = self._run(make_spec("fixed", {"AAA": 0.6, "BBB": 0.4}))
        self.assertEqual(equity_digest([p.total_base for p in run.equity_curve]), FIXED_EQUITY_SHA)
        self.assertEqual(trades_digest(run.trades), FIXED_TRADES_SHA)
        self.assertAlmostEqual(run.equity_curve[-1].total_base, FIXED_FINAL_TOTAL, places=2)

    def test_f1_b37_equal_and_fixed_fingerprints_and_run_ids_are_frozen(self) -> None:
        """F1-B37 — fingerprints/run ids equal the pre-F1 baseline constants."""
        self.seed()
        equal = self._run(make_spec("equal"))
        fixed = self._run(make_spec("fixed", {"AAA": 0.6, "BBB": 0.4}))
        self.assertEqual(equal.data_fingerprint, EQUAL_FINGERPRINT)
        self.assertEqual(fixed.data_fingerprint, FIXED_FINGERPRINT)
        self.assertEqual(equal.run_id, EQUAL_RUN_ID)
        self.assertEqual(fixed.run_id, FIXED_RUN_ID)


class WarmupIsolationTests(_TempCase):
    """F1-B31, F1-B32, F1-B33, F1-B34 — warm-up prices inform the signal, never the P&L."""

    START = date(2025, 1, 6)
    DAYS_ALL = trading_days(date(2024, 10, 1), date(2025, 2, 28))

    def setUp(self) -> None:
        super().setUp()
        # Warm-up closes are wildly different (20 → 60) while the official period
        # rises slowly; if any warm-up price leaked into valuation the equity
        # curve would be visibly wrong.
        days = self.DAYS_ALL
        split = days.index(self.START)
        aaa = []
        bbb = []
        for index, day in enumerate(days):
            if index < split:
                aaa_close = 60.0 + index * (39.0 / max(1, split - 1))
                bbb_close = 30.0 + index * (19.5 / max(1, split - 1))
                aaa.append(PricePoint(
                    price_date=day, close=aaa_close, adj_close=aaa_close,
                    market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
                    available_at=_stamp(day), availability_source=AvailabilitySource.INFERRED,
                    market="US", currency="USD", available_price_type="close+adj_close",
                    used_price_type="close+adj_close", source="fixture"))
                bbb.append(PricePoint(
                    price_date=day, close=bbb_close, adj_close=bbb_close,
                    market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
                    available_at=_stamp(day), availability_source=AvailabilitySource.INFERRED,
                    market="US", currency="USD", available_price_type="close+adj_close",
                    used_price_type="close+adj_close", source="fixture"))
            else:
                aaa.append(PricePoint(
                    price_date=day, close=100.0 + (index - split) * 0.5, adj_close=100.0 + (index - split) * 0.5,
                    market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
                    available_at=_stamp(day), availability_source=AvailabilitySource.INFERRED,
                    market="US", currency="USD", available_price_type="close+adj_close",
                    used_price_type="close+adj_close", source="fixture"))
                bbb.append(PricePoint(
                    price_date=day, close=50.0 + (index - split) * 0.25, adj_close=50.0 + (index - split) * 0.25,
                    market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
                    available_at=_stamp(day), availability_source=AvailabilitySource.INFERRED,
                    market="US", currency="USD", available_price_type="close+adj_close",
                    used_price_type="close+adj_close", source="fixture"))
        self.repository.save_prices(PriceSeries.from_points("AAA", aaa, market="US", currency="USD", source="fixture"))
        self.repository.save_prices(PriceSeries.from_points("BBB", bbb, market="US", currency="USD", source="fixture"))
        self.repository.save_fx(fx_series(days))

    def test_f1_b31_warmup_prices_never_value_the_portfolio(self) -> None:
        """F1-B31 — warm-up prices never enter the equity curve."""
        spec = make_spec("momentum", start=self.START, end=date(2025, 2, 28), momentum_window=20)
        result = run_engine(spec, DataAccess(self.repository))
        self.assertAlmostEqual(result.equity_curve[0].total_base, 1_000_000.0, places=6)
        # Valuing a 100-price portfolio with warm-up prices (~60) would show a
        # ~40 % drawdown on day one; the official series never does that.
        self.assertGreater(min(point.total_base for point in result.equity_curve), 900_000.0)

    def test_f1_b32_warmup_prices_never_create_a_trade(self) -> None:
        """F1-B32 — no trade session precedes the official start."""
        spec = make_spec("momentum", start=self.START, end=date(2025, 2, 28), momentum_window=20)
        result = run_engine(spec, DataAccess(self.repository))
        self.assertTrue(result.trades)
        self.assertTrue(all(trade.session >= self.START for trade in result.trades))

    def test_f1_b33_first_equity_point_is_not_before_the_start(self) -> None:
        """F1-B33 — the equity curve starts at the official first session."""
        spec = make_spec("momentum", start=self.START, end=date(2025, 2, 28), momentum_window=20)
        result = run_engine(spec, DataAccess(self.repository))
        self.assertGreaterEqual(result.equity_curve[0].session, self.START)
        self.assertEqual(result.equity_curve[0].session, self.START)

    def test_f1_b34_the_first_signal_reads_warmup_prices(self) -> None:
        """F1-B34 — the first decision uses observations from before the start."""
        spec = make_spec("momentum", start=self.START, end=date(2025, 2, 28), momentum_window=20)
        access = DataAccess(self.repository)
        session = self.START
        instant = datetime(self.START.year, self.START.month, self.START.day, 21, 30, tzinfo=timezone.utc)
        observations = collect_observations(
            spec.universe[0], access.prices(spec.universe[0], instant, end=session).points,
            session=session, calendar=calendar_for("US"))
        self.assertGreaterEqual(observations.count, required_observations(20))
        self.assertTrue(any(point.price_date < self.START for point in observations.observations))
        self.assertIsNotNone(observations.momentum(20))
        evaluation = evaluate_momentum_signals(spec, access, session)
        self.assertEqual(evaluation.coverage_state, "all_ready")


class MomentumFormulaTests(_TempCase):
    def test_f1_b38_positive_part_is_normalised_as_before(self) -> None:
        """F1-B38 — momentum normalisation is pinned numerically (0.10 vs 0.05)."""
        days = trading_days(date(2024, 11, 1), date(2025, 1, 10))
        split = len(days) - 21
        points_aaa = []
        points_bbb = []
        for index, day in enumerate(days):
            aaa_close = 100.0 if index < split else 100.0 + 10.0 * (index - split) / 20.0
            bbb_close = 100.0 if index < split else 100.0 + 5.0 * (index - split) / 20.0
            for ticker, close, bucket in (("AAA", aaa_close, points_aaa), ("BBB", bbb_close, points_bbb)):
                bucket.append(PricePoint(
                    price_date=day, close=close, adj_close=close,
                    market_timestamp=datetime.combine(day, datetime.min.time(), timezone.utc),
                    available_at=_stamp(day), availability_source=AvailabilitySource.INFERRED,
                    market="US", currency="USD", available_price_type="close+adj_close",
                    used_price_type="close+adj_close", source="fixture"))
        self.repository.save_prices(PriceSeries.from_points("AAA", points_aaa, market="US", currency="USD", source="fixture"))
        self.repository.save_prices(PriceSeries.from_points("BBB", points_bbb, market="US", currency="USD", source="fixture"))
        self.repository.save_fx(fx_series(days))
        spec = make_spec("momentum", start=date(2025, 1, 6), end=date(2025, 1, 10), momentum_window=20)
        evaluation = evaluate_momentum_signals(spec, DataAccess(self.repository), date(2025, 1, 6))
        self.assertEqual(evaluation.signal_state, "ready_positive")
        self.assertAlmostEqual(evaluation.target_weights["AAA"], 2.0 / 3.0, places=12)
        self.assertAlmostEqual(evaluation.target_weights["BBB"], 1.0 / 3.0, places=12)


class FirstDecisionPersistenceTests(_TempCase):
    def test_f1_b39_first_decision_failure_stores_no_run(self) -> None:
        """F1-B39 — an aborted first decision leaves no backtest_runs row."""
        self.seed()
        spec = make_spec("momentum", momentum_window=200)
        with self.assertRaises(MomentumHistoryUnavailableError):
            run_backtest(spec, self.repository, now=NOW)
        self.assertEqual(self.repository.count_backtest_runs(), 0)


class RawFallbackAndRebalanceTests(_TempCase):
    def test_f1_b46_raw_fallback_is_recorded_once(self) -> None:
        """F1-B46 — missing adj_close falls back to close and is noted once."""
        days = trading_days(date(2025, 1, 2), END)
        self.seed(days, with_adjusted=False)
        spec = make_spec("momentum", start=date(2025, 2, 10), momentum_window=20,
                         rebalance=RebalanceRule(frequency="daily", anchor=None))
        result = run_engine(spec, DataAccess(self.repository))
        momentum_raw = [line for line in result.anomalies
                        if line.startswith("raw-price-fallback:") and "動能觀測" in line]
        # One note per ticker for the momentum path (not one per decision); the
        # corporate-action path records its own note separately, also once each.
        self.assertEqual(len(momentum_raw), 2)
        self.assertEqual(len({line.split(":")[1].strip().split()[0] for line in momentum_raw}), 2)

    def test_f1_b47_a_non_rebalance_grid_day_is_not_a_decision(self) -> None:
        """F1-B47 — the first real decision is the first rebalance session."""
        days = trading_days(date(2024, 11, 20), date(2025, 1, 6))
        self.seed(days)
        spec = make_spec("momentum", start=date(2025, 1, 6), end=date(2025, 2, 28),
                         momentum_window=60,
                         rebalance=RebalanceRule(frequency="monthly", anchor=15))
        # Prices stop at 2025-01-06 and 61 observations are required, so any
        # decision is insufficient.  The message names the first *real* decision:
        # if the engine wrongly evaluated on the grid's first day it would name
        # 2025-01-06 instead of the 15th.
        with self.assertRaises(MomentumHistoryUnavailableError) as caught:
            run_engine(spec, DataAccess(self.repository))
        self.assertIn("2025-01-15", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
