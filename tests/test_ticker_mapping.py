# -*- coding: utf-8 -*-
"""Monitor-M2 M2-05: canonical ticker mapping (string decisions only)."""
from __future__ import annotations

import unittest

from fa.data.ticker_mapping import (
    REASON_UNSUPPORTED_MARKET,
    SOURCE_LEGACY,
    SOURCE_OVERRIDE,
    resolve_ticker,
    resolve_tickers,
)


class MappingTests(unittest.TestCase):
    def test_overrides_win_first(self) -> None:
        mapping = resolve_ticker("ROPSW")
        self.assertEqual(mapping.provider_symbol, "ROP.SW")
        self.assertEqual(mapping.source, SOURCE_OVERRIDE)
        self.assertTrue(mapping.mapped)
        self.assertEqual(mapping.market, "SW")

    def test_hk_codes_are_zero_padded(self) -> None:
        mapping = resolve_ticker("700")
        self.assertEqual(mapping.provider_symbol, "0700.HK")
        self.assertEqual(mapping.market, "HK")
        self.assertEqual(mapping.source, SOURCE_LEGACY)
        self.assertEqual(mapping.currency, "HKD")

    def test_us_dots_become_dashes(self) -> None:
        mapping = resolve_ticker("BRK.B")
        self.assertEqual(mapping.provider_symbol, "BRK-B")
        self.assertEqual(mapping.market, "US")
        self.assertTrue(mapping.mapped)

    def test_an_a_share_is_unmapped_with_a_reason(self) -> None:
        mapping = resolve_ticker("600519")
        self.assertFalse(mapping.mapped)
        self.assertEqual(mapping.provider_symbol, "")
        self.assertEqual(mapping.reason, REASON_UNSUPPORTED_MARKET)

    def test_resolve_tickers_preserves_order_and_keeps_unmapped(self) -> None:
        mappings = resolve_tickers(["AAPL", "600519", "700"])
        self.assertEqual([m.raw for m in mappings], ["AAPL", "600519", "700"])
        self.assertEqual([m.mapped for m in mappings], [True, False, True])
        self.assertEqual(mappings[2].provider_symbol, "0700.HK")

    def test_a_code_with_a_declared_suffix_maps_via_suffix(self) -> None:
        mapping = resolve_ticker("NESN SW")
        self.assertTrue(mapping.mapped)
        self.assertEqual(mapping.source, "suffix")
        self.assertEqual(mapping.market, "SW")


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
