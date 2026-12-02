# -*- coding: utf-8 -*-
"""G3 data-driven experiment window (read/write through the application layer).

The window never touches the database itself: every read and write goes through
``fa.application.experiments``. Long operations (preflight, execution) run in a
worker thread and are cancellable; closing the window cancels them.
"""
from __future__ import annotations

import threading
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from fa.application import experiments as service
from fa.gui import research_canvas as drawing
from fa.gui.formatting import quality_grade_text
from fa.gui.theme import BG_CARD
from fa.gui.worker import WorkerBridge
from fa.reporting import research_charts as charts

LIST_COLUMNS = ("名稱", "狀態", "組合", "完成", "失敗", "建立時間")
LIST_WIDTHS = (240, 110, 70, 70, 70, 140)
RESULT_COLUMNS = ("組合", "狀態", "Sharpe", "CAGR", "MaxDD", "品質", "run_id", "錯誤")
RESULT_WIDTHS = (60, 90, 80, 90, 90, 70, 150, 260)

STATUS_TEXT = {
    "draft": "草稿",
    "ready": "可執行",
    "running": "執行中",
    "completed": "完成",
    "completed_with_warnings": "完成（有警告）",
    "cancelled": "已取消",
    "failed": "失敗",
    "pending": "待執行",
    "reused": "重用",
    "skipped": "已跳過",
}

AXIS_HELP = (
    "參數軸：每行 `軸名: 值1, 值2`\n"
    "可用：momentum_window、rebalance_frequency、rebalance_anchor、"
    "drift_threshold、target_weights"
)


def _status(value: str) -> str:
    return STATUS_TEXT.get(value, value)


def _stamp(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return value.astimezone().strftime("%Y-%m-%d %H:%M")
    except (AttributeError, ValueError):
        return str(value)


def _number(value: Any, digits: int = 3) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _percent(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:+.2f}%"
    except (TypeError, ValueError):
        return "—"


def list_rows(experiments: list[service.Experiment]) -> list[tuple[str, ...]]:
    return [
        (item.name, _status(item.status), str(item.total_variants),
         str(item.completed_variants), str(item.failed_variants),
         _stamp(item.created_at))
        for item in experiments
    ]


def result_rows(results: list[service.ExperimentResult]) -> list[tuple[str, ...]]:
    rows = []
    for item in results:
        metrics = item.metrics or {}
        rows.append((
            str(item.variant_no),
            _status(item.status),
            _number(metrics.get("sharpe")),
            _percent(metrics.get("cagr")),
            _percent(metrics.get("max_drawdown")),
            quality_grade_text(item.quality_grade) if item.quality_grade else "—",
            item.run_id or "—",
            item.error or "",
        ))
    return rows


def plan_lines(plan: service.ExperimentPlan) -> list[str]:
    lines = [f"共 {plan.total} 組"]
    lines.extend(f"・{warning}" for warning in plan.warnings)
    lines.extend(f"✗ {error}" for error in plan.errors)
    for variant in plan.variants[:10]:
        params = ", ".join(f"{key}={value}" for key, value in variant.params.items())
        lines.append(f"第 {variant.variant_no} 組：{params}")
    if plan.total > 10:
        lines.append(f"（僅顯示前 10 組，共 {plan.total} 組）")
    return lines


def parse_axes(text: str) -> tuple[service.ParameterAxis, ...]:
    """Parse the axis editor (``axis: v1, v2`` per line) into axes.

    ``target_weights`` uses ``;`` between weight vectors and ``,`` between
    tickers, e.g. ``target_weights: LLY=0.6, 0700=0.4; LLY=0.4, 0700=0.6``.
    """
    axes: list[service.ParameterAxis] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise service.ExperimentError(f"參數軸格式錯誤: {line}")
        name, _, values = line.partition(":")
        name = name.strip()
        if name == service.AXIS_TARGET_WEIGHTS:
            vectors = [part.strip() for part in values.split(";") if part.strip()]
            if not vectors:
                raise service.ExperimentError(f"參數軸沒有值: {name}")
            parsed: list[Any] = []
            for vector in vectors:
                pairs = {}
                for chunk in vector.split(","):
                    ticker, _, weight = chunk.partition("=")
                    if not weight:
                        raise service.ExperimentError(
                            f"權重格式錯誤（TICKER=WEIGHT）: {chunk}")
                    pairs[ticker.strip()] = float(weight)
                parsed.append(pairs)
            axes.append(service.ParameterAxis(name, tuple(parsed)))
            continue
        items = [part.strip() for part in values.split(",") if part.strip()]
        if not items:
            raise service.ExperimentError(f"參數軸沒有值: {name}")
        if name in (service.AXIS_MOMENTUM_WINDOW, service.AXIS_REBALANCE_ANCHOR):
            parsed = [int(item) for item in items]
        elif name == service.AXIS_DRIFT_THRESHOLD:
            parsed = [float(item) for item in items]
        else:
            parsed = items
        axes.append(service.ParameterAxis(name, tuple(parsed)))
    return tuple(axes)


def axes_text(axes: tuple[service.ParameterAxis, ...]) -> str:
    lines = []
    for axis in axes:
        if axis.name == service.AXIS_TARGET_WEIGHTS:
            values = "; ".join(
                ", ".join(f"{key}={value}" for key, value in sorted(item.items()))
                for item in axis.values)
            lines.append(f"{axis.name}: {values}")
        else:
            lines.append(f"{axis.name}: " + ", ".join(str(value) for value in axis.values))
    return "\n".join(lines)


def _preflight_work(reporter: Any, experiment_id: str,
                    repository_path: Any) -> Any:
    return service.preflight_experiment(experiment_id,
                                        repository_path=repository_path)


def _run_work(reporter: Any, experiment_id: str, repository_path: Any,
              cancel: Any) -> Any:
    return service.run_experiment(experiment_id,
                                  repository_path=repository_path,
                                  cancel=cancel)


def _bundle_work(reporter: Any, experiment_id: str,
                 repository_path: Any) -> Any:
    reporter.report("建立研究包…")
    from fa.application import research_reports
    return research_reports.export_research_bundle(
        "experiment", experiment_id, repository_path=repository_path)


def _report_work(reporter: Any, experiment_id: str,
                 repository_path: Any) -> Any:
    reporter.report("匯出研究報告…")
    from fa.application import research_reports
    return research_reports.export_experiment_report(
        experiment_id, repository_path=repository_path)


def _csv_work(reporter: Any, experiment_id: str, target_dir: Any,
              repository_path: Any, overwrite: bool) -> Any:
    reporter.report("整理變體結果…")
    from fa.application import experiments
    return experiments.export_results_csv(
        experiment_id, repository_path=repository_path,
        target_dir=target_dir, overwrite=overwrite)


class ExperimentWindow(tk.Toplevel):
    """Experiment list + draft editor + preflight/run + results."""

    def __init__(self, parent: tk.Misc, *, repository_path: Any = None,
                 service_module: Any = service, on_close: Callable[[], None] | None = None,
                 base_version_id: str | None = None) -> None:
        super().__init__(parent)
        self.title("研究實驗 — Fund Analyzer")
        self.geometry("980x720")
        self.service = service_module
        self.repository_path = repository_path
        self.on_close = on_close
        self.base_version_id = base_version_id
        self.worker = WorkerBridge(self)
        self._cancel = threading.Event()
        self._experiments: list[service.Experiment] = []
        self._selected: service.Experiment | None = None
        self._results: list[Any] = []
        self._closed = False
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    # -- layout ---------------------------------------------------------
    def _build(self) -> None:
        self.status_var = tk.StringVar(value="就緒")
        top = ttk.Frame(self, padding=6)
        top.pack(side="top", fill="x")
        ttk.Label(top, text="實驗").pack(side="left")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True, padx=(6, 0))

        self.list_tree = self._tree(left, LIST_COLUMNS, LIST_WIDTHS, height=8)
        self.list_tree.bind("<<TreeviewSelect>>", self._on_select)

        editor = ttk.LabelFrame(right, text="實驗設定", padding=6)
        editor.pack(fill="x")
        self.name_var = tk.StringVar()
        self.objective_var = tk.StringVar()
        self.start_var = tk.StringVar(value="2025-01-06")
        self.end_var = tk.StringVar(value="2025-02-28")
        self.benchmark_var = tk.StringVar()
        self.metric_var = tk.StringVar(value=service.DEFAULT_SELECTION_METRIC)
        self.max_runs_var = tk.StringVar(value=str(service.DEFAULT_MAX_RUNS))
        self.policy_var = tk.StringVar(value="continue_on_error")
        ttk.Label(editor, text="名稱").grid(row=0, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.name_var).grid(row=0, column=1, sticky="we")
        ttk.Label(editor, text="目標").grid(row=0, column=2, sticky="w")
        ttk.Entry(editor, textvariable=self.objective_var).grid(row=0, column=3, sticky="we")
        ttk.Label(editor, text="開始").grid(row=1, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.start_var).grid(row=1, column=1, sticky="we")
        ttk.Label(editor, text="結束").grid(row=1, column=2, sticky="w")
        ttk.Entry(editor, textvariable=self.end_var).grid(row=1, column=3, sticky="we")
        ttk.Label(editor, text="基準").grid(row=2, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.benchmark_var).grid(row=2, column=1, sticky="we")
        ttk.Label(editor, text="指標").grid(row=2, column=2, sticky="w")
        ttk.Combobox(editor, textvariable=self.metric_var, state="readonly",
                     values=list(service.SELECTION_METRICS)).grid(row=2, column=3, sticky="we")
        ttk.Label(editor, text="最多組合").grid(row=3, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.max_runs_var, width=8).grid(row=3, column=1, sticky="w")
        ttk.Label(editor, text="失敗策略").grid(row=3, column=2, sticky="w")
        ttk.Combobox(editor, textvariable=self.policy_var, state="readonly",
                     values=list(service.POLICIES)).grid(row=3, column=3, sticky="we")
        for column in (1, 3):
            editor.columnconfigure(column, weight=1)

        ttk.Label(editor, text=AXIS_HELP, justify="left").grid(
            row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.axes_text = tk.Text(editor, height=4, wrap="none")
        self.axes_text.grid(row=5, column=0, columnspan=4, sticky="we")
        self.axes_text.insert("1.0", "drift_threshold: 0.0, 0.05")

        buttons = ttk.Frame(right)
        buttons.pack(fill="x", pady=4)
        self.new_button = ttk.Button(buttons, text="新增草稿", command=self.create_draft)
        self.new_button.pack(side="left")
        self.save_button = ttk.Button(buttons, text="儲存草稿", command=self.save_draft)
        self.save_button.pack(side="left", padx=4)
        self.preview_button = ttk.Button(buttons, text="預覽組合", command=self.preview)
        self.preview_button.pack(side="left")
        self.preflight_button = ttk.Button(buttons, text="預檢", command=self.preflight)
        self.preflight_button.pack(side="left", padx=4)
        self.run_button = ttk.Button(buttons, text="執行", command=self.run)
        self.run_button.pack(side="left")
        self.cancel_button = ttk.Button(buttons, text="取消執行", command=self.cancel_run,
                                        state="disabled")
        self.cancel_button.pack(side="left", padx=4)
        self.delete_button = ttk.Button(buttons, text="刪除草稿", command=self.delete_draft)
        self.delete_button.pack(side="left")

        self.tabs = ttk.Notebook(right)
        self.tabs.pack(fill="both", expand=True, pady=(4, 0))
        results_tab = ttk.Frame(self.tabs)
        self.tabs.add(results_tab, text="結果")
        results_bar = ttk.Frame(results_tab)
        results_bar.pack(fill="x", pady=(0, 2))
        self._export_csv_button = ttk.Button(
            results_bar, text="匯出 CSV", command=self.export_csv)
        self._export_csv_button.pack(side="right")
        self.detail_text = tk.Text(results_tab, height=4, wrap="word")
        self.detail_text.pack(fill="x", pady=(0, 2))
        self.results_tree = self._tree(results_tab, RESULT_COLUMNS, RESULT_WIDTHS, height=8)

        visual_tab = ttk.Frame(self.tabs)
        self.tabs.add(visual_tab, text="視覺化")
        self._build_visualisation(visual_tab)

        sensitivity_tab = ttk.Frame(self.tabs)
        self.tabs.add(sensitivity_tab, text="敏感度")
        self._build_sensitivity(sensitivity_tab)

        bottom = ttk.Frame(self, padding=6)
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="重新整理", command=self.refresh).pack(side="left")
        ttk.Button(bottom, text="關閉", command=self.close).pack(side="right")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left", padx=8)

    @staticmethod
    def _tree(parent: tk.Misc, columns: tuple[str, ...],
              widths: tuple[int, ...], *, height: int) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, pady=(4, 0))
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=height)
        for name, width in zip(columns, widths):
            tree.heading(name, text=name)
            tree.column(name, width=width, anchor="w", stretch=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    # -- helpers --------------------------------------------------------
    def _say(self, text: str) -> None:
        self.status_var.set(text)

    def _dates(self) -> tuple[date, date]:
        try:
            start = date.fromisoformat(self.start_var.get().strip())
            end = date.fromisoformat(self.end_var.get().strip())
        except ValueError as exc:
            raise service.ExperimentError(f"日期格式錯誤（YYYY-MM-DD）: {exc}") from exc
        if end < start:
            raise service.ExperimentError("結束日期早於開始日期")
        return start, end

    def _base_version(self) -> str:
        if self.base_version_id:
            return self.base_version_id
        if self._selected is not None:
            return self._selected.base_version_id
        from fa.application import strategies as strategy_service
        saved = strategy_service.list_strategies(repository_path=self.repository_path)
        for item in saved:
            if item.current_version_id:
                return item.current_version_id
        raise service.ExperimentError("沒有可用的策略版本，請先在策略視窗儲存")

    def _definition(self) -> service.ExperimentDefinition:
        start, end = self._dates()
        return service.ExperimentDefinition(
            name=self.name_var.get(),
            objective=self.objective_var.get(),
            base_version_id=self._base_version(),
            evaluation_start=start,
            evaluation_end=end,
            parameter_space=parse_axes(self.axes_text.get("1.0", "end")),
            benchmark=self.benchmark_var.get() or None,
            selection_metric=self.metric_var.get(),
            max_runs=int(self.max_runs_var.get() or service.DEFAULT_MAX_RUNS),
            policy=self.policy_var.get(),
        )

    # -- actions --------------------------------------------------------
    def refresh(self) -> None:
        try:
            self._experiments = self.service.list_experiments(
                repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            self._say(f"讀取實驗失敗：{exc}")
            return
        self.list_tree.delete(*self.list_tree.get_children())
        for experiment, row in zip(self._experiments,
                                   list_rows(self._experiments)):
            self.list_tree.insert("", "end", iid=experiment.experiment_id,
                                  values=row)
        self._say(f"{len(self._experiments)} 個實驗")

    def _on_select(self, _event: Any = None) -> None:
        selection = self.list_tree.selection()
        if not selection:
            return
        target = selection[0]
        self._selected = next((item for item in self._experiments
                               if item.experiment_id == target), None)
        if self._selected is None:
            return
        item = self._selected
        self.name_var.set(item.name)
        self.objective_var.set(item.objective)
        self.start_var.set(item.evaluation_start.isoformat())
        self.end_var.set(item.evaluation_end.isoformat())
        self.benchmark_var.set(item.benchmark or "")
        self.metric_var.set(item.selection_metric)
        self.max_runs_var.set(str(item.max_runs))
        self.policy_var.set(item.policy)
        self.axes_text.delete("1.0", "end")
        self.axes_text.insert("1.0", axes_text(item.parameter_space))
        self._load_results(item.experiment_id)
        errors = (item.preflight or {}).get("errors") or []
        warnings = (item.preflight or {}).get("warnings") or []
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", "\n".join([
            f"狀態：{_status(item.status)}",
            f"基礎版本：{item.base_version_id}",
            f"組合：{item.total_variants}（完成 {item.completed_variants}，"
            f"失敗 {item.failed_variants}）",
            *[f"✗ {error}" for error in errors],
            *[f"・{warning}" for warning in warnings],
        ]))

    def _load_results(self, experiment_id: str) -> None:
        self.results_tree.delete(*self.results_tree.get_children())
        try:
            results = self.service.experiment_results(
                experiment_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self._say(f"讀取結果失敗：{exc}")
            return
        for row in result_rows(results):
            self.results_tree.insert("", "end", values=row)
        self._results = list(results)
        try:
            self.draw_visualisation()
        except Exception as exc:  # noqa: BLE001 - a chart must never break the window
            self.visual_note.set(f"繪製失敗：{exc}")

    def create_draft(self) -> None:
        try:
            experiment = self.service.create_experiment(
                self._definition(), repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self._say(f"建立失敗：{exc}")
            return
        self.base_version_id = experiment.base_version_id
        self.refresh()
        self.list_tree.selection_set(experiment.experiment_id)
        self._say(f"已建立草稿：{experiment.name}")

    def save_draft(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        start, end = self._dates()
        try:
            self.service.update_experiment(
                self._selected.experiment_id,
                name=self.name_var.get(),
                objective=self.objective_var.get(),
                parameter_space=parse_axes(self.axes_text.get("1.0", "end")),
                evaluation_start=start,
                evaluation_end=end,
                benchmark=self.benchmark_var.get() or None,
                selection_metric=self.metric_var.get(),
                max_runs=int(self.max_runs_var.get() or service.DEFAULT_MAX_RUNS),
                policy=self.policy_var.get(),
                repository_path=self.repository_path,
            )
        except Exception as exc:  # noqa: BLE001
            self._say(f"儲存失敗：{exc}")
            return
        self.refresh()
        self._say("已更新草稿")

    def preview(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        try:
            plan = self.service.plan_experiment(
                self._selected.experiment_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self._say(f"預覽失敗：{exc}")
            return
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", "\n".join(plan_lines(plan)))
        self._say("組合預覽完成" if plan.ok else "組合預覽有錯誤")

    def preflight(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        experiment_id = self._selected.experiment_id
        self._submit(
            _preflight_work, (experiment_id, self.repository_path),
            self._on_preflight, "預檢中…")

    def run(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        if self._selected.status != "ready":
            self._say("只有「可執行」的實驗可以執行（請先預檢）")
            return
        if not messagebox.askyesno(
                "執行實驗",
                f"將依序執行 {self._selected.total_variants} 組回測，"
                "每組都會寫入一筆回測紀錄。\n\n確定要執行嗎？"):
            self._say("已取消：未執行")
            return
        experiment_id = self._selected.experiment_id
        self._cancel.clear()
        self.run_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self._submit(
            _run_work, (experiment_id, self.repository_path, self._cancel),
            self._on_run, "執行中…")

    def cancel_run(self) -> None:
        self._cancel.set()
        self._say("已送出取消請求，正在結束目前的組合…")

    def delete_draft(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        if not messagebox.askyesno("刪除草稿",
                                   "只會刪除草稿；已預檢或已執行的實驗不會被刪除。"):
            return
        try:
            self.service.delete_experiment(
                self._selected.experiment_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self._say(f"刪除失敗：{exc}")
            return
        self._selected = None
        self.refresh()
        self._say("已刪除草稿")

    # -- worker plumbing ------------------------------------------------
    def _submit(self, work: Callable[..., Any], args: tuple[Any, ...],
                on_result: Callable[[bool, Any], None], busy_text: str,
                on_progress: Callable[[str], None] | None = None) -> None:
        if self.worker.is_running:
            self._say("目前有工作在執行，請稍候")
            return
        self._say(busy_text)
        if self.worker.is_running:
            return
        if on_progress is None:
            on_progress = self._on_progress
        self.worker.submit(work, *args, on_progress=on_progress,
                           on_result=on_result)

    def _on_progress(self, message: str) -> None:
        if not self._closed:
            self._say(f"進行中：{message}")

    def _on_preflight(self, ok: bool, payload: Any) -> None:
        if not ok:
            self._say(f"預檢失敗：{payload}")
            return
        experiment = payload
        self.refresh()
        self.list_tree.selection_set(experiment.experiment_id)
        self._on_select()
        self._say(f"預檢完成：{_status(experiment.status)}")

    def _on_run(self, ok: bool, payload: Any) -> None:
        self.run_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        if not ok:
            self._say(f"實驗失敗：{payload}")
            return
        experiment = payload
        self.refresh()
        self.list_tree.selection_set(experiment.experiment_id)
        self._on_select()
        self._say(f"實驗結束：{_status(experiment.status)}")

    # -- G5 visualisation ----------------------------------------------
    def _axes(self) -> list[str]:
        if self._selected is None:
            return []
        return [axis.name for axis in self._selected.parameter_space]

    def _build_visualisation(self, parent: tk.Misc) -> None:
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=2)
        ttk.Label(bar, text="指標").pack(side="left")
        self.chart_metric_var = tk.StringVar(value="sharpe")
        ttk.Combobox(bar, textvariable=self.chart_metric_var, state="readonly",
                     width=12,
                     values=list(charts.CHART_METRICS)).pack(side="left", padx=4)
        ttk.Label(bar, text="參數軸").pack(side="left")
        self.chart_axis_var = tk.StringVar(value="")
        self.chart_axis_box = ttk.Combobox(bar, textvariable=self.chart_axis_var,
                                          state="readonly", width=20)
        self.chart_axis_box.pack(side="left", padx=4)
        ttk.Button(bar, text="繪製", command=self.draw_visualisation).pack(side="left")
        exports = ttk.Frame(parent)
        exports.pack(fill="x", pady=(0, 2))
        self._export_bundle_button = ttk.Button(
            exports, text="匯出研究包", command=self.export_bundle)
        self._export_bundle_button.pack(side="right")
        self._export_report_button = ttk.Button(
            exports, text="匯出研究報告", command=self.export_report)
        self._export_report_button.pack(side="right", padx=4)
        self.visual_canvas = tk.Canvas(parent, width=drawing.WIDTH,
                                       height=drawing.HEIGHT, background=BG_CARD,
                                       highlightthickness=0)
        self.visual_canvas.pack(fill="both", expand=True, padx=2, pady=2)
        self.visual_note = tk.StringVar(value="選一個實驗後按「繪製」。")
        ttk.Label(parent, textvariable=self.visual_note,
                  anchor="w").pack(fill="x")

    def _build_sensitivity(self, parent: tk.Misc) -> None:
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=2)
        ttk.Label(bar, text="指標").pack(side="left")
        self.sens_metric_var = tk.StringVar(value="sharpe")
        ttk.Combobox(bar, textvariable=self.sens_metric_var, state="readonly",
                     width=12,
                     values=list(charts.CHART_METRICS)).pack(side="left", padx=4)
        ttk.Label(bar, text="X 軸").pack(side="left")
        self.sens_x_var = tk.StringVar(value="")
        self.sens_x_box = ttk.Combobox(bar, textvariable=self.sens_x_var,
                                       state="readonly", width=16)
        self.sens_x_box.pack(side="left", padx=4)
        ttk.Label(bar, text="Y 軸").pack(side="left")
        self.sens_y_var = tk.StringVar(value="")
        self.sens_y_box = ttk.Combobox(bar, textvariable=self.sens_y_var,
                                       state="readonly", width=16)
        self.sens_y_box.pack(side="left", padx=4)
        ttk.Button(bar, text="繪製", command=self.draw_sensitivity).pack(side="left")
        self.sens_canvas = tk.Canvas(parent, width=drawing.WIDTH,
                                     height=drawing.HEIGHT // 2, background=BG_CARD,
                                     highlightthickness=0)
        self.sens_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 0))
        self.heat_canvas = tk.Canvas(parent, width=drawing.WIDTH,
                                     height=drawing.HEIGHT, background=BG_CARD,
                                     highlightthickness=0)
        self.heat_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 0))
        self.sens_note = tk.StringVar(value="")
        ttk.Label(parent, textvariable=self.sens_note,
                  anchor="w").pack(fill="x")

    def draw_visualisation(self) -> None:
        if not self._results:
            self.visual_note.set("目前沒有可繪製的結果。")
            drawing.draw_scatter(self.visual_canvas, charts.experiment_scatter(
                (), axis="", metric="sharpe"))
            return
        axes = self._axes() or list(charts.AXIS_LABELS)
        self.chart_axis_box.configure(values=axes)
        axis = self.chart_axis_var.get() or axes[0]
        self.chart_axis_var.set(axis)
        series = charts.experiment_scatter(
            self._results, axis=axis, metric=self.chart_metric_var.get())
        items = drawing.draw_scatter(self.visual_canvas, series)
        label = charts.METRIC_LABELS.get(series.metric, series.metric)
        self.visual_note.set(
            f"{series.axis} × {label}：{items} 個變體；失敗 {series.failed_count}／"
            f"缺值 {series.missing_count}（失敗與缺值不會被隱藏）")

    def draw_sensitivity(self) -> None:
        if not self._results:
            self.sens_note.set("目前沒有可繪製的結果。")
            drawing.draw_scatter(self.sens_canvas, charts.experiment_scatter(
                (), axis="", metric="sharpe"))
            self.heat_canvas.delete("all")
            return
        axes = self._axes()
        self.sens_x_box.configure(values=axes or ["—"])
        self.sens_y_box.configure(values=axes or ["—"])
        if len(axes) < 2:
            self.sens_x_var.set(axes[0] if axes else "—")
            self.sens_y_var.set(axes[0] if axes else "—")
            drawing.draw_scatter(self.sens_canvas, charts.experiment_scatter(
                self._results, axis=self.sens_x_var.get(),
                metric=self.sens_metric_var.get()))
            self.heat_canvas.delete("all")
            self.sens_note.set("需要兩個參數軸才能畫熱圖；目前只有單軸。")
            return
        x_axis = self.sens_x_var.get() if self.sens_x_var.get() in axes else axes[0]
        y_axis = self.sens_y_var.get() if self.sens_y_var.get() in axes else axes[1]
        if x_axis == y_axis:
            y_axis = next(name for name in axes if name != x_axis)
        self.sens_x_var.set(x_axis)
        self.sens_y_var.set(y_axis)
        metric = self.sens_metric_var.get()
        scatter = charts.experiment_scatter(self._results, axis=x_axis, metric=metric)
        drawing.draw_scatter(self.sens_canvas, scatter)
        try:
            grid = charts.experiment_heatmap(self._results, x_axis=x_axis,
                                             y_axis=y_axis, metric=metric)
        except ValueError as exc:
            drawing.draw_heatmap(self.heat_canvas, charts.experiment_heatmap(
                (), x_axis="x", y_axis="y", metric=metric))
            self.sens_note.set(str(exc))
            return
        drawing.draw_heatmap(self.heat_canvas, grid)
        self.sens_note.set(
            f"{y_axis} × {x_axis}：{len(grid.cells)} 格；灰色格 = 無資料／失敗；"
            "紅點 = 該格含失敗變體")

    def _set_exports_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for name in ("_export_bundle_button", "_export_report_button",
                     "_export_csv_button"):
            button = getattr(self, name, None)
            if button is not None:
                button.configure(state=state)

    def export_report(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        self._set_exports_enabled(False)
        self._submit(
            _report_work, (self._selected.experiment_id, self.repository_path),
            self._on_report, "匯出研究報告…")

    def _on_report(self, ok: bool, payload: Any) -> None:
        self._set_exports_enabled(True)
        if not ok:
            detail = (f"{type(payload).__name__}: {payload}"
                      if isinstance(payload, BaseException) else str(payload))
            self._say(f"匯出失敗：{detail}")
            return
        self._say(f"已匯出研究報告：{payload}")

    def export_csv(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        experiment_id = self._selected.experiment_id
        try:
            path = self.service.results_csv_path(experiment_id)
        except Exception as exc:  # noqa: BLE001 - status line only
            self._say(f"匯出 CSV 失敗：{type(exc).__name__}: {exc}")
            return
        overwrite = False
        if Path(path).exists():
            if not messagebox.askyesno("覆寫 CSV", f"{path} 已存在，要覆寫嗎？"):
                self._say("已取消：未覆寫")
                return
            overwrite = True
        self._set_exports_enabled(False)
        self._submit(
            _csv_work,
            (experiment_id, None, self.repository_path, overwrite),
            self._on_csv, "匯出 CSV…")

    def _on_csv(self, ok: bool, payload: Any) -> None:
        self._set_exports_enabled(True)
        if not ok:
            detail = (f"{type(payload).__name__}: {payload}"
                      if isinstance(payload, BaseException) else str(payload))
            self._say(f"匯出 CSV 失敗：{detail}")
            return
        self._say(f"已匯出 CSV：{payload}")

    def export_bundle(self) -> None:
        if self._selected is None:
            self._say("請先選擇一個實驗")
            return
        self._set_exports_enabled(False)
        self._submit(
            _bundle_work, (self._selected.experiment_id, self.repository_path),
            self._on_bundle, "建立研究包…")

    def _on_bundle(self, ok: bool, payload: Any) -> None:
        self._set_exports_enabled(True)
        if not ok:
            detail = (f"{type(payload).__name__}: {payload}"
                      if isinstance(payload, BaseException) else str(payload))
            self._say(f"研究包失敗：{detail}")
            return
        self._say(f"已建立研究包：{payload}")

    # -- lifetime -------------------------------------------------------
    def close(self, timeout: float = 2.0) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancel.set()
        try:
            self.worker.close()
        finally:
            if self.on_close is not None:
                self.on_close()
            self.destroy()
