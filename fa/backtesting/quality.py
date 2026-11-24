# -*- coding: utf-8 -*-
"""Data-quality summary for one finished backtest (Stage F3).

This module is a **diagnosis**, not an input.  It reads the same
:class:`DataAccess` the engine read and the :class:`EngineResult` the engine
produced, and it never writes anything: not the database, not a file, not the
run's identity.  ``assess_quality()`` therefore cannot change a single trade,
equity point, order event or ``run_id`` — the frozen-baseline tests stay valid.

What it answers, per asset and then overall:

* how many of **that asset's own** sessions had a PIT price at the decision
  instant the engine used (``price_at``, never a range read);
* how many of those sessions had an FX rate (foreign currency only — CNY is
  ``None``, "not applicable", never 100 %);
* for a momentum strategy, how many valid warm-up observations were visible
  against ``window + 1`` required, counted with the engine's own
  :func:`collect_observations` so the two can never disagree;
* how often a position was marked with a stale price, and how many orders were
  skipped **because of data** (a closed venue and a rounding decision are not
  data problems and are excluded).

Grades (F3 §2.1): ``good`` ≥ 0.995, ``warning`` ≥ 0.95, ``poor`` ≥ 0.80,
``invalid`` below.  The overall grade is the worst dimension, downgraded to
``warning`` when stale valuations or data-skipped orders occurred, and forced to
``invalid`` when the data contradicted itself (``BacktestDataIntegrityError``).

A missing or contradictory read never aborts a run that already completed: it
degrades that asset's coverage and, for an integrity error, the whole grade.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any, Sequence

from fa.utils.calendars import calendar_for

from .data_access import (
    BacktestDataIntegrityError,
    BacktestDataMissingError,
    DataAccess,
)
from .engine import EngineResult
from .models import (
    DATA_SKIP_STATUSES,
    QUALITY_GOOD,
    QUALITY_POOR,
    QUALITY_WARNING,
    AssetQuality,
    DataQualityReport,
    StrategySpec,
    Weighting,
    grade_for,
)
from .momentum_observations import collect_observations
from .warmup import plan_warmup, required_sessions, strategy_anchor

#: Worst-to-best ordering, used to pick "the worst dimension".
_GRADE_RANK = {"invalid": 0, "poor": 1, "warning": 2, "good": 3}

_DIMENSION_PREFIX = {
    "price": "price",
    "fx": "fx",
    "momentum": "momentum",
}


def _below_code(dimension: str, coverage: float) -> str | None:
    """The single reason code for a dimension that missed a threshold."""
    if coverage >= QUALITY_GOOD:
        return None
    if coverage < QUALITY_POOR:
        band = "poor"
    elif coverage < QUALITY_WARNING:
        band = "warning"
    else:
        band = "good"
    return f"{dimension}_below_{band}"


def _worst(grades: Sequence[str]) -> str:
    if not grades:
        return "good"
    return min(grades, key=lambda value: _GRADE_RANK[value])


def _asset_sessions(instrument: Any, grid: Sequence[date]) -> list[date]:
    """The sessions of ``instrument``'s **own** venue inside the run."""
    calendar = calendar_for(instrument.market)
    return [session for session in grid if calendar.is_trading_day(session)]


def _read_price(
    data_access: DataAccess,
    instrument: Any,
    sessions: Sequence[date],
    spec: StrategySpec,
    lag_minutes: int,
) -> tuple[int, bool]:
    """``(priced_sessions, integrity_error_seen)`` using the engine's query."""
    from .runner import decision_instant

    priced = 0
    integrity = False
    for session in sessions:
        instant = decision_instant(spec, session, lag_minutes=lag_minutes)
        try:
            data_access.price_at(instrument, instant, session)
        except BacktestDataIntegrityError:
            integrity = True
            continue
        except BacktestDataMissingError:
            continue
        priced += 1
    return priced, integrity


def _read_fx(
    data_access: DataAccess,
    instrument: Any,
    sessions: Sequence[date],
    spec: StrategySpec,
    lag_minutes: int,
    *,
    needs_fx: bool,
) -> tuple[int, int, bool]:
    """``(fx_sessions, covered, integrity)``; ``(0, 0, …)`` for the CNY base."""
    from .runner import decision_instant

    if not needs_fx:
        return 0, 0, False
    covered = 0
    integrity = False
    for session in sessions:
        instant = decision_instant(spec, session, lag_minutes=lag_minutes)
        try:
            entry = data_access.fx_rate(instrument.currency, instant, session)
        except BacktestDataIntegrityError:
            integrity = True
            continue
        if entry is not None and entry[0] is not None:
            covered += 1
    return len(sessions), covered, integrity


def _read_momentum(
    data_access: DataAccess,
    instrument: Any,
    spec: StrategySpec,
    result: EngineResult,
    grid: Sequence[date],
    lag_minutes: int,
) -> tuple[int | None, int | None, bool]:
    """``(required, visible, integrity)`` for a momentum strategy."""
    from .runner import decision_instant

    required = required_sessions(spec)
    if spec.weighting is not Weighting.MOMENTUM or required <= 0:
        return None, None, False
    decision_session = result.rebalances[0].session if result.rebalances else grid[0]
    anchor = strategy_anchor(spec)
    plan = plan_warmup(spec, instrument, anchor=anchor)
    if plan.warmup_start is None:
        return required, 0, False
    try:
        series = data_access.prices(
            instrument,
            decision_instant(spec, decision_session, lag_minutes=lag_minutes),
            start=plan.warmup_start,
            end=decision_session,
        )
    except BacktestDataIntegrityError:
        return required, 0, True
    except BacktestDataMissingError:
        return required, 0, False
    observations = collect_observations(
        instrument,
        series.points,
        session=decision_session,
        calendar=calendar_for(instrument.market),
    )
    return required, observations.count, False


def assess_quality(
    spec: StrategySpec,
    *,
    data_access: DataAccess,
    grid: Sequence[date],
    result: EngineResult,
    lag_minutes: int,
) -> DataQualityReport:
    """Summarise data coverage for a completed run (F3 §3).

    Pure read: the same ``price_at`` / ``fx_rate`` / ``prices`` calls the engine
    made, at the same decision instants.  Never calls the repository directly and
    never writes.
    """
    if not isinstance(spec, StrategySpec):
        raise TypeError(f"spec 必須是 StrategySpec: {spec!r}")
    if not isinstance(data_access, DataAccess):
        raise TypeError(f"data_access 必須是 DataAccess: {data_access!r}")
    if not isinstance(result, EngineResult):
        raise TypeError(f"result 必須是 EngineResult: {result!r}")
    if lag_minutes < 0:
        raise ValueError(f"lag_minutes 不可為負數: {lag_minutes!r}")
    if not grid:
        raise ValueError("grid 不可為空")

    stale = Counter(ticker for ticker, _ in result.stale_valuations)
    base = str(spec.base_currency or "").strip().upper()
    integrity_seen = False
    assets: list[AssetQuality] = []

    for instrument in spec.universe:
        sessions = _asset_sessions(instrument, grid)
        priced, price_integrity = _read_price(
            data_access, instrument, sessions, spec, lag_minutes)
        needs_fx = str(instrument.currency or "").strip().upper() != base
        fx_sessions, fx_covered, fx_integrity = _read_fx(
            data_access, instrument, sessions, spec, lag_minutes, needs_fx=needs_fx)
        required, visible, momentum_integrity = _read_momentum(
            data_access, instrument, spec, result, grid, lag_minutes)
        integrity_seen = integrity_seen or (
            price_integrity or fx_integrity or momentum_integrity)

        total = len(sessions)
        price_coverage = priced / total if total else 0.0
        fx_coverage = fx_covered / fx_sessions if fx_sessions else None
        momentum_coverage = (
            min(1.0, visible / required) if required and visible is not None else None)

        excluded: str | None = None
        if total == 0:
            excluded = "no_pit_price"
        elif required is not None and visible is not None and visible < required:
            excluded = "insufficient_momentum_history"
        elif priced == 0:
            excluded = "no_pit_price"

        assets.append(AssetQuality(
            ticker=instrument.ticker,
            market=instrument.market,
            currency=instrument.currency,
            sessions=total,
            priced_sessions=priced,
            fx_sessions=fx_sessions,
            fx_covered_sessions=fx_covered,
            momentum_required=required,
            momentum_visible=visible,
            stale_valuations=int(stale.get(instrument.ticker, 0)),
            excluded_reason=excluded,
            price_coverage=price_coverage,
            fx_coverage=fx_coverage,
            momentum_coverage=momentum_coverage,
        ))

    price_coverage = min(item.price_coverage for item in assets)
    fx_values = [item.fx_coverage for item in assets if item.fx_coverage is not None]
    fx_coverage = min(fx_values) if fx_values else None
    momentum_items = [item for item in assets if item.momentum_required]
    if momentum_items:
        visible_sum = sum(min(item.momentum_visible or 0, item.momentum_required or 0)
                          for item in momentum_items)
        required_sum = sum(item.momentum_required or 0 for item in momentum_items)
        momentum_coverage = min(1.0, visible_sum / required_sum) if required_sum else None
    else:
        momentum_coverage = None

    grades = [grade_for(price_coverage)]
    if fx_coverage is not None:
        grades.append(grade_for(fx_coverage))
    if momentum_coverage is not None:
        grades.append(grade_for(momentum_coverage))
    overall = _worst(grades)

    skipped = Counter(order.status for order in result.orders
                      if order.status in DATA_SKIP_STATUSES)
    stale_total = int(sum(item.stale_valuations for item in assets))
    if overall in ("good", "warning") and (stale_total > 0 or skipped):
        overall = "warning"
    if integrity_seen:
        overall = "invalid"

    components = [price_coverage]
    if fx_coverage is not None:
        components.append(fx_coverage)
    if momentum_coverage is not None:
        components.append(momentum_coverage)
    score = round(100.0 * min(components), 1)

    reasons: list[str] = []
    for dimension, coverage in (("price", price_coverage),
                                ("fx", fx_coverage),
                                ("momentum", momentum_coverage)):
        if coverage is None:
            continue
        code = _below_code(dimension, coverage)
        if code:
            reasons.append(code)
    if stale_total > 0:
        reasons.append("stale_valuations_present")
    if skipped:
        reasons.append("data_orders_skipped")
    if any(item.excluded_reason == "insufficient_momentum_history" for item in assets):
        reasons.append("momentum_assets_excluded")
    if any(item.excluded_reason == "no_pit_price" for item in assets):
        reasons.append("no_pit_price")
    if integrity_seen:
        reasons.append("data_integrity_error")

    return DataQualityReport(
        grade=overall,
        score=score,
        price_coverage=price_coverage,
        fx_coverage=fx_coverage,
        momentum_coverage=momentum_coverage,
        assets=tuple(assets),
        excluded_assets=tuple(item.ticker for item in assets
                              if item.excluded_reason is not None),
        stale_valuations=stale_total,
        skipped_orders=dict(skipped),
        reasons=tuple(reasons),
    )


__all__ = ["assess_quality"]
