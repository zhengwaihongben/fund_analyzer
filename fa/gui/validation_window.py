# -*- coding: utf-8 -*-
"""策略驗證視窗：walk-forward 研究的建立、預檢、執行與結果檢視。

這是研究結果的唯讀展示層：fold 指標、顯著性、摘要與靈敏度數字全部由
:mod:`fa.application.validation` 算出後回傳，視窗本身不做統計、不寫檔案，
也不自行開啟資料庫連線。它唯一的「寫入」動作是呼叫 service 建立／更新草稿、
執行研究，以及匯出研究包／報告。

The window only talks to :mod:`fa.application.validation` (and the read-only
sensitivity helper); it never opens a database handle itself.
"""
from __future__ import annotations

import threading
import tkinter as tk
from datetime import date
from tkinter import messagebox, ttk
from typing import Any, Callable, Iterable, Mapping

from fa.application import experiments as experiment_service
from fa.application import validation as service
from fa.gui import research_canvas as drawing
from fa.gui.experiment_window import axes_text, parse_axes
from fa.gui.formatting import MISSING, number, pct
from fa.gui.theme import BG_CARD
from fa.gui.worker import WorkerBridge
from fa.reporting import research_charts as charts

LIST_COLUMNS = ("名稱", "狀態", "Fold", "完成", "失敗", "建立時間")
LIST_WIDTHS = (180, 110, 60, 60, 60, 140)
FOLD_COLUMNS = ("Fold", "訓練", "測試", "狀態", "選定參數", "IS", "OOS",
                "OOS−IS", "品質", "異常")
FOLD_WIDTHS = (50, 190, 190, 70, 160, 80, 80, 80, 70, 60)
SIG_COLUMNS = ("Fold", "樣本", "日報酬均值", "p", "BH p", "備註")
SIG_WIDTHS = (50, 60, 110, 80, 80, 160)
SENS_COLUMNS = ("實驗", "指標", "變體", "最小", "最大", "標準差",
                "上四分位", "鄰近一致", "警告")
SENS_WIDTHS = (150, 80, 60, 70, 70, 70, 80, 80, 220)
PREVIEW_COLUMNS = ("Fold", "訓練起", "訓練迄", "測試起", "測試迄")

STATUS_TEXT = {
    "draft": "草稿",
    "ready": "可執行",
    "running": "執行中",
    "completed": "完成",
    "completed_with_warnings": "完成（有警告）",
    "failed": "失敗",
    "cancelled": "已取消",
    "pending": "待執行",
    "completed_partial": "部分完成",
}
DEFAULT_AXES = "drift_threshold: 0.0, 0.05"


def _status(value: Any) -> str:
    text = str(value or "")
    return STATUS_TEXT.get(text, text or MISSING)


def _stamp(value: Any) -> str:
    if value is None:
        return MISSING
    try:
        return value.strftime("%Y-%m-%d %H:%M")
    except AttributeError:
        return str(value)


def _day(value: Any) -> str:
    if value is None:
        return MISSING
    try:
        return value.isoformat()
    except AttributeError:
        return str(value)


def _number(value: Any, digits: int = 3) -> str:
    if value is None:
        return MISSING
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return MISSING


def _percent(value: Any) -> str:
    return pct(value, signed=True)


def _params(params: Mapping[str, Any] | None) -> str:
    if not params:
        return MISSING
    return ", ".join(f"{key}={value}" for key, value in sorted(params.items()))


def list_rows(studies: Iterable[Any]) -> list[tuple[str, ...]]:
    rows = []
    for study in studies:
        rows.append((
            study.name, _status(study.status), str(study.total_folds),
            str(study.completed_folds), str(study.failed_folds),
            _stamp(study.created_at),
        ))
    return rows


def preview_rows(plans: Iterable[Any]) -> list[tuple[str, ...]]:
    return [(str(plan.fold_no), _day(plan.train_start), _day(plan.train_end),
             _day(plan.test_start), _day(plan.test_end)) for plan in plans]


def fold_rows(folds: Iterable[Any]) -> list[tuple[str, ...]]:
    rows = []
    for fold in folds:
        is_metric = fold.is_metrics.get("sharpe") if fold.is_metrics else None
        oos_metric = fold.oos_metrics.get("sharpe") if fold.oos_metrics else None
        gap = None
        if is_metric is not None and oos_metric is not None:
            gap = oos_metric - is_metric
        rows.append((
            str(fold.fold_no),
            f"{_day(fold.train_start)} → {_day(fold.train_end)}",
            f"{_day(fold.test_start)} → {_day(fold.test_end)}",
            _status(fold.status), _params(fold.selected_params),
            _number(is_metric), _number(oos_metric), _number(gap),
            str(fold.coverage.get("grade") or MISSING), MISSING,
        ))
    return rows


def significance_rows(rows: Iterable[Any]) -> list[tuple[str, ...]]:
    out = []
    for row in rows:
        out.append((
            str(row.fold_no), str(row.observations), _number(row.observed_mean, 5),
            _number(row.p_value, 4), _number(row.adjusted_p, 4),
            row.note or MISSING,
        ))
    return out


def sensitivity_rows(report: Any | None) -> list[tuple[str, ...]]:
    if report is None:
        return []
    warnings = "；".join(report.warnings) if report.warnings else MISSING
    return [(
        report.experiment_id[:12] + "…", report.metric, str(report.variants),
        _number(report.metric_min), _number(report.metric_max),
        _number(report.metric_std), _percent(report.top_quartile_fraction),
        _percent(report.neighbour_consistency), warnings,
    )]


def summary_lines(summary: Any) -> list[str]:
    if summary is None:
        return ["尚未執行"]
    return [
        f"Fold 數：{summary.folds}（完成 {summary.completed}，失敗 {summary.failed}）",
        f"OOS 指標均值：{_number(summary.oos_metric_mean)}",
        f"OOS 指標中位數：{_number(summary.oos_metric_median)}",
        f"IS − OOS 均值差：{_number(summary.is_oos_gap_mean)}",
        f"正報酬 OOS 比例：{_percent(summary.positive_oos_fraction)}",
        f"顯著 fold：{summary.significant_folds}／{summary.folds}",
        f"訓練變體總數：{summary.trials}",
        f"最低資料覆蓋：{_percent(summary.coverage_min)}",
        "警告：" + ("；".join(summary.warnings) if summary.warnings
                   else "無"),
    ]


def _preflight_work(reporter: Any, study_id: str, repository_path: Any) -> Any:
    reporter.report("預檢中…")
    return service.preflight_validation_study(
        study_id, repository_path=repository_path,
        progress=lambda *args: reporter.report(f"預檢 fold {args[0]}…"))


def _run_work(reporter: Any, study_id: str, repository_path: Any,
              cancel: threading.Event) -> Any:
    reporter.report("執行中…")
    return service.run_validation_study(
        study_id, repository_path=repository_path, cancel=cancel,
        progress=lambda *args: reporter.report(f"處理 fold {args[0]}…"))


def _bundle_work(reporter: Any, study_id: str, repository_path: Any) -> Any:
    reporter.report("建立研究包…")
    from fa.application import research_reports
    return research_reports.export_research_bundle(
        "validation", study_id, repository_path=repository_path)


class ValidationWindow(tk.Toplevel):
    def __init__(self, parent: tk.Misc, *,
                 repository_path: Any = None,
                 base_version_id: str | None = None,
                 on_close: Callable[[], None] | None = None,
                 service_module: Any = service) -> None:
        super().__init__(parent)
        self.title("策略驗證 — Fund Analyzer")
        self.geometry("1180x760")
        self.service = service_module
        self.repository_path = repository_path
        self.base_version_id = base_version_id
        self.on_close = on_close
        self._closed = False
        self._pending = False
        self._cancel = threading.Event()
        self._studies: list[Any] = []
        self._selected: Any = None
        self._folds: list[Any] = []
        self.status_var = tk.StringVar(value="待命")
        self.worker = WorkerBridge(self)
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    # -- layout ---------------------------------------------------------
    def _build(self) -> None:
        outer = ttk.Frame(self, padding=6)
        outer.pack(fill="both", expand=True)
        left = ttk.Frame(outer)
        left.pack(side="left", fill="both", expand=True)
        right = ttk.Frame(outer, width=420)
        right.pack(side="left", fill="y", padx=(8, 0))
        right.pack_propagate(False)

        self.tree = ttk.Treeview(left, columns=LIST_COLUMNS, show="headings",
                                 height=12, selectmode="browse")
        for column, width in zip(LIST_COLUMNS, LIST_WIDTHS):
            self.tree.heading(column, text=column)
            self.tree.column(column, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._on_select())

        self.notebook = ttk.Notebook(left)
        self.notebook.pack(fill="both", expand=True, pady=(6, 0))
        self.fold_tree = self._tree_tab(self.notebook, "Fold 結果",
                                        FOLD_COLUMNS, FOLD_WIDTHS)
        self.summary_text = self._text_tab(self.notebook, "摘要", height=10)
        self.sig_tree = self._tree_tab(self.notebook, "顯著性", SIG_COLUMNS,
                                       SIG_WIDTHS)
        self.sens_tree = self._tree_tab(self.notebook, "靈敏度", SENS_COLUMNS,
                                        SENS_WIDTHS)

        walk = ttk.Frame(self.notebook)
        self.notebook.add(walk, text="Walk-Forward")
        toolbar = ttk.Frame(walk)
        toolbar.pack(fill="x", pady=2)
        ttk.Label(toolbar, text="指標").pack(side="left")
        self.walk_metric_var = tk.StringVar(value="sharpe")
        ttk.Combobox(toolbar, textvariable=self.walk_metric_var, state="readonly",
                     width=12,
                     values=list(experiment_service.SELECTION_METRICS)
                     ).pack(side="left", padx=4)
        ttk.Button(toolbar, text="重繪",
                   command=self.draw_walk_forward).pack(side="left")
        exports = ttk.Frame(walk)
        exports.pack(fill="x", pady=(0, 2))
        ttk.Button(exports, text="匯出研究包",
                   command=self.export_bundle).pack(side="right")
        ttk.Button(exports, text="匯出研究報告",
                   command=self.export_report).pack(side="right", padx=4)
        self.timeline_canvas = tk.Canvas(walk, width=640, height=150,
                                         background=BG_CARD, highlightthickness=0)
        self.timeline_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 0))
        self.is_oos_canvas = tk.Canvas(walk, width=640, height=220,
                                       background=BG_CARD, highlightthickness=0)
        self.is_oos_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 0))
        self.walk_note = tk.StringVar(value="")
        ttk.Label(walk, textvariable=self.walk_note,
                  anchor="w").pack(fill="x")
        self.walk_text = tk.Text(walk, height=6, wrap="word")
        self.walk_text.pack(fill="x", padx=2, pady=(0, 2))
        self.walk_text.configure(state="disabled")

        box = ttk.LabelFrame(right, text="驗證設定", padding=6)
        box.pack(fill="x")
        self.name_var = tk.StringVar()
        self.start_var = tk.StringVar(value=date.today().isoformat())
        self.end_var = tk.StringVar(value=date.today().isoformat())
        self.benchmark_var = tk.StringVar()
        self.metric_var = tk.StringVar(value="sharpe")
        self.train_var = tk.StringVar(value="126")
        self.test_var = tk.StringVar(value="21")
        self.step_var = tk.StringVar(value="")
        self.anchored_var = tk.BooleanVar(value=False)
        entries = (("名稱", self.name_var), ("開始", self.start_var),
                   ("結束", self.end_var), ("基準", self.benchmark_var),
                   ("訓練交易日", self.train_var), ("測試交易日", self.test_var),
                   ("步進（空白＝測試長度）", self.step_var))
        for row, (label, var) in enumerate(entries):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w")
            ttk.Entry(box, textvariable=var, width=24).grid(
                row=row, column=1, sticky="we", pady=1)
        ttk.Label(box, text="評估指標").grid(row=0, column=2, sticky="w")
        ttk.Combobox(box, textvariable=self.metric_var, width=14,
                     state="readonly",
                     values=list(self.service.experiment_service.SELECTION_METRICS)
                     ).grid(row=0, column=3, sticky="we")
        ttk.Checkbutton(box, text="錨定訓練起點", variable=self.anchored_var
                        ).grid(row=1, column=2, columnspan=2, sticky="w")
        ttk.Label(box, text="參數軸（每行 軸名: 值1, 值2；target_weights 用 ;）"
                  ).grid(row=7, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.axes_text = tk.Text(box, height=4, width=44)
        self.axes_text.insert("1.0", DEFAULT_AXES)
        self.axes_text.grid(row=8, column=0, columnspan=4, sticky="we")

        buttons = ttk.Frame(right)
        buttons.pack(fill="x", pady=6)
        ttk.Button(buttons, text="新增草稿", command=self.create_draft
                   ).pack(side="left")
        ttk.Button(buttons, text="儲存草稿", command=self.save_draft
                   ).pack(side="left", padx=4)
        ttk.Button(buttons, text="預覽 folds", command=self.preview
                   ).pack(side="left")
        ttk.Button(buttons, text="預檢", command=self.preflight
                   ).pack(side="left", padx=4)
        ttk.Button(buttons, text="執行", command=self.run).pack(side="left")
        ttk.Button(buttons, text="取消執行", command=self.cancel_run
                   ).pack(side="left", padx=4)

        self.detail_text = tk.Text(right, height=8)
        self.detail_text.pack(fill="x")
        self.sens_button = ttk.Button(right, text="靈敏度：使用選取的實驗",
                                      command=self.load_sensitivity)
        self.sens_button.pack(fill="x", pady=(4, 0))

        bottom = ttk.Frame(self, padding=(6, 0, 6, 6))
        bottom.pack(fill="x")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")
        ttk.Button(bottom, text="關閉", command=self.close).pack(side="right")

    def _tree_tab(self, notebook: ttk.Notebook, title: str,
                  columns: tuple[str, ...], widths: tuple[int, ...]
                  ) -> ttk.Treeview:
        frame = ttk.Frame(notebook)
        notebook.add(frame, text=title)
        tree = ttk.Treeview(frame, columns=columns, show="headings")
        for column, width in zip(columns, widths):
            tree.heading(column, text=column)
            tree.column(column, width=width, anchor="w")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        return tree

    def _text_tab(self, notebook: ttk.Notebook, title: str,
                  *, height: int = 8) -> tk.Text:
        frame = ttk.Frame(notebook)
        notebook.add(frame, text=title)
        text = tk.Text(frame, height=height, wrap="none")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        return text

    # -- workers --------------------------------------------------------
    def _busy(self) -> bool:
        return self._pending or self.worker.is_running

    def _submit(self, work: Callable[..., Any], args: tuple[Any, ...],
                on_result: Callable[[bool, Any], None],
                busy_text: str = "工作中…") -> None:
        if self._busy():
            self.status_var.set("目前有工作進行中，請稍候")
            return
        self._pending = True
        self.status_var.set(busy_text)

        def done(ok: bool, payload: Any) -> None:
            self._pending = False
            on_result(ok, payload)

        self.worker.submit(work, *args, on_result=done)

    # -- data -----------------------------------------------------------
    def refresh(self, study_id: str | None = None) -> None:
        try:
            studies = self.service.list_validation_studies(
                repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001 - shown in the status line
            self.status_var.set(f"讀取失敗：{exc}")
            return
        self._studies = list(studies)
        self._fill(self.tree, list_rows(self._studies))
        if study_id:
            for index, study in enumerate(self._studies):
                if study.study_id == study_id:
                    item = self.tree.get_children()[index]
                    self.tree.selection_set(item)
                    self._selected = study
                    self._load_detail(study)
                    break
        else:
            self.status_var.set(f"{len(self._studies)} 個驗證研究")

    @staticmethod
    def _fill(tree: ttk.Treeview, rows: Iterable[Iterable[Any]]) -> None:
        tree.delete(*tree.get_children())
        for row in rows:
            tree.insert("", "end", values=tuple(row))

    def _on_select(self) -> None:
        selection = self.tree.selection()
        if not selection:
            self._selected = None
            return
        index = self.tree.index(selection[0])
        if index >= len(self._studies):
            return
        self._selected = self._studies[index]
        self._load_detail(self._selected)

    def _load_detail(self, study: Any) -> None:
        self.name_var.set(study.name)
        self.start_var.set(_day(study.start))
        self.end_var.set(_day(study.end))
        self.benchmark_var.set(study.benchmark or "")
        self.metric_var.set(study.selection_metric)
        self.anchored_var.set(bool(study.config.anchored))
        self.test_var.set(str(study.config.test_sessions))
        self.step_var.set(str(study.config.step_sessions))
        self.axes_text.delete("1.0", "end")
        self.axes_text.insert("1.0", axes_text(study.parameter_space))
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", "\n".join([
            f"研究：{study.name}",
            f"狀態：{_status(study.status)}",
            f"基準版本：{study.base_version_id}",
            f"Fold：{study.total_folds}（完成 {study.completed_folds}，"
            f"失敗 {study.failed_folds}）",
        ]))
        self._load_results(study.study_id)

    def _load_results(self, study_id: str) -> None:
        try:
            self._folds = list(self.service.fold_results(
                study_id, repository_path=self.repository_path))
            summary = self.service.validation_summary(
                study_id, repository_path=self.repository_path)
            significance = self.service.significance_report(
                study_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"讀取結果失敗：{exc}")
            return
        self._fill(self.fold_tree, fold_rows(self._folds))
        self._fill(self.sig_tree, significance_rows(significance))
        self.summary_text.delete("1.0", "end")
        self.summary_text.insert("1.0", "\n".join(summary_lines(summary)))
        try:
            self.draw_walk_forward()
        except Exception as exc:  # noqa: BLE001 - a chart must not break the window
            self.walk_note.set(f"繪製失敗：{exc}")

    # -- G5 walk-forward dashboard --------------------------------------
    def draw_walk_forward(self) -> None:
        metric = self.walk_metric_var.get() or "sharpe"
        folds = list(self._folds)
        timeline = charts.fold_timeline(folds) if folds else None
        values = charts.fold_is_oos(folds, metric=metric) if folds else None
        if not folds:
            self.walk_note.set("尚未執行驗證，沒有 fold 可顯示。")
            self.timeline_canvas.delete("all")
            self.is_oos_canvas.delete("all")
            self._set_walk_text(["沒有 fold 資料。"])
            return
        drawing.draw_timeline(self.timeline_canvas, timeline)
        drawing.draw_is_oos(self.is_oos_canvas, values)
        label = charts.METRIC_LABELS.get(metric, metric)
        failed = sum(1 for fold in folds if fold.status == "failed")
        self.walk_note.set(
            f"{len(folds)} 個 fold（失敗 {failed}）；深藍=測試窗、淺藍=訓練窗；"
            f"IS／OOS 皆為 {label}")
        self._set_walk_text(self._stability_lines(folds, metric))

    def _stability_lines(self, folds: list[Any], metric: str) -> list[str]:
        """Format the per-fold stability block under the Walk-Forward charts.

        ``folds`` are the study's fold records as returned by
        :func:`fa.application.validation.fold_results` (persisted by the
        validation service during preflight/run). This method performs no
        statistics: it only picks fields and formats them.

        Per fold, the numbers shown are:

        * ``IS`` / ``OOS`` — ``fold.is_metrics[metric]`` and
          ``fold.oos_metrics[metric]``, i.e. the in-sample (training window) and
          out-of-sample (test window) value of the metric selected in the
          toolbar combo (``sharpe`` by default). ``MISSING`` (``—``) when the
          fold has not produced that metric yet.
        * ``品質`` — ``fold.coverage["grade"]``: the data-coverage grade the
          service assigned to that fold's test window.
        * ``session 覆蓋`` — ``fold.coverage["coverage_ratio"]`` as a
          percentage: share of the fold's expected test sessions that actually
          had data.
        * ``IS−OOS`` — ``is_value - oos_value`` computed here for display; a
          positive gap means the metric degraded out of sample.
        * ``狀態 failed`` — appended with ``fold.error`` when the fold itself
          failed, so the chart and the text agree.

        The trailing ``OOS 符號翻轉次數`` counts sign changes of the IS−OOS gap
        across consecutive folds that have both values (again display-only:
        computed in this loop, not by the service). The final line restates
        that this is descriptive only — no significance test is performed
        here, so it must not be read as a p-value.
        """
        lines = []
        flips = 0
        previous: float | None = None
        for fold in folds:
            is_value = (fold.is_metrics or {}).get(metric)
            oos_value = (fold.oos_metrics or {}).get(metric)
            quality = (fold.coverage or {}).get("grade") or MISSING
            ratio = (fold.coverage or {}).get("coverage_ratio")
            text = (f"Fold {fold.fold_no}：IS {number(is_value)}／OOS {number(oos_value)}"
                    f"；品質 {quality}；session 覆蓋 {pct(ratio, digits=1)}")
            if is_value is not None and oos_value is not None:
                gap = float(is_value) - float(oos_value)
                text += f"；IS−OOS {number(gap)}"
                if previous is not None and (gap >= 0) != (previous >= 0):
                    flips += 1
                previous = gap
            if fold.status == "failed":
                text += f"；狀態 failed：{fold.error or ''}"
            lines.append(text)
        if len(lines) >= 2:
            lines.append(f"OOS 符號翻轉次數（以 IS−OOS 計）：{flips}")
        lines.append("以上只做描述統計，未新增顯著性檢定。")
        return lines

    def _set_walk_text(self, lines: list[str]) -> None:
        self.walk_text.configure(state="normal")
        self.walk_text.delete("1.0", "end")
        self.walk_text.insert("1.0", "\n".join(lines))
        self.walk_text.configure(state="disabled")

    def export_report(self) -> None:
        if self._selected is None:
            self.status_var.set("請先選擇一個驗證研究")
            return
        try:
            from fa.application import research_reports
            path = research_reports.export_validation_report(
                self._selected.study_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001 - status line only
            self.status_var.set(f"匯出失敗：{exc}")
            return
        self.status_var.set(f"已匯出研究報告：{path}")

    def export_bundle(self) -> None:
        if self._selected is None:
            self.status_var.set("請先選擇一個驗證研究")
            return
        self._submit(
            _bundle_work, (self._selected.study_id, self.repository_path),
            self._on_bundle, "建立研究包…")

    def _on_bundle(self, ok: bool, payload: Any) -> None:
        if not ok:
            detail = (f"{type(payload).__name__}: {payload}"
                      if isinstance(payload, BaseException) else str(payload))
            self.status_var.set(f"研究包失敗：{detail}")
            return
        self.status_var.set(f"已建立研究包：{payload}")

    # -- editor ---------------------------------------------------------
    def _config(self) -> Any:
        """Map the run-configuration form fields to ``WalkForwardConfig``.

        Optional fields carry hidden defaults, so the form can look complete
        while some values are implicit:

        * ``train_sessions`` / ``test_sessions`` — required by the service, but
          read as ``int(value or 0)``; a blank entry becomes ``0`` and is
          rejected later by the service's validation rather than here.
        * ``step_sessions`` — blank means ``None``, letting the service use the
          test-window length as the step (the "步進（空白＝測試長度）" label).
          A non-blank value must parse as an int.
        * ``anchored`` — the checkbox; unchecked keeps a rolling (non-anchored)
          start.
        * ``selection_metric`` — the readonly combo box, defaulting to
          ``sharpe`` (see ``experiment_service.SELECTION_METRICS``).

        Raises ``ValueError`` if a numeric field holds non-numeric text; the
        caller's ``except Exception`` reports it in the status line.
        """
        step = self.step_var.get().strip()
        return self.service.WalkForwardConfig(
            train_sessions=int(self.train_var.get() or 0),
            test_sessions=int(self.test_var.get() or 0),
            step_sessions=int(step) if step else None,
            anchored=bool(self.anchored_var.get()),
            selection_metric=self.metric_var.get().strip(),
        )

    def _definition(self) -> dict[str, Any]:
        """Build the ``create_validation_study`` definition from form fields.

        Required vs. defaulted fields:

        * ``base_version_id`` — required. Taken from the window's
          ``base_version_id`` (passed in by the caller) and otherwise from the
          currently selected study; if neither exists this raises
          :class:`ValidationError` for the status line. It is never edited in
          the form.
        * ``start`` / ``end`` — required, parsed with ``date.fromisoformat``;
          invalid text raises ``ValueError``.
        * ``name`` — blank falls back to ``"策略驗證"``.
        * ``benchmark`` — blank becomes ``None`` (the service then skips the
          benchmark-relative metrics).
        * ``parameter_space`` — parsed from the multi-line axes box by
          :func:`fa.gui.experiment_window.parse_axes`; its own ``ValueError``
          surfaces through the caller.
        * ``config`` — see :meth:`_config` for the implicit ``step``/``0``
          defaults.
        """
        version = self.base_version_id or (
            self._selected.base_version_id if self._selected else None)
        if not version:
            raise self.service.ValidationError(
                "沒有可用的基準版本，請先在策略視窗儲存或載入版本")
        return {
            "name": self.name_var.get().strip() or "策略驗證",
            "base_version_id": version,
            "start": date.fromisoformat(self.start_var.get().strip()),
            "end": date.fromisoformat(self.end_var.get().strip()),
            "benchmark": self.benchmark_var.get().strip() or None,
            "parameter_space": parse_axes(self.axes_text.get("1.0", "end")),
            "config": self._config(),
        }

    def create_draft(self) -> None:
        try:
            study = self.service.create_validation_study(
                self._definition(), repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"建立失敗：{exc}")
            return
        self.refresh(study.study_id)
        self.status_var.set(f"已建立草稿：{study.name}")

    def save_draft(self) -> None:
        if self._selected is None:
            self.status_var.set("請先選取一個研究")
            return
        step = self.step_var.get().strip()
        try:
            study = self.service.update_validation_study(
                self._selected.study_id,
                name=self.name_var.get().strip(),
                parameter_space=parse_axes(self.axes_text.get("1.0", "end")),
                evaluation_start=date.fromisoformat(self.start_var.get().strip()),
                evaluation_end=date.fromisoformat(self.end_var.get().strip()),
                benchmark=self.benchmark_var.get().strip() or None,
                selection_metric=self.metric_var.get().strip(),
                train_sessions=int(self.train_var.get() or 0),
                test_sessions=int(self.test_var.get() or 0),
                step_sessions=int(step) if step else None,
                anchored=bool(self.anchored_var.get()),
                repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"儲存失敗：{exc}")
            return
        self.status_var.set("草稿已更新")
        self._selected = study
        self.refresh()

    def preview(self) -> None:
        if self._selected is None:
            self.status_var.set("請先選取一個研究")
            return
        try:
            plans = self.service.plan_validation_study(
                self._selected.study_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"預覽失敗：{exc}")
            return
        self._fill(self.fold_tree, preview_rows(plans))
        self.status_var.set(f"共 {len(plans)} 個 fold（尚未寫入資料庫）")

    def preflight(self) -> None:
        if self._selected is None:
            self.status_var.set("請先選取一個研究")
            return
        study_id = self._selected.study_id

        def done(ok: bool, payload: Any) -> None:
            if not ok:
                self.status_var.set(f"預檢失敗：{payload}")
                return
            self.status_var.set("預檢完成")
            self._load_results(study_id)
            self.refresh(study_id)

        self._submit(_preflight_work, (study_id, self.repository_path), done,
                     "預檢中…")

    def run(self) -> None:
        if self._selected is None or getattr(self._selected, "status", "") != "ready":
            self.status_var.set("只有可執行（ready）的研究可以執行")
            return
        if not messagebox.askyesno(
                "執行驗證", "將在每個 fold 執行訓練組合並以最佳參數跑 OOS。\n"
                            "這會建立新的回測紀錄，確定？"):
            self.status_var.set("已取消")
            return
        study_id = self._selected.study_id
        self._cancel = threading.Event()

        def done(ok: bool, payload: Any) -> None:
            if not ok:
                self.status_var.set(f"驗證失敗：{payload}")
                return
            self.status_var.set("驗證結束")
            self._load_results(study_id)
            self.refresh(study_id)

        self._submit(_run_work, (study_id, self.repository_path, self._cancel),
                     done, "執行中…")

    def cancel_run(self) -> None:
        self._cancel.set()
        self.status_var.set("已請求取消")

    def load_sensitivity(self) -> None:
        if self._selected is None:
            self.status_var.set("請先選取一個研究")
            return
        try:
            experiment_id = self.service.experiment_service.list_experiments(
                repository_path=self.repository_path, limit=1)[0].experiment_id
        except Exception:  # noqa: BLE001 - reported below
            self.status_var.set("沒有可用的實驗，請先建立 G3 實驗")
            return
        try:
            report = self.service.sensitivity_report(
                experiment_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"靈敏度失敗：{exc}")
            return
        self._fill(self.sens_tree, sensitivity_rows(report))
        self.notebook.select(3)
        self.status_var.set("靈敏度已載入")

    # -- lifecycle ------------------------------------------------------
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancel.set()
        try:
            self.worker.close()
        finally:
            if self.on_close is not None:
                try:
                    self.on_close()
                except Exception:  # noqa: BLE001 - closing must not raise
                    pass
            self.destroy()
