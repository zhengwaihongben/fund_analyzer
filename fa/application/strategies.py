# -*- coding: utf-8 -*-
"""Saved strategy definitions (F6): create, read, update, copy, compare.

A strategy definition is just a validated :class:`~fa.backtesting.models.
StrategySpec` plus a name and a description; nothing about *running* it is
stored.  The runtime knobs (``RunConfig``: decision/execution lag, fractional
shares, risk-free rate, ``FA_BACKTEST_*``) deliberately stay outside this
layer, so loading a strategy can never silently reproduce a different
execution environment.

Every function opens and closes its own :class:`Repository`; the GUI and tests
only ever see these functions.  ``compare_specs`` is pure and never touches the
database.  Deleting a strategy never touches ``strategy_backtest_*``: saved
runs are history and remain readable.
"""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from fa.application.backtesting import (
    normalise_benchmark,
    spec_from_json,
    spec_to_json,
)
from fa.backtesting.models import (
    COST_MODEL_DEFAULT,
    CostModel,
    StrategySpec,
    Weighting,
)
from fa.data.database.repository import (
    Repository,
    StrategyNameTaken,
)

#: Longest accepted strategy name (after trimming).
NAME_LIMIT = 80
#: Longest accepted description.
DESCRIPTION_LIMIT = 500
#: Display budget for free-text fields inside a comparison row.
_VALUE_LIMIT = 120

_WEIGHTING_TEXT = {
    Weighting.EQUAL: "equal",
    Weighting.FIXED: "fixed",
    Weighting.MOMENTUM: "momentum",
}


class StrategyError(ValueError):
    """Base class for strategy-definition errors."""


class StrategyNameConflict(StrategyError):
    """Another saved strategy already uses this name (ASCII case-insensitive)."""


class StrategyCorruptError(StrategyError):
    """A stored ``spec_json`` cannot be parsed back into a ``StrategySpec``."""


class StrategyNotFound(LookupError):
    """No strategy with this id exists."""


class StrategyInUse(StrategyError):
    """A strategy has saved runs and cannot be deleted."""

    def __init__(self, strategy_id: str, run_count: int,
                 experiment_count: int = 0,
                 validation_count: int = 0) -> None:
        self.strategy_id = strategy_id
        self.run_count = int(run_count)
        self.experiment_count = int(experiment_count)
        self.validation_count = int(validation_count)
        parts = []
        if self.run_count:
            parts.append(f"{self.run_count} 筆回測")
        if self.experiment_count:
            parts.append(f"{self.experiment_count} 個實驗")
        if self.validation_count:
            parts.append(f"{self.validation_count} 個驗證研究")
        reason = "、".join(parts) or "0 筆回測"
        super().__init__(f"策略 {strategy_id} 有 {reason}，不能刪除")


@dataclass(frozen=True)
class StrategyVersion:
    """One immutable version of a strategy's settings."""

    version_id: str
    strategy_id: str
    version_no: int
    spec: StrategySpec
    note: str
    created_at: datetime


@dataclass(frozen=True)
class StrategySummary:
    """One list row; ``readable=False`` when its JSON is unusable."""

    strategy_id: str
    name: str
    description: str
    weighting: str
    start: date | None
    end: date | None
    universe_count: int
    updated_at: datetime | None
    readable: bool = True
    current_version_no: int | None = None
    version_count: int = 0
    run_count: int = 0


@dataclass(frozen=True)
class SavedStrategy:
    """A definition plus its bounded metadata."""

    strategy_id: str
    name: str
    description: str
    spec: StrategySpec
    created_at: datetime
    updated_at: datetime
    current_version_id: str | None = None
    current_version_no: int | None = None


@dataclass(frozen=True)
class StrategyDiff:
    """One field whose two sides differ, already rendered for display."""

    field: str
    left: str
    right: str


@dataclass(frozen=True)
class StrategyComparison:
    """Field-by-field difference between two definitions (settings only)."""

    left: SavedStrategy
    right: SavedStrategy
    identical: bool
    diffs: tuple[StrategyDiff, ...]
    universe_added: tuple[str, ...]
    universe_removed: tuple[str, ...]
    weights_added: tuple[str, ...]
    weights_removed: tuple[str, ...]
    weights_changed: tuple[str, ...]


@dataclass(frozen=True)
class StrategyVersionComparison:
    """Field-by-field difference between two versions (settings only)."""

    left: StrategyVersion
    right: StrategyVersion
    identical: bool
    diffs: tuple[StrategyDiff, ...]
    universe_added: tuple[str, ...]
    universe_removed: tuple[str, ...]
    weights_added: tuple[str, ...]
    weights_removed: tuple[str, ...]
    weights_changed: tuple[str, ...]


# -- validation ---------------------------------------------------------------
def _normalise_name(name: Any) -> str:
    text = str(name if name is not None else "").strip()
    if not text:
        raise StrategyError("策略名稱不可為空")
    if len(text) > NAME_LIMIT:
        raise StrategyError(f"策略名稱不可超過 {NAME_LIMIT} 個字元: {len(text)}")
    if any(ch in "\r\n" for ch in text) or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise StrategyError("策略名稱不可包含換行或控制字元")
    return text


def _normalise_description(description: Any) -> str:
    text = str(description if description is not None else "")
    if len(text) > DESCRIPTION_LIMIT:
        raise StrategyError(
            f"策略描述不可超過 {DESCRIPTION_LIMIT} 個字元: {len(text)}")
    return text


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_json(spec: StrategySpec) -> str:
    payload = spec_to_json(spec)
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decode(strategy_id: str, spec_json: Any) -> StrategySpec:
    try:
        payload = json.loads(str(spec_json))
    except (TypeError, ValueError):
        # ``from None``: the caller must see a strategy error, never a
        # ``JSONDecodeError`` about our storage format.
        raise StrategyCorruptError(
            f"策略 {strategy_id} 的設定不是有效 JSON") from None
    if not isinstance(payload, Mapping):
        raise StrategyCorruptError(f"策略 {strategy_id} 的設定不是 JSON 物件")
    try:
        return spec_from_json(payload)
    except Exception as exc:  # noqa: BLE001 - any parse failure means corrupt
        raise StrategyCorruptError(
            f"策略 {strategy_id} 的設定無法重建：{exc}") from exc


@contextmanager
def _repository(repository_path: str | Path | None,
                read_only: bool = False) -> Iterator[Repository]:
    repository = Repository(repository_path, read_only=read_only, allow_production=True)
    try:
        yield repository
    finally:
        repository.close()


def _normalise_note(note: Any) -> str:
    text = str(note if note is not None else "").strip()
    if len(text) > 200:
        raise StrategyError(f"版本備註不可超過 200 個字元: {len(text)}")
    return text


def _saved(strategy_id: str, name: str, description: str, spec: StrategySpec,
           created_at: datetime, updated_at: datetime,
           current_version_id: str | None = None,
           current_version_no: int | None = None) -> SavedStrategy:
    return SavedStrategy(
        strategy_id=strategy_id,
        name=name,
        description=description,
        spec=spec,
        created_at=created_at,
        updated_at=updated_at,
        current_version_id=current_version_id,
        current_version_no=current_version_no,
    )


def _version(version_id: str, strategy_id: str, version_no: int,
             spec: StrategySpec, note: str, created_at: datetime) -> StrategyVersion:
    return StrategyVersion(
        version_id=version_id,
        strategy_id=strategy_id,
        version_no=version_no,
        spec=spec,
        note=note,
        created_at=created_at,
    )


# -- CRUD ---------------------------------------------------------------------
def list_strategies(*, repository_path: str | Path | None = None) -> list[StrategySummary]:
    """Every saved strategy, newest update first; corrupt rows stay listed."""
    with _repository(repository_path) as repository:
        rows = repository.list_strategies()
        summaries: list[StrategySummary] = []
        for row in rows:
            try:
                spec = _decode(row["strategy_id"], row["spec_json"])
            except StrategyCorruptError:
                summaries.append(StrategySummary(
                    strategy_id=row["strategy_id"],
                    name=row["name"],
                    description=row["description"],
                    weighting="",
                    start=None,
                    end=None,
                    universe_count=0,
                    updated_at=row["updated_at"],
                    readable=False,
                ))
                continue
            versions = repository.list_strategy_versions(row["strategy_id"])
            run_count = repository.count_runs_for_strategy(row["strategy_id"])
            current_no = _version_no_for(row["current_version_id"], versions)
            summaries.append(StrategySummary(
                strategy_id=row["strategy_id"],
                name=row["name"],
                description=row["description"],
                weighting=_WEIGHTING_TEXT[spec.weighting],
                start=spec.start,
                end=spec.end,
                universe_count=len(spec.universe),
                updated_at=row["updated_at"],
                current_version_no=current_no,
                version_count=len(versions),
                run_count=run_count,
            ))
    return summaries


def _version_no_for(version_id: str | None,
                    versions: list[dict]) -> int | None:
    if not version_id:
        return None
    for row in versions:
        if row["version_id"] == version_id:
            return row["version_no"]
    return None


def get_strategy(strategy_id: str, *,
                 repository_path: str | Path | None = None) -> SavedStrategy:
    """Load one definition, raising :class:`StrategyNotFound` when absent."""
    key = str(strategy_id or "").strip()
    with _repository(repository_path) as repository:
        row = repository.load_strategy(key)
        if row is None:
            raise StrategyNotFound(f"找不到策略: {key}")
        spec = _decode(key, row["spec_json"])
        versions = repository.list_strategy_versions(key)
        current_no = _version_no_for(row["current_version_id"], versions)
    return _saved(key, row["name"], row["description"], spec,
                  row["created_at"], row["updated_at"],
                  row["current_version_id"], current_no)


def create_strategy(spec: StrategySpec, name: str, description: str = "", *,
                    note: str = "",
                    repository_path: str | Path | None = None) -> SavedStrategy:
    """Store a new definition and its v1 in one transaction."""
    clean_name = _normalise_name(name)
    clean_description = _normalise_description(description)
    clean_note = _normalise_note(note)
    if not isinstance(spec, StrategySpec):
        raise StrategyError("create_strategy 需要 StrategySpec")
    spec = replace(spec, benchmark=normalise_benchmark(spec.benchmark))
    spec_json = _canonical_json(spec)
    strategy_id = uuid.uuid4().hex
    version_id = uuid.uuid4().hex
    now = _now()
    try:
        with _repository(repository_path) as repository:
            repository.create_strategy_with_version(
                strategy_id=strategy_id,
                name=clean_name,
                description=clean_description,
                spec_json=spec_json,
                version_id=version_id,
                created_at=now,
                note=clean_note,
            )
    except StrategyNameTaken as exc:
        raise StrategyNameConflict(str(exc)) from exc
    return _saved(strategy_id, clean_name, clean_description, spec, now, now,
                  version_id, 1)


def update_strategy(strategy_id: str, spec: StrategySpec, *, name: str | None = None,
                    description: str | None = None, note: str = "",
                    repository_path: str | Path | None = None) -> SavedStrategy:
    """Append a new version when the settings change; metadata-only otherwise."""
    key = str(strategy_id or "").strip()
    if not isinstance(spec, StrategySpec):
        raise StrategyError("update_strategy 需要 StrategySpec")
    clean_note = _normalise_note(note)
    spec = replace(spec, benchmark=normalise_benchmark(spec.benchmark))
    spec_json = _canonical_json(spec)
    now = _now()
    with _repository(repository_path) as repository:
        row = repository.load_strategy(key)
        if row is None:
            raise StrategyNotFound(f"找不到策略: {key}")
        clean_name = (_normalise_name(name) if name is not None
                      else row["name"])
        clean_description = (_normalise_description(description)
                             if description is not None
                             else row["description"])
        existing = _decode(key, row["spec_json"])
        spec_changed = _canonical_json(existing) != spec_json
        if not spec_changed:
            # Metadata-only change (or a no-op): never create a version.
            try:
                found = repository.update_strategy_metadata(
                    key, name=clean_name, description=clean_description,
                    updated_at=now)
            except StrategyNameTaken as exc:
                raise StrategyNameConflict(str(exc)) from exc
            if not found:
                raise StrategyNotFound(f"找不到策略: {key}")
            return _saved(key, clean_name, clean_description, existing,
                          row["created_at"] or now, now,
                          row["current_version_id"],
                          _version_no_for(row["current_version_id"],
                                          repository.list_strategy_versions(key)))
        # Settings changed: append the next version.
        versions = repository.list_strategy_versions(key)
        version_no = max((v["version_no"] for v in versions), default=0) + 1
        version_id = uuid.uuid4().hex
        try:
            repository.append_strategy_version(
                version_id=version_id,
                strategy_id=key,
                version_no=version_no,
                spec_json=spec_json,
                note=clean_note,
                created_at=now,
                current_updated_at=now,
            )
        except StrategyNameTaken as exc:
            raise StrategyNameConflict(str(exc)) from exc
        return _saved(key, clean_name, clean_description, spec,
                      row["created_at"] or now, now, version_id, version_no)


def restore_version(version_id: str, *, note: str | None = None,
                    repository_path: str | Path | None = None) -> SavedStrategy:
    """Re-create an old version's settings as a new version (no overwrite)."""
    key = str(version_id or "").strip()
    with _repository(repository_path) as repository:
        version = repository.load_strategy_version(key)
        if version is None:
            raise StrategyNotFound(f"找不到版本: {key}")
        row = repository.load_strategy(version["strategy_id"])
        if row is None:
            raise StrategyNotFound(f"找不到策略: {version['strategy_id']}")
        spec = _decode(version["strategy_id"], version["spec_json"])
        clean_note = _normalise_note(
            note if note is not None else f"restored from v{version['version_no']}")
        versions = repository.list_strategy_versions(version["strategy_id"])
        version_no = max((v["version_no"] for v in versions), default=0) + 1
        new_id = uuid.uuid4().hex
        now = _now()
        repository.append_strategy_version(
            version_id=new_id,
            strategy_id=version["strategy_id"],
            version_no=version_no,
            spec_json=_canonical_json(spec),
            note=clean_note,
            created_at=now,
            current_updated_at=now,
        )
        return _saved(version["strategy_id"], row["name"], row["description"],
                      spec, row["created_at"] or now, now, new_id, version_no)


def list_versions(strategy_id: str, *,
                  repository_path: str | Path | None = None,
                  read_only: bool = False) -> list[StrategyVersion]:
    """Every version of one strategy, oldest first."""
    key = str(strategy_id or "").strip()
    with _repository(repository_path, read_only) as repository:
        rows = repository.list_strategy_versions(key)
        return [
            _version(row["version_id"], row["strategy_id"], row["version_no"],
                     _decode(row["strategy_id"], row["spec_json"]),
                     row["note"], row["created_at"])
            for row in rows
        ]


def get_version(version_id: str, *,
                repository_path: str | Path | None = None) -> StrategyVersion:
    """Load one version, raising :class:`StrategyNotFound` when absent."""
    key = str(version_id or "").strip()
    with _repository(repository_path) as repository:
        row = repository.load_strategy_version(key)
    if row is None:
        raise StrategyNotFound(f"找不到版本: {key}")
    return _version(row["version_id"], row["strategy_id"], row["version_no"],
                    _decode(row["strategy_id"], row["spec_json"]),
                    row["note"], row["created_at"])


def compare_versions(left_id: str, right_id: str, *,
                     repository_path: str | Path | None = None) -> StrategyVersionComparison:
    """Compare two versions' settings (metadata excluded)."""
    left = get_version(left_id, repository_path=repository_path)
    right = get_version(right_id, repository_path=repository_path)
    comparison = compare_specs(left.spec, right.spec)
    return StrategyVersionComparison(
        left=left,
        right=right,
        identical=comparison.identical,
        diffs=comparison.diffs,
        universe_added=comparison.universe_added,
        universe_removed=comparison.universe_removed,
        weights_added=comparison.weights_added,
        weights_removed=comparison.weights_removed,
        weights_changed=comparison.weights_changed,
    )


def count_runs_for_version(version_id: str, *,
                           repository_path: str | Path | None = None) -> int:
    """Number of runs that reference one specific version."""
    key = str(version_id or "").strip()
    with _repository(repository_path) as repository:
        return repository.count_runs_for_version(key)


def duplicate_strategy(strategy_id: str, new_name: str, *,
                       repository_path: str | Path | None = None) -> SavedStrategy:
    """Copy the *current* spec into a new definition's v1 (no history)."""
    source = get_strategy(strategy_id, repository_path=repository_path)
    return create_strategy(
        source.spec, new_name,
        description=source.description,
        note=f"copied from {source.name} v{source.current_version_no or 1}",
        repository_path=repository_path,
    )


def delete_strategy(strategy_id: str, *,
                    repository_path: str | Path | None = None) -> None:
    """Delete versions + definition; refuse when runs reference the strategy."""
    key = str(strategy_id or "").strip()
    with _repository(repository_path) as repository:
        run_count = repository.count_runs_for_strategy(key)
        experiment_count = repository.count_experiments_for_strategy(key)
        validation_count = repository.count_studies_for_strategy(key)
        if run_count > 0 or experiment_count > 0 or validation_count > 0:
            raise StrategyInUse(key, run_count, experiment_count,
                                validation_count)
        if not repository.delete_strategy_with_versions(key):
            raise StrategyNotFound(f"找不到策略: {key}")


# -- comparison ---------------------------------------------------------------
def _clip(value: str) -> str:
    if len(value) <= _VALUE_LIMIT:
        return value
    return value[: _VALUE_LIMIT - 1] + "…"


def _date_text(value: date | None) -> str:
    return value.isoformat() if value is not None else "—"


def _rebalance_text(spec: StrategySpec) -> str:
    rule = spec.rebalance
    return f"{rule.frequency.value} anchor={rule.anchor}"


def _momentum_text(spec: StrategySpec) -> str:
    return str(spec.momentum_window) if spec.momentum_window is not None else "—"


def _benchmark_text(spec: StrategySpec) -> str:
    return spec.benchmark or "—"


def _costs_text(costs: CostModel) -> str:
    if costs is COST_MODEL_DEFAULT:
        return "預設（FA_BACKTEST_*）"
    return (
        f"自訂：commission={costs.commission_rate!r}, "
        f"min={costs.min_commission!r}, "
        f"slippage={costs.slippage_bps!r}, "
        f"fx={costs.fx_spread_bps!r}"
    )


def _universe_keys(spec: StrategySpec) -> dict[str, tuple[str, str, str]]:
    return {
        item.ticker: (item.ticker, item.market, item.currency)
        for item in spec.universe
    }


def _weights(spec: StrategySpec) -> dict[str, float]:
    return {str(key): float(value) for key, value in dict(spec.target_weights).items()}


def compare_specs(left: StrategySpec, right: StrategySpec) -> StrategyComparison:
    """Pure settings comparison; names, descriptions and timestamps excluded."""
    if not isinstance(left, StrategySpec) or not isinstance(right, StrategySpec):
        raise StrategyError("compare_specs 需要兩個 StrategySpec")
    diffs: list[StrategyDiff] = []
    fields: tuple[tuple[str, str, str], ...] = (
        ("spec_id", left.spec_id, right.spec_id),
        ("weighting", _WEIGHTING_TEXT[left.weighting], _WEIGHTING_TEXT[right.weighting]),
        ("start", _date_text(left.start), _date_text(right.start)),
        ("end", _date_text(left.end), _date_text(right.end)),
        ("initial_capital", repr(left.initial_capital), repr(right.initial_capital)),
        ("rebalance", _rebalance_text(left), _rebalance_text(right)),
        ("momentum_window", _momentum_text(left), _momentum_text(right)),
        ("drift_threshold", repr(left.drift_threshold), repr(right.drift_threshold)),
        ("benchmark", _benchmark_text(left), _benchmark_text(right)),
        ("costs", _costs_text(left.costs), _costs_text(right.costs)),
    )
    for field, left_text, right_text in fields:
        if left_text != right_text:
            diffs.append(StrategyDiff(field, _clip(left_text), _clip(right_text)))

    left_universe = _universe_keys(left)
    right_universe = _universe_keys(right)
    universe_added = tuple(sorted(set(right_universe) - set(left_universe)))
    universe_removed = tuple(sorted(set(left_universe) - set(right_universe)))
    for ticker in universe_removed:
        diffs.append(StrategyDiff(
            f"universe[{ticker}]", "/".join(left_universe[ticker][1:]), "—"))
    for ticker in universe_added:
        diffs.append(StrategyDiff(
            f"universe[{ticker}]", "—", "/".join(right_universe[ticker][1:])))
    for ticker in sorted(set(left_universe) & set(right_universe)):
        if left_universe[ticker] != right_universe[ticker]:
            diffs.append(StrategyDiff(
                f"universe[{ticker}]",
                "/".join(left_universe[ticker][1:]),
                "/".join(right_universe[ticker][1:]),
            ))

    left_weights = _weights(left)
    right_weights = _weights(right)
    weights_added = tuple(sorted(set(right_weights) - set(left_weights)))
    weights_removed = tuple(sorted(set(left_weights) - set(right_weights)))
    weights_changed = tuple(
        ticker for ticker in sorted(set(left_weights) & set(right_weights))
        if left_weights[ticker] != right_weights[ticker]
    )
    for ticker in weights_added:
        diffs.append(StrategyDiff(
            f"target_weights[{ticker}]", "—", repr(right_weights[ticker])))
    for ticker in weights_removed:
        diffs.append(StrategyDiff(
            f"target_weights[{ticker}]", repr(left_weights[ticker]), "—"))
    for ticker in weights_changed:
        diffs.append(StrategyDiff(
            f"target_weights[{ticker}]",
            repr(left_weights[ticker]),
            repr(right_weights[ticker]),
        ))

    identical = (
        not diffs
        and not universe_added
        and not universe_removed
        and not weights_added
        and not weights_removed
        and not weights_changed
    )
    return StrategyComparison(
        left=_carrier(left),
        right=_carrier(right),
        identical=identical,
        diffs=tuple(diffs),
        universe_added=universe_added,
        universe_removed=universe_removed,
        weights_added=weights_added,
        weights_removed=weights_removed,
        weights_changed=weights_changed,
    )


def _carrier(spec: StrategySpec) -> SavedStrategy:
    """A metadata-free carrier used by ``compare_specs`` (no DB row exists)."""
    stamp = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return SavedStrategy(
        strategy_id=spec.spec_id,
        name=spec.spec_id,
        description="",
        spec=spec,
        created_at=stamp,
        updated_at=stamp,
    )


def compare_strategies(left_id: str, right_id: str, *,
                       repository_path: str | Path | None = None) -> StrategyComparison:
    """Compare two stored definitions by their settings."""
    left = get_strategy(left_id, repository_path=repository_path)
    right = get_strategy(right_id, repository_path=repository_path)
    comparison = compare_specs(left.spec, right.spec)
    return StrategyComparison(
        left=left,
        right=right,
        identical=comparison.identical,
        diffs=comparison.diffs,
        universe_added=comparison.universe_added,
        universe_removed=comparison.universe_removed,
        weights_added=comparison.weights_added,
        weights_removed=comparison.weights_removed,
        weights_changed=comparison.weights_changed,
    )


__all__ = [
    "DESCRIPTION_LIMIT",
    "NAME_LIMIT",
    "SavedStrategy",
    "StrategyComparison",
    "StrategyCorruptError",
    "StrategyDiff",
    "StrategyError",
    "StrategyInUse",
    "StrategyNameConflict",
    "StrategyNotFound",
    "StrategySummary",
    "StrategyVersion",
    "StrategyVersionComparison",
    "compare_specs",
    "compare_strategies",
    "compare_versions",
    "count_runs_for_version",
    "create_strategy",
    "delete_strategy",
    "duplicate_strategy",
    "get_strategy",
    "get_version",
    "list_strategies",
    "list_versions",
    "restore_version",
    "update_strategy",
]
