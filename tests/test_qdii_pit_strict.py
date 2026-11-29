# -*- coding: utf-8 -*-
"""QDII-D1 strict point-in-time mode for holdings selection."""
from __future__ import annotations

import inspect
import unittest
from datetime import date

import pandas as pd

from fa.analysis.nav_estimator import estimate_qdii_nav
from fa.data.qdii_holdings import select_point_in_time
from fa.models.estimation import LookAheadStatus, resolve_pit_status


def _frame(rows):
    return pd.DataFrame(rows, columns=[
        "ticker", "name", "weight", "quarter", "holding_date", "disclosure_date",
        "disclosure_date_estimated", "disclosure_date_type", "disclosure_source",
        "disclosure_evidence", "revision_id", "revision_no", "available_at",
    ])


def _row(quarter: str, holding: str, disclosure: str, kind: str,
         ticker: str = "A1", evidence: str = "") -> dict:
    return {
        "ticker": ticker, "name": ticker, "weight": 1.0, "quarter": quarter,
        "holding_date": holding, "disclosure_date": disclosure,
        "disclosure_date_estimated": kind != "observed",
        "disclosure_date_type": kind,
        "disclosure_source": "eastmoney" if kind == "observed" else "rule:quarter_end+21",
        "disclosure_evidence": evidence,
        "revision_id": f"rev-{quarter}", "revision_no": 1, "available_at": "",
    }


class PitStatusTests(unittest.TestCase):
    def test_estimated_date_is_never_verified_safe(self) -> None:
        self.assertIs(
            resolve_pit_status(disclosure_date=date(2025, 4, 21),
                               disclosure_date_type="estimated",
                               target_date=date(2026, 1, 1)),
            LookAheadStatus.ESTIMATED_DISCLOSURE)

    def test_observed_with_evidence_is_verified_safe(self) -> None:
        self.assertIs(
            resolve_pit_status(disclosure_date=date(2025, 4, 21),
                               disclosure_date_type="observed",
                               target_date=date(2026, 1, 1),
                               disclosure_source="eastmoney",
                               disclosure_evidence="sha256:abc"),
            LookAheadStatus.VERIFIED_SAFE)

    def test_observed_without_evidence_stays_unknown(self) -> None:
        self.assertIs(
            resolve_pit_status(disclosure_date=date(2025, 4, 21),
                               disclosure_date_type="observed",
                               target_date=date(2026, 1, 1)),
            LookAheadStatus.UNKNOWN)

    def test_future_disclosure_is_unsafe_regardless_of_type(self) -> None:
        self.assertIs(
            resolve_pit_status(disclosure_date=date(2026, 2, 1),
                               disclosure_date_type="observed",
                               target_date=date(2026, 1, 1),
                               disclosure_source="eastmoney",
                               disclosure_evidence="sha256:abc"),
            LookAheadStatus.UNSAFE)

    def test_missing_date_is_unknown(self) -> None:
        self.assertIs(
            resolve_pit_status(disclosure_date=None,
                               disclosure_date_type="unknown",
                               target_date=date(2026, 1, 1)),
            LookAheadStatus.UNKNOWN)


class StrictSelectionTests(unittest.TestCase):
    def test_default_selection_keeps_the_latest_estimated_quarter(self) -> None:
        frame = _frame([_row("2025Q1", "2025-03-31", "2025-04-21", "estimated")])
        selection = select_point_in_time(frame, date(2026, 1, 1))
        self.assertIsNotNone(selection)
        self.assertEqual(selection["pit_status"], "estimated-disclosure")
        self.assertTrue(selection["look_ahead_safe"])

    def test_strict_selection_rejects_estimated_quarters(self) -> None:
        frame = _frame([_row("2025Q1", "2025-03-31", "2025-04-21", "estimated")])
        self.assertIsNone(select_point_in_time(frame, date(2026, 1, 1), strict=True))

    def test_strict_selection_falls_back_to_an_earlier_observed_quarter(self) -> None:
        frame = _frame([
            _row("2024Q4", "2024-12-31", "2025-01-21", "observed",
                 evidence="sha256:old"),
            _row("2025Q1", "2025-03-31", "2025-04-21", "estimated"),
        ])
        selection = select_point_in_time(frame, date(2026, 1, 1), strict=True)
        self.assertEqual(selection["quarter"], "2024Q4")
        self.assertEqual(selection["pit_status"], "verified-safe")

    def test_signature_exposes_strict_and_estimate_accepts_strict_pit(self) -> None:
        parameters = inspect.signature(select_point_in_time).parameters
        self.assertIn("strict", parameters)
        self.assertIn("strict_pit", inspect.signature(estimate_qdii_nav).parameters)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
