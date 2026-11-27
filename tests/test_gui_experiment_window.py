# -*- coding: utf-8 -*-
"""G3: the experiment window (rows, draft flow, preflight, execution)."""
from __future__ import annotations

import tempfile
import time
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fa.application import experiments as service
from fa.application import strategies as strategy_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.gui import experiment_window as module
from tests.fixtures.backtesting import build_store, make_spec


class RowHelperTests(unittest.TestCase):
    def test_parse_axes_round_trips_every_kind(self) -> None:
        text = (
            "momentum_window: 20, 30\n"
            "rebalance_frequency: monthly, weekly\n"
            "rebalance_anchor: 1, 2\n"
            "drift_threshold: 0.0, 0.05\n"
            "target_weights: LLY=0.6, 0700=0.4; LLY=0.4, 0700=0.6\n"
        )
        axes = module.parse_axes(text)
        self.assertEqual(len(axes), 5)
        self.assertEqual(axes[0].values, (20, 30))
        self.assertEqual(axes[3].values, (0.0, 0.05))
        self.assertEqual(axes[4].values[1], {"LLY": 0.4, "0700": 0.6})
        again = module.parse_axes(module.axes_text(axes))
        self.assertEqual([axis.name for axis in again], [axis.name for axis in axes])

    def test_a_malformed_axis_line_is_reported(self) -> None:
        with self.assertRaises(service.ExperimentError):
            module.parse_axes("drift_threshold 0.0")

    def test_list_and_result_rows_are_localised(self) -> None:
        from types import SimpleNamespace

        experiment = SimpleNamespace(
            name="sweep", status="ready", total_variants=4,
            completed_variants=2, failed_variants=1, created_at=None)
        row = module.list_rows([experiment])[0]
        self.assertEqual(row[0], "sweep")
        self.assertEqual(row[1], "可執行")
        self.assertEqual(row[2:5], ("4", "2", "1"))

        result = SimpleNamespace(
            variant_no=1, status="completed", run_id="r1", error=None,
            quality_grade="good",
            metrics={"sharpe": 1.2, "cagr": 0.1, "max_drawdown": -0.3})
        values = module.result_rows([result])[0]
        self.assertEqual(values[2], "1.200")
        self.assertEqual(values[3], "+10.00%")
        self.assertEqual(values[4], "-30.00%")
        self.assertEqual(values[5], "良好")

    def test_plan_lines_summarise_variants(self) -> None:
        plan = mock.Mock(total=3, errors=[], warnings=["注意"])
        plan.variants = [
            mock.Mock(variant_no=index, params={"drift_threshold": 0.01 * index})
            for index in range(1, 4)
        ]
        lines = module.plan_lines(plan)
        self.assertIn("共 3 組", lines[0])
        self.assertIn("・注意", lines)
        self.assertEqual(len(lines), 5)


class _TkCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "gui.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=60)
        spec = make_spec(self.repository, sessions=40, drift_threshold=0.0,
                         weighting=Weighting.FIXED,
                         target_weights={"LLY": 0.6, "0700": 0.4})
        saved = strategy_service.create_strategy(
            spec, "Base", repository_path=self.path)
        self.version_id = saved.current_version_id
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self._destroy_root)
        self.closed: list[int] = []

    def _destroy_root(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:  # pragma: no cover
            pass

    def make_window(self, **kwargs) -> module.ExperimentWindow:
        window = module.ExperimentWindow(
            self.root, repository_path=self.path,
            base_version_id=kwargs.pop("base_version_id", self.version_id),
            on_close=lambda: self.closed.append(1), **kwargs)
        self.addCleanup(window.close)
        return window

    def pump(self, window, predicate, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def seed_experiment(self, name: str = "sweep") -> str:
        definition = service.ExperimentDefinition(
            name=name,
            objective="",
            base_version_id=self.version_id,
            evaluation_start=date(2025, 1, 6),
            evaluation_end=date(2025, 2, 28),
            parameter_space=(service.ParameterAxis(
                service.AXIS_DRIFT_THRESHOLD, (0.0, 0.05)),),
            selection_metric="sharpe",
            max_runs=10,
            policy="continue_on_error",
        )
        return service.create_experiment(
            definition, repository_path=self.path).experiment_id


class WindowTests(_TkCase):
    def test_the_window_lists_experiments_and_fills_the_editor(self) -> None:
        experiment_id = self.seed_experiment()
        window = self.make_window()
        self.assertEqual(len(window.list_tree.get_children()), 1)
        window.list_tree.selection_set(experiment_id)
        window._on_select()
        self.assertEqual(window.name_var.get(), "sweep")
        self.assertIn("drift_threshold", window.axes_text.get("1.0", "end"))

    def test_a_draft_can_be_created_from_the_form(self) -> None:
        window = self.make_window()
        window.name_var.set("new sweep")
        window.axes_text.delete("1.0", "end")
        window.axes_text.insert("1.0", "drift_threshold: 0.0, 0.02")
        window.create_draft()
        rows = window.list_tree.get_children()
        self.assertEqual(len(rows), 1)
        values = window.list_tree.item(rows[0], "values")
        self.assertEqual(values[0], "new sweep")
        self.assertEqual(values[1], "草稿")

    def test_preview_reports_the_combination_count(self) -> None:
        experiment_id = self.seed_experiment()
        window = self.make_window()
        window.list_tree.selection_set(experiment_id)
        window._on_select()
        window.preview()
        self.assertIn("共 2 組", window.detail_text.get("1.0", "end"))

    def test_preflight_then_run_produces_results(self) -> None:
        experiment_id = self.seed_experiment()
        window = self.make_window()
        window.list_tree.selection_set(experiment_id)
        window._on_select()
        window.preflight()
        self.assertTrue(self.pump(
            window, lambda: "預檢完成" in window.status_var.get()))
        window.list_tree.selection_set(experiment_id)
        window._on_select()
        with mock.patch.object(module.messagebox, "askyesno", return_value=True):
            window.run()
        self.assertTrue(self.pump(
            window, lambda: "實驗結束" in window.status_var.get(),
            timeout=30))
        self.assertIn("實驗結束", window.status_var.get())
        self.assertEqual(len(window.results_tree.get_children()), 2)

    def test_a_cancelled_run_marks_the_variants(self) -> None:
        experiment_id = self.seed_experiment()
        window = self.make_window()
        window.list_tree.selection_set(experiment_id)
        window._on_select()
        window.preflight()
        self.assertTrue(self.pump(
            window, lambda: "預檢完成" in window.status_var.get()))
        window.list_tree.selection_set(experiment_id)
        window._on_select()
        with mock.patch.object(module.messagebox, "askyesno", return_value=True):
            window.run()
        window.cancel_run()
        self.assertTrue(window._cancel.is_set())
        self.assertTrue(self.pump(window, lambda: not window.worker.is_running,
                                  timeout=30))

    def test_close_calls_the_callback_once(self) -> None:
        window = self.make_window()
        window.close()
        self.assertEqual(self.closed, [1])

    def test_the_window_never_imports_the_data_layer(self) -> None:
        source = Path(module.__file__).read_text(encoding="utf-8")
        for forbidden in ("import sqlite3", "from fa.data", "Repository("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
