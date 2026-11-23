# -*- coding: utf-8 -*-
"""Stage F1-2 tests: verified 2023–2024 calendars, warm-up planning, preflight.

Groups (Stage F1 review, m14646):

* F1-A11 — the 2024-01-03 / window-20 case walks back into December 2023 on the
  US calendar and lands on 2023-12-04;
* F1-A12 — 2023 and 2024 are complete, verified holiday tables;
* F1-A13 — a warm-up year without a table reports ``calendar-fallback``;
* F1-A14 — per-market calendars answer the same date range independently;
* F1-A15 — the two Chinese calendar entry points agree;
* F1-A16 — a warm-up that spans a year boundary;
* F1-A17 — a window of 252 sessions.

The preflight groups cover the four states of the F1-1 classification
(``no_historical_records`` / ``no_pit_visible_records`` / ``insufficient_history``
/ ``ready``), the "every instrument excluded" abort message and the Stage F2
requirement that the warm-up enters the data fingerprint.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fa.application.backtesting import preflight_momentum
from fa.backtesting.models import BacktestSpecError, Instrument, StrategySpec, Weighting
from fa.backtesting.runner import data_fingerprint
from fa.backtesting.data_access import DataAccess
from fa.backtesting.warmup import (
    CALENDAR_FALLBACK,
    INSUFFICIENT_HISTORY,
    NO_HISTORICAL_RECORDS,
    NO_PIT_VISIBLE_RECORDS,
    READY,
    plan_warmup,
    plan_warmups,
    required_sessions,
)
from fa.data.database.repository import Repository
from fa.data.price_pipeline import infer_availability
from fa.models.market_data import AvailabilitySource, PricePoint, PriceSeries
from fa.utils.calendar import CN_HOLIDAYS
from fa.utils.calendars import (
    CalendarError,
    CalendarCoverage,
    calendar_coverage,
    calendar_for,
    get_calendar,
    years_between,
)
from fa.utils.calendars.china import ChinaCalendar
from fa.utils.calendars.hong_kong import HOLIDAYS_HK
from fa.utils.calendars.japan import HOLIDAYS_JP
from fa.utils.calendars.us import HOLIDAYS_US


def _spec(start: date, end: date, *, window: int | None = 20) -> StrategySpec:
    return StrategySpec(
        spec_id="f1",
        universe=(Instrument("LLY", "US", "USD"),),
        weighting=Weighting.MOMENTUM,
        start=start,
        end=end,
        initial_capital=100_000.0,
        momentum_window=window,
    )


def _trading_days(calendar, first: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = first
    while len(days) < count:
        if calendar.is_trading_day(cursor):
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _series(ticker: str, days, *, market: str = "US",
            currency: str = "USD", source: str = "f1-test",
            publish_late: bool = False, legacy: bool = False) -> PriceSeries:
    points = []
    for index, day in enumerate(days):
        close = 100.0 + index
        if legacy:
            points.append(PricePoint(
                price_date=day, close=close, adj_close=close,
                available_at=None, availability_source=AvailabilitySource.UNKNOWN,
                market=market, currency=currency, source=source,
                available_price_type="close+adj_close",
                used_price_type="close+adj_close",
            ))
            continue
        available, _ = infer_availability(day, market)
        if publish_late:
            available = datetime(2099, 1, 1, tzinfo=timezone.utc)
        points.append(PricePoint(
            price_date=day, close=close, adj_close=close,
            available_at=available, availability_source=AvailabilitySource.INFERRED,
            market=market, currency=currency, source=source,
            available_price_type="close+adj_close",
            used_price_type="close+adj_close",
        ))
    return PriceSeries.from_points(ticker, points, market=market,
                                   currency=currency, source=source)


class _TempRepository:
    def setUp(self) -> None:  # noqa: D401 - unittest hook
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "f1.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)


# -- F1-A11 … F1-A17: calendars ------------------------------------------------
class WarmupPlanningTests(unittest.TestCase):
    def test_a11_2024_01_03_window_20_reaches_into_2023(self) -> None:
        spec = _spec(date(2024, 1, 3), date(2024, 3, 1))
        plan = plan_warmup(spec, spec.universe[0])
        self.assertEqual(plan.warmup_start, date(2023, 12, 4))
        self.assertEqual(plan.decision_start, date(2024, 1, 3))
        self.assertEqual(plan.required_sessions, 21)
        self.assertEqual(plan.coverage.years, (2023, 2024))
        self.assertEqual(plan.coverage.status, "covered")
        self.assertTrue(plan.ready)
        us = calendar_for("US")
        days = [day for day in _walk(plan.warmup_start, plan.decision_start)
                if us.is_trading_day(day)]
        self.assertEqual(len(days), 21, "warm-up must be 21 sessions inclusive")

    def test_a11_the_warmup_never_moves_the_backtest_start(self) -> None:
        spec = _spec(date(2024, 1, 3), date(2024, 3, 1))
        plan = plan_warmup(spec, spec.universe[0])
        self.assertEqual(spec.start, date(2024, 1, 3))
        self.assertLess(plan.warmup_start, spec.start)
        self.assertEqual(plan.decision_start, date(2024, 1, 3))

    def test_a11_sessions_not_calendar_days(self) -> None:
        spec = _spec(date(2024, 1, 3), date(2024, 3, 1))
        plan = plan_warmup(spec, spec.universe[0])
        # 2023-12-04 → 2024-01-03 is 30 calendar days but 21 US sessions: the
        # walk-back must skip Christmas and the two weekends.
        self.assertEqual((plan.decision_start - plan.warmup_start).days, 30)
        self.assertNotEqual(plan.warmup_start, plan.decision_start - timedelta(days=20))

    def test_a12_2023_and_2024_tables_are_complete(self) -> None:
        self.assertIn(2023, HOLIDAYS_US)
        self.assertIn(2024, HOLIDAYS_US)
        self.assertIn(2023, HOLIDAYS_HK)
        self.assertIn(2024, HOLIDAYS_HK)
        self.assertIn(2023, HOLIDAYS_JP)
        self.assertIn(2024, HOLIDAYS_JP)
        for year in (2023, 2024):
            self.assertEqual(len(HOLIDAYS_US[year]), 10, f"US {year}")
            self.assertGreaterEqual(len(HOLIDAYS_HK[year]), 15, f"HK {year}")
            self.assertGreaterEqual(len(HOLIDAYS_JP[year]), 17, f"JP {year}")
            cn = {day for day in CN_HOLIDAYS if day.year == year}
            self.assertGreaterEqual(len(cn), 15, f"CN {year}")
        us = get_calendar("US")
        for day in (date(2023, 12, 25), date(2024, 1, 1), date(2024, 3, 29)):
            self.assertFalse(us.is_trading_day(day), day)
        # Good Friday is a US exchange holiday even though the bond market is open.
        self.assertFalse(us.is_trading_day(date(2023, 4, 7)))

    def test_a12_2024_lunar_new_year_gap_is_closed(self) -> None:
        hk = get_calendar("HK")
        for day in (date(2024, 2, 10), date(2024, 2, 12), date(2024, 2, 13)):
            self.assertFalse(hk.is_trading_day(day), day)
        jp = get_calendar("JP")
        for day in (date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3)):
            self.assertFalse(jp.is_trading_day(day), day)

    def test_a13_missing_year_reports_calendar_fallback(self) -> None:
        us = get_calendar("US")
        covered = calendar_coverage(us, date(2023, 12, 4), date(2024, 1, 3))
        self.assertEqual(covered.status, "covered")
        fallback = calendar_coverage(us, date(2022, 12, 1), date(2023, 1, 3))
        self.assertEqual(fallback.status, "calendar-fallback")
        self.assertEqual(fallback.unsupported_years, (2022,))
        self.assertFalse(fallback.covered)
        self.assertIn("2022", fallback.describe())
        spec = StrategySpec(
            spec_id="f1-old", universe=(Instrument("LLY", "US", "USD"),),
            weighting=Weighting.MOMENTUM, start=date(2023, 1, 3),
            end=date(2023, 3, 1), initial_capital=100_000.0, momentum_window=20,
        )
        plan = plan_warmup(spec, spec.universe[0])
        self.assertEqual(plan.coverage.status, "calendar-fallback")
        self.assertFalse(plan.ready)

    def test_a13_a_market_without_a_table_is_always_a_fallback(self) -> None:
        ch = calendar_for("CH")  # SIX: weekend-only FallbackCalendar
        coverage = calendar_coverage(ch, date(2024, 1, 2), date(2024, 3, 1))
        self.assertTrue(coverage.fallback_calendar)
        self.assertEqual(coverage.status, "calendar-fallback")
        self.assertIn("沒有經核實", coverage.describe())

    def test_a14_per_market_calendars_answer_the_same_range(self) -> None:
        start, end = date(2023, 12, 4), date(2024, 1, 3)
        counts = {}
        for market in ("US", "HK", "JP", "CN"):
            calendar = get_calendar(market)
            days = _trading_days(calendar, start, len(_trading_days(calendar, start, 400)))
            inside = [day for day in days if day <= end]
            counts[market] = len(inside)
            coverage = calendar_coverage(calendar, start, end)
            self.assertEqual(coverage.status, "covered", market)
        # 2024-01-01 is a holiday in all four markets, but the counts differ
        # because the Tokyo year-end close (1–3 January) costs Japan a session
        # and the Chinese New Year schedule costs Hong Kong none in this window.
        self.assertLess(counts["JP"], counts["US"])
        self.assertNotEqual(counts["CN"], counts["US"])

    def test_a15_china_entry_points_agree(self) -> None:
        calendar = ChinaCalendar()
        from fa.utils import calendar as legacy

        for year in (2023, 2024):
            legacy_days = {day for day in legacy.CN_HOLIDAYS if day.year == year}
            self.assertEqual(legacy_days, set(calendar.holidays[year]))
        for day in (date(2024, 2, 12), date(2024, 10, 1), date(2023, 1, 23)):
            self.assertFalse(calendar.is_trading_day(day), day)
            self.assertEqual(
                calendar.is_trading_day(day),
                legacy.is_cn_trading_day(day),
                f"CN entry points disagree on {day}",
            )

    def test_a16_warmup_spans_the_year_boundary(self) -> None:
        us = get_calendar("US")
        spec = _spec(date(2024, 1, 2), date(2024, 2, 1))
        plan = plan_warmup(spec, spec.universe[0])
        self.assertEqual(plan.warmup_start.year, 2023)
        self.assertEqual(plan.coverage.years, (2023, 2024))
        days = [day for day in _walk(plan.warmup_start, plan.decision_start)
                if us.is_trading_day(day)]
        self.assertEqual(len(days), 21)

    def test_a17_window_252_is_planned(self) -> None:
        us = get_calendar("US")
        # 253 US sessions back from 2024-03-01 lands in February 2023: the
        # year is in the table, but a longer window would leave it behind —
        # that is exactly the case the fallback branch guards.
        spec = _spec(date(2024, 3, 1), date(2024, 6, 3), window=252)
        plan = plan_warmup(spec, spec.universe[0])
        self.assertEqual(plan.required_sessions, 253)
        self.assertEqual(plan.coverage.status, "covered")
        self.assertEqual(plan.coverage.years, (2023, 2024))
        older = _spec(date(2023, 3, 1), date(2023, 6, 3), window=252)
        older_plan = plan_warmup(older, older.universe[0])
        self.assertEqual(older_plan.coverage.status, "calendar-fallback")
        self.assertEqual(set(older_plan.coverage.unsupported_years), {2022})
        days = [day for day in _walk(plan.warmup_start, plan.decision_start)
                if us.is_trading_day(day)]
        self.assertEqual(len(days), 253)

    def test_plan_warmups_uses_each_instrument_market(self) -> None:
        spec = StrategySpec(
            spec_id="mix",
            universe=(Instrument("LLY", "US", "USD"), Instrument("0700", "HK", "HKD")),
            weighting=Weighting.MOMENTUM,
            start=date(2024, 1, 3), end=date(2024, 3, 1),
            initial_capital=100_000.0, momentum_window=20,
        )
        plans = plan_warmups(spec)
        self.assertEqual([plan.market for plan in plans], ["US", "HK"])
        self.assertNotEqual(plans[0].warmup_start, plans[1].warmup_start)

    def test_required_sessions_and_non_momentum(self) -> None:
        spec = _spec(date(2024, 1, 3), date(2024, 3, 1))
        self.assertEqual(required_sessions(spec), 21)
        equal = StrategySpec(
            spec_id="eq", universe=(Instrument("LLY", "US", "USD"),),
            weighting=Weighting.EQUAL, start=date(2024, 1, 3),
            end=date(2024, 3, 1), initial_capital=100_000.0,
        )
        self.assertEqual(required_sessions(equal), 0)

    def test_years_between_and_reversed_range(self) -> None:
        self.assertEqual(years_between(date(2023, 12, 4), date(2024, 2, 1)), (2023, 2024))
        with self.assertRaises(CalendarError):
            years_between(date(2024, 2, 1), date(2023, 12, 4))

    def test_active_sessions_inside_the_range_are_skipped(self) -> None:
        us = get_calendar("US")
        spec = _spec(date(2024, 1, 1), date(2024, 3, 1))  # 1 January is a holiday
        plan = plan_warmup(spec, spec.universe[0])
        self.assertEqual(plan.decision_start, date(2024, 1, 2))
        self.assertFalse(us.is_trading_day(date(2024, 1, 1)))


def _walk(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


# -- preflight states ---------------------------------------------------------
class PreflightStateTests(_TempRepository, unittest.TestCase):
    def _seed(self, days, **kwargs):
        self.repository.save_prices(_series("LLY", days, **kwargs))
        return days

    def test_ready_when_the_warmup_is_fully_visible(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2023, 12, 4), 22)
        self._seed(sessions)
        spec = _spec(sessions[20], sessions[21])
        result = preflight_momentum(spec, self.path)
        self.assertTrue(result.strategy_ready)
        self.assertEqual(result.states, {"LLY": READY})
        item = result.instruments[0]
        self.assertEqual(item.pit_visible_in_warmup, 21)
        self.assertEqual(item.historical_record_count, 21)

    def test_no_historical_records(self) -> None:
        # Start in 2024-01-03 (warm-up 2023-12-04, in the table) but store only
        # January 2024, so the window is empty while the calendar is covered.
        sessions = _trading_days(get_calendar("US"), date(2024, 1, 2), 40)
        spec = _spec(date(2024, 1, 3), date(2024, 2, 1))
        self._seed([day for day in sessions if day > spec.start])
        self.assertEqual(self.repository.prices_as_of(
            "LLY", datetime(2024, 1, 3, 21, 30, tzinfo=timezone.utc),
            start=date(2023, 12, 4), end=date(2024, 1, 3)).points, [])
        result = preflight_momentum(spec, self.path)
        self.assertEqual(result.instruments[0].state, NO_HISTORICAL_RECORDS)
        self.assertIn("歷史價格", result.instruments[0].message)
        self.assertTrue(result.messages)

    def test_no_pit_visible_records(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2023, 12, 4), 22)
        self._seed(sessions, publish_late=True)
        spec = _spec(sessions[20], sessions[21])
        result = preflight_momentum(spec, self.path)
        self.assertEqual(result.instruments[0].state, NO_PIT_VISIBLE_RECORDS)
        self.assertIn("尚未公布", result.instruments[0].message)
        self.assertEqual(result.instruments[0].pit_visible_count, 0)

    def test_insufficient_history_after_pending_prices(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2023, 12, 4), 10)
        self._seed(sessions)
        later = sessions[-1] + timedelta(days=7)
        spec = _spec(later, later)
        result = preflight_momentum(spec, self.path)
        self.assertEqual(result.instruments[0].state, INSUFFICIENT_HISTORY)

    def test_insufficient_history(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2023, 12, 4), 10)
        self._seed(sessions)
        spec = _spec(sessions[-1], sessions[-1])
        result = preflight_momentum(spec, self.path)
        self.assertEqual(result.instruments[0].state, INSUFFICIENT_HISTORY)
        self.assertIn("需要 21 個", result.instruments[0].message)

    def test_legacy_unknown_rows_never_count(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2023, 12, 4), 22)
        self._seed(sessions, legacy=True)
        spec = _spec(sessions[20], sessions[21])
        result = preflight_momentum(spec, self.path)
        self.assertEqual(result.instruments[0].state, NO_PIT_VISIBLE_RECORDS)
        self.assertEqual(result.instruments[0].pit_visible_count, 0)

    def test_calendar_fallback_blocks_without_promising_sessions(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2022, 12, 1), 25)
        self._seed(sessions)
        spec = _spec(date(2023, 1, 3), sessions[-1])
        result = preflight_momentum(spec, self.path)
        self.assertEqual(result.instruments[0].state, CALENDAR_FALLBACK)
        self.assertIn("日曆未收錄", result.instruments[0].message)

    def test_every_instrument_blocked_reports_the_silent_cash_refusal(self) -> None:
        spec = _spec(date(2024, 1, 3), date(2024, 3, 1))
        result = preflight_momentum(spec, self.path)
        self.assertTrue(result.blocked)
        self.assertFalse(result.strategy_ready)
        self.assertTrue(any("全現金" in message for message in result.messages))

    def test_preflight_is_read_only(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2023, 12, 4), 22)
        self._seed(sessions)
        before = self.path.stat().st_mtime_ns
        spec = _spec(sessions[20], sessions[21])
        preflight_momentum(spec, self.path)
        preflight_momentum(spec, self.path)
        self.assertEqual(self.path.stat().st_mtime_ns, before)
        self.assertEqual(self.repository.count_backtest_runs(), 0)

    def test_non_momentum_spec_has_no_preflight_demand(self) -> None:
        equal = StrategySpec(
            spec_id="eq", universe=(Instrument("LLY", "US", "USD"),),
            weighting=Weighting.EQUAL, start=date(2024, 1, 3),
            end=date(2024, 3, 1), initial_capital=100_000.0,
        )
        result = preflight_momentum(equal, self.path)
        self.assertEqual(result.required_sessions, 0)
        self.assertFalse(result.strategy_ready)
        self.assertTrue(result.messages)

    def test_naive_now_is_rejected(self) -> None:
        spec = _spec(date(2024, 1, 3), date(2024, 3, 1))
        with self.assertRaises(ValueError):
            preflight_momentum(spec, self.path, now=datetime(2024, 1, 1))

    def test_non_spec_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            preflight_momentum({"spec_id": "x"})  # type: ignore[arg-type]


class WarmupFingerprintTests(_TempRepository, unittest.TestCase):
    def _fingerprint(self, spec, as_of):
        access = DataAccess(self.repository)
        sessions = _trading_days(get_calendar("US"), spec.start, 5)
        return data_fingerprint(spec, access, sessions=sessions, lag_minutes=30,
                                warmup_plans=plan_warmups(spec)), sessions

    def test_the_warmup_block_changes_the_fingerprint(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2024, 1, 3), 10)
        self.repository.save_prices(_series("LLY", sessions))
        spec = _spec(sessions[0], sessions[-1])
        access = DataAccess(self.repository)
        without = data_fingerprint(spec, access, sessions=sessions[:5], lag_minutes=30)
        with_warmup = data_fingerprint(
            spec, access, sessions=sessions[:5], lag_minutes=30,
            warmup_plans=plan_warmups(spec))
        self.assertNotEqual(without, with_warmup)

    def test_a_different_window_changes_the_fingerprint(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2024, 1, 3), 30)
        self.repository.save_prices(_series("LLY", sessions))
        access = DataAccess(self.repository)
        first = _spec(sessions[0], sessions[-1], window=20)
        second = _spec(sessions[0], sessions[-1], window=21)
        hash_one = data_fingerprint(first, access, sessions=sessions[:5], lag_minutes=30,
                                    warmup_plans=plan_warmups(first))
        hash_two = data_fingerprint(second, access, sessions=sessions[:5], lag_minutes=30,
                                    warmup_plans=plan_warmups(second))
        self.assertNotEqual(hash_one, hash_two)

    def test_non_momentum_fingerprint_is_unchanged(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2024, 1, 3), 10)
        self.repository.save_prices(_series("LLY", sessions))
        equal = StrategySpec(
            spec_id="eq", universe=(Instrument("LLY", "US", "USD"),),
            weighting=Weighting.EQUAL, start=sessions[0], end=sessions[-1],
            initial_capital=100_000.0,
        )
        access = DataAccess(self.repository)
        plain = data_fingerprint(equal, access, sessions=sessions[:5], lag_minutes=30)
        with_empty = data_fingerprint(equal, access, sessions=sessions[:5],
                                      lag_minutes=30, warmup_plans=())
        self.assertEqual(plain, with_empty)


class RunnerRefusalTests(_TempRepository, unittest.TestCase):
    def test_calendar_fallback_refuses_to_run(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2022, 12, 1), 25)
        self.repository.save_prices(_series("LLY", sessions))
        spec = _spec(date(2023, 1, 3), sessions[-1])
        with self.assertRaises(ValueError) as caught:
            from fa.backtesting import run_backtest

            run_backtest(spec, self.repository, now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertIn("日曆", str(caught.exception))
        self.assertEqual(self.repository.count_backtest_runs(), 0)

    def test_a_covered_range_still_checks_pit_history(self) -> None:
        sessions = _trading_days(get_calendar("US"), date(2024, 1, 2), 30)
        self.repository.save_prices(_series("LLY", sessions))
        spec = _spec(sessions[0], sessions[-1])
        from fa.backtesting import run_backtest

        from fa.backtesting.engine import MomentumHistoryUnavailableError

        # F1-3B: the covered calendar only makes the run *possible*; the first
        # momentum decision still needs PIT history before it, which this store
        # does not have, so the run aborts instead of silently holding cash.
        with self.assertRaises(MomentumHistoryUnavailableError):
            run_backtest(
                spec, self.repository,
                now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.repository.count_backtest_runs(), 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
