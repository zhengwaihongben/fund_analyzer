# -*- coding: utf-8 -*-
"""QUARTER-H4: append-only refresh store (schema 13)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data import refresh_store
from fa.data.database import schema as schema_module
from fa.data.database.connection import connect
from fa.data.database.schema import MIGRATIONS


def _database(folder: str) -> sqlite3.Connection:
    return connect(Path(folder) / "x.db")


def _run(conn: sqlite3.Connection, **overrides):
    payload = {
        "fund_code": "000369",
        "trigger_source": "scheduled",
        "policy_version": "1.0",
        "requested_at": "2026-12-01T00:00:00+00:00",
        "status": "running",
        "requested_count": 2,
    }
    payload.update(overrides)
    return refresh_store.record_refresh_run(conn, **payload)


def _items(run_id: str):
    return [
        {
            "asset_id": "LLY",
            "data_type": "daily_price",
            "market": "US",
            "provider": "yahoo",
            "previous_revision_id": "rev-1",
            "new_revision_id": "rev-2",
            "status": "ok",
            "attempts": 1,
            "assessed_state": "stale",
        },
        {
            "asset_id": "AAPL",
            "data_type": "daily_price",
            "market": "US",
            "provider": "yahoo",
            "status": "failed",
            "failure_reason": "provider-error: no network",
            "attempts": 2,
            "assessed_state": "stale",
        },
    ]


class RunRecordTests(unittest.TestCase):
    def test_record_refresh_run_writes_the_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                update_id = _run(conn)
                self.assertTrue(update_id)
                row = conn.execute(
                    "SELECT kind, mode, status, trigger_source, policy_version,"
                    " requested_at, tickers_json, messages_json"
                    " FROM data_update_runs WHERE update_id = ?",
                    (update_id,),
                ).fetchone()
                self.assertEqual(row[0], refresh_store.KIND_REFRESH)
                self.assertEqual(row[2], "running")
                self.assertEqual(row[3], "scheduled")
                self.assertEqual(row[4], "1.0")
                self.assertEqual(json.loads(row[6]), ["000369"])
                self.assertEqual(json.loads(row[7])[0]["requested_count"], 2)
            finally:
                conn.close()

    def test_run_ids_do_not_collide_within_one_second(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                first = _run(conn)
                second = _run(conn)
                self.assertNotEqual(first, second)
                count = conn.execute(
                    "SELECT COUNT(*) FROM data_update_runs WHERE kind = 'refresh'"
                ).fetchone()[0]
                self.assertEqual(count, 2)
            finally:
                conn.close()


class ItemRecordTests(unittest.TestCase):
    def test_items_are_appended_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                run_id = _run(conn)
                written = refresh_store.record_refresh_items(
                    conn, run_id=run_id, items=_items(run_id)
                )
                self.assertEqual(written, 2)
                rows = [
                    tuple(row)
                    for row in conn.execute(
                        "SELECT seq, asset_id, status, failure_reason, attempts,"
                        " new_revision_id FROM refresh_items"
                        " WHERE update_id = ? ORDER BY seq",
                        (run_id,),
                    )
                ]
                self.assertEqual(
                    rows[0], (0, "LLY", "ok", "", 1, "rev-2")
                )
                self.assertEqual(
                    rows[1],
                    (1, "AAPL", "failed", "provider-error: no network", 2, ""),
                )
            finally:
                conn.close()

    def test_unknown_status_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                run_id = _run(conn)
                with self.assertRaises(ValueError):
                    refresh_store.record_refresh_items(
                        conn,
                        run_id=run_id,
                        items=[{"asset_id": "X", "data_type": "daily_price",
                                "status": "done"}],
                    )
            finally:
                conn.close()

    def test_a_failed_item_may_not_claim_a_new_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                run_id = _run(conn)
                with self.assertRaises(ValueError):
                    refresh_store.record_refresh_items(
                        conn,
                        run_id=run_id,
                        items=[{"asset_id": "X", "data_type": "daily_price",
                                "status": "failed", "new_revision_id": "rev-9"}],
                    )
            finally:
                conn.close()


class AppendOnlyTests(unittest.TestCase):
    def test_update_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                run_id = _run(conn)
                refresh_store.record_refresh_items(conn, run_id=run_id, items=_items(run_id))
                with self.assertRaises(sqlite3.IntegrityError) as caught:
                    conn.execute(
                        "UPDATE refresh_items SET status = 'ok' WHERE seq = 1"
                    )
                    conn.commit()
                self.assertIn("append-only", str(caught.exception))
            finally:
                conn.close()

    def test_delete_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                run_id = _run(conn)
                refresh_store.record_refresh_items(conn, run_id=run_id, items=_items(run_id))
                with self.assertRaises(sqlite3.IntegrityError) as caught:
                    conn.execute("DELETE FROM refresh_items WHERE seq = 0")
                    conn.commit()
                self.assertIn("append-only", str(caught.exception))
            finally:
                conn.close()

    def test_ensuring_triggers_twice_stays_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                refresh_store.ensure_append_only_triggers(conn)
                refresh_store.ensure_append_only_triggers(conn)
                triggers = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                    )
                }
                self.assertEqual(
                    triggers,
                    {refresh_store.TRIGGER_NO_UPDATE, refresh_store.TRIGGER_NO_DELETE},
                )
                run_id = _run(conn)
                self.assertEqual(
                    refresh_store.record_refresh_items(
                        conn, run_id=run_id, items=_items(run_id)
                    ),
                    2,
                )
            finally:
                conn.close()

    def test_triggers_are_not_installed_by_the_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                triggers = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                ).fetchall()
                self.assertEqual(triggers, [])
            finally:
                conn.close()


class ProviderHealthTests(unittest.TestCase):
    def test_upsert_keeps_one_row_and_latest_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                refresh_store.upsert_provider_health(
                    conn, provider="yahoo", kind="price", health_state="degraded",
                    consecutive_failures=1, last_failure_at="2026-11-30T00:00:00",
                    last_error_code="timeout",
                )
                refresh_store.upsert_provider_health(
                    conn, provider="yahoo", kind="price", health_state="down",
                    consecutive_failures=2, last_failure_at="2026-12-01T00:00:00",
                    last_error_code="network",
                )
                rows = [
                    tuple(row)
                    for row in conn.execute(
                        "SELECT provider, kind, health_state, consecutive_failures,"
                        " last_error_code FROM provider_health"
                    )
                ]
                self.assertEqual(
                    rows,
                    [("yahoo", "price", "down", 2, "network")],
                )
            finally:
                conn.close()

    def test_last_success_survives_a_later_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                refresh_store.upsert_provider_health(
                    conn, provider="yahoo", kind="price", health_state="ok",
                    last_success_at="2026-11-29T00:00:00",
                )
                refresh_store.upsert_provider_health(
                    conn, provider="yahoo", kind="price", health_state="down",
                    consecutive_failures=3, last_error="boom",
                )
                row = conn.execute(
                    "SELECT last_success_at, detail FROM provider_health"
                ).fetchone()
                self.assertEqual(row[0], "2026-11-29T00:00:00")
                self.assertEqual(row[1], "boom")
            finally:
                conn.close()


class PolicyVersionTests(unittest.TestCase):
    def test_hash_matches_the_canonical_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                configuration = {"data_type": "daily_price", "grace": 90, "市場": "US"}
                digest = refresh_store.record_policy_version(
                    conn, policy_id="freshness", version="1.0",
                    data_type="daily_price", market="US", configuration=configuration,
                )
                expected = hashlib.sha256(
                    json.dumps(
                        configuration, sort_keys=True,
                        separators=(",", ":"), ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()
                self.assertEqual(digest, expected)
                row = conn.execute(
                    "SELECT content_hash, configuration, data_type, market"
                    " FROM freshness_policy_versions"
                ).fetchone()
                self.assertEqual(row[0], expected)
                self.assertEqual(row[1], json.dumps(
                    configuration, sort_keys=True,
                    separators=(",", ":"), ensure_ascii=False,
                ))
                self.assertEqual((row[2], row[3]), ("daily_price", "US"))
            finally:
                conn.close()

    def test_replaying_the_same_policy_is_a_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                first = refresh_store.record_policy_version(
                    conn, policy_id="freshness", version="1.0",
                    data_type="daily_price", market="US",
                    configuration={"grace": 90},
                )
                second = refresh_store.record_policy_version(
                    conn, policy_id="freshness", version="1.0",
                    data_type="daily_price", market="US",
                    configuration={"grace": 90},
                )
                self.assertEqual(first, second)
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM freshness_policy_versions"
                    ).fetchone()[0],
                    1,
                )
            finally:
                conn.close()


class HistoryTests(unittest.TestCase):
    def test_history_returns_runs_newest_first_with_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                old = _run(conn, requested_at="2026-11-29T00:00:00+00:00")
                new = _run(conn, requested_at="2026-12-01T00:00:00+00:00")
                refresh_store.record_refresh_items(conn, run_id=old, items=_items(old))
                history = refresh_store.load_refresh_history(conn)
                self.assertEqual([run.update_id for run in history], [new, old])
                self.assertEqual(history[1].fund_code, "000369")
                self.assertEqual(history[1].trigger_source, "scheduled")
                self.assertEqual(history[1].policy_version, "1.0")
                self.assertEqual(history[1].total_items, 2)
                self.assertEqual(history[1].items[0].asset_id, "LLY")
                self.assertEqual(history[1].items[1].failure_reason,
                                 "provider-error: no network")
                self.assertEqual(history[0].total_items, 0)
            finally:
                conn.close()

    def test_history_is_limited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                for day in range(3):
                    _run(conn, requested_at=f"2026-11-2{day}T00:00:00+00:00")
                self.assertEqual(len(refresh_store.load_refresh_history(conn, limit=2)), 2)
            finally:
                conn.close()

    def test_history_on_a_v12_database_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            legacy = sqlite3.connect(path)
            try:
                legacy.execute(
                    "CREATE TABLE IF NOT EXISTS schema_version ("
                    " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
                for version, sql in MIGRATIONS:
                    if version > 12:
                        break
                    for table, additions in schema_module.MIGRATION_COLUMNS.get(
                        version, {}
                    ).items():
                        existing = {
                            row[1]
                            for row in legacy.execute(f"PRAGMA table_info({table})")
                        }
                        for name, ddl in additions.items():
                            if name not in existing:
                                legacy.execute(
                                    f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"
                                )
                    legacy.executescript(sql)
                    legacy.execute(
                        "INSERT OR REPLACE INTO schema_version (version, applied_at)"
                        " VALUES (?, ?)",
                        (version, "2026-01-01T00:00:00"),
                    )
                    legacy.commit()
            finally:
                legacy.close()
            conn = sqlite3.connect(path)
            try:
                self.assertEqual(refresh_store.load_refresh_history(conn), ())
            finally:
                conn.close()


class PurgeTests(unittest.TestCase):
    def test_purge_drops_only_aged_refresh_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                old = _run(conn, requested_at="2020-01-01T00:00:00+00:00")
                new = _run(conn, requested_at="2026-12-01T00:00:00+00:00")
                refresh_store.record_refresh_items(conn, run_id=old, items=_items(old))
                conn.execute(
                    "INSERT INTO data_update_runs (update_id, kind, mode, status,"
                    " requested_at, tickers_json, currencies_json, benchmarks_json,"
                    " inserted, updated, revisions, skipped_json, errors_json,"
                    " messages_json)"
                    " VALUES ('price-old', 'price', 'incremental', 'ok',"
                    " '2020-01-01T00:00:00', '[]', '[]', '[]', 1, 0, 0, '[]', '[]', '[]')"
                )
                conn.commit()
                removed = refresh_store.purge_refresh_history(
                    conn, now="2026-12-01T00:00:00", retention_days=180
                )
                self.assertEqual(removed, 1)
                remaining = {
                    row[0]
                    for row in conn.execute("SELECT update_id FROM data_update_runs")
                }
                self.assertEqual(remaining, {new, "price-old"})
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM refresh_items").fetchone()[0], 0
                )
            finally:
                conn.close()

    def test_purge_rebuilds_the_triggers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                run_id = _run(conn, requested_at="2020-01-01T00:00:00+00:00")
                refresh_store.record_refresh_items(conn, run_id=run_id, items=_items(run_id))
                refresh_store.purge_refresh_history(
                    conn, now="2026-12-01T00:00:00", retention_days=180
                )
                triggers = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                    )
                }
                self.assertEqual(
                    triggers,
                    {refresh_store.TRIGGER_NO_UPDATE, refresh_store.TRIGGER_NO_DELETE},
                )
                fresh = _run(conn, requested_at="2026-12-01T00:00:00+00:00")
                refresh_store.record_refresh_items(conn, run_id=fresh, items=_items(fresh))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE refresh_items SET status = 'ok'")
                    conn.commit()
            finally:
                conn.close()

    def test_an_unknown_now_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                with self.assertRaises(ValueError):
                    refresh_store.purge_refresh_history(conn, now="not-a-date")
            finally:
                conn.close()


class _DeleteCounter:
    """Delegating connection wrapper that records ``DELETE`` statements."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.deletes: list[str] = []

    def execute(self, statement, parameters=()):  # type: ignore[no-untyped-def]
        if str(statement).lstrip().upper().startswith("DELETE"):
            self.deletes.append(str(statement))
        return self._conn.execute(statement, parameters)

    def __getattr__(self, name):  # type: ignore[no-untyped-def]
        return getattr(self._conn, name)


def _insert_aged_runs(conn: sqlite3.Connection, count: int) -> list[str]:
    rows = [
        (
            f"refresh-old-{index:04d}",
            "refresh",
            "refresh",
            "completed",
            "2020-01-01T00:00:00",
            "[]",
            "[]",
            "[]",
            0,
            0,
            0,
            "[]",
            "[]",
            "[]",
        )
        for index in range(count)
    ]
    conn.executemany(
        "INSERT INTO data_update_runs (update_id, kind, mode, status, requested_at,"
        " tickers_json, currencies_json, benchmarks_json, inserted, updated,"
        " revisions, skipped_json, errors_json, messages_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    return [row[0] for row in rows]


class PurgeBatchingTests(unittest.TestCase):
    def test_large_purges_are_deleted_in_batches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = _database(tmp)
            try:
                ids = _insert_aged_runs(conn, 1200)
                counter = _DeleteCounter(conn)
                removed = refresh_store.purge_refresh_history(
                    counter, now="2026-12-01T00:00:00", retention_days=180
                )
                self.assertEqual(removed, len(ids))
                self.assertGreaterEqual(len(counter.deletes), 3)
                self.assertEqual(refresh_store.PURGE_BATCH_SIZE, 500)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM data_update_runs").fetchone()[0],
                    0,
                )
            finally:
                conn.close()

    def test_ensuring_triggers_commits_a_pending_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.db"
            conn = connect(path)
            other: sqlite3.Connection | None = None
            try:
                conn.execute(
                    "INSERT INTO data_update_runs (update_id, kind, mode, status,"
                    " requested_at, tickers_json, currencies_json, benchmarks_json,"
                    " inserted, updated, revisions, skipped_json, errors_json,"
                    " messages_json) VALUES ('pending', 'refresh', 'refresh',"
                    " 'running', '2026-12-01T00:00:00', '[]', '[]', '[]', 0, 0, 0,"
                    " '[]', '[]', '[]')"
                )
                self.assertTrue(conn.in_transaction)
                refresh_store.ensure_append_only_triggers(conn)
                self.assertFalse(conn.in_transaction)
                other = sqlite3.connect(str(path))
                self.assertEqual(
                    other.execute("SELECT COUNT(*) FROM data_update_runs").fetchone()[0],
                    1,
                )
            finally:
                conn.close()
                if other is not None:
                    other.close()


class PurityTests(unittest.TestCase):
    def test_the_store_never_opens_or_quotes_pipelines(self) -> None:
        source = Path(refresh_store.__file__).read_text(encoding="utf-8").lower()
        self.assertNotIn("repository(", source)
        self.assertNotIn("sqlite3.connect(", source)
        self.assertNotIn("insert into market_prices", source)
        self.assertNotIn("insert into fx_rates", source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
