# -*- coding: utf-8 -*-
"""P9：盤後頁的「成交價」與「成交基準」欄位（純資料斷言，不需要 Tk）。"""
import unittest

from fa.gui import post_market


class SettlementColumnTests(unittest.TestCase):
    def test_the_table_keeps_the_latest_quote_and_the_settlement_price_apart(self):
        self.assertIn("post", post_market.TABLE_COLUMNS)
        self.assertIn("settlement", post_market.TABLE_COLUMNS)
        self.assertIn("basis", post_market.TABLE_COLUMNS)
        self.assertEqual(post_market.TABLE_HEADINGS["settlement"], "成交价")
        self.assertEqual(post_market.TABLE_HEADINGS["basis"], "成交基准")
        self.assertEqual(post_market.TABLE_HEADINGS["post"], "最新报价")

    def test_every_column_has_a_heading_and_a_width(self):
        for column in post_market.TABLE_COLUMNS:
            self.assertIn(column, post_market.TABLE_HEADINGS)
            self.assertIn(column, post_market.TABLE_WIDTHS)

    def test_the_numeric_columns_are_right_aligned(self):
        self.assertIn("settlement", post_market.TABLE_RIGHT_ALIGNED)
        self.assertIn("post", post_market.TABLE_RIGHT_ALIGNED)
        self.assertNotIn("basis", post_market.TABLE_RIGHT_ALIGNED)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
