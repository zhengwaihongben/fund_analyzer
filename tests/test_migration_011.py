# -*- coding: utf-8 -*-
"""G4 Migration 011: walk-forward validation studies.

Every test copies the frozen v2.2.3 baseline, upgrades it to v10 (the state the
production database reaches after G3), then applies Migration 011 and asserts the
three new tables and two indexes appear, 001–010 data is untouched, no backfill
happens, and a failure mid-migration rolls the whole thing back.
"""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import connection as connection_mod
from fa.data.database.connection import initialise
from fa.data.database.schema import MIGRATION_011, MIGRATIONS, SCHEMA_VERSION

BASELINE_DB = (Path(__file__).resolve().parent.parent / "docs" / "development"
               / "v2.2.3_baseline" / "database_backup.db")

COUNTED = ("market_prices", "fx_rates", "official_nav", "holdings_snapshots",
           "estimation_runs", "estimation_results", "price_revisions",
           "fx_revisions", "strategy_backtest_runs", "strategy_backtest_metrics",
           "strategy_backtest_trades", "strategy_backtest_equity",
           "strategy_backtest_rebalances", "strategy_backtest_orders",
           "strategy_backtest_quality", "strategy_definitions",
           "strategy_versions", "data_update_runs", "research_experiments",
           "research_experiment_runs")

STUDY_COLUMNS = [
    "study_id", "name", "base_strategy_id", "base_version_id",
    "base_spec_json", "config_json", "parameter_space_json", "start_date",
    "end_date", "benchmark", "selection_metric", "status", "created_at",
    "started_at", "finished_at", "summary_json",
]

FOLD_COLUMNS = [
    "study_id", "fold_no", "train_start", "train_end", "test_start", "test_end",
    "status", "selected_params_json", "selected_trial_no", "is_run_id",
    "oos_run_id", "is_metrics_json", "oos_metrics_json", "coverage_json",
    "significance_json", "error", "created_at", "finished_at",
]

TRIAL_COLUMNS = [
    "study_id", "fold_no", "trial_no", "params_json", "spec_json", "status",
    "run_id", "metrics_json", "error", "created_at", "finished_at",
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
                hash_.update(b"<missing>")
                continue
            for row in rows:
                hash_.update(repr(tuple(row)).encode("utf-8"))
        return hash_.hexdigest()
    finally:
        conn.close()


class Migration011OnBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "mig.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 10)
        self.before_counts = _counts(self.path)
        self.before_digest = _digest(self.path)
        self.before_version = _version(self.path)

    def test_version_goes_from_ten_to_eleven(self) -> None:
        _upgrade_to(self.path, 11)
        self.assertEqual(self.before_version, 10)
        self.assertEqual(_version(self.path), 11)
        self.assertEqual(SCHEMA_VERSION, 11)

    def test_the_three_tables_and_their_columns_appear(self) -> None:
        _upgrade_to(self.path, 11)
        available = _tables(self.path)
        for name in ("validation_studies", "validation_folds",
                     "validation_trials"):
            self.assertIn(name, available)
        self.assertEqual(_columns(self.path, "validation_studies"),
                         STUDY_COLUMNS)
        self.assertEqual(_columns(self.path, "validation_folds"),
                         FOLD_COLUMNS)
        self.assertEqual(_columns(self.path, "validation_trials"),
                         TRIAL_COLUMNS)

    def test_only_two_indexes_are_added(self) -> None:
        before = _indexes(self.path)
        _upgrade_to(self.path, 11)
        self.assertEqual(_indexes(self.path) - before,
                         {"idx_validation_studies_created",
                          "idx_validation_folds_status"})

    def test_existing_rows_are_untouched(self) -> None:
        _upgrade_to(self.path, 11)
        self.assertEqual(_counts(self.path), self.before_counts)
        self.assertEqual(_digest(self.path), self.before_digest)

    def test_no_backfill_happens(self) -> None:
        _upgrade_to(self.path, 11)
        conn = sqlite3.connect(str(self.path))
        try:
            studies = conn.execute(
                "SELECT COUNT(*) FROM validation_studies").fetchone()[0]
            folds = conn.execute(
                "SELECT COUNT(*) FROM validation_folds").fetchone()[0]
            trials = conn.execute(
                "SELECT COUNT(*) FROM validation_trials").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual((studies, folds, trials), (0, 0, 0))

    def test_rerun_is_idempotent(self) -> None:
        _upgrade_to(self.path, 11)
        once = _counts(self.path)
        _upgrade_to(self.path, 11)
        self.assertEqual(_version(self.path), 11)
        self.assertEqual(_counts(self.path), once)

    def test_the_composite_primary_keys_hold(self) -> None:
        _upgrade_to(self.path, 11)
        conn = sqlite3.connect(str(self.path))
        try:
            conn.execute(
                """
                INSERT INTO validation_folds
                    (study_id, fold_no, train_start, train_end, test_start,
                     test_end, status, created_at)
                VALUES ('s1', 1, '2025-01-06', '2025-02-03', '2025-02-04',
                        '2025-03-03', 'pending', '2026-11-27T00:00:00+00:00')
                """)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO validation_folds
                        (study_id, fold_no, train_start, train_end, test_start,
                         test_end, status, created_at)
                    VALUES ('s1', 1, '2025-01-06', '2025-02-03', '2025-02-04',
                            '2025-03-03', 'pending',
                            '2026-11-27T00:00:00+00:00')
                    """)
            conn.execute(
                """
                INSERT INTO validation_folds
                    (study_id, fold_no, train_start, train_end, test_start,
                     test_end, status, created_at)
                VALUES ('s2', 1, '2025-01-06', '2025-02-03', '2025-02-04',
                        '2025-03-03', 'pending', '2026-11-27T00:00:00+00:00')
                """)
        finally:
            conn.close()

    def test_registration_is_last(self) -> None:
        registered = dict(MIGRATIONS)
        self.assertIs(registered.get(11), MIGRATION_011)
        self.assertEqual(max(registered), 11)


class Migration011FaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "rollback.db"
        self.path.write_bytes(BASELINE_DB.read_bytes())
        _upgrade_to(self.path, 10)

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
        self.assertEqual(_version(self.path), 10)
        self.assertNotIn("validation_studies", _tables(self.path))
        _upgrade_to(self.path, 11)
        self.assertEqual(_version(self.path), 11)


class Migration011FreshDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reaches_eleven(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fresh.db"
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            original = connection_mod.MIGRATIONS
            connection_mod.MIGRATIONS = [
                (v, sql) for v, sql in original if v <= 11
            ]
            try:
                initialise(conn)
            finally:
                connection_mod.MIGRATIONS = original
        finally:
            conn.close()
        self.assertEqual(_version(path), 11)
        self.assertIn("validation_studies", _tables(path))
        self.assertIn("idx_validation_studies_created", _indexes(path))


if __name__ == "__main__":
    unittest.main()
