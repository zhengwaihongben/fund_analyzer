# -*- coding: utf-8 -*-
"""H5-02: Yahoo adapters project the legacy fetchers onto the contract."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from fa.data import provider_adapters as adapters
from fa.data import provider_protocol as pp
from fa.data.fx_provider import FxBar, FxFetch
from fa.data.price_provider import PriceBar, PriceFetch

START = date(2026, 11, 24)
END = date(2026, 11, 28)
STAMP = datetime(2026, 11, 28, 21, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def price_bar(**kwargs) -> PriceBar:
    values = {"trading_date": END, "close": 10.0, "market_timestamp": STAMP,
              "adj_close": 9.5, "currency": "USD", "market": "US"}
    values.update(kwargs)
    return PriceBar(**values)


def request(kind="price", subject="AAPL") -> pp.ProviderRequest:
    return pp.ProviderRequest(kind=kind, subject=subject, start=START, end=END,
                              market="US", target_sessions=(END,),
                              retrieved_at=NOW)


class SpecTests(unittest.TestCase):
    def test_yahoo_price_spec(self):
        spec = adapters.YAHOO_PRICE_SPEC
        self.assertEqual(
            (spec.name, spec.kind, spec.price_basis, spec.currency, spec.timezone,
             spec.adjustment, spec.trading_calendar, spec.precision,
             spec.field_semantics),
            ("yahoo", "price", "close+adj_close", None, "EXCHANGE", "adjusted",
             "EXCHANGE", 4, "daily-ohlc-close"))

    def test_yahoo_fx_spec(self):
        spec = adapters.YAHOO_FX_SPEC
        self.assertEqual(
            (spec.name, spec.kind, spec.price_basis, spec.currency, spec.timezone,
             spec.adjustment, spec.trading_calendar, spec.precision,
             spec.field_semantics),
            ("yahoo", "fx", "rate", None, "UTC", "rate", "FX", 6, "cny-per-unit"))


class PriceAdapterTests(unittest.TestCase):
    def test_price_adapter_ok_with_fake_fetcher(self):
        calls = []

        def fetcher(ticker, start, end):
            calls.append((ticker, start, end))
            return PriceFetch(ticker=ticker, symbol=ticker, currency="USD",
                              bars=[price_bar()])

        response = adapters.YahooPriceProvider(fetcher).fetch(request())
        self.assertEqual(calls, [("AAPL", START, END)])
        self.assertEqual(response.status, "ok")
        self.assertEqual(response.basis, "close+adj_close")
        self.assertEqual(response.frequency, "1d")
        self.assertEqual(len(response.bars), 1)
        self.assertEqual(response.market_timestamp, STAMP)
        self.assertIsNotNone(response.available_at)
        self.assertGreaterEqual(response.available_at, response.market_timestamp)
        self.assertIn("legacy_fetch", response.raw)
        self.assertIsInstance(response.raw["legacy_fetch"], PriceFetch)

    def test_price_adapter_error_response(self):
        fetch = PriceFetch(ticker="AAPL", error="ReadTimeout: timed out")
        response = adapters.YahooPriceProvider(lambda *a: fetch).fetch(request())
        self.assertEqual(response.status, "failed")
        self.assertTrue(response.error)
        self.assertEqual(response.error_kind, "timeout")

    def test_price_adapter_empty_response(self):
        fetch = PriceFetch(ticker="AAPL", bars=[])
        response = adapters.YahooPriceProvider(lambda *a: fetch).fetch(request())
        self.assertEqual(response.status, "empty")
        self.assertEqual(response.bars, ())

    def test_price_adapter_basis_close_only(self):
        """A bar without adj_close downgrades the declared basis to ``close``."""
        fetch = PriceFetch(ticker="AAPL", currency="USD",
                           bars=[price_bar(adj_close=None)])
        response = adapters.YahooPriceProvider(lambda *a: fetch).fetch(request())
        self.assertEqual(response.basis, "close")
        result = pp.validate_response(response, adapters.YAHOO_PRICE_SPEC,
                                      now=NOW, target_sessions=(END,))
        self.assertTrue(result.ok, result.detail)
        self.assertEqual(result.code, "ok")


class FxAdapterTests(unittest.TestCase):
    def test_fx_adapter_ok(self):
        def fetcher(currency, start, end):
            self.assertEqual(currency, "USD")
            return FxFetch(currency=currency, symbol="USDCNY",
                           bars=[FxBar(rate_date=END, rate=7.1, market_timestamp=STAMP)])

        response = adapters.YahooFxProvider(fetcher).fetch(request("fx", "USD"))
        self.assertEqual(response.status, "ok")
        self.assertEqual(response.basis, "rate")
        self.assertEqual(len(response.bars), 1)
        self.assertEqual(response.bars[0]["rate"], 7.1)
        result = pp.validate_response(response, adapters.YAHOO_FX_SPEC,
                                      now=NOW, target_sessions=(END,))
        self.assertEqual(result.code, "ok")


class DefaultChainTests(unittest.TestCase):
    def test_provider_expectation_price_and_fx(self):
        price = adapters.provider_expectation("price")
        self.assertEqual(price.kind, "price")
        self.assertEqual(price.price_basis, adapters.YAHOO_PRICE_SPEC.price_basis)
        self.assertEqual(price.minimum_precision, 4)
        fx = adapters.provider_expectation("fx")
        self.assertEqual(fx.kind, "fx")
        self.assertEqual(fx.price_basis, "rate")
        self.assertEqual(fx.timezone, "UTC")
        self.assertEqual(fx.minimum_precision, 6)

    def test_default_chains_shape(self):
        price_chain = adapters.default_price_chain()
        self.assertEqual(price_chain.kind, "price")
        self.assertEqual(len(price_chain.providers), 1)
        self.assertEqual(price_chain.providers[0].name, "yahoo")
        self.assertIs(price_chain.providers[0].spec, adapters.YAHOO_PRICE_SPEC)
        fx_chain = adapters.default_fx_chain()
        self.assertEqual(fx_chain.kind, "fx")
        self.assertEqual(len(fx_chain.providers), 1)
        self.assertIs(fx_chain.providers[0].spec, adapters.YAHOO_FX_SPEC)


if __name__ == "__main__":
    unittest.main()
