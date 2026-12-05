# -*- coding: utf-8 -*-
"""QDII-D1 GUI/JSON quality lines: scope, disclosure evidence, coverage, PIT."""
from __future__ import annotations

import unittest

from fa.application.estimation import EstimationView
from fa.gui.formatting import disclosure_type_text, scope_text
from fa.gui.qdii_estimate import headline_text, quality_lines, summary_fields
from fa.models.estimation import LookAheadStatus, resolve_pit_status


def _view(record=None, inputs=None) -> EstimationView:
    base = {
        "fund_code": "017436", "status": "partial",
        "holdings_quarter": "2026Q3", "holdings_scope": "partial",
        "holdings_source": "eastmoney-page", "disclosure_date": "2026-10-21",
        "disclosure_date_type": "estimated",
        "disclosure_source": "rule:quarter_end+21",
        "look_ahead_status": "estimated-disclosure", "strict_pit": False,
        "total_weight": 0.6733, "coverage_ratio": 0.5, "uncovered_weight": 0.5,
        "holdings_coverage": 0.6733, "price_coverage": 0.5, "fx_coverage": 0.5,
        "valuation_coverage": 0.5, "data_quality": "partial",
        "estimated_nav": 1.1, "base_nav": 1.0,
    }
    base.update(record or {})
    return EstimationView(record=base, mode="live", run_id="r1",
                          inputs=inputs or {}, asset_rows=[])


class QualityLineTests(unittest.TestCase):
    def test_scope_weight_and_disclosure_type_are_shown(self) -> None:
        text = "\n".join(quality_lines(_view()))
        self.assertIn("口徑：部分揭露", text)
        self.assertIn("已揭露權重 67.33%", text)
        self.assertIn("披露日：2026-10-21（推算）", text)
        self.assertIn("披露來源：rule:quarter_end+21", text)

    def test_four_coverage_layers_are_shown(self) -> None:
        text = "\n".join(quality_lines(_view()))
        self.assertIn("覆蓋：已揭露", text)
        for label in ("有效價格", "有效匯率", "可估值", "未覆蓋"):
            self.assertIn(label, text)

    def test_strict_pit_is_shown_off_by_default(self) -> None:
        text = "\n".join(quality_lines(_view()))
        self.assertIn("嚴格模式：關", text)
        record = {"strict_pit": True}
        self.assertIn("嚴格模式：開",
                      "\n".join(quality_lines(_view(record=record))))

    def test_summary_has_a_pit_line(self) -> None:
        fields = dict(summary_fields(_view()))
        self.assertIn("PIT 狀態", fields)
        self.assertIn("嚴格模式：關", fields["PIT 狀態"])

    def test_nested_inputs_supply_disclosure_metadata(self) -> None:
        view = _view(inputs={"holdings": {
            "quarter": "2026Q2", "scope": "top10",
            "disclosure_date": "2026-07-21", "disclosure_date_type": "observed",
            "disclosure_source": "eastmoney", "total_weight": 0.46,
        }})
        record = dict(view.record)
        for key in ("holdings_quarter", "holdings_scope", "disclosure_date",
                    "disclosure_date_type", "disclosure_source", "total_weight"):
            record.pop(key, None)
        view = EstimationView(record=record, mode="live", run_id="r1",
                              inputs=view.inputs, asset_rows=[])
        text = "\n".join(quality_lines(view))
        self.assertIn("持倉季度：2026Q2", text)
        self.assertIn("披露日：2026-07-21（已驗證）", text)
        self.assertIn("披露來源：eastmoney", text)


class FormattingTests(unittest.TestCase):
    def test_disclosure_types_have_labels(self) -> None:
        self.assertEqual(disclosure_type_text("estimated"), "推算")
        self.assertEqual(disclosure_type_text("observed"), "已驗證")
        self.assertEqual(disclosure_type_text("unknown"), "未知")
        self.assertEqual(scope_text("partial"), "部分揭露")

    def test_pit_four_state_is_not_flattened(self) -> None:
        self.assertIs(
            resolve_pit_status(disclosure_date=None, disclosure_date_type="unknown",
                               target_date=__import__("datetime").date(2026, 1, 1)),
            LookAheadStatus.UNKNOWN)


class AwaitingCloseHeadlineTests(unittest.TestCase):
    """23/5 決策 A：awaiting-close 的標題是「延後」，不是「無法估算」。"""

    def test_headline_defers_without_leaking_the_status(self) -> None:
        view = _view({"status": "awaiting-close", "estimated_return": None,
                      "estimated_nav": None,
                      "bar_final_at": "2026-12-07T21:30:00+00:00"})
        text, emphasis = headline_text(view)
        self.assertEqual(emphasis, "muted")
        self.assertIn("延後", text)
        self.assertNotIn("awaiting-close", text)
        self.assertNotIn("無法估算", text)

    def test_summary_panel_says_when_the_bar_settles(self) -> None:
        view = _view({"status": "awaiting-close",
                      "bar_final_at": "2026-12-07T21:30:00+00:00"})
        fields = dict(summary_fields(view))
        self.assertEqual(fields.get("收盤定稿"), "2026-12-07T21:30:00+00:00")

    def test_summary_panel_has_no_settlement_row_for_a_normal_estimate(self) -> None:
        self.assertNotIn("收盤定稿", dict(summary_fields(_view())))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
