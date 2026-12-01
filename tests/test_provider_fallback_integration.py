# -*- coding: utf-8 -*-
"""H5-05/06: market_refresh defaults to the chain and health reaches the DB."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from fa.data import market_refresh, provider_adapters, provider_health, refresh_gate
from fa.data.database.connection import connect, initialise
from fa.data.database.repository import Repository
from fa.data.price_pipeline import PriceRequest, update_prices
from fa.data.price_provider import PriceBar, PriceFetch
from fa.data.provider_chain import ProviderChain

SESSION = date(2026, 11, 28)
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
STAMP = datetime(2026, 11, 28, 21, 0, tzinfo=timezone.utc)


def legacy_fetch(ticker: str, start: date, end: date) -> PriceFetch:
    return PriceFetch(
        ticker=ticker, symbol=ticker, market="US", currency="USD",
        bars=[PriceBar(trading_date=SESSION, close=10.0, market_timestamp=STAMP,
                       adj_close=9.5, currency="USD", market="US")])


def failing_fetch(ticker: str, start: date, end: date) -> PriceFetch:
    return PriceFetch(ticker=ticker, error="HTTP 503: unavailable")


def groups():
    trigger = refresh_gate.RefreshTrigger(
        asset_id="AAPL", data_type="daily_price", market="US", action="refresh",
        state="stale", reason_code="stale:missed-update", target_session=SESSION)
    return refresh_gate.group([trigger])


class FakeOutcome:
    def __init__(self):
        self.downloads = 1
        self.inserted = 1
        self.updated = 0
        self.revisions = 1
        self.skipped = {}
        self.warnings = []


class DefaultProviderTests(unittest.TestCase):
    def test_market_refresh_defaults_to_chain(self):
        seen = {}

        class Sentinel:
            def as_price_provider(self):
                return "sentinel-provider"

        def factory(*args, **kwargs):
            seen["called"] = True
            return Sentinel()

        def fake_update(request, repository, *, provider=None, now=None):
            seen["provider"] = provider
            return FakeOutcome()

        with mock.patch.object(market_refresh, "default_price_chain", factory), \
                mock.patch.object(market_refresh.price_pipeline, "update_prices",
                                  fake_update):
            market_refresh.refresh_prices(groups(), object(), now=NOW)
        self.assertTrue(seen["called"])
        self.assertEqual(seen["provider"], "sentinel-provider")

    def test_injected_provider_unchanged(self):
        seen = {}

        def fake_update(request, repository, *, provider=None, now=None):
            seen["provider"] = provider
            return FakeOutcome()

        with mock.patch.object(market_refresh, "default_price_chain",
                               side_effect=AssertionError("must not build a chain")), \
                mock.patch.object(market_refresh.price_pipeline, "update_prices",
                                  fake_update):
            market_refresh.refresh_prices(groups(), object(), provider="fake",
                                          now=NOW)
        self.assertEqual(seen["provider"], "fake")


class PipelineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "h5.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)

    def test_price_pipeline_consumes_chain_projection(self):
        chain = provider_adapters.default_price_chain(fetcher=legacy_fetch)
        outcome = update_prices(
            PriceRequest(tickers=["AAPL"], start=date(2026, 11, 20), end=SESSION),
            self.repository, provider=chain.as_price_provider(), now=NOW)
        self.assertEqual(outcome.skipped, {})
        self.assertGreaterEqual(outcome.inserted, 1)
        series = self.repository.load_prices("AAPL", date(2026, 11, 20), SESSION)
        self.assertTrue(series.points)
        self.assertEqual(series.points[-1].close, 10.0)

    def test_failed_chain_skips_in_pipeline(self):
        chain = provider_adapters.default_price_chain(fetcher=failing_fetch)
        outcome = update_prices(
            PriceRequest(tickers=["AAPL"], start=date(2026, 11, 20), end=SESSION),
            self.repository, provider=chain.as_price_provider(), now=NOW)
        self.assertIn("AAPL", outcome.skipped)
        self.assertEqual(outcome.inserted, 0)

    def test_health_persisted_after_refresh(self):
        chain = provider_adapters.default_price_chain(fetcher=legacy_fetch)
        market_refresh.refresh_prices(groups(), self.repository,
                                      provider=chain.as_price_provider(), now=NOW)
        connection = connect(self.path)
        self.addCleanup(connection.close)
        initialise(connection)
        self.assertEqual(chain.record_health(connection, now=NOW), 1)
        row = provider_health.persisted_health(
            database=self.path, provider="yahoo", kind="price")
        self.assertIsNotNone(row)
        self.assertEqual(row["health_state"], "ok")
        self.assertEqual(row["consecutive_failures"], 0)


class Schema12Tests(unittest.TestCase):
    def test_persisted_health_none_on_schema12_copy(self):
        source = Path(provider_health.DEFAULT_DATABASE)
        self.assertTrue(source.exists())
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "prod_copy.db"
            shutil.copy2(source, copy)
            self.assertIsNone(provider_health.persisted_health(
                database=copy, provider="yahoo", kind="price"))


if __name__ == "__main__":
    unittest.main()
