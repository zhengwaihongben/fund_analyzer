# -*- coding: utf-8 -*-
"""Monitor-M6 multi-market tests (profiles, sessions, alignment, monitor)."""
from __future__ import annotations

import datetime as dt
import unittest
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from fa.analysis import market_monitor
from fa.data.holdings_service import (
    SOURCE_CSV,
    STATUS_OK,
    SCOPE_TOP10,
    HoldingRow,
    HoldingsView,
)
from fa.data.intraday_provider import IntradayFetch
from fa.data.providers import KIND_INTRADAY, market_support
from fa.data.extended_hours_provider import market_date_for_stamp
from fa.market.multi_market import (
    MARKET_FRESHNESS_THRESHOLDS,
    MarketPhase,
    classify_quote_for_market,
    fx_reference_skew_seconds,
    freshness_threshold,
    market_reference_instant,
    quote_limits_for,
    reference_price_for,
    resolve_market_session,
    unknown_market_session,
)
from fa.market.profiles import get_market_profile
from fa.market.quotes import IntradayBar, MarketQuote, classify_quote
from fa.models.asset import AssetType

UTC = dt.timezone.utc


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


HK = ZoneInfo("Asia/Hong_Kong")
TOKYO = ZoneInfo("Asia/Tokyo")


class ProfileTests(unittest.TestCase):
    def test_every_market_has_its_own_independent_definition(self):
        expected = {"US": "live", "HK": "live", "JP": "preview",
                    "LSE": "blocked", "SIX": "blocked"}
        for market, status in expected.items():
            profile = get_market_profile(market)
            self.assertIsNotNone(profile, market)
            self.assertEqual(profile.status, status)
            self.assertTrue(profile.exchange_timezone)
        self.assertEqual(len({get_market_profile(m).exchange_timezone
                              for m in expected}), len(expected))

    def test_hk_trading_day_is_two_windows_not_one_long_window(self):
        profile = get_market_profile("HKEX")
        self.assertEqual(profile.market, "HK")
        self.assertTrue(profile.has_lunch_break)
        self.assertEqual(profile.session_windows[0][1], dt.time(12, 0))
        self.assertEqual(profile.session_windows[1][0], dt.time(13, 0))

    def test_unknown_market_has_no_profile(self):
        self.assertIsNone(get_market_profile("MARS"))
        self.assertIsNone(get_market_profile(""))


class SessionTests(unittest.TestCase):
    def test_hk_regular_session_uses_exchange_wall_clock(self):
        session = resolve_market_session(utc(2026, 6, 12, 2, 0), "HK")
        self.assertIs(session.phase, MarketPhase.REGULAR_SESSION)
        self.assertEqual(session.session_state.value, "REGULAR_SESSION")
        self.assertEqual(session.session_date, dt.date(2026, 6, 12))
        self.assertEqual(session.windows_utc[0],
                         (utc(2026, 6, 12, 1, 30), utc(2026, 6, 12, 4, 0)))
        self.assertTrue(session.calendar_verified)

    def test_hk_lunch_break_is_a_distinct_phase(self):
        session = resolve_market_session(utc(2026, 6, 12, 4, 30), "HK")
        self.assertIs(session.phase, MarketPhase.LUNCH_BREAK)
        self.assertTrue(session.is_lunch_break)
        self.assertEqual(session.session_state.value, "CLOSED")
        self.assertEqual(session.session_close_at, utc(2026, 6, 12, 8, 0))

    def test_hk_holiday_is_holiday_not_flat(self):
        session = resolve_market_session(utc(2026, 4, 3, 2, 0), "HK")
        self.assertIs(session.phase, MarketPhase.HOLIDAY)
        self.assertTrue(session.is_holiday)

    def test_us_resolution_is_delegated_unchanged(self):
        session = resolve_market_session(utc(2026, 11, 27, 18, 30), "US")
        self.assertIs(session.phase, MarketPhase.EARLY_CLOSE)
        self.assertTrue(session.is_early_close)
        self.assertIn("us_early_closes", session.calendar_source)

    def test_same_utc_instant_is_identical_whatever_the_machine_zone(self):
        instant = utc(2026, 6, 12, 2, 0)
        first = resolve_market_session(instant, "HK").to_dict()
        second = resolve_market_session(
            instant.astimezone(TOKYO), "HK").to_dict()
        first.pop("resolved_at")
        second.pop("resolved_at")
        self.assertEqual(first, second)

    def test_blocked_market_is_unknown_and_has_no_reference_price(self):
        session = resolve_market_session(utc(2026, 6, 12, 9, 0), "SIX")
        self.assertIs(session.phase, MarketPhase.UNKNOWN)
        self.assertFalse(session.calendar_verified)
        self.assertIsNone(reference_price_for(session))
        self.assertIsNone(market_reference_instant(session))

    def test_unknown_or_naive_input_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_market_session(dt.datetime(2026, 6, 12, 2, 0), "HK")
        with self.assertRaises(ValueError):
            resolve_market_session(utc(2026, 6, 12, 2, 0), "MARS")
        fallback = unknown_market_session(utc(2026, 6, 12), "MARS")
        self.assertIs(fallback.phase, MarketPhase.UNKNOWN)

    def test_japan_new_year_reference_is_the_last_trading_day_of_2025(self):
        session = resolve_market_session(utc(2026, 1, 5, 2, 0), "JP")
        self.assertIs(session.phase, MarketPhase.REGULAR_SESSION)
        reference = reference_price_for(session)
        self.assertEqual(reference.price_date, dt.date(2025, 12, 30))


class AlignmentTests(unittest.TestCase):
    def test_reference_price_before_and_after_the_close(self):
        before = resolve_market_session(utc(2026, 6, 12, 2, 0), "HK")
        after = resolve_market_session(utc(2026, 6, 13, 2, 0), "HK")
        self.assertEqual(reference_price_for(before).price_date,
                         dt.date(2026, 6, 11))
        self.assertEqual(reference_price_for(before).reference_type,
                         "previous_regular_close")
        self.assertEqual(reference_price_for(after).price_date,
                         dt.date(2026, 6, 12))
        self.assertTrue(reference_price_for(after).is_last_known)

    def test_reference_instants_are_utc_closes_and_differ(self):
        hk = resolve_market_session(utc(2026, 6, 12, 2, 0), "HK")
        us = resolve_market_session(utc(2026, 6, 12, 2, 0), "US")
        hk_instant = market_reference_instant(hk)
        us_instant = market_reference_instant(us)
        self.assertEqual(hk_instant, utc(2026, 6, 11, 8, 0))
        self.assertEqual(us_instant, utc(2026, 6, 10, 20, 0))
        self.assertEqual(fx_reference_skew_seconds(
            {"HK": hk_instant, "US": us_instant}), 12 * 3600)

    def test_freshness_is_per_market_not_the_us_120_seconds(self):
        now = utc(2026, 6, 12, 2, 0)
        session = resolve_market_session(now, "HK")
        quote = MarketQuote(
            ticker="0700.HK", provider_symbol="0700.HK", market="HK",
            currency="HKD", price=300.0, bid=None, ask=None, volume=None,
            market_timestamp=now - dt.timedelta(minutes=10),
            available_at=None, fetched_at=now,
            session_state="REGULAR_SESSION", quote_type="minute_bar",
            provider="yfinance", quote_age_seconds=None,
            quality_status="missing",
        )
        fresh = classify_quote_for_market(quote, session=session, now=now)
        self.assertEqual(fresh.quality_status, "fresh")
        self.assertEqual(MARKET_FRESHNESS_THRESHOLDS["HK"]["REGULAR_SESSION"],
                         960)
        self.assertEqual(quote_limits_for("HK", "REGULAR_SESSION"),
                         {"REGULAR_SESSION": 960})

    def test_freshness_limits_are_derived_from_provider_delay(self):
        # M6-E: 15-minute declared delay (HK) + 1 minute slack = 960 s.
        self.assertEqual(freshness_threshold("HK")["REGULAR_SESSION"], 960)
        self.assertEqual(freshness_threshold("JP")["REGULAR_SESSION"], 960)
        self.assertEqual(freshness_threshold("US")["REGULAR_SESSION"], 120)
        self.assertEqual(MARKET_FRESHNESS_THRESHOLDS["HK"]["REGULAR_SESSION"], 960)

    def test_a_changed_delay_changes_the_hk_window(self):
        from dataclasses import replace

        from fa.market import multi_market

        patched = tuple(
            replace(capability, delay_minutes=5)
            if capability.kind == "price" and "HK" in capability.markets
            else capability
            for capability in multi_market.PROVIDER_CAPABILITIES
        )
        with mock.patch.object(multi_market, "PROVIDER_CAPABILITIES", patched):
            self.assertEqual(
                multi_market.freshness_threshold("HK")["REGULAR_SESSION"], 360)
        # The published mapping is a snapshot; derivation is not hard-coded.
        self.assertEqual(MARKET_FRESHNESS_THRESHOLDS["HK"]["REGULAR_SESSION"], 960)

    def test_the_hk_window_does_not_apply_to_us_quotes(self):
        now = utc(2026, 6, 11, 15, 0)
        quote = MarketQuote(
            ticker="AAPL", provider_symbol="AAPL", market="US",
            currency="USD", price=200.0, bid=None, ask=None, volume=None,
            market_timestamp=now - dt.timedelta(minutes=10),
            available_at=None, fetched_at=now,
            session_state="REGULAR_SESSION", quote_type="minute_bar",
            provider="yfinance", quote_age_seconds=None,
            quality_status="missing",
        )
        us_session = resolve_market_session(now, "US")
        self.assertEqual(
            classify_quote(quote, session=us_session, now=now).quality_status,
            "stale")

    def test_provider_capability_gating(self):
        self.assertTrue(market_support("US", kind=KIND_INTRADAY)["supported"])
        self.assertTrue(market_support("US", kind=KIND_INTRADAY)
                        ["extended_hours"])
        self.assertFalse(market_support("HK", kind=KIND_INTRADAY)["supported"])
        self.assertFalse(market_support("JP")["supported"])
        lse = market_support("LSE")
        self.assertTrue(lse["supported"])
        self.assertFalse(lse["usable"])
        self.assertEqual(lse["reason"], "calendar-unverified:LSE")

    def test_daily_bar_dates_use_the_symbol_market_zone(self):
        stamp = "2026-06-11T16:00:00Z"
        self.assertEqual(market_date_for_stamp(stamp, "HK"),
                         dt.date(2026, 6, 12))
        self.assertEqual(market_date_for_stamp(stamp, "US"),
                         dt.date(2026, 6, 11))


class MonitorIntegrationTests(unittest.TestCase):
    def _view(self) -> HoldingsView:
        return HoldingsView(
            fund_code="000369",
            rows=(
                HoldingRow(ticker="AAPL", name="Apple", weight=0.6,
                           market="US", currency="USD",
                           asset_type=AssetType.EQUITY),
                HoldingRow(ticker="0700.HK", name="Tencent", weight=0.3,
                           market="HKEX", currency="HKD",
                           asset_type=AssetType.EQUITY),
            ),
            holdings_scope=SCOPE_TOP10,
            total_reported_weight=0.9,
            status=STATUS_OK,
            source=SOURCE_CSV,
        )

    def _build(self, now: dt.datetime) -> dict:
        provider = mock.Mock()
        provider.capability = mock.Mock(
            provider="yahoo", kind=KIND_INTRADAY, markets=frozenset({"US"}),
            asset_types=frozenset({"equity"}), daily_bars=True,
            adjusted_close=False, dividends=False, splits=False,
            intraday=True, fx_pairs=frozenset(), tz_metadata=True,
            delay_minutes=15, auth_required=False,
            notes="", session_states=frozenset(
                {"PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE",
                 "POST_MARKET"}),
            min_interval="1m", history_days=5, has_timestamp=True,
            has_bid_ask=False, rate_limit_per_minute=60,
        )
        bar = IntradayBar(
            ticker="AAPL", provider_symbol="AAPL",
            start=utc(2026, 6, 11, 20, 58), end=utc(2026, 6, 11, 20, 59),
            open=100.0, high=101.0, low=99.5, close=110.0, volume=1000.0,
            session_state="CLOSED", quote_type="minute_bar",
            provider="yfinance",
        )
        provider.fetch.return_value = IntradayFetch(
            provider="yfinance", bars=(bar,), ok=True, unavailable=False,
            fetched_at=now, attempts=1)

        def fake_fx(currency, series, *, reference_time, as_of):
            return SimpleNamespace(
                status="ok", note="", quote_type="trade",
                reference_rate=7.0, latest_rate=7.0, fx_change=0.0)

        with mock.patch.object(market_monitor, "load_holdings_view",
                               return_value=self._view()), \
                mock.patch.object(market_monitor, "get_intraday_provider",
                                  return_value=provider), \
                mock.patch.object(market_monitor, "fetch_daily_closes",
                                  return_value={
                                      "AAPL": (dt.date(2026, 6, 11), 100.0),
                                      "0700.HK": (dt.date(2026, 6, 11), 300.0),
                                  }), \
                mock.patch.object(market_monitor, "resolve_fx", fake_fx), \
                mock.patch.object(market_monitor, "_yesterday_official_return",
                                  return_value=None), \
                mock.patch.object(market_monitor, "_nq_futures_return",
                                  return_value=None):
            return market_monitor.build_market_monitor(
                "000369", mock.Mock(), now=now)

    def test_payload_resolves_each_market_independently(self):
        now = utc(2026, 6, 12, 2, 0)
        data = self._build(now)
        self.assertIn("markets", data)
        self.assertEqual(data["markets"]["HK"]["session_state"],
                         "REGULAR_SESSION")
        self.assertEqual(data["markets"]["US"]["session_state"], "CLOSED")
        by_ticker = {item["ticker"]: item for item in data["holdings"]}
        self.assertEqual(by_ticker["0700.HK"]["quote_session"],
                         "REGULAR_SESSION")
        self.assertEqual(by_ticker["AAPL"]["quote_session"], "CLOSED")
        self.assertEqual(by_ticker["0700.HK"]["bucket_reason"],
                         "provider-unsupported:intraday:HK")
        self.assertFalse(by_ticker["0700.HK"]["market_calendar_verified"]
                         is False)
        self.assertEqual(data["snapshot"]["market_time_ranges"]["HK"],
                         [None, None])
        self.assertIn("市場時段", " ".join(data["messages"]))
        self.assertNotIn("cross-market-timing", " ".join(data["messages"]))
        self.assertGreaterEqual(data["fx_reference_skew_seconds"], 6 * 3600)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
