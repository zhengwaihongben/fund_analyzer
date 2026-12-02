# -*- coding: utf-8 -*-
"""Read-only window comparing 3–6 stored backtest runs (P4/A6).

The comparison is built by the application service *before* the window opens;
the window itself never reads the database.  Only the Markdown export runs
through :class:`fa.gui.worker.WorkerBridge`, so a slow disk never freezes the
GUI thread.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

from fa.application import reporting as reporting_service
from fa.gui.theme import TEXT_HINT
from fa.gui.worker import WorkerBridge
from fa.reporting.multi_comparison import (
    EQUITY_TABLE_LIMIT,
    MULTI_COLUMNS,
    RANK_METRICS,
    equity_rows,
    ranking_rows,
    rerank_comparison,
)

__all__ = ["MULTI_COLUMNS", "MultiRunComparisonWindow"]


def _multi_export_work(reporter: Any, comparison: Any, target_dir: Any) -> Any:
    reporter.report("匯出多組比較報告…")
    from fa.application import reporting as service
    return service.export_multi_comparison(comparison, target_dir=target_dir)


def _fill(tree: ttk.Treeview, rows: Any) -> None:
    tree.delete(*tree.get_children())
    for row in rows:
        tree.insert("", "end", values=tuple(row))


class MultiRunComparisonWindow(tk.Toplevel):
    """The 3–6 run comparison: ranking, equity intersection and warnings."""

    def __init__(self, master, comparison, *, on_close=None,
                 service_module=reporting_service, target_dir=None,
                 repository_path=None):
        super().__init__(master)
        self._closed = False
        self.comparison = comparison
        self._on_close = on_close
        self.service = service_module
        self.target_dir = target_dir
        self.repository_path = repository_path
        self.worker = WorkerBridge(self)
        self.title(f"多組回測比較 — {len(comparison.runs)} 筆")
        self.geometry("1180x720")
        self.minsize(900, 560)
        self._build()
        self._render()
        self.protocol("WM_DELETE_WINDOW", self.close)

    # ------------------------------------------------------------ building
    def _build(self) -> None:
        controls = ttk.Frame(self, padding=(10, 8))
        controls.pack(fill="x")
        ttk.Label(controls, text="排名指標：").pack(side="left")
        self.rank_var = tk.StringVar(value=self.comparison.rank_by)
        self.rank_box = ttk.Combobox(
            controls, textvariable=self.rank_var, state="readonly",
            values=list(RANK_METRICS), width=18)
        self.rank_box.pack(side="left")
        ttk.Button(controls, text="重新排名",
                   command=self.re_rank).pack(side="left", padx=(8, 0))
        self.export_button = ttk.Button(
            controls, text="匯出 Markdown", command=self.export)
        self.export_button.pack(side="left", padx=(8, 0))
        self.status_var = tk.StringVar(value=f"共 {len(self.comparison.runs)} 筆回測")
        ttk.Label(controls, textvariable=self.status_var).pack(side="right")

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.rank_tree = self._tab_tree("排名", MULTI_COLUMNS)
        self.equity_tree = self._tab_equity()
        self.warnings_text = self._tab_warnings()

    def _tab_tree(self, title: str, columns) -> ttk.Treeview:
        frame = ttk.Frame(self.notebook)
        self.notebook.add(frame, text=title)
        keys = [key for key, _ in columns]
        tree = ttk.Treeview(frame, columns=keys, show="headings", height=12)
        for key, heading in columns:
            tree.heading(key, text=heading)
            tree.column(key, width=110, anchor="center", stretch=True)
        tree.pack(fill="both", expand=True)
        return tree

    def _tab_equity(self) -> ttk.Treeview:
        frame = ttk.Frame(self.notebook)
        self.notebook.add(frame, text="權益")
        self.equity_note = ttk.Label(frame, text="", foreground=TEXT_HINT)
        self.equity_note.pack(fill="x")
        keys = ["session"] + [item.run_id for item in self.comparison.runs]
        tree = ttk.Treeview(frame, columns=keys, show="headings", height=12)
        tree.heading("session", text="交易日")
        tree.column("session", width=110, anchor="center")
        for key in keys[1:]:
            tree.heading(key, text=key)
            tree.column(key, width=140, anchor="center", stretch=True)
        tree.pack(fill="both", expand=True)
        return tree

    def _tab_warnings(self) -> tk.Text:
        frame = ttk.Frame(self.notebook)
        self.notebook.add(frame, text="提醒")
        text = tk.Text(frame, height=8, wrap="word", state="disabled")
        text.pack(fill="both", expand=True)
        return text

    # ------------------------------------------------------------- rendering
    def _render(self) -> None:
        _fill(self.rank_tree, ranking_rows(self.comparison))
        keys = [item.run_id for item in self.comparison.runs]
        self.equity_tree.configure(columns=["session"] + keys)
        self.equity_tree.heading("session", text="交易日")
        for key in keys:
            self.equity_tree.heading(key, text=key)
            self.equity_tree.column(key, width=140, anchor="center",
                                    stretch=True)
        _fill(self.equity_tree, equity_rows(self.comparison))
        total = len(self.comparison.common_sessions)
        self.equity_note.configure(
            text=(f"共 {total} 個共同交易日"
                  + (f"，僅列最後 {EQUITY_TABLE_LIMIT} 列"
                     if total > EQUITY_TABLE_LIMIT else "")))
        self.warnings_text.configure(state="normal")
        self.warnings_text.delete("1.0", "end")
        warnings = self.comparison.warnings
        self.warnings_text.insert(
            "1.0", "\n".join(f"- {warning}" for warning in warnings)
            if warnings else "無")
        self.warnings_text.configure(state="disabled")

    def re_rank(self) -> None:
        try:
            self.comparison = rerank_comparison(
                self.comparison, rank_by=self.rank_var.get())
        except ValueError as exc:
            self.status_var.set(str(exc))
            return
        self._render()
        self.status_var.set(f"已重新排名（{self.comparison.rank_by}）")

    # -------------------------------------------------------------- exporting
    def export(self) -> None:
        self.export_button.configure(state="disabled")
        self.status_var.set("匯出中…")
        self.worker.submit(
            _multi_export_work, self.comparison, self.target_dir,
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

    # -------------------------------------------------------------- lifecycle
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.worker.close()
        except Exception:  # noqa: BLE001 - shutdown must never raise
            pass
        callback, self._on_close = self._on_close, None
        try:
            self.destroy()
        except tk.TclError:
            pass
        if callback is not None:
            callback()
