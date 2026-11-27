# -*- coding: utf-8 -*-
"""F3 / Migration 006: the quality table is additive, idempotent, rollback-safe."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.schema import MIGRATION_006, MIGRATIONS

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity",
           "strategy_backtest_rebalances", "strategy_backtest_orders")

NEW_COLUMNS = ["run_id", "grade", "score", "price_coverage", "fx_coverage",
               "momentum_coverage", "report_json", "computed_at"]


def _upgrade_to(path: Path, version: int) -> None:
    original = list(connection_mod.MIGRATIONS)
    try:
        connection_mod.MIGRATIONS[:] = [(v, sql) for v, sql in original if v <= version]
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


@unittest.skipUnless(BASELINE_DB.exists(), "frozen baseline database is missing")
class Migration006OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "baseline.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 5)
        self.before_counts = _counts(self.path)
        self.before_tables = _tables(self.path)
        self.baseline_hash = hashlib.sha256(BASELINE_DB.read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self.assertEqual(hashlib.sha256(BASELINE_DB.read_bytes()).hexdigest(),
                         self.baseline_hash, "frozen baseline 被修改了")

    def test_version_goes_from_five_to_six(self) -> None:
        self.assertEqual(_version(self.path), 5)
        _upgrade_to(self.path, 6)
        self.assertEqual(_version(self.path), 6)

    def test_new_table_has_the_documented_columns(self) -> None:
        _upgrade_to(self.path, 6)
        self.assertEqual(_columns(self.path, "strategy_backtest_quality"),
                         NEW_COLUMNS)

    def test_new_index_exists(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 6)
        self.assertEqual(_indexes(self.path) - before, {"idx_bt_quality_grade"})

    def test_existing_rows_are_untouched(self) -> None:
        _upgrade_to(self.path, 6)
        self.assertEqual(_counts(self.path), self.before_counts)
        self.assertNotIn("strategy_backtest_quality", self.before_tables)
        self.assertIn("strategy_backtest_quality", _tables(self.path))

    def test_rerun_is_idempotent(self) -> None:
        _upgrade_to(self.path, 6)
        first = _counts(self.path)
        _upgrade_to(self.path, 6)
        self.assertEqual(_version(self.path), 6)
        self.assertEqual(_counts(self.path), first)

    def test_failure_rolls_back_and_a_retry_lands(self) -> None:
        original = list(connection_mod.MIGRATIONS)

        def boom(_statement: str) -> None:
            raise RuntimeError("injected failure")

        try:
            connection_mod.MIGRATIONS[:] = [(v, sql) for v, sql in original
                                            if v <= 6]
            conn = sqlite3.connect(str(self.path))
            try:
                conn.row_factory = sqlite3.Row
                with self.assertRaises(Exception):
                    initialise(conn, _statement_hook=boom)
            finally:
                conn.close()
        finally:
            connection_mod.MIGRATIONS[:] = original
        self.assertEqual(_version(self.path), 5)
        self.assertNotIn("strategy_backtest_quality", _tables(self.path))

        _upgrade_to(self.path, 6)
        self.assertEqual(_version(self.path), 6)
        self.assertIn("strategy_backtest_quality", _tables(self.path))

    def test_fresh_database_reaches_six(self) -> None:
        fresh = Path(self._tmp.name) / "fresh.db"
        original = list(connection_mod.MIGRATIONS)
        conn = sqlite3.connect(str(fresh))
        try:
            conn.row_factory = sqlite3.Row
            # Scoped to Migration 006: later migrations (007) belong to their
            # own test file and must not change what this one asserts.
            try:
                connection_mod.MIGRATIONS[:] = [
                    (v, sql) for v, sql in original if v <= 6]
                self.assertEqual(initialise(conn), 6)
            finally:
                connection_mod.MIGRATIONS[:] = original
        finally:
            conn.close()
        self.assertIn("strategy_backtest_quality", _tables(fresh))


class Migration006StatementTests(unittest.TestCase):
    def test_migration_is_registered(self) -> None:
        self.assertEqual(dict(MIGRATIONS).get(6), MIGRATION_006)

    def test_migration_only_adds(self) -> None:
        lowered = MIGRATION_006.lower()
        self.assertNotIn("drop table", lowered)
        self.assertNotIn("alter table", lowered)
        self.assertNotIn("delete from", lowered)
        self.assertNotIn("update ", lowered)
        self.assertIn("create table if not exists strategy_backtest_quality", lowered)


class LegacyRunWithoutQualityTests(unittest.TestCase):
    """F3-A11: a run stored before Migration 006 loads with ``quality=None``."""

    def setUp(self) -> None:
        from fa.backtesting import RebalanceRule, run_backtest
        from fa.data.database.repository import Repository
        from tests.fixtures.backtesting import NOW, build_store, make_spec

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "legacy_quality.db"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=40)
            spec = make_spec(store, sessions=40, drift_threshold=0.0)
            self.run, _ = run_backtest(spec, repository, now=NOW)
            self.assertIsNotNone(self.run.quality)
        finally:
            repository.close()

        conn = sqlite3.connect(str(self.path))
        try:
            with conn:
                conn.execute("DROP TABLE strategy_backtest_quality")
                # Remove the artefacts of migrations 007–009 so re-upgrading
                # below re-creates them cleanly (no duplicate ALTER columns).
                conn.execute("DROP TABLE IF EXISTS strategy_versions")
                conn.execute("DROP TABLE IF EXISTS data_update_runs")
                conn.execute("DROP TABLE IF EXISTS strategy_definitions")
                conn.execute(
                    "ALTER TABLE strategy_backtest_runs "
                    "DROP COLUMN strategy_version_id")
                conn.execute("DELETE FROM schema_version WHERE version >= 6")
        finally:
            conn.close()
        self.assertEqual(_version(self.path), 5)

    def test_the_upgrade_keeps_the_run_without_a_quality_record(self) -> None:
        from fa.data.database.repository import Repository

        _upgrade_to(self.path, 6)
        self.assertEqual(_version(self.path), 6)
        repository = Repository(self.path)
        try:
            stored = repository.load_backtest_run(self.run.run_id)
        finally:
            repository.close()
        self.assertIsNotNone(stored)
        self.assertEqual(stored.run_id, self.run.run_id)
        self.assertIsNone(stored.quality)
        self.assertEqual(len(stored.trades), len(self.run.trades))
        self.assertEqual(len(stored.rebalances), len(self.run.rebalances))
        self.assertEqual(len(stored.orders), len(self.run.orders))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
