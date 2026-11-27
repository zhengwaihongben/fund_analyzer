# -*- coding: utf-8 -*-
"""F2 / Migration 005: the two event tables are additive and idempotent."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.schema import MIGRATION_005, MIGRATIONS

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

NEW_TABLES = ("strategy_backtest_rebalances", "strategy_backtest_orders")
COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity")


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
class Migration005OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "baseline.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 4)
        self.before_counts = _counts(self.path)
        self.before_tables = _tables(self.path)
        self.baseline_hash = hashlib.sha256(BASELINE_DB.read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self.assertEqual(hashlib.sha256(BASELINE_DB.read_bytes()).hexdigest(),
                         self.baseline_hash, "frozen baseline 被修改了")

    def test_version_goes_from_four_to_five(self) -> None:
        self.assertEqual(_version(self.path), 4)
        _upgrade_to(self.path, 5)
        self.assertEqual(_version(self.path), 5)

    def test_new_tables_have_the_documented_columns(self) -> None:
        _upgrade_to(self.path, 5)
        self.assertEqual(
            _columns(self.path, "strategy_backtest_rebalances"),
            ["run_id", "seq", "session", "execution_session", "status",
             "decision_instant", "equity_base", "cash_base", "drift",
             "target_weights_json", "orders_attempted", "orders_executed",
             "orders_skipped", "note"])
        self.assertEqual(
            _columns(self.path, "strategy_backtest_orders"),
            ["run_id", "seq", "session", "ticker", "side", "status",
             "target_weight", "target_value_base", "delta_value_base",
             "requested_quantity", "executed_quantity", "price_local",
             "price_source", "fx_rate", "fx_source", "gross_base", "costs_base",
             "note"])

    def test_new_indexes_exist(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 5)
        self.assertEqual(_indexes(self.path) - before,
                         {"idx_bt_rebalances_session", "idx_bt_orders_session"})

    def test_existing_data_is_untouched(self) -> None:
        _upgrade_to(self.path, 5)
        self.assertEqual(_counts(self.path), self.before_counts)
        for name in NEW_TABLES:
            self.assertNotIn(name, self.before_tables)
            self.assertIn(name, _tables(self.path))

    def test_rerun_is_idempotent(self) -> None:
        _upgrade_to(self.path, 5)
        first = _counts(self.path)
        _upgrade_to(self.path, 5)
        self.assertEqual(_version(self.path), 5)
        self.assertEqual(_counts(self.path), first)

    def test_failure_rolls_back_and_a_retry_lands(self) -> None:
        original = list(connection_mod.MIGRATIONS)

        def boom(_statement: str) -> None:
            raise RuntimeError("injected failure")

        try:
            connection_mod.MIGRATIONS[:] = [(v, sql) for v, sql in original
                                            if v <= 5]
            conn = sqlite3.connect(str(self.path))
            try:
                conn.row_factory = sqlite3.Row
                with self.assertRaises(Exception):
                    initialise(conn, _statement_hook=boom)
            finally:
                conn.close()
        finally:
            connection_mod.MIGRATIONS[:] = original
        self.assertEqual(_version(self.path), 4)
        self.assertNotIn("strategy_backtest_rebalances", _tables(self.path))

        _upgrade_to(self.path, 5)
        self.assertEqual(_version(self.path), 5)
        self.assertIn("strategy_backtest_rebalances", _tables(self.path))

    def test_fresh_database_reaches_five(self) -> None:
        fresh = Path(self._tmp.name) / "fresh.db"
        original = list(connection_mod.MIGRATIONS)
        conn = sqlite3.connect(str(fresh))
        try:
            conn.row_factory = sqlite3.Row
            # Scoped to Migration 005: later migrations (006) belong to their own
            # test file and must not change what this one asserts.
            try:
                connection_mod.MIGRATIONS[:] = [(v, sql) for v, sql in original
                                                if v <= 5]
                self.assertEqual(initialise(conn), 5)
            finally:
                connection_mod.MIGRATIONS[:] = original
        finally:
            conn.close()
        for name in NEW_TABLES:
            self.assertIn(name, _tables(fresh))


class Migration005StatementTests(unittest.TestCase):
    def test_migration_is_registered(self) -> None:
        self.assertEqual(dict(MIGRATIONS).get(5), MIGRATION_005)

    def test_migration_only_adds(self) -> None:
        lowered = MIGRATION_005.lower()
        self.assertNotIn("drop table", lowered)
        self.assertNotIn("alter table", lowered)
        self.assertNotIn("delete from", lowered)
        self.assertNotIn("update ", lowered)
        for name in NEW_TABLES:
            self.assertIn(f"create table if not exists {name}", lowered)


class LegacyRunCompatibilityTests(unittest.TestCase):
    """F2-A18: a run written before Migration 005 loads with empty events.

    The pre-005 state is reconstructed after the fact: the run is written at
    version 5, then the two event tables are dropped and the schema version is
    rewound to 4.  Re-opening the database re-applies Migration 005 exactly as
    an old installation would, and the stored run must still load — with
    trades and equity intact and no events.
    """

    def setUp(self) -> None:
        from fa.backtesting import RebalanceRule, run_backtest
        from fa.data.database.repository import Repository
        from tests.fixtures.backtesting import NOW, build_store, make_spec

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "legacy.db"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=40)
            spec = make_spec(store, sessions=40, drift_threshold=0.0)
            self.run, _ = run_backtest(spec, repository, now=NOW)
            self.assertNotEqual(self.run.orders, tuple())
        finally:
            repository.close()

        conn = sqlite3.connect(str(self.path))
        try:
            with conn:
                conn.execute("DROP TABLE strategy_backtest_rebalances")
                conn.execute("DROP TABLE strategy_backtest_orders")
                # Remove the artefacts of migrations 007–009 so re-upgrading
                # below re-creates them cleanly (no duplicate ALTER columns).
                conn.execute("DROP TABLE IF EXISTS strategy_versions")
                conn.execute("DROP TABLE IF EXISTS data_update_runs")
                conn.execute("DROP TABLE IF EXISTS strategy_definitions")
                conn.execute(
                    "ALTER TABLE strategy_backtest_runs "
                    "DROP COLUMN strategy_version_id")
                conn.execute("DELETE FROM schema_version WHERE version = 5")
                conn.execute("DELETE FROM schema_version WHERE version >= 6")
        finally:
            conn.close()
        self.assertEqual(_version(self.path), 4)

    def test_the_upgrade_keeps_the_run_and_loads_empty_events(self) -> None:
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
        self.assertEqual(len(stored.trades), len(self.run.trades))
        self.assertEqual(len(stored.equity_curve), len(self.run.equity_curve))
        self.assertEqual(stored.rebalances, tuple())
        self.assertEqual(stored.orders, tuple())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
