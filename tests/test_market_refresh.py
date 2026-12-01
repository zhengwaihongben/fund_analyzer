"""H3 refresh execution: one pipeline call per group, prices before FX."""

from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from fa.data import market_refresh, refresh_gate

NOW = dt.datetime(2026, 12, 1, 2, 0, tzinfo=dt.timezone.utc)
SESSION = dt.date(2026, 11, 30)


class FakeOutcome:
    def __init__(self, *, downloads=1, inserted=1, updated=0, revisions=0, skipped=None):
        self.downloads = downloads
        self.inserted = inserted
        self.updated = updated
        self.revisions = revisions
        self.skipped = dict(skipped or {})
        self.warnings = []


def trigger(asset_id: str, *, market: str = "US", data_type: str = "daily_price", session=SESSION):
    return refresh_gate.RefreshTrigger(
        asset_id=asset_id,
        data_type=data_type,
        market=market,
        action="refresh",
        state="stale",
        reason_code="stale:missed-update",
        target_session=session,
    )


def groups(*triggers):
    return refresh_gate.group(triggers)


class RefreshPricesTests(unittest.TestCase):
    def test_refresh_prices_calls_pipeline_once_per_group(self):
        price_groups = groups(trigger("AAA"), trigger("BBB"), trigger("0700.HK", market="HK"))
        calls = []

        def fake_update(request, repository, *, provider=None, now=None):
            calls.append((request, repository, provider, now))
            return FakeOutcome()

        repo = object()
        with mock.patch.object(market_refresh.price_pipeline, "update_prices", fake_update):
            outcome = market_refresh.refresh_prices(price_groups, repo, provider="fake", now=NOW)

        self.assertEqual(len(calls), 2)
        self.assertEqual(len(outcome.groups), 2)
        self.assertEqual(outcome.requested, ("0700.HK", "AAA", "BBB"))
        us_request = next(call for call in calls if "AAA" in call[0].tickers)
        self.assertEqual(list(us_request[0].tickers), ["AAA", "BBB"])
        self.assertEqual(us_request[0].start, SESSION - dt.timedelta(days=10))
        self.assertEqual(us_request[0].end, SESSION)
        self.assertEqual(us_request[1], repo)
        self.assertEqual(us_request[2], "fake")
        self.assertEqual(us_request[3], NOW)

    def test_refresh_prices_reports_downloads(self):
        with mock.patch.object(
                market_refresh.price_pipeline, "update_prices",
                lambda *a, **k: FakeOutcome(downloads=2, inserted=3, updated=1, revisions=1)):
            outcome = market_refresh.refresh_prices(groups(trigger("AAA")), object(), now=NOW)
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.downloads, 2)
        self.assertEqual(outcome.groups[0].inserted, 3)
        self.assertEqual(outcome.groups[0].updated, 1)
        self.assertEqual(outcome.refreshed, ("AAA",))

    def test_all_skipped_assets_are_not_a_success(self):
        """H3-F1: a pipeline that skipped every asset did not refresh anything."""
        skipped = {"AAA": "provider-error: rate limited"}
        with mock.patch.object(
                market_refresh.price_pipeline, "update_prices",
                lambda *a, **k: FakeOutcome(downloads=1, inserted=0, skipped=skipped)):
            outcome = market_refresh.refresh_prices(groups(trigger("AAA")), object(), now=NOW)

        group = outcome.groups[0]
        self.assertFalse(group.ok)
        self.assertEqual(group.status, "skipped")
        self.assertIn("provider-error", group.reason)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.downloads, 0)
        self.assertEqual(outcome.refreshed, ())

    def test_partial_skip_keeps_the_group_ok(self):
        skipped = {"BBB": "provider-error: rate limited"}
        with mock.patch.object(
                market_refresh.price_pipeline, "update_prices",
                lambda *a, **k: FakeOutcome(downloads=2, inserted=1, skipped=skipped)):
            outcome = market_refresh.refresh_prices(
                groups(trigger("AAA"), trigger("BBB")), object(), now=NOW)

        group = outcome.groups[0]
        self.assertTrue(group.ok)
        self.assertEqual(group.status, "ok")
        self.assertEqual(group.reason, "")
        self.assertEqual(outcome.downloads, 1)
        self.assertEqual(outcome.refreshed, ("AAA",))
        self.assertFalse(outcome.failed)

    def test_refresh_prices_swallows_provider_errors(self):
        def boom(*args, **kwargs):
            raise RuntimeError("no network")

        with mock.patch.object(market_refresh.price_pipeline, "update_prices", boom):
            outcome = market_refresh.refresh_prices(groups(trigger("AAA"), trigger("BBB")), object(), now=NOW)

        self.assertFalse(outcome.ok)
        self.assertEqual(len(outcome.failed), 1)
        self.assertIn("RuntimeError: no network", outcome.groups[0].error)
        self.assertEqual(set(outcome.groups[0].skipped), {"AAA", "BBB"})
        self.assertEqual(outcome.refreshed, ())


class RefreshOrderTests(unittest.TestCase):
    def test_refresh_runs_prices_before_fx(self):
        order = []

        def price_update(request, repository, *, provider=None, now=None):
            order.append(("price", list(request.tickers)))
            return FakeOutcome()

        def fx_update(request, repository, *, provider=None, now=None):
            order.append(("fx", list(request.currencies)))
            return FakeOutcome()

        triggers = [trigger("AAA"), trigger("USD", data_type="fx_rate", market="US")]
        with mock.patch.object(market_refresh.price_pipeline, "update_prices", price_update), \
                mock.patch.object(market_refresh.fx_pipeline, "update_fx", fx_update):
            outcome = market_refresh.refresh_market_data(triggers, object(), now=NOW)

        self.assertEqual(order, [("price", ["AAA"]), ("fx", ["USD"])])
        self.assertEqual(outcome.downloads, 2)
        self.assertEqual({group.data_type for group in outcome.groups}, {"daily_price", "fx_rate"})

    def test_refresh_fx_skips_when_no_fx_groups(self):
        calls = []

        def fx_update(*args, **kwargs):
            calls.append(args)
            return FakeOutcome()

        with mock.patch.object(market_refresh.price_pipeline, "update_prices",
                               lambda *a, **k: FakeOutcome()), \
                mock.patch.object(market_refresh.fx_pipeline, "update_fx", fx_update):
            outcome = market_refresh.refresh_market_data([trigger("AAA")], object(), now=NOW)

        self.assertEqual(calls, [])
        self.assertEqual([group.data_type for group in outcome.groups], ["daily_price"])


class OutcomeTests(unittest.TestCase):
    def test_refresh_outcome_for_data_type(self):
        triggers = [trigger("AAA"), trigger("USD", data_type="fx_rate", market="US")]
        with mock.patch.object(market_refresh.price_pipeline, "update_prices",
                               lambda *a, **k: FakeOutcome()), \
                mock.patch.object(market_refresh.fx_pipeline, "update_fx",
                                  lambda *a, **k: FakeOutcome()):
            outcome = market_refresh.refresh_market_data(triggers, object(), now=NOW)

        prices = outcome.for_data_type("daily_price")
        self.assertEqual(len(prices.groups), 1)
        self.assertEqual(prices.requested, ("AAA",))
        self.assertEqual(outcome.for_data_type("fx_rate").requested, ("USD",))
        self.assertEqual(outcome.for_data_type("holdings").groups, ())
        payload = outcome.to_dict()
        self.assertEqual(set(payload), {
            "attempted", "downloads", "ok", "status", "reason", "refreshed", "failed", "groups"})
        self.assertEqual(payload["attempted"], ["AAA", "USD"])

    def test_all_skipped_fx_currencies_are_not_a_success(self):
        skipped = {"USD": "provider-error: no network"}
        with mock.patch.object(
                market_refresh.fx_pipeline, "update_fx",
                lambda *a, **k: FakeOutcome(downloads=1, skipped=skipped)):
            outcome = market_refresh.refresh_fx(
                groups(trigger("USD", data_type="fx_rate", market="US")), object(), now=NOW)

        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.downloads, 0)
        self.assertEqual(outcome.groups[0].status, "skipped")
        self.assertIn("provider-error", outcome.groups[0].reason)

    def test_refresh_marks_revisions(self):
        with mock.patch.object(market_refresh.price_pipeline, "update_prices",
                               lambda *a, **k: FakeOutcome(revisions=3, inserted=0)):
            outcome = market_refresh.refresh_prices(groups(trigger("AAA")), object(), now=NOW)
        self.assertEqual(outcome.groups[0].revisions, 3)
        self.assertEqual(outcome.groups[0].to_dict()["revisions"], 3)
        self.assertEqual(outcome.groups[0].to_dict()["target_session"], "2026-11-30")


class SkipReasonTests(unittest.TestCase):
    def test_a_provider_outage_outranks_a_stale_session(self):
        skipped = {"AAA": "stale-session", "BBB": "provider-error: no network"}
        self.assertEqual(
            market_refresh._skip_reason(skipped), "provider-error: no network"
        )

    def test_a_stale_session_outranks_a_benign_skip(self):
        skipped = {"AAA": "base-currency", "BBB": "stale-session"}
        self.assertEqual(market_refresh._skip_reason(skipped), "stale-session")

    def test_same_rank_falls_back_to_alphabetical(self):
        skipped = {"AAA": "provider-error: zebra", "BBB": "provider-error: alpha"}
        self.assertEqual(
            market_refresh._skip_reason(skipped), "provider-error: alpha"
        )

    def test_unknown_codes_rank_last_and_the_group_reason_uses_it(self):
        self.assertEqual(
            market_refresh.SKIP_REASON_PRIORITY[0], "provider-error"
        )
        self.assertEqual(
            market_refresh._skip_reason({"AAA": "zzz-custom: x", "BBB": "no-bars"}),
            "no-bars",
        )
        with mock.patch.object(
            market_refresh.price_pipeline,
            "update_prices",
            lambda *a, **k: FakeOutcome(
                downloads=0,
                inserted=0,
                skipped={"AAA": "stale-session", "BBB": "provider-error: no network"},
            ),
        ):
            outcome = market_refresh.refresh_prices(
                groups(trigger("AAA"), trigger("BBB")), object(), now=NOW
            )
        self.assertEqual(
            outcome.groups[0].reason, "provider-error: no network"
        )
        self.assertFalse(outcome.groups[0].ok)

    def test_an_empty_skip_map_still_has_a_reason(self):
        self.assertEqual(market_refresh._skip_reason({}), "all-assets-skipped")


if __name__ == "__main__":
    unittest.main()
