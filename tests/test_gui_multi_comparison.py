# -*- coding: utf-8 -*-
"""A6: the 3–6 run comparison window (read-only, worker-based export)."""
from __future__ import annotations

import gc
import json
import tempfile
import tkinter as tk
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import reporting
from fa.reporting import multi_comparison as module
from fa.gui import multi_run_comparison_window as window_module
from fa.gui.multi_run_comparison_window import MultiRunComparisonWindow

START = date(2024, 1, 2)


def _sessions(count: int, start: date = START) -> tuple[date, ...]:
    return tuple(start + timedelta(days=index) for index in range(count))


def _run(run_id: str, *, sharpe: float, cagr: float):
    days = _sessions(30)
    curve = [SimpleNamespace(session=day, total_base=100.0 + index,
                             benchmark_base=None, exposure=1.0)
             for index, day in enumerate(days)]
    metrics = {name: None for name in module.RANK_METRICS}
    metrics.update({"sharpe": sharpe, "cagr": cagr})
    return SimpleNamespace(
        run_id=run_id, spec_id=f"spec-{run_id}", model_version="v1",
        start=days[0], end=days[-1], metrics=SimpleNamespace(**metrics),
        equity_curve=curve, quality=SimpleNamespace(grade="ok"),
        base_currency="CNY", data_fingerprint=f"fp-{run_id}",
        spec_json=json.dumps({"benchmark": ".NDX", "initial_capital": 1000.0}),
    )


def _comparison():
    return module.compare_many_runs([
        _run("alpha", sharpe=0.5, cagr=0.20),
        _run("beta", sharpe=1.5, cagr=0.10),
        _run("gamma", sharpe=1.0, cagr=0.30),
    ])


class _WindowCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self._destroy)
        self.comparison = _comparison()

    def _destroy(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        gc.collect()

    def _window(self, **kwargs):
        window = MultiRunComparisonWindow(
            self.root, self.comparison, **kwargs)
        self.addCleanup(window.close)
        return window

    def pump(self, predicate, timeout: float = 15.0) -> bool:
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()


class ContentTests(_WindowCase):
    def test_title_tabs_and_ranking_rows(self) -> None:
        window = self._window()
        self.assertIn("多組回測比較 — 3 筆", window.title())
        names = [window.notebook.tab(tab, "text")
                 for tab in window.notebook.tabs()]
        self.assertEqual(names, ["排名", "權益", "提醒"])
        self.assertEqual(len(window.rank_tree.get_children()), 3)
        self.assertEqual(len(window.rank_tree["columns"]), 18)
        self.assertEqual(len(window.equity_tree["columns"]), 4)
        self.assertEqual(window.warnings_text.get("1.0", "end").strip(), "無")

    def test_re_rank_changes_the_order_without_reloading(self) -> None:
        window = self._window()
        first_id = window.rank_tree.get_children()[0]
        before = window.rank_tree.item(first_id, "values")[1]
        window.rank_var.set("cagr")
        window.re_rank()
        first_after = window.rank_tree.get_children()[0]
        after = window.rank_tree.item(first_after, "values")[1]
        self.assertEqual(before, "beta")
        self.assertEqual(after, "gamma")
        self.assertIn("已重新排名", window.status_var.get())


class ExportTests(_WindowCase):
    def test_export_runs_through_the_worker(self) -> None:
        target = Path(tempfile.gettempdir()) / "multi-comparison-sample.md"
        window = self._window()
        with mock.patch.object(reporting, "export_multi_comparison",
                               return_value=target):
            window.export()
            self.assertEqual(str(window.export_button["state"]), "disabled")
            self.assertTrue(self.pump(
                lambda: "已匯出：" in window.status_var.get()))
        self.assertEqual(str(window.export_button["state"]), "normal")
        self.assertIn(str(target), window.status_var.get())

    def test_export_failure_is_a_status_line(self) -> None:
        window = self._window()
        with mock.patch.object(reporting, "export_multi_comparison",
                               side_effect=OSError("disk full")):
            window.export()
            self.assertTrue(self.pump(
                lambda: "匯出失敗" in window.status_var.get()))
        self.assertIn("disk full", window.status_var.get())
        self.assertTrue(window.winfo_exists())


class PurityTests(unittest.TestCase):
    def test_window_does_not_import_the_database(self) -> None:
        source = Path(window_module.__file__).read_text(encoding="utf-8-sig")
        for forbidden in ("import sqlite3", "from fa.data", "Repository(",
                          "run_backtest"):
            self.assertNotIn(forbidden, source)


class LifecycleTests(_WindowCase):
    def test_close_runs_the_callback_once(self) -> None:
        calls = []
        window = MultiRunComparisonWindow(
            self.root, self.comparison, on_close=lambda: calls.append(1))
        window.close()
        window.close()
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
