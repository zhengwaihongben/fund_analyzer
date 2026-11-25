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
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from fa.application.backtesting import spec_from_json, spec_to_json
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


@dataclass(frozen=True)
class SavedStrategy:
    """A definition plus its bounded metadata."""

    strategy_id: str
    name: str
    description: str
    spec: StrategySpec
    created_at: datetime
    updated_at: datetime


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
def _repository(repository_path: str | Path | None) -> Iterator[Repository]:
    repository = Repository(repository_path)
    try:
        yield repository
    finally:
        repository.close()


def _saved(strategy_id: str, name: str, description: str, spec: StrategySpec,
           created_at: datetime, updated_at: datetime) -> SavedStrategy:
    return SavedStrategy(
        strategy_id=strategy_id,
        name=name,
        description=description,
        spec=spec,
        created_at=created_at,
        updated_at=updated_at,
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
        summaries.append(StrategySummary(
            strategy_id=row["strategy_id"],
            name=row["name"],
            description=row["description"],
            weighting=_WEIGHTING_TEXT[spec.weighting],
            start=spec.start,
            end=spec.end,
            universe_count=len(spec.universe),
            updated_at=row["updated_at"],
        ))
    return summaries


def get_strategy(strategy_id: str, *,
                 repository_path: str | Path | None = None) -> SavedStrategy:
    """Load one definition, raising :class:`StrategyNotFound` when absent."""
    key = str(strategy_id or "").strip()
    with _repository(repository_path) as repository:
        row = repository.load_strategy(key)
    if row is None:
        raise StrategyNotFound(f"找不到策略: {key}")
    spec = _decode(key, row["spec_json"])
    return _saved(key, row["name"], row["description"], spec,
                  row["created_at"], row["updated_at"])


def create_strategy(spec: StrategySpec, name: str, description: str = "", *,
                    repository_path: str | Path | None = None) -> SavedStrategy:
    """Store a new definition under a validated name."""
    clean_name = _normalise_name(name)
    clean_description = _normalise_description(description)
    if not isinstance(spec, StrategySpec):
        raise StrategyError("create_strategy 需要 StrategySpec")
    spec_json = _canonical_json(spec)
    strategy_id = uuid.uuid4().hex
    now = _now()
    try:
        with _repository(repository_path) as repository:
            repository.insert_strategy(
                strategy_id, clean_name, clean_description, spec_json, now, now)
    except StrategyNameTaken as exc:
        raise StrategyNameConflict(str(exc)) from exc
    return _saved(strategy_id, clean_name, clean_description, spec, now, now)


def update_strategy(strategy_id: str, spec: StrategySpec, *, name: str | None = None,
                    description: str | None = None,
                    repository_path: str | Path | None = None) -> SavedStrategy:
    """Replace the spec (and optionally the label) of an existing definition."""
    key = str(strategy_id or "").strip()
    if not isinstance(spec, StrategySpec):
        raise StrategyError("update_strategy 需要 StrategySpec")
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
        try:
            found = repository.update_strategy(
                key, clean_name, clean_description, spec_json, now)
        except StrategyNameTaken as exc:
            raise StrategyNameConflict(str(exc)) from exc
        if not found:
            raise StrategyNotFound(f"找不到策略: {key}")
        created_at = row["created_at"] or now
    return _saved(key, clean_name, clean_description, spec, created_at, now)


def duplicate_strategy(strategy_id: str, new_name: str, *,
                       repository_path: str | Path | None = None) -> SavedStrategy:
    """Copy a definition under a new name; the ``spec_id`` is preserved."""
    source = get_strategy(strategy_id, repository_path=repository_path)
    return create_strategy(
        source.spec, new_name,
        description=source.description,
        repository_path=repository_path,
    )


def delete_strategy(strategy_id: str, *,
                    repository_path: str | Path | None = None) -> None:
    """Delete one definition; saved backtest runs are untouched."""
    key = str(strategy_id or "").strip()
    with _repository(repository_path) as repository:
        if not repository.delete_strategy(key):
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
    "StrategyNameConflict",
    "StrategyNotFound",
    "StrategySummary",
    "compare_specs",
    "compare_strategies",
    "create_strategy",
    "delete_strategy",
    "duplicate_strategy",
    "get_strategy",
    "list_strategies",
    "update_strategy",
]
