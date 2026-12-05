"""Pure formatting helpers shared by every GUI area.

The functions here are deliberately dependency-free: no Tkinter, no database,
no network.  A widget may colour a value, but the text itself must always say
what it is (``+0.19%``, ``—``), so colour never becomes the only signal.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any

__all__ = [
    "backfill_lines",
    "MISSING",
    "WeightsPreview",
    "anchor_text",
    "anomaly_summary_lines",
    "benchmark_rows",
    "comparison_equity_rows",
    "comparison_identity_rows",
    "comparison_metric_rows",
    "comparison_quality_rows",
    "comparison_summary_rows",
    "bps_from_ratio",
    "color_for",
    "date_text",
    "drawdown_rows",
    "exposure_rows",
    "money",
    "number",
    "order_rows",
    "order_status_text",
    "pct",
    "pct_from_bps",
    "pct_from_ratio",
    "performance_rows",
    "quality_grade_text",
    "quality_rows",
    "quality_text",
    "rebalance_rows",
    "rebalance_status_text",
    "rolling_rows",
    "scope_text",
    "disclosure_type_text",
    "status_text",
    "weights_preview",
    "weights_preview_text",
]

MISSING = "—"

_QUALITY = {
    "ok": "正常",
    "low": "偏低",
    "medium": "中等",
    "high": "高",
    "partial": "部分覆蓋",
    "unusable": "不可用",
    "insufficient": "資料不足",
    "awaiting-close": "待收盤定稿",
    "failed": "失敗",
    "unknown": "未知",
}


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN
        return True
    return False


def pct(value: Any, *, digits: int = 2, signed: bool = True) -> str:
    """Format a fraction as a percentage: ``0.0019`` → ``+0.19%``."""
    if _is_missing(value):
        return MISSING
    try:
        number_value = float(value)
    except (TypeError, ValueError):
        return MISSING
    sign = "+" if signed and number_value > 0 else ""
    return f"{sign}{number_value * 100:.{digits}f}%"


def money(value: Any, *, digits: int = 2) -> str:
    """Format an amount with thousands separators: ``1234.5`` → ``1,234.50``."""
    if _is_missing(value):
        return MISSING
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return MISSING


def number(value: Any, *, digits: int = 2) -> str:
    """Format a plain number; ``None`` is missing, never zero."""
    if _is_missing(value):
        return MISSING
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return MISSING


def date_text(value: Any) -> str:
    """Format an ISO date/datetime as ``YYYY-MM-DD``."""
    if value is None:
        return MISSING
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return MISSING
    return text[:10]


def status_text(value: Any) -> str:
    """Map a result/estimate status to Chinese display text."""
    if value is None:
        return MISSING
    key = str(value).strip().lower()
    if not key:
        return MISSING
    return _QUALITY.get(key, str(value))


def quality_text(value: Any) -> str:
    """Map a data-quality level to Chinese display text.

    Accepts plain strings (``"unusable"``) and :class:`QualityGrade` members;
    an enum member is reduced to its value, because ``str(QualityGrade.X)``
    would leak the enum repr instead of the Chinese label.  Unknown values are
    still echoed verbatim (never swallowed).
    """
    if value is None:
        return MISSING
    if isinstance(value, Enum):
        value = value.value
    key = str(value).strip().lower()
    if not key:
        return MISSING
    return _QUALITY.get(key, str(value))


def color_for(value: Any) -> str:
    """Colour hint for a signed number: red up, green down, grey missing.

    Chinese market convention: red = positive, green = negative.  Callers must
    still print the sign, because colour alone is not an accessible signal.
    """
    # 這裡刻意寫死色碼而不匯入 fa.gui.theme：本模組必須保持零 Tkinter 依賴。
    if _is_missing(value):
        return "#777777"
    try:
        number_value = float(value)
    except (TypeError, ValueError):
        return "#777777"
    if number_value > 0:
        return "#c62828"
    if number_value < 0:
        return "#2e7d32"
    return "#333333"

_SCOPE = {
    "top10": "前十大（揭露口徑）",
    "partial": "部分揭露",
    "full_portfolio": "完整組合",
    "unknown_scope": "口徑未知",
}

_DISCLOSURE_TYPE = {
    "observed": "已驗證",
    "estimated": "推算",
    "unknown": "未知",
}

_LOOK_AHEAD = {
    "verified-safe": "已驗證安全（無前視偏差）",
    "estimated-disclosure": "披露日為推算值",
    "unsafe": "未通過前視檢查",
    "unknown": "前視狀態不明",
}


def scope_text(value: Any) -> str:
    """Holdings disclosure scope, or ``—`` when the source did not say."""
    if _is_missing(value):
        return MISSING
    return _SCOPE.get(str(value), str(value))


def disclosure_type_text(value: Any) -> str:
    """Disclosure date type (``observed``/``estimated``/``unknown``)."""
    if _is_missing(value):
        return MISSING
    return _DISCLOSURE_TYPE.get(str(value), str(value))


def look_ahead_text(value: Any, *, safe: Any = None) -> str:
    """Four-state look-ahead text, with the legacy boolean as a fallback.

    Stored estimation rows only carry ``look_ahead_safe``, which SQLite returns
    as the integer ``0``/``1`` (not a Python ``bool``), so the fallback tests
    truthiness instead of identity.  The boolean is shown as
    已驗證安全／未驗證安全 and never invented into one of the four states.
    """
    text = str(value) if not _is_missing(value) else ""
    if text and text != "unknown":
        return _LOOK_AHEAD.get(text, text)
    if safe is not None:
        return "已驗證安全（布林值）" if bool(safe) else "未驗證安全（布林值）"
    if text == "unknown":
        return _LOOK_AHEAD["unknown"]
    return MISSING


# --- F2: rebalance / order diagnostics ---------------------------------------
_REBALANCE_STATUS = {
    "executed": "已執行",
    "scheduled": "已排程",
    "skipped_below_drift": "未達調倉門檻",
    "skipped_no_decision": "無有效決策",
    "skipped_end_of_grid": "超出回測範圍",
}

_ORDER_STATUS = {
    "executed": "已成交",
    "reduced_by_cash": "現金不足縮量",
    "skipped_market_closed": "市場休市",
    "skipped_missing_price": "缺成交價",
    "skipped_missing_fx": "缺匯率",
    "skipped_invalid_price": "價格無效",
    "skipped_zero_quantity": "數量為零",
    "skipped_costs_exceed": "成本高於所得",
    "skipped_cash_rounding": "現金不足（四捨五入）",
}

_SIDE = {"buy": "買入", "sell": "賣出", "": MISSING}


def rebalance_status_text(value: Any) -> str:
    """Chinese rebalance status; an unknown value is shown verbatim."""
    if _is_missing(value):
        return MISSING
    key = str(value)
    return _REBALANCE_STATUS.get(key, key)


def order_status_text(value: Any) -> str:
    """Chinese order status; an unknown value is shown verbatim."""
    if _is_missing(value):
        return MISSING
    key = str(value)
    return _ORDER_STATUS.get(key, key)


def rebalance_rows(run: Any) -> list[list[str]]:
    """Table rows for the 「調倉事件」 tab (pure, no Tk)."""
    rows: list[list[str]] = []
    for event in getattr(run, "rebalances", ()) or ():
        rows.append([
            date_text(event.session),
            date_text(event.execution_session),
            rebalance_status_text(event.status),
            money(event.equity_base),
            pct(event.drift),
            str(event.orders_executed),
            str(event.orders_skipped),
        ])
    return rows


def order_rows(run: Any) -> list[list[str]]:
    """Table rows for the 「訂單明細」 tab (pure, no Tk)."""
    rows: list[list[str]] = []
    for order in getattr(run, "orders", ()) or ():
        rows.append([
            date_text(order.session),
            order.ticker,
            _SIDE.get(str(order.side or ""), str(order.side)),
            order_status_text(order.status),
            pct(order.target_weight),
            number(order.requested_quantity, digits=6),
            number(order.executed_quantity, digits=6),
            number(order.price_local, digits=4),
            number(order.fx_rate, digits=6),
            money(order.gross_base),
            money(order.costs_base),
            order.note or MISSING,
        ])
    return rows


# --- F3: data quality --------------------------------------------------------
_QUALITY_GRADE = {
    "good": "良好",
    "warning": "注意",
    "poor": "不足",
    "invalid": "無效",
}


def quality_grade_text(value: Any) -> str:
    """Chinese grade label; an unknown grade is shown verbatim."""
    if _is_missing(value):
        return MISSING
    key = str(value)
    return _QUALITY_GRADE.get(key, key)


def quality_rows(run: Any) -> list[list[str]]:
    """Table rows for the 「資料品質」 tab (pure, no Tk)."""
    quality = getattr(run, "quality", None)
    if quality is None:
        return []
    rows: list[list[str]] = []
    for asset in quality.assets:
        rows.append([
            asset.ticker,
            asset.market,
            str(asset.sessions),
            str(asset.priced_sessions),
            pct(asset.price_coverage, signed=False),
            MISSING if asset.fx_coverage is None
            else pct(asset.fx_coverage, signed=False),
            MISSING if asset.momentum_coverage is None
            else pct(asset.momentum_coverage, signed=False),
            str(asset.stale_valuations),
            asset.excluded_reason or MISSING,
        ])
    return rows


# --- F4: parameter help ------------------------------------------------------
# The engine's units are the only truth: a ratio is a fraction, bps is a
# fraction times 10 000 and an anchor is a weekday or a day of the month.  These
# helpers only *show* the conversion; they never rewrite the value a user typed.

_WEEKDAYS = ("週一", "週二", "週三", "週四", "週五")


def pct_from_ratio(value: Any) -> str:
    """``0.02`` → ``2.00%``; blank or unparsable → ``—`` (never ``0``)."""
    return pct(value, digits=2, signed=False)


def bps_from_ratio(value: Any) -> str:
    """``0.0005`` → ``5.0 bps``."""
    if _is_missing(value):
        return MISSING
    try:
        return f"{float(value) * 10000:.1f} bps"
    except (TypeError, ValueError):
        return MISSING


def pct_from_bps(value: Any) -> str:
    """``10`` → ``0.10%``."""
    if _is_missing(value):
        return MISSING
    try:
        return f"{float(value) / 100:.2f}%"
    except (TypeError, ValueError):
        return MISSING


def anchor_text(frequency: Any, anchor: Any) -> str:
    """Chinese description of a rebalance anchor, or ``—`` when invalid.

    ``daily`` has no anchor; ``weekly`` uses 0–4 (Monday–Friday);
    ``monthly``/``quarterly`` use 1–31 with the last-session fallback the
    engine applies to short months.
    """
    freq = str(frequency or "").strip().lower()
    if freq == "daily":
        return "每日（無錨點）"
    if anchor is None or str(anchor).strip() == "":
        return MISSING
    try:
        value = int(str(anchor).strip())
    except (TypeError, ValueError):
        return MISSING
    if freq == "weekly":
        if 0 <= value <= 4:
            return "每" + _WEEKDAYS[value]
        return MISSING
    if freq in ("monthly", "quarterly"):
        if not 1 <= value <= 31:
            return MISSING
        unit = "每月" if freq == "monthly" else "每季"
        suffix = "（該月無 31 日時取最後交易日）" if value == 31 else ""
        return f"{unit}第 {value} 個交易日{suffix}"
    return MISSING


@dataclass(frozen=True)
class WeightsPreview:
    """Parsed target weights; ``total`` is ``None`` when the text is unusable."""

    total: float | None
    error: float | None
    ok: bool


def weights_preview(text: Any) -> WeightsPreview:
    """Parse ``TICKER=weight`` pairs into a total, without engine validation."""
    raw = str(text or "").strip()
    if not raw:
        return WeightsPreview(None, None, False)
    total = 0.0
    seen = False
    for part in raw.replace("\n", ",").split(","):
        chunk = part.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            return WeightsPreview(None, None, False)
        _, value = chunk.split("=", 1)
        try:
            total += float(value.strip())
        except (TypeError, ValueError):
            return WeightsPreview(None, None, False)
        seen = True
    if not seen:
        return WeightsPreview(None, None, False)
    error = total - 1.0
    return WeightsPreview(total, error, abs(error) <= 1e-6)


def weights_preview_text(preview: WeightsPreview) -> str:
    """The one-line summary shown under the target-weights field."""
    if preview.total is None:
        return "合計：無法解析"
    sign = "+" if preview.error >= 0 else ""
    return (f"合計：{preview.total:.6f} / 1.000000"
            f"（誤差 {sign}{preview.error:.6f}）")


# --- F5: performance analysis -------------------------------------------------
# Every value here is already computed by ``fa.reporting.performance``; these
# builders only format it or print ``—`` for a value the data cannot support.

def performance_rows(report: Any) -> list[list[str]]:
    """Two-column rows for the 「績效分析」 tab (pure, no Tk)."""
    summary = report.summary
    return [
        ["初始資金（CNY）", money(summary.initial_capital)],
        ["期末資產（CNY）", money(summary.final_value)],
        ["淨損益（CNY）", money(summary.net_profit)],
        ["總報酬", pct(summary.total_return)],
        ["基準報酬", pct(summary.benchmark_return)],
        ["超額報酬", pct(summary.excess_return)],
        ["交易日數", str(summary.sessions)],
        ["CAGR", pct(summary.cagr)],
        ["年化波動度", pct(summary.annualised_vol)],
        ["Sharpe", number(summary.sharpe)],
        ["Sortino", number(summary.sortino)],
        ["最大回撤", pct(summary.max_drawdown)],
        ["Calmar", number(summary.calmar)],
        ["周轉率", number(summary.turnover)],
        ["勝率", pct(summary.hit_rate)],
        ["平均持倉比重", pct(summary.exposure)],
        ["成本拖累（年化）", pct(summary.cost_drag)],
        ["總成本（CNY）", money(summary.total_costs_base)],
    ]


def benchmark_rows(report: Any) -> list[list[str]]:
    """Two-column rows for the benchmark table; empty when no benchmark."""
    comparison = report.benchmark
    if not comparison.available:
        return []
    return [
        ["對齊交易日數", str(comparison.aligned_sessions)],
        ["基準總報酬", pct(comparison.benchmark_total_return)],
        ["策略總報酬", pct(report.summary.total_return)],
        ["超額報酬", pct(comparison.excess_return)],
        ["Beta", number(comparison.beta)],
        ["相關係數", number(comparison.correlation)],
        ["追蹤誤差（年化）", pct(comparison.tracking_error)],
        ["資訊比率（年化，rf = 0）", number(comparison.information_ratio)],
        ["上漲捕獲", pct(comparison.up_capture)],
        ["下跌捕獲", pct(comparison.down_capture)],
    ]


def exposure_rows(report: Any) -> list[list[str]]:
    """Two-column rows for the exposure table (pure, no Tk)."""
    exposure = report.exposure
    return [
        ["平均持倉比重", pct(exposure.average)],
        ["最低持倉比重", pct(exposure.minimum)],
        ["最高持倉比重", pct(exposure.maximum)],
        ["平均現金比重", pct(exposure.average_cash)],
        ["滿倉交易日（≥ 99.9%）", str(exposure.fully_invested_sessions)],
        ["空倉交易日（≤ 0.1%）", str(exposure.empty_sessions)],
    ]


def drawdown_rows(report: Any) -> list[list[str]]:
    """Table rows for the drawdown episodes (already capped by the model)."""
    rows: list[list[str]] = []
    for episode in report.drawdowns:
        recovery = ("—" if episode.recovery_session is None
                    else date_text(episode.recovery_session))
        to_recover = ("—" if episode.sessions_to_recover is None
                      else str(episode.sessions_to_recover))
        rows.append([
            date_text(episode.peak_session),
            date_text(episode.trough_session),
            recovery,
            pct(episode.depth),
            str(episode.sessions_to_trough),
            to_recover,
        ])
    return rows


def rolling_rows(report: Any) -> list[list[str]]:
    """Table rows for the 「滾動績效」 tab, one block per window."""
    rows: list[list[str]] = []
    for point in report.rolling:
        rows.append([
            str(point.window),
            date_text(point.session),
            pct(point.total_return),
            pct(point.annualised_vol),
            number(point.sharpe),
            pct(point.max_drawdown),
        ])
    return rows

def anomaly_summary_lines(anomalies: Any, *, detail_limit: int = 50) -> list[str]:
    """Group anomaly strings by their ``kind:`` prefix, then show a few rows.

    A 600-row anomaly list is unreadable and hides the fact that it is really
    two kinds of data problem.  The grouped counts come first, the first
    ``detail_limit`` original lines follow, and the tail is summarised.
    """
    items = [str(item) for item in anomalies or ()]
    if not items:
        return ["無異常"]
    order: list[str] = []
    counts: dict[str, int] = {}
    for item in items:
        kind = item.split(":", 1)[0].strip() or item
        if kind not in counts:
            order.append(kind)
            counts[kind] = 0
        counts[kind] += 1
    lines = [f"{kind} × {counts[kind]}" for kind in order]
    limit = max(int(detail_limit), 0)
    shown = items[:limit]
    if shown:
        lines.append(f"— 前 {len(shown)} 筆明細 —")
        lines.extend(shown)
    if len(items) > len(shown):
        lines.append(f"（共 {len(items)} 筆，僅顯示前 {len(shown)}）")
    return lines


def _comparison_value(value: Any, kind: str) -> str:
    if kind == "pct":
        return pct(value)
    if kind == "money":
        return money(value)
    if kind == "int":
        return MISSING if value is None else str(int(value))
    return number(value)


def comparison_identity_rows(comparison: Any) -> list[list[str]]:
    """Left/right identity rows for the 「摘要」 tab (pure, no Tk)."""
    identity = comparison.identity
    return [
        ["Run ID", identity.left_run_id, identity.right_run_id],
        ["策略 ID", identity.left_spec_id, identity.right_spec_id],
        ["期間", f"{date_text(identity.left_start)} → {date_text(identity.left_end)}",
         f"{date_text(identity.right_start)} → {date_text(identity.right_end)}"],
        ["基準貨幣", identity.left_base_currency, identity.right_base_currency],
        ["基準指數", identity.left_benchmark or MISSING,
         identity.right_benchmark or MISSING],
        ["建立時間", date_text(identity.left_created_at),
         date_text(identity.right_created_at)],
    ]


def comparison_summary_rows(comparison: Any) -> list[list[str]]:
    summary = comparison.summary
    return [
        ["交易日", str(summary.left_sessions), str(summary.right_sessions), "—"],
        ["共同交易日", str(summary.aligned_sessions), str(summary.aligned_sessions),
         "—"],
        ["初始資金（CNY）", money(summary.left_initial_capital),
         money(summary.right_initial_capital), "—"],
        ["期末價值（CNY）", money(summary.left_final_value),
         money(summary.right_final_value), "—"],
        ["總報酬", pct(summary.left_total_return), pct(summary.right_total_return),
         pct(summary.total_return_difference)],
        ["淨損益（CNY）", money(summary.left_net_profit),
         money(summary.right_net_profit), money(summary.net_profit_difference)],
        ["基準報酬", pct(summary.left_benchmark_return),
         pct(summary.right_benchmark_return), "—"],
        ["超額報酬", pct(summary.left_excess_return),
         pct(summary.right_excess_return), pct(summary.excess_difference)],
    ]


def comparison_metric_rows(comparison: Any) -> list[list[str]]:
    rows: list[list[str]] = []
    for entry in comparison.metrics:
        rows.append([
            entry.label,
            _comparison_value(entry.left, entry.kind),
            _comparison_value(entry.right, entry.kind),
            _comparison_value(entry.difference, entry.kind),
        ])
    return rows


def comparison_equity_rows(comparison: Any, limit: int = 200) -> list[list[str]]:
    equity = comparison.equity
    total = len(equity.sessions)
    start = max(0, total - max(0, int(limit)))
    rows: list[list[str]] = []
    for index in range(start, total):
        rows.append([
            date_text(equity.sessions[index]),
            _comparison_value(equity.left[index], "number"),
            _comparison_value(equity.right[index], "number"),
            _comparison_value(equity.differences[index], "number"),
        ])
    return rows


def comparison_quality_rows(comparison: Any) -> list[list[str]]:
    quality = comparison.quality
    def skipped(entries) -> str:
        return "、".join(f"{name}={count}" for name, count in entries) or MISSING
    return [
        ["等級", quality.left_grade or MISSING, quality.right_grade or MISSING],
        ["分數", number(quality.left_score, digits=1),
         number(quality.right_score, digits=1)],
        ["價格覆蓋", pct(quality.left_price_coverage),
         pct(quality.right_price_coverage)],
        ["匯率覆蓋", pct(quality.left_fx_coverage), pct(quality.right_fx_coverage)],
        ["動能覆蓋", pct(quality.left_momentum_coverage),
         pct(quality.right_momentum_coverage)],
        ["略過訂單", skipped(quality.left_skipped), skipped(quality.right_skipped)],
        ["異常筆數", str(quality.left_anomalies), str(quality.right_anomalies)],
    ]


def backfill_lines(result: Any) -> list[str]:
    """Readable lines for one backfill outcome (pure, no formatting state)."""
    header = "資料補齊結果：成功" if result.ok else "資料補齊結果：部分失敗"
    lines = [header]
    lines.extend(result.plan.describe())
    for message in result.messages:
        lines.append(str(message))
    return lines
