# -*- coding: utf-8 -*-
"""Minimal extended-hours quote provider (Monitor-M1 §5.2).

M1 keeps a single provider (yfinance, via the isolated subprocess helper) behind
this module; provider registry/health/retry is M2.  A provider failure must stay
visible: the functions return empty containers and :func:`provider_status`
reports ``ok=False`` plus the error text and the last successful update time —
never a synthetic 0% or a flat quote (ruling D6).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Sequence

import pandas as pd

from fa.data.market import _yf_download_df
from fa.market.profiles import market_for_symbol, market_timezone
from fa.market.quotes import IntradayBar, MarketQuote
from fa.market.session import resolve_session
from fa.utils.logging_setup import get_logger

PROVIDER_NAME = "yfinance"
ERROR_KIND_NO_TICKERS = "no-tickers"
ERROR_KIND_PROVIDER = "provider-error"

_LAST_ERROR: str | None = None
_LAST_ERROR_KIND: str | None = None
_LAST_SUCCESS_AT: datetime | None = None


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC）")
    return instant.astimezone(timezone.utc)


def _record_error(message: str, *, kind: str = ERROR_KIND_PROVIDER) -> None:
    global _LAST_ERROR, _LAST_ERROR_KIND
    _LAST_ERROR = message
    _LAST_ERROR_KIND = kind


def _record_success(instant: datetime) -> None:
    global _LAST_ERROR, _LAST_ERROR_KIND, _LAST_SUCCESS_AT
    _LAST_ERROR = None
    _LAST_ERROR_KIND = None
    _LAST_SUCCESS_AT = instant


def reset_provider_state() -> None:
    """Clear the module-level provider state (tests and explicit retries)."""
    global _LAST_ERROR, _LAST_ERROR_KIND, _LAST_SUCCESS_AT
    _LAST_ERROR = None
    _LAST_ERROR_KIND = None
    _LAST_SUCCESS_AT = None


def _ticker_frame(df: pd.DataFrame | None, ticker: str) -> pd.DataFrame | None:
    if df is None:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        try:
            return df.xs(ticker, axis=1, level=-1)
        except KeyError:
            return None
    return df


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def fetch_intraday_bars(
    tickers: Sequence[str],
    *,
    fetched_at: datetime,
    period: str = "5d",
    timeout: int = 90,
) -> tuple[IntradayBar, ...]:
    """Return **every** valid minute bar (never only the last one)."""
    fetched_at = _require_aware(fetched_at, "fetched_at")
    wanted = [str(t) for t in tickers if t]
    if not wanted:
        _record_error("未提供任何 ticker（holdings 解析後為空）",
                      kind=ERROR_KIND_NO_TICKERS)
        return ()
    frame = _yf_download_df(
        wanted,
        period=period,
        interval="1m",
        prepost=True,
        group_by="column",
        keep_index_tz=True,
    )
    if frame is None or frame.empty:
        _record_error("yfinance download 失敗或回傳空資料")
        return ()

    bars: list[IntradayBar] = []
    for ticker in wanted:
        sub = _ticker_frame(frame, ticker)
        if sub is None or sub.empty:
            continue
        for stamp, row in sub.iterrows():
            close = _finite(row.get("Close"))
            if close is None:
                continue
            ts = pd.Timestamp(stamp)
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            end = ts.to_pydatetime().astimezone(timezone.utc)
            open_ = _finite(row.get("Open")) or close
            high = _finite(row.get("High")) or close
            low = _finite(row.get("Low")) or close
            bars.append(
                IntradayBar(
                    ticker=ticker,
                    provider_symbol=ticker,
                    start=end - timedelta(minutes=1),
                    end=end,
                    open=open_,
                    high=high,
                    low=low,
                    close=close,
                    volume=_finite(row.get("Volume")),
                    session_state=resolve_session(end).session_state.value,
                    quote_type="minute_bar",
                    provider=PROVIDER_NAME,
                )
            )
    if not bars:
        _record_error("yfinance 分鐘線沒有有效 Close")
        return ()
    _record_success(fetched_at)
    return tuple(bars)


def market_date_for_stamp(stamp, market: str) -> date:
    """Session date of a daily-bar stamp in ``market``'s exchange timezone.

    A 00:00 UTC bar for ``0700.HK`` belongs to the previous local day; using a
    hardcoded ``America/New_York`` conversion (M1) shifts non-US dates.
    """
    moment = pd.Timestamp(stamp)
    if moment.tzinfo is None:
        moment = moment.tz_localize("UTC")
    return moment.tz_convert(market_timezone(market)).date()


def fetch_daily_close_history(
    tickers: Sequence[str],
    *,
    period: str = "7d",
    timeout: int = 90,
) -> dict[str, tuple[tuple[date, float], ...]]:
    """Ascending daily closes per ticker: ``{ticker: ((date, close), ...)}``.

    Used where a ratio needs more than the latest close (e.g. the NQ proxy);
    the daily-close contract itself is unchanged.
    """
    wanted = [str(t) for t in tickers if t]
    if not wanted:
        _record_error("未提供任何 ticker（holdings 解析後為空）",
                      kind=ERROR_KIND_NO_TICKERS)
        return {}
    frame = _yf_download_df(
        wanted,
        period=period,
        interval="1d",
        group_by="column",
        keep_index_tz=True,
    )
    if frame is None or frame.empty:
        _record_error("yfinance 日線下載失敗或回傳空資料")
        return {}

    out: dict[str, tuple[tuple[date, float], ...]] = {}
    for ticker in wanted:
        sub = _ticker_frame(frame, ticker)
        if sub is None or sub.empty:
            continue
        closes_column = sub.get("Close")
        if closes_column is None:
            continue
        valid = closes_column.dropna()
        if valid.empty:
            continue
        rows: list[tuple[date, float]] = []
        for stamp, value in valid.items():
            close = _finite(value)
            if close is None:
                continue
            moment = pd.Timestamp(stamp)
            if moment.tzinfo is None:
                moment = moment.tz_localize("UTC")
            rows.append((market_date_for_stamp(moment, market_for_symbol(ticker)),
                         close))
        if rows:
            out[ticker] = tuple(rows)
    if out:
        _record_success(datetime.now(timezone.utc))
    return out


def fetch_daily_closes(
    tickers: Sequence[str],
    *,
    period: str = "7d",
    timeout: int = 90,
) -> dict[str, tuple[date, float]]:
    """Latest daily close per ticker as ``{ticker: (session_date, close)}``."""
    history = fetch_daily_close_history(tickers, period=period, timeout=timeout)
    return {ticker: rows[-1] for ticker, rows in history.items() if rows}


def provider_status(
    quotes: Iterable[MarketQuote | IntradayBar] | None = None,
) -> dict:
    """Provider health for the status bar (D6/D8)."""
    items = list(quotes or ())
    return {
        "provider": PROVIDER_NAME,
        "ok": bool(items) and _LAST_ERROR is None,
        "error": _LAST_ERROR,
        "error_kind": _LAST_ERROR_KIND,
        "last_success_at": (
            _LAST_SUCCESS_AT.isoformat() if _LAST_SUCCESS_AT is not None else None
        ),
        "quote_count": len(items),
    }


__all__ = [
    "ERROR_KIND_NO_TICKERS",
    "ERROR_KIND_PROVIDER",
    "PROVIDER_NAME",
    "fetch_daily_close_history",
    "fetch_daily_closes",
    "fetch_intraday_bars",
    "market_date_for_stamp",
    "provider_status",
    "reset_provider_state",
]
