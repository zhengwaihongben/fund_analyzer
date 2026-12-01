# -*- coding: utf-8 -*-
"""Schema migration 13: refresh items, provider health and policy snapshots."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import schema as schema_module
from fa.data.database.connection import (
    _split_statements,
    connect,
    initialise,
    schema_version,
)
from fa.data.database.schema import (
    MIGRATION_013,
    MIGRATION_013_COLUMNS,
    MIGRATIONS,
    SCHEMA_VERSION,
)

NEW_TABLES = ("refresh_items", "provider_health", "freshness_policy_versions")

REFRESH_ITEM_COLUMNS = (
    "update_id",
    "seq",
    "asset_id",
    "data_type",
    "market",
    "provider",
    "previous_revision_id",
    "new_revision_id",
    "status",
    "failure_reason",
    "attempts",
    "assessed_state",
    "requested_at",
    "completed_at",
)

PROVIDER_HEALTH_COLUMNS = (
    "provider",
    "kind",
    "health_state",
    "consecutive_failures",
    "last_success_at",
    "last_failure_at",
    "last_error_code",
    "detail",
    "updated_at",
)

POLICY_VERSION_COLUMNS = (
    "policy_id",
    "version",
    "data_type",
    "market",
    "content_hash",
    "configuration",
    "created_at",
)


def _build_v12_database(path: Path) -> None:
    """Replay migrations 1..12 so the file reports schema 12 with real v12 DDL."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        for version, sql in MIGRATIONS:
            if version > 12:
                break
            for table, additions in schema_module.MIGRATION_COLUMNS.get(version, {}).items():
                existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                for name, ddl in additions.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            conn.executescript(sql)
            if version == 12:
                from fa.data.database.connection import _backfill_holdings_revisions

                _backfill_holdings_revisions(conn)
            conn.execute(
                "INSERT OR REPLACE INTO schema_version (version, applied_at) VALUES (?, ?)",
                (version, "2026-01-01T00:00:00"),
            )
            conn.commit()
    finally:
        conn.close()


class SchemaThirteenSourceTests(unittest.TestCase):
    def test_schema_version_is_thirteen(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 13)

    def test_migration_thirteen_is_registered(self) -> None:
        self.assertIn((13, MIGRATION_013), MIGRATIONS)
        self.assertIs(schema_module.MIGRATION_COLUMNS[13], MIGRATION_013_COLUMNS)
        self.assertEqual(MIGRATIONS[-1][0], 13)

    def test_migration_thirteen_declares_the_three_tables(self) -> None:
        for table in NEW_TABLES:
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", MIGRATION_013)

    def test_migration_thirteen_adds_two_nullable_columns(self) -> None:
        self.assertEqual(
            MIGRATION_013_COLUMNS,
            {"data_update_runs": {"trigger_source": "TEXT", "policy_version": "TEXT"}},
        )

    def test_append_only_triggers_stay_out_of_the_migration(self) -> None:
        # The runner splits SQL on ";", which would cut BEGIN … END in half.
        self.assertNotIn("TRIGGER", MIGRATION_013.upper())


class SchemaThirteenDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reports_thirteen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "x.db")
            try:
                self.assertEqual(schema_version(conn), 13)
                names = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertTrue(set(NEW_TABLES) <= names)
                indexes = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    )
                }
                for index in (
                    "idx_refresh_items_asset",
                    "idx_refresh_items_status",
                    "idx_provider_health_state",
                    "idx_data_update_runs_kind",
                ):
                    self.assertIn(index, indexes)
            finally:
                conn.close()

    def _columns(self, conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
        return tuple(row[1] for row in conn.execute(f"PRAGMA table_info({table})"))

    def test_refresh_items_columns_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "x.db")
            try:
                self.assertEqual(self._columns(conn, "refresh_items"), REFRESH_ITEM_COLUMNS)
            finally:
                conn.close()

    def test_provider_health_columns_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "x.db")
            try:
                self.assertEqual(
                    self._columns(conn, "provider_health"), PROVIDER_HEALTH_COLUMNS
                )
            finally:
                conn.close()

    def test_policy_version_columns_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "x.db")
            try:
                self.assertEqual(
                    self._columns(conn, "freshness_policy_versions"),
                    POLICY_VERSION_COLUMNS,
                )
            finally:
                conn.close()

    def test_v12_file_upgrades_and_keeps_existing_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            _build_v12_database(path)
            before = sqlite3.connect(path)
            try:
                self.assertEqual(
                    before.execute("SELECT MAX(version) FROM schema_version").fetchone()[0],
                    12,
                )
                self.assertNotIn(
                    "trigger_source", {row[1] for row in before.execute(
                        "PRAGMA table_info(data_update_runs)")}
                )
                before.execute(
                    "INSERT INTO data_update_runs (update_id, kind, mode, status,"
                    " requested_at, tickers_json, currencies_json, benchmarks_json,"
                    " inserted, updated, revisions, skipped_json, errors_json,"
                    " messages_json)"
                    " VALUES ('price-1', 'price', 'incremental', 'ok',"
                    " '2026-11-01T00:00:00', '[]', '[]', '[]', 3, 1, 2, '[]', '[]', '[]')"
                )
                before.commit()
            finally:
                before.close()

            conn = connect(path)
            try:
                self.assertEqual(schema_version(conn), 13)
                row = conn.execute(
                    "SELECT update_id, inserted, updated, revisions, trigger_source,"
                    " policy_version FROM data_update_runs WHERE update_id = 'price-1'"
                ).fetchone()
                self.assertEqual(row[:4], ("price-1", 3, 1, 2))
                self.assertIsNone(row[4])
                self.assertIsNone(row[5])
            finally:
                conn.close()

    def test_reinitialising_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.db"
            conn = connect(path)
            try:
                self.assertEqual(initialise(conn), 13)
                self.assertEqual(initialise(conn), 13)
                columns = [row[1] for row in conn.execute(
                    "PRAGMA table_info(data_update_runs)")]
                self.assertEqual(columns.count("trigger_source"), 1)
                self.assertEqual(columns.count("policy_version"), 1)
                self.assertEqual(schema_version(conn), 13)
            finally:
                conn.close()

    def test_migration_sql_is_split_into_statements(self) -> None:
        statements = list(_split_statements(MIGRATION_013))
        self.assertTrue(statements)
        self.assertTrue(all(statement.strip() for statement in statements))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
