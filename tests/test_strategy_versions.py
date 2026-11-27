# -*- coding: utf-8 -*-
"""G2: append-only strategy versioning service.

Covers create v1, versioned update, metadata-only update, restore, duplicate,
list/get/compare, delete-with-runs, benchmark normalisation and corrupt rows.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from fa.application import strategies as service
from fa.application.backtesting import spec_to_json
from fa.backtesting.models import (
    COST_MODEL_DEFAULT,
    CostModel,
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)


def _spec(**kwargs) -> StrategySpec:
    base = dict(
        spec_id="stage-c-demo",
        universe=(Instrument("LLY", "US", "USD"), Instrument("0700", "HK", "HKD")),
        weighting=Weighting.EQUAL,
        start=date(2025, 1, 6),
        end=date(2025, 12, 31),
        initial_capital=1_000_000.0,
        rebalance=RebalanceRule(frequency="monthly", anchor=1),
        drift_threshold=0.02,
    )
    base.update(kwargs)
    return StrategySpec(**base)


class VersionCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "versions.db"
        self.spec = _spec()

    def create(self, name="My strategy", spec=None, **kwargs):
        return service.create_strategy(
            spec or self.spec, name, repository_path=self.db, **kwargs)

    def link_run(self, version_id: str, run_id: str = "run-1") -> None:
        conn = sqlite3.connect(str(self.db))
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO strategy_backtest_runs
                        (run_id, spec_id, model_version, start_date, end_date,
                         universe_json, spec_json, costs_json, data_fingerprint,
                         created_at, strategy_version_id)
                    VALUES (?, 's1', '2.3.2', '2025-01-06', '2025-12-31',
                            '[]', '{}', 'null', ?, '2026-11-25T00:00:00+00:00', ?)
                    """,
                    (run_id, "f" * 64, version_id),
                )
        finally:
            conn.close()


class CreateVersionTests(VersionCase):
    def test_create_writes_definition_and_v1(self) -> None:
        saved = self.create(note="first")
        self.assertEqual(saved.current_version_no, 1)
        self.assertIsNotNone(saved.current_version_id)
        versions = service.list_versions(
            saved.strategy_id, repository_path=self.db)
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0].version_no, 1)
        self.assertEqual(versions[0].note, "first")
        self.assertEqual(spec_to_json(versions[0].spec), spec_to_json(self.spec))

    def test_benchmark_is_normalised_on_create(self) -> None:
        saved = self.create(spec=_spec(benchmark="NDX"))
        self.assertEqual(saved.spec.benchmark, ".NDX")
        version = service.list_versions(
            saved.strategy_id, repository_path=self.db)[0]
        self.assertEqual(version.spec.benchmark, ".NDX")


class UpdateVersionTests(VersionCase):
    def test_a_spec_change_appends_v2_and_keeps_v1_intact(self) -> None:
        saved = self.create(note="v1 note")
        changed = _spec(drift_threshold=0.05)
        updated = service.update_strategy(
            saved.strategy_id, changed, note="v2 note", repository_path=self.db)
        self.assertEqual(updated.current_version_no, 2)
        versions = service.list_versions(
            saved.strategy_id, repository_path=self.db)
        self.assertEqual([v.version_no for v in versions], [1, 2])
        self.assertEqual(versions[0].spec.drift_threshold, 0.02)
        self.assertEqual(versions[0].note, "v1 note")
        self.assertEqual(versions[1].spec.drift_threshold, 0.05)
        self.assertEqual(versions[1].note, "v2 note")

    def test_a_metadata_only_change_does_not_add_a_version(self) -> None:
        saved = self.create()
        updated = service.update_strategy(
            saved.strategy_id, self.spec, name="Renamed", repository_path=self.db)
        self.assertEqual(updated.name, "Renamed")
        self.assertEqual(updated.current_version_no, 1)
        versions = service.list_versions(
            saved.strategy_id, repository_path=self.db)
        self.assertEqual(len(versions), 1)

    def test_a_no_op_change_writes_nothing(self) -> None:
        saved = self.create()
        updated = service.update_strategy(
            saved.strategy_id, self.spec, repository_path=self.db)
        self.assertEqual(updated.current_version_no, 1)
        self.assertEqual(
            len(service.list_versions(saved.strategy_id, repository_path=self.db)),
            1)

    def test_an_explicit_cost_model_is_not_a_default(self) -> None:
        saved = self.create(spec=_spec(costs=CostModel(
            commission_rate=0.001, min_commission=1.0,
            slippage_bps=5.0, fx_spread_bps=10.0)))
        version = service.list_versions(
            saved.strategy_id, repository_path=self.db)[0]
        self.assertIsNot(version.spec.costs, COST_MODEL_DEFAULT)


class RestoreTests(VersionCase):
    def test_restore_creates_a_new_version_and_moves_the_pointer(self) -> None:
        saved = self.create()
        service.update_strategy(saved.strategy_id, _spec(drift_threshold=0.05),
                                repository_path=self.db)
        restored = service.restore_version(
            saved.current_version_id, repository_path=self.db)
        self.assertEqual(restored.current_version_no, 3)
        versions = service.list_versions(
            saved.strategy_id, repository_path=self.db)
        self.assertEqual([v.version_no for v in versions], [1, 2, 3])
        self.assertEqual(restored.spec.drift_threshold, 0.02)
        self.assertEqual(versions[2].note, "restored from v1")


class DuplicateTests(VersionCase):
    def test_duplicate_copies_the_current_spec_without_history(self) -> None:
        saved = self.create()
        service.update_strategy(saved.strategy_id, _spec(drift_threshold=0.05),
                                repository_path=self.db)
        copy = service.duplicate_strategy(saved.strategy_id, "Copy",
                                          repository_path=self.db)
        self.assertNotEqual(copy.strategy_id, saved.strategy_id)
        self.assertEqual(copy.spec.spec_id, saved.spec.spec_id)
        self.assertEqual(copy.current_version_no, 1)
        self.assertEqual(
            len(service.list_versions(copy.strategy_id, repository_path=self.db)),
            1)


class QueryTests(VersionCase):
    def test_get_version_round_trips_and_unknown_raises(self) -> None:
        saved = self.create()
        version = service.get_version(
            saved.current_version_id, repository_path=self.db)
        self.assertEqual(version.version_no, 1)
        with self.assertRaises(service.StrategyNotFound):
            service.get_version("missing", repository_path=self.db)

    def test_list_versions_is_ordered_by_version_no(self) -> None:
        saved = self.create()
        service.update_strategy(saved.strategy_id, _spec(drift_threshold=0.05),
                                repository_path=self.db)
        service.update_strategy(saved.strategy_id, _spec(drift_threshold=0.09),
                                repository_path=self.db)
        versions = service.list_versions(
            saved.strategy_id, repository_path=self.db)
        self.assertEqual([v.version_no for v in versions], [1, 2, 3])


class CompareVersionTests(VersionCase):
    def test_compare_versions_reports_settings_differences(self) -> None:
        saved = self.create()
        v1 = saved.current_version_id
        service.update_strategy(saved.strategy_id, _spec(drift_threshold=0.05),
                                repository_path=self.db)
        v2 = service.get_strategy(
            saved.strategy_id, repository_path=self.db).current_version_id
        comparison = service.compare_versions(v1, v2, repository_path=self.db)
        self.assertFalse(comparison.identical)
        self.assertIn("drift_threshold", [d.field for d in comparison.diffs])

    def test_compare_versions_is_identical_for_equal_specs(self) -> None:
        saved = self.create()
        comparison = service.compare_versions(
            saved.current_version_id, saved.current_version_id,
            repository_path=self.db)
        self.assertTrue(comparison.identical)


class DeleteTests(VersionCase):
    def test_delete_with_runs_raises_strategy_in_use(self) -> None:
        saved = self.create()
        self.link_run(saved.current_version_id)
        with self.assertRaises(service.StrategyInUse) as ctx:
            service.delete_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(ctx.exception.run_count, 1)

    def test_delete_without_runs_removes_versions_and_definition(self) -> None:
        saved = self.create()
        service.update_strategy(saved.strategy_id, _spec(drift_threshold=0.05),
                                repository_path=self.db)
        service.delete_strategy(saved.strategy_id, repository_path=self.db)
        with self.assertRaises(service.StrategyNotFound):
            service.get_strategy(saved.strategy_id, repository_path=self.db)
        self.assertEqual(service.list_strategies(repository_path=self.db), [])


class CorruptTests(VersionCase):
    def test_a_corrupt_version_raises_strategy_corrupt(self) -> None:
        saved = self.create()
        conn = sqlite3.connect(str(self.db))
        try:
            with conn:
                conn.execute(
                    "UPDATE strategy_versions SET spec_json = 'not json' "
                    "WHERE version_id = ?", (saved.current_version_id,))
        finally:
            conn.close()
        with self.assertRaises(service.StrategyCorruptError):
            service.get_version(saved.current_version_id, repository_path=self.db)

    def test_a_too_long_note_is_rejected(self) -> None:
        with self.assertRaises(service.StrategyError):
            self.create(note="x" * 201)


if __name__ == "__main__":
    unittest.main()
