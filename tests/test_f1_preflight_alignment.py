# -*- coding: utf-8 -*-
"""F1-3D: one strategy anchor and one decision instant for preflight and engine.

The engine evaluates the union of every market's calendar, so the first decision
it can take is the earliest session any market offers.  The preflight must use
that same anchor and the same instant; using each instrument's own first session
would check PIT visibility at a later, kinder instant (the 2025 Lunar New Year and
the 2025-01-09 US closing are the two measured cases).
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fa.application.backtesting import preflight_momentum
from fa.backtesting.data_access import DataAccess
from fa.backtesting.engine import (
    MomentumHistoryUnavailableError,
    evaluate_momentum_signals,
    run_engine,
)
from fa.backtesting.models import Instrument, RebalanceRule, StrategySpec, Weighting
from fa.backtesting.momentum_observations import collect_observations
from fa.backtesting.runner import decision_instant
from fa.backtesting.warmup import (
    plan_warmups,
    required_sessions,
    strategy_anchor,
)
from fa.data.database.repository import Repository
from fa.models.market_data import PricePoint, PriceSeries
from fa.utils.calendars import calendar_for
from tests.fixtures.backtesting import (
    fx_series,
    hk_instrument,
    price_point,
    trading_days,
    us_instrument,
)

DAYS = trading_days(170, start=date(2024, 9, 2))
CAPITAL = 100_000.0
NOW = datetime.now(timezone.utc)


class AnchorCase(unittest.TestCase):
    """A real repository; every state is produced by real rows."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Path(self._tmp.name) / "anchor.sqlite"
        self.repository = Repository(self.database)
        self.addCleanup(self.repository.close)
        self.access = DataAccess(self.repository)
        self.repository.save_fx(fx_series("USD", DAYS, {day: 7.0 for day in DAYS}))
        self.repository.save_fx(fx_series("HKD", DAYS, {day: 0.91 for day in DAYS}))

    def seed(self, ticker: str, market: str, *, base: float = 100.0,
             step: float = 1.0, publish: datetime | None = None) -> Instrument:
        instrument = (us_instrument(ticker) if market == "US"
                      else hk_instrument(ticker))
        currency = "USD" if market == "US" else "HKD"
        points = [
            price_point(day, base + index * step, ticker=ticker,
                        market=market, currency=currency)
            for index, day in enumerate(DAYS)
        ]
        if publish is not None:
            points = [
                PricePoint(
                    price_date=point.price_date, close=point.close,
                    adj_close=point.adj_close, available_at=publish,
                    availability_source=point.availability_source,
                    available_price_type=point.available_price_type,
                    used_price_type=point.used_price_type,
                    market=point.market, currency=point.currency,
                    source=point.source)
                for point in points
            ]
        self.repository.save_prices(PriceSeries.from_points(
            ticker, points, market=market, currency=currency, source="fixture"))
        return instrument

    def spec(self, *instruments: Instrument, start: date, end: date,
             window: int = 20) -> StrategySpec:
        return StrategySpec(
            spec_id="f1-3d", universe=instruments,
            weighting=Weighting.MOMENTUM, start=start, end=end,
            initial_capital=CAPITAL,
            rebalance=RebalanceRule(frequency="daily", anchor=1),
            momentum_window=window, drift_threshold=0.0)

    # ------------------------------------------------------------------ F1-B26
    def test_b26_preflight_and_engine_agree_at_the_shared_instant(self) -> None:
        us = self.seed("AAA", "US")
        hk = self.seed("0700", "HK", base=400.0, step=2.0)
        spec = self.spec(us, hk, start=date(2024, 12, 2), end=date(2025, 2, 28))
        anchor = strategy_anchor(spec)
        instant = decision_instant(spec, anchor, lag_minutes=30)
        preflight = preflight_momentum(spec, self.database)
        self.assertEqual(preflight.anchor, anchor)
        self.assertEqual(preflight.decision_instant, instant)
        self.assertTrue(preflight.messages[0].startswith(
            f"策略錨點 {anchor.isoformat()}、as_of {instant.isoformat()}"))
        by_ticker = {item.ticker: item for item in preflight.instruments}
        for plan in preflight.plans:
            instrument = next(
                item for item in spec.universe if item.ticker == plan.ticker)
            calendar = calendar_for(instrument.market, instrument.ticker)
            series = self.repository.prices_as_of(
                instrument.ticker, instant,
                start=plan.warmup_start, end=anchor)
            observations = collect_observations(
                instrument, series.points, session=anchor, calendar=calendar)
            history = by_ticker[plan.ticker]
            self.assertEqual(history.pit_visible_in_warmup, observations.count)
            self.assertEqual(history.required_sessions, required_sessions(spec))

    # ------------------------------------------------------------------ F1-B27
    def test_b27_as_of_uses_the_latest_open_market_close(self) -> None:
        # 2025-01-09: the US market is closed (national day of mourning), Hong
        # Kong trades.  The instant must be Hong Kong's 16:30 +08:00, not a US
        # close that does not exist that day.
        us = self.seed("AAA", "US")
        hk = self.seed("0700", "HK", base=400.0, step=2.0)
        spec = self.spec(us, hk, start=date(2025, 1, 9), end=date(2025, 2, 28))
        self.assertEqual(strategy_anchor(spec), date(2025, 1, 9))
        preflight = preflight_momentum(spec, self.database)
        expected = datetime(2025, 1, 9, 16, 30, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(preflight.decision_instant, expected)
        self.assertEqual(
            calendar_for("US").is_trading_day(date(2025, 1, 9)), False)
        self.assertEqual(
            calendar_for("HK").is_trading_day(date(2025, 1, 9)), True)

    # ------------------------------------------------------------------ F1-B28
    def test_b28_lunar_new_year_anchor_is_the_union_not_hong_kong(self) -> None:
        us = self.seed("AAA", "US")
        hk = self.seed("0700", "HK", base=400.0, step=2.0)
        spec = self.spec(us, hk, start=date(2025, 1, 29), end=date(2025, 2, 28))
        anchor = strategy_anchor(spec)
        self.assertEqual(anchor, date(2025, 1, 29))
        plans = {plan.ticker: plan for plan in plan_warmups(spec)}
        self.assertEqual(plans["0700"].decision_start, anchor)
        self.assertEqual(plans["0700"].first_session, date(2025, 1, 28))
        self.assertEqual(plans["AAA"].first_session, anchor)
        hk_calendar = calendar_for("HK")
        self.assertFalse(hk_calendar.is_trading_day(date(2025, 1, 29)))
        self.assertTrue(calendar_for("US").is_trading_day(date(2025, 1, 29)))

    # ------------------------------------------------------------------ F1-B29
    def test_b29_insufficient_history_at_the_anchor_blocks_the_run(self) -> None:
        us = self.seed("AAA", "US", publish=datetime(2099, 1, 1, tzinfo=timezone.utc))
        spec = self.spec(us, start=date(2024, 12, 2), end=date(2025, 2, 28))
        preflight = preflight_momentum(spec, self.database)
        self.assertFalse(preflight.strategy_ready)
        self.assertFalse(any("ready" in message.lower()
                             for message in preflight.messages))
        with self.assertRaises(MomentumHistoryUnavailableError):
            run_engine(spec, self.access)

    # ------------------------------------------------------------------ F1-B30
    def test_b30_ready_preflight_means_no_first_decision_abort(self) -> None:
        us = self.seed("AAA", "US")
        spec = self.spec(us, start=date(2024, 12, 2), end=date(2025, 2, 28))
        preflight = preflight_momentum(spec, self.database)
        self.assertTrue(preflight.strategy_ready)
        result = run_engine(spec, self.access)
        self.assertTrue(result.equity_curve)
        self.assertFalse(any("insufficient PIT-visible" in item
                             for item in result.anomalies))

    # ------------------------------------------------------------------ F1-B31
    def test_b31_each_market_walks_back_on_its_own_calendar(self) -> None:
        us = self.seed("AAA", "US")
        hk = self.seed("0700", "HK", base=400.0, step=2.0)
        spec = self.spec(us, hk, start=date(2025, 1, 29), end=date(2025, 2, 28))
        plans = {plan.ticker: plan for plan in plan_warmups(spec)}
        self.assertEqual(plans["AAA"].warmup_start,
                         self._walk(calendar_for("US"), date(2025, 1, 29), 21))
        self.assertEqual(plans["0700"].warmup_start,
                         self._walk(calendar_for("HK"), date(2025, 1, 28), 21))
        self.assertEqual(plans["AAA"].decision_start, plans["0700"].decision_start)

    @staticmethod
    def _walk(calendar, last: date, count: int) -> date:
        day = last
        remaining = count
        while remaining:
            if calendar.is_trading_day(day):
                remaining -= 1
            if remaining == 0:
                return day
            day -= timedelta(days=1)
        return day                     # pragma: no cover - loop always returns

    # ------------------------------------------------------------------ F1-D02
    def test_engine_first_query_uses_the_anchor_instant(self) -> None:
        us = self.seed("AAA", "US")
        hk = self.seed("0700", "HK", base=400.0, step=2.0)
        spec = self.spec(us, hk, start=date(2025, 1, 29), end=date(2025, 2, 28))
        anchor = strategy_anchor(spec)
        seen: list[tuple[str, datetime]] = []

        class RecordingAccess(DataAccess):
            def prices(self, instrument, as_of, start=None, end=None):
                seen.append((instrument.ticker, as_of))
                return super().prices(instrument, as_of, start=start, end=end)

        run_engine(spec, RecordingAccess(self.repository))
        self.assertEqual(seen[0][1], decision_instant(spec, anchor, lag_minutes=30))
        self.assertEqual(seen[0][0], spec.universe[0].ticker)

    # ------------------------------------------------------------------ shared
    def test_evaluation_at_the_anchor_marks_history_visible(self) -> None:
        us = self.seed("AAA", "US")
        hk = self.seed("0700", "HK", base=400.0, step=2.0)
        spec = self.spec(us, hk, start=date(2025, 1, 29), end=date(2025, 2, 28))
        anchor = strategy_anchor(spec)
        instant = decision_instant(spec, anchor, lag_minutes=30)
        evaluation = evaluate_momentum_signals(
            spec, self.access, anchor, lag_minutes=30)
        self.assertEqual(len(evaluation.signals), 2)
        self.assertEqual(evaluation.coverage_state, "all_ready")


if __name__ == "__main__":             # pragma: no cover
    unittest.main()
