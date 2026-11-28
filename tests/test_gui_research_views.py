"""G5 GUI research views: experiment/sensitivity, walk-forward, comparison."""

from __future__ import annotations

import json
import tempfile
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from fa.application import backtesting as backtesting_service
from fa.application import reporting as reporting_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.gui import experiment_window as experiment_module
from fa.gui import run_comparison_window as comparison_module
from fa.gui import validation_window as validation_module
from tests.fixtures.backtesting import build_store, make_spec


def _result(variant_no: int, *, status: str = "completed",
            params: dict | None = None, sharpe: float | None = 1.2):
    return SimpleNamespace(
        variant_no=variant_no, status=status,
        params={"drift_threshold": 0.0 if variant_no % 2 else 0.05,
                "rebalance_frequency": "daily"} if params is None else params,
        metrics={} if sharpe is None else {"sharpe": sharpe, "cagr": 0.1},
        run_id=f"run-{variant_no}", quality_grade="good", anomaly_count=0)


def _fold(fold_no: int) -> SimpleNamespace:
    return SimpleNamespace(
        fold_no=fold_no, status="completed",
        train_start=date(2025, 1, 6), train_end=date(2025, 2, 4),
        test_start=date(2025, 2, 5), test_end=date(2025, 3, 4),
        selected_params={"drift_threshold": 0.0},
        is_metrics={"sharpe": 1.0 + fold_no}, oos_metrics={"sharpe": 0.5},
        coverage={"coverage_ratio": 0.95}, error=None)


class _TkCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "research_gui.db"
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)


class ExperimentViewTests(_TkCase):
    def setUp(self) -> None:
        super().setUp()
        self.window = experiment_module.ExperimentWindow(
            self.root, repository_path=self.path)

    def test_the_window_has_three_tabs(self) -> None:
        labels = [self.window.tabs.tab(index, "text")
                  for index in range(self.window.tabs.index("end"))]
        self.assertEqual(labels[:3], ["結果", "視覺化", "敏感度"])

    def test_visualisation_draws_and_reports_counts(self) -> None:
        self.window._results = [_result(1), _result(2, status="failed",
                                                    sharpe=None)]
        self.window.draw_visualisation()
        self.assertGreater(len(self.window.visual_canvas.find_all()), 0)
        self.assertIn("失敗 1", self.window.visual_note.get())

    def test_single_axis_disables_the_heatmap(self) -> None:
        self.window._results = [_result(1), _result(2)]
        self.window._axes = lambda: ["drift_threshold"]  # type: ignore[assignment]
        self.window.draw_sensitivity()
        self.assertIn("需要兩個參數軸", self.window.sens_note.get())

    def test_two_axes_draw_scatter_and_heatmap(self) -> None:
        self.window._results = [_result(1), _result(2), _result(3)]
        self.window._axes = lambda: ["drift_threshold",  # type: ignore[assignment]
                                     "rebalance_frequency"]
        self.window.draw_sensitivity()
        self.assertGreater(len(self.window.sens_canvas.find_all()), 0)
        self.assertGreater(len(self.window.heat_canvas.find_all()), 0)
        self.assertIn("格", self.window.sens_note.get())

    def test_a_failed_variant_inside_a_cell_stays_visible(self) -> None:
        self.window._results = [_result(1), _result(2, status="failed",
                                                    sharpe=None)]
        self.window._axes = lambda: ["drift_threshold",  # type: ignore[assignment]
                                     "rebalance_frequency"]
        self.window.draw_sensitivity()
        texts = [self.window.heat_canvas.itemcget(item, "text")
                 for item in self.window.heat_canvas.find_all()
                 if self.window.heat_canvas.type(item) == "text"]
        self.assertTrue(any("失敗" in text for text in texts), texts)
        self.assertIn("紅點", self.window.sens_note.get())

    def test_close_calls_the_callback_once(self) -> None:
        calls: list[int] = []
        self.window.on_close = lambda: calls.append(1)
        self.window.close()
        self.window.close()
        self.assertEqual(calls, [1])


class WalkForwardViewTests(_TkCase):
    def setUp(self) -> None:
        super().setUp()
        self.window = validation_module.ValidationWindow(
            self.root, repository_path=self.path)

    def test_the_window_has_a_walk_forward_tab(self) -> None:
        labels = [self.window.notebook.tab(index, "text")
                  for index in range(self.window.notebook.index("end"))]
        self.assertIn("Walk-Forward", labels)

    def test_folds_draw_a_timeline_and_is_oos_bars(self) -> None:
        self.window._folds = [_fold(1), _fold(2)]
        self.window.draw_walk_forward()
        self.assertGreater(len(self.window.timeline_canvas.find_all()), 0)
        self.assertGreater(len(self.window.is_oos_canvas.find_all()), 0)
        self.assertIn("2 個 fold", self.window.walk_note.get())
        self.assertIn("Fold 1", self.window.walk_text.get("1.0", "end"))

    def test_switching_the_metric_redraws(self) -> None:
        self.window._folds = [_fold(1)]
        self.window.walk_metric_var.set("turnover")
        self.window.draw_walk_forward()
        self.assertGreater(len(self.window.is_oos_canvas.find_all()), 0)


class ComparisonViewTests(_TkCase):
    def setUp(self) -> None:
        super().setUp()
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=140)
            left = make_spec(store, sessions=80, drift_threshold=0.0,
                             weighting=Weighting.FIXED,
                             target_weights={"LLY": 0.6, "0700": 0.4})
            right = make_spec(store, sessions=80, drift_threshold=0.0,
                              weighting=Weighting.EQUAL)
        finally:
            repository.close()
        self.left_run = backtesting_service.run_strategy(
            left, repository_path=self.path).run
        self.right_run = backtesting_service.run_strategy(
            right, repository_path=self.path).run
        self.comparison = reporting_service.compare_backtest_runs(
            self.left_run.run_id, self.right_run.run_id,
            repository_path=self.path)
        self.window = comparison_module.RunComparisonWindow(
            self.root, self.comparison, repository_path=self.path)

    def test_curve_and_risk_tabs_exist(self) -> None:
        labels = [self.window.notebook.tab(index, "text")
                  for index in range(self.window.notebook.index("end"))]
        self.assertIn("曲線比較", labels)
        self.assertIn("風險成本", labels)

    def test_risk_tree_has_the_eight_rows(self) -> None:
        self.assertEqual(len(self.window.risk_tree.get_children()), 8)

    def test_equity_and_drawdown_canvases_are_drawn(self) -> None:
        self.window.draw_curves()
        self.assertGreater(len(self.window.equity_canvas.find_all()), 0)
        self.assertGreater(len(self.window.drawdown_canvas.find_all()), 0)
        self.assertIn("共同交易日", self.window.curves_note.get())


class ImportGuardTests(unittest.TestCase):
    def test_gui_modules_do_not_reach_the_database_layer(self) -> None:
        for module in (experiment_module, validation_module,
                       comparison_module):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn("import sqlite3", source)
            self.assertNotIn("from fa.data", source)
            self.assertNotIn("Repository(", source)


if __name__ == "__main__":
    unittest.main()
