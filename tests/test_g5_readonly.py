"""G5 B1: viewers must never write — or migrate — the database they open."""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.application import backtesting as backtesting_service
from fa.application import experiments as experiment_service
from fa.application import reporting as reporting_service
from fa.application import research_reports
from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.backtesting.models import Weighting
from fa.data.database.connection import (
    DatabaseError,
    DatabaseUpgradeRequired,
    _read_only_uri,
)
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _checkpoint(path: Path) -> None:
    """Fold the WAL into the main file so a hash reflects the stored data."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        side = Path(str(path) + suffix)
        if side.exists():
            side.unlink()


def _counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(path))
    try:
        return {
            name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("strategy_backtest_runs", "market_prices",
                         "research_experiments", "validation_studies")
        }
    finally:
        conn.close()


def _demote_to_schema(path: Path, version: int) -> None:
    """Pretend an older build wrote this file (no migration is run)."""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("DELETE FROM schema_version WHERE version > ?", (version,))
        conn.execute(
            "INSERT OR REPLACE INTO schema_version (version, applied_at) "
            "VALUES (?, '2026-01-01T00:00:00')", (version,))
        conn.commit()
    finally:
        conn.close()


class _Case(unittest.TestCase):
    """A temporary database with two runs, one experiment and one study."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "g5.db"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=160)
            self.spec = make_spec(store, sessions=120, drift_threshold=0.0,
                                  weighting=Weighting.FIXED,
                                  target_weights={"LLY": 0.6, "0700": 0.4})
            self.equal_spec = make_spec(store, sessions=120,
                                        drift_threshold=0.0,
                                        weighting=Weighting.EQUAL)
        finally:
            repository.close()
        saved = strategy_service.create_strategy(
            self.spec, "readonly base", repository_path=self.path)
        self.version_id = saved.current_version_id
        self.left = backtesting_service.run_strategy(
            self.spec, repository_path=self.path).run
        self.right = backtesting_service.run_strategy(
            self.equal_spec, repository_path=self.path).run
        self.experiment = experiment_service.create_experiment(
            experiment_service.ExperimentDefinition(
                name="readonly sweep", objective="read-only sweep",
                base_version_id=self.version_id,
                evaluation_start=self.spec.start, evaluation_end=self.spec.end,
                parameter_space=(experiment_service.ParameterAxis(
                    name="drift_threshold", values=(0.0, 0.05)),),
                selection_metric="sharpe", max_runs=4),
            repository_path=self.path)
        self.study = validation_service.create_validation_study(
            {
                "name": "readonly study",
                "base_version_id": self.version_id,
                "start": self.spec.start,
                "end": self.spec.end,
                "parameter_space": [{"name": "drift_threshold",
                                     "values": [0.0]}],
                "config": {"train_sessions": 40, "test_sessions": 10,
                           "step_sessions": 10, "min_train_sessions": 20,
                           "min_test_sessions": 5},
            },
            repository_path=self.path)
        _checkpoint(self.path)


class ReadOnlyConnectionTests(_Case):
    def test_a_path_less_read_only_open_is_refused(self) -> None:
        with self.assertRaises(DatabaseError):
            Repository(None, read_only=True)

    def test_an_older_schema_is_refused_instead_of_migrated(self) -> None:
        _demote_to_schema(self.path, 7)
        before = _digest(self.path)
        with self.assertRaises(DatabaseUpgradeRequired) as caught:
            Repository(self.path, read_only=True)
        self.assertIn("尚未升級", str(caught.exception))
        self.assertEqual(_digest(self.path), before)
        conn = sqlite3.connect(str(self.path))
        try:
            version = conn.execute(
                "SELECT MAX(version) FROM schema_version").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(version, 7)

    def test_reading_through_a_read_only_repository_changes_nothing(self) -> None:
        before = _digest(self.path)
        counts = _counts(self.path)
        repository = Repository(self.path, read_only=True)
        try:
            run = repository.load_backtest_run(self.left.run_id)
        finally:
            repository.close()
        self.assertIsNotNone(run)
        self.assertEqual(_digest(self.path), before)
        self.assertEqual(_counts(self.path), counts)

    def test_an_os_read_only_file_can_still_be_read(self) -> None:
        """Proves the OS-level ``mode=ro`` open, not just ``query_only``.

        The copy is stripped of its write permission first; a connection opened
        read-write (or one that needs a ``-shm``) would fail here.
        """
        read_only_copy = self.path.parent / "readonly_copy.db"
        read_only_copy.write_bytes(self.path.read_bytes())
        _checkpoint(read_only_copy)
        mode = read_only_copy.stat().st_mode
        read_only_copy.chmod(mode & ~0o222)
        try:
            repository = Repository(read_only_copy, read_only=True)
            try:
                run = repository.load_backtest_run(self.left.run_id)
            finally:
                repository.close()
            self.assertIsNotNone(run)
            with self.assertRaises(sqlite3.OperationalError):
                write = sqlite3.connect(_read_only_uri(read_only_copy), uri=True)
                try:
                    write.execute("CREATE TABLE should_fail (x INTEGER)")
                finally:
                    write.close()
        finally:
            read_only_copy.chmod(mode)


class ComparisonTests(_Case):
    def test_comparison_requires_an_explicit_path(self) -> None:
        with self.assertRaises(ValueError):
            reporting_service.compare_backtest_runs(
                self.left.run_id, self.right.run_id, repository_path=None)

    def test_comparison_leaves_the_file_untouched(self) -> None:
        before = _digest(self.path)
        counts = _counts(self.path)
        comparison = reporting_service.compare_backtest_runs(
            self.left.run_id, self.right.run_id, repository_path=self.path)
        self.assertTrue(comparison.metrics)
        self.assertEqual(_digest(self.path), before)
        self.assertEqual(_counts(self.path), counts)

    def test_load_run_read_only_needs_a_path(self) -> None:
        with self.assertRaises(ValueError):
            backtesting_service.load_run(self.left.run_id, read_only=True)


class ExportTests(_Case):
    def test_export_requires_an_explicit_path(self) -> None:
        with self.assertRaises(research_reports.ResearchReportError):
            research_reports.export_experiment_report(self.experiment.experiment_id)

    def test_export_reads_without_writing(self) -> None:
        target = Path(self._tmp.name) / "out"
        before = _digest(self.path)
        counts = _counts(self.path)
        path = research_reports.export_experiment_report(
            self.experiment.experiment_id, repository_path=self.path,
            target_dir=target)
        self.assertTrue(path.exists())
        self.assertIn("Research Objective", path.read_text(encoding="utf-8"))
        self.assertEqual(_digest(self.path), before)
        self.assertEqual(_counts(self.path), counts)

    def test_validation_export_without_a_named_experiment_says_so(self) -> None:
        target = Path(self._tmp.name) / "out"
        path = research_reports.export_validation_report(
            self.study.study_id, repository_path=self.path, target_dir=target)
        text = path.read_text(encoding="utf-8")
        self.assertIn("未連結敏感度實驗。", text)

    def test_validation_export_rejects_an_unknown_sensitivity_experiment(self) -> None:
        target = Path(self._tmp.name) / "out"
        with self.assertRaises(research_reports.ResearchReportError):
            research_reports.export_validation_report(
                self.study.study_id, repository_path=self.path,
                target_dir=target,
                sensitivity_experiment_id="no-such-experiment")


if __name__ == "__main__":
    unittest.main()
