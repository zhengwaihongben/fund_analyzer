# -*- coding: utf-8 -*-
"""H5-01: the provider contract (constants, dataclasses, validation)."""
from __future__ import annotations

import dataclasses
import math
import unittest
from datetime import date, datetime, timedelta, timezone

from fa.data import provider_health
from fa.data import provider_protocol as pp

SESSION = date(2026, 11, 28)
NEXT_SESSION = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
MARKET_STAMP = datetime(2026, 11, 28, 21, 0, tzinfo=timezone.utc)
AVAILABLE = datetime(2026, 11, 28, 21, 30, tzinfo=timezone.utc)

SPEC_ALPHA = pp.ProviderSpec(
    name="alpha", kind="price", price_basis="close+adj_close", currency=None,
    timezone="EXCHANGE", adjustment="adjusted", trading_calendar="EXCHANGE",
    precision=4, field_semantics="daily-ohlc-close")
SPEC_RAW = pp.ProviderSpec(
    name="rawco", kind="price", price_basis="close", currency="USD",
    timezone="EXCHANGE", adjustment="raw", trading_calendar="EXCHANGE",
    precision=4, field_semantics="daily-ohlc-close")


def bar(session=SESSION, close=10.0, adj_close=9.5, **kwargs) -> dict:
    out = {"session": session, "close": close, "adj_close": adj_close}
    out.update(kwargs)
    return out


def response(spec=SPEC_ALPHA, bars=None, **kwargs) -> pp.ProviderResponse:
    values = {
        "provider": spec.name,
        "kind": spec.kind,
        "status": "ok",
        "subject": "AAPL",
        "bars": tuple(bars if bars is not None else (bar(),)),
        "market_timestamp": MARKET_STAMP,
        "available_at": AVAILABLE,
        "retrieved_at": NOW,
        "frequency": "1d",
        "basis": spec.price_basis,
        "currency": "USD",
    }
    values.update(kwargs)
    return pp.ProviderResponse(**values)


def validate(target, spec=SPEC_ALPHA, now=NOW, **kwargs):
    return pp.validate_response(target, spec, now=now, **kwargs)


class ConstantsTests(unittest.TestCase):
    def test_constants_frozen(self):
        self.assertEqual(pp.PRICE_BASES, ("close", "adjusted_close", "close+adj_close"))
        self.assertEqual(pp.FX_BASES, ("rate",))
        self.assertEqual(pp.BASES,
                         ("close", "adjusted_close", "close+adj_close", "rate"))
        self.assertEqual(pp.ADJUSTMENTS, ("adjusted", "raw", "rate"))
        self.assertEqual(pp.RESPONSE_STATUSES, ("ok", "empty", "failed"))
        self.assertEqual(pp.FREQUENCIES, ("1d",))
        self.assertEqual(pp.VIOLATION_CODES, (
            "kind-mismatch", "price-basis-mismatch", "currency-mismatch",
            "timezone-mismatch", "adjustment-mismatch",
            "trading-calendar-mismatch", "precision-insufficient",
            "field-semantics-mismatch"))
        self.assertEqual(pp.VALIDATION_CODES, (
            "ok", "stale-session", "provider-failed", "no-bars",
            "missing-market-timestamp", "timestamp-without-timezone",
            "missing-available-at", "available-before-market",
            "market-timestamp-in-future", "invalid-price", "missing-currency",
            "missing-frequency", "basis-mismatch"))
        self.assertEqual(pp.USABLE_CODES, ("ok", "stale-session"))


class DataclassTests(unittest.TestCase):
    def test_dataclass_fields(self):
        self.assertEqual([f.name for f in dataclasses.fields(pp.ProviderSpec)], [
            "name", "kind", "price_basis", "currency", "timezone",
            "adjustment", "trading_calendar", "precision", "field_semantics"])
        self.assertEqual([f.name for f in dataclasses.fields(pp.ProviderExpectation)], [
            "kind", "price_basis", "currency", "timezone", "adjustment",
            "trading_calendar", "minimum_precision", "field_semantics"])
        self.assertEqual([f.name for f in dataclasses.fields(pp.ProviderRequest)], [
            "kind", "subject", "start", "end", "market", "target_sessions",
            "retrieved_at"])
        self.assertEqual([f.name for f in dataclasses.fields(pp.ProviderResponse)], [
            "provider", "kind", "status", "subject", "bars",
            "market_timestamp", "available_at", "retrieved_at", "frequency",
            "basis", "currency", "error", "error_kind", "warnings", "raw"])
        self.assertEqual([f.name for f in dataclasses.fields(pp.CompatibilityReport)],
                         ["ok", "violations", "detail"])
        self.assertEqual([f.name for f in dataclasses.fields(pp.ValidationResult)],
                         ["ok", "code", "detail", "stale_sessions"])
        for spec in (pp.ProviderSpec("x", "price", "close", None, "UTC", "raw",
                                     "US", 2, "daily-close"),
                     ):
            self.assertIsInstance(spec, pp.ProviderSpec)
        self.assertIsInstance(response().to_dict(), dict)

    def test_spec_to_dict(self):
        payload = SPEC_ALPHA.to_dict()
        self.assertEqual(list(payload), [
            "name", "kind", "price_basis", "currency", "timezone",
            "adjustment", "trading_calendar", "precision", "field_semantics"])
        self.assertEqual(payload["name"], "alpha")
        self.assertEqual(payload, dataclasses.asdict(SPEC_ALPHA))


class CompatibilityTests(unittest.TestCase):
    def test_compatible(self):
        report = pp.check_compatibility(SPEC_ALPHA, pp.ProviderExpectation(
            kind="price", price_basis="close+adj_close", timezone="EXCHANGE",
            adjustment="adjusted", trading_calendar="EXCHANGE", minimum_precision=4,
            field_semantics="daily-ohlc-close"))
        self.assertTrue(report.ok)
        self.assertEqual(report.violations, ())

    def test_wildcard_expectation(self):
        report = pp.check_compatibility(SPEC_RAW, pp.ProviderExpectation())
        self.assertTrue(report.ok)
        self.assertEqual(report.violations, ())

    def test_basis_mismatch_raw_vs_adjusted(self):
        report = pp.check_compatibility(SPEC_RAW, pp.ProviderExpectation(
            kind="price", price_basis="close+adj_close"))
        self.assertFalse(report.ok)
        self.assertEqual(report.violations, ("price-basis-mismatch",))

    def test_adjustment_mismatch(self):
        report = pp.check_compatibility(SPEC_RAW, pp.ProviderExpectation(
            adjustment="adjusted"))
        self.assertEqual(report.violations, ("adjustment-mismatch",))

    def test_currency_timezone_calendar_precision_semantics(self):
        cases = [
            ({"currency": "HKD"}, "currency-mismatch"),
            ({"timezone": "UTC"}, "timezone-mismatch"),
            ({"trading_calendar": "FX"}, "trading-calendar-mismatch"),
            ({"minimum_precision": 8}, "precision-insufficient"),
            ({"field_semantics": "cny-per-unit"}, "field-semantics-mismatch"),
        ]
        for kwargs, code in cases:
            with self.subTest(code=code):
                report = pp.check_compatibility(
                    SPEC_ALPHA, pp.ProviderExpectation(**kwargs))
                self.assertFalse(report.ok)
                self.assertEqual(report.violations, (code,))

    def test_violation_order(self):
        report = pp.check_compatibility(SPEC_ALPHA, pp.ProviderExpectation(
            kind="fx", currency="USD"))
        self.assertEqual(list(report.violations), ["kind-mismatch", "currency-mismatch"])
        for code in report.violations:
            self.assertIn(code, pp.VIOLATION_CODES)


class ValidationTests(unittest.TestCase):
    def test_validate_ok(self):
        result = validate(response())
        self.assertTrue(result.ok)
        self.assertEqual(result.code, "ok")

    def test_validate_failed_status_timeout(self):
        result = validate(response(status="failed", error="timed out",
                                   error_kind="timeout"))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "timeout")

    def test_validate_only_trusts_known_error_kinds(self):
        self.assertEqual(pp.KNOWN_ERROR_KINDS, provider_health.ERROR_KINDS)
        for reported in ("NO-DATA", "No-Data", "weird-kind", "", "  "):
            with self.subTest(reported=reported):
                result = validate(response(status="failed", error="boom",
                                           error_kind=reported))
                self.assertFalse(result.ok)
                self.assertEqual(result.code, "provider-failed")
        self.assertEqual(
            validate(response(status="failed", error_kind="no-data")).code,
            "no-data")

    def test_validate_empty_is_no_bars(self):
        self.assertEqual(validate(response(status="empty", bars=())).code, "no-bars")
        self.assertEqual(validate(response(bars=())).code, "no-bars")

    def test_validate_missing_available_at(self):
        self.assertEqual(validate(response(available_at=None)).code,
                         "missing-available-at")

    def test_validate_available_before_market(self):
        earlier = MARKET_STAMP - timedelta(hours=1)
        self.assertEqual(validate(response(available_at=earlier)).code,
                         "available-before-market")

    def test_validate_future_market_timestamp(self):
        later = NOW + timedelta(days=1)
        result = validate(response(market_timestamp=later,
                                   available_at=later + timedelta(minutes=30)))
        self.assertEqual(result.code, "market-timestamp-in-future")

    def test_validate_invalid_price_zero_and_nan(self):
        self.assertEqual(validate(response(bars=(bar(close=0.0),))).code,
                         "invalid-price")
        self.assertEqual(validate(response(bars=(bar(close=math.nan),))).code,
                         "invalid-price")
        naive = MARKET_STAMP.replace(tzinfo=None)
        self.assertEqual(validate(response(market_timestamp=naive)).code,
                         "timestamp-without-timezone")

    def test_validate_adjusted_basis_requires_adj_close(self):
        bars = (bar(adj_close=None),)
        self.assertEqual(validate(response(bars=bars)).code, "basis-mismatch")

    def test_validate_stale_session(self):
        bars = (bar(session=SESSION - timedelta(days=2)),)
        result = validate(response(bars=bars),
                          target_sessions=(SESSION, NEXT_SESSION))
        self.assertTrue(result.ok)
        self.assertEqual(result.code, "stale-session")
        self.assertEqual(result.stale_sessions, 2)

    def test_classify_error_mapping(self):
        cases = [
            ("ReadTimeout: timed out", "timeout"),
            ("connection reset by peer", "network"),
            ("HTTP 503", "http"),
            ("json decode error", "invalid-json"),
            ("no data returned", "no-data"),
            ("", "unknown"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(pp.classify_error(text), expected)


if __name__ == "__main__":
    unittest.main()
