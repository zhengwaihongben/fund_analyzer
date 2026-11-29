# -*- coding: utf-8 -*-
"""QDII-D2 D2-09: price/FX conflict detection."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import unittest
from datetime import date
from pathlib import Path

from fa.data.quality_checks import (
    FX_REVISION_TOLERANCE,
    detect_fx_conflicts,
    detect_price_conflicts,
)


class ConflictTests(unittest.TestCase):
    def test_price_conflict_reports_signed_delta(self) -> None:
        rows = detect_price_conflicts(
            {("AAA", date(2026, 1, 2)): 1.0},
            {("AAA", date(2026, 1, 2)): 1.5})
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0].delta, 0)
        self.assertEqual(rows[0].key, "AAA")
        self.assertEqual(rows[0].day, date(2026, 1, 2))

    def test_price_tolerance_is_relative(self) -> None:
        self.assertEqual(detect_price_conflicts(
            {("AAA", date(2026, 1, 2)): 1.0},
            {("AAA", date(2026, 1, 2)): 1.0 + 1e-10}), ())
        rows = detect_price_conflicts(
            {("AAA", date(2026, 1, 2)): 1.0},
            {("AAA", date(2026, 1, 2)): 1.0 + 2e-8})
        self.assertEqual(len(rows), 1)

    def test_fx_conflict_only_compares_overlapping_days(self) -> None:
        rows = detect_fx_conflicts(
            {("USD", date(2026, 11, 20)): 6.6665},
            {("USD", date(2026, 11, 20)): 6.67,
             ("USD", date(2026, 11, 21)): 6.66})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].key, "USD")
        self.assertEqual(rows[0].day, date(2026, 11, 20))

    def test_fx_tolerance_defaults_to_one_e_minus_six(self) -> None:
        self.assertAlmostEqual(FX_REVISION_TOLERANCE, 1e-6)

    def test_audit_script_exposes_the_ticker_option(self) -> None:
        path = Path(__file__).resolve().parents[1] / "scripts" / "audit_price_conflicts.py"
        spec = importlib.util.spec_from_file_location("audit_conflicts", path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            with self.assertRaises(SystemExit) as ctx:
                module.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("--ticker", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
