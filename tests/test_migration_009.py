# -*- coding: utf-8 -*-
"""G2 Migration 009: append-only strategy versions.

Every test runs against a copy of the frozen v2.2.3 baseline upgraded to v8,
then applies Migration 009 and asserts: the two tables/columns appear, every
existing definition gains a v1 row and a ``current_version_id``, old backtest
runs keep ``strategy_version_id`` NULL, and 001–008 data is untouched.
"""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.schema import MIGRATION_009, MIGRATIONS, SCHEMA_VERSION

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity",
           "strategy_backtest_rebalances", "strategy_backtest_orders",
           "strategy_backtest_quality", "strategy_definitions",
           "data_update_runs")

VERSION_COLUMNS = ["version_id", "strategy_id", "version_no", "spec_json",
                   "note", "created_at"]


def _upgrade_to(path: Path, version: int) -> None:
    original = list(connection_mod.MIGRATIONS)
    try:
        connection_mod.MIGRATIONS[:] = [
            (v, sql) for v, sql in original if v <= version]
        conn = sqlite3.connect(str(path))
        try:
            conn.row_factory = sqlite3.Row
            initialise(conn)
        finally:
            conn.close()
    finally:
        connection_mod.MIGRATIONS[:] = original


def _version(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute(
            "SELECT MAX(version) FROM schema_version").fetchone()[0])
    finally:
        conn.close()


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(str(path))
    try:
        return {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


def _columns(path: Path, table: str) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    finally:
        conn.close()


def _indexes(path: Path) -> set[str]:
    conn = sqlite3.connect(str(path))
    try:
        return {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND name NOT LIKE 'sqlite_%'")}
    finally:
        conn.close()


def _counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(path))
    try:
        out = {}
        for name in COUNTED:
            try:
                out[name] = int(conn.execute(
                    f"SELECT COUNT(*) FROM {name}").fetchone()[0])
            except sqlite3.Error:
                out[name] = -1
        return out
    finally:
        conn.close()


def _digest(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        hash_ = hashlib.sha256()
        for name in COUNTED:
            try:
                rows = conn.execute(
                    f"SELECT * FROM {name} ORDER BY 1, 2").fetchall()
            except sqlite3.Error:
                continue
            hash_.update(name.encode())
            for row in rows:
                hash_.update(repr(row).encode())
        return hash_.hexdigest()
    finally:
        conn.close()


def _insert_definition(path: Path, strategy_id: str, name: str = "Alpha") -> None:
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO strategy_definitions
                    (strategy_id, name, description, spec_json,
                     created_at, updated_at)
                VALUES (?, ?, '', '{"spec_id": "s1"}', ?, ?)
                """,
                (strategy_id, name, "2026-11-25T00:00:00+00:00",
                 "2026-11-25T00:00:00+00:00"),
            )
    finally:
        conn.close()


class Migration009OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "mig.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 8)
        self.before_counts = _counts(self.path)
        self.before_digest = _digest(self.path)
        self.before_version = _version(self.path)

    def test_version_goes_from_eight_to_nine(self) -> None:
        _upgrade_to(self.path, 9)
        self.assertEqual(self.before_version, 8)
        self.assertEqual(_version(self.path), 9)
        self.assertEqual(SCHEMA_VERSION, 11)

    def test_new_table_and_columns_appear(self) -> None:
        self.assertNotIn("strategy_versions", _tables(self.path))
        _upgrade_to(self.path, 9)
        self.assertIn("strategy_versions", _tables(self.path))
        self.assertEqual(_columns(self.path, "strategy_versions"), VERSION_COLUMNS)
        self.assertIn("current_version_id", _columns(self.path, "strategy_definitions"))
        self.assertIn("strategy_version_id",
                      _columns(self.path, "strategy_backtest_runs"))

    def test_only_one_new_index_is_added(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 9)
        self.assertEqual(_indexes(self.path) - before,
                         {"idx_strategy_versions_strategy"})

    def test_existing_definition_becomes_v1_and_pointer_is_set(self) -> None:
        _insert_definition(self.path, "sid-1", "Alpha")
        _upgrade_to(self.path, 9)
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        try:
            version = conn.execute(
                "SELECT * FROM strategy_versions WHERE strategy_id = 'sid-1'"
            ).fetchone()
            self.assertIsNotNone(version)
            self.assertEqual(version["version_id"], "v1-sid-1")
            self.assertEqual(version["version_no"], 1)
            current = conn.execute(
                "SELECT current_version_id FROM strategy_definitions "
                "WHERE strategy_id = 'sid-1'").fetchone()
            self.assertEqual(current["current_version_id"], "v1-sid-1")
        finally:
            conn.close()

    def test_old_runs_keep_a_null_version(self) -> None:
        # The frozen baseline has no runs; insert one at v8 with no version link.
        conn = sqlite3.connect(str(self.path))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO strategy_backtest_runs
                        (run_id, spec_id, model_version, start_date, end_date,
                         universe_json, spec_json, costs_json, data_fingerprint,
                         created_at)
                    VALUES ('r1', 's1', '2.3.2', '2025-01-06', '2025-12-31',
                            '[]', '{}', 'null', ?, '2026-11-25T00:00:00+00:00')
                    """,
                    ("f" * 64,),
                )
        finally:
            conn.close()
        _upgrade_to(self.path, 9)
        conn = sqlite3.connect(str(self.path))
        try:
            row = conn.execute(
                "SELECT strategy_version_id FROM strategy_backtest_runs "
                "WHERE run_id = 'r1'").fetchone()
            self.assertIsNone(row[0])
        finally:
            conn.close()

    def test_version_ids_are_unique_per_strategy(self) -> None:
        _insert_definition(self.path, "sid-1", "Alpha")
        _upgrade_to(self.path, 9)
        conn = sqlite3.connect(str(self.path))
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                with conn:
                    conn.execute(
                        """
                        INSERT INTO strategy_versions
                            (version_id, strategy_id, version_no, spec_json,
                             note, created_at)
                        VALUES ('v1-sid-1', 'sid-1', 1, '{}', '',
                                '2026-11-25T00:00:00+00:00')
                        """)
        finally:
            conn.close()

    def test_existing_data_is_untouched(self) -> None:
        _upgrade_to(self.path, 9)
        self.assertEqual(_counts(self.path), self.before_counts)
        self.assertEqual(_digest(self.path), self.before_digest)

    def test_rerun_is_idempotent(self) -> None:
        _insert_definition(self.path, "sid-1", "Alpha")
        _upgrade_to(self.path, 9)
        once = _counts(self.path)
        _upgrade_to(self.path, 9)
        self.assertEqual(_version(self.path), 9)
        self.assertEqual(_counts(self.path), once)

    def test_migration_is_registered(self) -> None:
        registered = dict(MIGRATIONS)
        self.assertIs(registered[9], MIGRATION_009)
        self.assertEqual(max(registered), 11)


class Migration009FaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "rollback.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 8)

    def test_a_failure_rolls_the_whole_migration_back(self) -> None:
        calls = {"n": 0}

        def boom() -> None:
            calls["n"] += 1
            if calls["n"] == 3:
                raise RuntimeError("injected failure")

        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        try:
            with self.assertRaises(Exception):
                initialise(conn, _statement_hook=boom)
        finally:
            conn.close()
        self.assertEqual(_version(self.path), 8)
        self.assertNotIn("strategy_versions", _tables(self.path))
        _upgrade_to(self.path, 9)
        self.assertEqual(_version(self.path), 9)


class Migration009FreshDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reaches_nine(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            original = connection_mod.MIGRATIONS
            connection_mod.MIGRATIONS = [
                (v, sql) for v, sql in original if v <= 9
            ]
            try:
                initialise(conn)
            finally:
                connection_mod.MIGRATIONS = original
        finally:
            conn.close()
        self.assertEqual(_version(path), 9)
        self.assertIn("strategy_versions", _tables(path))
        self.assertIn("idx_strategy_versions_strategy", _indexes(path))


if __name__ == "__main__":
    unittest.main()
