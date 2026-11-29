# -*- coding: utf-8 -*-
"""Multi-run comparison (N = 2…6) for stored backtests (P4/A6).

Ranking uses each run's **stored** metrics (full period).  The equity comparison
uses the intersection of the runs' equity-curve sessions and normalises every
series to 100 at the first common session: the intersection is a visual aid and
never changes a rank.

The module is pure: it opens no database, re-runs no backtest and writes no
file.  ``analyze_performance`` is used only to read the run's total return and
excess return, which are derived from the stored equity curve by the reporting
layer (same as the two-run comparison).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Mapping, Sequence

from fa.reporting.performance import analyze_performance

#: Metric name → True when a larger value ranks better.  ``max_drawdown`` is
#: stored as a negative number, so "closer to zero" is already "larger".
RANK_METRICS: Mapping[str, bool] = {
    "total_return": True,
    "cagr": True,
    "annualised_vol": False,
    "sharpe": True,
    "sortino": True,
    "max_drawdown": True,
    "calmar": True,
    "turnover": False,
    "hit_rate": True,
    "exposure": False,
    "cost_drag": False,
    "total_costs_base": False,
}
DEFAULT_RANK_METRIC = "sharpe"
MAX_COMPARE_RUNS = 6
MIN_ALIGNED_SESSIONS = 20
EQUITY_TABLE_LIMIT = 200
ALIGNMENT = "intersection"

CURRENCY_WARNING = "不同基準貨幣，金額與報酬差異僅供參考，未做匯率換算"
BENCHMARK_WARNING = "不同基準指數，超額報酬不顯示"
NO_ALIGNED_WARNING = "所選回測沒有共同交易日，權益比較為空"
SHORT_ALIGNED_WARNING = "共同交易日僅 {count} 個（< 20），區間比較僅供參考"
MISSING_METRIC_WARNING = "部分回測缺少 {metric}，排名置於最後"

MISSING = "—"


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |",
             "| " + " | ".join("---" for _ in header) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def _pct(value: float | None) -> str:
    if value is None or not math.isfinite(float(value)):
        return MISSING
    number = float(value) * 100.0
    sign = "+" if number > 0 else ""
    return f"{sign}{number:.2f}%"


def _number(value: float | None) -> str:
    if value is None or not math.isfinite(float(value)):
        return MISSING
    return f"{float(value):.2f}"


def _int(value: Any) -> str:
    if value is None:
        return MISSING
    return str(int(value))


MULTI_COLUMNS = (
    ("rank", "排名"),
    ("run_id", "Run ID"),
    ("spec_id", "策略 ID"),
    ("model_version", "模型版本"),
    ("window", "期間"),
    ("sessions", "交易日"),
    ("aligned_sessions", "共同交易日"),
    ("total_return", "總報酬"),
    ("cagr", "CAGR"),
    ("annualised_vol", "年化波動"),
    ("sharpe", "Sharpe"),
    ("sortino", "Sortino"),
    ("max_drawdown", "最大回撤"),
    ("calmar", "Calmar"),
    ("hit_rate", "勝率"),
    ("benchmark", "基準指數"),
    ("excess_return", "超額報酬"),
    ("grade", "品質"),
)


@dataclass(frozen=True)
class RankedRun:
    """One run in the ranking table."""

    rank: int
    run_id: str
    spec_id: str
    model_version: str
    start: date
    end: date
    sessions: int
    aligned_sessions: int
    total_return: float | None
    metrics: Mapping[str, float | None]
    benchmark: str | None
    excess_return: float | None
    grade: str | None
    data_fingerprint: str = ""


@dataclass(frozen=True)
class MultiRunComparison:
    """The ranking plus the visual, intersection-based equity series."""

    runs: tuple[RankedRun, ...]
    rank_by: str
    alignment: str
    common_sessions: tuple[date, ...]
    equity: Mapping[str, tuple[float | None, ...]]
    warnings: tuple[str, ...]


def _metric(run: Any, name: str) -> float | None:
    metrics = getattr(run, "metrics", None)
    if metrics is None:
        return None
    value = getattr(metrics, name, None)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _benchmark(run: Any) -> str | None:
    try:
        payload = json.loads(getattr(run, "spec_json", "") or "{}")
    except (TypeError, ValueError):
        return None
    value = payload.get("benchmark") if isinstance(payload, dict) else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _grade(run: Any) -> str | None:
    quality = getattr(run, "quality", None)
    if quality is None:
        return None
    value = quality.get("grade") if isinstance(quality, Mapping) else getattr(
        quality, "grade", None)
    return str(value) if value else None


def _session_totals(run: Any) -> tuple[dict[date, float], tuple[date, ...]]:
    totals: dict[date, float] = {}
    sessions: list[date] = []
    for point in getattr(run, "equity_curve", ()) or ():
        session = point.session
        sessions.append(session)
        total = getattr(point, "total_base", None)
        if isinstance(total, (int, float)) and math.isfinite(float(total)):
            totals[session] = float(total)
    return totals, tuple(sessions)


def _rank_order(values: Sequence[float | None], higher_is_better: bool,
                run_ids: Sequence[str]) -> list[int]:
    """Indices sorted best-first; missing values last; ties by run_id."""
    valid = [index for index, value in enumerate(values) if value is not None]
    missing = [index for index, value in enumerate(values) if value is None]

    def sort_key(index: int) -> tuple[float, str]:
        value = float(values[index])  # type: ignore[arg-type]
        return ((-value) if higher_is_better else value, run_ids[index])

    valid.sort(key=sort_key)
    missing.sort(key=lambda index: run_ids[index])
    return valid + missing


def _competition_ranks(values: Sequence[float | None], order: Sequence[int]) -> list[int]:
    ranks = [0] * len(values)
    previous: float | None = None
    current_rank = 0
    missing_rank: int | None = None
    for position, index in enumerate(order):
        value = values[index]
        if value is None:
            if missing_rank is None:
                missing_rank = position + 1
            ranks[index] = missing_rank
            continue
        if previous is None or value != previous:
            current_rank = position + 1
            previous = value
        ranks[index] = current_rank
    return ranks


def compare_many_runs(runs: Sequence[Any], *,
                      rank_by: str = DEFAULT_RANK_METRIC) -> MultiRunComparison:
    """Rank 2…6 loaded ``BacktestRun`` objects without touching the database."""
    items = tuple(runs)
    count = len(items)
    if count < 2:
        raise ValueError("多組比較至少需要 2 筆回測")
    if count > MAX_COMPARE_RUNS:
        raise ValueError(f"多組比較最多 {MAX_COMPARE_RUNS} 筆回測（收到 {count} 筆）")
    if rank_by not in RANK_METRICS:
        choices = "、".join(RANK_METRICS)
        raise ValueError(f"rank_by 必須是 {choices} 之一")

    run_ids: list[str] = []
    for run in items:
        run_id = str(getattr(run, "run_id", "") or "").strip()
        if not run_id:
            raise ValueError("回測 run_id 不可為空")
        if run_id in run_ids:
            raise ValueError(f"run_id 重複：{run_id}")
        run_ids.append(run_id)

    warnings: list[str] = []

    currencies = {str(getattr(run, "base_currency", "") or "").strip().upper()
                  for run in items}
    if len(currencies) > 1:
        warnings.append(CURRENCY_WARNING)

    benchmarks = [_benchmark(run) for run in items]
    same_benchmark = len({value or "" for value in benchmarks}) == 1
    if not same_benchmark:
        warnings.append(BENCHMARK_WARNING)

    sessions_per_run = [_session_totals(run) for run in items]
    common = tuple(sorted(set.intersection(
        *(set(totals) for totals, _ in sessions_per_run))))
    aligned = len(common)
    if aligned == 0:
        warnings.append(NO_ALIGNED_WARNING)
    elif aligned < MIN_ALIGNED_SESSIONS:
        warnings.append(SHORT_ALIGNED_WARNING.format(count=aligned))

    equity: dict[str, tuple[float | None, ...]] = {}
    for run_id, (totals, _) in zip(run_ids, sessions_per_run):
        base = totals.get(common[0]) if common else None
        if base is None or base <= 0.0:
            equity[run_id] = tuple(None for _ in common)
            continue
        equity[run_id] = tuple(
            (totals[session] / base * 100.0) if session in totals else None
            for session in common)

    metric_values: list[dict[str, float | None]] = [
        {name: _metric(run, name) for name in RANK_METRICS} for run in items]
    values = [row[rank_by] for row in metric_values]
    if any(value is None for value in values):
        warnings.append(MISSING_METRIC_WARNING.format(metric=rank_by))

    order = _rank_order(values, bool(RANK_METRICS[rank_by]), run_ids)
    ranks = _competition_ranks(values, order)

    performances = [analyze_performance(run) for run in items]
    ranked: list[RankedRun] = []
    for index, run in enumerate(items):
        sessions = len(getattr(run, "equity_curve", ()) or ())
        start = getattr(run, "start", None)
        end = getattr(run, "end", None)
        if start is None or end is None:
            curve_sessions = sessions_per_run[index][1]
            start = start or (curve_sessions[0] if curve_sessions else None)
            end = end or (curve_sessions[-1] if curve_sessions else None)
        summary = performances[index].summary
        excess = summary.excess_return if same_benchmark else None
        ranked.append(RankedRun(
            rank=ranks[index],
            run_id=run_ids[index],
            spec_id=str(getattr(run, "spec_id", "") or ""),
            model_version=str(getattr(run, "model_version", "") or ""),
            start=start,
            end=end,
            sessions=sessions,
            aligned_sessions=aligned,
            total_return=summary.total_return,
            metrics=metric_values[index],
            benchmark=benchmarks[index],
            excess_return=excess,
            grade=_grade(run),
            data_fingerprint=str(getattr(run, "data_fingerprint", "") or ""),
        ))

    by_rank = {item.run_id: item for item in ranked}
    ordered = tuple(by_rank[run_ids[index]] for index in order)
    return MultiRunComparison(
        runs=ordered,
        rank_by=rank_by,
        alignment=ALIGNMENT,
        common_sessions=common,
        equity=equity,
        warnings=tuple(warnings),
    )


def rerank_comparison(comparison: MultiRunComparison, *,
                      rank_by: str = DEFAULT_RANK_METRIC) -> MultiRunComparison:
    """Re-order ``comparison`` for another metric without reloading the runs."""
    if rank_by not in RANK_METRICS:
        choices = "、".join(RANK_METRICS)
        raise ValueError(f"rank_by 必須是 {choices} 之一")
    values = [item.metrics.get(rank_by) for item in comparison.runs]
    run_ids = [item.run_id for item in comparison.runs]
    if any(value is None for value in values):
        warnings = tuple(warning for warning in comparison.warnings
                         if not warning.startswith("部分回測缺少"))
        warnings = warnings + (MISSING_METRIC_WARNING.format(metric=rank_by),)
    else:
        warnings = tuple(warning for warning in comparison.warnings
                         if not warning.startswith("部分回測缺少"))
    order = _rank_order(values, bool(RANK_METRICS[rank_by]), run_ids)
    ranks = _competition_ranks(values, order)
    updated = tuple(replace(item, rank=ranks[index])
                    for index, item in enumerate(comparison.runs))
    return MultiRunComparison(
        runs=tuple(updated[index] for index in order),
        rank_by=rank_by,
        alignment=comparison.alignment,
        common_sessions=comparison.common_sessions,
        equity=comparison.equity,
        warnings=warnings,
    )


def ranking_rows(comparison: MultiRunComparison) -> list[list[str]]:
    """The 18 ranking cells, formatted exactly like the GUI table."""
    rows: list[list[str]] = []
    for item in comparison.runs:
        rows.append([
            str(item.rank),
            item.run_id,
            item.spec_id or MISSING,
            item.model_version or MISSING,
            f"{item.start.isoformat()} … {item.end.isoformat()}"
            if item.start and item.end else MISSING,
            str(item.sessions),
            str(item.aligned_sessions),
            _pct(item.total_return),
            _pct(item.metrics.get("cagr")),
            _pct(item.metrics.get("annualised_vol")),
            _number(item.metrics.get("sharpe")),
            _number(item.metrics.get("sortino")),
            _pct(item.metrics.get("max_drawdown")),
            _number(item.metrics.get("calmar")),
            _pct(item.metrics.get("hit_rate")),
            item.benchmark or MISSING,
            _pct(item.excess_return),
            item.grade or MISSING,
        ])
    return rows


def equity_rows(comparison: MultiRunComparison, *,
                limit: int = EQUITY_TABLE_LIMIT) -> list[list[str]]:
    """Rows ``[session, <one column per run>]`` for the equity table."""
    if not comparison.common_sessions:
        return []
    sessions = list(comparison.common_sessions)
    if limit and len(sessions) > limit:
        sessions = sessions[-limit:]
    run_ids = [item.run_id for item in comparison.runs]
    positions = {session: index
                 for index, session in enumerate(comparison.common_sessions)}
    rows: list[list[str]] = []
    for session in sessions:
        index = positions[session]
        row = [session.isoformat()]
        for run_id in run_ids:
            series = comparison.equity.get(run_id) or ()
            row.append(_number(series[index]) if index < len(series) else MISSING)
        rows.append(row)
    return rows


def render_multi_comparison(comparison: MultiRunComparison) -> str:
    """Render the Markdown report (one trailing newline)."""
    count = len(comparison.runs)
    lines = [f"# 多組回測比較（{count} 筆，依 {comparison.rank_by} 排名）", ""]
    lines.append("## Identity")
    lines.append(f"- 排名指標：{comparison.rank_by}")
    lines.append(f"- 對齊方式：{comparison.alignment}")
    lines.append(f"- 回測數：{count}")
    lines.append(f"- 共同交易日：{len(comparison.common_sessions)}")
    lines.append("")
    lines.append("## Ranking")
    lines.append(_table([label for _, label in MULTI_COLUMNS],
                        ranking_rows(comparison)))
    lines.append("")
    lines.append("## Equity (normalised to 100)")
    if comparison.common_sessions:
        rows = equity_rows(comparison)
        header = ["交易日"] + [item.run_id for item in comparison.runs]
        lines.append(_table(header, rows))
        if len(comparison.common_sessions) > EQUITY_TABLE_LIMIT:
            lines.append("")
            lines.append(f"（共 {len(comparison.common_sessions)} 個共同交易日，"
                         f"僅列最後 {EQUITY_TABLE_LIMIT} 列）")
    else:
        lines.append("（沒有共同交易日）")
    lines.append("")
    lines.append("## Warnings")
    if comparison.warnings:
        lines.extend(f"- {warning}" for warning in comparison.warnings)
    else:
        lines.append("無")
    return "\n".join(lines) + "\n"


__all__ = [
    "ALIGNMENT",
    "BENCHMARK_WARNING",
    "CURRENCY_WARNING",
    "DEFAULT_RANK_METRIC",
    "EQUITY_TABLE_LIMIT",
    "MAX_COMPARE_RUNS",
    "MIN_ALIGNED_SESSIONS",
    "MISSING_METRIC_WARNING",
    "MULTI_COLUMNS",
    "MultiRunComparison",
    "NO_ALIGNED_WARNING",
    "RANK_METRICS",
    "RankedRun",
    "SHORT_ALIGNED_WARNING",
    "compare_many_runs",
    "equity_rows",
    "ranking_rows",
    "render_multi_comparison",
    "rerank_comparison",
]
