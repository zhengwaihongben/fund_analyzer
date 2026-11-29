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

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from fa import config  # noqa: F401 - kept for callers that read FA_* settings
from fa.application.backtesting import (
    benchmark_currency,
    normalise_benchmark,
    spec_from_json,
)
from fa.backtesting.models import (
    BacktestRun,
    StrategySpec,
    Weighting,
)
from fa.backtesting.warmup import plan_warmup, plan_warmups, strategy_anchor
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

GAP_THRESHOLD = 0.95
"""Coverage below this ratio is a real gap, matching the ``warning`` band."""

NO_QUALITY_TEXT = "此回測沒有資料品質紀錄，無法判定缺口"
NO_GAP_TEXT = "所有資產的價格與匯率覆蓋都已 ≥95%，沒有可補的缺口"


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
    errors: tuple[str, ...] = ()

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
            # P2-1: the first *failure* line, never a success message.
            reason = self.errors[0] if self.errors else "未知原因"
            if self.inserted or self.updated:
                # The P1-B rule: never claim "nothing changed" after a partial
                # download that did write rows.
                return (f"資料補齊部分失敗：{reason}；"
                        f"已寫入 {self.inserted} 筆、更新 {self.updated} 筆。")
            return f"資料補齊失敗：{reason}；未變更既有資料。"
        parts = [f"價格新增 {_count(self.prices, 'inserted')} 筆、"
                 f"更新 {_count(self.prices, 'updated')} 筆"]
        if self.benchmark is not None:
            parts.append(f"基準新增 {_count(self.benchmark, 'inserted')} 筆")
        parts.append(f"匯率新增 {_count(self.fx, 'inserted')} 筆")
        return "資料補齊完成：" + "；".join(parts) + "。"


@dataclass(frozen=True)
class RunBackfillPlan:
    """The gap-only backfill plan derived from one finished run."""

    plan: BackfillPlan
    deficient: tuple[str, ...]
    reasons: tuple[str, ...]
    benchmark_missing: bool
    skip_reason: str | None = None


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


def _pct_text(value: float) -> str:
    return f"{value * 100:.2f}%"


def gap_tickers(run: BacktestRun, *, threshold: float = GAP_THRESHOLD) -> tuple[str, ...]:
    """Assets whose stored data is actually short for this run."""
    quality = getattr(run, "quality", None)
    if quality is None:
        return ()
    out: list[str] = []
    for asset in quality.assets:
        deficient = asset.excluded_reason == "no_pit_price"
        if not deficient and asset.price_coverage is not None:
            deficient = asset.price_coverage < threshold
        if (not deficient and asset.fx_coverage is not None
                and asset.fx_coverage < threshold):
            deficient = True
        if (not deficient and asset.momentum_coverage is not None
                and asset.momentum_coverage < threshold):
            deficient = True
        if deficient:
            out.append(asset.ticker)
    return _dedupe(out)


def _gap_reasons(run: BacktestRun, deficient: tuple[str, ...],
                 *, threshold: float) -> tuple[str, ...]:
    quality = getattr(run, "quality", None)
    wanted = set(deficient)
    reasons: list[str] = []
    if quality is not None:
        for asset in quality.assets:
            if asset.ticker not in wanted:
                continue
            if asset.excluded_reason == "no_pit_price":
                reasons.append(f"{asset.ticker}：沒有可見的 PIT 價格")
            if (asset.price_coverage is not None
                    and asset.price_coverage < threshold):
                reasons.append(
                    f"{asset.ticker}：價格覆蓋 {_pct_text(asset.price_coverage)}"
                    f" < {threshold * 100:.0f}%")
            if (asset.fx_coverage is not None
                    and asset.fx_coverage < threshold):
                reasons.append(
                    f"{asset.ticker}：匯率覆蓋 {_pct_text(asset.fx_coverage)}"
                    f" < {threshold * 100:.0f}%")
            if (asset.momentum_coverage is not None
                    and asset.momentum_coverage < threshold):
                reasons.append(
                    f"{asset.ticker}：動能覆蓋 "
                    f"{_pct_text(asset.momentum_coverage)}"
                    f" < {threshold * 100:.0f}%")
            if asset.stale_valuations:
                reasons.append(
                    f"{asset.ticker}：有 {asset.stale_valuations} 筆 stale 估值")
    return tuple(reasons)


def _benchmark_missing(run: BacktestRun, benchmark: str | None) -> bool:
    if not benchmark:
        return False
    for line in run.anomalies:
        if str(line).startswith("benchmark-unavailable"):
            return True
    return False


def plan_backfill_for_run(
    run: BacktestRun,
    *,
    threshold: float = GAP_THRESHOLD,
) -> RunBackfillPlan:
    """Turn one finished run into a plan that only fetches its gaps."""
    spec = spec_from_json(json.loads(run.spec_json))
    benchmark = normalise_benchmark(spec.benchmark)
    benchmark_missing = _benchmark_missing(run, benchmark)
    deficient = gap_tickers(run, threshold=threshold)
    reasons = _gap_reasons(run, deficient, threshold=threshold)
    if benchmark_missing:
        reasons = reasons + (f"{benchmark}：沒有基準價格資料",)

    if getattr(run, "quality", None) is None:
        empty = BackfillPlan(tickers=(), benchmark=None, currencies=(),
                             start=spec.start - timedelta(days=BOUNDARY_BUFFER_DAYS),
                             end=spec.end)
        return RunBackfillPlan(plan=empty, deficient=(), reasons=(),
                               benchmark_missing=False,
                               skip_reason=NO_QUALITY_TEXT)
    if not deficient and not benchmark_missing:
        empty = BackfillPlan(tickers=(), benchmark=None, currencies=(),
                             start=spec.start - timedelta(days=BOUNDARY_BUFFER_DAYS),
                             end=spec.end)
        return RunBackfillPlan(plan=empty, deficient=(), reasons=(),
                               benchmark_missing=False, skip_reason=NO_GAP_TEXT)

    tickers = tuple(item.ticker for item in spec.universe
                    if item.ticker in set(deficient))
    wanted = set(tickers)
    instruments = [item for item in spec.universe if item.ticker in wanted]
    currencies = [item.currency for item in instruments
                  if item.currency and item.currency != BASE_CURRENCY]
    if benchmark_missing and benchmark:
        currency = benchmark_currency(benchmark)
        if currency and currency != BASE_CURRENCY:
            currencies.append(currency)

    start = spec.start
    if spec.weighting is Weighting.MOMENTUM and instruments:
        try:
            anchor = strategy_anchor(spec)
            starts = [plan.warmup_start
                      for plan in (plan_warmup(spec, item, anchor=anchor)
                                   for item in instruments)
                      if plan.warmup_start is not None]
        except Exception:  # a missing calendar must not block the plan
            starts = []
        if starts:
            start = min([spec.start, *starts])

    plan = BackfillPlan(
        tickers=tickers,
        benchmark=benchmark if benchmark_missing else None,
        currencies=_dedupe(currencies),
        start=start - timedelta(days=BOUNDARY_BUFFER_DAYS),
        end=spec.end,
    )
    return RunBackfillPlan(plan=plan, deficient=tickers, reasons=reasons,
                           benchmark_missing=benchmark_missing)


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
    repository_path: Path | str,
    price_updater: Callable[..., PriceUpdateOutcome] = update_prices,
    fx_updater: Callable[..., FxUpdateOutcome] = update_fx,
    now: datetime | None = None,
) -> BackfillResult:
    """Download and store the plan through the existing pipelines.

    ``repository_path`` is required: falling back to the production database
    would let a test or an embedded caller write live data by accident (P1-A).

    Every updater call is isolated: one failure becomes a message and the
    others still run.  The repository handle is closed in ``finally``.
    """
    if repository_path is None or str(repository_path).strip() == "":
        raise ValueError("run_backfill 需要明確的 repository_path，不可落回 production DB")
    if plan.is_empty:
        return BackfillResult(plan=plan, messages=(EMPTY_PLAN_TEXT,), ok=True)

    path = Path(repository_path)
    messages: list[str] = []
    errors: list[str] = []
    prices: PriceUpdateOutcome | None = None
    benchmark: PriceUpdateOutcome | None = None
    fx: FxUpdateOutcome | None = None
    ok = True

    def note_skipped(outcome: Any) -> None:
        """Record ``skipped`` rows as failures, not as a silent success.

        P1: one skipped ticker among successful ones must not be reported as
        "已補齊"; the GUI keeps saying so until ``ok`` is False here.
        """
        nonlocal ok
        skipped = _skipped_messages(outcome)
        if not skipped:
            return
        messages.extend(skipped)
        errors.extend(skipped)
        ok = False

    repository = Repository(path, allow_production=True)
    try:
        if plan.tickers:
            try:
                prices = price_updater(PriceRequest(
                    list(plan.tickers), plan.start, plan.end), repository)
                messages.append(_price_message("價格", prices))
                note_skipped(prices)
                if not prices.series:
                    ok = False
                    if not prices.skipped:
                        message = "價格：沒有取得任何序列"
                        messages.append(message)
                        errors.append(message)
            except Exception as exc:
                ok = False
                message = f"價格：下載失敗（{exc}）"
                messages.append(message)
                errors.append(message)

        if plan.benchmark and plan.benchmark not in plan.tickers:
            try:
                benchmark = price_updater(PriceRequest(
                    [plan.benchmark], plan.start, plan.end), repository)
                messages.append(
                    f"基準 {plan.benchmark}：{len(benchmark.series)} 個序列、"
                    f"{benchmark.downloads} 次下載")
                note_skipped(benchmark)
                if not benchmark.series:
                    ok = False
                    if not benchmark.skipped:
                        message = f"基準 {plan.benchmark}：沒有取得任何序列"
                        messages.append(message)
                        errors.append(message)
            except Exception as exc:
                ok = False
                message = f"基準 {plan.benchmark}：下載失敗（{exc}）"
                messages.append(message)
                errors.append(message)

        if plan.currencies:
            try:
                fx = fx_updater(FxRequest(
                    list(plan.currencies), plan.start, plan.end), repository)
                messages.append(_fx_message("匯率", fx))
                note_skipped(fx)
                if not fx.series:
                    ok = False
                    if not fx.skipped:
                        message = "匯率：沒有取得任何序列"
                        messages.append(message)
                        errors.append(message)
            except Exception as exc:
                ok = False
                message = f"匯率：下載失敗（{exc}）"
                messages.append(message)
                errors.append(message)
    finally:
        repository.close()

    return BackfillResult(plan=plan, prices=prices, benchmark=benchmark,
                          fx=fx, messages=tuple(messages), ok=ok,
                          errors=tuple(errors))


__all__ = [
    "BASE_CURRENCY",
    "BOUNDARY_BUFFER_DAYS",
    "BackfillPlan",
    "BackfillResult",
    "EMPTY_PLAN_TEXT",
    "GAP_THRESHOLD",
    "NO_GAP_TEXT",
    "NO_QUALITY_TEXT",
    "RunBackfillPlan",
    "gap_tickers",
    "plan_backfill",
    "plan_backfill_for_run",
    "run_backfill",
]
