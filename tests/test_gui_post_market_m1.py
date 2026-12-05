# -*- coding: utf-8 -*-
"""Monitor-M1 GUI: status bar, covered-average label, refresh cadence (§6.5)."""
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


def _payload(*, state="REGULAR_SESSION", refresh=60, est=1.25, ok=True,
             last_success=None):
    return {
        "status": "success" if ok else "error",
        "fund_code": "017436",
        "session": {
            "market": "US",
            "session_state": state,
            "calendar_source":
                "fa.utils.calendars.USCalendar(2023-2026)+us_early_closes(2023-2026)",
            "refresh_interval_seconds": refresh,
        },
        "snapshot": {
            "time_range": [utc(2026, 11, 25, 14, 59), utc(2026, 11, 25, 15, 0)],
            "fetched_at": utc(2026, 11, 25, 15, 0),
            "quote_count": 1,
        },
        "provider": {
            "provider": "yfinance",
            "ok": ok,
            "error": None if ok else "TimeoutError",
            "last_success_at": last_success,
        },
        "overall_quality": "fresh" if ok else "missing",
        "messages": ["estimate_return 是已覆蓋持倉平均，不是基金預估漲幅"],
        "yesterday_official_return": 0.5,
        "nq_futures_return": 1.0,
        "estimate_return": est,
        "covered_average_return": est,
        "known_nav_contribution": 0.9,
        "covered_weighted_return": 0.9,
        "coverage_ratio": 0.72,
        "uncovered_weight": 0.28,
        "total_weight": 1.0,
        "holdings": [
            {
                "ticker": "NVDA",
                "name": "NVIDIA",
                "weight": 50.0,
                "regular_price": 100.0,
                "post_price": 101.5,
                "change_pct": 1.5,
                "status": "",
                "quote_time": utc(2026, 11, 25, 14, 59),
                "quote_age_seconds": 60,
                "quote_session": state,
                "quality_status": "fresh",
                "reference_date": dt.date(2026, 11, 24),
                "reference_price": 100.0,
                "reference_type": "previous_regular_close",
                "provider": "yfinance",
                "quote_type": "minute_bar",
            }
        ],
    }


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
class PostMarketWindowM1Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.save_dir = Path(self._tmp.name)
        self.root = tk.Tk()
        self.root.withdraw()
        patcher = mock.patch.object(post_market.PostMarketWindow, "refresh_data",
                                    lambda self: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = post_market.PostMarketWindow(
            self.root, "017436", self.save_dir,
            clock=lambda: utc(2026, 11, 25, 15, 0),
        )
        self.addCleanup(self._tmp.cleanup)

    def tearDown(self):
        try:
            self.window.close()
        finally:
            self.root.destroy()

    def test_the_headline_is_labelled_as_the_covered_average(self):
        self.window._update_ui(_payload())
        text = self.window.lbl_estimate.cget("text")
        self.assertIn("已覆蓋持倉平均", text)
        self.assertIn("非基金預估漲幅", text)
        self.assertNotIn("平盘", text)
        self.assertNotIn("平盤", text)

    def test_the_status_bar_reports_market_session_and_eastern_time(self):
        self.window._update_ui(_payload())
        text = self.window.lbl_session.cget("text")
        self.assertIn("Market：US", text)
        self.assertIn("Session：REGULAR_SESSION", text)
        self.assertIn("美東", text)
        self.assertIn("snapshot", text)
        self.assertIn("fetched_at", text)
        self.assertIn("provider", text)
        self.assertIn("日曆：2023–2026", text)

    def test_an_overnight_session_without_provider_support_says_so(self):
        payload = _payload(state="OVERNIGHT")
        payload["session"]["trade_date"] = "2026-12-07"
        payload["session_quotes_supported"] = False
        self.window._update_ui(payload)
        text = self.window.lbl_session.cget("text")
        self.assertIn("隔夜交易中（21:00–04:00", text)
        self.assertIn("行情來源不提供隔夜資料", text)
        self.assertIn("NAV 錨點仍是 16:00 收盤競價", text)

    def test_a_closed_session_is_labelled_last_known(self):
        self.window._update_ui(_payload(state="CLOSED", refresh=300))
        text = self.window.lbl_session.cget("text")
        self.assertIn("休市（最後已知資料，非即時）", text)
        self.assertIn("last_known", text)

    def test_an_unknown_calendar_year_says_the_table_ends_in_2026(self):
        self.window._update_ui(_payload(state="UNKNOWN", refresh=300))
        text = self.window.lbl_session.cget("text")
        self.assertIn("日曆只到 2023–2026", text)
        self.assertIn("未收錄此年份", text)

    def test_an_early_close_labels_the_one_pm_close_and_keeps_sixty_seconds(self):
        self.window._update_ui(_payload(state="EARLY_CLOSE", refresh=60))
        text = self.window.lbl_session.cget("text")
        self.assertIn("Session：EARLY_CLOSE", text)
        self.assertIn("早收後（13:00 收市）", text)
        self.assertEqual(self.window._refresh_interval_ms, 60000)

    def test_the_refresh_cadence_comes_from_the_session_payload(self):
        self.window._update_ui(_payload(state="CLOSED", refresh=300))
        self.assertEqual(self.window._refresh_interval_ms, 300000)
        self.window._update_ui(_payload(refresh=60))
        self.assertEqual(self.window._refresh_interval_ms, 60000)

    def test_the_contribution_is_printed_once(self):
        """Monitor-M2 M2-01: one contribution line, never the same value twice."""
        self.window._update_ui(_payload())
        detail = self.window.lbl_detail.cget("text")
        self.assertEqual(detail.count("对净值贡献"), 1)
        self.assertIn("已覆盖部分对净值贡献", detail)
        self.assertIn("未覆盖权重", detail)

    def test_a_provider_failure_keeps_the_previous_numbers(self):
        self.window._update_ui(_payload(last_success="2026-11-25T14:00:00+00:00"))
        before = self.window.lbl_estimate.cget("text")
        self.window._show_provider_failure(RuntimeError("boom"))
        text = self.window.lbl_session.cget("text")
        self.assertIn("provider error: RuntimeError", text)
        self.assertIn("上次成功更新", text)
        self.assertEqual(self.window.lbl_estimate.cget("text"), before)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
