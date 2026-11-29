# -*- coding: utf-8 -*-
"""Monitor-M5 snapshot contract tests (M5-01, M5-03)."""
from __future__ import annotations

import datetime as dt
import unittest

from fa.analysis.monitor_snapshot import (
    COVERAGE_BUCKETS,
    HOLDING_FIELDS,
    SNAPSHOT_CONTRACT_VERSION,
    SnapshotContractError,
    canonical_json,
    coverage_bucket,
    digest_of,
    holdings_digest,
    monitor_snapshot_id,
    record_is_valid,
    snapshot_from_payload,
    verify_snapshot,
)

UTC = dt.timezone.utc
SNAP_AT = "2026-11-27T21:30:00+00:00"
SESSION_DATE = "2026-11-27"
FUND = "000369"


def holding(ticker="NVDA", weight=60.0, bucket="covered", **over):
    data = {
        "ticker": ticker,
        "name": "{} Corp".format(ticker),
        "weight": weight,
        "market": "US",
        "currency": "USD",
        "asset_type": "stock",
        "status_code": "fresh",
        "bucket": bucket,
        "bucket_reason": "",
        "status": "盤後報價",
        "quality_status": "fresh",
        "quote_session": "POST_MARKET",
        "quote_time": dt.datetime(2026, 11, 27, 21, 29, tzinfo=UTC),
        "quote_age_seconds": 60,
        "reference_date": dt.date(2026, 11, 27),
        "reference_price": 100.0,
        "reference_type": "official_nav",
        "regular_price": 100.0,
        "post_price": 101.0,
        "change_pct": 1.0,
        "local_change": 1.0,
        "fx_change": 0.0,
        "cny_change": 1.0,
        "nav_contribution": 0.6,
        "fx_status": "ok",
        "fx_quote_type": "spot",
        "fx_reference_rate": 7.1,
        "fx_latest_rate": 7.1,
        "provider": "yfinance",
        "provider_symbol": ticker,
        "quote_type": "regular",
        "mapping_source": "alias",
        "mapping_reason": "",
    }
    data.update(over)
    return data


def stale_holding():
    return holding(ticker="TSM", weight=25.0, bucket="stale", status_code="stale",
                   quote_time=dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC),
                   quote_age_seconds=9000, post_price=None,
                   nav_contribution=0.15)


def unmapped_holding():
    return holding(ticker="600519", weight=15.0, bucket="unsupported",
                   status_code="missing", market="CN", currency="CNY",
                   quote_time=None, quote_age_seconds=None, post_price=None,
                   nav_contribution=None, reference_price=None,
                   fx_status="missing", fx_reference_rate=None,
                   fx_latest_rate=None)


def payload(**over):
    data = {
        "status": "ok",
        "fund_code": FUND,
        "as_of": SNAP_AT,
        "session": {
            "market": "US",
            "session_state": "POST_MARKET",
            "session_date": SESSION_DATE,
            "is_holiday": False,
            "is_early_close": False,
        },
        "snapshot": {
            "time_range": [SNAP_AT, SNAP_AT],
            "fetched_at": SNAP_AT,
            "quote_count": 2,
        },
        "provider": {
            "provider": "yfinance",
            "ok": True,
            "error": None,
            "error_kind": "",
            "quote_count": 2,
        },
        "fx_provider": {
            "provider": "yahoo",
            "ok": True,
            "fetched_at": SNAP_AT,
            "series": {"USD": 2},
            "missing": [],
        },
        "messages": ["覆蓋率 60.0%：僅部分持倉有盤後報價", "跨市場時區限制"],
        "overall_quality": "fresh",
        "estimate_return": 1.0,
        "covered_average_return": 1.0,
        "known_nav_contribution": 0.6,
        "covered_weighted_return": 0.6,
        "coverage_ratio": 0.6,
        "covered_weight": 0.6,
        "local_contribution": 0.55,
        "fx_contribution": 0.05,
        "interaction_contribution": 0.0,
        "uncovered_weight": 0.4,
        "total_weight": 1.0,
        "disclosed_weight": 1.0,
        "nq_futures_return": -0.2,
        "weights": {
            "covered": 0.6,
            "stale": 0.25,
            "missing": 0.0,
            "unsupported": 0.15,
            "undisclosed": 0.0,
        },
        "stale_weight": 0.25,
        "missing_weight": 0.0,
        "unsupported_weight": 0.15,
        "undisclosed_weight": 0.0,
        "holdings": [holding(), stale_holding(), unmapped_holding()],
        "contribution_version": "M3",
        "coverage_basis": "fund_total_weight",
        "holdings_scope": "top10",
        "scope_source": "inferred-count",
        "quarter": "2026Q3",
        "holding_date": "2026-09-30",
        "disclosure_date": "2026-10-28",
        "disclosure_date_type": "observed",
    }
    data.update(over)
    return data


class ContractConstantsTest(unittest.TestCase):
    def test_contract_version_and_bucket_vocabulary(self):
        self.assertEqual(SNAPSHOT_CONTRACT_VERSION, "M5")
        self.assertEqual(tuple(COVERAGE_BUCKETS), ("none", "low", "mid", "high"))
        self.assertEqual(len(HOLDING_FIELDS), 36)
        self.assertEqual(len(set(HOLDING_FIELDS)), 36)

    def test_coverage_bucket_edges(self):
        self.assertEqual(coverage_bucket(None), "none")
        self.assertEqual(coverage_bucket(0), "none")
        self.assertEqual(coverage_bucket(-0.2), "none")
        self.assertEqual(coverage_bucket(0.0001), "low")
        self.assertEqual(coverage_bucket(0.2999), "low")
        self.assertEqual(coverage_bucket(0.3), "mid")
        self.assertEqual(coverage_bucket(0.5999), "mid")
        self.assertEqual(coverage_bucket(0.6), "high")
        self.assertEqual(coverage_bucket(1.0), "high")

    def test_canonical_json_is_order_independent(self):
        self.assertEqual(canonical_json({"b": 1, "a": [2, 3]}),
                         '{"a":[2,3],"b":1}')
        self.assertEqual(canonical_json({"a": 1}), canonical_json({"a": 1}))
        self.assertIn("2026-11-27", canonical_json(dt.date(2026, 11, 27)))


class SnapshotIdentityTest(unittest.TestCase):
    def test_snapshot_id_format(self):
        snapshot_id = monitor_snapshot_id(FUND, SNAP_AT, "POST_MARKET")
        self.assertEqual(snapshot_id,
                         "mon-000369-20261127T213000Z-POST_MARKET")
        self.assertRegex(snapshot_id,
                         r"^mon-000369-\d{8}T\d{6}Z-POST_MARKET$")

    def test_snapshot_id_is_deterministic_and_state_sensitive(self):
        first = monitor_snapshot_id(FUND, SNAP_AT, "POST_MARKET")
        self.assertEqual(first, monitor_snapshot_id(FUND, SNAP_AT, "POST_MARKET"))
        self.assertNotEqual(first, monitor_snapshot_id(FUND, SNAP_AT, "PRE_MARKET"))
        self.assertNotEqual(
            first, monitor_snapshot_id(FUND, "2026-11-27T21:31:00+00:00",
                                       "POST_MARKET"))

    def test_snapshot_id_requires_fund_and_state(self):
        with self.assertRaises(SnapshotContractError):
            monitor_snapshot_id("", SNAP_AT, "POST_MARKET")
        with self.assertRaises(SnapshotContractError):
            monitor_snapshot_id(FUND, SNAP_AT, "")


class SnapshotFromPayloadTest(unittest.TestCase):
    def test_core_fields(self):
        record = snapshot_from_payload(payload())
        self.assertEqual(record["contract_version"], "M5")
        self.assertEqual(record["model_version"], "M3")
        self.assertEqual(record["contribution_version"], "M3")
        self.assertEqual(record["coverage_basis"], "fund_total_weight")
        self.assertEqual(record["fund_code"], FUND)
        self.assertEqual(record["market_state"], "POST_MARKET")
        self.assertEqual(record["session_date"], SESSION_DATE)
        self.assertEqual(record["snapshot_at"], SNAP_AT)
        self.assertEqual(record["fetched_at"], SNAP_AT)
        self.assertAlmostEqual(record["coverage_ratio"], 0.6)
        self.assertAlmostEqual(record["known_nav_contribution"], 0.6)
        self.assertAlmostEqual(record["covered_average_return"], 1.0)
        self.assertEqual(len(record["holdings"]), 3)
        self.assertIsInstance(record["warnings"], list)
        self.assertEqual(record["warnings"], payload()["messages"])
        self.assertTrue(record["is_valid"])

    def test_quality_summary_keeps_versions_and_bucket(self):
        record = snapshot_from_payload(payload())
        summary = record["quality_summary"]
        for key in ("provider_ok", "provider_status", "overall_quality",
                    "quote_count", "covered_weight", "stale_weight",
                    "missing_weight", "unsupported_weight", "undisclosed_weight",
                    "coverage_ratio", "coverage_bucket", "holdings_count",
                    "warnings_count"):
            self.assertIn(key, summary)
        total = sum(summary[name] for name in (
            "covered_weight", "stale_weight", "missing_weight",
            "unsupported_weight", "undisclosed_weight"))
        self.assertAlmostEqual(total, 1.0, places=6)
        self.assertEqual(summary["coverage_bucket"], "high")
        self.assertEqual(summary["holdings_count"], 3)
        self.assertEqual(summary["warnings_count"], 2)
        self.assertEqual(record["coverage_bucket"], "high")

    def test_holdings_are_json_representable(self):
        record = snapshot_from_payload(payload())
        nvda = record["holdings"][0]
        self.assertEqual(nvda["ticker"], "NVDA")
        self.assertIsInstance(nvda["weight"], float)
        self.assertEqual(nvda["quote_time"], "2026-11-27T21:29:00+00:00")
        self.assertEqual(nvda["reference_date"], "2026-11-27")
        self.assertAlmostEqual(nvda["fx_rate"], 7.1)
        self.assertEqual(nvda["fx_quote_time"], SNAP_AT)
        self.assertEqual(nvda["fx_quote_time_source"], "fx_provider.fetched_at")
        for row in record["holdings"]:
            for key in HOLDING_FIELDS:
                self.assertIn(key, row)
                self.assertIsInstance(
                    row[key], (str, int, float, bool, type(None)),
                    "{}.{} is not JSON-safe".format(row.get("ticker"), key))

    def test_fx_quote_time_comes_from_fx_provider(self):
        record = snapshot_from_payload(payload(fx_provider={
            "provider": "yahoo", "ok": True,
            "fetched_at": "2026-11-27T21:00:00+00:00"}))
        self.assertEqual(record["holdings"][0]["fx_quote_time"],
                         "2026-11-27T21:00:00+00:00")

    def test_holdings_snapshot_id_is_derived_from_quarter(self):
        from fa.data.database.repository import snapshot_id_for

        record = snapshot_from_payload(payload())
        self.assertEqual(record["holdings_snapshot_id"],
                         snapshot_id_for(FUND, "2026Q3"))
        self.assertEqual(record["holdings_id_status"], "derived")

    def test_unknown_quarter_yields_unknown_holdings_id(self):
        record = snapshot_from_payload(payload(quarter=None))
        self.assertIsNone(record["holdings_snapshot_id"])
        self.assertEqual(record["holdings_id_status"], "unknown")

    def test_nq_futures_are_reference_only(self):
        bullish = snapshot_from_payload(payload(nq_futures_return=1.5))
        bearish = snapshot_from_payload(payload(nq_futures_return=-3.0))
        self.assertAlmostEqual(bullish["known_nav_contribution"],
                               bearish["known_nav_contribution"])
        self.assertAlmostEqual(bullish["covered_average_return"],
                               bearish["covered_average_return"])
        self.assertTrue(bullish["nq_reference_only"])
        self.assertAlmostEqual(bullish["nq_futures_return"], 1.5)

    def test_snapshot_at_falls_back_to_fetched_at(self):
        record = snapshot_from_payload(payload(as_of=None))
        self.assertEqual(record["snapshot_at"], SNAP_AT)

    def test_missing_instant_is_rejected(self):
        broken = payload(as_of=None, snapshot={
            "time_range": [None, None], "fetched_at": None, "quote_count": 0})
        with self.assertRaises(SnapshotContractError) as caught:
            snapshot_from_payload(broken)
        self.assertIn("snapshot_at", str(caught.exception))

    def test_explicit_snapshot_at_argument_wins(self):
        record = snapshot_from_payload(
            payload(), snapshot_at="2026-11-27T21:45:00+00:00")
        self.assertEqual(record["snapshot_at"], "2026-11-27T21:45:00+00:00")


class DigestAndVerifyTest(unittest.TestCase):
    def test_payload_digest_ignores_created_at(self):
        record = snapshot_from_payload(payload())
        self.assertEqual(record["payload_digest"], digest_of(record))
        rewritten = dict(record)
        rewritten["created_at"] = "2026-11-28T00:00:00+00:00"
        self.assertEqual(digest_of(rewritten), record["payload_digest"])

    def test_holdings_digest_is_order_independent(self):
        record = snapshot_from_payload(payload())
        reversed_rows = list(reversed(record["holdings"]))
        self.assertEqual(record["holdings_digest"],
                         holdings_digest(reversed_rows, fund_code=FUND,
                                         quarter="2026Q3"))

    def test_covered_weight_matches_covered_rows(self):
        record = snapshot_from_payload(payload())
        covered = sum(row["weight"] for row in record["holdings"]
                      if row["bucket"] == "covered") / 100.0
        self.assertAlmostEqual(record["covered_weight"], covered)
        self.assertAlmostEqual(covered, 0.6)

    def test_verify_snapshot_accepts_clean_record(self):
        record = snapshot_from_payload(payload())
        ok, reason = verify_snapshot(record)
        self.assertTrue(ok, reason)
        self.assertEqual(reason, "ok")

    def test_verify_snapshot_detects_tampering(self):
        record = snapshot_from_payload(payload())
        tampered = dict(record)
        rows = [dict(row) for row in record["holdings"]]
        rows[0]["weight"] = 99.0
        tampered["holdings"] = rows
        ok, reason = verify_snapshot(tampered)
        self.assertFalse(ok)
        self.assertIn("payload_digest", reason)

    def test_verify_snapshot_rejects_wrong_contract_version(self):
        record = dict(snapshot_from_payload(payload()))
        record["contract_version"] = "M4"
        ok, reason = verify_snapshot(record)
        self.assertFalse(ok)
        self.assertIn("contract_version", reason)

    def test_record_is_valid_follows_provider_status(self):
        good = snapshot_from_payload(payload())
        self.assertTrue(record_is_valid(good))
        failed = snapshot_from_payload(payload(provider={
            "provider": "yfinance", "ok": False, "error": "timeout",
            "error_kind": "timeout"}))
        self.assertFalse(record_is_valid(failed))
        self.assertEqual(failed["provider_status"], "timeout")
        errored = snapshot_from_payload(payload(status="error"))
        self.assertEqual(errored["provider_status"], "error")
        self.assertFalse(record_is_valid(errored))

    def test_empty_coverage_without_contribution_is_invalid(self):
        record = snapshot_from_payload(payload(
            coverage_ratio=0.0, covered_weight=0.0,
            known_nav_contribution=None, covered_average_return=None,
            holdings=[]))
        self.assertEqual(record["coverage_bucket"], "none")
        self.assertFalse(record["is_valid"])


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
