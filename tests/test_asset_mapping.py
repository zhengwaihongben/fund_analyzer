# -*- coding: utf-8 -*-
"""QDII-D1 asset vocabulary, identification fields and symbol mappings."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from fa.analysis.returns import calculate_asset
from fa.data.database.connection import connect
from fa.data.database.repository import Repository
from fa.data.qdii_holdings import EQUITY_TABLE_MARKER, _source_asset_type
from fa.models.asset import (
    PRICED_ASSET_TYPES,
    SUPPORTED_ASSET_TYPES,
    Asset,
    AssetType,
    AssetValidationError,
)


class VocabularyTests(unittest.TestCase):
    def test_bond_and_fund_no_longer_alias_to_priced_types(self) -> None:
        self.assertIs(AssetType.parse("bond"), AssetType.BOND)
        self.assertIs(AssetType.parse("fund"), AssetType.FUND)
        self.assertIs(AssetType.parse("bond_etf"), AssetType.BOND_ETF)
        self.assertIs(AssetType.parse("equity_etf"), AssetType.EQUITY_ETF)

    def test_only_equity_etf_was_added_to_the_supported_set(self) -> None:
        self.assertIn(AssetType.EQUITY_ETF, SUPPORTED_ASSET_TYPES)
        self.assertIn(AssetType.EQUITY_ETF, PRICED_ASSET_TYPES)
        for excluded in (AssetType.BOND, AssetType.FUND, AssetType.MONEY_MARKET,
                         AssetType.DERIVATIVE, AssetType.OTHER):
            self.assertNotIn(excluded, SUPPORTED_ASSET_TYPES)

    def test_source_table_type_is_recorded_as_evidence(self) -> None:
        role, source, confidence = _source_asset_type(
            {"Quarter": f"{EQUITY_TABLE_MARKER} 2025-03-31"})
        self.assertEqual(role, "equity")
        self.assertIn("source-declared", source)
        self.assertAlmostEqual(confidence, 0.9)
        self.assertEqual(_source_asset_type({"Quarter": "基金投资明细"}), ("unknown", "", None))


class AssetFieldTests(unittest.TestCase):
    def test_identification_fields_round_trip(self) -> None:
        asset = Asset(asset_id="AAPL", name="Apple", asset_type=AssetType.EQUITY,
                      ticker="AAPL", market="US", currency="USD", weight=0.1,
                      identifier="AAPL", asset_type_source="import",
                      asset_type_confidence=0.8, provider_symbol="AAPL",
                      mapping_status="mapped")
        payload = asset.to_dict()
        for key in ("identifier", "asset_type_source", "asset_type_confidence",
                    "provider_symbol", "mapping_status"):
            self.assertIn(key, payload)
        self.assertEqual(Asset.from_dict(payload).identifier, "AAPL")

    def test_confidence_must_be_a_probability(self) -> None:
        with self.assertRaises(AssetValidationError):
            Asset(asset_id="A", name="A", currency="USD", weight=0.1,
                  asset_type_confidence=1.5)

    def test_unknown_asset_warns_that_it_was_not_valued(self) -> None:
        asset = Asset(asset_id="X1", name="Unknown", asset_type=AssetType.UNKNOWN,
                      ticker="X1", market="US", currency="USD", weight=0.1)
        result = calculate_asset(asset, base_date=date(2025, 1, 2),
                                 target_date=date(2025, 1, 3))
        self.assertEqual(result.status.value, "unsupported-asset")
        self.assertTrue(any("因資產類型無法確認而未估值" in item
                            for item in result.warnings))

    def test_bond_holding_is_kept_but_not_valued(self) -> None:
        asset = Asset(asset_id="BOND1", name="Bond", asset_type=AssetType.BOND,
                      ticker="BOND1", market="US", currency="USD", weight=0.1)
        result = calculate_asset(asset, base_date=date(2025, 1, 2),
                                 target_date=date(2025, 1, 3))
        self.assertEqual(result.status.value, "unsupported-asset")
        self.assertTrue(result.warnings)


class MappingRepositoryTests(unittest.TestCase):
    def test_mapping_can_be_saved_loaded_and_listed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.db"
            connect(path).close()
            repository = Repository(path)
            try:
                self.assertIsNone(repository.load_symbol_mapping("AAPL", "yahoo"))
                repository.save_symbol_mapping(
                    "AAPL", "yahoo", "AAPL", source="manual", version="v1")
                stored = repository.load_symbol_mapping("AAPL", "yahoo")
                self.assertEqual(stored["provider_symbol"], "AAPL")
                self.assertEqual(stored["mapping_source"], "manual")
                self.assertEqual(stored["mapping_version"], "v1")
                self.assertIn("AAPL", [row["asset_id"]
                                       for row in repository.list_symbol_mappings()])
            finally:
                repository.close()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
