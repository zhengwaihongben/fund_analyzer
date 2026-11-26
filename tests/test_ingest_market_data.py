# -*- coding: utf-8 -*-
"""修改 4: benchmark indices enter the market database through the same path.

The ingest script must accept ``--benchmarks`` and hand every index to
``update_prices()`` under the spelling a strategy stores in
``spec_json["benchmark"]`` (``.NDX``).  The provider maps that spelling onto the
vendor symbol (``^NDX``) and the exchange alias table maps the vendor's
``NIM`` onto the US calendar; the stored rows then carry market ``US`` and
currency ``USD`` so ``DataAccess.instrument_metadata`` can resolve them.
"""
from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

from fa.data.qdii_market import candidate_symbols, normalise_currency
from fa.data.price_pipeline import PriceUpdateOutcome
from fa.data.fx_pipeline import FxUpdateOutcome
from fa.models.market_data import FxSeries, PriceSeries
from fa.utils.calendars import normalise_exchange
from tests.fixtures.backtesting import price_point

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_ingest_module():
    """Import ``scripts/ingest_market_data.py`` without the ``scripts`` package.

    An unrelated ``scripts`` package is installed in site-packages, so a plain
    ``from scripts import …`` would import the wrong module.
    """
    path = PROJECT_ROOT / "scripts" / "ingest_market_data.py"
    spec = importlib.util.spec_from_file_location("ingest_market_data_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ingest = _load_ingest_module()


class SymbolMappingTests(unittest.TestCase):
    def test_the_ndx_spelling_resolves_to_the_index_symbol(self) -> None:
        candidates = candidate_symbols(".NDX")
        self.assertEqual(candidates[0], "^NDX")
        self.assertNotIn("^NDX", candidates[1:])

    def test_the_vendor_exchange_name_maps_to_the_us_calendar(self) -> None:
        self.assertEqual(normalise_exchange("NIM"), "US")
        self.assertEqual(normalise_exchange("NasdaqGS"), "US")

    def test_the_index_currency_is_usd(self) -> None:
        self.assertEqual(normalise_currency("USD", "^NDX"), "USD")


class ArgumentTests(unittest.TestCase):
    def test_benchmarks_default_to_the_nasdaq_100(self) -> None:
        args = ingest.parse_args([])
        self.assertEqual(args.benchmarks, ".NDX")

    def test_benchmarks_accept_a_comma_list(self) -> None:
        args = ingest.parse_args(["--benchmarks", ".NDX,.SPX", "--tickers", "LLY"])
        self.assertEqual(args.benchmarks, ".NDX,.SPX")

    def test_a_blank_list_is_rejected_only_when_nothing_is_requested(self) -> None:
        with redirect_stdout(io.StringIO()):
            self.assertEqual(ingest.main(["--tickers", " ", "--benchmarks", " "]), 2)


class RequestTests(unittest.TestCase):
    """The index reaches ``update_prices`` under the strategy's own spelling."""

    def test_the_benchmark_is_appended_to_the_price_request(self) -> None:
        seen: dict[str, object] = {}

        def fake_prices(request, repository):
            seen["tickers"] = list(request.tickers)
            return PriceUpdateOutcome(series={})

        def fake_fx(request, repository):
            return FxUpdateOutcome(series={})

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ingest.db"
            with mock.patch.object(ingest, "update_prices", fake_prices), \
                    mock.patch.object(ingest, "update_fx", fake_fx), \
                    redirect_stdout(io.StringIO()):
                code = ingest.main([
                    "--tickers", "LLY", "--benchmarks", ".NDX",
                    "--currencies", "USD", "--years", "1",
                    "--end", "2026-11-25", "--database", str(path),
                ])
        self.assertEqual(code, 1)
        self.assertEqual(seen["tickers"], ["LLY", ".NDX"])

    def test_the_window_starts_from_the_requested_end(self) -> None:
        args = ingest.parse_args(["--years", "2", "--end", "2026-11-25"])
        self.assertEqual(args.end, date(2026, 11, 25))

    def test_a_missing_benchmark_does_not_change_the_exit_code(self) -> None:
        day = date(2024, 1, 2)
        price = PriceSeries.from_points(
            "LLY", [price_point(day, 500.0, ticker="LLY")],
            market="US", currency="USD", source="fixture")
        rate = FxSeries.from_bars(
            "USD", [price_point(day, 7.1, ticker="USD", market="FX", currency="CNY")],
            source="fixture", base_currency="CNY")

        def fake_prices(request, repository):
            return PriceUpdateOutcome(series={"LLY": price})

        def fake_fx(request, repository):
            return FxUpdateOutcome(series={"USD": rate})

        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ingest.db"
            with mock.patch.object(ingest, "update_prices", fake_prices), \
                    mock.patch.object(ingest, "update_fx", fake_fx), \
                    redirect_stdout(buffer):
                code = ingest.main([
                    "--tickers", "LLY", "--benchmarks", ".NDX",
                    "--currencies", "USD", "--years", "1",
                    "--end", "2024-01-02", "--database", str(path),
                ])
        self.assertEqual(code, 0)
        self.assertIn("benchmark .NDX", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
