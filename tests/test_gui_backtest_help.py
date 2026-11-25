# -*- coding: utf-8 -*-
"""F4: parameter help, unit previews and the pre-run check.

The expectations are deliberately split in two: the pure helpers are tested
without Tk at all, and the window tests only prove that the widgets *call* the
helpers and route the result to the right place.  A GUI that converts values
itself, or that opens a dialog from the preflight, fails here.
"""
from __future__ import annotations

import gc
import tkinter as tk
import unittest
from unittest import mock

from fa.gui import backtest_window as window_module
from fa.gui.backtest_window import (
    ANCHOR_DEFAULTS,
    HELP_LINES,
    BacktestForm,
    BacktestWindow,
    check_form,
)
from fa.gui.formatting import (
    anchor_text,
    bps_from_ratio,
    pct_from_bps,
    pct_from_ratio,
    weights_preview,
    weights_preview_text,
)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------
class ConversionTests(unittest.TestCase):
    """F4-A01: the three conversions agree with the units shown to the user."""

    def test_ratio_to_percent(self):
        self.assertEqual(pct_from_ratio(0.02), "2.00%")
        self.assertEqual(pct_from_ratio(0.0005), "0.05%")
        self.assertEqual(pct_from_ratio(0), "0.00%")

    def test_ratio_to_bps(self):
        self.assertEqual(bps_from_ratio(0.0005), "5.0 bps")
        self.assertEqual(bps_from_ratio(0.02), "200.0 bps")

    def test_bps_to_percent(self):
        self.assertEqual(pct_from_bps(10), "0.10%")
        self.assertEqual(pct_from_bps(20), "0.20%")

    def test_unparseable_values_degrade_instead_of_raising(self):
        self.assertEqual(pct_from_ratio("abc"), "—")
        self.assertEqual(bps_from_ratio(None), "—")
        self.assertEqual(pct_from_bps(""), "—")


class AnchorTextTests(unittest.TestCase):
    """F4-A02: the anchor means a weekday, a day of the month, or nothing."""

    def test_daily_has_no_anchor(self):
        self.assertEqual(anchor_text("daily", ""), "每日（無錨點）")

    def test_weekly_names_the_weekday(self):
        self.assertEqual(anchor_text("weekly", "0"), "每週一")
        self.assertEqual(anchor_text("weekly", "4"), "每週五")

    def test_monthly_and_quarterly_name_the_day(self):
        self.assertEqual(anchor_text("monthly", "1"), "每月第 1 個交易日")
        self.assertEqual(anchor_text("quarterly", "15"), "每季第 15 個交易日")

    def test_day_31_explains_the_short_month_rule(self):
        self.assertIn("最後交易日", anchor_text("monthly", "31"))

    def test_invalid_values_are_not_papered_over(self):
        self.assertEqual(anchor_text("monthly", "99"), "—")
        self.assertEqual(anchor_text("weekly", "x"), "—")


class WeightsPreviewTests(unittest.TestCase):
    """F4-A05: the total is shown, not silently normalised."""

    def test_total_matches_the_typed_values(self):
        preview = weights_preview("LLY=0.6, 0700=0.4")
        self.assertAlmostEqual(preview.total, 1.0)
        self.assertTrue(preview.ok)
        self.assertAlmostEqual(preview.error, 0.0, places=9)

    def test_a_broken_total_is_reported(self):
        preview = weights_preview("LLY=0.5")
        self.assertFalse(preview.ok)
        self.assertIn("-0.5", weights_preview_text(preview))

    def test_unparsable_text_has_no_total(self):
        preview = weights_preview("not a weight")
        self.assertIsNone(preview.total)
        self.assertEqual(weights_preview_text(preview), "合計：無法解析")


class CheckFormTests(unittest.TestCase):
    """F4-A06: errors are errors, warnings stay warnings, facts are read-only."""

    def _form(self, **overrides) -> BacktestForm:
        values = dict(
            start="2023-01-03",
            end="2025-02-28",
            weighting="equal",
            universe=[{"ticker": "LLY", "market": "US", "currency": "USD"}],
        )
        values.update(overrides)
        return BacktestForm(**values)

    def test_an_invalid_form_has_an_error_and_no_facts(self):
        check = check_form(self._form(start=""))
        self.assertEqual(len(check.errors), 1)
        self.assertEqual(check.warnings, ())
        self.assertEqual(check.facts, ())

    def test_a_short_period_warns_but_is_not_an_error(self):
        check = check_form(self._form(end="2025-02-28", start="2025-01-06"))
        self.assertEqual(check.errors, ())
        self.assertTrue(any("不足兩年" in item for item in check.warnings))
        self.assertTrue(check.facts)

    def test_a_clean_form_has_no_warnings(self):
        check = check_form(self._form())
        self.assertEqual(check.errors, ())
        self.assertEqual(check.warnings, ())

    def test_facts_quote_the_engine_units(self):
        check = check_form(self._form())
        facts = dict(check.facts)
        self.assertIn("天）", facts["期間"])
        self.assertEqual(facts["策略錨點"], "2023-01-03")
        self.assertIn("bps", facts["成本"])
        self.assertIn("1 檔", facts["標的"])


# ---------------------------------------------------------------------------
# Window behaviour
# ---------------------------------------------------------------------------
class _TkCase(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.window = BacktestWindow(self.root)
        self.set_entry("start", "2023-01-03")
        self.set_entry("end", "2025-02-28")

    def tearDown(self):
        try:
            self.window.worker.close(timeout=0.2)
        except Exception:
            pass
        try:
            self.window.destroy()
        finally:
            self.root.destroy()
        gc.collect()

    def set_entry(self, key: str, value: str) -> None:
        entry = self.window.entries[key]
        entry.delete(0, "end")
        entry.insert(0, value)

    def set_universe(self, *rows: str) -> None:
        self.window.universe_text.delete("1.0", "end")
        self.window.universe_text.insert("1.0", "\n".join(rows))


class AnchorEntryStateTests(_TkCase):
    """F4-A03/A04: the anchor widget follows the frequency."""

    def test_daily_disables_and_clears_the_anchor(self):
        self.set_entry("rebalance_anchor", "5")
        self.window.vars["rebalance_frequency"].set("daily")
        entry = self.window.entries["rebalance_anchor"]
        self.assertTrue(entry.instate(["disabled"]))
        self.assertEqual(entry.get(), "")

    def test_each_frequency_gets_its_own_default(self):
        for frequency, expected in ANCHOR_DEFAULTS.items():
            self.window.vars["rebalance_frequency"].set(frequency)
            self.assertEqual(self.window.entries["rebalance_anchor"].get(),
                             expected, frequency)

    def test_changing_frequency_resets_a_stale_anchor(self):
        self.window.vars["rebalance_frequency"].set("monthly")
        self.set_entry("rebalance_anchor", "9")
        self.window.vars["rebalance_frequency"].set("weekly")
        self.assertEqual(self.window.entries["rebalance_anchor"].get(), "0")

    def test_an_out_of_range_anchor_is_restored_to_the_default(self):
        self.window.vars["rebalance_frequency"].set("monthly")
        self.set_entry("rebalance_anchor", "99")
        self.window._sync_anchor()
        self.assertEqual(self.window.entries["rebalance_anchor"].get(), "1")


class LivePreviewTests(_TkCase):
    """F4-A07: the preview reads the values the user typed, and never edits them."""

    def test_fixed_weights_show_their_total(self):
        self.window.vars["weighting"].set("fixed")
        self.window.vars["rebalance_frequency"].set("monthly")
        self.set_entry("target_weights", "LLY=0.6, 0700=0.4")
        self.window._refresh_preview()
        text = self.window.preview_text.get("1.0", "end")
        self.assertIn("合計：1.000000", text)
        self.assertIn("每月第 1 個交易日", text)

    def test_a_weight_total_that_is_not_one_is_marked_in_red(self):
        self.window.vars["weighting"].set("fixed")
        self.set_entry("target_weights", "LLY=0.6, 0700=0.3")
        self.window._refresh_preview()
        text = self.window.preview_text.get("1.0", "end")
        self.assertIn("誤差 -0.100000", text)
        tagged = self.window.preview_text.tag_ranges("warn")
        self.assertEqual(len(tagged), 2)
        start, end = tagged
        self.assertIn("目標權重", self.window.preview_text.get(start, end))
        self.assertIn("0.900000", self.window.preview_text.get(start, end))

    def test_a_correct_weight_total_is_not_tagged(self):
        self.window.vars["weighting"].set("fixed")
        self.set_entry("target_weights", "LLY=0.6, 0700=0.4")
        self.window._refresh_preview()
        self.assertEqual(self.window.preview_text.tag_ranges("warn"), ())

    def test_commission_and_drift_show_both_units(self):
        self.set_entry("drift_threshold", "0.02")
        self.set_entry("commission_rate", "0.0005")
        self.set_entry("slippage_bps", "10")
        self.window._refresh_preview()
        text = self.window.preview_text.get("1.0", "end")
        self.assertIn("2.00%", text)
        self.assertIn("5.0 bps", text)
        self.assertIn("0.10%", text)

    def test_momentum_window_is_explained_in_sessions(self):
        self.window.vars["weighting"].set("momentum")
        self.set_entry("momentum_window", "20")
        self.window._refresh_preview()
        text = self.window.preview_text.get("1.0", "end")
        self.assertIn("20 個交易日", text)

    def test_preview_does_not_rewrite_the_typed_value(self):
        self.set_entry("drift_threshold", "0.02")
        self.window._refresh_preview()
        self.assertEqual(self.window.entries["drift_threshold"].get(), "0.02")


class SubmitFlowTests(_TkCase):
    """F4-A08/A09: warnings need a confirmation, errors do not start a worker."""

    def test_an_error_writes_the_status_and_starts_nothing(self):
        self.set_entry("start", "")
        with mock.patch.object(window_module.WorkerBridge, "submit") as submit:
            self.window.submit()
        submit.assert_not_called()
        self.assertEqual(self.window.state, window_module.IDLE_STATE)
        self.assertTrue(self.window.status_var.get().startswith("設定錯誤"))
        self.assertEqual(self.window.last_check.errors, (self.window.status_var.get()[5:],))

    def test_cancelling_the_warning_leaves_the_form_untouched(self):
        self.set_entry("end", "2025-02-28")
        self.set_entry("start", "2025-01-06")
        with mock.patch.object(window_module.messagebox, "askyesno",
                               return_value=False) as ask, \
                mock.patch.object(window_module.WorkerBridge, "submit") as submit:
            self.window.submit()
        ask.assert_called_once()
        self.assertEqual(ask.call_args.args[0], "執行前提醒")
        submit.assert_not_called()
        self.assertIn("已取消", self.window.status_var.get())
        self.assertEqual(self.window.state, window_module.IDLE_STATE)

    def test_confirming_the_warning_starts_the_worker(self):
        self.set_entry("end", "2025-02-28")
        self.set_entry("start", "2025-01-06")
        with mock.patch.object(window_module.messagebox, "askyesno",
                               return_value=True), \
                mock.patch.object(window_module.WorkerBridge, "submit") as submit:
            self.window.submit()
        submit.assert_called_once()
        self.assertEqual(self.window.state, window_module.RUNNING_STATE)

    def test_preflight_ignores_warnings_and_never_asks(self):
        self.set_entry("end", "2025-02-28")
        self.set_entry("start", "2025-01-06")
        with mock.patch.object(window_module.messagebox, "askyesno") as ask, \
                mock.patch.object(window_module.WorkerBridge, "submit") as submit:
            self.window.start_preflight()
        ask.assert_not_called()
        submit.assert_called_once()
        self.assertEqual(self.window.status_var.get(), "檢查資料中…")

    def test_preflight_stops_on_an_invalid_form(self):
        self.set_entry("start", "")
        with mock.patch.object(window_module.WorkerBridge, "submit") as submit:
            self.window.start_preflight()
        submit.assert_not_called()
        self.assertTrue(self.window.status_var.get().startswith("設定錯誤"))


class CheckPanelTests(_TkCase):
    """F4-A10: the panel shows the same facts the check computed."""

    def test_the_panel_renders_facts_and_warnings(self):
        self.set_entry("start", "2025-01-06")
        self.set_entry("end", "2025-02-28")
        check = check_form(self.window.form_values())
        self.window._show_check(check)
        text = self.window.check_text.get("1.0", "end")
        self.assertIn("可以執行（有提醒）", text)
        self.assertIn("策略錨點", text)
        self.assertIn("提醒 1", text)
        self.assertIs(self.window.last_check, check)

    def test_the_panel_renders_errors_without_facts(self):
        self.set_entry("start", "")
        check = check_form(self.window.form_values())
        self.window._show_check(check)
        text = self.window.check_text.get("1.0", "end")
        self.assertIn("設定錯誤，尚不能執行", text)
        self.assertIn("錯誤 1", text)
        self.assertNotIn("策略錨點", text)


class HelpTabTests(_TkCase):
    """F4-A11: the help tab names every unit the engine uses."""

    def test_help_covers_the_units(self):
        self.assertEqual(self.window.help_text.get("1.0", "end").strip(),
                         "\n".join(HELP_LINES).strip())

    def test_help_mentions_the_engine_units(self):
        text = "\n".join(HELP_LINES)
        for needle in ("交易日", "bps", "CNY", "0–1", "TICKER=weight"):
            self.assertIn(needle, text, needle)


if __name__ == "__main__":
    unittest.main()
