# -*- coding: utf-8 -*-
"""G3: preflight, execution, failure policies and result ranking."""
from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fa.application import experiments as service
from fa.application import strategies as strategy_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec


class RunCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "runs.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=60)
        spec = make_spec(self.repository, sessions=40, drift_threshold=0.0,
                         weighting=Weighting.FIXED,
                         target_weights={"LLY": 0.6, "0700": 0.4})
        saved = strategy_service.create_strategy(
            spec, "Base", repository_path=self.path)
        self.strategy_id = saved.strategy_id
        self.version_id = saved.current_version_id

    def create(self, *, policy="continue_on_error", start=None, end=None,
               threshold_values=(0.0, 0.05), max_runs=10):
        definition = service.ExperimentDefinition(
            name="drift sweep",
            objective="",
            base_version_id=self.version_id,
            evaluation_start=start or date(2025, 1, 6),
            evaluation_end=end or date(2025, 2, 28),
            parameter_space=(service.ParameterAxis(
                service.AXIS_DRIFT_THRESHOLD, threshold_values),),
            selection_metric="sharpe",
            max_runs=max_runs,
            policy=policy,
        )
        return service.create_experiment(definition, repository_path=self.path)

    def ready(self, **kwargs):
        experiment = self.create(**kwargs)
        return service.preflight_experiment(experiment.experiment_id,
                                            repository_path=self.path)

    def variants(self, experiment_id):
        return self.repository.list_experiment_runs(experiment_id)


class PreflightTests(RunCase):
    def test_preflight_marks_ready_and_writes_pending_variants(self) -> None:
        experiment = self.ready()
        self.assertEqual(experiment.status, "ready")
        self.assertEqual(experiment.total_variants, 2)
        self.assertTrue(experiment.frozen)
        rows = self.variants(experiment.experiment_id)
        self.assertEqual([row["status"] for row in rows],
                         ["pending", "pending"])
        self.assertEqual([row["variant_no"] for row in rows], [1, 2])

    def test_preflight_records_errors_when_no_data_covers_the_window(self) -> None:
        experiment = self.ready(start=date(2024, 1, 2), end=date(2024, 2, 1))
        self.assertEqual(experiment.status, "failed")
        self.assertTrue(experiment.preflight.get("errors"))
        for row in self.variants(experiment.experiment_id):
            self.assertEqual(row["status"], "pending")

    def test_update_after_preflight_is_refused(self) -> None:
        experiment = self.ready()
        with self.assertRaises(service.ExperimentFrozen):
            service.update_experiment(experiment.experiment_id,
                                      name="changed",
                                      repository_path=self.path)

    def test_deleting_a_preflighted_experiment_is_refused(self) -> None:
        experiment = self.ready()
        with self.assertRaises(service.ExperimentFrozen):
            service.delete_experiment(experiment.experiment_id,
                                      repository_path=self.path)


class ExecutionTests(RunCase):
    def test_a_run_completes_every_variant(self) -> None:
        experiment = self.ready()
        result = service.run_experiment(experiment.experiment_id,
                                        repository_path=self.path)
        self.assertIn(result.status,
                      ("completed", "completed_with_warnings"))
        rows = self.variants(experiment.experiment_id)
        self.assertEqual([row["status"] for row in rows],
                         ["completed", "completed"])
        self.assertTrue(all(row["run_id"] for row in rows))
        self.assertEqual(self.repository.count_backtest_runs(), 2)

    def test_progress_is_reported_for_each_variant(self) -> None:
        experiment = self.ready()
        seen: list[tuple[int, int]] = []
        service.run_experiment(
            experiment.experiment_id, repository_path=self.path,
            progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(1, 2), (2, 2)])

    def test_a_cancelled_experiment_keeps_finished_runs(self) -> None:
        experiment = self.ready()
        cancel = threading.Event()
        cancel.set()
        result = service.run_experiment(
            experiment.experiment_id, repository_path=self.path,
            cancel=cancel)
        self.assertEqual(result.status, "cancelled")
        rows = self.variants(experiment.experiment_id)
        self.assertEqual([row["status"] for row in rows],
                         ["cancelled", "cancelled"])
        self.assertEqual(self.repository.count_backtest_runs(), 0)

    def test_a_failure_under_stop_on_error_skips_the_rest(self) -> None:
        experiment = self.ready(policy="stop_on_error")
        with mock.patch.object(service.backtesting_service, "run_strategy",
                               side_effect=RuntimeError("boom")):
            result = service.run_experiment(experiment.experiment_id,
                                            repository_path=self.path)
        self.assertEqual(result.status, "failed")
        rows = self.variants(experiment.experiment_id)
        self.assertEqual([row["status"] for row in rows],
                         ["failed", "skipped"])
        self.assertIn("boom", rows[0]["error"])

    def test_a_failure_under_continue_on_error_runs_the_rest(self) -> None:
        experiment = self.ready(policy="continue_on_error")
        real = service.backtesting_service.run_strategy
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return real(*args, **kwargs)

        with mock.patch.object(service.backtesting_service, "run_strategy",
                               side_effect=flaky):
            result = service.run_experiment(experiment.experiment_id,
                                            repository_path=self.path)
        self.assertEqual(result.status, "completed_with_warnings")
        rows = self.variants(experiment.experiment_id)
        self.assertEqual([row["status"] for row in rows],
                         ["failed", "completed"])

    def test_running_a_draft_is_refused(self) -> None:
        experiment = self.create()
        with self.assertRaises(service.ExperimentFrozen):
            service.run_experiment(experiment.experiment_id,
                                   repository_path=self.path)


class ResultTests(RunCase):
    def test_results_carry_metrics_run_ids_and_quality(self) -> None:
        experiment = self.ready()
        service.run_experiment(experiment.experiment_id,
                              repository_path=self.path)
        results = service.experiment_results(experiment.experiment_id,
                                             repository_path=self.path)
        self.assertEqual(len(results), 2)
        for item in results:
            self.assertTrue(item.run_id)
            self.assertEqual(item.status, "completed")
            self.assertIn("sharpe", item.metrics)
            self.assertIn(item.quality_grade,
                          ("good", "warning", "poor", "invalid", None))

    def test_results_are_sorted_by_the_selection_metric(self) -> None:
        experiment = self.ready()
        service.run_experiment(experiment.experiment_id,
                              repository_path=self.path)
        results = service.experiment_results(
            experiment.experiment_id, repository_path=self.path,
            sort_by="max_drawdown", descending=False)
        values = [item.metrics.get("max_drawdown") for item in results]
        # Lower is better for drawdown: the ranked block must be ascending.
        present = [value for value in values if value is not None]
        self.assertEqual(present, sorted(present))

    def test_failed_variants_appear_with_their_error(self) -> None:
        experiment = self.ready(policy="stop_on_error")
        with mock.patch.object(service.backtesting_service, "run_strategy",
                               side_effect=RuntimeError("boom")):
            service.run_experiment(experiment.experiment_id,
                                   repository_path=self.path)
        results = service.experiment_results(experiment.experiment_id,
                                             repository_path=self.path)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].status, "failed")
        self.assertIn("boom", results[0].error or "")
        self.assertIsNone(results[0].run_id)


class StrategyGuardTests(RunCase):
    def test_strategy_delete_is_refused_while_an_experiment_references_it(self) -> None:
        self.ready()
        with self.assertRaises(strategy_service.StrategyInUse) as caught:
            strategy_service.delete_strategy(self.strategy_id,
                                             repository_path=self.path)
        self.assertEqual(caught.exception.experiment_count, 1)

    def test_counts_are_exposed(self) -> None:
        experiment = self.ready()
        self.assertEqual(
            service.count_experiments_for_strategy(
                self.strategy_id, repository_path=self.path), 1)
        self.assertEqual(
            service.count_experiments_for_version(
                self.version_id, repository_path=self.path), 1)
        self.assertEqual(
            service.count_experiments_for_version("nope",
                                                  repository_path=self.path), 0)
        self.assertTrue(experiment.experiment_id)


if __name__ == "__main__":
    unittest.main()
