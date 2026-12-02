# -*- coding: utf-8 -*-
"""Read-only window that compares two persisted backtest runs (F7).

The window never loads a run itself and never touches the database: it
receives a :class:`fa.reporting.run_comparison.RunComparison` and renders it
with the pure helpers in :mod:`fa.gui.formatting`.  Export goes through the
application service, so the written file is exactly ``render_comparison``.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from fa.application import reporting as reporting_service
from fa.gui import formatting
from fa.gui import research_canvas as drawing
from fa.gui.theme import BG_CARD
from fa.gui.worker import WorkerBridge
from fa.reporting import research_charts as charts

METRIC_COLUMNS = (("指標", "指標", 140), ("left", "左", 120),
                  ("right", "右", 120), ("difference", "差異（右 − 左）", 140))
EQUITY_COLUMNS = (("session", "交易日", 110), ("left", "左（基準 100）", 130),
                  ("right", "右（基準 100）", 130), ("difference", "差異", 110))
QUALITY_COLUMNS = (("item", "項目", 140), ("left", "左", 160),
                   ("right", "右", 160))
RISK_COLUMNS = (("item", "項目", 180), ("left", "左", 150),
                ("right", "右", 150), ("difference", "差異（右 − 左）", 160))
RISK_KEYS = ("max_drawdown", "volatility", "sharpe", "sortino", "turnover",
             "cost_drag", "total_costs_base", "exposure")


def _risk_text(value: Any, kind: str) -> str:
    number = charts._finite(value)  # noqa: SLF001 - same-package formatting
    if number is None:
        return charts.MISSING_TEXT
    if kind == "pct":
        return f"{number * 100:+.2f}%"
    if kind == "money":
        return f"{number:,.2f}"
    return f"{number:.4f}".rstrip("0").rstrip(".")


def _fill_tree(tree: ttk.Treeview, rows: list[list[str]]) -> None:
    tree.delete(*tree.get_children())
    for row in rows:
        tree.insert("", "end", values=tuple(row))


def _export_work(reporter: Any, comparison: Any, target_dir: Any) -> Any:
    reporter.report("匯出比較報告…")
    from fa.application import reporting as service
    return service.export_comparison(comparison, target_dir=target_dir)


class RunComparisonWindow(tk.Toplevel):
    """Four read-only tabs plus one export button."""

    def __init__(self, master: tk.Misc, comparison: Any, *,
                 on_close: Callable[[], None] | None = None,
                 service_module: Any = reporting_service,
                 target_dir: str | None = None,
                 repository_path: Any = None) -> None:
        super().__init__(master)
        self.worker = WorkerBridge(self)
        self.comparison = comparison
        self._on_close = on_close
        self.service = service_module
        self.target_dir = target_dir
        self.repository_path = repository_path
        self._runs: tuple[Any, Any] | None = None
        self._closed = False
        identity = comparison.identity
        self.title(f"回測比較 — {identity.left_run_id} vs {identity.right_run_id}")
        self.geometry("1000x700")
        self.minsize(820, 520)

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=8, pady=(8, 0))

        summary = ttk.Frame(notebook)
        self.summary_text = tk.Text(summary, wrap="none", height=18,
                                    state="disabled")
        summary_scroll = ttk.Scrollbar(summary, orient="vertical",
                                       command=self.summary_text.yview)
        self.summary_text.configure(yscrollcommand=summary_scroll.set)
        self.summary_text.pack(side="left", fill="both", expand=True)
        summary_scroll.pack(side="right", fill="y")
        notebook.add(summary, text="摘要")

        metrics = ttk.Frame(notebook)
        self.metric_tree = self._tree(metrics, METRIC_COLUMNS)
        notebook.add(metrics, text="指標")

        equity = ttk.Frame(notebook)
        self.equity_tree = self._tree(equity, EQUITY_COLUMNS)
        self.equity_note = tk.StringVar(value="")
        ttk.Label(equity, textvariable=self.equity_note).pack(
            side="bottom", anchor="w", padx=4, pady=2)
        notebook.add(equity, text="權益")

        quality = ttk.Frame(notebook)
        self.quality_tree = self._tree(quality, QUALITY_COLUMNS, height=12)
        notebook.add(quality, text="品質")

        curves = ttk.Frame(notebook)
        controls = ttk.Frame(curves)
        controls.pack(fill="x", pady=2)
        ttk.Label(controls, text="滾動窗口").pack(side="left")
        self.window_var = tk.StringVar(value="20")
        ttk.Combobox(controls, textvariable=self.window_var, state="readonly",
                     width=6, values=("20", "60")).pack(side="left", padx=4)
        ttk.Label(controls, text="指標").pack(side="left")
        self.rolling_var = tk.StringVar(value="total_return")
        ttk.Combobox(controls, textvariable=self.rolling_var, state="readonly",
                     width=14,
                     values=("total_return", "volatility", "sharpe", "max_drawdown")
                     ).pack(side="left", padx=4)
        ttk.Button(controls, text="重繪",
                   command=self.draw_curves).pack(side="left")
        self.equity_canvas = tk.Canvas(curves, width=900, height=210,
                                       background=BG_CARD, highlightthickness=0)
        self.equity_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 0))
        self.drawdown_canvas = tk.Canvas(curves, width=900, height=160,
                                         background=BG_CARD, highlightthickness=0)
        self.drawdown_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 0))
        self.rolling_canvas = tk.Canvas(curves, width=900, height=160,
                                        background=BG_CARD, highlightthickness=0)
        self.rolling_canvas.pack(fill="both", expand=True, padx=2, pady=(2, 2))
        self.curves_note = tk.StringVar(value="")
        ttk.Label(curves, textvariable=self.curves_note,
                  anchor="w").pack(fill="x")
        notebook.add(curves, text="曲線比較")

        risk = ttk.Frame(notebook)
        self.risk_tree = self._tree(risk, RISK_COLUMNS, height=14)
        ttk.Label(risk, text="數值只在已保存的 metrics／summary 中讀取，未重新計算。",
                  anchor="w").pack(side="bottom", fill="x")
        notebook.add(risk, text="風險成本")
        self.notebook = notebook

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=6)
        self.export_button = ttk.Button(bar, text="匯出 Markdown",
                                        command=self.export)
        self.export_button.pack(side="left")
        self.status_var = tk.StringVar(value="唯讀比較，未寫入任何資料表")
        ttk.Label(bar, textvariable=self.status_var).pack(side="left", padx=10)
        ttk.Button(bar, text="關閉", command=self.close).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self.close)
        self._render()

    # -- construction ------------------------------------------------------
    @staticmethod
    def _tree(parent: ttk.Frame, columns, *, height: int = 16) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=[c[0] for c in columns],
                            show="headings", height=height)
        for key, title, width in columns:
            tree.heading(key, text=title)
            tree.column(key, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    # -- rendering ---------------------------------------------------------
    def _render(self) -> None:
        identity = formatting.comparison_identity_rows(self.comparison)
        summary = formatting.comparison_summary_rows(self.comparison)
        lines = ["【識別】"]
        for label, left, right in identity:
            lines.append(f"{label}：{left}  ／  {right}")
        lines.append("")
        lines.append("【摘要】")
        for label, left, right, difference in summary:
            lines.append(f"{label}：左 {left} ／ 右 {right} ／ 差異 {difference}")
        lines.append("")
        if self.comparison.warnings:
            lines.append("【提醒】")
            lines.extend(f"- {text}" for text in self.comparison.warnings)
        self.summary_text.configure(state="normal")
        self.summary_text.delete("1.0", "end")
        self.summary_text.insert("1.0", "\n".join(lines))
        self.summary_text.configure(state="disabled")

        _fill_tree(self.metric_tree,
                   formatting.comparison_metric_rows(self.comparison))
        rows = formatting.comparison_equity_rows(self.comparison, 200)
        _fill_tree(self.equity_tree, rows)
        total = len(self.comparison.equity.sessions)
        omitted = max(0, total - len(rows))
        self.equity_note.set(
            f"共 {total} 個共同交易日" +
            (f"，表格省略前 {omitted} 列" if omitted else ""))
        _fill_tree(self.quality_tree,
                   formatting.comparison_quality_rows(self.comparison))
        _fill_tree(self.risk_tree, self._risk_rows())
        self.draw_curves()

    # -- G5 comparison curves --------------------------------------------
    def _risk_rows(self) -> list[list[str]]:
        items = {item.key: item for item in self.comparison.metrics}
        rows = []
        for key in RISK_KEYS:
            item = items.get(key)
            if item is None:
                rows.append([key, formatting.MISSING, formatting.MISSING,
                             formatting.MISSING])
                continue
            rows.append([item.label,
                         _risk_text(item.left, item.kind),
                         _risk_text(item.right, item.kind),
                         _risk_text(item.difference, item.kind)])
        return rows

    def _ensure_runs(self) -> tuple[Any, Any]:
        if self._runs is not None:
            return self._runs
        identity = self.comparison.identity
        from fa.application import backtesting as backtesting_service
        if self.repository_path is None:
            self.curves_note.set(
                "比較視窗需要明確的資料庫路徑，因此無法載入權益曲線。")
            return (None, None)
        try:
            left = backtesting_service.load_run(
                identity.left_run_id, self.repository_path, read_only=True)
            right = backtesting_service.load_run(
                identity.right_run_id, self.repository_path, read_only=True)
        except Exception as exc:  # noqa: BLE001 - status line only
            self.curves_note.set(f"無法載入完整權益資料：{exc}")
            return (None, None)
        self._runs = (left, right)
        return self._runs

    def draw_curves(self) -> None:
        left_run, right_run = self._ensure_runs()
        if left_run is None or right_run is None:
            for canvas in (self.equity_canvas, self.drawdown_canvas,
                           self.rolling_canvas):
                canvas.delete("all")
            return
        try:
            equity, drawdown = charts.comparison_curves(left_run, right_run)
            window = int(self.window_var.get() or 20)
            metric = self.rolling_var.get() or "total_return"
            rolling_left = charts.rolling_curve(left_run, window=window,
                                                metric=metric)
            rolling_right = charts.rolling_curve(right_run, window=window,
                                                 metric=metric)
        except ValueError as exc:
            for canvas in (self.equity_canvas, self.drawdown_canvas,
                           self.rolling_canvas):
                canvas.delete("all")
            self.curves_note.set(str(exc))
            return
        drawing.draw_curves(self.equity_canvas, equity)
        drawing.draw_curves(self.drawdown_canvas, drawdown)
        drawing.draw_curves(self.rolling_canvas, rolling_left,
                            second=rolling_right)
        notes = [f"共同交易日 {len(equity.sessions)} 個；權益以第一個共同日 = 100 正規化"]
        notes.extend(self.comparison.warnings)
        self.curves_note.set("；".join(notes))

    # -- actions -----------------------------------------------------------
    def export(self) -> None:
        self.export_button.configure(state="disabled")
        self.status_var.set("匯出中…")
        self.worker.submit(
            _export_work, self.comparison, self.target_dir,
            on_progress=self._on_progress, on_result=self._on_export)

    def _on_progress(self, message: str) -> None:
        if not self._closed:
            self.status_var.set(f"進行中：{message}")

    def _on_export(self, ok: bool, payload: Any) -> None:
        if self._closed:
            return
        self.export_button.configure(state="normal")
        if not ok:
            detail = (f"{type(payload).__name__}: {payload}"
                      if isinstance(payload, BaseException) else str(payload))
            self.status_var.set(f"匯出失敗：{detail}")
            return
        self.status_var.set(f"已匯出：{payload}")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.worker.close()
        except Exception:
            pass
        callback = self._on_close
        self._on_close = None
        if callback is not None:
            try:
                callback()
            except Exception:
                pass
        try:
            self.destroy()
        except tk.TclError:
            pass

    @property
    def closed(self) -> bool:
        return self._closed


__all__ = [
    "EQUITY_COLUMNS",
    "METRIC_COLUMNS",
    "QUALITY_COLUMNS",
    "RunComparisonWindow",
]
