# -*- coding: utf-8 -*-
"""Fill the stored market data a backtest needs, before it is executed.

The engine is deliberately offline: ``run_strategy()`` only reads the
repository, so a strategy whose window predates the stored price/FX history
runs against gaps and produces a flat curve full of anomalies.  This service
turns "what the strategy needs" into a concrete download plan and applies it
through the existing price/FX pipelines — the same code the CLI ingestion
script uses.  It never writes runs, trades or quality rows, and it is never
called from inside ``run_backtest()``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from fa import config
from fa.application.backtesting import (
    DEFAULT_DATABASE,
    benchmark_currency,
    normalise_benchmark,
)
from fa.backtesting.models import StrategySpec, Weighting
from fa.backtesting.warmup import plan_warmups
from fa.data.database.repository import Repository
from fa.data.fx_pipeline import FxRequest, FxUpdateOutcome, update_fx
from fa.data.price_pipeline import PriceRequest, PriceUpdateOutcome, update_prices

BASE_CURRENCY = "CNY"
"""The reporting currency; it never needs an FX series of its own."""

BOUNDARY_BUFFER_DAYS = 7
"""Extra calendar days before the first needed session.

A session's price becomes *available* only after that venue's close, so the
very first decision instant can fall before the vendor's first bar for a ticker
that starts exactly on the requested date.  A week of slack is cheap and keeps
the plan from being one bare session short.
"""

EMPTY_PLAN_TEXT = "資料已完整，無需補齊"


@dataclass(frozen=True)
class BackfillPlan:
    """What one strategy needs downloaded, before any network call."""

    tickers: tuple[str, ...]
    benchmark: str | None
    currencies: tuple[str, ...]
    start: date
    end: date

    def __post_init__(self) -> None:
        if isinstance(self.start, datetime) or not isinstance(self.start, date):
            raise TypeError("BackfillPlan.start 必須是 date（不含時間）")
        if isinstance(self.end, datetime) or not isinstance(self.end, date):
            raise TypeError("BackfillPlan.end 必須是 date（不含時間）")
        if self.end < self.start:
            raise ValueError("BackfillPlan.end 不可早於 start")

    @property
    def is_empty(self) -> bool:
        return not (self.tickers or self.benchmark or self.currencies)

    def describe(self) -> list[str]:
        """Human-readable plan, used by the GUI confirmation."""
        lines = []
        if self.tickers:
            lines.append("下載標的：" + "、".join(self.tickers))
        if self.benchmark:
            lines.append("基準：" + self.benchmark)
        if self.currencies:
            lines.append("幣別：" + "、".join(self.currencies))
        lines.append(f"期間：{self.start} … {self.end}")
        return lines


@dataclass(frozen=True)
class BackfillResult:
    """Outcome of one backfill; partial failures stay in ``messages``."""

    plan: BackfillPlan
    prices: PriceUpdateOutcome | None = None
    benchmark: PriceUpdateOutcome | None = None
    fx: FxUpdateOutcome | None = None
    messages: tuple[str, ...] = ()
    ok: bool = True

    @property
    def inserted(self) -> int:
        total = 0
        for outcome in (self.prices, self.benchmark, self.fx):
            total += int(getattr(outcome, "inserted", 0) or 0)
        return total

    @property
    def updated(self) -> int:
        total = 0
        for outcome in (self.prices, self.benchmark, self.fx):
            total += int(getattr(outcome, "updated", 0) or 0)
        return total

    def summary_text(self) -> str:
        """The fixed success/failure sentence of the GUI status line."""
        if not self.ok:
            reason = self.messages[0] if self.messages else "未知原因"
            return f"資料補齊失敗：{reason}；未變更既有資料。"
        return (f"資料補齊完成：價格新增 {_count(self.prices, 'inserted')} 筆、"
                f"更新 {_count(self.prices, 'updated')} 筆；"
                f"匯率新增 {_count(self.fx, 'inserted')} 筆。")


def _count(outcome: Any, field: str) -> int:
    return int(getattr(outcome, field, 0) or 0) if outcome is not None else 0


def _dedupe(values: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        text = str(raw or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return tuple(out)


def plan_backfill(spec: StrategySpec) -> BackfillPlan:
    """Decide what to download for ``spec``; pure, no I/O."""
    tickers = _dedupe([item.ticker for item in spec.universe])

    currencies = [item.currency for item in spec.universe
                  if item.currency and item.currency != BASE_CURRENCY]
    benchmark = normalise_benchmark(spec.benchmark)
    if benchmark:
        # A price index still needs its own FX series to become a CNY level.
        currency = benchmark_currency(benchmark)
        if currency and currency != BASE_CURRENCY:
            currencies.append(currency)

    start = spec.start
    if spec.weighting is Weighting.MOMENTUM:
        try:
            plans = plan_warmups(spec)
        except Exception:  # a missing calendar must not block the plan
            plans = ()
        starts = [item.warmup_start for item in plans
                  if item.warmup_start is not None]
        if starts:
            start = min([spec.start, *starts])
    return BackfillPlan(
        tickers=tickers,
        benchmark=benchmark,
        currencies=_dedupe(currencies),
        start=start - timedelta(days=BOUNDARY_BUFFER_DAYS),
        end=spec.end,
    )


def _price_message(label: str, outcome: PriceUpdateOutcome) -> str:
    return (f"{label}：新增 {outcome.inserted}、更新 {outcome.updated}、"
            f"revision {outcome.revisions}")


def _fx_message(label: str, outcome: FxUpdateOutcome) -> str:
    return f"{label}：新增 {outcome.inserted}、更新 {outcome.updated}"


def _skipped_messages(outcome: Any) -> list[str]:
    skipped = getattr(outcome, "skipped", None) or {}
    return [f"{key}：下載失敗（{reason}）"
            for key, reason in skipped.items()]


def run_backfill(
    plan: BackfillPlan,
    *,
    repository_path: Path | str | None = None,
    price_updater: Callable[..., PriceUpdateOutcome] = update_prices,
    fx_updater: Callable[..., FxUpdateOutcome] = update_fx,
    now: datetime | None = None,
) -> BackfillResult:
    """Download and store the plan through the existing pipelines.

    Every updater call is isolated: one failure becomes a message and the
    others still run.  The repository handle is closed in ``finally``.
    """
    if plan.is_empty:
        return BackfillResult(plan=plan, messages=(EMPTY_PLAN_TEXT,), ok=True)

    path = Path(repository_path) if repository_path is not None else DEFAULT_DATABASE
    messages: list[str] = []
    prices: PriceUpdateOutcome | None = None
    benchmark: PriceUpdateOutcome | None = None
    fx: FxUpdateOutcome | None = None
    ok = True

    repository = Repository(path)
    try:
        if plan.tickers:
            try:
                prices = price_updater(PriceRequest(
                    list(plan.tickers), plan.start, plan.end), repository)
                messages.append(_price_message("價格", prices))
                messages.extend(_skipped_messages(prices))
                if not prices.series:
                    ok = False
            except Exception as exc:
                ok = False
                messages.append(f"價格：下載失敗（{exc}）")

        if plan.benchmark and plan.benchmark not in plan.tickers:
            try:
                benchmark = price_updater(PriceRequest(
                    [plan.benchmark], plan.start, plan.end), repository)
                messages.append(
                    f"基準 {plan.benchmark}：{len(benchmark.series)} 個序列、"
                    f"{benchmark.downloads} 次下載")
                messages.extend(_skipped_messages(benchmark))
                if not benchmark.series:
                    ok = False
            except Exception as exc:
                ok = False
                messages.append(f"基準 {plan.benchmark}：下載失敗（{exc}）")

        if plan.currencies:
            try:
                fx = fx_updater(FxRequest(
                    list(plan.currencies), plan.start, plan.end), repository)
                messages.append(_fx_message("匯率", fx))
                messages.extend(_skipped_messages(fx))
                if not fx.series:
                    ok = False
            except Exception as exc:
                ok = False
                messages.append(f"匯率：下載失敗（{exc}）")
    finally:
        repository.close()

    return BackfillResult(plan=plan, prices=prices, benchmark=benchmark,
                          fx=fx, messages=tuple(messages), ok=ok)


__all__ = [
    "BASE_CURRENCY",
    "BOUNDARY_BUFFER_DAYS",
    "BackfillPlan",
    "BackfillResult",
    "EMPTY_PLAN_TEXT",
    "plan_backfill",
    "run_backfill",
]
