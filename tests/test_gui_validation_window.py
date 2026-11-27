# -*- coding: utf-8 -*-
"""G4: 策略驗證視窗（資料列、預覽、預檢、執行、收尾）。"""
from __future__ import annotations

import tempfile
import tkinter as tk
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.gui import validation_window as window_module
from tests.fixtures.backtesting import build_store, make_spec

CONFIG = {"train_sessions": 60, "test_sessions": 10, "step_sessions": 10,
          "min_train_sessions": 60, "min_test_sessions": 5}


def _fold(**kwargs):
    base = dict(fold_no=1, train_start=date(2025, 1, 6),
                train_end=date(2025, 2, 14), test_start=date(2025, 2, 17),
                test_end=date(2025, 2, 26), status="completed",
                selected_params={"drift_threshold": 0.0},
                selected_trial_no=1, is_run_id="run-is", oos_run_id="run-oos",
                is_metrics={"sharpe": 1.5}, oos_metrics={"sharpe": 1.2},
                coverage={"grade": "good"}, significance={"note": ""},
                error=None)
    base.update(kwargs)
    return SimpleNamespace(**base)


def _significance(**kwargs):
    base = dict(fold_no=1, observations=8, observed_mean=0.001,
                observed_sharpe=0.4, ci_low=-0.002, ci_high=0.004,
                p_value=0.12, adjusted_p=0.24, method="sign-flip",
                seed=20260101, trials=2, note="")
    base.update(kwargs)
    return SimpleNamespace(**base)


class RowHelperTests(unittest.TestCase):
    def test_preview_rows_show_fold_dates(self) -> None:
        plan = validation_service.FoldPlan(
            fold_no=2, train_start=date(2025, 1, 6),
            train_end=date(2025, 3, 6), test_start=date(2025, 3, 7),
            test_end=date(2025, 4, 4))
        row = window_module.preview_rows([plan])[0]
        self.assertEqual(row[0], "2")
        self.assertEqual(row[3], "2025-03-07")

    def test_fold_rows_show_gap_and_quality(self) -> None:
        row = window_module.fold_rows([_fold()])[0]
        self.assertEqual(row[0], "1")
        self.assertIn("→", row[1])
        self.assertAlmostEqual(float(row[7]), -0.3)
        self.assertEqual(row[8], "good")

    def test_significance_rows_localise_notes(self) -> None:
        rows = window_module.significance_rows(
            [_significance(), _significance(fold_no=2, note="insufficient_sample")])
        self.assertEqual(rows[0][0], "1")
        self.assertEqual(rows[1][5], "insufficient_sample")

    def test_sensitivity_rows_carry_warnings(self) -> None:
        report = SimpleNamespace(
            experiment_id="abcdef1234567890", metric="sharpe", variants=4,
            metric_min=0.2, metric_max=1.2, metric_std=0.4,
            top_quartile_fraction=0.25, neighbour_consistency=0.5,
            warnings=("指標離散度大於 3 個標準差",))
        row = window_module.sensitivity_rows(report)[0]
        self.assertEqual(row[1], "sharpe")
        self.assertIn("3 個標準差", row[8])
        self.assertEqual(window_module.sensitivity_rows(None), [])

    def test_summary_lines_report_all_numbers(self) -> None:
        summary = validation_service.ValidationSummary(
            folds=4, completed=3, failed=1, oos_metric_mean=0.8,
            oos_metric_median=0.7, is_oos_gap_mean=0.2,
            positive_oos_fraction=0.75, significant_folds=1, trials=8,
            coverage_min=0.95, warnings=("只有 1 個 fold",))
        text = "\n".join(window_module.summary_lines(summary))
        self.assertIn("Fold 數：4", text)
        self.assertIn("顯著 fold：1／4", text)
        self.assertIn("只有 1 個 fold", text)
        self.assertEqual(window_module.summary_lines(None), ["尚未執行"])


class _TkCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "validation_gui.db"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=150)
            spec = make_spec(store, sessions=90, drift_threshold=0.0,
                             weighting=Weighting.FIXED,
                             target_weights={"LLY": 0.6, "0700": 0.4})
        finally:
            repository.close()
        self.spec = spec
        saved = strategy_service.create_strategy(
            spec, "gui base", repository_path=self.path)
        self.version_id = saved.current_version_id
        self.closed: list[int] = []
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.window = window_module.ValidationWindow(
            self.root, repository_path=self.path,
            base_version_id=self.version_id,
            on_close=lambda: self.closed.append(1))

    def fill_form(self) -> None:
        self.window.name_var.set("gui study")
        self.window.start_var.set(self.spec.start.isoformat())
        self.window.end_var.set(self.spec.end.isoformat())
        self.window.train_var.set(str(CONFIG["train_sessions"]))
        self.window.test_var.set(str(CONFIG["test_sessions"]))
        self.window.step_var.set(str(CONFIG["step_sessions"]))
        self.window.axes_text.delete("1.0", "end")
        self.window.axes_text.insert("1.0", "drift_threshold: 0.0")

    def pump(self, predicate, timeout: float = 120.0) -> None:
        deadline = datetime.now() + __import__("datetime").timedelta(
            seconds=timeout)
        while datetime.now() < deadline:
            self.root.update()
            if predicate():
                return
            self.root.after(20)
            import time
            time.sleep(0.02)
        self.fail("pump 逾時")

    def create_and_preflight(self) -> None:
        self.fill_form()
        self.window.create_draft()
        self.pump(lambda: len(self.window._studies) == 1)
        self.window.tree.selection_set(self.window.tree.get_children()[0])
        self.window._on_select()
        self.window.preflight()
        self.pump(lambda: self.window._selected is not None
                  and self.window._selected.status == "ready"
                  and not self.window._busy())


class WindowTests(_TkCase):
    def test_the_window_starts_with_a_list_and_an_editor(self) -> None:
        self.assertEqual(self.window.tree.cget("columns")[0:0], ())
        self.assertIn("名稱", self.window.tree.cget("columns"))
        self.assertEqual(self.window.name_var.get(), "")
        self.assertIn("drift_threshold", self.window.axes_text.get("1.0", "end"))

    def test_creating_a_draft_writes_one_study(self) -> None:
        self.fill_form()
        self.window.create_draft()
        self.assertIn("已建立草稿", self.window.status_var.get())
        self.pump(lambda: len(self.window._studies) == 1)
        self.assertEqual(self.window._studies[0].name, "gui study")

    def test_preview_shows_folds_without_writing(self) -> None:
        self.fill_form()
        self.window.create_draft()
        self.pump(lambda: len(self.window._studies) == 1)
        self.window.tree.selection_set(self.window.tree.get_children()[0])
        self.window._on_select()
        self.window.preview()
        self.assertGreater(len(self.window.fold_tree.get_children()), 0)
        self.assertIn("尚未寫入", self.window.status_var.get())
        repository = Repository(self.path)
        try:
            self.assertEqual(
                repository.list_validation_folds(
                    self.window._selected.study_id), [])
        finally:
            repository.close()

    def test_preflight_then_run_fills_results(self) -> None:
        self.create_and_preflight()
        self.assertEqual(self.window._selected.status, "ready")
        self.assertGreater(len(self.window.fold_tree.get_children()), 0)
        with mock.patch.object(window_module.messagebox, "askyesno",
                               return_value=True):
            self.window.run()
            self.pump(lambda: not self.window._busy()
                      and self.window._selected.status
                      in {"completed", "completed_with_warnings", "failed"})
        self.assertEqual(self.window._selected.status, "completed")
        self.assertGreater(len(self.window.fold_tree.get_children()), 0)
        self.assertIn("Fold 數", self.window.summary_text.get("1.0", "end"))
        self.assertGreater(len(self.window.sig_tree.get_children()), 0)

    def test_cancelling_marks_the_run_cancel_requested(self) -> None:
        self.create_and_preflight()
        self.window.cancel_run()
        self.assertTrue(self.window._cancel.is_set())
        self.assertIn("已請求取消", self.window.status_var.get())

    def test_closing_calls_the_callback_once(self) -> None:
        self.window.close()
        self.window.close()
        self.assertEqual(self.closed, [1])

    def test_the_window_does_not_touch_the_database_directly(self) -> None:
        source = Path(window_module.__file__).read_text(encoding="utf-8")
        for needle in ("import sqlite3", "from fa.data", "Repository(",
                       "fa.backtesting.engine"):
            self.assertNotIn(needle, source)


if __name__ == "__main__":
    unittest.main()
