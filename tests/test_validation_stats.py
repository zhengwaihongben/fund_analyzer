# -*- coding: utf-8 -*-
"""G4: significance and sensitivity helpers (no engine involved)."""
from __future__ import annotations

import random
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from fa.application import validation as validation_service
from fa.backtesting.models import EquityPoint


def curve(values: list[float]) -> list[EquityPoint]:
    day = date(2025, 1, 6)
    points = []
    total = 100.0
    for value in values:
        total *= 1.0 + value
        points.append(EquityPoint(
            session=day, cash_base=0.0, holdings_base=total,
            total_base=total, exposure=1.0))
        day += timedelta(days=1)
    return points


class BootstrapTests(unittest.TestCase):
    def test_the_same_seed_gives_the_same_interval(self) -> None:
        rng = random.Random(7)
        values = [rng.gauss(0.001, 0.01) for _ in range(40)]
        first = validation_service._bootstrap_ci(values, draws=500,
                                                 seed=20260101)
        second = validation_service._bootstrap_ci(values, draws=500,
                                                  seed=20260101)
        self.assertAlmostEqual(first[0], second[0])
        self.assertAlmostEqual(first[1], second[1])
        other = validation_service._bootstrap_ci(values, draws=500,
                                                 seed=20260102)
        self.assertNotEqual(first, other)

    def test_the_interval_brackets_the_mean(self) -> None:
        values = [0.002] * 15 + [-0.001] * 15
        low, high = validation_service._bootstrap_ci(values, draws=400,
                                                     seed=1)
        mean = sum(values) / len(values)
        self.assertLessEqual(low, mean)
        self.assertGreaterEqual(high, mean)

    def test_constant_returns_collapse_the_interval(self) -> None:
        low, high = validation_service._bootstrap_ci([0.001] * 10,
                                                     draws=200, seed=3)
        self.assertAlmostEqual(low, 0.001)
        self.assertAlmostEqual(high, 0.001)


class PermutationTests(unittest.TestCase):
    def test_a_consistently_positive_series_is_unlikely_under_the_null(
            self) -> None:
        values = [0.002 + 0.0001 * (index % 3) for index in range(40)]
        observed = sum(values) / len(values)
        p = validation_service._permutation_p(values, observed, draws=500,
                                              seed=20260101)
        self.assertLess(p, 0.02)

    def test_a_zero_mean_series_is_not_significant(self) -> None:
        rng = random.Random(11)
        values = [rng.choice([-0.004, 0.004]) for _ in range(40)]
        observed = sum(values) / len(values)
        p = validation_service._permutation_p(values, observed, draws=500,
                                              seed=20260101)
        self.assertGreater(p, 0.05)

    def test_permutation_p_values_are_reproducible(self) -> None:
        values = [0.001 * ((index % 5) - 2) for index in range(40)]
        observed = sum(values) / len(values)
        first = validation_service._permutation_p(values, observed,
                                                  draws=300, seed=5)
        second = validation_service._permutation_p(values, observed,
                                                   draws=300, seed=5)
        self.assertEqual(first, second)


class BenjaminiTests(unittest.TestCase):
    def test_adjusted_p_values_are_monotone_and_bounded(self) -> None:
        payloads = [
            {"fold_no": 1, "p_value": 0.001},
            {"fold_no": 2, "p_value": 0.02},
            {"fold_no": 3, "p_value": 0.40},
            {"fold_no": 4, "p_value": None},
        ]
        adjusted = validation_service._benjamini_hochberg(payloads)
        self.assertEqual(adjusted, 2)
        values = [item.get("adjusted_p") for item in payloads[:3]]
        self.assertTrue(all(value is not None for value in values))
        self.assertLessEqual(values[0], values[1])
        self.assertLessEqual(values[1], values[2])
        self.assertIsNone(payloads[3].get("adjusted_p"))

    def test_a_single_fold_needs_no_adjustment(self) -> None:
        payloads = [{"fold_no": 1, "p_value": 0.01}]
        validation_service._benjamini_hochberg(payloads)
        self.assertAlmostEqual(payloads[0]["adjusted_p"], 0.01)


class SignificanceTests(unittest.TestCase):
    def plan(self, fold_no: int = 1):
        return validation_service.FoldPlan(
            fold_no=fold_no, train_start=date(2025, 1, 6),
            train_end=date(2025, 3, 6), test_start=date(2025, 3, 7),
            test_end=date(2025, 4, 4))

    def test_short_windows_are_marked_as_insufficient_sample(self) -> None:
        run = SimpleNamespace(equity_curve=curve([0.001] * 9))
        result = validation_service._significance(self.plan(), run)
        self.assertEqual(result["observations"], 8)
        self.assertEqual(result["note"], "insufficient_sample")

    def test_long_windows_report_p_values_and_confidence_bounds(self) -> None:
        swings = [0.004 if index % 2 else -0.001 for index in range(45)]
        run = SimpleNamespace(equity_curve=curve(swings))
        result = validation_service._significance(self.plan(), run)
        self.assertEqual(result["observations"], 44)
        self.assertNotEqual(result.get("note"), "insufficient_sample")
        self.assertIsNotNone(result["ci_low"])
        self.assertLessEqual(result["ci_low"], result["observed_mean"])
        self.assertGreaterEqual(result["ci_high"], result["observed_mean"])
        self.assertIsNotNone(result["p_value"])
        self.assertEqual(result["seed"],
                         validation_service.SIGNIFICANCE_SEED)


class SensitivityTests(unittest.TestCase):
    def report(self, metrics: list[dict], *, metric: str = "sharpe"):
        experiment = SimpleNamespace(selection_metric=metric)
        results = [SimpleNamespace(metrics=item) for item in metrics]
        with mock.patch.object(validation_service.experiment_service,
                               "get_experiment", return_value=experiment), \
                mock.patch.object(validation_service.experiment_service,
                                  "experiment_results", return_value=results):
            return validation_service.sensitivity_report("exp", metric=metric)

    def test_the_report_summarises_the_metric_distribution(self) -> None:
        report = self.report([{"sharpe": 1.0}, {"sharpe": 1.2},
                              {"sharpe": 0.6}, {"sharpe": 0.2}])
        self.assertEqual(report.variants, 4)
        self.assertAlmostEqual(report.metric_min, 0.2)
        self.assertAlmostEqual(report.metric_max, 1.2)
        self.assertAlmostEqual(report.metric_std, 0.443471156521669)
        self.assertAlmostEqual(report.top_quartile_fraction, 0.25)
        self.assertGreaterEqual(report.neighbour_consistency, 0.25)

    def test_a_single_variant_cannot_be_judged(self) -> None:
        with self.assertRaises(validation_service.ValidationError):
            self.report([{"sharpe": 1.0}])

    def test_variants_without_the_metric_are_ignored(self) -> None:
        with self.assertRaises(validation_service.ValidationError):
            self.report([{"sharpe": None}, {"cagr": 0.1}])

    def test_a_wide_spread_produces_a_sensitivity_warning(self) -> None:
        metrics = [{"sharpe": 0.0} for _ in range(9)]
        metrics.append({"sharpe": 100.0})
        report = self.report(metrics)
        self.assertTrue(report.warnings)


if __name__ == "__main__":
    unittest.main()
