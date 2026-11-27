# -*- coding: utf-8 -*-
"""G4: walk-forward configuration, study creation and fold planning."""
from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.application.validation import (
    FoldPlan, ValidationError, ValidationFrozen, ValidationNotFound,
    WalkForwardConfig,
)
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec


class PlanCase(unittest.TestCase):
    """A temporary database with one saved FIXED-weight strategy."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "validation.db"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=180)
            spec = make_spec(store, sessions=120, drift_threshold=0.0,
                             weighting=Weighting.FIXED,
                             target_weights={"LLY": 0.6, "0700": 0.4})
        finally:
            repository.close()
        saved = strategy_service.create_strategy(
            spec, "wf base", repository_path=self.path)
        self.version_id = saved.current_version_id
        self.spec = spec

    def definition(self, **overrides):
        payload = {
            "name": "walk forward",
            "base_version_id": self.version_id,
            "start": date(2025, 1, 6),
            "end": date(2025, 9, 1),
            "parameter_space": [
                {"name": "drift_threshold", "values": [0.0, 0.05]},
            ],
            "config": {"train_sessions": 40, "test_sessions": 10,
                       "step_sessions": 10, "min_train_sessions": 20,
                       "min_test_sessions": 5},
        }
        payload.update(overrides)
        return payload

    def create(self, **overrides):
        return validation_service.create_validation_study(
            self.definition(**overrides), repository_path=self.path)


class ConfigTests(unittest.TestCase):
    def test_defaults_use_the_documented_geometry(self) -> None:
        config = WalkForwardConfig()
        self.assertEqual(config.train_sessions, 126)
        self.assertEqual(config.test_sessions, 21)
        self.assertEqual(config.step_sessions, 21)
        self.assertFalse(config.anchored)

    def test_step_shorter_than_test_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            WalkForwardConfig(train_sessions=30, test_sessions=10,
                              step_sessions=5, min_train_sessions=20,
                              min_test_sessions=5)

    def test_train_shorter_than_the_floor_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            WalkForwardConfig(train_sessions=10, min_train_sessions=20)

    def test_unknown_metric_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            WalkForwardConfig(selection_metric="nonsense")


class CreateTests(PlanCase):
    def test_a_draft_snapshots_config_and_base_spec(self) -> None:
        study = self.create()
        self.assertEqual(study.status, "draft")
        self.assertEqual(study.config.train_sessions, 40)
        self.assertEqual(study.parameter_space[0].name, "drift_threshold")
        self.assertEqual(study.base_version_id, self.version_id)
        self.assertTrue(study.base_strategy_id)

    def test_an_unknown_base_version_is_not_found(self) -> None:
        with self.assertRaises(ValidationNotFound):
            self.create(base_version_id="missing")

    def test_blank_name_and_bad_dates_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            self.create(name="   ")
        with self.assertRaises(ValidationError):
            self.create(start=date(2025, 6, 1), end=date(2025, 1, 6))

    def test_a_benchmark_alias_is_normalised(self) -> None:
        study = self.create(benchmark="^NDX")
        self.assertEqual(study.benchmark, ".NDX")


class FoldPlanTests(PlanCase):
    def test_rolling_folds_never_overlap_the_test_window(self) -> None:
        study = self.create()
        plans = validation_service.plan_validation_study(
            study.study_id, repository_path=self.path)
        self.assertEqual(len(plans), 7)
        for index, plan in enumerate(plans, start=1):
            self.assertEqual(plan.fold_no, index)
            self.assertLess(plan.train_end, plan.test_start)
        for earlier, later in zip(plans, plans[1:]):
            self.assertLess(earlier.test_end, later.test_start)
            self.assertEqual(
                (later.train_start - earlier.train_start).days > 0, True)

    def test_each_rolling_train_window_has_the_configured_length(self) -> None:
        study = self.create()
        plans = validation_service.plan_validation_study(
            study.study_id, repository_path=self.path)
        train_lengths = set()
        for plan in plans:
            days = self._sessions(plan.train_start, plan.train_end)
            train_lengths.add(len(days))
        self.assertEqual(train_lengths, {40})

    def test_an_anchored_plan_expands_the_training_window(self) -> None:
        study = self.create(config={"train_sessions": 40, "test_sessions": 10,
                                    "step_sessions": 10, "anchored": True,
                                    "min_train_sessions": 20,
                                    "min_test_sessions": 5})
        plans = validation_service.plan_validation_study(
            study.study_id, repository_path=self.path)
        self.assertGreater(len(plans), 1)
        lengths = [len(self._sessions(plan.train_start, plan.train_end))
                   for plan in plans]
        self.assertEqual(lengths, sorted(lengths))
        self.assertGreater(lengths[-1], lengths[0])

    def test_a_window_too_short_for_one_fold_yields_no_plan(self) -> None:
        from fa.application import experiments as experiment_service

        plans = validation_service._plan_folds(
            self.spec,
            WalkForwardConfig(train_sessions=40, test_sessions=10,
                              min_train_sessions=20, min_test_sessions=5),
            experiment_service._normalise_space([]))
        self.assertTrue(plans)
        tiny = replace(self.spec, start=date(2025, 1, 6),
                       end=date(2025, 1, 20))
        self.assertEqual(validation_service._plan_folds(
            tiny, WalkForwardConfig(train_sessions=40, test_sessions=10,
                                    min_train_sessions=20,
                                    min_test_sessions=5), ()), ())

    def _sessions(self, start: date, end: date) -> list[date]:
        from fa.backtesting.runner import strategy_grid

        spec = replace(self.spec, start=start, end=end)
        return list(strategy_grid(spec))


class PreflightTests(PlanCase):
    def test_preflight_writes_pending_folds_and_marks_ready(self) -> None:
        study = self.create()
        ready = validation_service.preflight_validation_study(
            study.study_id, repository_path=self.path)
        self.assertEqual(ready.status, "ready")
        self.assertEqual(ready.total_folds, 7)
        folds = validation_service.fold_results(
            study.study_id, repository_path=self.path)
        self.assertEqual({fold.status for fold in folds}, {"pending"})
        self.assertTrue(all(fold.coverage for fold in folds))

    def test_a_second_preflight_is_refused(self) -> None:
        study = self.create()
        validation_service.preflight_validation_study(
            study.study_id, repository_path=self.path)
        with self.assertRaises(ValidationFrozen):
            validation_service.preflight_validation_study(
                study.study_id, repository_path=self.path)

    def test_a_warmup_that_reaches_into_the_test_window_fails_the_fold(
            self) -> None:
        study = self.create()
        plan = FoldPlan(1, date(2024, 1, 1), date(2024, 12, 31),
                        date(2025, 1, 1), date(2025, 1, 31))
        fake = SimpleNamespace(
            coverage=SimpleNamespace(status="covered"),
            warmup_start=plan.train_start,
            required_sessions=21,
        )
        with mock.patch.object(validation_service, "_plan_folds",
                               return_value=(plan,)), \
                mock.patch.object(validation_service, "plan_warmup",
                                  return_value=fake), \
                mock.patch.object(
                    validation_service.backtesting_service,
                    "inspect_data_coverage") as coverage:
            coverage.return_value = SimpleNamespace(
                tradable_start=plan.train_start,
                tradable_end=plan.test_end, complete=True, messages=())
            ready = validation_service.preflight_validation_study(
                study.study_id, repository_path=self.path)
        self.assertEqual(ready.status, "failed")
        fold = validation_service.fold_results(
            study.study_id, repository_path=self.path)[0]
        self.assertEqual(fold.status, "failed")
        self.assertIn("不早於訓練起點", fold.error or "")

    def test_missing_warmup_history_fails_the_fold(self) -> None:
        study = self.create()
        plan = FoldPlan(1, date(2024, 1, 1), date(2024, 12, 31),
                        date(2025, 1, 1), date(2025, 1, 31))
        fake = SimpleNamespace(
            coverage=SimpleNamespace(status="covered"),
            warmup_start=None,
            required_sessions=21,
        )
        with mock.patch.object(validation_service, "_plan_folds",
                               return_value=(plan,)), \
                mock.patch.object(validation_service, "plan_warmup",
                                  return_value=fake), \
                mock.patch.object(
                    validation_service.backtesting_service,
                    "inspect_data_coverage") as coverage:
            coverage.return_value = SimpleNamespace(
                tradable_start=plan.train_start,
                tradable_end=plan.test_end, complete=True, messages=(),
                missing=())
            ready = validation_service.preflight_validation_study(
                study.study_id, repository_path=self.path)
        self.assertEqual(ready.status, "failed")
        fold = validation_service.fold_results(
            study.study_id, repository_path=self.path)[0]
        self.assertEqual(fold.status, "failed")
        self.assertIn("暖機歷史不足", fold.error or "")

    def test_one_failed_fold_fails_the_whole_study(self) -> None:
        study = self.create()
        first = FoldPlan(1, date(2024, 1, 1), date(2024, 6, 30),
                         date(2024, 7, 1), date(2024, 7, 31))
        second = FoldPlan(2, date(2024, 3, 1), date(2024, 8, 31),
                          date(2024, 9, 1), date(2024, 9, 30))
        good = SimpleNamespace(coverage=SimpleNamespace(status="covered"),
                               warmup_start=date(2023, 12, 1),
                               required_sessions=21)

        def warm(spec, instrument, *, anchor=None):
            return SimpleNamespace(
                coverage=SimpleNamespace(status="covered"),
                warmup_start=None if anchor == first.train_start else date(
                    2023, 12, 1), required_sessions=21)

        with mock.patch.object(validation_service, "_plan_folds",
                               return_value=(first, second)), \
                mock.patch.object(validation_service, "plan_warmup",
                                  side_effect=warm), \
                mock.patch.object(
                    validation_service.backtesting_service,
                    "inspect_data_coverage") as coverage:
            coverage.return_value = SimpleNamespace(
                tradable_start=date(2023, 1, 2),
                tradable_end=date(2025, 1, 31), complete=True, messages=(),
                missing=())
            ready = validation_service.preflight_validation_study(
                study.study_id, repository_path=self.path)
        self.assertEqual(ready.status, "failed")
        folds = validation_service.fold_results(
            study.study_id, repository_path=self.path)
        self.assertEqual(folds[0].status, "failed")
        self.assertEqual(folds[1].status, "pending")
        self.assertTrue(good.warmup_start)
        with self.assertRaises(validation_service.ValidationFrozen):
            validation_service.run_validation_study(
                study.study_id, repository_path=self.path)

    def test_preflight_records_train_and_test_window_coverage(self) -> None:
        study = self.create()
        validation_service.preflight_validation_study(
            study.study_id, repository_path=self.path)
        fold = validation_service.fold_results(
            study.study_id, repository_path=self.path)[0]
        self.assertIn("train_window", fold.coverage)
        self.assertIn("test_window", fold.coverage)
        self.assertIn("complete", fold.coverage["train_window"])
        self.assertIn("messages", fold.coverage["test_window"])


if __name__ == "__main__":
    unittest.main()
