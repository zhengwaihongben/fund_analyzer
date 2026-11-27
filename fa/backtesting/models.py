# -*- coding: utf-8 -*-
"""Frozen dataclasses for the V2.3.2 strategy backtest (Stage B).

This module is deliberately inert: no I/O, no SQL, no clock.  It defines the
vocabulary the engine (Stage C) and the runner (Stage D) share, and it rejects
impossible specifications early so a partial spec can never reach a simulation.

The validation rules follow ``docs/technical_specification/V2/10_v232_backtest_engine.md``
§4.1: ``universe`` is non-empty and unique, fixed weights sum to one within
``1e-6``, a momentum window needs at least 20 sessions, the rebalance anchor
matches the frequency, the base currency is CNY and ``initial_capital`` is an
explicit positive number.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import Enum
from math import isfinite
from types import MappingProxyType
from typing import Any, Mapping

#: Tolerance for a fixed-weight portfolio to count as fully invested.
WEIGHT_TOLERANCE = 1e-6

#: Smallest momentum lookback the specification allows; below this the signal
#: is noise rather than momentum.
MIN_MOMENTUM_WINDOW = 20


class BacktestSpecError(ValueError):
    """Raised when a :class:`StrategySpec` cannot be simulated as written."""


def _require_finite(value: Any, label: str) -> float:
    """Coerce ``value`` to ``float`` and reject NaN/inf.

    ``NaN < 0`` is ``False``, so the sign checks alone would let a NaN or an
    infinity into the simulation and poison every downstream total.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BacktestSpecError(f"{label} 必須是數值: {value!r}") from None
    if not isfinite(number):
        raise BacktestSpecError(f"{label} 必須是有限數值（不可為 NaN/Infinity）: {value!r}")
    return number


class Weighting(str, Enum):
    """How target weights are produced on a rebalance date."""

    EQUAL = "equal"
    FIXED = "fixed"
    MOMENTUM = "momentum"


class RebalanceFrequency(str, Enum):
    """How often the portfolio is allowed to rebalance."""

    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"


@dataclass(frozen=True)
class Instrument:
    """One tradable line: ticker, venue and quote currency.

    ``currency`` is the currency the price is quoted in, never the base
    currency: CNY is where the portfolio is measured, not something it holds.
    """

    ticker: str
    market: str
    currency: str

    def __post_init__(self) -> None:
        ticker = str(self.ticker or "").strip().upper()
        market = str(self.market or "").strip().upper()
        currency = str(self.currency or "").strip().upper()
        if not ticker:
            raise BacktestSpecError("Instrument.ticker 不可為空")
        if not market:
            raise BacktestSpecError(
                f"Instrument({ticker}) 需要明確的交易所市場；"
                "空值會讓市場一致性檢查失效（fail-open）")
        if not currency:
            raise BacktestSpecError(f"Instrument({ticker}) 需要明確的計價貨幣")
        if currency == "CNY":
            raise BacktestSpecError(
                f"Instrument({ticker}) 不可用 CNY：人民幣是計價基準，不是持倉幣別")
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "market", market)
        object.__setattr__(self, "currency", currency)

    @property
    def needs_fx(self) -> bool:
        """Whether valuing this instrument requires an FX rate."""
        return self.currency != "CNY"


@dataclass(frozen=True)
class RebalanceRule:
    """Frequency plus the anchor that decides *which* session rebalances.

    * ``daily`` — no anchor.
    * ``weekly`` — ``anchor`` is a weekday, ``0`` (Monday) to ``4`` (Friday).
    * ``monthly`` / ``quarterly`` — ``anchor`` is a day of the month, ``1``–``31``;
      when the month is shorter the last session on or before it is used.
    """

    frequency: RebalanceFrequency = RebalanceFrequency.MONTHLY
    anchor: int | None = 1

    def __post_init__(self) -> None:
        frequency = RebalanceFrequency(self.frequency)
        object.__setattr__(self, "frequency", frequency)
        if frequency is RebalanceFrequency.DAILY:
            object.__setattr__(self, "anchor", None)
            return
        if self.anchor is None:
            raise BacktestSpecError(f"{frequency.value} 調倉需要 anchor")
        anchor = int(self.anchor)
        if frequency is RebalanceFrequency.WEEKLY:
            if not 0 <= anchor <= 4:
                raise BacktestSpecError(
                    f"weekly 的 anchor 必須是 0–4（週一至週五）: {anchor}")
        elif frequency in (RebalanceFrequency.MONTHLY, RebalanceFrequency.QUARTERLY):
            if not 1 <= anchor <= 31:
                raise BacktestSpecError(
                    f"{frequency.value} 的 anchor 必須是 1–31（每月第幾天）: {anchor}")
        object.__setattr__(self, "anchor", anchor)


@dataclass(frozen=True)
class CostModel:
    """Trading costs, all in the base currency unless stated per side.

    ``commission_rate`` is proportional to the gross notional with
    ``min_commission`` as a floor per trade; ``slippage_bps`` widens the fill
    against the trade; ``fx_spread_bps`` is charged only on the currency
    conversion part of a foreign trade.
    """

    commission_rate: float = 0.0005
    min_commission: float = 0.0
    slippage_bps: float = 10.0
    fx_spread_bps: float = 20.0

    def __post_init__(self) -> None:
        for name in ("commission_rate", "min_commission", "slippage_bps", "fx_spread_bps"):
            value = _require_finite(getattr(self, name), "CostModel." + name)
            if not value >= 0.0:
                raise BacktestSpecError(f"CostModel.{name} 不可為負數: {value!r}")
            object.__setattr__(self, name, value)
        if self.commission_rate > 0.1:
            raise BacktestSpecError(
                f"CostModel.commission_rate 不合理（>10%）: {self.commission_rate!r}")
        if self.slippage_bps > 1_000.0 or self.fx_spread_bps > 1_000.0:
            raise BacktestSpecError("CostModel 的 bps 值不可超過 1000（= 10%）")


#: The "costs were not specified" sentinel (review P2).  It is a real
#: :class:`CostModel`, so every consumer can read it directly, but the runner
#: compares by identity: only this exact instance means "let the environment
#: decide"; ``CostModel()`` passed by the caller is an explicit choice.
COST_MODEL_DEFAULT = CostModel()


@dataclass(frozen=True)
class StrategySpec:
    """A complete, validated strategy definition.

    Every field participates in the canonical JSON used for ``run_id``; there
    are therefore **no defaults** for the fields that change results —
    ``initial_capital`` in particular must be supplied explicitly (see §4.4).

    ``costs`` defaults to the module-level :data:`COST_MODEL_DEFAULT` sentinel
    instance.  The runner tells "the caller said nothing" apart from "the caller
    explicitly asked for the default costs" by identity, so an explicit
    ``CostModel()`` wins over the environment defaults (review P2) while an
    omitted one lets ``FA_BACKTEST_*`` apply.
    """

    spec_id: str
    universe: tuple[Instrument, ...]
    weighting: Weighting
    start: date
    end: date
    initial_capital: float
    rebalance: RebalanceRule = field(default_factory=RebalanceRule)
    target_weights: Mapping[str, float] = field(default_factory=dict)
    momentum_window: int | None = None
    drift_threshold: float = 0.02
    base_currency: str = "CNY"
    benchmark: str | None = None
    costs: CostModel = field(default=COST_MODEL_DEFAULT)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        spec_id = str(self.spec_id or "").strip()
        if not spec_id:
            raise BacktestSpecError("StrategySpec.spec_id 不可為空")
        object.__setattr__(self, "spec_id", spec_id)

        weighting = Weighting(self.weighting)
        object.__setattr__(self, "weighting", weighting)

        universe = tuple(self.universe or ())
        if not universe:
            raise BacktestSpecError("StrategySpec.universe 不可為空")
        tickers = [instrument.ticker for instrument in universe]
        if len(set(tickers)) != len(tickers):
            duplicates = sorted({t for t in tickers if tickers.count(t) > 1})
            raise BacktestSpecError(
                "StrategySpec.universe 有重複的 ticker: " + ", ".join(duplicates))
        object.__setattr__(self, "universe", universe)

        if not isinstance(self.start, date) or not isinstance(self.end, date):
            raise BacktestSpecError("StrategySpec.start/end 必須是 date")
        if self.start > self.end:
            raise BacktestSpecError(
                f"StrategySpec.start ({self.start}) 不可晚於 end ({self.end})")

        capital = _require_finite(self.initial_capital, "StrategySpec.initial_capital")
        if not capital > 0.0:
            raise BacktestSpecError(
                f"StrategySpec.initial_capital 必須大於零: {capital!r}")
        object.__setattr__(self, "initial_capital", capital)

        base = str(self.base_currency or "").strip().upper()
        if base != "CNY":
            raise BacktestSpecError(
                f"V2.3.2 只支援 CNY 計價基準，收到 {self.base_currency!r}")
        object.__setattr__(self, "base_currency", base)

        drift = _require_finite(self.drift_threshold, "StrategySpec.drift_threshold")
        if not 0.0 <= drift <= 1.0:
            raise BacktestSpecError(
                f"StrategySpec.drift_threshold 必須在 0–1: {drift!r}")
        object.__setattr__(self, "drift_threshold", drift)

        object.__setattr__(self, "rebalance", _as_rule(self.rebalance))
        object.__setattr__(self, "costs", _as_costs(self.costs))

        benchmark = self.benchmark
        if benchmark is not None:
            benchmark = str(benchmark).strip().upper() or None
        object.__setattr__(self, "benchmark", benchmark)

        self._validate_weighting(tickers)

    # -- validation helpers ---------------------------------------------------
    def _validate_weighting(self, tickers: list[str]) -> None:
        weighting = self.weighting
        if weighting is Weighting.FIXED:
            weights = {str(k).strip().upper(): float(v)
                       for k, v in dict(self.target_weights or {}).items()}
            unknown = sorted(set(weights) - set(tickers))
            missing = sorted(set(tickers) - set(weights))
            if unknown:
                raise BacktestSpecError(
                    "target_weights 含 universe 以外的 ticker: " + ", ".join(unknown))
            if missing:
                raise BacktestSpecError(
                    "fixed 權重缺少 ticker: " + ", ".join(missing))
            total = sum(weights.values())
            if abs(total - 1.0) > WEIGHT_TOLERANCE:
                raise BacktestSpecError(
                    f"fixed 權重必須合計為 1（誤差 ≤ {WEIGHT_TOLERANCE:g}），目前為 {total!r}")
            for ticker, weight in weights.items():
                if not weight >= 0.0:
                    raise BacktestSpecError(
                        f"target_weights[{ticker}] 不可為負數: {weight!r}")
            object.__setattr__(self, "target_weights", MappingProxyType(weights))
            object.__setattr__(self, "momentum_window", None)
            return
        if dict(self.target_weights or {}):
            raise BacktestSpecError(
                f"{weighting.value} 權重由規則決定，不可同時提供 target_weights")
        object.__setattr__(self, "target_weights", MappingProxyType({}))
        if weighting is Weighting.MOMENTUM:
            window = self.momentum_window
            if window is None:
                raise BacktestSpecError("momentum 權重需要 momentum_window")
            window = int(window)
            if window < MIN_MOMENTUM_WINDOW:
                raise BacktestSpecError(
                    f"momentum_window 至少 {MIN_MOMENTUM_WINDOW} 個 sessions: {window}")
            object.__setattr__(self, "momentum_window", window)
        else:
            object.__setattr__(self, "momentum_window", None)

    # -- reporting ------------------------------------------------------------
    def warnings(self) -> list[str]:
        """Non-fatal remarks a caller may want to surface before a long run."""
        remarks: list[str] = []
        span_days = (self.end - self.start).days
        if span_days < 730:
            remarks.append(
                f"回測期間只有 {span_days} 天（不足兩年），年化指標會非常不穩定")
        if self.drift_threshold == 0.0:
            remarks.append("drift_threshold=0：每次調倉都會重算，成本會偏高")
        if self.costs.min_commission > 0 and self.initial_capital < self.costs.min_commission * 10:
            remarks.append(
                "初始資金相對最低佣金偏低，小額交易會被最低佣金主導")
        return remarks

    def instruments_by_ticker(self) -> dict[str, Instrument]:
        return {instrument.ticker: instrument for instrument in self.universe}


def _as_rule(value: Any) -> RebalanceRule:
    if isinstance(value, RebalanceRule):
        return value
    if isinstance(value, RebalanceFrequency) or isinstance(value, str):
        return RebalanceRule(frequency=value)
    raise BacktestSpecError(f"rebalance 必須是 RebalanceRule: {value!r}")


def _as_costs(value: Any) -> CostModel:
    if isinstance(value, CostModel):
        return value
    if isinstance(value, Mapping):
        return CostModel(**dict(value))
    raise BacktestSpecError(f"costs 必須是 CostModel: {value!r}")


@dataclass(frozen=True)
class Position:
    """A holding at one point in time."""

    ticker: str
    quantity: float
    price: float
    market_value_base: float

    def __post_init__(self) -> None:
        quantity = _require_finite(self.quantity, "Position.quantity")
        price = _require_finite(self.price, "Position.price")
        market_value = _require_finite(self.market_value_base, "Position.market_value_base")
        if not quantity >= 0.0:
            raise BacktestSpecError(
                f"Position({self.ticker}) 數量不可為負數（本引擎不做放空）")
        if not price >= 0.0:
            raise BacktestSpecError(f"Position({self.ticker}).price 不可為負數")
        if not market_value >= 0.0:
            raise BacktestSpecError(
                f"Position({self.ticker}).market_value_base 不可為負數")
        object.__setattr__(self, "quantity", quantity)
        object.__setattr__(self, "price", price)
        object.__setattr__(self, "market_value_base", market_value)


@dataclass(frozen=True)
class Trade:
    """One executed trade, priced in both local currency and the base."""

    session: date
    ticker: str
    side: str
    quantity: float
    price_local: float
    price_source: str
    fx_rate: float | None
    fx_source: str | None
    gross_base: float
    commission_base: float
    slippage_base: float
    fx_spread_base: float
    net_base: float
    reason: str = ""

    def __post_init__(self) -> None:
        side = str(self.side or "").strip().lower()
        if side not in ("buy", "sell"):
            raise BacktestSpecError(f"Trade.side 必須是 buy/sell: {self.side!r}")
        object.__setattr__(self, "side", side)
        quantity = _require_finite(self.quantity, "Trade.quantity")
        if not quantity > 0.0:
            raise BacktestSpecError(f"Trade({self.ticker}).quantity 必須大於零")
        object.__setattr__(self, "quantity", quantity)
        for name in ("price_local", "gross_base", "commission_base",
                     "slippage_base", "fx_spread_base", "net_base"):
            object.__setattr__(self, name, _require_finite(getattr(self, name), "Trade." + name))
        if self.fx_rate is not None:
            object.__setattr__(self, "fx_rate", _require_finite(self.fx_rate, "Trade.fx_rate"))
        for name in ("gross_base", "commission_base", "slippage_base",
                     "fx_spread_base", "net_base"):
            if getattr(self, name) < 0.0:
                raise BacktestSpecError(f"Trade.{name} 不可為負數")

    @property
    def total_costs_base(self) -> float:
        return self.commission_base + self.slippage_base + self.fx_spread_base


#: Every state a rebalance decision can end in (F2 §2.1).
REBALANCE_EVENT_STATUSES = frozenset({
    "executed",
    "scheduled",
    "skipped_below_drift",
    "skipped_no_decision",
    "skipped_end_of_grid",
})

#: Every state an attempted order can end in (F2 §2.2).
ORDER_EVENT_STATUSES = frozenset({
    "executed",
    "reduced_by_cash",
    "skipped_market_closed",
    "skipped_missing_price",
    "skipped_missing_fx",
    "skipped_invalid_price",
    "skipped_zero_quantity",
    "skipped_costs_exceed",
    "skipped_cash_rounding",
})

#: Statuses whose order actually changed the position.
EXECUTED_ORDER_STATUSES = frozenset({"executed", "reduced_by_cash"})


def _optional_finite(value: Any, label: str) -> float | None:
    """``None`` passes through; anything else must be a finite float."""
    if value is None:
        return None
    return _require_finite(value, label)


def _require_date(value: Any, label: str) -> date:
    # ``datetime`` is a ``date`` subclass: a timestamp here would silently
    # compare equal to the wrong session, so reject it explicitly.
    if isinstance(value, datetime) or not isinstance(value, date):
        raise BacktestSpecError(f"{label} 必須是 date: {value!r}")
    return value


@dataclass(frozen=True)
class RebalanceEvent:
    """One evaluated rebalance session (F2 §2.1).

    Exactly one event exists per evaluated session, including the ones where
    nothing was traded: the point is to explain *why* a rebalance did not
    happen, which the trade list alone can never show.
    """

    session: date
    status: str
    execution_session: date | None = None
    decision_instant: datetime | None = None
    equity_base: float | None = None
    cash_base: float | None = None
    drift: float | None = None
    target_weights: Mapping[str, float] = field(default_factory=dict)
    orders_attempted: int = 0
    orders_executed: int = 0
    orders_skipped: int = 0
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "session", _require_date(self.session, "RebalanceEvent.session"))
        status = str(self.status or "").strip().lower()
        if status not in REBALANCE_EVENT_STATUSES:
            raise BacktestSpecError(f"RebalanceEvent.status 不合法: {self.status!r}")
        object.__setattr__(self, "status", status)
        if self.execution_session is not None:
            object.__setattr__(self, "execution_session",
                               _require_date(self.execution_session,
                                             "RebalanceEvent.execution_session"))
        if self.decision_instant is not None:
            if not isinstance(self.decision_instant, datetime) or self.decision_instant.tzinfo is None:
                raise BacktestSpecError(
                    "RebalanceEvent.decision_instant 必須是帶時區的 datetime")
        for name in ("equity_base", "cash_base", "drift"):
            object.__setattr__(self, name, _optional_finite(getattr(self, name),
                                                           "RebalanceEvent." + name))
        weights: dict[str, float] = {}
        for ticker, weight in dict(self.target_weights or {}).items():
            key = str(ticker or "").strip()
            if not key:
                raise BacktestSpecError("RebalanceEvent.target_weights 的 ticker 不可為空")
            weights[key] = _require_finite(weight, "RebalanceEvent.target_weights")
        object.__setattr__(self, "target_weights", MappingProxyType(weights))
        for name in ("orders_attempted", "orders_executed", "orders_skipped"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise BacktestSpecError(
                    f"RebalanceEvent.{name} 必須是非負整數: {value!r}")
        object.__setattr__(self, "note", str(self.note or ""))


@dataclass(frozen=True)
class OrderEvent:
    """One attempted order, including the ones that were never filled (F2 §2.2).

    ``delta == 0`` produces no event: there was no order to explain.
    """

    session: date
    ticker: str
    side: str
    status: str
    target_weight: float | None = None
    target_value_base: float | None = None
    delta_value_base: float | None = None
    requested_quantity: float | None = None
    executed_quantity: float = 0.0
    price_local: float | None = None
    price_source: str | None = None
    fx_rate: float | None = None
    fx_source: str | None = None
    gross_base: float = 0.0
    costs_base: float = 0.0
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "session", _require_date(self.session, "OrderEvent.session"))
        ticker = str(self.ticker or "").strip()
        if not ticker:
            raise BacktestSpecError("OrderEvent.ticker 不可為空")
        object.__setattr__(self, "ticker", ticker)
        side = str(self.side or "").strip().lower()
        if side not in ("buy", "sell", ""):
            raise BacktestSpecError(f"OrderEvent.side 必須是 buy/sell/空: {self.side!r}")
        object.__setattr__(self, "side", side)
        status = str(self.status or "").strip().lower()
        if status not in ORDER_EVENT_STATUSES:
            raise BacktestSpecError(f"OrderEvent.status 不合法: {self.status!r}")
        object.__setattr__(self, "status", status)
        for name in ("target_weight", "target_value_base", "delta_value_base",
                     "requested_quantity", "price_local", "fx_rate"):
            object.__setattr__(self, name, _optional_finite(getattr(self, name),
                                                           "OrderEvent." + name))
        executed = _require_finite(self.executed_quantity, "OrderEvent.executed_quantity")
        if executed < 0.0:
            raise BacktestSpecError("OrderEvent.executed_quantity 不可為負數")
        if status in EXECUTED_ORDER_STATUSES:
            if not executed > 0.0:
                raise BacktestSpecError(
                    f"OrderEvent({status}).executed_quantity 必須大於零")
        elif executed != 0.0:
            raise BacktestSpecError(
                f"OrderEvent({status}).executed_quantity 必須是零")
        object.__setattr__(self, "executed_quantity", executed)
        for name in ("gross_base", "costs_base"):
            value = _require_finite(getattr(self, name), "OrderEvent." + name)
            if value < 0.0:
                raise BacktestSpecError(f"OrderEvent.{name} 不可為負數")
            object.__setattr__(self, name, value)
        for name in ("price_source", "fx_source"):
            raw = getattr(self, name)
            object.__setattr__(self, name, None if raw is None else str(raw))
        object.__setattr__(self, "note", str(self.note or ""))


# --- F3 data-quality vocabulary ---------------------------------------------
#: Grades, worst first: ``invalid`` < ``poor`` < ``warning`` < ``good``.
QUALITY_GRADES = ("good", "warning", "poor", "invalid")

#: Coverage thresholds for the grades above (F3 §2.1).  They are deliberately
#: strict: 99.5 % means "under one missing session in 200".
QUALITY_GOOD = 0.995
QUALITY_WARNING = 0.95
QUALITY_POOR = 0.80

#: Order statuses caused by data (F3 §3.6).  A closed venue or a whole-share
#: rounding is not a data-quality problem and is excluded.
DATA_SKIP_STATUSES = (
    "skipped_missing_price",
    "skipped_missing_fx",
    "skipped_invalid_price",
)

#: Fixed reason codes, in reporting order (F3 §2.3).  GUI and report never parse
#: text, so a typo here is caught by validation instead of silently disappearing.
QUALITY_REASONS = (
    "price_below_good", "price_below_warning", "price_below_poor",
    "fx_below_good", "fx_below_warning", "fx_below_poor",
    "momentum_below_good", "momentum_below_warning", "momentum_below_poor",
    "stale_valuations_present",
    "data_orders_skipped",
    "momentum_assets_excluded",
    "no_pit_price",
    "data_integrity_error",
)

EXCLUDED_REASONS = ("insufficient_momentum_history", "no_pit_price")


def grade_for(coverage: float) -> str:
    """Map a 0..1 coverage to its grade (F3 §2.1)."""
    value = _require_finite(coverage, "coverage")
    if value < 0.0 or value > 1.0:
        raise BacktestSpecError(f"coverage 必須介於 0 與 1: {coverage!r}")
    if value >= QUALITY_GOOD:
        return "good"
    if value >= QUALITY_WARNING:
        return "warning"
    if value >= QUALITY_POOR:
        return "poor"
    return "invalid"


def _coverage(value: Any, label: str) -> float:
    """A finite coverage ratio in ``[0, 1]``."""
    number = _require_finite(value, label)
    if number < 0.0 or number > 1.0:
        raise BacktestSpecError(f"{label} 必須介於 0 與 1: {value!r}")
    return number


def _count(value: Any, label: str) -> int:
    """A non-negative integer count (``bool`` is not a count)."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise BacktestSpecError(f"{label} 必須是非負整數: {value!r}")
    return value


@dataclass(frozen=True)
class AssetQuality:
    """One asset's data coverage over the run (F3 §2.2).

    ``sessions`` is the instrument's **own** market's session count inside the
    run, never the union grid: an instrument is not missing a price on a day its
    venue is closed.  ``fx_coverage`` is ``None`` for a CNY-denominated asset —
    "not applicable" must never be rendered as "100 %".
    """

    ticker: str
    market: str
    currency: str
    sessions: int
    priced_sessions: int
    fx_sessions: int
    fx_covered_sessions: int
    momentum_required: int | None = None
    momentum_visible: int | None = None
    stale_valuations: int = 0
    excluded_reason: str | None = None
    price_coverage: float = 0.0
    fx_coverage: float | None = None
    momentum_coverage: float | None = None

    def __post_init__(self) -> None:
        ticker = str(self.ticker or "").strip()
        if not ticker:
            raise BacktestSpecError("AssetQuality.ticker 不可為空")
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "market", str(self.market or ""))
        object.__setattr__(self, "currency", str(self.currency or "").strip().upper())
        sessions = _count(self.sessions, "AssetQuality.sessions")
        priced = _count(self.priced_sessions, "AssetQuality.priced_sessions")
        fx_sessions = _count(self.fx_sessions, "AssetQuality.fx_sessions")
        fx_covered = _count(self.fx_covered_sessions, "AssetQuality.fx_covered_sessions")
        if priced > sessions:
            raise BacktestSpecError(
                "AssetQuality.priced_sessions 不可大於 sessions")
        if fx_covered > fx_sessions:
            raise BacktestSpecError(
                "AssetQuality.fx_covered_sessions 不可大於 fx_sessions")
        object.__setattr__(self, "sessions", sessions)
        object.__setattr__(self, "priced_sessions", priced)
        object.__setattr__(self, "fx_sessions", fx_sessions)
        object.__setattr__(self, "fx_covered_sessions", fx_covered)
        expected_price = priced / sessions if sessions else 0.0
        price_coverage = _coverage(self.price_coverage, "AssetQuality.price_coverage")
        if abs(price_coverage - expected_price) > 1e-12:
            raise BacktestSpecError(
                "AssetQuality.price_coverage 與 priced_sessions/sessions 不一致: "
                f"{price_coverage!r} != {expected_price!r}")
        object.__setattr__(self, "price_coverage", price_coverage)
        if fx_sessions:
            if self.fx_coverage is None:
                raise BacktestSpecError(
                    "AssetQuality.fx_coverage 在有 FX 交易日時不可為 None")
            expected_fx = fx_covered / fx_sessions
            fx_coverage = _coverage(self.fx_coverage, "AssetQuality.fx_coverage")
            if abs(fx_coverage - expected_fx) > 1e-12:
                raise BacktestSpecError(
                    "AssetQuality.fx_coverage 與 fx_covered_sessions/fx_sessions 不一致: "
                    f"{fx_coverage!r} != {expected_fx!r}")
            object.__setattr__(self, "fx_coverage", fx_coverage)
        else:
            if self.fx_coverage is not None:
                raise BacktestSpecError(
                    "AssetQuality.fx_coverage 必須是 None（此資產不需要 FX）")
        required, visible = self.momentum_required, self.momentum_visible
        if (required is None) != (visible is None):
            raise BacktestSpecError(
                "AssetQuality.momentum_required 與 momentum_visible 必須同時為 None"
                " 或同時為整數")
        if required is not None:
            required = _count(required, "AssetQuality.momentum_required")
            visible = _count(visible, "AssetQuality.momentum_visible")
            if required <= 0:
                raise BacktestSpecError(
                    "AssetQuality.momentum_required 必須大於零")
            expected_momentum = min(1.0, visible / required)
            if self.momentum_coverage is None:
                raise BacktestSpecError(
                    "AssetQuality.momentum_coverage 在動能策略中不可為 None")
            momentum_coverage = _coverage(
                self.momentum_coverage, "AssetQuality.momentum_coverage")
            if abs(momentum_coverage - expected_momentum) > 1e-12:
                raise BacktestSpecError(
                    "AssetQuality.momentum_coverage 與 visible/required 不一致: "
                    f"{momentum_coverage!r} != {expected_momentum!r}")
        else:
            if self.momentum_coverage is not None:
                raise BacktestSpecError(
                    "AssetQuality.momentum_coverage 必須是 None（非動能策略）")
            momentum_coverage = None
        object.__setattr__(self, "momentum_required", required)
        object.__setattr__(self, "momentum_visible", visible)
        object.__setattr__(self, "momentum_coverage", momentum_coverage)
        object.__setattr__(self, "stale_valuations",
                           _count(self.stale_valuations, "AssetQuality.stale_valuations"))
        reason = self.excluded_reason
        if reason is None:
            object.__setattr__(self, "excluded_reason", None)
        else:
            text = str(reason).strip()
            if text not in EXCLUDED_REASONS:
                raise BacktestSpecError(
                    f"AssetQuality.excluded_reason 不合法: {reason!r}")
            object.__setattr__(self, "excluded_reason", text)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "market": self.market,
            "currency": self.currency,
            "sessions": self.sessions,
            "priced_sessions": self.priced_sessions,
            "fx_sessions": self.fx_sessions,
            "fx_covered_sessions": self.fx_covered_sessions,
            "momentum_required": self.momentum_required,
            "momentum_visible": self.momentum_visible,
            "stale_valuations": self.stale_valuations,
            "excluded_reason": self.excluded_reason,
            "price_coverage": self.price_coverage,
            "fx_coverage": self.fx_coverage,
            "momentum_coverage": self.momentum_coverage,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "AssetQuality":
        return cls(
            ticker=payload["ticker"],
            market=payload["market"],
            currency=payload["currency"],
            sessions=payload["sessions"],
            priced_sessions=payload["priced_sessions"],
            fx_sessions=payload["fx_sessions"],
            fx_covered_sessions=payload["fx_covered_sessions"],
            momentum_required=payload.get("momentum_required"),
            momentum_visible=payload.get("momentum_visible"),
            stale_valuations=payload.get("stale_valuations", 0),
            excluded_reason=payload.get("excluded_reason"),
            price_coverage=payload["price_coverage"],
            fx_coverage=payload.get("fx_coverage"),
            momentum_coverage=payload.get("momentum_coverage"),
        )


#: Serialised quality reports carry a version so a future format can be rejected
#: explicitly instead of being misread (F3 §4.1).
QUALITY_REPORT_VERSION = 1


@dataclass(frozen=True)
class DataQualityReport:
    """The run's overall data-quality summary (F3 §2.3).

    ``grade`` is the worst coverage grade, downgraded to ``warning`` when data
    caused stale valuations or skipped orders, and to ``invalid`` on an integrity
    error.  ``score`` is the worst non-``None`` coverage as a percentage.
    """

    grade: str
    score: float
    price_coverage: float
    fx_coverage: float | None
    momentum_coverage: float | None
    assets: tuple[AssetQuality, ...]
    excluded_assets: tuple[str, ...] = ()
    stale_valuations: int = 0
    skipped_orders: Mapping[str, int] = field(default_factory=dict)
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        grade = str(self.grade or "").strip().lower()
        if grade not in QUALITY_GRADES:
            raise BacktestSpecError(f"DataQualityReport.grade 不合法: {self.grade!r}")
        object.__setattr__(self, "grade", grade)
        score = _require_finite(self.score, "DataQualityReport.score")
        if score < 0.0 or score > 100.0:
            raise BacktestSpecError(
                f"DataQualityReport.score 必須介於 0 與 100: {self.score!r}")
        object.__setattr__(self, "score", score)
        object.__setattr__(self, "price_coverage",
                           _coverage(self.price_coverage, "DataQualityReport.price_coverage"))
        if self.fx_coverage is not None:
            object.__setattr__(self, "fx_coverage",
                               _coverage(self.fx_coverage, "DataQualityReport.fx_coverage"))
        if self.momentum_coverage is not None:
            object.__setattr__(self, "momentum_coverage",
                               _coverage(self.momentum_coverage,
                                         "DataQualityReport.momentum_coverage"))
        assets = tuple(self.assets or ())
        if not assets:
            raise BacktestSpecError("DataQualityReport.assets 不可為空")
        if any(not isinstance(item, AssetQuality) for item in assets):
            raise BacktestSpecError("DataQualityReport.assets 只能含 AssetQuality")
        object.__setattr__(self, "assets", assets)
        excluded = tuple(str(item).strip() for item in (self.excluded_assets or ()))
        if any(not item for item in excluded):
            raise BacktestSpecError("DataQualityReport.excluded_assets 不可含空字串")
        object.__setattr__(self, "excluded_assets", excluded)
        object.__setattr__(self, "stale_valuations",
                           _count(self.stale_valuations,
                                  "DataQualityReport.stale_valuations"))
        skipped: dict[str, int] = {}
        for key, value in dict(self.skipped_orders or {}).items():
            name = str(key or "").strip()
            if name not in DATA_SKIP_STATUSES:
                raise BacktestSpecError(
                    f"DataQualityReport.skipped_orders 只接受資料類狀態: {key!r}")
            skipped[name] = _count(value, f"skipped_orders[{name}]")
        object.__setattr__(self, "skipped_orders", MappingProxyType(skipped))
        reasons = tuple(str(item).strip() for item in (self.reasons or ()))
        unknown = [item for item in reasons if item not in QUALITY_REASONS]
        if unknown:
            raise BacktestSpecError(
                f"DataQualityReport.reasons 含未知代碼: {unknown!r}")
        if len(set(reasons)) != len(reasons):
            raise BacktestSpecError("DataQualityReport.reasons 不可重複")
        object.__setattr__(self, "reasons", reasons)

    def to_dict(self) -> dict[str, Any]:
        """Canonical, versioned payload stored in ``strategy_backtest_quality``."""
        return {
            "version": QUALITY_REPORT_VERSION,
            "grade": self.grade,
            "score": self.score,
            "price_coverage": self.price_coverage,
            "fx_coverage": self.fx_coverage,
            "momentum_coverage": self.momentum_coverage,
            "assets": [item.to_dict() for item in self.assets],
            "excluded_assets": list(self.excluded_assets),
            "stale_valuations": self.stale_valuations,
            "skipped_orders": dict(self.skipped_orders),
            "reasons": list(self.reasons),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "DataQualityReport":
        version = payload.get("version")
        if version != QUALITY_REPORT_VERSION:
            raise BacktestSpecError(
                f"資料品質紀錄版本不支援: {version!r}（需要 {QUALITY_REPORT_VERSION}）")
        return cls(
            grade=payload["grade"],
            score=payload["score"],
            price_coverage=payload["price_coverage"],
            fx_coverage=payload.get("fx_coverage"),
            momentum_coverage=payload.get("momentum_coverage"),
            assets=tuple(AssetQuality.from_dict(item)
                         for item in payload.get("assets", [])),
            excluded_assets=tuple(payload.get("excluded_assets", [])),
            stale_valuations=payload.get("stale_valuations", 0),
            skipped_orders=payload.get("skipped_orders", {}),
            reasons=tuple(payload.get("reasons", [])),
        )


@dataclass(frozen=True)
class EquityPoint:
    """The portfolio's state at the close of one session."""

    session: date
    cash_base: float
    holdings_base: float
    total_base: float
    exposure: float
    benchmark_base: float | None = None
    drawdown: float | None = None

    def __post_init__(self) -> None:
        for name in ("cash_base", "holdings_base", "total_base", "exposure"):
            object.__setattr__(self, name,
                               _require_finite(getattr(self, name), "EquityPoint." + name))
        if not self.cash_base >= 0.0:
            raise BacktestSpecError(
                f"EquityPoint({self.session}).cash_base 不可為負數")
        if self.holdings_base < 0.0 or self.total_base < 0.0:
            raise BacktestSpecError(
                f"EquityPoint({self.session}) 的持倉或總資產不可為負數")
        for name in ("benchmark_base", "drawdown"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name,
                                   _require_finite(value, "EquityPoint." + name))


@dataclass(frozen=True)
class BacktestMetrics:
    """Summary statistics; ``None`` means "not computable", never zero."""

    sessions: int
    trades: int
    cagr: float | None = None
    annualised_vol: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    max_drawdown: float | None = None
    calmar: float | None = None
    turnover: float | None = None
    hit_rate: float | None = None
    exposure: float | None = None
    cost_drag: float | None = None
    total_costs_base: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "trades": self.trades,
            "cagr": self.cagr,
            "annualised_vol": self.annualised_vol,
            "sharpe": self.sharpe,
            "sortino": self.sortino,
            "max_drawdown": self.max_drawdown,
            "calmar": self.calmar,
            "turnover": self.turnover,
            "hit_rate": self.hit_rate,
            "exposure": self.exposure,
            "cost_drag": self.cost_drag,
            "total_costs_base": self.total_costs_base,
        }


@dataclass(frozen=True)
class BacktestRun:
    """One persisted backtest: identity, spec snapshot and results.

    The spec is kept as JSON so the stored run can be re-read long after the
    dataclass gains fields; ``data_fingerprint`` records the PIT content, which
    is what makes "same id ⇒ same inputs" true (spec §4.4).
    """

    run_id: str
    spec_id: str
    model_version: str
    start: date
    end: date
    base_currency: str
    universe_json: str
    spec_json: str
    costs_json: str
    data_fingerprint: str
    look_ahead_status: str
    created_at: datetime
    metrics: BacktestMetrics
    trades: tuple[Trade, ...]
    equity_curve: tuple[EquityPoint, ...]
    anomalies: tuple[str, ...] = ()
    rebalances: tuple[RebalanceEvent, ...] = ()
    orders: tuple[OrderEvent, ...] = ()
    #: F3 diagnostic stored next to the run.  It is an output, never an input:
    #: it does not participate in ``data_fingerprint`` or ``run_id``.
    quality: "DataQualityReport | None" = None
    #: G2: which ``strategy_versions.version_id`` produced this run, or ``None``
    #: for a pre-G2 run.  Metadata only — it never enters ``data_fingerprint``
    #: or ``run_id``, and it is not rewritten when an identical run is reused.
    strategy_version_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("run_id", "spec_id", "model_version", "data_fingerprint"):
            value = str(getattr(self, name) or "").strip()
            if not value:
                raise BacktestSpecError(f"BacktestRun.{name} 不可為空")
            object.__setattr__(self, name, value)
        if len(self.data_fingerprint) != 64:
            raise BacktestSpecError(
                "BacktestRun.data_fingerprint 必須是 64 位 SHA-256 十六進位: "
                f"{self.data_fingerprint!r}")
        base = str(self.base_currency or "").strip().upper()
        if base != "CNY":
            raise BacktestSpecError(
                f"BacktestRun.base_currency 必須是 CNY: {self.base_currency!r}")
        object.__setattr__(self, "base_currency", base)
        if not isinstance(self.metrics, BacktestMetrics):
            raise BacktestSpecError("BacktestRun.metrics 必須是 BacktestMetrics")
        object.__setattr__(self, "trades", tuple(self.trades or ()))
        object.__setattr__(self, "equity_curve", tuple(self.equity_curve or ()))
        object.__setattr__(self, "anomalies", tuple(self.anomalies or ()))
        rebalances = tuple(self.rebalances or ())
        if any(not isinstance(item, RebalanceEvent) for item in rebalances):
            raise BacktestSpecError("BacktestRun.rebalances 只能含 RebalanceEvent")
        object.__setattr__(self, "rebalances", rebalances)
        orders = tuple(self.orders or ())
        if any(not isinstance(item, OrderEvent) for item in orders):
            raise BacktestSpecError("BacktestRun.orders 只能含 OrderEvent")
        object.__setattr__(self, "orders", orders)
        if self.quality is not None and not isinstance(self.quality, DataQualityReport):
            raise BacktestSpecError(
                "BacktestRun.quality 必須是 DataQualityReport 或 None")
        if not self.equity_curve:
            raise BacktestSpecError("BacktestRun.equity_curve 不可為空")
        version_id = str(self.strategy_version_id or "").strip() or None
        object.__setattr__(self, "strategy_version_id", version_id)
        status = str(self.look_ahead_status or "").strip().lower()
        object.__setattr__(self, "look_ahead_status", status)
        if not isinstance(self.created_at, datetime) or self.created_at.tzinfo is None:
            raise BacktestSpecError("BacktestRun.created_at 必須是帶時區的 datetime")


def with_initial_capital(spec: StrategySpec, capital: float) -> StrategySpec:
    """Rebuild a spec with a different starting capital (re-validates)."""
    return replace(spec, initial_capital=capital)


__all__ = [
    "AssetQuality",
    "BacktestMetrics",
    "BacktestRun",
    "BacktestSpecError",
    "COST_MODEL_DEFAULT",
    "CostModel",
    "DATA_SKIP_STATUSES",
    "DataQualityReport",
    "EXCLUDED_REASONS",
    "EXECUTED_ORDER_STATUSES",
    "EquityPoint",
    "Instrument",
    "MIN_MOMENTUM_WINDOW",
    "ORDER_EVENT_STATUSES",
    "OrderEvent",
    "Position",
    "QUALITY_GOOD",
    "QUALITY_GRADES",
    "QUALITY_POOR",
    "QUALITY_REASONS",
    "QUALITY_REPORT_VERSION",
    "QUALITY_WARNING",
    "REBALANCE_EVENT_STATUSES",
    "RebalanceEvent",
    "RebalanceFrequency",
    "RebalanceRule",
    "StrategySpec",
    "Trade",
    "WEIGHT_TOLERANCE",
    "Weighting",
    "grade_for",
    "with_initial_capital",
]
