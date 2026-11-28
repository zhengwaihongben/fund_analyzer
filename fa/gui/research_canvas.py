# -*- coding: utf-8 -*-
"""Tk canvas drawing for the G5 research views.

The functions take the plain series produced by
:mod:`fa.reporting.research_charts` and draw them on a ``tk.Canvas``.  They
only draw: no database access, no metric maths, no dialogs.  Every drawing
function returns the number of series items it created so tests can assert
"the chart is not empty" without pixel comparison.
"""
from __future__ import annotations

import tkinter as tk
from datetime import date
from typing import Any, Sequence

COLOR_COMPLETED = "#2a6fbb"
COLOR_REUSED = "#7fa8cf"
COLOR_FAILED = "#c0392b"
COLOR_SKIPPED = "#9e9e9e"
COLOR_TRAIN = "#b9cfe4"
COLOR_TEST = "#2a6fbb"
COLOR_LEFT = "#2a6fbb"
COLOR_RIGHT = "#c0642a"
COLOR_AXIS = "#4a4a4a"
COLOR_GRID = "#dcdcdc"
COLOR_HEAT_LOW = "#eef4fa"
COLOR_HEAT_HIGH = "#1f4e79"
COLOR_MISSING = "#d9d9d9"

STATUS_COLORS = {
    "completed": COLOR_COMPLETED,
    "reused": COLOR_REUSED,
    "failed": COLOR_FAILED,
    "skipped": COLOR_SKIPPED,
    "cancelled": COLOR_SKIPPED,
    "pending": COLOR_SKIPPED,
}

WIDTH = 640
HEIGHT = 240
MARGIN_LEFT = 46
MARGIN_RIGHT = 16
MARGIN_TOP = 18
MARGIN_BOTTOM = 34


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


def _legend(value: Any) -> str:
    """Compact legend number: 4 decimals, trailing zeros dropped."""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number != number or number in (float("inf"), float("-inf")):
        return "—"
    text = f"{number:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def _empty(canvas: tk.Canvas, text: str) -> int:
    canvas.create_text(WIDTH // 2, HEIGHT // 2, text=text, fill=COLOR_AXIS,
                       tags=("series", "empty"))
    return 0


def _axes(canvas: tk.Canvas, width: int, height: int) -> tuple[float, float, float, float]:
    left = MARGIN_LEFT
    top = MARGIN_TOP
    right = width - MARGIN_RIGHT
    bottom = height - MARGIN_BOTTOM
    canvas.create_line(left, top, left, bottom, fill=COLOR_AXIS, tags=("axes",))
    canvas.create_line(left, bottom, right, bottom, fill=COLOR_AXIS, tags=("axes",))
    return left, top, right, bottom


def _y_mapper(values: Sequence[float | None], top: float,
              bottom: float) -> tuple[Any, float | None, float | None]:
    numbers = [float(value) for value in values if value is not None]
    if not numbers:
        return (lambda _value: bottom), None, None
    low = min(numbers)
    high = max(numbers)
    if low == high:
        low, high = low - 1.0, high + 1.0
    span = high - low

    def mapper(value: float) -> float:
        return bottom - (float(value) - low) / span * (bottom - top)

    return mapper, low, high


def _y_ticks(canvas: tk.Canvas, left: float, top: float, bottom: float,
             low: float | None, high: float | None) -> None:
    if low is None or high is None:
        return
    for fraction in (0.0, 0.5, 1.0):
        value = low + (high - low) * fraction
        y = bottom - (bottom - top) * fraction
        canvas.create_line(left - 4, y, left, y, fill=COLOR_AXIS, tags=("axes",))
        canvas.create_text(left - 6, y, text=f"{value:.2f}", anchor="e",
                           font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))


def draw_scatter(canvas: tk.Canvas, series: Any, *, title: str = "") -> int:
    """One dot per variant; failures are crosses, missing values hollow."""
    _clear(canvas)
    width, height = _size(canvas)
    points = getattr(series, "points", ()) or ()
    if not points:
        return _empty(canvas, "沒有可繪製的變體")
    left, top, right, bottom = _axes(canvas, width, height)
    mapper, low, high = _y_mapper([point.y for point in points], top, bottom)
    _y_ticks(canvas, left, top, bottom, low, high)
    xs = [point.x for point in points]
    low_x, high_x = min(xs), max(xs)
    if low_x == high_x:
        low_x, high_x = low_x - 0.5, high_x + 0.5

    def x_pos(value: float) -> float:
        return left + (value - low_x) / (high_x - low_x) * (right - left)

    drawn = 0
    for point in points:
        x = x_pos(point.x)
        color = STATUS_COLORS.get(point.status, COLOR_SKIPPED)
        if point.y is None:
            if point.status == "failed":
                canvas.create_text(x, bottom - 8, text="×", fill=color,
                                   font=("Segoe UI", 11, "bold"), tags=("series",))
            else:
                canvas.create_oval(x - 3, bottom - 11, x + 3, bottom - 5,
                                   outline=COLOR_SKIPPED, fill="", tags=("series",))
        else:
            y = mapper(point.y)
            canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill=color, outline="",
                               tags=("series",))
        drawn += 1
    canvas.create_text(right, bottom + 12, text=f"參數軸：{series.axis}", anchor="e",
                       font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
    canvas.create_text(left, top - 8, text=title or f"指標：{series.metric}", anchor="w",
                       font=("Segoe UI", 9), fill=COLOR_AXIS, tags=("axes",))
    canvas.create_text(left, bottom + 22,
                       text=(f"失敗 {series.failed_count}／缺值 {series.missing_count}"
                             + (f"／略過 {series.skipped_count}"
                                if getattr(series, "skipped_count", 0) else "")),
                       anchor="w", font=("Segoe UI", 9, "bold"), fill=COLOR_FAILED,
                       tags=("axes",))
    return drawn


def _heat_color(fraction: float) -> str:
    fraction = max(0.0, min(1.0, fraction))
    low = (0xEE, 0xF4, 0xFA)
    high = (0x1F, 0x4E, 0x79)
    parts = [round(low[index] + (high[index] - low[index]) * fraction)
             for index in range(3)]
    return "#" + "".join(f"{part:02x}" for part in parts)


def draw_heatmap(canvas: tk.Canvas, grid: Any, *, title: str = "") -> int:
    """Two-axis grid; an empty cell keeps its place and shows a dash."""
    _clear(canvas)
    width, height = _size(canvas)
    cells = getattr(grid, "cells", ()) or ()
    if not cells:
        return _empty(canvas, "沒有可繪製的參數組合")
    left, top, right, bottom = _axes(canvas, width, height)
    x_values = list(getattr(grid, "x_values", ()) or ())
    y_values = list(getattr(grid, "y_values", ()) or ())
    if not x_values or not y_values:
        return _empty(canvas, "沒有可繪製的參數組合")
    values = [cell.value for cell in cells if cell.value is not None]
    low = min(values) if values else None
    high = max(values) if values else None
    cell_w = (right - left) / len(x_values)
    cell_h = (bottom - top) / max(len(y_values), 1)
    index_x = {value: index for index, value in enumerate(x_values)}
    index_y = {value: index for index, value in enumerate(y_values)}

    drawn = 0
    for cell in cells:
        column = index_x.get(cell.x, 0)
        row = index_y.get(cell.y, 0)
        x0 = left + column * cell_w
        y0 = top + row * cell_h
        x1 = x0 + cell_w
        y1 = y0 + cell_h
        if cell.value is None:
            fill = COLOR_MISSING
        elif low is None or high is None or high == low:
            fill = _heat_color(0.5)
        else:
            fill = _heat_color((cell.value - low) / (high - low))
        canvas.create_rectangle(x0 + 1, y0 + 1, x1 - 1, y1 - 1, fill=fill,
                                outline="#ffffff", tags=("series",))
        if cell.value is None:
            canvas.create_line(x0 + 4, y0 + 4, x1 - 4, y1 - 4, fill="#8a8a8a",
                               tags=("series",))
            text = "—"
        else:
            text = f"{cell.value:.3g}"
        dark = cell.value is not None and low is not None and high is not None and \
            high != low and (cell.value - low) / (high - low) > 0.55
        canvas.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=text,
                           fill="#ffffff" if dark else "#202020",
                           font=("Segoe UI", 8), tags=("series",))
        failed = int(getattr(cell, "failed_count", 0) or 0)
        missing = int(getattr(cell, "missing_count", 0) or 0)
        if failed or missing:
            # A failed variant inside a cell that still has a value must stay
            # visible: a dot plus the count, never swallowed by the average.
            canvas.create_oval(x1 - 12, y0 + 4, x1 - 4, y0 + 12,
                               fill=COLOR_FAILED, outline="", tags=("series",))
            note = "／".join(part for part in (
                f"{failed} 失敗" if failed else "",
                f"{missing} 缺值" if missing else "") if part)
            canvas.create_text(x1 - 14, y0 + 20, text=note, anchor="e",
                               font=("Segoe UI", 7),
                               fill=COLOR_FAILED if failed else COLOR_SKIPPED,
                               tags=("series",))
        drawn += 1
    canvas.create_text(left, top - 8, text=title or
                       f"{grid.y_axis} × {grid.x_axis}：{grid.metric}",
                       anchor="w", font=("Segoe UI", 9), fill=COLOR_AXIS,
                       tags=("axes",))
    labels_x = list(getattr(grid, "x_labels", ()) or ())
    labels_y = list(getattr(grid, "y_labels", ()) or ())
    for column, value in enumerate(x_values):
        label = labels_x[column] if column < len(labels_x) else str(value)
        canvas.create_text(left + (column + 0.5) * cell_w, top - 2,
                           text=label, anchor="s", font=("Segoe UI", 8),
                           fill=COLOR_AXIS, tags=("axes",))
    for row, value in enumerate(y_values):
        label = labels_y[row] if row < len(labels_y) else str(value)
        canvas.create_text(left - 4, top + (row + 0.5) * cell_h,
                           text=label, anchor="e", font=("Segoe UI", 8),
                           fill=COLOR_AXIS, tags=("axes",))
    canvas.create_text(right, bottom + 22,
                       text=f"圖例：最小 {_legend(low)}／"
                            f"最大 {_legend(high)}／灰色 = 無資料",
                       anchor="e", font=("Segoe UI", 8), fill=COLOR_AXIS,
                       tags=("axes",))
    return drawn


def _timeline_span(folds: Sequence[Any]) -> tuple[date, date]:
    start = min(fold.train_start for fold in folds)
    end = max(fold.test_end for fold in folds)
    return start, end


def draw_timeline(canvas: tk.Canvas, series: Any, *, title: str = "") -> int:
    """One row per fold: train bar and test bar on a shared date axis."""
    _clear(canvas)
    width, height = _size(canvas)
    folds = getattr(series, "folds", ()) or ()
    if not folds:
        return _empty(canvas, "沒有 fold 資料")
    left, top, right, bottom = _axes(canvas, width, height)
    start, end = _timeline_span(folds)
    span = max((end - start).days, 1)
    row_h = (bottom - top) / len(folds)

    def x_pos(day: date) -> float:
        return left + (day - start).days / span * (right - left)

    drawn = 0
    for index, fold in enumerate(folds):
        y = top + index * row_h + row_h * 0.5
        canvas.create_line(x_pos(fold.train_start), y, x_pos(fold.train_end), y,
                           width=8, fill=COLOR_TRAIN, tags=("series",))
        canvas.create_line(x_pos(fold.test_start), y, x_pos(fold.test_end), y,
                           width=8, fill=COLOR_TEST, tags=("series",))
        if fold.status == "failed":
            canvas.create_rectangle(x_pos(fold.train_start), y - 6,
                                    x_pos(fold.test_end), y + 6,
                                    outline=COLOR_FAILED, width=1, tags=("series",))
        canvas.create_text(left - 8, y, text=f"F{fold.fold_no}", anchor="e",
                           font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
        drawn += 2
    canvas.create_text(left, top - 10, text=title or "Fold 時間軸（藍=測試、淺藍=訓練）",
                       anchor="w", font=("Segoe UI", 9), fill=COLOR_AXIS,
                       tags=("axes",))
    canvas.create_text(left, bottom + 12, text=start.isoformat(), anchor="w",
                       font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
    canvas.create_text(right, bottom + 12, text=end.isoformat(), anchor="e",
                       font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
    return drawn


def draw_is_oos(canvas: tk.Canvas, series: Any, *, title: str = "") -> int:
    """Two bars per fold; a missing side is drawn as a short dash."""
    _clear(canvas)
    width, height = _size(canvas)
    folds = getattr(series, "folds", ()) or ()
    if not folds:
        return _empty(canvas, "沒有 fold 資料")
    left, top, right, bottom = _axes(canvas, width, height)
    mapper, low, high = _y_mapper(
        [value for fold in folds for value in (fold.is_value, fold.oos_value)],
        top, bottom)
    _y_ticks(canvas, left, top, bottom, low, high)
    slot = (right - left) / max(len(folds), 1)
    bar_w = max(slot * 0.28, 2.0)
    baseline = mapper(0.0) if low is not None and low <= 0 <= high else bottom

    drawn = 0
    for index, fold in enumerate(folds):
        center = left + slot * (index + 0.5)
        for offset, value, color in ((-bar_w * 0.6, fold.is_value, COLOR_TRAIN),
                                     (bar_w * 0.6, fold.oos_value, COLOR_TEST)):
            x = center + offset
            if value is None:
                canvas.create_line(x - bar_w / 2, baseline - 2, x + bar_w / 2,
                                   baseline - 2, fill=COLOR_FAILED, width=2,
                                   dash=(2, 2), tags=("series",))
            else:
                y = mapper(value)
                canvas.create_rectangle(x - bar_w / 2, min(y, baseline),
                                        x + bar_w / 2, max(y, baseline),
                                        fill=color, outline="", tags=("series",))
            drawn += 1
        canvas.create_text(center, bottom + 6, text=str(fold.fold_no),
                           font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
    if low is not None and high is not None and low <= 0 <= high:
        canvas.create_line(left, baseline, right, baseline, fill=COLOR_GRID,
                           tags=("axes",))
    canvas.create_text(left, top - 8, text=title or
                       f"IS / OOS {series.metric}（淺藍=IS、藍=OOS）",
                       anchor="w", font=("Segoe UI", 9), fill=COLOR_AXIS,
                       tags=("axes",))
    return drawn


def draw_curves(canvas: tk.Canvas, curve: Any, *, second: Any = None,
                title: str = "") -> int:
    """Draw one curve, or the left/right pair of a comparison."""
    _clear(canvas)
    width, height = _size(canvas)
    sessions = getattr(curve, "sessions", ()) or ()
    if not sessions:
        return _empty(canvas, "沒有可繪製的共同交易日")
    left, top, right, bottom = _axes(canvas, width, height)
    curves = [curve] if second is None else [curve, second]
    all_values = [value for item in curves for value in (item.left or ())]
    mapper, low, high = _y_mapper(all_values, top, bottom)
    _y_ticks(canvas, left, top, bottom, low, high)

    drawn = 0
    for order, item in enumerate(curves):
        values = list(item.left or ())
        if not values:
            continue
        color = COLOR_LEFT if order == 0 else COLOR_RIGHT
        step = (right - left) / max(len(values) - 1, 1)
        segment: list[float] = []
        for index, value in enumerate(values):
            if value is None:
                if len(segment) >= 4:
                    canvas.create_line(*segment, fill=color, width=2,
                                       tags=("series",))
                segment = []
                continue
            segment.extend([left + step * index, mapper(value)])
        if len(segment) >= 4:
            canvas.create_line(*segment, fill=color, width=2, tags=("series",))
            drawn += 1
    canvas.create_text(left, top - 8, text=title or getattr(curve, "label", ""),
                       anchor="w", font=("Segoe UI", 9), fill=COLOR_AXIS,
                       tags=("axes",))
    canvas.create_text(left, bottom + 12, text=sessions[0].isoformat(), anchor="w",
                       font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
    canvas.create_text(right, bottom + 12, text=sessions[-1].isoformat(), anchor="e",
                       font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
    if second is not None:
        canvas.create_text(right, top - 8, text="藍=左 run、橙=右 run", anchor="e",
                           font=("Segoe UI", 8), fill=COLOR_AXIS, tags=("axes",))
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
