# -*- coding: utf-8 -*-
"""G6-1: deterministic SVG charts that never hide failed or missing data."""

from __future__ import annotations

import unittest
from datetime import date

from fa.reporting import research_charts as charts
from fa.reporting import research_svg as svg


def _series(*points) -> charts.ScatterSeries:
    failed = sum(1 for point in points if point.status == "failed")
    missing = sum(1 for point in points
                  if point.status in charts.ACTIVE_STATUSES and point.y is None)
    return charts.ScatterSeries(axis="drift_threshold", metric="sharpe",
                                points=tuple(points), failed_count=failed,
                                missing_count=missing)


def _point(number: int, x: float, y: float | None, status: str = "completed"):
    return charts.ScatterPoint(variant_no=number, x=x, y=y, status=status,
                               quality="good", label=f"#{number}")


def _fold(number: int, *, status: str = "completed", is_value=1.0,
          oos_value=0.5) -> charts.FoldBar:
    return charts.FoldBar(
        fold_no=number, train_start=date(2025, 1, 6), train_end=date(2025, 3, 28),
        test_start=date(2025, 3, 31), test_end=date(2025, 4, 25), status=status,
        selected_params="drift_threshold=0.0", is_value=is_value,
        oos_value=oos_value, quality="good")


class ScatterTests(unittest.TestCase):
    def test_failed_and_missing_points_stay_visible(self) -> None:
        text = svg.scatter_svg(
            _series(_point(1, 0.0, 1.5), _point(2, 0.05, None, "failed"),
                    _point(3, 0.10, None, "skipped")),
            title="sweep", x_label="drift_threshold", y_label="sharpe")
        self.assertIn("失敗 1／缺值 0", text)
        self.assertIn('stroke="#c0392b"', text)          # the ×
        self.assertIn('stroke="#9e9e9e"', text)          # hollow circle
        self.assertIn("<svg", text)
        self.assertTrue(text.endswith("</svg>\n"))

    def test_text_is_escaped(self) -> None:
        text = svg.scatter_svg(_series(_point(1, 0.0, 1.0)),
                               title="<script>x</script>", x_label="a&b",
                               y_label="c<d")
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertIn("a&amp;b", text)

    def test_the_same_input_produces_identical_bytes(self) -> None:
        series = _series(_point(1, 0.0, 1.0), _point(2, 0.1, 2.0))
        first = svg.scatter_svg(series, title="t", x_label="x", y_label="y")
        second = svg.scatter_svg(series, title="t", x_label="x", y_label="y")
        self.assertEqual(first, second)


class HeatmapTests(unittest.TestCase):
    def test_a_missing_cell_is_hatched_and_marked(self) -> None:
        grid = charts.HeatmapGrid(
            x_axis="rebalance_frequency", y_axis="drift_threshold", metric="sharpe",
            cells=(charts.HeatmapCell(x="weekly", y=0.0, value=None,
                                      status="missing", quality=None, variants=()),
                   charts.HeatmapCell(x="weekly", y=0.05, value=1.0,
                                      status="completed", quality="good",
                                      variants=(1,))),
            x_values=("weekly",), y_values=(0.0, 0.05))
        text = svg.heatmap_svg(grid, title="grid")
        self.assertIn("—", text)
        self.assertIn("<line", text)
        self.assertIn("圖例", text)

    def test_a_failed_variant_in_a_cell_is_counted(self) -> None:
        grid = charts.HeatmapGrid(
            x_axis="x", y_axis="y", metric="sharpe",
            cells=(charts.HeatmapCell(x=0.0, y=0.0, value=1.0, status="mixed",
                                      quality="good", variants=(1, 2),
                                      failed_count=1),),
            x_values=(0.0,), y_values=(0.0,))
        text = svg.heatmap_svg(grid, title="grid")
        self.assertIn("1 失敗", text)
        self.assertIn('fill="#c0392b"', text)


class TimelineTests(unittest.TestCase):
    def test_each_fold_draws_train_and_test_bars(self) -> None:
        series = charts.TimelineSeries(folds=(_fold(1), _fold(2, status="failed")),
                                        metric="")
        text = svg.timeline_svg(series)
        self.assertEqual(text.count('fill="#b9cfe4"'), 2)
        self.assertEqual(text.count('fill="#2a6fbb"'), 2)
        self.assertIn("F1", text)
        self.assertIn("F2", text)
        self.assertIn("#c0392b", text)          # failed fold outline

    def test_an_empty_timeline_says_so(self) -> None:
        text = svg.timeline_svg(charts.TimelineSeries(folds=(), metric="sharpe"))
        self.assertIn("沒有 fold", text)


class IsOosTests(unittest.TestCase):
    def test_bars_skip_missing_values(self) -> None:
        text = svg.is_oos_svg([_fold(1, is_value=2.0, oos_value=None),
                               _fold(2)], "sharpe")
        self.assertIn("IS / OOS sharpe", text)
        self.assertEqual(text.count('fill="#b9cfe4"'), 2)
        self.assertEqual(text.count('fill="#2a6fbb"'), 1)
        self.assertIn(">2<", text)
        self.assertNotIn(">0.5<", text.replace("0.5", ""))  # OOS bar is drawn


class CurvesTests(unittest.TestCase):
    def test_a_gap_breaks_the_line(self) -> None:
        curve = charts.ComparisonCurve(label="left", sessions=(1, 2, 3, 4, 5),
                                       left=(100.0, 101.0, None, 102.0, 103.0),
                                       right=(), unit="")
        text = svg.curves_svg(curve, title="equity")
        self.assertEqual(text.count("<polyline"), 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
