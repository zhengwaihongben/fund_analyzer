# -*- coding: utf-8 -*-
"""Tests for the read-only run comparison (F7)."""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from fa.backtesting.models import BacktestMetrics, EquityPoint
from fa.reporting.run_comparison import (
    BENCHMARK_WARNING,
    CURRENCY_WARNING,
    EQUITY_TABLE_LIMIT,
    METRIC_ORDER,
    NO_ALIGNED_WARNING,
    compare_runs,
    render_comparison,
)

NOW = datetime(2026, 1, 5, 22, 0, tzinfo=timezone.utc)
START = date(2025, 1, 6)


def sessions(count: int, start: date = START) -> list[date]:
    days: list[date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def curve(totals, benchmarks=None, *, first: date = START):
    rows = []
    for index, total in enumerate(totals):
        benchmark = benchmarks[index] if benchmarks else None
        rows.append(EquityPoint(session=sessions(len(totals), first)[index],
                                cash_base=0.0, holdings_base=total,
                                total_base=total, exposure=1.0,
                                benchmark_base=benchmark))
    return tuple(rows)


def quality(grade="good", score=99.0, price=1.0, fx=1.0, momentum=None,
            skipped=None):
    return SimpleNamespace(grade=grade, score=score, price_coverage=price,
                           fx_coverage=fx, momentum_coverage=momentum,
                           skipped_orders=dict(skipped or {}))


def run(run_id="left", totals=(100.0, 110.0), *, benchmarks=None,
        benchmark="NDX", currency="CNY", trades=0, initial=100.0,
        metrics=None, spec_id="fixture", anomalies=(), quality_report=None,
        start=START):
    metrics = metrics or BacktestMetrics(sessions=len(totals), trades=trades)
    spec_json = json.dumps({"initial_capital": initial, "benchmark": benchmark})
    return SimpleNamespace(
        run_id=run_id, spec_id=spec_id, start=start,
        end=sessions(len(totals), start)[-1], base_currency=currency,
        spec_json=spec_json, created_at=NOW, model_version="2.3.2",
        data_fingerprint="a" * 64, look_ahead_status="unknown",
        metrics=metrics, trades=(),
        equity_curve=curve(list(totals), benchmarks, first=start),
        anomalies=tuple(anomalies), quality=quality_report)


class IdentityTests(unittest.TestCase):
    def test_blank_run_id_is_rejected(self):
        with self.assertRaises(ValueError):
            compare_runs(run(""), run("b"))

    def test_same_run_is_rejected(self):
        with self.assertRaises(ValueError):
            compare_runs(run("x"), run("x"))

    def test_identity_carries_both_runs(self):
        left = run("a", spec_id="s1")
        right = run("b", totals=(100.0, 90.0), spec_id="s2")
        identity = compare_runs(left, right).identity
        self.assertEqual(identity.left_run_id, "a")
        self.assertEqual(identity.right_run_id, "b")
        self.assertEqual(identity.left_spec_id, "s1")
        self.assertEqual(identity.right_spec_id, "s2")
        self.assertTrue(identity.same_currency)
        self.assertTrue(identity.same_benchmark)

    def test_different_currency_warns(self):
        comparison = compare_runs(run("a"), run("b", currency="USD"))
        self.assertFalse(comparison.identity.same_currency)
        self.assertIn(CURRENCY_WARNING, comparison.warnings)

    def test_different_benchmark_hides_excess(self):
        left = run("a", benchmarks=[100.0, 105.0])
        right = run("b", benchmarks=[200.0, 190.0], benchmark="SPX")
        comparison = compare_runs(left, right)
        self.assertFalse(comparison.identity.same_benchmark)
        self.assertIn(BENCHMARK_WARNING, comparison.warnings)
        self.assertIsNone(comparison.summary.left_benchmark_return)
        self.assertIsNone(comparison.summary.left_excess_return)
        self.assertIsNone(comparison.summary.excess_difference)

    def test_dates_come_from_the_runs(self):
        left = run("a", totals=(100.0, 101.0, 102.0))
        right = run("b", totals=(100.0, 99.0), start=date(2025, 2, 3))
        identity = compare_runs(left, right).identity
        self.assertEqual(identity.left_start, START)
        self.assertEqual(identity.right_start, date(2025, 2, 3))


class SummaryTests(unittest.TestCase):
    def test_sessions_and_returns(self):
        comparison = compare_runs(run("a", (100.0, 120.0)),
                                  run("b", (100.0, 90.0)))
        summary = comparison.summary
        self.assertEqual(summary.left_sessions, 2)
        self.assertEqual(summary.right_sessions, 2)
        self.assertAlmostEqual(summary.left_total_return, 0.2)
        self.assertAlmostEqual(summary.right_total_return, -0.1)
        self.assertAlmostEqual(summary.total_return_difference, -0.3)
        self.assertAlmostEqual(summary.left_net_profit, 20.0)
        self.assertAlmostEqual(summary.right_net_profit, -10.0)
        self.assertAlmostEqual(summary.net_profit_difference, -30.0)

    def test_benchmark_and_excess_differences(self):
        comparison = compare_runs(run("a", (100.0, 110.0, 120.0),
                                      benchmarks=[100.0, 105.0, 110.0]),
                                  run("b", (100.0, 95.0, 90.0),
                                      benchmarks=[100.0, 102.0, 105.0]))
        summary = comparison.summary
        self.assertAlmostEqual(summary.left_benchmark_return, 0.10)
        self.assertAlmostEqual(summary.left_excess_return, 0.10)
        self.assertAlmostEqual(summary.right_excess_return, -0.15)
        self.assertAlmostEqual(summary.excess_difference, -0.25)

    def test_aligned_sessions_intersect(self):
        left = run("a", totals=(100.0, 101.0, 102.0, 103.0))
        right = run("b", totals=(100.0, 100.0), start=date(2025, 1, 8))
        self.assertEqual(compare_runs(left, right).summary.aligned_sessions, 2)

    def test_no_overlap_warns(self):
        left = run("a", totals=(100.0, 101.0))
        right = run("b", totals=(100.0, 99.0), start=date(2026, 3, 2))
        comparison = compare_runs(left, right)
        self.assertEqual(comparison.summary.aligned_sessions, 0)
        self.assertEqual(comparison.equity.sessions, ())
        self.assertIn(NO_ALIGNED_WARNING, comparison.warnings)


class MetricTests(unittest.TestCase):
    def test_thirteen_metrics_in_the_fixed_order(self):
        comparison = compare_runs(run("a"), run("b", totals=(100.0, 90.0)))
        self.assertEqual([diff.key for diff in comparison.metrics],
                         [key for key, _label, _kind in METRIC_ORDER])

    def test_difference_is_right_minus_left(self):
        left_metrics = BacktestMetrics(sessions=2, trades=1, cagr=0.10,
                                       sharpe=1.0, total_costs_base=5.0)
        right_metrics = BacktestMetrics(sessions=2, trades=3, cagr=0.25,
                                        sharpe=0.5, total_costs_base=7.5)
        comparison = compare_runs(run("a", metrics=left_metrics),
                                  run("b", metrics=right_metrics))
        by_key = {diff.key: diff for diff in comparison.metrics}
        self.assertAlmostEqual(by_key["cagr"].difference, 0.15)
        self.assertAlmostEqual(by_key["sharpe"].difference, -0.5)
        self.assertAlmostEqual(by_key["total_costs_base"].difference, 2.5)
        self.assertEqual(by_key["trades"].difference, 2)

    def test_missing_metric_stays_none(self):
        comparison = compare_runs(run("a"), run("b"))
        by_key = {diff.key: diff for diff in comparison.metrics}
        self.assertIsNone(by_key["cagr"].left)
        self.assertIsNone(by_key["cagr"].difference)


class EquityTests(unittest.TestCase):
    def test_normalised_to_one_hundred(self):
        comparison = compare_runs(run("a", (200.0, 220.0)),
                                  run("b", (50.0, 40.0)))
        equity = comparison.equity
        self.assertEqual(len(equity.sessions), 2)
        self.assertEqual(equity.left[0], 100.0)
        self.assertEqual(equity.right[0], 100.0)
        self.assertAlmostEqual(equity.left[1], 110.0)
        self.assertAlmostEqual(equity.right[1], 80.0)
        self.assertAlmostEqual(equity.differences[1], -30.0)

    def test_non_positive_base_yields_none(self):
        comparison = compare_runs(run("a", (0.0, 10.0)),
                                  run("b", (100.0, 110.0)))
        equity = comparison.equity
        self.assertIsNone(equity.left[0])
        self.assertIsNone(equity.left[1])
        self.assertIsNone(equity.differences[0])
        self.assertEqual(equity.right[0], 100.0)

    def test_table_is_capped_at_two_hundred_rows(self):
        totals = tuple(100.0 + index for index in range(205))
        comparison = compare_runs(
            run("a", totals),
            run("b", tuple(200.0 - 0.5 * index for index in range(205))))
        self.assertEqual(len(comparison.equity.sessions), 205)
        markdown = render_comparison(comparison)
        self.assertIn("省略前 5 個交易日", markdown)

    def test_single_point_curve(self):
        comparison = compare_runs(run("a", (100.0,)), run("b", (100.0,)))
        self.assertEqual(comparison.equity.left, (100.0,))
        self.assertEqual(comparison.equity.differences, (0.0,))


class QualityTests(unittest.TestCase):
    def test_quality_is_copied_from_both_runs(self):
        left = run("a", quality_report=quality("good", 99.5,
                                               skipped={"skipped_missing_fx": 2}),
                   anomalies=("ohlc",))
        right = run("b", totals=(100.0, 95.0), quality_report=None)
        comparison = compare_runs(left, right)
        self.assertEqual(comparison.quality.left_grade, "good")
        self.assertIsNone(comparison.quality.right_grade)
        self.assertEqual(comparison.quality.left_skipped,
                         (("skipped_missing_fx", 2),))
        self.assertEqual(comparison.quality.left_anomalies, 1)
        self.assertEqual(comparison.quality.right_anomalies, 0)

    def test_quality_section_without_records(self):
        markdown = render_comparison(compare_runs(run("a"), run("b")))
        self.assertIn("兩筆都沒有資料品質紀錄。", markdown)


class RenderTests(unittest.TestCase):
    def test_sections_in_order(self):
        markdown = render_comparison(compare_runs(
            run("a", (100.0, 110.0), benchmarks=[100.0, 104.0]),
            run("b", (100.0, 105.0), benchmarks=[100.0, 102.0])))
        headings = [line for line in markdown.splitlines()
                    if line.startswith("## ")]
        self.assertEqual(headings, [
            "## Identity", "## Performance", "## Benchmark",
            "## Exposure and drawdowns", "## Equity (normalised to 100)",
            "## Data quality", "## Provenance", "## Warnings"])

    def test_performance_section_carries_the_thirteen_metrics(self):
        left_metrics = BacktestMetrics(sessions=2, trades=1, cagr=0.10,
                                       annualised_vol=0.20, sharpe=1.0,
                                       sortino=1.5, max_drawdown=-0.05,
                                       calmar=2.0, turnover=3.0, hit_rate=0.6,
                                       exposure=0.9, cost_drag=0.01,
                                       total_costs_base=12.5)
        right_metrics = BacktestMetrics(sessions=2, trades=3, cagr=0.25,
                                        annualised_vol=0.10, sharpe=0.5,
                                        sortino=0.8, max_drawdown=-0.10,
                                        calmar=2.5, turnover=1.5, hit_rate=0.4,
                                        exposure=0.8, cost_drag=0.02,
                                        total_costs_base=20.0)
        markdown = render_comparison(compare_runs(
            run("a", metrics=left_metrics), run("b", metrics=right_metrics)))
        performance = markdown.split("## Performance", 1)[1].split("## ", 1)[0]
        for label in ("CAGR", "年化波動度", "Sharpe", "Sortino", "最大回撤",
                      "Calmar", "周轉率", "勝率", "平均曝險", "成本拖累",
                      "總成本（CNY）"):
            self.assertIn(f"| {label} |", performance)
        self.assertIn("| CAGR | +10.00% | +25.00% | +15.00% |", performance)
        self.assertIn("| 交易日 | 2 | 2 | — |", performance)
        self.assertIn("| 交易筆數 | 1 | 3 | 2 |", performance)

    def test_excess_difference_is_a_separate_line(self):
        markdown = render_comparison(compare_runs(
            run("a", (100.0, 110.0, 120.0),
                benchmarks=[100.0, 105.0, 110.0]),
            run("b", (100.0, 95.0, 90.0),
                benchmarks=[100.0, 102.0, 105.0])))
        self.assertIn("超額差異（右 − 左）：-25.00%", markdown)
        self.assertNotIn("| 超額差異 |", markdown)

    def test_equity_note_says_the_full_series_is_not_exported(self):
        totals = tuple(100.0 + index for index in range(205))
        markdown = render_comparison(compare_runs(
            run("a", totals),
            run("b", tuple(200.0 - 0.5 * index for index in range(205)))))
        self.assertIn("僅列最後 200 列", markdown)
        self.assertIn("完整序列不輸出", markdown)

    def test_missing_values_render_as_dash(self):
        markdown = render_comparison(compare_runs(run("a"), run("b")))
        self.assertIn("—", markdown)
        self.assertIn("# 回測比較：a vs b", markdown)


class PurityTests(unittest.TestCase):
    def test_comparing_never_opens_a_repository(self):
        from unittest import mock

        from fa.data.database import repository as repository_module

        with mock.patch.object(repository_module.Repository, "__init__",
                               side_effect=AssertionError("repository opened")):
            comparison = compare_runs(run("a"), run("b", totals=(100.0, 99.0)))
        self.assertEqual(len(comparison.metrics), 13)

    def test_module_has_no_database_import(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[1] / "fa" / "reporting"
                  / "run_comparison.py").read_text(encoding="utf-8-sig")
        for forbidden in ("import sqlite3", "fa.data.database",
                          "fa.backtesting.engine", "Repository("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
