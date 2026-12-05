# -*- coding: utf-8 -*-
"""Side-by-side comparison of two persisted backtest runs (F7).

Pure functions over two ``BacktestRun`` objects: nothing here reads the
database, re-runs the engine or recomputes a stored metric.  The headline
numbers reuse :func:`fa.reporting.performance.analyze_performance` so a run's
"total return" means exactly the same thing on the F5 page and on the F7
comparison page.

Every value that cannot be computed is ``None`` and renders as ``—``; a
missing benchmark never turns into zero excess return.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Sequence

from fa.reporting.performance import analyze_performance

#: Equity rows kept in the rendered table (the full series stays in the model).
EQUITY_TABLE_LIMIT = 200

#: The fixed 13-row metric table: (key, label, kind).
METRIC_ORDER = (
    ("sessions", "交易日", "int"),
    ("trades", "交易筆數", "int"),
    ("cagr", "CAGR", "pct"),
    ("annualised_vol", "年化波動度", "pct"),
    ("sharpe", "Sharpe", "number"),
    ("sortino", "Sortino", "number"),
    ("max_drawdown", "最大回撤", "pct"),
    ("calmar", "Calmar", "number"),
    ("turnover", "周轉率", "number"),
    ("hit_rate", "勝率", "pct"),
    ("exposure", "平均曝險", "pct"),
    ("cost_drag", "成本拖累", "pct"),
    ("total_costs_base", "總成本", "money"),
)

CURRENCY_WARNING = "不同基準貨幣，金額差異僅供參考，未做匯率換算"
BENCHMARK_WARNING = "不同基準指數，超額報酬不顯示"
NO_ALIGNED_WARNING = "兩筆回測沒有共同交易日，權益比較為空"


@dataclass(frozen=True)
class ComparisonIdentity:
    left_run_id: str
    right_run_id: str
    left_spec_id: str
    right_spec_id: str
    left_start: date
    right_start: date
    left_end: date
    right_end: date
    left_base_currency: str
    right_base_currency: str
    left_benchmark: str | None
    right_benchmark: str | None
    same_currency: bool
    same_benchmark: bool
    left_created_at: datetime
    right_created_at: datetime
    #: Provenance, copied from the stored runs so the report can name it.
    left_model_version: str = ""
    right_model_version: str = ""
    left_data_fingerprint: str = ""
    right_data_fingerprint: str = ""
    left_look_ahead_status: str = ""
    right_look_ahead_status: str = ""


@dataclass(frozen=True)
class ComparisonSummary:
    left_sessions: int
    right_sessions: int
    aligned_sessions: int
    left_initial_capital: float | None
    right_initial_capital: float | None
    left_final_value: float | None
    right_final_value: float | None
    left_total_return: float | None
    right_total_return: float | None
    total_return_difference: float | None
    left_net_profit: float | None
    right_net_profit: float | None
    net_profit_difference: float | None
    left_benchmark_return: float | None
    right_benchmark_return: float | None
    left_excess_return: float | None
    right_excess_return: float | None
    excess_difference: float | None


@dataclass(frozen=True)
class MetricDiff:
    key: str
    label: str
    kind: str
    left: float | int | None
    right: float | int | None
    difference: float | int | None


@dataclass(frozen=True)
class EquityComparison:
    sessions: tuple[date, ...]
    left: tuple[float | None, ...]
    right: tuple[float | None, ...]
    differences: tuple[float | None, ...]


@dataclass(frozen=True)
class QualityComparison:
    left_grade: str | None
    right_grade: str | None
    left_score: float | None
    right_score: float | None
    left_price_coverage: float | None
    right_price_coverage: float | None
    left_fx_coverage: float | None
    right_fx_coverage: float | None
    left_momentum_coverage: float | None
    right_momentum_coverage: float | None
    left_skipped: tuple[tuple[str, int], ...]
    right_skipped: tuple[tuple[str, int], ...]
    left_anomalies: int
    right_anomalies: int


@dataclass(frozen=True)
class RunComparison:
    identity: ComparisonIdentity
    summary: ComparisonSummary
    metrics: tuple[MetricDiff, ...]
    equity: EquityComparison
    quality: QualityComparison
    warnings: tuple[str, ...]


def _spec_benchmark(run) -> str | None:
    try:
        payload = json.loads(run.spec_json or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    value = payload.get("benchmark")
    text = str(value).strip() if value is not None else ""
    return text or None


def _equity_totals(run) -> dict[date, float]:
    return {point.session: point.total_base for point in run.equity_curve}


def _normalised(totals: dict[date, float], sessions: Sequence[date]):
    """Rebase a total-value series to 100 on ``sessions[0]``.

    A missing first day, or a non-positive base, yields ``None`` for the whole
    series: there is no honest ratio to draw, and substituting 0 or 1 would
    make a curve the run never produced.
    """
    base = totals.get(sessions[0]) if sessions else None
    if base is None or base <= 0:
        return tuple(None for _ in sessions)
    return tuple(None if totals.get(day) is None else totals[day] / base * 100.0
                 for day in sessions)


def _difference(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    return right - left


def _metric_value(run, key: str) -> Any:
    return getattr(run.metrics, key, None)


def compare_runs(left, right) -> RunComparison:
    """Compare two already-loaded runs; never touches the database."""
    left_id = str(getattr(left, "run_id", "") or "").strip()
    right_id = str(getattr(right, "run_id", "") or "").strip()
    if not left_id or not right_id:
        raise ValueError("回測 run_id 不可為空")
    if left_id == right_id:
        raise ValueError("同一筆回測不需要比較")

    left_benchmark = _spec_benchmark(left)
    right_benchmark = _spec_benchmark(right)
    # 只比較基準貨幣「標籤」，兩邊的金額一律不換匯。這是有意的：此層只讀
    # 既存的 run 資料，不重算、不改寫，換匯會讓金額與 F5 頁面上同一筆 run
    # 的數字不一致。貨幣不同時以 CURRENCY_WARNING 揭露，交由讀者判斷，
    # 而不是在此處默默換算。
    same_currency = (str(left.base_currency).upper()
                     == str(right.base_currency).upper())
    same_benchmark = left_benchmark == right_benchmark

    identity = ComparisonIdentity(
        left_run_id=left_id,
        right_run_id=right_id,
        left_spec_id=left.spec_id,
        right_spec_id=right.spec_id,
        left_start=left.start,
        right_start=right.start,
        left_end=left.end,
        right_end=right.end,
        left_base_currency=left.base_currency,
        right_base_currency=right.base_currency,
        left_benchmark=left_benchmark,
        right_benchmark=right_benchmark,
        same_currency=same_currency,
        same_benchmark=same_benchmark,
        left_created_at=left.created_at,
        right_created_at=right.created_at,
        left_model_version=left.model_version,
        right_model_version=right.model_version,
        left_data_fingerprint=left.data_fingerprint,
        right_data_fingerprint=right.data_fingerprint,
        left_look_ahead_status=left.look_ahead_status,
        right_look_ahead_status=right.look_ahead_status,
    )

    left_view = analyze_performance(left)
    right_view = analyze_performance(right)

    # Equity curves are aligned on the intersection of both runs' trading
    # days, then rebased to 100 on the first shared day.  The union is wrong
    # here: a day one run never traded would need a filled or carried-forward
    # value, i.e. a number the run did not produce.  With an empty
    # intersection the series stay empty and NO_ALIGNED_WARNING says why.
    left_sessions = tuple(point.session for point in left.equity_curve)
    right_sessions = tuple(point.session for point in right.equity_curve)
    common = tuple(sorted(set(left_sessions) & set(right_sessions)))

    excess_left = left_view.summary.excess_return if same_benchmark else None
    excess_right = right_view.summary.excess_return if same_benchmark else None
    benchmark_left = (left_view.summary.benchmark_return
                      if same_benchmark else None)
    benchmark_right = (right_view.summary.benchmark_return
                       if same_benchmark else None)

    summary = ComparisonSummary(
        left_sessions=left.metrics.sessions,
        right_sessions=right.metrics.sessions,
        aligned_sessions=len(common),
        left_initial_capital=left_view.summary.initial_capital,
        right_initial_capital=right_view.summary.initial_capital,
        left_final_value=left_view.summary.final_value,
        right_final_value=right_view.summary.final_value,
        left_total_return=left_view.summary.total_return,
        right_total_return=right_view.summary.total_return,
        total_return_difference=_difference(
            left_view.summary.total_return, right_view.summary.total_return),
        left_net_profit=left_view.summary.net_profit,
        right_net_profit=right_view.summary.net_profit,
        net_profit_difference=_difference(
            left_view.summary.net_profit, right_view.summary.net_profit),
        left_benchmark_return=benchmark_left,
        right_benchmark_return=benchmark_right,
        left_excess_return=excess_left,
        right_excess_return=excess_right,
        excess_difference=_difference(excess_left, excess_right),
    )

    metrics = []
    for key, label, kind in METRIC_ORDER:
        left_value = _metric_value(left, key)
        right_value = _metric_value(right, key)
        metrics.append(MetricDiff(
            key=key, label=label, kind=kind,
            left=left_value, right=right_value,
            difference=_difference(left_value, right_value),
        ))

    left_totals = _equity_totals(left)
    right_totals = _equity_totals(right)
    left_series = _normalised(left_totals, common)
    right_series = _normalised(right_totals, common)
    differences = tuple(_difference(a, b)
                        for a, b in zip(left_series, right_series))
    equity = EquityComparison(
        sessions=common,
        left=left_series,
        right=right_series,
        differences=differences,
    )

    quality = QualityComparison(
        left_grade=left.quality.grade if left.quality is not None else None,
        right_grade=right.quality.grade if right.quality is not None else None,
        left_score=left.quality.score if left.quality is not None else None,
        right_score=right.quality.score if right.quality is not None else None,
        left_price_coverage=(left.quality.price_coverage
                             if left.quality is not None else None),
        right_price_coverage=(right.quality.price_coverage
                              if right.quality is not None else None),
        left_fx_coverage=(left.quality.fx_coverage
                          if left.quality is not None else None),
        right_fx_coverage=(right.quality.fx_coverage
                           if right.quality is not None else None),
        left_momentum_coverage=(left.quality.momentum_coverage
                                if left.quality is not None else None),
        right_momentum_coverage=(right.quality.momentum_coverage
                                 if right.quality is not None else None),
        left_skipped=(tuple(sorted((left.quality.skipped_orders or {}).items()))
                      if left.quality is not None else ()),
        right_skipped=(tuple(sorted((right.quality.skipped_orders or {}).items()))
                       if right.quality is not None else ()),
        left_anomalies=len(left.anomalies),
        right_anomalies=len(right.anomalies),
    )

    warnings: list[str] = []
    if not same_currency:
        warnings.append(CURRENCY_WARNING)
    if not same_benchmark:
        warnings.append(BENCHMARK_WARNING)
    if not common:
        warnings.append(NO_ALIGNED_WARNING)
    return RunComparison(
        identity=identity,
        summary=summary,
        metrics=tuple(metrics),
        equity=equity,
        quality=quality,
        warnings=tuple(warnings),
    )


# --- rendering -----------------------------------------------------------

def _pct(value, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:+.{digits}f}%"


def _money(value) -> str:
    if value is None:
        return "—"
    return f"{float(value):,.2f}"


def _number(value, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value):.{digits}f}"


def _int(value) -> str:
    if value is None:
        return "—"
    return str(int(value))


def _format(value, kind: str) -> str:
    if kind == "pct":
        return _pct(value)
    if kind == "money":
        return _money(value)
    if kind == "int":
        return _int(value)
    return _number(value)


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return lines


def _identity_section(identity: ComparisonIdentity) -> list[str]:
    rows = [
        ("Run ID", identity.left_run_id, identity.right_run_id),
        ("策略 ID", identity.left_spec_id, identity.right_spec_id),
        ("期間", f"{identity.left_start} → {identity.left_end}",
         f"{identity.right_start} → {identity.right_end}"),
        ("基準貨幣", identity.left_base_currency, identity.right_base_currency),
        ("基準指數", identity.left_benchmark or "—",
         identity.right_benchmark or "—"),
        ("建立時間", identity.left_created_at.isoformat(),
         identity.right_created_at.isoformat()),
    ]
    return ["## Identity", ""] + _table(("項目", "左", "右"), rows) + [""]


def _amount_suffix(identity: ComparisonIdentity) -> str:
    """Currency suffix for money rows.

    After a cross-currency conversion both runs carry the requested base
    currency, so the labels say that currency instead of a hard-coded CNY.
    Two different currencies mean the amounts were *not* converted (the
    comparison keeps ``CURRENCY_WARNING``), so no suffix is claimed.
    """
    left = (identity.left_base_currency or "").strip()
    right = (identity.right_base_currency or "").strip()
    return f"（{left}）" if left and left == right else ""


def _performance_section(identity: ComparisonIdentity,
                         summary: ComparisonSummary,
                         metrics: Sequence[MetricDiff]) -> list[str]:
    suffix = _amount_suffix(identity)
    rows = [
        ("交易日", _int(summary.left_sessions), _int(summary.right_sessions),
         "—"),
        (f"初始資金{suffix}", _money(summary.left_initial_capital),
         _money(summary.right_initial_capital), "—"),
        (f"期末價值{suffix}", _money(summary.left_final_value),
         _money(summary.right_final_value), "—"),
        ("總報酬", _pct(summary.left_total_return),
         _pct(summary.right_total_return),
         _pct(summary.total_return_difference)),
        (f"淨損益{suffix}", _money(summary.left_net_profit),
         _money(summary.right_net_profit),
         _money(summary.net_profit_difference)),
    ]
    for entry in metrics:
        label = entry.label + suffix if entry.kind == "money" else entry.label
        rows.append((
            label,
            _format(entry.left, entry.kind),
            _format(entry.right, entry.kind),
            _format(entry.difference, entry.kind),
        ))
    return (["## Performance", ""]
            + _table(("項目", "左", "右", "差異（右 − 左）"), rows) + [""])


def _benchmark_section(identity: ComparisonIdentity,
                       summary: ComparisonSummary) -> list[str]:
    lines = ["## Benchmark", ""]
    if not identity.same_benchmark:
        lines.append(BENCHMARK_WARNING)
        lines.append("")
        return lines
    if identity.left_benchmark is None:
        lines.append("兩筆回測都沒有基準指數。")
        lines.append("")
        return lines
    rows = [
        ("基準指數", identity.left_benchmark or "—",
         identity.right_benchmark or "—"),
        ("基準報酬", _pct(summary.left_benchmark_return),
         _pct(summary.right_benchmark_return)),
        ("超額報酬", _pct(summary.left_excess_return),
         _pct(summary.right_excess_return)),
    ]
    lines += _table(("項目", "左", "右"), rows)
    lines.append(f"超額差異（右 − 左）：{_pct(summary.excess_difference)}")
    lines.append("")
    return lines


def _exposure_section(comparison: RunComparison) -> list[str]:
    by_key = {row.key: row for row in comparison.metrics}
    lines = ["## Exposure and drawdowns", ""]
    rows = [
        ("平均曝險", _format(by_key["exposure"].left, "pct"),
         _format(by_key["exposure"].right, "pct")),
        ("最大回撤", _format(by_key["max_drawdown"].left, "pct"),
         _format(by_key["max_drawdown"].right, "pct")),
        ("Calmar", _number(by_key["calmar"].left),
         _number(by_key["calmar"].right)),
    ]
    lines += _table(("項目", "左", "右"), rows)
    lines.append("")
    return lines


def _equity_section(equity: EquityComparison) -> list[str]:
    lines = ["## Equity (normalised to 100)", ""]
    if not equity.sessions:
        lines.append(NO_ALIGNED_WARNING)
        lines.append("")
        return lines
    total = len(equity.sessions)
    start = max(0, total - EQUITY_TABLE_LIMIT)
    omitted = start
    rows = []
    for index in range(start, total):
        rows.append((
            equity.sessions[index].isoformat(),
            _number(equity.left[index]),
            _number(equity.right[index]),
            _number(equity.differences[index]),
        ))
    if omitted:
        lines.append(
            f"（僅列最後 {EQUITY_TABLE_LIMIT} 列，省略前 {omitted} 個交易日；"
            "完整序列不輸出）")
        lines.append("")
    lines += _table(("交易日", "左（基準 100）", "右（基準 100）", "差異"), rows)
    lines.append("")
    return lines


def _quality_section(quality: QualityComparison) -> list[str]:
    lines = ["## Data quality", ""]
    if quality.left_grade is None and quality.right_grade is None:
        lines.append("兩筆都沒有資料品質紀錄。")
        lines.append("")
        return lines
    rows = [
        ("等級", quality.left_grade or "—", quality.right_grade or "—"),
        ("分數", _number(quality.left_score, 1),
         _number(quality.right_score, 1)),
        ("價格覆蓋", _pct(quality.left_price_coverage),
         _pct(quality.right_price_coverage)),
        ("匯率覆蓋", _pct(quality.left_fx_coverage),
         _pct(quality.right_fx_coverage)),
        ("動能覆蓋", _pct(quality.left_momentum_coverage),
         _pct(quality.right_momentum_coverage)),
        ("略過訂單", _skipped_text(quality.left_skipped),
         _skipped_text(quality.right_skipped)),
        ("異常筆數", _int(quality.left_anomalies),
         _int(quality.right_anomalies)),
    ]
    lines += _table(("項目", "左", "右"), rows)
    lines.append("")
    return lines


def _skipped_text(entries: Sequence[tuple[str, int]]) -> str:
    if not entries:
        return "—"
    return "、".join(f"{name}={count}" for name, count in entries)


def _provenance_section(identity: ComparisonIdentity) -> list[str]:
    rows = [
        ("model_version", identity.left_model_version or "—",
         identity.right_model_version or "—"),
        ("data_fingerprint", identity.left_data_fingerprint or "—",
         identity.right_data_fingerprint or "—"),
        ("look_ahead_status", identity.left_look_ahead_status or "—",
         identity.right_look_ahead_status or "—"),
    ]
    return ["## Provenance", ""] + _table(("項目", "左", "右"), rows) + [""]


def _warnings_section(warnings: Sequence[str]) -> list[str]:
    lines = ["## Warnings", ""]
    if not warnings:
        lines.append("無")
    else:
        lines.extend(f"- {text}" for text in warnings)
    lines.append("")
    return lines


def render_comparison(comparison: RunComparison) -> str:
    """Markdown for the comparison window and the exported ``.md`` file."""
    lines: list[str] = [
        f"# 回測比較：{comparison.identity.left_run_id} vs "
        f"{comparison.identity.right_run_id}",
        "",
    ]
    lines += _identity_section(comparison.identity)
    lines += _performance_section(comparison.identity,
                                  comparison.summary,
                                  comparison.metrics)
    lines += _benchmark_section(comparison.identity, comparison.summary)
    lines += _exposure_section(comparison)
    lines += _equity_section(comparison.equity)
    lines += _quality_section(comparison.quality)
    lines += _provenance_section(comparison.identity)
    lines += _warnings_section(comparison.warnings)
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "CURRENCY_WARNING",
    "BENCHMARK_WARNING",
    "EQUITY_TABLE_LIMIT",
    "METRIC_ORDER",
    "NO_ALIGNED_WARNING",
    "ComparisonIdentity",
    "ComparisonSummary",
    "EquityComparison",
    "MetricDiff",
    "QualityComparison",
    "RunComparison",
    "compare_runs",
    "render_comparison",
]
