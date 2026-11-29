# -*- coding: utf-8 -*-
"""QDII-D1 scope vocabulary: top10 / partial / full_portfolio / unknown_scope."""
from __future__ import annotations

import unittest
from pathlib import Path

import pandas as pd

from fa.data.qdii_holdings import COLUMNS, _assemble
from fa.gui.formatting import scope_text

ROOT = Path(__file__).resolve().parents[1]


def _frame(count: int) -> pd.DataFrame:
    rows = []
    for index in range(count):
        ticker = f"T{index:02d}"
        rows.append({
            "ticker": ticker, "name": ticker, "weight": round(1.0 / count, 6),
            "currency_hint": "USD", "market": "US", "quarter": "2025Q1",
            "holding_date": "2025-03-31", "disclosure_date": "2025-04-21",
            "disclosure_date_estimated": True,
            "disclosure_date_type": "estimated",
            "disclosure_source": "rule:quarter_end+21",
            "disclosure_confidence": 0.3,
            "asset_type": "equity",
            "asset_type_source": "source-declared:股票投资明细",
            "asset_type_confidence": 0.9,
            "revision_id": "rev-1", "revision_no": 1, "available_at": "",
        })
    return pd.DataFrame(rows, columns=COLUMNS)


class ScopeRuleTests(unittest.TestCase):
    def test_ten_holdings_are_top10(self) -> None:
        assembled = _assemble("000001", _frame(10), "eastmoney-page", cache_hit=True)
        self.assertEqual(assembled["holdings_scope"], "top10")
        self.assertAlmostEqual(assembled["total_reported_weight"], 1.0, places=6)

    def test_more_than_ten_holdings_are_partial_not_full(self) -> None:
        assembled = _assemble("000001", _frame(11), "eastmoney-page", cache_hit=True)
        self.assertEqual(assembled["holdings_scope"], "partial")
        self.assertNotEqual(assembled["holdings_scope"], "full_portfolio")

    def test_assemble_carries_disclosure_metadata(self) -> None:
        assembled = _assemble("000001", _frame(3), "eastmoney-page", cache_hit=True)
        self.assertEqual(assembled["disclosure_date_type"], "estimated")
        self.assertEqual(assembled["disclosure_source"], "rule:quarter_end+21")
        self.assertEqual(assembled["revision_id"], "rev-1")
        self.assertTrue(assembled["disclosure_date_estimated"])

    def test_source_has_no_automatic_full_portfolio(self) -> None:
        source = (ROOT / "fa" / "data" / "qdii_holdings.py").read_text(encoding="utf-8")
        self.assertNotIn('else "full_portfolio"', source)
        self.assertIn("unknown_scope", source)


class ScopeTextTests(unittest.TestCase):
    def test_every_scope_has_a_label(self) -> None:
        self.assertEqual(scope_text("partial"), "部分揭露")
        self.assertEqual(scope_text("unknown_scope"), "口徑未知")
        self.assertEqual(scope_text("full_portfolio"), "完整組合")
        self.assertIn("前十大", scope_text("top10"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
