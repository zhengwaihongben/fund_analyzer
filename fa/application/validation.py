# -*- coding: utf-8 -*-
"""G4: walk-forward validation studies.

A *study* is a frozen strategy version plus a parameter space and a
walk-forward configuration.  Preflight writes the fold plan; running it walks
the folds sequentially, trains every parameter combination **only** on the
training window, selects one by the training metrics, and then evaluates that
selection once on the untouched test window.

Everything here is orchestration: the engine, the metrics and the fingerprints
stay where they are, and every variant goes through
:func:`fa.application.backtesting.run_strategy`.
"""
from __future__ import annotations

import json
import math
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from fa.application import backtesting as backtesting_service
from fa.application import experiments as experiment_service
from fa.application import strategies as strategy_service
from fa.application.experiments import (
    AXIS_ORDER, ExperimentError, ParameterAxis, VariantPlan,
)
from fa.backtesting.models import BacktestRun, StrategySpec
from fa.backtesting.runner import strategy_grid
from fa.backtesting.warmup import plan_warmup
from fa.data.database.connection import connect
from fa.data.database.repository import Repository

__all__ = [
    "DEFAULT_SELECTION_METRIC",
    "SIGNIFICANCE_SEED",
    "STUDY_STATUSES",
    "FoldPlan",
    "FoldResult",
    "SensitivityReport",
    "SignificanceResult",
    "TrialResult",
    "ValidationError",
    "ValidationFrozen",
    "ValidationNotFound",
    "ValidationStudy",
    "ValidationSummary",
    "WalkForwardConfig",
    "cancel_validation_study",
    "create_validation_study",
    "fold_results",
    "get_validation_study",
    "list_validation_studies",
    "plan_validation_study",
    "preflight_validation_study",
    "run_validation_study",
    "sensitivity_report",
    "significance_report",
    "trial_results",
    "update_validation_study",
    "validation_summary",
]

DEFAULT_DATABASE = backtesting_service.DEFAULT_DATABASE
STUDY_STATUSES = ("draft", "ready", "running", "completed",
                  "completed_with_warnings", "failed", "cancelled")
FOLD_STATUSES = ("pending", "running", "completed", "failed", "cancelled")
TRIAL_STATUSES = ("completed", "reused", "failed")
DEFAULT_SELECTION_METRIC = "sharpe"
# -- statistical parameters ---------------------------------------------------
# 下列常數固定 walk-forward 與顯著性檢定的統計語義；改動會讓既有 study 的
# 結果失去可比性。
#   126 / 21：約半年的訓練窗與約一個月的測試窗（以每年 252 個交易日估算）。
#   60 / 10 ：可接受的最小訓練／測試長度；樣本更短的 fold 不成立。
#   10_000  ：bootstrap 與置換檢定的重抽樣次數，決定 CI 與 p 值的解析度。
#   20260101：亂數種子，讓同一份資料重跑得到相同的 CI 與 p 值。
#   0.05    ：Benjamini–Hochberg FDR 的容忍水準 q（不是單一檢定的 alpha）。
#   30      ：宣稱顯著結論所需的最少觀測數；不足時只給 CI、不給 p 值。
DEFAULT_TRAIN_SESSIONS = 126
DEFAULT_TEST_SESSIONS = 21
MIN_TRAIN_SESSIONS = 60
MIN_TEST_SESSIONS = 10
BOOTSTRAP_DRAWS = 10_000
PERMUTATION_DRAWS = 10_000
SIGNIFICANCE_SEED = 20260101
DEFAULT_METHOD = "bootstrap+sign-flip"
MIN_OBSERVATIONS = 30
BH_Q = 0.05
MAX_RUNS_LIMIT = 200
NAME_LIMIT = 120

Selector = Callable[[Mapping[str, Any], str], bool]


# -- errors -------------------------------------------------------------------
class ValidationError(ValueError):
    """The request is invalid; nothing was written."""


class ValidationNotFound(ValidationError, LookupError):
    """No study (or base version) with that id."""


class ValidationFrozen(ValidationError):
    """The study has already been planned and cannot be edited."""


# -- configuration ------------------------------------------------------------
def _metric_better(metric: str) -> Selector:
    """Compare two metric values for ``metric``; ``True`` means left wins."""
    if metric == "total_costs_base":
        return lambda left, right: float(left) < float(right)
    # Drawdowns are stored negative: the value closer to zero is the better one,
    # which is also the larger number, so the default ordering applies.
    return lambda left, right: float(left) > float(right)


def _value(metrics: Mapping[str, Any], name: str) -> float | None:
    raw = metrics.get(name)
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


@dataclass(frozen=True)
class WalkForwardConfig:
    """Fold geometry.  ``step_sessions`` defaults to the test length."""

    train_sessions: int = DEFAULT_TRAIN_SESSIONS
    test_sessions: int = DEFAULT_TEST_SESSIONS
    step_sessions: int | None = None
    anchored: bool = False
    selection_metric: str = DEFAULT_SELECTION_METRIC
    min_train_sessions: int = MIN_TRAIN_SESSIONS
    min_test_sessions: int = MIN_TEST_SESSIONS

    def __post_init__(self) -> None:
        for name in ("train_sessions", "test_sessions"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValidationError(f"WalkForwardConfig.{name} 必須是整數")
            if value <= 0:
                raise ValidationError(f"WalkForwardConfig.{name} 必須大於 0")
        step = self.step_sessions
        if step is None:
            object.__setattr__(self, "step_sessions", self.test_sessions)
            step = self.test_sessions
        if not isinstance(step, int) or isinstance(step, bool) or step <= 0:
            raise ValidationError("WalkForwardConfig.step_sessions 必須大於 0")
        if step < self.test_sessions:
            raise ValidationError(
                "WalkForwardConfig.step_sessions 不可小於 test_sessions"
                "（測試區間會重疊）")
        if self.train_sessions < self.min_train_sessions:
            raise ValidationError(
                f"train_sessions 至少需要 {self.min_train_sessions} 個交易日")
        if self.test_sessions < self.min_test_sessions:
            raise ValidationError(
                f"test_sessions 至少需要 {self.min_test_sessions} 個交易日")
        if self.selection_metric not in experiment_service.SELECTION_METRICS:
            raise ValidationError(f"未知的評估指標：{self.selection_metric}")


@dataclass(frozen=True)
class FoldPlan:
    fold_no: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date

    def to_dict(self) -> dict[str, str | int]:
        return {
            "fold_no": self.fold_no,
            "train_start": self.train_start.isoformat(),
            "train_end": self.train_end.isoformat(),
            "test_start": self.test_start.isoformat(),
            "test_end": self.test_end.isoformat(),
        }


@dataclass(frozen=True)
class ValidationStudy:
    study_id: str
    name: str
    base_strategy_id: str
    base_version_id: str
    start: date
    end: date
    benchmark: str | None
    config: WalkForwardConfig
    parameter_space: tuple[ParameterAxis, ...]
    status: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    total_folds: int = 0
    completed_folds: int = 0
    failed_folds: int = 0
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def frozen(self) -> bool:
        return self.status != "draft"

    @property
    def selection_metric(self) -> str:
        return self.config.selection_metric


@dataclass(frozen=True)
class TrialResult:
    fold_no: int
    trial_no: int
    params: dict[str, Any]
    status: str
    run_id: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class FoldResult:
    fold_no: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    status: str
    selected_params: dict[str, Any] = field(default_factory=dict)
    selected_trial_no: int | None = None
    is_run_id: str | None = None
    oos_run_id: str | None = None
    is_metrics: dict[str, Any] = field(default_factory=dict)
    oos_metrics: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)
    significance: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class SignificanceResult:
    fold_no: int
    observations: int
    observed_mean: float | None
    observed_sharpe: float | None
    ci_low: float | None
    ci_high: float | None
    p_value: float | None
    adjusted_p: float | None = None
    method: str = DEFAULT_METHOD
    seed: int = SIGNIFICANCE_SEED
    trials: int = 0
    note: str = ""


@dataclass(frozen=True)
class SensitivityReport:
    experiment_id: str
    metric: str
    variants: int
    metric_min: float | None
    metric_max: float | None
    metric_std: float | None
    top_quartile_fraction: float | None
    neighbour_consistency: float | None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ValidationSummary:
    folds: int
    completed: int
    failed: int
    oos_metric_mean: float | None
    oos_metric_median: float | None
    is_oos_gap_mean: float | None
    positive_oos_fraction: float | None
    significant_folds: int
    trials: int
    coverage_min: float | None
    warnings: tuple[str, ...] = ()


# -- plumbing -----------------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _target(path: str | Path | None) -> Path:
    return Path(path) if path is not None else DEFAULT_DATABASE


@contextmanager
def _repository(path: str | Path | None,
                read_only: bool = False) -> Iterator[Repository]:
    repository = Repository(_target(path), read_only=read_only, allow_production=True)
    try:
        yield repository
    finally:
        repository.close()


def _canonical(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _normalise_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("名稱必須是文字")
    name = value.strip()
    if not name:
        raise ValidationError("名稱不可空白")
    if len(name) > NAME_LIMIT:
        raise ValidationError(f"名稱不可超過 {NAME_LIMIT} 字")
    if any(ord(char) < 32 for char in name):
        raise ValidationError("名稱不可包含控制字元")
    return name


def _normalise_dates(start: Any, end: Any) -> tuple[date, date]:
    if not isinstance(start, date) or not isinstance(end, date):
        raise ValidationError("必須提供 start 與 end 日期")
    if end <= start:
        raise ValidationError("end 必須晚於 start")
    return start, end


def _config_from_payload(payload: Any) -> WalkForwardConfig:
    if not isinstance(payload, Mapping):
        raise ValidationError("config 必須是物件")
    allowed = {"train_sessions", "test_sessions", "step_sessions", "anchored",
               "selection_metric", "min_train_sessions", "min_test_sessions"}
    unknown = set(payload) - allowed
    if unknown:
        raise ValidationError(f"未知的 config 欄位：{sorted(unknown)}")
    return WalkForwardConfig(**dict(payload))


def _space_from_payload(raw: Any) -> tuple[ParameterAxis, ...]:
    try:
        return experiment_service._axis_from_payload(raw)
    except ExperimentError as exc:
        raise ValidationError(str(exc)) from None


def _fold_payload(row: Mapping[str, Any]) -> FoldResult:
    def _json(value: Any) -> Any:
        if not value:
            return {}
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    return FoldResult(
        fold_no=int(row["fold_no"]),
        train_start=row["train_start"],
        train_end=row["train_end"],
        test_start=row["test_start"],
        test_end=row["test_end"],
        status=str(row["status"]),
        selected_params=_json(row.get("selected_params_json")),
        selected_trial_no=(int(row["selected_trial_no"])
                           if row.get("selected_trial_no") is not None
                           else None),
        is_run_id=row.get("is_run_id"),
        oos_run_id=row.get("oos_run_id"),
        is_metrics=_json(row.get("is_metrics_json")),
        oos_metrics=_json(row.get("oos_metrics_json")),
        coverage=_json(row.get("coverage_json")),
        significance=_json(row.get("significance_json")),
        error=row.get("error") or None,
    )


def _trial_payload(row: Mapping[str, Any]) -> TrialResult:
    def _json(value: Any) -> dict[str, Any]:
        try:
            parsed = json.loads(value or "{}")
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    return TrialResult(
        fold_no=int(row["fold_no"]),
        trial_no=int(row["trial_no"]),
        params=_json(row.get("params_json")),
        status=str(row["status"]),
        run_id=row.get("run_id"),
        metrics=_json(row.get("metrics_json")),
        error=row.get("error") or None,
    )


def _study_from_row(row: Mapping[str, Any]) -> ValidationStudy:
    return ValidationStudy(
        study_id=str(row["study_id"]),
        name=str(row["name"]),
        base_strategy_id=str(row["base_strategy_id"]),
        base_version_id=str(row["base_version_id"]),
        start=row["start_date"],
        end=row["end_date"],
        benchmark=row.get("benchmark") or None,
        config=_config_from_payload(json.loads(row["config_json"] or "{}")),
        parameter_space=_space_from_payload(
            json.loads(row["parameter_space_json"] or "[]")),
        status=str(row["status"]),
        created_at=row["created_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        total_folds=int(row.get("total_folds") or 0),
        completed_folds=int(row.get("completed_folds") or 0),
        failed_folds=int(row.get("failed_folds") or 0),
        summary=json.loads(row.get("summary_json") or "{}"),
    )


def _base_spec(repository: Repository, version_id: str) -> StrategySpec:
    row = repository.load_strategy_version(version_id)
    if row is None:
        raise ValidationNotFound(f"找不到策略版本：{version_id}")
    return backtesting_service.spec_from_json(json.loads(row["spec_json"]))


# -- fold planning ------------------------------------------------------------
def _plan_folds(spec: StrategySpec, config: WalkForwardConfig,
                space: Sequence[ParameterAxis]) -> tuple[FoldPlan, ...]:
    """Lay out the walk-forward folds over the grid's trading sessions.

    ``offset`` advances by ``step_sessions`` each round and only drives the
    test window; ``train_first`` / ``train_last`` pick between the two
    geometries::

        rolling (anchored=False):          anchored (anchored=True):
        [==train==][test]                  [====train====][test]
              [==train==][test]            [=====train=====][test]
                    [==train==][test]      [======train======][test]
              ^ offset ->                     ^ train starts at 0, test moves

    ``train_last`` is the exclusive end of the training slice and the start of
    the test slice, so training and test never share a session (there is no
    leakage from the evaluation window into the fit).  The loop stops as soon
    as either slice is shorter than its configured length, which is also why
    the final partial fold is dropped rather than truncated.
    """
    sessions = list(strategy_grid(spec))
    step = config.step_sessions or config.test_sessions
    if len(sessions) < config.train_sessions + config.test_sessions:
        return ()
    plans: list[FoldPlan] = []
    offset = 0
    while True:
        train_first = 0 if config.anchored else offset
        train_last = (config.train_sessions + offset
                      if config.anchored
                      else offset + config.train_sessions)
        train = sessions[train_first:train_last]
        test = sessions[train_last:train_last + config.test_sessions]
        if len(train) < config.train_sessions:
            break
        if len(test) < config.test_sessions:
            break
        plans.append(FoldPlan(
            fold_no=len(plans) + 1,
            train_start=train[0],
            train_end=train[-1],
            test_start=test[0],
            test_end=test[-1],
        ))
        offset += step
    return tuple(plans)


def create_validation_study(definition: Mapping[str, Any], *,
                            repository_path: str | Path | None = None
                            ) -> ValidationStudy:
    if not isinstance(definition, Mapping):
        raise ValidationError("definition 必須是物件")
    name = _normalise_name(definition.get("name"))
    version_id = definition.get("base_version_id")
    if not isinstance(version_id, str) or not version_id.strip():
        raise ValidationError("必須指定 base_version_id")
    start, end = _normalise_dates(definition.get("start"), definition.get("end"))
    payload = definition.get("config")
    if isinstance(payload, WalkForwardConfig):
        config = payload
    else:
        config = _config_from_payload(payload or {})
    raw_space = definition.get("parameter_space") or ()
    if isinstance(raw_space, (list, tuple)) and raw_space and all(
            isinstance(item, ParameterAxis) for item in raw_space):
        space = experiment_service._normalise_space(raw_space)
    else:
        space = _space_from_payload(raw_space)
    benchmark = definition.get("benchmark")
    if benchmark is not None:
        benchmark = backtesting_service.normalise_benchmark(benchmark)
    study_id = uuid.uuid4().hex
    created = _now()
    with _repository(repository_path) as repository:
        version = repository.load_strategy_version(version_id)
        if version is None:
            raise ValidationNotFound(f"找不到策略版本：{version_id}")
        repository.create_validation_study(
            study_id=study_id,
            name=name,
            base_strategy_id=str(version["strategy_id"]),
            base_version_id=version_id,
            base_spec_json=version["spec_json"],
            config_json=_canonical(_config_payload(config)),
            parameter_space_json=_canonical(
                experiment_service._space_payload(space)),
            start_date=start,
            end_date=end,
            benchmark=benchmark,
            selection_metric=config.selection_metric,
            status="draft",
            created_at=created,
        )
        row = repository.load_validation_study(study_id)
    return _study_from_row(row)


def update_validation_study(
        study_id: str, *,
        name: str | None = None,
        parameter_space: Any = None,
        evaluation_start: date | str | None = None,
        evaluation_end: date | str | None = None,
        benchmark: str | None = None,
        selection_metric: str | None = None,
        train_sessions: int | None = None,
        test_sessions: int | None = None,
        step_sessions: int | None = None,
        anchored: bool | None = None,
        repository_path: str | Path | None = None) -> ValidationStudy:
    """Edit a draft study; a preflighted study is frozen."""
    study = get_validation_study(study_id, repository_path=repository_path)
    if study.frozen:
        raise ValidationFrozen(
            f"只有草稿可以修改（目前 {study.status}）")
    config = WalkForwardConfig(
        train_sessions=(study.config.train_sessions if train_sessions is None
                        else int(train_sessions)),
        test_sessions=(study.config.test_sessions if test_sessions is None
                       else int(test_sessions)),
        step_sessions=(study.config.step_sessions if step_sessions is None
                       else int(step_sessions)),
        anchored=study.config.anchored if anchored is None else bool(anchored),
        selection_metric=(selection_metric or study.config.selection_metric),
        min_train_sessions=study.config.min_train_sessions,
        min_test_sessions=study.config.min_test_sessions,
    )
    if parameter_space is None:
        space = study.parameter_space
    elif (isinstance(parameter_space, (list, tuple)) and parameter_space
          and all(isinstance(item, ParameterAxis) for item in parameter_space)):
        space = experiment_service._normalise_space(list(parameter_space))
    else:
        space = _space_from_payload(parameter_space)
    start, end = _normalise_dates(
        study.start if evaluation_start is None else evaluation_start,
        study.end if evaluation_end is None else evaluation_end)
    if benchmark is None:
        chosen_benchmark = study.benchmark
    else:
        chosen_benchmark = backtesting_service.normalise_benchmark(benchmark)
    with _repository(repository_path) as repository:
        changed = repository.update_validation_study_definition(
            study_id,
            name=_normalise_name(name) if name is not None else study.name,
            config_json=_canonical(_config_payload(config)),
            parameter_space_json=_canonical(
                experiment_service._space_payload(space)),
            start_date=start,
            end_date=end,
            benchmark=chosen_benchmark,
            selection_metric=config.selection_metric,
        )
        if not changed:
            raise ValidationFrozen("只有草稿可以修改")
        row = repository.load_validation_study(study_id)
    return _study_from_row(row)


def _config_payload(config: WalkForwardConfig) -> dict[str, Any]:
    return {
        "train_sessions": config.train_sessions,
        "test_sessions": config.test_sessions,
        "step_sessions": config.step_sessions,
        "anchored": config.anchored,
        "selection_metric": config.selection_metric,
        "min_train_sessions": config.min_train_sessions,
        "min_test_sessions": config.min_test_sessions,
    }


def get_validation_study(study_id: str, *,
                         repository_path: str | Path | None = None,
                         read_only: bool = False
                         ) -> ValidationStudy:
    with _repository(repository_path, read_only) as repository:
        row = repository.load_validation_study(study_id)
    if row is None:
        raise ValidationNotFound(f"找不到驗證研究：{study_id}")
    return _study_from_row(row)


def list_validation_studies(*, repository_path: str | Path | None = None,
                            limit: int = 50,
                            read_only: bool = False) -> list[ValidationStudy]:
    with _repository(repository_path, read_only) as repository:
        rows = repository.list_validation_studies(limit=limit)
    return [_study_from_row(row) for row in rows]


def plan_validation_study(study_id: str, *,
                          repository_path: str | Path | None = None
                          ) -> tuple[FoldPlan, ...]:
    study = get_validation_study(study_id, repository_path=repository_path)
    spec = _spec_for(study, repository_path)
    return _plan_folds(spec, study.config, study.parameter_space)


def _spec_for(study: ValidationStudy,
              repository_path: str | Path | None) -> StrategySpec:
    with _repository(repository_path) as repository:
        return _base_spec(repository, study.base_version_id)


def _fold_specs(spec: StrategySpec, plan: FoldPlan) -> tuple[StrategySpec,
                                                            StrategySpec]:
    train = replace(spec, start=plan.train_start, end=plan.train_end)
    test = replace(spec, start=plan.test_start, end=plan.test_end)
    return train, test


def preflight_validation_study(study_id: str, *,
                               repository_path: str | Path | None = None,
                               progress: Callable[..., None] | None = None
                               ) -> ValidationStudy:
    study = get_validation_study(study_id, repository_path=repository_path)
    if study.frozen:
        raise ValidationFrozen(
            f"只有 draft 的驗證研究可以預檢（目前 {study.status}）")
    spec = _spec_for(study, repository_path)
    plans = _plan_folds(spec, study.config, study.parameter_space)
    errors: list[str] = []
    warnings: list[str] = []
    if not plans:
        errors.append("可用交易日不足，無法切出任何 fold"
                      f"（需要 {study.config.train_sessions} 訓練 + "
                      f"{study.config.test_sessions} 測試）")
    records: list[dict[str, Any]] = []
    for plan in plans:
        train_spec, test_spec = _fold_specs(spec, plan)
        fold_errors: list[str] = []
        fold_coverage: dict[str, Any] = {}
        for instrument in train_spec.universe:
            try:
                warm = plan_warmup(train_spec, instrument,
                                   anchor=plan.train_start)
            except Exception as exc:  # noqa: BLE001 - reported as a fold error
                fold_errors.append(
                    f"{instrument.ticker}：暖機規劃失敗（{exc}）")
                continue
            if warm.required_sessions and (
                    warm.warmup_start is None
                    or warm.warmup_start >= plan.train_start):
                if warm.warmup_start is None:
                    fold_errors.append(
                        f"{instrument.ticker}：暖機歷史不足，"
                        f"無法在 {plan.train_start} 前取得 "
                        f"{warm.required_sessions} 個交易日")
                else:
                    fold_errors.append(
                        f"{instrument.ticker}：暖機起點 {warm.warmup_start} "
                        f"不早於訓練起點 {plan.train_start}")
            fold_coverage[instrument.ticker] = {
                "warmup_start": (warm.warmup_start.isoformat()
                                 if warm.warmup_start else None),
                "required_sessions": warm.required_sessions,
            }
        coverage_payload = dict(fold_coverage)
        for label, target_spec, window_start, window_end in (
                ("train", train_spec, plan.train_start, plan.train_end),
                ("test", test_spec, plan.test_start, plan.test_end)):
            try:
                coverage = backtesting_service.inspect_data_coverage(
                    target_spec, repository_path=_target(repository_path))
            except Exception as exc:  # noqa: BLE001
                coverage = None
                warnings.append(
                    f"fold {plan.fold_no}：{label} 資料覆蓋查詢失敗（{exc}）")
                continue
            payload: dict[str, Any] = {
                "complete": bool(coverage.complete),
                "tradable_start": (coverage.tradable_start.isoformat()
                                   if coverage.tradable_start else None),
                "tradable_end": (coverage.tradable_end.isoformat()
                                 if coverage.tradable_end else None),
                "messages": tuple(coverage.messages),
            }
            coverage_payload[f"{label}_window"] = payload
            if not coverage.complete:
                warnings.append(
                    f"fold {plan.fold_no}：{label} 窗部分標的缺少價格或匯率")
            elif (coverage.tradable_start is None
                  or coverage.tradable_start > window_start):
                payload["complete"] = False
                warnings.append(
                    f"fold {plan.fold_no}：{label} 窗資料起點晚於 "
                    f"{window_start.isoformat()}")
            if (coverage.tradable_end is None
                    or coverage.tradable_end < window_end):
                payload["complete"] = False
                warnings.append(
                    f"fold {plan.fold_no}：{label} 窗資料終點早於 "
                    f"{window_end.isoformat()}")
        records.append({
            "fold_no": plan.fold_no,
            "train_start": plan.train_start,
            "train_end": plan.train_end,
            "test_start": plan.test_start,
            "test_end": plan.test_end,
            "status": "failed" if fold_errors else "pending",
            "coverage_json": _canonical(coverage_payload),
            "error": "；".join(fold_errors) if fold_errors else None,
            "created_at": _now(),
        })
        errors.extend(f"fold {plan.fold_no}：{item}" for item in fold_errors)
        if progress is not None:
            progress(plan.fold_no, len(plans), plan.test_end)
    status = "failed" if errors else "ready"
    with _repository(repository_path) as repository:
        if records:
            repository.replace_validation_plan(study_id, records)
        repository.update_validation_study_status(
            study_id,
            status=status,
            summary_json=_canonical({"errors": errors, "warnings": warnings}),
        )
    return get_validation_study(study_id, repository_path=repository_path)


def _returns(curve: Sequence[Any]) -> list[float]:
    """Daily simple returns of one fold's equity curve (base currency).

    A step whose ``previous`` net value is ``<= 0`` is skipped entirely: the
    ratio is undefined (or sign-flipped) there, so the day contributes no
    observation instead of a fabricated return.  The series stays *daily*;
    annualisation is a separate step in ``_significance``.
    """
    totals = [float(point.total_base) for point in curve]
    out: list[float] = []
    for previous, current in zip(totals, totals[1:]):
        if previous > 0:
            out.append(current / previous - 1.0)
    return out


def _bootstrap_ci(values: Sequence[float], *, draws: int,
                  seed: int) -> tuple[float | None, float | None]:
    """Percentile bootstrap CI for the mean of ``values``.

    ``draws`` resamples of the fold's daily returns (with replacement) give a
    distribution of means; the interval is the 2.5% / 97.5% order statistics.
    ``seed`` makes the sequence reproducible; no bias correction is applied.
    """
    import random

    if not values:
        return None, None
    rng = random.Random(seed)
    means = sorted(
        sum(rng.choices(values, k=len(values))) / len(values)
        for _ in range(draws))
    # 取 int(p * draws) 的順位（不插值）；上界減 1 是因為索引從 0 起算。
    return means[int(0.025 * draws)], means[int(0.975 * draws) - 1]


def _permutation_p(values: Sequence[float], observed: float, *,
                   draws: int, seed: int) -> float | None:
    """Sign-flip permutation test for a zero-mean null hypothesis.

    Each draw flips every return's sign with probability 0.5 and recomputes
    the mean; ``p`` is the fraction of draws whose ``|mean|`` reaches
    ``|observed|``.  ``seed + 1`` keeps this stream separate from the
    bootstrap above.  The value is a raw p-value: it is not corrected for
    multiple comparisons here (BH is applied later, see
    ``_benjamini_hochberg``).
    """
    import random

    if not values or observed is None:
        return None
    rng = random.Random(seed + 1)
    extreme = 0
    target = abs(observed)
    for _ in range(draws):
        shuffled = [value if rng.random() < 0.5 else -value for value in values]
        if abs(sum(shuffled) / len(shuffled)) >= target:
            extreme += 1
    return extreme / draws


def _significance(plan: FoldPlan, run: BacktestRun) -> dict[str, Any]:
    values = _returns(run.equity_curve)
    if not values:
        return SignificanceResult(
            fold_no=plan.fold_no, observations=0, observed_mean=None,
            observed_sharpe=None, ci_low=None, ci_high=None, p_value=None,
            note="insufficient_sample", method=DEFAULT_METHOD,
            seed=SIGNIFICANCE_SEED).__dict__
    mean = sum(values) / len(values)
    std = (sum((value - mean) ** 2 for value in values)
           / (len(values) - 1)) ** 0.5 if len(values) > 1 else 0.0
    # 以 fold 內「日報酬」年化：sqrt(252) 假設一年 252 個交易日，衡量的只是
    # 該 fold 的日波動，不是整個 study 期間的年化值。
    sharpe = (mean / std * math.sqrt(252)) if std > 0 else None
    ci_low, ci_high = _bootstrap_ci(values, draws=BOOTSTRAP_DRAWS,
                                    seed=SIGNIFICANCE_SEED)
    if len(values) < MIN_OBSERVATIONS:
        return SignificanceResult(
            fold_no=plan.fold_no, observations=len(values),
            observed_mean=mean, observed_sharpe=sharpe, ci_low=ci_low,
            ci_high=ci_high, p_value=None,
            note="insufficient_sample", method=DEFAULT_METHOD,
            seed=SIGNIFICANCE_SEED).__dict__
    p_value = _permutation_p(values, mean, draws=PERMUTATION_DRAWS,
                             seed=SIGNIFICANCE_SEED)
    return SignificanceResult(
        fold_no=plan.fold_no, observations=len(values), observed_mean=mean,
        observed_sharpe=sharpe, ci_low=ci_low, ci_high=ci_high,
        p_value=p_value, note="", method=DEFAULT_METHOD,
        seed=SIGNIFICANCE_SEED).__dict__


def _benjamini_hochberg(payloads: list[dict[str, Any]]) -> int:
    indexed = [(index, item) for index, item in enumerate(payloads)
               if item.get("p_value") is not None]
    if not indexed:
        return 0
    indexed.sort(key=lambda pair: pair[1]["p_value"])
    total = len(indexed)
    running = 1.0
    significant = 0
    adjusted: dict[int, float] = {}
    for rank in range(total, 0, -1):
        index, item = indexed[rank - 1]
        running = min(running, item["p_value"] * total / rank)
        adjusted[index] = running
    for index, value in adjusted.items():
        payloads[index]["adjusted_p"] = value
        if value < BH_Q:
            significant += 1
    return significant


def run_validation_study(study_id: str, *,
                         repository_path: str | Path | None = None,
                         cancel: Any = None,
                         progress: Callable[..., None] | None = None,
                         force: bool = False) -> ValidationStudy:
    study = get_validation_study(study_id, repository_path=repository_path)
    if study.status != "ready":
        raise ValidationFrozen(
            f"只有已預檢（ready）的研究可以執行（目前 {study.status}）")
    spec = _spec_for(study, repository_path)
    with _repository(repository_path) as repository:
        folds = [_fold_payload(row)
                 for row in repository.list_validation_folds(study_id)]
        repository.update_validation_study_status(
            study_id, status="running", started_at=_now())
    started = _now()
    trials_total = 0
    failed = False
    cancelled = False
    payloads: list[dict[str, Any]] = []
    for fold in folds:
        if fold.status != "pending":
            # Preflight may have marked a fold failed; never re-run it and
            # never overwrite the recorded reason.
            continue
        if cancel is not None and cancel.is_set():
            cancelled = True
            with _repository(repository_path) as repository:
                repository.update_validation_fold(
                    study_id, fold.fold_no, status="cancelled",
                    finished_at=_now())
            break
        plan = FoldPlan(fold.fold_no, fold.train_start, fold.train_end,
                        fold.test_start, fold.test_end)
        try:
            result = _run_fold(study, spec, plan, repository_path,
                               force=force, progress=progress,
                               previous_coverage=fold.coverage)
        except Exception as exc:  # noqa: BLE001 - recorded, never fatal
            failed = True
            with _repository(repository_path) as repository:
                repository.update_validation_fold(
                    study_id, fold.fold_no, status="failed",
                    error=f"{type(exc).__name__}: {exc}", finished_at=_now())
            continue
        payloads.append(result["significance"])
        trials_total += result["trials"]
        if result["status"] == "failed":
            failed = True
        with _repository(repository_path) as repository:
            repository.replace_validation_trials(
                study_id, plan.fold_no, result["trials_rows"])
            repository.update_validation_fold(
                study_id, plan.fold_no,
                status=result["status"],
                selected_params_json=_canonical(result["selected_params"]),
                selected_trial_no=result["selected_trial_no"],
                is_run_id=result["is_run_id"],
                oos_run_id=result["oos_run_id"],
                is_metrics_json=_canonical(result["is_metrics"]),
                oos_metrics_json=_canonical(result["oos_metrics"]),
                coverage_json=_canonical(result["coverage"]),
                significance_json=_canonical(result["significance"]),
                error=result["error"],
                finished_at=_now(),
            )
    if cancelled:
        with _repository(repository_path) as repository:
            for row in repository.list_validation_folds(study_id):
                if str(row.get("status")) == "pending":
                    repository.update_validation_fold(
                        study_id, int(row["fold_no"]), status="cancelled",
                        finished_at=_now())
    for payload in payloads:
        payload["trials"] = trials_total
    significant = _benjamini_hochberg(payloads)
    with _repository(repository_path) as repository:
        rows = [_fold_payload(row)
                for row in repository.list_validation_folds(study_id)]
        by_fold = {payload.get("fold_no"): payload for payload in payloads}
        for row in rows:
            payload = by_fold.get(row.fold_no)
            if payload is not None:
                repository.update_validation_fold(
                    study_id, row.fold_no, status=row.status,
                    significance_json=_canonical(payload))
    summary = validation_summary(study_id, repository_path=repository_path)
    with _repository(repository_path) as repository:
        repository.update_validation_study_status(
            study_id,
            status=_final_status(rows, failed),
            finished_at=_now(),
            summary_json=_canonical({**summary.__dict__,
                                     "significant_folds": significant}),
        )
    return get_validation_study(study_id, repository_path=repository_path)


def _final_status(folds: Sequence[FoldResult], failed: bool) -> str:
    statuses = [fold.status for fold in folds]
    if not statuses:
        return "failed"
    if "cancelled" in statuses:
        return "cancelled"
    if all(status == "failed" for status in statuses):
        return "failed"
    if failed or any(status == "failed" for status in statuses):
        return "completed_with_warnings"
    return "completed"


def _coverage_base(previous: Mapping[str, Any] | None) -> dict[str, Any]:
    """Preflight coverage for a fold, without the run-time grade/ratio."""
    if not isinstance(previous, Mapping):
        return {}
    return {key: value for key, value in previous.items()
            if key not in {"grade", "coverage_ratio"}}


def _run_fold(study: ValidationStudy, spec: StrategySpec, plan: FoldPlan,
              repository_path: str | Path | None, *, force: bool,
              progress: Callable[..., None] | None,
              previous_coverage: Mapping[str, Any] | None = None
              ) -> dict[str, Any]:
    train_spec, test_spec = _fold_specs(spec, plan)
    variants = experiment_service.expand_parameter_space(
        spec, study.parameter_space, start=plan.train_start,
        end=plan.train_end, benchmark=study.benchmark)
    rows: list[dict[str, Any]] = []
    tested: list[tuple[int, Mapping[str, Any], Any]] = []
    for variant in variants:
        trial_spec = replace(variant.spec, start=plan.train_start,
                             end=plan.train_end)
        outcome = backtesting_service.run_strategy(
            trial_spec, _target(repository_path), force=force,
            strategy_version_id=None)
        run = outcome.run
        metrics = run.metrics.as_dict()
        status = "completed" if outcome.created else "reused"
        rows.append({
            "trial_no": variant.variant_no,
            "params_json": _canonical(variant.params),
            "spec_json": variant.spec_json,
            "status": status,
            "run_id": run.run_id,
            "metrics_json": _canonical(metrics),
            "error": None,
            "created_at": _now(),
        })
        tested.append((variant.variant_no, metrics, run))
        if progress is not None:
            progress(plan.fold_no, variant.variant_no, plan.test_end)
    if not tested:
        raise ValidationError("訓練區間沒有任何可用組合")
    metric = study.config.selection_metric
    better = _metric_better(metric)
    best_no, best_metrics, best_run = tested[0]
    for trial_no, metrics, run in tested[1:]:
        left = _value(metrics, metric)
        right = _value(best_metrics, metric)
        if left is None:
            continue
        if right is None or better(left, right):
            best_no, best_metrics, best_run = trial_no, metrics, run
    selected = variants[best_no - 1]
    oos_spec = replace(selected.spec, start=plan.test_start,
                       end=plan.test_end)
    try:
        oos = backtesting_service.run_strategy(
            oos_spec, _target(repository_path), force=force,
            strategy_version_id=None)
    except Exception as exc:  # noqa: BLE001 - keep the in-sample evidence
        return {
            "trials": len(variants),
            "trials_rows": rows,
            "status": "failed",
            "selected_params": selected.params,
            "selected_trial_no": best_no,
            "is_run_id": best_run.run_id,
            "oos_run_id": None,
            "is_metrics": best_run.metrics.as_dict(),
            "oos_metrics": {},
            "coverage": {**_coverage_base(previous_coverage),
                         "grade": getattr(best_run.quality, "grade", None)},
            "significance": {
                "fold_no": plan.fold_no, "observations": 0,
                "note": "oos_failed",
            },
            "error": f"{type(exc).__name__}: {exc}",
        }
    oos_run = oos.run
    result_significance = _significance(plan, oos_run)
    expected = len(strategy_grid(oos_spec))
    observed = len(oos_run.equity_curve)
    coverage = {
        **_coverage_base(previous_coverage),
        "grade": getattr(oos_run.quality, "grade", None),
        "coverage_ratio": (observed / expected) if expected else None,
    }
    # ``total_return`` is not part of :meth:`BacktestMetrics.as_dict`; the fold
    # payload adds it so the summary can report the positive-OOS fraction.
    oos_metrics = dict(oos_run.metrics.as_dict())
    totals = [float(point.total_base) for point in oos_run.equity_curve]
    if len(totals) > 1 and totals[0] > 0:
        oos_metrics["total_return"] = totals[-1] / totals[0] - 1.0
    return {
        "trials": len(variants),
        "trials_rows": rows,
        "status": "completed",
        "selected_params": selected.params,
        "selected_trial_no": best_no,
        "is_run_id": best_run.run_id,
        "oos_run_id": oos_run.run_id,
        "is_metrics": best_run.metrics.as_dict(),
        "oos_metrics": oos_metrics,
        "coverage": coverage,
        "significance": result_significance,
        "error": None,
    }


def cancel_validation_study(study_id: str, *,
                            repository_path: str | Path | None = None
                            ) -> ValidationStudy:
    study = get_validation_study(study_id, repository_path=repository_path)
    if study.status not in {"ready", "running"}:
        raise ValidationFrozen(
            f"只有可執行或執行中的研究可以取消（目前 {study.status}）")
    with _repository(repository_path) as repository:
        repository.update_validation_study_status(
            study_id, status="cancelled", finished_at=_now())
    return get_validation_study(study_id, repository_path=repository_path)


def fold_results(study_id: str, *,
                 repository_path: str | Path | None = None,
                 read_only: bool = False
                 ) -> list[FoldResult]:
    with _repository(repository_path, read_only) as repository:
        rows = repository.list_validation_folds(study_id)
    return [_fold_payload(row) for row in rows]


def trial_results(study_id: str, fold_no: int | None = None, *,
                  repository_path: str | Path | None = None,
                  read_only: bool = False
                  ) -> list[TrialResult]:
    with _repository(repository_path, read_only) as repository:
        rows = repository.list_validation_trials(study_id, fold_no)
    return [_trial_payload(row) for row in rows]


def validation_summary(study_id: str, *,
                       repository_path: str | Path | None = None,
                       read_only: bool = False
                       ) -> ValidationSummary:
    study = get_validation_study(study_id, repository_path=repository_path,
                                 read_only=read_only)
    folds = fold_results(study_id, repository_path=repository_path,
                         read_only=read_only)
    metric = study.config.selection_metric
    values = [_value(fold.oos_metrics, metric) for fold in folds]
    values = [value for value in values if value is not None]
    gaps: list[float] = []
    for fold in folds:
        inside = _value(fold.is_metrics, metric)
        outside = _value(fold.oos_metrics, metric)
        if inside is None or outside is None:
            continue
        gaps.append(inside - outside if metric != "total_costs_base"
                    else outside - inside)
    oos_returns = [_value(fold.oos_metrics, "total_return") for fold in folds]
    oos_returns = [value for value in oos_returns if value is not None]
    significant = sum(1 for fold in folds
                      if fold.significance.get("adjusted_p") is not None
                      and fold.significance["adjusted_p"] < BH_Q)
    coverage_min = None
    for fold in folds:
        ratio = fold.coverage.get("coverage_ratio")
        if isinstance(ratio, (int, float)):
            value = float(ratio)
            coverage_min = (value if coverage_min is None
                            else min(coverage_min, value))
    warnings: list[str] = []
    if len(folds) < 2:
        warnings.append("只有 1 個 fold，無法做多重比較校正")
    if any((fold.significance.get("note") or "") == "insufficient_sample"
           for fold in folds):
        warnings.append("部分 fold 的測試樣本少於 30 個交易日")
    return ValidationSummary(
        folds=len(folds),
        completed=sum(1 for fold in folds if fold.status == "completed"),
        failed=sum(1 for fold in folds if fold.status == "failed"),
        oos_metric_mean=(sum(values) / len(values)) if values else None,
        oos_metric_median=(sorted(values)[len(values) // 2]
                           if values else None),
        is_oos_gap_mean=(sum(gaps) / len(gaps)) if gaps else None,
        positive_oos_fraction=((sum(1 for value in oos_returns if value > 0)
                                / len(oos_returns)) if oos_returns else None),
        significant_folds=significant,
        trials=len(trial_results(study_id, repository_path=repository_path)),
        coverage_min=coverage_min,
        warnings=tuple(warnings),
    )


def significance_report(study_id: str, *,
                        repository_path: str | Path | None = None,
                        read_only: bool = False
                        ) -> list[SignificanceResult]:
    folds = fold_results(study_id, repository_path=repository_path,
                         read_only=read_only)
    out: list[SignificanceResult] = []
    for fold in folds:
        payload = fold.significance
        out.append(SignificanceResult(
            fold_no=fold.fold_no,
            observations=int(payload.get("observations") or 0),
            observed_mean=payload.get("observed_mean"),
            observed_sharpe=payload.get("observed_sharpe"),
            ci_low=payload.get("ci_low"),
            ci_high=payload.get("ci_high"),
            p_value=payload.get("p_value"),
            adjusted_p=payload.get("adjusted_p"),
            trials=int(payload.get("trials") or 0),
            note=str(payload.get("note") or ""),
            method=str(payload.get("method") or DEFAULT_METHOD),
            seed=int(payload.get("seed") or SIGNIFICANCE_SEED),
        ))
    return out


def sensitivity_report(experiment_id: str, *, metric: str | None = None,
                       repository_path: str | Path | None = None,
                       read_only: bool = False
                       ) -> SensitivityReport:
    experiment = experiment_service.get_experiment(
        experiment_id, repository_path=repository_path, read_only=read_only)
    results = experiment_service.experiment_results(
        experiment_id, repository_path=repository_path, read_only=read_only)
    chosen = metric or experiment.selection_metric
    values = [_value(result.metrics, chosen) for result in results
              if result.metrics]
    values = [value for value in values if value is not None]
    if len(values) < 2:
        raise ValidationError("實驗少於 2 個有效變體，無法評估穩健性")
    mean = sum(values) / len(values)
    std = (sum((value - mean) ** 2 for value in values)
           / (len(values) - 1)) ** 0.5
    ordered = sorted(values, reverse=True)
    top = max(1, int(round(len(values) / 4)))
    best = ordered[0]
    neighbour = sum(1 for value in values
                    if abs(value - best) <= 0.2 * abs(best)) / len(values)
    warnings: list[str] = []
    if std > 0 and (max(values) - min(values)) > 3 * std:
        warnings.append("指標離散度大於 3 個標準差，結果對參數可能很敏感")
    return SensitivityReport(
        experiment_id=experiment_id,
        metric=chosen,
        variants=len(values),
        metric_min=min(values),
        metric_max=max(values),
        metric_std=std,
        top_quartile_fraction=top / len(values),
        neighbour_consistency=neighbour,
        warnings=tuple(warnings),
    )
