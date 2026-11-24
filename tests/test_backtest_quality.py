# -*- coding: utf-8 -*-
"""F3 data-quality summary tests (F3-A01…A10, A15–A18)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fa.backtesting.data_access import (
    BacktestDataIntegrityError,
    DataAccess,
)
from fa.backtesting.engine import run_engine
from fa.backtesting.models import (
    DATA_SKIP_STATUSES,
    QUALITY_GOOD,
    QUALITY_POOR,
    QUALITY_WARNING,
    AssetQuality,
    BacktestSpecError,
    DataQualityReport,
    Instrument,
    Weighting,
    grade_for,
)
from fa.backtesting.quality import assess_quality
from fa.backtesting import quality as quality_module
from fa.backtesting.runner import resolve_config, run_id_for
from fa.data.database.repository import Repository
from fa.models.market_data import PriceSeries
from fa.utils.calendars import calendar_for
from tests.fixtures.backtesting import (
    NOW,
    START,
    build_store,
    fx_series,
    make_spec,
    price_point,
    price_series,
    trading_days,
)

UTC = timezone.utc


def _grid(spec) -> tuple[date, ...]:
    calendars = {market: calendar_for(market)
                 for market in {item.market for item in spec.universe}}
    days = []
    cursor = spec.start
    while cursor <= spec.end:
        if any(cal.is_trading_day(cursor) for cal in calendars.values()):
            days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def _publish_late(repository, path: Path, day: date, close: float, when: datetime) -> None:
    """Replace one stored bar with a first publication that is late for ``day``.

    Re-saving over an existing row is a *revision* (the repository correctly
    pushes its availability forward), so a "not yet published" price has to be
    built by removing the row first and then inserting a single late point.
    """
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            conn.execute("DELETE FROM market_prices WHERE ticker = 'LLY' AND price_date = ?",
                         (day.isoformat(),))
            conn.execute("DELETE FROM price_revisions WHERE ticker = 'LLY' AND price_date = ?",
                         (day.isoformat(),))
    finally:
        conn.close()
    repository.save_prices(PriceSeries(
        ticker="LLY", points=(price_point(day, close, available_at=when),)))


def _run(spec, repository):
    return run_engine(
        spec,
        DataAccess(repository),
        decision_lag_minutes=30,
        execution_lag_sessions=1,
        fractional_shares=True,
    )


def _assess(spec, result, repository, lag_minutes: int = 30):
    return assess_quality(
        spec,
        data_access=DataAccess(repository),
        grid=_grid(spec),
        result=result,
        lag_minutes=lag_minutes,
    )


class QualityCase(unittest.TestCase):
    """A small two-venue store (US/HK) plus a helper that assesses it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "quality.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)
        self.store = build_store(self.repository, days=40)

    def spec(self, **kwargs):
        return make_spec(self.store, sessions=40, drift_threshold=0.0, **kwargs)

    def quality(self, spec=None):
        spec = spec or self.spec()
        result = _run(spec, self.repository)
        return _assess(spec, result, self.repository), result


class ModelValidationTests(unittest.TestCase):
    def asset(self, **overrides):
        base = dict(
            ticker="AAA", market="US", currency="USD", sessions=10,
            priced_sessions=10, fx_sessions=10, fx_covered_sessions=10,
            momentum_required=None, momentum_visible=None, stale_valuations=0,
            excluded_reason=None, price_coverage=1.0, fx_coverage=1.0,
            momentum_coverage=None,
        )
        base.update(overrides)
        return AssetQuality(**base)

    def test_a_valid_asset_round_trips(self) -> None:
        asset = self.asset()
        self.assertEqual(AssetQuality.from_dict(asset.to_dict()), asset)

    def test_price_coverage_must_match_the_counts(self) -> None:
        with self.assertRaises(BacktestSpecError):
            self.asset(price_coverage=0.5)

    def test_priced_cannot_exceed_sessions(self) -> None:
        with self.assertRaises(BacktestSpecError):
            self.asset(priced_sessions=11)

    def test_fx_coverage_is_none_exactly_when_there_is_no_fx(self) -> None:
        with self.assertRaises(BacktestSpecError):
            self.asset(fx_sessions=0, fx_covered_sessions=0, fx_coverage=1.0)
        with self.assertRaises(BacktestSpecError):
            self.asset(fx_coverage=0.9)

    def test_momentum_counts_come_in_pairs(self) -> None:
        with self.assertRaises(BacktestSpecError):
            self.asset(momentum_required=21, momentum_visible=None,
                       momentum_coverage=None)

    def test_report_rejects_unknown_codes_and_bad_grades(self) -> None:
        asset = self.asset()
        with self.assertRaises(BacktestSpecError):
            DataQualityReport(grade="perfect", score=100.0, price_coverage=1.0,
                              fx_coverage=None, momentum_coverage=None,
                              assets=(asset,))
        with self.assertRaises(BacktestSpecError):
            DataQualityReport(grade="good", score=100.0, price_coverage=1.0,
                              fx_coverage=None, momentum_coverage=None,
                              assets=(asset,), reasons=("not_a_reason",))
        with self.assertRaises(BacktestSpecError):
            DataQualityReport(grade="good", score=100.0, price_coverage=1.0,
                              fx_coverage=None, momentum_coverage=None,
                              assets=(asset,), skipped_orders={"skipped_market_closed": 1})

    def test_report_round_trips_including_none_coverages(self) -> None:
        asset = self.asset()
        report = DataQualityReport(
            grade="good", score=100.0, price_coverage=1.0, fx_coverage=None,
            momentum_coverage=None, assets=(asset,))
        self.assertEqual(DataQualityReport.from_dict(report.to_dict()), report)


class DenominatorTests(QualityCase):
    def test_each_venue_uses_its_own_sessions(self) -> None:
        # 2025-01-06 … 2025-01-17 includes 2025-01-09, when the US was closed.
        spec = make_spec(sessions=10, drift_threshold=0.0)
        result = _run(spec, self.repository)
        report = _assess(spec, result, self.repository)
        by_ticker = {asset.ticker: asset for asset in report.assets}
        self.assertEqual(by_ticker["LLY"].sessions, 9)
        self.assertEqual(by_ticker["0700"].sessions, 10)
        self.assertEqual(len(_grid(spec)), 10)
        self.assertEqual(by_ticker["LLY"].price_coverage, 1.0)


class PitPriceTests(QualityCase):
    def test_a_price_published_after_the_decision_instant_is_not_counted(self) -> None:
        day = date(2025, 1, 8)
        _publish_late(self.repository, self.path, day, 107.0,
                      datetime(2025, 1, 8, 22, 0, tzinfo=UTC))
        report, _ = self.quality()
        lly = next(asset for asset in report.assets if asset.ticker == "LLY")
        self.assertEqual(lly.priced_sessions, lly.sessions - 1)
        self.assertLess(lly.price_coverage, 1.0)


class FxCoverageTests(QualityCase):
    def test_foreign_currency_has_a_coverage_and_cny_is_not_applicable(self) -> None:
        report, _ = self.quality()
        foreign = next(asset for asset in report.assets if asset.ticker == "0700")
        self.assertIsNotNone(foreign.fx_coverage)

        # Instruments cannot hold CNY (the base currency is not a holding
        # currency), so the "not applicable" rule is proven at the reader
        # boundary and at the model: no FX sessions must mean no coverage.
        sessions = [date(2025, 1, 6)]
        self.assertEqual(
            quality_module._read_fx(DataAccess(self.repository), self.store.us,
                                    sessions, self.spec(), 30, needs_fx=False),
            (0, 0, False))
        asset = AssetQuality(
            ticker="AAA", market="US", currency="CNY", sessions=10,
            priced_sessions=10, fx_sessions=0, fx_covered_sessions=0,
            momentum_required=None, momentum_visible=None, stale_valuations=0,
            excluded_reason=None, price_coverage=1.0, fx_coverage=None,
            momentum_coverage=None,
        )
        self.assertIsNone(asset.fx_coverage)


class MomentumCoverageTests(QualityCase):
    def setUp(self) -> None:
        super().setUp()
        days = trading_days(80)
        self.days = days
        self.repository.save_prices(price_series(self.store.us, days, base=100.0, step=1.0))
        self.repository.save_prices(price_series(self.store.hk, days, base=400.0, step=2.0))
        self.repository.save_fx(fx_series("USD", days, {day: 7.10 for day in days}))
        self.repository.save_fx(fx_series("HKD", days, {day: 0.91 for day in days}))

    def test_the_window_uses_the_engine_observation_count(self) -> None:
        spec = make_spec(
            store=self.store, start=self.days[25], end=self.days[65],
            weighting=Weighting.MOMENTUM, momentum_window=20,
            drift_threshold=0.0,
        )
        report, _ = self.quality(spec)
        for asset in report.assets:
            self.assertEqual(asset.momentum_required, 21)
            self.assertEqual(asset.momentum_visible, 21)
            self.assertEqual(asset.momentum_coverage, 1.0)
            self.assertIsNone(asset.excluded_reason)

    def test_non_momentum_has_no_momentum_coverage(self) -> None:
        report, _ = self.quality()
        for asset in report.assets:
            self.assertIsNone(asset.momentum_required)
            self.assertIsNone(asset.momentum_coverage)
        self.assertIsNone(report.momentum_coverage)

    def test_a_late_listing_is_excluded_for_insufficient_history(self) -> None:
        late = Instrument("LATE", "US", "USD")
        self.repository.save_prices(price_series(late, self.days[50:], base=50.0, step=0.5))
        spec = make_spec(
            store=self.store, start=self.days[25], end=self.days[65],
            universe=(self.store.us, self.store.hk, late),
            weighting=Weighting.MOMENTUM, momentum_window=20,
            drift_threshold=0.0,
        )
        report, _ = self.quality(spec)
        late_asset = next(asset for asset in report.assets if asset.ticker == "LATE")
        self.assertEqual(late_asset.excluded_reason, "insufficient_momentum_history")
        self.assertIn("LATE", report.excluded_assets)
        self.assertLess(late_asset.momentum_coverage, 1.0)
        self.assertIn("momentum_assets_excluded", report.reasons)
        self.assertLess(report.momentum_coverage, 1.0)


class StaleAndSkipTests(QualityCase):
    def test_stale_valuations_match_the_engine_ledger(self) -> None:
        day = date(2025, 1, 8)
        _publish_late(self.repository, self.path, day, 107.0,
                      datetime(2025, 1, 8, 22, 0, tzinfo=UTC))
        report, result = self.quality()
        self.assertGreaterEqual(len(result.stale_valuations), 1)
        self.assertEqual(report.stale_valuations,
                         sum(asset.stale_valuations for asset in report.assets))
        self.assertIn("stale_valuations_present", report.reasons)
        self.assertEqual(report.grade, "warning")

    def test_only_data_related_skips_are_counted(self) -> None:
        # A repository with prices but no FX: every Hong Kong order lacks a rate.
        fresh = Path(self._tmp.name) / "no_fx.db"
        repository = Repository(fresh)
        try:
            days = trading_days(40)
            repository.save_prices(price_series(
                Instrument("LLY", "US", "USD"), days, base=100.0, step=1.0))
            repository.save_prices(price_series(
                Instrument("0700", "HK", "HKD"), days, base=400.0, step=2.0))
            spec = make_spec(sessions=40, drift_threshold=0.0)
            result = _run(spec, repository)
            report = _assess(spec, result, repository)
            self.assertGreaterEqual(report.skipped_orders.get("skipped_missing_fx", 0), 1)
            self.assertTrue(set(report.skipped_orders) <= set(DATA_SKIP_STATUSES))
            self.assertNotIn("skipped_market_closed", report.skipped_orders)
            self.assertNotIn("skipped_zero_quantity", report.skipped_orders)
            self.assertIn("data_orders_skipped", report.reasons)
            # No FX at all means 0 % FX coverage, which is worse than "warning".
            self.assertEqual(report.grade, "invalid")
            self.assertIn("fx_below_poor", report.reasons)
        finally:
            repository.close()


class GradeTests(unittest.TestCase):
    def test_thresholds(self) -> None:
        self.assertEqual(grade_for(1.0), "good")
        self.assertEqual(grade_for(QUALITY_GOOD), "good")
        self.assertEqual(grade_for(QUALITY_GOOD - 1e-9), "warning")
        self.assertEqual(grade_for(QUALITY_WARNING), "warning")
        self.assertEqual(grade_for(QUALITY_WARNING - 1e-9), "poor")
        self.assertEqual(grade_for(QUALITY_POOR), "poor")
        self.assertEqual(grade_for(QUALITY_POOR - 1e-9), "invalid")

    def test_the_worst_dimension_wins_and_drives_the_score(self) -> None:
        asset = AssetQuality(
            ticker="AAA", market="US", currency="USD", sessions=10,
            priced_sessions=10, fx_sessions=10, fx_covered_sessions=9,
            momentum_required=None, momentum_visible=None, stale_valuations=0,
            excluded_reason=None, price_coverage=1.0, fx_coverage=0.9,
            momentum_coverage=None,
        )
        report = DataQualityReport(
            grade="poor", score=90.0, price_coverage=1.0, fx_coverage=0.9,
            momentum_coverage=None, assets=(asset,))
        self.assertEqual(report.grade, "poor")
        self.assertEqual(report.score, 90.0)


class IntegrityTests(QualityCase):
    def test_an_integrity_error_marks_the_run_invalid_without_raising(self) -> None:
        spec = self.spec()
        result = _run(spec, self.repository)

        class Broken(DataAccess):
            def price_at(self, instrument, as_of, session):
                raise BacktestDataIntegrityError("currency mismatch")

        report = assess_quality(
            spec, data_access=Broken(self.repository), grid=_grid(spec),
            result=result, lag_minutes=30)
        self.assertEqual(report.grade, "invalid")
        self.assertIn("data_integrity_error", report.reasons)


class PersistenceAndIdentityTests(QualityCase):
    def test_quality_round_trips_through_the_repository(self) -> None:
        from fa.backtesting import run_backtest

        spec = self.spec()
        run, created = run_backtest(spec, self.repository, now=NOW)
        self.assertTrue(created)
        self.assertIsNotNone(run.quality)
        stored = self.repository.load_backtest_run(run.run_id)
        self.assertEqual(stored.quality, run.quality)
        self.assertEqual(stored.quality.to_dict(), run.quality.to_dict())

    def test_quality_is_not_part_of_the_run_identity(self) -> None:
        from fa.backtesting import run_backtest

        spec = self.spec()
        run, _ = run_backtest(spec, self.repository, now=NOW)
        self.assertEqual(run.run_id,
                         run_id_for(spec, run.data_fingerprint, resolve_config(spec)))
        stripped = replace(run, quality=None)
        self.assertEqual(stripped.data_fingerprint, run.data_fingerprint)
        self.assertEqual(stripped.trades, run.trades)
        self.assertEqual(stripped.orders, run.orders)

    def test_a_failed_quality_insert_rolls_the_whole_run_back(self) -> None:
        from fa.backtesting import run_backtest
        from fa.data.database.connection import connect

        conn = connect(self.path)
        try:
            with conn:
                conn.execute(
                    "CREATE TRIGGER fail_quality BEFORE INSERT ON strategy_backtest_quality "
                    "BEGIN SELECT RAISE(ABORT, 'injected'); END")
        finally:
            conn.close()

        spec = self.spec()
        with self.assertRaises(Exception):
            run_backtest(spec, self.repository, now=NOW)
        conn = sqlite3.connect(str(self.path))
        try:
            for table in ("strategy_backtest_runs", "strategy_backtest_metrics",
                          "strategy_backtest_trades", "strategy_backtest_equity",
                          "strategy_backtest_rebalances", "strategy_backtest_orders",
                          "strategy_backtest_quality"):
                self.assertEqual(
                    conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0,
                    table)
        finally:
            conn.close()

    def test_assessment_is_read_only(self) -> None:
        spec = self.spec()
        result = _run(spec, self.repository)
        before = self.path.read_bytes()
        runs_before = self.repository.count_backtest_runs()
        _assess(spec, result, self.repository)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.repository.count_backtest_runs(), runs_before)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
