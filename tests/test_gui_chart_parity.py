# -*- coding: utf-8 -*-
"""B9: the SVG renderer and the Tk canvas share one view-model.

Each test builds the view-model once, renders it through both surfaces and
asserts that the marks, cells, bars and segments land on the same pixels and
use the same colours.  A drift between the two renderers fails here.
"""

from __future__ import annotations

import tkinter as tk
import unittest
from datetime import date
from types import SimpleNamespace

from fa.gui import research_canvas as canvas_module
from fa.reporting import chart_geometry as geo
from fa.reporting import research_charts as charts
from fa.reporting import research_svg as svg_module


def _canvas(width: int, height: int) -> tuple[tk.Tk, tk.Canvas]:
    root = tk.Tk()
    root.withdraw()
    canvas = tk.Canvas(root, width=width, height=height,
                       borderwidth=0, highlightthickness=0)
    canvas.configure(width=width, height=height)
    return root, canvas


def _box(canvas: tk.Canvas, kind: str) -> geo.PlotBox:
    return geo.plot_box(*canvas_module._size(canvas), kind)


def _point(number: int, x: float, y: float | None,
           status: str = "completed") -> charts.ScatterPoint:
    return charts.ScatterPoint(variant_no=number, x=x, y=y, status=status,
                               quality="good", label=f"#{number}")


def _fold(number: int, *, is_value=1.0, oos_value=0.5) -> charts.FoldBar:
    return charts.FoldBar(
        fold_no=number, train_start=date(2025, 1, 6), train_end=date(2025, 3, 28),
        test_start=date(2025, 3, 31), test_end=date(2025, 4, 25),
        status="completed", selected_params="x", is_value=is_value,
        oos_value=oos_value, quality="good")


class ScatterParityTests(unittest.TestCase):
    def test_svg_and_canvas_place_marks_on_the_same_pixels(self) -> None:
        root, canvas = _canvas(720, 360)
        try:
            points = (_point(1, 0.0, 1.5),
                      _point(2, 0.05, 2.0, "reused"),
                      _point(3, 0.10, None, "failed"))
            series = charts.ScatterSeries(
                axis="drift_threshold", metric="sharpe", points=points,
                failed_count=1, missing_count=0)
            canvas_module.draw_scatter(canvas, series, title="sweep")
            box = _box(canvas, "scatter")
            self.assertEqual((box.width, box.height), (720, 360))
            marks = geo.scatter_marks(series, box)
            filled = [mark for mark in marks if mark.value is not None]
            centres = []
            for item in canvas.find_all():
                if canvas.type(item) != "oval":
                    continue
                if not canvas.itemcget(item, "fill"):
                    continue
                left, top, right, bottom = canvas.coords(item)
                centres.append(((left + right) / 2, (top + bottom) / 2))
            self.assertEqual(len(centres), len(filled))
            for (x, y), mark in zip(centres, filled):
                self.assertAlmostEqual(x, mark.x, places=1)
                self.assertAlmostEqual(y, mark.y, places=1)
            text = svg_module.scatter_svg(series, title="sweep",
                                          x_label="x", y_label="y")
            for mark in filled:
                self.assertIn(f'cx="{mark.x:.1f}"', text)
                self.assertIn(f'cy="{mark.y:.1f}"', text)
            self.assertIn('stroke="#c0392b"', text)  # the failed mark stays visible
        finally:
            root.destroy()


class HeatParityTests(unittest.TestCase):
    def test_svg_and_canvas_use_the_same_cell_colours(self) -> None:
        root, canvas = _canvas(720, 360)
        try:
            grid = charts.HeatmapGrid(
                x_axis="rebalance_frequency", y_axis="drift_threshold",
                metric="sharpe",
                cells=(charts.HeatmapCell(x="weekly", y=0.0, value=0.0,
                                          status="completed", quality="good",
                                          variants=(1,)),
                       charts.HeatmapCell(x="daily", y=0.05, value=2.0,
                                          status="completed", quality="good",
                                          variants=(2,))),
                x_values=("weekly", "daily"), y_values=(0.0, 0.05))
            canvas_module.draw_heatmap(canvas, grid, title="grid")
            box = _box(canvas, "heatmap")
            cells = geo.heatmap_cells(grid, box)
            fills = [canvas.itemcget(item, "fill")
                     for item in canvas.find_all()
                     if canvas.type(item) == "rectangle"]
            expected = [cell.colour if cell.status != "missing"
                        else canvas_module.COLOR_MISSING for cell in cells]
            self.assertEqual(fills, expected)
            text = svg_module.heatmap_svg(grid, title="grid")
            for cell in cells:
                if cell.status == "missing":
                    self.assertIn('fill="#f2f2f2"', text)
                else:
                    self.assertIn(f'fill="{cell.colour}"', text)
                    self.assertIn(cell.label, text)
        finally:
            root.destroy()


class TimelineParityTests(unittest.TestCase):
    def test_svg_and_canvas_use_the_same_bar_geometry(self) -> None:
        root, canvas = _canvas(720, 260)
        try:
            series = charts.TimelineSeries(folds=(_fold(1), _fold(2)), metric="")
            canvas_module.draw_timeline(canvas, series, title="folds")
            box = _box(canvas, "timeline")
            self.assertEqual((box.width, box.height), (720, 260))
            bars = geo.timeline_bars(series, box)
            rectangles = [canvas.coords(item) for item in canvas.find_all()
                          if canvas.type(item) == "rectangle"]
            self.assertEqual(len(rectangles), len(bars))
            for coords, bar in zip(rectangles, bars):
                self.assertAlmostEqual(coords[0], bar.left, places=1)
                self.assertAlmostEqual(coords[1], bar.top, places=1)
                self.assertAlmostEqual(coords[2], bar.right, places=1)
                self.assertAlmostEqual(coords[3], bar.bottom, places=1)
            text = svg_module.timeline_svg(series)
            for bar in bars:
                self.assertIn(f'x="{bar.left:.1f}"', text)
        finally:
            root.destroy()


class CurvesParityTests(unittest.TestCase):
    def test_svg_and_canvas_use_the_same_segments(self) -> None:
        root, canvas = _canvas(720, 300)
        try:
            curve = SimpleNamespace(label="left", sessions=(1, 2, 3, 4, 5),
                                    left=(100.0, 101.0, None, 102.0, 103.0))
            canvas_module.draw_curves(canvas, curve, title="equity")
            box = _box(canvas, "curves")
            self.assertEqual((box.width, box.height), (720, 300))
            axis = geo.value_axis([100.0, 101.0, 102.0, 103.0],
                                  include_zero=True)
            segments = geo.curve_segments([curve], box, axis)
            drawn = [canvas.coords(item) for item in canvas.find_all()
                     if canvas.type(item) == "line"
                     and canvas.itemcget(item, "fill") == geo.COLOUR_LEFT]
            self.assertEqual(len(drawn), len(segments))
            for coords, segment in zip(drawn, segments):
                expected = [coordinate for point in segment.points
                            for coordinate in point]
                self.assertEqual(len(coords), len(expected))
                for actual, wanted in zip(coords, expected):
                    self.assertAlmostEqual(actual, wanted, places=1)
            text = svg_module.curves_svg(curve, title="equity")
            self.assertEqual(text.count("<polyline"), len(segments))
        finally:
            root.destroy()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
