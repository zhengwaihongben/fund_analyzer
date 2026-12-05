"""H3 refresh gate: pure decisions, no I/O."""

from __future__ import annotations

import datetime as dt
import unittest
from dataclasses import FrozenInstanceError, replace

from fa.data import freshness
from fa.data import refresh_gate as gate

NOW = dt.datetime(2026, 12, 1, 2, 0, tzinfo=dt.timezone.utc)


def assessment(state: str, reason: str, *, market: str = "US", asset_id: str = "AAA") -> freshness.FreshnessAssessment:
    return freshness.FreshnessAssessment(
        asset_id=asset_id,
        data_type="daily_price",
        market=market,
        state=freshness.FreshnessState(state),
        latest_market_timestamp=None,
        latest_available_at=None,
        latest_fetched_at=None,
        expected_available_at=None,
        staleness_trading_days=None,
        reason_code=reason,
        policy_version=freshness.POLICY_VERSION,
    )


def trigger(action: str, *, asset_id: str = "AAA", market: str = "US", session=None) -> gate.RefreshTrigger:
    return gate.RefreshTrigger(
        asset_id=asset_id,
        data_type="daily_price",
        market=market,
        action=action,
        state="stale",
        reason_code="stale:missed-update",
        target_session=session,
    )


class VocabularyTests(unittest.TestCase):
    def test_gate_actions_are_closed(self):
        self.assertEqual(
            set(gate.GATE_ACTIONS),
            {
                "refresh",
                "skip-fresh",
                "skip-delayed",
                "skip-not-expected",
                "skip-blocked",
                "skip-provider-unavailable",
            },
        )
        with self.assertRaises(ValueError):
            gate.RefreshTrigger(asset_id="A", data_type="daily_price", market="US", action="fetch", state="stale")
        with self.assertRaises(FrozenInstanceError):
            setattr(trigger("refresh"), "action", "skip-fresh")


class DecideTests(unittest.TestCase):
    def test_decide_fresh_skips(self):
        result = gate.decide(assessment("fresh", "fresh:up-to-date"), now=NOW)
        self.assertEqual(result.action, "skip-fresh")
        self.assertFalse(result.wants_refresh)

    def test_decide_not_expected_skips(self):
        result = gate.decide(assessment("not_expected", "not_expected:no-session"), now=NOW)
        self.assertEqual(result.action, "skip-not-expected")

    def test_decide_delayed_skips(self):
        result = gate.decide(assessment("delayed", "delayed:within-grace"), now=NOW)
        self.assertEqual(result.action, "skip-delayed")

    def test_decide_unavailable_skips(self):
        result = gate.decide(assessment("unavailable", "provider-unavailable"), now=NOW)
        self.assertEqual(result.action, "skip-provider-unavailable")

    def test_decide_stale_refreshes(self):
        result = gate.decide(
            assessment("stale", "stale:missed-update"), now=NOW, target_session=dt.date(2026, 11, 30))
        self.assertEqual(result.action, "refresh")
        self.assertTrue(result.wants_refresh)
        self.assertEqual(result.target_session, dt.date(2026, 11, 30))

    def test_decide_missing_refreshes(self):
        result = gate.decide(assessment("missing", "missing:no-data"), now=NOW)
        self.assertEqual(result.action, "refresh")

    def test_decide_unknown_market_blocked(self):
        result = gate.decide(assessment("blocked", "unknown-market:EBS", market="EBS"), now=NOW)
        self.assertEqual(result.action, "skip-blocked")
        self.assertEqual(result.reason_code, "unknown-market:EBS")

    def test_decide_calendar_fallback_refreshes(self):
        result = gate.decide(assessment("blocked", "calendar-unverified:SIX", market="SIX"), now=NOW)
        self.assertEqual(result.action, "refresh")
        self.assertTrue(result.calendar_fallback)
        self.assertEqual(result.state, "blocked")
        self.assertEqual(result.reason_code, "calendar-unverified:SIX")

    def test_decide_calendar_fallback_can_be_refused(self):
        result = gate.decide(
            assessment("blocked", "calendar-unverified:SIX", market="SIX"),
            now=NOW,
            allow_calendar_fallback=False,
        )
        self.assertEqual(result.action, "skip-blocked")
        self.assertFalse(result.calendar_fallback)


class GroupTests(unittest.TestCase):
    def test_group_dedupes_same_market(self):
        triggers = [
            trigger("refresh", asset_id="BBB", session=dt.date(2026, 11, 30)),
            trigger("refresh", asset_id="AAA", session=dt.date(2026, 11, 30)),
        ]
        groups = gate.group(triggers)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].asset_ids, ("AAA", "BBB"))
        self.assertEqual(groups[0].key, ("daily_price", "US", "2026-11-30"))
        self.assertEqual(len(groups[0].triggers), 2)

    def test_group_keeps_markets_apart(self):
        triggers = [
            trigger("refresh", asset_id="AAA", market="US"),
            trigger("refresh", asset_id="0700.HK", market="HK"),
        ]
        groups = gate.group(triggers)
        self.assertEqual([group.market for group in groups], ["HK", "US"])
        self.assertEqual([group.asset_ids for group in groups], [("0700.HK",), ("AAA",)])

    def test_group_drops_non_refresh_triggers(self):
        triggers = [
            trigger("skip-fresh"),
            trigger("skip-blocked"),
            trigger("refresh", asset_id="BBB"),
        ]
        groups = gate.group(triggers)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].asset_ids, ("BBB",))
        self.assertEqual(gate.group([trigger("skip-delayed")]), ())


class ExpectedSessionTests(unittest.TestCase):
    def test_expected_session_for(self):
        # 2026-12-01T02:00Z: US has closed 2026-11-30 (21:00Z close + 15 min delay).
        self.assertEqual(gate.expected_session_for("US", "daily_price", now=NOW), dt.date(2026, 11, 30))
        # Nothing is expected yet before the 2026-12-01 US close.
        before = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(gate.expected_session_for("US", "daily_price", now=before), dt.date(2026, 11, 30))
        self.assertIsNone(gate.expected_session_for("EBS", "daily_price", now=NOW))
        with self.assertRaises(ValueError):
            gate.expected_session_for("US", "daily_price", now=dt.datetime(2026, 12, 1, 2, 0))


class OvernightExpectedSessionTests(unittest.TestCase):
    """23/5：隔夜/維護段不得把正在跑的交易日當成已公布。"""

    def test_running_overnight_session_keeps_the_previous_one(self):
        pause = dt.datetime(2026, 12, 8, 1, 0, tzinfo=dt.timezone.utc)       # ET 20:00
        overnight = dt.datetime(2026, 12, 8, 2, 0, tzinfo=dt.timezone.utc)   # ET 21:00
        for now in (pause, overnight):
            self.assertEqual(
                gate.expected_session_for("US", "daily_price", now=now),
                dt.date(2026, 12, 7))
        # 12-08 21:15Z(16:00 ET + 15 分延遲)之後才輪到 12-08
        after_close = dt.datetime(2026, 12, 8, 21, 15, tzinfo=dt.timezone.utc)
        self.assertEqual(
            gate.expected_session_for("US", "daily_price", now=after_close),
            dt.date(2026, 12, 8))

    def test_before_the_gate_the_answer_is_unchanged(self):
        # 2026-12-04（週五）21:00 ET = 12-05 02:00Z：閘門未生效，仍取 12-04
        now = dt.datetime(2026, 12, 5, 2, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(
            gate.expected_session_for("US", "daily_price", now=now),
            dt.date(2026, 12, 4))


if __name__ == "__main__":
    unittest.main()
