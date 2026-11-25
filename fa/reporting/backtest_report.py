# -*- coding: utf-8 -*-
"""Backtest report renderer, shared by the CLI and the GUI.

This is the renderer that used to live in ``scripts/backtest_report.py``;
it was moved here verbatim (D-01 of the V2.4 Stage D batch) so that the GUI
and the CLI print exactly the same text for the same persisted run.  The
function is pure: it receives a ``BacktestRun`` and never opens the
database, never re-reads a price and never re-runs the engine.
"""
from __future__ import annotations

import json

from fa.reporting.performance import ROLLING_WINDOWS, analyze_performance

#: Orders printed in full; the counter line reports the rest (F2 §8).
ORDER_TABLE_LIMIT = 200
#: Rolling rows printed per window (F5 §7).
ROLLING_TABLE_LIMIT = 60
#: Drawdown rows printed (F5 §7).
DRAWDOWN_TABLE_LIMIT = 5


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.6%}"


def _money(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}"


def _number(value: float | None) -> str:
    return "—" if value is None else f"{value:.6f}"


def _quantity(value: float | None) -> str:
    return "—" if value is None else f"{value:.6f}"


def _price(value: float | None) -> str:
    return "—" if value is None else f"{value:.4f}"


def _rate(value: float | None) -> str:
    return "—" if value is None else f"{value:.6f}"


def _benchmark_section(view) -> list[str]:
    benchmark = view.benchmark
    lines = ["## Benchmark comparison", ""]
    if not benchmark.available:
        if benchmark.requested:
            reason = benchmark.reason or "fewer than two usable sessions"
            return lines + [
                f"No benchmark comparison: the requested index has no usable "
                f"stored data ({reason}).", ""]
        return lines + ["No benchmark comparison was stored for this run.", ""]
    lines += [
        "| Metric | Value |",
        "| --- | --- |",
        f"| Benchmark total return | {_pct(benchmark.benchmark_total_return)} |",
        f"| Strategy total return | {_pct(view.summary.total_return)} |",
        f"| Excess return | {_pct(benchmark.excess_return)} |",
        f"| Beta | {_number(benchmark.beta)} |",
        f"| Correlation | {_number(benchmark.correlation)} |",
        f"| Tracking error (annual) | {_pct(benchmark.tracking_error)} |",
        f"| Information ratio (annual, rf = 0) | {_number(benchmark.information_ratio)} |",
        f"| Up capture | {_pct(benchmark.up_capture)} |",
        f"| Down capture | {_pct(benchmark.down_capture)} |",
        f"| Aligned sessions | {benchmark.aligned_sessions} |",
        "",
        "Excess return compares the strategy's first-to-last equity point with the",
        "benchmark's first-to-last stored level; `Aligned sessions` counts only the",
        "sessions where both series have a usable daily return (nothing is interpolated).",
        "",
    ]
    return lines


def _exposure_section(view) -> list[str]:
    exposure = view.exposure
    return [
        "## Exposure",
        "",
        f"- Average exposure: {_pct(exposure.average)}",
        f"- Minimum exposure: {_pct(exposure.minimum)}",
        f"- Maximum exposure: {_pct(exposure.maximum)}",
        f"- Average cash weight: {_pct(exposure.average_cash)}",
        f"- Fully invested sessions (>= 99.9%): {exposure.fully_invested_sessions}",
        f"- Empty sessions (<= 0.1%): {exposure.empty_sessions}",
        "",
    ]


def _rolling_section(view) -> list[str]:
    lines = ["## Rolling performance", ""]
    for window in ROLLING_WINDOWS:
        rows = [row for row in view.rolling if row.window == window]
        lines += [f"### {window}-session window", ""]
        if not rows:
            lines += [f"Not enough sessions for a {window}-session rolling window.", ""]
            continue
        shown = rows[-ROLLING_TABLE_LIMIT:]
        lines += [
            "| Session | Total return | Annualised volatility | Sharpe | Max drawdown |",
            "| --- | --- | --- | --- | --- |",
        ]
        for row in shown:
            lines.append(
                f"| {row.session} | {_pct(row.total_return)} | "
                f"{_pct(row.annualised_vol)} | {_number(row.sharpe)} | "
                f"{_pct(row.max_drawdown)} |")
        hidden = len(rows) - len(shown)
        if hidden:
            lines += ["", f"> {hidden} earlier windows omitted"]
        lines += [""]
    return lines


def _drawdown_section(view) -> list[str]:
    lines = ["## Drawdowns", ""]
    if not view.drawdowns:
        return lines + ["No drawdown episode was recorded.", ""]
    lines += [
        "| Peak | Trough | Recovery | Depth | Sessions to trough | Sessions to recover |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for episode in view.drawdowns[:DRAWDOWN_TABLE_LIMIT]:
        recovery = ("—" if episode.recovery_session is None
                    else str(episode.recovery_session))
        to_recover = ("—" if episode.sessions_to_recover is None
                      else str(episode.sessions_to_recover))
        lines.append(
            f"| {episode.peak_session} | {episode.trough_session} | {recovery} | "
            f"{_pct(episode.depth)} | {episode.sessions_to_trough} | {to_recover} |")
    return lines + [""]


def render(run) -> str:
    spec_json = json.loads(run.spec_json or "{}")
    runtime = spec_json.get("runtime") or {}
    costs = json.loads(run.costs_json or "{}")
    first = run.equity_curve[0]
    last = run.equity_curve[-1]
    metrics = run.metrics
    view = analyze_performance(run)
    lines = [
        f"# Backtest report — `{run.run_id}`",
        "",
        f"- Specification: `{run.spec_id}`",
        f"- Period: {run.start} … {run.end} (base currency {run.base_currency})",
        f"- Created: {run.created_at.isoformat()}",
        f"- Model version: {run.model_version}",
        f"- Data fingerprint: `{run.data_fingerprint}`",
        f"- Look-ahead status: `{run.look_ahead_status}`",
        "",
        "## Identity and configuration",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Weighting | {spec_json.get('weighting', '—')} |",
        f"| Rebalance | {spec_json.get('rebalance', {})} |",
        f"| Initial capital | {spec_json.get('initial_capital', '—')} CNY |",
        f"| Decision lag (min) | {runtime.get('decision_lag_minutes', '—')} |",
        f"| Execution lag (sessions) | {runtime.get('execution_lag_sessions', '—')} |",
        f"| Fractional shares | {runtime.get('fractional_shares', '—')} |",
        f"| Risk-free rate | {runtime.get('risk_free_rate', '—')} |",
        f"| Commission rate | {costs.get('commission_rate', '—')} |",
        f"| Minimum commission | {costs.get('min_commission', '—')} |",
        f"| Slippage (bps) | {costs.get('slippage_bps', '—')} |",
        f"| FX spread (bps) | {costs.get('fx_spread_bps', '—')} |",
        "",
        "## Performance",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Initial capital | {_money(view.summary.initial_capital)} CNY |",
        f"| Final value | {_money(view.summary.final_value)} CNY |",
        f"| Net profit | {_money(view.summary.net_profit)} CNY |",
        f"| Total return | {_pct(view.summary.total_return)} |",
        f"| Benchmark return | {_pct(view.summary.benchmark_return)} |",
        f"| Excess return | {_pct(view.summary.excess_return)} |",
        f"| Aligned sessions (benchmark) | {view.benchmark.aligned_sessions} |",
        f"| Sessions | {metrics.sessions} |",
        f"| Trades | {metrics.trades} |",
        f"| CAGR | {_pct(metrics.cagr)} |",
        f"| Annualised volatility | {_pct(metrics.annualised_vol)} |",
        f"| Sharpe | {_number(metrics.sharpe)} |",
        f"| Sortino | {_number(metrics.sortino)} |",
        f"| Max drawdown | {_pct(metrics.max_drawdown)} |",
        f"| Calmar | {_number(metrics.calmar)} |",
        f"| Turnover | {_number(metrics.turnover)} |",
        f"| Hit rate | {_pct(metrics.hit_rate)} |",
        f"| Exposure | {_pct(metrics.exposure)} |",
        f"| Cost drag (annual) | {_pct(metrics.cost_drag)} |",
        f"| Total costs | {metrics.total_costs_base:.2f} CNY |",
    ]
    lines += _benchmark_section(view)
    lines += _exposure_section(view)
    lines += _rolling_section(view)
    lines += _drawdown_section(view)
    lines += [
        "## Costs by side",
        "",
        "| Side | Trades | Commission | Slippage | FX spread | Total |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for side in ("buy", "sell"):
        rows = [trade for trade in run.trades if trade.side == side]
        if not rows:
            lines.append(f"| {side} | 0 | 0.00 | 0.00 | 0.00 | 0.00 |")
            continue
        lines.append(
            f"| {side} | {len(rows)} | "
            f"{sum(t.commission_base for t in rows):.2f} | "
            f"{sum(t.slippage_base for t in rows):.2f} | "
            f"{sum(t.fx_spread_base for t in rows):.2f} | "
            f"{sum(t.commission_base + t.slippage_base + t.fx_spread_base for t in rows):.2f} |"
        )

    lines += [
        "",
        "## Equity curve",
        "",
        f"- Start: {first.session} → {first.total_base:.2f} CNY",
        f"- End: {last.session} → {last.total_base:.2f} CNY",
        f"- Minimum equity: {min(point.total_base for point in run.equity_curve):.2f} CNY",
        "",
        "| Session | Cash | Holdings | Total | Exposure | Benchmark | Drawdown |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    step = max(1, len(run.equity_curve) // 25)
    for point in run.equity_curve[::step]:
        benchmark = "—" if point.benchmark_base is None else f"{point.benchmark_base:.2f}"
        lines.append(
            f"| {point.session} | {point.cash_base:.2f} | {point.holdings_base:.2f} | "
            f"{point.total_base:.2f} | {_pct(point.exposure)} | {benchmark} | "
            f"{_pct(point.drawdown)} |"
        )
    if (len(run.equity_curve) - 1) % step:
        point = run.equity_curve[-1]
        benchmark = "—" if point.benchmark_base is None else f"{point.benchmark_base:.2f}"
        lines.append(
            f"| {point.session} | {point.cash_base:.2f} | {point.holdings_base:.2f} | "
            f"{point.total_base:.2f} | {_pct(point.exposure)} | {benchmark} | "
            f"{_pct(point.drawdown)} |"
        )

    lines += [
        "",
        "## Trades",
        "",
        "| Session | Ticker | Side | Quantity | Price | Source | FX | FX source | Net (CNY) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for trade in run.trades:
        lines.append(
            f"| {trade.session} | `{trade.ticker}` | {trade.side} | {trade.quantity:.6f} | "
            f"{trade.price_local:.4f} | {trade.price_source} | {trade.fx_rate:.6f} | "
            f"{trade.fx_source} | {trade.net_base:.2f} |"
        )
    lines += [
        "",
        "## Rebalances",
        "",
        "| Session | Execution | Status | Equity (CNY) | Drift | Orders (executed/skipped) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    if run.rebalances:
        for event in run.rebalances:
            execution = ("—" if event.execution_session is None
                         else str(event.execution_session))
            equity = "—" if event.equity_base is None else f"{event.equity_base:.2f}"
            drift = "—" if event.drift is None else _pct(event.drift)
            lines.append(
                f"| {event.session} | {execution} | {event.status} | {equity} | "
                f"{drift} | {event.orders_executed}/{event.orders_skipped} |")
    else:
        lines += ["", "No rebalance events were stored for this run."]

    lines += [
        "",
        "## Orders",
        "",
        "| Session | Ticker | Side | Status | Target weight | Requested | Executed "
        "| Price | FX | Gross (CNY) | Costs (CNY) | Note |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    if run.orders:
        for order in run.orders[:ORDER_TABLE_LIMIT]:
            lines.append(
                f"| {order.session} | `{order.ticker}` | {order.side or '—'} | "
                f"{order.status} | {_pct(order.target_weight)} | "
                f"{_quantity(order.requested_quantity)} | "
                f"{order.executed_quantity:.6f} | {_price(order.price_local)} | "
                f"{_rate(order.fx_rate)} | {order.gross_base:.2f} | "
                f"{order.costs_base:.2f} | {order.note or '—'} |")
        hidden = len(run.orders) - ORDER_TABLE_LIMIT
        if hidden > 0:
            lines += ["", f"> {hidden} more orders in the persisted run"]
    else:
        lines += ["", "No order events were stored for this run."]

    lines += ["", "## Data quality", ""]
    quality = getattr(run, "quality", None)
    if quality is None:
        lines += ["No data-quality record was stored for this run."]
    else:
        fx_text = ("— (base currency)" if quality.fx_coverage is None
                   else _pct(quality.fx_coverage))
        momentum_text = ("— (not a momentum strategy)"
                         if quality.momentum_coverage is None
                         else _pct(quality.momentum_coverage))
        skipped = quality.skipped_orders
        lines += [
            f"- Grade: {quality.grade}",
            f"- Score: {quality.score:.1f} / 100",
            f"- Price coverage: {_pct(quality.price_coverage)}",
            f"- FX coverage: {fx_text}",
            f"- Momentum coverage: {momentum_text}",
            f"- Stale valuations: {quality.stale_valuations}",
            "- Excluded assets: "
            + (", ".join(quality.excluded_assets) if quality.excluded_assets else "—"),
            "- Data-skipped orders: "
            + ", ".join(f"{name}={int(skipped.get(name, 0))}"
                        for name in ("skipped_missing_price",
                                     "skipped_missing_fx",
                                     "skipped_invalid_price")),
            "",
            "| Ticker | Market | Sessions | Priced | Price | FX | Momentum | Stale | Excluded |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for asset in quality.assets:
            lines.append(
                f"| `{asset.ticker}` | {asset.market} | {asset.sessions} | "
                f"{asset.priced_sessions} | {_pct(asset.price_coverage)} | "
                f"{'—' if asset.fx_coverage is None else _pct(asset.fx_coverage)} | "
                f"{'—' if asset.momentum_coverage is None else _pct(asset.momentum_coverage)} | "
                f"{asset.stale_valuations} | {asset.excluded_reason or '—'} |")

    if run.anomalies:
        lines += ["", "## Anomalies", ""]
        lines += [f"- {item}" for item in run.anomalies]
    lines += [
        "",
        "## Provenance",
        "",
        "All numbers above come from the persisted run "
        f"`{run.run_id}` (tables `strategy_backtest_runs`, `strategy_backtest_metrics`,",
        "`strategy_backtest_trades`, `strategy_backtest_equity`,",
        "`strategy_backtest_rebalances`, `strategy_backtest_orders` and",
        "`strategy_backtest_quality`). The benchmark column",
        "reuses the equity curve's own `benchmark_base`, which was computed through the",
        "same PIT `DataAccess` read paths as the portfolio; no price is re-read here.",
        "",
    ]
    return "\n".join(lines)


__all__ = ["render"]
