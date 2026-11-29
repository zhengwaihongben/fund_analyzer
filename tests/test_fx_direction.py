# -*- coding: utf-8 -*-
"""QDII-D2 D2-08: FX quote direction validation."""
from __future__ import annotations

import dataclasses
import unittest

from fa.data.fx_provider import FX_RATE_DIRECTION, FxFetch, validate_fx_direction


class FxDirectionTests(unittest.TestCase):
    def test_direction_constant_is_cny_per_unit(self) -> None:
        self.assertEqual(FX_RATE_DIRECTION, "CNY_PER_UNIT")

    def test_plausible_rates_are_ok(self) -> None:
        self.assertEqual(validate_fx_direction("USD", 6.65)[0], "ok")
        self.assertEqual(validate_fx_direction("CHF", 7.96)[0], "ok")
        self.assertEqual(validate_fx_direction("USD", 5.0)[0], "ok")
        self.assertEqual(validate_fx_direction("USD", 9.5)[0], "ok")

    def test_inverted_rate_is_reciprocal(self) -> None:
        status, note = validate_fx_direction("USD", 1 / 6.65)
        self.assertEqual(status, "reciprocal")
        self.assertIn("CNY_PER_UNIT", note)

    def test_unknown_currency_is_named(self) -> None:
        self.assertEqual(validate_fx_direction("XXX", 1.0)[0], "unknown-currency")

    def test_non_finite_and_negative_are_out_of_band(self) -> None:
        self.assertEqual(validate_fx_direction("USD", float("nan"))[0], "out-of-band")
        self.assertEqual(validate_fx_direction("USD", float("inf"))[0], "out-of-band")
        self.assertEqual(validate_fx_direction("USD", -1.0)[0], "out-of-band")
        self.assertEqual(validate_fx_direction("USD", 1000.0)[0], "out-of-band")

    def test_fx_fetch_has_direction_fields_with_defaults(self) -> None:
        fetch = FxFetch("USD")
        self.assertIn("direction_status", {f.name for f in dataclasses.fields(FxFetch)})
        self.assertIn("direction_note", {f.name for f in dataclasses.fields(FxFetch)})
        self.assertIn(fetch.direction_status, ("unknown", "ok"))
        self.assertEqual(fetch.direction_note, "")


if __name__ == "__main__":
    unittest.main()
