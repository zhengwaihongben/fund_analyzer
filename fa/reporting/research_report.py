# -*- coding: utf-8 -*-
"""Markdown research reports for G5 (pure: no database, no Tk).

Two renderers cover the whole specification: one for a parameter experiment
(G3), one for a walk-forward validation study (G4).  Each has the same ten
sections, and every section is split into raw results, a research summary and
a plain reading.  Missing sections say so explicitly instead of disappearing,
and the reading only states what the stored numbers already prove — it never
recommends a strategy.
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from fa.reporting import research_charts as charts

TITLE_EXPERIMENT = "參數實驗研究報告"
TITLE_VALIDATION = "Walk-Forward 驗證研究報告"
NOT_PROVIDED = "本實驗未提供此段資料。"
NO_ADVICE = "本報告只陳述已保存的數據，不構成投資建議，也不宣稱任何策略「最佳」。"
MISSING = charts.MISSING_TEXT

RUNTIME_KEYS = ("fractional_shares", "decision_lag_minutes",
                "execution_lag_sessions", "risk_free_rate", "costs")


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ") or MISSING


def _number(value: Any) -> str:
    return charts.format_value(value)


def _percent(value: Any, digits: int = 2) -> str:
    number = charts._finite(value)  # noqa: SLF001 - same package helper
    if number is None:
        return MISSING
    return f"{number * 100:+.{digits}f}%"


def _date(value: Any) -> str:
    if value is None:
        return MISSING
    if isinstance(value, str):
        return value
    return value.isoformat()


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    if not rows:
        return [NOT_PROVIDED]
    lines = ["| " + " | ".join(header) + " |",
             "|" + "|".join("---" for _ in header) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(item) for item in row) + " |")
    return lines


@dataclass
class _Section:
    title: str
    raw: list[str] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    reading: list[str] = field(default_factory=list)


def _section_lines(index: int, section: _Section) -> list[str]:
    lines = [f"## {index}. {section.title}", "", "### 原始結果", ""]
    lines.extend(section.raw or [NOT_PROVIDED])
    lines.extend(["", "### 研究彙總", ""])
    lines.extend(section.summary or [NOT_PROVIDED])
    lines.extend(["", "### 文字解讀", ""])
    lines.extend(section.reading or [NOT_PROVIDED])
    lines.append("")
    return lines


def _render(title: str, subject: str, sections: Sequence[_Section]) -> str:
    lines = [f"# {title}：{subject}", ""]
    for index, section in enumerate(sections, start=1):
        lines.extend(_section_lines(index, section))
    return "\n".join(lines).rstrip() + "\n"


def _spec_payload(run: Any) -> dict[str, Any]:
    raw = getattr(run, "spec_json", None)
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _runtime_lines(runtime: Mapping[str, Any] | None) -> list[str]:
    if not runtime:
        return []
    lines = []
    for key in RUNTIME_KEYS:
        if key not in runtime:
            continue
        value = runtime[key]
        if key == "costs" and isinstance(value, Mapping):
            parts = ", ".join(f"{name}={_number(value[name])}" for name in sorted(value))
            lines.append(f"- {key}：{parts or MISSING}")
        elif key == "risk_free_rate":
            lines.append(f"- {key}：{_percent(value, 3)}")
        else:
            lines.append(f"- {key}：{_number(value)}")
    return lines


def _axes_lines(axes: Iterable[Any]) -> list[str]:
    lines = []
    for axis in axes:
        label = charts.AXIS_LABELS.get(str(axis.name), str(axis.name))
        values = ", ".join(
            _cell(value if isinstance(value, (int, float, str))
                  else json.dumps(value, ensure_ascii=False, sort_keys=True))
            for value in axis.values)
        lines.append(f"- {axis.name}（{label}）：{values}")
    return lines


def _coverage_lines(coverage: Mapping[str, Any] | None) -> list[str]:
    if not coverage:
        return []
    lines = []
    for label in ("train_window", "test_window"):
        window = coverage.get(label)
        if not isinstance(window, Mapping):
            continue
        complete = "完整" if window.get("complete") else "不完整"
        lines.append(
            f"- {label}：{complete}；可交易 {_date(window.get('tradable_start'))}"
            f" ～ {_date(window.get('tradable_end'))}")
        for message in window.get("messages") or ():
            lines.append(f"  - {message}")
    grade = coverage.get("grade")
    if grade:
        # str-Enum grades must print their value, never ``QualityGrade.X``.
        lines.append(f"- 品質等級：{getattr(grade, 'value', grade)}")
    ratio = charts._finite(coverage.get("coverage_ratio"))  # noqa: SLF001
    if ratio is not None:
        lines.append(f"- OOS session 覆蓋：{_percent(ratio, 1)}（權益點數／交易日數，"
                     "不是資料完整度）")
    return lines


def _experiment_coverage(experiment: Any) -> list[str]:
    preflight = getattr(experiment, "preflight", None) or {}
    if not isinstance(preflight, Mapping) or not preflight:
        return []
    lines = []
    warnings = preflight.get("warnings") or ()
    errors = preflight.get("errors") or ()
    for item in warnings:
        lines.append(f"- 警告：{item}")
    for item in errors:
        lines.append(f"- 錯誤：{item}")
    for variant_no, payload in sorted(preflight.get("variants", {}).items()) if isinstance(
            preflight.get("variants"), Mapping) else ():
        window = payload.get("coverage") if isinstance(payload, Mapping) else None
        if isinstance(window, Mapping):
            lines.append(
                f"- 變體 {variant_no}：{'完整' if window.get('complete') else '不完整'}"
                f"；{_date(window.get('tradable_start'))} ～ {_date(window.get('tradable_end'))}")
    return lines


# -- experiment report -------------------------------------------------------
def render_experiment_report(experiment: Any, *, runs: Sequence[Any],
                             results: Sequence[Any], quality: Any = None,
                             runtime: Mapping[str, Any] | None = None,
                             versions: Sequence[Any] = ()) -> str:
    """Ten-section Markdown for one stored G3 experiment."""
    result_items = list(results)
    run_items = list(runs)
    metric = str(getattr(experiment, "selection_metric", "") or "sharpe")
    metric_label = charts.METRIC_LABELS.get(metric, metric)

    objective = _Section("Research Objective")
    objective.raw = [f"- 名稱：{_cell(experiment.name)}",
                     f"- 目標：{_cell(getattr(experiment, 'objective', ''))}",
                     f"- 狀態：{_cell(getattr(experiment, 'status', ''))}"]
    objective.summary = [f"- 變體數：{len(result_items)}",
                         f"- 已保存回測：{len(run_items)}"]
    objective.reading = ["本報告只彙整已保存的實驗結果，未重新執行任何回測。",
                         NO_ADVICE]

    definition = _Section("Experiment Definition")
    definition.raw = [
        f"- 基準版本：{_cell(getattr(experiment, 'base_version_id', ''))}",
        f"- 評估區間：{_date(getattr(experiment, 'evaluation_start', None))}"
        f" ～ {_date(getattr(experiment, 'evaluation_end', None))}",
        f"- 基準指數：{_cell(getattr(experiment, 'benchmark', None))}",
        f"- 排序指標：{metric_label}（{metric}）",
        f"- 最多組合：{_cell(getattr(experiment, 'max_runs', None))}",
        f"- 失敗策略：{_cell(getattr(experiment, 'policy', None))}",
    ]
    definition.summary = [f"- 參數軸數：{len(getattr(experiment, 'parameter_space', ()) or ())}"]
    definition.reading = ["排序只用已保存的指標；沒有重新計算，也沒有改寫任何 run。"]

    versions_section = _Section("Strategy Versions")
    rows = []
    for version in versions:
        rows.append([getattr(version, "version_no", MISSING),
                     _date(getattr(version, "created_at", None)),
                     _cell(str(getattr(version, "spec_json", ""))[:120])])
    if rows:
        versions_section.raw = _table(["版本", "建立時間", "spec 摘要"], rows)
    else:
        seen = sorted({str(getattr(run, "spec_id", "")) for run in run_items
                       if getattr(run, "spec_id", "")})
        versions_section.raw = [
            f"- 基準版本：{_cell(getattr(experiment, 'base_version_id', ''))}",
            f"- 執行過的 spec_id：{', '.join(seen) if seen else MISSING}",
            "- 建立時間：本報告未提供",
        ]
    versions_section.summary = [f"- 出現的 spec 版本數：{len({str(getattr(run, 'spec_id', '')) for run in run_items})}"]
    versions_section.reading = ["版本只描述參數組合的來源，不代表績效好壞。"]

    runtime_section = _Section("Runtime Snapshots")
    runtime_lines = _runtime_lines(runtime)
    if runtime_lines:
        runtime_section.raw = runtime_lines
        runtime_section.summary = ["所有變體共用同一組執行設定（同一 run 身份的一部分）。"]
        runtime_section.reading = ["執行設定不同會改變 run_id，不能直接互相比較。"]
    else:
        runtime_section.raw = []
        runtime_section.summary = ["執行設定未隨實驗一併保存。"]
        runtime_section.reading = ["缺少設定時，無法確認成本與延遲假設。"]

    coverage = _Section("Data Coverage")
    coverage_lines = _experiment_coverage(experiment)
    coverage.raw = coverage_lines
    coverage.summary = ["覆蓋率由預檢記錄；沒有預檢記錄時不推測。"]
    coverage.reading = ["資料缺口會影響可比較性，報告不把缺值補成 0。"]

    space = _Section("Parameter Space")
    axes = list(getattr(experiment, "parameter_space", ()) or ())
    space_lines = _axes_lines(axes)
    failed = [result for result in result_items if str(getattr(result, "status", "")) == "failed"]
    missing = [result for result in result_items
               if str(getattr(result, "status", "")) in charts.ACTIVE_STATUSES
               and charts._finite((getattr(result, "metrics", None) or {}).get(metric)) is None]  # noqa: SLF001
    if space_lines:
        space.raw = space_lines
    if failed:
        space.raw.append("- 失敗組合：" + "、".join(
            f"#{result.variant_no}" for result in failed))
    if missing:
        space.raw.append(f"- 缺 {metric_label} 的組合：" + "、".join(
            f"#{result.variant_no}" for result in missing))
    space.summary = [f"- 軸數：{len(axes)}；變體 {len(result_items)}；失敗 {len(failed)}；缺值 {len(missing)}"]
    space.reading = ["失敗與缺值組合仍列在報告中，不從參數空間移除。"]

    runs_section = _Section("Run Results")
    rows = []
    for result in result_items:
        metrics = getattr(result, "metrics", None) or {}
        rows.append([
            result.variant_no,
            getattr(result, "status", ""),
            getattr(result, "run_id", None) or MISSING,
            _number(metrics.get("cagr")),
            _number(metrics.get("sharpe")),
            _number(metrics.get("sortino")),
            _number(metrics.get("max_drawdown")),
            _number(metrics.get("turnover")),
            _number(metrics.get("cost_drag")),
            getattr(result, "quality_grade", None) or MISSING,
            getattr(result, "anomaly_count", 0),
        ])
    runs_section.raw = _table(
        ["變體", "狀態", "run_id", "CAGR", "Sharpe", "Sortino", "MaxDD",
         "Turnover", "Cost drag", "品質", "異常"], rows)
    completed = [result for result in result_items
                 if str(getattr(result, "status", "")) == "completed"]
    reused = [result for result in result_items
              if str(getattr(result, "status", "")) == "reused"]
    runs_section.summary = [
        f"- completed {len(completed)}、reused {len(reused)}、failed {len(failed)}、"
        f"其他 {len(result_items) - len(completed) - len(reused) - len(failed)}",
    ]
    values = [charts._finite((getattr(result, "metrics", None) or {}).get(metric))  # noqa: SLF001
              for result in completed]
    values = [value for value in values if value is not None]
    if values:
        runs_section.summary.append(
            f"- {metric_label}：最小 {_number(min(values))}、中位數 "
            f"{_number(statistics.median(values))}、最大 {_number(max(values))}、"
            f"樣本 {len(values)}")
        runs_section.reading = [
            f"在 {len(values)} 個完成的變體中，{metric_label} 的觀察範圍如上；"
            "這只是描述統計，沒有做顯著性檢定。"]
    else:
        runs_section.reading = ["沒有任何可比較的完成變體。"]

    sensitivity = _Section("Sensitivity Analysis")
    if len(axes) >= 2 and values:
        sensitivity.raw = [
            f"- 指標：{metric_label}",
            f"- 變體數：{len(values)}",
            f"- 範圍：{_number(min(values))} ～ {_number(max(values))}",
            f"- 標準差：{_number(statistics.pstdev(values)) if len(values) > 1 else MISSING}",
        ]
        sensitivity.summary = ["以上為單變體分布的概況，未做鄰域一致性檢定。"]
        sensitivity.reading = ["參數越多樣，分布越容易被少數極端組合拉開，需看樣本數。"]
    else:
        sensitivity.raw = ["單軸實驗，不適用。" if len(axes) < 2 else NOT_PROVIDED]
        sensitivity.summary = ["敏感度分析需要至少兩個參數軸。"]
        sensitivity.reading = ["未執行敏感度分析，因此不對參數穩健性作結論。"]

    walk = _Section("Walk-Forward Results")
    walk.raw = ["未連結驗證研究。"]
    walk.summary = ["本實驗沒有對應的 walk-forward 研究。"]
    walk.reading = ["單一區間的績效不能用來推論樣本外表現。"]

    limits = _Section("Limitations and Warnings")
    limits.raw = [
        "- 跨幣種比較不在本版本範圍（D-G11）。",
        "- 樣本外檢定只在驗證研究提供；本報告不自行計算 p 值。",
    ]
    if reused:
        limits.raw.append(f"- 重用既有 run 的變體：{len(reused)} 個（未重新計算）。")
    if missing:
        limits.raw.append(f"- 缺少 {metric_label} 的變體：{len(missing)} 個。")
    if failed:
        limits.raw.append(f"- 失敗變體：{len(failed)} 個；原因見狀態欄。")
    limits.summary = [f"- 完成樣本 {len(values)}；軸數 {len(axes)}"]
    limits.reading = [NO_ADVICE]

    return _render(TITLE_EXPERIMENT, str(getattr(experiment, "name", "")),
                   [objective, definition, versions_section, runtime_section,
                    coverage, space, runs_section, sensitivity, walk, limits])


# -- validation report -------------------------------------------------------
def render_validation_report(study: Any, *, folds: Sequence[Any],
                             summary: Any, significance: Sequence[Any] = (),
                             sensitivity: Any = None,
                             runtime: Mapping[str, Any] | None = None,
                             versions: Sequence[Any] = ()) -> str:
    """Ten-section Markdown for one stored G4 walk-forward study."""
    fold_items = sorted(folds, key=lambda fold: int(fold.fold_no))
    config = getattr(study, "config", None)
    metric = str(getattr(config, "selection_metric", "sharpe") or "sharpe")
    metric_label = charts.METRIC_LABELS.get(metric, metric)

    objective = _Section("Research Objective")
    objective.raw = [f"- 名稱：{_cell(study.name)}",
                     f"- 狀態：{_cell(getattr(study, 'status', ''))}"]
    objective.summary = [f"- fold 數：{len(fold_items)}",
                         f"- 完成 {getattr(summary, 'completed', 0)}、"
                         f"失敗 {getattr(summary, 'failed', 0)}"]
    objective.reading = ["驗證只使用已保存的 walk-forward 結果，不重新執行回測。",
                         NO_ADVICE]

    definition = _Section("Validation Definition")
    definition.raw = [
        f"- 基準版本：{_cell(getattr(study, 'base_version_id', ''))}",
        f"- 區間：{_date(getattr(study, 'start', None))} ～ {_date(getattr(study, 'end', None))}",
        f"- 基準指數：{_cell(getattr(study, 'benchmark', None))}",
        f"- 選參指標：{metric_label}（{metric}）",
    ]
    if config is not None:
        definition.raw.extend([
            f"- 訓練窗口：{_number(getattr(config, 'train_sessions', None))} 個交易日",
            f"- 測試窗口：{_number(getattr(config, 'test_sessions', None))} 個交易日",
            f"- 步進：{_number(getattr(config, 'step_sessions', None))} 個交易日",
            f"- anchored：{'是' if getattr(config, 'anchored', False) else '否'}",
        ])
    definition.summary = ["參數只在訓練窗內挑選；測試窗只評估一次。"]
    definition.reading = ["OOS 結果不會回頭改變選參，這是此設計唯一能避免前視偏誤的地方。"]

    versions_section = _Section("Strategy Versions")
    if versions:
        rows = [[getattr(version, "version_no", MISSING),
                 _date(getattr(version, "created_at", None)),
                 _cell(str(getattr(version, "spec_json", ""))[:120])]
                for version in versions]
        versions_section.raw = _table(["版本", "建立時間", "spec 摘要"], rows)
    else:
        versions_section.raw = [f"- 基準版本：{_cell(getattr(study, 'base_version_id', ''))}",
                                "- 建立時間：本報告未提供"]
    versions_section.summary = ["每個 fold 的選參結果見第 7 段。"]
    versions_section.reading = ["版本本身不代表樣本外績效。"]

    runtime_section = _Section("Runtime Snapshots")
    runtime_lines = _runtime_lines(runtime)
    runtime_section.raw = runtime_lines
    runtime_section.summary = ["所有 fold 共用同一組執行設定。" if runtime_lines else
                               "執行設定未隨研究保存。"]
    runtime_section.reading = ["成本或延遲假設不同時，結果不可直接比較。"]

    coverage = _Section("Data Coverage")
    coverage_lines = []
    for fold in fold_items:
        window_lines = _coverage_lines(getattr(fold, "coverage", None) or {})
        if window_lines:
            coverage_lines.append(f"- Fold {fold.fold_no}：")
            coverage_lines.extend("  " + line for line in window_lines)
    coverage.raw = coverage_lines
    coverage.summary = [f"- 有覆蓋記錄的 fold：{sum(1 for fold in fold_items if getattr(fold, 'coverage', None))}"]
    coverage.reading = ["覆蓋不完整的 fold 不會被補值；其狀態見第 7 段。"]

    space = _Section("Parameter Space")
    axes = list(getattr(study, "parameter_space", ()) or ())
    space.raw = _axes_lines(axes)
    space.summary = [f"- 軸數：{len(axes)}"]
    space.reading = ["每個 fold 只在這些組合中挑選，不擴大到未定義的參數。"]

    runs_section = _Section("Run Results")
    rows = []
    for fold in fold_items:
        is_metrics = getattr(fold, "is_metrics", None) or {}
        oos_metrics = getattr(fold, "oos_metrics", None) or {}
        rows.append([
            fold.fold_no,
            getattr(fold, "status", ""),
            getattr(fold, "is_run_id", None) or MISSING,
            getattr(fold, "oos_run_id", None) or MISSING,
            _number(is_metrics.get(metric)),
            _number(oos_metrics.get(metric)),
            _number(oos_metrics.get("total_return")),
            getattr(fold, "error", None) or "",
        ])
    runs_section.raw = _table(
        ["Fold", "狀態", "IS run", "OOS run", f"IS {metric_label}",
         f"OOS {metric_label}", "OOS 報酬", "錯誤"], rows)
    failed = [fold for fold in fold_items if getattr(fold, "status", "") == "failed"]
    runs_section.summary = [
        f"- completed {sum(1 for fold in fold_items if getattr(fold, 'status', '') == 'completed')}、"
        f"failed {len(failed)}、其他 "
        f"{len(fold_items) - sum(1 for fold in fold_items if getattr(fold, 'status', '') in ('completed', 'failed'))}"]
    runs_section.reading = ["失敗的 fold 保留原因，不以 0 報酬代替。"]

    sensitivity_section = _Section("Sensitivity Analysis")
    if sensitivity is not None:
        sensitivity_section.raw = [
            f"- 實驗：{_cell(getattr(sensitivity, 'experiment_id', ''))}",
            f"- 指標：{_cell(getattr(sensitivity, 'metric', ''))}",
            f"- 變體數：{_number(getattr(sensitivity, 'variants', None))}",
            f"- 範圍：{_number(getattr(sensitivity, 'metric_min', None))} ～ "
            f"{_number(getattr(sensitivity, 'metric_max', None))}",
            f"- 標準差：{_number(getattr(sensitivity, 'metric_std', None))}",
            f"- 前四分位比例：{_number(getattr(sensitivity, 'top_quartile_fraction', None))}",
            f"- 鄰域一致性：{_number(getattr(sensitivity, 'neighbour_consistency', None))}",
        ]
        for warning in getattr(sensitivity, "warnings", ()) or ():
            sensitivity_section.raw.append(f"- 警告：{warning}")
        sensitivity_section.summary = ["敏感度只讀既有 G3 實驗結果，未重新執行回測。"]
        sensitivity_section.reading = ["鄰域一致性低時，代表參數選擇對微小變動敏感。"]
    else:
        sensitivity_section.raw = ["未連結敏感度實驗。"]
        sensitivity_section.summary = ["本驗證沒有附帶的參數敏感度報告。"]
        sensitivity_section.reading = ["未做敏感度分析，因此不對參數穩健性作結論。"]

    walk = _Section("Walk-Forward Results")
    rows = []
    for fold in fold_items:
        is_value = (getattr(fold, "is_metrics", None) or {}).get(metric)
        oos_value = (getattr(fold, "oos_metrics", None) or {}).get(metric)
        gap = None
        if charts._finite(is_value) is not None and charts._finite(oos_value) is not None:  # noqa: SLF001
            gap = charts._finite(is_value) - charts._finite(oos_value)  # noqa: SLF001
        rows.append([fold.fold_no, _date(fold.train_start), _date(fold.train_end),
                     _date(fold.test_start), _date(fold.test_end),
                     _number(is_value), _number(oos_value), _number(gap),
                     getattr(fold, "status", "")])
    walk.raw = _table(["Fold", "訓練起", "訓練迄", "測試起", "測試迄",
                       f"IS {metric_label}", f"OOS {metric_label}", "IS−OOS", "狀態"], rows)
    summary_lines = [
        f"- OOS {metric_label} 平均：{_number(getattr(summary, 'oos_metric_mean', None))}",
        f"- OOS {metric_label} 中位數：{_number(getattr(summary, 'oos_metric_median', None))}",
        f"- IS−OOS 平均差：{_number(getattr(summary, 'is_oos_gap_mean', None))}",
        f"- OOS 正報酬比例：{_percent(getattr(summary, 'positive_oos_fraction', None))}",
        f"- 顯著 fold 數：{_number(getattr(summary, 'significant_folds', None))}",
        f"- 訓練變體總數：{_number(getattr(summary, 'trials', None))}",
    ]
    sig_rows = []
    for row in significance:
        sig_rows.append([getattr(row, "fold_no", MISSING),
                         _number(getattr(row, "observations", None)),
                         _number(getattr(row, "observed_mean", None)),
                         _number(getattr(row, "observed_sharpe", None)),
                         f"{_number(getattr(row, 'ci_low', None))} ～ "
                         f"{_number(getattr(row, 'ci_high', None))}",
                         _number(getattr(row, "p_value", None)),
                         _number(getattr(row, "adjusted_p", None)),
                         getattr(row, "note", "") or "",
                         f"{getattr(row, 'method', '')}／seed {getattr(row, 'seed', '')}"])
    if sig_rows:
        summary_lines.append("")
        summary_lines.extend(_table(["Fold", "n", "平均日報酬", "Sharpe", "95% CI",
                                     "p", "BH q", "備註", "方法"], sig_rows))
    for warning in getattr(summary, "warnings", ()) or ():
        summary_lines.append(f"- 警告：{warning}")
    walk.summary = summary_lines
    insufficient = [row for row in significance
                    if "insufficient_sample" in str(getattr(row, "note", ""))]
    walk.reading = [
        f"{len(fold_items)} 個 fold 的 OOS 指標如上；樣本不足的 fold 共 {len(insufficient)} 個，"
        "因此不宣稱統計顯著。"
        if insufficient else
        f"{len(fold_items)} 個 fold 的 OOS 指標如上；顯著性檢定結果見上表。"]

    limits = _Section("Limitations and Warnings")
    limits.raw = ["- 跨幣種比較不在本版本範圍（D-G11）。",
                  "- 圖表與報告只讀已保存資料，未重算任何指標。"]
    if insufficient:
        limits.raw.append(
            f"- {len(insufficient)} 個 fold 的 OOS 觀察值少於 30，"
            "p 值與 BH 校正不計算（insufficient_sample）。")
    if failed:
        limits.raw.append(f"- 失敗 fold：{len(failed)} 個，原因保留在 fold 資料中。")
    limits.summary = [f"- fold {len(fold_items)}；訓練變體 {_number(getattr(summary, 'trials', None))}"]
    limits.reading = [NO_ADVICE]

    return _render(TITLE_VALIDATION, str(getattr(study, "name", "")),
                   [objective, definition, versions_section, runtime_section,
                    coverage, space, runs_section, sensitivity_section, walk, limits])


__all__ = [
    "NOT_PROVIDED",
    "TITLE_EXPERIMENT",
    "TITLE_VALIDATION",
    "render_experiment_report",
    "render_validation_report",
]
