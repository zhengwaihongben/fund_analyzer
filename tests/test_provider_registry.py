# -*- coding: utf-8 -*-
"""QDII-D2 D2-04: provider capability registry."""
from __future__ import annotations

import unittest

from fa.data import providers
from fa.data.providers import (
    KIND_FX,
    KIND_INTRADAY,
    KIND_PRICE,
    KINDS,
    PROVIDER_CAPABILITIES,
    ProviderCapability,
    UnsupportedProvider,
    capabilities,
    providers_for,
    require_capability,
    source_priority,
)


class RegistryTests(unittest.TestCase):
    def test_kinds_cover_the_three_data_shapes(self) -> None:
        self.assertEqual(KINDS, (KIND_PRICE, KIND_FX, KIND_INTRADAY))

    def test_capabilities_returns_the_declared_record(self) -> None:
        price = capabilities("yahoo", KIND_PRICE)
        self.assertIsNotNone(price)
        assert price is not None
        self.assertEqual(price.provider, "yahoo")
        self.assertTrue(price.daily_bars)
        self.assertTrue(price.tz_metadata)
        self.assertGreaterEqual(price.delay_minutes, 0)
        self.assertIn("US", price.markets)
        fx = capabilities("yahoo", KIND_FX)
        self.assertIsNotNone(fx)
        assert fx is not None
        self.assertTrue(fx.fx_pairs)
        self.assertFalse(fx.dividends)

    def test_capability_has_the_full_field_set(self) -> None:
        fields = tuple(ProviderCapability.__dataclass_fields__)
        self.assertEqual(fields, (
            "provider", "kind", "markets", "asset_types", "daily_bars",
            "adjusted_close", "dividends", "splits", "intraday", "fx_pairs",
            "tz_metadata", "delay_minutes", "auth_required", "notes"))

    def test_unknown_provider_is_none_and_raises_on_require(self) -> None:
        self.assertIsNone(capabilities("nope", KIND_PRICE))
        with self.assertRaises(UnsupportedProvider) as ctx:
            require_capability("nope", KIND_PRICE)
        self.assertIn("yahoo", str(ctx.exception))

    def test_providers_for_and_priority_are_stable_sequences(self) -> None:
        self.assertEqual(providers_for(KIND_PRICE, market="US"), ("yahoo",))
        self.assertEqual(source_priority(KIND_PRICE), ("yahoo",))
        pairs = {(item.provider, item.kind) for item in PROVIDER_CAPABILITIES}
        self.assertIn(("yahoo", KIND_PRICE), pairs)
        self.assertIn(("yahoo", KIND_FX), pairs)

    def test_module_is_stdlib_only(self) -> None:
        imported = set(vars(providers))
        for banned in ("requests", "yfinance", "pandas", "numpy"):
            self.assertNotIn(banned, imported)


if __name__ == "__main__":
    unittest.main()
