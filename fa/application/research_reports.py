# -*- coding: utf-8 -*-
"""Read-only report export for G5/G6 (application layer).

Reads one experiment or validation study through **read-only** connections,
renders the Markdown with the pure reporters and writes it under
``output/research`` (or a self-contained bundle under ``bundles/``).  Nothing is
recomputed, no database row is written, and an outdated database raises
``DatabaseUpgradeRequired`` instead of being migrated by a viewer.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from fa.application import experiments as experiment_service
from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.data.database.repository import Repository
from fa.data.database.schema import SCHEMA_VERSION
from fa.reporting import research_bundle as bundle_module
from fa.reporting import research_charts as charts
from fa.reporting import research_report as report_renderer
from fa.reporting import research_svg as svg

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = PROJECT_ROOT / "output" / "research"
BUNDLE_DIR = REPORT_DIR / "bundles"

#: Metrics used for the two scatter charts when an experiment has a single axis.
_SECONDARY_METRICS = ("sharpe", "cagr", "max_drawdown", "turnover")


class ResearchReportError(ValueError):
    """The requested study or experiment cannot be exported."""


def _repository(path: str | Path | None) -> Repository:
    if path is None:
        raise ResearchReportError(
            "匯出研究報告需要明確指定資料庫路徑（不接受隱含的預設資料庫）。")
    return Repository(Path(path), read_only=True)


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
        return tuple(strategy_service.list_versions(
            strategy_id, repository_path=repository_path, read_only=True))
    except Exception:  # pragma: no cover - a missing strategy must not break export
        return ()


def _git_commit() -> str:
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT,
                                capture_output=True, text=True, timeout=10,
                                check=False)
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - no git
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _experiment_payload(experiment_id: str,
                        repository_path: str | Path | None) -> dict[str, Any]:
    repository = _repository(repository_path)
    path = Path(repository_path)
    try:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ResearchReportError(f"找不到實驗: {experiment_id}")
        run_rows = list(repository.list_experiment_runs(str(experiment_id)))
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
            str(experiment_id), repository_path=path, read_only=True)
        results = tuple(experiment_service.experiment_results(
            str(experiment_id), repository_path=path, read_only=True))
        versions = _version_rows(experiment.base_strategy_id, path)
        run_ids = tuple(sorted({str(item.run_id) for item in results
                                if getattr(item, "run_id", None)}))
        fingerprints = _fingerprints(repository, run_ids)
    finally:
        repository.close()
    return {"experiment": experiment, "results": results, "specs": tuple(specs),
            "runtime": runtime, "versions": versions, "run_ids": run_ids,
            "fingerprints": fingerprints}


def _validation_payload(study_id: str, repository_path: str | Path | None,
                        sensitivity_experiment_id: str | None) -> dict[str, Any]:
    repository = _repository(repository_path)
    path = Path(repository_path)
    try:
        row = repository.load_validation_study(str(study_id))
        if row is None:
            raise ResearchReportError(f"找不到驗證研究: {study_id}")
        runtime = None
        for fold_row in repository.list_validation_folds(str(study_id)):
            runtime = runtime or _runtime_from_spec_json(fold_row.get("spec_json"))
        study = validation_service.get_validation_study(
            str(study_id), repository_path=path, read_only=True)
        folds = tuple(validation_service.fold_results(
            str(study_id), repository_path=path, read_only=True))
        summary = validation_service.validation_summary(
            str(study_id), repository_path=path, read_only=True)
        significance = tuple(validation_service.significance_report(
            str(study_id), repository_path=path, read_only=True))
        versions = _version_rows(study.base_strategy_id, path)
        sensitivity = None
        if sensitivity_experiment_id:
            try:
                sensitivity = validation_service.sensitivity_report(
                    str(sensitivity_experiment_id), repository_path=path,
                    read_only=True)
            except (experiment_service.ExperimentNotFound,
                    validation_service.ValidationError) as exc:
                raise ResearchReportError(
                    f"找不到敏感度實驗: {sensitivity_experiment_id}（{exc}）") from exc
        run_ids = tuple(sorted({str(value) for fold in folds
                                for value in (fold.is_run_id, fold.oos_run_id) if value}))
        fingerprints = _fingerprints(repository, run_ids)
    finally:
        repository.close()
    return {"study": study, "folds": folds, "summary": summary,
            "significance": significance, "sensitivity": sensitivity,
            "runtime": runtime, "versions": versions, "run_ids": run_ids,
            "fingerprints": fingerprints}


def _fingerprints(repository: Repository, run_ids: tuple[str, ...]) -> tuple[str, ...]:
    digests: set[str] = set()
    for run_id in run_ids:
        try:
            run = repository.load_backtest_run(run_id)
        except Exception:  # pragma: no cover - a pruned run must not break export
            continue
        if run is not None and run.data_fingerprint:
            digests.add(str(run.data_fingerprint))
    return tuple(sorted(digests))


def export_experiment_report(experiment_id: str, *,
                             repository_path: str | Path | None = None,
                             target_dir: str | Path | None = None) -> Path:
    """Write ``output/research/experiment_<id>.md`` and return the path."""
    payload = _experiment_payload(experiment_id, repository_path)
    text = report_renderer.render_experiment_report(
        payload["experiment"], runs=payload["specs"], results=payload["results"],
        runtime=payload["runtime"], versions=payload["versions"])
    return _write(_target(target_dir) / f"experiment_{experiment_id}.md", text)


def export_validation_report(study_id: str, *,
                             repository_path: str | Path | None = None,
                             target_dir: str | Path | None = None,
                             sensitivity_experiment_id: str | None = None) -> Path:
    """Write ``output/research/study_<id>.md`` and return the path.

    The sensitivity section is only rendered when the caller names the
    experiment explicitly; guessing by ``base_strategy_id`` could attach the
    wrong sweep to the study.
    """
    payload = _validation_payload(study_id, repository_path,
                                  sensitivity_experiment_id)
    text = report_renderer.render_validation_report(
        payload["study"], folds=payload["folds"], summary=payload["summary"],
        significance=payload["significance"], sensitivity=payload["sensitivity"],
        runtime=payload["runtime"], versions=payload["versions"])
    return _write(_target(target_dir) / f"study_{study_id}.md", text)


def _axes(experiment: Any) -> tuple[str, ...]:
    return tuple(str(axis.name) for axis in getattr(experiment, "parameter_space", ()))


def _experiment_charts(experiment: Any, results: tuple[Any, ...]) -> dict[str, str]:
    axes = _axes(experiment)
    metric = str(getattr(experiment, "selection_metric", "sharpe"))
    charts_svg: dict[str, str] = {}
    primary = axes[0] if axes else "variant"
    title = f"{getattr(experiment, 'name', '')}：{metric}"
    series = charts.experiment_scatter(results, axis=axes[0], metric=metric) \
        if axes else charts.experiment_scatter(results, axis="variant", metric=metric)
    charts_svg["charts/scatter.svg"] = svg.scatter_svg(
        series, title=title, x_label=charts.AXIS_LABELS.get(primary, primary),
        y_label=charts.METRIC_LABELS.get(metric, metric))
    if len(axes) >= 2:
        grid = charts.experiment_heatmap(results, x_axis=axes[0], y_axis=axes[1],
                                         metric=metric)
        charts_svg["charts/heatmap.svg"] = svg.heatmap_svg(grid, title=title)
    else:
        second = next((name for name in _SECONDARY_METRICS if name != metric),
                      metric)
        series = charts.experiment_scatter(results, axis=axes[0], metric=second) \
            if axes else charts.experiment_scatter(results, axis="variant",
                                                   metric=second)
        charts_svg["charts/scatter_secondary.svg"] = svg.scatter_svg(
            series, title=f"{getattr(experiment, 'name', '')}：{second}",
            x_label=charts.AXIS_LABELS.get(primary, primary),
            y_label=charts.METRIC_LABELS.get(second, second))
    return charts_svg


def _validation_charts(study: Any, folds: tuple[Any, ...]) -> dict[str, str]:
    metric = str(getattr(getattr(study, "config", None), "selection_metric", "sharpe"))
    timeline = charts.fold_timeline(folds)
    return {
        "charts/timeline.svg": svg.timeline_svg(timeline),
        "charts/is_oos.svg": svg.is_oos_svg(list(timeline.folds), metric),
    }


def export_research_bundle(kind: str, source_id: str, *,
                           repository_path: str | Path | None = None,
                           target_dir: str | Path | None = None,
                           force: bool = False) -> Path:
    """Write ``<kind>_<id>/`` plus ``<kind>_<id>.zip`` and return the zip path."""
    kind = str(kind).strip().lower()
    if kind not in ("experiment", "validation"):
        raise ResearchReportError(f"未知的研究包類型: {kind}")
    if repository_path is None:
        raise ResearchReportError(
            "匯出研究包需要明確指定資料庫路徑（不接受隱含的預設資料庫）。")
    base = _target(target_dir) if target_dir is not None else BUNDLE_DIR
    directory = base / f"{kind}_{source_id}"
    zip_path = base / f"{kind}_{source_id}.zip"
    if not force:
        if directory.exists():
            raise bundle_module.BundleExists(f"研究包目錄已存在：{directory}")
        if zip_path.exists():
            raise bundle_module.BundleExists(f"研究包壓縮檔已存在：{zip_path}")
    else:
        shutil.rmtree(directory, ignore_errors=True)
        zip_path.unlink(missing_ok=True)

    try:
        if kind == "experiment":
            payload = _experiment_payload(source_id, repository_path)
            text = report_renderer.render_experiment_report(
                payload["experiment"], runs=payload["specs"],
                results=payload["results"], runtime=payload["runtime"],
                versions=payload["versions"])
            chart_texts = _experiment_charts(payload["experiment"],
                                             payload["results"])
        else:
            payload = _validation_payload(source_id, repository_path, None)
            text = report_renderer.render_validation_report(
                payload["study"], folds=payload["folds"], summary=payload["summary"],
                significance=payload["significance"],
                sensitivity=payload["sensitivity"], runtime=payload["runtime"],
                versions=payload["versions"])
            chart_texts = _validation_charts(payload["study"], payload["folds"])

        directory.mkdir(parents=True, exist_ok=False)
        report_path = _write(directory / "report.md", text)
        for relative, content in sorted(chart_texts.items()):
            target = directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
        manifest = bundle_module.BundleManifest(
            kind=kind,
            source_id=str(source_id),
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            report=bundle_module.file_entry(directory, report_path.name),
            charts=tuple(bundle_module.file_entry(directory, relative)
                         for relative in sorted(chart_texts)),
            run_ids=payload["run_ids"],
            data_fingerprints=payload["fingerprints"],
            warnings=tuple(getattr(payload.get("summary"), "warnings", ()) or ()),
            git_commit=_git_commit(),
            schema_version=SCHEMA_VERSION,
        )
        bundle_module.write_manifest(directory, manifest)

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(directory).as_posix())
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
        raise
    return zip_path


__all__ = [
    "PROJECT_ROOT",
    "REPORT_DIR",
    "BUNDLE_DIR",
    "ResearchReportError",
    "export_experiment_report",
    "export_validation_report",
    "export_research_bundle",
]
