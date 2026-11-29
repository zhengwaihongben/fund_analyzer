# -*- coding: utf-8 -*-
"""Monitor-M5 snapshot store tests (M5-02, M5-04, M5-08).

The store is a standalone cache database under ``data/cache``; these tests
never touch the product database.
"""
from __future__ import annotations

import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fa.analysis.monitor_snapshot import (
    digest_of,
    monitor_snapshot_id,
    snapshot_from_payload,
)
from fa.data.database.connection import DEFAULT_DB_PATH
from fa.data.quote_repository import (
    MONITOR_SCHEMA_VERSION,
    SaveResult,
    SnapshotStoreError,
    database_path,
    last_valid_snapshot,
    load_snapshot,
    query_snapshots,
    save_snapshot,
    snapshot_count,
)

UTC = dt.timezone.utc
FUND = "000369"
OTHER_FUND = "017436"
SNAP_AT = "2026-11-27T21:30:00+00:00"

REQUIRED_COLUMNS = {
    "snapshot_id", "fund_code", "session_date", "market_state", "snapshot_at",
    "fetched_at", "provider_status", "coverage_ratio", "covered_weight",
    "coverage_bucket", "known_nav_contribution", "covered_average_return",
    "fx_contribution", "holdings_snapshot_id", "holdings_digest", "quarter",
    "holdings_scope", "model_version", "contract_version", "quality_summary",
    "warnings", "payload", "payload_digest", "is_valid", "created_at",
}


def holding(ticker="NVDA", weight=60.0, bucket="covered", contribution=0.6):
    return {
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
        "quote_time": "2026-11-27T21:29:00+00:00",
        "quote_age_seconds": 60,
        "reference_date": "2026-11-27",
        "reference_price": 100.0,
        "reference_type": "official_nav",
        "regular_price": 100.0,
        "post_price": 101.0,
        "change_pct": 1.0,
        "local_change": 1.0,
        "fx_change": 0.0,
        "cny_change": 1.0,
        "nav_contribution": contribution,
        "fx_status": "ok",
        "fx_quote_type": "spot",
        "fx_reference_rate": 7.1,
        "fx_latest_rate": 7.1,
        "fx_quote_time": SNAP_AT,
        "fx_quote_time_source": "fx_provider.fetched_at",
        "provider": "yfinance",
        "provider_symbol": ticker,
        "quote_type": "regular",
        "mapping_source": "alias",
        "mapping_reason": "",
    }


def payload(**over):
    data = {
        "status": "ok",
        "fund_code": FUND,
        "as_of": SNAP_AT,
        "session": {"market": "US", "session_state": "POST_MARKET",
                    "session_date": "2026-11-27", "is_holiday": False,
                    "is_early_close": False},
        "snapshot": {"time_range": [SNAP_AT, SNAP_AT], "fetched_at": SNAP_AT,
                     "quote_count": 2},
        "provider": {"provider": "yfinance", "ok": True, "error": None,
                     "error_kind": "", "quote_count": 2},
        "fx_provider": {"provider": "yahoo", "ok": True, "fetched_at": SNAP_AT},
        "messages": ["覆蓋率 60.0%"],
        "overall_quality": "fresh",
        "covered_average_return": 1.0,
        "known_nav_contribution": 0.6,
        "coverage_ratio": 0.6,
        "covered_weight": 0.6,
        "fx_contribution": 0.05,
        "weights": {"covered": 0.6, "stale": 0.25, "missing": 0.0,
                    "unsupported": 0.15, "undisclosed": 0.0},
        "stale_weight": 0.25,
        "holdings": [holding(), holding("TSM", 25.0, "stale", 0.15),
                     holding("600519", 15.0, "unsupported", None)],
        "contribution_version": "M3",
        "holdings_scope": "top10",
        "quarter": "2026Q3",
    }
    data.update(over)
    return data


def record(**over):
    return snapshot_from_payload(payload(**over))


def failed_record(**over):
    data = {
        "status": "ok",
        "provider": {"provider": "yfinance", "ok": False, "error": "timeout",
                     "error_kind": "timeout"},
        "coverage_ratio": 0.0,
        "covered_weight": 0.0,
        "known_nav_contribution": None,
        "covered_average_return": None,
        "fx_contribution": None,
        "holdings": [holding("TSM", 25.0, "stale", None),
                     holding("600519", 15.0, "unsupported", None)],
    }
    data.update(over)
    return snapshot_from_payload(payload(**data))


class StorePathTest(unittest.TestCase):
    def test_default_store_is_a_cache_database(self):
        self.assertEqual(MONITOR_SCHEMA_VERSION, 1)
        path = database_path()
        self.assertEqual(path.name, "monitor_snapshots.db")
        self.assertEqual(path.parent.name, "cache")
        self.assertNotEqual(path, DEFAULT_DB_PATH)
        self.assertIn("monitor", str(path))

    def test_database_path_honours_explicit_path(self):
        explicit = Path(tempfile.gettempdir()) / "m5_store_probe.db"
        self.assertEqual(database_path(explicit), explicit)


class SchemaTest(unittest.TestCase):
    def test_store_has_schema_version_and_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            self.assertTrue(save_snapshot(record(), store).saved)
            conn = sqlite3.connect(str(store))
            try:
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                self.assertEqual(version, MONITOR_SCHEMA_VERSION)
                tables = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertIn("monitor_snapshots", tables)
                self.assertIn("monitor_snapshot_holdings", tables)
                columns = {row[1] for row in conn.execute(
                    "PRAGMA table_info(monitor_snapshots)")}
                self.assertTrue(REQUIRED_COLUMNS <= columns,
                                REQUIRED_COLUMNS - columns)
            finally:
                conn.close()


class SaveAndLoadTest(unittest.TestCase):
    def test_save_returns_save_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            result = save_snapshot(record(), store)
            self.assertIsInstance(result, SaveResult)
            self.assertTrue(result.saved)
            self.assertFalse(result.updated)
            self.assertTrue(result.is_valid)
            self.assertEqual(result.snapshot_id,
                             monitor_snapshot_id(FUND, SNAP_AT, "POST_MARKET"))
            self.assertEqual(result.reason, "")
            self.assertEqual(result.to_dict()["saved"], True)

    def test_roundtrip_keeps_digest_holdings_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            rec = record()
            save_snapshot(rec, store)
            loaded = load_snapshot(rec["snapshot_id"], store)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["payload_digest"], digest_of(rec))
            self.assertEqual(len(loaded["holdings"]), 3)
            self.assertEqual(loaded["holdings"][0]["ticker"], "NVDA")
            self.assertAlmostEqual(loaded["covered_weight"], 0.6)
            self.assertAlmostEqual(loaded["known_nav_contribution"], 0.6)
            self.assertAlmostEqual(loaded["stale_weight"], 0.25)
            self.assertEqual(loaded["warnings"], ["覆蓋率 60.0%"])

    def test_resave_updates_single_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            rec = record()
            first = save_snapshot(rec, store)
            self.assertFalse(first.updated)
            rewritten = dict(rec)
            rewritten["provider_status"] = "degraded"
            rewritten["payload_digest"] = digest_of(rewritten)
            second = save_snapshot(rewritten, store)
            self.assertTrue(second.saved)
            self.assertTrue(second.updated)
            self.assertEqual(snapshot_count(store), 1)
            loaded = load_snapshot(rec["snapshot_id"], store)
            self.assertEqual(loaded["provider_status"], "degraded")

    def test_invalid_snapshot_is_stored_but_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            result = save_snapshot(failed_record(), store)
            self.assertTrue(result.saved)
            self.assertFalse(result.is_valid)
            self.assertEqual(snapshot_count(store), 1)
            self.assertEqual(query_snapshots(store, valid_only=True), [])
            self.assertEqual(len(query_snapshots(store)), 1)
            self.assertEqual(query_snapshots(store)[0]["provider_status"],
                             "timeout")
            self.assertIsNone(last_valid_snapshot(FUND, store))

    def test_invalid_snapshot_cannot_clobber_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            good = record()
            self.assertTrue(save_snapshot(good, store).saved)
            clobber = dict(good)
            clobber["coverage_ratio"] = 0.0
            clobber["covered_weight"] = 0.0
            clobber["known_nav_contribution"] = None
            clobber["holdings"] = []
            clobber["provider_status"] = "error"
            clobber["is_valid"] = True  # stale flag from the caller
            clobber["payload_digest"] = digest_of(clobber)
            result = save_snapshot(clobber, store)
            self.assertFalse(result.saved)
            self.assertIn("clobber", result.reason)
            self.assertEqual(snapshot_count(store), 1)
            stored = last_valid_snapshot(FUND, store)
            self.assertAlmostEqual(stored["coverage_ratio"], 0.6)


class QueryTest(unittest.TestCase):
    def _seed(self, store):
        save_snapshot(record(as_of=SNAP_AT), store)
        save_snapshot(record(
            as_of="2026-11-27T13:00:00+00:00",
            session={"market": "US", "session_state": "PRE_MARKET",
                     "session_date": "2026-11-27", "is_holiday": False,
                     "is_early_close": False}), store)
        save_snapshot(record(
            as_of="2026-11-26T23:00:00+00:00",
            coverage_ratio=0.2, covered_weight=0.2,
            session={"market": "US", "session_state": "POST_MARKET",
                     "session_date": "2026-11-26", "is_holiday": False,
                     "is_early_close": False}), store)
        save_snapshot(record(fund_code=OTHER_FUND,
                             as_of="2026-11-27T21:30:00+00:00"), store)

    def test_filters_by_fund_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            self._seed(store)
            rows = query_snapshots(store, fund_code=FUND)
            self.assertEqual(len(rows), 3)
            moments = [row["snapshot_at"] for row in rows]
            self.assertEqual(moments, sorted(moments))
            self.assertEqual(len(query_snapshots(store, fund_code=FUND,
                                                 market_state="PRE_MARKET")), 1)
            self.assertEqual(len(query_snapshots(store, fund_code=FUND,
                                                 session_date="2026-11-27")), 2)
            self.assertEqual(snapshot_count(store), 4)
            self.assertEqual(snapshot_count(store, fund_code=OTHER_FUND), 1)

    def test_coverage_bounds_and_time_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            self._seed(store)
            self.assertEqual(len(query_snapshots(store, fund_code=FUND,
                                                 max_coverage=0.5)), 1)
            self.assertEqual(len(query_snapshots(store, fund_code=FUND,
                                                 min_coverage=0.5)), 2)
            self.assertEqual(len(query_snapshots(
                store, fund_code=FUND,
                since="2026-11-27T00:00:00+00:00",
                until="2026-11-27T23:30:00+00:00")), 2)

    def test_order_and_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            self._seed(store)
            newest = query_snapshots(store, fund_code=FUND, order="desc")
            self.assertEqual(newest[0]["snapshot_at"], SNAP_AT)
            self.assertEqual(len(query_snapshots(store, fund_code=FUND,
                                                 limit=2)), 2)

    def test_summary_exposes_contract_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            self._seed(store)
            summary = query_snapshots(store, fund_code=FUND)[0]
            for key in ("snapshot_id", "fund_code", "session_date",
                        "market_state", "snapshot_at", "coverage_ratio",
                        "coverage_bucket", "holdings_count", "is_valid",
                        "provider_status"):
                self.assertIn(key, summary)
            self.assertEqual(summary["holdings_count"], 3)
            self.assertEqual(summary["market_state"], "POST_MARKET")


class RobustnessTest(unittest.TestCase):
    def test_missing_store_reads_are_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "missing.db"
            self.assertIsNone(load_snapshot("mon-000369-x", store))
            self.assertEqual(query_snapshots(store), [])
            self.assertEqual(snapshot_count(store), 0)
            self.assertIsNone(last_valid_snapshot(FUND, store))
            self.assertFalse(store.exists())

    def test_corrupt_store_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            store.write_bytes(b"this is not a sqlite database at all")
            result = save_snapshot(record(), store)
            self.assertTrue(result.saved, result.reason)
            self.assertEqual(snapshot_count(store), 1)
            self.assertIsNotNone(load_snapshot(result.snapshot_id, store))

    def test_directory_store_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store_dir"
            store.mkdir()
            result = save_snapshot(record(), store)
            self.assertFalse(result.saved)
            self.assertIn("directory", result.reason)
            self.assertEqual(query_snapshots(store), [])
            self.assertEqual(snapshot_count(store), 0)
            self.assertTrue(store.is_dir())
            with self.assertRaises(SnapshotStoreError):
                from fa.data.quote_repository import _ensure_schema
                _ensure_schema(store)

    def test_reads_do_not_create_the_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "probe.db"
            query_snapshots(store)
            load_snapshot("mon-000369-20261127T213000Z-POST_MARKET", store)
            snapshot_count(store, fund_code=FUND)
            self.assertFalse(store.exists())


class FetchPostMarketPersistTest(unittest.TestCase):
    """The analysis wrapper only freezes a snapshot when asked to."""

    def _payload(self):
        return payload()

    def test_persist_is_opt_in_and_keeps_legacy_keys(self):
        from fa.analysis import post_market

        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            with mock.patch.object(post_market, "build_market_monitor",
                                   return_value=self._payload()) as built:
                result = post_market.fetch_post_market_estimate(
                    FUND, Path(tmp), now=dt.datetime(2026, 11, 27, 21, 30,
                                                    tzinfo=UTC))
            built.assert_called_once()
            self.assertNotIn("snapshot_saved", result)
            self.assertFalse(store.exists())
            self.assertEqual(snapshot_count(store), 0)

    def test_persist_writes_exactly_one_snapshot(self):
        from fa.analysis import post_market

        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "monitor.db"
            with mock.patch.object(post_market, "build_market_monitor",
                                   return_value=self._payload()):
                result = post_market.fetch_post_market_estimate(
                    FUND, Path(tmp), now=dt.datetime(2026, 11, 27, 21, 30,
                                                    tzinfo=UTC),
                    persist=True, store_path=store)
            self.assertTrue(result["snapshot_saved"], result["snapshot_error"])
            self.assertTrue(result["snapshot_id"].startswith("mon-000369-"))
            self.assertEqual(result["snapshot_error"], "")
            self.assertEqual(snapshot_count(store), 1)
            for key in ("status", "fund_code", "session", "snapshot",
                        "holdings", "coverage_ratio",
                        "known_nav_contribution"):
                self.assertIn(key, result)

    def test_a_broken_store_never_breaks_the_fetch(self):
        from fa.analysis import post_market

        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store_dir"
            store.mkdir()
            with mock.patch.object(post_market, "build_market_monitor",
                                   return_value=self._payload()):
                result = post_market.fetch_post_market_estimate(
                    FUND, Path(tmp), now=dt.datetime(2026, 11, 27, 21, 30,
                                                    tzinfo=UTC),
                    persist=True, store_path=store)
            self.assertEqual(result["status"], "ok")
            self.assertFalse(result["snapshot_saved"])
            self.assertTrue(result["snapshot_error"])


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()