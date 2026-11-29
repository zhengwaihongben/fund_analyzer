# -*- coding: utf-8 -*-
"""Deterministic SVG charts for research bundles (G6-1).

Pure string builders: no Tk, no database, no timestamps.  Geometry, bounds,
ticks and colours come from :mod:`fa.reporting.chart_geometry` (B9); this
module only turns the view-model into SVG elements.
"""
from __future__ import annotations

from html import escape
from types import SimpleNamespace
from typing import Any, Sequence

from fa.reporting import chart_geometry
from fa.reporting.chart_geometry import (
    COLOUR_AXIS,
    COLOUR_COMPLETED,
    COLOUR_FAILED,
    COLOUR_GRID,
    COLOUR_REUSED,
    COLOUR_SKIPPED,
    COLOUR_TRAIN,
    MISSING_TEXT,
)

__all__ = ["scatter_svg", "heatmap_svg", "timeline_svg", "is_oos_svg", "curves_svg"]


def _text(x: float, y: float, value: Any, *, size: int = 11, anchor: str = "start",
          colour: str = COLOUR_AXIS) -> str:
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" '
            f'text-anchor="{anchor}" fill="{colour}">{escape(str(value))}</text>')


def _frame(width: int, height: int, body: Sequence[str]) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
        *body,
        "</svg>",
        "",
    ])


def _rect(left: float, top: float, right: float, bottom: float, *,
          fill: str, stroke: str | None = None) -> str:
    stroke_attr = f' stroke="{stroke}"' if stroke else ""
    return (f'<rect x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" '
            f'height="{bottom - top:.1f}" fill="{fill}"{stroke_attr}/>')


def _cross(x: float, y: float, colour: str) -> str:
    return (
        f'<g><line x1="{x - 4:.1f}" y1="{y - 4:.1f}" x2="{x + 4:.1f}" '
        f'y2="{y + 4:.1f}" stroke="{colour}" stroke-width="2"/>'
        f'<line x1="{x - 4:.1f}" y1="{y + 4:.1f}" x2="{x + 4:.1f}" '
        f'y2="{y - 4:.1f}" stroke="{colour}" stroke-width="2"/></g>')


def _empty(width: int, height: int, text: str) -> str:
    return _frame(width, height, [_text(width / 2, height / 2, text, anchor="middle")])


def scatter_svg(series: Any, *, title: str, x_label: str, y_label: str,
                width: int = 720, height: int = 360) -> str:
    box = chart_geometry.plot_box(width, height, "scatter")
    points = tuple(getattr(series, "points", ()) or ())
    x_axis = chart_geometry.value_axis(point.x for point in points)
    y_axis = chart_geometry.value_axis(
        point.y for point in points if point.y is not None)
    body = [
        _text(width / 2, 22, title, size=14, anchor="middle"),
        _rect(box.left, box.top, box.right, box.bottom, fill="none",
              stroke=COLOUR_GRID),
        _text(width / 2, height - 26, x_label, anchor="middle"),
        _text(16, (box.top + box.bottom) / 2, y_label, anchor="middle"),
    ]
    for value in chart_geometry.tick_labels(x_axis):
        body.append(_text(box.map_x(x_axis.fraction(value)), box.bottom + 16,
                          chart_geometry.format_tick(value), size=10,
                          anchor="middle"))
    for value in chart_geometry.tick_labels(y_axis):
        body.append(_text(box.left - 8, box.map_y(y_axis.fraction(value)) + 4,
                          chart_geometry.format_tick(value), size=10, anchor="end"))
    for mark in chart_geometry.scatter_marks(series, box, x_axis):
        if mark.value is None:
            if mark.status == "failed":
                body.append(_cross(mark.x, mark.y, COLOUR_FAILED))
            else:
                body.append(f'<circle cx="{mark.x:.1f}" cy="{mark.y:.1f}" r="5" '
                            f'fill="none" stroke="{COLOUR_SKIPPED}" stroke-width="1.5"/>')
            continue
        colour = (COLOUR_FAILED if mark.status == "failed"
                  else COLOUR_REUSED if mark.status == "reused"
                  else COLOUR_COMPLETED)
        body.append(f'<circle cx="{mark.x:.1f}" cy="{mark.y:.1f}" r="4.5" '
                    f'fill="{colour}"><title>{escape(mark.label)}</title></circle>')
    body.append(_text(box.left, box.bottom + 34,
                      f"失敗 {series.failed_count}／缺值 {series.missing_count}",
                      size=10))
    return _frame(width, height, body)


def heatmap_svg(grid: Any, *, title: str, width: int = 720,
                height: int = 360) -> str:
    box = chart_geometry.plot_box(width, height, "heatmap")
    x_values = tuple(getattr(grid, "x_values", ()) or ())
    y_values = tuple(getattr(grid, "y_values", ()) or ())
    if not x_values or not y_values:
        return _empty(width, height, "（沒有可繪製的資料）")
    cells = chart_geometry.heatmap_cells(grid, box)
    values = [cell.value for cell in (getattr(grid, "cells", ()) or ())
              if getattr(cell, "value", None) is not None]
    low, high = (min(values), max(values)) if values else (0.0, 1.0)
    x_labels = (tuple(getattr(grid, "x_labels", ()) or ())
                or tuple(str(value) for value in x_values))
    y_labels = (tuple(getattr(grid, "y_labels", ()) or ())
                or tuple(str(value) for value in y_values))
    cell_w = (box.right - box.left) / len(x_values)
    cell_h = (box.bottom - box.top) / len(y_values)
    body = [
        _text(width / 2, 24, title, size=14, anchor="middle"),
        _text(width / 2, 40, f"{grid.y_axis} × {grid.x_axis}：{grid.metric}",
              size=10, anchor="middle"),
    ]
    for column, label in enumerate(x_labels):
        body.append(_text(box.left + (column + 0.5) * cell_w, box.top - 8,
                          label, size=10, anchor="middle"))
    for row, label in enumerate(y_labels):
        body.append(_text(box.left - 8, box.top + (row + 0.5) * cell_h, label,
                          size=10, anchor="end"))
    for cell in cells:
        left, top, right, bottom = cell.rect
        if cell.status == "missing":
            body.append(_rect(left, top, right, bottom, fill="#f2f2f2",
                              stroke=COLOUR_GRID))
            body.append(f'<line x1="{left:.1f}" y1="{top:.1f}" '
                        f'x2="{right:.1f}" y2="{bottom:.1f}" stroke="{COLOUR_GRID}"/>')
            body.append(_text((left + right) / 2, (top + bottom) / 2 + 4,
                              MISSING_TEXT, size=11, anchor="middle",
                              colour=COLOUR_SKIPPED))
            continue
        body.append(_rect(left, top, right, bottom, fill=cell.colour,
                          stroke="#ffffff"))
        body.append(_text((left + right) / 2, (top + bottom) / 2 + 4,
                          cell.label, size=11, anchor="middle",
                          colour=cell.text_colour))
        if cell.failed:
            body.append(f'<circle cx="{right - 9:.1f}" cy="{top + 9:.1f}" r="3.5" '
                        f'fill="{COLOUR_FAILED}"/>')
            body.append(_text((left + right) / 2, (top + bottom) / 2 + 18,
                              f"{cell.failed} 失敗", size=9, anchor="middle",
                              colour=COLOUR_FAILED))
        if cell.missing:
            body.append(_text((left + right) / 2, (top + bottom) / 2 + 18,
                              f"{cell.missing} 缺值", size=9, anchor="middle",
                              colour=COLOUR_SKIPPED))
    body.append(_text(box.right, height - 44,
                      f"圖例：最小 {chart_geometry.format_tick(low)}／"
                      f"最大 {chart_geometry.format_tick(high)}／斜線 = 無資料／"
                      f"紅點 = 該格含失敗變體", size=10, anchor="end"))
    return _frame(width, height, body)


def timeline_svg(series: Any, *, width: int = 720, height: int = 260) -> str:
    box = chart_geometry.plot_box(width, height, "timeline")
    folds = tuple(getattr(series, "folds", ()) or ())
    if not folds:
        return _empty(width, height, "（沒有 fold）")
    bars = chart_geometry.timeline_bars(series, box)
    body = [_text(width / 2, 22, "Fold 時間軸（深藍 = 測試窗、淺藍 = 訓練窗）",
                  size=13, anchor="middle")]
    for index, fold in enumerate(folds):
        train = bars[2 * index]
        test = bars[2 * index + 1]
        body.append(_rect(train.left, train.top, train.right, train.bottom,
                          fill=train.colour))
        body.append(_rect(test.left, test.top, test.right, test.bottom,
                          fill=test.colour))
        if fold.status == "failed":
            body.append(_rect(train.left, train.top - 2, test.right,
                              test.bottom + 2, fill="none", stroke=COLOUR_FAILED))
        body.append(_text(train.left - 8, (train.top + train.bottom) / 2 + 4,
                          train.label, size=10, anchor="end"))
    start = min(fold.train_start for fold in folds)
    end = max(fold.test_end for fold in folds)
    body.append(_text(box.left, height - 24, str(start), size=10))
    body.append(_text(box.right, height - 24, str(end), size=10, anchor="end"))
    return _frame(width, height, body)


def is_oos_svg(folds: Sequence[Any], metric: str, *, width: int = 720,
               height: int = 320) -> str:
    folds = tuple(folds)
    box = chart_geometry.plot_box(width, height, "is_oos")
    if not folds:
        return _empty(width, height, "（沒有 fold）")
    values = [value for fold in folds
              for value in (fold.is_value, fold.oos_value) if value is not None]
    axis = chart_geometry.value_axis(values, include_zero=True)
    bars = chart_geometry.is_oos_bars(SimpleNamespace(folds=folds), box)
    body = [_text(width / 2, 22, f"IS / OOS {metric}", size=13, anchor="middle")]
    for value in chart_geometry.tick_labels(axis):
        body.append(_text(box.left - 8, box.map_y(axis.fraction(value)) + 4,
                          chart_geometry.format_tick(value), size=10, anchor="end"))
    if axis.low <= 0.0 <= axis.high:
        baseline = box.map_y(axis.fraction(0.0))
        body.append(f'<line x1="{box.left:.1f}" y1="{baseline:.1f}" '
                    f'x2="{box.right:.1f}" y2="{baseline:.1f}" '
                    f'stroke="{COLOUR_AXIS}" stroke-dasharray="3 3"/>')
    for bar in bars:
        if bar.colour == COLOUR_FAILED:
            middle = (bar.top + bar.bottom) / 2
            body.append(f'<line x1="{bar.left:.1f}" y1="{middle:.1f}" '
                        f'x2="{bar.right:.1f}" y2="{middle:.1f}" '
                        f'stroke="{COLOUR_FAILED}" stroke-width="2" '
                        f'stroke-dasharray="2 2"/>')
            continue
        body.append(_rect(bar.left, bar.top, bar.right, bar.bottom,
                          fill=bar.colour))
        body.append(_text((bar.left + bar.right) / 2, bar.top - 4, bar.label,
                          size=9, anchor="middle"))
    slot = (box.right - box.left) / len(folds)
    for index, fold in enumerate(folds):
        body.append(_text(box.left + slot * (index + 0.5), box.bottom + 16,
                          str(fold.fold_no), size=10, anchor="middle"))
    body.append(_text(box.left, height - 20, "淺色 = IS（訓練）、深色 = OOS（測試）",
                      size=10))
    return _frame(width, height, body)


def curves_svg(curve: Any, *, second: Any | None = None, title: str = "",
               width: int = 720, height: int = 300) -> str:
    box = chart_geometry.plot_box(width, height, "curves")
    series = [curve] + ([second] if second is not None else [])
    values = [value for item in series
              for value in (getattr(item, "left", ()) or ())
              if value is not None]
    if not values:
        return _empty(width, height, "（沒有資料）")
    axis = chart_geometry.value_axis(values, include_zero=True)
    segments = chart_geometry.curve_segments(series, box, axis)
    body = [_text(width / 2, 22, title or getattr(curve, "label", ""), size=13,
                  anchor="middle")]
    for value in chart_geometry.tick_labels(axis):
        body.append(_text(box.left - 8, box.map_y(axis.fraction(value)) + 4,
                          chart_geometry.format_tick(value), size=10, anchor="end"))
    for segment in segments:
        if len(segment.points) < 2:
            continue
        points = " ".join(f"{x:.1f},{y:.1f}" for x, y in segment.points)
        body.append(f'<polyline fill="none" stroke="{segment.colour}" '
                    f'stroke-width="1.6" points="{points}"/>')
    legend: list[tuple[str, str]] = []
    for segment in segments:
        if all(segment.colour != colour for colour, _label in legend):
            legend.append((segment.colour, segment.label))
    for index, (colour, label) in enumerate(legend):
        body.append(_text(box.left + index * 190, box.top - 10, label, size=10,
                          colour=colour))
    body.append(_text(box.left - 8, box.top + 4,
                      chart_geometry.format_tick(axis.high), size=10, anchor="end"))
    body.append(_text(box.left - 8, box.bottom,
                      chart_geometry.format_tick(axis.low), size=10, anchor="end"))
    return _frame(width, height, body)
