# -*- coding: utf-8 -*-
"""Chart data for the G5 research views.

Every function here takes records that were already loaded (experiment
results, validation folds, stored runs) and returns plain tuples that a Tk
canvas can draw.  Nothing touches the database, the engine or Tk, and no
value is ever filled in: a missing metric stays ``None`` so the caller can
draw a gap or a dash instead of a fake zero.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Mapping, Sequence

CHART_METRICS = ("cagr", "sharpe", "max_drawdown", "turnover")
ROLLING_WINDOWS = (20, 60)
ACTIVE_STATUSES = ("completed", "reused")

METRIC_LABELS = {
    "cagr": "CAGR",
    "sharpe": "Sharpe",
    "sortino": "Sortino",
    "max_drawdown": "最大回撤",
    "turnover": "換手率",
    "total_costs_base": "總成本",
    "exposure": "曝險",
    "cost_drag": "成本拖累",
    "volatility": "年化波動",
}

AXIS_LABELS = {
    "momentum_window": "動能窗口",
    "rebalance_frequency": "再平衡頻率",
    "rebalance_anchor": "再平衡錨點",
    "drift_threshold": "偏移閾值",
    "target_weights": "目標權重",
}

MISSING_TEXT = "—"


@dataclass(frozen=True)
class ScatterPoint:
    """One variant on a parameter axis."""

    variant_no: int
    x: float
    y: float | None
    status: str
    quality: str | None
    label: str


@dataclass(frozen=True)
class ScatterSeries:
    axis: str
    metric: str
    points: tuple[ScatterPoint, ...]
    failed_count: int
    missing_count: int
    skipped_count: int = 0


@dataclass(frozen=True)
class HeatmapCell:
    x: float
    y: float
    value: float | None
    status: str
    quality: str | None
    variants: tuple[int, ...]
    failed_count: int = 0
    missing_count: int = 0


@dataclass(frozen=True)
class HeatmapGrid:
    x_axis: str
    y_axis: str
    metric: str
    cells: tuple[HeatmapCell, ...]
    x_values: tuple[float, ...]
    y_values: tuple[float, ...]
    x_labels: tuple[str, ...] = ()
    y_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class FoldBar:
    fold_no: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    status: str
    selected_params: str
    is_value: float | None
    oos_value: float | None
    quality: str | None


@dataclass(frozen=True)
class TimelineSeries:
    folds: tuple[FoldBar, ...]
    metric: str


@dataclass(frozen=True)
class ComparisonCurve:
    label: str
    sessions: tuple[date, ...]
    left: tuple[float | None, ...]
    right: tuple[float | None, ...]
    unit: str


# -- small helpers -----------------------------------------------------------
def _finite(value: Any) -> float | None:
    """A finite float or ``None``; never raises on junk input."""
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _number_text(value: Any) -> str:
    number = _finite(value)
    if number is None:
        return MISSING_TEXT
    if abs(number) >= 1000:
        return f"{number:,.2f}"
    if float(number).is_integer():
        return str(int(number))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def _params_label(params: Mapping[str, Any] | None) -> str:
    if not params:
        return MISSING_TEXT
    parts = []
    for key in sorted(params):
        parts.append(f"{key}={_number_text(params[key])}"
                     if isinstance(params[key], (int, float, str))
                     else f"{key}={json.dumps(params[key], ensure_ascii=False, sort_keys=True)}")
    return ", ".join(parts)


def _quality(result: Any) -> str | None:
    value = getattr(result, "quality_grade", None)
    return str(value) if value else None


def _metric(result: Any, metric: str) -> float | None:
    metrics = getattr(result, "metrics", None) or {}
    try:
        return _finite(metrics.get(metric))
    except AttributeError:  # pragma: no cover - defensive
        return None


def _axis_key(params: Mapping[str, Any], axis: str) -> tuple[str, str]:
    """A stable sort key plus a human label for one axis value."""
    if axis not in params:
        return ("", MISSING_TEXT)
    value = params[axis]
    number = _finite(value)
    if number is not None and not isinstance(value, bool):
        return (f"{number:+.6f}", _number_text(value))
    label = (value if isinstance(value, str)
             else json.dumps(value, ensure_ascii=False, sort_keys=True))
    return (label, label)


def _axis_positions(results: Sequence[Any], axis: str) -> dict[str, float]:
    """Map axis label keys to an x coordinate (numbers stay numbers)."""
    keys = {}
    for result in results:
        key, label = _axis_key(getattr(result, "params", {}) or {}, axis)
        keys.setdefault(key, label)
    numeric = all(_finite(label) is not None for label in keys.values())
    if numeric and keys:
        return {key: float(_finite(keys[key])) for key in keys}
    ordered = sorted(keys, key=lambda key: (keys[key], key))
    return {key: float(index) for index, key in enumerate(ordered)}


def _axis_label_map(results: Sequence[Any], axis: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for result in results:
        key, label = _axis_key(getattr(result, "params", {}) or {}, axis)
        mapping.setdefault(key, label)
    return mapping


def _unique_axes(results: Sequence[Any]) -> tuple[str, ...]:
    axes: list[str] = []
    for result in results:
        for name in (getattr(result, "params", {}) or {}):
            if name not in axes:
                axes.append(str(name))
    return tuple(sorted(axes))


def _fold_bar(fold: Any, *, metric: str | None) -> FoldBar:
    is_metrics = getattr(fold, "is_metrics", None) or {}
    oos_metrics = getattr(fold, "oos_metrics", None) or {}
    quality = None
    coverage = getattr(fold, "coverage", None) or {}
    if isinstance(coverage, Mapping):
        quality = coverage.get("grade") or None
    return FoldBar(
        fold_no=int(fold.fold_no),
        train_start=fold.train_start,
        train_end=fold.train_end,
        test_start=fold.test_start,
        test_end=fold.test_end,
        status=str(fold.status),
        selected_params=_params_label(getattr(fold, "selected_params", None)),
        is_value=_finite(is_metrics.get(metric)) if metric else None,
        oos_value=_finite(oos_metrics.get(metric)) if metric else None,
        quality=str(quality) if quality else None,
    )


# -- experiment charts -------------------------------------------------------
def experiment_scatter(results: Sequence[Any], *, axis: str,
                       metric: str) -> ScatterSeries:
    """Every variant as one point; failed and metric-less variants stay visible."""
    items = list(results)
    if not items:
        return ScatterSeries(axis=axis, metric=metric, points=(), failed_count=0,
                             missing_count=0, skipped_count=0)
    positions = _axis_positions(items, axis)
    points: list[ScatterPoint] = []
    failed = 0
    missing = 0
    skipped = 0
    for result in items:
        key, _label = _axis_key(getattr(result, "params", {}) or {}, axis)
        status = str(getattr(result, "status", "") or "")
        value = _metric(result, metric) if status in ACTIVE_STATUSES else None
        if status == "failed":
            failed += 1
        elif status in ACTIVE_STATUSES and value is None:
            missing += 1
        elif status not in ACTIVE_STATUSES:
            skipped += 1
        points.append(ScatterPoint(
            variant_no=int(result.variant_no),
            x=positions.get(key, 0.0),
            y=value,
            status=status,
            quality=_quality(result),
            label=_params_label(getattr(result, "params", None)),
        ))
    points.sort(key=lambda point: (point.x, point.variant_no))
    return ScatterSeries(axis=axis, metric=metric, points=tuple(points),
                         failed_count=failed, missing_count=missing,
                         skipped_count=skipped)


def experiment_heatmap(results: Sequence[Any], *, x_axis: str, y_axis: str,
                       metric: str) -> HeatmapGrid:
    """A two-axis grid; refuses to flatten a space with more than two axes."""
    items = list(results)
    if x_axis == y_axis:
        raise ValueError("heatmap 需要兩個不同的參數軸")
    axes = _unique_axes(items)
    for name in (x_axis, y_axis):
        if name not in axes:
            raise ValueError(f"參數空間沒有軸 {name}")
    if len(axes) > 2:
        raise ValueError("heatmap 只支援兩個參數軸")
    if not items:
        return HeatmapGrid(x_axis=x_axis, y_axis=y_axis, metric=metric, cells=(),
                           x_values=(), y_values=())

    x_positions = _axis_positions(items, x_axis)
    y_positions = _axis_positions(items, y_axis)
    buckets: dict[tuple[float, float], list[Any]] = {}
    for result in items:
        params = getattr(result, "params", {}) or {}
        x = x_positions[_axis_key(params, x_axis)[0]]
        y = y_positions[_axis_key(params, y_axis)[0]]
        buckets.setdefault((x, y), []).append(result)

    cells: list[HeatmapCell] = []
    for (x, y) in sorted(buckets):
        group = buckets[(x, y)]
        values = [_metric(item, metric) for item in group
                  if str(getattr(item, "status", "")) in ACTIVE_STATUSES]
        values = [value for value in values if value is not None]
        statuses = [str(getattr(item, "status", "")) for item in group]
        if "completed" in statuses:
            status = "completed"
        elif "reused" in statuses:
            status = "reused"
        elif "failed" in statuses:
            status = "failed"
        else:
            status = statuses[0] if statuses else "skipped"
        quality = next((_quality(item) for item in group if _quality(item)), None)
        failed_count = sum(1 for item in statuses if item == "failed")
        missing_count = sum(
            1 for item in group
            if str(getattr(item, "status", "")) in ACTIVE_STATUSES
            and _metric(item, metric) is None)
        cells.append(HeatmapCell(
            x=x, y=y,
            value=(sum(values) / len(values)) if values else None,
            status=status,
            quality=quality,
            variants=tuple(int(item.variant_no) for item in group),
            failed_count=failed_count,
            missing_count=missing_count,
        ))
    x_ordered = tuple(sorted({cell.x for cell in cells}))
    y_ordered = tuple(sorted({cell.y for cell in cells}))
    x_labels = _axis_label_map(items, x_axis)
    y_labels = _axis_label_map(items, y_axis)
    x_key = {position: key for key, position in x_positions.items()}
    y_key = {position: key for key, position in y_positions.items()}
    return HeatmapGrid(x_axis=x_axis, y_axis=y_axis, metric=metric,
                       cells=tuple(cells), x_values=x_ordered,
                       y_values=y_ordered,
                       x_labels=tuple(x_labels.get(x_key.get(value, ""),
                                                   _number_text(value))
                                      for value in x_ordered),
                       y_labels=tuple(y_labels.get(y_key.get(value, ""),
                                                   _number_text(value))
                                      for value in y_ordered))


# -- walk-forward charts -----------------------------------------------------
def fold_timeline(folds: Sequence[Any]) -> TimelineSeries:
    """Train/test spans per fold; a fold whose dates overlap raises."""
    bars: list[FoldBar] = []
    for fold in sorted(folds, key=lambda item: int(item.fold_no)):
        bar = _fold_bar(fold, metric=None)
        if bar.train_end >= bar.test_start:
            raise ValueError(f"fold {bar.fold_no} 的訓練窗重疊測試窗")
        bars.append(bar)
    return TimelineSeries(folds=tuple(bars), metric="")


def fold_is_oos(folds: Sequence[Any], *, metric: str = "sharpe") -> TimelineSeries:
    """In-sample and out-of-sample value per fold (``None`` when unavailable)."""
    bars = tuple(_fold_bar(fold, metric=metric)
                 for fold in sorted(folds, key=lambda item: int(item.fold_no)))
    return TimelineSeries(folds=bars, metric=metric)


# -- run comparison ----------------------------------------------------------
def _totals_by_session(run: Any) -> dict[date, float]:
    totals: dict[date, float] = {}
    for point in getattr(run, "equity_curve", ()) or ():
        totals[point.session] = float(point.total_base)
    return totals


def _drawdowns(totals: Mapping[date, float]) -> dict[date, float]:
    result: dict[date, float] = {}
    peak = 0.0
    for session in sorted(totals):
        value = totals[session]
        peak = max(peak, value)
        result[session] = (value / peak - 1.0) if peak > 0 else 0.0
    return result


def comparison_curves(left_run: Any, right_run: Any) -> tuple[ComparisonCurve, ...]:
    """Equity (rebased to 100) and drawdown curves on the common sessions."""
    left_currency = getattr(left_run, "base_currency", None)
    right_currency = getattr(right_run, "base_currency", None)
    if left_currency != right_currency:
        raise ValueError("不支援跨幣種比較（D-G11）")
    left_totals = _totals_by_session(left_run)
    right_totals = _totals_by_session(right_run)
    sessions = tuple(sorted(set(left_totals) & set(right_totals)))
    if not sessions:
        raise ValueError("兩個 run 沒有共同交易日")

    left_base = left_totals[sessions[0]]
    right_base = right_totals[sessions[0]]
    if left_base <= 0 or right_base <= 0:
        raise ValueError("起始權益不是正數，無法正規化")
    left_index = tuple(left_totals[session] / left_base * 100.0 for session in sessions)
    right_index = tuple(right_totals[session] / right_base * 100.0 for session in sessions)

    left_dd = _drawdowns(left_totals)
    right_dd = _drawdowns(right_totals)
    return (
        ComparisonCurve(label="權益（起始 = 100）", sessions=sessions,
                        left=left_index, right=right_index, unit="index"),
        ComparisonCurve(label="回撤", sessions=sessions,
                        left=tuple(left_dd[session] for session in sessions),
                        right=tuple(right_dd[session] for session in sessions),
                        unit="ratio"),
    )


def rolling_curve(run: Any, *, window: int, metric: str) -> ComparisonCurve:
    """Trailing-window statistics from the stored equity curve only."""
    if window not in ROLLING_WINDOWS:
        raise ValueError("滾動窗口只支援 20 或 60 個交易日")
    points = sorted(getattr(run, "equity_curve", ()) or (),
                    key=lambda point: point.session)
    empty = ComparisonCurve(label=f"滾動 {window} 日{_metric_label(metric)}",
                            sessions=(), left=(), right=(), unit="ratio")
    if len(points) < window + 1:
        return empty
    totals = [float(point.total_base) for point in points]
    risk_free = _risk_free_rate(run)
    daily_rf = (1.0 + risk_free) ** (1.0 / 252.0) - 1.0
    sessions: list[date] = []
    values: list[float | None] = []
    for index in range(window, len(points)):
        window_totals = totals[index - window:index + 1]
        returns = [window_totals[i] / window_totals[i - 1] - 1.0
                   for i in range(1, len(window_totals))
                   if window_totals[i - 1] > 0]
        sessions.append(points[index].session)
        values.append(_window_statistic(returns, metric, daily_rf))
    return ComparisonCurve(label=f"滾動 {window} 日{_metric_label(metric)}",
                           sessions=tuple(sessions), left=tuple(values),
                           right=(), unit="ratio")


def _risk_free_rate(run: Any) -> float:
    raw = getattr(run, "spec_json", None)
    if raw:
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            payload = {}
        runtime = payload.get("runtime") if isinstance(payload, Mapping) else None
        if isinstance(runtime, Mapping):
            number = _finite(runtime.get("risk_free_rate"))
            if number is not None:
                return number
    return 0.02


def _window_statistic(returns: Sequence[float], metric: str,
                      daily_rf: float) -> float | None:
    if not returns:
        return None
    if metric == "total_return":
        total = 1.0
        for value in returns:
            total *= 1.0 + value
        return total - 1.0
    if metric == "volatility":
        return statistics.pstdev(returns) * math.sqrt(252.0)
    if metric == "max_drawdown":
        peak = 0.0
        total = 1.0
        worst = 0.0
        for value in returns:
            total *= 1.0 + value
            peak = max(peak, total)
            worst = min(worst, total / peak - 1.0)
        return worst
    if metric == "sharpe":
        excess = [value - daily_rf for value in returns]
        if len(excess) < 2:
            return None
        deviation = statistics.stdev(excess)
        if deviation <= 0:
            return None
        return statistics.mean(excess) / deviation * math.sqrt(252.0)
    raise ValueError(f"不支援的滾動指標: {metric}")


def _metric_label(metric: str) -> str:
    return METRIC_LABELS.get(metric, metric)


def format_value(value: Any) -> str:
    """Public helper for tables that want the same formatting as charts."""
    return _number_text(value)


__all__ = [
    "ACTIVE_STATUSES",
    "AXIS_LABELS",
    "CHART_METRICS",
    "METRIC_LABELS",
    "MISSING_TEXT",
    "ROLLING_WINDOWS",
    "ComparisonCurve",
    "FoldBar",
    "HeatmapCell",
    "HeatmapGrid",
    "ScatterPoint",
    "ScatterSeries",
    "TimelineSeries",
    "comparison_curves",
    "experiment_heatmap",
    "experiment_scatter",
    "fold_is_oos",
    "fold_timeline",
    "format_value",
    "rolling_curve",
]
