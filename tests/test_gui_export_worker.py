# -*- coding: utf-8 -*-
"""B15: the experiment exports run through the worker bridge, off the UI thread."""
from __future__ import annotations

import gc
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import experiments as service
from fa.application import research_reports
from fa.data.database.repository import Repository
from fa.gui import experiment_window as window_module
from fa.gui.experiment_window import ExperimentWindow


class _ExperimentCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.db = self.directory / "b15.db"
        Repository(self.db).close()
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self._destroy)
        self.window = ExperimentWindow(self.root, repository_path=self.db)
        self.addCleanup(self.window.close)
        self.window._selected = SimpleNamespace(experiment_id="experiment-1")

    def _destroy(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        gc.collect()

    def pump(self, predicate, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()


class ReportExportTests(_ExperimentCase):
    def test_report_export_runs_through_the_worker(self) -> None:
        target = self.directory / "report.md"
        with mock.patch.object(research_reports, "export_experiment_report",
                               return_value=target) as export:
            self.window.export_report()
            self.assertEqual(
                str(self.window._export_report_button["state"]), "disabled")
            self.assertTrue(self.pump(
                lambda: "已匯出研究報告" in self.window.status_var.get()))
        export.assert_called_once_with(
            "experiment-1", repository_path=self.db)
        self.assertEqual(
            str(self.window._export_report_button["state"]), "normal")

    def test_report_failure_is_a_status_line(self) -> None:
        with mock.patch.object(research_reports, "export_experiment_report",
                               side_effect=RuntimeError("boom")):
            self.window.export_report()
            self.assertTrue(self.pump(
                lambda: "匯出失敗" in self.window.status_var.get()))
        self.assertIn("RuntimeError: boom", self.window.status_var.get())
        self.assertNotIn("Traceback", self.window.status_var.get())

    def test_close_is_bounded_while_a_report_is_running(self) -> None:
        def slow(*args, **kwargs):
            time.sleep(4.0)
            return self.directory / "slow.md"

        with mock.patch.object(research_reports, "export_experiment_report",
                               side_effect=slow):
            self.window.export_report()
            self.assertTrue(self.pump(lambda: self.window.worker.is_running))
            started = time.monotonic()
            self.window.close()
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.5)
        self.assertTrue(self.window._closed)


class CsvExportTests(_ExperimentCase):
    def test_existing_csv_is_not_overwritten_without_confirmation(self) -> None:
        target = self.directory / "experiment-1_results.csv"
        target.write_text("old", encoding="utf-8")
        with mock.patch.object(service, "results_csv_path",
                               return_value=target), \
                mock.patch.object(window_module.messagebox, "askyesno",
                                  return_value=False), \
                mock.patch.object(service, "export_results_csv") as export:
            self.window.export_csv()
        self.assertIn("已取消：未覆寫", self.window.status_var.get())
        export.assert_not_called()

    def test_confirmed_overwrite_runs_through_the_worker(self) -> None:
        target = self.directory / "experiment-1_results.csv"
        target.write_text("old", encoding="utf-8")
        with mock.patch.object(service, "results_csv_path",
                               return_value=target), \
                mock.patch.object(window_module.messagebox, "askyesno",
                                  return_value=True), \
                mock.patch.object(service, "export_results_csv",
                                  return_value=target) as export:
            self.window.export_csv()
            self.assertTrue(self.pump(
                lambda: "已匯出 CSV" in self.window.status_var.get()))
        self.assertIn(str(target), self.window.status_var.get())
        export.assert_called_once_with(
            "experiment-1", repository_path=self.db, target_dir=None,
            overwrite=True)

    def test_csv_failure_is_a_status_line(self) -> None:
        target = self.directory / "experiment-1_results.csv"
        with mock.patch.object(service, "results_csv_path",
                               return_value=target), \
                mock.patch.object(service, "export_results_csv",
                                  side_effect=OSError("disk full")):
            self.window.export_csv()
            self.assertTrue(self.pump(
                lambda: "匯出 CSV 失敗" in self.window.status_var.get()))
        self.assertIn("disk full", self.window.status_var.get())


if __name__ == "__main__":
    unittest.main()
