# -*- coding: utf-8 -*-
"""Stage C: the backtest window and the pure presentation helpers behind it.

Two rules shape this module:

* the form converts and constructs a :class:`StrategySpec`; it does **not**
  re-implement the engine's validation, so an input the engine would reject
  must come back as a ``BacktestSpecError`` from ``StrategySpec`` itself;
* every result panel is rendered from the persisted ``BacktestRun`` (its
  ``metrics``, ``trades``, ``equity_curve``, ``spec_json``, ``costs_json``),
  never from numbers recomputed in the GUI.

Cost source is request metadata (``request_cost_source``) and is only shown as
"this request's mode" for a freshly created run.  For a reused or historical
run the original mode is not persisted, so the window says so instead of
guessing from the numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import json
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from fa import config
from fa.application import backtesting as service
from fa.application import data_backfill as backfill_service
from fa.application import reporting as reporting_service
from fa.application import strategies as strategy_service
from fa.backtesting.models import (
    COST_MODEL_DEFAULT,
    BacktestRun,
    BacktestSpecError,
    CostModel,
    Instrument,
    RebalanceRule,
    StrategySpec,
    Weighting,
)
from fa.gui.formatting import (MISSING, anchor_text, anomaly_summary_lines,
                               backfill_lines, benchmark_rows,
                               bps_from_ratio, date_text, drawdown_rows,
                               exposure_rows, money, number, order_rows, pct,
                               pct_from_bps, pct_from_ratio, performance_rows,
                               quality_grade_text, quality_rows, rebalance_rows,
                               rolling_rows, weights_preview,
                               weights_preview_text)
from fa.gui.worker import WorkerBridge

COST_MODE_DEFAULT = "default"
COST_MODE_CUSTOM = "custom"
WEIGHTINGS = ("equal", "fixed", "momentum")
FREQUENCIES = ("daily", "weekly", "monthly", "quarterly")
RUNNING_STATE = "running"
IDLE_STATE = "idle"
ANCHOR_DEFAULTS = {"weekly": "0", "monthly": "1", "quarterly": "1"}

HELP_LINES = (
    "動能窗口：單位是交易日；momentum 時至少 20（20 個交易日約一個月），"
    "其他權重方式不適用。",
    "偏離閾值：0–1 的比例；0.02 = 2.00%；0 代表每次調倉都重算（成本會偏高）。",
    "再平衡錨點：daily 不使用錨點；weekly 為 0=週一…4=週五；monthly／quarterly "
    "為 1–31 的第幾個交易日（31 = 該月最後交易日）。切換頻率時會重設為該頻率預設值。",
    "佣金率：成交金額的比例；0.0005 = 5.0 bps = 0.05%。",
    "滑價／換匯價差：bps；10 bps = 0.10%，20 bps = 0.20%。",
    "初始資金：CNY，必須大於 0。",
    "目標權重：僅 fixed 使用，格式 TICKER=weight，合計必須為 1（誤差 1e-6），"
    "需覆蓋 universe 且不可為負。",
    "標的：每行 ticker,market,currency；market 與 currency 必填，currency 不可為 CNY。",
    "日期：YYYY-MM-DD，開始不可晚於結束。",
    "按「執行前檢查」可看到本次設定的實際錨點、需要的觀測數與提醒；"
    "提醒不阻止執行，但需要確認。",
)

METRIC_ROWS = (
    ("sessions", "交易日", "number"),
    ("trades", "交易筆數", "number"),
    ("cagr", "CAGR", "pct"),
    ("annualised_vol", "年化波動", "pct"),
    ("sharpe", "Sharpe", "number4"),
    ("sortino", "Sortino", "number4"),
    ("max_drawdown", "最大回撤", "pct"),
    ("calmar", "Calmar", "number4"),
    ("turnover", "換手率", "number4"),
    ("hit_rate", "勝率", "pct"),
    ("exposure", "平均曝險", "pct"),
    ("cost_drag", "成本拖累", "pct"),
    ("total_costs_base", "總成本（CNY）", "money"),
)


@dataclass
class BacktestForm:
    """The raw widget values, and their conversion to / from a spec."""

    spec_id: str = "stage-c-demo"
    universe: list[dict[str, str]] = field(
        default_factory=lambda: [{"ticker": "LLY", "market": "US", "currency": "USD"}]
    )
    start: str = ""
    end: str = ""
    initial_capital: str = "1000000"
    weighting: str = "equal"
    rebalance_frequency: str = "monthly"
    rebalance_anchor: str = "1"
    target_weights: str = ""
    momentum_window: str = ""
    drift_threshold: str = "0.02"
    benchmark: str = ""
    cost_mode: str = COST_MODE_DEFAULT
    commission_rate: str = "0.0005"
    min_commission: str = "0.0"
    slippage_bps: str = "10.0"
    fx_spread_bps: str = "20.0"

    # -- conversion ---------------------------------------------------
    def to_spec(self) -> StrategySpec:
        instruments = []
        for row in self.universe:
            ticker = str(row.get("ticker") or "").strip()
            if not ticker:
                continue
            instruments.append(
                Instrument(
                    ticker=ticker,
                    market=str(row.get("market") or "").strip(),
                    currency=str(row.get("currency") or "").strip(),
                )
            )
        anchor_text = str(self.rebalance_anchor or "").strip()
        anchor = int(anchor_text) if anchor_text else None
        momentum_text = str(self.momentum_window or "").strip()
        return StrategySpec(
            spec_id=str(self.spec_id or "").strip(),
            universe=tuple(instruments),
            weighting=Weighting(str(self.weighting or "equal")),
            start=_parse_date(self.start, "start"),
            end=_parse_date(self.end, "end"),
            initial_capital=_parse_float(self.initial_capital, "initial_capital"),
            rebalance=RebalanceRule(
                frequency=str(self.rebalance_frequency or "monthly"),
                anchor=anchor,
            ),
            target_weights=_parse_weights(self.target_weights),
            momentum_window=int(momentum_text) if momentum_text else None,
            drift_threshold=_parse_float(self.drift_threshold, "drift_threshold"),
            benchmark=service.normalise_benchmark(str(self.benchmark or "").strip() or None),
            costs=self._costs(),
        )

    def _costs(self) -> CostModel | object:
        if str(self.cost_mode or COST_MODE_DEFAULT) != COST_MODE_CUSTOM:
            return COST_MODEL_DEFAULT
        return CostModel(
            commission_rate=_parse_float(self.commission_rate, "commission_rate"),
            min_commission=_parse_float(self.min_commission, "min_commission"),
            slippage_bps=_parse_float(self.slippage_bps, "slippage_bps"),
            fx_spread_bps=_parse_float(self.fx_spread_bps, "fx_spread_bps"),
        )

    @classmethod
    def from_spec(cls, spec: StrategySpec) -> "BacktestForm":
        costs = spec.costs
        explicit = costs is not COST_MODEL_DEFAULT
        form = cls(
            spec_id=spec.spec_id,
            universe=[
                {"ticker": item.ticker, "market": item.market,
                 "currency": item.currency}
                for item in spec.universe
            ],
            start=spec.start.isoformat(),
            end=spec.end.isoformat(),
            initial_capital=repr(float(spec.initial_capital)),
            weighting=spec.weighting.value,
            rebalance_frequency=spec.rebalance.frequency.value,
            rebalance_anchor="" if spec.rebalance.anchor is None
            else str(spec.rebalance.anchor),
            target_weights=", ".join(
                f"{ticker}={weight}"
                for ticker, weight in spec.target_weights.items()
            ),
            momentum_window="" if spec.momentum_window is None
            else str(spec.momentum_window),
            drift_threshold=repr(float(spec.drift_threshold)),
            benchmark=spec.benchmark or "",
            cost_mode=COST_MODE_CUSTOM if explicit else COST_MODE_DEFAULT,
        )
        if explicit:
            form.commission_rate = repr(float(costs.commission_rate))
            form.min_commission = repr(float(costs.min_commission))
            form.slippage_bps = repr(float(costs.slippage_bps))
            form.fx_spread_bps = repr(float(costs.fx_spread_bps))
        return form


def _parse_float(value: Any, label: str) -> float:
    text = str(value if value is not None else "").strip()
    if not text:
        raise BacktestSpecError(f"{label} 不可為空")
    try:
        return float(text)
    except ValueError as exc:
        raise BacktestSpecError(f"{label} 不是數字：{text!r}") from exc


def _parse_date(value: Any, label: str) -> date:
    text = str(value or "").strip()
    if not text:
        raise BacktestSpecError(f"{label} 不可為空（YYYY-MM-DD）")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise BacktestSpecError(f"{label} 不是有效日期：{text!r}") from exc


def _parse_weights(value: Any) -> dict[str, float]:
    text = str(value or "").strip()
    weights: dict[str, float] = {}
    if not text:
        return weights
    for part in text.replace("\n", ",").split(","):
        chunk = part.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise BacktestSpecError(f"target_weights 需為 TICKER=weight：{chunk!r}")
        ticker, raw = chunk.split("=", 1)
        ticker = ticker.strip().upper()
        if not ticker:
            raise BacktestSpecError(f"target_weights 缺少代碼：{chunk!r}")
        weights[ticker] = _parse_float(raw, f"target_weights[{ticker}]")
    return weights


# ---------------------------------------------------------------------------
# F4: pre-run check (pure; no database, no engine, no writes)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PreRunCheck:
    """The result of pressing 「執行前檢查」 for the current form values."""

    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    facts: tuple[tuple[str, str], ...]
    description: Any = None


def check_form(form: BacktestForm) -> PreRunCheck:
    """Validate the form and describe the spec it would build.

    ``to_spec()`` stays authoritative: an invalid form returns its error and no
    facts at all, so the panel never shows half a configuration.  Warnings come
    from ``StrategySpec.warnings()`` and are *not* errors — the caller decides
    whether to ask for confirmation.
    """
    try:
        spec = form.to_spec()
    except BacktestSpecError as exc:
        return PreRunCheck((str(exc),), (), ())
    description = service.describe_strategy(spec)
    anchor = "—" if description.anchor is None else description.anchor.isoformat()
    facts = (
        ("期間", f"{spec.start.isoformat()} → {spec.end.isoformat()}"
                 f"（{description.period_days} 天）"),
        ("策略錨點", anchor),
        ("再平衡", description.rebalance_text),
        ("動能", description.momentum_text),
        ("權重", description.weights_text),
        ("成本", description.cost_text),
        ("標的", description.universe_text),
    )
    return PreRunCheck((), tuple(description.warnings), facts, description)


# ---------------------------------------------------------------------------
# Result panels (pure)
# ---------------------------------------------------------------------------
def _value(value: Any, kind: str) -> str:
    if value is None:
        return MISSING
    if kind == "pct":
        return pct(value)
    if kind == "money":
        return money(value)
    if kind == "number":
        return number(value, digits=0)
    if kind == "number4":
        return number(value, digits=4)
    return str(value)


def _json_mapping(value: Any) -> dict[str, Any]:
    """Persisted payloads are canonical JSON strings in the database."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def summary_rows(run: BacktestRun, *, created: bool,
                 request_cost_source: str) -> list[tuple[str, str]]:
    spec_payload = _json_mapping(run.spec_json)
    fingerprint = run.data_fingerprint or ""
    rows = [
        ("Run ID", run.run_id),
        ("策略 ID", str(spec_payload.get("spec_id") or run.spec_id)),
        ("期間", f"{date_text(run.start)} → {date_text(run.end)}"),
        ("初始資金（CNY）", money(_initial_capital(run))),
        ("模型版本", run.model_version),
        ("資料指紋", f"{fingerprint[:12]}…" if fingerprint else MISSING),
        ("前視狀態", run.look_ahead_status),
        ("策略版本", run.strategy_version_id or MISSING),
        ("異常筆數", str(len(run.anomalies))),
        ("執行狀態", "Completed"),
        ("重用狀態",
         f"重用既有 run（版本 {_version_label(run.strategy_version_id)}）"
         if not created else "Created（本次新建）"),
    ]
    return rows


def _version_label(value: str | None) -> str:
    """Short, readable label for a strategy version id."""
    text = str(value or "").strip()
    if not text:
        return MISSING
    return text if len(text) <= 12 else f"{text[:8]}…"


def _initial_capital(run: BacktestRun) -> float | None:
    spec_payload = _json_mapping(run.spec_json)
    try:
        return float(spec_payload.get("initial_capital"))
    except (TypeError, ValueError):
        return None


def runtime_rows(run: BacktestRun) -> list[tuple[str, str]]:
    spec_payload = _json_mapping(run.spec_json)
    runtime = spec_payload.get("runtime") or {}
    if not isinstance(runtime, Mapping):
        runtime = {}
    costs = _json_mapping(run.costs_json)
    rows = [
        ("決策延遲（分鐘）", _value(runtime.get("decision_lag_minutes"), "raw")),
        ("執行延遲（交易日）", _value(runtime.get("execution_lag_sessions"), "raw")),
        ("零股（fractional_shares）",
         "是" if runtime.get("fractional_shares") is True
         else "否" if runtime.get("fractional_shares") is False else MISSING),
        ("無風險利率", _value(runtime.get("risk_free_rate"), "pct")),
        ("佣金率", _value(costs.get("commission_rate"), "raw")),
        ("最低佣金（CNY）", money(costs.get("min_commission"))),
        ("滑價（bps）", _value(costs.get("slippage_bps"), "raw")),
        ("換匯價差（bps）", _value(costs.get("fx_spread_bps"), "raw")),
    ]
    return rows


def cost_source_rows(run: BacktestRun, *, created: bool,
                     request_cost_source: str) -> list[tuple[str, str]]:
    costs = _json_mapping(run.costs_json)
    rows = [
        ("成本來源", "本次請求模式：" + (
            "預設（FA_BACKTEST_*）" if request_cost_source == service.COST_SOURCE_DEFAULT
            else "自訂")
         if created else service.UNKNOWN_COST_SOURCE_TEXT),
        ("佣金率", _value(costs.get("commission_rate"), "raw")),
        ("最低佣金", money(costs.get("min_commission"))),
        ("滑價（bps）", _value(costs.get("slippage_bps"), "raw")),
        ("換匯價差（bps）", _value(costs.get("fx_spread_bps"), "raw")),
    ]
    return rows


def metrics_rows(run: BacktestRun) -> list[tuple[str, str, str]]:
    metrics = run.metrics
    return [
        (label, getattr(metrics, attribute, None), kind)
        for attribute, label, kind in METRIC_ROWS
    ]


def equity_rows(run: BacktestRun) -> list[tuple[str, str, str, str, str, str, str]]:
    rows = []
    for point in run.equity_curve:
        rows.append((
            date_text(point.session),
            money(point.cash_base),
            money(point.holdings_base),
            money(point.total_base),
            pct(point.exposure, signed=False),
            money(point.benchmark_base) if point.benchmark_base is not None else MISSING,
            pct(point.drawdown) if point.drawdown is not None else MISSING,
        ))
    return rows


def trade_rows(run: BacktestRun) -> list[tuple[str, ...]]:
    rows = []
    for trade in run.trades:
        rows.append((
            date_text(trade.session),
            trade.ticker,
            "買入" if trade.side == "buy" else "賣出",
            number(trade.quantity, digits=6),
            number(trade.price_local, digits=4),
            trade.price_source or MISSING,
            number(trade.fx_rate, digits=6) if trade.fx_rate else MISSING,
            trade.fx_source or MISSING,
            money(trade.gross_base),
            money(trade.commission_base),
            money(trade.slippage_base),
            money(trade.fx_spread_base),
            money(trade.net_base),
            trade.reason or MISSING,
        ))
    return rows


def anomaly_lines(run: BacktestRun) -> list[str]:
    """F-grouped anomaly view: counts first, then the first 50 rows."""
    return anomaly_summary_lines([str(item) for item in run.anomalies])


def equity_series(run: BacktestRun) -> tuple[list[float | None], list[float | None]]:
    """Total and benchmark levels for the canvas chart."""
    totals: list[float | None] = []
    benchmarks: list[float | None] = []
    for point in run.equity_curve:
        totals.append(point.total_base)
        benchmarks.append(point.benchmark_base)
    return totals, benchmarks


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class RunOutcome:
    result: service.BacktestRunResult


def _run_job(reporter, form_values: Mapping[str, Any],
             repository_path: str | None,
             strategy_version_id: str | None = None) -> RunOutcome:
    """Worker entry point: build the spec, then run it through the service."""
    reporter.report("建立 StrategySpec 並開始回測…")
    spec = BacktestForm(**dict(form_values)).to_spec()
    outcome = RunOutcome(result=service.run_strategy(
        spec, repository_path, strategy_version_id=strategy_version_id))
    reporter.report("回測完成，讀取已保存結果…")
    return outcome


def _preflight_job(reporter, form_values: Mapping[str, Any],
                   repository_path: str | None):
    """Check momentum history only — no run, no write, no estimator."""
    form = BacktestForm(**form_values)
    spec = form.to_spec()
    reporter.report("檢查動能歷史…")
    return service.preflight_momentum(spec, repository_path)


def _backfill_job(reporter, plan: Any, repository_path: str | None):
    """Worker entry point: download the plan through the price/FX pipelines."""
    reporter.report("下載價格與匯率資料…")
    result = backfill_service.run_backfill(plan, repository_path=repository_path)
    reporter.report("資料補齊結束，重新檢查覆蓋範圍…")
    return result


def _preflight_header(preflight: Any) -> str:
    """One sentence per real situation — never promise a different outcome."""
    if preflight.required_sessions == 0:
        return "此策略不使用動能權重，無需動能預檢"
    if preflight.strategy_ready:
        return "預檢通過"
    if preflight.blocked:
        return "預檢未通過：引擎會在第一個決策日中止"
    ready = len(preflight.ready_tickers)
    total = len(preflight.instruments)
    return (f"預檢部分通過：僅 {ready}/{total} 標的具備歷史，"
            "引擎會以可用標的計算動能")


def _preflight_status(preflight: Any) -> str:
    if preflight.required_sessions == 0:
        return "無需動能預檢"
    if preflight.strategy_ready:
        return "預檢通過"
    return "預檢未通過" if preflight.blocked else "預檢部分通過"


def _form_key(form: BacktestForm) -> str:
    """Stable snapshot of the form, so a stale preflight is never reused."""
    return json.dumps(
        {key: getattr(form, key) for key in form.__dataclass_fields__},
        sort_keys=True, default=str)


HISTORY_STATE_TEXT = {
    "no_historical_records": "無歷史價格",
    "no_pit_visible_records": "有價格，但決策時點前尚未公布",
    "insufficient_history": "有效觀測不足",
    "sufficient": "足夠",
    "calendar-fallback": "日曆未收錄（僅按週末判斷）",
}

GUARD_SUGGESTION = "請先執行『資料預檢』，或補齊歷史資料／縮短動能窗口後再試。"


def history_state_text(state: str) -> str:
    """Human label for a preflight state; unknown values pass through."""
    return HISTORY_STATE_TEXT.get(state, state)


def guard_failure_text(exc: BaseException, title: str) -> list[str]:
    """The verbatim guard message plus one suggestion — never parsed.

    The engine owns the field names (``Decision date`` …), so the panel must not
    translate or reorder them: a GUI that reformats the message can silently
    disagree with the engine about why a run was refused.
    """
    return [title, "", str(exc).rstrip(), "", GUARD_SUGGESTION]


class BacktestWindow(tk.Toplevel):
    """Strategy configuration + persisted results."""

    def __init__(self, master, *, repository_path: str | None = None,
                 on_close=None, registry=None) -> None:
        super().__init__(master)
        self.title("策略回測 — Fund Analyzer")
        self.geometry("1080x760")
        self.minsize(880, 620)
        self.repository_path = repository_path
        self.on_close = on_close
        self.registry = registry
        self.strategy_window = None
        self.experiment_window = None
        self.validation_window = None
        self.state = IDLE_STATE
        self.result: service.BacktestRunResult | None = None
        self._strategy_version_id: str | None = None
        self._strategy_id: str | None = None
        self._suppress_edit = False
        self.preflight = None
        self._preflight_key: str | None = None
        self.worker = WorkerBridge(self)
        self._closed = False
        self.entries: dict[str, ttk.Entry] = {}
        self.vars: dict[str, tk.Variable] = {}
        self._build_ui()

    # -- UI -----------------------------------------------------------
    def _build_ui(self) -> None:
        form = ttk.LabelFrame(self, text="策略設定")
        form.pack(fill="x", padx=8, pady=6)
        self._entry(form, "spec_id", "策略 ID", 0, 0)
        self._entry(form, "start", "開始日期（YYYY-MM-DD）", 0, 2)
        self._entry(form, "end", "結束日期（YYYY-MM-DD）", 0, 4)
        self._entry(form, "initial_capital", "初始資金（CNY）", 1, 0)
        self._combo(form, "weighting", "權重方式", WEIGHTINGS, 1, 2)
        self._combo(form, "rebalance_frequency", "再平衡", FREQUENCIES, 1, 4)
        self._entry(form, "rebalance_anchor", "再平衡錨點（依頻率）", 2, 0)
        self._entry(form, "momentum_window", "動能窗口（交易日）", 2, 2)
        self._entry(form, "drift_threshold", "偏離閾值（0–1）", 2, 4)
        self._entry(form, "benchmark", "基準指數", 3, 0)
        self._entry(form, "target_weights", "目標權重（fixed 時 T=0.5…）", 3, 2)
        self._combo(form, "cost_mode", "成本模式",
                    (COST_MODE_DEFAULT, COST_MODE_CUSTOM), 3, 4)
        self._entry(form, "commission_rate", "佣金率（比例）", 4, 0)
        self._entry(form, "min_commission", "最低佣金（CNY）", 4, 2)
        self._entry(form, "slippage_bps", "滑價（bps）", 4, 4)
        self._entry(form, "fx_spread_bps", "換匯價差（bps）", 5, 0)
        ttk.Label(form, text="標的（每行 ticker,market,currency）").grid(
            row=5, column=2, sticky="w", padx=4, pady=2)
        self.universe_text = tk.Text(form, height=3, width=32)
        self.universe_text.grid(row=5, column=3, columnspan=3, sticky="we", padx=4)
        self.universe_text.insert(
            "1.0", "\n".join("LLY,US,USD" for _ in [0]))

        # F4: labels carry the engine's unit; this block shows the conversion of
        # the value actually typed.  It never rewrites the value.
        preview = ttk.LabelFrame(self, text="即時換算")
        preview.pack(fill="x", padx=8, pady=(0, 6))
        self.preview_text = tk.Text(preview, height=6, wrap="none")
        self.preview_text.pack(fill="x", padx=4, pady=4)

        actions = ttk.Frame(self)
        actions.pack(fill="x", padx=8)
        self.run_button = ttk.Button(actions, text="執行回測",
                                     command=self.submit)
        self.run_button.pack(side="left", padx=4, pady=4)
        self.preflight_button = ttk.Button(
            actions, text="資料預檢", command=self.start_preflight)
        self.preflight_button.pack(side="left", padx=4, pady=4)
        self.save_strategy_button = ttk.Button(
            actions, text="儲存為策略…", command=self.save_as_strategy)
        self.save_strategy_button.pack(side="left", padx=4, pady=4)
        self.strategies_button = ttk.Button(
            actions, text="策略管理…", command=self.open_strategies)
        self.strategies_button.pack(side="left", padx=4, pady=4)
        self.experiment_button = ttk.Button(
            actions, text="建立實驗…", command=self.open_experiments)
        self.experiment_button.pack(side="left", padx=4, pady=4)
        self.validation_button = ttk.Button(
            actions, text="建立驗證…", command=self.open_validations)
        self.validation_button.pack(side="left", padx=4, pady=4)
        self.status_var = tk.StringVar(value="Idle")
        ttk.Label(actions, textvariable=self.status_var).pack(side="left", padx=10)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=6)
        self.summary_text = self._text_tab("摘要")
        self.metrics_tree = self._tree_tab(
            "指標", ("指標", "值"), (200, 200))
        # F5: derived views of the persisted run — no extra storage.
        performance_frame = ttk.Frame(self.notebook)
        self.performance_tree = ttk.Treeview(
            performance_frame, columns=("項目", "值"), show="headings", height=12)
        self.performance_tree.heading("項目", text="項目")
        self.performance_tree.heading("值", text="值")
        self.performance_tree.column("項目", width=230, anchor="w")
        self.performance_tree.column("值", width=240, anchor="w")
        self.performance_tree.pack(fill="both", expand=True)
        self.drawdown_tree = ttk.Treeview(
            performance_frame,
            columns=("峰值", "谷底", "回復", "深度", "到谷底", "回復交易日"),
            show="headings", height=6)
        for name, width in zip(
                ("峰值", "谷底", "回復", "深度", "到谷底", "回復交易日"),
                (110, 110, 110, 90, 80, 100)):
            self.drawdown_tree.heading(name, text=name)
            self.drawdown_tree.column(name, width=width, anchor="w")
        self.drawdown_tree.pack(fill="x")
        self.notebook.add(performance_frame, text="績效分析")
        self.rolling_tree = self._tree_tab(
            "滾動績效",
            ("窗口", "交易日", "總報酬", "年化波動", "Sharpe", "視窗內最大回撤"),
            (60, 110, 110, 110, 90, 130))
        self.runtime_tree = self._tree_tab(
            "執行設定（唯讀）", ("項目", "值"), (240, 260))
        self.cost_tree = self._tree_tab(
            "成本來源", ("項目", "值"), (240, 320))
        self.equity_tree = self._tree_tab(
            "權益曲線",
            ("交易日", "現金", "持倉", "總資產", "曝險", "基準", "回撤"),
            (110, 110, 110, 120, 90, 110, 90))
        self.chart = tk.Canvas(self.notebook, width=600, height=220,
                               background="white", highlightthickness=0)
        self.notebook.add(self.chart, text="資產走勢")
        self.trades_tree = self._tree_tab(
            "交易明細",
            ("交易日", "代碼", "方向", "數量", "價格", "價格來源", "匯率",
             "匯率來源", "成交額", "佣金", "滑價", "匯差", "淨額", "原因"),
            (100, 80, 60, 100, 90, 80, 80, 80, 110, 80, 80, 80, 110, 140))
        self.anomaly_text = self._text_tab("異常")
        self.rebalances_tree = self._tree_tab(
            "調倉事件",
            ("交易日", "執行日", "狀態", "權益", "Drift", "執行", "跳過"),
            (110, 110, 130, 130, 90, 70, 70))
        self.orders_tree = self._tree_tab(
            "訂單明細",
            ("交易日", "代碼", "方向", "狀態", "目標權重", "要求數量",
             "成交數量", "價格", "匯率", "成交額", "成本", "備註"),
            (110, 80, 60, 150, 100, 100, 100, 90, 90, 110, 90, 160))
        # F3: summary above, per-asset coverage below, both read-only.
        quality_frame = ttk.Frame(self.notebook)
        self.quality_summary = tk.Text(quality_frame, height=6, wrap="none")
        self.quality_summary.pack(fill="x")
        self.quality_tree = ttk.Treeview(
            quality_frame,
            columns=("代碼", "市場", "交易日", "有價日", "價格覆蓋",
                     "匯率覆蓋", "動能覆蓋", "Stale", "排除原因"),
            show="headings")
        for name, width in zip(
                ("代碼", "市場", "交易日", "有價日", "價格覆蓋", "匯率覆蓋",
                 "動能覆蓋", "Stale", "排除原因"),
                (90, 80, 80, 80, 100, 100, 100, 70, 160)):
            self.quality_tree.heading(name, text=name)
            self.quality_tree.column(name, width=width, anchor="w")
        quality_scroll = ttk.Scrollbar(quality_frame, orient="vertical",
                                       command=self.quality_tree.yview)
        self.quality_tree.configure(yscrollcommand=quality_scroll.set)
        # Pack the gap button first so a short window cannot hide it.
        self.gap_button = ttk.Button(
            quality_frame, text="補齊本次缺口",
            command=self.start_gap_backfill)
        self.gap_button.pack(side="bottom", anchor="w", padx=6, pady=4)
        self.gap_button.state(["disabled"])
        self.quality_tree.pack(side="left", fill="both", expand=True)
        quality_scroll.pack(side="right", fill="y")
        self.notebook.add(quality_frame, text="資料品質")
        self.preflight_text = self._text_tab("資料預檢")
        self._fill_text(self.preflight_text, [("狀態", "尚未預檢")])
        self.check_text = self._text_tab("執行前檢查")
        self.check_frame = self.check_text.master
        self.backfill_button = ttk.Button(
            self.check_frame, text="補齊資料並重新檢查",
            command=self.start_backfill)
        self.backfill_button.pack(side="bottom", fill="x", padx=6, pady=4)
        self.last_backfill: Any = None
        self._backfill_at = 0.0
        self.help_text = self._text_tab("參數說明")
        self.help_text.insert("end", "\n".join(HELP_LINES) + "\n")
        self.failure_text = self._text_tab("失敗原因")
        self.failure_frame = self.failure_text.master
        self.last_check: PreRunCheck | None = None
        self.last_coverage: service.CoverageCheck | None = None
        self._coverage_key: tuple[str, int | None] | None = None
        self._preview_job: str | None = None
        for key in ("weighting", "cost_mode"):
            self.vars[key].trace_add("write", lambda *_: self._on_mode_change())
        self.vars["rebalance_frequency"].trace_add(
            "write", lambda *_: self._on_frequency_reset())
        for entry in self.entries.values():
            entry.bind("<KeyRelease>", lambda *_: self._on_field_edit())
        self.universe_text.bind("<KeyRelease>", lambda *_: self._on_field_edit())
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self._on_mode_change()

    # -- F4: live previews --------------------------------------------
    def _mark_form_edited(self) -> None:
        """Any edit breaks the link to the loaded strategy version.

        A run stores the spec it actually used; stamping it with a version the
        form no longer matches would record the wrong provenance.  The user can
        re-link by saving the form as a new version.
        """
        if self._suppress_edit:
            return
        if self._strategy_version_id is not None:
            self._strategy_version_id = None
            self.status_var.set(
                "表單已修改：執行時不會連結到版本；請先儲存為新版本再執行")

    def _on_field_edit(self) -> None:
        """A text field changed: drop the version link, then preview."""
        self._mark_form_edited()
        self._schedule_preview()

    def _on_mode_change(self) -> None:
        """Weighting / cost mode / frequency changed: retarget the form state."""
        self._mark_form_edited()
        self._sync_field_state()
        self._schedule_preview()

    def _schedule_preview(self) -> None:
        """Coalesce keystrokes into one preview refresh (pure UI timing)."""
        if self._closed:
            return
        if self._preview_job is not None:
            try:
                self.after_cancel(self._preview_job)
            except Exception:  # pragma: no cover - widget already gone
                pass
        self._preview_job = self.after_idle(self._refresh_preview)

    def _refresh_preview(self) -> None:
        self._preview_job = None
        if self._closed:
            return
        form = self.form_values()
        lines: list[str] = []
        weighting = form.weighting
        window = str(form.momentum_window or "").strip()
        if weighting != "momentum":
            lines.append("動能窗口：—（僅 momentum 使用）")
        elif window:
            lines.append(f"動能窗口：{window} 個交易日（≥20，約一個月）")
        else:
            lines.append("動能窗口：未填（momentum 需要，≥20）")
        lines.append(f"偏離閾值：{form.drift_threshold or '—'} = "
                     f"{pct_from_ratio(form.drift_threshold)}"
                     if str(form.drift_threshold or '').strip()
                     else "偏離閾值：—")
        lines.append(f"佣金率：{form.commission_rate or '—'} = "
                     f"{bps_from_ratio(form.commission_rate)} = "
                     f"{pct_from_ratio(form.commission_rate)}")
        lines.append(f"滑價：{form.slippage_bps or '—'} bps = "
                     f"{pct_from_bps(form.slippage_bps)}"
                     f"　換匯價差：{form.fx_spread_bps or '—'} bps = "
                     f"{pct_from_bps(form.fx_spread_bps)}")
        warn_line = 0
        if weighting == "fixed":
            preview = weights_preview(form.target_weights)
            lines.append(f"目標權重：{weights_preview_text(preview)}")
            if not preview.ok:
                warn_line = len(lines)
        else:
            lines.append(f"目標權重：由 {weighting} 規則決定")
        lines.append("再平衡錨點：" + anchor_text(form.rebalance_frequency,
                                                 form.rebalance_anchor))
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("end", "\n".join(lines) + "\n")
        self.preview_text.tag_configure("warn", foreground="#b00020")
        self.preview_text.tag_remove("warn", "1.0", "end")
        if warn_line:
            self.preview_text.tag_add("warn", f"{warn_line}.0",
                                      f"{warn_line}.end")

    def _sync_field_state(self) -> None:
        """Only the selected weighting / cost mode is editable; anchor follows."""
        weighting = self.vars["weighting"].get()
        self.entries["target_weights"].configure(
            state="normal" if weighting == "fixed" else "disabled")
        self.entries["momentum_window"].configure(
            state="normal" if weighting == "momentum" else "disabled")
        custom = self.vars["cost_mode"].get() == COST_MODE_CUSTOM
        for key in ("commission_rate", "min_commission",
                    "slippage_bps", "fx_spread_bps"):
            self.entries[key].configure(state="normal" if custom else "disabled")
        self._sync_anchor()

    def _sync_anchor(self) -> None:
        """``anchor`` means a weekday, a day of the month, or nothing at all."""
        frequency = self.vars["rebalance_frequency"].get()
        entry = self.entries["rebalance_anchor"]
        if frequency == "daily":
            # ttk entries ignore edits while disabled, so clear it first.
            entry.configure(state="normal")
            entry.delete(0, "end")
            entry.configure(state="disabled")
            return
        entry.configure(state="normal")
        default = ANCHOR_DEFAULTS.get(frequency)
        if default is None:
            return
        text = str(entry.get() or "").strip()
        try:
            value = int(text)
        except ValueError:
            value = -1
        valid = 0 <= value <= 4 if frequency == "weekly" else 1 <= value <= 31
        if not valid:
            entry.delete(0, "end")
            entry.insert(0, default)

    def _on_frequency_reset(self) -> None:
        """Changing frequency always resets the anchor to that frequency's default."""
        self._mark_form_edited()
        frequency = self.vars["rebalance_frequency"].get()
        entry = self.entries["rebalance_anchor"]
        default = ANCHOR_DEFAULTS.get(frequency, "")
        # A disabled ttk entry silently ignores delete/insert.
        entry.configure(state="normal")
        entry.delete(0, "end")
        if default:
            entry.insert(0, default)
        self._sync_anchor()
        self._schedule_preview()

    def _on_tab_changed(self, _event=None) -> None:
        """Opening 「執行前檢查」 refreshes it from the current values."""
        if hasattr(self, "check_frame"):
            try:
                selected = self.notebook.nametowidget(self.notebook.select())
            except Exception:  # pragma: no cover - no selection yet
                return
            if selected is self.check_frame:
                self._show_check(check_form(self.form_values()))

    def _entry(self, parent, key: str, label: str, row: int, column: int) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w",
                                           padx=4, pady=2)
        entry = ttk.Entry(parent, width=18)
        entry.grid(row=row, column=column + 1, sticky="we", padx=4)
        self.entries[key] = entry
        defaults = BacktestForm()
        entry.insert(0, str(getattr(defaults, key, "")))

    def _combo(self, parent, key: str, label: str,
               values: Sequence[str], row: int, column: int) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky="w",
                                           padx=4, pady=2)
        var = tk.StringVar(value=str(values[0]))
        combo = ttk.Combobox(parent, textvariable=var, values=list(values),
                             state="readonly", width=16)
        combo.grid(row=row, column=column + 1, sticky="we", padx=4)
        self.vars[key] = var

    def _text_tab(self, title: str) -> tk.Text:
        frame = ttk.Frame(self.notebook)
        text = tk.Text(frame, height=8, wrap="none")
        text.pack(fill="both", expand=True)
        self.notebook.add(frame, text=title)
        return text

    def _tree_tab(self, title: str, columns: Sequence[str],
                  widths: Sequence[int]) -> ttk.Treeview:
        frame = ttk.Frame(self.notebook)
        tree = ttk.Treeview(frame, columns=list(columns), show="headings")
        for name, width in zip(columns, widths):
            tree.heading(name, text=name)
            tree.column(name, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.notebook.add(frame, text=title)
        return tree

    # -- form values --------------------------------------------------
    def form_values(self) -> BacktestForm:
        defaults = BacktestForm()
        values = {}
        for key in ("spec_id", "start", "end", "initial_capital",
                    "rebalance_anchor", "momentum_window", "drift_threshold",
                    "benchmark", "target_weights", "commission_rate",
                    "min_commission", "slippage_bps", "fx_spread_bps"):
            values[key] = self.entries[key].get()
        for key in ("weighting", "rebalance_frequency", "cost_mode"):
            values[key] = self.vars[key].get()
        rows = []
        for line in self.universe_text.get("1.0", "end").splitlines():
            parts = [part.strip() for part in line.split(",")]
            if not parts or not parts[0]:
                continue
            rows.append({
                "ticker": parts[0],
                "market": parts[1] if len(parts) > 1 else "",
                "currency": parts[2] if len(parts) > 2 else "",
            })
        values["universe"] = rows or defaults.universe
        return BacktestForm(**values)

    # -- coverage -----------------------------------------------------
    def _repository_stamp(self) -> int | None:
        """mtime of the coverage database, so an ingest invalidates the cache."""
        if self.repository_path is None:
            return None
        try:
            return Path(self.repository_path).stat().st_mtime_ns
        except OSError:
            return None

    def _coverage_check(self, form: BacktestForm) -> service.CoverageCheck | None:
        """Stored price/FX coverage of the current form (read-only, cached)."""
        if self.repository_path is None:
            # No database was injected (tests, or an embedding caller): a
            # coverage hint must never silently open the production file.
            return None
        try:
            spec = form.to_spec()
        except BacktestSpecError:
            self.last_coverage = None
            self._coverage_key = None
            return None
        key = (_form_key(form), self._repository_stamp())
        if self._coverage_key == key:
            return self.last_coverage
        try:
            coverage = service.inspect_data_coverage(
                spec, repository_path=self.repository_path)
        except Exception as exc:  # a coverage hint must never break the form
            self.status_var.set(f"資料覆蓋檢查失敗：{exc}")
            self.last_coverage = None
            self._coverage_key = None
            return None
        self.last_coverage = coverage
        self._coverage_key = key
        return coverage

    def _coverage_lines(self, coverage: service.CoverageCheck | None
                        ) -> list[tuple[str, str]]:
        """The 資料覆蓋 block of the pre-run check panel."""
        if coverage is None:
            return []
        if coverage.tradable_start is None or coverage.tradable_end is None:
            head = "沒有可交易的日期"
        else:
            head = f"{coverage.tradable_start} → {coverage.tradable_end}"
        if not coverage.complete:
            head += "（部分標的缺資料）"
        lines = [("資料覆蓋（非 PIT）", head)]
        if not coverage.complete:
            lines.append(("覆蓋範圍", "以上窗口僅適用於有資料的標的"))
        for index, message in enumerate(coverage.messages, start=1):
            lines.append((f"覆蓋提醒 {index}", message))
        return lines

    # -- execution ----------------------------------------------------
    def _show_check(self, check: PreRunCheck,
                    coverage: service.CoverageCheck | None = None,
                    *, focus: bool = True) -> None:
        """Render the pre-run check (and the optional coverage warning)."""
        self.last_check = check
        lines: list[tuple[str, str]] = []
        if check.errors:
            lines.append(("狀態", "設定錯誤，尚不能執行"))
            for index, message in enumerate(check.errors, start=1):
                lines.append((f"錯誤 {index}", message))
        else:
            lines.append(("狀態", "可以執行" if not check.warnings else "可以執行（有提醒）"))
            lines.extend(check.facts)
            for index, message in enumerate(check.warnings, start=1):
                lines.append((f"提醒 {index}", message))
        lines.extend(self._coverage_lines(coverage))
        self._fill_text(self.check_text, lines)
        if not focus:
            return
        try:
            self.notebook.select(self.check_frame)
        except Exception:  # pragma: no cover - tab already gone
            pass

    def submit(self) -> None:
        if self.state == RUNNING_STATE or self._closed:
            return
        if self.worker.is_running:
            # P2-2: a backfill may be running; running the backtest now would
            # raise from WorkerBridge.submit inside the Tk callback.
            self.status_var.set("背景工作進行中，請稍候再執行回測")
            return
        form = self.form_values()
        check = check_form(form)
        if check.errors:
            self._show_check(check)
            self.status_var.set(f"設定錯誤：{check.errors[0]}")
            return
        if check.warnings:
            if not messagebox.askyesno(
                    "執行前提醒",
                    "\n".join(check.warnings) + "\n\n仍要執行嗎？"):
                self.status_var.set("已取消：有未確認的提醒")
                return
        coverage = self._coverage_check(form)
        if coverage is None:
            if self.repository_path is not None:
                # A database was supplied but could not be read: never turn a
                # failed check into a silent pass.
                self._show_check(check)
                self.status_var.set("無法檢查資料覆蓋，未執行")
                return
        elif coverage.tradable_start is None:
            self._show_check(check, coverage)
            try:
                self.notebook.select(self.check_frame)
            except Exception:  # pragma: no cover - tab already gone
                pass
            messagebox.showerror(
                "無法回測",
                "此期間沒有同時具備價格與匯率的交易日。\n\n"
                + "\n".join(coverage.messages)
                + "\n\n請先按「補齊資料並重新檢查」。")
            if config.BACKTEST_AUTO_BACKFILL:
                self.start_backfill(auto=True)
                self.status_var.set("資料不足，已開始補齊")
            else:
                self.status_var.set("資料不足，未執行")
            return
        elif not coverage.complete:
            if not messagebox.askyesno(
                    "部分標的缺資料",
                    "以下標的沒有完整價格或匯率：\n"
                    + "\n".join(coverage.messages)
                    + "\n\n仍要執行嗎？"):
                self.status_var.set("已取消：部分標的缺資料")
                return
        if coverage is not None and coverage.messages:
            self._show_check(check, coverage, focus=False)
        key = _form_key(form)
        if (self.preflight is not None and self._preflight_key == key
                and self.preflight.required_sessions > 0
                and self.preflight.blocked):
            if not messagebox.askyesno(
                    "預檢未通過",
                    "沒有任何標的能在第一個決策時點取得足夠的動能歷史，"
                    "引擎會中止且不會建立回測結果。\n\n仍要執行嗎？"):
                self.status_var.set("已取消：預檢未通過")
                return
        self.state = RUNNING_STATE
        self.status_var.set("Running 執行中…")
        self.run_button.state(["disabled"])
        self.worker.submit(
            _run_job,
            {key: getattr(form, key) for key in form.__dataclass_fields__},
            self.repository_path,
            self._strategy_version_id,
            on_result=self._on_result,
            on_progress=self._on_progress,
        )

    # -- data backfill -------------------------------------------------
    def start_backfill(self, *, auto: bool = False) -> None:
        """Download the strategy's price/FX data, then re-check coverage.

        This is the only GUI path that writes market data; it never runs a
        backtest afterwards and it confirms the production-DB side effect
        unless ``auto`` is set explicitly.
        """
        if self._closed or self.state == RUNNING_STATE or self.worker.is_running:
            return
        now = time.monotonic()
        if now - self._backfill_at < 30.0:
            self.status_var.set("補齊間隔過短，請稍後再試")
            return
        form = self.form_values()
        check = check_form(form)
        if check.errors:
            self._show_check(check)
            self.status_var.set(f"設定錯誤：{check.errors[0]}")
            return
        try:
            spec = form.to_spec()
        except BacktestSpecError as exc:
            self._show_check(check)
            self.status_var.set(f"設定錯誤：{exc}")
            return
        plan = backfill_service.plan_backfill(spec)
        if plan.is_empty:
            self.status_var.set(backfill_service.EMPTY_PLAN_TEXT)
            return
        if not auto:
            body = ("\n".join(plan.describe())
                    + "\n\n這會下載上述資料並寫入 production DB；"
                    "既有價格可能產生 revision，已保存的回測紀錄不受影響，"
                    "但新回測會有新的 fingerprint。\n\n仍要繼續嗎？")
            if not messagebox.askyesno("補齊回測資料", body):
                self.status_var.set("已取消：未補齊資料")
                return
        self._backfill_at = now
        self.backfill_button.state(["disabled"])
        self.run_button.state(["disabled"])
        self.status_var.set("補齊中…")
        self.worker.submit(
            _backfill_job,
            plan,
            self.repository_path,
            on_result=self._on_backfill_result,
            on_progress=self._on_progress,
        )

    def _on_backfill_result(self, ok: bool, payload: Any) -> None:
        if self._closed:
            return
        self.backfill_button.state(["!disabled"])
        self.run_button.state(["!disabled"])
        if not ok or payload is None:
            self.status_var.set("資料補齊失敗，未變更既有資料")
            self._fill_text(self.check_text,
                            [("狀態", "資料補齊失敗"),
                             ("原因", str(payload))])
            return
        result = payload
        self.last_backfill = result
        # The database changed on disk, so the cached coverage is stale.
        self.last_coverage = None
        self._coverage_key = None
        form = self.form_values()
        check = check_form(form)
        coverage = None if check.errors else self._coverage_check(form)
        self._show_check(check, coverage, focus=False)
        self.check_text.insert(
            "end", "\n" + "\n".join(backfill_lines(result)) + "\n")
        self.status_var.set(
            "已補齊，請重新按執行回測" if result.ok else result.summary_text())

    def start_gap_backfill(self) -> None:
        """Backfill only the assets this finished run was short of."""
        if self._closed or self.result is None:
            return
        if self.worker.is_running:
            return
        if self.repository_path is None:
            self.status_var.set("未指定資料庫，無法補齊")
            return
        now = time.monotonic()
        if now - self._backfill_at < 30.0:
            self.status_var.set("補齊間隔過短，請稍後再試")
            return
        try:
            plan = backfill_service.plan_backfill_for_run(self.result.run)
        except Exception as exc:
            self.status_var.set(f"無法判定缺口：{exc}")
            return
        if plan.skip_reason:
            self.status_var.set(plan.skip_reason)
            return
        body = ("\n".join(plan.plan.describe())
                + "\n\n原因：\n" + "\n".join(plan.reasons)
                + "\n\n這會寫入目前指定的資料庫；新回測會有新的 fingerprint。"
                "\n\n仍要繼續嗎？")
        if not messagebox.askyesno("補齊本次缺口", body):
            self.status_var.set("已取消：未補齊資料")
            return
        self._backfill_at = now
        self.gap_button.state(["disabled"])
        self.run_button.state(["disabled"])
        self.status_var.set("補齊中…")
        self.worker.submit(
            _backfill_job,
            plan.plan,
            self.repository_path,
            on_result=self._on_gap_backfill_result,
            on_progress=self._on_progress,
        )

    def _on_gap_backfill_result(self, ok: bool, payload: Any) -> None:
        if self._closed:
            return
        self.run_button.state(["!disabled"])
        if not ok or payload is None:
            self.gap_button.state(["!disabled"])
            self.status_var.set(
                f"資料補齊失敗：{payload}；請檢查資料庫狀態")
            return
        result = payload
        self.last_backfill = result
        # Market data changed on disk; the run's own quality stays untouched.
        self.last_coverage = None
        self._coverage_key = None
        self.status_var.set(
            "已補齊，請重新按執行回測" if result.ok else result.summary_text())
        self.notebook.select(self.quality_frame)
        self.quality_summary.insert(
            "end", "\n" + "\n".join(backfill_lines(result)) + "\n")
        self.gap_button.state(["!disabled"])

    # -- preflight ----------------------------------------------------
    def start_preflight(self) -> None:
        """Run the read-only data preflight in the shared worker.

        A preflight is read-only, so warnings never open a dialog here: only an
        unusable form stops it.  The confirmation for warnings belongs to
        ``submit()``, where a run would actually be created.
        """
        if self._closed or self.state == RUNNING_STATE or self.worker.is_running:
            return
        form = self.form_values()
        check = check_form(form)
        if check.errors:
            self._show_check(check)
            self.status_var.set(f"設定錯誤：{check.errors[0]}")
            return
        coverage = self._coverage_check(form)
        if coverage is not None:
            self._show_check(check, coverage, focus=False)
        self.preflight_button.state(["disabled"])
        self.status_var.set("檢查資料中…")
        self.worker.submit(
            _preflight_job,
            {key: getattr(form, key) for key in form.__dataclass_fields__},
            self.repository_path,
            on_result=self._on_preflight,
        )

    def _on_preflight(self, ok: bool, payload: Any) -> None:
        if self._closed:
            return
        self.preflight_button.state(["!disabled"])
        if not ok:
            self.preflight = None
            self._preflight_key = None
            if isinstance(payload, (service.MomentumHistoryUnavailableError,
                                    service.BacktestDataMissingError)):
                # A data problem is not an "unexpected failure"; do not show the
                # exception class name to the user.
                self.status_var.set("預檢失敗：資料不足")
                self._fill_text(self.preflight_text,
                                [("狀態", "預檢失敗：資料不足"),
                                 ("說明", str(payload))])
            else:
                self.status_var.set(
                    f"預檢失敗：{type(payload).__name__}: {payload}")
                self._fill_text(self.preflight_text,
                                [("狀態", "預檢失敗，未取得結果")])
            return
        self.preflight = payload
        try:
            self._preflight_key = _form_key(self.form_values())
        except BacktestSpecError:
            self._preflight_key = None
        self.status_var.set(_preflight_status(payload))
        self._render_preflight(payload)

    def _render_preflight(self, preflight) -> None:
        header = _preflight_header(preflight)
        lines: list[tuple[str, str]] = [("狀態", header)]
        lines.append(("策略錨點",
                      preflight.anchor.isoformat() if preflight.anchor else "—"))
        lines.append(("as_of",
                      preflight.decision_instant.isoformat()
                      if preflight.decision_instant else "—"))
        lines.append(("required sessions", str(preflight.required_sessions)))
        if preflight.required_sessions == 0:
            # A non-momentum strategy has nothing to check; listing every
            # instrument would imply a verdict the preflight never made.
            lines.extend(self._coverage_lines(self.last_coverage))
            self._fill_text(self.preflight_text, lines)
            return
        total = len(preflight.instruments)
        ready = len(preflight.ready_tickers)
        lines.append(("就緒", f"{ready}/{total} 標的"))
        for item in preflight.instruments:
            decision = (item.decision_start.isoformat()
                        if item.decision_start else "—")
            warmup = (item.warmup_start.isoformat()
                      if item.warmup_start else "—")
            lines.append((
                item.ticker,
                f"{item.market} · {history_state_text(item.state)} · "
                f"{item.pit_visible_in_warmup}/{item.required_sessions}"
                f" · 決策日 {decision} · warm-up {warmup}"
                + (f" · {item.message}" if item.message else "")))
        for index, message in enumerate(preflight.messages, start=1):
            lines.append((f"訊息 {index}", message))
        lines.extend(self._coverage_lines(self.last_coverage))
        self._fill_text(self.preflight_text, lines)

    def _on_progress(self, payload: Any) -> None:
        if not self._closed:
            self.status_var.set(f"Running 執行中… {payload}")

    def _on_result(self, ok: bool, payload: Any) -> None:
        if self._closed:
            return
        self.run_button.state(["!disabled"])
        self.state = IDLE_STATE
        if not ok:
            self.result = None
            self._clear_result_panels()
            if isinstance(payload, service.MomentumHistoryUnavailableError):
                self.status_var.set("動能歷史不足，回測未執行")
                self._show_guard_failure(payload, "動能歷史不足，回測未執行")
            elif isinstance(payload, service.BacktestDataMissingError):
                self.status_var.set("資料不足，回測未執行")
                self._show_guard_failure(payload, "資料不足，回測未執行")
            else:
                self.status_var.set(
                    f"Failed：{type(payload).__name__}: {payload}")
            return
        self.result = payload.result
        self.state = "completed"
        self.status_var.set("Completed 完成")
        self._fill_text(self.failure_text, [])
        self.render(payload.result)

    def _show_guard_failure(self, exc: BaseException, title: str) -> None:
        """Verbatim engine message in its own tab, then focus that tab."""
        lines = guard_failure_text(exc, title)
        self.failure_text.delete("1.0", "end")
        self.failure_text.insert("end", "\n".join(lines) + "\n")
        self.notebook.select(self.failure_frame)

    # -- saved strategies (F6) ---------------------------------------
    _FORM_ENTRY_KEYS = (
        "spec_id", "start", "end", "initial_capital", "rebalance_anchor",
        "momentum_window", "drift_threshold", "benchmark", "target_weights",
        "commission_rate", "min_commission", "slippage_bps", "fx_spread_bps",
    )

    def _apply_form(self, form: BacktestForm) -> None:
        """Write a whole form back into the widgets (no side effects)."""
        for key in self._FORM_ENTRY_KEYS:
            entry = self.entries[key]
            entry.configure(state="normal")
            entry.delete(0, "end")
            entry.insert(0, str(getattr(form, key, "")))
        self.vars["weighting"].set(form.weighting)
        self.vars["rebalance_frequency"].set(form.rebalance_frequency)
        self.vars["cost_mode"].set(form.cost_mode)
        self.universe_text.delete("1.0", "end")
        self.universe_text.insert(
            "1.0", "\n".join(
                f"{row.get('ticker', '')},{row.get('market', '')},"
                f"{row.get('currency', '')}"
                for row in form.universe))
        self._sync_field_state()
        self._sync_anchor()
        self._refresh_preview()

    def load_spec(self, spec: StrategySpec, *, name: str | None = None,
                  version_id: str | None = None,
                  strategy_id: str | None = None) -> None:
        """Replace the form with a saved spec; never runs or preflights."""
        # Loading is not an edit: suppress the dirty marking, then link the
        # version only after the widgets are in place.
        self._suppress_edit = True
        try:
            self._apply_form(BacktestForm.from_spec(spec))
        finally:
            self._suppress_edit = False
        self._clear_result_panels()
        self._fill_text(self.preflight_text, [("狀態", "尚未預檢")])
        self._fill_text(self.check_text, [])
        self._fill_text(self.failure_text, [])
        self.last_check = None
        self.last_coverage = None
        self._coverage_key = None
        self.result = None
        self._strategy_version_id = version_id
        self._strategy_id = strategy_id
        self.status_var.set(f"已載入策略：{name}" if name else "已載入策略")

    def load_strategy(self, strategy_id: str) -> bool:
        """Load one saved definition's current version; False when cancelled."""
        saved = strategy_service.get_strategy(
            strategy_id, repository_path=self.repository_path)
        if not messagebox.askyesno(
                "載入策略", "載入會覆蓋目前表單設定，確定？", parent=self):
            self.status_var.set("已取消：未載入策略")
            return False
        self.load_spec(saved.spec, name=saved.name,
                       version_id=saved.current_version_id,
                       strategy_id=saved.strategy_id)
        self.lift()
        return True

    def load_version(self, version_id: str) -> bool:
        """Load one historical version into the form; False when cancelled."""
        version = strategy_service.get_version(
            version_id, repository_path=self.repository_path)
        if not messagebox.askyesno(
                "載入版本", "載入會覆蓋目前表單設定，確定？", parent=self):
            self.status_var.set("已取消：未載入版本")
            return False
        self.load_spec(version.spec, name=f"v{version.version_no}",
                       version_id=version.version_id,
                       strategy_id=version.strategy_id)
        self.lift()
        return True

    def save_as_strategy(self) -> None:
        """Store the current form as a named strategy (no run, no preflight)."""
        check = check_form(self.form_values())
        if check.errors:
            self._show_check(check)
            self.status_var.set(f"設定錯誤：{check.errors[0]}")
            return
        try:
            spec = self.form_values().to_spec()
        except BacktestSpecError as exc:
            self.status_var.set(f"設定錯誤：{exc}")
            return
        name = simpledialog.askstring(
            "儲存為策略", "策略名稱：", initialvalue=spec.spec_id, parent=self)
        if not name:
            return
        description = simpledialog.askstring(
            "儲存為策略", "描述（可留空）：", initialvalue="", parent=self) or ""
        try:
            if self._strategy_id is not None:
                prior_version_id = self._strategy_version_id
                saved = strategy_service.update_strategy(
                    self._strategy_id, spec, name=name, description=description,
                    repository_path=self.repository_path)
                self._strategy_version_id = saved.current_version_id
                if saved.current_version_id != prior_version_id:
                    self.status_var.set(f"已儲存 v{saved.current_version_no}")
                else:
                    self.status_var.set("已更新名稱（未新增版本）")
            else:
                saved = strategy_service.create_strategy(
                    spec, name, description, repository_path=self.repository_path)
                self._strategy_id = saved.strategy_id
                self._strategy_version_id = saved.current_version_id
                self.status_var.set(f"已儲存策略：{saved.name}")
        except strategy_service.StrategyError as exc:
            self.status_var.set(f"儲存失敗：{exc}")
            return
        except Exception as exc:  # noqa: BLE001 - show the reason, not a traceback
            self.status_var.set(f"儲存失敗：{exc}")
            return

    def open_strategies(self) -> None:
        """Open the strategy manager, reusing the registry when there is one."""
        if self.registry is not None:
            try:
                if "strategies" not in self.registry.keys():
                    self.registry.register("strategies", self._make_strategy_window)
                window = self.registry.open("strategies")
                window.lift()
                self.strategy_window = window
                return
            except Exception:  # noqa: BLE001 - fall back to a local window
                pass
        if self.strategy_window is not None:
            try:
                if self.strategy_window.winfo_exists():
                    self.strategy_window.lift()
                    return
            except tk.TclError:  # pragma: no cover - destroyed
                pass
        self.strategy_window = self._make_strategy_window(self)

    def open_experiments(self) -> None:
        """Open the research-experiment window for the loaded strategy version."""
        if not self._strategy_version_id:
            self.status_var.set("請先儲存為策略版本（或載入版本）再建立實驗")
            return
        if self.experiment_window is not None:
            try:
                if self.experiment_window.winfo_exists():
                    self.experiment_window.lift()
                    return
            except tk.TclError:  # pragma: no cover - destroyed
                pass
        from fa.gui.experiment_window import ExperimentWindow

        self.experiment_window = ExperimentWindow(
            self,
            repository_path=self.repository_path,
            base_version_id=self._strategy_version_id,
            on_close=self._on_experiment_closed,
        )

    def _on_experiment_closed(self) -> None:
        self.experiment_window = None

    def open_validations(self, version_id: str | None = None) -> None:
        """Open the walk-forward validation window for a strategy version."""
        target = version_id or self._strategy_version_id
        if not target:
            self.status_var.set("請先儲存為策略版本（或載入版本）再建立驗證")
            return
        if self.validation_window is not None:
            try:
                if self.validation_window.winfo_exists():
                    self.validation_window.lift()
                    return
            except tk.TclError:  # pragma: no cover - destroyed
                pass
        from fa.gui.validation_window import ValidationWindow

        self.validation_window = ValidationWindow(
            self,
            repository_path=self.repository_path,
            base_version_id=target,
            on_close=self._on_validation_closed,
        )

    def _on_validation_closed(self) -> None:
        self.validation_window = None

    def _make_strategy_window(self, parent):
        from fa.gui.strategy_window import StrategyWindow

        return StrategyWindow(
            parent,
            on_load=self.load_strategy,
            on_load_version=self.load_version,
            on_run_version=self._run_version,
            on_validate_version=self.open_validations,
            on_close=self._on_strategy_window_closed,
            repository_path=self.repository_path,
        )

    def _run_version(self, version_id: str) -> None:
        """Load a version into the form and focus the backtest window.

        The spec says the button must not auto-run: it only loads the version
        and lets the user press 執行回測.
        """
        self.load_version(version_id)
        self.lift()

    def _on_strategy_window_closed(self) -> None:
        self.strategy_window = None
        if self.registry is not None:
            try:
                self.registry.remove("strategies")
            except Exception:  # noqa: BLE001 - registry already closed
                pass

    def _clear_result_panels(self) -> None:
        """A failed run must not leave the previous run's numbers on screen."""
        self._fill_text(self.summary_text, [])
        self._fill_text(self.anomaly_text, [])
        for tree in (self.metrics_tree, self.runtime_tree, self.cost_tree,
                     self.equity_tree, self.trades_tree,
                     self.rebalances_tree, self.orders_tree,
                     self.quality_tree, self.performance_tree,
                     self.drawdown_tree, self.rolling_tree):
            tree.delete(*tree.get_children())
        self.quality_summary.delete("1.0", "end")
        self.gap_button.state(["disabled"])
        self._draw_chart(([], []))

    def render(self, result: service.BacktestRunResult) -> None:
        run = result.run
        self._fill_text(self.summary_text,
                        summary_rows(run, created=result.created,
                                     request_cost_source=result.request_cost_source))
        self._fill_tree(self.metrics_tree,
                        [(label, _value(value, kind))
                         for label, value, kind in metrics_rows(run)])
        self._fill_tree(self.runtime_tree, runtime_rows(run))
        self._fill_tree(self.cost_tree,
                        cost_source_rows(run, created=result.created,
                                         request_cost_source=result.request_cost_source))
        self._fill_tree(self.equity_tree, equity_rows(run))
        self._fill_tree(self.trades_tree, trade_rows(run))
        self._fill_events(self.rebalances_tree, rebalance_rows(run))
        self._fill_events(self.orders_tree, order_rows(run))
        self._fill_quality(run)
        self._fill_performance(run)
        self._fill_text(self.anomaly_text,
                        [(line, "") for line in anomaly_lines(run)])
        self._draw_chart(equity_series(run))

    @staticmethod
    def _fill_text(widget: tk.Text, rows: Iterable[tuple[str, str]]) -> None:
        widget.delete("1.0", "end")
        for label, value in rows:
            widget.insert("end", f"{label}: {value}\n")

    @staticmethod
    def _fill_tree(tree: ttk.Treeview, rows: Iterable[Sequence[Any]]) -> None:
        tree.delete(*tree.get_children())
        for row in rows:
            tree.insert("", "end", values=tuple(row))

    @classmethod
    def _fill_events(cls, tree: ttk.Treeview,
                     rows: Iterable[Sequence[Any]]) -> None:
        """F2 tabs: an empty run says so instead of showing nothing."""
        rows = list(rows)
        cls._fill_tree(tree, rows or [("（此回測沒有事件紀錄）",)])

    def _fill_quality(self, run: BacktestRun) -> None:
        """F3: summary lines + per-asset rows, or one explicit placeholder."""
        quality = getattr(run, "quality", None)
        rows = quality_rows(run)
        self.quality_tree.delete(*self.quality_tree.get_children())
        self.quality_summary.delete("1.0", "end")
        self.gap_button.state(["disabled"])
        if quality is None or not rows:
            self.quality_tree.insert(
                "", "end", values=("（此回測沒有資料品質紀錄）",))
            return
        skipped = quality.skipped_orders
        lines = [
            f"等級: {quality_grade_text(quality.grade)}（{quality.grade}）",
            f"分數: {quality.score:.1f} / 100",
            "價格覆蓋: " + pct(quality.price_coverage, signed=False)
            + "　匯率覆蓋: "
            + (MISSING if quality.fx_coverage is None
               else pct(quality.fx_coverage, signed=False))
            + "　動能覆蓋: "
            + (MISSING if quality.momentum_coverage is None
               else pct(quality.momentum_coverage, signed=False)),
            f"Stale 估值: {quality.stale_valuations}　排除資產: "
            + (", ".join(quality.excluded_assets)
               if quality.excluded_assets else MISSING),
            "資料類跳過訂單: "
            + ", ".join(f"{name}={int(skipped.get(name, 0))}"
                        for name in ("skipped_missing_price",
                                     "skipped_missing_fx",
                                     "skipped_invalid_price")),
        ]
        gap_line = self._gap_line(run)
        if gap_line is not None:
            lines.append(gap_line)
        self.quality_summary.insert("end", "\n".join(lines) + "\n")
        for row in rows:
            self.quality_tree.insert("", "end", values=tuple(row))

    def _gap_line(self, run: BacktestRun) -> str | None:
        """Enable the gap button for this run, or explain why not."""
        try:
            plan = backfill_service.plan_backfill_for_run(run)
        except Exception as exc:  # a broken spec must not break the render
            self.gap_button.state(["disabled"])
            return f"缺口：無法判定（{exc}）"
        if plan.skip_reason:
            self.gap_button.state(["disabled"])
            return f"缺口：{plan.skip_reason}"
        self.gap_button.state(["!disabled"])
        parts: list[str] = []
        for ticker in plan.deficient:
            detail = ""
            for reason in plan.reasons:
                prefix = f"{ticker}："
                if reason.startswith(prefix):
                    detail = reason[len(prefix):]
                    break
            parts.append(f"{ticker}（{detail}）" if detail else ticker)
        if plan.benchmark_missing:
            parts.append(f"{plan.plan.benchmark}（沒有基準價格資料）")
        return "缺口：" + "；".join(parts)

    def _fill_performance(self, run: BacktestRun) -> None:
        """F5: summary + benchmark + exposure in one tree, drawdowns below."""
        performance = reporting_service.performance_report(run)
        rows = performance_rows(performance)
        if performance.benchmark.available:
            rows += [["", ""], ["基準比較", ""]]
            rows += benchmark_rows(performance)
        elif performance.benchmark.requested:
            reason = performance.benchmark.reason or "沒有足夠的共同交易日"
            rows += [["", ""], ["基準比較", f"（{reason}）"]]
        else:
            rows += [["", ""], ["基準比較", "（未提供基準指數）"]]
        rows += [["", ""], ["曝險", ""]]
        rows += exposure_rows(performance)
        self._fill_tree(self.performance_tree, rows)
        self._fill_rows(self.drawdown_tree, drawdown_rows(performance),
                        "（此回測沒有回撤事件）")
        self._fill_rows(self.rolling_tree, rolling_rows(performance),
                        "（此回測沒有滾動績效紀錄）")

    @classmethod
    def _fill_rows(cls, tree: ttk.Treeview, rows: Iterable[Sequence[Any]],
                   placeholder: str) -> None:
        """F5 tabs: an empty view says so instead of showing nothing."""
        rows = list(rows)
        cls._fill_tree(tree, rows or [(placeholder,)])

    def _draw_chart(self, series: tuple[list[float | None], list[float | None]]) -> None:
        totals, benchmarks = series
        self.chart.delete("all")
        values = [value for value in totals if value is not None]
        if len(values) < 2:
            self.chart.create_text(300, 110, text="No equity curve")
            return
        low = min(values)
        high = max(values)
        span = high - low or 1.0
        width, height, margin = 600, 220, 16
        step = (width - 2 * margin) / (len(values) - 1)
        points = []
        for index, value in enumerate(values):
            x = margin + index * step
            y = height - margin - (value - low) / span * (height - 2 * margin)
            points.extend([x, y])
        self.chart.create_line(*points, fill="#1565c0", width=2)
        bench = [value for value in benchmarks if value is not None]
        if len(bench) >= 2:
            low_b, high_b = min(bench), max(bench)
            span_b = high_b - low_b or 1.0
            step_b = (width - 2 * margin) / (len(bench) - 1)
            bench_points = []
            for index, value in enumerate(bench):
                x = margin + index * step_b
                y = height - margin - (value - low_b) / span_b * (height - 2 * margin)
                bench_points.extend([x, y])
            self.chart.create_line(*bench_points, fill="#9e9e9e", width=1,
                                   dash=(4, 3))
        self.chart.create_rectangle(12, 8, 24, 18, fill="#1565c0", outline="")
        self.chart.create_text(30, 13, text="總資產", anchor="w", fill="#333333")
        self.chart.create_line(80, 13, 96, 13, fill="#9e9e9e", dash=(4, 3))
        self.chart.create_text(102, 13, text="基準", anchor="w", fill="#333333")

    def close(self, *, timeout: float = 2.0) -> None:
        if self._closed:
            return
        self._closed = True
        if self._preview_job is not None:
            try:
                self.after_cancel(self._preview_job)
            except Exception:  # pragma: no cover - widget already gone
                pass
            self._preview_job = None
        self.worker.close(timeout=timeout)
        if callable(self.on_close):
            try:
                self.on_close()
            except Exception:
                pass
        self.destroy()
