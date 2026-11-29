# -*- coding: utf-8 -*-
"""Service tests for G1 ``fa.application.data_management``.

Every test uses a temporary SQLite file; the production database is never
opened (see ``test_migration_008`` and ``test_data_backfill`` for the same rule).
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fa.application import data_management as service
from fa.data import coverage
from fa.data.database.repository import Repository
from fa.utils.calendars import calendar_for
from tests.fixtures.backtesting import build_store, fx_series, price_series, us_instrument

DAY = date(2024, 1, 2)
WINDOW = service.coverage_report  # just to keep the import used in one place
UTC = timezone.utc


def _fx_series(currency, start, days, rate=7.0):
    dates = []
    cursor = start
    while len(dates) < days:
        if cursor.weekday() < 5:
            dates.append(cursor)
        cursor += timedelta(days=1)
    return fx_series(currency, dates, [rate] * len(dates))


class ServiceCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "g1.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=60)

    def seed_ticker(self, ticker, days, *, market="US", currency="USD", base=100.0, start=None):
        instrument = us_instrument(ticker)
        days = tuple(days)
        series = price_series(instrument, days, base=base)
        self.repository.save_prices(series)

    FIXTURE_START = date(2025, 1, 6)
    FIXTURE_END = date(2025, 3, 28)

    def fixture_window(self):
        return dict(start=self.FIXTURE_START, end=self.FIXTURE_END, as_of=self.FIXTURE_END)


class CoverageTests(ServiceCase):
    def test_requires_an_explicit_repository_path(self) -> None:
        for bad in (None, "", "   "):
            with self.subTest(path=bad):
                with self.assertRaises(ValueError):
                    service.coverage_report(repository_path=bad)

    def test_reports_seeded_price_and_fx_series(self) -> None:
        report = service.coverage_report(repository_path=self.path, **self.fixture_window())
        keys = {(row.scope, row.key) for row in report.all_rows()}
        self.assertIn(("price", "LLY"), keys)
        self.assertIn(("price", "0700"), keys)
        self.assertIn(("fx", "USD"), keys)
        lly = next(row for row in report.price if row.key == "LLY")
        self.assertGreater(lly.rows, 0)
        self.assertEqual(lly.status, "good")
        self.assertIsNotNone(lly.coverage)
        self.assertGreaterEqual(lly.coverage or 0.0, 0.95)

    def test_window_defaults_are_bounded(self) -> None:
        report = service.coverage_report(repository_path=self.path)
        self.assertLess(report.window.start, report.window.end)
        self.assertLessEqual(report.window.end, report.window.as_of)

    def test_filters_restrict_the_rows(self) -> None:
        report = service.coverage_report(
            repository_path=self.path, tickers=["LLY"], currencies=["USD"]
        )
        self.assertEqual([row.key for row in report.price], ["LLY"])
        self.assertEqual([row.key for row in report.fx], ["USD"])

    def test_summary_counts_every_status(self) -> None:
        report = service.coverage_report(repository_path=self.path, **self.fixture_window())
        total = sum(report.summary.values())
        self.assertEqual(total, len(report.all_rows()))
        self.assertGreaterEqual(report.summary.get("good", 0), 1)

    def test_benchmark_coverage_is_reported(self) -> None:
        report = service.coverage_report(
            repository_path=self.path, benchmarks=[".NDX"], **self.fixture_window()
        )
        self.assertEqual([row.key for row in report.benchmark], [".NDX"])
        self.assertEqual(report.benchmark[0].scope, "benchmark")
        self.assertEqual(report.benchmark[0].status, "missing")
        sessions = coverage.sessions_between(
            calendar_for("US"), self.FIXTURE_START, self.FIXTURE_END
        )
        self.seed_ticker(".NDX", sessions)
        report = service.coverage_report(
            repository_path=self.path, benchmarks=[".NDX"], **self.fixture_window()
        )
        row = report.benchmark[0]
        self.assertEqual(row.status, "good")
        self.assertGreaterEqual(row.coverage or 0.0, 0.95)

    def test_benchmark_alias_is_normalised(self) -> None:
        report = service.coverage_report(
            repository_path=self.path, benchmarks=["NDX", "^NDX"], **self.fixture_window()
        )
        self.assertEqual([row.key for row in report.benchmark], [".NDX"])
        plan = service.plan_update(
            service.UpdateRequest(
                benchmarks=["NDX"], start=self.FIXTURE_START, end=self.FIXTURE_END
            ),
            repository_path=self.path,
        )
        self.assertTrue(plan.segments)
        self.assertTrue(all(segment.scope == "price" for segment in plan.segments))
        keys = [key for segment in plan.segments for key in segment.keys]
        self.assertIn(".NDX", keys)
        self.assertNotIn("NDX", keys)

    def test_summary_counts_benchmark_rows(self) -> None:
        report = service.coverage_report(
            repository_path=self.path, benchmarks=[".NDX"], **self.fixture_window()
        )
        self.assertEqual(sum(report.summary.values()), len(report.all_rows()))
        self.assertTrue(any(row.scope == "benchmark" for row in report.all_rows()))

    def test_coverage_never_migrates_or_writes_the_database(self) -> None:
        from unittest import mock

        import fa.data.database.connection as connection_module

        with mock.patch.object(
            connection_module, "initialise", side_effect=AssertionError("migrated")
        ):
            report = service.coverage_report(repository_path=self.path, **self.fixture_window())
        self.assertGreater(len(report.all_rows()), 0)

    def test_zero_rows_series_are_missing(self) -> None:
        report = service.coverage_report(repository_path=self.path, tickers=["TMO"])
        self.assertEqual(report.price, ())
        gaps = service.detect_gaps(
            service.coverage_report(repository_path=self.path, tickers=["LLY"])
        )
        self.assertTrue(all(gap.key != "TMO" for gap in gaps))

    def test_detect_gaps_flags_unknown_availability(self) -> None:
        from fa.models.market_data import PricePoint, PriceSeries

        points = tuple(
            PricePoint(price_date=day, close=50.0, market="US", currency="USD")
            for day in (date(2026, 11, 3), date(2026, 11, 4))
        )
        self.repository.save_prices(PriceSeries(ticker="OLD", points=points))
        report = service.coverage_report(
            repository_path=self.path,
            start=date(2026, 11, 1),
            end=date(2026, 11, 30),
            as_of=date(2026, 11, 30),
            tickers=["OLD"],
        )
        row = report.price[0]
        self.assertEqual(row.rows, 2)
        self.assertEqual(row.pit_visible_rows, 0)
        self.assertGreater(row.unknown_rows, 0)
        gaps = service.detect_gaps(report)
        self.assertIn("unknown_availability", {gap.kind for gap in gaps})


class GapDetectionTests(ServiceCase):
    def test_thirty_session_tail_is_a_gap(self) -> None:
        sessions = []
        cursor = date(2024, 1, 2)
        while len(sessions) < 30:
            if cursor.weekday() < 5:
                sessions.append(cursor)
            cursor += timedelta(days=1)
        self.seed_ticker("GAPPY", sessions)
        report = service.coverage_report(
            repository_path=self.path,
            start=sessions[0],
            end=sessions[-1] + timedelta(days=20),
            as_of=sessions[-1] + timedelta(days=20),
            tickers=["GAPPY"],
        )
        gaps = service.detect_gaps(report)
        kinds = {gap.kind for gap in gaps}
        self.assertIn("stale", kinds)
        stale = next(gap for gap in gaps if gap.kind == "stale")
        self.assertEqual(stale.severity, "warning")

    def test_a_missing_ticker_has_no_rows(self) -> None:
        row = coverage.CoverageRow(
            scope="price",
            key="NOPE",
            market="US",
            currency="USD",
            rows=0,
            first_date=None,
            last_date=None,
            expected_sessions=5,
            covered_sessions=0,
            coverage=0.0,
            pit_visible_rows=0,
            unknown_rows=0,
            last_available_at=None,
            status="missing",
        )
        report = coverage.CoverageReport(
            window=coverage.CoverageWindow(
                start=self.FIXTURE_START, end=self.FIXTURE_END, as_of=self.FIXTURE_END
            ),
            generated_at=datetime.now(UTC),
            price=(row,),
            fx=(),
            summary={"missing": 1},
        )
        gaps = service.detect_gaps(report)
        self.assertEqual([gap.kind for gap in gaps], ["no_rows"])


class PlanTests(ServiceCase):
    def test_missing_mode_plans_the_whole_window_for_empty_data(self) -> None:
        request = service.UpdateRequest(
            tickers=["TMO"], start=date(2024, 1, 2), end=date(2024, 2, 2), mode="missing"
        )
        plan = service.plan_update(request, repository_path=self.path)
        self.assertFalse(plan.is_empty)
        segment = plan.segments[0]
        self.assertEqual(segment.scope, "price")
        self.assertEqual(segment.keys, ("TMO",))
        self.assertEqual((segment.start, segment.end), (date(2024, 1, 2), date(2024, 2, 2)))

    def test_incremental_only_asks_for_the_tail(self) -> None:
        request = service.UpdateRequest(
            tickers=["LLY"], start=self.FIXTURE_START, end=date(2025, 12, 31),
            mode="incremental",
        )
        plan = service.plan_update(request, repository_path=self.path)
        self.assertFalse(plan.is_empty)
        self.assertEqual(plan.segments[0].start, date(2025, 3, 29))
        self.assertEqual(plan.segments[0].end, date(2025, 12, 31))

    def test_complete_data_plans_nothing(self) -> None:
        request = service.UpdateRequest(
            tickers=["LLY"], start=self.FIXTURE_START, end=self.FIXTURE_END,
            mode="incremental",
        )
        plan = service.plan_update(request, repository_path=self.path)
        self.assertTrue(plan.is_empty)
        self.assertIn(service.EMPTY_PLAN_TEXT, plan.describe())

    def test_cny_is_skipped_not_downloaded(self) -> None:
        request = service.UpdateRequest(
            currencies=["CNY", "USD"], start=date(2026, 1, 1), end=date(2026, 1, 10)
        )
        plan = service.plan_update(request, repository_path=self.path)
        self.assertTrue(any("CNY" in line for line in plan.skipped))
        self.assertTrue(all(segment.scope == "fx" for segment in plan.segments))
        self.assertNotIn("CNY", plan.segments[0].keys)

    def test_unknown_keys_are_still_planned(self) -> None:
        request = service.UpdateRequest(
            tickers=["UNKNOWN"], start=date(2024, 1, 2), end=date(2024, 1, 12)
        )
        plan = service.plan_update(request, repository_path=self.path)
        self.assertEqual(plan.segments[0].keys, ("UNKNOWN",))

    def test_benchmark_aliases_are_normalised_in_the_plan(self) -> None:
        plan = service.plan_update(
            service.UpdateRequest(
                benchmarks=["NDX", "^NDX"], start=date(2024, 1, 2), end=date(2024, 2, 2)
            ),
            repository_path=self.path,
        )
        self.assertEqual(plan.request.benchmarks, (".NDX",))
        self.assertIn(".NDX", [key for segment in plan.segments for key in segment.keys])

    def test_plan_rejects_bad_paths_and_dates(self) -> None:
        with self.assertRaises(ValueError):
            service.plan_update(service.UpdateRequest(), repository_path=None)
        with self.assertRaises(ValueError):
            service.plan_update(
                service.UpdateRequest(start=date(2024, 2, 1), end=date(2024, 1, 1)),
                repository_path=self.path,
            )
        with self.assertRaises(ValueError):
            service.UpdateRequest(mode="guess")


class FakeUpdater:
    def __init__(self, *, inserted=2, updated=1, revisions=0, skipped=None, boom=None):
        self.calls: list[Any] = []
        self.inserted = inserted
        self.updated = updated
        self.revisions = revisions
        self.skipped = dict(skipped or {})
        self.boom = boom

    def __call__(self, request, repository, *, now=None):
        self.calls.append((request, now))
        if self.boom is not None:
            raise self.boom
        return SimpleNamespace(
            series={key: object() for key in getattr(request, "tickers", getattr(request, "currencies", []))},
            inserted=self.inserted,
            updated=self.updated,
            revisions=self.revisions,
            downloads=1,
            skipped=dict(self.skipped),
            anomalies=[],
            warnings=[],
        )


class RunTests(ServiceCase):
    def _plan(self, **kwargs):
        return service.plan_update(
            service.UpdateRequest(
                **{
                    "tickers": ["TMO"],
                    "start": date(2024, 1, 2),
                    "end": date(2024, 2, 2),
                    **kwargs,
                }
            ),
            repository_path=self.path,
        )

    def test_success_writes_data_counts_and_a_log_row(self) -> None:
        prices = FakeUpdater()
        plan = self._plan()
        result = service.run_update(plan, repository_path=self.path, price_updater=prices)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "completed")
        self.assertEqual((result.inserted, result.updated, result.revisions), (2, 1, 0))
        self.assertEqual(len(prices.calls), 1)
        self.assertIsNotNone(result.update_id)
        runs = service.list_update_runs(repository_path=self.path)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "completed")
        self.assertEqual(runs[0]["update_id"], result.update_id)

    def test_an_fx_only_plan_says_fx_in_the_summary(self) -> None:
        plan = service.plan_update(
            service.UpdateRequest(
                currencies=["GBP"], start=date(2023, 11, 27), end=date(2023, 12, 8),
            ),
            repository_path=self.path,
        )
        result = service.run_update(plan, repository_path=self.path, fx_updater=FakeUpdater())
        self.assertTrue(result.ok)
        self.assertIn("匯率新增", result.summary_text())

    def test_the_log_records_the_requested_benchmark(self) -> None:
        plan = service.plan_update(
            service.UpdateRequest(
                benchmarks=[".NDX"], start=date(2024, 1, 2), end=date(2024, 2, 2)
            ),
            repository_path=self.path,
        )
        result = service.run_update(
            plan,
            repository_path=self.path,
            price_updater=FakeUpdater(),
            fx_updater=FakeUpdater(),
        )
        self.assertTrue(result.ok)
        runs = service.list_update_runs(repository_path=self.path)
        self.assertEqual(runs[0]["benchmarks_json"], [".NDX"])

    def test_any_skipped_key_makes_the_result_partial(self) -> None:
        prices = FakeUpdater(skipped={"TMO": "timeout"})
        result = service.run_update(self._plan(), repository_path=self.path, price_updater=prices)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "partial")
        self.assertIn("TMO：下載失敗（timeout）", result.errors)
        self.assertTrue(result.summary_text().startswith("資料補齊部分失敗"))

    def test_an_exception_does_not_abort_other_segments(self) -> None:
        prices = FakeUpdater(boom=RuntimeError("boom"))
        fx = FakeUpdater()
        plan = service.plan_update(
            service.UpdateRequest(
                tickers=["TMO"], currencies=["GBP"],
                start=date(2024, 1, 2), end=date(2024, 2, 2),
            ),
            repository_path=self.path,
        )
        self.assertEqual({segment.scope for segment in plan.segments}, {"price", "fx"})
        result = service.run_update(
            plan, repository_path=self.path, price_updater=prices, fx_updater=fx
        )
        self.assertFalse(result.ok)
        self.assertEqual(len(fx.calls), 1)
        self.assertTrue(any("boom" in error for error in result.errors))

    def test_empty_plan_calls_nothing_and_logs_nothing(self) -> None:
        prices = FakeUpdater()
        plan = service.plan_update(
            service.UpdateRequest(
                tickers=["LLY"], start=self.FIXTURE_START, end=self.FIXTURE_END,
                mode="incremental",
            ),
            repository_path=self.path,
        )
        self.assertTrue(plan.is_empty)
        result = service.run_update(plan, repository_path=self.path, price_updater=prices)
        self.assertTrue(result.ok)
        self.assertEqual(prices.calls, [])
        self.assertEqual(service.list_update_runs(repository_path=self.path), ())

    def test_dry_run_downloads_nothing(self) -> None:
        prices = FakeUpdater()
        plan = self._plan(dry_run=True)
        result = service.run_update(plan, repository_path=self.path, price_updater=prices)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "dry_run")
        self.assertIsNone(result.update_id)
        self.assertEqual(prices.calls, [])
        self.assertEqual(service.list_update_runs(repository_path=self.path), ())

    def test_a_log_failure_is_reported_without_losing_the_result(self) -> None:
        prices = FakeUpdater()

        class Broken(Repository):
            def save_data_update_run(self, record):  # noqa: D401 - test stub
                raise RuntimeError("disk full")

        original = service.Repository
        service.Repository = Broken
        try:
            result = service.run_update(self._plan(), repository_path=self.path, price_updater=prices)
        finally:
            service.Repository = original
        self.assertTrue(result.ok)
        self.assertIn("disk full", result.log_error or "")

    def test_update_does_not_touch_backtest_runs(self) -> None:
        before = self.repository.count_backtest_runs()
        prices = FakeUpdater()
        service.run_update(self._plan(), repository_path=self.path, price_updater=prices)
        self.assertEqual(self.repository.count_backtest_runs(), before)

    def test_run_requires_an_explicit_path(self) -> None:
        with self.assertRaises(ValueError):
            service.run_update(self._plan(), repository_path="", price_updater=FakeUpdater())

    def test_log_limit_is_clamped(self) -> None:
        self.assertLessEqual(len(service.list_update_runs(repository_path=self.path, limit=500)), 200)
        self.assertGreaterEqual(len(service.list_update_runs(repository_path=self.path, limit=0)), 0)


if __name__ == "__main__":
    unittest.main()
