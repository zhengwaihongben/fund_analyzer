# -*- coding: utf-8 -*-
"""H5-04: chain outcomes become one persisted refresh run."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fa.data import refresh_store, refresh_summary as summary_module
from fa.data.database.connection import connect, initialise
from fa.data.provider_chain import FetchOutcome, ProviderAttempt

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def outcome(subject="AAPL", status="ok", provider="alpha", attempts=(),
            fallback_used=False, reasons=(), error_kind="") -> FetchOutcome:
    return FetchOutcome(subject=subject, kind="price", status=status,
                        provider=provider, fallback_used=fallback_used,
                        attempts=tuple(attempts), reasons=tuple(reasons),
                        error_kind=error_kind)


def attempt(provider="alpha", status="ok", code="ok") -> ProviderAttempt:
    return ProviderAttempt(provider=provider, status=status, code=code)


class SummaryTests(unittest.TestCase):
    def test_outcome_to_item_status(self):
        self.assertEqual(summary_module.OUTCOME_TO_ITEM_STATUS, {
            "ok": "ok", "fallback-ok": "ok", "stale": "skipped",
            "failed": "failed", "rejected": "skipped"})
        self.assertEqual(summary_module.RUN_STATUSES,
                         ("completed", "partial", "failed"))

    def test_build_counts(self):
        summary = summary_module.build_summary(
            [outcome(), outcome("MSFT", "failed", provider="", attempts=(attempt("alpha", "failed", "http"),),
                                reasons=("all-failed",), error_kind="http"),
             outcome("NVDA", "rejected", provider="",
                     attempts=(attempt("rawco", "rejected", "price-basis-mismatch"),),
                     reasons=("no-fallback", "no-qualified-provider"))],
            run_id="run-1", fund_code="000369", trigger_source="manual",
            policy_version="p1", requested_at=NOW,
            markets={"AAPL": "US", "MSFT": "US", "NVDA": "US"},
            previous_revisions={"AAPL": "rev-1"}, new_revisions={"AAPL": "rev-2"})
        self.assertEqual(summary.requested_count, 3)
        self.assertEqual(summary.successful_count, 1)
        self.assertEqual(summary.failed_count, 1)
        self.assertEqual(summary.skipped_count, 1)
        self.assertEqual(summary.status, "partial")
        self.assertEqual(summary.revision_summary["changed"], 1)
        self.assertTrue(summary.errors)
        self.assertEqual(summary.provider_summary["rawco"]["skipped"], 1)

    def test_build_errors_are_a_list(self):
        summary = summary_module.build_summary(
            [outcome("MSFT", "failed", provider="alpha",
                     attempts=(attempt("alpha", "failed", "http"),),
                     reasons=("all-failed",), error_kind="http")],
            run_id="run-1")
        self.assertIsInstance(summary.errors, list)
        self.assertEqual(summary.errors, ["http:all-failed"])
        self.assertIsInstance(summary.to_dict()["errors"], list)

    def test_build_errors_are_an_empty_list_without_failures(self):
        summary = summary_module.build_summary([outcome()], run_id="run-1")
        self.assertIsInstance(summary.errors, list)
        self.assertEqual(summary.errors, [])
        self.assertIsInstance(summary.to_dict()["errors"], list)

    def test_run_status_partial_and_failed(self):
        partial = summary_module.build_summary([outcome(), outcome("X", "failed")],
                                               run_id="r")
        self.assertEqual(partial.status, "partial")
        failed = summary_module.build_summary([outcome("X", "failed")], run_id="r")
        self.assertEqual(failed.status, "failed")
        done = summary_module.build_summary([outcome()], run_id="r")
        self.assertEqual(done.status, "completed")

    def test_fallback_reason_recorded_on_ok_item(self):
        fallback = outcome(status="fallback-ok", provider="alpha",
                           attempts=(attempt("rawco", "rejected", "price-basis-mismatch"),
                                     attempt("alpha")),
                           fallback_used=True)
        summary = summary_module.build_summary([fallback], run_id="r")
        item = summary.items[0]
        self.assertEqual(item["status"], "ok")
        self.assertEqual(item["failure_reason"], "fallback:rawco->alpha")
        self.assertEqual(item["provider"], "alpha")
        self.assertEqual(summary.fallback_summary["used"], 1)

    def test_stale_item_is_skipped(self):
        stale = outcome(status="stale", provider="alpha",
                        attempts=(attempt("alpha", "stale", "stale-session"),),
                        reasons=("stale-session",))
        summary = summary_module.build_summary([stale], run_id="r")
        item = summary.items[0]
        self.assertEqual(item["status"], "skipped")
        self.assertEqual(item["failure_reason"], "stale-session")
        self.assertIsNone(item["new_revision_id"])


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "h5.db"
        self.conn = connect(self.path)
        initialise(self.conn)
        self.addCleanup(self.conn.close)

    def summary(self):
        return summary_module.build_summary(
            [outcome(), outcome("MSFT", "failed", provider="",
                                attempts=(attempt("alpha", "failed", "http"),),
                                reasons=("all-failed",), error_kind="http")],
            run_id="run-1", fund_code="000369", trigger_source="manual",
            policy_version="p1", requested_at=NOW,
            previous_revisions={"AAPL": "rev-1"}, new_revisions={"AAPL": "rev-2"})

    def test_persist_writes_run_and_items(self):
        run_id = summary_module.persist_summary(self.conn, self.summary())
        self.assertTrue(run_id.startswith("refresh-"))
        run = self.conn.execute(
            "SELECT status, trigger_source, policy_version FROM data_update_runs"
            " WHERE update_id = ?", (run_id,)).fetchone()
        self.assertEqual(tuple(run), ("partial", "manual", "p1"))
        rows = self.conn.execute(
            "SELECT status, new_revision_id, failure_reason FROM refresh_items"
            " WHERE update_id = ? ORDER BY seq", (run_id,)).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "ok")
        self.assertEqual(rows[0][1], "rev-2")
        self.assertEqual(rows[1][0], "failed")
        self.assertTrue(rows[1][2])

    def test_persist_bumps_seq(self):
        run_id = summary_module.persist_summary(self.conn, self.summary())
        written = refresh_store.record_refresh_items(
            self.conn, run_id=run_id,
            items=[{"asset_id": "GOOGL", "data_type": "price", "status": "skipped",
                    "failure_reason": "stale-session"}])
        self.assertEqual(written, 1)
        seqs = [row[0] for row in self.conn.execute(
            "SELECT seq FROM refresh_items WHERE update_id = ? ORDER BY seq",
            (run_id,)).fetchall()]
        self.assertEqual(seqs, [0, 1, 2])

    def test_load_summary_roundtrip(self):
        run_id = summary_module.persist_summary(self.conn, self.summary())
        loaded = summary_module.load_summary(self.conn, run_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["run_id"], run_id)
        self.assertEqual(loaded["requested_count"], len(loaded["items"]))
        for key in ("successful_count", "failed_count", "skipped_count"):
            self.assertGreaterEqual(loaded[key], 0)
        self.assertEqual(loaded["status"], "partial")
        self.assertEqual(loaded["provider_summary"],
                         {"alpha": {"ok": 1, "failed": 1, "skipped": 0}})
        self.assertEqual(loaded["fallback_summary"], {"used": 0, "reasons": []})
        self.assertEqual(loaded["revision_summary"],
                         {"assets_with_previous": 1, "assets_with_new": 1,
                          "changed": 1})
        self.assertEqual(loaded["errors"], ["http:all-failed"])
        self.assertIsInstance(loaded["errors"], list)

    def test_build_and_load_agree_on_every_summary_key(self):
        fresh = outcome()
        fallback = outcome(
            "MSFT", status="fallback-ok", provider="secondary",
            attempts=(attempt("primary", "failed", "http"), attempt("secondary")),
            fallback_used=True)
        failed = outcome(
            "NVDA", status="failed", provider="primary",
            attempts=(attempt("primary", "failed", "timeout"),),
            reasons=("all-failed",), error_kind="timeout")
        rejected = outcome(
            "TSM", status="rejected", provider="p1",
            attempts=(attempt("p1", "rejected", "no-fallback"),),
            reasons=("no-fallback", "no-qualified-provider"))
        built = summary_module.build_summary(
            [fresh, fallback, failed, rejected], run_id="run-1",
            fund_code="000369", trigger_source="manual", policy_version="p1",
            requested_at=NOW,
            previous_revisions={"AAPL": "rev-1", "MSFT": "rev-1",
                                "NVDA": "rev-1"},
            new_revisions={"AAPL": "rev-2", "MSFT": "rev-2", "NVDA": "rev-2"})
        run_id = summary_module.persist_summary(self.conn, built)
        loaded = summary_module.load_summary(self.conn, run_id)
        self.assertIsNotNone(loaded)
        expected = built.to_dict()
        for key in ("provider_summary", "fallback_summary",
                    "revision_summary", "errors"):
            with self.subTest(key=key):
                self.assertEqual(loaded[key], expected[key], key)

    def test_errors_keep_first_seen_order(self):
        built = summary_module.build_summary(
            [outcome("A", "failed", provider="p", reasons=("all-failed",),
                     error_kind="timeout"),
             outcome("B", "failed", provider="p", reasons=("all-failed",),
                     error_kind="http"),
             outcome("C", "failed", provider="p", reasons=("all-failed",),
                     error_kind="timeout")],
            run_id="run-1")
        run_id = summary_module.persist_summary(self.conn, built)
        loaded = summary_module.load_summary(self.conn, run_id)
        self.assertEqual(loaded["errors"],
                         ["timeout:all-failed", "http:all-failed"])

    def test_load_summary_missing_returns_none(self):
        self.assertIsNone(summary_module.load_summary(self.conn, "refresh-nope"))

    def test_append_only_still_blocks_update(self):
        summary_module.persist_summary(self.conn, self.summary())
        with self.assertRaises(sqlite3.Error):
            self.conn.execute("UPDATE refresh_items SET status = 'ok'")


if __name__ == "__main__":
    unittest.main()
