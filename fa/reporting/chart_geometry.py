# -*- coding: utf-8 -*-
"""Shared chart view-model for the SVG and Tk renderers (B9).

Every coordinate, axis bound, tick, colour and label used by the research
charts is computed here, exactly once.  :mod:`fa.reporting.research_svg` and
:mod:`fa.gui.research_canvas` only turn these objects into SVG elements or Tk
canvas items, so the two surfaces cannot drift apart silently.

The module is pure: no Tk, no database, no markup strings.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Sequence

from fa.reporting.research_charts import format_value

__all__ = [
    "COLOUR_AXIS",
    "COLOUR_COMPLETED",
    "COLOUR_FAILED",
    "COLOUR_GRID",
    "COLOUR_HEAT_HIGH",
    "COLOUR_HEAT_LOW",
    "COLOUR_LEFT",
    "COLOUR_REUSED",
    "COLOUR_RIGHT",
    "COLOUR_SKIPPED",
    "COLOUR_TRAIN",
    "MISSING_TEXT",
    "PADDING",
    "PLOT_MARGINS",
    "Axis",
    "Bar",
    "CurveSegment",
    "HeatCell",
    "Mark",
    "PlotBox",
    "curve_segments",
    "format_tick",
    "heat_colour",
    "heat_text_colour",
    "heatmap_cells",
    "is_oos_bars",
    "plot_box",
    "scatter_marks",
    "tick_labels",
    "timeline_bars",
    "value_axis",
]

COLOUR_COMPLETED = "#2a6fbb"
COLOUR_REUSED = "#7fa8cf"
COLOUR_FAILED = "#c0392b"
COLOUR_SKIPPED = "#9e9e9e"
COLOUR_TRAIN = "#b9cfe4"
COLOUR_LEFT = "#2a6fbb"
COLOUR_RIGHT = "#c0642a"
COLOUR_AXIS = "#4a4a4a"
COLOUR_GRID = "#dcdcdc"
#: Heat scale: the SVG values are the baseline (captain decision P5-①).
COLOUR_HEAT_LOW = "#f1f5fa"
COLOUR_HEAT_HIGH = "#2a6fbb"
MISSING_TEXT = "—"
PADDING = 0.08
#: Default margins per chart kind, ``(left, right, top, bottom)``.
PLOT_MARGINS = {
    "scatter": (70, 24, 44, 52),
    "heatmap": (90, 24, 52, 68),
    "timeline": (60, 24, 44, 44),
    "is_oos": (70, 24, 44, 52),
    "curves": (70, 24, 44, 48),
}


@dataclass(frozen=True)
class Axis:
    low: float
    high: float

    def fraction(self, value: float) -> float:
        span = self.high - self.low
        if span == 0:
            return 0.5
        return (float(value) - self.low) / span


def value_axis(values: Iterable[float | None], *, padding: float = PADDING,
               include_zero: bool = False) -> Axis:
    """Axis bounds with symmetric padding; empty input keeps ``0..1``."""
    numbers = [float(value) for value in values if value is not None]
    if include_zero:
        numbers.append(0.0)
    if not numbers:
        return Axis(0.0, 1.0)
    low, high = min(numbers), max(numbers)
    if low == high:
        return Axis(low - 1.0, high + 1.0)
    pad = (high - low) * padding
    return Axis(low - pad, high + pad)


@dataclass(frozen=True)
class PlotBox:
    width: int
    height: int
    left: float
    right: float
    top: float
    bottom: float

    def map_x(self, fraction: float) -> float:
        return self.left + float(fraction) * (self.right - self.left)

    def map_y(self, fraction: float) -> float:
        return self.bottom - float(fraction) * (self.bottom - self.top)


def plot_box(width: int, height: int, kind: str) -> PlotBox:
    """Plot box for one chart kind; SVG and canvas share these margins."""
    try:
        left, right, top, bottom = PLOT_MARGINS[kind]
    except KeyError:
        raise ValueError(f"未知的圖表種類：{kind}") from None
    return PlotBox(width=int(width), height=int(height), left=float(left),
                   right=float(width - right), top=float(top),
                   bottom=float(height - bottom))


@dataclass(frozen=True)
class Mark:
    x: float
    y: float
    status: str
    label: str
    value: float | None


def scatter_marks(series: Any, box: PlotBox,
                  axis: Axis | None = None) -> tuple[Mark, ...]:
    """One mark per point; a missing ``y`` sits on the box bottom."""
    points = tuple(getattr(series, "points", ()) or ())
    x_axis = axis if axis is not None else value_axis(p.x for p in points)
    y_axis = value_axis(p.y for p in points if p.y is not None)
    marks: list[Mark] = []
    for point in points:
        y = box.bottom if point.y is None else box.map_y(y_axis.fraction(point.y))
        marks.append(Mark(x=box.map_x(x_axis.fraction(point.x)), y=y,
                          status=str(point.status),
                          label=f"#{point.variant_no} {point.label}",
                          value=point.y))
    return tuple(marks)


def _hex_ratio(low: str, high: str, fraction: float) -> str:
    ratio = min(max(float(fraction), 0.0), 1.0)
    start = (int(low[1:3], 16), int(low[3:5], 16), int(low[5:7], 16))
    end = (int(high[1:3], 16), int(high[3:5], 16), int(high[5:7], 16))
    channels = [int(start[i] + (end[i] - start[i]) * ratio) for i in range(3)]
    return "#%02x%02x%02x" % tuple(channels)


def heat_colour(fraction: float) -> str:
    """Interpolate the heat scale; ``0`` is low, ``1`` is high."""
    return _hex_ratio(COLOUR_HEAT_LOW, COLOUR_HEAT_HIGH, fraction)


def heat_text_colour(fraction: float) -> str:
    """Text colour for a heat cell (dark background → white text)."""
    ratio = min(max(float(fraction), 0.0), 1.0)
    return "#ffffff" if ratio > 0.55 else "#202020"


@dataclass(frozen=True)
class HeatCell:
    rect: tuple[float, float, float, float]
    colour: str
    text_colour: str
    label: str
    status: str
    failed: int
    missing: int


def heatmap_cells(grid: Any, box: PlotBox) -> tuple[HeatCell, ...]:
    """Grid cells in row-major order; a gap keeps its place and the dash."""
    x_values = tuple(getattr(grid, "x_values", ()) or ())
    y_values = tuple(getattr(grid, "y_values", ()) or ())
    cells = tuple(getattr(grid, "cells", ()) or ())
    if not x_values or not y_values:
        return ()
    values = [cell.value for cell in cells if cell.value is not None]
    low, high = (min(values), max(values)) if values else (0.0, 1.0)
    cell_w = (box.right - box.left) / len(x_values)
    cell_h = (box.bottom - box.top) / len(y_values)
    index = {(cell.x, cell.y): cell for cell in cells}
    result: list[HeatCell] = []
    for row, y_value in enumerate(y_values):
        for column, x_value in enumerate(x_values):
            x0 = box.left + column * cell_w
            y0 = box.top + row * cell_h
            rect = (x0, y0, x0 + cell_w, y0 + cell_h)
            cell = index.get((x_value, y_value))
            if cell is None:
                result.append(HeatCell(rect=rect, colour=COLOUR_HEAT_LOW,
                                       text_colour="#202020", label=MISSING_TEXT,
                                       status="missing", failed=0, missing=0))
                continue
            failed = int(getattr(cell, "failed_count", 0) or 0)
            missing = int(getattr(cell, "missing_count", 0) or 0)
            if cell.value is None:
                # A cell whose only variants failed has no value but must keep
                # its red dot and count; dropping them would hide failures.
                result.append(HeatCell(rect=rect, colour=COLOUR_HEAT_LOW,
                                       text_colour="#202020", label=MISSING_TEXT,
                                       status="missing", failed=failed,
                                       missing=missing))
                continue
            fraction = 0.5 if high == low else (float(cell.value) - low) / (high - low)
            result.append(HeatCell(
                rect=rect, colour=heat_colour(fraction),
                text_colour=heat_text_colour(fraction),
                label=format_tick(cell.value),
                status=str(getattr(cell, "status", "")),
                failed=failed, missing=missing))
    return tuple(result)


@dataclass(frozen=True)
class Bar:
    left: float
    top: float
    right: float
    bottom: float
    colour: str
    label: str


def _date_fraction(day: date, start: date, end: date) -> float:
    span = (end - start).days
    if span == 0:
        return 0.5
    return (day - start).days / span


def timeline_bars(series: Any, box: PlotBox) -> tuple[Bar, ...]:
    """Two bars (train, test) per fold, sharing one date axis."""
    folds = tuple(getattr(series, "folds", ()) or ())
    if not folds:
        return ()
    start = min(fold.train_start for fold in folds)
    end = max(fold.test_end for fold in folds)
    row_h = (box.bottom - box.top) / len(folds)
    bars: list[Bar] = []
    for row, fold in enumerate(folds):
        centre = box.top + row * row_h + row_h / 2.0
        train_left = box.map_x(_date_fraction(fold.train_start, start, end))
        train_right = box.map_x(_date_fraction(fold.train_end, start, end))
        test_left = box.map_x(_date_fraction(fold.test_start, start, end))
        test_right = box.map_x(_date_fraction(fold.test_end, start, end))
        label = f"F{fold.fold_no}"
        bars.append(Bar(left=train_left, top=centre - 4.0, right=train_right,
                        bottom=centre + 4.0, colour=COLOUR_TRAIN, label=label))
        bars.append(Bar(left=test_left, top=centre - 4.0, right=test_right,
                        bottom=centre + 4.0, colour=COLOUR_COMPLETED, label=label))
    return tuple(bars)


def is_oos_bars(series: Any, box: PlotBox) -> tuple[Bar, ...]:
    """Train/OOS bar pair per fold; a missing side becomes a thin dash bar."""
    folds = tuple(getattr(series, "folds", ()) or ())
    if not folds:
        return ()
    values = [value for fold in folds
              for value in (fold.is_value, fold.oos_value) if value is not None]
    axis = value_axis(values, include_zero=True)
    baseline = box.map_y(axis.fraction(0.0))
    slot = (box.right - box.left) / max(len(folds), 1)
    bar_w = max(slot * 0.28, 2.0)
    bars: list[Bar] = []
    for index, fold in enumerate(folds):
        centre = box.left + slot * (index + 0.5)
        for offset, value, colour in (
                (-bar_w * 0.6, fold.is_value, COLOUR_TRAIN),
                (bar_w * 0.6, fold.oos_value, COLOUR_COMPLETED)):
            x = centre + offset
            label = f"F{fold.fold_no}"
            if value is None:
                bars.append(Bar(left=x - bar_w / 2.0, top=baseline - 1.0,
                                right=x + bar_w / 2.0, bottom=baseline + 1.0,
                                colour=COLOUR_FAILED, label=label))
                continue
            y = box.map_y(axis.fraction(float(value)))
            bars.append(Bar(left=x - bar_w / 2.0, top=min(y, baseline),
                            right=x + bar_w / 2.0, bottom=max(y, baseline),
                            colour=colour, label=format_tick(value)))
    return tuple(bars)


@dataclass(frozen=True)
class CurveSegment:
    points: tuple[tuple[float, float] | None, ...]
    colour: str
    label: str


def curve_segments(curves: Sequence[Any], box: PlotBox,
                   axis: Axis | None = None) -> tuple[CurveSegment, ...]:
    """Polyline segments; ``None`` breaks the line, short segments survive."""
    series = tuple(curves)
    if not series:
        return ()
    values = [value for item in series
              for value in (getattr(item, "left", ()) or ())
              if value is not None]
    value_axis_ = axis if axis is not None else value_axis(values, include_zero=True)
    segments: list[CurveSegment] = []
    for order, item in enumerate(series):
        points_in = tuple(getattr(item, "left", ()) or ())
        if not points_in:
            continue
        colour = COLOUR_LEFT if order == 0 else COLOUR_RIGHT
        label = str(getattr(item, "label", ""))
        current: list[tuple[float, float]] = []
        span = max(len(points_in) - 1, 1)
        for index, value in enumerate(points_in):
            if value is None:
                if current:
                    segments.append(CurveSegment(points=tuple(current),
                                                 colour=colour, label=label))
                    current = []
                continue
            x = box.left + (box.right - box.left) * (index / span)
            y = box.map_y(value_axis_.fraction(float(value)))
            current.append((x, y))
        if current:
            segments.append(CurveSegment(points=tuple(current), colour=colour,
                                         label=label))
    return tuple(segments)


def tick_labels(axis: Axis, *, count: int = 5) -> tuple[float, ...]:
    """Evenly spaced tick *values* (renderers map them onto the axis)."""
    if count < 2:
        return (axis.low,)
    step = (axis.high - axis.low) / (count - 1)
    return tuple(axis.low + step * index for index in range(count))


def format_tick(value: float) -> str:
    """Tick text: same four-decimal, trailing-zero-free rule as the legend."""
    return format_value(value)
