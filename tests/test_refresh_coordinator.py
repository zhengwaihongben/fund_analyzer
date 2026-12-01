# -*- coding: utf-8 -*-
"""Phase H2 tests: refresh planning (dedupe, priority, budget) and execution."""
from __future__ import annotations

import dataclasses
import unittest
from datetime import datetime, timezone

from fa.data import refresh_coordinator as coordinator
from fa.data.freshness import FreshnessAssessment, FreshnessState
from fa.data.refresh_coordinator import (
    DROPPED_REASONS,
    REFRESH_STATUSES,
    RefreshItem,
    RefreshNeed,
    RefreshPlan,
    RefreshRateLimited,
    RefreshRun,
    execute_refresh,
    plan_refresh,
)

NOW = datetime(2026, 11, 25, 23, 0, tzinfo=timezone.utc)

_REASONS = {
    FreshnessState.FRESH: "fresh:up-to-date",
    FreshnessState.DELAYED: "delayed:within-grace",
    FreshnessState.STALE: "stale:missed-update",
    FreshnessState.MISSING: "missing:no-data",
    FreshnessState.UNAVAILABLE: "provider-unavailable",
    FreshnessState.BLOCKED: "unknown-market:ZZ",
    FreshnessState.NOT_EXPECTED: "not_expected:no-session",
}


def assessment(state, *, data_type="daily_price", market="US", policy_version="1.0"):
    return FreshnessAssessment(
        asset_id="",
        data_type=data_type,
        market=market,
        state=state,
        latest_market_timestamp=None,
        latest_available_at=None,
        latest_fetched_at=None,
        expected_available_at=None,
        staleness_trading_days=None,
        reason_code=_REASONS[state],
        policy_version=policy_version,
    )


def need(asset_id, state, *, priority=5, data_type="daily_price", market="US",
         policy_version="1.0"):
    return RefreshNeed(
        asset_id=asset_id,
        data_type=data_type,
        market=market,
        priority=priority,
        assessment=assessment(state, data_type=data_type, market=market,
                              policy_version=policy_version),
    )


class SurfaceTests(unittest.TestCase):
    def test_module_surface(self):
        for name in ("RefreshNeed", "RefreshPlanItem", "RefreshPlan", "RefreshItem",
                     "RefreshRun", "RefreshRateLimited", "plan_refresh",
                     "execute_refresh", "REFRESH_STATUSES"):
            self.assertTrue(hasattr(coordinator, name), name)

    def test_status_vocabulary(self):
        self.assertEqual(
            REFRESH_STATUSES,
            ("ok", "failed", "timeout", "rate_limited", "skipped"))
        self.assertIn("in-flight", DROPPED_REASONS)
        self.assertIn("budget", DROPPED_REASONS)


class PlanningTests(unittest.TestCase):
    def test_same_provider_call_is_merged_with_sorted_assets(self):
        plan = plan_refresh([
            need("MSFT", FreshnessState.STALE),
            need("AAPL", FreshnessState.STALE),
        ], now=NOW)
        self.assertEqual(len(plan.items), 1)
        item = plan.items[0]
        self.assertEqual(item.key, ("daily_price", "US"))
        self.assertEqual(item.asset_ids, ("AAPL", "MSFT"))
        self.assertEqual(len(item.assessments), 2)
        self.assertEqual(item.assessments[0].asset_id, "")
        self.assertEqual(item.reason_codes, ("stale:missed-update",))

    def test_priority_takes_the_smallest_value(self):
        plan = plan_refresh([
            need("AAPL", FreshnessState.STALE, priority=7),
            need("MSFT", FreshnessState.STALE, priority=2),
        ], now=NOW)
        self.assertEqual(plan.items[0].priority, 2)

    def test_fresh_not_expected_and_blocked_are_dropped(self):
        plan = plan_refresh([
            need("AAPL", FreshnessState.FRESH),
            need("MSFT", FreshnessState.NOT_EXPECTED),
            need("XYZ", FreshnessState.BLOCKED, market="ZZ"),
        ], now=NOW)
        self.assertEqual(plan.items, ())
        self.assertEqual(
            dict(plan.dropped),
            {"AAPL": "fresh", "MSFT": "not-expected", "XYZ": "blocked"})

    def test_stale_is_dropped_when_policy_does_not_refresh_on_stale(self):
        plan = plan_refresh([
            need("000369", FreshnessState.STALE, data_type="holdings"),
        ], now=NOW)
        self.assertEqual(plan.items, ())
        self.assertEqual(plan.dropped, (("000369", "not-required"),))

    def test_missing_is_always_refreshed(self):
        plan = plan_refresh([
            need("000369", FreshnessState.MISSING, data_type="holdings"),
        ], now=NOW)
        self.assertEqual(len(plan.items), 1)
        self.assertEqual(plan.items[0].asset_ids, ("000369",))

    def test_in_flight_keys_are_dropped(self):
        plan = plan_refresh(
            [need("AAPL", FreshnessState.STALE)],
            now=NOW,
            in_flight=frozenset({("daily_price", "US")}))
        self.assertEqual(plan.items, ())
        self.assertEqual(plan.dropped, (("AAPL", "in-flight"),))

    def test_budget_drops_whole_later_groups(self):
        plan = plan_refresh([
            need("AAPL", FreshnessState.STALE, priority=0),
            need("0700", FreshnessState.STALE, priority=1, market="HK"),
            need("7203", FreshnessState.STALE, priority=2, market="JP"),
        ], now=NOW, max_per_cycle=2)
        self.assertEqual([item.market for item in plan.items], ["US", "HK"])
        self.assertEqual(plan.dropped, (("7203", "budget"),))

    def test_items_are_sorted_by_priority_then_key(self):
        plan = plan_refresh([
            need("7203", FreshnessState.STALE, priority=9, market="JP"),
            need("0700", FreshnessState.STALE, priority=1, market="HK"),
            need("AAPL", FreshnessState.STALE, priority=1),
        ], now=NOW)
        self.assertEqual(
            [item.key for item in plan.items],
            [("daily_price", "HK"), ("daily_price", "US"), ("daily_price", "JP")])
        self.assertEqual([item.priority for item in plan.items], [1, 1, 9])

    def test_mixed_policy_versions_are_reported(self):
        plan = plan_refresh([
            need("AAPL", FreshnessState.STALE, policy_version="1.0"),
            need("0700", FreshnessState.STALE, market="HK", policy_version="2.0"),
        ], now=NOW)
        self.assertEqual(plan.policy_version, "mixed")

    def test_single_and_empty_policy_versions(self):
        single = plan_refresh([need("AAPL", FreshnessState.STALE)], now=NOW)
        self.assertEqual(single.policy_version, "1.0")
        empty = plan_refresh([], now=NOW)
        self.assertEqual(empty.policy_version, "1.0")
        self.assertEqual(empty.items, ())

    def test_planning_arguments_are_validated(self):
        with self.assertRaises(ValueError):
            plan_refresh([], now=datetime(2026, 11, 25, 23, 0))
        with self.assertRaises(ValueError):
            plan_refresh([], now=NOW, max_per_cycle=0)

    def test_created_at_and_dict_are_json_safe(self):
        plan = plan_refresh([need("AAPL", FreshnessState.STALE)], now=NOW)
        self.assertEqual(plan.created_at, NOW)
        payload = plan.to_dict()
        self.assertEqual(payload["created_at"], NOW.isoformat())
        self.assertEqual(payload["items"][0]["key"], ["daily_price", "US"])
        self.assertEqual(payload["dropped"], [])


class ExecutionTests(unittest.TestCase):
    def _plan(self):
        return plan_refresh([
            need("AAPL", FreshnessState.STALE),
            need("MSFT", FreshnessState.STALE),
        ], now=NOW)

    def test_success_keeps_the_original_assessment(self):
        plan = self._plan()
        calls = []

        def fetch(asset_id, data_type, market):
            calls.append((asset_id, data_type, market))

        run = execute_refresh(plan, fetch, now=NOW, sleep=lambda _s: None,
                              clock=lambda: 0.0)
        self.assertEqual([item.status for item in run.items], ["ok", "ok"])
        self.assertEqual([item.attempts for item in run.items], [1, 1])
        self.assertEqual(calls, [("AAPL", "daily_price", "US"),
                                 ("MSFT", "daily_price", "US")])
        # A successful fetch must not rewrite the assessment.
        for item, original in zip(run.items, plan.items[0].assessments):
            self.assertIs(item.assessment, original)
            self.assertEqual(item.assessment.state, FreshnessState.STALE)

    def test_failures_retry_with_backoff_then_give_up(self):
        slept = []
        attempts = {"count": 0}

        def fetch(asset_id, data_type, market):
            attempts["count"] += 1
            raise RuntimeError("boom")

        run = execute_refresh(
            self._plan(), fetch, now=NOW, max_attempts=3,
            backoff_seconds=(0.5, 1.0), sleep=slept.append, clock=lambda: 0.0)
        first = run.items[0]
        self.assertEqual(first.status, "failed")
        self.assertEqual(first.attempts, 3)
        self.assertEqual(attempts["count"], 6)
        self.assertEqual(slept[:2], [0.5, 1.0])
        self.assertIn("RuntimeError: boom", first.error)

    def test_rate_limited_is_not_retried(self):
        def fetch(asset_id, data_type, market):
            raise RefreshRateLimited("429")

        run = execute_refresh(self._plan(), fetch, now=NOW, sleep=lambda _s: None,
                              clock=lambda: 0.0)
        self.assertEqual([item.status for item in run.items],
                         ["rate_limited", "rate_limited"])
        self.assertEqual([item.attempts for item in run.items], [1, 1])
        self.assertIn("429", run.items[0].error)

    def test_timeout_is_reported_without_calling_the_fetcher(self):
        plan = plan_refresh([need("AAPL", FreshnessState.STALE)], now=NOW)
        moments = iter([0.0, 5.0])
        called = []

        def fetch(asset_id, data_type, market):
            called.append(asset_id)

        run = execute_refresh(plan, fetch, now=NOW, timeout_seconds=1.0,
                              sleep=lambda _s: None, clock=lambda: next(moments))
        self.assertEqual(run.items[0].status, "timeout")
        self.assertEqual(called, [])

    def test_an_overrunning_success_is_reported_as_timeout(self):
        plan = plan_refresh([need("AAPL", FreshnessState.STALE)], now=NOW)
        ticks = {"t": 0.0}
        called = []

        def fetch(asset_id, data_type, market):
            called.append(asset_id)
            ticks["t"] = 5.0  # the provider call itself overruns the budget

        run = execute_refresh(plan, fetch, now=NOW, timeout_seconds=1.0,
                              sleep=lambda _s: None, clock=lambda: ticks["t"])
        item = run.items[0]
        self.assertEqual(called, ["AAPL"])
        self.assertEqual(item.status, "timeout")
        self.assertEqual(item.attempts, 1)
        self.assertIn("timeout", item.error)

    def test_run_counts_and_serialisation(self):
        run = execute_refresh(self._plan(),
                              lambda *_: None, now=NOW, sleep=lambda _s: None,
                              clock=lambda: 0.0)
        self.assertEqual(run.counts()["ok"], 2)
        self.assertEqual(run.counts()["failed"], 0)
        payload = run.to_dict()
        self.assertEqual(payload["started_at"], NOW.isoformat())
        self.assertEqual(payload["counts"]["ok"], 2)
        self.assertEqual(payload["items"][0]["status"], "ok")

    def test_execute_arguments_are_validated(self):
        with self.assertRaises(ValueError):
            execute_refresh(self._plan(), lambda *_: None, timeout_seconds=0)
        with self.assertRaises(ValueError):
            execute_refresh(self._plan(), lambda *_: None, max_attempts=0)
        with self.assertRaises(ValueError):
            execute_refresh(self._plan(), lambda *_: None,
                            now=datetime(2026, 11, 25, 23, 0))

    def test_refresh_item_rejects_unknown_status(self):
        with self.assertRaises(ValueError):
            RefreshItem("AAPL", "daily_price", "US", "nope", 1)

    def test_run_and_plan_are_frozen(self):
        run = execute_refresh(self._plan(), lambda *_: None, now=NOW,
                              sleep=lambda _s: None, clock=lambda: 0.0)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            run.items = ()


class PurityTests(unittest.TestCase):
    def test_coordinator_does_not_touch_storage_or_config(self):
        from pathlib import Path

        source = Path(coordinator.__file__).read_text(encoding="utf-8")
        for token in ("sqlite3", "fa.data.database", "from fa.config",
                      "import fa.config", "open(", ".commit(", "INSERT ",
                      "UPDATE ", "DELETE ", "save_prices"):
            self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
