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

METRIC_COLUMNS = (("指標", "指標", 140), ("left", "左", 120),
                  ("right", "右", 120), ("difference", "差異（右 − 左）", 140))
EQUITY_COLUMNS = (("session", "交易日", 110), ("left", "左（基準 100）", 130),
                  ("right", "右（基準 100）", 130), ("difference", "差異", 110))
QUALITY_COLUMNS = (("item", "項目", 140), ("left", "左", 160),
                   ("right", "右", 160))


def _fill_tree(tree: ttk.Treeview, rows: list[list[str]]) -> None:
    tree.delete(*tree.get_children())
    for row in rows:
        tree.insert("", "end", values=tuple(row))


class RunComparisonWindow(tk.Toplevel):
    """Four read-only tabs plus one export button."""

    def __init__(self, master: tk.Misc, comparison: Any, *,
                 on_close: Callable[[], None] | None = None,
                 service_module: Any = reporting_service,
                 target_dir: str | None = None) -> None:
        super().__init__(master)
        self.comparison = comparison
        self._on_close = on_close
        self.service = service_module
        self.target_dir = target_dir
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

    # -- actions -----------------------------------------------------------
    def export(self) -> None:
        try:
            path = self.service.export_comparison(
                self.comparison, target_dir=self.target_dir)
        except Exception as exc:  # noqa: BLE001 - status line, never a traceback
            self.status_var.set(f"匯出失敗：{exc}")
            return
        self.status_var.set(f"已匯出：{path}")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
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
