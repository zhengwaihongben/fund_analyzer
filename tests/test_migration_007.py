# -*- coding: utf-8 -*-
"""F6 / Migration 007: ``strategy_definitions`` is additive and idempotent."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.schema import MIGRATION_007, MIGRATIONS, SCHEMA_VERSION

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity",
           "strategy_backtest_rebalances", "strategy_backtest_orders",
           "strategy_backtest_quality")

NEW_COLUMNS = ["strategy_id", "name", "description", "spec_json",
               "created_at", "updated_at"]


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


def _digest(path: Path) -> str:
    """Stable hash over every ``strategy_backtest_*`` row, ordered by PK."""
    conn = sqlite3.connect(str(path))
    try:
        hash_ = hashlib.sha256()
        for name in COUNTED:
            if not name.startswith("strategy_backtest_"):
                continue
            try:
                rows = conn.execute(f"SELECT * FROM {name} ORDER BY 1, 2").fetchall()
            except sqlite3.Error:
                continue
            hash_.update(name.encode())
            for row in rows:
                hash_.update(repr(row).encode())
        return hash_.hexdigest()
    finally:
        conn.close()


@unittest.skipUnless(BASELINE_DB.exists(), "frozen baseline database is missing")
class Migration007OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "baseline.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 6)
        self.before_counts = _counts(self.path)
        self.before_digest = _digest(self.path)
        self.before_version = _version(self.path)

    def test_version_goes_from_six_to_seven(self) -> None:
        _upgrade_to(self.path, 7)
        self.assertEqual(self.before_version, 6)
        self.assertEqual(_version(self.path), 7)
        self.assertEqual(SCHEMA_VERSION, 12)

    def test_only_the_documented_table_and_columns_appear(self) -> None:
        self.assertNotIn("strategy_definitions", _tables(self.path))
        _upgrade_to(self.path, 7)
        self.assertIn("strategy_definitions", _tables(self.path))
        self.assertEqual(_columns(self.path, "strategy_definitions"), NEW_COLUMNS)

    def test_only_one_new_index_is_added(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 7)
        self.assertEqual(_indexes(self.path) - before,
                         {"idx_strategy_definitions_updated"})

    def test_existing_backtest_data_is_untouched(self) -> None:
        _upgrade_to(self.path, 7)
        self.assertEqual(_counts(self.path), self.before_counts)
        self.assertEqual(_digest(self.path), self.before_digest)

    def test_name_uniqueness_is_ascii_case_insensitive(self) -> None:
        _upgrade_to(self.path, 7)
        conn = sqlite3.connect(str(self.path))
        try:
            with conn:
                conn.execute(
                    "INSERT INTO strategy_definitions VALUES (?,?,?,?,?,?)",
                    ("a" * 32, "Alpha", "", "{}",
                     "2026-11-25T00:00:00+00:00", "2026-11-25T00:00:00+00:00"))
            with self.assertRaises(sqlite3.IntegrityError):
                with conn:
                    conn.execute(
                        "INSERT INTO strategy_definitions VALUES (?,?,?,?,?,?)",
                        ("b" * 32, "alpha", "", "{}",
                         "2026-11-25T00:00:00+00:00", "2026-11-25T00:00:00+00:00"))
        finally:
            conn.close()

    def test_rerun_is_idempotent(self) -> None:
        _upgrade_to(self.path, 7)
        once = _counts(self.path)
        _upgrade_to(self.path, 7)
        self.assertEqual(_version(self.path), 7)
        self.assertEqual(_counts(self.path), once)

    def test_migration_is_registered(self) -> None:
        registered = dict(MIGRATIONS)
        self.assertIs(registered[7], MIGRATION_007)
        self.assertEqual(max(registered), 12)

    def test_sql_only_creates(self) -> None:
        upper = MIGRATION_007.upper()
        for forbidden in ("DROP ", "DELETE ", "UPDATE ", "ALTER "):
            self.assertNotIn(forbidden, upper)


class Migration007FaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "rollback.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 6)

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
        self.assertEqual(_version(self.path), 6)
        self.assertNotIn("strategy_definitions", _tables(self.path))
        _upgrade_to(self.path, 7)
        self.assertEqual(_version(self.path), 7)


class Migration007FreshDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reaches_seven(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        original = list(connection_mod.MIGRATIONS)
        try:
            # Later migrations (008) must not change what this file asserts;
            # Migration 008 has its own suite.
            connection_mod.MIGRATIONS[:] = [
                (v, sql) for v, sql in original if v <= 7
            ]
            conn = sqlite3.connect(str(path))
            conn.row_factory = sqlite3.Row
            try:
                initialise(conn)
            finally:
                conn.close()
        finally:
            connection_mod.MIGRATIONS[:] = original
        self.assertEqual(_version(path), 7)
        self.assertIn("strategy_definitions", _tables(path))
        self.assertIn("idx_strategy_definitions_updated", _indexes(path))


if __name__ == "__main__":
    unittest.main()
