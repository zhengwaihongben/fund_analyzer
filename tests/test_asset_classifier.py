# -*- coding: utf-8 -*-
"""QDII-D5-05: name-based classification without guessing asset classes."""
from __future__ import annotations

import unittest

from fa.data.asset_classifier import (
    BOND_ETF_MARKERS,
    CASH_MARKERS,
    ETF_MARKERS,
    MONEY_MARKET_MARKERS,
    build_assets,
    classify_asset_type,
    normalise_ticker,
)
from fa.models.asset import AssetType


class MoneyMarketMarkerTests(unittest.TestCase):
    def test_the_marker_list_has_ten_entries(self) -> None:
        self.assertEqual(len(MONEY_MARKET_MARKERS), 10)

    def test_every_marker_classifies_as_money_market(self) -> None:
        for marker in MONEY_MARKET_MARKERS:
            kind, evidence = classify_asset_type(
                ticker="", name="測試" + marker + "A", declared="")
            self.assertIs(kind, AssetType.MONEY_MARKET, marker)
            self.assertEqual(evidence, "name-money-market", marker)

    def test_money_market_etf_stays_an_etf(self) -> None:
        for name in ("貨幣市場ETF", "货币市场ETF"):
            kind, evidence = classify_asset_type(ticker="", name=name, declared="")
            self.assertIs(kind, AssetType.ETF, name)
            self.assertEqual(evidence, "name-etf")


class CashMarkerTests(unittest.TestCase):
    def test_bare_currency_words_are_not_cash(self) -> None:
        self.assertNotIn("货币", CASH_MARKERS)
        self.assertNotIn("貨幣", CASH_MARKERS)
        kind, evidence = classify_asset_type(ticker="", name="貨幣", declared="")
        self.assertIs(kind, AssetType.UNKNOWN)
        self.assertEqual(evidence, "unclassified")

    def test_deposit_names_are_cash(self) -> None:
        for name in ("货币资金", "現金", "银行存款"):
            kind, _ = classify_asset_type(ticker="", name=name, declared="")
            self.assertIs(kind, AssetType.CASH, name)


class NoInferenceTests(unittest.TestCase):
    def test_bond_fund_derivative_names_are_not_guessed(self) -> None:
        for name in ("某公司債券", "某基金", "远期外匯合約", "其他資產"):
            kind, evidence = classify_asset_type(ticker="", name=name, declared="")
            self.assertIs(kind, AssetType.UNKNOWN, name)
            self.assertEqual(evidence, "unclassified", name)

    def test_there_are_no_bond_fund_or_derivative_marker_tables(self) -> None:
        import fa.data.asset_classifier as classifier

        for attr in ("BOND_MARKERS", "FUND_MARKERS", "DERIVATIVE_MARKERS"):
            self.assertFalse(hasattr(classifier, attr), attr)

    def test_declared_types_pass_through(self) -> None:
        for declared, expected in (
            ("bond", AssetType.BOND),
            ("fund", AssetType.FUND),
            ("derivative", AssetType.DERIVATIVE),
            ("money_market", AssetType.MONEY_MARKET),
            ("equity_etf", AssetType.EQUITY_ETF),
        ):
            kind, evidence = classify_asset_type(
                ticker="", name="某標的", declared=declared)
            self.assertIs(kind, expected, declared)
            self.assertEqual(evidence, "declared")


class ExistingBehaviourTests(unittest.TestCase):
    def test_bond_etf_marker_wins_over_the_plain_etf_marker(self) -> None:
        kind, evidence = classify_asset_type(
            ticker="", name="某公司債券ETF", declared="")
        self.assertIs(kind, AssetType.BOND_ETF)
        self.assertEqual(evidence, "name-bond-etf")
        self.assertTrue(BOND_ETF_MARKERS)
        self.assertTrue(ETF_MARKERS)

    def test_manual_override_wins(self) -> None:
        kind, evidence = classify_asset_type(
            ticker="X1", name="某標的", declared="",
            overrides={"X1": AssetType.ETF})
        self.assertIs(kind, AssetType.ETF)
        self.assertEqual(evidence, "manual")

    def test_spaced_exchange_suffix_is_normalised(self) -> None:
        self.assertEqual(normalise_ticker("rop sw"), "ROP.SW")
        self.assertEqual(normalise_ticker("AAPL"), "AAPL")

    def test_build_assets_records_the_classification(self) -> None:
        assets = build_assets(
            [{"ticker": "MM1", "name": "某貨幣市場基金", "weight": 0.25,
              "currency_hint": "CNY"}])
        self.assertEqual(len(assets), 1)
        self.assertIs(assets[0].asset_type, AssetType.MONEY_MARKET)
        self.assertEqual(assets[0].extra["classification"], "name-money-market")
        self.assertAlmostEqual(assets[0].weight, 0.25)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
