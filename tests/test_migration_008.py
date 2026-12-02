# -*- coding: utf-8 -*-
"""G1 / Migration 008: ``data_update_runs`` is additive and logged atomically."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.repository import Repository
from fa.data.database.schema import MIGRATION_008, MIGRATIONS, SCHEMA_VERSION

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity",
           "strategy_backtest_rebalances", "strategy_backtest_orders",
           "strategy_backtest_quality", "strategy_definitions")

NEW_COLUMNS = ["update_id", "kind", "mode", "status", "requested_at",
               "finished_at", "tickers_json", "currencies_json",
               "benchmarks_json", "window_start", "window_end", "inserted",
               "updated", "revisions", "skipped_json", "errors_json",
               "messages_json"]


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
        return int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0])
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
                out[name] = int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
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
                rows = conn.execute(f"SELECT * FROM {name} ORDER BY 1, 2").fetchall()
            except sqlite3.Error:
                continue
            hash_.update(name.encode())
            for row in rows:
                hash_.update(repr(row).encode())
        return hash_.hexdigest()
    finally:
        conn.close()


def _record(**overrides) -> dict:
    payload = {
        "update_id": "run-1",
        "kind": "mixed",
        "mode": "missing",
        "status": "completed",
        "requested_at": datetime(2026, 11, 27, 1, 2, tzinfo=timezone.utc),
        "finished_at": datetime(2026, 11, 27, 1, 3, tzinfo=timezone.utc),
        "tickers": ["LLY", "AZN"],
        "currencies": ["USD", "GBP"],
        "benchmarks": [".NDX"],
        "window_start": "2024-06-15",
        "window_end": "2026-11-24",
        "inserted": 5,
        "updated": 2,
        "revisions": 1,
        "skipped": {"TMO": "timeout"},
        "errors": ["TMO：下載失敗（timeout）"],
        "messages": ["價格：新增 5、更新 2、revision 1"],
    }
    payload.update(overrides)
    return payload


@unittest.skipUnless(BASELINE_DB.exists(), "frozen baseline database is missing")
class Migration008OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "baseline.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 7)
        self.before_counts = _counts(self.path)
        self.before_digest = _digest(self.path)
        self.before_version = _version(self.path)

    def test_version_goes_from_seven_to_eight(self) -> None:
        _upgrade_to(self.path, 8)
        self.assertEqual(self.before_version, 7)
        self.assertEqual(_version(self.path), 8)
        self.assertEqual(SCHEMA_VERSION, 14)

    def test_only_the_documented_table_and_columns_appear(self) -> None:
        self.assertNotIn("data_update_runs", _tables(self.path))
        _upgrade_to(self.path, 8)
        self.assertIn("data_update_runs", _tables(self.path))
        self.assertEqual(_columns(self.path, "data_update_runs"), NEW_COLUMNS)

    def test_only_one_new_index_is_added(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 8)
        self.assertEqual(_indexes(self.path) - before, {"idx_data_update_runs_requested"})

    def test_existing_rows_are_untouched(self) -> None:
        _upgrade_to(self.path, 8)
        self.assertEqual(_counts(self.path), self.before_counts)
        self.assertEqual(_digest(self.path), self.before_digest)

    def test_rerun_is_idempotent(self) -> None:
        _upgrade_to(self.path, 8)
        once = _counts(self.path)
        _upgrade_to(self.path, 8)
        self.assertEqual(_version(self.path), 8)
        self.assertEqual(_counts(self.path), once)

    def test_migration_is_registered(self) -> None:
        registered = dict(MIGRATIONS)
        self.assertIs(registered[8], MIGRATION_008)
        self.assertEqual(max(registered), 14)

    def test_sql_only_creates(self) -> None:
        upper = MIGRATION_008.upper()
        for forbidden in ("DROP ", "DELETE ", "UPDATE ", "ALTER "):
            self.assertNotIn(forbidden, upper)

    def test_repository_round_trip_and_limit_clamp(self) -> None:
        _upgrade_to(self.path, 8)
        repository = Repository(self.path)
        try:
            repository.save_data_update_run(_record())
            repository.save_data_update_run(_record(update_id="run-2", status="partial",
                                                     skipped={}))
            self.assertEqual(repository.count_data_update_runs(), 2)
            rows = repository.list_data_update_runs(limit=1)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["update_id"], "run-2")  # newest first
            self.assertEqual(rows[0]["status"], "partial")
            self.assertEqual(rows[0]["skipped_json"], {})
            self.assertEqual(rows[0]["tickers_json"], ["LLY", "AZN"])
            self.assertEqual(repository.list_data_update_runs(limit=0), rows[:1])
            self.assertEqual(len(repository.list_data_update_runs(limit=500)), 2)
            full = repository.list_data_update_runs(limit=2)[-1]
            self.assertEqual(full["inserted"], 5)
            self.assertEqual(full["skipped_json"], {"TMO": "timeout"})
            self.assertEqual(full["errors_json"], ["TMO：下載失敗（timeout）"])
            self.assertIsNotNone(full["requested_at"])
            self.assertIsNotNone(full["finished_at"])
        finally:
            repository.close()

    def test_invalid_records_are_rejected(self) -> None:
        _upgrade_to(self.path, 8)
        repository = Repository(self.path)
        try:
            for bad in (
                _record(update_id=""),
                _record(kind="weather"),
                _record(mode="guess"),
                _record(status="great"),
                _record(requested_at="2026-11-27"),
            ):
                with self.subTest(record=bad):
                    with self.assertRaises(Exception):
                        repository.save_data_update_run(bad)
            self.assertEqual(repository.count_data_update_runs(), 0)
        finally:
            repository.close()


@unittest.skipUnless(BASELINE_DB.exists(), "frozen baseline database is missing")
class Migration008FaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "rollback.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 7)

    def test_a_failure_rolls_the_migration_back(self) -> None:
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
        self.assertEqual(_version(self.path), 7)
        self.assertNotIn("data_update_runs", _tables(self.path))
        _upgrade_to(self.path, 8)
        self.assertEqual(_version(self.path), 8)


class Migration008FreshDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reaches_eight(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        original = list(connection_mod.MIGRATIONS)
        try:
            # Migration 009 (strategy versions) has its own suite and must not
            # change what this file asserts.
            connection_mod.MIGRATIONS[:] = [
                (v, sql) for v, sql in original if v <= 8
            ]
            conn = sqlite3.connect(str(path))
            conn.row_factory = sqlite3.Row
            try:
                initialise(conn)
            finally:
                conn.close()
        finally:
            connection_mod.MIGRATIONS[:] = original
        self.assertEqual(_version(path), 8)
        self.assertIn("data_update_runs", _tables(path))
        self.assertIn("idx_data_update_runs_requested", _indexes(path))


if __name__ == "__main__":
    unittest.main()
