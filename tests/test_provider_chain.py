# -*- coding: utf-8 -*-
"""H5-03: the primary -> fallback chain, its outcomes and its health writes."""
from __future__ import annotations

import sqlite3
import unittest
from datetime import date, datetime, timedelta, timezone

from fa.data import provider_chain as chain_module
from fa.data import provider_protocol as pp
from fa.data.fx_provider import FxBar, FxFetch
from fa.data.price_provider import PriceBar, PriceFetch

SESSION = date(2026, 11, 28)
NEXT_SESSION = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
STAMP = datetime(2026, 11, 28, 21, 0, tzinfo=timezone.utc)
AVAILABLE = datetime(2026, 11, 28, 21, 30, tzinfo=timezone.utc)

SPEC_ALPHA = pp.ProviderSpec("alpha", "price", "close+adj_close", None, "EXCHANGE",
                             "adjusted", "EXCHANGE", 4, "daily-ohlc-close")
SPEC_RAW = pp.ProviderSpec("rawco", "price", "close", "USD", "EXCHANGE", "raw",
                           "EXCHANGE", 4, "daily-ohlc-close")
SPEC_BETA = pp.ProviderSpec("beta", "price", "close+adj_close", None, "EXCHANGE",
                            "adjusted", "EXCHANGE", 4, "daily-ohlc-close")
SPEC_FX = pp.ProviderSpec("alfx", "fx", "rate", None, "UTC", "rate", "FX", 6,
                          "cny-per-unit")
SPEC_FX_ALT = pp.ProviderSpec("altfx", "fx", "rate", None, "UTC", "rate", "FX", 6,
                              "cny-per-unit")
EXPECT_PRICE = pp.ProviderExpectation(
    kind="price", price_basis="close+adj_close", timezone="EXCHANGE",
    adjustment="adjusted", trading_calendar="EXCHANGE", minimum_precision=4,
    field_semantics="daily-ohlc-close")
EXPECT_FX = pp.ProviderExpectation(
    kind="fx", price_basis="rate", timezone="UTC", adjustment="rate",
    trading_calendar="FX", minimum_precision=6, field_semantics="cny-per-unit")

SCHEMA = """
CREATE TABLE provider_health (
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,
    health_state TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_success_at TEXT,
    last_failure_at TEXT,
    last_error_code TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, kind)
);
"""


def bar(session=SESSION, close=10.0, adj_close=9.5, **kwargs) -> dict:
    out = {"session": session, "close": close, "adj_close": adj_close,
           "market_timestamp": STAMP, "market": "US", "currency": "USD"}
    out.update(kwargs)
    return out


def response(spec=SPEC_ALPHA, bars=None, **kwargs) -> pp.ProviderResponse:
    values = {
        "provider": spec.name, "kind": spec.kind, "status": "ok", "subject": "AAPL",
        "bars": tuple(bars if bars is not None else (bar(),)),
        "market_timestamp": STAMP, "available_at": AVAILABLE, "retrieved_at": NOW,
        "frequency": "1d", "basis": spec.price_basis, "currency": "USD",
    }
    values.update(kwargs)
    return pp.ProviderResponse(**values)


def request(kind="price", subject="AAPL", targets=(SESSION,)) -> pp.ProviderRequest:
    return pp.ProviderRequest(kind=kind, subject=subject, start=SESSION - timedelta(days=10),
                              end=SESSION, market="US", target_sessions=tuple(targets),
                              retrieved_at=NOW)


class Stub:
    def __init__(self, spec, response=None, exc=None):
        self.name = spec.name
        self.kind = spec.kind
        self.spec = spec
        self._response = response
        self._exc = exc
        self.calls = 0

    def fetch(self, incoming):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        if callable(self._response):
            return self._response(incoming)
        return self._response


def conn() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.executescript(SCHEMA)
    return connection


class ChainBasicsTests(unittest.TestCase):
    def test_primary_ok_no_fallback(self):
        primary = Stub(SPEC_ALPHA, response())
        outcome = chain_module.ProviderChain([primary], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.status, "ok")
        self.assertEqual(outcome.provider, "alpha")
        self.assertFalse(outcome.fallback_used)
        self.assertTrue(outcome.usable)
        self.assertEqual(primary.calls, 1)

    def test_incompatible_primary_never_called(self):
        raw = Stub(SPEC_RAW, response(SPEC_RAW))
        alpha = Stub(SPEC_ALPHA, response())
        chain = chain_module.ProviderChain([raw, alpha], expectation=EXPECT_PRICE)
        outcome = chain.fetch(request())
        self.assertEqual(outcome.status, "fallback-ok")
        self.assertEqual(outcome.provider, "alpha")
        self.assertEqual(raw.calls, 0)
        self.assertEqual(outcome.attempts[0].status, "rejected")
        self.assertFalse(outcome.attempts[0].compatibility_ok)
        self.assertEqual(outcome.fallback_reason, "fallback:rawco->alpha")

    def test_exception_falls_back(self):
        broken = Stub(SPEC_ALPHA, exc=RuntimeError("boom"))
        beta = Stub(SPEC_BETA, response(SPEC_BETA))
        outcome = chain_module.ProviderChain(
            [broken, beta], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.status, "fallback-ok")
        self.assertEqual(outcome.provider, "beta")
        self.assertEqual(outcome.attempts[0].code, "exception")
        self.assertEqual(broken.calls, 1)
        self.assertEqual(beta.calls, 1)

    def test_validation_failure_falls_back(self):
        bad = Stub(SPEC_ALPHA, response(bars=(bar(close=0.0),)))
        beta = Stub(SPEC_BETA, response(SPEC_BETA))
        outcome = chain_module.ProviderChain(
            [bad, beta], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.status, "fallback-ok")
        self.assertEqual(outcome.attempts[0].code, "invalid-price")

    def test_stale_does_not_fallback(self):
        stale = Stub(SPEC_ALPHA, response(bars=(bar(session=SESSION - timedelta(days=1)),)))
        backup = Stub(SPEC_BETA, response(SPEC_BETA))
        outcome = chain_module.ProviderChain(
            [stale, backup], expectation=EXPECT_PRICE).fetch(
                request(targets=(SESSION, NEXT_SESSION)))
        self.assertEqual(outcome.status, "stale")
        self.assertEqual(outcome.reasons, ("stale-session",))
        self.assertGreaterEqual(outcome.stale_sessions, 1)
        self.assertEqual(backup.calls, 0)
        self.assertFalse(outcome.fallback_used)


class ChainFailureTests(unittest.TestCase):
    def test_no_fallback_single_provider(self):
        only = Stub(SPEC_ALPHA, response(status="failed", error="timed out",
                                         error_kind="timeout"))
        outcome = chain_module.ProviderChain(
            [only], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.status, "failed")
        self.assertIn("no-fallback", outcome.reasons)
        self.assertIn("all-failed", outcome.reasons)

    def test_all_failed_reasons(self):
        first = Stub(SPEC_ALPHA, response(status="failed", error="timed out",
                                          error_kind="timeout"))
        second = Stub(SPEC_BETA, response(SPEC_BETA, status="failed",
                                          error="HTTP 503", error_kind="http"))
        outcome = chain_module.ProviderChain(
            [first, second], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.reasons, ("all-failed",))
        self.assertEqual(outcome.error_kind, "http")
        self.assertEqual(outcome.provider, "")

    def test_no_qualified_provider_reasons(self):
        raw = Stub(SPEC_RAW, response(SPEC_RAW))
        outcome = chain_module.ProviderChain(
            [raw], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.status, "rejected")
        self.assertEqual(outcome.reasons, ("no-fallback", "no-qualified-provider"))

    def test_fallback_reason_text(self):
        raw = Stub(SPEC_RAW, response(SPEC_RAW))
        alpha = Stub(SPEC_ALPHA, response())
        outcome = chain_module.ProviderChain(
            [raw, alpha], expectation=EXPECT_PRICE).fetch(request())
        self.assertEqual(outcome.fallback_reason, "fallback:rawco->alpha")
        self.assertTrue(outcome.to_dict()["fallback_used"])

    def test_attempt_log_order(self):
        broken = Stub(SPEC_ALPHA, exc=RuntimeError("boom"))
        alpha = Stub(SPEC_BETA, response(SPEC_BETA))
        chain = chain_module.ProviderChain([broken, alpha], expectation=EXPECT_PRICE)
        chain.fetch(request())
        log = chain.log()
        self.assertEqual([entry["provider"] for entry in log], ["alpha", "beta"])
        self.assertEqual([entry["status"] for entry in log], ["failed", "ok"])
        self.assertIsInstance(log[0], dict)


class HealthTests(unittest.TestCase):
    def test_health_success_resets(self):
        connection = conn()
        failing = Stub(SPEC_ALPHA, response(status="failed", error="HTTP 500",
                                            error_kind="http"))
        chain = chain_module.ProviderChain([failing], expectation=EXPECT_PRICE)
        chain.fetch(request())
        self.assertEqual(chain.record_health(connection, now=NOW), 1)
        self.assertEqual(chain_module.ProviderChain.load_health(
            connection, "alpha", "price")["health_state"], "degraded")
        good = Stub(SPEC_ALPHA, response())
        recovered = chain_module.ProviderChain([good], expectation=EXPECT_PRICE)
        recovered.fetch(request())
        self.assertEqual(recovered.record_health(connection, now=NOW + timedelta(minutes=3)), 1)
        row = chain_module.ProviderChain.load_health(connection, "alpha", "price")
        self.assertEqual((row["health_state"], row["consecutive_failures"]), ("ok", 0))
        self.assertEqual(row["last_success_at"], (NOW + timedelta(minutes=3)).isoformat())
        self.assertFalse(row["last_failure_at"])

    def test_health_consecutive_failures(self):
        connection = conn()
        failing = Stub(SPEC_ALPHA, response(status="failed", error="HTTP 500",
                                            error_kind="http"))
        chain = chain_module.ProviderChain([failing], expectation=EXPECT_PRICE)
        chain.fetch(request())
        chain.record_health(connection, now=NOW)
        chain.fetch(request())
        chain.record_health(connection, now=NOW + timedelta(minutes=1))
        row = chain_module.ProviderChain.load_health(connection, "alpha", "price")
        self.assertEqual((row["health_state"], row["consecutive_failures"]),
                         ("degraded", 2))
        self.assertEqual(row["last_error_code"], "http")

    def test_health_skips_rejected(self):
        connection = conn()
        raw = Stub(SPEC_RAW, response(SPEC_RAW))
        alpha = Stub(SPEC_ALPHA, response())
        chain = chain_module.ProviderChain([raw, alpha], expectation=EXPECT_PRICE)
        chain.fetch(request())
        self.assertEqual(chain.record_health(connection, now=NOW), 1)
        rows = connection.execute(
            "SELECT provider, kind FROM provider_health").fetchall()
        self.assertEqual([tuple(row) for row in rows], [("alpha", "price")])

    def test_health_keyed_by_kind(self):
        connection = conn()
        price = chain_module.ProviderChain(
            [Stub(SPEC_ALPHA, response())], expectation=EXPECT_PRICE)
        price.fetch(request())
        price.record_health(connection, now=NOW)
        fx_chain = chain_module.ProviderChain(
            [Stub(SPEC_FX, response(SPEC_FX, basis="rate", currency="",
                                    bars=({"session": SESSION, "rate": 7.1,
                                           "market_timestamp": STAMP},)))],
            expectation=EXPECT_FX)
        fx_chain.fetch(request("fx", "USD"))
        fx_chain.record_health(connection, now=NOW)
        self.assertEqual(chain_module.ProviderChain.load_health(
            connection, "alfx", "fx")["kind"], "fx")
        self.assertIsNotNone(chain_module.ProviderChain.load_health(
            connection, "alpha", "price"))
        self.assertEqual(connection.execute(
            "SELECT COUNT(*) FROM provider_health").fetchone()[0], 2)


class ProjectionTests(unittest.TestCase):
    def test_price_projection_uses_legacy_fetch(self):
        legacy = PriceFetch(ticker="AAPL", symbol="AAPL", market="US",
                            currency="USD", provider="yahoo",
                            bars=[PriceBar(trading_date=SESSION, close=10.0,
                                           market_timestamp=STAMP, adj_close=9.5,
                                           currency="USD", market="US")])
        primary = Stub(SPEC_ALPHA, response(raw={"legacy_fetch": legacy}))
        chain = chain_module.ProviderChain([primary], expectation=EXPECT_PRICE)
        projected = chain.as_price_provider()("AAPL", SESSION - timedelta(days=5), SESSION)
        self.assertFalse(projected.error)
        self.assertEqual(projected.provider, "alpha")
        self.assertEqual(len(projected.bars), 1)
        self.assertEqual(projected.bars[0].close, 10.0)

    def test_price_projection_rebuilds_without_legacy(self):
        primary = Stub(SPEC_ALPHA, response())
        chain = chain_module.ProviderChain([primary], expectation=EXPECT_PRICE)
        projected = chain.as_price_provider()("AAPL", SESSION - timedelta(days=5), SESSION)
        self.assertEqual(projected.provider, "alpha")
        self.assertEqual(len(projected.bars), 1)
        self.assertEqual(projected.bars[0].adj_close, 9.5)
        broken = Stub(SPEC_ALPHA, response(status="failed", error="HTTP 500",
                                           error_kind="http"))
        failed = chain_module.ProviderChain([broken], expectation=EXPECT_PRICE)
        projection = failed.as_price_provider()("AAPL", SESSION, SESSION)
        self.assertTrue(projection.error)
        self.assertIn("all-failed", projection.error)

    def test_fx_projection_refuses_fallback(self):
        bad = Stub(SPEC_FX, response(status="failed", error="HTTP 500", error_kind="http"))
        good = Stub(SPEC_FX_ALT, response(SPEC_FX_ALT, basis="rate", currency="",
                                          bars=({"session": SESSION, "rate": 7.1,
                                                 "market_timestamp": STAMP},)))
        chain = chain_module.ProviderChain([bad, good], expectation=EXPECT_FX)
        projected = chain.as_fx_provider()("USD", SESSION - timedelta(days=5), SESSION)
        self.assertTrue(projected.error.startswith("fallback-not-persistable"))
        self.assertEqual(list(projected.bars), [])


if __name__ == "__main__":
    unittest.main()
