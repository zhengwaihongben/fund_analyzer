# -*- coding: utf-8 -*-
"""The V2.3.2 strategy backtest engine (Stage C).

The engine simulates a long-only portfolio over a set of PIT-visible prices:
it decides on weights at ``session close + decision lag``, executes those
weights at the **next** session's close (queried at ``close + decision lag``,
i.e. after that close has become public), and records one equity point per
session.

Boundaries that make the simulation auditable:

* No database access.  Prices and FX come from :class:`DataAccess` only;
  ``engine.py`` never imports :class:`Repository` and never calls
  ``load_prices()`` (a test greps for it).
* No network, no clock, no randomness.  ``now`` never appears: the run is a
  function of the spec and the stored PIT data, so the same inputs replay
  identically.
* Costs are computed by :mod:`fa.backtesting.costs`; the engine only decides
  *when* to trade and *how much*.
* ``Trade.price_local`` stays the market price.  Slippage is recorded as a
  cost, not folded into the price, so it cannot be charged twice.
* A missing execution price or FX skips that order and records an anomaly; it
  never substitutes a nearby price.  Valuation may carry the last known price
  forward, but it says so in ``anomalies``.

Company actions follow spec §5.7: when the session's price point carries
``adj_close`` the series is treated as total return and no cash dividend is
credited (``adj_close`` already embeds it).  When only the raw ``close``
exists, the point's ``dividend`` is credited on its ex-date and ``split``
scales the held quantity; such a series is reported once per ticker as a
``raw-price-fallback`` anomaly so a run never silently mixes the two modes.
"""
from __future__ import annotations

import math

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, timedelta
from math import floor

from fa.backtesting.costs import calculate_trade_costs, round_money, round_quantity
from fa.backtesting.data_access import BacktestDataMissingError, DataAccess
from fa.backtesting.momentum_observations import (
    INVALID_PRICE,
    NON_SESSION,
    collect_observations,
    required_observations,
)
from fa.backtesting.models import (
    EXECUTED_ORDER_STATUSES,
    EquityPoint,
    OrderEvent,
    Position,
    RebalanceEvent,
    RebalanceFrequency,
    StrategySpec,
    Trade,
    Weighting,
)
from fa.utils.calendars import calendar_for

#: Default distance between a session's close and the instant a decision may use it.
DEFAULT_DECISION_LAG_MINUTES = 30
#: Orders decided at session *t* execute at session *t + N*.
DEFAULT_EXECUTION_LAG_SESSIONS = 1

#: Rebalance months for ``quarterly``.
_QUARTER_MONTHS = (1, 4, 7, 10)


def is_rebalance_day(
    spec: StrategySpec, session: date, sessions: tuple[date, ...]
) -> bool:
    """Whether ``session`` triggers a rebalance under ``spec.rebalance``.

    Shared by the engine and the fingerprint: the hash must describe the
    momentum windows a rebalance day actually consumes, so both sides have to
    agree on which days those are (review round 6, P2-12).  The rule itself is
    the one the engine always used — an anchor day that is not a trading day
    falls back to the last session of that week/month, and ``quarterly`` only
    rebalances in the four quarter-opening months.
    """
    rule = spec.rebalance
    frequency = rule.frequency
    if frequency is RebalanceFrequency.DAILY:
        return True
    anchor = rule.anchor
    if frequency is RebalanceFrequency.WEEKLY:
        week = session.isocalendar()[:2]
        days = [day for day in sessions if day.isocalendar()[:2] == week]
        candidates = [day for day in days if day.weekday() >= anchor]
        return session == (candidates[0] if candidates else days[-1])
    month = (session.year, session.month)
    days = [day for day in sessions if (day.year, day.month) == month]
    if frequency is RebalanceFrequency.QUARTERLY and session.month not in _QUARTER_MONTHS:
        return False
    candidates = [day for day in days if day.day >= anchor]
    return session == (candidates[0] if candidates else days[-1])


@dataclass(frozen=True)
class EngineResult:
    """Everything a run produces before metrics or persistence."""

    trades: tuple[Trade, ...]
    equity_curve: tuple[EquityPoint, ...]
    final_positions: tuple[Position, ...]
    anomalies: tuple[str, ...]
    rebalances: tuple[RebalanceEvent, ...] = ()
    orders: tuple[OrderEvent, ...] = ()
    #: ``(ticker, session)`` for each mark-to-market that reused an older price
    #: (F3 §3.6).  Recorded here instead of parsed back out of ``anomalies``:
    #: the quality report must not depend on human-readable text.
    stale_valuations: tuple[tuple[str, date], ...] = ()


def run_engine(
    spec: StrategySpec,
    data_access: DataAccess,
    *,
    decision_lag_minutes: int = DEFAULT_DECISION_LAG_MINUTES,
    execution_lag_sessions: int = DEFAULT_EXECUTION_LAG_SESSIONS,
    fractional_shares: bool = True,
) -> EngineResult:
    """Simulate ``spec`` against ``data_access`` and return the raw outcome."""
    if not isinstance(spec, StrategySpec):
        raise TypeError(f"spec 必須是 StrategySpec: {spec!r}")
    if not isinstance(data_access, DataAccess):
        raise TypeError(f"data_access 必須是 DataAccess: {data_access!r}")
    if decision_lag_minutes < 0:
        raise ValueError(f"decision_lag_minutes 不可為負數: {decision_lag_minutes!r}")
    if execution_lag_sessions < 1:
        raise ValueError(f"execution_lag_sessions 至少為 1: {execution_lag_sessions!r}")
    engine = _Engine(
        spec,
        data_access,
        decision_lag_minutes=decision_lag_minutes,
        execution_lag_sessions=execution_lag_sessions,
        fractional_shares=fractional_shares,
    )
    return engine.run()


# --- F1-3A signal-state model -------------------------------------------------
class MomentumHistoryUnavailableError(BacktestDataMissingError):
    """No instrument has enough PIT-visible history for the first signal."""


MOMENTUM_INSUFFICIENT = "insufficient_history"
MOMENTUM_READY_POSITIVE = "ready_positive"
MOMENTUM_READY_NON_POSITIVE = "ready_non_positive"
MOMENTUM_SIGNAL_STATES = (
    MOMENTUM_INSUFFICIENT,
    MOMENTUM_READY_POSITIVE,
    MOMENTUM_READY_NON_POSITIVE,
)

HISTORY_NO_RECORDS = "no_historical_records"
HISTORY_NO_PIT_VISIBLE = "no_pit_visible_records"
HISTORY_INSUFFICIENT = "insufficient_history"
HISTORY_SUFFICIENT = "sufficient"
HISTORY_STATUSES = (
    HISTORY_NO_RECORDS,
    HISTORY_NO_PIT_VISIBLE,
    HISTORY_INSUFFICIENT,
    HISTORY_SUFFICIENT,
)

COVERAGE_ALL_INSUFFICIENT = "all_insufficient"
COVERAGE_PARTIALLY_READY = "partially_ready"
COVERAGE_ALL_READY = "all_ready"

SIGNAL_UNAVAILABLE = "unavailable"
SIGNAL_READY_POSITIVE = "ready_positive"
SIGNAL_READY_CASH = "ready_cash"

LEGAL_COMBINATIONS = frozenset(
    {
        (COVERAGE_ALL_INSUFFICIENT, SIGNAL_UNAVAILABLE),
        (COVERAGE_PARTIALLY_READY, SIGNAL_READY_POSITIVE),
        (COVERAGE_PARTIALLY_READY, SIGNAL_READY_CASH),
        (COVERAGE_ALL_READY, SIGNAL_READY_POSITIVE),
        (COVERAGE_ALL_READY, SIGNAL_READY_CASH),
    }
)


@dataclass(frozen=True)
class MomentumInstrumentSignal:
    """One instrument's momentum state at one decision instant."""

    ticker: str
    market: str
    signal_state: str
    history_status: str
    visible_sessions: int
    required_sessions: int
    momentum: float | None
    raw_weight: float | None
    message: str = ""

    def __post_init__(self) -> None:
        if self.signal_state not in MOMENTUM_SIGNAL_STATES:
            raise ValueError(f"未知的 signal_state: {self.signal_state!r}")
        if self.history_status not in HISTORY_STATUSES:
            raise ValueError(f"未知的 history_status: {self.history_status!r}")
        insufficient = self.signal_state == MOMENTUM_INSUFFICIENT
        if insufficient != (self.history_status != HISTORY_SUFFICIENT):
            raise ValueError("signal_state 與 history_status 不一致")
        if insufficient and self.visible_sessions >= self.required_sessions:
            raise ValueError("不足歷史卻有足夠觀測數")
        if not insufficient and self.visible_sessions < self.required_sessions:
            raise ValueError("有信號卻不足觀測數")


@dataclass(frozen=True)
class MomentumEvaluation:
    """The two-dimension result of one momentum decision."""

    signals: tuple[MomentumInstrumentSignal, ...]
    coverage_state: str
    signal_state: str
    target_weights: dict[str, float] | None
    # F1-3C: excluded rows and raw-price fallbacks, so the engine can record the
    # anomalies while this evaluation stays a pure read.
    exclusions: tuple = ()
    raw_fallback: tuple[tuple[str, date], ...] = ()

    def __post_init__(self) -> None:
        if (self.coverage_state, self.signal_state) not in LEGAL_COMBINATIONS:
            raise ValueError(
                f"不合法的狀態組合: {self.coverage_state}/{self.signal_state}")


def _history_status(data_access, instrument, as_of, visible: int,
                    required: int) -> str:
    """Classify *why* an instrument has no usable momentum signal."""
    if visible >= required:
        return HISTORY_INSUFFICIENT
    try:
        counts = data_access.repository.price_history_counts(instrument.ticker)
    except Exception:                                    # pragma: no cover - defensive
        return HISTORY_INSUFFICIENT
    if not counts or int(counts.get("rows") or 0) == 0:
        return HISTORY_NO_RECORDS
    first = counts.get("first_available_at")
    if not first:
        return HISTORY_NO_PIT_VISIBLE
    try:
        stamp = datetime.fromisoformat(str(first).replace("Z", "+00:00"))
    except ValueError:
        return HISTORY_NO_PIT_VISIBLE
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if as_of is None or stamp > as_of:
        return HISTORY_NO_PIT_VISIBLE
    return HISTORY_INSUFFICIENT


def _momentum_price(point) -> float | None:
    """Single-point price under the momentum rule (F1-3A §5.3).

    **Test double — production does not call this.**  The live rule is
    ``fa.backtesting.momentum_observations.collect_observations``; this mirror
    only keeps the F1-3B per-point price tests meaningful.  Keep the two in step
    or delete both together.

    ``adj_close`` is preferred.  The rules are ordered and not a fallback
    chain: when ``adj_close`` is present it decides the observation, and an
    invalid adjusted close drops the whole observation rather than silently
    substituting the raw close.  Only an absent ``adj_close`` falls back.
    """
    adj_close = getattr(point, "adj_close", None)
    if adj_close is not None:
        try:
            value = float(adj_close)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) and value > 0.0 else None
    close = getattr(point, "close", None)
    try:
        value = float(close)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0.0 else None


def evaluate_momentum_signals(spec, data_access, session: date, *,
                              calendars=None,
                              lag_minutes: int = DEFAULT_DECISION_LAG_MINUTES,
                              ) -> MomentumEvaluation:
    """Compute the momentum state at one session without touching engine state.

    This is the F1-3A surface: it only reads PIT prices and returns the two
    dimensions.  It never records anomalies, never moves weights and never
    decides whether a backtest may continue -- that is F1-3B's job.
    """
    window = int(spec.momentum_window or 0)
    required = window + 1
    if calendars is None:
        calendars = {market: calendar_for(market) for market in
                     {instrument.market for instrument in spec.universe}}
    closes = []
    for calendar in calendars.values():
        entry = calendar.session(session)
        if entry is not None:
            closes.append(entry.close)
    as_of = max(closes) + timedelta(minutes=lag_minutes) if closes else None

    signals = []
    positive: dict[str, float] = {}
    exclusions: list = []
    raw_fallback: list[tuple[str, date]] = []
    for instrument in spec.universe:
        ticker = instrument.ticker
        visible = 0
        momentum = None
        message = ""
        if as_of is not None:
            try:
                series = data_access.prices(instrument, as_of, end=session)
            except BacktestDataMissingError:
                points = []
            else:
                points = list(series.points)
            observation_set = collect_observations(
                instrument, points, session=session,
                calendar=calendars[instrument.market])
            visible = observation_set.count
            exclusions.extend((ticker, item) for item in observation_set.exclusions)
            raw_fallback.extend((ticker, day) for day in observation_set.raw_fallback_dates)
            momentum = observation_set.momentum(required)
            if visible >= required and momentum is None:
                message = f"{ticker}: 動能觀測價格不可用（非有限正數）"
        if momentum is None:
            status = _history_status(data_access, instrument, as_of, visible, required)
            signals.append(MomentumInstrumentSignal(
                ticker=ticker, market=instrument.market,
                signal_state=MOMENTUM_INSUFFICIENT, history_status=status,
                visible_sessions=visible, required_sessions=required,
                momentum=None, raw_weight=None, message=message))
            continue
        state = MOMENTUM_READY_POSITIVE if momentum > 0.0 else MOMENTUM_READY_NON_POSITIVE
        signals.append(MomentumInstrumentSignal(
            ticker=ticker, market=instrument.market, signal_state=state,
            history_status=HISTORY_SUFFICIENT, visible_sessions=visible,
            required_sessions=required, momentum=momentum,
            raw_weight=max(momentum, 0.0)))
        if momentum > 0.0:
            positive[ticker] = momentum

    ready = [signal for signal in signals
             if signal.signal_state != MOMENTUM_INSUFFICIENT]
    if not ready:
        coverage = COVERAGE_ALL_INSUFFICIENT
        signal_state = SIGNAL_UNAVAILABLE
        weights = None
    else:
        coverage = (COVERAGE_ALL_READY if len(ready) == len(signals)
                    else COVERAGE_PARTIALLY_READY)
        total = sum(positive.values())
        if total <= 0.0:
            signal_state = SIGNAL_READY_CASH
            weights = {instrument.ticker: 0.0 for instrument in spec.universe}
        else:
            signal_state = SIGNAL_READY_POSITIVE
            weights = {instrument.ticker: positive.get(instrument.ticker, 0.0) / total
                       for instrument in spec.universe}
    return MomentumEvaluation(
        signals=tuple(signals), coverage_state=coverage,
        signal_state=signal_state, target_weights=weights,
        exclusions=tuple(exclusions), raw_fallback=tuple(raw_fallback))


class _Engine:
    def __init__(
        self,
        spec: StrategySpec,
        data_access: DataAccess,
        *,
        decision_lag_minutes: int,
        execution_lag_sessions: int,
        fractional_shares: bool,
    ) -> None:
        self.spec = spec
        self.data = data_access
        self.lag = timedelta(minutes=decision_lag_minutes)
        self.execution_lag = execution_lag_sessions
        self.fractional = fractional_shares

        self.instruments = {instrument.ticker: instrument for instrument in spec.universe}
        self.tickers = [instrument.ticker for instrument in spec.universe]
        self.calendars = {
            market: calendar_for(market) for market in sorted({i.market for i in spec.universe})
        }

        self.grid = self._build_grid()
        self.positions: dict[str, float] = {ticker: 0.0 for ticker in self.tickers}
        self.cash = round_money(spec.initial_capital)
        self.trades: list[Trade] = []
        self.curve: list[EquityPoint] = []
        self.anomalies: list[str] = []
        # F3: structured stale-valuation ledger.  The anomaly text is still the
        # human explanation; this list is what the quality report counts.
        self.stale_valuations: list[tuple[str, date]] = []

        # F1-3B: has this run produced at least one valid momentum decision?
        # ``ready_cash`` counts as valid; ``unavailable`` does not.
        self._has_valid_momentum_decision = False
        # F1-3C: raw-price fallback is reported once per ticker, like the
        # corporate-action raw mode above.
        self._reported_momentum_raw: set[str] = set()
        # F1-3C: non-session / invalid-price rows are reported once per
        # (ticker, kind, date) instead of at every decision.
        self._reported_momentum_exclusions: set[tuple[str, str, date]] = set()

        self._point_cache: dict[tuple[str, date], object] = {}
        self._fx_cache: dict[tuple[str, date], tuple[float, date] | None] = {}
        self._last_price: dict[str, tuple[float, date, str]] = {}
        self._last_fx: dict[str, float] = {}
        self._seen_adj: set[str] = set()
        self._reported_raw: set[str] = set()
        self._peak = 0.0
        self.pending: dict[str, float] | None = None
        self.pending_index: int | None = None
        # F2: diagnostics.  ``pending_meta`` carries the decision facts that
        # only exist when the rebalance is scheduled; ``_order_sink`` collects
        # the events of one execution so the caller can attach them to the
        # matching RebalanceEvent.
        self.pending_meta: dict[str, object] | None = None
        self.pending_event: RebalanceEvent | None = None
        self.rebalances: list[RebalanceEvent] = []
        self.orders: list[OrderEvent] = []
        self._order_sink: list[OrderEvent] | None = None

    # ---------------------------------------------------------------- grid
    def _build_grid(self) -> list[date]:
        """Union of the trading days of every market in the universe.

        ``HolidayCalendar.trading_days_between()`` returns a *count*, not the
        days, so the grid walks the date range and asks each calendar whether
        the day trades.  A union (not an intersection) is required: a US-only
        holiday must not stall a Hong Kong position.
        """
        days: set[date] = set()
        for calendar in self.calendars.values():
            cursor = self.spec.start
            while cursor <= self.spec.end:
                if calendar.is_trading_day(cursor):
                    days.add(cursor)
                cursor += timedelta(days=1)
        return sorted(days)

    def _decision_instant(self, session: date) -> datetime | None:
        closes = []
        for calendar in self.calendars.values():
            entry = calendar.session(session)
            if entry is not None:
                closes.append(entry.close)
        if not closes:
            return None
        return max(closes) + self.lag

    # -------------------------------------------------------------- helpers
    def _anomaly(self, message: str) -> None:
        if message not in self.anomalies:
            self.anomalies.append(message)

    def _market_trades(self, instrument, session: date) -> bool:
        """Whether the instrument's own venue is open on ``session``.

        The grid is the union of every venue in the universe, so a US holiday
        can fall inside a Hong Kong session.  A missing price on such a day is
        expected, not a data problem, and must not surface as an anomaly.
        """
        return self.calendars[instrument.market].is_trading_day(session)

    def _point(self, instrument, session: date):
        key = (instrument.ticker, session)
        if key not in self._point_cache:
            as_of = self._decision_instant(session)
            point = None
            if as_of is not None and self._market_trades(instrument, session):
                try:
                    point = self.data.price_at(instrument, as_of, session)
                except BacktestDataMissingError:
                    point = None
            self._point_cache[key] = point
        return self._point_cache[key]

    def _fx(self, instrument, session: date) -> tuple[float, date] | None:
        if instrument.currency == "CNY":
            return 1.0, session
        key = (instrument.currency, session)
        if key not in self._fx_cache:
            as_of = self._decision_instant(session)
            entry = None
            if as_of is not None:
                try:
                    entry = self.data.fx_rate(instrument.currency, as_of, session)
                except BacktestDataMissingError:
                    entry = None
            self._fx_cache[key] = entry
        return self._fx_cache[key]

    @staticmethod
    def _execution_price(point) -> tuple[float, str]:
        """The price a trade fills at: the session's official close.

        Specification §5.3: "The simulated fill price is that session's official
        close."  ``adj_close`` is a total-return series adjusted for dividends
        and splits, so it must never stand in for the traded price -- a 100.00
        close with a 95.00 adjusted close is a 100.00 fill, not a 95.00 one.
        """
        return float(point.close), "close"

    @staticmethod
    def _valuation_price(point) -> tuple[float, str]:
        """The price used to mark a position: adjusted close when available.

        ``adj_close`` embeds dividends and splits, so valuation and momentum use
        it; the raw close is the fallback that makes the corporate-action path
        necessary at all (a raw series has to credit its own dividends).
        """
        if point.adj_close is not None:
            return float(point.adj_close), "adj_close"
        return float(point.close), "close"

    def _valuation(self, instrument, session: date) -> tuple[float, float] | None:
        """(price_local, fx) for marking to market, carrying the last known price."""
        ticker = instrument.ticker
        if not self._market_trades(instrument, session):
            if ticker in self._last_price and ticker in self._last_fx:
                return self._last_price[ticker][0], self._last_fx[ticker]
            return None
        point = self._point(instrument, session)
        if point is not None:
            price, price_source = self._valuation_price(point)
            fx_entry = self._fx(instrument, session)
            if fx_entry is None:
                self._anomaly(
                    f"missing-fx: {ticker} 在 {session} 沒有可用匯率，持倉估值忽略當日變動")
                if ticker in self._last_price and ticker in self._last_fx:
                    return self._last_price[ticker][0], self._last_fx[ticker]
                return None
            self._last_price[ticker] = (price, session, price_source)
            self._last_fx[ticker] = fx_entry[0]
            return price, fx_entry[0]
        if ticker in self._last_price and ticker in self._last_fx:
            price, day, _ = self._last_price[ticker]
            self._anomaly(
                f"stale-valuation: {ticker} 在 {session} 沒有新價格，以 {day} 的價格估值")
            self.stale_valuations.append((ticker, session))
            return price, self._last_fx[ticker]
        return None

    def _holdings_value(self, session: date) -> float:
        total = 0.0
        for ticker in self.tickers:
            quantity = self.positions[ticker]
            if quantity <= 0.0:
                continue
            instrument = self.instruments[ticker]
            valuation = self._valuation(instrument, session)
            if valuation is None:
                self._anomaly(f"missing-price: {ticker} 在 {session} 沒有任何可見價格，估值為 0")
                continue
            price, fx = valuation
            total += quantity * price * fx
        return total

    # ------------------------------------------------------ company actions
    def _apply_corporate_actions(self, session: date) -> None:
        for ticker in self.tickers:
            quantity = self.positions[ticker]
            if quantity <= 0.0:
                continue
            instrument = self.instruments[ticker]
            point = self._point(instrument, session)
            if point is None:
                continue
            price, price_source = self._valuation_price(point)
            if price_source == "adj_close":
                self._seen_adj.add(ticker)
                continue
            if ticker in self._seen_adj:
                self._anomaly(
                    f"mixed-price-mode: {ticker} 在 {session} 只有原始收盤價，"
                    "但先前的估值用過 adj_close；本引擎逐日處理，請避免混用同一序列的兩種價格")
            if ticker not in self._reported_raw:
                self._reported_raw.add(ticker)
                self._anomaly(
                    f"raw-price-fallback: {ticker} 沒有 adj_close，改用原始收盤價並以 "
                    "dividend/split 處理公司行動")
            fx_entry = self._fx(instrument, session)
            if point.dividend:
                if fx_entry is None:
                    # No published rate means no CNY amount.  Assuming 1.0 would
                    # invent cash in a currency that was never observed.
                    self._anomaly(
                        f"missing-fx-dividend: {ticker} 在 {session} 沒有可用匯率，"
                        "股息未計入 CNY 現金")
                else:
                    self.cash = round_money(
                        self.cash + quantity * float(point.dividend) * fx_entry[0])
            if point.split and float(point.split) != 1.0:
                self.positions[ticker] = round_quantity(quantity * float(point.split))

    # -------------------------------------------------------------- strategy
    def _rebalance_day(self, session: date) -> bool:
        return is_rebalance_day(self.spec, session, self.grid)

    def _target_weights(self, session: date, equity: float) -> dict[str, float] | None:
        weighting = self.spec.weighting
        if weighting is Weighting.EQUAL:
            share = 1.0 / len(self.tickers)
            return {ticker: share for ticker in self.tickers}
        if weighting is Weighting.FIXED:
            return {ticker: float(self.spec.target_weights.get(ticker, 0.0))
                    for ticker in self.tickers}
        return self._momentum_weights(session)

    def _evaluate_momentum_signals(self, session: date) -> MomentumEvaluation:
        return evaluate_momentum_signals(
            self.spec, self.data, session, calendars=self.calendars,
            lag_minutes=int(self.lag.total_seconds() // 60))

    def _momentum_weights(self, session: date) -> dict[str, float] | None:
        """Return the momentum target, or ``None`` when no decision was made.

        ``ready_positive``/``ready_cash`` are real decisions; an all-zero dict is
        a legitimate instruction to hold cash.  ``all_insufficient`` is missing
        data: at the first decision it aborts the run, and at a later decision it
        skips the rebalance so existing positions are never liquidated by a data
        gap.
        """
        evaluation = self._evaluate_momentum_signals(session)
        for ticker, exclusion in evaluation.exclusions:
            key = (ticker, exclusion.kind, exclusion.price_date)
            if key in self._reported_momentum_exclusions:
                continue
            self._reported_momentum_exclusions.add(key)
            if exclusion.kind == NON_SESSION:
                self._anomaly(
                    f"momentum-non-session-price-excluded: {ticker} "
                    f"{exclusion.detail}.")
            elif exclusion.kind == INVALID_PRICE:
                self._anomaly(
                    f"momentum-invalid-price-excluded: {ticker} "
                    f"{exclusion.price_date.isoformat()} ({exclusion.detail}).")
        for ticker, day in evaluation.raw_fallback:
            if ticker in self._reported_momentum_raw:
                continue
            self._reported_momentum_raw.add(ticker)
            self._anomaly(
                f"raw-price-fallback: {ticker} {day.isoformat()} 沒有 adj_close，"
                "動能觀測改用原始收盤價。")
        for signal in evaluation.signals:
            if signal.signal_state == MOMENTUM_INSUFFICIENT:
                self._anomaly(
                    f"momentum-excluded: {signal.ticker} 在 {session} 只有 "
                    f"{signal.visible_sessions} 個可見價格，需要 "
                    f"{signal.required_sessions} 個 ({signal.history_status})")
        if evaluation.coverage_state == COVERAGE_ALL_INSUFFICIENT:
            if not self._has_valid_momentum_decision:
                raise MomentumHistoryUnavailableError(
                    self._momentum_history_message(session, evaluation))
            self._anomaly(
                f"momentum-decision-skipped: {session}; "
                "all instruments have insufficient PIT-visible history; "
                "existing positions are retained.")
            return None
        self._has_valid_momentum_decision = True
        return dict(evaluation.target_weights or {})

    def _momentum_history_message(self, session: date,
                                  evaluation: MomentumEvaluation) -> str:
        window = int(self.spec.momentum_window or 0)
        required = window + 1
        lines = [
            "Momentum 回測無法開始：第一個決策時點沒有任何標的具備足夠的 PIT 歷史。",
            "",
            f"Decision date: {session.isoformat()}",
            f"Momentum window: {window}",
            f"Required observations: {required}",
            "",
        ]
        for signal in evaluation.signals:
            lines.append(
                f"{signal.ticker} ({signal.market}): "
                f"{signal.visible_sessions} / {required} — {signal.history_status}")
        lines.extend(["", "回測已中止，沒有建立回測結果。"])
        return "\n".join(lines)

    def _current_weights(self, session: date, equity: float) -> dict[str, float]:
        weights = {}
        for ticker in self.tickers:
            quantity = self.positions[ticker]
            if quantity <= 0.0 or equity <= 0.0:
                weights[ticker] = 0.0
                continue
            valuation = self._valuation(self.instruments[ticker], session)
            value = 0.0 if valuation is None else quantity * valuation[0] * valuation[1]
            weights[ticker] = value / equity
        return weights

    def _drift(self, session: date, targets: dict[str, float], equity: float) -> float:
        """Largest absolute target-versus-current weight difference (F2 §5.2)."""
        current = self._current_weights(session, equity)
        return max(abs(targets[ticker] - current[ticker])
                   for ticker in self.tickers)

    def _needs_rebalance(self, session: date, targets: dict[str, float], equity: float) -> bool:
        threshold = self.spec.drift_threshold
        if threshold <= 0.0:
            return True
        current = self._current_weights(session, equity)
        drift = max(abs(targets[ticker] - current[ticker]) for ticker in self.tickers)
        return drift > threshold

    # ------------------------------------------------------------- execution
    def _order(self, *, session: date, ticker: str, side: str, status: str,
               target_weight: float | None = None,
               target_value: float | None = None,
               delta_value: float | None = None,
               requested: float | None = None,
               executed: float = 0.0,
               price: float | None = None,
               price_source: str | None = None,
               fx: float | None = None,
               fx_source: str | None = None,
               gross: float = 0.0, costs: float = 0.0,
               note: str = "") -> None:
        """Append one :class:`OrderEvent` to the current execution sink."""
        event = OrderEvent(
            session=session, ticker=ticker, side=side, status=status,
            target_weight=target_weight, target_value_base=target_value,
            delta_value_base=delta_value, requested_quantity=requested,
            executed_quantity=executed, price_local=price,
            price_source=price_source, fx_rate=fx, fx_source=fx_source,
            gross_base=gross, costs_base=costs, note=note)
        sink = self._order_sink
        if sink is not None:
            sink.append(event)
        else:  # defensive: an event outside _execute still reaches the run
            self.orders.append(event)

    def _execute(self, session: date, targets: dict[str, float]) -> list[OrderEvent]:
        equity = self.cash + self._holdings_value(session)
        if equity <= 0.0:
            self._anomaly(f"empty-portfolio: {session} 的總資產為 0，跳過交易")
            return []
        sells: list[tuple[str, float, float, float, float]] = []
        buys: list[tuple[str, float, float, float, float]] = []
        events: list[OrderEvent] = []
        self._order_sink = events
        try:
            for ticker in self.tickers:
                instrument = self.instruments[ticker]
                weight = targets.get(ticker, 0.0)
                target_value = equity * weight
                if not self._market_trades(instrument, session):
                    # The venue is closed.  On a union grid this is normal, so the
                    # order is skipped without a data-quality complaint.  Carrying it
                    # to the venue's next session would redefine §5.3's "next session".
                    self._order(session=session, ticker=ticker, side="",
                                status="skipped_market_closed",
                                target_weight=weight, target_value=target_value,
                                note="venue closed on this session")
                    continue
                point = self._point(instrument, session)
                if point is None:
                    self._anomaly(f"missing-price: {ticker} 在 {session} 沒有成交價格，跳過訂單")
                    self._order(session=session, ticker=ticker, side="",
                                status="skipped_missing_price",
                                target_weight=weight, target_value=target_value,
                                note="no execution price")
                    continue
                fx_entry = self._fx(instrument, session)
                if fx_entry is None:
                    self._anomaly(f"missing-fx: {ticker} 在 {session} 沒有匯率，跳過訂單")
                    self._order(session=session, ticker=ticker, side="",
                                status="skipped_missing_fx",
                                target_weight=weight, target_value=target_value,
                                note="no FX rate")
                    continue
                price, _ = self._execution_price(point)
                fx = fx_entry[0]
                unit_value = price * fx
                if unit_value <= 0.0:
                    self._anomaly(f"invalid-price: {ticker} 在 {session} 的價格為 {price!r}，跳過訂單")
                    self._order(session=session, ticker=ticker, side="",
                                status="skipped_invalid_price",
                                target_weight=weight, target_value=target_value,
                                price=price, note="price is not positive")
                    continue
                delta_value = target_value - self.positions[ticker] * unit_value
                requested = abs(delta_value) / unit_value
                if delta_value < 0.0:
                    sells.append((ticker, delta_value, weight, target_value, requested))
                elif delta_value > 0.0:
                    buys.append((ticker, delta_value, weight, target_value, requested))
                # delta == 0 is not an order, so it produces no event.
            for ticker, delta_value, weight, target_value, requested in sells:
                self._sell(session, ticker, delta_value, target_weight=weight,
                           target_value_base=target_value, requested=requested)
            for ticker, delta_value, weight, target_value, requested in buys:
                self._buy(session, ticker, delta_value, target_weight=weight,
                          target_value_base=target_value, requested=requested)
        finally:
            self._order_sink = None
        return events

    def _sell(self, session: date, ticker: str, delta_value: float, *,
              target_weight: float | None = None,
              target_value_base: float | None = None,
              requested: float | None = None) -> None:
        instrument = self.instruments[ticker]

        def emit(status: str, *, executed: float = 0.0,
                 quantity: float | None = None,
                 price: float | None = None, price_source: str | None = None,
                 fx: float | None = None, fx_source: str | None = None,
                 gross: float = 0.0, costs: float = 0.0,
                 note: str = "") -> None:
            self._order(
                session=session, ticker=ticker, side="sell", status=status,
                target_weight=target_weight, target_value=target_value_base,
                delta_value=delta_value,
                requested=requested if requested is not None else quantity,
                executed=executed, price=price, price_source=price_source,
                fx=fx, fx_source=fx_source, gross=gross, costs=costs, note=note)

        point = self._point(instrument, session)
        fx_entry = self._fx(instrument, session)
        if point is None or fx_entry is None:
            emit("skipped_missing_price" if point is None else "skipped_missing_fx",
                 note="data unavailable at execution time")
            return
        price, price_source = self._execution_price(point)
        fx, fx_date = fx_entry
        fx_source = f"pit:{fx_date.isoformat()}"
        quantity = min(self.positions[ticker], (-delta_value) / (price * fx))
        if quantity <= 0.0:
            emit("skipped_zero_quantity", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 note="no position to sell")
            return
        if not self.fractional:
            quantity = floor(quantity)
        quantity = round_quantity(quantity)
        if quantity <= 0.0:
            emit("skipped_zero_quantity", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 note="quantity rounds to zero")
            return
        if round_quantity(self.positions[ticker] - quantity) == self.positions[ticker]:
            emit("skipped_zero_quantity", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 note="position would not change")
            return
        gross = quantity * price * fx
        costs = calculate_trade_costs(gross, instrument.currency != "CNY", self.spec.costs).rounded()
        net = round_money(gross - costs.total_base)
        trade_cost = round_money(
            costs.commission_base + costs.slippage_base + costs.fx_spread_base)
        if net <= 0.0:
            self._anomaly(
                f"costs-exceed-proceeds: {ticker} 在 {session} 的賣出所得低於交易成本，取消賣出")
            emit("skipped_costs_exceed", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 gross=round_money(gross), costs=trade_cost,
                 note="costs exceed proceeds")
            return
        self.positions[ticker] = round_quantity(self.positions[ticker] - quantity)
        self.cash = round_money(self.cash + net)
        self.trades.append(Trade(
            session=session,
            ticker=ticker,
            side="sell",
            quantity=quantity,
            price_local=price,
            price_source=price_source,
            fx_rate=fx,
            fx_source=fx_source,
            gross_base=round_money(gross),
            commission_base=costs.commission_base,
            slippage_base=costs.slippage_base,
            fx_spread_base=costs.fx_spread_base,
            net_base=net,
            reason="rebalance",
        ))
        emit("executed", executed=quantity, quantity=quantity, price=price,
             price_source=price_source, fx=fx, fx_source=fx_source,
             gross=round_money(gross), costs=trade_cost, note="rebalance")

    def _required_cash(self, gross: float, is_foreign: bool) -> float:
        costs = calculate_trade_costs(gross, is_foreign, self.spec.costs).rounded()
        return round_money(gross + costs.total_base)

    def _buy(self, session: date, ticker: str, delta_value: float, *,
             target_weight: float | None = None,
             target_value_base: float | None = None,
             requested: float | None = None) -> None:
        instrument = self.instruments[ticker]

        def emit(status: str, *, executed: float = 0.0,
                 quantity: float | None = None,
                 price: float | None = None, price_source: str | None = None,
                 fx: float | None = None, fx_source: str | None = None,
                 gross: float = 0.0, costs: float = 0.0,
                 note: str = "") -> None:
            self._order(
                session=session, ticker=ticker, side="buy", status=status,
                target_weight=target_weight, target_value=target_value_base,
                delta_value=delta_value,
                requested=requested if requested is not None else quantity,
                executed=executed, price=price, price_source=price_source,
                fx=fx, fx_source=fx_source, gross=gross, costs=costs, note=note)

        point = self._point(instrument, session)
        fx_entry = self._fx(instrument, session)
        if point is None or fx_entry is None:
            emit("skipped_missing_price" if point is None else "skipped_missing_fx",
                 note="data unavailable at execution time")
            return
        price, price_source = self._execution_price(point)
        fx, fx_date = fx_entry
        fx_source = f"pit:{fx_date.isoformat()}"
        unit_value = price * fx
        wanted = delta_value / unit_value
        if wanted <= 0.0:
            emit("skipped_zero_quantity", quantity=wanted, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 note="converted quantity is zero")
            return
        cash_limited = False
        if self._required_cash(wanted * unit_value, instrument.currency != "CNY") > self.cash:
            cash_limited = True
            low, high = 0.0, wanted
            for _ in range(80):
                middle = (low + high) / 2.0
                if self._required_cash(middle * unit_value, instrument.currency != "CNY") <= self.cash:
                    low = middle
                else:
                    high = middle
            wanted = low
            self._anomaly(f"cash-limited: {ticker} 在 {session} 的買入量受現金限制而縮減")
        if not self.fractional:
            wanted = floor(wanted)
        elif cash_limited:
            # Floor to the persisted quantum: the bisection solves for an exact
            # cash balance and its result can round *up* by a quantum.
            wanted = floor(wanted * 1_000_000) / 1_000_000
        quantity = round_quantity(wanted)
        if quantity <= 0.0:
            emit("skipped_zero_quantity", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 note="no affordable quantity")
            return
        gross = quantity * unit_value
        costs = calculate_trade_costs(gross, instrument.currency != "CNY", self.spec.costs).rounded()
        net = round_money(gross + costs.total_base)
        for _ in range(100):
            if net <= self.cash:
                break
            quantity = round_quantity(quantity - 1e-6)
            if quantity <= 0.0:
                emit("skipped_zero_quantity", quantity=quantity, price=price,
                     price_source=price_source, fx=fx, fx_source=fx_source,
                     note="rounding to the quantum left nothing to buy")
                return
            gross = quantity * unit_value
            costs = calculate_trade_costs(
                gross, instrument.currency != "CNY", self.spec.costs).rounded()
            net = round_money(gross + costs.total_base)
        trade_cost = round_money(
            costs.commission_base + costs.slippage_base + costs.fx_spread_base)
        if net > self.cash:
            self._anomaly(f"cash-limited: {ticker} 在 {session} 的買入在四捨五入後超出現金，取消")
            emit("skipped_cash_rounding", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 gross=round_money(gross), costs=trade_cost,
                 note="rounded total exceeds cash")
            return
        if round_quantity(self.positions[ticker] + quantity) == self.positions[ticker]:
            emit("skipped_zero_quantity", quantity=quantity, price=price,
                 price_source=price_source, fx=fx, fx_source=fx_source,
                 note="position would not change")
            return
        self.positions[ticker] = round_quantity(self.positions[ticker] + quantity)
        self.cash = round_money(self.cash - net)
        if self.cash < 0.0:
            self.cash = 0.0
        self.trades.append(Trade(
            session=session,
            ticker=ticker,
            side="buy",
            quantity=quantity,
            price_local=price,
            price_source=price_source,
            fx_rate=fx,
            fx_source=fx_source,
            gross_base=round_money(gross),
            commission_base=costs.commission_base,
            slippage_base=costs.slippage_base,
            fx_spread_base=costs.fx_spread_base,
            net_base=net,
            reason="rebalance",
        ))
        emit("reduced_by_cash" if cash_limited else "executed",
             executed=quantity, quantity=quantity, price=price,
             price_source=price_source, fx=fx, fx_source=fx_source,
             gross=round_money(gross), costs=trade_cost,
             note="cash limited at execution" if cash_limited else "rebalance")

    # ------------------------------------------------------------------ loop
    def run(self) -> EngineResult:
        for index, session in enumerate(self.grid):
            self._apply_corporate_actions(session)
            if self.pending is not None and self.pending_index == index:
                targets, self.pending, self.pending_index = self.pending, None, None
                meta = self.pending_meta or {}
                self.pending_meta = None
                events = self._execute(session, targets)
                executed = sum(1 for event in events
                               if event.status in EXECUTED_ORDER_STATUSES)
                executed_event = RebalanceEvent(
                    session=meta.get("session", session),
                    status="executed",
                    execution_session=session,
                    decision_instant=meta.get("decision_instant"),
                    equity_base=meta.get("equity_base"),
                    cash_base=meta.get("cash_base"),
                    drift=meta.get("drift"),
                    target_weights=targets,
                    orders_attempted=len(events),
                    orders_executed=executed,
                    orders_skipped=len(events) - executed,
                )
                # One event per evaluated decision: the scheduled placeholder is
                # replaced by its executed counterpart instead of adding a row.
                if self.pending_event is not None:
                    try:
                        position = self.rebalances.index(self.pending_event)
                    except ValueError:
                        position = None
                    self.pending_event = None
                    if position is None:
                        self.rebalances.append(executed_event)
                    else:
                        self.rebalances[position] = executed_event
                else:
                    self.rebalances.append(executed_event)
                self.orders.extend(events)

            holdings = self._holdings_value(session)
            total = round_money(self.cash + holdings)
            self._peak = max(self._peak, total)
            drawdown = None if self._peak <= 0.0 else total / self._peak - 1.0
            exposure = 0.0 if total <= 0.0 else holdings / total
            self.curve.append(EquityPoint(
                session=session,
                cash_base=self.cash,
                holdings_base=round_money(holdings),
                total_base=total,
                exposure=exposure,
                benchmark_base=None,
                drawdown=drawdown,
            ))

            if not self._rebalance_day(session):
                continue
            equity = total
            targets = self._target_weights(session, equity)
            if targets is None:
                self.rebalances.append(RebalanceEvent(
                    session=session, status="skipped_no_decision",
                    decision_instant=self._decision_instant(session),
                    equity_base=equity, cash_base=self.cash,
                    note="momentum produced no decision; positions retained"))
                continue
            threshold = self.spec.drift_threshold
            drift = self._drift(session, targets, equity) if threshold > 0.0 else None
            if not self._needs_rebalance(session, targets, equity):
                self.rebalances.append(RebalanceEvent(
                    session=session, status="skipped_below_drift",
                    decision_instant=self._decision_instant(session),
                    equity_base=equity, cash_base=self.cash, drift=drift,
                    target_weights=targets,
                    note="maximum drift within threshold"))
                continue
            next_index = index + self.execution_lag
            if next_index >= len(self.grid):
                self.rebalances.append(RebalanceEvent(
                    session=session, status="skipped_end_of_grid",
                    decision_instant=self._decision_instant(session),
                    equity_base=equity, cash_base=self.cash, drift=drift,
                    target_weights=targets,
                    note="the execution session would fall outside the grid"))
                continue
            self.pending = dict(targets)
            self.pending_index = next_index
            decision_instant = self._decision_instant(session)
            self.pending_meta = {
                "session": session,
                "decision_instant": decision_instant,
                "equity_base": equity,
                "cash_base": self.cash,
                "drift": drift,
            }
            self.rebalances.append(RebalanceEvent(
                session=session, status="scheduled",
                execution_session=self.grid[next_index],
                decision_instant=decision_instant,
                equity_base=equity, cash_base=self.cash, drift=drift,
                target_weights=targets,
                note=f"executes at {self.grid[next_index].isoformat()}"))
            self.pending_event = self.rebalances[-1]

        final_positions = []
        if self.grid:
            last = self.grid[-1]
            for ticker in self.tickers:
                quantity = self.positions[ticker]
                if quantity <= 0.0:
                    continue
                instrument = self.instruments[ticker]
                valuation = self._valuation(instrument, last)
                price = 0.0 if valuation is None else valuation[0]
                fx = 1.0 if valuation is None else valuation[1]
                final_positions.append(Position(
                    ticker=ticker,
                    quantity=quantity,
                    price=price,
                    market_value_base=round_money(quantity * price * fx),
                ))
        return EngineResult(
            trades=tuple(self.trades),
            equity_curve=tuple(self.curve),
            final_positions=tuple(final_positions),
            anomalies=tuple(self.anomalies),
            rebalances=tuple(self.rebalances),
            orders=tuple(self.orders),
            stale_valuations=tuple(self.stale_valuations),
        )


__all__ = [
    "DEFAULT_DECISION_LAG_MINUTES",
    "DEFAULT_EXECUTION_LAG_SESSIONS",
    "EngineResult",
    "run_engine",
]
