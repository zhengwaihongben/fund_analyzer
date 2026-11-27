# -*- coding: utf-8 -*-
"""F6 GUI tests: saving, loading, copying, deleting and comparing strategies.

Every test runs against a temporary database and a real ``Tk`` window, so the
list, the detail pane and the comparison window are exercised as the user sees
them.  No backtest is started anywhere in this file.
"""
from __future__ import annotations

import gc
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tkinter as tk

from fa.application import strategies as service
from fa.backtesting.models import CostModel, RebalanceRule, StrategySpec
from fa.gui import backtest_window as window_module
from fa.gui import strategy_window as strategy_module
from fa.gui.backtest_window import BacktestForm, BacktestWindow
from fa.gui.strategy_window import (
    EMPTY_LIST_TEXT,
    LIST_COLUMNS,
    ComparisonWindow,
    StrategyWindow,
    comparison_rows,
    detail_lines,
    list_rows,
)
from tests.fixtures.backtesting import make_spec


def _fixed_spec() -> StrategySpec:
    return StrategySpec(
        spec_id="s1",
        universe=(make_spec().universe[0],),
        weighting=make_spec().weighting.__class__.FIXED,
        start=make_spec().start,
        end=make_spec().end,
        initial_capital=100_000.0,
        rebalance=RebalanceRule(frequency="monthly", anchor=1),
        target_weights={make_spec().universe[0].ticker: 1.0},
        drift_threshold=0.02,
    )


class _TkCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="f6-gui-"))
        self.db_path = self.tmpdir / "fund_analyzer.db"
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self._teardown)
        patcher = mock.patch.object(
            window_module.messagebox, "askyesno", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            strategy_module.messagebox, "askyesno", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _teardown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        gc.collect()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # -- helpers ------------------------------------------------------
    def window(self) -> BacktestWindow:
        window = BacktestWindow(self.root, repository_path=str(self.db_path))
        window.update_idletasks()
        self.addCleanup(window.close)
        return window

    def seeded(self, name: str = "Alpha", spec: StrategySpec | None = None):
        return service.create_strategy(
            spec or _fixed_spec(), name, repository_path=self.db_path)

    def manager(self, window: BacktestWindow | None = None) -> StrategyWindow:
        window = window or self.window()
        manager = StrategyWindow(
            self.root, on_load=window.load_strategy,
            repository_path=str(self.db_path))
        manager.update_idletasks()
        self.addCleanup(manager.close)
        return manager


class HelperTests(unittest.TestCase):
    def test_list_rows_marks_unreadable_rows(self):
        rows = list_rows([
            service.StrategySummary(
                strategy_id="a", name="Alpha", description="",
                weighting="equal", start=None, end=None, universe_count=0,
                updated_at="2026-01-01T00:00:00Z", readable=False),
        ])
        self.assertEqual(rows[0][0], "Alpha")
        self.assertIn("無法讀取", rows[0][1])
        self.assertEqual(rows[0][2], "—")

    def test_detail_lines_report_the_cost_mode_and_universe(self):
        saved = service.SavedStrategy(
            strategy_id="a", name="Alpha", description="",
            spec=_fixed_spec(), created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z")
        text = detail_lines(saved)
        self.assertEqual(text[0], ("名稱", "Alpha"))
        self.assertIn(("成本", "預設（FA_BACKTEST_*）"), text)

    def test_comparison_rows_use_the_service_diff(self):
        left = _fixed_spec()
        right = _fixed_spec().__class__(**{
            **_fixed_spec().__dict__, "drift_threshold": 0.5})
        rows = dict((field, (left_value, right_value)) for field, left_value,
                    right_value in comparison_rows(
                        service.compare_specs(left, right)))
        self.assertEqual(rows["drift_threshold"], ("0.02", "0.5"))


class SaveLoadTests(_TkCase):
    def test_saving_the_current_form_adds_one_row(self):
        window = self.window()
        window._apply_form(BacktestForm.from_spec(_fixed_spec()))
        with mock.patch.object(
                window_module.simpledialog, "askstring",
                side_effect=["Alpha", "第一個策略"]):
            window.save_as_strategy()
        summaries = service.list_strategies(repository_path=self.db_path)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0].name, "Alpha")
        self.assertEqual(window.status_var.get(), "已儲存策略：Alpha")

    def test_a_blank_name_saves_nothing(self):
        window = self.window()
        window._apply_form(BacktestForm.from_spec(_fixed_spec()))
        with mock.patch.object(
                window_module.simpledialog, "askstring", return_value=""):
            window.save_as_strategy()
        self.assertEqual(service.list_strategies(repository_path=self.db_path), [])

    def test_a_duplicate_name_reports_the_conflict(self):
        self.seeded("Alpha")
        window = self.window()
        window._apply_form(BacktestForm.from_spec(_fixed_spec()))
        with mock.patch.object(
                window_module.simpledialog, "askstring",
                side_effect=["alpha", ""]):
            window.save_as_strategy()
        self.assertIn("儲存失敗", window.status_var.get())
        self.assertEqual(len(service.list_strategies(repository_path=self.db_path)), 1)

    def test_loading_restores_the_form_and_clears_results(self):
        saved = self.seeded("Alpha")
        window = self.window()
        window.result = object()
        window.load_spec(saved.spec, name=saved.name)
        self.assertEqual(window.entries["spec_id"].get(), "s1")
        self.assertEqual(window.entries["drift_threshold"].get(), "0.02")
        self.assertEqual(str(window.vars["weighting"].get()), "fixed")
        self.assertIsNone(window.result)
        self.assertEqual(window.status_var.get(), "已載入策略：Alpha")

    def test_loading_a_strategy_asks_before_overwriting(self):
        saved = self.seeded("Alpha")
        window = self.window()
        with mock.patch.object(
                window_module.messagebox, "askyesno", return_value=False):
            window.load_strategy(saved.strategy_id)
        self.assertEqual(window.status_var.get(), "已取消：未載入策略")
        self.assertEqual(window.entries["spec_id"].get(), "stage-c-demo")


class ManagerTests(_TkCase):
    def test_a_cancelled_load_reports_cancellation(self):
        window = window_module.BacktestWindow(
            self.root, repository_path=str(self.db_path))
        window.withdraw()
        self.addCleanup(window.close)
        saved = service.create_strategy(
            _fixed_spec(), "Alpha", repository_path=str(self.db_path))
        window.load_spec(saved.spec, name=saved.name)
        with mock.patch.object(
                window_module.messagebox, "askyesno", return_value=False):
            manager = strategy_module.StrategyWindow(
                self.root, on_load=window.load_strategy, repository_path=str(self.db_path))
            self.addCleanup(manager.close)
            manager.refresh()
            manager.tree.selection_set([saved.strategy_id])
            manager.load_selected()
        self.assertEqual(manager.status_var.get(), "已取消：未載入策略")
        self.assertEqual(window.form_values().spec_id, "s1")
    def test_the_list_shows_the_columns_and_the_empty_state(self):
        manager = self.manager()
        self.assertEqual(tuple(manager.tree["columns"]), LIST_COLUMNS)
        self.assertEqual(manager.tree.get_children(), ())
        self.assertIn(EMPTY_LIST_TEXT, manager.detail_text.get("1.0", "end"))

    def test_refresh_fills_one_row_per_strategy(self):
        self.seeded("Alpha")
        self.seeded("Beta", _fixed_spec().__class__(**{
            **_fixed_spec().__dict__, "spec_id": "s2"}))
        manager = self.manager()
        rows = manager.tree.get_children()
        self.assertEqual(len(rows), 2)
        self.assertEqual(manager.tree.item(rows[0], "values")[0], "Beta")

    def test_copying_creates_an_independent_definition(self):
        self.seeded("Alpha")
        manager = self.manager()
        manager.tree.selection_set(manager.tree.get_children()[0])
        with mock.patch.object(
                strategy_module.simpledialog, "askstring", return_value="Alpha 複本"):
            manager.duplicate_selected()
        names = sorted(summary.name for summary in
                       service.list_strategies(repository_path=self.db_path))
        self.assertEqual(names, ["Alpha", "Alpha 複本"])

    def test_deleting_keeps_the_saved_runs(self):
        saved = self.seeded("Alpha")
        with __import__("sqlite3").connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO strategy_backtest_runs (run_id, spec_id, "
                "model_version, start_date, end_date, base_currency, "
                "universe_json, spec_json, costs_json, data_fingerprint, "
                "look_ahead_status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("run-1", "s1", "2.3.2", "2025-01-06", "2025-12-31", "CNY",
                 "[]", "{}", "{}", "f" * 64, "unknown",
                 "2026-01-01T00:00:00+00:00"))
        manager = self.manager()
        manager.tree.selection_set(manager.tree.get_children()[0])
        manager.delete_selected()
        self.assertEqual(service.list_strategies(repository_path=self.db_path), [])
        with __import__("sqlite3").connect(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM strategy_backtest_runs").fetchone()[0]
        self.assertEqual(count, 1)
        self.assertNotEqual(saved.strategy_id, "")

    def test_comparing_needs_two_rows(self):
        self.seeded("Alpha")
        manager = self.manager()
        manager.tree.selection_set(manager.tree.get_children()[0])
        manager.compare_selected()
        self.assertEqual(manager.status_var.get(), "請選擇兩份策略")

    def test_the_comparison_window_lists_every_difference(self):
        first = self.seeded("Alpha")
        second = self.seeded("Beta", _fixed_spec().__class__(**{
            **_fixed_spec().__dict__, "spec_id": "s2", "drift_threshold": 0.5}))
        manager = self.manager()
        manager.tree.selection_set(first.strategy_id, second.strategy_id)
        manager.compare_selected()
        self.assertIsNotNone(manager._comparison_window)
        self.assertIn("差異", manager._comparison_window.summary_text.get("1.0", "end"))
        fields = [manager._comparison_window.tree.item(row, "values")[0]
                  for row in manager._comparison_window.tree.get_children()]
        self.assertIn("drift_threshold", fields)

    def test_loading_from_the_manager_reaches_the_form(self):
        saved = self.seeded("Alpha")
        window = self.window()
        manager = self.manager(window)
        manager.tree.selection_set(saved.strategy_id)
        manager.load_selected()
        self.assertEqual(window.entries["spec_id"].get(), "s1")
        self.assertEqual(manager.status_var.get(), "已載入策略")


class SourceTests(unittest.TestCase):
    def test_the_manager_never_talks_to_the_database_directly(self):
        source = Path(strategy_module.__file__).read_text(encoding="utf-8")
        for forbidden in ("import sqlite3", "Repository(", "from fa.data"):
            self.assertNotIn(forbidden, source)


class VersionWindowTests(_TkCase):
    def _two_version_strategy(self, name="Alpha"):
        saved = service.create_strategy(
            _fixed_spec(), name, repository_path=self.db_path)
        changed = _fixed_spec().__class__(**{
            **_fixed_spec().__dict__, "drift_threshold": 0.5})
        service.update_strategy(saved.strategy_id, changed,
                                repository_path=self.db_path)
        return saved.strategy_id

    def test_the_list_shows_version_columns(self):
        self.assertEqual(len(LIST_COLUMNS), 7)
        self.assertIn("版本", LIST_COLUMNS)
        self.assertIn("版本數", LIST_COLUMNS)

    def test_version_history_lists_every_version(self):
        strategy_id = self._two_version_strategy()
        manager = self.manager()
        manager.tree.selection_set(strategy_id)
        manager._open_detail()
        rows = manager.version_tree.get_children()
        self.assertEqual(len(rows), 2)
        self.assertEqual(manager.version_tree.item(rows[0], "values")[0], "v1")
        self.assertEqual(manager.version_tree.item(rows[1], "values")[0], "v2")

    def test_loading_a_version_reaches_the_form(self):
        strategy_id = self._two_version_strategy()
        versions = service.list_versions(strategy_id, repository_path=self.db_path)
        window = self.window()
        window.load_version(versions[0].version_id)
        self.assertEqual(window.entries["drift_threshold"].get(), "0.02")
        self.assertEqual(window._strategy_version_id, versions[0].version_id)

    def test_running_a_version_loads_without_auto_running(self):
        strategy_id = self._two_version_strategy()
        versions = service.list_versions(strategy_id, repository_path=self.db_path)
        window = self.window()
        window._run_version(versions[0].version_id)
        self.assertEqual(window._strategy_version_id, versions[0].version_id)
        self.assertIsNone(window.result)

    def test_restore_version_moves_the_pointer(self):
        strategy_id = self._two_version_strategy()
        versions = service.list_versions(strategy_id, repository_path=self.db_path)
        manager = self.manager()
        manager.tree.selection_set(strategy_id)
        manager._open_detail()
        manager.version_tree.selection_set(versions[0].version_id)
        manager.restore_version_selected()
        self.assertIn("已還原為 v3", manager.status_var.get())

    def test_comparing_two_versions_opens_the_comparison_window(self):
        strategy_id = self._two_version_strategy()
        versions = service.list_versions(strategy_id, repository_path=self.db_path)
        manager = self.manager()
        manager.tree.selection_set(strategy_id)
        manager._open_detail()
        manager.version_tree.selection_set(
            versions[0].version_id, versions[1].version_id)
        manager.compare_versions_selected()
        self.assertIsNotNone(manager._comparison_window)
        fields = [manager._comparison_window.tree.item(row, "values")[0]
                  for row in manager._comparison_window.tree.get_children()]
        self.assertIn("drift_threshold", fields)

    def test_delete_with_a_linked_run_is_refused(self):
        saved = service.create_strategy(
            _fixed_spec(), "Alpha", repository_path=self.db_path)
        with __import__("sqlite3").connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO strategy_backtest_runs (run_id, spec_id, "
                "model_version, start_date, end_date, base_currency, "
                "universe_json, spec_json, costs_json, data_fingerprint, "
                "look_ahead_status, created_at, strategy_version_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("run-1", "s1", "2.3.2", "2025-01-06", "2025-12-31", "CNY",
                 "[]", "{}", "{}", "f" * 64, "unknown",
                 "2026-01-01T00:00:00+00:00", saved.current_version_id))
        manager = self.manager()
        manager.tree.selection_set(saved.strategy_id)
        manager.delete_selected()
        self.assertIn("不能刪除", manager.status_var.get())
        self.assertEqual(
            len(service.list_strategies(repository_path=self.db_path)), 1)
