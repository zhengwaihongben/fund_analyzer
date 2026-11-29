# -*- coding: utf-8 -*-
"""Tk canvas drawing for the G5 research views.

Geometry, bounds, ticks and colours come from
:mod:`fa.reporting.chart_geometry` (B9); the functions here only create canvas
items.  They never touch the database, never compute metrics and never open a
dialog.  Every drawing function returns the number of series items it created
so tests can assert "the chart is not empty" without pixel comparison.
"""
from __future__ import annotations

import tkinter as tk
from typing import Any, Sequence

from fa.reporting import chart_geometry
from fa.reporting.chart_geometry import (
    COLOUR_AXIS,
    COLOUR_COMPLETED,
    COLOUR_FAILED,
    COLOUR_GRID,
    COLOUR_LEFT,
    COLOUR_REUSED,
    COLOUR_RIGHT,
    COLOUR_SKIPPED,
    COLOUR_TRAIN,
    MISSING_TEXT,
)

COLOR_COMPLETED = chart_geometry.COLOUR_COMPLETED
COLOR_REUSED = chart_geometry.COLOUR_REUSED
COLOR_FAILED = chart_geometry.COLOUR_FAILED
COLOR_SKIPPED = chart_geometry.COLOUR_SKIPPED
COLOR_TRAIN = chart_geometry.COLOUR_TRAIN
COLOR_TEST = chart_geometry.COLOUR_COMPLETED
COLOR_LEFT = chart_geometry.COLOUR_LEFT
COLOR_RIGHT = chart_geometry.COLOUR_RIGHT
COLOR_AXIS = chart_geometry.COLOUR_AXIS
COLOR_GRID = chart_geometry.COLOUR_GRID
COLOR_HEAT_LOW = chart_geometry.COLOUR_HEAT_LOW
COLOR_HEAT_HIGH = chart_geometry.COLOUR_HEAT_HIGH
COLOR_MISSING = "#d9d9d9"

STATUS_COLORS = {
    "completed": COLOUR_COMPLETED,
    "reused": COLOUR_REUSED,
    "failed": COLOUR_FAILED,
    "skipped": COLOUR_SKIPPED,
    "cancelled": COLOUR_SKIPPED,
    "pending": COLOUR_SKIPPED,
}

WIDTH = 640
HEIGHT = 240


def _size(canvas: tk.Canvas) -> tuple[int, int]:
    width = canvas.winfo_width()
    height = canvas.winfo_height()
    if width <= 1:
        width = canvas.winfo_reqwidth()
    if height <= 1:
        height = canvas.winfo_reqheight()
    return max(int(width), 200), max(int(height), 120)


def _clear(canvas: tk.Canvas) -> None:
    canvas.delete("all")


def _empty(canvas: tk.Canvas, text: str) -> int:
    canvas.create_text(WIDTH // 2, HEIGHT // 2, text=text, fill=COLOUR_AXIS,
                       tags=("series", "empty"))
    return 0


def _axes(canvas: tk.Canvas, box: chart_geometry.PlotBox) -> None:
    canvas.create_line(box.left, box.top, box.left, box.bottom,
                       fill=COLOUR_AXIS, tags=("axes",))
    canvas.create_line(box.left, box.bottom, box.right, box.bottom,
                       fill=COLOUR_AXIS, tags=("axes",))


def _ticks(canvas: tk.Canvas, box: chart_geometry.PlotBox,
           axis: chart_geometry.Axis) -> None:
    for value in chart_geometry.tick_labels(axis):
        y = box.map_y(axis.fraction(value))
        canvas.create_line(box.left - 4, y, box.left, y, fill=COLOUR_AXIS,
                           tags=("axes",))
        canvas.create_text(box.left - 6, y, text=chart_geometry.format_tick(value),
                           anchor="e", font=("Segoe UI", 8), fill=COLOUR_AXIS,
                           tags=("axes",))


def draw_scatter(canvas: tk.Canvas, series: Any, *, title: str = "") -> int:
    """One dot per variant; failures are crosses, missing values hollow."""
    _clear(canvas)
    width, height = _size(canvas)
    points = tuple(getattr(series, "points", ()) or ())
    if not points:
        return _empty(canvas, "沒有可繪製的變體")
    box = chart_geometry.plot_box(width, height, "scatter")
    _axes(canvas, box)
    x_axis = chart_geometry.value_axis(point.x for point in points)
    y_axis = chart_geometry.value_axis(
        point.y for point in points if point.y is not None)
    _ticks(canvas, box, y_axis)
    marks = chart_geometry.scatter_marks(series, box, x_axis)
    for mark in marks:
        if mark.value is None:
            if mark.status == "failed":
                canvas.create_text(mark.x, mark.y - 8, text="×", fill=COLOUR_FAILED,
                                   font=("Segoe UI", 11, "bold"), tags=("series",))
            else:
                canvas.create_oval(mark.x - 3, mark.y - 6, mark.x + 3, mark.y,
                                   outline=COLOUR_SKIPPED, fill="", tags=("series",))
            continue
        colour = STATUS_COLORS.get(mark.status, COLOUR_SKIPPED)
        canvas.create_oval(mark.x - 4, mark.y - 4, mark.x + 4, mark.y + 4,
                           fill=colour, outline="", tags=("series",))
    canvas.create_text(box.left, box.top - 8, text=title or f"指標：{series.metric}",
                       anchor="w", font=("Segoe UI", 9), fill=COLOUR_AXIS,
                       tags=("axes",))
    canvas.create_text(box.left, box.bottom + 22,
                       text=(f"失敗 {series.failed_count}／缺值 {series.missing_count}"
                             + (f"／略過 {series.skipped_count}"
                                if getattr(series, "skipped_count", 0) else "")),
                       anchor="w", font=("Segoe UI", 9, "bold"), fill=COLOUR_FAILED,
                       tags=("axes",))
    return len(marks)


def draw_heatmap(canvas: tk.Canvas, grid: Any, *, title: str = "") -> int:
    """Two-axis grid; an empty cell keeps its place and shows a dash."""
    _clear(canvas)
    width, height = _size(canvas)
    cells = tuple(getattr(grid, "cells", ()) or ())
    x_values = tuple(getattr(grid, "x_values", ()) or ())
    y_values = tuple(getattr(grid, "y_values", ()) or ())
    if not cells or not x_values or not y_values:
        return _empty(canvas, "沒有可繪製的參數組合")
    box = chart_geometry.plot_box(width, height, "heatmap")
    _axes(canvas, box)
    view_cells = chart_geometry.heatmap_cells(grid, box)
    cell_w = (box.right - box.left) / len(x_values)
    cell_h = (box.bottom - box.top) / len(y_values)
    for cell in view_cells:
        left, top, right, bottom = cell.rect
        if cell.status == "missing":
            canvas.create_rectangle(left + 1, top + 1, right - 1, bottom - 1,
                                    fill=COLOR_MISSING, outline="#ffffff",
                                    tags=("series",))
            canvas.create_line(left + 4, top + 4, right - 4, bottom - 4,
                               fill="#8a8a8a", tags=("series",))
            canvas.create_text((left + right) / 2, (top + bottom) / 2,
                               text=MISSING_TEXT, fill=COLOUR_SKIPPED,
                               font=("Segoe UI", 8), tags=("series",))
            if cell.failed:
                canvas.create_oval(right - 12, top + 4, right - 4, top + 12,
                                   fill=COLOUR_FAILED, outline="",
                                   tags=("series",))
                canvas.create_text(right - 14, top + 20,
                                   text=f"{cell.failed} 失敗", anchor="e",
                                   font=("Segoe UI", 7), fill=COLOUR_FAILED,
                                   tags=("series",))
            continue
        canvas.create_rectangle(left + 1, top + 1, right - 1, bottom - 1,
                                fill=cell.colour, outline="#ffffff",
                                tags=("series",))
        canvas.create_text((left + right) / 2, (top + bottom) / 2,
                           text=cell.label, fill=cell.text_colour,
                           font=("Segoe UI", 8), tags=("series",))
        if cell.failed or cell.missing:
            canvas.create_oval(right - 12, top + 4, right - 4, top + 12,
                               fill=COLOUR_FAILED, outline="", tags=("series",))
            note = "／".join(part for part in (
                f"{cell.failed} 失敗" if cell.failed else "",
                f"{cell.missing} 缺值" if cell.missing else "") if part)
            canvas.create_text(right - 14, top + 20, text=note, anchor="e",
                               font=("Segoe UI", 7),
                               fill=COLOUR_FAILED if cell.failed else COLOUR_SKIPPED,
                               tags=("series",))
    canvas.create_text(box.left, box.top - 8,
                       text=title or f"{grid.y_axis} × {grid.x_axis}：{grid.metric}",
                       anchor="w", font=("Segoe UI", 9), fill=COLOUR_AXIS,
                       tags=("axes",))
    x_labels = tuple(getattr(grid, "x_labels", ()) or ())
    y_labels = tuple(getattr(grid, "y_labels", ()) or ())
    for column, value in enumerate(x_values):
        label = x_labels[column] if column < len(x_labels) else str(value)
        canvas.create_text(box.left + (column + 0.5) * cell_w, box.top - 2,
                           text=label, anchor="s", font=("Segoe UI", 8),
                           fill=COLOUR_AXIS, tags=("axes",))
    for row, value in enumerate(y_values):
        label = y_labels[row] if row < len(y_labels) else str(value)
        canvas.create_text(box.left - 4, box.top + (row + 0.5) * cell_h,
                           text=label, anchor="e", font=("Segoe UI", 8),
                           fill=COLOUR_AXIS, tags=("axes",))
    return len(view_cells)


def draw_timeline(canvas: tk.Canvas, series: Any, *, title: str = "") -> int:
    """One row per fold: train bar and test bar on a shared date axis."""
    _clear(canvas)
    width, height = _size(canvas)
    folds = tuple(getattr(series, "folds", ()) or ())
    if not folds:
        return _empty(canvas, "沒有 fold 資料")
    box = chart_geometry.plot_box(width, height, "timeline")
    _axes(canvas, box)
    bars = chart_geometry.timeline_bars(series, box)
    for index, fold in enumerate(folds):
        train = bars[2 * index]
        test = bars[2 * index + 1]
        canvas.create_rectangle(train.left, train.top, train.right, train.bottom,
                                fill=train.colour, outline="", tags=("series",))
        canvas.create_rectangle(test.left, test.top, test.right, test.bottom,
                                fill=test.colour, outline="", tags=("series",))
        if fold.status == "failed":
            canvas.create_rectangle(train.left, train.top - 2, test.right,
                                    test.bottom + 2, outline=COLOUR_FAILED,
                                    width=1, tags=("series",))
        canvas.create_text(train.left - 8, (train.top + train.bottom) / 2 + 4,
                           text=train.label, anchor="e", font=("Segoe UI", 8),
                           fill=COLOUR_AXIS, tags=("axes",))
    start = min(fold.train_start for fold in folds)
    end = max(fold.test_end for fold in folds)
    canvas.create_text(box.left, box.top - 10,
                       text=title or "Fold 時間軸（藍=測試、淺藍=訓練）",
                       anchor="w", font=("Segoe UI", 9), fill=COLOUR_AXIS,
                       tags=("axes",))
    canvas.create_text(box.left, box.bottom + 12, text=str(start), anchor="w",
                       font=("Segoe UI", 8), fill=COLOUR_AXIS, tags=("axes",))
    canvas.create_text(box.right, box.bottom + 12, text=str(end), anchor="e",
                       font=("Segoe UI", 8), fill=COLOUR_AXIS, tags=("axes",))
    return 2 * len(folds)


def draw_is_oos(canvas: tk.Canvas, series: Any, *, title: str = "") -> int:
    """Two bars per fold; a missing side is drawn as a dashed marker."""
    _clear(canvas)
    width, height = _size(canvas)
    folds = tuple(getattr(series, "folds", ()) or ())
    if not folds:
        return _empty(canvas, "沒有 fold 資料")
    box = chart_geometry.plot_box(width, height, "is_oos")
    _axes(canvas, box)
    values = [value for fold in folds
              for value in (fold.is_value, fold.oos_value) if value is not None]
    axis = chart_geometry.value_axis(values, include_zero=True)
    _ticks(canvas, box, axis)
    bars = chart_geometry.is_oos_bars(series, box)
    for bar in bars:
        if bar.colour == COLOUR_FAILED:
            middle = (bar.top + bar.bottom) / 2
            canvas.create_line(bar.left, middle, bar.right, middle,
                               fill=COLOUR_FAILED, width=2, dash=(2, 2),
                               tags=("series",))
            continue
        canvas.create_rectangle(bar.left, bar.top, bar.right, bar.bottom,
                                fill=bar.colour, outline="", tags=("series",))
        canvas.create_text((bar.left + bar.right) / 2, bar.top - 4,
                           text=bar.label, font=("Segoe UI", 7),
                           fill=COLOUR_AXIS, tags=("series",))
    slot = (box.right - box.left) / len(folds)
    for index, fold in enumerate(folds):
        canvas.create_text(box.left + slot * (index + 0.5), box.bottom + 6,
                           text=str(fold.fold_no), font=("Segoe UI", 8),
                           fill=COLOUR_AXIS, tags=("axes",))
    if axis.low <= 0.0 <= axis.high:
        baseline = box.map_y(axis.fraction(0.0))
        canvas.create_line(box.left, baseline, box.right, baseline,
                           fill=COLOUR_GRID, tags=("axes",))
    canvas.create_text(box.left, box.top - 8,
                       text=title or f"IS / OOS {series.metric}（淺藍=IS、藍=OOS）",
                       anchor="w", font=("Segoe UI", 9), fill=COLOUR_AXIS,
                       tags=("axes",))
    return len(bars)


def draw_curves(canvas: tk.Canvas, curve: Any, *, second: Any = None,
                title: str = "") -> int:
    """Draw one curve, or the left/right pair of a comparison."""
    _clear(canvas)
    width, height = _size(canvas)
    sessions = tuple(getattr(curve, "sessions", ()) or ())
    if not sessions:
        return _empty(canvas, "沒有可繪製的共同交易日")
    box = chart_geometry.plot_box(width, height, "curves")
    _axes(canvas, box)
    series = [curve] if second is None else [curve, second]
    values = [value for item in series
              for value in (getattr(item, "left", ()) or ())
              if value is not None]
    axis = chart_geometry.value_axis(values, include_zero=True)
    _ticks(canvas, box, axis)
    segments = chart_geometry.curve_segments(series, box, axis)
    drawn = 0
    for segment in segments:
        if len(segment.points) < 2:
            continue
        coordinates = [coordinate for point in segment.points for coordinate in point]
        canvas.create_line(*coordinates, fill=segment.colour, width=2,
                           tags=("series",))
        drawn += 1
    canvas.create_text(box.left, box.top - 8,
                       text=title or getattr(curve, "label", ""), anchor="w",
                       font=("Segoe UI", 9), fill=COLOUR_AXIS, tags=("axes",))
    if sessions:
        canvas.create_text(box.left, box.bottom + 12, text=str(sessions[0]),
                           anchor="w", font=("Segoe UI", 8), fill=COLOUR_AXIS,
                           tags=("axes",))
        canvas.create_text(box.right, box.bottom + 12, text=str(sessions[-1]),
                           anchor="e", font=("Segoe UI", 8), fill=COLOUR_AXIS,
                           tags=("axes",))
    if second is not None:
        canvas.create_text(box.right, box.top - 8, text="藍=左 run、橙=右 run",
                           anchor="e", font=("Segoe UI", 8), fill=COLOUR_AXIS,
                           tags=("axes",))
    return drawn


def draw_series(canvas: tk.Canvas, curve: Any, *, title: str = "") -> int:
    """One rolling series (right side is unused)."""
    return draw_curves(canvas, curve, title=title or getattr(curve, "label", ""))


__all__ = [
    "COLOR_COMPLETED",
    "COLOR_FAILED",
    "COLOR_LEFT",
    "COLOR_RIGHT",
    "COLOR_SKIPPED",
    "STATUS_COLORS",
    "draw_curves",
    "draw_heatmap",
    "draw_is_oos",
    "draw_scatter",
    "draw_series",
    "draw_timeline",
]
