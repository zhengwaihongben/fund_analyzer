# -*- coding: utf-8 -*-
"""G3 Migration 010: research experiments.

Every test copies the frozen v2.2.3 baseline, upgrades it to v9 (the state the
production database is in after G2), then applies Migration 010 and asserts the
two new tables and two indexes appear, 001–009 data is untouched, and a failure
mid-migration rolls the whole thing back.
"""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.schema import MIGRATION_010, MIGRATIONS, SCHEMA_VERSION

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity",
           "strategy_backtest_rebalances", "strategy_backtest_orders",
           "strategy_backtest_quality", "strategy_definitions",
           "strategy_versions", "data_update_runs")

EXPERIMENT_COLUMNS = [
    "experiment_id", "name", "objective", "base_strategy_id",
    "base_version_id", "base_spec_json", "parameter_space_json",
    "evaluation_start", "evaluation_end", "benchmark", "selection_metric",
    "max_runs", "policy", "status", "created_at", "started_at", "finished_at",
    "preflight_json",
]

VARIANT_COLUMNS = [
    "experiment_id", "variant_no", "params_json", "spec_json", "status",
    "run_id", "error", "created_at", "started_at", "finished_at",
]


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


class Migration010OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "mig.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 9)
        self.before_counts = _counts(self.path)
        self.before_digest = _digest(self.path)
        self.before_version = _version(self.path)

    def test_version_goes_from_nine_to_ten(self) -> None:
        _upgrade_to(self.path, 10)
        self.assertEqual(self.before_version, 9)
        self.assertEqual(_version(self.path), 10)
        self.assertEqual(SCHEMA_VERSION, 13)

    def test_the_two_tables_and_their_columns_appear(self) -> None:
        _upgrade_to(self.path, 10)
        available = _tables(self.path)
        self.assertIn("research_experiments", available)
        self.assertIn("research_experiment_runs", available)
        self.assertEqual(_columns(self.path, "research_experiments"),
                         EXPERIMENT_COLUMNS)
        self.assertEqual(_columns(self.path, "research_experiment_runs"),
                         VARIANT_COLUMNS)

    def test_only_two_indexes_are_added(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 10)
        self.assertEqual(_indexes(self.path) - before,
                         {"idx_experiments_created",
                          "idx_experiment_runs_status"})

    def test_existing_rows_are_untouched(self) -> None:
        _insert_definition(self.path, "sid-1", "Alpha")
        self.before_counts = _counts(self.path)
        self.before_digest = _digest(self.path)
        _upgrade_to(self.path, 10)
        self.assertEqual(_counts(self.path), self.before_counts)
        self.assertEqual(_digest(self.path), self.before_digest)

    def test_no_backfill_happens(self) -> None:
        _insert_definition(self.path, "sid-1", "Alpha")
        _upgrade_to(self.path, 10)
        conn = sqlite3.connect(str(self.path))
        try:
            rows = conn.execute(
                "SELECT COUNT(*) FROM research_experiments").fetchone()[0]
            variants = conn.execute(
                "SELECT COUNT(*) FROM research_experiment_runs").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, 0)
        self.assertEqual(variants, 0)

    def test_rerun_is_idempotent(self) -> None:
        _upgrade_to(self.path, 10)
        once = _counts(self.path)
        _upgrade_to(self.path, 10)
        self.assertEqual(_version(self.path), 10)
        self.assertEqual(_counts(self.path), once)

    def test_the_variant_primary_key_is_composite(self) -> None:
        _upgrade_to(self.path, 10)
        conn = sqlite3.connect(str(self.path))
        try:
            conn.execute(
                """
                INSERT INTO research_experiment_runs
                    (experiment_id, variant_no, params_json, spec_json,
                     status, created_at)
                VALUES ('e1', 1, '{}', '{}', 'pending',
                        '2026-11-27T00:00:00+00:00')
                """)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO research_experiment_runs
                        (experiment_id, variant_no, params_json, spec_json,
                         status, created_at)
                    VALUES ('e1', 1, '{}', '{}', 'pending',
                            '2026-11-27T00:00:00+00:00')
                    """)
        finally:
            conn.close()

    def test_migration_is_registered(self) -> None:
        registered = dict(MIGRATIONS)
        self.assertIs(registered[10], MIGRATION_010)
        self.assertEqual(max(registered), 13)


class Migration010FaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "rollback.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 9)

    def test_a_failure_rolls_the_whole_migration_back(self) -> None:
        calls = {"n": 0}

        def boom() -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("injected failure")

        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        try:
            with self.assertRaises(Exception):
                initialise(conn, _statement_hook=boom)
        finally:
            conn.close()
        self.assertEqual(_version(self.path), 9)
        self.assertNotIn("research_experiments", _tables(self.path))
        _upgrade_to(self.path, 10)
        self.assertEqual(_version(self.path), 10)


class Migration010FreshDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reaches_ten(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            original = connection_mod.MIGRATIONS
            connection_mod.MIGRATIONS = [
                (v, sql) for v, sql in original if v <= 10
            ]
            try:
                initialise(conn)
            finally:
                connection_mod.MIGRATIONS = original
        finally:
            conn.close()
        self.assertEqual(_version(path), 10)
        self.assertIn("research_experiments", _tables(path))
        self.assertIn("idx_experiments_created", _indexes(path))


if __name__ == "__main__":
    unittest.main()
