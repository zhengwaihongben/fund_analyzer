# -*- coding: utf-8 -*-
"""G3: research experiments — definition, planning and expansion rules."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from fa.application import experiments as service
from fa.application import strategies as strategy_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec


class ExperimentCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "experiments.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=60)
        spec = make_spec(
            self.repository, sessions=40, drift_threshold=0.0,
            weighting=Weighting.FIXED,
            target_weights={"LLY": 0.6, "0700": 0.4},
        )
        saved = strategy_service.create_strategy(
            spec, "Base", repository_path=self.path)
        self.version_id = saved.current_version_id
        self.spec = spec

    def definition(self, **overrides):
        payload = dict(
            name="Momentum window sweep",
            objective="find a robust window",
            base_version_id=self.version_id,
            evaluation_start=date(2025, 1, 6),
            evaluation_end=date(2025, 2, 28),
            parameter_space=(service.ParameterAxis(
                service.AXIS_DRIFT_THRESHOLD, (0.0, 0.05)),),
            selection_metric="sharpe",
            max_runs=10,
            policy="continue_on_error",
        )
        payload.update(overrides)
        return service.ExperimentDefinition(**payload)

    def create(self, **overrides):
        return service.create_experiment(
            self.definition(**overrides), repository_path=self.path)

    def momentum_version(self) -> str:
        spec = make_spec(self.repository, sessions=40,
                         weighting=Weighting.MOMENTUM, momentum_window=20,
                         drift_threshold=0.0)
        saved = strategy_service.create_strategy(
            spec, "Momentum", repository_path=self.path)
        return saved.current_version_id


class CreateTests(ExperimentCase):
    def test_a_new_experiment_is_a_draft_with_the_base_snapshot(self) -> None:
        experiment = self.create()
        self.assertEqual(experiment.status, "draft")
        self.assertEqual(experiment.total_variants, 0)
        self.assertEqual(experiment.base_version_id, self.version_id)
        self.assertTrue(experiment.base_strategy_id)
        self.assertFalse(experiment.frozen)
        stored = service.get_experiment(
            experiment.experiment_id, repository_path=self.path)
        self.assertEqual(stored.name, experiment.name)
        self.assertEqual(stored.parameter_space[0].values, (0.0, 0.05))

    def test_an_unknown_base_version_is_rejected(self) -> None:
        with self.assertRaises(service.ExperimentError):
            self.create(base_version_id="missing-version")

    def test_duplicate_axes_are_rejected(self) -> None:
        axis = service.ParameterAxis(service.AXIS_DRIFT_THRESHOLD, (0.0, 0.05))
        with self.assertRaises(service.ExperimentError):
            self.create(parameter_space=(axis, axis))

    def test_max_runs_must_be_within_bounds(self) -> None:
        for value in (0, 201):
            with self.assertRaises(service.ExperimentError):
                self.create(max_runs=value)

    def test_an_unknown_selection_metric_is_rejected(self) -> None:
        with self.assertRaises(service.ExperimentError):
            self.create(selection_metric="profit_factor")

    def test_an_empty_name_is_rejected(self) -> None:
        with self.assertRaises(service.ExperimentError):
            self.create(name="   ")


class UpdateTests(ExperimentCase):
    def test_a_draft_can_be_updated(self) -> None:
        experiment = self.create()
        updated = service.update_experiment(
            experiment.experiment_id,
            name="Window sweep v2",
            max_runs=5,
            repository_path=self.path,
        )
        self.assertEqual(updated.name, "Window sweep v2")
        self.assertEqual(updated.max_runs, 5)

    def test_updating_an_unknown_experiment_raises(self) -> None:
        with self.assertRaises(service.ExperimentNotFound):
            service.update_experiment(
                "nope", name="x", repository_path=self.path)

    def test_delete_removes_a_draft(self) -> None:
        experiment = self.create()
        service.delete_experiment(experiment.experiment_id,
                                 repository_path=self.path)
        with self.assertRaises(service.ExperimentNotFound):
            service.get_experiment(experiment.experiment_id,
                                   repository_path=self.path)


class PlanTests(ExperimentCase):
    def test_expansion_follows_the_canonical_axis_order(self) -> None:
        experiment = self.create(parameter_space=(
            service.ParameterAxis(service.AXIS_TARGET_WEIGHTS, (
                {"LLY": 0.6, "0700": 0.4},
                {"LLY": 0.4, "0700": 0.6},
            )),
            service.ParameterAxis(service.AXIS_DRIFT_THRESHOLD, (0.0, 0.05)),
        ))
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.total, 4)
        drifts = [variant.params[service.AXIS_DRIFT_THRESHOLD]
                  for variant in plan.variants]
        self.assertEqual(drifts, [0.0, 0.0, 0.05, 0.05])
        self.assertEqual([variant.variant_no for variant in plan.variants],
                         [1, 2, 3, 4])

    def test_duplicate_weight_vectors_are_deduplicated(self) -> None:
        weights = (
            {"LLY": 0.6, "0700": 0.4},
            {"LLY": 0.6, "0700": 0.4},
            {"LLY": 0.4, "0700": 0.6},
        )
        experiment = self.create(parameter_space=(
            service.ParameterAxis(service.AXIS_TARGET_WEIGHTS, weights),))
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertTrue(plan.ok, plan.errors)
        self.assertEqual(plan.total, 2)
        self.assertTrue(any("已去重" in warning for warning in plan.warnings))

    def test_more_combinations_than_max_runs_is_an_error(self) -> None:
        experiment = self.create(
            parameter_space=(service.ParameterAxis(
                service.AXIS_DRIFT_THRESHOLD, (0.0, 0.01, 0.05)),),
            max_runs=2,
        )
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertFalse(plan.ok)
        self.assertTrue(any("max_runs" in error for error in plan.errors))

    def test_weights_must_sum_to_one_and_cover_the_universe(self) -> None:
        experiment = self.create(parameter_space=(
            service.ParameterAxis(service.AXIS_TARGET_WEIGHTS, (
                {"LLY": 0.5, "0700": 0.4},
            )),))
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertFalse(plan.ok)
        self.assertTrue(any("1" in error for error in plan.errors))

    def test_momentum_window_needs_a_momentum_strategy(self) -> None:
        experiment = self.create(parameter_space=(
            service.ParameterAxis(service.AXIS_MOMENTUM_WINDOW, (20, 30)),))
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertFalse(plan.ok)
        self.assertTrue(any("momentum_window" in error
                            for error in plan.errors))

    def test_target_weights_need_a_fixed_strategy(self) -> None:
        experiment = self.create(
            base_version_id=self.momentum_version(),
            parameter_space=(service.ParameterAxis(
                service.AXIS_TARGET_WEIGHTS,
                ({"LLY": 0.5, "0700": 0.5},)),))
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertFalse(plan.ok)
        self.assertTrue(any("fixed" in error for error in plan.errors))

    def test_the_plan_keeps_the_evaluation_window(self) -> None:
        experiment = self.create(
            base_version_id=self.momentum_version(),
            parameter_space=(service.ParameterAxis(
                service.AXIS_MOMENTUM_WINDOW, (20, 30)),))
        plan = service.plan_experiment(experiment.experiment_id,
                                       repository_path=self.path)
        self.assertTrue(plan.ok, plan.errors)
        for variant in plan.variants:
            self.assertEqual(variant.spec.start, date(2025, 1, 6))
            self.assertEqual(variant.spec.end, date(2025, 2, 28))


class ListTests(ExperimentCase):
    def test_list_returns_newest_first_with_counts(self) -> None:
        first = self.create(name="First")
        second = self.create(name="Second")
        rows = service.list_experiments(repository_path=self.path)
        self.assertEqual([row.experiment_id for row in rows[:2]],
                         [second.experiment_id, first.experiment_id])

    def test_list_limit_is_clamped(self) -> None:
        self.create()
        rows = service.list_experiments(repository_path=self.path, limit=0)
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
