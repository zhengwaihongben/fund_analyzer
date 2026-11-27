# -*- coding: utf-8 -*-
"""G2: run-to-version linking and the runtime snapshot accessor."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from fa.application import strategies as strategies_service
from fa.application import strategy_runs
from fa.application.backtesting import run_strategy
from fa.backtesting.runner import run_id_for
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec


class RunLinkingTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "runs.db"
        repo = Repository(self.db)
        self.addCleanup(repo.close)
        self.store = build_store(repo, days=60)
        self.spec = make_spec(self.store, sessions=40, drift_threshold=0.0)

    def test_run_strategy_passes_the_version_id_through(self) -> None:
        result = run_strategy(self.spec, self.db, strategy_version_id="vid-9")
        self.assertTrue(result.created)
        self.assertEqual(result.run.strategy_version_id, "vid-9")

    def test_run_saved_version_links_the_stored_version(self) -> None:
        saved = strategies_service.create_strategy(
            self.spec, "Linked", repository_path=self.db, note="v1")
        result = strategy_runs.run_saved_version(
            saved.current_version_id, repository_path=self.db)
        self.assertTrue(result.created)
        self.assertEqual(result.run.strategy_version_id, saved.current_version_id)

    def test_reuse_does_not_rewrite_the_existing_version_link(self) -> None:
        first = run_strategy(self.spec, self.db, strategy_version_id="vid-1")
        self.assertTrue(first.created)
        second = run_strategy(self.spec, self.db, strategy_version_id="vid-2")
        self.assertFalse(second.created)
        # The stored run keeps the FIRST version it was created with.
        self.assertEqual(second.run.strategy_version_id, "vid-1")

    def test_version_id_does_not_change_the_run_identity(self) -> None:
        plain = run_strategy(self.spec, self.db, strategy_version_id=None)
        versioned = run_strategy(self.spec, self.db, strategy_version_id="vid-x")
        self.assertEqual(plain.run.run_id, versioned.run.run_id)
        self.assertEqual(plain.run.data_fingerprint,
                         versioned.run.data_fingerprint)

    def test_old_runs_load_with_a_null_version(self) -> None:
        result = run_strategy(self.spec, self.db, strategy_version_id=None)
        self.assertIsNone(result.run.strategy_version_id)


class RuntimeSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "runtime.db"
        repo = Repository(self.db)
        self.addCleanup(repo.close)
        self.store = build_store(repo, days=60)
        self.spec = make_spec(self.store, sessions=40, drift_threshold=0.0)

    def test_runtime_snapshot_returns_exactly_the_five_keys(self) -> None:
        result = run_strategy(self.spec, self.db)
        snapshot = strategy_runs.runtime_snapshot(result.run)
        self.assertEqual(
            set(snapshot),
            {"fractional_shares", "decision_lag_minutes",
             "execution_lag_sessions", "risk_free_rate", "costs"})

    def test_runtime_snapshot_is_empty_without_a_runtime_block(self) -> None:
        # A bare run object with a spec_json lacking "runtime".
        from fa.backtesting.models import BacktestRun
        from types import SimpleNamespace
        run = SimpleNamespace(
            spec_json='{"spec_id": "x", "initial_capital": 1.0}')
        self.assertEqual(strategy_runs.runtime_snapshot(run), {})


if __name__ == "__main__":
    unittest.main()
