# -*- coding: utf-8 -*-
"""Daily download helpers keep their naive index by default (M1 D-ruling)."""
import unittest
from unittest import mock

import pandas as pd

from fa.data import market


class IndexTimezoneTests(unittest.TestCase):
    def _run(self, result):
        return mock.patch.object(market, "_yf_run", return_value=result)

    def test_the_default_keeps_a_naive_index(self):
        payload = {
            "index": ["2026-11-25T14:59:00", "2026-11-26T14:59:00"],
            "columns": ["Close"],
            "data": [[100.0], [101.0]],
            "empty": False,
        }
        with self._run(payload):
            frame = market._yf_download_df(["NVDA"], period="5d", interval="1m")
        self.assertIsNotNone(frame)
        self.assertIsNone(frame.index.tz)

    def test_keep_index_tz_returns_utc_instants(self):
        payload = {
            "index": ["2026-11-25T14:59:00", "2026-11-26T14:59:00"],
            "columns": ["Close"],
            "data": [[100.0], [101.0]],
            "empty": False,
        }
        with self._run(payload):
            frame = market._yf_download_df(
                ["NVDA"], period="5d", interval="1m", keep_index_tz=True
            )
        self.assertIsNotNone(frame)
        self.assertEqual(str(frame.index.tz), "UTC")
        self.assertEqual(frame.index[0], pd.Timestamp("2026-11-25T14:59:00Z"))


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
