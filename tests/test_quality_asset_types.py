# -*- coding: utf-8 -*-
"""QDII-D5-09/10: the quality layer's three-way asset-type split."""
from __future__ import annotations

import unittest

from fa.data.providers import PROVIDER_CAPABILITIES, price_asset_types, providers_for
from fa.data.quality_policy import assess_qdii_quality
from fa.models.asset import AssetType
from fa.models.asset_policy import coverage_eligible_types, deferred_asset_types
from fa.models.return_result import AssetReturnResult, ReturnStatus
from fa.utils.data_quality import (
    BLOCKING_ASSET_TYPE_DEFERRED,
    BLOCKING_ASSET_TYPE_UNKNOWN,
    BLOCKING_MAPPING_UNRESOLVED,
    QUALITY_BLOCKING_LABELS,
    QUALITY_BLOCKING_REASONS,
    QUALITY_DIMENSIONS,
    WARN_BLOCKING_REASONS,
)


def row(kind, weight, status, *, usable=False, asset_id=None):
    kwargs = {"local_return": 0.01, "fx_return": 0.0} if usable else {}
    return AssetReturnResult(
        asset_id=asset_id or f"{kind}-{status.value}",
        status=status,
        weight=weight,
        extra={"asset_type": kind},
        **kwargs,
    )


def mixed_rows():
    return [
        row("equity", 0.4, ReturnStatus.OK, usable=True),
        row("bond", 0.2, ReturnStatus.UNSUPPORTED_ASSET),
        row("money_market", 0.1, ReturnStatus.UNSUPPORTED_ASSET),
        row("fund", 0.1, ReturnStatus.UNSUPPORTED_ASSET),
        row("derivative", 0.1, ReturnStatus.UNSUPPORTED_ASSET),
        row("unknown", 0.1, ReturnStatus.UNSUPPORTED_ASSET),
    ]


class DeferredMappingTests(unittest.TestCase):
    def test_deferred_and_unknown_are_separate_codes(self) -> None:
        report = assess_qdii_quality(mixed_rows())
        codes = set(report.blocking_reasons)
        self.assertIn(BLOCKING_ASSET_TYPE_DEFERRED, codes)
        self.assertIn(BLOCKING_ASSET_TYPE_UNKNOWN, codes)
        self.assertNotIn(BLOCKING_MAPPING_UNRESOLVED, codes)

    def test_detail_names_counts_and_reasons(self) -> None:
        report = assess_qdii_quality(mixed_rows())
        detail = report.dimension("mapping").detail
        self.assertIn("已知類型未建模 4 筆", detail)
        self.assertIn("資產類型未確認 1 筆", detail)
        for reason in ("missing-coupon-fields", "provider-capability-missing",
                       "no-nav-provider", "requires-contract-terms"):
            self.assertIn(reason, detail)

    def test_unresolved_is_still_reported(self) -> None:
        rows = [
            row("equity", 0.5, ReturnStatus.OK, usable=True),
            row("equity", 0.5, ReturnStatus.MISSING_CURRENCY, asset_id="E2"),
        ]
        report = assess_qdii_quality(rows)
        codes = set(report.blocking_reasons)
        self.assertIn(BLOCKING_MAPPING_UNRESOLVED, codes)
        self.assertNotIn(BLOCKING_ASSET_TYPE_DEFERRED, codes)
        self.assertNotIn(BLOCKING_ASSET_TYPE_UNKNOWN, codes)
        dimension = report.dimension("mapping")
        self.assertIn("未對應權重 50.0%", dimension.detail)
        self.assertAlmostEqual(dimension.coverage, 0.5, places=9)

    def test_deferred_weight_is_not_renormalised(self) -> None:
        report = assess_qdii_quality(mixed_rows())
        valuation = report.dimension("valuation")
        self.assertAlmostEqual(valuation.coverage, 0.4, places=9)
        self.assertIn("未覆蓋權重 60.0%", valuation.detail)
        self.assertAlmostEqual(report.excluded_weight, 0.6, places=9)


class ConstantsTests(unittest.TestCase):
    def test_deferred_code_and_collections(self) -> None:
        self.assertEqual(BLOCKING_ASSET_TYPE_DEFERRED, "mapping-asset-type-deferred")
        self.assertIn(BLOCKING_ASSET_TYPE_DEFERRED, WARN_BLOCKING_REASONS)
        self.assertIn(BLOCKING_ASSET_TYPE_DEFERRED, QUALITY_BLOCKING_REASONS)
        self.assertTrue(QUALITY_BLOCKING_LABELS.get(BLOCKING_ASSET_TYPE_DEFERRED))

    def test_the_six_dimensions_are_unchanged(self) -> None:
        self.assertEqual(QUALITY_DIMENSIONS,
                         ("holdings", "price", "fx", "mapping", "pit", "valuation"))


class ProviderPolicyTests(unittest.TestCase):
    def test_price_asset_types_is_the_union_of_price_capabilities(self) -> None:
        expected = set()
        for capability in PROVIDER_CAPABILITIES:
            if capability.kind == "price":
                expected.update(capability.asset_types)
        self.assertEqual(price_asset_types(), frozenset(expected))
        self.assertEqual(price_asset_types(),
                         frozenset({"equity", "equity_etf", "etf", "bond_etf"}))

    def test_eligible_priced_types_have_a_provider(self) -> None:
        served = price_asset_types()
        priced = {member.value for member in coverage_eligible_types()
                  if member is not AssetType.CASH}
        self.assertLessEqual(priced, served)

    def test_deferred_types_have_no_price_provider(self) -> None:
        served = price_asset_types()
        deferred = {member.value for member in deferred_asset_types()}
        self.assertEqual(deferred & served, set())
        for member in AssetType:
            has_provider = bool(providers_for("price", asset_type=member))
            self.assertEqual(has_provider, member.value in served, member.value)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
