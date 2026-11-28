# -*- coding: utf-8 -*-
"""Deterministic SVG charts for research bundles (G6-1).

Pure string builders: no Tk, no database, no timestamps.  Markers follow the G5
canvas: filled dot = completed, 「×」 = failed, hollow circle = missing, and a
hatched 「—」 cell for grid gaps.
"""
from __future__ import annotations

from html import escape
from typing import Any, Iterable, Sequence

from fa.reporting.research_charts import (
    ComparisonCurve,
    FoldBar,
    HeatmapGrid,
    ScatterSeries,
    TimelineSeries,
    format_value,
)

__all__ = ["scatter_svg", "heatmap_svg", "timeline_svg", "is_oos_svg", "curves_svg"]

_FILL = "#2a6fbb"
_FILL_REUSED = "#7fa8cf"
_FAILED = "#c0392b"
_SKIPPED = "#9e9e9e"
_TRAIN = "#b9cfe4"
_GRID = "#d8dde5"
_TEXT = "#333333"


def _number(value: Any) -> str:
    return format_value(value)


def _text(x: float, y: float, value: Any, *, size: int = 11, anchor: str = "start",
          colour: str = _TEXT) -> str:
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


def _bounds(values: Iterable[float]) -> tuple[float, float]:
    values = [float(value) for value in values]
    if not values:
        return 0.0, 1.0
    low, high = min(values), max(values)
    if low == high:
        return low - 1.0, high + 1.0
    pad = (high - low) * 0.08
    return low - pad, high + pad


def scatter_svg(series: ScatterSeries, *, title: str, x_label: str, y_label: str,
                width: int = 720, height: int = 360) -> str:
    left, right = 70.0, width - 24.0
    top, bottom = 44.0, height - 52.0
    xs = [point.x for point in series.points]
    ys = [point.y for point in series.points if point.y is not None]
    x_low, x_high = _bounds(xs)
    y_low, y_high = _bounds(ys)
    body = [_text(width / 2, 22, title, size=14, anchor="middle"),
            f'<rect x="{left}" y="{top}" width="{right - left:.1f}" '
            f'height="{bottom - top:.1f}" fill="none" stroke="{_GRID}"/>',
            _text((left + right) / 2, height - 26, x_label, anchor="middle"),
            _text(16, (top + bottom) / 2, y_label, anchor="middle"),
            _text(left - 8, bottom + 16, _number(x_low), anchor="end"),
            _text(right, bottom + 16, _number(x_high), anchor="end"),
            _text(left - 8, top + 4, _number(y_high), anchor="end"),
            _text(left - 8, bottom, _number(y_low), anchor="end")]
    for point in series.points:
        px = left + (right - left) * ((float(point.x) - x_low) / (x_high - x_low))
        if point.y is None:
            py = bottom
            if point.status == "failed":
                body.append(f'<g><line x1="{px - 4:.1f}" y1="{py - 4:.1f}" '
                            f'x2="{px + 4:.1f}" y2="{py + 4:.1f}" stroke="{_FAILED}" '
                            f'stroke-width="2"/>'
                            f'<line x1="{px - 4:.1f}" y1="{py + 4:.1f}" '
                            f'x2="{px + 4:.1f}" y2="{py - 4:.1f}" stroke="{_FAILED}" '
                            f'stroke-width="2"/></g>')
            else:
                body.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="5" fill="none" '
                            f'stroke="{_SKIPPED}" stroke-width="1.5"/>')
            continue
        py = bottom - (bottom - top) * ((float(point.y) - y_low) / (y_high - y_low))
        colour = _FAILED if point.status == "failed" else (
            _FILL_REUSED if point.status == "reused" else _FILL)
        body.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.5" fill="{colour}">'
                    f'<title>{escape(f"#{point.variant_no} {point.label}")}</title>'
                    f'</circle>')
    body.append(_text(left, bottom + 34,
                      f"失敗 {series.failed_count}／缺值 {series.missing_count}",
                      size=10))
    return _frame(width, height, body)


def _heat_colour(value: float, low: float, high: float) -> str:
    if high == low:
        return "#c9d8e8"
    ratio = (float(value) - low) / (high - low)
    ratio = min(max(ratio, 0.0), 1.0)
    start, end = (241, 245, 250), (42, 111, 187)
    channels = [int(start[i] + (end[i] - start[i]) * ratio) for i in range(3)]
    return "#%02x%02x%02x" % tuple(channels)


def heatmap_svg(grid: HeatmapGrid, *, title: str, width: int = 720, height: int = 360) -> str:
    left, right = 90.0, width - 24.0
    top, bottom = 52.0, height - 68.0
    columns, rows = len(grid.x_values), len(grid.y_values)
    if not columns or not rows:
        return _frame(width, height, [_text(width / 2, height / 2,
                                            "（沒有可繪製的資料）", anchor="middle")])
    cell_w = (right - left) / columns
    cell_h = (bottom - top) / rows
    values = [cell.value for cell in grid.cells if cell.value is not None]
    low, high = (min(values), max(values)) if values else (0.0, 1.0)
    x_labels = grid.x_labels or tuple(str(value) for value in grid.x_values)
    y_labels = grid.y_labels or tuple(str(value) for value in grid.y_values)
    body = [_text(width / 2, 24, title, size=14, anchor="middle"),
            _text(width / 2, 40, f"{grid.y_axis} × {grid.x_axis}：{grid.metric}",
                  size=10, anchor="middle")]
    for column, label in enumerate(x_labels):
        body.append(_text(left + (column + 0.5) * cell_w, top - 8, label,
                          size=10, anchor="middle"))
    for row, label in enumerate(y_labels):
        body.append(_text(left - 8, top + (row + 0.5) * cell_h, label,
                          size=10, anchor="end"))
    index = {(cell.x, cell.y): cell for cell in grid.cells}
    for row, y_value in enumerate(grid.y_values):
        for column, x_value in enumerate(grid.x_values):
            cell = index.get((x_value, y_value))
            x0 = left + column * cell_w
            y0 = top + row * cell_h
            if cell is None or cell.value is None:
                body.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{cell_w:.1f}" '
                            f'height="{cell_h:.1f}" fill="#f2f2f2" stroke="{_GRID}"/>')
                body.append(f'<line x1="{x0:.1f}" y1="{y0:.1f}" '
                            f'x2="{x0 + cell_w:.1f}" y2="{y0 + cell_h:.1f}" '
                            f'stroke="{_GRID}"/>')
                body.append(_text(x0 + cell_w / 2, y0 + cell_h / 2 + 4, "—",
                                  size=11, anchor="middle", colour=_SKIPPED))
                continue
            body.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{cell_w:.1f}" '
                        f'height="{cell_h:.1f}" fill="{_heat_colour(cell.value, low, high)}" '
                        f'stroke="#ffffff"/>')
            body.append(_text(x0 + cell_w / 2, y0 + cell_h / 2 + 4,
                              _number(cell.value), size=11, anchor="middle"))
            if cell.failed_count:
                body.append(f'<circle cx="{x0 + cell_w - 9:.1f}" cy="{y0 + 9:.1f}" '
                            f'r="3.5" fill="{_FAILED}"/>')
                body.append(_text(x0 + cell_w / 2, y0 + cell_h / 2 + 18,
                                  f"{cell.failed_count} 失敗", size=9, anchor="middle",
                                  colour=_FAILED))
            if cell.missing_count:
                body.append(_text(x0 + cell_w / 2, y0 + cell_h / 2 + 18,
                                  f"{cell.missing_count} 缺值", size=9, anchor="middle",
                                  colour=_SKIPPED))
    body.append(_text(right, height - 44,
                      f"圖例：最小 {_number(low)}／最大 {_number(high)}／斜線 = 無資料／"
                      f"紅點 = 該格含失敗變體", size=10, anchor="end"))
    return _frame(width, height, body)


def _fold_rows(folds: Sequence[FoldBar], left: float, right: float, top: float,
               row_h: float, start, end) -> list[str]:
    span = max((end - start).days, 1)
    body: list[str] = []
    for row, fold in enumerate(folds):
        y = top + row * row_h
        train_start = left + (right - left) * ((fold.train_start - start).days / span)
        train_end = left + (right - left) * ((fold.train_end - start).days / span)
        test_start = left + (right - left) * ((fold.test_start - start).days / span)
        test_end = left + (right - left) * ((fold.test_end - start).days / span)
        body.append(_text(left - 8, y + row_h / 2 + 4, f"F{fold.fold_no}",
                          size=10, anchor="end"))
        body.append(f'<rect x="{train_start:.1f}" y="{y + 3:.1f}" '
                    f'width="{max(train_end - train_start, 1):.1f}" '
                    f'height="{row_h - 8:.1f}" fill="{_TRAIN}"/>')
        body.append(f'<rect x="{test_start:.1f}" y="{y + 3:.1f}" '
                    f'width="{max(test_end - test_start, 1):.1f}" '
                    f'height="{row_h - 8:.1f}" fill="{_FILL}"/>')
        if fold.status == "failed":
            body.append(f'<rect x="{left}" y="{y:.1f}" width="{right - left:.1f}" '
                        f'height="{row_h:.1f}" fill="none" stroke="{_FAILED}"/>')
    return body


def timeline_svg(series: TimelineSeries, *, width: int = 720, height: int = 260) -> str:
    folds = list(series.folds)
    if not folds:
        return _frame(width, height, [_text(width / 2, height / 2,
                                            "（沒有 fold）", anchor="middle")])
    left, right = 60.0, width - 24.0
    top = 44.0
    row_h = min(28.0, (height - top - 44.0) / max(len(folds), 1))
    start = min(fold.train_start for fold in folds)
    end = max(fold.test_end for fold in folds)
    body = [_text(width / 2, 22, "Fold 時間軸（深藍 = 測試窗、淺藍 = 訓練窗）",
                  size=13, anchor="middle")]
    body.extend(_fold_rows(folds, left, right, top, row_h, start, end))
    body.append(_text(left, height - 24, str(start), size=10))
    body.append(_text(right, height - 24, str(end), size=10, anchor="end"))
    return _frame(width, height, body)


def is_oos_svg(folds: Sequence[FoldBar], metric: str, *, width: int = 720,
               height: int = 320) -> str:
    folds = list(folds)
    if not folds:
        return _frame(width, height, [_text(width / 2, height / 2,
                                            "（沒有 fold）", anchor="middle")])
    left, right = 70.0, width - 24.0
    top, bottom = 44.0, height - 52.0
    values = [value for fold in folds for value in (fold.is_value, fold.oos_value)
              if value is not None]
    low, high = _bounds(values)
    zero = bottom - (bottom - top) * ((0.0 - low) / (high - low)) if low < 0 < high else bottom
    band = (right - left) / len(folds)
    bar = band * 0.32
    body = [_text(width / 2, 22, f"IS / OOS {metric}", size=13, anchor="middle"),
            f'<line x1="{left}" y1="{bottom:.1f}" x2="{right}" y2="{bottom:.1f}" '
            f'stroke="{_GRID}"/>']
    if low < 0 < high:
        body.append(f'<line x1="{left}" y1="{zero:.1f}" x2="{right}" y2="{zero:.1f}" '
                    f'stroke="{_TEXT}" stroke-dasharray="3 3"/>')
    for row, fold in enumerate(folds):
        centre = left + band * (row + 0.5)
        for offset, value, colour in ((-bar / 2, fold.is_value, _TRAIN),
                                       (bar / 2, fold.oos_value, _FILL)):
            if value is None:
                continue
            y = bottom - (bottom - top) * ((float(value) - low) / (high - low))
            body.append(f'<rect x="{centre + offset - bar / 2:.1f}" '
                        f'y="{min(y, bottom):.1f}" width="{bar:.1f}" '
                        f'height="{abs(bottom - y):.2f}" fill="{colour}"/>')
            body.append(_text(centre + offset, min(y, bottom) - 4, _number(value),
                              size=9, anchor="middle"))
        body.append(_text(centre, bottom + 16, str(fold.fold_no), size=10,
                          anchor="middle"))
    body.append(_text(left, height - 20, f"淺色 = IS（訓練）、深色 = OOS（測試）",
                      size=10))
    return _frame(width, height, body)


def curves_svg(curve: ComparisonCurve, *, second: ComparisonCurve | None = None,
               title: str = "", width: int = 720, height: int = 300) -> str:
    left, right = 70.0, width - 24.0
    top, bottom = 44.0, height - 48.0
    series = [curve] + ([second] if second is not None else [])
    values = [value for item in series for value in item.left if value is not None]
    if not values:
        return _frame(width, height, [_text(width / 2, height / 2, "（沒有資料）",
                                            anchor="middle")])
    low, high = _bounds(values)
    body = [_text(width / 2, 22, title or curve.label, size=13, anchor="middle")]
    for index, item in enumerate(series):
        colour = _FILL if index == 0 else _FAILED
        segments: list[list[str]] = []
        current: list[str] = []
        for position, value in enumerate(item.left):
            if value is None:
                segments.append(current)
                current = []
                continue
            x = left + (right - left) * (position / max(len(item.left) - 1, 1))
            y = bottom - (bottom - top) * ((float(value) - low) / (high - low))
            current.append(f"{x:.1f},{y:.1f}")
        segments.append(current)
        for segment in segments:
            if len(segment) > 1:
                body.append(f'<polyline fill="none" stroke="{colour}" stroke-width="1.6" '
                            f'points="{" ".join(segment)}"/>')
        body.append(_text(left + index * 190, top - 10, item.label, size=10,
                          colour=colour))
    body.append(_text(left - 8, top + 4, _number(high), size=10, anchor="end"))
    body.append(_text(left - 8, bottom, _number(low), size=10, anchor="end"))
    return _frame(width, height, body)
