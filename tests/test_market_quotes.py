# -*- coding: utf-8 -*-
"""Quote freshness, reference price and snapshot helpers (Monitor-M1 §4.4)."""
import datetime as dt
import unittest

from fa.market.quotes import (
    FRESHNESS_THRESHOLDS,
    QUOTE_SPREAD_WARNING_SECONDS,
    QUALITY_STATUSES,
    QUOTE_TYPES,
    MarketQuote,
    classify_quote,
    quote_age_seconds,
    reference_price,
    snapshot_time_range,
    timestamp_spread_warning,
)
from fa.market.session import resolve_session

UTC = dt.timezone.utc


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


def quote(*, price=100.0, market_timestamp=None, fetched_at=None, quote_type="minute_bar"):
    return MarketQuote(
        ticker="NVDA",
        provider_symbol="NVDA",
        market="US",
        currency="USD",
        price=price,
        bid=None,
        ask=None,
        volume=1000,
        market_timestamp=market_timestamp,
        available_at=None,
        fetched_at=fetched_at or utc(2026, 11, 27, 15, 2),
        session_state="REGULAR_SESSION",
        quote_type=quote_type,
        provider="yfinance",
        quote_age_seconds=None,
        quality_status="missing",
    )


class ThresholdTests(unittest.TestCase):
    def test_the_thresholds_are_the_documented_ones(self):
        self.assertEqual(FRESHNESS_THRESHOLDS["REGULAR_SESSION"], 120)
        self.assertEqual(FRESHNESS_THRESHOLDS["PRE_MARKET"], 900)
        self.assertEqual(FRESHNESS_THRESHOLDS["POST_MARKET"], 300)
        self.assertEqual(FRESHNESS_THRESHOLDS["EARLY_CLOSE"], 300)
        self.assertEqual(FRESHNESS_THRESHOLDS["CLOSED"], 86400)
        self.assertEqual(FRESHNESS_THRESHOLDS["HOLIDAY"], 86400)
        self.assertEqual(QUOTE_SPREAD_WARNING_SECONDS, 900)
        self.assertIn("last_known", QUALITY_STATUSES)
        self.assertIn("minute_bar", QUOTE_TYPES)


class AgeTests(unittest.TestCase):
    def test_age_is_now_minus_market_timestamp(self):
        age = quote_age_seconds(utc(2026, 11, 27, 15, 0), now=utc(2026, 11, 27, 15, 2))
        self.assertEqual(age, 120)

    def test_a_missing_timestamp_has_no_age(self):
        self.assertIsNone(quote_age_seconds(None, now=utc(2026, 11, 27, 15, 2)))

    def test_a_naive_now_is_rejected(self):
        with self.assertRaises(ValueError):
            quote_age_seconds(utc(2026, 11, 27, 15, 0), now=dt.datetime(2026, 11, 27, 15, 2))


class ClassifyTests(unittest.TestCase):
    def _session(self, *args):
        return resolve_session(utc(*args))

    def test_a_regular_quote_at_the_threshold_is_fresh(self):
        session = self._session(2026, 11, 25, 15, 2)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 25, 15, 0)),
            session=session,
            now=utc(2026, 11, 25, 15, 2),
        )
        self.assertEqual(result.quality_status, "fresh")
        self.assertEqual(result.quote_age_seconds, 120)

    def test_a_regular_quote_past_the_threshold_is_stale(self):
        session = self._session(2026, 11, 25, 15, 3)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 25, 15, 0)),
            session=session,
            now=utc(2026, 11, 25, 15, 3),
        )
        self.assertEqual(result.quality_status, "stale")

    def test_a_quote_without_a_price_is_missing(self):
        session = self._session(2026, 11, 25, 15, 2)
        result = classify_quote(
            quote(price=None, market_timestamp=utc(2026, 11, 25, 15, 0)),
            session=session,
            now=utc(2026, 11, 25, 15, 2),
        )
        self.assertEqual(result.quality_status, "missing")

    def test_a_quote_without_a_timestamp_is_invalid(self):
        session = self._session(2026, 11, 25, 15, 2)
        result = classify_quote(
            quote(market_timestamp=None), session=session, now=utc(2026, 11, 25, 15, 2)
        )
        self.assertEqual(result.quality_status, "invalid")

    def test_a_closed_session_is_last_known_even_when_young(self):
        session = self._session(2026, 11, 28, 1, 1)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 28, 1, 0)),
            session=session,
            now=utc(2026, 11, 28, 1, 1),
        )
        self.assertEqual(result.quality_status, "last_known")

    def test_a_holiday_is_last_known_even_when_young(self):
        session = self._session(2026, 11, 26, 16, 1)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 26, 16, 0)),
            session=session,
            now=utc(2026, 11, 26, 16, 1),
        )
        self.assertEqual(result.quality_status, "last_known")

    def test_an_unknown_calendar_year_is_last_known(self):
        session = self._session(2027, 1, 4, 15, 0)
        result = classify_quote(
            quote(market_timestamp=utc(2027, 1, 4, 14, 59)),
            session=session,
            now=utc(2027, 1, 4, 15, 0),
        )
        self.assertEqual(result.quality_status, "last_known")

    def test_an_early_close_quote_is_fresh_inside_the_post_market_threshold(self):
        session = self._session(2026, 11, 27, 18, 10)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 27, 18, 5, 1)),
            session=session,
            now=utc(2026, 11, 27, 18, 10),
        )
        self.assertEqual(session.session_state.value, "EARLY_CLOSE")
        self.assertEqual(result.quality_status, "fresh")
        self.assertEqual(result.quote_age_seconds, 299)

    def test_an_early_close_quote_past_three_hundred_seconds_is_stale(self):
        session = self._session(2026, 11, 27, 18, 10)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 27, 18, 4, 59)),
            session=session,
            now=utc(2026, 11, 27, 18, 10),
        )
        self.assertEqual(session.session_state.value, "EARLY_CLOSE")
        self.assertEqual(result.quality_status, "stale")
        self.assertEqual(result.quote_age_seconds, 301)

    def test_an_early_close_quote_is_never_last_known(self):
        session = self._session(2026, 11, 27, 18, 10)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 27, 18, 9, 59)),
            session=session,
            now=utc(2026, 11, 27, 18, 10),
        )
        self.assertEqual(result.quality_status, "fresh")
        self.assertNotEqual(result.quality_status, "last_known")

    def test_a_future_timestamp_is_invalid(self):
        session = self._session(2026, 11, 27, 15, 0)
        result = classify_quote(
            quote(market_timestamp=utc(2026, 11, 25, 15, 5)),
            session=session,
            now=utc(2026, 11, 25, 15, 0),
        )
        self.assertEqual(result.quality_status, "invalid")


class SnapshotTests(unittest.TestCase):
    def test_the_snapshot_range_and_spread_warning(self):
        first = classify_quote(
            quote(market_timestamp=utc(2026, 11, 25, 15, 0)),
            session=resolve_session(utc(2026, 11, 25, 15, 20)),
            now=utc(2026, 11, 25, 15, 20),
        )
        second = quote(market_timestamp=utc(2026, 11, 25, 15, 20))
        self.assertEqual(
            snapshot_time_range([first, second]),
            (utc(2026, 11, 25, 15, 0), utc(2026, 11, 25, 15, 20)),
        )
        self.assertIn("15 分鐘", timestamp_spread_warning([first, second]))
        self.assertIsNone(timestamp_spread_warning([]))


class ReferencePriceTests(unittest.TestCase):
    def test_pre_market_uses_the_previous_regular_close(self):
        reference = reference_price(resolve_session(utc(2026, 11, 27, 15, 0)))
        self.assertEqual(reference.price_date, dt.date(2026, 11, 25))
        self.assertEqual(reference.reference_type, "previous_regular_close")
        self.assertFalse(reference.is_last_known)

    def test_post_market_uses_todays_regular_close(self):
        reference = reference_price(resolve_session(utc(2026, 11, 27, 21, 0)))
        self.assertEqual(reference.price_date, dt.date(2026, 11, 27))
        self.assertEqual(reference.reference_type, "today_regular_close")
        self.assertFalse(reference.is_last_known)

    def test_an_early_close_uses_that_days_one_pm_regular_close(self):
        reference = reference_price(resolve_session(utc(2026, 11, 27, 18, 30)))
        self.assertEqual(reference.session_date, dt.date(2026, 11, 27))
        self.assertEqual(reference.price_date, dt.date(2026, 11, 27))
        self.assertEqual(reference.reference_type, "today_regular_close")
        self.assertFalse(reference.is_last_known)

    def test_closed_uses_the_last_completed_close_and_flags_last_known(self):
        reference = reference_price(resolve_session(utc(2026, 11, 28, 1, 0)))
        self.assertEqual(reference.price_date, dt.date(2026, 11, 25))
        self.assertEqual(reference.reference_type, "last_completed_close")
        self.assertTrue(reference.is_last_known)

    def test_an_unknown_calendar_year_degrades_to_last_completed_close(self):
        reference = reference_price(resolve_session(utc(2027, 1, 4, 15, 0)))
        self.assertEqual(reference.reference_type, "last_completed_close")
        self.assertTrue(reference.is_last_known)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
