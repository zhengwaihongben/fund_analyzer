"""Pure formatting helpers shared by every GUI area.

The functions here are deliberately dependency-free: no Tkinter, no database,
no network.  A widget may colour a value, but the text itself must always say
what it is (``+0.19%``, ``—``), so colour never becomes the only signal.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

__all__ = [
    "MISSING",
    "color_for",
    "date_text",
    "money",
    "number",
    "order_rows",
    "order_status_text",
    "pct",
    "quality_grade_text",
    "quality_rows",
    "quality_text",
    "rebalance_rows",
    "rebalance_status_text",
    "scope_text",
    "status_text",
]

MISSING = "—"

_QUALITY = {
    "ok": "正常",
    "low": "偏低",
    "medium": "中等",
    "high": "高",
    "partial": "部分覆蓋",
    "insufficient": "資料不足",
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
    """Map a data-quality level to Chinese display text."""
    if value is None:
        return MISSING
    key = str(value).strip().lower()
    if not key:
        return MISSING
    return _QUALITY.get(key, str(value))


def color_for(value: Any) -> str:
    """Colour hint for a signed number: red up, green down, grey missing.

    Chinese market convention: red = positive, green = negative.  Callers must
    still print the sign, because colour alone is not an accessible signal.
    """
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
    "full_portfolio": "完整組合",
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
