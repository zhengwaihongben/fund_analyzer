"""G5 chart data tests (pure: no Tk, no database)."""

from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from fa.reporting import research_charts as charts


def _result(variant_no: int, *, status: str = "completed",
            metrics: dict | None = None, params: dict | None = None,
            quality: str | None = None, anomalies: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        variant_no=variant_no, status=status, metrics=metrics or {},
        params=params or {}, quality_grade=quality, anomaly_count=anomalies)


def _fold(fold_no: int, *, train=(date(2025, 1, 6), date(2025, 2, 4)),
          test=(date(2025, 2, 5), date(2025, 3, 4)), status: str = "completed",
          is_sharpe: float | None = 1.0, oos_sharpe: float | None = 0.5,
          quality: str | None = "good") -> SimpleNamespace:
    is_metrics = {} if is_sharpe is None else {"sharpe": is_sharpe}
    oos_metrics = {} if oos_sharpe is None else {"sharpe": oos_sharpe}
    return SimpleNamespace(
        fold_no=fold_no, train_start=train[0], train_end=train[1],
        test_start=test[0], test_end=test[1], status=status,
        selected_params={"drift_threshold": 0.02}, is_metrics=is_metrics,
        oos_metrics=oos_metrics, coverage={"grade": quality} if quality else {})


def _run(totals: list[float], *, currency: str = "CNY",
         risk_free: float = 0.02) -> SimpleNamespace:
    start = date(2025, 1, 6)
    curve = tuple(
        SimpleNamespace(session=start + timedelta(days=index), total_base=value)
        for index, value in enumerate(totals))
    return SimpleNamespace(base_currency=currency, equity_curve=curve,
                           spec_json=json.dumps({"runtime": {
                               "risk_free_rate": risk_free}}))


class ScatterTests(unittest.TestCase):
    def test_failed_and_missing_are_counted_separately(self) -> None:
        results = [
            _result(1, metrics={"sharpe": 1.0}, params={"drift_threshold": 0.0}),
            _result(2, status="failed", params={"drift_threshold": 0.02}),
            _result(3, params={"drift_threshold": 0.05}),
        ]
        series = charts.experiment_scatter(results, axis="drift_threshold",
                                          metric="sharpe")
        self.assertEqual(series.failed_count, 1)
        self.assertEqual(series.missing_count, 1)

    def test_failed_variants_are_not_missing(self) -> None:
        series = charts.experiment_scatter(
            [_result(1, status="failed", params={"drift_threshold": 0.0})],
            axis="drift_threshold", metric="sharpe")
        self.assertEqual(series.failed_count, 1)
        self.assertEqual(series.missing_count, 0)
        self.assertIsNone(series.points[0].y)

    def test_skipped_variants_are_counted_separately(self) -> None:
        series = charts.experiment_scatter(
            [_result(1, metrics={"sharpe": 1.0}), _result(2, status="skipped")],
            axis="drift_threshold", metric="sharpe")
        self.assertEqual(series.failed_count, 0)
        self.assertEqual(series.missing_count, 0)
        self.assertEqual(series.skipped_count, 1)

    def test_numeric_axes_keep_their_values(self) -> None:
        results = [_result(1, metrics={"sharpe": 1.0},
                           params={"drift_threshold": 0.05}),
                   _result(2, metrics={"sharpe": 2.0},
                           params={"drift_threshold": 0.0})]
        series = charts.experiment_scatter(results, axis="drift_threshold",
                                          metric="sharpe")
        self.assertEqual([point.x for point in series.points], [0.0, 0.05])

    def test_points_are_sorted_by_axis_then_variant(self) -> None:
        results = [_result(3, metrics={"sharpe": 1.0},
                           params={"drift_threshold": 0.02}),
                   _result(1, metrics={"sharpe": 1.0},
                           params={"drift_threshold": 0.02}),
                   _result(2, metrics={"sharpe": 1.0},
                           params={"drift_threshold": 0.0})]
        series = charts.experiment_scatter(results, axis="drift_threshold",
                                          metric="sharpe")
        self.assertEqual([point.variant_no for point in series.points],
                         [2, 1, 3])

    def test_labels_come_from_parameters(self) -> None:
        series = charts.experiment_scatter(
            [_result(1, metrics={"sharpe": 1.0},
                     params={"drift_threshold": 0.02, "rebalance_frequency": "daily"})],
            axis="drift_threshold", metric="sharpe")
        self.assertIn("0.02", series.points[0].label)


class HeatmapTests(unittest.TestCase):
    def _results(self) -> list[SimpleNamespace]:
        return [
            _result(1, metrics={"sharpe": 1.0},
                    params={"drift_threshold": 0.0, "rebalance_frequency": "daily"}),
            _result(2, metrics={"sharpe": 3.0},
                    params={"drift_threshold": 0.0, "rebalance_frequency": "weekly"}),
            _result(3, status="failed",
                    params={"drift_threshold": 0.02, "rebalance_frequency": "daily"}),
        ]

    def test_one_axis_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            charts.experiment_heatmap(self._results(), x_axis="drift_threshold",
                                      y_axis="drift_threshold", metric="sharpe")
        self.assertIn("參數軸", str(caught.exception))

    def test_unknown_axis_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            charts.experiment_heatmap(self._results(), x_axis="drift_threshold",
                                      y_axis="nope", metric="sharpe")

    def test_missing_cells_stay_none_with_a_variant_count(self) -> None:
        grid = charts.experiment_heatmap(self._results(), x_axis="drift_threshold",
                                        y_axis="rebalance_frequency", metric="sharpe")
        cells = {(cell.x, cell.y): cell for cell in grid.cells}
        failed = cells[(0.02, 0.0)]
        self.assertIsNone(failed.value)
        self.assertEqual(failed.variants, (3,))
        self.assertEqual(failed.status, "failed")

    def test_completed_values_are_averaged(self) -> None:
        results = [
            _result(1, metrics={"sharpe": 1.0},
                    params={"drift_threshold": 0.0, "rebalance_frequency": "daily"}),
            _result(2, metrics={"sharpe": 3.0},
                    params={"drift_threshold": 0.0, "rebalance_frequency": "daily"}),
        ]
        grid = charts.experiment_heatmap(results, x_axis="drift_threshold",
                                        y_axis="rebalance_frequency", metric="sharpe")
        cell = grid.cells[0]
        self.assertAlmostEqual(cell.value, 2.0)
        self.assertEqual(cell.variants, (1, 2))

    def test_a_failed_variant_in_a_filled_cell_is_still_counted(self) -> None:
        results = [
            _result(1, metrics={"sharpe": 1.0},
                    params={"drift_threshold": 0.0, "rebalance_frequency": "daily"}),
            _result(2, status="failed",
                    params={"drift_threshold": 0.0, "rebalance_frequency": "daily"}),
            _result(3, metrics={},
                    params={"drift_threshold": 0.0, "rebalance_frequency": "daily"}),
        ]
        grid = charts.experiment_heatmap(results, x_axis="drift_threshold",
                                        y_axis="rebalance_frequency", metric="sharpe")
        cell = grid.cells[0]
        self.assertAlmostEqual(cell.value, 1.0)
        self.assertEqual(cell.variants, (1, 2, 3))
        self.assertEqual(cell.failed_count, 1)
        self.assertEqual(cell.missing_count, 1)

    def test_axis_values_are_sorted(self) -> None:
        grid = charts.experiment_heatmap(self._results(), x_axis="drift_threshold",
                                        y_axis="rebalance_frequency", metric="sharpe")
        self.assertEqual(list(grid.x_values), [0.0, 0.02])
        self.assertEqual(list(grid.y_values), [0.0, 1.0])
        self.assertEqual(list(grid.y_labels), ["daily", "weekly"])


class FoldTimelineTests(unittest.TestCase):
    def test_folds_are_ordered(self) -> None:
        series = charts.fold_timeline([_fold(2), _fold(1)])
        self.assertEqual([bar.fold_no for bar in series.folds], [1, 2])

    def test_overlapping_fold_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            charts.fold_timeline([_fold(1, train=(date(2025, 1, 6), date(2025, 2, 5)),
                                         test=(date(2025, 2, 5), date(2025, 3, 4)))])
        self.assertIn("重疊", str(caught.exception))

    def test_is_oos_keeps_missing_values_as_none(self) -> None:
        series = charts.fold_is_oos([_fold(1, oos_sharpe=None)], metric="sharpe")
        self.assertEqual(series.folds[0].is_value, 1.0)
        self.assertIsNone(series.folds[0].oos_value)


class ComparisonTests(unittest.TestCase):
    def test_equity_is_rebased_to_one_hundred(self) -> None:
        left = _run([1000.0, 1010.0, 1020.0])
        right = _run([2000.0, 1900.0, 2100.0])
        curves = charts.comparison_curves(left, right)
        self.assertEqual(curves[0].left[0], 100.0)
        self.assertEqual(curves[0].right[0], 100.0)
        self.assertAlmostEqual(curves[0].left[2], 102.0)

    def test_drawdown_is_negative_after_a_decline(self) -> None:
        left = _run([100.0, 120.0, 90.0])
        right = _run([100.0, 100.0, 100.0])
        drawdown = charts.comparison_curves(left, right)[1]
        self.assertEqual(drawdown.left[1], 0.0)
        self.assertAlmostEqual(drawdown.left[2], -0.25)

    def test_different_currencies_are_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            charts.comparison_curves(_run([1.0], currency="CNY"),
                                     _run([1.0], currency="USD"))
        self.assertIn("跨幣種", str(caught.exception))

    def test_no_common_session_is_rejected(self) -> None:
        left = _run([1.0])
        right = _run([1.0])
        right.equity_curve = (SimpleNamespace(session=date(2030, 1, 1),
                                              total_base=1.0),)
        with self.assertRaises(ValueError) as caught:
            charts.comparison_curves(left, right)
        self.assertIn("共同交易日", str(caught.exception))


class RollingTests(unittest.TestCase):
    def test_length_and_label_follow_the_window(self) -> None:
        curve = charts.rolling_curve(_run([100.0 + index for index in range(30)]),
                                     window=20, metric="total_return")
        self.assertEqual(len(curve.left), 10)
        self.assertEqual(len(curve.sessions), 10)
        self.assertIn("滾動 20 日", curve.label)

    def test_short_history_yields_an_empty_curve(self) -> None:
        curve = charts.rolling_curve(_run([100.0, 101.0]), window=20,
                                     metric="sharpe")
        self.assertEqual(curve.left, ())
        self.assertEqual(curve.sessions, ())

    def test_unsupported_window_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as caught:
            charts.rolling_curve(_run([100.0] * 40), window=30, metric="sharpe")
        self.assertIn("20 或 60", str(caught.exception))

    def test_format_value_marks_missing(self) -> None:
        self.assertEqual(charts.format_value(None), charts.MISSING_TEXT)
        self.assertEqual(charts.format_value(1.23456789), "1.2346")


if __name__ == "__main__":
    unittest.main()
