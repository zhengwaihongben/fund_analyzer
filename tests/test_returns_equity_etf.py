# -*- coding: utf-8 -*-
"""QDII-D5-02…04/11: the equity-ETF calculator and deferred contracts."""
from __future__ import annotations

import unittest
from datetime import date

from fa.analysis.returns import (
    EquityEtfReturnCalculator,
    calculate_asset,
    get_calculator,
    supported_asset_types,
)
from fa.models.asset import Asset, AssetType
from fa.models.asset_policy import deferred_reason, policy_for
from fa.models.market_data import PricePoint, PriceSeries
from fa.models.return_result import ReturnStatus

BASE = date(2025, 6, 5)
TARGET = date(2025, 6, 6)


def series(values, ticker="ETFX", adjusted=True):
    points = [
        PricePoint(price_date=day, close=value,
                   adj_close=value if adjusted else None,
                   market="US", currency="CNY")
        for day, value in values
    ]
    return PriceSeries.from_points(ticker, points, market="US", currency="CNY")


def asset(kind, *, weight=0.5, asset_id=None, **kwargs):
    return Asset(
        asset_id=asset_id or "A-" + kind.value,
        name=kind.value,
        asset_type=kind,
        weight=weight,
        currency="CNY",
        **kwargs,
    )


class EquityEtfCalculatorTests(unittest.TestCase):
    def test_registered_for_equity_etf_only(self) -> None:
        calculator = get_calculator(AssetType.EQUITY_ETF)
        self.assertIsInstance(calculator, EquityEtfReturnCalculator)
        self.assertEqual(calculator.asset_types, frozenset({AssetType.EQUITY_ETF}))
        self.assertIn(AssetType.EQUITY_ETF, supported_asset_types())

    def test_return_matches_a_plain_etf(self) -> None:
        prices = series([(BASE, 100.0), (TARGET, 110.0)], ticker="ETFX")
        etf = calculate_asset(asset(AssetType.ETF, asset_id="ETFX"),
                              base_date=BASE, target_date=TARGET, prices=prices)
        equity_etf = calculate_asset(
            asset(AssetType.EQUITY_ETF, asset_id="ETFX"),
            base_date=BASE, target_date=TARGET, prices=prices)
        self.assertEqual(etf.status, ReturnStatus.OK)
        self.assertEqual(equity_etf.status, ReturnStatus.OK)
        self.assertAlmostEqual(equity_etf.return_cny, 0.10, places=12)
        self.assertAlmostEqual(equity_etf.return_cny, etf.return_cny, places=12)

    def test_missing_prices_is_missing_price_not_unsupported(self) -> None:
        result = calculate_asset(asset(AssetType.EQUITY_ETF),
                                 base_date=BASE, target_date=TARGET,
                                 prices=None)
        self.assertEqual(result.status, ReturnStatus.MISSING_PRICE)


class DeferredContractTests(unittest.TestCase):
    def test_deferred_types_are_unsupported_with_extra_keys(self) -> None:
        prices = series([(BASE, 10.0), (TARGET, 11.0)], ticker="DEFERX")
        for kind in (AssetType.MONEY_MARKET, AssetType.BOND, AssetType.FUND,
                     AssetType.DERIVATIVE, AssetType.OTHER, AssetType.UNKNOWN):
            result = calculate_asset(
                asset(kind, weight=0.37, asset_id="DEFERX"),
                base_date=BASE, target_date=TARGET, prices=prices)
            self.assertEqual(result.status, ReturnStatus.UNSUPPORTED_ASSET, kind)
            self.assertAlmostEqual(result.weight, 0.37, places=12)
            self.assertTrue(result.warnings, kind)
            self.assertEqual(result.extra["asset_type"], kind.value)
            self.assertEqual(result.extra["asset_policy"],
                             policy_for(kind).valuation_model)
            self.assertEqual(result.extra["deferred_reason"], deferred_reason(kind))
            self.assertTrue(result.extra["deferred_reason"], kind)

    def test_unknown_keeps_its_original_warning(self) -> None:
        result = calculate_asset(asset(AssetType.UNKNOWN, weight=0.42),
                                 base_date=BASE, target_date=TARGET,
                                 prices=series([(BASE, 10.0), (TARGET, 11.0)]))
        self.assertIn("因資產類型無法確認而未估值", result.warnings)
        self.assertAlmostEqual(result.weight, 0.42, places=12)

    def test_bond_etf_raw_close_carries_the_reason_code(self) -> None:
        result = calculate_asset(
            asset(AssetType.BOND_ETF),
            base_date=BASE, target_date=TARGET,
            prices=series([(BASE, 100.0), (TARGET, 102.0)], adjusted=False))
        self.assertEqual(result.status, ReturnStatus.UNSUPPORTED_ASSET)
        self.assertEqual(result.extra["reason_code"], "total-return-required")
        self.assertTrue(any("總報酬" in warning for warning in result.warnings))

    def test_cash_unknown_source_is_marked_unverified(self) -> None:
        result = calculate_asset(
            asset(AssetType.CASH, interest_rate=0.02,
                  interest_rate_source="broker-note"),
            base_date=BASE, target_date=TARGET)
        self.assertEqual(result.status, ReturnStatus.OK)
        self.assertEqual(result.extra["rate_source"], "unverified")
        self.assertAlmostEqual(result.extra["annual_rate"], 0.02, places=12)
        self.assertTrue(any("不在已知清單" in warning for warning in result.warnings))

    def test_cash_known_sources_stay_untouched(self) -> None:
        for source in ("policy_rate", "market_rate", "manual"):
            result = calculate_asset(
                asset(AssetType.CASH, interest_rate=0.02,
                      interest_rate_source=source),
                base_date=BASE, target_date=TARGET)
            self.assertEqual(result.extra["rate_source"], source)
            self.assertFalse(result.warnings, source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
