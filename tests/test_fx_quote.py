# -*- coding: utf-8 -*-
"""FX quote layer tests (Monitor-M3 M3-03 / M3-04).

The three "must nots" of ruling M3-04 are asserted directly: a missing rate is
never ``0.0``, a stale rate is never upgraded to fresh, and an unknown currency
is never treated as CNY.
"""
import unittest
from datetime import date, datetime, timedelta, timezone

from fa.data import fx_quote
from fa.data.fx_quote import (
    FX_RATE_DIRECTION,
    FX_STATUS_BASE_CURRENCY,
    FX_STATUS_MISSING,
    FX_STATUS_MISSING_CURRENCY,
    FX_STATUS_MISSING_REFERENCE,
    FX_STATUS_OK,
    FX_STATUS_STALE,
    FX_STATUS_UNSUPPORTED_CURRENCY,
    FxQuote,
    FxQuoteFetch,
    FxQuoteRequest,
    RepositoryFxQuoteProvider,
    regular_close_instant,
    reset_fx_provider_state,
    resolve_fx,
)
from fa.market.quotes import FX_FRESHNESS_THRESHOLDS, fx_quality_status

UTC = timezone.utc
REFERENCE = datetime(2026, 11, 24, 21, 0, tzinfo=UTC)
AS_OF = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)


def _quote(rate, moment, *, currency="USD", quality="fresh",
           quote_type="fx_intraday"):
    return FxQuote(
        currency=currency,
        symbol=f"{currency}=X",
        rate=rate,
        market_timestamp=moment,
        rate_date=moment.date(),
        quote_type=quote_type,
        provider="test",
        quality_status=quality,
        quote_age_seconds=0,
        direction=FX_RATE_DIRECTION,
    )


def _resolve(currency, quotes, **kwargs):
    return resolve_fx(currency, quotes, reference_time=REFERENCE, as_of=AS_OF,
                      **kwargs)


class ResolveFxStateMachineTests(unittest.TestCase):
    def test_cny_is_the_base_currency_with_a_zero_fx_change(self):
        resolution = _resolve("CNY", [])
        self.assertEqual(resolution.status, FX_STATUS_BASE_CURRENCY)
        self.assertEqual(resolution.fx_change, 0.0)

    def test_a_missing_currency_is_reported_as_such(self):
        resolution = _resolve("", [])
        self.assertEqual(resolution.status, FX_STATUS_MISSING_CURRENCY)
        self.assertIsNone(resolution.fx_change)

    def test_an_unknown_currency_is_never_treated_as_cny(self):
        resolution = _resolve("XYZ", [])
        self.assertEqual(resolution.status, FX_STATUS_UNSUPPORTED_CURRENCY)
        self.assertIsNone(resolution.fx_change)

    def test_no_points_at_all_is_missing_fx(self):
        resolution = _resolve("USD", [])
        self.assertEqual(resolution.status, FX_STATUS_MISSING)
        self.assertIsNone(resolution.fx_change)

    def test_no_reference_point_is_missing_reference_fx(self):
        resolution = _resolve("USD", [_quote(7.2, AS_OF)])
        self.assertEqual(resolution.status, FX_STATUS_MISSING_REFERENCE)
        self.assertIsNone(resolution.fx_change)

    def test_a_fresh_pair_reports_the_rate_move(self):
        resolution = _resolve("USD", [
            _quote(7.0, REFERENCE),
            _quote(7.2, AS_OF - timedelta(minutes=5)),
        ])
        self.assertEqual(resolution.status, FX_STATUS_OK)
        self.assertAlmostEqual(resolution.fx_change, 7.2 / 7.0 - 1.0, places=12)
        self.assertAlmostEqual(resolution.reference_rate, 7.0)
        self.assertAlmostEqual(resolution.latest_rate, 7.2)

    def test_a_stale_pair_keeps_the_change_but_is_still_stale(self):
        resolution = _resolve("USD", [
            _quote(7.0, REFERENCE),
            _quote(7.2, AS_OF - timedelta(hours=3)),
        ])
        self.assertEqual(resolution.status, FX_STATUS_STALE)
        self.assertAlmostEqual(resolution.fx_change, 7.2 / 7.0 - 1.0, places=12)

    def test_a_daily_reference_only_point_is_stale_even_when_fresh_by_age(self):
        resolution = _resolve("USD", [
            _quote(7.0, REFERENCE),
            _quote(7.2, AS_OF - timedelta(minutes=1), quote_type="fx_close"),
        ])
        self.assertEqual(resolution.status, FX_STATUS_STALE)
        self.assertIn("日線", resolution.note)

    def test_a_reference_only_series_has_no_change_to_report(self):
        resolution = _resolve("USD", [_quote(7.0, REFERENCE)])
        self.assertEqual(resolution.status, FX_STATUS_MISSING)
        self.assertIsNone(resolution.fx_change)

    def test_none_resolution_values_are_never_zero(self):
        cases = [
            ("", [], FX_STATUS_MISSING_CURRENCY),
            ("XYZ", [], FX_STATUS_UNSUPPORTED_CURRENCY),
            ("USD", [], FX_STATUS_MISSING),
            ("USD", [_quote(7.2, AS_OF)], FX_STATUS_MISSING_REFERENCE),
        ]
        for currency, quotes, expected in cases:
            resolution = _resolve(currency, quotes)
            self.assertEqual(resolution.status, expected)
            self.assertIsNone(resolution.fx_change)


class FxQuoteValidationTests(unittest.TestCase):
    def test_a_naive_timestamp_is_refused(self):
        with self.assertRaises((TypeError, ValueError)):
            FxQuote(currency="USD", rate=7.0,
                    market_timestamp=datetime(2026, 11, 24, 21, 0))

    def test_a_zero_rate_is_refused(self):
        with self.assertRaises((TypeError, ValueError)):
            FxQuote(currency="USD", rate=0.0, market_timestamp=REFERENCE)

    def test_a_negative_rate_is_refused(self):
        with self.assertRaises((TypeError, ValueError)):
            FxQuote(currency="USD", rate=-1.0, market_timestamp=REFERENCE)

    def test_an_inverted_direction_is_refused(self):
        with self.assertRaises((TypeError, ValueError)):
            FxQuote(currency="USD", rate=7.0, market_timestamp=REFERENCE,
                    direction="UNIT_PER_CNY")

    def test_an_unknown_quote_type_is_refused(self):
        with self.assertRaises((TypeError, ValueError)):
            FxQuote(currency="USD", rate=7.0, market_timestamp=REFERENCE,
                    quote_type="tick")


class RegularCloseTests(unittest.TestCase):
    def test_a_normal_day_closes_at_2100_utc(self):
        self.assertEqual(regular_close_instant(date(2026, 11, 25)),
                         datetime(2026, 11, 25, 21, 0, tzinfo=UTC))

    def test_an_early_close_day_closes_at_1800_utc(self):
        self.assertEqual(regular_close_instant(date(2026, 11, 27)),
                         datetime(2026, 11, 27, 18, 0, tzinfo=UTC))


class FreshnessTests(unittest.TestCase):
    def test_thresholds_and_three_quality_states(self):
        self.assertEqual(FX_FRESHNESS_THRESHOLDS["fresh"], 900)
        self.assertEqual(FX_FRESHNESS_THRESHOLDS["stale"], 7200)
        now = AS_OF
        self.assertEqual(fx_quality_status(now - timedelta(seconds=60), now=now), "fresh")
        self.assertEqual(fx_quality_status(now - timedelta(hours=3), now=now), "stale")
        self.assertEqual(fx_quality_status(None, now=now), "missing")

    def test_the_direction_constant_is_cny_per_unit(self):
        self.assertEqual(FX_RATE_DIRECTION, "CNY_PER_UNIT")
        self.assertEqual(fx_quote.FX_RATE_DIRECTION, FX_RATE_DIRECTION)


class ProviderSurfaceTests(unittest.TestCase):
    def tearDown(self):
        reset_fx_provider_state()

    def test_the_module_exposes_the_documented_api(self):
        for name in (
            "FX_RATE_DIRECTION", "FxQuote", "FxQuoteFetch", "FxQuoteProvider",
            "FxQuoteRequest", "RepositoryFxQuoteProvider",
            "YahooFxQuoteProvider", "fx_provider_status", "get_fx_quote_provider",
            "regular_close_instant", "reset_fx_provider_state", "resolve_fx",
        ):
            self.assertTrue(hasattr(fx_quote, name), name)

    def test_the_repository_provider_opens_the_database_read_only(self):
        source = inspect_source(fx_quote)
        self.assertIn("read_only=True", source)
        self.assertIn("allow_old_schema=True", source)

    def test_the_repository_provider_reports_daily_points_as_reference_only(self):
        provider = RepositoryFxQuoteProvider()
        request = FxQuoteRequest(currencies=("USD",), reference_time=REFERENCE,
                                 as_of=AS_OF)
        fetch = provider.fetch(request)
        self.assertIsInstance(fetch, FxQuoteFetch)
        for points in fetch.series.values():
            for point in points:
                self.assertEqual(point.quote_type, "fx_close")

    def test_the_provider_status_is_observable(self):
        status = fx_quote.fx_provider_status()
        self.assertEqual(status["provider"], "yahoo")
        self.assertIn("error_kind", status)
        self.assertIn("last_success_at", status)


def inspect_source(module) -> str:
    import inspect

    return inspect.getsource(module)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
