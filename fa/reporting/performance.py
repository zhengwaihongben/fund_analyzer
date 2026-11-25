# -*- coding: utf-8 -*-
"""Performance analysis of a persisted backtest (F5).

The input is a finished ``BacktestRun``: nothing here re-reads a price, opens
the database, re-runs the engine or recomputes the stored metrics.  CAGR,
volatility, Sharpe, Sortino, drawdown and the cost figures are *presented*
from ``run.metrics`` (they were computed by ``fa.backtesting.metrics`` with the
same definitions); the new numbers — total return, benchmark comparison,
exposure, drawdown episodes and rolling windows — are derived from the stored
equity curve only.

Every quantity that cannot be computed is ``None`` (and renders as ``—``),
never a fake zero: a run without a benchmark has no beta, and a curve with one
point has no total return.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date
from typing import Sequence

#: Trading days per year for annualised statistics (same constant as metrics).
TRADING_DAYS = 252
#: Rolling windows, in sessions.
ROLLING_WINDOWS = (20, 60)
#: Drawdown episodes kept in the report.
DRAWDOWN_LIMIT = 5
#: Exposure at or above this counts as fully invested, at or below as empty.
FULL_EXPOSURE = 0.999
EMPTY_EXPOSURE = 0.001
#: Default annual risk-free rate when the run's spec does not record one.
DEFAULT_RISK_FREE_RATE = 0.02


@dataclass(frozen=True)
class PerformanceSummary:
    """The headline numbers: capital, returns and the stored metrics."""

    initial_capital: float | None
    final_value: float | None
    net_profit: float | None
    total_return: float | None
    benchmark_return: float | None
    excess_return: float | None
    sessions: int
    cagr: float | None
    annualised_vol: float | None
    sharpe: float | None
    sortino: float | None
    max_drawdown: float | None
    calmar: float | None
    turnover: float | None
    hit_rate: float | None
    exposure: float | None
    cost_drag: float | None
    total_costs_base: float


@dataclass(frozen=True)
class BenchmarkComparison:
    """Strategy versus benchmark, over the days where both have a return.

    ``available`` is False when there is no usable benchmark.  ``requested``
    separates the two reasons a caller may care about: the strategy simply
    named no benchmark, or it named one and the stored data was missing or too
    short.  In the latter case ``reason`` carries the engine's own anomaly text
    (``benchmark-unavailable: …``) so the surface can quote it instead of
    saying "not provided".
    """

    available: bool
    aligned_sessions: int
    benchmark_total_return: float | None
    excess_return: float | None
    beta: float | None
    correlation: float | None
    tracking_error: float | None
    information_ratio: float | None
    up_capture: float | None
    down_capture: float | None
    requested: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class ExposureSummary:
    """How much of the book was in the market, session by session."""

    average: float | None
    minimum: float | None
    maximum: float | None
    average_cash: float | None
    fully_invested_sessions: int
    empty_sessions: int


@dataclass(frozen=True)
class DrawdownEpisode:
    """One peak → trough → (eventual) recovery episode."""

    peak_session: date
    trough_session: date
    recovery_session: date | None
    depth: float
    sessions_to_trough: int
    sessions_to_recover: int | None


@dataclass(frozen=True)
class RollingPoint:
    """One trailing window ending at ``session``."""

    session: date
    window: int
    total_return: float | None
    annualised_vol: float | None
    sharpe: float | None
    max_drawdown: float | None


@dataclass(frozen=True)
class PerformanceReport:
    """Everything the report and the GUI show for one stored run."""

    summary: PerformanceSummary
    benchmark: BenchmarkComparison
    exposure: ExposureSummary
    drawdowns: tuple[DrawdownEpisode, ...]
    rolling: tuple[RollingPoint, ...]


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _stdev(values: Sequence[float], *, ddof: int = 1) -> float | None:
    if len(values) - ddof <= 0:
        return None
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - ddof)
    return math.sqrt(variance)


def _covariance(left: Sequence[float], right: Sequence[float]) -> float | None:
    if len(left) != len(right) or len(left) < 2:
        return None
    mean_left = sum(left) / len(left)
    mean_right = sum(right) / len(right)
    total = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right))
    return total / (len(left) - 1)


def _max_drawdown(totals: Sequence[float]) -> float | None:
    peak = -math.inf
    worst = 0.0
    for total in totals:
        if total <= 0.0:
            continue
        peak = max(peak, total)
        worst = min(worst, total / peak - 1.0)
    return worst if math.isfinite(peak) else None


def _daily_risk_free(annual: float) -> float:
    if annual <= -1.0:
        return 0.0
    return (1.0 + annual) ** (1.0 / TRADING_DAYS) - 1.0


def _spec_initial_capital(run) -> float | None:
    try:
        payload = json.loads(run.spec_json or "{}")
    except (TypeError, ValueError):
        return None
    value = payload.get("initial_capital") if isinstance(payload, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _spec_risk_free_rate(run) -> float:
    try:
        payload = json.loads(run.spec_json or "{}")
    except (TypeError, ValueError):
        return DEFAULT_RISK_FREE_RATE
    runtime = payload.get("runtime") if isinstance(payload, dict) else None
    value = runtime.get("risk_free_rate") if isinstance(runtime, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_RISK_FREE_RATE
    value = float(value)
    return value if math.isfinite(value) else DEFAULT_RISK_FREE_RATE


def _returns(totals: Sequence[float]) -> list[float | None]:
    """Simple returns; ``None`` where the previous value is not positive."""
    out: list[float | None] = []
    for previous, current in zip(totals, totals[1:]):
        if previous <= 0.0:
            out.append(None)
            continue
        out.append(current / previous - 1.0)
    return out


def _spec_benchmark(run) -> str:
    """The benchmark ticker the strategy declared, or ``""`` for none."""
    try:
        payload = json.loads(run.spec_json or "{}")
    except (TypeError, ValueError):
        return ""
    value = payload.get("benchmark") if isinstance(payload, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _benchmark_unavailable_reason(run) -> str | None:
    """The engine's own ``benchmark-unavailable: …`` anomaly, without prefix."""
    for entry in getattr(run, "anomalies", ()) or ():
        if isinstance(entry, str) and entry.startswith("benchmark-unavailable:"):
            return entry.split(":", 1)[1].strip() or None
    return None


def _benchmark_comparison(run, curve, total_return: float | None) -> BenchmarkComparison:
    requested = bool(_spec_benchmark(run))
    reason = _benchmark_unavailable_reason(run) if requested else None
    strategy: list[float] = []
    benchmark: list[float] = []
    for index in range(1, len(curve)):
        previous_total = curve[index - 1].total_base
        current_total = curve[index].total_base
        previous_level = curve[index - 1].benchmark_base
        current_level = curve[index].benchmark_base
        if previous_total <= 0.0 or current_total < 0.0:
            continue
        if previous_level is None or current_level is None:
            continue
        if previous_level <= 0.0:
            continue
        strategy.append(current_total / previous_total - 1.0)
        benchmark.append(current_level / previous_level - 1.0)

    levels = [point.benchmark_base for point in curve if point.benchmark_base is not None]
    benchmark_total: float | None = None
    if len(levels) >= 2 and levels[0] > 0.0:
        benchmark_total = levels[-1] / levels[0] - 1.0

    if len(strategy) < 2:
        return BenchmarkComparison(
            available=False,
            aligned_sessions=len(strategy),
            benchmark_total_return=benchmark_total,
            excess_return=None,
            beta=None,
            correlation=None,
            tracking_error=None,
            information_ratio=None,
            up_capture=None,
            down_capture=None,
            requested=requested,
            reason=reason,
        )

    covariance = _covariance(strategy, benchmark)
    bench_variance = _stdev(benchmark) ** 2 if _stdev(benchmark) is not None else None
    beta = None
    if covariance is not None and bench_variance is not None and bench_variance > 0.0:
        beta = covariance / bench_variance

    correlation = None
    strategy_std = _stdev(strategy)
    benchmark_std = _stdev(benchmark)
    if (covariance is not None and strategy_std and benchmark_std
            and strategy_std > 0.0 and benchmark_std > 0.0):
        correlation = covariance / (strategy_std * benchmark_std)

    differences = [left - right for left, right in zip(strategy, benchmark)]
    difference_std = _stdev(differences)
    tracking_error = (difference_std * math.sqrt(TRADING_DAYS)
                      if difference_std is not None else None)
    information_ratio = None
    difference_mean = _mean(differences)
    if difference_mean is not None and difference_std is not None and difference_std > 0.0:
        information_ratio = difference_mean / difference_std * math.sqrt(TRADING_DAYS)

    def capture(positive: bool) -> float | None:
        picked = [(s, b) for s, b in zip(strategy, benchmark)
                  if (b > 0.0 if positive else b < 0.0)]
        if not picked:
            return None
        strategy_mean = _mean([pair[0] for pair in picked])
        benchmark_mean = _mean([pair[1] for pair in picked])
        if strategy_mean is None or benchmark_mean is None or benchmark_mean == 0.0:
            return None
        return strategy_mean / benchmark_mean

    excess = None
    if total_return is not None and benchmark_total is not None:
        excess = total_return - benchmark_total

    return BenchmarkComparison(
        available=True,
        aligned_sessions=len(strategy),
        benchmark_total_return=benchmark_total,
        excess_return=excess,
        beta=beta,
        correlation=correlation,
        tracking_error=tracking_error,
        information_ratio=information_ratio,
        up_capture=capture(True),
        down_capture=capture(False),
        requested=requested,
    )


def _exposure(curve) -> ExposureSummary:
    values = [point.exposure for point in curve]
    if not values:
        return ExposureSummary(None, None, None, None, 0, 0)
    average = _mean(values)
    return ExposureSummary(
        average=average,
        minimum=min(values),
        maximum=max(values),
        average_cash=None if average is None else 1.0 - average,
        fully_invested_sessions=sum(1 for value in values if value >= FULL_EXPOSURE),
        empty_sessions=sum(1 for value in values if value <= EMPTY_EXPOSURE),
    )


def _drawdowns(curve) -> tuple[DrawdownEpisode, ...]:
    episodes: list[DrawdownEpisode] = []
    peak_value = -math.inf
    peak_index = 0
    trough_value = math.inf
    trough_index = 0
    start_index: int | None = None

    def close(recovery_index: int | None) -> None:
        if start_index is None or trough_index <= start_index:
            return
        episodes.append(DrawdownEpisode(
            peak_session=curve[start_index].session,
            trough_session=curve[trough_index].session,
            recovery_session=(None if recovery_index is None
                              else curve[recovery_index].session),
            depth=trough_value / peak_value - 1.0,
            sessions_to_trough=trough_index - start_index,
            sessions_to_recover=(None if recovery_index is None
                                 else recovery_index - trough_index),
        ))

    for index, point in enumerate(curve):
        total = point.total_base
        if start_index is None:
            if total > peak_value:
                peak_value = total
                peak_index = index
            elif total < peak_value:
                start_index = peak_index
                trough_value = total
                trough_index = index
            continue
        if total < trough_value:
            trough_value = total
            trough_index = index
        if total >= peak_value:
            close(index)
            start_index = None
            peak_value = total
            peak_index = index
            trough_value = math.inf
    if start_index is not None:
        close(None)

    episodes.sort(key=lambda item: item.depth)
    return tuple(episodes[:DRAWDOWN_LIMIT])


def _rolling(curve, window: int, daily_risk_free: float) -> list[RollingPoint]:
    if len(curve) < window + 1:
        return []
    totals = [point.total_base for point in curve]
    points: list[RollingPoint] = []
    for index in range(window, len(curve)):
        start = index - window
        base = totals[start]
        total_return = (totals[index] / base - 1.0) if base > 0.0 else None
        window_totals = totals[start:index + 1]
        returns = [value for value in _returns(window_totals) if value is not None]
        vol = _stdev(returns)
        annualised_vol = vol * math.sqrt(TRADING_DAYS) if vol is not None else None
        sharpe = None
        if returns:
            excess = [value - daily_risk_free for value in returns]
            mean_excess = _mean(excess)
            std_excess = _stdev(excess)
            if mean_excess is not None and std_excess is not None and std_excess > 0.0:
                sharpe = mean_excess / std_excess * math.sqrt(TRADING_DAYS)
        points.append(RollingPoint(
            session=curve[index].session,
            window=window,
            total_return=total_return,
            annualised_vol=annualised_vol,
            sharpe=sharpe,
            max_drawdown=_max_drawdown(window_totals),
        ))
    return points


def analyze_performance(run) -> PerformanceReport:
    """Derive the performance view of one persisted run.

    The function is pure: it reads ``run.equity_curve``, ``run.metrics`` and
    ``run.spec_json`` and never touches a repository, the engine or a price.
    """
    curve = list(run.equity_curve)
    metrics = run.metrics
    sessions = len(curve)

    initial_capital = _spec_initial_capital(run)
    final_value = curve[-1].total_base if curve else None
    net_profit = None
    if final_value is not None and initial_capital is not None:
        net_profit = final_value - initial_capital

    total_return = None
    if len(curve) >= 2 and curve[0].total_base > 0.0:
        total_return = curve[-1].total_base / curve[0].total_base - 1.0

    benchmark = _benchmark_comparison(run, curve, total_return)
    summary = PerformanceSummary(
        initial_capital=initial_capital,
        final_value=final_value,
        net_profit=net_profit,
        total_return=total_return,
        benchmark_return=benchmark.benchmark_total_return,
        excess_return=benchmark.excess_return,
        sessions=sessions,
        cagr=metrics.cagr,
        annualised_vol=metrics.annualised_vol,
        sharpe=metrics.sharpe,
        sortino=metrics.sortino,
        max_drawdown=metrics.max_drawdown,
        calmar=metrics.calmar,
        turnover=metrics.turnover,
        hit_rate=metrics.hit_rate,
        exposure=metrics.exposure,
        cost_drag=metrics.cost_drag,
        total_costs_base=metrics.total_costs_base,
    )

    daily_risk_free = _daily_risk_free(_spec_risk_free_rate(run))
    rolling: list[RollingPoint] = []
    for window in ROLLING_WINDOWS:
        rolling.extend(_rolling(curve, window, daily_risk_free))

    return PerformanceReport(
        summary=summary,
        benchmark=benchmark,
        exposure=_exposure(curve),
        drawdowns=_drawdowns(curve),
        rolling=tuple(rolling),
    )


__all__ = [
    "DEFAULT_RISK_FREE_RATE",
    "DRAWDOWN_LIMIT",
    "EMPTY_EXPOSURE",
    "FULL_EXPOSURE",
    "ROLLING_WINDOWS",
    "TRADING_DAYS",
    "BenchmarkComparison",
    "DrawdownEpisode",
    "ExposureSummary",
    "PerformanceReport",
    "PerformanceSummary",
    "RollingPoint",
    "analyze_performance",
]
