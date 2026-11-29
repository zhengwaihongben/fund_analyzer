# -*- coding: utf-8 -*-
"""QDII-D5-01: the asset-class policy table and its invariants."""
from __future__ import annotations

import unittest

from fa.models.asset import SUPPORTED_ASSET_TYPES, AssetType
from fa.models.asset_policy import (
    ASSET_CLASS_POLICIES,
    DEFERRED_REASONS,
    MODEL_DEFERRED,
    MODEL_FIXED_RATE,
    MODEL_NAV_RATIO,
    MODEL_PRICE_RATIO,
    MODEL_TOTAL_RETURN_PRICE,
    PRICE_FIELD_TOKENS,
    VALUATION_MODELS,
    coverage_eligible_types,
    deferred_asset_types,
    deferred_reason,
    policy_for,
    validate_policy_table,
)


class PolicyTableTests(unittest.TestCase):
    def test_every_asset_type_has_exactly_one_row(self) -> None:
        self.assertEqual(len(ASSET_CLASS_POLICIES), len(list(AssetType)))
        for member in AssetType:
            self.assertIn(member, ASSET_CLASS_POLICIES)

    def test_the_table_is_valid(self) -> None:
        self.assertEqual(validate_policy_table(), ())

    def test_coverage_eligible_rows_match_the_estimator(self) -> None:
        self.assertEqual(coverage_eligible_types(), SUPPORTED_ASSET_TYPES)

    def test_six_types_are_deferred(self) -> None:
        self.assertEqual(len(deferred_asset_types()), 6)
        self.assertEqual(
            deferred_asset_types(),
            frozenset({AssetType.MONEY_MARKET, AssetType.BOND, AssetType.FUND,
                       AssetType.DERIVATIVE, AssetType.OTHER, AssetType.UNKNOWN}),
        )

    def test_eligible_rows_have_no_deferred_reason(self) -> None:
        for member in coverage_eligible_types():
            self.assertEqual(deferred_reason(member), "")
            self.assertFalse(policy_for(member).deferred)

    def test_reasons_are_in_the_closed_set(self) -> None:
        for member in AssetType:
            policy = policy_for(member)
            if policy.coverage_eligible:
                continue
            self.assertIn(policy.deferred_reason, DEFERRED_REASONS)
            self.assertEqual(policy.deferred_reason, deferred_reason(member))

    def test_reason_codes_are_the_expected_ones(self) -> None:
        expected = {
            AssetType.MONEY_MARKET: "provider-capability-missing",
            AssetType.BOND: "missing-coupon-fields",
            AssetType.FUND: "no-nav-provider",
            AssetType.DERIVATIVE: "requires-contract-terms",
            AssetType.OTHER: "no-valuation-model",
            AssetType.UNKNOWN: "asset-type-unconfirmed",
        }
        for member, reason in expected.items():
            self.assertEqual(deferred_reason(member), reason)

    def test_models_are_declared(self) -> None:
        for member in AssetType:
            self.assertIn(policy_for(member).valuation_model, VALUATION_MODELS)
        self.assertEqual(policy_for(AssetType.UNKNOWN).valuation_model, MODEL_DEFERRED)

    def test_deferred_types_are_not_coverage_eligible(self) -> None:
        # money_market and fund declare nav-ratio (the model they would need)
        # yet stay deferred because no provider supplies the NAV series.
        for member in deferred_asset_types():
            policy = policy_for(member)
            self.assertFalse(policy.coverage_eligible, member.value)
            self.assertTrue(policy.deferred, member.value)
            self.assertIn(policy.valuation_model,
                          (MODEL_DEFERRED, MODEL_NAV_RATIO), member.value)

    def test_each_model_appears_at_least_once(self) -> None:
        used = {policy_for(member).valuation_model for member in AssetType}
        self.assertEqual(used, set(VALUATION_MODELS))

    def test_price_fields_are_known_tokens(self) -> None:
        for member in AssetType:
            for field_name in policy_for(member).price_fields:
                self.assertIn(field_name, PRICE_FIELD_TOKENS)

    def test_fixed_rate_declares_annual_rate(self) -> None:
        cash = policy_for(AssetType.CASH)
        self.assertEqual(cash.valuation_model, MODEL_FIXED_RATE)
        self.assertIn("annual_rate", cash.price_fields)

    def test_bond_etf_requires_total_return(self) -> None:
        bond_etf = policy_for(AssetType.BOND_ETF)
        self.assertEqual(bond_etf.valuation_model, MODEL_TOTAL_RETURN_PRICE)
        self.assertTrue(bond_etf.requires_total_return)
        self.assertEqual(bond_etf.price_fields, ("adj_close",))

    def test_nav_ratio_types_name_the_nav_field(self) -> None:
        for member in (AssetType.MONEY_MARKET, AssetType.FUND):
            policy = policy_for(member)
            self.assertEqual(policy.valuation_model, MODEL_NAV_RATIO)
            self.assertIn("nav", policy.price_fields)

    def test_policy_for_accepts_strings(self) -> None:
        self.assertIs(policy_for("bond").asset_type, AssetType.BOND)
        self.assertIs(policy_for(AssetType.EQUITY).asset_type, AssetType.EQUITY)

    def test_equity_and_etfs_share_the_price_ratio_model(self) -> None:
        for member in (AssetType.EQUITY, AssetType.ETF, AssetType.EQUITY_ETF):
            self.assertEqual(policy_for(member).valuation_model, MODEL_PRICE_RATIO)

    def test_every_row_is_documented(self) -> None:
        for member in AssetType:
            policy = policy_for(member)
            self.assertTrue(policy.basis.strip(), member.value)
            self.assertTrue(policy.currency_rule.strip(), member.value)
            self.assertTrue(policy.valuation_time_rule.strip(), member.value)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
