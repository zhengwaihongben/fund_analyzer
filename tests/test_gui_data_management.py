# -*- coding: utf-8 -*-
"""G1 GUI tests: the four-tab data management window.

The window uses the real application service against a temporary database; the
network pipelines are replaced by fakes so nothing here downloads anything.
"""
from __future__ import annotations

import gc
import tempfile
import time
import tkinter as tk
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import data_management as service
from fa.data import coverage as coverage_mod
from fa.data.database.repository import Repository
from fa.gui import data_management_window as window_mod
from fa.gui.data_management_window import (
    COVERAGE_COLUMNS,
    DataManagementWindow,
    coverage_rows,
    gap_rows,
    log_rows,
    plan_rows,
)
from tests.fixtures.backtesting import build_store

UTC = timezone.utc
START = date(2025, 1, 6)
END = date(2025, 3, 28)


def _outcome(inserted=1, updated=0, revisions=0, skipped=None, series=None):
    return SimpleNamespace(
        series=series if series is not None else {"X": object()},
        inserted=inserted,
        updated=updated,
        revisions=revisions,
        downloads=1,
        skipped=dict(skipped or {}),
        anomalies=[],
        warnings=[],
    )


class RowHelperTests(unittest.TestCase):
    def test_coverage_rows_render_all_scopes(self) -> None:
        row = coverage_mod.CoverageRow(
            scope="price", key="LLY", market="US", currency="USD", rows=752,
            first_date=date(2023, 11, 27), last_date=date(2026, 11, 24),
            expected_sessions=753, covered_sessions=752, coverage=0.9987,
            pit_visible_rows=752, unknown_rows=0, last_available_at=None,
            status="good",
        )
        fx = coverage_mod.CoverageRow(
            scope="fx", key="GBP", market="", currency="GBP", rows=18,
            first_date=date(2026, 11, 3), last_date=date(2026, 11, 26),
            expected_sessions=753, covered_sessions=18, coverage=0.023,
            pit_visible_rows=18, unknown_rows=0, last_available_at=None,
            status="poor",
        )
        bench = coverage_mod.CoverageRow(
            scope="benchmark", key=".NDX", market="US", currency="USD", rows=752,
            first_date=date(2023, 11, 27), last_date=date(2026, 11, 24),
            expected_sessions=753, covered_sessions=752, coverage=0.9987,
            pit_visible_rows=752, unknown_rows=0, last_available_at=None,
            status="good",
        )
        report = SimpleNamespace(price=(row,), fx=(fx,), benchmark=(bench,))
        rows = coverage_rows(report)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][0], "價格")
        self.assertEqual(rows[0][1], "LLY")
        self.assertEqual(rows[0][8], "99.87%")
        self.assertEqual(rows[0][9], "良好")
        self.assertEqual(rows[1][0], "匯率")
        self.assertEqual(rows[1][9], "不足")
        self.assertEqual(rows[2][0], "基準")
        self.assertEqual(rows[2][1], ".NDX")
        self.assertEqual(rows[2][9], "良好")

    def test_coverage_rows_render_the_benchmark_scope(self) -> None:
        bench = coverage_mod.CoverageRow(
            scope="benchmark", key=".NDX", market="US", currency="USD", rows=0,
            first_date=None, last_date=None, expected_sessions=753,
            covered_sessions=0, coverage=0.0, pit_visible_rows=0,
            unknown_rows=0, last_available_at=None, status="missing",
        )
        rows = coverage_rows(SimpleNamespace(price=(), fx=(), benchmark=(bench,)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "基準")
        self.assertEqual(rows[0][1], ".NDX")
        self.assertEqual(rows[0][-1], "缺資料")

    def test_gap_rows_translate_severity(self) -> None:
        gap = coverage_mod.GapRow(
            scope="fx", key="GBP", kind="missing_start",
            start=date(2023, 11, 27), end=date(2026, 11, 2),
            missing_sessions=766, sample_dates=(date(2023, 11, 27),),
            severity="warning", message="GBP: 766 個交易日沒有資料",
        )
        rows = gap_rows([gap])
        self.assertEqual(rows[0][0], "匯率")
        self.assertEqual(rows[0][2], "missing_start")
        self.assertEqual(rows[0][6], "警告")

    def test_plan_rows_and_empty_plan(self) -> None:
        plan = SimpleNamespace(
            segments=(SimpleNamespace(scope="price", keys=("TMO",), start=START, end=END),),
            is_empty=False, describe=lambda: ["價格：TMO 2025-01-06 … 2025-03-28"],
        )
        rows = plan_rows(plan)
        self.assertEqual(rows[0], ("價格", "TMO", "2025-01-06", "2025-03-28"))

    def test_log_rows_render_status_and_error(self) -> None:
        record = {
            "update_id": "abc", "kind": "price", "mode": "missing", "status": "partial",
            "requested_at": datetime(2026, 11, 27, 10, 30, tzinfo=UTC),
            "inserted": 6, "updated": 2, "revisions": 0,
            "errors": ["TMO：下載失敗（timeout）"],
        }
        rows = log_rows([record])
        self.assertEqual(rows[0][3], "部分失敗")
        self.assertIn("timeout", rows[0][8])


class _TkCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "g1gui.db"
        repository = Repository(self.db)
        try:
            build_store(repository, days=60)
        finally:
            repository.close()

    def tearDown(self) -> None:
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
            time.sleep(0.02)
        return False

    def window(self, **kwargs):
        window = DataManagementWindow(
            self.root, repository_path=self.db, **kwargs
        )
        self.addCleanup(window.close)
        return window

    def _dates(self, window):
        window.start_var.set(START.isoformat())
        window.end_var.set(END.isoformat())


class LayeringTests(unittest.TestCase):
    def test_the_window_does_not_import_the_data_layer(self) -> None:
        from pathlib import Path

        module = Path("fa/gui/data_management_window.py").read_text(encoding="utf-8")
        self.assertNotIn("fa.data", module)
        self.assertNotIn("update_prices", module)
        self.assertNotIn("update_fx", module)

class WindowTests(_TkCase):
    def test_four_tabs_and_initial_coverage(self) -> None:
        window = self.window()
        self._dates(window)
        self.assertEqual(
            [window.notebook.tab(index, "text") for index in range(4)],
            ["資料覆蓋（價格／匯率／基準）", "缺口（價格／匯率／基準）", "更新", "更新紀錄"],
        )
        self.assertTrue(self.pump(lambda: len(window.coverage_tree.get_children()) >= 2))
        values = window.coverage_tree.item("0", "values")
        self.assertEqual(len(values), len(COVERAGE_COLUMNS))
        self.assertTrue(self.pump(lambda: len(window.history_tree.get_children()) == 0))

    def test_benchmark_field_is_passed_in_request(self) -> None:
        window = self.window()
        self._dates(window)
        window.benchmark_var.set("NDX")
        self.assertEqual(window._request().benchmarks, ("NDX",))
        self.assertEqual(window._query()["benchmarks"], ("NDX",))
        window.benchmark_var.set("")
        self.assertEqual(window._request().benchmarks, ())

    def test_opening_the_window_never_downloads(self) -> None:
        def boom(*args, **kwargs):
            raise AssertionError("開啟視窗不應下載")

        with mock.patch.object(service, "update_prices", boom), \
                mock.patch.object(service, "update_fx", boom):
            window = self.window()
            self._dates(window)
            self.assertTrue(self.pump(lambda: len(window.coverage_tree.get_children()) >= 2))
            # The rows can be filled before the worker clears its running flag,
            # so wait for the job to finish before judging the button.
            self.assertTrue(self.pump(lambda: not window.bridge.is_running
                                      and not window._pending))
            self.assertFalse(window.bridge.is_running)
            self.assertFalse(window.run_button.instate(["!disabled"]))

    def test_bad_dates_are_rejected_without_a_job(self) -> None:
        window = self.window()
        window.start_var.set("2025-03-28")
        window.end_var.set("2025-01-06")
        window.refresh_coverage()
        self.assertIn("開始日期不可晚於結束日期", window.status_var.get())
        window.start_var.set("nope")
        window.refresh_coverage()
        self.assertIn("YYYY-MM-DD", window.status_var.get())

    def test_preview_builds_a_plan_for_missing_data(self) -> None:
        window = self.window()
        self._dates(window)
        window.tickers_var.set("TMO")
        self.assertTrue(self.pump(lambda: not window.bridge.is_running and not window._pending))
        window.preview_update()
        self.assertTrue(self.pump(lambda: window.last_plan is not None))
        self.assertFalse(window.last_plan.is_empty)
        self.assertEqual(window.last_plan.segments[0].keys, ("TMO",))
        self.assertTrue(window.run_button.instate(["!disabled"]))
        self.assertIn("TMO", window.plan_text.get("1.0", "end"))

    def test_execute_requires_confirmation(self) -> None:
        window = self.window()
        self._dates(window)
        window.tickers_var.set("TMO")
        self.assertTrue(self.pump(lambda: not window.bridge.is_running and not window._pending))
        window.preview_update()
        self.assertTrue(self.pump(lambda: window.last_plan is not None))
        with mock.patch.object(window_mod.messagebox, "askyesno", return_value=False):
            window.execute_update()
        self.assertIn("已取消更新", window.status_var.get())
        self.assertEqual(service.list_update_runs(repository_path=self.db), ())

    def _track_status(self, window):
        seen = []
        original = window.status_var.set

        def record(value):
            seen.append(value)
            original(value)

        window.status_var.set = record
        return seen

    def test_execute_writes_prices_and_a_log_row(self) -> None:
        window = self.window()
        self._dates(window)
        window.tickers_var.set("TMO")
        self.assertTrue(self.pump(lambda: not window.bridge.is_running and not window._pending))
        window.preview_update()
        self.assertTrue(self.pump(lambda: window.last_plan is not None))
        seen = self._track_status(window)
        with mock.patch.object(window_mod.messagebox, "askyesno", return_value=True), \
                mock.patch.object(service, "update_prices", return_value=_outcome(inserted=3)), \
                mock.patch.object(service, "update_fx", return_value=_outcome(inserted=0)):
            window.execute_update()
            self.assertTrue(self.pump(lambda: len(window.history_tree.get_children()) == 1))
        self.assertTrue(any(line.startswith("資料補齊") for line in seen), seen)
        runs = service.list_update_runs(repository_path=self.db)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["inserted"], 3)

    def test_a_failed_update_reports_and_keeps_the_log(self) -> None:
        window = self.window()
        self._dates(window)
        window.tickers_var.set("TMO")
        self.assertTrue(self.pump(lambda: not window.bridge.is_running and not window._pending))
        window.preview_update()
        self.assertTrue(self.pump(lambda: window.last_plan is not None))
        seen = self._track_status(window)
        with mock.patch.object(window_mod.messagebox, "askyesno", return_value=True), \
                mock.patch.object(service, "update_prices", side_effect=RuntimeError("offline")), \
                mock.patch.object(service, "update_fx", return_value=_outcome()):
            window.execute_update()
            self.assertTrue(self.pump(lambda: len(window.history_tree.get_children()) == 1))
        self.assertTrue(any("失敗" in line for line in seen), seen)
        runs = service.list_update_runs(repository_path=self.db)
        self.assertIn(runs[0]["status"], ("failed", "partial"))

    def test_close_is_bounded_while_a_job_runs(self) -> None:
        def slow(reporter, request):
            time.sleep(5)
            return None

        with mock.patch.object(window_mod, "_coverage_job", slow):
            window = DataManagementWindow(self.root, repository_path=self.db)
            self.assertTrue(self.pump(lambda: window.bridge.is_running))
            started = time.monotonic()
            window.close()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.5)
            self.assertTrue(window.closed)


if __name__ == "__main__":
    unittest.main()
