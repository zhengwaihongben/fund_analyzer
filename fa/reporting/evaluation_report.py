# -*- coding: utf-8 -*-
"""QDII 估算準確度評估的 Markdown 渲染器（QDII-D4）。

純函式：只讀 ``EvaluationReport``，不開資料庫、不寫檔。章節順序與固定句子
由規格鎖定，改動前請先看 ``docs/development/qdii_d4_evaluation.md``。
"""
from __future__ import annotations

from fa.analysis.nav_evaluation import EvaluationReport

READING_RULES = (
    "Pending official NAV 不計入任何誤差統計。",
    "MAE 不得脫離樣本數（n）單獨引用。",
    "高 coverage 不代表低誤差；低 coverage 也可能偶然估得準確。",
    "各樣本使用其保存當時的輸入快照（original snapshot），未以今日價格重算。",
    "未覆蓋權重以 0% 收益計入估算（§1.1 實作現況），coverage 越低此影響越大。",
)


def _fmt(value, digits: int = 6) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}"
    return str(value)


def _percent(value) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:.2f}%"


def _table(headers, rows) -> list[str]:
    lines = ["| " + " | ".join(str(item) for item in headers) + " |",
             "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(item) for item in row) + " |")
    return lines


def _metric_rows(metrics) -> list[tuple]:
    return [
        ("Samples (n)", metrics.get("n")),
        ("Pending", metrics.get("pending")),
        ("Excluded", metrics.get("excluded")),
        ("MAE", _fmt(metrics.get("mae"), 6)),
        ("RMSE", _fmt(metrics.get("rmse"), 6)),
        ("Bias (mean error)", _fmt(metrics.get("mean_error"), 6)),
        ("Max |error|", _fmt(metrics.get("max_abs_error"), 6)),
        ("MAPE (%)", _fmt(metrics.get("mape"), 4)),
        ("Mean coverage", _percent(metrics.get("mean_coverage"))),
        ("Median coverage", _percent(metrics.get("median_coverage"))),
        ("Zero-return samples", metrics.get("zero_return_count")),
        ("First target date", metrics.get("first_target_date") or "—"),
        ("Last target date", metrics.get("last_target_date") or "—"),
    ]


def _group_table(groups: dict, label: str) -> list[str]:
    rows = [
        (bucket, bucket_metrics.get("n"), bucket_metrics.get("pending"),
         bucket_metrics.get("excluded"), _fmt(bucket_metrics.get("mae"), 6),
         _fmt(bucket_metrics.get("rmse"), 6), _fmt(bucket_metrics.get("mape"), 4))
        for bucket, bucket_metrics in groups.items()
    ]
    if not rows:
        rows = [(label, "—", "—", "—", "—", "—", "—")]
    return _table(("Bucket", "n", "pending", "excluded", "MAE", "RMSE", "MAPE (%)"), rows)


def render(report: EvaluationReport) -> str:
    """把一份評估報告渲染成固定的九章 Markdown。"""
    metrics = report.metrics or {}
    groups = report.groups or {}
    versions = report.versions or {}
    replay = report.replay or {}
    lines: list[str] = [
        f"# QDII 估算準確度評估（v{report.evaluation_version}）",
        "",
        f"- 基金：{report.fund_code or '全部'}",
        f"- 去重策略：{report.dedupe}",
        f"- 官方 NAV 來源：{'、'.join(report.official_nav_sources) or '—'}",
        "",
    ]

    lines.append("## Sample accounting")
    lines.append("")
    lines.extend(_table(("項目", "數值"), [
        ("Total runs", report.total_runs),
        ("Duplicates collapsed", report.duplicates_collapsed),
        ("Samples", len(report.samples)),
        ("Included", metrics.get("n")),
        ("Pending", metrics.get("pending")),
        ("Excluded", metrics.get("excluded")),
        ("Official NAV sources", "、".join(report.official_nav_sources) or "—"),
    ]))
    lines.append("")

    lines.append("## Accuracy")
    lines.append("")
    lines.extend(_table(("項目", "數值"), _metric_rows(metrics)))
    lines.append("")

    lines.append("## Error distribution")
    lines.append("")
    absolute = metrics.get("absolute_error_quantiles") or {}
    relative = metrics.get("relative_error_quantiles") or {}
    lines.extend(_table(("Quantile", "Absolute error", "Relative error (%)"), [
        (f"P{quantile}", _fmt(absolute.get(quantile), 6),
         _fmt(relative.get(quantile), 4))
        for quantile in (50, 90, 95)
    ]))
    lines.append("")

    lines.append("## Coverage buckets")
    lines.append("")
    lines.extend(_group_table(groups.get("coverage") or {}, "coverage"))
    lines.append("")

    lines.append("## By model version")
    lines.append("")
    version_rows = [
        (entry.get("model_version"),
         entry.get("metrics", {}).get("n"),
         _fmt(entry.get("metrics", {}).get("mae"), 6),
         _fmt(entry.get("metrics", {}).get("rmse"), 6))
        for entry in versions.get("versions") or []
    ]
    if not version_rows:
        version_rows = [("—", "—", "—", "—")]
    lines.extend(_table(("Model version", "n", "MAE", "RMSE"), version_rows))
    common = versions.get("common_target_dates") or []
    lines.append("")
    lines.append(f"共同目標日（≥2 個版本都有 included）：{('、'.join(common)) or '—'}")
    lines.append("")

    lines.append("## By data quality")
    lines.append("")
    lines.extend(_group_table(groups.get("data_quality") or {}, "data_quality"))
    lines.append("")

    lines.append("## By market / asset type")
    lines.append("")
    lines.append("依市場：")
    lines.append("")
    lines.extend(_group_table(groups.get("market") or {}, "market"))
    lines.append("")
    lines.append("依資產類型：")
    lines.append("")
    lines.extend(_group_table(groups.get("asset_type") or {}, "asset_type"))
    lines.append("")

    lines.append("## Replay")
    lines.append("")
    lines.extend(_table(("項目", "數值"), [
        ("重放相符（within tolerance）", replay.get("ok", 0)),
        ("無法重放（snapshot 不足）", replay.get("not_replayable", 0)),
        ("重放不符", replay.get("mismatch", 0)),
        ("最大 NAV 差異", _fmt(replay.get("max_difference"), 8)),
        ("容差", _fmt(1e-4, 8)),
    ]))
    lines.append("")

    lines.append("## Reading rules")
    lines.append("")
    lines.extend(f"- {rule}" for rule in READING_RULES)
    lines.append("")
    return "\n".join(lines)


__all__ = ["READING_RULES", "render"]
