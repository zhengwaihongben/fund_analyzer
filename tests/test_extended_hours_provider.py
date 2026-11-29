# -*- coding: utf-8 -*-
"""Monitor-M2 M2-02: empty ticker lists keep a reason (no silent empty result)."""
from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from fa.data import extended_hours_provider as provider

UTC = dt.timezone.utc


class EmptyTickerTests(unittest.TestCase):
    def setUp(self) -> None:
        provider.reset_provider_state()
        self.addCleanup(provider.reset_provider_state)

    def test_intraday_empty_list_records_no_tickers(self) -> None:
        with mock.patch.object(provider, "_yf_download_df",
                               side_effect=AssertionError("must not download")):
            bars = provider.fetch_intraday_bars([], fetched_at=dt.datetime.now(UTC))
        self.assertEqual(bars, ())
        status = provider.provider_status(())
        self.assertEqual(status["error_kind"], "no-tickers")
        self.assertTrue(status["error"])
        self.assertFalse(status["ok"])

    def test_daily_empty_list_records_no_tickers(self) -> None:
        with mock.patch.object(provider, "_yf_download_df",
                               side_effect=AssertionError("must not download")):
            closes = provider.fetch_daily_closes([])
        self.assertEqual(closes, {})
        status = provider.provider_status(())
        self.assertEqual(status["error_kind"], "no-tickers")
        self.assertTrue(status["error"])

    def test_reset_clears_the_error_kind(self) -> None:
        provider.fetch_intraday_bars([], fetched_at=dt.datetime.now(UTC))
        self.assertEqual(provider.provider_status(())["error_kind"], "no-tickers")
        provider.reset_provider_state()
        status = provider.provider_status(())
        self.assertIsNone(status["error"])
        self.assertIsNone(status["error_kind"])


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
