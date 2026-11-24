# -*- coding: utf-8 -*-
"""F1-3C: valid momentum observations shared by the engine and the preflight.

An observation counts only when it is a session of the instrument's own market,
carries a usable price (``adj_close`` when present, else ``close``) and is the
one row the repository chose for that date.  ``len(series.points)`` is therefore
not a session count, and the preflight and the engine must not disagree.
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fa.application.backtesting import preflight_momentum
from fa.backtesting.data_access import DataAccess
from fa.backtesting.engine import (
    HISTORY_INSUFFICIENT,
    MOMENTUM_INSUFFICIENT,
    evaluate_momentum_signals,
    run_engine,
)
from fa.backtesting.models import Instrument, RebalanceRule, StrategySpec, Weighting
from fa.backtesting.momentum_observations import (
    DUPLICATE_DATE,
    NON_SESSION,
    collect_observations,
    observation_summary,
    required_observations,
)
from fa.backtesting.runner import decision_instant
from fa.backtesting.warmup import plan_warmup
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

DAYS = trading_days(160, start=date(2024, 10, 1))
START = date(2025, 1, 6)
END = date(2025, 2, 28)
CAPITAL = 100_000.0
NOW = datetime.now(timezone.utc)


class ObservationCase(unittest.TestCase):
    """A real store so PIT visibility and revisions are the repository's own."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Path(self._tmp.name) / "observations.sqlite"
        self.repository = Repository(self.database)
        self.addCleanup(self.repository.close)
        self.access = DataAccess(self.repository)
        self.repository.save_fx(
            fx_series("USD", DAYS, {day: 7.0 for day in DAYS}))
        self.repository.save_fx(
            fx_series("HKD", DAYS, {day: 0.91 for day in DAYS}))

    def seed(self, ticker: str = "AAA", *, days=DAYS, base: float = 100.0,
             step: float = 1.0, market: str = "US",
             currency: str = "USD",
             publish: datetime | None = None) -> Instrument:
        instrument = (us_instrument(ticker) if market == "US"
                      else hk_instrument(ticker))
        points = [price_point(day, base + index * step, ticker=ticker,
                              market=market, currency=currency)
                  for index, day in enumerate(days)]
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

    def spec(self, *instruments: Instrument, start: date = START,
             end: date = END, window: int = 20,
             frequency: str = "daily") -> StrategySpec:
        return StrategySpec(
            spec_id="f1-3c", universe=instruments,
            weighting=Weighting.MOMENTUM, start=start, end=end,
            initial_capital=CAPITAL,
            rebalance=RebalanceRule(frequency=frequency, anchor=1),
            momentum_window=window, drift_threshold=0.0)

    def us_sessions_to(self, day: date) -> list[date]:
        calendar = calendar_for("US")
        return [item for item in DAYS if item <= day
                and calendar.is_trading_day(item)]

    # ------------------------------------------------------------------ F1-B20
    def test_b20_a_row_published_after_the_decision_is_not_visible(self) -> None:
        """F1-B20."""
        instrument = self.seed(publish=datetime(2099, 1, 1, tzinfo=timezone.utc))
        series = self.repository.prices_as_of(
            "AAA", NOW, start=DAYS[0], end=START)
        self.assertEqual(series.points, [])
        observations = collect_observations(
            instrument, series.points, session=START,
            calendar=calendar_for("US"))
        self.assertEqual(observations.count, 0)
        # The rows exist; they are simply not public yet.
        self.assertEqual(len(self.repository.load_prices("AAA").points), len(DAYS))

    # ------------------------------------------------------------------ F1-B21
    def test_b21_rows_after_the_decision_session_are_ignored(self) -> None:
        """F1-B21."""
        instrument = self.seed()
        session = DAYS[20]
        instant = datetime.combine(session, datetime.min.time(),
                                   tzinfo=timezone.utc) + timedelta(hours=22)
        series = self.repository.prices_as_of(
            "AAA", instant, start=DAYS[0], end=session)
        observations = collect_observations(
            instrument, series.points, session=session,
            calendar=calendar_for("US"))
        self.assertEqual(observations.observations[-1].price_date, session)
        self.assertTrue(all(item.price_date <= session
                            for item in observations.observations))

    # ------------------------------------------------------------------ F1-B22
    def test_b22_non_session_rows_are_excluded_and_reported(self) -> None:
        """F1-B22."""
        instrument = self.seed()
        saturday = date(2025, 1, 4)
        stray = price_point(saturday, 55.0)
        points = self.repository.load_prices("AAA").points
        observations = collect_observations(
            instrument, [*points, stray], session=START,
            calendar=calendar_for("US"))
        expected = sum(1 for point in points
                       if point.price_date <= START
                       and calendar_for("US").is_trading_day(point.price_date))
        self.assertEqual(observations.count, expected)
        excluded = [item for item in observations.exclusions
                    if item.kind == NON_SESSION]
        self.assertIn(saturday, [item.price_date for item in excluded])
        self.assertTrue(all(not calendar_for("US").is_trading_day(item.price_date)
                            for item in excluded))
        self.assertTrue(all("not a US trading session" in item.detail
                            for item in excluded))

    # ------------------------------------------------------------------ F1-B23
    def test_b23_a_revised_date_counts_once_at_each_instant(self) -> None:
        """F1-B23."""
        instrument = self.seed(days=DAYS[:21], step=1.0)
        before = self.repository.prices_as_of(
            "AAA", NOW, start=DAYS[0], end=DAYS[20])
        self.assertEqual(len(before.points), 21)
        series = PriceSeries.from_points(
            "AAA", [price_point(DAYS[20], 999.0)],
            market="US", currency="USD", source="fixture")
        self.repository.save_prices(series)
        after = self.repository.prices_as_of(
            "AAA", datetime.now(timezone.utc) + timedelta(seconds=2),
            start=DAYS[0], end=DAYS[20])
        self.assertEqual(len(after.points), 21)             # still one per date
        old = collect_observations(
            instrument, before.points, session=DAYS[20],
            calendar=calendar_for("US"))
        new = collect_observations(
            instrument, after.points, session=DAYS[20],
            calendar=calendar_for("US"))
        self.assertEqual(old.count, 21)
        self.assertEqual(new.count, 21)
        self.assertNotEqual(old.observations[-1].value,
                            new.observations[-1].value)

    # ------------------------------------------------------------------ F1-B24
    def test_b24_exactly_window_plus_one_is_ready(self) -> None:
        """F1-B24."""
        sessions = self.us_sessions_to(START)
        instrument = self.seed(days=sessions)
        required = len(sessions)
        spec = self.spec(instrument, window=required - 1)
        evaluation = evaluate_momentum_signals(spec, self.access, START)
        signal = evaluation.signals[0]
        self.assertEqual(signal.visible_sessions, required)
        self.assertEqual(signal.required_sessions, required)
        self.assertIsNotNone(signal.momentum)
        self.assertNotEqual(signal.signal_state, MOMENTUM_INSUFFICIENT)
        self.assertEqual(required_observations(required - 1), required)

    # ------------------------------------------------------------------ F1-B25
    def test_b25_one_short_is_insufficient_history(self) -> None:
        """F1-B25."""
        sessions = self.us_sessions_to(START)
        instrument = self.seed(days=sessions)
        required = len(sessions) + 1
        spec = self.spec(instrument, window=required - 1)
        signal = evaluate_momentum_signals(spec, self.access, START).signals[0]
        self.assertEqual(signal.visible_sessions, len(sessions))
        self.assertEqual(signal.history_status, HISTORY_INSUFFICIENT)
        self.assertIsNone(signal.momentum)

    # ------------------------------------------------------------------ F1-B26
    def test_b26_preflight_counts_the_same_observations(self) -> None:
        sessions = self.us_sessions_to(START)[-21:]
        instrument = self.seed(days=sessions)
        strays = [price_point(date(2025, 1, 11), 55.0),
                  price_point(date(2025, 1, 4), 56.0)]
        self.repository.save_prices(PriceSeries.from_points(
            "AAA", strays, market="US", currency="USD", source="fixture"))
        spec = self.spec(instrument)
        plan = plan_warmup(spec, instrument)
        instant = decision_instant(spec, plan.first_session, lag_minutes=30)
        history = self.access.inspect_price_history(
            instrument, instant, warmup_start=plan.warmup_start,
            required_sessions=plan.required_sessions)
        self.assertEqual(history.pit_visible_in_warmup, 21)
        self.assertGreater(history.pit_visible_count, 21)   # rows incl. strays
        signal = evaluate_momentum_signals(
            spec, self.access, plan.first_session).signals[0]
        self.assertEqual(signal.visible_sessions,
                         history.pit_visible_in_warmup)
        self.assertEqual(history.state, "ready")

    # ------------------------------------------------------------------ F1-B27
    def test_b27_each_market_filters_with_its_own_calendar(self) -> None:
        holiday = date(2025, 1, 20)         # MLK: US closed, Hong Kong open
        session = date(2025, 2, 3)
        us_calendar = calendar_for("US")
        hk_calendar = calendar_for("HK")
        self.assertFalse(us_calendar.is_trading_day(holiday))
        self.assertTrue(hk_calendar.is_trading_day(holiday))
        us_days = [day for day in DAYS if us_calendar.is_trading_day(day)]
        hk_days = [day for day in DAYS if hk_calendar.is_trading_day(day)]
        us = self.seed("AAA", days=us_days[:21], market="US")
        hk = self.seed("0700", days=hk_days, market="HK", currency="HKD")
        us_points = self.repository.prices_as_of(
            "AAA", NOW, start=us_days[0], end=session).points
        hk_points = self.repository.prices_as_of(
            "0700", NOW, start=hk_days[0], end=session).points
        us_set = collect_observations(
            us, us_points, session=session, calendar=us_calendar)
        hk_set = collect_observations(
            hk, hk_points, session=session, calendar=hk_calendar)
        self.assertNotIn(holiday,
                         [item.price_date for item in us_set.observations])
        self.assertIn(holiday,
                      [item.price_date for item in hk_set.observations])

    # ------------------------------------------------------------------ F1-B28
    def test_b28_a_closed_market_session_is_not_demanded(self) -> None:
        us = self.seed("AAA", market="US")
        hk = self.seed("0700", days=DAYS, market="HK", currency="HKD")
        spec = self.spec(us, hk, start=date(2025, 1, 13),
                         end=date(2025, 1, 24), frequency="daily")
        result = run_engine(spec, self.access)
        self.assertTrue(result.equity_curve)
        self.assertFalse([item for item in result.anomalies
                          if "missing-price: 0700" in item])

    # ------------------------------------------------------------------ F1-B29
    def test_b29_preflight_and_engine_use_the_same_first_instant(self) -> None:
        sessions = self.us_sessions_to(START)[-21:]
        instrument = self.seed(days=sessions)
        spec = self.spec(instrument)
        plan = plan_warmup(spec, instrument)
        preflight = preflight_momentum(spec, repository_path=self.database)
        engine_instant = decision_instant(
            spec, plan.first_session, lag_minutes=30)
        self.assertEqual(preflight.instruments[0].decision_start,
                         engine_instant.date())
        history = self.access.inspect_price_history(
            instrument, engine_instant, warmup_start=plan.warmup_start,
            required_sessions=plan.required_sessions)
        signal = evaluate_momentum_signals(
            spec, self.access, plan.first_session).signals[0]
        self.assertEqual(history.pit_visible_in_warmup, signal.visible_sessions)
        self.assertTrue(preflight.strategy_ready)

    # ------------------------------------------------------- extra helpers
    def test_duplicate_dates_are_one_observation_and_reported(self) -> None:
        instrument = self.seed(days=DAYS[:5])
        points = self.repository.load_prices("AAA").points
        duplicated = [*points, points[2]]
        observations = collect_observations(
            instrument, duplicated, session=points[-1].price_date,
            calendar=calendar_for("US"))
        self.assertEqual(observations.count, 5)
        kinds = [item.kind for item in observations.exclusions]
        self.assertIn("duplicate-date", kinds)
        self.assertIn("5 observations", observation_summary(observations.observations))

    def test_excluded_rows_are_reported_once_per_date(self) -> None:
        """A holiday row seen at several decisions yields one anomaly, not one per day."""
        instrument = self.seed(days=DAYS)
        spec = self.spec(instrument, start=date(2025, 1, 6),
                         end=date(2025, 1, 31), frequency="daily")
        result = run_engine(spec, self.access)
        holiday = date(2024, 12, 25)      # a US holiday inside the seeded weekdays
        matches = [item for item in result.anomalies
                   if item.startswith("momentum-non-session-price-excluded: AAA")
                   and holiday.isoformat() in item]
        self.assertEqual(len(matches), 1, matches)

    def test_duplicate_rows_are_counted_once_and_reported(self) -> None:
        """Two rows for one date are one observation plus a duplicate-date record."""
        calendar = calendar_for("US")
        day = date(2025, 1, 6)
        points = [
            price_point(date(2025, 1, 2), 100.0, ticker="AAA"),
            price_point(date(2025, 1, 3), 101.0, ticker="AAA"),
            price_point(date(2025, 1, 3), 999.0, ticker="AAA"),
        ]
        result = collect_observations(
            Instrument("AAA", "US", "USD"), points, session=day, calendar=calendar)
        self.assertEqual(result.count, 2)
        self.assertEqual([item.kind for item in result.exclusions], [DUPLICATE_DATE])
        self.assertEqual(result.observations[1].value, 101.0)

    def test_observation_summary_lists_the_window(self) -> None:
        calendar = calendar_for("US")
        points = [price_point(date(2024, 12, 31), 100.0, ticker="AAA"), price_point(date(2025, 1, 2), 101.0, ticker="AAA")]
        result = collect_observations(
            Instrument("AAA", "US", "USD"), points, session=date(2025, 1, 3),
            calendar=calendar)
        summary = observation_summary(result.observations)
        self.assertIn("2 observations", summary)
        self.assertIn("2024-12-31", summary)
        self.assertIn("2025-01-02", summary)

    # ------------------------------------------------------------------ B19b
    def test_b19b_a_pending_order_not_yet_due_survives_a_skipped_decision(
            self) -> None:
        instrument = self.seed(days=DAYS)
        spec = self.spec(instrument, start=date(2025, 1, 6),
                         end=date(2025, 1, 21), frequency="daily")
        first, skipped, due = date(2025, 1, 6), date(2025, 1, 7), date(2025, 1, 8)
        repository = self.repository

        class RolledBackAccess(DataAccess):
            """Real queries; the database itself loses the old history once.

            This models an ingestion rollback: after the first decision the rows
            up to that session are really deleted, so the engine's own
            evaluation finds one visible observation at the next decision and
            reports ``all_insufficient``.  Nothing patches the evaluator.
            """

            dropped = False

            def prices(self_inner, instrument_, as_of, start=None, end=None):
                if not self_inner.dropped and as_of.date() > first:
                    repository._conn.execute(
                        "DELETE FROM market_prices "
                        "WHERE ticker = ? AND price_date <= ?",
                        (instrument_.ticker, first.isoformat()))
                    repository._conn.commit()
                    self_inner.dropped = True
                return super().prices(instrument_, as_of, start=start, end=end)

        access = RolledBackAccess(repository)
        result = run_engine(spec, access, execution_lag_sessions=2)
        self.assertTrue(result.trades)
        sessions = {trade.session for trade in result.trades}
        self.assertIn(due, sessions)
        self.assertNotIn(skipped, sessions)
        self.assertTrue(any(f"momentum-decision-skipped: {skipped}" in item
                            for item in result.anomalies))
        self.assertTrue(any("all instruments have insufficient PIT-visible"
                            in item for item in result.anomalies))

    # ------------------------------------------------------------------ F1-B45
    def test_f1_b45_an_invalid_adjusted_close_is_excluded_once_and_reported(
            self) -> None:
        """F1-B45 — an invalid adj_close excludes the row and is reported once.

        ``PricePoint`` refuses a non-positive ``adj_close`` at construction, so
        the invalid row is built with ``__new__`` here: it models a vendor row
        that reached the evaluator, not something the database can store.
        """
        instrument = self.seed()
        invalid_day = DAYS[5]
        points = []
        for point in self.repository.load_prices("AAA").points:
            if point.price_date != invalid_day:
                points.append(point)
                continue
            broken = PricePoint.__new__(PricePoint)
            for field in ("price_date", "close", "market_timestamp",
                          "available_at", "availability_source",
                          "availability_note", "fetched_at", "market",
                          "currency", "available_price_type",
                          "used_price_type", "source", "dividend", "split",
                          "revision_id"):
                object.__setattr__(broken, field, getattr(point, field))
            object.__setattr__(broken, "adj_close", 0.0)
            points.append(broken)
        injected = PriceSeries.from_points(
            "AAA", points, market="US", currency="USD", source="test")

        observations = collect_observations(
            instrument, injected.points, session=START,
            calendar=calendar_for("US"))
        self.assertNotIn(invalid_day,
                         [item.price_date for item in observations.observations])
        self.assertIn(invalid_day,
                      [item.price_date for item in observations.exclusions])

        class InvalidAdjustedAccess(DataAccess):
            """Serves the injected row while honouring the PIT instant."""

            def prices(self_inner, instrument_, as_of, start=None, end=None):
                if instrument_.ticker != "AAA":
                    return super().prices(
                        instrument_, as_of, start=start, end=end)
                visible = [item for item in injected.points
                           if item.available_at is None
                           or item.available_at <= as_of]
                if end is not None:
                    visible = [item for item in visible
                               if item.price_date <= end]
                return PriceSeries.from_points(
                    "AAA", visible, market="US", currency="USD", source="test")

        spec = self.spec(instrument, start=START, end=date(2025, 2, 28))
        result = run_engine(spec, InvalidAdjustedAccess(self.repository))
        reported = [item for item in result.anomalies
                    if item.startswith("momentum-invalid-price-excluded: AAA")]
        self.assertEqual(len(reported), 1)
        self.assertIn(invalid_day.isoformat(), reported[0])
        self.assertFalse(any(item.startswith("raw-price-fallback: AAA")
                             for item in result.anomalies))
        self.assertTrue(result.equity_curve)

if __name__ == "__main__":
    unittest.main()
