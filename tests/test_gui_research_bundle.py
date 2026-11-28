# -*- coding: utf-8 -*-
"""G6-4: the research-bundle export buttons go through the worker bridge."""

from __future__ import annotations

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.data.database.repository import Repository
from fa.gui import experiment_window as experiment_module
from fa.gui import validation_window as validation_module
from tests.fixtures.backtesting import build_store, make_spec
from fa.backtesting.models import Weighting


def _buttons(widget: tk.Misc) -> list[str]:
    found: list[str] = []
    for child in widget.winfo_children():
        if child.winfo_class() == "TButton":
            try:
                found.append(str(child.cget("text")))
            except tk.TclError:  # pragma: no cover - defensive
                pass
        found.extend(_buttons(child))
    return found


class BundleButtonTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "bundle_gui.db"
        self.repository = Repository(self.path)
        self.addCleanup(self.repository.close)
        build_store(self.repository, days=60)
        from fa.application import strategies as strategy_service
        spec = make_spec(self.repository, sessions=40, drift_threshold=0.0,
                         weighting=Weighting.FIXED,
                         target_weights={"LLY": 0.6, "0700": 0.4})
        saved = strategy_service.create_strategy(spec, "Base",
                                                 repository_path=self.path)
        self.version_id = saved.current_version_id
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def pump(self, window, predicate, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.01)
        self.root.update()
        return predicate()

    def test_both_windows_offer_the_bundle_button(self) -> None:
        experiment = experiment_module.ExperimentWindow(
            self.root, repository_path=self.path,
            base_version_id=self.version_id)
        self.addCleanup(experiment.close)
        self.assertIn("匯出研究包", _buttons(experiment))

        validation = validation_module.ValidationWindow(
            self.root, repository_path=self.path,
            base_version_id=self.version_id)
        self.addCleanup(validation.close)
        self.assertIn("匯出研究包", _buttons(validation))

    def test_exporting_an_experiment_bundle_reports_the_path(self) -> None:
        window = experiment_module.ExperimentWindow(
            self.root, repository_path=self.path,
            base_version_id=self.version_id)
        self.addCleanup(window.close)
        window._selected = SimpleNamespace(experiment_id="experiment-1")
        target = Path(self._tmp.name) / "experiment_experiment-1.zip"
        with mock.patch(
                "fa.application.research_reports.export_research_bundle",
                return_value=target) as export:
            window.export_bundle()
            self.assertTrue(self.pump(
                window, lambda: "已建立研究包" in window.status_var.get()))
        export.assert_called_once_with(
            "experiment", "experiment-1", repository_path=self.path)
        self.assertIn(str(target), window.status_var.get())

    def test_a_failed_bundle_shows_the_error_without_a_traceback(self) -> None:
        window = validation_module.ValidationWindow(
            self.root, repository_path=self.path,
            base_version_id=self.version_id)
        self.addCleanup(window.close)
        window._selected = SimpleNamespace(study_id="study-9")
        with mock.patch(
                "fa.application.research_reports.export_research_bundle",
                side_effect=RuntimeError("boom")):
            window.export_bundle()
            self.assertTrue(self.pump(
                window, lambda: "研究包失敗" in window.status_var.get()))
        text = window.status_var.get()
        self.assertIn("RuntimeError: boom", text)
        self.assertNotIn("Traceback", text)

    def test_a_validation_bundle_is_requested_with_the_study_id(self) -> None:
        window = validation_module.ValidationWindow(
            self.root, repository_path=self.path,
            base_version_id=self.version_id)
        self.addCleanup(window.close)
        window._selected = SimpleNamespace(study_id="study-7")
        target = Path(self._tmp.name) / "validation_study-7.zip"
        with mock.patch(
                "fa.application.research_reports.export_research_bundle",
                return_value=target) as export:
            window.export_bundle()
            self.assertTrue(self.pump(
                window, lambda: "已建立研究包" in window.status_var.get()))
        export.assert_called_once_with(
            "validation", "study-7", repository_path=self.path)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
