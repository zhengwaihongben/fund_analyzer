# -*- coding: utf-8 -*-
"""G6-1: research bundles are self-describing and verifiable."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

from fa.application import backtesting as backtesting_service
from fa.application import experiments as experiment_service
from fa.application import research_reports
from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.reporting import research_bundle
from tests.fixtures.backtesting import build_store, make_spec


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _checkpoint(path: Path) -> None:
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


class _Case(unittest.TestCase):
    """A temporary database with a finished experiment and a finished study."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.path = self.base / "bundle.db"
        self.out = self.base / "bundles"
        repository = Repository(self.path)
        try:
            store = build_store(repository, days=160)
            self.spec = make_spec(store, sessions=110, drift_threshold=0.0,
                                  weighting=Weighting.FIXED,
                                  target_weights={"LLY": 0.6, "0700": 0.4})
        finally:
            repository.close()
        saved = strategy_service.create_strategy(
            self.spec, "bundle base", repository_path=self.path)
        self.version_id = saved.current_version_id
        self.experiment = experiment_service.create_experiment(
            experiment_service.ExperimentDefinition(
                name="bundle sweep", objective="bundle sweep",
                base_version_id=self.version_id,
                evaluation_start=self.spec.start, evaluation_end=self.spec.end,
                parameter_space=(
                    experiment_service.ParameterAxis(
                        name="drift_threshold", values=(0.0, 0.05)),
                    experiment_service.ParameterAxis(
                        name="rebalance_frequency", values=("weekly",)),
                ),
                selection_metric="sharpe", max_runs=4),
            repository_path=self.path)
        experiment_service.preflight_experiment(self.experiment.experiment_id,
                                                repository_path=self.path)
        experiment_service.run_experiment(self.experiment.experiment_id,
                                          repository_path=self.path)
        self.study = validation_service.create_validation_study(
            {
                "name": "bundle study",
                "base_version_id": self.version_id,
                "start": self.spec.start,
                "end": self.spec.end,
                "parameter_space": [{"name": "drift_threshold", "values": [0.0]}],
                "config": {"train_sessions": 40, "test_sessions": 10,
                           "step_sessions": 10, "min_train_sessions": 20,
                           "min_test_sessions": 5},
            },
            repository_path=self.path)
        validation_service.preflight_validation_study(self.study.study_id,
                                                      repository_path=self.path)
        validation_service.run_validation_study(self.study.study_id,
                                                repository_path=self.path)
        _checkpoint(self.path)

    def export(self, kind: str = "experiment", **kwargs) -> Path:
        source = (self.experiment.experiment_id if kind == "experiment"
                  else self.study.study_id)
        return research_reports.export_research_bundle(
            kind, source, repository_path=self.path, target_dir=self.out, **kwargs)

    @property
    def directory(self) -> Path:
        return self.out / f"experiment_{self.experiment.experiment_id}"


class ManifestTests(_Case):
    def test_the_manifest_describes_every_file(self) -> None:
        zip_path = self.export()
        manifest = research_bundle.read_manifest(self.directory)
        self.assertEqual(manifest.bundle_version, 1)
        self.assertEqual(manifest.kind, "experiment")
        self.assertEqual(manifest.source_id, self.experiment.experiment_id)
        self.assertEqual(manifest.report.relative_path, "report.md")
        self.assertGreaterEqual(len(manifest.charts), 2)
        self.assertGreaterEqual(len(manifest.run_ids), 1)
        self.assertEqual(manifest.schema_version, 12)
        self.assertTrue(zip_path.exists())

    def test_every_recorded_hash_matches_the_file(self) -> None:
        self.export()
        manifest = research_bundle.read_manifest(self.directory)
        for item in (manifest.report, *manifest.charts):
            path = self.directory / item.relative_path
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                             item.sha256)
            self.assertEqual(path.stat().st_size, item.size)

    def test_verification_returns_the_same_manifest(self) -> None:
        self.export()
        stored = research_bundle.read_manifest(self.directory)
        verified = research_bundle.verify_bundle(self.directory)
        # verify_bundle adds environment warnings when it can (e.g. an
        # "unknown" git_commit outside a checkout); the stored manifest has
        # none. Everything else must round-trip unchanged, with or without a
        # .git directory (P4 review ②).
        self.assertEqual(replace(verified, warnings=()), replace(stored, warnings=()))

    def test_a_validation_bundle_uses_walk_forward_charts(self) -> None:
        self.export(kind="validation")
        directory = self.out / f"validation_{self.study.study_id}"
        manifest = research_bundle.verify_bundle(directory)
        names = {item.relative_path for item in manifest.charts}
        self.assertEqual(names, {"charts/timeline.svg", "charts/is_oos.svg"})
        self.assertIn("IS / OOS", (directory / "charts/is_oos.svg").read_text(
            encoding="utf-8"))


class IntegrityTests(_Case):
    def test_a_modified_chart_is_rejected(self) -> None:
        self.export()
        chart = self.directory / "charts" / "heatmap.svg"
        chart.write_text(chart.read_text(encoding="utf-8") + " ",
                         encoding="utf-8", newline="\n")
        with self.assertRaises(research_bundle.BundleIntegrityError) as caught:
            research_bundle.verify_bundle(self.directory)
        self.assertIn("heatmap.svg", str(caught.exception))

    def test_a_deleted_file_is_rejected(self) -> None:
        self.export()
        (self.directory / "report.md").unlink()
        with self.assertRaises(research_bundle.BundleIntegrityError) as caught:
            research_bundle.verify_bundle(self.directory)
        self.assertIn("report.md", str(caught.exception))

    def test_an_extra_file_is_rejected(self) -> None:
        self.export()
        (self.directory / "notes.txt").write_text("extra", encoding="utf-8")
        with self.assertRaises(research_bundle.BundleIntegrityError) as caught:
            research_bundle.verify_bundle(self.directory)
        self.assertIn("notes.txt", str(caught.exception))

    def test_a_foreign_manifest_version_is_rejected(self) -> None:
        self.export()
        manifest_path = self.directory / research_bundle.MANIFEST_NAME
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["bundle_version"] = 2
        manifest_path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
        with self.assertRaises(research_bundle.BundleIntegrityError) as caught:
            research_bundle.verify_bundle(self.directory)
        self.assertIn("bundle_version", str(caught.exception))

    def test_a_non_numeric_schema_version_is_rejected(self) -> None:
        self.export()
        manifest_path = self.directory / research_bundle.MANIFEST_NAME
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["schema_version"] = "eleven"
        manifest_path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
        with self.assertRaises(research_bundle.BundleIntegrityError) as caught:
            research_bundle.verify_bundle(self.directory)
        self.assertIn("schema_version", str(caught.exception))

    def test_a_missing_directory_is_reported(self) -> None:
        with self.assertRaises(research_bundle.BundleIntegrityError):
            research_bundle.verify_bundle(self.base / "nope")


class ExportTests(_Case):
    def test_a_second_export_requires_force(self) -> None:
        self.export()
        with self.assertRaises(research_bundle.BundleExists):
            self.export()
        self.export(force=True)

    def test_the_zip_contains_report_charts_and_manifest(self) -> None:
        zip_path = self.export()
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
        self.assertIn("report.md", names)
        self.assertIn(research_bundle.MANIFEST_NAME, names)
        self.assertGreaterEqual(len([name for name in names
                                     if name.startswith("charts/")]), 2)

    def test_an_export_needs_an_explicit_path(self) -> None:
        with self.assertRaises(research_reports.ResearchReportError):
            research_reports.export_research_bundle(
                "experiment", self.experiment.experiment_id, target_dir=self.out)

    def test_an_unknown_kind_is_refused(self) -> None:
        with self.assertRaises(research_reports.ResearchReportError):
            research_reports.export_research_bundle(
                "portfolio", "x", repository_path=self.path, target_dir=self.out)

    def test_exporting_never_writes_the_database(self) -> None:
        before = _digest(self.path)
        self.export()
        self.export(kind="validation")
        self.assertEqual(_digest(self.path), before)


ROOT = Path(__file__).resolve().parents[1]


class EnvironmentTests(_Case):
    def test_the_manifest_records_python_tk_and_fa_versions(self) -> None:
        self.export()
        manifest = research_bundle.read_manifest(self.directory)
        environment = manifest.environment
        for key in ("python_version", "python_implementation", "platform",
                    "tk_version", "fa_version", "packages", "git"):
            self.assertIn(key, environment)
        self.assertTrue(environment["python_version"])
        self.assertTrue(environment["tk_version"])
        self.assertGreaterEqual(len(environment["packages"]), 6)
        self.assertEqual(environment["fa_version"], "2.4.0")
        self.assertEqual(manifest.git_commit, environment["git"]["commit"])
        payload = json.loads(
            (self.directory / research_bundle.MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertIn("environment", payload)
        self.assertIn("data_snapshot", payload)

    def test_a_missing_git_commit_becomes_unknown_with_a_reason(self) -> None:
        with mock.patch.object(
                research_reports, "_git_provenance",
                return_value=("unknown", "not-a-git-repository (exit 128)")):
            self.export()
        manifest = research_bundle.read_manifest(self.directory)
        self.assertEqual(manifest.git_commit, "unknown")
        warnings = research_bundle.verification_warnings(manifest)
        self.assertTrue(any("unknown" in item for item in warnings))
        self.assertTrue(any("exit 128" in item for item in warnings))
        verified = research_bundle.verify_bundle(self.directory)
        self.assertTrue(any("unknown" in item for item in verified.warnings))

    def test_verify_warns_about_a_bundle_without_environment(self) -> None:
        source = (ROOT / "docs" / "development" / "g_evidence" / "G6"
                  / "sample_bundle")
        target = self.base / "legacy_bundle"
        shutil.copytree(source, target)
        manifest = research_bundle.verify_bundle(target)
        warnings = research_bundle.verification_warnings(manifest)
        self.assertTrue(any("沒有 environment" in item for item in warnings))
        self.assertTrue(any("沒有 data_snapshot" in item for item in warnings))
        with self.assertRaises(research_bundle.BundleIntegrityError):
            research_bundle.verify_bundle(target, strict=True)


class DataSnapshotTests(_Case):
    def test_the_manifest_records_table_and_series_digests(self) -> None:
        self.export()
        manifest = research_bundle.read_manifest(self.directory)
        snapshot = manifest.data_snapshot
        self.assertEqual(snapshot["schema_version"], 12)
        self.assertEqual(set(snapshot["tables"]), {"market_prices", "fx_rates"})
        self.assertGreater(snapshot["tables"]["market_prices"]["rows"], 0)
        self.assertEqual(len(snapshot["tables"]["market_prices"]["sha256"]), 64)
        labels = {(item["kind"], item["key"]) for item in snapshot["series"]}
        self.assertIn(("price", "LLY"), labels)
        self.assertIn(("fx", "USD"), labels)
        self.assertEqual(len(snapshot["rebuild"]), 3)
        verified = research_reports.verify_research_bundle(
            self.directory, database_path=self.path)
        self.assertTrue(verified.ok)
        self.assertEqual(verified.data_snapshot, "ok")

    def _tamper_price(self) -> None:
        conn = sqlite3.connect(str(self.path))
        try:
            conn.execute(
                "UPDATE market_prices SET close = close + 1.0 "
                "WHERE ticker = 'LLY' AND price_date = "
                "(SELECT MIN(price_date) FROM market_prices WHERE ticker = 'LLY')")
            conn.commit()
        finally:
            conn.close()

    def test_a_changed_price_changes_the_digest(self) -> None:
        self.export()
        before = {(item["kind"], item["key"]): item["sha256"]
                  for item in research_bundle.read_manifest(
                      self.directory).data_snapshot["series"]}
        self._tamper_price()
        other = self.base / "bundles_after_change"
        research_reports.export_research_bundle(
            "experiment", self.experiment.experiment_id,
            repository_path=self.path, target_dir=other)
        after = {(item["kind"], item["key"]): item["sha256"]
                 for item in research_bundle.read_manifest(
                     other / f"experiment_{self.experiment.experiment_id}"
                 ).data_snapshot["series"]}
        self.assertNotEqual(before[("price", "LLY")], after[("price", "LLY")])
        self.assertEqual(before[("fx", "USD")], after[("fx", "USD")])

    def test_a_database_mismatch_is_detected_by_the_verifier(self) -> None:
        self.export()
        self._tamper_price()
        result = research_reports.verify_research_bundle(
            self.directory, database_path=self.path)
        self.assertFalse(result.ok)
        self.assertEqual(result.data_snapshot, "mismatch")
        self.assertIn("data_snapshot 不符", result.error)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
