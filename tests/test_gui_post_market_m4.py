# -*- coding: utf-8 -*-
"""Monitor-M4 GUI: status vocabulary, summary, controls, backoff, close (M4-01…M4-09).

驗證環境注意：Tk 初始化偶發失敗（環境級，非回歸）
------------------------------------------------
本機 conda 環境（Python 3.11.16 / Tk 8.6）會偶發在建立 ``tk.Tk()`` 的瞬間拋出::

    _tkinter.TclError: invalid command name "tcl_findLibrary"
    _tkinter.TclError: Can't find a usable init.tcl ...
    _tkinter.TclError: ... This probably means that tk wasn't installed properly.

這三個都與本例的狀態機／表格邏輯無關，判讀方式：

- 症狀會**換測試**：同一輪失敗的 case，下一輪可能換成另一條 GUI 測試；
- 單獨重跑那條測試仍可能失敗（不是「重跑就會過」的普通 flake）；
- 設定 ``TCL_LIBRARY``/``TK_LIBRARY`` 指向 env 的 ``tcl/tcl8.6``、``tcl/k8.6``
  也無改善，故不是 lib 路徑問題，是 Tk 直譯器初始化競態；
- 只有當失敗訊息**不是**上述 TclError 時，才需要當成回歸處理。後續驗證卡把本檔
  列入登記清單時，請標注「環境級、單獨重跑仍可能失敗」。
"""
import datetime as dt
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from fa.gui import post_market

UTC = dt.timezone.utc


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


def holding(ticker, *, weight, market, currency, quality, status_code,
            status="", nav=None, fx=None, cny=None, post=101.0):
    return {
        "ticker": ticker,
        "name": ticker,
        "weight": weight,
        "market": market,
        "currency": currency,
        "regular_price": 100.0 if post is not None else None,
        "post_price": post,
        "change_pct": None,
        "local_change": None,
        "fx_change": fx,
        "cny_change": cny,
        "nav_contribution": nav,
        "status": status,
        "status_code": status_code,
        "quote_time": utc(2026, 11, 27, 21, 58) if post is not None else None,
        "quote_age_seconds": 120 if post is not None else None,
        "quote_session": "POST_MARKET",
        "quality_status": quality,
        "bucket": "covered" if quality == "fresh" else "missing",
    }


def payload(**over):
    data = {
        "status": "ok",
        "fund_code": "017436",
        "session": {
            "market": "US",
            "session_state": "POST_MARKET",
            "calendar_source":
                "fa.utils.calendars.USCalendar(2023-2026)+us_early_closes(2023-2026)",
            "refresh_interval_seconds": 60,
        },
        "snapshot": {
            "time_range": [utc(2026, 11, 27, 21, 58), utc(2026, 11, 27, 21, 58)],
            "fetched_at": utc(2026, 11, 27, 15, 0),
            "quote_count": 1,
        },
        "provider": {
            "provider": "yfinance",
            "ok": True,
            "error": None,
            "error_kind": "",
            "last_success_at": "2026-11-27T14:00:00+00:00",
            "unavailable": False,
            "unavailable_reason": "",
        },
        "overall_quality": "fresh",
        "messages": ["覆蓋 60.0% 持倉，對淨值貢獻約 +0.60%"],
        "yesterday_official_return": 0.5,
        "nq_futures_return": 0.3,
        "estimate_return": 1.0,
        "covered_average_return": 1.0,
        "known_nav_contribution": 0.6,
        "covered_weighted_return": 0.6,
        "coverage_ratio": 0.6,
        "uncovered_weight": 0.4,
        "total_weight": 1.0,
        "stale_weight": 0.0,
        "missing_weight": 0.4,
        "unsupported_weight": 0.0,
        "fx_contribution": 0.1,
        "holdings": [
            holding("600519", weight=40.0, market=None, currency=None,
                    quality="missing", status_code="unsupported",
                    status="未映射（已排除）", post=None),
            holding("NVDA", weight=60.0, market="US", currency="USD",
                    quality="fresh", status_code="fresh", nav=0.6),
        ],
    }
    data.update(over)
    return data


def error_payload(**over):
    return payload(
        status="error", estimate_return=None, coverage_ratio=None,
        uncovered_weight=1.0, known_nav_contribution=None,
        covered_weighted_return=None, holdings=[], overall_quality="missing",
        messages=["❌ 所有股票均无法获取盘后数据，无法预估"],
        provider={
            "provider": "yfinance", "ok": False, "error": "boom",
            "error_kind": "provider-error", "last_success_at": None,
            "unavailable": False, "unavailable_reason": "",
        },
        **over
    )


def banner_text(window) -> str:
    parts = []
    for name in ("lbl_alert", "lbl_session", "lbl_summary", "lbl_detail",
                 "lbl_time"):
        widget = getattr(window, name, None)
        if widget is not None:
            parts.append(str(widget.cget("text")))
    return "\n".join(parts)


def _tk_available() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.withdraw()
    root.destroy()
    return True


TK_AVAILABLE = _tk_available()


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available in this environment")
class PostMarketWindowM4Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.save_dir = Path(self._tmp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        # capture the real worker BEFORE the class attribute is patched
        self._real_refresh_data = post_market.PostMarketWindow.refresh_data
        patcher = mock.patch.object(post_market.PostMarketWindow, "refresh_data",
                                    lambda self, **kw: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = post_market.PostMarketWindow(
            self.root, "017436", self.save_dir,
            clock=lambda: utc(2026, 11, 27, 22, 0),
        )
        self.addCleanup(self._tmp.cleanup)

    def tearDown(self):
        try:
            self.window.close()
        finally:
            self.root.destroy()

    # -- M4-01 ---------------------------------------------------------
    def test_status_bar_shows_last_success_and_error_kind(self):
        self.window._update_ui(payload())
        text = str(self.window.lbl_session.cget("text"))
        self.assertIn("上次成功更新", text)
        self.assertIn("09:00:00", text)
        self.assertIn("品質：fresh（即時）", text)

        bad = payload(provider=dict(payload()["provider"], ok=False,
                                    error="TimeoutError: timed out",
                                    error_kind="retry-exhausted"))
        self.window._update_ui(bad)
        text = str(self.window.lbl_session.cget("text"))
        self.assertIn("錯誤類型：retry-exhausted", text)

    def test_quality_label_is_localised(self):
        self.window._update_ui(payload(session=dict(
            payload()["session"], session_state="CLOSED",
            refresh_interval_seconds=900), overall_quality="last_known"))
        text = str(self.window.lbl_session.cget("text"))
        self.assertIn("last_known（最後已知）", text)
        self.assertNotIn("品質：fresh", text)

    # -- M4-02 ---------------------------------------------------------
    def test_summary_lists_stale_and_missing_weight(self):
        self.window._update_ui(payload(stale_weight=0.25, missing_weight=0.15,
                                      unsupported_weight=0.1))
        text = str(self.window.lbl_summary.cget("text"))
        for word in ("已知淨值貢獻", "已覆蓋平均", "覆蓋率", "過期權重",
                     "缺資料權重", "FX 貢獻", "snapshot"):
            self.assertIn(word, text)
        self.assertIn("25.0%", text)
        self.assertIn("25.0%", text)

    def test_low_coverage_banner_is_red(self):
        self.window._update_ui(payload(coverage_ratio=0.25))
        self.assertIn("覆蓋率過低", str(self.window.lbl_alert.cget("text")))
        self.assertIn("#b71c1c", str(self.window.lbl_alert.cget("foreground")))

        self.window._update_ui(payload(coverage_ratio=0.95))
        self.assertNotIn("覆蓋率過低", str(self.window.lbl_alert.cget("text")))
        self.assertEqual(str(self.window.lbl_alert.cget("text")), "")

    def test_fx_contribution_placeholder_is_dash(self):
        self.window._update_ui(payload(fx_contribution=None))
        lines = [line for line in
                 str(self.window.lbl_summary.cget("text")).splitlines()
                 if "FX" in line]
        self.assertTrue(lines)
        for line in lines:
            self.assertIn("—", line)
            self.assertNotIn("0.00", line)

    # -- M4-03 ---------------------------------------------------------
    def test_table_has_market_currency_and_contribution_columns(self):
        columns = [str(c) for c in self.window.tree["columns"]]
        for column in ("market", "session", "currency", "fx", "cny",
                       "contribution"):
            self.assertIn(column, columns)
        # P9 新增 settlement（成交价）與 basis（成交基准）兩欄：15 → 17。
        # 保持「必須存在」的逐欄斷言＋精確數量，不用長度單獨代替內容檢查。
        for column in ("settlement", "basis"):
            self.assertIn(column, columns)
        self.assertEqual(len(columns), 17)

        self.window._update_ui(payload(holdings=[
            holding("NVDA", weight=60.0, market="US", currency="USD",
                    quality="fresh", status_code="fresh")]))
        values = self.window.tree.item(
            self.window.tree.get_children()[0], "values")
        row = {column: str(values[i]) for i, column in enumerate(columns)}
        self.assertEqual(row["contribution"], "--")
        self.assertEqual(row["fx"], "--")
        self.assertEqual(row["cny"], "--")
        self.assertEqual(row["market"], "US")

    # -- M4-04 ---------------------------------------------------------
    def test_status_cell_uses_code_and_chinese_gloss(self):
        self.window._update_ui(payload())
        columns = [str(c) for c in self.window.tree["columns"]]
        rows = {}
        for iid in self.window.tree.get_children():
            values = self.window.tree.item(iid, "values")
            row = {column: str(values[i]) for i, column in enumerate(columns)}
            rows[row["ticker"]] = row
        self.assertIn("fresh", rows["NVDA"]["status"])
        self.assertIn("即時", rows["NVDA"]["status"])
        self.assertIn("unsupported", rows["600519"]["status"])
        self.assertIn("不支援", rows["600519"]["status"])

    def test_sort_by_weight_descending_then_ascending(self):
        self.window._update_ui(payload())
        columns = [str(c) for c in self.window.tree["columns"]]

        def first_ticker():
            values = self.window.tree.item(
                self.window.tree.get_children()[0], "values")
            return str(values[columns.index("ticker")])

        for column in ("weight", "local", "contribution", "age"):
            self.assertTrue(str(self.window.tree.heading(column).get("command")
                                or "").strip(), column)
        self.window._sort_by("weight")
        self.assertEqual(first_ticker(), "NVDA")
        self.window._sort_by("weight")
        self.assertEqual(first_ticker(), "600519")

    # -- M4-05 ---------------------------------------------------------
    def test_manual_refresh_button_triggers_fetch(self):
        calls = []
        self.window._fetching = False
        self.window.refresh_data = lambda **kw: calls.append(dict(kw))
        self.assertIn("刷新", str(self.window.btn_refresh.cget("text")))
        self.assertTrue(str(self.window.btn_refresh.cget("command") or ""))
        self.window.btn_refresh.invoke()
        self.assertEqual(calls, [{"manual": True}])

        # 抓取中時不得堆疊第二條線程（refresh_data 的真實守門）
        real = self._real_refresh_data
        started = []

        class FakeThread:
            def __init__(self, *args, **kwargs):
                started.append(1)

            def start(self):
                pass

            def is_alive(self):
                return False

            def join(self, timeout=None):
                pass

        self.window._fetching = True
        with mock.patch.object(post_market.threading, "Thread", FakeThread):
            real(self.window, manual=True)
            self.assertEqual(started, [])
            self.window._fetching = False
            real(self.window, manual=True)
        self.assertEqual(len(started), 1)

    def test_auto_toggle_cancels_and_reschedules(self):
        self.window._update_ui(payload())
        self.window._schedule_refresh(60000)
        self.assertIsNotNone(self.window._refresh_id)
        self.window.var_auto_refresh.set(False)
        self.window._on_auto_toggle()
        self.assertIsNone(self.window._refresh_id)
        self.window.var_auto_refresh.set(True)
        self.window._on_auto_toggle()
        self.assertIsNotNone(self.window._refresh_id)

    def test_interval_combobox_overrides_session_interval(self):
        self.window._update_ui(payload())
        self.assertEqual(self.window._base_interval_ms, 60000)
        self.window.cmb_interval.set("300 秒")
        self.window._on_interval_change()
        self.assertEqual(self.window._base_interval_ms, 300000)
        self.assertEqual(self.window._refresh_interval_ms, 300000)
        self.window.cmb_interval.set(post_market.INTERVAL_AUTO_LABEL)
        self.window._on_interval_change()
        self.window._update_ui(payload(session=dict(
            payload()["session"], refresh_interval_seconds=120)))
        self.assertEqual(self.window._base_interval_ms, 120000)

    # -- M4-06 ---------------------------------------------------------
    def test_backoff_doubles_and_caps(self):
        self.window._base_interval_ms = 60000
        for failures, expected in ((0, 60000), (1, 120000), (2, 240000),
                                   (10, 900000)):
            self.window._refresh_failures = failures
            self.assertEqual(self.window._next_delay_ms(), expected, failures)

        self.window._refresh_failures = 0
        self.window._update_ui(payload())
        self.window._show_provider_failure(RuntimeError("boom"))
        self.assertEqual(self.window._refresh_failures, 1)
        self.assertGreaterEqual(self.window._next_delay_ms(), 120000)
        self.window._update_ui(payload())
        self.assertEqual(self.window._refresh_failures, 0)

    def test_rate_limited_is_not_provider_error(self):
        provider = dict(payload()["provider"], unavailable=True,
                        unavailable_reason="rate-limited")
        self.window._update_ui(payload(provider=provider))
        self.assertIn("速率限制", banner_text(self.window))
        self.assertNotIn("provider error",
                         str(self.window.lbl_session.cget("text")))

    # -- M4-07/M4-08 ---------------------------------------------------
    def test_provider_error_reports_data_time_and_keeps_numbers(self):
        self.window._update_ui(payload())
        before = str(self.window.lbl_estimate.cget("text"))
        self.window._show_provider_failure(TimeoutError("boom"))
        banner = banner_text(self.window)
        self.assertIn("資料時間", banner)
        self.assertIn("10:00:00", banner)
        self.assertIsInstance(self.window._last_error, str)
        self.assertIn("boom", self.window._last_error)
        self.assertEqual(str(self.window.lbl_estimate.cget("text")), before)
        self.window._update_ui(payload())
        self.assertIsNone(self.window._last_error)

    def test_error_keeps_previous_rows(self):
        self.window._update_ui(payload())
        before = str(self.window.lbl_estimate.cget("text"))
        rows_before = len(self.window.tree.get_children())
        self.assertEqual(rows_before, 2)

        self.window._update_ui(error_payload())
        self.assertEqual(len(self.window.tree.get_children()), rows_before)
        self.assertEqual(str(self.window.lbl_estimate.cget("text")), before)
        banner = banner_text(self.window)
        self.assertIn("保留", banner)
        self.assertIn("非即時", banner)

    def test_first_load_error_shows_no_valid_quote(self):
        fresh = post_market.PostMarketWindow(
            self.root, "017436", self.save_dir,
            clock=lambda: utc(2026, 11, 27, 22, 0))
        try:
            fresh._update_ui(error_payload())
            self.assertEqual(len(fresh.tree.get_children()), 0)
            self.assertIn("無有效報價", str(fresh.lbl_estimate.cget("text")))
            self.assertTrue(banner_text(fresh).strip())
        finally:
            fresh.close()

    # -- M4-09 ---------------------------------------------------------
    def test_close_releases_all_after_callbacks(self):
        root = tk.Tk()
        root.withdraw()
        try:
            with mock.patch.object(post_market.PostMarketWindow, "refresh_data",
                                   lambda self, **kw: None):
                window = post_market.PostMarketWindow(root, "017436",
                                                      self.save_dir)
            scheduled = window._after(5000, lambda: None)
            self.assertIsNotNone(scheduled)
            window.close()
            self.assertEqual(str(root.tk.call("after", "info")).strip(), "")
            self.assertIsNone(window._after(5000, lambda: None))
            window._schedule_refresh(5000)
            self.assertIsNone(window._refresh_id)
            window._update_ui(payload())
        finally:
            root.destroy()


class _FakeWorkerThread:
    """Stand-in for ``threading.Thread`` that records starts and stays alive.

    The window's in-flight guard must keep at most one of these running.
    """

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.started = False
        self.alive = False
        self.join_timeout = None
        _instances.append(self)

    def start(self):
        self.started = True
        self.alive = True

    def is_alive(self):
        return self.alive

    def finish(self):
        """Simulate the worker returning from its run method."""
        self.alive = False

    def join(self, timeout=None):
        self.join_timeout = timeout
        self.alive = False


#: Every fake worker created since the last reset (per-test isolation).
_instances: list = []


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available in this environment")
class PostMarketRefreshOverlapTests(unittest.TestCase):
    """M4-05/M4-09: manual and automatic refresh never overlap."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.save_dir = Path(self._tmp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        # capture the real worker BEFORE the class attribute is patched
        self._real_refresh_data = post_market.PostMarketWindow.refresh_data
        patcher = mock.patch.object(post_market.PostMarketWindow, "refresh_data",
                                    lambda self, **kw: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = post_market.PostMarketWindow(
            self.root, "017436", self.save_dir,
            clock=lambda: utc(2026, 11, 27, 22, 0),
        )
        # route the button and the timer through the real gate on this instance
        self.window.refresh_data = (
            lambda **kw: self._real_refresh_data(self.window, **kw))
        del _instances[:]
        self.addCleanup(self._tmp.cleanup)

    def tearDown(self):
        try:
            self.window.close()
        finally:
            self.root.destroy()

    def _thread_patch(self):
        return mock.patch.object(
            post_market, "threading",
            mock.Mock(Thread=_FakeWorkerThread))

    def _started(self):
        return [thread for thread in _instances if thread.started]

    def _unfinished(self):
        return [thread for thread in self._started() if thread.is_alive()]

    def test_manual_and_auto_refresh_overlap_starts_a_single_fetch(self):
        with self._thread_patch():
            self.window.btn_refresh.invoke()  # the manual path
            self.assertEqual(len(self._started()), 1)
            self.assertEqual(len(self._unfinished()), 1)
            self.assertTrue(self.window._fetching)

            # the automatic timer fires while the manual fetch is still running
            self.window._on_refresh_timer()
            self.window.refresh_data()  # any other caller sees the same gate
            self.assertEqual(len(self._started()), 1)
            self.assertEqual(len(self._unfinished()), 1)
            self.assertTrue(self.window._fetching)

            # the worker reports back: the guard is released, nothing stacked
            self.window.result_queue.put(("ok", payload()))
            self._started()[0].finish()  # the worker exits after its result
            self.window._poll_result_queue()
            self.assertFalse(self.window._fetching)
            self.assertEqual(len(self._started()), 1)
            self.assertEqual(len(self._unfinished()), 0)

            # a later manual refresh is allowed again, still one at a time
            self.window.btn_refresh.invoke()
            self.assertEqual(len(self._started()), 2)
            self.assertEqual(len(self._unfinished()), 1)

    def test_a_failed_fetch_also_releases_the_in_flight_guard(self):
        with self._thread_patch():
            self.window.refresh_data(manual=True)
            self.assertEqual(len(self._started()), 1)

            self.window.result_queue.put(("error", RuntimeError("boom")))
            self._started()[0].finish()  # the worker exits after its error
            self.window._poll_result_queue()
            self.assertFalse(self.window._fetching)
            self.assertEqual(len(self._unfinished()), 0)

            self.window.refresh_data()
            self.assertEqual(len(self._started()), 2)

    def test_close_while_a_fetch_is_in_flight_stops_new_fetches(self):
        with self._thread_patch():
            self.window.refresh_data(manual=True)
            worker = self._started()[0]
            self.assertTrue(worker.is_alive())

            self.window.close()
            self.assertIsNotNone(worker.join_timeout)
            self.assertLessEqual(worker.join_timeout, 2.0)
            self.assertFalse(worker.is_alive())

            self.window.refresh_data()
            self.assertEqual(len(self._started()), 1)


class PostMarketWorkerM5Tests(unittest.TestCase):
    """Monitor-M5: the GUI worker freezes every snapshot (keyword-only args)."""

    def test_worker_asks_the_analysis_layer_to_persist(self):
        queue = mock.Mock()
        fake = payload()
        with mock.patch.object(post_market, "fetch_post_market_estimate",
                               return_value=fake) as patched:
            post_market._fetch_post_market_task(
                "017436", Path(tempfile.gettempdir()), queue,
                now=utc(2026, 11, 27, 22, 0))
        patched.assert_called_once()
        args, kwargs = patched.call_args
        self.assertEqual(args[0], "017436")
        self.assertTrue(kwargs.get("persist"), "GUI must pass persist=True")
        self.assertEqual(kwargs.get("now"), utc(2026, 11, 27, 22, 0))
        queue.put.assert_called_once_with(("ok", fake))

    def test_worker_reports_a_broken_cache_without_failing(self):
        queue = mock.Mock()
        broken = mock.Mock(side_effect=RuntimeError("store exploded"))
        with mock.patch.object(post_market, "fetch_post_market_estimate", broken):
            post_market._fetch_post_market_task(
                "017436", Path(tempfile.gettempdir()), queue,
                now=utc(2026, 11, 27, 22, 0))
        kind, error = queue.put.call_args[0][0]
        self.assertEqual(kind, "error")
        self.assertIsInstance(error, RuntimeError)

    def test_worker_keeps_the_keyword_only_signature(self):
        import inspect

        signature = inspect.signature(
            post_market._fetch_post_market_task)
        self.assertEqual(list(signature.parameters), [
            "fund_code", "save_dir", "result_queue", "now"])
        self.assertEqual(signature.parameters["now"].kind,
                         inspect.Parameter.KEYWORD_ONLY)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
