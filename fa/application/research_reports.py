# -*- coding: utf-8 -*-
"""Report export for G5 (application layer).

Reads one experiment or validation study, renders the Markdown with the pure
reporters and writes it under ``output/research``.  Nothing is recomputed and
no database row is written.
"""
from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from fa.application import experiments as experiment_service
from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.data.database.repository import Repository
from fa.reporting import research_report as report_renderer

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = PROJECT_ROOT / "output" / "research"


class ResearchReportError(ValueError):
    """The requested study or experiment cannot be exported."""


def _repository(path: str | Path | None) -> Repository:
    target = Path(path) if path is not None else experiment_service.DEFAULT_DATABASE
    return Repository(target)


def _target(target_dir: str | Path | None) -> Path:
    directory = Path(target_dir) if target_dir is not None else REPORT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _write(path: Path, text: str) -> Path:
    """UTF-8 with CRLF, the same convention as the other reports."""
    payload = text.replace("\r\n", "\n").replace("\n", "\r\n")
    path.write_bytes(payload.encode("utf-8"))
    return path


def _runtime_from_spec_json(raw: Any) -> Mapping[str, Any] | None:
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    runtime = payload.get("runtime")
    return runtime if isinstance(runtime, Mapping) else None


def _version_rows(strategy_id: str | None,
                  repository_path: str | Path | None) -> tuple[Any, ...]:
    if not strategy_id:
        return ()
    try:
        return tuple(strategy_service.list_versions(strategy_id,
                                                    repository_path=repository_path))
    except Exception:  # pragma: no cover - a missing strategy must not break export
        return ()


def export_experiment_report(experiment_id: str, *,
                             repository_path: str | Path | None = None,
                             target_dir: str | Path | None = None) -> Path:
    """Write ``output/research/experiment_<id>.md`` and return the path."""
    repository = _repository(repository_path)
    try:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ResearchReportError(f"找不到實驗: {experiment_id}")
        run_rows = repository.list_experiment_runs(str(experiment_id))
        runtime = None
        specs = []
        for run_row in run_rows:
            raw = run_row.get("spec_json") if isinstance(run_row, Mapping) else None
            if raw:
                specs.append(SimpleNamespace(
                    spec_id=str(run_row.get("spec_id") or ""),
                    spec_json=str(raw)))
            if runtime is None:
                runtime = _runtime_from_spec_json(raw)
        experiment = experiment_service.get_experiment(
            str(experiment_id), repository_path=repository_path)
        results = experiment_service.experiment_results(
            str(experiment_id), repository_path=repository_path)
        versions = _version_rows(experiment.base_strategy_id, repository_path)
    finally:
        repository.close()

    text = report_renderer.render_experiment_report(
        experiment, runs=tuple(specs), results=tuple(results),
        runtime=runtime, versions=versions)
    return _write(_target(target_dir) / f"experiment_{experiment_id}.md", text)


def export_validation_report(study_id: str, *,
                             repository_path: str | Path | None = None,
                             target_dir: str | Path | None = None,
                             include_sensitivity: bool = True) -> Path:
    """Write ``output/research/study_<id>.md`` and return the path."""
    repository = _repository(repository_path)
    try:
        row = repository.load_validation_study(str(study_id))
        if row is None:
            raise ResearchReportError(f"找不到驗證研究: {study_id}")
        runtime = None
        for fold_row in repository.list_validation_folds(str(study_id)):
            runtime = runtime or _runtime_from_spec_json(fold_row.get("spec_json"))
        study = validation_service.get_validation_study(
            str(study_id), repository_path=repository_path)
        folds = validation_service.fold_results(
            str(study_id), repository_path=repository_path)
        summary = validation_service.validation_summary(
            str(study_id), repository_path=repository_path)
        significance = validation_service.significance_report(
            str(study_id), repository_path=repository_path)
        versions = _version_rows(study.base_strategy_id, repository_path)
    finally:
        repository.close()

    sensitivity = None
    if include_sensitivity:
        try:
            targets = [item for item in experiment_service.list_experiments(
                repository_path=repository_path, limit=50)
                if getattr(item, "base_strategy_id", None) == study.base_strategy_id]
            if targets:
                sensitivity = validation_service.sensitivity_report(
                    targets[0].experiment_id, repository_path=repository_path)
        except Exception:  # pragma: no cover - sensitivity is optional
            sensitivity = None

    text = report_renderer.render_validation_report(
        study, folds=tuple(folds), summary=summary,
        significance=tuple(significance), sensitivity=sensitivity,
        runtime=runtime, versions=versions)
    return _write(_target(target_dir) / f"study_{study_id}.md", text)


__all__ = [
    "PROJECT_ROOT",
    "REPORT_DIR",
    "ResearchReportError",
    "export_experiment_report",
    "export_validation_report",
]
