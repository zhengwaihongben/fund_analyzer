# -*- coding: utf-8 -*-
"""Run a saved strategy version and read its runtime snapshot (G2).

This module is the thin link between the append-only strategy versions
(:mod:`fa.application.strategies`) and the backtest runner: it loads a stored
version, runs it with the version id attached, and exposes the runtime settings
that were frozen inside ``spec_json.runtime`` when the run was persisted.

Nothing here recomputes a run or rewrites history; :func:`run_saved_version`
delegates to :func:`fa.application.backtesting.run_strategy`, and
:func:`runtime_snapshot` only reads the already-persisted JSON.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from fa.application import backtesting
from fa.application import strategies
from fa.backtesting.models import BacktestRun

#: The five runtime keys that ``canonical_spec`` writes into ``spec_json.runtime``.
RUNTIME_KEYS: tuple[str, ...] = (
    "fractional_shares",
    "decision_lag_minutes",
    "execution_lag_sessions",
    "risk_free_rate",
    "costs",
)


def run_saved_version(
    version_id: str,
    *,
    repository_path: Path | str | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> backtesting.BacktestRunResult:
    """Run the spec of one stored version, tagging the run with its version id."""
    version = strategies.get_version(
        version_id, repository_path=repository_path)
    return backtesting.run_strategy(
        version.spec,
        repository_path=repository_path,
        force=force,
        now=now,
        strategy_version_id=version.version_id,
    )


def runtime_snapshot(run: BacktestRun) -> dict[str, object]:
    """Return only the five runtime keys from ``run.spec_json``; ``{}`` if absent.

    The runtime snapshot is already persisted (and protected by the run id)
    inside ``spec_json.runtime``; this accessor never fabricates a value.
    """
    try:
        payload = json.loads(run.spec_json)
    except (TypeError, ValueError):
        return {}
    if not isinstance(payload, Mapping):
        return {}
    runtime = payload.get("runtime")
    if not isinstance(runtime, Mapping):
        return {}
    return {key: runtime[key] for key in RUNTIME_KEYS if key in runtime}


__all__ = [
    "RUNTIME_KEYS",
    "run_saved_version",
    "runtime_snapshot",
]
