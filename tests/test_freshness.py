# -*- coding: utf-8 -*-
"""Phase H1 tests: freshness policy, expected availability and assessment."""
from __future__ import annotations

import dataclasses
import unittest
from datetime import date, datetime, timedelta, timezone

from fa.data import freshness
from fa.market.session import SessionState
from fa.data.freshness import (
    DATA_TYPES,
    FRESHNESS_STATES,
    MARKETS,
    POLICIES,
    REASON_CODES,
    USABLE_STATES,
    FreshnessAssessment,
    FreshnessPolicy,
    FreshnessState,
    assess,
    expected_available_at,
    policy_for,
)

NOW = datetime(2026, 11, 25, 23, 0, tzinfo=timezone.utc)
OLD = datetime(2026, 11, 24, 21, 0, tzinfo=timezone.utc)


def at(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class StateVocabularyTests(unittest.TestCase):
    def test_seven_states_in_declared_order(self):
        self.assertEqual(list(FRESHNESS_STATES), [
            "fresh", "delayed", "stale", "missing",
            "unavailable", "blocked", "not_expected"])

    def test_usable_states_map(self):
        self.assertEqual(
            {state for state in FreshnessState if state.is_usable},
            {FreshnessState.FRESH, FreshnessState.DELAYED,
             FreshnessState.NOT_EXPECTED})
        self.assertEqual(USABLE_STATES, frozenset({
            FreshnessState.FRESH, FreshnessState.DELAYED,
            FreshnessState.NOT_EXPECTED}))

    def test_states_are_lower_case_strings(self):
        for state in FreshnessState:
            self.assertEqual(state.value, state.value.lower())
            self.assertEqual(str(state.value), state.value)


class PolicyTests(unittest.TestCase):
    def test_registry_covers_five_types_and_eight_markets(self):
        self.assertEqual(len(POLICIES), 40)
        self.assertEqual(
            sorted({key[0] for key in POLICIES}), sorted(DATA_TYPES))
        for data_type in DATA_TYPES:
            self.assertEqual(
                sorted(key[1] for key in POLICIES if key[0] == data_type),
                sorted(MARKETS))

    def test_policy_for_returns_the_registered_row(self):
        policy = policy_for("daily_price", "HK")
        self.assertEqual(policy.data_type, "daily_price")
        self.assertEqual(policy.market, "HK")
        self.assertEqual(policy.policy_version, freshness.POLICY_VERSION)
        self.assertEqual(policy.grace_period_minutes, 90)
        self.assertTrue(policy.refresh_on_stale)
        self.assertEqual(policy.strictness, "normal")

    def test_unknown_market_falls_back_to_the_star_row(self):
        policy = policy_for("daily_price", "ZZ")
        self.assertEqual(policy.market, "*")
        self.assertEqual(policy.data_type, "daily_price")

    def test_unknown_data_type_raises(self):
        with self.assertRaises(ValueError):
            policy_for("not_a_type", "US")

    def test_policy_validation_rejects_bad_values(self):
        with self.assertRaises(ValueError):
            FreshnessPolicy("daily_price", "US", "not-a-rule", 90, 1, True, True, "normal")
        with self.assertRaises(ValueError):
            FreshnessPolicy("daily_price", "US", "every_session", -1, 1, True, True, "normal")
        with self.assertRaises(ValueError):
            FreshnessPolicy("daily_price", "US", "every_session", 90, -1, True, True, "normal")
        with self.assertRaises(ValueError):
            FreshnessPolicy("daily_price", "US", "every_session", 90, 1, True, True, "wild")

    def test_policies_are_not_a_single_ttl(self):
        staleness = {row.max_staleness_trading_days for row in POLICIES.values()}
        self.assertGreaterEqual(len(staleness), 3)
        self.assertEqual({row.refresh_on_stale for row in POLICIES.values()}, {True, False})
        strictness = {row.strictness for row in POLICIES.values()}
        self.assertEqual(strictness, {"strict", "normal", "lenient"})

    def test_policy_is_frozen(self):
        policy = policy_for("daily_price", "US")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            policy.market = "XX"


class ExpectedAvailabilityTests(unittest.TestCase):
    def test_us_regular_close_plus_delay(self):
        self.assertEqual(
            expected_available_at("US", date(2026, 11, 25), "daily_price"),
            at(2026, 11, 25, 21, 15))

    def test_us_early_close_uses_the_early_time(self):
        self.assertEqual(
            expected_available_at("US", date(2026, 11, 27), "daily_price"),
            at(2026, 11, 27, 18, 15))

    def test_hk_jp_and_six_reference_values(self):
        self.assertEqual(
            expected_available_at("HK", date(2026, 11, 25), "daily_price"),
            at(2026, 11, 25, 8, 15))
        self.assertEqual(
            expected_available_at("JP", date(2026, 11, 25), "daily_price"),
            at(2026, 11, 25, 6, 45))
        self.assertEqual(
            expected_available_at("SIX", date(2026, 11, 25), "daily_price"),
            at(2026, 11, 25, 16, 35))

    def test_expected_is_always_tz_aware_utc(self):
        for market in MARKETS:
            moment = expected_available_at(market, date(2026, 11, 25), "daily_price")
            self.assertIsNotNone(moment)
            self.assertEqual(moment.utcoffset(), timedelta(0))

    def test_expected_excludes_grace(self):
        # grace is 90 minutes for daily_price but expected must stay at 21:15Z.
        policy = policy_for("daily_price", "US")
        self.assertEqual(policy.grace_period_minutes, 90)
        self.assertEqual(
            expected_available_at("US", date(2026, 11, 25), "daily_price"),
            at(2026, 11, 25, 21, 15))

    def test_non_trading_day_returns_none(self):
        self.assertIsNone(
            expected_available_at("US", date(2026, 11, 28), "daily_price"))
        self.assertIsNone(
            expected_available_at("US", date(2026, 11, 26), "daily_price"))

    def test_unknown_market_returns_none(self):
        self.assertIsNone(
            expected_available_at("ZZ", date(2026, 11, 25), "daily_price"))


class AssessTests(unittest.TestCase):
    def test_weekend_is_not_expected(self):
        got = assess(
            "AAPL", "daily_price", "US", now=at(2026, 11, 28, 12, 0),
            latest_market_timestamp=at(2026, 11, 27, 18, 0),
            latest_available_at=at(2026, 11, 27, 18, 0))
        self.assertEqual(got.state, FreshnessState.NOT_EXPECTED)
        self.assertEqual(got.reason_code, "not_expected:no-session")

    def test_holiday_is_not_expected(self):
        got = assess(
            "AAPL", "daily_price", "US", now=at(2026, 11, 26, 15, 0),
            latest_market_timestamp=at(2026, 11, 25, 21, 0))
        self.assertEqual(got.state, FreshnessState.NOT_EXPECTED)

    def test_weekend_lagging_one_session_is_refreshed_not_not_expected(self):
        """休市時「落後一個已收盤 session」必須能被補抓（t16 回報的缺口）。

        2026-11-28(六) 12:00Z 之前最後一場已到期的是 11-27(五，半日 13:00 ET
        收盤，13:15 ET = 18:15Z 應可用)；手上的 bar 停在 11-25(三)。
        「市場現在沒開」不等於「那一場的資料不必補」，因此不得再回
        not_expected:no-session。
        """
        got = assess(
            "AAPL", "daily_price", "US", now=at(2026, 11, 28, 12, 0),
            latest_market_timestamp=at(2026, 11, 25, 21, 0),
            latest_available_at=at(2026, 11, 25, 21, 0))
        self.assertEqual(got.state.value, "stale")
        self.assertEqual(got.reason_code, "stale:missed-update")
        self.assertEqual(got.staleness_trading_days, 1)
        self.assertEqual(got.expected_available_at, at(2026, 11, 27, 18, 15))

    def test_weekend_without_any_observation_is_still_not_expected(self):
        """完全沒有觀測 ≠ 落後：維持 not_expected（既有契約，不動）。"""
        got = assess("AAPL", "daily_price", "US", now=at(2026, 11, 28, 12, 0))
        self.assertEqual(got.state.value, "not_expected")
        self.assertEqual(got.reason_code, "not_expected:no-session")

    def test_intraday_with_previous_session_is_fresh_not_stale(self):
        got = assess(
            "AAPL", "daily_price", "US", now=at(2026, 11, 25, 18, 0),
            latest_market_timestamp=at(2026, 11, 24, 21, 0),
            latest_available_at=at(2026, 11, 24, 21, 0))
        self.assertEqual(got.state, FreshnessState.FRESH)
        self.assertEqual(got.reason_code, "fresh:up-to-date")
        self.assertEqual(got.staleness_trading_days, 0)
        self.assertEqual(got.expected_available_at, at(2026, 11, 24, 21, 15))

    def test_within_grace_is_delayed(self):
        got = assess(
            "AAPL", "daily_price", "US", now=at(2026, 11, 25, 22, 0),
            latest_market_timestamp=at(2026, 11, 24, 21, 0))
        self.assertEqual(got.state, FreshnessState.DELAYED)
        self.assertEqual(got.reason_code, "delayed:within-grace")

    def test_beyond_grace_is_stale_with_trading_day_distance(self):
        got = assess(
            "AAPL", "daily_price", "US", now=at(2026, 11, 27, 22, 0),
            latest_market_timestamp=at(2026, 11, 24, 21, 0))
        self.assertEqual(got.state, FreshnessState.STALE)
        self.assertEqual(got.reason_code, "stale:missed-update")
        self.assertEqual(got.staleness_trading_days, 2)

    def test_fetched_at_without_market_timestamp_has_unknown_staleness(self):
        # A fetch timestamp says when we asked, not which session the data is
        # from: the trading-day distance cannot be claimed, so it stays None.
        got = assess(
            "AAPL", "daily_price", "US", now=NOW,
            latest_fetched_at=at(2026, 11, 25, 22, 50))
        self.assertEqual(got.state, FreshnessState.STALE)
        self.assertEqual(got.reason_code, "stale:missed-update")
        self.assertIsNone(got.latest_market_timestamp)
        self.assertIsNone(got.staleness_trading_days)

    def test_no_data_is_missing(self):
        got = assess("AAPL", "daily_price", "US", now=NOW)
        self.assertEqual(got.state, FreshnessState.MISSING)
        self.assertEqual(got.reason_code, "missing:no-data")

    def test_missing_wins_over_unavailable(self):
        got = assess(
            "AAPL", "daily_price", "US", now=NOW, provider_available=False)
        self.assertEqual(got.state, FreshnessState.MISSING)

    def test_old_data_with_unavailable_provider_is_unavailable(self):
        got = assess(
            "AAPL", "daily_price", "US", now=NOW,
            latest_market_timestamp=OLD, latest_available_at=OLD,
            provider_available=False)
        self.assertEqual(got.state, FreshnessState.UNAVAILABLE)
        self.assertEqual(got.reason_code, "provider-unavailable")

    def test_fallback_calendar_blocks_instead_of_going_stale(self):
        got = assess(
            "ROG", "daily_price", "SIX", now=NOW,
            latest_market_timestamp=at(2026, 11, 24, 16, 20))
        self.assertEqual(got.state, FreshnessState.BLOCKED)
        self.assertTrue(got.reason_code.startswith("calendar-unverified:"))

    def test_unknown_market_blocks(self):
        got = assess("XYZ", "daily_price", "ZZ", now=NOW)
        self.assertEqual(got.state, FreshnessState.BLOCKED)
        self.assertTrue(got.reason_code.startswith("unknown-market:"))

    def test_naive_now_raises(self):
        with self.assertRaises(ValueError):
            assess("AAPL", "daily_price", "US", now=datetime(2026, 11, 25, 23, 0))

    def test_unknown_data_type_raises(self):
        with self.assertRaises(ValueError):
            assess("AAPL", "not_a_type", "US", now=NOW)

    def test_to_dict_has_eleven_keys(self):
        got = assess("AAPL", "daily_price", "US", now=NOW)
        self.assertEqual(len(got.to_dict()), 11)
        self.assertEqual(got.to_dict()["state"], "missing")
        self.assertEqual(
            sorted(got.to_dict()),
            sorted([field.name for field in dataclasses.fields(FreshnessAssessment)]))

    def test_assessment_is_frozen(self):
        got = assess("AAPL", "daily_price", "US", now=NOW)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            got.state = FreshnessState.FRESH

    def test_inputs_are_not_mutated(self):
        moment = at(2026, 11, 24, 21, 0)
        before = moment.isoformat()
        assess("AAPL", "daily_price", "US", now=NOW,
               latest_market_timestamp=moment, latest_available_at=moment)
        self.assertEqual(moment.isoformat(), before)

    def test_unknown_reason_code_is_rejected(self):
        with self.assertRaises(ValueError):
            FreshnessAssessment(
                "AAPL", "daily_price", "US", FreshnessState.FRESH,
                None, None, None, None, None, "not-a-code", "1.0")

    def test_reason_codes_include_required_entries(self):
        for code in ("fresh:up-to-date", "delayed:within-grace",
                     "stale:missed-update", "missing:no-data",
                     "provider-unavailable", "not_expected:no-session",
                     "unknown-market:", "calendar-unverified:"):
            self.assertIn(code, REASON_CODES)


class VocabularyIsolationTests(unittest.TestCase):
    def test_source_does_not_reuse_the_quote_quality_vocabulary(self):
        from pathlib import Path

        source = Path(freshness.__file__).read_text(encoding="utf-8")
        for token in ("QUALITY_STATUSES", "from fa.market.quotes",
                      "import fa.market.quotes", "from fa.utils.data_quality",
                      "import fa.utils.data_quality"):
            self.assertNotIn(token, source)


class OvernightSessionFreshnessTests(unittest.TestCase):
    """23/5：隔夜段(21:00-04:00 ET)與維護段(20:00-21:00 ET)的判據。

    北京 09:00(01:00Z) = ET 20:00 PAUSE；北京 10:00(02:00Z) = ET 21:00
    OVERNIGHT。兩者都已把 2026-12-08 當成「正在跑的交易日」，但它的 16:00 ET
    Closing Cross 還沒發生。
    """

    PAUSE_NOW = at(2026, 12, 8, 1, 0)
    OVERNIGHT_NOW = at(2026, 12, 8, 2, 0)

    def test_live_state_is_pause_then_overnight(self):
        self.assertIs(
            freshness.live_session_state("US", now=self.PAUSE_NOW), SessionState.PAUSE)
        self.assertIs(
            freshness.live_session_state("US", now=self.OVERNIGHT_NOW), SessionState.OVERNIGHT)
        self.assertIsNone(freshness.live_session_state("HK", now=self.OVERNIGHT_NOW))

    def test_running_session_is_not_published_yet(self):
        for now in (self.PAUSE_NOW, self.OVERNIGHT_NOW):
            self.assertIsNone(
                expected_available_at("US", date(2026, 12, 8), "daily_price", now=now),
                "正在跑的 12-08 收盤不可能已公布")
            self.assertEqual(
                expected_available_at("US", date(2026, 12, 7), "daily_price", now=now),
                at(2026, 12, 7, 21, 15),
                "已收盤的 12-07 仍照常是 21:15Z")

    def test_bar_trade_date_follows_the_overnight_roll(self):
        self.assertEqual(
            freshness.bar_trade_date(at(2026, 12, 8, 2, 0), "US"), date(2026, 12, 8))
        self.assertEqual(
            freshness.bar_trade_date(at(2026, 12, 7, 21, 0), "US"), date(2026, 12, 7))
        self.assertEqual(
            freshness.bar_trade_date(at(2026, 12, 8, 2, 0), "HK"), date(2026, 12, 8))

    def test_previous_close_still_covers_the_previous_session(self):
        got = assess(
            "AAPL", "daily_price", "US", now=self.OVERNIGHT_NOW,
            latest_market_timestamp=at(2026, 12, 7, 21, 0),
            latest_available_at=at(2026, 12, 7, 21, 15))
        self.assertEqual(got.state, FreshnessState.FRESH)
        self.assertEqual(got.expected_available_at, at(2026, 12, 7, 21, 15))

    def test_overnight_bar_does_not_cover_the_unfinished_session(self):
        # 12-08 02:00Z 的 bar 是 12-07 21:00 ET 的隔夜列印，trade date 12-08，
        # 既不是 12-07 的收盤，也不是 12-08 的收盤。
        got = assess(
            "AAPL", "daily_price", "US", now=self.OVERNIGHT_NOW,
            latest_market_timestamp=self.OVERNIGHT_NOW)
        self.assertEqual(got.state, FreshnessState.STALE)
        self.assertEqual(got.reason_code, "stale:missed-update")

    def test_sunday_overnight_is_not_reported_as_not_expected(self):
        # 2026-12-06（週日）21:00 ET = 12-07 02:00Z：唯一開在非交易日上的 session
        got = assess("AAPL", "daily_price", "US", now=at(2026, 12, 7, 2, 0))
        self.assertEqual(got.state, FreshnessState.MISSING)
        self.assertEqual(got.reason_code, "missing:no-data")

    def test_before_the_gate_the_model_is_unchanged(self):
        # 2026-12-04（週五）21:00 ET = 12-05 02:00Z，閘門未生效 → CLOSED
        self.assertIs(
            freshness.live_session_state("US", now=at(2026, 12, 5, 2, 0)),
            SessionState.CLOSED)
        self.assertEqual(
            expected_available_at("US", date(2026, 12, 8), "daily_price",
                                  now=at(2026, 12, 5, 2, 0)),
            at(2026, 12, 8, 21, 15))


if __name__ == "__main__":
    unittest.main()
