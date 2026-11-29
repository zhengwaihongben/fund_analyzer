# -*- coding: utf-8 -*-
"""F7: the read-only comparison window."""
from __future__ import annotations

import gc
import tempfile
import time
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fa.application import reporting
from fa.backtesting import run_backtest
from fa.data.database.repository import Repository
from fa.gui import run_comparison_window as window_module
from fa.gui.run_comparison_window import RunComparisonWindow
from tests.fixtures.backtesting import NOW, build_store, make_spec


class _ComparisonCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.db = root / "compare.db"
        self.reports = root / "reports"

        repository = Repository(self.db)
        try:
            store = build_store(repository, days=40)
            first = make_spec(store, sessions=40)
            self.left, _ = run_backtest(first, repository, now=NOW)
            second = make_spec(store, sessions=40, drift_threshold=0.0,
                               spec_id="fixture-secondary")
            self.right, _ = run_backtest(second, repository, now=NOW)
        finally:
            repository.close()
        self.comparison = reporting.compare_backtest_runs(
            self.left.run_id, self.right.run_id, repository_path=self.db)

        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self._destroy)

    def _destroy(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        gc.collect()

    def _window(self, service=None):
        window = RunComparisonWindow(
            self.root, self.comparison,
            service_module=service or reporting)
        self.addCleanup(window.close)
        return window


class ContentTests(_ComparisonCase):
    def test_summary_text_has_identity_and_warnings(self):
        window = self._window()
        text = window.summary_text.get("1.0", "end")
        self.assertIn("Run ID", text)
        self.assertIn(self.left.run_id, text)
        self.assertIn(self.right.run_id, text)
        self.assertIn("【摘要】", text)

    def test_metric_table_lists_thirteen_rows(self):
        window = self._window()
        self.assertEqual(len(window.metric_tree.get_children()), 13)

    def test_equity_table_and_omitted_note(self):
        window = self._window()
        rows = window.equity_tree.get_children()
        self.assertEqual(len(rows), len(self.comparison.equity.sessions))
        self.assertIn("共同交易日", window.equity_note.get())

    def test_quality_table_has_seven_rows(self):
        window = self._window()
        self.assertEqual(len(window.quality_tree.get_children()), 7)

    def test_tabs_are_read_only_and_named(self):
        window = self._window()
        notebook = window.summary_text.master.master
        names = [notebook.tab(tab, "text") for tab in notebook.tabs()]
        self.assertEqual(names[:4], ["摘要", "指標", "權益", "品質"])
        self.assertEqual(names[4:], ["曲線比較", "風險成本"])
        self.assertEqual(window.status_var.get(), "唯讀比較，未寫入任何資料表")


class ExportTests(_ComparisonCase):
    def pump(self, predicate, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def test_export_reports_the_written_path(self):
        target = Path(self._tmp.name) / "out" / "comparison.md"

        def fake_export(comparison, *, target_dir=None):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(reporting.render_run_comparison(comparison),
                              encoding="utf-8", newline="\r\n")
            return target

        window = self._window()
        with mock.patch.object(reporting, "export_comparison",
                               side_effect=fake_export):
            window.export()
            self.assertEqual(str(window.export_button["state"]), "disabled")
            self.assertTrue(self.pump(
                lambda: "已匯出：" in window.status_var.get()))
        self.assertTrue(target.exists())
        self.assertIn(str(target), window.status_var.get())

    def test_export_defaults_to_the_output_reports_directory(self):
        reports = Path(self._tmp.name) / "output" / "reports"
        window = self._window()  # real service, no target_dir override
        with mock.patch.object(reporting, "REPORTS_DIR", reports):
            window.export()
            self.assertTrue(self.pump(
                lambda: "已匯出：" in window.status_var.get()))
        files = list(reports.glob("*.md"))
        self.assertEqual(len(files), 1)
        self.assertIn(str(reports), window.status_var.get())
        self.assertIn("_vs_", files[0].name)

    def test_export_failure_is_a_status_line(self):
        window = self._window()
        with mock.patch.object(reporting, "export_comparison",
                               side_effect=OSError("disk full")):
            window.export()
            self.assertTrue(self.pump(
                lambda: "匯出失敗" in window.status_var.get()))
        self.assertIn("disk full", window.status_var.get())
        self.assertTrue(window.winfo_exists())

    def test_close_runs_the_callback_once(self):
        calls = []
        window = RunComparisonWindow(self.root, self.comparison,
                                     on_close=lambda: calls.append(1))
        window.close()
        window.close()
        self.assertEqual(calls, [1])
        self.assertTrue(window.closed)


class PurityTests(unittest.TestCase):
    def test_window_does_not_import_the_database_or_engine(self):
        source = Path(window_module.__file__).read_text(encoding="utf-8-sig")
        for forbidden in ("import sqlite3", "from fa.data", "Repository(",
                          "run_backtest", "fa.backtesting.engine"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
