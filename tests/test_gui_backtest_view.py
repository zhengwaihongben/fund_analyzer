# -*- coding: utf-8 -*-
"""Stage C view tests (C-06…C-13, C-19) and window behaviour.

Every expectation is read from a **real persisted run** produced by
``run_backtest()`` on a temporary database, so a GUI that reformats or
recomputes numbers fails here.
"""
from __future__ import annotations

import gc
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import time
import tkinter as tk
from datetime import date

from fa.application import backtesting as service
from fa.application.backtesting import spec_to_json
from fa.application import data_backfill as backfill_service
from fa.data.fx_pipeline import FxUpdateOutcome
from fa.data.price_pipeline import PriceUpdateOutcome
from fa.backtesting import run_backtest
from fa.backtesting.models import (
    AssetQuality,
    BacktestSpecError,
    DataQualityReport,
)
from fa.data.database.repository import Repository
from fa.gui import backtest_window as window_module
from fa.gui.backtest_window import (
    BacktestForm,
    BacktestWindow,
    anomaly_lines,
    cost_source_rows,
    equity_rows,
    equity_series,
    metrics_rows,
    runtime_rows,
    summary_rows,
    trade_rows,
)
from fa.gui.formatting import (MISSING, date_text, money, order_rows, pct,
                              quality_grade_text, quality_rows, rebalance_rows)
from tests.fixtures.backtesting import build_store, make_spec


class _RunCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="c-view-"))
        self.db_path = self.tmpdir / "fund_analyzer.db"
        self.repository = Repository(self.db_path)
        build_store(self.repository, days=40)
        spec = make_spec(sessions=40)
        self.run, self.created = run_backtest(spec, self.repository)

    def tearDown(self):
        try:
            self.repository.close()
        finally:
            shutil.rmtree(self.tmpdir, ignore_errors=True)


class SummaryTests(_RunCase):
    def test_summary_reflects_the_run_and_created_flag(self):
        rows = dict(summary_rows(self.run, created=True,
                                 request_cost_source=service.COST_SOURCE_DEFAULT))
        self.assertEqual(rows["Run ID"], self.run.run_id)
        self.assertEqual(rows["策略 ID"], "fixture")
        self.assertIn(date_text(self.run.start), rows["期間"])
        self.assertEqual(rows["初始資金（CNY）"], money(1_000_000.0))
        self.assertEqual(rows["資料指紋"], f"{self.run.data_fingerprint[:12]}…")
        self.assertEqual(rows["異常筆數"], str(len(self.run.anomalies)))
        self.assertEqual(rows["執行狀態"], "Completed")
        self.assertIn("Created", rows["重用狀態"])

    def test_reused_run_says_so(self):
        rows = dict(summary_rows(self.run, created=False,
                                 request_cost_source=service.COST_SOURCE_DEFAULT))
        self.assertIn("重用既有 run", rows["重用狀態"])
        self.assertIn("版本", rows["重用狀態"])
        created = dict(summary_rows(self.run, created=True,
                                    request_cost_source=service.COST_SOURCE_DEFAULT))
        self.assertIn("Created", created["重用狀態"])

    def test_c11_anomalies_keep_their_order_and_have_an_empty_state(self):
        if self.run.anomalies:
            # 修改 3: the first line is the grouped count, then the details in
            # their original order.
            lines = anomaly_lines(self.run)
            kinds = {str(item).split(":", 1)[0].strip() for item in self.run.anomalies}
            self.assertEqual(len(lines[:len(kinds)]), len(kinds))
            self.assertTrue(lines[len(kinds)].startswith("— 前 "))
            self.assertEqual(lines[len(kinds) + 1:],
                             [str(item) for item in self.run.anomalies])
        empty = replace(self.run, anomalies=())
        self.assertEqual(anomaly_lines(empty), ["無異常"])


class RuntimePanelTests(_RunCase):
    def test_c19_runtime_panel_reads_the_stored_runtime_block(self):
        rows = dict(runtime_rows(self.run))
        self.assertEqual(rows["決策延遲（分鐘）"], "30")
        self.assertEqual(rows["執行延遲（交易日）"], "1")
        self.assertEqual(rows["零股（fractional_shares）"], "是")
        self.assertEqual(rows["無風險利率"], pct(0.02))
        self.assertEqual(rows["佣金率"], "0.0005")
        self.assertEqual(rows["最低佣金（CNY）"], money(0.0))

    def test_c19_runtime_panel_has_no_widgets_and_stays_read_only(self):
        rows = runtime_rows(self.run)
        self.assertTrue(all(isinstance(row, tuple) and len(row) == 2 for row in rows))
        self.assertFalse(hasattr(self.run, "set_fractional_shares"))

    def test_c19_created_run_shows_the_request_mode(self):
        rows = dict(cost_source_rows(
            self.run, created=True,
            request_cost_source=service.COST_SOURCE_CUSTOM))
        self.assertIn("本次請求模式", rows["成本來源"])
        self.assertIn("自訂", rows["成本來源"])

    def test_c19_reused_run_reports_the_unknown_source_instead_of_guessing(self):
        rows = dict(cost_source_rows(
            self.run, created=False,
            request_cost_source=service.COST_SOURCE_CUSTOM))
        self.assertEqual(rows["成本來源"], service.UNKNOWN_COST_SOURCE_TEXT)
        self.assertNotIn("自訂", rows["成本來源"])


class MetricsTests(_RunCase):
    def test_c07_metrics_match_the_stored_row(self):
        loaded = self.repository.load_backtest_run(self.run.run_id)
        rows = {label: (value, kind) for label, value, kind in metrics_rows(loaded)}
        self.assertEqual(rows["交易日"][0], loaded.metrics.sessions)
        self.assertEqual(rows["交易筆數"][0], loaded.metrics.trades)
        self.assertEqual(rows["Sharpe"][0], loaded.metrics.sharpe)
        self.assertEqual(rows["總成本（CNY）"][0], loaded.metrics.total_costs_base)
        self.assertAlmostEqual(loaded.metrics.cagr, self.run.metrics.cagr)

    def test_c06_metrics_render_from_the_same_run_the_service_returns(self):
        result = service.run_strategy(
            BacktestForm(spec_id="view-check", start="2025-01-06",
                         end="2025-02-28", initial_capital="1000000",
                         universe=[{"ticker": "LLY", "market": "US",
                                    "currency": "USD"}]).to_spec(),
            self.db_path,
        )
        rendered = {label: value for label, value, _kind in metrics_rows(result.run)}
        stored = self.repository.load_backtest_run(result.run.run_id)
        self.assertEqual(result.run.run_id, stored.run_id)
        self.assertEqual(rendered["交易日"], stored.metrics.sessions)


class TableTests(_RunCase):
    def test_c09_equity_rows_have_seven_columns_including_drawdown(self):
        rows = equity_rows(self.run)
        self.assertEqual(len(rows), len(self.run.equity_curve))
        first = rows[0]
        self.assertEqual(len(first), 7)
        point = self.run.equity_curve[0]
        self.assertEqual(first[0], date_text(point.session))
        self.assertEqual(first[3], money(point.total_base))
        self.assertEqual(first[4], pct(point.exposure, signed=False))
        loaded = self.repository.load_backtest_run(self.run.run_id)
        stored = loaded.equity_curve[0]
        expected = pct(stored.drawdown) if stored.drawdown is not None else MISSING
        self.assertEqual(first[6], expected)
        if stored.drawdown is not None:
            self.assertIn("%", first[6])

    def test_c09_trade_rows_carry_every_cost_leg(self):
        rows = trade_rows(self.run)
        self.assertEqual(len(rows), len(self.run.trades))
        trade = self.run.trades[0]
        row = rows[0]
        self.assertEqual(len(row), 14)
        self.assertEqual(row[1], trade.ticker)
        self.assertEqual(row[2], "買入" if trade.side == "buy" else "賣出")
        self.assertEqual(row[5], trade.price_source)
        self.assertEqual(row[9], money(trade.commission_base))
        self.assertEqual(row[10], money(trade.slippage_base))
        self.assertEqual(row[11], money(trade.fx_spread_base))
        self.assertEqual(row[12], money(trade.net_base))

    def test_c08_equity_chart_series_matches_the_curve(self):
        totals, benchmarks = equity_series(self.run)
        self.assertEqual(len(totals), len(self.run.equity_curve))
        self.assertEqual(len(benchmarks), len(self.run.equity_curve))


class _TkCase(unittest.TestCase):
    def setUp(self):
        # F4: a short fixture period raises StrategySpec warnings, and submit
        # now asks for confirmation before running.  Answer "yes" so the
        # existing window tests keep exercising the worker path; the confirm
        # flow itself is covered by test_gui_backtest_help.py.
        self._ask = mock.patch.object(
            window_module.messagebox, "askyesno", return_value=True)
        self._ask.start()
        self.addCleanup(self._ask.stop)
        # A blocking modal would hang the suite: capture the error dialog and
        # let individual tests assert on it.
        self._error = mock.patch.object(
            window_module.messagebox, "showerror", return_value=None)
        self._error.start()
        self.addCleanup(self._error.stop)
        self.root = tk.Tk()
        self.root.withdraw()
        # 修改 2: the coverage hint reads a repository.  Give every window a
        # temporary database seeded with the fixture window so no test can
        # touch the production file, and so submit() is not blocked by an
        # empty database (the blocked path has its own tests).
        self._db_dir = Path(tempfile.mkdtemp(prefix="gui-db-"))
        self.addCleanup(shutil.rmtree, self._db_dir, True)
        self._db_path = self._db_dir / "fund_analyzer.db"
        repository = Repository(self._db_path)
        try:
            build_store(repository, days=40)
        finally:
            repository.close()
        self.window = BacktestWindow(self.root, repository_path=self._db_path)
        for key, value in (("start", "2025-01-06"), ("end", "2025-02-28")):
            entry = self.window.entries[key]
            entry.delete(0, "end")
            entry.insert(0, value)

    def tearDown(self):
        if self.window is not None and not self.window._closed:
            self.window.close(timeout=1.0)
        # A Tk variable finalised from a worker thread aborts the interpreter
        # with ``Tcl_AsyncDelete``: collect garbage on the main thread first.
        gc.collect()
        self.root.destroy()
        gc.collect()


class WindowTests(_TkCase):
    def test_window_exposes_the_form_and_is_idle(self):
        form = self.window.form_values()
        self.assertIsInstance(form, BacktestForm)
        self.assertEqual(self.window.state, "idle")
        self.assertEqual(self.window.status_var.get(), "Idle")

    def test_created_run_renders_every_panel(self):
        result = service.BacktestRunResult(
            run=self._real_run(), created=True,
            request_cost_source=service.COST_SOURCE_DEFAULT)
        with mock.patch.object(window_module, "_run_job",
                               return_value=window_module.RunOutcome(result=result)):
            self.window.submit()
            self.window.worker._thread.join(5.0)
            self.window.worker._poll()
        self.assertEqual(self.window.state, "completed")
        text = self.window.summary_text.get("1.0", "end")
        self.assertIn(result.run.run_id, text)
        self.assertIn("Created", text)
        self.assertTrue(self.window.metrics_tree.get_children())
        self.assertTrue(self.window.equity_tree.get_children())

    def test_error_is_shown_with_its_class_name(self):
        with mock.patch.object(window_module, "_run_job",
                               side_effect=RuntimeError("boom")):
            self.window.submit()
            self.window.worker._thread.join(5.0)
            self.window.worker._poll()
        self.assertIn("Failed", self.window.status_var.get())
        self.assertIn("RuntimeError", self.window.status_var.get())

    def test_second_submit_is_refused_while_running(self):
        with mock.patch.object(window_module, "_run_job",
                               return_value=window_module.RunOutcome(
                                   result=service.BacktestRunResult(
                                       run=self._real_run(), created=True,
                                       request_cost_source="default"))):
            self.window.state = "running"
            self.window.submit()
        self.assertEqual(self.window.state, "running")

    def _real_run(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="c-window-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        repository = Repository(tmpdir / "fund_analyzer.db")
        self.addCleanup(repository.close)
        build_store(repository, days=30)
        run, _created = run_backtest(make_spec(sessions=30), repository)
        return run


class WindowValidationTests(_TkCase):
    def test_weighting_switch_enables_the_right_fields(self):
        self.assertEqual(str(self.window.entries["target_weights"].cget("state")),
                         "disabled")
        self.window.vars["weighting"].set("fixed")
        self.window.update_idletasks()
        self.assertEqual(str(self.window.entries["target_weights"].cget("state")),
                         "normal")
        self.window.vars["weighting"].set("momentum")
        self.window.update_idletasks()
        self.assertEqual(str(self.window.entries["momentum_window"].cget("state")),
                         "normal")
        self.assertEqual(str(self.window.entries["target_weights"].cget("state")),
                         "disabled")

    def test_cost_mode_switch_enables_the_cost_entries(self):
        self.assertEqual(str(self.window.entries["commission_rate"].cget("state")),
                         "disabled")
        self.window.vars["cost_mode"].set("custom")
        self.window.update_idletasks()
        self.assertEqual(str(self.window.entries["commission_rate"].cget("state")),
                         "normal")

    def test_invalid_spec_creates_no_run(self):
        self.window.entries["start"].delete(0, "end")
        self.window.entries["start"].insert(0, "not-a-date")
        self.window.submit()
        self.assertEqual(self.window.state, "idle")
        self.assertIn("設定錯誤", self.window.status_var.get())
        self.assertIsNone(self.window.worker._thread)

    def test_c12_all_four_error_classes_are_shown(self):
        # F1-4-02 supersedes the data-missing case: a BacktestDataMissingError
        # is a data problem, not an unexpected failure, so it now renders as
        # 「資料不足，回測未執行」 (see F14GuardTests). The other three keep the
        # historical class-name format.
        from fa.backtesting.data_access import BacktestDataIntegrityError
        from fa.data.database.connection import DatabaseError
        for error_type in (BacktestSpecError, BacktestDataIntegrityError,
                           DatabaseError):
            with self.subTest(error=error_type.__name__):
                with mock.patch.object(window_module, "_run_job",
                                       side_effect=error_type("boom")):
                    self.window.submit()
                    self.window.worker._thread.join(5.0)
                    self.window.worker._poll()
                self.assertIn(error_type.__name__,
                              self.window.status_var.get())

class PreflightTests(_TkCase):
    """F1-3D: the read-only data preflight surface."""

    def _long_period(self) -> None:
        """A span ≥ 730 days, so StrategySpec.warnings() stays empty.

        F4 asks for confirmation when a spec carries warnings; these tests
        assert that *preflight* produces no dialog, so the fixture form must
        not carry the short-period warning as well.
        """
        for key, value in (("start", "2023-01-03"), ("end", "2025-02-28")):
            entry = self.window.entries[key]
            entry.delete(0, "end")
            entry.insert(0, value)

    def _preflight(self, ready: bool = False):
        from datetime import date, datetime, timedelta, timezone

        from fa.backtesting.warmup import (
            CALENDAR_FALLBACK,
            READY,
            InstrumentHistory,
            MomentumPreflight,
        )

        history = InstrumentHistory(
            ticker="LLL",
            market="US",
            historical_record_count=30,
            pit_visible_count=30,
            pit_visible_in_warmup=21 if ready else 5,
            earliest_price_date=date(2025, 1, 6),
            earliest_available_at=datetime(2025, 1, 6, 21, 30, tzinfo=timezone.utc),
            decision_start=date(2025, 1, 29),
            warmup_start=date(2024, 12, 30),
            required_sessions=21,
            state=READY if ready else CALENDAR_FALLBACK,
            message="" if ready else "日曆未涵蓋 warm-up 起點",
        )
        return MomentumPreflight(
            strategy_ready=ready,
            required_sessions=21,
            instruments=(history,),
            plans=(),
            messages=("策略錨點 2025-01-29、as_of 2025-01-29T16:30:00+08:00",),
            anchor=date(2025, 1, 29),
            decision_instant=datetime(2025, 1, 29, 16, 30,
                                      tzinfo=timezone(timedelta(hours=8))),
        )

    def test_preflight_button_calls_the_application_service(self):
        fake = self._preflight(ready=False)
        with mock.patch.object(window_module.service, "preflight_momentum",
                               return_value=fake) as spy:
            self.window.start_preflight()
            self.window.worker._thread.join(5.0)
            self.window.worker._poll()
        self.assertEqual(spy.call_count, 1)
        self.assertFalse(self.window._closed)
        self.assertIs(self.window.preflight, fake)

    def test_preflight_panel_shows_states_anchor_and_as_of(self):
        fake = self._preflight(ready=False)
        with mock.patch.object(window_module.service, "preflight_momentum",
                               return_value=fake):
            self.window.start_preflight()
            self.window.worker._thread.join(5.0)
            self.window.worker._poll()
        text = self.window.preflight_text.get("1.0", "end")
        for needle in ("預檢未通過", "2025-01-29", "16:30",
                       "LLL", "US", "5/21", "日曆未涵蓋"):
            self.assertIn(needle, text)

    def test_not_ready_preflight_warns_and_requires_confirmation(self):
        self._long_period()
        fake = self._preflight(ready=False)
        self.window.preflight = fake
        self.window._preflight_key = window_module._form_key(
            self.window.form_values())
        with mock.patch.object(window_module.messagebox, "askyesno",
                               return_value=False) as ask, \
                mock.patch.object(window_module, "_run_job") as job:
            self.window.submit()
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(job.call_count, 0)
        self.assertIn("取消", self.window.status_var.get())

    def test_ready_preflight_runs_without_a_dialog(self):
        self._long_period()
        self.window.preflight = self._preflight(ready=True)
        self.window._preflight_key = window_module._form_key(
            self.window.form_values())
        with mock.patch.object(window_module.messagebox, "askyesno") as ask, \
                mock.patch.object(window_module, "_run_job",
                                  return_value=window_module.RunOutcome(
                                      result=service.BacktestRunResult(
                                          run=object(), created=True,
                                          request_cost_source="default"))):
            self.window.submit()
        self.assertEqual(ask.call_count, 0)

    def _partial(self):
        from datetime import date, datetime, timedelta, timezone

        from fa.backtesting.warmup import (
            INSUFFICIENT_HISTORY,
            READY,
            InstrumentHistory,
            MomentumPreflight,
        )

        def history(ticker, ready):
            return InstrumentHistory(
                ticker=ticker,
                market="US",
                historical_record_count=30,
                pit_visible_count=30,
                pit_visible_in_warmup=21 if ready else 4,
                earliest_price_date=date(2025, 1, 6),
                earliest_available_at=datetime(2025, 1, 6, 21, 30, tzinfo=timezone.utc),
                decision_start=date(2025, 1, 29),
                warmup_start=date(2024, 12, 30),
                required_sessions=21,
                state=READY if ready else INSUFFICIENT_HISTORY,
                message="" if ready else "只有 4 個 PIT 可見交易日，需要 21 個",
            )

        return MomentumPreflight(
            strategy_ready=False,
            required_sessions=21,
            instruments=(history("AAA", True), history("BBB", False)),
            plans=(),
            messages=("策略錨點 2025-01-29、as_of 2025-01-29T16:30:00+08:00",
                      "只有 1/2 個標的在錨點具備足夠歷史；引擎仍會以其餘標的計算動能"),
            anchor=date(2025, 1, 29),
            decision_instant=datetime(2025, 1, 29, 16, 30,
                                      tzinfo=timezone(timedelta(hours=8))),
        )

    def test_partial_preflight_says_the_engine_still_runs(self):
        self._long_period()
        self.window.preflight = self._partial()
        self.window._preflight_key = window_module._form_key(
            self.window.form_values())
        self.window._render_preflight(self.window.preflight)
        text = self.window.preflight_text.get("1.0", "end")
        self.assertIn("預檢部分通過", text)
        self.assertIn("1/2", text)
        self.assertIn("引擎會以可用標的計算", text)
        self.assertNotIn("中止", text)
        with mock.patch.object(window_module.messagebox, "askyesno") as ask, \
                mock.patch.object(window_module, "_run_job",
                                  return_value=window_module.RunOutcome(
                                      result=service.BacktestRunResult(
                                          run=object(), created=True,
                                          request_cost_source="default"))):
            self.window.submit()
        self.assertEqual(ask.call_count, 0)
        self.assertEqual(self.window.state, "running")

    def test_non_momentum_preflight_does_not_warn_about_an_abort(self):
        from datetime import date, datetime, timezone

        from fa.backtesting.warmup import MomentumPreflight

        self._long_period()
        self.window.preflight = MomentumPreflight(
            strategy_ready=False, required_sessions=0, instruments=(), plans=(),
            messages=("此策略不使用動能權重，沒有 warm-up 需求",),
            anchor=date(2025, 1, 6),
            decision_instant=datetime(2025, 1, 6, 16, 30, tzinfo=timezone.utc),
        )
        self.window._preflight_key = window_module._form_key(
            self.window.form_values())
        self.window._render_preflight(self.window.preflight)
        text = self.window.preflight_text.get("1.0", "end")
        self.assertIn("不使用動能權重", text)
        self.assertNotIn("中止", text)
        with mock.patch.object(window_module.messagebox, "askyesno") as ask, \
                mock.patch.object(window_module, "_run_job") as job:
            self.window.submit()
        self.assertEqual(ask.call_count, 0)
        self.assertEqual(job.call_count, 1)

    def test_preflight_worker_closed_on_window_close(self):
        import time as _time

        def slow(*args, **kwargs):
            _time.sleep(0.4)
            return self._preflight()

        with mock.patch.object(window_module.service, "preflight_momentum",
                               side_effect=slow):
            self.window.start_preflight()
            started = _time.monotonic()
            self.window.close(timeout=2.0)
            elapsed = _time.monotonic() - started
        self.assertLess(elapsed, 2.2)
        self.assertTrue(self.window._closed)


class F14GuardTests(_TkCase):
    """F1-4: guard failures and preflight states are readable, not raw."""

    GUARD_MESSAGE = (
        "Momentum 回測無法開始：第一個決策時點沒有任何標的具備足夠的 PIT 歷史。\n"
        "\n"
        "Decision date: 2025-01-06T21:30:00+00:00\n"
        "Momentum window: 20\n"
        "Required observations: 21\n"
        "LLY (US): 12 / 21 — insufficient_history\n"
        "\n"
        "回測已中止，沒有建立回測結果。")

    def _poll(self) -> None:
        self.window.worker._thread.join(5.0)
        self.window.worker._poll()

    def _success_result(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="f14-window-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        repository = Repository(tmpdir / "fund_analyzer.db")
        self.addCleanup(repository.close)
        build_store(repository, days=30)
        run, created = run_backtest(make_spec(sessions=30), repository)
        return service.BacktestRunResult(
            run=run, created=created,
            request_cost_source=service.COST_SOURCE_DEFAULT)

    def test_f1_4_guard_failure_shows_the_structured_panel(self):
        error = service.MomentumHistoryUnavailableError(self.GUARD_MESSAGE)
        with mock.patch.object(window_module, "_run_job", side_effect=error):
            self.window.submit()
            self._poll()
        status = self.window.status_var.get()
        text = self.window.failure_text.get("1.0", "end")
        self.assertEqual(status, "動能歷史不足，回測未執行")
        for needle in ("Decision date", "Momentum window",
                       "Required observations",
                       "LLY (US): 12 / 21 — insufficient_history",
                       "請先執行『資料預檢』"):
            self.assertIn(needle, text)
        self.assertNotIn("MomentumHistoryUnavailableError", status + text)
        self.assertNotIn("BacktestDataMissingError", status + text)
        self.assertNotIn("Traceback", status + text)
        self.assertEqual(str(self.window.notebook.select()),
                         str(self.window.failure_frame))

    def test_f1_4_guard_failure_clears_the_previous_result(self):
        self.window._on_result(
            True, window_module.RunOutcome(result=self._success_result()))
        self.assertTrue(self.window.metrics_tree.get_children())
        self.assertTrue(self.window.equity_tree.get_children())
        error = service.BacktestDataMissingError("資料不足：測試")
        self.window._on_result(False, error)
        self.assertEqual(self.window.status_var.get(), "資料不足，回測未執行")
        self.assertIsNone(self.window.result)
        self.assertFalse(self.window.metrics_tree.get_children())
        self.assertFalse(self.window.equity_tree.get_children())
        self.assertFalse(self.window.trades_tree.get_children())
        self.assertEqual(self.window.summary_text.get("1.0", "end").strip(), "")
        items = self.window.chart.find_all()
        self.assertEqual(len(items), 1)
        self.assertEqual(self.window.chart.itemcget(items[0], "text"),
                         "No equity curve")
        self.assertNotIn("BacktestDataMissingError",
                         self.window.failure_text.get("1.0", "end"))

    def test_f1_4_other_errors_keep_the_class_name(self):
        with mock.patch.object(window_module, "_run_job",
                               side_effect=RuntimeError("boom")):
            self.window.submit()
            self._poll()
        self.assertIn("Failed", self.window.status_var.get())
        self.assertIn("RuntimeError", self.window.status_var.get())

    def test_f1_4_history_state_text_is_readable(self):
        expected = {
            "no_historical_records": "無歷史價格",
            "no_pit_visible_records": "有價格，但決策時點前尚未公布",
            "insufficient_history": "有效觀測不足",
            "sufficient": "足夠",
            "calendar-fallback": "日曆未收錄（僅按週末判斷）",
        }
        for state, label in expected.items():
            with self.subTest(state=state):
                self.assertEqual(window_module.history_state_text(state), label)
        self.assertEqual(window_module.history_state_text("custom"), "custom")

    def test_f1_4_preflight_rows_show_decision_start_and_ready_count(self):
        preflight = PreflightTests._partial(self)
        self.window._render_preflight(preflight)
        text = self.window.preflight_text.get("1.0", "end")
        self.assertIn("就緒: 1/2 標的", text)
        self.assertIn("決策日 2025-01-29", text)
        self.assertIn("warm-up 2024-12-30", text)
        self.assertIn("有效觀測不足", text)
        self.assertIn("足夠", text)
        for raw in ("insufficient_history", "no_historical_records",
                    "no_pit_visible_records", "calendar-fallback"):
            self.assertNotIn(raw, text)

    def test_f1_4_preflight_failure_hides_the_class_name(self):
        error = service.BacktestDataMissingError("沒有可用資料")
        with mock.patch.object(window_module.service, "preflight_momentum",
                               side_effect=error):
            self.window.start_preflight()
            self._poll()
        status = self.window.status_var.get()
        text = self.window.preflight_text.get("1.0", "end")
        self.assertEqual(status, "預檢失敗：資料不足")
        self.assertIn("沒有可用資料", text)
        self.assertNotIn("BacktestDataMissingError", status + text)
        self.assertNotIn("Traceback", status + text)


class _EventRunCase(unittest.TestCase):
    """A run whose drift threshold does not hide the executed events."""

    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="f2-view-"))
        self.repository = Repository(self.tmpdir / "fund_analyzer.db")
        build_store(self.repository, days=40)
        self.run, _ = run_backtest(
            make_spec(sessions=40, drift_threshold=0.0), self.repository)

    def tearDown(self):
        try:
            self.repository.close()
        finally:
            shutil.rmtree(self.tmpdir, ignore_errors=True)


class F2EventRowTests(_EventRunCase):
    """F2-A24/A25: the two tables are built from the persisted events."""

    def test_rebalance_rows_have_seven_localised_columns(self):
        rows = rebalance_rows(self.run)
        self.assertEqual(len(rows), len(self.run.rebalances))
        execution = [row for row in rows if row[2] == "已執行"]
        self.assertTrue(execution)
        self.assertEqual(len(rows[0]), 7)
        event = self.run.rebalances[0]
        self.assertEqual(rows[0][0], date_text(event.session))
        self.assertEqual(rows[0][3], money(event.equity_base)
                         if event.equity_base is not None else MISSING)

    def test_order_rows_have_twelve_columns_and_a_localised_side(self):
        rows = order_rows(self.run)
        self.assertEqual(len(rows), len(self.run.orders))
        self.assertTrue(rows)
        self.assertEqual(len(rows[0]), 12)
        order = self.run.orders[0]
        self.assertEqual(rows[0][1], order.ticker)
        self.assertEqual(rows[0][2], "買入" if order.side == "buy" else "賣出")
        self.assertEqual(rows[0][10], money(order.costs_base))


class F2EventTabTests(_TkCase):
    """F2-A26…A28: empty state, render and clearing."""

    def _result(self, run):
        return service.BacktestRunResult(
            run=run, created=True,
            request_cost_source=service.COST_SOURCE_DEFAULT)

    def test_render_fills_both_tabs(self):
        run = self._event_run()
        self.window.render(self._result(run))
        self.assertEqual(len(self.window.rebalances_tree.get_children()),
                         len(run.rebalances))
        self.assertEqual(len(self.window.orders_tree.get_children()),
                         len(run.orders))

    def test_empty_events_show_one_explanation_row(self):
        run = replace(self._event_run(), rebalances=(), orders=())
        self.window.render(self._result(run))
        rows = self.window.rebalances_tree.get_children()
        self.assertEqual(len(rows), 1)
        values = self.window.rebalances_tree.item(rows[0], "values")
        self.assertEqual(values[0], "（此回測沒有事件紀錄）")
        self.assertEqual(len(self.window.orders_tree.get_children()), 1)

    def test_clear_result_panels_empties_the_event_tabs(self):
        self.window.render(self._result(self._event_run()))
        self.window._clear_result_panels()
        self.assertEqual(self.window.rebalances_tree.get_children(), ())
        self.assertEqual(self.window.orders_tree.get_children(), ())

    def _event_run(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="f2-window-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        repository = Repository(tmpdir / "fund_analyzer.db")
        self.addCleanup(repository.close)
        build_store(repository, days=40)
        run, _ = run_backtest(make_spec(sessions=40, drift_threshold=0.0),
                              repository)
        return run


class CoverageHintTests(_TkCase):
    """修改 2: the 執行前檢查 panel shows the stored data window."""

    def test_the_check_panel_shows_a_missing_data_window(self):
        # The fixture database is seeded, so empty it deliberately: this is
        # the "nothing stored yet" state of the coverage hint.
        repository = Repository(self._db_path)
        self.addCleanup(repository.close)
        repository._conn.execute("DELETE FROM market_prices")
        repository._conn.execute("DELETE FROM price_revisions")
        repository._conn.execute("DELETE FROM fx_rates")
        repository._conn.commit()
        coverage = self.window._coverage_check(self.window.form_values())
        self.assertIsNotNone(coverage)
        self.assertTrue(any("沒有任何價格資料" in message
                            for message in coverage.messages))
        self.window._show_check(window_module.check_form(
            self.window.form_values()), coverage)
        text = self.window.check_text.get("1.0", "end")
        self.assertIn("資料覆蓋", text)
        self.assertIn("沒有可交易的日期", text)

    def test_a_seeded_window_reports_its_first_and_last_day(self):
        repository = Repository(self._db_path)
        self.addCleanup(repository.close)
        build_store(repository, days=40)
        coverage = self.window._coverage_check(self.window.form_values())
        self.assertEqual(coverage.messages, ())
        self.assertIsNotNone(coverage.tradable_start)
        self.assertIsNotNone(coverage.tradable_end)
        self.assertLessEqual(coverage.tradable_start, coverage.tradable_end)

    def test_a_partial_universe_is_labelled(self):
        repository = Repository(self._db_path)
        self.addCleanup(repository.close)
        build_store(repository, days=40)
        repository._conn.execute(
            "DELETE FROM fx_rates WHERE currency = 'USD'")
        repository._conn.commit()
        coverage = self.window._coverage_check(self.window.form_values())
        self.assertFalse(coverage.complete)
        self.window._show_check(window_module.check_form(
            self.window.form_values()), coverage)
        text = self.window.check_text.get("1.0", "end")
        self.assertIn("部分標的缺資料", text)
        self.assertIn("以上窗口僅適用於有資料的標的", text)


class F5AnomalyViewTests(_TkCase):
    """修改 3: the anomaly tab groups a 600-row list before listing details."""

    def _result(self, run):
        return service.BacktestRunResult(
            run=run, created=True,
            request_cost_source=service.COST_SOURCE_DEFAULT)

    def test_render_groups_the_anomalies_before_the_details(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="f5-window-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        repository = Repository(tmpdir / "fund_analyzer.db")
        self.addCleanup(repository.close)
        build_store(repository, days=40)
        run, _ = run_backtest(make_spec(sessions=40), repository)
        anomalies = (["missing-fx: LLY 2024-06-17"] * 7
                     + ["missing-price: LLY 2024-06-18"] * 3)
        run = replace(run, anomalies=tuple(anomalies))
        self.window.render(self._result(run))
        text = self.window.anomaly_text.get("1.0", "end")
        self.assertIn("missing-fx × 7", text)
        self.assertIn("missing-price × 3", text)
        self.assertLess(text.index("missing-fx × 7"),
                        text.index("missing-fx: LLY 2024-06-17"))


class F3QualityTabTests(_TkCase):
    """F3-A14: the quality tab shows the stored report and clears on rerun."""

    def _result(self, run):
        return service.BacktestRunResult(
            run=run, created=True,
            request_cost_source=service.COST_SOURCE_DEFAULT)

    def test_quality_rows_have_nine_columns(self):
        run = self._quality_run()
        rows = quality_rows(run)
        self.assertEqual(len(rows), len(run.quality.assets))
        self.assertEqual(len(rows[0]), 9)

    def test_grade_text_is_localised_and_unknown_values_survive(self):
        self.assertEqual(quality_grade_text("good"), "良好")
        self.assertEqual(quality_grade_text("warning"), "注意")
        self.assertEqual(quality_grade_text("poor"), "不足")
        self.assertEqual(quality_grade_text("invalid"), "無效")
        self.assertEqual(quality_grade_text("custom"), "custom")

    def test_render_fills_the_tab_and_the_summary(self):
        run = self._quality_run()
        self.window.render(self._result(run))
        self.assertEqual(len(self.window.quality_tree.get_children()),
                         len(run.quality.assets))
        text = self.window.quality_summary.get("1.0", "end")
        self.assertIn(quality_grade_text(run.quality.grade), text)
        self.assertIn(f"{run.quality.score:.1f}", text)

    def test_a_run_without_quality_shows_one_placeholder_row(self):
        run = replace(self._quality_run(), quality=None)
        self.window.render(self._result(run))
        rows = self.window.quality_tree.get_children()
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.window.quality_tree.item(rows[0], "values")[0],
                         "（此回測沒有資料品質紀錄）")
        self.assertEqual(quality_rows(run), [])

    def test_clear_result_panels_empties_the_quality_tab(self):
        self.window.render(self._result(self._quality_run()))
        self.window._clear_result_panels()
        self.assertEqual(self.window.quality_tree.get_children(), ())
        self.assertEqual(self.window.quality_summary.get("1.0", "end").strip(), "")

    def _quality_run(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="f3-window-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        repository = Repository(tmpdir / "fund_analyzer.db")
        self.addCleanup(repository.close)
        build_store(repository, days=40)
        run, _ = run_backtest(make_spec(sessions=40, drift_threshold=0.0),
                              repository)
        return run


class BackfillGateTests(_TkCase):
    """The GUI refuses to run without data and can backfill on demand."""

    def _empty_window(self):
        tmpdir = Path(tempfile.mkdtemp(prefix="empty-db-"))
        self.addCleanup(shutil.rmtree, tmpdir, True)
        path = tmpdir / "fund_analyzer.db"
        Repository(path).close()
        other = BacktestWindow(self.root, repository_path=path)
        self.addCleanup(lambda: self._safe_close(other))
        for key, value in (("start", "2025-01-06"), ("end", "2025-02-28")):
            entry = other.entries[key]
            entry.delete(0, "end")
            entry.insert(0, value)
        return other

    @staticmethod
    def _safe_close(window) -> None:
        try:
            if not window._closed:
                window.close(timeout=0.5)
        except Exception:
            pass

    def _poll(self, window) -> None:
        window.worker._thread.join(5.0)
        window.worker._poll()

    def _plan(self):
        from fa.application import data_backfill as backfill
        return backfill.BackfillPlan(
            tickers=("LLY",), benchmark=".NDX", currencies=("USD",),
            start=date(2025, 1, 6), end=date(2025, 2, 28))

    def test_an_empty_database_blocks_the_run(self):
        window = self._empty_window()
        window.submit()
        self.assertEqual(window.state, "idle")
        self.assertEqual(window.status_var.get(), "資料不足，未執行")
        self.assertTrue(window_module.messagebox.showerror.called)
        self.assertFalse(window.worker.is_running)
        self.assertIn("無法回測",
                      window_module.messagebox.showerror.call_args[0][0])

    def test_a_partial_universe_can_be_cancelled(self):
        # Add a ticker with no stored prices: the window still exists for the
        # seeded instruments, so coverage is partial rather than absent.
        self.window.universe_text.delete("1.0", "end")
        self.window.universe_text.insert(
            "1.0", "LLY,US,USD\n0700,HK,HKD\nAZN,US,USD")
        coverage = self.window._coverage_check(self.window.form_values())
        self.assertIsNotNone(coverage)
        self.assertFalse(coverage.complete)
        self.assertIsNotNone(coverage.tradable_start)
        with mock.patch.object(window_module.messagebox, "askyesno",
                               side_effect=[True, False]) as ask:
            self.window.submit()
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(self.window.state, "idle")
        self.assertEqual(self.window.status_var.get(),
                         "已取消：部分標的缺資料")

    def test_backfill_reports_and_rechecks(self):
        from fa.application import data_backfill as backfill
        plan = self._plan()
        result = backfill.BackfillResult(
            plan=plan,
            prices=PriceUpdateOutcome(series={"LLY": object()}, inserted=9),
            fx=FxUpdateOutcome(series={"USD": object()}, inserted=4),
            messages=("價格：新增 9、更新 0、revision 0",))
        with mock.patch.object(window_module.backfill_service,
                               "plan_backfill", return_value=plan), \
                mock.patch.object(window_module.backfill_service,
                                  "run_backfill", return_value=result):
            self.window.start_backfill()
            self._poll(self.window)
        self.assertEqual(self.window.status_var.get(),
                         "已補齊，請重新按執行回測")
        self.assertIs(self.window.last_backfill, result)
        text = self.window.check_text.get("1.0", "end")
        self.assertIn("資料補齊結果：成功", text)
        self.assertIn("新增 9", text)

    def test_backfill_failure_is_reported_and_re_enables_the_button(self):
        plan = self._plan()
        with mock.patch.object(window_module.backfill_service,
                               "plan_backfill", return_value=plan), \
                mock.patch.object(window_module.backfill_service,
                                  "run_backfill",
                                  side_effect=RuntimeError("network down")):
            self.window.start_backfill()
            self._poll(self.window)
        self.assertEqual(self.window.status_var.get(),
                         "資料補齊失敗，未變更既有資料")
        self.assertIn("network down",
                      self.window.check_text.get("1.0", "end"))
        self.assertNotIn("disabled", self.window.backfill_button.state())

    def test_the_backfill_button_is_rate_limited(self):
        plan = self._plan()
        self.window._backfill_at = time.monotonic()
        with mock.patch.object(window_module.backfill_service,
                               "plan_backfill", return_value=plan) as planned:
            self.window.start_backfill()
        self.assertFalse(planned.called)
        self.assertEqual(self.window.status_var.get(),
                         "補齊間隔過短，請稍後再試")

    def test_auto_mode_starts_the_backfill_instead_of_running(self):
        window = self._empty_window()
        with mock.patch.object(window_module.config,
                               "BACKTEST_AUTO_BACKFILL", True), \
                mock.patch.object(type(window), "start_backfill") as started:
            window.submit()
        self.assertTrue(started.called)
        self.assertEqual(started.call_args.kwargs, {"auto": True})
        self.assertEqual(window.state, "idle")

    def test_to_spec_normalises_the_benchmark(self):
        self.window.entries["benchmark"].delete(0, "end")
        self.window.entries["benchmark"].insert(0, "^NDX")
        spec = self.window.form_values().to_spec()
        self.assertEqual(spec.benchmark, ".NDX")


class GapBackfillTests(_TkCase):
    """The post-run button fetches only this run's deficient assets."""

    def setUp(self):
        super().setUp()
        self.window.universe_text.delete("1.0", "end")
        self.window.universe_text.insert("1.0", "LLY,US,USD\nTMO,US,USD")

    def _asset(self, ticker, *, priced=160, stale=0):
        return AssetQuality(
            ticker=ticker, market="US", currency="USD", sessions=160,
            priced_sessions=priced, fx_sessions=160, fx_covered_sessions=160,
            stale_valuations=stale, price_coverage=priced / 160,
            fx_coverage=1.0)

    def _quality(self, *, tmo_priced=115, grade="invalid", stale=0):
        return DataQualityReport(
            grade=grade, score=72.0, price_coverage=0.9, fx_coverage=1.0,
            momentum_coverage=None,
            assets=(self._asset("LLY"), self._asset("TMO", priced=tmo_priced,
                                                    stale=stale)))

    def _run(self, **kwargs):
        spec = self.window.form_values().to_spec()
        return SimpleNamespace(
            spec_json=json.dumps(spec_to_json(spec)),
            quality=self._quality(**kwargs), anomalies=())

    def _plan(self):
        return backfill_service.RunBackfillPlan(
            plan=backfill_service.BackfillPlan(
                tickers=("TMO",), benchmark=None, currencies=("USD",),
                start=date(2025, 1, 6), end=date(2025, 2, 28)),
            deficient=("TMO",),
            reasons=("TMO：價格覆蓋 71.88% < 95%",),
            benchmark_missing=False)

    def test_an_invalid_run_enables_the_button_and_names_the_gap(self):
        self.window._fill_quality(self._run())
        self.assertNotIn("disabled", self.window.gap_button.state())
        text = self.window.quality_summary.get("1.0", "end")
        self.assertIn("缺口：TMO", text)
        self.assertIn("71.88%", text)

    def test_a_warning_without_gaps_keeps_the_button_disabled(self):
        self.window._fill_quality(self._run(tmo_priced=160, grade="warning"))
        self.assertIn("disabled", self.window.gap_button.state())
        self.assertIn(backfill_service.NO_GAP_TEXT,
                      self.window.quality_summary.get("1.0", "end"))

    def test_confirming_submits_only_the_gap_plan(self):
        self.window.result = SimpleNamespace(run=self._run())
        plan = self._plan()
        with mock.patch.object(window_module.backfill_service,
                               "plan_backfill_for_run", return_value=plan), \
                mock.patch.object(self.window.worker, "submit") as submitted:
            self.window.start_gap_backfill()
        submitted.assert_called_once()
        args = submitted.call_args.args
        self.assertIs(args[0], window_module._backfill_job)
        self.assertEqual(args[1].tickers, ("TMO",))
        self.assertEqual(args[2], self.window.repository_path)

    def test_a_failure_reports_the_database_state(self):
        self.window.gap_button.state(["disabled"])
        self.window._on_gap_backfill_result(False, "boom")
        self.assertEqual(self.window.status_var.get(),
                         "資料補齊失敗：boom；請檢查資料庫狀態")
        self.assertNotIn("disabled", self.window.gap_button.state())

    def test_without_a_repository_the_service_is_never_called(self):
        other = BacktestWindow(self.root, repository_path=None)
        try:
            other.result = SimpleNamespace(run=self._run())
            with mock.patch.object(window_module.backfill_service,
                                   "plan_backfill_for_run") as planner, \
                    mock.patch.object(other.worker, "submit") as submitted:
                other.start_gap_backfill()
            self.assertFalse(planner.called)
            self.assertFalse(submitted.called)
            self.assertEqual(other.status_var.get(), "未指定資料庫，無法補齊")
        finally:
            other.close(timeout=0.5)

    def test_the_run_button_stays_disabled_until_the_backfill_finishes(self):
        """P2-2: a second submit must not reach WorkerBridge mid-backfill."""
        self.window.result = SimpleNamespace(run=self._run())
        with mock.patch.object(window_module.backfill_service,
                               "plan_backfill_for_run", return_value=self._plan()), \
                mock.patch.object(self.window.worker, "submit"):
            self.window.start_gap_backfill()
            self.assertIn("disabled", self.window.run_button.state())
        self.window._on_gap_backfill_result(False, "boom")
        self.assertNotIn("disabled", self.window.run_button.state())

    def test_submitting_while_a_worker_runs_is_refused_with_a_status(self):
        self.window.worker = mock.Mock(is_running=True)
        self.window.submit()
        self.assertFalse(self.window.worker.submit.called)
        self.assertEqual(self.window.status_var.get(),
                         "背景工作進行中，請稍候再執行回測")


class VersionLinkTests(_TkCase):
    """G2: a run must be stamped with the version whose spec it actually used."""

    def _load_v1(self):
        spec = self.window.form_values().to_spec()
        self.window.load_spec(
            spec, name="fixture", version_id="v1-s1", strategy_id="s1")
        return spec

    def _captured_version_id(self):
        with mock.patch.object(self.window.worker, "submit") as submit:
            self.window.submit()
        self.assertTrue(submit.called, "submit() did not reach the worker")
        return submit.call_args[0][3]

    def test_loading_a_version_links_the_next_run(self):
        self._load_v1()
        self.assertEqual(self.window._strategy_version_id, "v1-s1")
        self.assertEqual(self._captured_version_id(), "v1-s1")

    def test_editing_after_loading_a_version_clears_the_link(self):
        self._load_v1()
        entry = self.window.entries["initial_capital"]
        entry.delete(0, "end")
        entry.insert(0, "5000")
        self.window._on_field_edit()
        self.assertIsNone(self.window._strategy_version_id)
        self.assertIn("不會連結到版本", self.window.status_var.get())
        self.assertIsNone(self._captured_version_id())

    def test_changing_a_mode_trace_also_clears_the_link(self):
        self._load_v1()
        self.window.vars["weighting"].set("fixed")
        self.assertIsNone(self.window._strategy_version_id)
        self.assertIn("不會連結到版本", self.window.status_var.get())


if __name__ == "__main__":
    unittest.main()
