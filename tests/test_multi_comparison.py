# -*- coding: utf-8 -*-
"""A6: the pure multi-run comparison (ranking + equity intersection)."""
from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from fa.reporting import multi_comparison as module

START = date(2024, 1, 2)


def sessions(count: int, start: date = START) -> tuple[date, ...]:
    return tuple(start + timedelta(days=index) for index in range(count))


def metrics(**overrides):
    values = {name: None for name in module.RANK_METRICS}
    values.update(overrides)
    return SimpleNamespace(**values)


def run(run_id: str, *, values=None, sessions_count: int = 30,
        currency: str = "CNY", benchmark: str = ".NDX",
        start: date = START):
    days = sessions(sessions_count, start)
    curve = [
        SimpleNamespace(session=day, total_base=100.0 + index,
                        benchmark_base=None, exposure=1.0)
        for index, day in enumerate(days)
    ]
    return SimpleNamespace(
        run_id=run_id,
        spec_id=f"spec-{run_id}",
        model_version="v1",
        start=days[0],
        end=days[-1],
        metrics=metrics(**(values or {})),
        equity_curve=curve,
        quality=SimpleNamespace(grade="ok"),
        base_currency=currency,
        data_fingerprint=f"fp-{run_id}",
        spec_json=json.dumps({"benchmark": benchmark,
                              "initial_capital": 1000.0}),
    )


class ConstantsTests(unittest.TestCase):
    def test_column_and_metric_counts(self) -> None:
        self.assertEqual(len(module.MULTI_COLUMNS), 18)
        self.assertEqual(len(module.RANK_METRICS), 12)
        self.assertEqual(module.MAX_COMPARE_RUNS, 6)
        self.assertEqual(module.DEFAULT_RANK_METRIC, "sharpe")
        self.assertEqual(module.MIN_ALIGNED_SESSIONS, 20)


class ValidationTests(unittest.TestCase):
    def test_too_few_runs(self) -> None:
        with self.assertRaises(ValueError) as error:
            module.compare_many_runs([])
        self.assertIn("至少需要 2 筆回測", str(error.exception))
        with self.assertRaises(ValueError):
            module.compare_many_runs([run("a")])

    def test_too_many_runs(self) -> None:
        runs = [run(f"r{index}") for index in range(7)]
        with self.assertRaises(ValueError) as error:
            module.compare_many_runs(runs)
        self.assertIn("最多 6 筆回測", str(error.exception))
        self.assertIn("收到 7 筆", str(error.exception))

    def test_duplicate_and_blank_run_ids(self) -> None:
        with self.assertRaises(ValueError) as error:
            module.compare_many_runs([run("same"), run("same")])
        self.assertIn("run_id 重複：same", str(error.exception))
        with self.assertRaises(ValueError) as blank:
            module.compare_many_runs([run("a"), run("")])
        self.assertIn("run_id 不可為空", str(blank.exception))

    def test_unknown_metric(self) -> None:
        with self.assertRaises(ValueError) as error:
            module.compare_many_runs([run("a"), run("b")], rank_by="nope")
        self.assertIn("rank_by 必須是", str(error.exception))


class RankingTests(unittest.TestCase):
    def test_competition_ranks_with_ties(self) -> None:
        first = run("a", values={"sharpe": 0.5})
        second = run("b", values={"sharpe": 1.0})
        third = run("c", values={"sharpe": 1.0})
        comparison = module.compare_many_runs([first, second, third])
        self.assertEqual([item.run_id for item in comparison.runs],
                         ["b", "c", "a"])
        self.assertEqual([item.rank for item in comparison.runs], [1, 1, 3])

    def test_lower_is_better_metrics(self) -> None:
        first = run("a", values={"annualised_vol": 0.30})
        second = run("b", values={"annualised_vol": 0.10})
        third = run("c", values={"annualised_vol": 0.20})
        comparison = module.compare_many_runs(
            [first, second, third], rank_by="annualised_vol")
        self.assertEqual([item.run_id for item in comparison.runs],
                         ["b", "c", "a"])
        self.assertEqual([item.rank for item in comparison.runs], [1, 2, 3])

    def test_missing_metric_sorts_last_with_a_warning(self) -> None:
        first = run("a", values={"sharpe": 0.5})
        second = run("b", values={"sharpe": None})
        third = run("c", values={"sharpe": 1.0})
        comparison = module.compare_many_runs([first, second, third])
        self.assertEqual([item.run_id for item in comparison.runs],
                         ["c", "a", "b"])
        self.assertEqual(comparison.runs[-1].rank, 3)
        self.assertIn(
            module.MISSING_METRIC_WARNING.format(metric="sharpe"),
            comparison.warnings)

    def test_rerank_uses_the_stored_metrics_only(self) -> None:
        first = run("a", values={"sharpe": 0.5, "cagr": 0.20})
        second = run("b", values={"sharpe": 1.5, "cagr": 0.10})
        third = run("c", values={"sharpe": 1.0, "cagr": 0.30})
        comparison = module.compare_many_runs([first, second, third])
        self.assertEqual(comparison.runs[0].run_id, "b")
        reranked = module.rerank_comparison(comparison, rank_by="cagr")
        self.assertEqual(reranked.rank_by, "cagr")
        self.assertEqual([item.run_id for item in reranked.runs],
                         ["c", "a", "b"])
        self.assertEqual(reranked.alignment, comparison.alignment)


class AlignmentTests(unittest.TestCase):
    def test_equity_is_the_intersection_normalised_to_100(self) -> None:
        first = run("a", values={"sharpe": 1.0})
        second = run("b", values={"sharpe": 0.5},
                     start=START + timedelta(days=5), sessions_count=25)
        comparison = module.compare_many_runs([first, second])
        self.assertEqual(len(comparison.common_sessions), 25)
        self.assertEqual(comparison.runs[0].aligned_sessions, 25)
        for series in comparison.equity.values():
            self.assertEqual(series[0], 100.0)

    def test_short_intersection_warns(self) -> None:
        first = run("a", values={"sharpe": 1.0})
        second = run("b", values={"sharpe": 0.5},
                     start=START + timedelta(days=25), sessions_count=5)
        comparison = module.compare_many_runs([first, second])
        self.assertEqual(len(comparison.common_sessions), 5)
        self.assertIn(
            module.SHORT_ALIGNED_WARNING.format(count=5), comparison.warnings)

    def test_no_common_sessions_warns(self) -> None:
        first = run("a", values={"sharpe": 1.0})
        second = run("b", values={"sharpe": 0.5},
                     start=date(2025, 1, 1), sessions_count=5)
        comparison = module.compare_many_runs([first, second])
        self.assertEqual(comparison.common_sessions, ())
        self.assertIn(module.NO_ALIGNED_WARNING, comparison.warnings)

    def test_currency_and_benchmark_warnings(self) -> None:
        first = run("a", values={"sharpe": 1.0}, currency="CNY",
                    benchmark=".NDX")
        second = run("b", values={"sharpe": 0.5}, currency="USD",
                     benchmark="000300")
        comparison = module.compare_many_runs([first, second])
        self.assertIn(module.CURRENCY_WARNING, comparison.warnings)
        self.assertIn(module.BENCHMARK_WARNING, comparison.warnings)
        for item in comparison.runs:
            self.assertIsNone(item.excess_return)


class RenderTests(unittest.TestCase):
    def test_markdown_sections_and_empty_warnings(self) -> None:
        first = run("a", values={"sharpe": 1.0})
        second = run("b", values={"sharpe": 0.5})
        comparison = module.compare_many_runs([first, second])
        text = module.render_multi_comparison(comparison)
        self.assertTrue(text.startswith("# 多組回測比較（2 筆，依 sharpe 排名）"))
        self.assertIn("## Ranking", text)
        self.assertIn("## Equity (normalised to 100)", text)
        self.assertIn("## Warnings", text)
        self.assertIn("無", text)
        self.assertTrue(text.endswith("\n"))

    def test_equity_table_is_limited_to_the_last_rows(self) -> None:
        first = run("a", values={"sharpe": 1.0}, sessions_count=210)
        second = run("b", values={"sharpe": 0.5}, sessions_count=210)
        comparison = module.compare_many_runs([first, second])
        rows = module.equity_rows(comparison)
        self.assertEqual(len(rows), module.EQUITY_TABLE_LIMIT)
        text = module.render_multi_comparison(comparison)
        self.assertIn("僅列最後 200 列", text)


if __name__ == "__main__":
    unittest.main()
