# -*- coding: utf-8 -*-
"""B9: pure view-model tests for :mod:`fa.reporting.chart_geometry` (no Tk)."""

from __future__ import annotations

import unittest
from datetime import date
from types import SimpleNamespace

from fa.reporting import chart_geometry as geo
from fa.reporting import research_charts as charts


def _point(number: int, x: float, y: float | None,
           status: str = "completed") -> charts.ScatterPoint:
    return charts.ScatterPoint(variant_no=number, x=x, y=y, status=status,
                               quality="good", label=f"#{number}")


def _scatter(points) -> charts.ScatterSeries:
    failed = sum(1 for point in points if point.status == "failed")
    missing = sum(1 for point in points
                  if point.status in charts.ACTIVE_STATUSES and point.y is None)
    return charts.ScatterSeries(axis="drift_threshold", metric="sharpe",
                                points=tuple(points), failed_count=failed,
                                missing_count=missing)


def _fold(number: int, *, is_value=1.0, oos_value=0.5,
          status: str = "completed") -> charts.FoldBar:
    return charts.FoldBar(
        fold_no=number, train_start=date(2025, 1, 6), train_end=date(2025, 3, 28),
        test_start=date(2025, 3, 31), test_end=date(2025, 4, 25), status=status,
        selected_params="drift_threshold=0.0", is_value=is_value,
        oos_value=oos_value, quality="good")


class AxisTests(unittest.TestCase):
    def test_value_axis_adds_eight_percent_padding(self) -> None:
        axis = geo.value_axis([1.0, 2.0])
        self.assertAlmostEqual(axis.low, 0.92)
        self.assertAlmostEqual(axis.high, 2.08)
        self.assertAlmostEqual(axis.fraction(1.5), 0.5)

    def test_value_axis_single_value_gets_unit_flanks(self) -> None:
        axis = geo.value_axis([5.0])
        self.assertEqual((axis.low, axis.high), (4.0, 6.0))

    def test_value_axis_can_include_zero(self) -> None:
        axis = geo.value_axis([1.0, 2.0], include_zero=True)
        self.assertAlmostEqual(axis.low, -0.16)
        self.assertAlmostEqual(axis.high, 2.16)

    def test_value_axis_empty_is_unit_range(self) -> None:
        axis = geo.value_axis([])
        self.assertEqual((axis.low, axis.high), (0.0, 1.0))


class PlotBoxTests(unittest.TestCase):
    def test_plot_box_uses_the_shared_margins(self) -> None:
        box = geo.plot_box(720, 360, "scatter")
        self.assertEqual((box.left, box.right, box.top, box.bottom),
                         (70.0, 696.0, 44.0, 308.0))
        self.assertEqual(box.map_x(0.0), 70.0)
        self.assertEqual(box.map_x(1.0), 696.0)
        self.assertEqual(box.map_y(0.0), 308.0)
        self.assertEqual(box.map_y(1.0), 44.0)
        with self.assertRaises(ValueError):
            geo.plot_box(720, 360, "unknown-kind")


class MarkTests(unittest.TestCase):
    def test_scatter_marks_put_missing_points_on_the_bottom(self) -> None:
        series = _scatter([_point(1, 0.0, 1.5),
                           _point(2, 0.05, None, "failed")])
        box = geo.plot_box(720, 360, "scatter")
        marks = geo.scatter_marks(series, box)
        self.assertEqual(len(marks), 2)
        self.assertIsNone(marks[1].value)
        self.assertEqual(marks[1].y, box.bottom)
        self.assertEqual(marks[1].status, "failed")
        expected = box.map_y(geo.value_axis([1.5]).fraction(1.5))
        self.assertAlmostEqual(marks[0].y, expected)
        self.assertTrue(marks[0].label.startswith("#1"))


class HeatTests(unittest.TestCase):
    def test_heat_scale_endpoints_and_text_colour(self) -> None:
        self.assertEqual(geo.heat_colour(0.0), "#f1f5fa")
        self.assertEqual(geo.heat_colour(1.0), "#2a6fbb")
        self.assertEqual(geo.heat_text_colour(1.0), "#ffffff")
        self.assertEqual(geo.heat_text_colour(0.0), "#202020")

    def test_heatmap_cells_fill_the_grid(self) -> None:
        grid = charts.HeatmapGrid(
            x_axis="rebalance_frequency", y_axis="drift_threshold",
            metric="sharpe",
            cells=(charts.HeatmapCell(x="weekly", y=0.0, value=None,
                                      status="missing", quality=None, variants=()),
                   charts.HeatmapCell(x="weekly", y=0.05, value=1.0,
                                      status="completed", quality="good",
                                      variants=(1,))),
            x_values=("weekly",), y_values=(0.0, 0.05))
        box = geo.plot_box(720, 360, "heatmap")
        cells = geo.heatmap_cells(grid, box)
        self.assertEqual(len(cells), 2)
        self.assertEqual(cells[0].status, "missing")
        self.assertEqual(cells[0].label, geo.MISSING_TEXT)
        self.assertEqual(cells[0].colour, geo.COLOUR_HEAT_LOW)
        self.assertAlmostEqual(cells[1].rect[2] - cells[1].rect[0],
                               box.right - box.left)
        self.assertAlmostEqual(cells[1].rect[3] - cells[1].rect[1],
                               (box.bottom - box.top) / 2)
        self.assertEqual(cells[1].label, geo.format_tick(1.0))


class BarTests(unittest.TestCase):
    def test_timeline_bars_match_the_folds(self) -> None:
        series = charts.TimelineSeries(
            folds=(_fold(1), _fold(2, status="failed")), metric="")
        box = geo.plot_box(720, 260, "timeline")
        bars = geo.timeline_bars(series, box)
        self.assertEqual(len(bars), 4)
        self.assertEqual([bar.label for bar in bars], ["F1", "F1", "F2", "F2"])
        self.assertEqual(bars[0].colour, geo.COLOUR_TRAIN)
        self.assertEqual(bars[1].colour, geo.COLOUR_COMPLETED)
        for bar in bars:
            self.assertGreaterEqual(bar.left, box.left)
            self.assertLessEqual(bar.right, box.right)
            self.assertLess(bar.top, bar.bottom)

    def test_curve_segments_split_at_missing_values(self) -> None:
        curve = SimpleNamespace(label="left", sessions=(1, 2, 3, 4, 5),
                                left=(100.0, 101.0, None, 102.0, 103.0))
        box = geo.plot_box(720, 300, "curves")
        segments = geo.curve_segments([curve], box)
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0].colour, geo.COLOUR_LEFT)
        self.assertEqual(len(segments[0].points), 2)
        self.assertEqual(segments[0].label, "left")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
