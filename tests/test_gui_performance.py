# -*- coding: utf-8 -*-
"""F5 — performance tabs: rows come from the persisted run, never recomputed.

Every expectation is read from a real ``run_backtest()`` result on a temporary
database, so a GUI that recomputes or reformats the numbers fails here.
"""
from __future__ import annotations

import gc
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import tkinter as tk

from fa.application import backtesting as service
from fa.backtesting import run_backtest
from fa.data.database.repository import Repository
from fa.gui import backtest_window as window_module
from fa.gui.backtest_window import BacktestWindow
from fa.gui.formatting import (MISSING, benchmark_rows, date_text,
                               drawdown_rows, exposure_rows, performance_rows,
                               rolling_rows)
from fa.reporting.performance import analyze_performance
from tests.fixtures.backtesting import build_store, make_spec


class _RunCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="f5-view-"))
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.repository = Repository(self.tmpdir / "fund_analyzer.db")
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=120)
        self.run, _ = run_backtest(
            make_spec(sessions=90, drift_threshold=0.0), self.repository)
        self.view = analyze_performance(self.run)

    def _result(self, run=None):
        return service.BacktestRunResult(
            run=run or self.run, created=True,
            request_cost_source=service.COST_SOURCE_DEFAULT)


class RowBuilderTests(_RunCase):
    def test_performance_rows_start_with_capital_and_end_with_costs(self) -> None:
        rows = performance_rows(self.view)
        self.assertEqual(len(rows), 18)
        self.assertTrue(all(len(row) == 2 for row in rows))
        self.assertEqual(rows[0][0], "初始資金（CNY）")
        self.assertEqual(rows[-1][0], "總成本（CNY）")
        self.assertEqual(rows[6], ["交易日數", str(self.view.summary.sessions)])

    def test_benchmark_rows_are_empty_without_a_benchmark(self) -> None:
        self.assertFalse(self.view.benchmark.available)
        self.assertEqual(benchmark_rows(self.view), [])

    def test_benchmark_rows_use_the_stored_levels(self) -> None:
        from types import SimpleNamespace

        from fa.backtesting.models import EquityPoint, BacktestMetrics

        sessions = [self.run.start + __import__("datetime").timedelta(days=index)
                    for index in range(5)]
        points = tuple(
            EquityPoint(session=session, cash_base=0.0, holdings_base=100.0,
                        total_base=100.0 + index, exposure=1.0,
                        benchmark_base=100.0 + 2 * index)
            for index, session in enumerate(sessions))
        synthetic = SimpleNamespace(
            equity_curve=points,
            metrics=BacktestMetrics(sessions=5, trades=0),
            spec_json='{"initial_capital": 100.0}',
            costs_json="{}")
        rows = dict(benchmark_rows(analyze_performance(synthetic)))
        self.assertEqual(rows["對齊交易日數"], "4")
        self.assertIn("基準總報酬", rows)

    def test_exposure_rows_report_the_real_bounds(self) -> None:
        rows = dict(exposure_rows(self.view))
        exposure = self.view.exposure
        self.assertIn("平均持倉比重", rows)
        self.assertEqual(rows["滿倉交易日（≥ 99.9%）"],
                         str(exposure.fully_invested_sessions))
        self.assertEqual(rows["空倉交易日（≤ 0.1%）"],
                         str(exposure.empty_sessions))

    def test_drawdown_rows_print_dates_and_dashes(self) -> None:
        rows = drawdown_rows(self.view)
        self.assertEqual(len(rows), len(self.view.drawdowns))
        for row, episode in zip(rows, self.view.drawdowns):
            self.assertEqual(len(row), 6)
            self.assertEqual(row[0], date_text(episode.peak_session))
            if episode.recovery_session is None:
                self.assertEqual(row[2], "—")
                self.assertEqual(row[5], "—")
            else:
                self.assertEqual(row[2], date_text(episode.recovery_session))

    def test_rolling_rows_carry_the_window_label(self) -> None:
        rows = rolling_rows(self.view)
        self.assertEqual(len(rows), len(self.view.rolling))
        self.assertTrue(all(len(row) == 6 for row in rows))
        self.assertEqual({row[0] for row in rows}, {"20", "60"})


class PerformanceTabTests(_RunCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = tk.Tk()
        self.root.withdraw()
        self.window = BacktestWindow(self.root)

    def tearDown(self) -> None:
        if self.window is not None and not self.window._closed:
            self.window.close(timeout=1.0)
        gc.collect()
        self.root.destroy()
        gc.collect()
        super().tearDown()

    def test_the_two_tabs_sit_right_after_the_metrics_tab(self) -> None:
        labels = [self.window.notebook.tab(tab, "text")
                  for tab in self.window.notebook.tabs()]
        start = labels.index("指標")
        self.assertEqual(labels[start + 1:start + 3], ["績效分析", "滾動績效"])

    def test_render_fills_both_tabs(self) -> None:
        self.window.render(self._result())
        performance = [row for row in
                       self.window.performance_tree.get_children()]
        self.assertGreater(len(performance), 10)
        self.assertEqual(len(self.window.drawdown_tree.get_children()),
                         len(self.view.drawdowns))
        self.assertEqual(len(self.window.rolling_tree.get_children()),
                         len(self.view.rolling))

    def test_a_run_without_a_benchmark_says_so(self) -> None:
        no_benchmark = replace(
            self.run,
            equity_curve=tuple(replace(point, benchmark_base=None)
                               for point in self.run.equity_curve))
        self.window.render(self._result(no_benchmark))
        values = [self.window.performance_tree.item(item, "values")
                  for item in self.window.performance_tree.get_children()]
        self.assertIn("（未提供基準指數）", [value for row in values
                                            for value in row])

    def test_a_requested_benchmark_without_data_shows_the_reason(self) -> None:
        payload = json.loads(self.run.spec_json)
        payload["benchmark"] = ".NDX"
        no_data = replace(
            self.run,
            spec_json=json.dumps(payload),
            anomalies=("benchmark-unavailable: 找不到 .NDX 的價格紀錄",),
        )
        self.window.render(self._result(no_data))
        values = [value for item in self.window.performance_tree.get_children()
                  for value in self.window.performance_tree.item(item, "values")]
        self.assertIn("（找不到 .NDX 的價格紀錄）", values)
        self.assertNotIn("（未提供基準指數）", values)

    def test_no_declared_benchmark_still_says_not_provided(self) -> None:
        self.window.render(self._result())
        values = [value for item in self.window.performance_tree.get_children()
                  for value in self.window.performance_tree.item(item, "values")]
        self.assertIn("（未提供基準指數）", values)

    def test_an_empty_rolling_view_shows_one_placeholder(self) -> None:
        self.window._fill_rows(self.window.rolling_tree, [], "尚無滾動績效")
        rows = self.window.rolling_tree.get_children()
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.window.rolling_tree.item(rows[0], "values"),
                         ("尚無滾動績效",))

    def test_clear_result_panels_empties_the_performance_tabs(self) -> None:
        self.window.render(self._result())
        self.window._clear_result_panels()
        for tree in (self.window.performance_tree, self.window.drawdown_tree,
                     self.window.rolling_tree):
            self.assertEqual(tree.get_children(), ())

    def test_the_tabs_are_read_only(self) -> None:
        for tree in (self.window.performance_tree, self.window.drawdown_tree,
                     self.window.rolling_tree):
            self.assertIn("headings", str(tree.cget("show")))


if __name__ == "__main__":
    unittest.main()
