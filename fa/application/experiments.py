# -*- coding: utf-8 -*-
"""G3: research experiments.

An experiment is a frozen definition (base strategy version + evaluation window
+ discrete parameter axes) that expands into variants.  Every variant runs
through the existing :func:`fa.application.backtesting.run_strategy`, so the
engine, costs, FX handling and fingerprinting are untouched; this module only
plans, records and reports.

Design rules (see ``docs/technical_specification/G/04_g3_experiments.md``):

* definitions are immutable once preflighted;
* a failed variant is recorded as ``failed``, never as a zero-return run;
* a reused run keeps its original ``run_id`` and is marked ``reused``;
* cancelling keeps finished runs and marks the rest ``cancelled``;
* experiment variants are **not** stamped with ``strategy_version_id`` — their
  spec is the base spec plus overrides, which usually equals no saved version.
"""
from __future__ import annotations

import itertools
import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from fa.application import backtesting as backtesting_service
from fa.application import strategies as strategy_service
from fa.backtesting.models import (
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.backtesting.warmup import CALENDAR_FALLBACK, plan_warmup, strategy_anchor
from fa.config import PROJECT_ROOT
from fa.data.database.repository import Repository
from fa.reporting.experiment_csv import CSV_SUFFIX, results_to_csv, write_csv

DEFAULT_DATABASE = backtesting_service.DEFAULT_DATABASE

EXPERIMENT_CSV_DIR = PROJECT_ROOT / "output" / "research" / "csv"

EXPERIMENT_STATUSES = (
    "draft", "ready", "running", "completed",
    "completed_with_warnings", "failed", "cancelled",
)
VARIANT_STATUSES = (
    "pending", "running", "completed", "reused", "failed", "skipped",
    "cancelled",
)
POLICIES = ("continue_on_error", "stop_on_error")

AXIS_MOMENTUM_WINDOW = "momentum_window"
AXIS_REBALANCE_FREQUENCY = "rebalance_frequency"
AXIS_REBALANCE_ANCHOR = "rebalance_anchor"
AXIS_DRIFT_THRESHOLD = "drift_threshold"
AXIS_TARGET_WEIGHTS = "target_weights"
AXIS_ORDER = (
    AXIS_MOMENTUM_WINDOW,
    AXIS_REBALANCE_FREQUENCY,
    AXIS_REBALANCE_ANCHOR,
    AXIS_DRIFT_THRESHOLD,
    AXIS_TARGET_WEIGHTS,
)
FREQUENCIES = ("daily", "weekly", "monthly", "quarterly")
SELECTION_METRICS = (
    "cagr", "annualised_vol", "sharpe", "sortino", "max_drawdown", "calmar",
    "turnover", "hit_rate", "exposure", "cost_drag", "total_costs_base",
)
# ``max_drawdown`` is stored as a negative number (e.g. -0.236), so "closer to
# zero is better" already means "higher is better"; only genuinely lower-is-
# better cost metrics belong here.
LOWER_IS_BETTER = frozenset({"total_costs_base"})
DEFAULT_SELECTION_METRIC = "sharpe"
MIN_MOMENTUM_WINDOW = 20
MAX_RUNS_LIMIT = 200
WEIGHT_TOLERANCE = 1e-6
NAME_LIMIT = 120
OBJECTIVE_LIMIT = 2000
DEFAULT_MAX_RUNS = 50

PREVIEW_LIMIT = 10

__all__ = [
    "AXIS_ORDER",
    "DEFAULT_SELECTION_METRIC",
    "EXPERIMENT_CSV_DIR",
    "EXPERIMENT_STATUSES",
    "Experiment",
    "ExperimentDefinition",
    "ExperimentError",
    "ExperimentFrozen",
    "ExperimentNotFound",
    "ExperimentPlan",
    "ExperimentResult",
    "ExperimentRun",
    "LOWER_IS_BETTER",
    "ParameterAxis",
    "SELECTION_METRICS",
    "VARIANT_STATUSES",
    "VariantPlan",
    "cancel_experiment",
    "count_experiments_for_strategy",
    "count_experiments_for_version",
    "create_experiment",
    "delete_experiment",
    "expand_parameter_space",
    "experiment_results",
    "export_results_csv",
    "results_csv_path",
    "get_experiment",
    "list_experiment_runs",
    "list_experiments",
    "plan_experiment",
    "preflight_experiment",
    "run_experiment",
    "update_experiment",
]


# -- errors -------------------------------------------------------------------
class ExperimentError(ValueError):
    """The request is invalid; nothing was written."""


class ExperimentNotFound(ExperimentError, LookupError):
    """No experiment (or base version) with that id."""


class ExperimentFrozen(ExperimentError):
    """The definition can no longer change (preflighted or running)."""


# -- data classes -------------------------------------------------------------
@dataclass(frozen=True)
class ParameterAxis:
    """One discrete axis of the parameter space."""

    name: str
    values: tuple[Any, ...]

    def __post_init__(self) -> None:
        name = str(self.name or "").strip()
        if name not in AXIS_ORDER:
            raise ExperimentError(f"不支援的參數軸: {name or '(空白)'}")
        values = tuple(self.values)
        if not values:
            raise ExperimentError(f"參數軸 {name} 至少需要一個值")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "values", values)


@dataclass(frozen=True)
class ExperimentDefinition:
    """What to create; validated by :func:`create_experiment`."""

    name: str
    objective: str
    base_version_id: str
    evaluation_start: date
    evaluation_end: date
    parameter_space: tuple[ParameterAxis, ...]
    benchmark: str | None = None
    selection_metric: str = DEFAULT_SELECTION_METRIC
    max_runs: int = DEFAULT_MAX_RUNS
    policy: str = "continue_on_error"


@dataclass(frozen=True)
class VariantPlan:
    variant_no: int
    params: Mapping[str, Any]
    spec: StrategySpec
    spec_json: str


@dataclass(frozen=True)
class ExperimentPlan:
    variants: tuple[VariantPlan, ...]
    total: int
    warnings: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass(frozen=True)
class Experiment:
    experiment_id: str
    name: str
    objective: str
    base_strategy_id: str
    base_version_id: str
    evaluation_start: date
    evaluation_end: date
    benchmark: str | None
    selection_metric: str
    status: str
    max_runs: int
    policy: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    total_variants: int = 0
    completed_variants: int = 0
    failed_variants: int = 0
    parameter_space: tuple[ParameterAxis, ...] = ()
    preflight: dict[str, Any] = field(default_factory=dict)

    @property
    def frozen(self) -> bool:
        return self.status != "draft"


@dataclass(frozen=True)
class ExperimentRun:
    experiment_id: str
    variant_no: int
    params: Mapping[str, Any]
    spec: StrategySpec
    status: str
    run_id: str | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None = None


@dataclass(frozen=True)
class ExperimentResult:
    variant_no: int
    params: Mapping[str, Any]
    status: str
    run_id: str | None
    metrics: Mapping[str, float | None] | None
    quality_grade: str | None
    anomaly_count: int
    error: str | None


# -- helpers ------------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


@contextmanager
def _repository(path: str | Path | None,
                read_only: bool = False) -> Iterator[Repository]:
    target = Path(path) if path is not None else DEFAULT_DATABASE
    repository = Repository(target, read_only=read_only, allow_production=True)
    try:
        yield repository
    finally:
        repository.close()


def _normalise_name(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ExperimentError("實驗名稱不可為空")
    if len(text) > NAME_LIMIT:
        raise ExperimentError(f"實驗名稱最多 {NAME_LIMIT} 字")
    if any(ch in text for ch in "\r\n"):
        raise ExperimentError("實驗名稱不可含換行")
    return text


def _normalise_objective(value: str | None) -> str:
    text = str(value or "").strip()
    if len(text) > OBJECTIVE_LIMIT:
        raise ExperimentError(f"研究目的最多 {OBJECTIVE_LIMIT} 字")
    return text


def _normalise_policy(value: str) -> str:
    text = str(value or "").strip()
    if text not in POLICIES:
        raise ExperimentError(f"policy 必須是 {POLICIES} 之一")
    return text


def _normalise_metric(value: str) -> str:
    text = str(value or DEFAULT_SELECTION_METRIC).strip()
    if text not in SELECTION_METRICS:
        raise ExperimentError(f"selection_metric 必須是 {SELECTION_METRICS} 之一")
    return text


def _validate_window(start: Any, end: Any) -> tuple[date, date]:
    if not isinstance(start, date) or not isinstance(end, date):
        raise ExperimentError("評估期間必須是日期")
    if end < start:
        raise ExperimentError("評估結束日期不可早於開始日期")
    return start, end


def _validate_max_runs(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ExperimentError("max_runs 必須是整數") from exc
    if not 1 <= number <= MAX_RUNS_LIMIT:
        raise ExperimentError(f"max_runs 必須介於 1 與 {MAX_RUNS_LIMIT}")
    return number


def _axis_values(axis: ParameterAxis) -> tuple[Any, ...]:
    """Type-check one axis' values against its name."""
    if axis.name == AXIS_MOMENTUM_WINDOW:
        values = []
        for value in axis.values:
            try:
                window = int(value)
            except (TypeError, ValueError) as exc:
                raise ExperimentError("momentum_window 必須是整數") from exc
            if window < MIN_MOMENTUM_WINDOW:
                raise ExperimentError(
                    f"momentum_window 必須 ≥ {MIN_MOMENTUM_WINDOW}")
            values.append(window)
        return tuple(values)
    if axis.name == AXIS_REBALANCE_FREQUENCY:
        values = []
        for value in axis.values:
            text = str(value or "").strip().lower()
            if text not in FREQUENCIES:
                raise ExperimentError(f"不支援的再平衡頻率: {text}")
            values.append(text)
        return tuple(values)
    if axis.name == AXIS_REBALANCE_ANCHOR:
        values = []
        for value in axis.values:
            try:
                anchor = int(value)
            except (TypeError, ValueError) as exc:
                raise ExperimentError("rebalance_anchor 必須是整數") from exc
            if not 0 <= anchor <= 31:
                raise ExperimentError("rebalance_anchor 必須介於 0 與 31")
            values.append(anchor)
        return tuple(values)
    if axis.name == AXIS_DRIFT_THRESHOLD:
        values = []
        for value in axis.values:
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ExperimentError("drift_threshold 必須是數字") from exc
            if not 0.0 <= number <= 1.0:
                raise ExperimentError("drift_threshold 必須介於 0 與 1")
            values.append(number)
        return tuple(values)
    return tuple(axis.values)


def _validate_weights(spec: StrategySpec, payload: Any) -> dict[str, float]:
    if not isinstance(payload, Mapping):
        raise ExperimentError("target_weights 必須是 ticker → 權重 的映射")
    universe = {str(item.ticker) for item in spec.universe}
    weights: dict[str, float] = {}
    for key, value in payload.items():
        ticker = str(key).strip()
        if ticker not in universe:
            raise ExperimentError(f"target_weights 含未持有的標的: {ticker}")
        try:
            weight = float(value)
        except (TypeError, ValueError) as exc:
            raise ExperimentError(f"target_weights[{ticker}] 不是數字") from exc
        if weight < 0:
            raise ExperimentError("target_weights 不可為負")
        weights[ticker] = weight
    missing = sorted(universe - set(weights))
    if missing:
        raise ExperimentError(f"target_weights 缺少標的: {', '.join(missing)}")
    total = sum(weights.values())
    if abs(total - 1.0) > WEIGHT_TOLERANCE:
        raise ExperimentError(
            f"target_weights 總和必須為 1（目前 {total:.6f}）")
    return weights


def _normalise_space(space: Sequence[ParameterAxis]) -> tuple[ParameterAxis, ...]:
    """Check axis order/duplicates and return them in canonical order."""
    seen: set[str] = set()
    cleaned: list[ParameterAxis] = []
    for axis in space:
        if not isinstance(axis, ParameterAxis):
            raise ExperimentError("parameter_space 必須是 ParameterAxis 序列")
        if axis.name in seen:
            raise ExperimentError(f"參數軸重複: {axis.name}")
        seen.add(axis.name)
        cleaned.append(ParameterAxis(axis.name, _axis_values(axis)))
    return tuple(sorted(cleaned, key=lambda item: AXIS_ORDER.index(item.name)))


def _space_payload(space: Sequence[ParameterAxis]) -> list[dict[str, Any]]:
    return [{"name": axis.name,
             "values": [_jsonable(value) for value in axis.values]}
            for axis in space]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): float(item) for key, item in value.items()}
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def _axis_from_payload(payload: Any) -> tuple[ParameterAxis, ...]:
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise ExperimentError("parameter_space_json 格式錯誤")
    axes: list[ParameterAxis] = []
    for item in payload:
        if not isinstance(item, Mapping):
            raise ExperimentError("parameter_space_json 格式錯誤")
        values = item.get("values")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise ExperimentError("parameter_space_json 格式錯誤")
        axes.append(ParameterAxis(str(item.get("name") or ""), tuple(values)))
    return _normalise_space(axes)


def _experiment(row: Mapping[str, Any]) -> Experiment:
    return Experiment(
        experiment_id=str(row["experiment_id"]),
        name=str(row["name"]),
        objective=str(row.get("objective") or ""),
        base_strategy_id=str(row["base_strategy_id"]),
        base_version_id=str(row["base_version_id"]),
        evaluation_start=row["evaluation_start"],
        evaluation_end=row["evaluation_end"],
        benchmark=row.get("benchmark"),
        selection_metric=str(row["selection_metric"]),
        status=str(row["status"]),
        max_runs=int(row["max_runs"]),
        policy=str(row["policy"]),
        created_at=row["created_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        total_variants=int(row.get("total_variants") or 0),
        completed_variants=int(row.get("completed_variants") or 0),
        failed_variants=int(row.get("failed_variants") or 0),
        parameter_space=_axis_from_payload(
            json.loads(row.get("parameter_space_json") or "[]")),
        preflight=_preflight_payload(row.get("preflight_json")),
    )


def _preflight_payload(raw: Any) -> dict[str, Any]:
    """Decode ``preflight_json`` defensively (a corrupt blob is not fatal)."""
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _spec_of(row: Mapping[str, Any]) -> StrategySpec:
    try:
        payload = json.loads(row["spec_json"])
    except (TypeError, ValueError) as exc:
        raise ExperimentError(f"variant {row.get('variant_no')} spec 損毀") from exc
    return backtesting_service.spec_from_json(payload)


def _run_row(row: Mapping[str, Any]) -> ExperimentRun:
    return ExperimentRun(
        experiment_id=str(row["experiment_id"]),
        variant_no=int(row["variant_no"]),
        params=json.loads(row.get("params_json") or "{}"),
        spec=_spec_of(row),
        status=str(row["status"]),
        run_id=row.get("run_id"),
        error=row.get("error"),
        created_at=row["created_at"],
        finished_at=row.get("finished_at"),
    )


def _base_spec(repository: Repository, version_id: str) -> StrategySpec:
    row = repository.load_strategy_version(str(version_id))
    if row is None:
        raise ExperimentNotFound(f"找不到策略版本: {version_id}")
    return _spec_of(row)


def _rebase(spec: StrategySpec, definition_like: Mapping[str, Any],
            params: Mapping[str, Any]) -> StrategySpec:
    """Apply the evaluation window and one combination to the base spec."""
    start = definition_like["evaluation_start"]
    end = definition_like["evaluation_end"]
    benchmark = definition_like.get("benchmark")
    benchmark = (backtesting_service.normalise_benchmark(benchmark)
                 if benchmark else None)
    frequency = params.get(AXIS_REBALANCE_FREQUENCY)
    anchor = params.get(AXIS_REBALANCE_ANCHOR)
    rebalance = spec.rebalance
    if frequency is not None or anchor is not None:
        target_frequency = (frequency or str(rebalance.frequency))
        target_anchor = anchor
        if target_anchor is None:
            target_anchor = rebalance.anchor
        if target_frequency == "daily":
            target_anchor = None
        elif target_frequency == "weekly":
            if target_anchor is None or not 0 <= int(target_anchor) <= 4:
                target_anchor = 0
        else:
            if target_anchor is None or not 1 <= int(target_anchor) <= 31:
                target_anchor = 1
        rebalance = RebalanceRule(frequency=target_frequency,
                                  anchor=target_anchor)
    update: dict[str, Any] = {
        "start": start,
        "end": end,
        "rebalance": rebalance,
    }
    if benchmark is not None:
        update["benchmark"] = benchmark
    if AXIS_MOMENTUM_WINDOW in params:
        update["momentum_window"] = params[AXIS_MOMENTUM_WINDOW]
    if AXIS_DRIFT_THRESHOLD in params:
        update["drift_threshold"] = params[AXIS_DRIFT_THRESHOLD]
    if AXIS_TARGET_WEIGHTS in params:
        update["target_weights"] = _validate_weights(spec,
                                                     params[AXIS_TARGET_WEIGHTS])
    return replace(spec, **update)


def _definition_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "evaluation_start": row["evaluation_start"],
        "evaluation_end": row["evaluation_end"],
        "benchmark": row.get("benchmark"),
    }


def _build_plan(row: Mapping[str, Any],
                base: StrategySpec) -> ExperimentPlan:
    """Expand the stored definition into variants (pure; no writes)."""
    space = _axis_from_payload(json.loads(row["parameter_space_json"] or "[]"))
    max_runs = int(row["max_runs"])
    errors: list[str] = []
    warnings: list[str] = []
    if space:
        total = 1
        for axis in space:
            total *= len(axis.values)
    else:
        total = 1
    if total > max_runs:
        errors.append(
            f"參數組合共 {total} 組，超過 max_runs={max_runs}，未執行")
        return ExperimentPlan((), total, (), tuple(errors))

    for axis in space:
        if axis.name == AXIS_MOMENTUM_WINDOW and base.weighting != Weighting.MOMENTUM:
            errors.append("momentum_window 只能用於 momentum 權重策略")
        if axis.name == AXIS_TARGET_WEIGHTS and base.weighting != Weighting.FIXED:
            errors.append("target_weights 只能用於 fixed 權重策略")

    variants: list[VariantPlan] = []
    seen: dict[str, int] = {}
    duplicates = 0
    for index, combination in enumerate(
            itertools.product(*(axis.values for axis in space)), start=1):
        params = {axis.name: value
                  for axis, value in zip(space, combination)}
        try:
            spec = _rebase(base, _definition_from_row(row), params)
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            errors.append(f"第 {index} 組參數無效：{exc}")
            continue
        payload = backtesting_service.spec_to_json(spec)
        key = _canonical(payload)
        if key in seen:
            duplicates += 1
            continue
        seen[key] = index
        variants.append(VariantPlan(
            variant_no=len(variants) + 1,
            params={name: _jsonable(value) for name, value in params.items()},
            spec=spec,
            spec_json=_canonical(payload),
        ))
    if duplicates:
        warnings.append(f"{duplicates} 組參數產生相同 spec，已去重")
    if not variants and not errors:
        errors.append("參數空間展開後沒有任何組合")
    return ExperimentPlan(tuple(variants), len(variants), tuple(warnings),
                          tuple(errors))


# -- creation / editing -------------------------------------------------------
def expand_parameter_space(base_spec: StrategySpec,
                           space: Sequence[ParameterAxis], *,
                           start: date, end: date,
                           benchmark: str | None = None
                           ) -> tuple[VariantPlan, ...]:
    """Expand ``space`` over ``base_spec`` for one evaluation window (pure).

    G4's walk-forward needs the same expansion as G3 but per training window, so
    the product/dedupe logic is reused rather than duplicated.  Unike a stored
    experiment there is no ``max_runs`` here: the caller owns the size limit.
    """
    if not isinstance(base_spec, StrategySpec):
        raise ExperimentError("base_spec 必須是 StrategySpec")
    axes = _normalise_space(space)
    context = {"evaluation_start": start, "evaluation_end": end,
               "benchmark": benchmark}
    variants: list[VariantPlan] = []
    seen: set[str] = set()
    for combination in itertools.product(*(axis.values for axis in axes)):
        params = {axis.name: value for axis, value in zip(axes, combination)}
        spec = _rebase(base_spec, context, params)
        payload = backtesting_service.spec_to_json(spec)
        key = _canonical(payload)
        if key in seen:
            continue
        seen.add(key)
        variants.append(VariantPlan(
            variant_no=len(variants) + 1,
            params={name: _jsonable(value) for name, value in params.items()},
            spec=spec,
            spec_json=_canonical(payload),
        ))
    if not variants:
        raise ExperimentError("參數空間展開後沒有任何組合")
    return tuple(variants)


def create_experiment(definition: ExperimentDefinition, *,
                      repository_path: str | Path | None = None) -> Experiment:
    """Validate and store a draft experiment (no variants yet)."""
    if not isinstance(definition, ExperimentDefinition):
        raise ExperimentError("需要 ExperimentDefinition")
    name = _normalise_name(definition.name)
    objective = _normalise_objective(definition.objective)
    policy = _normalise_policy(definition.policy)
    metric = _normalise_metric(definition.selection_metric)
    max_runs = _validate_max_runs(definition.max_runs)
    start, end = _validate_window(definition.evaluation_start,
                                  definition.evaluation_end)
    space = _normalise_space(tuple(definition.parameter_space))
    version_id = str(definition.base_version_id or "").strip()
    if not version_id:
        raise ExperimentError("必須指定 base_version_id")
    benchmark = (backtesting_service.normalise_benchmark(definition.benchmark)
                 if definition.benchmark else None)
    with _repository(repository_path) as repository:
        version = repository.load_strategy_version(version_id)
        if version is None:
            raise ExperimentNotFound(f"找不到策略版本: {version_id}")
        base_spec = _spec_of(version)
        experiment_id = uuid.uuid4().hex
        created_at = _now()
        repository.create_experiment(
            experiment_id=experiment_id,
            name=name,
            objective=objective,
            base_strategy_id=str(version["strategy_id"]),
            base_version_id=version_id,
            base_spec_json=_canonical(backtesting_service.spec_to_json(base_spec)),
            parameter_space_json=_canonical(_space_payload(space)),
            evaluation_start=start.isoformat(),
            evaluation_end=end.isoformat(),
            benchmark=benchmark,
            selection_metric=metric,
            max_runs=max_runs,
            policy=policy,
            status="draft",
            created_at=created_at.isoformat(),
        )
        row = repository.load_experiment(experiment_id)
    if row is None:  # pragma: no cover - write succeeded
        raise ExperimentError("建立實驗後無法讀回")
    return _experiment(row)


def update_experiment(experiment_id: str, *, name: str | None = None,
                      objective: str | None = None,
                      parameter_space: tuple[ParameterAxis, ...] | None = None,
                      evaluation_start: date | None = None,
                      evaluation_end: date | None = None,
                      benchmark: str | None = None,
                      selection_metric: str | None = None,
                      max_runs: int | None = None,
                      policy: str | None = None,
                      repository_path: str | Path | None = None) -> Experiment:
    """Edit a draft; refuse once preflighted."""
    with _repository(repository_path) as repository:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        if row["status"] != "draft":
            raise ExperimentFrozen(
                f"實驗 {experiment_id} 已是 {row['status']}，定義不可修改")
        if repository.list_experiment_runs(str(experiment_id)):
            raise ExperimentFrozen("實驗已有組合紀錄，定義不可修改")
        start, end = _validate_window(
            evaluation_start or row["evaluation_start"],
            evaluation_end or row["evaluation_end"])
        new_name = _normalise_name(name if name is not None else row["name"])
        new_objective = _normalise_objective(
            objective if objective is not None else row["objective"])
        new_metric = _normalise_metric(
            selection_metric if selection_metric is not None
            else row["selection_metric"])
        new_max = _validate_max_runs(
            max_runs if max_runs is not None else row["max_runs"])
        new_policy = _normalise_policy(
            policy if policy is not None else row["policy"])
        if benchmark is None:
            new_benchmark = row.get("benchmark")
        elif not benchmark.strip():
            new_benchmark = None  # an explicit empty string clears the benchmark
        else:
            new_benchmark = backtesting_service.normalise_benchmark(benchmark)
        if parameter_space is not None:
            space = _normalise_space(tuple(parameter_space))
        else:
            space = _axis_from_payload(
                json.loads(row["parameter_space_json"] or "[]"))
        repository.update_experiment_definition(
            str(experiment_id),
            name=new_name,
            objective=new_objective,
            parameter_space_json=_canonical(_space_payload(space)),
            evaluation_start=start.isoformat(),
            evaluation_end=end.isoformat(),
            benchmark=new_benchmark,
            selection_metric=new_metric,
            max_runs=new_max,
            policy=new_policy,
        )
        updated = repository.load_experiment(str(experiment_id))
    if updated is None:  # pragma: no cover
        raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
    return _experiment(updated)


# -- planning / preflight -----------------------------------------------------
def plan_experiment(experiment_id: str, *,
                    repository_path: str | Path | None = None) -> ExperimentPlan:
    """Expand the definition into variants; never writes."""
    with _repository(repository_path) as repository:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        base = _base_spec(repository, str(row["base_version_id"]))
        return _build_plan(row, base)


def _check_variant(variant: VariantPlan, *, benchmark: str | None,
                   repository_path: Path,
                   repository: Repository) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    spec = variant.spec
    prefix = f"第 {variant.variant_no} 組"
    try:
        coverage = backtesting_service.inspect_data_coverage(
            spec, repository_path=repository_path)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{prefix}：資料覆蓋檢查失敗（{exc}）")
        coverage = None
    if coverage is not None:
        if coverage.tradable_start is None:
            errors.append(
                f"{prefix}：此期間沒有同時具備價格與匯率的交易日")
        elif not coverage.complete:
            warnings.append(f"{prefix}：部分標的缺資料")
    if benchmark:
        first, last = repository.price_date_range(benchmark)
        if first is None or last is None:
            warnings.append(
                f"{prefix}：基準 {benchmark} 沒有價格資料（回測會標記 "
                "benchmark-unavailable）")
    if spec.weighting == Weighting.MOMENTUM:
        try:
            preflight = backtesting_service.preflight_momentum(
                spec, repository_path=repository_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{prefix}：動能預檢失敗（{exc}）")
        else:
            if not preflight.strategy_ready:
                errors.append(f"{prefix}：動能歷史不足，回測會中止")
    anchor = strategy_anchor(spec)
    for instrument in spec.universe:
        try:
            plan = plan_warmup(spec, instrument, anchor=anchor)
        except Exception:  # noqa: BLE001 - warm-up is informational here
            continue
        if plan.coverage.status == CALENDAR_FALLBACK:
            warnings.append(
                f"{prefix}：{instrument.ticker} 的日曆未收錄（僅按週末判斷）")
            break
    return errors, warnings


def preflight_experiment(experiment_id: str, *,
                         repository_path: str | Path | None = None) -> Experiment:
    """Expand, check every variant, persist the plan and freeze the definition."""
    with _repository(repository_path) as repository:
        target = (Path(repository_path) if repository_path is not None
                  else DEFAULT_DATABASE)
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        if row["status"] not in ("draft", "failed"):
            raise ExperimentFrozen(
                f"實驗 {experiment_id} 已是 {row['status']}，不可重新預檢")
        base = _base_spec(repository, str(row["base_version_id"]))
        plan = _build_plan(row, base)
        errors = list(plan.errors)
        warnings = list(plan.warnings)
        benchmark = row.get("benchmark")
        if plan.ok:
            for variant in plan.variants:
                item_errors, item_warnings = _check_variant(
                    variant, benchmark=benchmark,
                    repository_path=target, repository=repository)
                for message in item_errors:
                    errors.append(f"variant {variant.variant_no}: {message}")
                for message in item_warnings:
                    warnings.append(f"variant {variant.variant_no}: {message}")
        created_at = _now().isoformat()
        repository.replace_experiment_plan(
            str(experiment_id),
            [{"variant_no": variant.variant_no,
              "params_json": _canonical(variant.params),
              "spec_json": variant.spec_json,
              "status": "pending",
              "created_at": created_at}
             for variant in plan.variants],
        )
        payload = {
            "total": plan.total,
            "errors": errors,
            "warnings": warnings,
        }
        repository.update_experiment_status(
            str(experiment_id),
            status="failed" if errors else "ready",
            preflight_json=_canonical(payload),
        )
        updated = repository.load_experiment(str(experiment_id))
    if updated is None:  # pragma: no cover
        raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
    return _experiment(updated)


# -- execution ----------------------------------------------------------------
def run_experiment(experiment_id: str, *,
                   repository_path: str | Path | None = None,
                   cancel: Any = None,
                   progress: Callable[[int, int], None] | None = None,
                   force: bool = False) -> Experiment:
    """Run every pending variant in order through ``run_strategy``."""
    with _repository(repository_path) as repository:
        target = (Path(repository_path) if repository_path is not None
                  else DEFAULT_DATABASE)
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        if row["status"] != "ready":
            raise ExperimentFrozen(
                f"實驗 {experiment_id} 狀態是 {row['status']}，只有 ready 可執行")
        runs = repository.list_experiment_runs(str(experiment_id))
        total = len(runs)
        if total == 0:
            raise ExperimentError("實驗沒有任何組合可執行")
        started = _now()
        repository.update_experiment_status(
            str(experiment_id), status="running",
            started_at=started.isoformat())
        policy = str(row["policy"])
        failures = 0
        warnings = 0
        cancelled = False
        completed = 0
        for index, item in enumerate(runs, start=1):
            if cancel is not None and getattr(cancel, "is_set", lambda: False)():
                cancelled = True
                break
            if item["status"] not in ("pending",):
                continue
            variant_no = int(item["variant_no"])
            spec = _spec_of(item)
            repository.update_experiment_run(
                str(experiment_id), variant_no, status="running",
                started_at=_now().isoformat())
            try:
                result = backtesting_service.run_strategy(
                    spec,
                    repository_path=target,
                    force=force,
                    strategy_version_id=None,
                )
            except Exception as exc:  # noqa: BLE001 - recorded, never raised
                failures += 1
                repository.update_experiment_run(
                    str(experiment_id), variant_no, status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                    finished_at=_now().isoformat())
                if policy == "stop_on_error":
                    for rest in runs[index:]:
                        if rest["status"] == "pending":
                            repository.update_experiment_run(
                                str(experiment_id),
                                int(rest["variant_no"]), status="skipped",
                                error="先前組合失敗，已跳過",
                                finished_at=_now().isoformat())
                    break
            else:
                status = "completed" if result.created else "reused"
                completed += 1
                if result.run.anomalies:
                    warnings += 1
                repository.update_experiment_run(
                    str(experiment_id), variant_no, status=status,
                    run_id=result.run.run_id,
                    finished_at=_now().isoformat())
            if progress is not None:
                try:
                    progress(index, total)
                except Exception:  # noqa: BLE001 - progress is cosmetic
                    pass
        if cancelled:
            for rest in runs:
                if rest["status"] == "pending":
                    repository.update_experiment_run(
                        str(experiment_id), int(rest["variant_no"]),
                        status="cancelled", error="使用者取消",
                        finished_at=_now().isoformat())
            final = "cancelled"
        elif completed == 0 and failures:
            final = "failed"
        elif failures or warnings or cancelled:
            final = "completed_with_warnings"
        else:
            final = "completed"
        repository.update_experiment_status(
            str(experiment_id), status=final,
            finished_at=_now().isoformat())
        updated = repository.load_experiment(str(experiment_id))
    if updated is None:  # pragma: no cover
        raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
    return _experiment(updated)


def cancel_experiment(experiment_id: str, *,
                      repository_path: str | Path | None = None) -> Experiment:
    """Mark pending variants cancelled and the experiment cancelled.

    Only a ``ready`` or ``running`` experiment can be cancelled; anything else
    (draft, completed, failed, cancelled) is refused with ``ExperimentFrozen`` so
    a finished batch cannot be relabelled.
    """
    with _repository(repository_path) as repository:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        status = str(row.get("status") or "")
        if status not in ("ready", "running"):
            raise ExperimentFrozen(
                f"只有可執行或執行中的實驗可以取消（目前 {status}）")
        for item in repository.list_experiment_runs(str(experiment_id)):
            if item["status"] == "pending":
                repository.update_experiment_run(
                    str(experiment_id), int(item["variant_no"]),
                    status="cancelled", error="使用者取消",
                    finished_at=_now().isoformat())
        repository.update_experiment_status(
            str(experiment_id), status="cancelled",
            finished_at=_now().isoformat())
        updated = repository.load_experiment(str(experiment_id))
    if updated is None:  # pragma: no cover
        raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
    return _experiment(updated)


# -- queries ------------------------------------------------------------------
def get_experiment(experiment_id: str, *,
                   repository_path: str | Path | None = None,
                   read_only: bool = False) -> Experiment:
    with _repository(repository_path, read_only) as repository:
        row = repository.load_experiment(str(experiment_id))
    if row is None:
        raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
    return _experiment(row)


def list_experiments(*, repository_path: str | Path | None = None,
                     limit: int = 50,
                     read_only: bool = False) -> list[Experiment]:
    with _repository(repository_path, read_only) as repository:
        rows = repository.list_experiments(limit)
    return [_experiment(row) for row in rows]


def list_experiment_runs(experiment_id: str, *,
                         repository_path: str | Path | None = None,
                         read_only: bool = False
                         ) -> list[ExperimentRun]:
    with _repository(repository_path, read_only) as repository:
        rows = repository.list_experiment_runs(str(experiment_id))
    return [_run_row(row) for row in rows]


def experiment_results(experiment_id: str, *,
                       repository_path: str | Path | None = None,
                       sort_by: str | None = None,
                       descending: bool = True,
                       read_only: bool = False) -> list[ExperimentResult]:
    """Metrics straight from the stored runs; nothing is recomputed."""
    with _repository(repository_path, read_only) as repository:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        metric = _normalise_metric(sort_by or row["selection_metric"])
        results: list[ExperimentResult] = []
        for item in repository.list_experiment_runs(str(experiment_id)):
            metrics: Mapping[str, Any] | None = None
            quality_grade = None
            anomaly_count = 0
            run_id = item.get("run_id")
            if run_id:
                run = repository.load_backtest_run(str(run_id))
                if run is not None:
                    metrics = dict(run.metrics.as_dict())
                    quality_grade = (run.quality.grade
                                     if run.quality is not None else None)
                    anomaly_count = len(run.anomalies)
            results.append(ExperimentResult(
                variant_no=int(item["variant_no"]),
                params=json.loads(item.get("params_json") or "{}"),
                status=str(item["status"]),
                run_id=run_id,
                metrics=metrics,
                quality_grade=quality_grade,
                anomaly_count=anomaly_count,
                error=item.get("error"),
            ))
    return _rank_results(results, metric, descending)


def results_csv_path(experiment_id: str, *,
                     target_dir: str | Path | None = None) -> Path:
    """The CSV path for one experiment (no I/O)."""
    identifier = str(experiment_id or "").strip()
    if not identifier:
        raise ValueError("experiment_id 不可為空")
    directory = Path(target_dir) if target_dir is not None else EXPERIMENT_CSV_DIR
    return directory / f"{identifier}{CSV_SUFFIX}"


def export_results_csv(
    experiment_id: str, *,
    repository_path: str | Path | None = None,
    target_dir: str | Path | None = None,
    overwrite: bool = False,
) -> Path:
    """Write the variant-level CSV from the stored runs (read-only)."""
    target = results_csv_path(experiment_id, target_dir=target_dir)
    # Load first: an unknown experiment must report "run not found" even when
    # a stale CSV already sits at the target path.
    results = experiment_results(
        experiment_id, repository_path=repository_path, read_only=True)
    if target.exists() and not overwrite:
        raise FileExistsError(
            f"CSV 已存在：{target}；如需覆寫請傳 overwrite=True")
    return write_csv(target, results_to_csv(results))


def _rank_results(results: list[ExperimentResult], metric: str,
                  descending: bool) -> list[ExperimentResult]:
    """Rank results by ``metric``, best first; missing values always last.

    ``max_drawdown`` is stored as a negative ratio, so "closer to zero" is simply
    "larger"; only genuinely cost-like metrics are marked lower-is-better.
    """
    higher_better = metric not in LOWER_IS_BETTER

    def key(result: ExperimentResult) -> tuple[int, float]:
        value = None if result.metrics is None else result.metrics.get(metric)
        if value is None:
            return (1, 0.0)
        try:
            number = float(value)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return (1, 0.0)
        return (0, -number if higher_better else number)

    ordered = sorted(results, key=key)
    if not descending:
        best_first = [item for item in ordered if key(item)[0] == 0]
        missing = [item for item in ordered if key(item)[0] != 0]
        ordered = list(reversed(best_first)) + missing
    return ordered


def delete_experiment(experiment_id: str, *,
                      repository_path: str | Path | None = None) -> None:
    """Delete a draft (or a variant-less failed) experiment; others are refused."""
    with _repository(repository_path) as repository:
        row = repository.load_experiment(str(experiment_id))
        if row is None:
            raise ExperimentNotFound(f"找不到實驗: {experiment_id}")
        if not repository.delete_draft_experiment(str(experiment_id)):
            raise ExperimentFrozen(
                "只有尚未預檢的 draft 或沒有任何組合的 failed 實驗可以刪除")


def count_experiments_for_strategy(strategy_id: str, *,
                                   repository_path: str | Path | None = None
                                   ) -> int:
    with _repository(repository_path) as repository:
        return repository.count_experiments_for_strategy(str(strategy_id))


def count_experiments_for_version(version_id: str, *,
                                  repository_path: str | Path | None = None
                                  ) -> int:
    with _repository(repository_path) as repository:
        return repository.count_experiments_for_version(str(version_id))
