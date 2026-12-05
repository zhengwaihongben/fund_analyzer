# -*- coding: utf-8 -*-
"""CLI wiring for the QDII strict-PIT flag and its summary block."""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from unittest import mock

from fa import cli


class StrictPitFlagTests(unittest.TestCase):
    def _run(self, argv):
        captured = {}

        def fake_analyze(**kwargs):
            captured.update(kwargs)
            return {}

        with mock.patch.object(sys, "argv", ["fund_analyzer.py", *argv]):
            with mock.patch.object(cli.os, "chdir"):
                with mock.patch.object(cli, "setup_logging"):
                    with mock.patch.object(cli, "apply_default_timeout"):
                        with mock.patch.object(cli, "analyze_fund", fake_analyze):
                            with contextlib.redirect_stdout(io.StringIO()):
                                cli.main()
        return captured

    def test_flag_is_off_by_default(self) -> None:
        captured = self._run(["017436"])
        self.assertIs(captured["cfg"]["qdii_strict_pit"], False)

    def test_flag_reaches_the_pipeline_config(self) -> None:
        captured = self._run(["017436", "--qdii-strict-pit"])
        self.assertIs(captured["cfg"]["qdii_strict_pit"], True)


class QdiiSummaryTests(unittest.TestCase):
    def _summary(self, **overrides):
        estimate = {
            "status": "estimated", "target_nav_date": "2026-10-22",
            "base_nav_date": "2026-10-21", "nav_lag_days": 1,
            "base_nav": 1.0, "estimated_nav": 1.01, "estimated_return": 0.01,
            "coverage_ratio": 0.5, "holdings_included": 8, "holdings_excluded": 2,
            "uncovered_weight": 0.5, "holdings_coverage": 0.6733,
            "price_coverage": 0.5, "fx_coverage": 0.5, "valuation_coverage": 0.5,
            "local_contribution": 0.008, "fx_contribution": 0.002,
            "holdings_quarter": "2026Q3", "holdings_date": "2026-09-30",
            "disclosure_date": "2026-10-21", "disclosure_date_estimated": True,
            "disclosure_date_type": "estimated", "holdings_scope": "partial",
            "holdings_source": "eastmoney-page", "quarters_available": ["2026Q3"],
            "look_ahead_status": "estimated-disclosure", "strict_pit": True,
        }
        estimate.update(overrides)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._print_qdii_summary("017436", estimate)
        return out.getvalue()

    def test_summary_reports_strict_mode_and_layers(self) -> None:
        text = self._summary()
        self.assertIn("PIT 狀態        : estimated-disclosure（嚴格模式：開）", text)
        self.assertIn("覆蓋分層", text)
        self.assertIn("已揭露 67.3%", text)
        self.assertIn("部分揭露", text)
        self.assertIn("披露日 2026-10-21（推算）", text)

    def test_summary_defaults_to_strict_mode_off(self) -> None:
        self.assertIn("嚴格模式：關", self._summary(strict_pit=False))

    def test_awaiting_close_prints_no_numbers(self) -> None:
        """決策 A：收盤競價未發生時，CLI 不得印出任何估值數字。"""
        text = self._summary(
            status="awaiting-close", estimated_nav=None, estimated_return=None,
            target_nav_date="2026-12-07",
            bar_final_at="2026-12-07T21:30:00+00:00",
            message="美股 2026-12-07 尚未定稿，暫不估算",
        )
        self.assertIn("目標交易日尚未收盤", text)
        self.assertIn("final_at=2026-12-07T21:30:00+00:00", text)
        self.assertNotIn("淨值估算", text)
        self.assertNotIn("None", text)
        self.assertNotIn("%", text)
        self.assertNotIn("+0.00", text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
