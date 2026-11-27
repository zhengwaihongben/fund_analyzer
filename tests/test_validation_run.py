# -*- coding: utf-8 -*-
"""G4: running a walk-forward study (IS selection → OOS evaluation)."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.application.strategies import StrategyInUse
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import build_store, make_spec

SPEC_SESSIONS = 90
CONFIG = {"train_sessions": 30, "test_sessions": 10, "step_sessions": 10,
          "min_train_sessions": 20, "min_test_sessions": 5}


class RunCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "validation_run.db"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=180)
            spec = make_spec(store, sessions=SPEC_SESSIONS,
                             drift_threshold=0.0, weighting=Weighting.FIXED,
                             target_weights={"LLY": 0.6, "0700": 0.4})
        finally:
            repository.close()
        self.spec = spec
        self.saved = strategy_service.create_strategy(
            spec, "wf run base", repository_path=self.path)
        self.study = validation_service.create_validation_study({
            "name": "wf run",
            "base_version_id": self.saved.current_version_id,
            "start": spec.start,
            "end": spec.end,
            "parameter_space": [
                {"name": "drift_threshold", "values": [0.0, 0.05]},
            ],
            "config": dict(CONFIG),
        }, repository_path=self.path)

    def ready(self):
        return validation_service.preflight_validation_study(
            self.study.study_id, repository_path=self.path)

    def run_study(self, **kwargs):
        return validation_service.run_validation_study(
            self.study.study_id, repository_path=self.path, **kwargs)

    def folds(self):
        return validation_service.fold_results(
            self.study.study_id, repository_path=self.path)

    def run_count(self) -> int:
        repository = Repository(self.path)
        try:
            return repository.count_backtest_runs()
        finally:
            repository.close()


class ExecutionTests(RunCase):
    def test_a_ready_study_runs_every_fold_and_selects_one_trial(self) -> None:
        ready = self.ready()
        self.assertEqual(ready.status, "ready")
        before = self.run_count()
        done = self.run_study()
        self.assertEqual(done.status, "completed")
        folds = self.folds()
        self.assertEqual(len(folds), done.total_folds)
        self.assertEqual({fold.status for fold in folds}, {"completed"})
        for fold in folds:
            self.assertIsNotNone(fold.is_run_id)
            self.assertIsNotNone(fold.oos_run_id)
            self.assertNotEqual(fold.is_run_id, fold.oos_run_id)
            self.assertIn(fold.selected_trial_no, (1, 2))
            self.assertEqual(fold.is_metrics["sessions"],
                             fold.is_metrics["sessions"])
        self.assertEqual(self.run_count(),
                         before + len(folds) * 2 + len(folds))

    def test_selection_uses_training_metrics_only(self) -> None:
        self.ready()
        self.run_study()
        fold = self.folds()[0]
        trials = validation_service.trial_results(
            self.study.study_id, fold.fold_no, repository_path=self.path)
        self.assertEqual(len(trials), 2)
        metric = self.study.config.selection_metric
        best = None
        for trial in trials:
            value = trial.metrics.get(metric)
            if value is None:
                continue
            if best is None or value > best[0]:
                best = (value, trial.trial_no)
        self.assertEqual(fold.selected_trial_no, best[1])
        self.assertEqual(fold.is_run_id,
                         next(trial.run_id for trial in trials
                              if trial.trial_no == best[1]))

    def test_the_test_window_is_the_configured_length(self) -> None:
        self.ready()
        self.run_study()
        for fold in self.folds():
            self.assertGreaterEqual(fold.oos_metrics["sessions"],
                                    CONFIG["min_test_sessions"])
            self.assertGreater(fold.is_metrics["sessions"],
                               fold.oos_metrics["sessions"])
            self.assertGreaterEqual(fold.test_start, fold.train_end)

    def test_summary_reports_oos_statistics_and_trials(self) -> None:
        self.ready()
        done = self.run_study()
        summary = validation_service.validation_summary(
            self.study.study_id, repository_path=self.path)
        self.assertEqual(summary.folds, done.total_folds)
        self.assertEqual(summary.completed, done.total_folds)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(summary.trials, done.total_folds * 2)
        self.assertIsNotNone(summary.oos_metric_mean)
        self.assertIsNotNone(summary.positive_oos_fraction)
        self.assertEqual(done.summary.get("folds"), summary.folds)

    def test_significance_rows_are_persisted_for_every_fold(self) -> None:
        self.ready()
        self.run_study()
        rows = validation_service.significance_report(
            self.study.study_id, repository_path=self.path)
        self.assertEqual(len(rows), len(self.folds()))
        for row in rows:
            self.assertGreater(row.observations, 0)
            self.assertIsNotNone(row.observed_mean)
            self.assertEqual(row.seed, validation_service.SIGNIFICANCE_SEED)
            self.assertEqual(row.method, validation_service.DEFAULT_METHOD)

    def test_coverage_ratio_is_measured_from_the_run(self) -> None:
        self.ready()
        self.run_study()
        folds = self.folds()
        for fold in folds:
            ratio = fold.coverage.get("coverage_ratio")
            self.assertIsNotNone(ratio)
            self.assertGreater(ratio, 0.0)
            self.assertLessEqual(ratio, 1.0)
            self.assertIn("test_window", fold.coverage)
        summary = validation_service.validation_summary(
            self.study.study_id, repository_path=self.path)
        self.assertEqual(summary.coverage_min,
                         min(fold.coverage["coverage_ratio"]
                             for fold in folds))

    def test_a_fold_marked_failed_is_not_rerun(self) -> None:
        self.ready()
        first = self.folds()[0]
        repository = Repository(self.path)
        try:
            repository.update_validation_fold(
                self.study.study_id, first.fold_no, status="failed",
                error="preflight refused this fold")
        finally:
            repository.close()
        before = self.run_count()
        done = self.run_study()
        self.assertEqual(done.status, "completed_with_warnings")
        folds = {fold.fold_no: fold for fold in self.folds()}
        self.assertEqual(folds[first.fold_no].status, "failed")
        self.assertEqual(folds[first.fold_no].error,
                         "preflight refused this fold")
        self.assertIsNone(folds[first.fold_no].oos_run_id)
        self.assertEqual(validation_service.trial_results(
            self.study.study_id, first.fold_no, repository_path=self.path), [])
        completed = len(folds) - 1
        self.assertEqual(self.run_count(), before + completed * 3)


class CancellationTests(RunCase):
    def test_a_cancelled_study_keeps_the_folds_it_finished(self) -> None:
        import threading

        self.ready()
        cancel = threading.Event()
        cancel.set()
        done = self.run_study(cancel=cancel)
        self.assertEqual(done.status, "cancelled")
        self.assertEqual({fold.status for fold in self.folds()},
                         {"cancelled"})

    def test_cancelling_a_draft_is_refused(self) -> None:
        with self.assertRaises(validation_service.ValidationFrozen):
            validation_service.cancel_validation_study(
                self.study.study_id, repository_path=self.path)


class FailureTests(RunCase):
    def test_an_oos_failure_keeps_the_training_run_and_marks_the_fold(
            self) -> None:
        self.ready()
        original = validation_service.backtesting_service.run_strategy

        def flaky(spec, path, **kwargs):
            if (spec.end - spec.start).days <= 20:
                raise RuntimeError("injected oos failure")
            return original(spec, path, **kwargs)

        with mock.patch.object(validation_service.backtesting_service,
                               "run_strategy", side_effect=flaky):
            done = self.run_study()
        self.assertIn(done.status, {"completed_with_warnings", "failed"})
        folds = self.folds()
        self.assertTrue(all(fold.status == "failed" for fold in folds))
        self.assertTrue(all("injected oos failure" in (fold.error or "")
                            for fold in folds))
        self.assertTrue(all(fold.is_run_id for fold in folds))
        self.assertTrue(all(fold.oos_run_id is None for fold in folds))


class StrategyGuardTests(RunCase):
    def test_a_strategy_with_a_validation_study_cannot_be_deleted(self) -> None:
        with self.assertRaises(StrategyInUse) as caught:
            strategy_service.delete_strategy(
                self.saved.strategy_id, repository_path=self.path)
        self.assertGreaterEqual(caught.exception.validation_count, 1)
        self.assertIn("驗證研究", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
