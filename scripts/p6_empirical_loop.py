# -*- coding: utf-8 -*-
"""P6 — run the full research loop on the production database, with a verified backup.

The write path is deliberately staged:

1. ``backup``      copy the live database (plus ``-wal``/``-shm``) and record
                   every byte and SHA-256 in ``backup_manifest.json``;
2. ``rehearse``    run the entire loop (strategies → base runs → experiment →
                   validation studies → bundles) on a throwaway copy;
3. ``verify-copy`` replay every relational check and verify the bundles against
                   the copy;
4. ``apply``       write the production database only after the copy passed,
                   refusing unless ``--i-have-authorisation`` is given;
5. ``verify``      re-check the production counts, schema and bundles;
6. ``restore``     roll back from the manifest if anything went wrong.

Run with::

    python scripts/p6_empirical_loop.py backup --db data/database/fund_analyzer.db
    python scripts/p6_empirical_loop.py rehearse --db data/database/fund_analyzer.db --workdir C:\Temp\p6_loop
    python scripts/p6_empirical_loop.py verify-copy --copy C:\Temp\p6_loop\loop.db
    python scripts/p6_empirical_loop.py apply --db data/database/fund_analyzer.db --backup <dir>\fund_analyzer.db --i-have-authorisation
    python scripts/p6_empirical_loop.py verify --db data/database/fund_analyzer.db
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import backtesting as backtesting_service  # noqa: E402
from fa.application import experiments as experiments_service  # noqa: E402
from fa.application import research_reports  # noqa: E402
from fa.application import strategies as strategies_service  # noqa: E402
from fa.application import validation as validation_service  # noqa: E402
from fa.backtesting.models import (Instrument, RebalanceFrequency,  # noqa: E402
                                   RebalanceRule, StrategySpec, Weighting)
from fa.data.database.guard import (  # noqa: E402
    ProductionDatabaseError,
    require_writable,
)

DEFAULT_DB = ROOT / "data" / "database" / "fund_analyzer.db"
BACKUP_ROOT = ROOT / "data" / "database" / "backups"
BUNDLE_DIR = ROOT / "output" / "research" / "bundles"

EXPECTED_SCHEMA = 11
EXPECTED_TABLES = 30           # includes sqlite_sequence, as P2 counted it
EXPECTED_MODELS = 20           # runs that already existed before P6
PLANNED_BASE_RUNS = 3
PLANNED_EXPERIMENT_RUNS = 4
PLANNED_VALIDATION_RUNS = 42   # 2 studies × 7 folds × (2 trials + 1 OOS)
PLANNED_STUDY_FOLDS = 7
PLANNED_TRIALS_PER_FOLD = 2

WINDOW_START = date(2024, 1, 2)
WINDOW_END = date(2026, 11, 24)
S2_START = date(2025, 1, 2)
S2_END = date(2026, 11, 18)

COUNT_TABLES = (
    "strategy_definitions", "strategy_versions", "research_experiments",
    "research_experiment_runs", "validation_studies", "validation_folds",
    "validation_trials", "strategy_backtest_runs", "market_prices",
    "fx_rates", "data_update_runs",
)
BACKUP_ROW_TABLES = (
    "strategy_definitions", "strategy_versions", "research_experiments",
    "validation_studies", "strategy_backtest_runs", "market_prices",
    "fx_rates", "data_update_runs",
)


class ScriptError(RuntimeError):
    """A check failed or the script cannot proceed."""


class StageError(ScriptError):
    """One loop stage raised; carries the stage name for the failure line."""

    def __init__(self, stage: str, error: BaseException) -> None:
        self.stage = stage
        self.error = error
        super().__init__(f"{stage}: {type(error).__name__}: {error}")


# -- basic helpers ------------------------------------------------------------
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return int(row[0]) if row else 0


def _table_count(connection: sqlite3.Connection) -> int:
    return int(connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0])


def _counts(path: Path) -> dict[str, int]:
    with _connect(path) as connection:
        return {table: int(connection.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in COUNT_TABLES}


def _checks(path: Path) -> tuple[int, int]:
    with _connect(path) as connection:
        return _schema_version(connection), _table_count(connection)


def expected_runs(existing: int = EXPECTED_MODELS) -> int:
    """69 = 20 existing + 3 base + 4 experiment + 42 validation."""
    return (int(existing) + PLANNED_BASE_RUNS + PLANNED_EXPERIMENT_RUNS
            + PLANNED_VALIDATION_RUNS)


def _expected_after(existing: int = EXPECTED_MODELS) -> dict[str, int]:
    return {
        "strategy_definitions": 3,
        "strategy_versions": 3,
        "research_experiments": 1,
        "research_experiment_runs": PLANNED_EXPERIMENT_RUNS,
        "validation_studies": 2,
        "validation_folds": 2 * PLANNED_STUDY_FOLDS,
        "validation_trials": 2 * PLANNED_STUDY_FOLDS * PLANNED_TRIALS_PER_FOLD,
        "strategy_backtest_runs": expected_runs(existing),
        "data_update_runs": 1,
        "market_prices": 6612,
        "fx_rates": 2337,
    }


EXPECTED_AFTER = _expected_after()


def _mismatches(counts: Mapping[str, int],
                expect: Mapping[str, int]) -> list[str]:
    return [f"{table}: 期望 {wanted}，實得 {counts.get(table, 0)}"
            for table, wanted in expect.items() if counts.get(table, 0) != wanted]


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", encoding="utf-8")


# -- strategies ---------------------------------------------------------------
def _s1_spec() -> StrategySpec:
    return StrategySpec(
        spec_id="P6-S1",
        universe=(Instrument("LLY", "US", "USD"), Instrument("JNJ", "US", "USD")),
        weighting=Weighting.FIXED,
        start=WINDOW_START, end=WINDOW_END,
        initial_capital=1_000_000.0,
        rebalance=RebalanceRule(RebalanceFrequency.MONTHLY, anchor=1),
        target_weights={"LLY": 0.6, "JNJ": 0.4},
        drift_threshold=0.02,
        base_currency="CNY", benchmark=".NDX")


def _s1_v2_spec() -> StrategySpec:
    return StrategySpec(
        spec_id="P6-S1-v2",
        universe=(Instrument("LLY", "US", "USD"), Instrument("JNJ", "US", "USD")),
        weighting=Weighting.EQUAL,
        start=WINDOW_START, end=WINDOW_END,
        initial_capital=1_000_000.0,
        rebalance=RebalanceRule(RebalanceFrequency.MONTHLY, anchor=1),
        drift_threshold=0.02,
        base_currency="CNY", benchmark=".NDX")


def _s2_spec() -> StrategySpec:
    return StrategySpec(
        spec_id="P6-S2",
        universe=(Instrument("NOVN", "EBS", "CHF"),
                  Instrument("ROP SW", "EBS", "CHF")),
        weighting=Weighting.EQUAL,
        start=S2_START, end=S2_END,
        initial_capital=1_000_000.0,
        rebalance=RebalanceRule(RebalanceFrequency.MONTHLY, anchor=1),
        drift_threshold=0.02,
        base_currency="CNY", benchmark=".NDX")


# -- the loop -----------------------------------------------------------------
def _stage(name: str, db: Path) -> None:
    print(f"STAGE {name} rows={json.dumps(_counts(db), sort_keys=True)}")


def _run_stage(stage: str, callback: Callable[[], Any]) -> Any:
    try:
        return callback()
    except StageError:
        raise
    except Exception as exc:  # noqa: BLE001 - the stage name is the payload
        raise StageError(stage, exc) from exc


def run_loop(db: Path, *, bundle_dir: Path) -> dict[str, Any]:
    """Run every application call once, in the fixed P6 order."""
    bundle_dir.mkdir(parents=True, exist_ok=True)

    s1 = _run_stage("create_strategy_S1", lambda: strategies_service.create_strategy(
        _s1_spec(), "P6 S1 — fixed weights", repository_path=db))
    _stage("create_strategy_S1", db)
    s1_v2 = _run_stage("create_strategy_S1_v2", lambda: strategies_service.create_strategy(
        _s1_v2_spec(), "P6 S1-v2 — equal weight", repository_path=db))
    _stage("create_strategy_S1_v2", db)
    s2 = _run_stage("create_strategy_S2", lambda: strategies_service.create_strategy(
        _s2_spec(), "P6 S2 — Swiss equal weight", repository_path=db))
    _stage("create_strategy_S2", db)

    base = (("S1", _s1_spec(), s1), ("S1-v2", _s1_v2_spec(), s1_v2),
            ("S2", _s2_spec(), s2))
    base_runs: list[str] = []
    for label, spec, saved in base:
        result = _run_stage(f"run_strategy_{label}", lambda spec=spec, saved=saved: (
            backtesting_service.run_strategy(
                spec, repository_path=db, force=True,
                strategy_version_id=saved.current_version_id)))
        base_runs.append(result.run.run_id)
        _stage(f"run_strategy_{label}", db)

    definition = experiments_service.ExperimentDefinition(
        name="P6 empirical loop — drift and rebalance",
        objective="Show that the full research loop runs on the production database.",
        base_version_id=s1_v2.current_version_id,
        evaluation_start=WINDOW_START, evaluation_end=WINDOW_END,
        parameter_space=(
            experiments_service.ParameterAxis(
                "rebalance_frequency", ("monthly", "weekly")),
            experiments_service.ParameterAxis(
                "drift_threshold", (0.0, 0.02)),
        ),
        benchmark=".NDX", selection_metric="sharpe",
        max_runs=20, policy="continue_on_error")
    experiment = _run_stage("create_experiment", lambda: (
        experiments_service.create_experiment(definition, repository_path=db)))
    _stage("create_experiment", db)
    _run_stage("preflight_experiment", lambda: (
        experiments_service.preflight_experiment(experiment.experiment_id,
                                                 repository_path=db)))
    _stage("preflight_experiment", db)
    _run_stage("run_experiment", lambda: (
        experiments_service.run_experiment(experiment.experiment_id,
                                           repository_path=db, force=True)))
    _stage("run_experiment", db)

    studies = []
    for name, anchored in (("P6 rolling walk-forward", False),
                           ("P6 anchored walk-forward", True)):
        config = validation_service.WalkForwardConfig(
            train_sessions=252, test_sessions=63, step_sessions=63,
            anchored=anchored, selection_metric="sharpe",
            min_train_sessions=126, min_test_sessions=21)
        study = _run_stage(f"create_validation_study_{len(studies) + 1}", lambda: (
            validation_service.create_validation_study({
                "name": name,
                "base_version_id": s1_v2.current_version_id,
                "start": WINDOW_START, "end": WINDOW_END,
                "config": config,
                "parameter_space": [experiments_service.ParameterAxis(
                    "drift_threshold", (0.0, 0.02))],
                "benchmark": ".NDX",
            }, repository_path=db)))
        _stage(f"create_validation_study_{len(studies) + 1}", db)
        _run_stage(f"preflight_validation_study_{len(studies) + 1}", lambda: (
            validation_service.preflight_validation_study(
                study.study_id, repository_path=db)))
        _stage(f"preflight_validation_study_{len(studies) + 1}", db)
        final = _run_stage(f"run_validation_study_{len(studies) + 1}", lambda: (
            validation_service.run_validation_study(study.study_id,
                                                    repository_path=db,
                                                    force=True)))
        _stage(f"run_validation_study_{len(studies) + 1}", db)
        studies.append(final)

    bundles: list[str] = []
    for kind, source_id in (("experiment", experiment.experiment_id),
                            ("validation", studies[0].study_id),
                            ("validation", studies[1].study_id)):
        archive = _run_stage(f"export_{kind}", lambda kind=kind, source_id=source_id: (
            research_reports.export_research_bundle(
                kind, source_id, repository_path=db, target_dir=bundle_dir)))
        bundles.append(str(archive))
        _stage(f"export_{kind}", db)

    return {
        "counts": _counts(db),
        "base_runs": base_runs,
        "experiment_id": experiment.experiment_id,
        "study_ids": [study.study_id for study in studies],
        "bundles": bundles,
    }


# -- backup -------------------------------------------------------------------
def _manifest_path(directory: Path) -> Path:
    return directory / "backup_manifest.json"


def _resolve_backup(target: Path) -> tuple[Path, Path]:
    """Return ``(directory, database_file)`` for a --backup value."""
    target = target.resolve()
    directory = target if target.is_dir() else target.parent
    database = target if target.is_file() else directory / DEFAULT_DB.name
    if not _manifest_path(directory).is_file():
        raise ScriptError(f"找不到 backup_manifest.json：{directory}")
    if not database.is_file():
        raise ScriptError(f"找不到備份資料庫：{database}")
    return directory, database


def load_manifest(directory: Path) -> dict[str, Any]:
    path = _manifest_path(directory)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScriptError(f"讀不到 backup_manifest.json：{exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
        raise ScriptError("backup_manifest.json 格式不正確")
    return payload


def backup(db: Path, out: Path | None = None) -> Path:
    db = db.resolve()
    if not db.is_file():
        raise ScriptError(f"找不到資料庫：{db}")
    directory = (out or (BACKUP_ROOT / f"p6_{_utc_stamp()}")).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []
    for suffix in ("", "-wal", "-shm"):
        source = db.with_name(db.name + suffix)
        name = source.name
        if not source.exists():
            files.append({"path": name, "bytes": 0, "sha256": "",
                          "missing": True})
            continue
        target = directory / name
        if target.exists():
            raise ScriptError(f"備份目錄已有同名檔案：{target}")
        shutil.copy2(source, target)
        files.append({"path": name, "bytes": target.stat().st_size,
                      "sha256": sha256_file(target), "missing": False})
    schema, tables = _checks(db)
    manifest = {
        "created_at": _now_text(),
        "kind": "p6-empirical",
        "schema_version": schema,
        "tables": tables,
        "source": {"path": _relative(db), "bytes": db.stat().st_size,
                   "sha256": sha256_file(db)},
        "files": files,
        "row_counts": {table: _counts(db)[table] for table in BACKUP_ROW_TABLES},
        "plan": {"strategy_definitions": 3, "strategy_versions": 3,
                 "research_experiments": 1, "validation_studies": 2,
                 "validation_studies_folds": [PLANNED_STUDY_FOLDS,
                                               PLANNED_STUDY_FOLDS],
                 "strategy_backtest_runs": expected_runs()},
    }
    _write_json(_manifest_path(directory), manifest)
    print(f"BACKUP: OK {directory}")
    for entry in files:
        if entry["missing"]:
            print(f"  (missing) {entry['path']}")
        else:
            print(f"  {entry['bytes']} {entry['sha256']} {entry['path']}")
    return directory


# -- copy / restore -----------------------------------------------------------
def _copy_database(source: Path, target: Path) -> None:
    for suffix in ("-wal", "-shm"):
        stale = target.with_name(target.name + suffix)
        if stale.exists():
            stale.unlink()
    shutil.copy2(source, target)
    for suffix in ("-wal", "-shm"):
        sidecar = source.with_name(source.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            shutil.copy2(sidecar, target.with_name(target.name + suffix))


def rehearse(db: Path, workdir: Path) -> dict[str, Any]:
    db = db.resolve()
    if not db.is_file():
        raise ScriptError(f"找不到資料庫：{db}")
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    copy = workdir / "loop.db"
    _copy_database(db, copy)
    bundle_dir = workdir / "bundles"
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    try:
        payload = run_loop(copy, bundle_dir=bundle_dir)
    except StageError as exc:
        print(f"REHEARSE: FAILED at {exc.stage}: "
              f"{type(exc.error).__name__}: {exc.error}")
        raise
    manifest = {
        "created_at": _now_text(),
        "copy": {"path": str(copy), "bytes": copy.stat().st_size,
                 "sha256": sha256_file(copy)},
        "bundle_dir": str(bundle_dir),
        "bundles": payload["bundles"],
        "counts": payload["counts"],
    }
    _write_json(workdir / "rehearse_manifest.json", manifest)
    print(f"REHEARSE: OK counts={json.dumps(payload['counts'], sort_keys=True)}")
    return payload


def _check_manifest_file(directory: Path, entry: Mapping[str, Any]) -> Path:
    path = directory / str(entry.get("path") or "")
    if not path.is_file():
        raise ScriptError(f"備份缺少檔案：{path}")
    wanted = str(entry.get("sha256") or "")
    if wanted and sha256_file(path) != wanted:
        raise ScriptError(f"備份檔案 SHA-256 不符：{path}")
    return path


def _atomic_copy(source: Path, target: Path) -> None:
    """Copy into ``target`` through a same-directory temp file.

    A failed copy never removes the old target: the temp file is replaced into
    place only after ``shutil.copy2`` finished, so a crash mid-copy leaves the
    previous database (or sidecar) untouched.
    """
    temporary = target.with_name(target.name + ".restore-tmp")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def restore(db: Path, backup_path: Path, *, allow_production: bool = False) -> str:
    require_writable(db, allow_production=allow_production,
                     tool="p6_empirical_loop restore")
    db = db.resolve()
    directory, _ = _resolve_backup(backup_path)
    manifest = load_manifest(directory)
    files = {str(entry["path"]): entry for entry in manifest["files"]}
    database = _check_manifest_file(directory, files[db.name])
    _atomic_copy(database, db)
    for suffix in ("-wal", "-shm"):
        name = db.name + suffix
        target = db.with_name(name)
        if target.exists():
            target.unlink()
        entry = files.get(name)
        if entry is None or entry.get("missing"):
            continue
        source = directory / name
        if source.is_file() and source.stat().st_size:
            _atomic_copy(source, target)
    digest = sha256_file(db)
    source_digest = str(manifest.get("source", {}).get("sha256") or "")
    if source_digest and digest != source_digest:
        raise ScriptError(f"還原後 SHA-256 不符：{digest} != {source_digest}")
    print(f"RESTORE: OK {digest}")
    return digest


# -- verification -------------------------------------------------------------
def _bundle_dirs(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    found = sorted([path for path in directory.glob("experiment_*") if path.is_dir()]
                   + [path for path in directory.glob("validation_*") if path.is_dir()])
    return found


def _verify_bundles(bundle_dir: Path, database: Path) -> list[str]:
    directories = _bundle_dirs(bundle_dir)
    if len(directories) != 3:
        raise ScriptError(f"研究包數量不是 3：{len(directories)}（{bundle_dir}）")
    errors: list[str] = []
    for directory in directories:
        result = research_reports.verify_research_bundle(
            directory, database_path=database)
        if not result.ok:
            errors.append(f"{directory.name}: {result.error}")
    if errors:
        raise ScriptError("研究包驗證失敗：" + "；".join(errors))
    return [directory.name for directory in directories]


def _verify_relational(copy: Path, *, bundle_dir: Path) -> list[str]:
    with _connect(copy) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ScriptError(f"integrity_check 失敗：{integrity}")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise ScriptError("foreign_key_check 有違規")
        statuses = [row[0] for row in connection.execute(
            "SELECT status FROM research_experiment_runs")]
        if len(statuses) != PLANNED_EXPERIMENT_RUNS or any(
                status not in ("completed", "reused") for status in statuses):
            raise ScriptError(f"實驗變體狀態異常：{statuses}")
        study_rows = connection.execute(
            "SELECT study_id, status FROM validation_studies").fetchall()
        if len(study_rows) != 2 or any(row[1] != "completed"
                                       for row in study_rows):
            raise ScriptError(f"驗證研究狀態異常：{study_rows}")
        for study_id, _status in study_rows:
            folds = connection.execute(
                "SELECT fold_no, selected_trial_no FROM validation_folds "
                "WHERE study_id = ? ORDER BY fold_no", (study_id,)).fetchall()
            if len(folds) != PLANNED_STUDY_FOLDS:
                raise ScriptError(f"研究 {study_id} folds={len(folds)}")
            for fold_no, selected in folds:
                trial_count = connection.execute(
                    "SELECT COUNT(*) FROM validation_trials "
                    "WHERE study_id = ? AND fold_no = ?",
                    (study_id, fold_no)).fetchone()[0]
                if trial_count != PLANNED_TRIALS_PER_FOLD:
                    raise ScriptError(
                        f"研究 {study_id} fold {fold_no} trials={trial_count}")
                if selected is not None:
                    known = connection.execute(
                        "SELECT COUNT(*) FROM validation_trials WHERE study_id = ? "
                        "AND fold_no = ? AND trial_no = ?",
                        (study_id, fold_no, selected)).fetchone()[0]
                    if not known:
                        raise ScriptError(
                            f"研究 {study_id} fold {fold_no} "
                            f"selected_trial_no={selected} 不在 trials 內")
        # The engine stamps ``strategy_version_id`` on the three base runs only;
        # experiment and validation runs are derived (their version is implied by
        # the experiment/study) and stay NULL, so the pre-P6 runs and the 46
        # derived runs are both NULL by design.
        unversioned = connection.execute(
            "SELECT COUNT(*) FROM strategy_backtest_runs "
            "WHERE strategy_version_id IS NULL").fetchone()[0]
        expected_unversioned = (EXPECTED_MODELS + PLANNED_EXPERIMENT_RUNS
                                + PLANNED_VALIDATION_RUNS)
        if unversioned != expected_unversioned:
            raise ScriptError(
                f"未帶版本的 run 數異常：{unversioned}"
                f"（期望 {expected_unversioned}）")
        versioned = connection.execute(
            "SELECT COUNT(*) FROM strategy_backtest_runs "
            "WHERE strategy_version_id IS NOT NULL").fetchone()[0]
        if versioned != PLANNED_BASE_RUNS:
            raise ScriptError(
                f"帶版本的 run 數異常：{versioned}（期望 {PLANNED_BASE_RUNS}）")
        empty = connection.execute(
            "SELECT COUNT(*) FROM strategy_backtest_runs "
            "WHERE data_fingerprint IS NULL OR data_fingerprint = ''"
        ).fetchone()[0]
        if empty:
            raise ScriptError(f"{empty} 筆 run 缺少 data_fingerprint")
    return _verify_bundles(bundle_dir, copy)


def _verify_state(db: Path, *, expect: Mapping[str, int],
                  bundle_dir: Path) -> dict[str, Any]:
    if not db.is_file():
        raise ScriptError(f"找不到資料庫：{db}")
    counts = _counts(db)
    mismatches = _mismatches(counts, expect)
    schema, tables = _checks(db)
    if schema != EXPECTED_SCHEMA:
        mismatches.append(f"schema_version：期望 {EXPECTED_SCHEMA}，實得 {schema}")
    if tables != EXPECTED_TABLES:
        mismatches.append(f"tables：期望 {EXPECTED_TABLES}，實得 {tables}")
    if mismatches:
        raise ScriptError("counts 不符：" + "；".join(mismatches))
    bundles = _verify_bundles(bundle_dir, db)
    return {"counts": counts, "schema": schema, "tables": tables,
            "bundles": bundles, "db_sha256": sha256_file(db)}


def verify_copy(copy: Path, *, bundle_dir: Path | None = None) -> dict[str, Any]:
    copy = copy.resolve()
    state = _verify_state(copy, expect=EXPECTED_AFTER,
                          bundle_dir=(bundle_dir or copy.parent / "bundles"))
    _verify_relational(copy, bundle_dir=(bundle_dir or copy.parent / "bundles"))
    print("VERIFY-COPY: OK bundles=3")
    return state


def verify(db: Path, *, bundle_dir: Path | None = None) -> dict[str, Any]:
    state = _verify_state(db.resolve(), expect=EXPECTED_AFTER,
                          bundle_dir=(bundle_dir or BUNDLE_DIR))
    schema, tables = _checks(db.resolve())
    if schema != EXPECTED_SCHEMA or tables != EXPECTED_TABLES:
        raise ScriptError("schema/資料表數不符")
    print(f"VERIFY: OK counts={json.dumps(state['counts'], sort_keys=True)} "
          f"db_sha256={state['db_sha256']}")
    return state


# -- apply --------------------------------------------------------------------
def apply(db: Path, backup_path: Path, *, i_have_authorisation: bool,
          bundle_dir: Path | None = None, allow_production: bool = False) -> dict[str, Any]:
    require_writable(db, allow_production=allow_production,
                     tool="p6_empirical_loop apply")
    if not i_have_authorisation:
        print("APPLY: refused — 需要 --i-have-authorisation")
        raise SystemExit(2)
    db = db.resolve()
    if not db.is_file():
        raise ScriptError(f"找不到資料庫：{db}")
    directory, _ = _resolve_backup(backup_path)
    manifest = load_manifest(directory)
    wanted = str((manifest.get("source") or {}).get("sha256") or "")
    current = sha256_file(db)
    if wanted and wanted != current:
        print("APPLY: refused — backup does not match the current database")
        raise SystemExit(2)
    before_counts = _counts(db)
    before_sha = current
    bundle_dir = (bundle_dir or BUNDLE_DIR).resolve()
    created: list[Path] = []
    try:
        payload = run_loop(db, bundle_dir=bundle_dir)
        created = [Path(str(path)).parent for path in payload["bundles"]]
        verify(db, bundle_dir=bundle_dir)
    except BaseException as exc:  # noqa: BLE001 - restore on any failure
        for directory_path in created:
            if directory_path.is_dir() and directory_path.name.startswith(
                    ("experiment_", "validation_")):
                shutil.rmtree(directory_path, ignore_errors=True)
        stage = getattr(exc, "stage", None) or "apply"
        detail = (f"{type(getattr(exc, 'error', exc)).__name__}: "
                  f"{getattr(exc, 'error', exc)}")
        restore(db, backup_path)
        print(f"APPLY: FAILED at {stage}: {detail}; RESTORED: OK")
        raise SystemExit(2)
    after_counts = _counts(db)
    after_sha = sha256_file(db)
    print("APPLY: OK")
    print(f"before={json.dumps(before_counts, sort_keys=True)} sha256={before_sha}")
    print(f"after={json.dumps(after_counts, sort_keys=True)} sha256={after_sha}")
    return {"before_counts": before_counts, "before_sha256": before_sha,
            "after_counts": after_counts, "after_sha256": after_sha,
            "bundles": payload["bundles"]}


# -- CLI ----------------------------------------------------------------------
def _path(value: str) -> Path:
    return Path(value).expanduser()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="P6 empirical loop: backup → rehearse → verify-copy → apply → verify")
    subparsers = parser.add_subparsers(dest="command", required=True)

    backup_parser = subparsers.add_parser("backup", help="copy the live database + manifest")
    backup_parser.add_argument("--db", type=_path, default=DEFAULT_DB)
    backup_parser.add_argument("--out", type=_path, default=None)

    rehearse_parser = subparsers.add_parser("rehearse", help="run the loop on a copy")
    rehearse_parser.add_argument("--db", type=_path, default=DEFAULT_DB)
    rehearse_parser.add_argument("--workdir", type=_path, required=True)

    copy_parser = subparsers.add_parser("verify-copy", help="validate the rehearse copy")
    copy_parser.add_argument("--copy", type=_path, required=True)
    copy_parser.add_argument("--bundles", type=_path, default=None)

    apply_parser = subparsers.add_parser("apply", help="write the production database")
    apply_parser.add_argument("--db", type=_path, default=DEFAULT_DB)
    apply_parser.add_argument("--backup", type=_path, required=True)
    apply_parser.add_argument("--i-have-authorisation", action="store_true")
    apply_parser.add_argument("--allow-production", action="store_true",
                              help="允許寫入正式資料庫（預設拒絕）")
    apply_parser.add_argument("--bundles", type=_path, default=None)

    restore_parser = subparsers.add_parser("restore", help="restore from the manifest")
    restore_parser.add_argument("--db", type=_path, default=DEFAULT_DB)
    restore_parser.add_argument("--backup", type=_path, required=True)
    restore_parser.add_argument("--allow-production", action="store_true",
                                help="允許寫入正式資料庫（預設拒絕）")

    verify_parser = subparsers.add_parser("verify", help="re-check the production database")
    verify_parser.add_argument("--db", type=_path, default=DEFAULT_DB)
    verify_parser.add_argument("--bundles", type=_path, default=None)

    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            backup(args.db, args.out)
        elif args.command == "rehearse":
            rehearse(args.db, args.workdir)
        elif args.command == "verify-copy":
            verify_copy(args.copy, bundle_dir=args.bundles)
        elif args.command == "apply":
            apply(args.db, args.backup,
                  i_have_authorisation=args.i_have_authorisation,
                  bundle_dir=args.bundles,
                  allow_production=args.allow_production)
        elif args.command == "restore":
            restore(args.db, args.backup, allow_production=args.allow_production)
        elif args.command == "verify":
            verify(args.db, bundle_dir=args.bundles)
    except ProductionDatabaseError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except StageError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    except ScriptError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
