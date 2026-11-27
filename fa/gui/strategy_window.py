# -*- coding: utf-8 -*-
"""F6+G2: the saved-strategy window (list, versions, load, copy, delete, compare).

The window is presentation only: every read and write goes through
:mod:`fa.application.strategies`, so it never imports the repository, SQLite or
the backtest engine.  Loads are delegated to the callbacks the backtest window
supplies, because replacing the live form is that window's decision (it asks
for confirmation first).
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Callable, Sequence

from fa.application import strategies as service
from fa.backtesting.models import COST_MODEL_DEFAULT

LIST_COLUMNS = ("名稱", "權重方式", "期間", "標的數", "更新時間", "版本", "版本數")
LIST_WIDTHS = (180, 80, 150, 60, 110, 60, 60)
EMPTY_LIST_TEXT = "尚無已保存策略"

VERSION_COLUMNS = ("版本", "建立時間", "備註", "回測數")
VERSION_WIDTHS = (90, 120, 200, 60)


def _date(value) -> str:
    return value.isoformat() if value is not None else "—"


def _stamp(value) -> str:
    if value is None:
        return "—"
    try:
        return value.astimezone().strftime("%Y-%m-%d %H:%M")
    except (AttributeError, ValueError):  # pragma: no cover - defensive
        return str(value)


def _version_label(version) -> str:
    return f"v{version.version_no}"


def list_rows(summaries: Sequence[service.StrategySummary]) -> list[tuple]:
    """One tuple per list row; unreadable rows keep their name and say so."""
    rows = []
    for item in summaries:
        if item.readable:
            weighting = item.weighting or "—"
            period = f"{_date(item.start)} → {_date(item.end)}"
            count = str(item.universe_count)
            current = (f"v{item.current_version_no}"
                       if item.current_version_no else "—")
            versions = str(item.version_count)
        else:
            weighting = "無法讀取"
            period = "—"
            count = "—"
            current = "—"
            versions = "—"
        rows.append((item.name, weighting, period, count,
                     _stamp(item.updated_at), current, versions))
    return rows


def detail_lines(saved: service.SavedStrategy) -> list[tuple[str, str]]:
    """The read-only detail pane for one definition."""
    spec = saved.spec
    costs = ("預設（FA_BACKTEST_*）" if spec.costs is COST_MODEL_DEFAULT else "自訂")
    universe = ", ".join(
        f"{item.ticker}（{item.market}/{item.currency}）" for item in spec.universe)
    current = (f"v{saved.current_version_no}"
               if saved.current_version_no else "—")
    return [
        ("名稱", saved.name),
        ("描述", saved.description or "—"),
        ("策略 ID", saved.strategy_id),
        ("spec_id", spec.spec_id),
        ("權重方式", spec.weighting.value),
        ("期間", f"{_date(spec.start)} → {_date(spec.end)}"),
        ("初始資金（CNY）", repr(float(spec.initial_capital))),
        ("再平衡", f"{spec.rebalance.frequency.value} anchor={spec.rebalance.anchor}"),
        ("動能窗口", "—" if spec.momentum_window is None else str(spec.momentum_window)),
        ("成本", costs),
        ("標的", universe),
        ("當前版本", current),
        ("建立時間", _stamp(saved.created_at)),
        ("更新時間", _stamp(saved.updated_at)),
    ]


def version_rows(versions: Sequence[service.StrategyVersion],
                 run_counts: dict[str, int]) -> list[tuple]:
    """``(版本, 建立時間, 備註, 回測數)`` for the history table."""
    return [
        (f"v{v.version_no}", _stamp(v.created_at),
         v.note or "—", str(run_counts.get(v.version_id, 0)))
        for v in versions
    ]


def comparison_rows(comparison) -> list[tuple[str, str, str]]:
    """``(field, left, right)`` rows for the comparison table."""
    return [(diff.field, diff.left, diff.right) for diff in comparison.diffs]


def comparison_lines(comparison) -> list[str]:
    """Human summary used above the comparison table (and by tests)."""
    if comparison.identical:
        return ["兩份策略的設定完全相同"]
    lines = [
        f"差異 {len(comparison.diffs)} 項",
    ]
    for label, added, removed in (
            ("標的", comparison.universe_added, comparison.universe_removed),
            ("權重", comparison.weights_added, comparison.weights_removed)):
        if added:
            lines.append(f"{label}新增：{', '.join(added)}")
        if removed:
            lines.append(f"{label}移除：{', '.join(removed)}")
    if comparison.weights_changed:
        lines.append(f"權重變更：{', '.join(comparison.weights_changed)}")
    return lines


class ComparisonWindow(tk.Toplevel):
    """Read-only side-by-side of two saved definitions or two versions."""

    def __init__(self, master, comparison,
                 *, on_close: Callable[[], None] | None = None,
                 left_label: str | None = None,
                 right_label: str | None = None) -> None:
        super().__init__(master)
        self.title("策略比較 — Fund Analyzer")
        self.geometry("860x520")
        self.comparison = comparison
        self.on_close = on_close
        left = left_label or getattr(comparison.left, "name", "左")
        right = right_label or getattr(comparison.right, "name", "右")

        head = ttk.Frame(self)
        head.pack(fill="x", padx=8, pady=6)
        ttk.Label(head, text=f"左：{left}",
                  font=("TkDefaultFont", 10, "bold")).pack(side="left", padx=4)
        ttk.Label(head, text=f"右：{right}",
                  font=("TkDefaultFont", 10, "bold")).pack(side="left", padx=24)

        self.summary_text = tk.Text(self, height=4, wrap="none")
        self.summary_text.pack(fill="x", padx=8)
        self._fill_summary(comparison_lines(comparison))

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=8, pady=6)
        self.tree = ttk.Treeview(
            frame, columns=("欄位", "左", "右"), show="headings")
        for name, width in (("欄位", 200), ("左", 280), ("右", 280)):
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for row in comparison_rows(comparison):
            self.tree.insert("", "end", values=row)
        ttk.Button(self, text="關閉", command=self.close).pack(
            anchor="e", padx=8, pady=(0, 6))
        self.protocol("WM_DELETE_WINDOW", self.close)

    def _fill_summary(self, lines: Sequence[str]) -> None:
        self.summary_text.delete("1.0", "end")
        if lines:
            self.summary_text.insert("end", "\n".join(lines) + "\n")

    def close(self) -> None:
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:  # pragma: no cover - closing is best effort
                pass
        self.destroy()


class StrategyWindow(tk.Toplevel):
    """Saved definitions: list, versions, detail pane and actions."""

    def __init__(self, master, *, on_load: Callable[[str], None] | None = None,
                 on_load_version: Callable[[str], None] | None = None,
                 on_run_version: Callable[[str], None] | None = None,
                 on_validate_version: Callable[[str], None] | None = None,
                 on_close: Callable[[], None] | None = None,
                 repository_path=None,
                 service_module=service) -> None:
        super().__init__(master)
        self.title("策略管理 — Fund Analyzer")
        self.geometry("1000x620")
        self.minsize(800, 520)
        self.on_load = on_load
        self.on_load_version = on_load_version
        self.on_run_version = on_run_version
        self.on_validate_version = on_validate_version
        self.on_close = on_close
        self.repository_path = repository_path
        self.service = service_module
        self._summaries: list[service.StrategySummary] = []
        self._detail: service.SavedStrategy | None = None
        self._versions: list[service.StrategyVersion] = []
        self._run_counts: dict[str, int] = {}
        self._comparison_window: ComparisonWindow | None = None

        # Bottom controls are packed first so the expanding list can never
        # push the action buttons out of a short window.
        ttk.Button(self, text="關閉", command=self.close).pack(
            side="bottom", anchor="e", padx=8, pady=(0, 6))
        version_actions = ttk.Frame(self)
        version_actions.pack(side="bottom", fill="x", padx=8, pady=(0, 2))
        for label, command in (
                ("載入此版本", self.load_version_selected),
                ("還原此版本", self.restore_version_selected),
                ("比較兩個版本", self.compare_versions_selected),
                ("執行此版本", self.run_version_selected),
                ("建立驗證…", self.validate_version_selected)):
            ttk.Button(version_actions, text=label, command=command).pack(
                side="left", padx=4)
        self.status_var = tk.StringVar(value="")
        ttk.Label(version_actions, textvariable=self.status_var).pack(
            side="left", padx=10)

        actions = ttk.Frame(self)
        actions.pack(side="bottom", fill="x", padx=8, pady=(0, 4))
        for label, command in (
                ("載入到表單", self.load_selected),
                ("複製…", self.duplicate_selected),
                ("刪除", self.delete_selected),
                ("比較選取兩份", self.compare_selected),
                ("重新整理", self.refresh)):
            ttk.Button(actions, text=label, command=command).pack(
                side="left", padx=4)

        detail = ttk.LabelFrame(self, text=" 詳細資料 ", padding=6)
        detail.pack(side="bottom", fill="x", padx=8, pady=6)
        self.detail_text = tk.Text(detail, height=13, wrap="none")
        self.detail_text.pack(side="left", fill="both", expand=True)
        detail_scroll = ttk.Scrollbar(
            detail, orient="vertical", command=self.detail_text.yview)
        self.detail_text.configure(yscrollcommand=detail_scroll.set)
        detail_scroll.pack(side="right", fill="y")

        history = ttk.LabelFrame(self, text=" 版本歷史 ", padding=6)
        history.pack(side="bottom", fill="x", padx=8, pady=(0, 6))
        self.version_tree = ttk.Treeview(
            history, columns=VERSION_COLUMNS, show="headings", height=4)
        for name, width in zip(VERSION_COLUMNS, VERSION_WIDTHS):
            self.version_tree.heading(name, text=name)
            self.version_tree.column(name, width=width, anchor="w")
        vscroll = ttk.Scrollbar(
            history, orient="vertical", command=self.version_tree.yview)
        self.version_tree.configure(yscrollcommand=vscroll.set)
        self.version_tree.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")
        self.version_tree.bind("<<TreeviewSelect>>", self._on_version_select)

        frame = ttk.Frame(self)
        frame.pack(side="top", fill="both", expand=True, padx=8, pady=(8, 0))
        self.tree = ttk.Treeview(
            frame, columns=LIST_COLUMNS, show="headings", height=10)
        for name, width in zip(LIST_COLUMNS, LIST_WIDTHS):
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    # -- data ---------------------------------------------------------
    def refresh(self) -> None:
        try:
            summaries = self.service.list_strategies(
                repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001 - show the reason, never a traceback
            self.status_var.set(f"讀取策略失敗：{exc}")
            summaries = []
        self._summaries = list(summaries)
        self.tree.delete(*self.tree.get_children())
        for summary, row in zip(self._summaries, list_rows(self._summaries)):
            self.tree.insert("", "end", values=row, iid=summary.strategy_id)
        if not self._summaries:
            self._show_detail_text([("狀態", EMPTY_LIST_TEXT)])
            self._clear_versions()
        elif not self.tree.selection():
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
        self.status_var.set(f"{len(self._summaries)} 份策略")

    def _on_select(self, _event=None) -> None:
        self._open_detail()

    def _open_detail(self) -> None:
        selection = self.tree.selection()
        if len(selection) != 1:
            return
        try:
            saved = self.service.get_strategy(
                str(selection[0]), repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self._detail = None
            self._clear_versions()
            self._show_detail_text([("狀態", f"無法讀取：{exc}")])
            return
        self._detail = saved
        self._show_detail_text(detail_lines(saved))
        self._load_versions(saved.strategy_id)

    def _load_versions(self, strategy_id: str) -> None:
        try:
            versions = self.service.list_versions(
                strategy_id, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"讀取版本失敗：{exc}")
            versions = []
        self._versions = list(versions)
        self._run_counts = {}
        self.version_tree.delete(*self.version_tree.get_children())
        for v in self._versions:
            self._run_counts[v.version_id] = self.service.count_runs_for_version(
                v.version_id, repository_path=self.repository_path)
        for v, row in zip(self._versions,
                          version_rows(self._versions, self._run_counts)):
            self.version_tree.insert("", "end", values=row, iid=v.version_id)

    def _clear_versions(self) -> None:
        self._versions = []
        self._run_counts = {}
        self.version_tree.delete(*self.version_tree.get_children())

    def _on_version_select(self, _event=None) -> None:
        """Show the selected version's settings instead of the saved strategy."""
        selection = self._selected_version_ids()
        if not selection:
            if self._detail is not None:
                self._show_detail_text(detail_lines(self._detail))
            return
        version = next(
            (item for item in self._versions if item.version_id == selection[0]),
            None)
        if version is None:
            return
        spec = version.spec
        costs = ("預設（FA_BACKTEST_*）" if spec.costs is COST_MODEL_DEFAULT
                 else "自訂")
        rows = [
            ("版本", f"v{version.version_no}"),
            ("版本 ID", version.version_id),
            ("建立時間", _stamp(version.created_at)),
            ("備註", version.note or "—"),
            ("回測數", str(self._run_counts.get(version.version_id, 0))),
            ("策略 ID", spec.spec_id),
            ("權重方式", spec.weighting),
            ("期間", f"{_date(spec.start)} → {_date(spec.end)}"),
            ("初始資金（CNY）", f"{spec.initial_capital:,.2f}"),
            ("再平衡", f"{spec.rebalance.frequency}"
                     f"（錨點 {spec.rebalance.anchor}）"),
            ("成本", costs),
            ("標的數", str(len(spec.universe))),
        ]
        self._show_detail_text(rows)

    def _show_detail_text(self, rows: Sequence[tuple[str, str]]) -> None:
        self.detail_text.delete("1.0", "end")
        for label, value in rows:
            self.detail_text.insert("end", f"{label}: {value}\n")

    def _selected_ids(self) -> list[str]:
        return [str(item) for item in self.tree.selection()]

    def _selected_version_ids(self) -> list[str]:
        return [str(item) for item in self.version_tree.selection()]

    # -- actions ------------------------------------------------------
    def load_selected(self) -> None:
        selection = self._selected_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一份策略")
            return
        if self.on_load is None:
            self.status_var.set("此視窗無法載入到表單")
            return
        try:
            loaded = self.on_load(selection[0])
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"載入失敗：{exc}")
            return
        if loaded is False:
            self.status_var.set("已取消：未載入策略")
            return
        self.status_var.set("已載入策略")

    def load_version_selected(self) -> None:
        selection = self._selected_version_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一個版本")
            return
        if self.on_load_version is None:
            self.status_var.set("此視窗無法載入版本")
            return
        try:
            loaded = self.on_load_version(selection[0])
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"載入版本失敗：{exc}")
            return
        if loaded is False:
            self.status_var.set("已取消：未載入版本")
            return
        self.status_var.set("已載入版本")

    def restore_version_selected(self) -> None:
        selection = self._selected_version_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一個版本")
            return
        try:
            saved = self.service.restore_version(
                selection[0], repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"還原失敗：{exc}")
            return
        self._detail = saved
        self.refresh()
        self.tree.selection_set(saved.strategy_id)
        self._open_detail()
        self.status_var.set(f"已還原為 v{saved.current_version_no}")

    def validate_version_selected(self) -> None:
        selection = self._selected_version_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一個版本")
            return
        if self.on_validate_version is None:
            self.status_var.set("此視窗無法建立驗證")
            return
        try:
            self.on_validate_version(selection[0])
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"建立驗證失敗：{exc}")

    def run_version_selected(self) -> None:
        selection = self._selected_version_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一個版本")
            return
        if self.on_run_version is None:
            self.status_var.set("此視窗無法執行版本")
            return
        try:
            self.on_run_version(selection[0])
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"執行版本失敗：{exc}")
            return
        self.status_var.set("已載入版本（請在回測視窗執行）")

    def compare_versions_selected(self) -> None:
        selection = self._selected_version_ids()
        if len(selection) != 2:
            self.status_var.set("請選擇兩個版本")
            return
        try:
            comparison = self.service.compare_versions(
                selection[0], selection[1], repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"版本比較失敗：{exc}")
            return
        self._open_comparison(
            comparison,
            left_label=_version_label(comparison.left),
            right_label=_version_label(comparison.right))
        if comparison.identical:
            self.status_var.set("兩個版本的設定完全相同")
        else:
            self.status_var.set(f"差異 {len(comparison.diffs)} 項")

    def duplicate_selected(self) -> None:
        selection = self._selected_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一份策略")
            return
        name = simpledialog.askstring("複製策略", "新名稱：", parent=self)
        if not name:
            return
        try:
            copy = self.service.duplicate_strategy(
                selection[0], name, repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"複製失敗：{exc}")
            return
        self.refresh()
        self.tree.selection_set(copy.strategy_id)
        self.status_var.set(f"已複製策略：{copy.name}")

    def delete_selected(self) -> None:
        selection = self._selected_ids()
        if len(selection) != 1:
            self.status_var.set("請選擇一份策略")
            return
        name = self.tree.set(selection[0], "名稱") if self.tree.exists(selection[0]) else selection[0]
        run_count = next(
            (item.run_count for item in self._summaries
             if item.strategy_id == selection[0]), 0)
        if run_count > 0:
            # No point asking for a confirmation that cannot succeed.
            self.status_var.set(f"此策略有 {run_count} 筆回測，不能刪除")
            return
        confirmed = messagebox.askyesno(
            "刪除策略",
            f"確定刪除策略「{name}」？\n\n"
            "這只會刪除策略設定，不會刪除已保存的回測紀錄。",
            parent=self)
        if not confirmed:
            return
        try:
            self.service.delete_strategy(
                selection[0], repository_path=self.repository_path)
        except service.StrategyInUse as exc:
            self.status_var.set(f"此策略有 {exc.run_count} 筆回測，不能刪除")
            return
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"刪除失敗：{exc}")
            return
        self._detail = None
        self._clear_versions()
        self.refresh()
        self.status_var.set(f"已刪除策略：{name}")

    def compare_selected(self) -> None:
        selection = self._selected_ids()
        if len(selection) != 2:
            self.status_var.set("請選擇兩份策略")
            return
        try:
            comparison = self.service.compare_strategies(
                selection[0], selection[1], repository_path=self.repository_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"比較失敗：{exc}")
            return
        self._open_comparison(comparison)
        if comparison.identical:
            self.status_var.set("兩份策略的設定完全相同")
        else:
            self.status_var.set(f"差異 {len(comparison.diffs)} 項")

    def _open_comparison(self, comparison, *, left_label=None, right_label=None):
        if self._comparison_window is not None:
            try:
                self._comparison_window.close()
            except tk.TclError:  # pragma: no cover - already gone
                pass
        self._comparison_window = ComparisonWindow(
            self, comparison, left_label=left_label, right_label=right_label)

    # -- lifecycle ----------------------------------------------------
    def close(self) -> None:
        if self._comparison_window is not None:
            try:
                self._comparison_window.close()
            except tk.TclError:  # pragma: no cover - already gone
                pass
            self._comparison_window = None
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:  # pragma: no cover
                pass
        self.destroy()


__all__ = [
    "ComparisonWindow",
    "StrategyWindow",
    "comparison_lines",
    "comparison_rows",
    "detail_lines",
    "list_rows",
    "version_rows",
]
