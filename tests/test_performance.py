# -*- coding: utf-8 -*-
"""F5: the pure performance view (see ``fa/reporting/performance.py``).

The expected numbers are recomputed here with the standard library
(``statistics``, plain sums) instead of reusing the module's helpers, so a
wrong formula in the module cannot silently agree with the test.
"""
from __future__ import annotations

import json
import math
import statistics
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from fa.backtesting.models import BacktestMetrics, EquityPoint
from fa.reporting import performance

START = date(2025, 1, 6)


def curve_from(totals, benchmarks=None, exposures=None):
    benchmarks = benchmarks or [None] * len(totals)
    exposures = exposures or [0.5] * len(totals)
    points = []
    for index, total in enumerate(totals):
        points.append(EquityPoint(
            session=START + timedelta(days=index),
            cash_base=total * (1.0 - exposures[index]),
            holdings_base=total * exposures[index],
            total_base=float(total),
            exposure=float(exposures[index]),
            benchmark_base=benchmarks[index],
        ))
    return tuple(points)


def run_from(curve, *, initial_capital=100.0, risk_free=0.02, metrics=None,
             benchmark=None, anomalies=()):
    payload = {"initial_capital": initial_capital,
               "runtime": {"risk_free_rate": risk_free},
               "benchmark": benchmark}
    return SimpleNamespace(
        equity_curve=curve,
        metrics=metrics or BacktestMetrics(sessions=len(curve), trades=0),
        spec_json=json.dumps(payload),
        anomalies=tuple(anomalies),
    )


def daily_returns(totals):
    return [cur / prev - 1.0 for prev, cur in zip(totals, totals[1:])]


class SummaryTests(unittest.TestCase):
    def test_total_and_excess_return(self):
        curve = curve_from([100, 110, 105, 120, 115, 125],
                           [100, 105, 102, 110, 108, 115])
        report = performance.analyze_performance(run_from(curve))
        summary = report.summary
        self.assertEqual(summary.sessions, 6)
        self.assertAlmostEqual(summary.total_return, 0.25, places=12)
        self.assertAlmostEqual(summary.benchmark_return, 0.15, places=12)
        self.assertAlmostEqual(summary.excess_return, 0.10, places=12)
        self.assertAlmostEqual(summary.final_value, 125.0, places=12)
        self.assertAlmostEqual(summary.net_profit, 25.0, places=12)

    def test_metrics_are_presented_not_recomputed(self):
        metrics = BacktestMetrics(
            sessions=6, trades=3, cagr=0.4, annualised_vol=0.2, sharpe=1.5,
            sortino=2.5, max_drawdown=-0.1, calmar=4.0, turnover=0.7,
            hit_rate=0.6, exposure=0.55, cost_drag=-0.01, total_costs_base=12.5)
        curve = curve_from([100, 101])
        summary = performance.analyze_performance(run_from(curve, metrics=metrics)).summary
        self.assertEqual(summary.cagr, 0.4)
        self.assertEqual(summary.sortino, 2.5)
        self.assertEqual(summary.calmar, 4.0)
        self.assertEqual(summary.hit_rate, 0.6)
        self.assertEqual(summary.total_costs_base, 12.5)
        self.assertEqual(summary.sessions, len(curve))

    def test_one_point_has_no_total_return(self):
        report = performance.analyze_performance(run_from(curve_from([100])))
        self.assertIsNone(report.summary.total_return)
        self.assertAlmostEqual(report.summary.final_value, 100.0)
        self.assertIsNone(report.summary.net_profit) if report.summary.initial_capital is None else None
        self.assertEqual(report.drawdowns, ())
        self.assertEqual(report.rolling, ())

    def test_missing_initial_capital_leaves_net_profit_none(self):
        curve = curve_from([100, 110])
        report = performance.analyze_performance(run_from(curve, initial_capital=None))
        self.assertIsNone(report.summary.net_profit)
        self.assertAlmostEqual(report.summary.total_return, 0.1, places=12)

    def test_broken_spec_json_still_yields_a_report(self):
        run = run_from(curve_from([100, 110]))
        run.spec_json = "{not json"
        report = performance.analyze_performance(run)
        self.assertIsNone(report.summary.initial_capital)
        self.assertAlmostEqual(report.summary.total_return, 0.1, places=12)

    def test_empty_curve_is_a_zero_session_report(self):
        run = SimpleNamespace(
            equity_curve=(), metrics=BacktestMetrics(sessions=0, trades=0),
            spec_json="{}")
        report = performance.analyze_performance(run)
        self.assertEqual(report.summary.sessions, 0)
        self.assertIsNone(report.summary.total_return)
        self.assertIsNone(report.summary.final_value)
        self.assertFalse(report.benchmark.available)
        self.assertEqual(report.rolling, ())
        self.assertEqual(report.drawdowns, ())
        self.assertIsNone(report.exposure.average)


class RequestedBenchmarkTests(unittest.TestCase):
    """A named-but-missing benchmark must not read as "not provided"."""

    def test_a_requested_index_reports_the_engine_reason(self):
        curve = curve_from([100, 101, 102])
        report = performance.analyze_performance(run_from(
            curve, benchmark=".NDX",
            anomalies=("benchmark-unavailable: 找不到 .NDX 的價格紀錄",)))
        self.assertFalse(report.benchmark.available)
        self.assertTrue(report.benchmark.requested)
        self.assertEqual(report.benchmark.reason, "找不到 .NDX 的價格紀錄")

    def test_no_declared_benchmark_is_not_requested(self):
        report = performance.analyze_performance(run_from(curve_from([100, 101])))
        self.assertFalse(report.benchmark.requested)
        self.assertIsNone(report.benchmark.reason)

    def test_an_available_benchmark_carries_no_reason(self):
        curve = curve_from([100, 110, 105, 120], [100, 105, 102, 110])
        report = performance.analyze_performance(
            run_from(curve, benchmark="^NDX"))
        self.assertTrue(report.benchmark.available)
        self.assertTrue(report.benchmark.requested)
        self.assertIsNone(report.benchmark.reason)


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.strategy = [0.10, -0.05, 0.15, -0.02, 0.08]
        self.benchmark = [0.04, -0.02, 0.06, -0.01, 0.03]
        totals = [100.0]
        for value in self.strategy:
            totals.append(totals[-1] * (1.0 + value))
        levels = [100.0]
        for value in self.benchmark:
            levels.append(levels[-1] * (1.0 + value))
        self.report = performance.analyze_performance(
            run_from(curve_from(totals, levels)))

    def test_beta_and_correlation(self):
        covariance = statistics.covariance(self.strategy, self.benchmark)
        variance = statistics.variance(self.benchmark)
        correlation = statistics.correlation(self.strategy, self.benchmark)
        self.assertAlmostEqual(self.report.benchmark.beta, covariance / variance, places=12)
        self.assertAlmostEqual(self.report.benchmark.correlation, correlation, places=12)

    def test_tracking_error_and_information_ratio(self):
        differences = [left - right for left, right
                       in zip(self.strategy, self.benchmark)]
        expected_te = statistics.stdev(differences) * math.sqrt(252)
        expected_ir = statistics.mean(differences) / statistics.stdev(differences) * math.sqrt(252)
        self.assertAlmostEqual(self.report.benchmark.tracking_error, expected_te, places=10)
        self.assertAlmostEqual(self.report.benchmark.information_ratio, expected_ir, places=10)

    def test_up_and_down_capture(self):
        ups = [(s, b) for s, b in zip(self.strategy, self.benchmark) if b > 0]
        downs = [(s, b) for s, b in zip(self.strategy, self.benchmark) if b < 0]
        self.assertAlmostEqual(
            self.report.benchmark.up_capture,
            statistics.mean([s for s, _ in ups]) / statistics.mean([b for _, b in ups]),
            places=12)
        self.assertAlmostEqual(
            self.report.benchmark.down_capture,
            statistics.mean([s for s, _ in downs]) / statistics.mean([b for _, b in downs]),
            places=12)
        self.assertEqual(self.report.benchmark.aligned_sessions, 5)

    def test_without_benchmark_everything_is_none(self):
        curve = curve_from([100, 110, 120])
        comparison = performance.analyze_performance(run_from(curve)).benchmark
        self.assertFalse(comparison.available)
        self.assertEqual(comparison.aligned_sessions, 0)
        for name in ("benchmark_total_return", "excess_return", "beta", "correlation",
                     "tracking_error", "information_ratio", "up_capture", "down_capture"):
            self.assertIsNone(getattr(comparison, name), name)

    def test_a_single_benchmark_level_is_not_usable(self):
        curve = curve_from([100, 110, 120], [100, None, None])
        comparison = performance.analyze_performance(run_from(curve)).benchmark
        self.assertFalse(comparison.available)
        self.assertIsNone(comparison.benchmark_total_return)
        self.assertIsNone(comparison.beta)

    def test_gaps_reduce_the_aligned_count_without_interpolation(self):
        curve = curve_from([100, 110, 121, 133, 146],
                           [100, None, 110, 121, 133])
        comparison = performance.analyze_performance(run_from(curve)).benchmark
        self.assertEqual(comparison.aligned_sessions, 2)
        self.assertTrue(comparison.available)


class ExposureTests(unittest.TestCase):
    def test_average_minimum_maximum_and_counts(self):
        curve = curve_from([100] * 4,
                           exposures=[0.0, 0.5, 1.0, 0.25])
        summary = performance.analyze_performance(run_from(curve)).exposure
        self.assertAlmostEqual(summary.average, 0.4375, places=12)
        self.assertAlmostEqual(summary.average_cash, 0.5625, places=12)
        self.assertEqual(summary.minimum, 0.0)
        self.assertEqual(summary.maximum, 1.0)
        self.assertEqual(summary.fully_invested_sessions, 1)
        self.assertEqual(summary.empty_sessions, 1)

    def test_thresholds_count_near_values(self):
        curve = curve_from([100] * 4, exposures=[0.999, 0.9995, 0.001, 0.0005])
        summary = performance.analyze_performance(run_from(curve)).exposure
        self.assertEqual(summary.fully_invested_sessions, 2)
        self.assertEqual(summary.empty_sessions, 2)


class DrawdownTests(unittest.TestCase):
    def test_episodes_include_recovery_and_open_ones(self):
        # 100 → 120 → 90 → 125 → 100 → 80 (still below its 125 peak).
        # The list is sorted by depth, so the open -36% episode comes first.
        curve = curve_from([100, 120, 90, 125, 100, 80])
        episodes = performance.analyze_performance(run_from(curve)).drawdowns
        self.assertEqual(len(episodes), 2)
        deepest, recovered = episodes
        self.assertAlmostEqual(deepest.depth, 80 / 125 - 1.0, places=12)
        self.assertEqual(deepest.peak_session, START + timedelta(days=3))
        self.assertEqual(deepest.trough_session, START + timedelta(days=5))
        self.assertIsNone(deepest.recovery_session)
        self.assertIsNone(deepest.sessions_to_recover)
        self.assertAlmostEqual(recovered.depth, 90 / 120 - 1.0, places=12)
        self.assertEqual(recovered.peak_session, START + timedelta(days=1))
        self.assertEqual(recovered.trough_session, START + timedelta(days=2))
        self.assertEqual(recovered.recovery_session, START + timedelta(days=3))
        self.assertEqual(recovered.sessions_to_trough, 1)
        self.assertEqual(recovered.sessions_to_recover, 1)

    def test_only_the_five_deepest_episodes_are_kept(self):
        totals = [100.0]
        for level in (90, 80, 70, 60, 50, 40):
            totals.append(float(level))
            totals.append(100.0)  # every episode recovers to the 100 peak
        episodes = performance.analyze_performance(run_from(curve_from(totals))).drawdowns
        self.assertEqual(len(episodes), 5)
        self.assertAlmostEqual(episodes[0].depth, 0.4 - 1.0, places=12)
        self.assertTrue(all(left.depth <= right.depth
                            for left, right in zip(episodes, episodes[1:])))
        self.assertTrue(all(episode.recovery_session is not None
                            for episode in episodes))

    def test_flat_curve_has_no_episode(self):
        report = performance.analyze_performance(run_from(curve_from([100] * 5)))
        self.assertEqual(report.drawdowns, ())


class RollingTests(unittest.TestCase):
    def test_a_short_curve_has_no_window(self):
        report = performance.analyze_performance(run_from(curve_from([100, 110, 120])))
        self.assertEqual(report.rolling, ())

    def test_twenty_session_window_values(self):
        totals = [100.0]
        for value in [0.01, -0.02, 0.03, 0.0, 0.04] * 5:
            totals.append(totals[-1] * (1.0 + value))
        curve = curve_from(totals)
        report = performance.analyze_performance(run_from(curve))
        rows = [row for row in report.rolling if row.window == 20]
        self.assertEqual(len(rows), len(totals) - 20)
        first = rows[0]
        window_totals = totals[:21]
        self.assertAlmostEqual(first.total_return, totals[20] / totals[0] - 1.0, places=12)
        returns = daily_returns(window_totals)
        self.assertAlmostEqual(first.annualised_vol,
                               statistics.stdev(returns) * math.sqrt(252), places=10)
        excess = [value - ((1.02) ** (1 / 252) - 1) for value in returns]
        self.assertAlmostEqual(first.sharpe,
                               statistics.mean(excess) / statistics.stdev(excess)
                               * math.sqrt(252), places=8)
        self.assertLessEqual(first.max_drawdown, 0.0)
        self.assertEqual(first.session, curve[20].session)

    def test_sixty_session_window_needs_sixty_one_points(self):
        sixty = [100.0] * 61
        rows = [row for row in performance.analyze_performance(
            run_from(curve_from(sixty))).rolling if row.window == 60]
        self.assertEqual(len(rows), 1)
        short = [100.0] * 60
        rows = [row for row in performance.analyze_performance(
            run_from(curve_from(short))).rolling if row.window == 60]
        self.assertEqual(rows, [])

    def test_no_nan_or_inf_in_rolling_rows(self):
        totals = [0.0, 100.0, 0.0, 120.0] + [130.0] * 17 + [140.0] * 40
        report = performance.analyze_performance(run_from(curve_from(totals)))
        for row in report.rolling:
            for value in (row.total_return, row.annualised_vol, row.sharpe,
                          row.max_drawdown):
                if value is not None:
                    self.assertTrue(math.isfinite(value), (row, value))


class PurityTests(unittest.TestCase):
    def test_the_module_does_not_reach_the_data_layer(self):
        source = open(performance.__file__, encoding="utf-8").read()
        for forbidden in ("sqlite3", "fa.data.database", "fa.backtesting.engine",
                          "fa.backtesting.runner"):
            self.assertNotIn(forbidden, source, forbidden)

    def test_analysis_runs_with_the_repository_blocked(self):
        def boom(*args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("performance 不可開啟資料庫")

        run = run_from(curve_from([100, 110], [100, 105]))
        with mock.patch("fa.data.database.repository.Repository.__init__", boom):
            report = performance.analyze_performance(run)
        self.assertAlmostEqual(report.summary.total_return, 0.1, places=12)


if __name__ == "__main__":
    unittest.main()
