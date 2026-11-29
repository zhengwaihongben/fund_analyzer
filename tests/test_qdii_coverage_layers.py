# -*- coding: utf-8 -*-
"""QDII-D1 four coverage layers and their fixed disclosed-weight denominator."""
from __future__ import annotations

import unittest
from datetime import date

from fa.analysis.valuation.portfolio_valuation import value_portfolio
from fa.models.asset import Asset, AssetType
from fa.models.holding import HoldingSnapshot
from fa.models.return_result import (
    LOW_VALUATION_COVERAGE_REASON,
    MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE,
    AssetReturnResult,
    ReturnStatus,
)


def _snapshot(*weights: float) -> HoldingSnapshot:
    assets = [
        Asset(asset_id=f"A{index}", name=f"A{index}", asset_type=AssetType.EQUITY,
              ticker=f"A{index}", market="US", currency="USD", weight=weight)
        for index, weight in enumerate(weights)
    ]
    return HoldingSnapshot(fund_code="000001", assets=assets, quarter="2025Q1",
                           holding_date=date(2025, 3, 31),
                           disclosure_date=date(2025, 4, 21))


def _result(asset_id: str, weight: float, *, local=None, fx=None,
            status=ReturnStatus.OK) -> AssetReturnResult:
    return AssetReturnResult(asset_id=asset_id, status=status, weight=weight,
                             local_return=local, fx_return=fx, currency="USD")


class CoverageLayerTests(unittest.TestCase):
    def test_layers_share_the_disclosed_weight_denominator(self) -> None:
        snapshot = _snapshot(0.5, 0.5)
        results = [
            _result("A0", 0.5, local=0.1, fx=0.02),
            _result("A1", 0.5, local=0.05, fx=None),
        ]
        portfolio = value_portfolio(snapshot, results)
        self.assertAlmostEqual(portfolio.holdings_coverage, 1.0)
        self.assertAlmostEqual(portfolio.price_coverage, 1.0)
        self.assertAlmostEqual(portfolio.fx_coverage, 0.5)
        self.assertAlmostEqual(portfolio.valuation_coverage, 0.5)
        # Legacy coverage stays "share of the fund": only A0 is usable.
        self.assertAlmostEqual(portfolio.coverage_ratio, 0.5)
        self.assertAlmostEqual(portfolio.coverage_of_known, 0.5)

    def test_missing_price_removes_only_the_price_layer(self) -> None:
        snapshot = _snapshot(0.6, 0.4)
        results = [
            _result("A0", 0.6, local=0.1, fx=0.01),
            _result("A1", 0.4, local=None, fx=0.02,
                    status=ReturnStatus.MISSING_PRICE),
        ]
        portfolio = value_portfolio(snapshot, results)
        self.assertAlmostEqual(portfolio.price_coverage, 0.6)
        self.assertAlmostEqual(portfolio.fx_coverage, 1.0)
        self.assertAlmostEqual(portfolio.valuation_coverage, 0.6)

    def test_low_valuation_coverage_warns_but_does_not_reject(self) -> None:
        snapshot = _snapshot(0.95, 0.05)
        results = [
            _result("A0", 0.95, local=None, fx=None,
                    status=ReturnStatus.MISSING_PRICE),
            _result("A1", 0.05, local=0.2, fx=0.01),
        ]
        portfolio = value_portfolio(snapshot, results)
        self.assertIsNotNone(portfolio.estimated_return)
        self.assertAlmostEqual(portfolio.valuation_coverage, 0.05)
        self.assertLess(portfolio.valuation_coverage,
                        MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE)
        self.assertTrue(any(LOW_VALUATION_COVERAGE_REASON in warning
                            for warning in portfolio.warnings))

    def test_json_contains_all_four_layers(self) -> None:
        portfolio = value_portfolio(_snapshot(1.0),
                                    [_result("A0", 1.0, local=0.1, fx=0.0)])
        payload = portfolio.to_dict()
        for key in ("holdings_coverage", "price_coverage", "fx_coverage",
                    "valuation_coverage"):
            self.assertIn(key, payload)
        self.assertAlmostEqual(payload["valuation_coverage"], 1.0)


class AssetUsabilityTests(unittest.TestCase):
    def test_price_and_fx_usability_are_independent(self) -> None:
        priced_only = _result("A0", 0.5, local=0.1, fx=None)
        self.assertTrue(priced_only.price_usable)
        self.assertFalse(priced_only.fx_usable)
        missing_price = _result("A1", 0.5, local=None, fx=0.01,
                                status=ReturnStatus.MISSING_PRICE)
        self.assertFalse(missing_price.price_usable)
        self.assertTrue(missing_price.fx_usable)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
