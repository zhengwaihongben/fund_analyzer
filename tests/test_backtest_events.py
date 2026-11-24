# -*- coding: utf-8 -*-
"""F2: every rebalance decision and every attempted order is recorded.

The tests drive the real engine over the synthetic store, then check the two
event streams against the trades they describe: one rebalance event per
evaluated session, one order event per attempted order, and an executed order
event for every persisted trade.  Persistence is exercised through the runner
so the round trip goes through SQLite exactly as the GUI reads it.

The grid is the union of the venues' calendars, so a test that needs a
closed-market path uses two markets: 2025-01-20 is a Hong Kong session and a
US holiday.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from fa.backtesting import (
    OrderEvent,
    RebalanceEvent,
    RebalanceRule,
    StrategySpec,
    Weighting,
    run_backtest,
)
from fa.backtesting.data_access import DataAccess
from fa.backtesting.engine import run_engine
from fa.backtesting.models import BacktestSpecError
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import (
    NOW,
    build_store,
    fx_series,
    hk_instrument,
    make_spec,
    price_series,
    trading_days,
    us_instrument,
)


class EventCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "events.db"
        self.repository = Repository(self.db_path)
        self.addCleanup(self.repository.close)
        self.store = build_store(self.repository, days=40)

    def new_repository(self) -> Repository:
        path = Path(self._tmp.name) / f"extra-{len(str(self.db_path))}.db"
        repository = Repository(path)
        self.addCleanup(repository.close)
        return repository

    def engine(self, spec: StrategySpec, *, repository=None, **kwargs):
        options = dict(fractional_shares=True)
        options.update(kwargs)
        return run_engine(spec, DataAccess(repository or self.repository),
                          **options)


class ModelValidationTests(unittest.TestCase):
    """F2-A01: the event models reject impossible states."""

    def test_rebalance_event_rejects_an_unknown_status(self) -> None:
        with self.assertRaises(BacktestSpecError):
            RebalanceEvent(session=date(2025, 1, 6), status="exploded")

    def test_rebalance_event_rejects_a_datetime_session(self) -> None:
        with self.assertRaises(BacktestSpecError):
            RebalanceEvent(session=datetime(2025, 1, 6, 10, 0), status="executed")

    def test_rebalance_event_freezes_target_weights(self) -> None:
        event = RebalanceEvent(session=date(2025, 1, 6), status="executed",
                               target_weights={"LLY": 0.5})
        with self.assertRaises(TypeError):
            event.target_weights["LLY"] = 1.0  # type: ignore[index]

    def test_order_event_requires_a_known_status_and_side(self) -> None:
        with self.assertRaises(BacktestSpecError):
            OrderEvent(session=date(2025, 1, 6), ticker="LLY", side="buy",
                       status="done")
        with self.assertRaises(BacktestSpecError):
            OrderEvent(session=date(2025, 1, 6), ticker="LLY", side="hold",
                       status="executed", executed_quantity=1.0)

    def test_executed_order_needs_a_positive_quantity(self) -> None:
        with self.assertRaises(BacktestSpecError):
            OrderEvent(session=date(2025, 1, 6), ticker="LLY", side="buy",
                       status="executed", executed_quantity=0.0)

    def test_a_skipped_order_must_not_carry_a_fill(self) -> None:
        with self.assertRaises(BacktestSpecError):
            OrderEvent(session=date(2025, 1, 6), ticker="LLY", side="buy",
                       status="skipped_missing_price", executed_quantity=3.0)

    def test_negative_costs_are_rejected(self) -> None:
        with self.assertRaises(BacktestSpecError):
            OrderEvent(session=date(2025, 1, 6), ticker="LLY", side="buy",
                       status="executed", executed_quantity=1.0,
                       costs_base=-1.0)


class LifecycleTests(EventCase):
    """F2-A02/A03: one event per evaluated session, scheduled then executed."""

    def _daily(self, sessions: int = 20) -> StrategySpec:
        return make_spec(self.store, sessions=sessions,
                         rebalance=RebalanceRule(frequency="daily"),
                         drift_threshold=0.0)

    def test_daily_rebalance_records_one_event_per_session(self) -> None:
        result = self.engine(self._daily())
        self.assertEqual(len(result.rebalances), len(result.equity_curve))
        statuses = [event.status for event in result.rebalances]
        self.assertEqual(statuses[-1], "skipped_end_of_grid")
        self.assertIn("executed", statuses)
        # ``scheduled`` is the decision-day state; a completed run has replaced
        # every one of them with the executed event of the same decision.
        self.assertNotIn("scheduled", statuses)
        self.assertTrue({event.session for event in result.rebalances}
                        == {point.session for point in result.equity_curve})

    def test_every_executed_event_maps_to_a_trade(self) -> None:
        result = self.engine(self._daily())
        executed = [event for event in result.orders
                    if event.status in {"executed", "reduced_by_cash"}]
        self.assertEqual(len(executed), len(result.trades))
        for event, trade in zip(executed, result.trades):
            self.assertEqual(event.ticker, trade.ticker)
            self.assertEqual(event.side, trade.side)
            self.assertAlmostEqual(event.executed_quantity, trade.quantity,
                                   places=9)

    def test_a_monthly_rebalance_executes_on_the_next_session(self) -> None:
        spec = make_spec(self.store, sessions=40, drift_threshold=0.0)
        result = self.engine(spec)
        executed = [event for event in result.rebalances
                    if event.status == "executed"]
        self.assertTrue(executed)
        sessions = {point.session for point in result.equity_curve}
        for event in executed:
            self.assertIsNotNone(event.execution_session)
            self.assertGreater(event.execution_session, event.session)
            self.assertIn(event.execution_session, sessions)
            executed_orders = [order for order in result.orders
                               if order.session == event.execution_session
                               and order.status in {"executed",
                                                    "reduced_by_cash"}]
            self.assertEqual(event.orders_executed, len(executed_orders))

    def test_orders_are_emitted_only_on_execution_sessions(self) -> None:
        result = self.engine(self._daily())
        execution_days = {event.execution_session for event in result.rebalances
                          if event.status == "executed"}
        for order in result.orders:
            self.assertIn(order.session, execution_days)


class SkipStatusTests(EventCase):
    """F2-A04…A09: the skip reasons the engine can produce on purpose."""

    def test_below_drift_is_recorded_with_the_drift_value(self) -> None:
        spec = make_spec(self.store, sessions=20,
                         rebalance=RebalanceRule(frequency="daily"),
                         drift_threshold=1.0)
        result = self.engine(spec)
        skipped = [event for event in result.rebalances
                   if event.status == "skipped_below_drift"]
        self.assertTrue(skipped)
        self.assertTrue(all(event.drift is not None for event in skipped))
        self.assertEqual(result.orders, tuple())

    def test_end_of_grid_is_recorded_on_the_last_session(self) -> None:
        spec = make_spec(self.store, sessions=15,
                         rebalance=RebalanceRule(frequency="daily"),
                         drift_threshold=0.0)
        result = self.engine(spec)
        last = result.rebalances[-1]
        self.assertEqual(last.session, result.equity_curve[-1].session)
        self.assertEqual(last.status, "skipped_end_of_grid")

    def test_a_closed_market_skips_its_order(self) -> None:
        """2025-01-20: Hong Kong open, US closed (MLK day)."""
        repository = self.new_repository()
        days = [day for day in trading_days(12, start=date(2025, 1, 13))]
        repository.save_prices(price_series(us_instrument(), days))
        repository.save_prices(price_series(hk_instrument(), days, base=400.0,
                                            step=2.0))
        for currency, rate in (("USD", 7.10), ("HKD", 0.91)):
            repository.save_fx(fx_series(currency, days,
                                         {day: rate for day in days}))
        spec = StrategySpec(
            spec_id="closed-market",
            universe=(us_instrument(), hk_instrument()),
            weighting=Weighting.EQUAL,
            start=days[0],
            end=date(2025, 1, 24),
            initial_capital=100_000.0,
            rebalance=RebalanceRule(frequency="daily"),
            drift_threshold=0.0,
        )
        result = self.engine(spec, repository=repository)
        closed = [order for order in result.orders
                  if order.status == "skipped_market_closed"]
        self.assertTrue(closed, "the US venue is closed on 2025-01-20")
        self.assertTrue(all(order.ticker == "LLY" for order in closed))
        self.assertTrue(all(order.session == date(2025, 1, 20) for order in closed))

    def test_missing_fx_skips_the_orders(self) -> None:
        repository = self.new_repository()
        days = trading_days(12)
        repository.save_prices(price_series(us_instrument(), days))
        spec = StrategySpec(
            spec_id="no-fx",
            universe=(us_instrument(),),
            weighting=Weighting.EQUAL,
            start=days[0],
            end=days[5],
            initial_capital=100_000.0,
            rebalance=RebalanceRule(frequency="daily"),
            drift_threshold=0.0,
        )
        result = self.engine(spec, repository=repository)
        self.assertTrue(result.orders)
        self.assertEqual({order.status for order in result.orders},
                         {"skipped_missing_fx"})
        self.assertEqual(result.trades, tuple())

    def test_missing_price_skips_that_order_only(self) -> None:
        repository = self.new_repository()
        days = trading_days(20)
        repository.save_prices(price_series(us_instrument(), days[:3]))
        repository.save_fx(fx_series("USD", days,
                                     {day: 7.10 for day in days}))
        spec = StrategySpec(
            spec_id="short-series",
            universe=(us_instrument(),),
            weighting=Weighting.EQUAL,
            start=days[0],
            end=days[8],
            initial_capital=100_000.0,
            rebalance=RebalanceRule(frequency="daily"),
            drift_threshold=0.0,
        )
        result = self.engine(spec, repository=repository)
        statuses = [order.status for order in result.orders]
        self.assertIn("skipped_missing_price", statuses)

    def test_whole_shares_still_record_every_attempt(self) -> None:
        spec = make_spec(self.store, sessions=20,
                         rebalance=RebalanceRule(frequency="daily"),
                         drift_threshold=0.0)
        result = self.engine(spec, fractional_shares=False)
        self.assertEqual(
            len([order for order in result.orders
                 if order.status in {"executed", "reduced_by_cash"}]),
            len(result.trades))
        self.assertTrue({order.status for order in result.orders}
                        <= {"executed", "reduced_by_cash",
                            "skipped_zero_quantity", "skipped_market_closed"})


class PersistenceTests(EventCase):
    """F2-A10/A11: events survive the SQLite round trip unchanged."""

    def test_events_round_trip_through_the_runner(self) -> None:
        spec = make_spec(self.store, sessions=40, drift_threshold=0.0)
        run, created = run_backtest(spec, self.repository, now=NOW)
        self.assertTrue(created)
        stored = self.repository.load_backtest_run(run.run_id)
        self.assertIsNotNone(stored)
        self.assertEqual(len(stored.rebalances), len(run.rebalances))
        self.assertEqual(len(stored.orders), len(run.orders))
        self.assertEqual(stored.rebalances[0].session, run.rebalances[0].session)
        self.assertEqual(stored.rebalances[0].status, run.rebalances[0].status)
        for left, right in zip(run.orders, stored.orders):
            self.assertEqual(left.ticker, right.ticker)
            self.assertEqual(left.status, right.status)
            self.assertEqual(left.side, right.side)
            self.assertAlmostEqual(left.executed_quantity,
                                   right.executed_quantity, places=12)
            self.assertEqual(left.note, right.note)

    def test_a_run_without_events_loads_as_empty_tuples(self) -> None:
        spec = make_spec(self.store, sessions=20)
        run, _ = run_backtest(spec, self.repository, now=NOW)
        conn = sqlite3.connect(str(self.db_path))
        try:
            with conn:
                conn.execute("DELETE FROM strategy_backtest_rebalances")
                conn.execute("DELETE FROM strategy_backtest_orders")
        finally:
            conn.close()
        stored = self.repository.load_backtest_run(run.run_id)
        self.assertEqual(stored.rebalances, tuple())
        self.assertEqual(stored.orders, tuple())

    def test_events_do_not_change_the_run_identity(self) -> None:
        spec = make_spec(self.store, sessions=20)
        first, _ = run_backtest(spec, self.repository, now=NOW)
        second, created = run_backtest(spec, self.repository, now=NOW)
        self.assertFalse(created)
        self.assertEqual(first.run_id, second.run_id)
        self.assertEqual(first.data_fingerprint, second.data_fingerprint)


if __name__ == "__main__":
    unittest.main()
