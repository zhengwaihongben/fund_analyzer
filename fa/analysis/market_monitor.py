# -*- coding: utf-8 -*-
"""Market monitor payload (Monitor-M1 §5.3).

Builds one dict from the latest holdings plus the extended-hours provider:
session state, quote freshness per holding, reference regular close, coverage
and the covered-average/contribution split.  Legacy keys are kept so the old
GUI path and ``fa.__init__`` lazy export keep working.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from fa.data.extended_hours_provider import (
    PROVIDER_NAME,
    fetch_daily_close_history,
    fetch_daily_closes,
    provider_status,
)
from fa.data.holdings import top_holdings
from fa.data.intraday_provider import IntradayRequest, get_intraday_provider
from fa.data.ticker_mapping import resolve_tickers
from fa.market.quotes import (
    FRESHNESS_THRESHOLDS,
    MarketQuote,
    classify_quote,
    reference_price,
    snapshot_time_range,
    timestamp_spread_warning,
)
from fa.market.session import MarketSession, SessionState, resolve_session
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

COVERED_AVERAGE_DISCLAIMER = (
    "estimate_return 是已覆蓋持倉平均，不是基金預估漲幅"
)
_LAST_KNOWN_STATES = frozenset({
    SessionState.CLOSED,
    SessionState.HOLIDAY,
    SessionState.UNKNOWN,
})


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC）")
    return instant.astimezone(timezone.utc)


def _yesterday_official_return(fund_code: str, save_dir: Path) -> float | None:
    nav_csv = save_dir / f"{fund_code}_daily_nav.csv"
    if not nav_csv.exists():
        return None
    try:
        frame = pd.read_csv(nav_csv)
        if len(frame) >= 2:
            last = float(frame["NAV"].iloc[-1])
            prev = float(frame["NAV"].iloc[-2])
            if prev:
                return (last / prev - 1) * 100
    except Exception as exc:  # noqa: BLE001 - 只是輔助資訊
        log.warning("[%s] 讀取昨日淨值失敗: %s", fund_code, exc)
    return None


def _nq_futures_return() -> float | None:
    """NQ proxy move from two daily closes (M2-F; no intraday series for futures)."""
    try:
        history = fetch_daily_close_history(("NQ=F",), period="5d")
        rows = history.get("NQ=F") or ()
        if len(rows) >= 2:
            last = float(rows[-1][1])
            prev = float(rows[-2][1])
            if prev:
                return (last / prev - 1) * 100
    except Exception as exc:  # noqa: BLE001 - 參考指標，失敗不影響主流程
        log.warning("納指期貨取得失敗: %s", exc)
    return None


def _overall_quality(
    session: MarketSession, quotes: list[MarketQuote], provider_ok: bool
) -> str:
    if session.session_state in _LAST_KNOWN_STATES:
        return "last_known"
    if not quotes or not provider_ok:
        return "missing"
    statuses = {quote.quality_status for quote in quotes}
    if "fresh" in statuses:
        return "fresh"
    if "stale" in statuses:
        return "stale"
    if "last_known" in statuses:
        return "last_known"
    return "missing"


def _reference_value(
    closes: dict[str, tuple], ticker: str, price_date
) -> tuple[object, float | None]:
    """Daily close on (or before) the reference date; never an unfinished bar."""
    found = closes.get(ticker)
    if found is None:
        return None, None
    session_day, close = found
    if price_date is not None and session_day > price_date:
        return None, None
    return session_day, close


def build_market_monitor(
    fund_code: str,
    save_dir: Path,
    *,
    now: datetime | None = None,
    calendar=None,
    thresholds=None,
) -> dict:
    """Session + quotes + reference prices for the post-market monitor window."""
    now = _require_aware(now, "now") if now is not None else datetime.now(timezone.utc)
    session = resolve_session(now, calendar=calendar)
    limits = dict(FRESHNESS_THRESHOLDS)
    if thresholds:
        limits.update(thresholds)
    reference = reference_price(session, calendar=calendar)
    provider = get_intraday_provider()
    capability = provider.capability

    result: dict = {
        "status": "success",
        "fund_code": fund_code,
        "session": session.to_dict(),
        "snapshot": {"time_range": [None, None], "fetched_at": now, "quote_count": 0},
        "provider": provider_status(()),
        "mapping": {"mapped": 0, "unmapped": [], "fallbacks": []},
        "overall_quality": "missing",
        "messages": [],
        "yesterday_official_return": _yesterday_official_return(fund_code, save_dir),
        "estimate_return": None,
        "covered_average_return": None,
        "known_nav_contribution": None,
        "covered_weighted_return": None,
        "coverage_ratio": None,
        "uncovered_weight": None,
        "total_weight": None,
        "nq_futures_return": _nq_futures_return(),
        "holdings": [],
    }

    clean_csv = save_dir / f"{fund_code}_holdings_clean.csv"
    if not clean_csv.exists():
        result["status"] = "error"
        result["messages"].append("找不到持仓数据，请先在主界面运行一次分析。")
        return result

    try:
        frame = pd.read_csv(clean_csv)
        latest = top_holdings(frame, 10)
    except Exception as exc:  # noqa: BLE001 - 顯示在 messages
        result["status"] = "error"
        result["messages"].append(f"读取持仓失败: {exc}")
        return result

    raw_codes = [str(row["StockCode"]).strip() for _, row in latest.iterrows()]
    mappings = resolve_tickers(raw_codes)
    mapping_by_raw = {mapping.raw: mapping for mapping in mappings}
    ticker_map: dict[str, str] = {
        mapping.raw: mapping.provider_symbol
        for mapping in mappings if mapping.mapped and mapping.provider_symbol
    }
    unmapped = [mapping.raw for mapping in mappings if not mapping.mapped]
    result["mapping"] = {
        "mapped": len(ticker_map),
        "unmapped": unmapped,
        "fallbacks": [
            {"raw": m.raw, "symbol": m.provider_symbol, "source": m.source}
            for m in mappings if m.mapped and m.source != "legacy"
        ],
    }
    tickers = list(ticker_map.values())
    if not tickers:
        result["status"] = "error"
        result["messages"].append("持仓中没有可映射的美股/港股代码。")
        return result

    closes = fetch_daily_closes(tickers)
    intraday = provider.fetch(
        IntradayRequest(
            tickers=tuple(tickers),
            session_state=session.session_state.value,
            as_of=now,
        )
    )
    bars = intraday.bars

    last_bar: dict[str, object] = {}
    for bar in bars:
        current = last_bar.get(bar.ticker)
        if current is None or bar.end >= current.end:
            last_bar[bar.ticker] = bar

    total_weight = float(
        pd.to_numeric(latest["Weight"], errors="coerce").fillna(0).sum()
    ) / 100.0
    result["total_weight"] = round(total_weight, 4)

    quotes: list[MarketQuote] = []
    covered_weight = 0.0
    contribution = 0.0
    missing_data = False

    for _, row in latest.iterrows():
        raw = str(row["StockCode"]).strip()
        weight = float(row["Weight"]) / 100.0
        item = {
            "ticker": raw,
            "name": row["Stock"],
            "weight": weight * 100,
            "regular_price": None,
            "post_price": None,
            "change_pct": None,
            "status": "",
            "quote_time": None,
            "quote_age_seconds": None,
            "quote_session": session.session_state.value,
            "quality_status": "missing",
            "reference_date": reference.price_date,
            "reference_price": None,
            "reference_type": reference.reference_type,
            "provider": PROVIDER_NAME,
            "quote_type": None,
        }

        if raw not in ticker_map:
            item["status"] = "未映射（已排除）"
            item["mapping_source"] = "unmapped"
            item["mapping_reason"] = mapping_by_raw[raw].reason if raw in mapping_by_raw else ""
            result["holdings"].append(item)
            missing_data = True
            continue

        ticker = ticker_map[raw]
        mapping = mapping_by_raw.get(raw)
        item["mapping_source"] = mapping.source if mapping else ""
        item["provider_symbol"] = ticker
        ref_day, ref_close = _reference_value(closes, ticker, reference.price_date)
        item["reference_date"] = ref_day
        item["reference_price"] = ref_close
        item["regular_price"] = ref_close

        bar = last_bar.get(ticker)
        quote = None
        if bar is not None:
            quote = classify_quote(
                MarketQuote(
                    ticker=raw,
                    provider_symbol=ticker,
                    market="US",
                    currency="USD",
                    price=bar.close,
                    bid=None,
                    ask=None,
                    volume=bar.volume,
                    market_timestamp=bar.end,
                    available_at=None,
                    fetched_at=now,
                    session_state=session.session_state.value,
                    quote_type=bar.quote_type,
                    provider=PROVIDER_NAME,
                    quote_age_seconds=None,
                    quality_status="missing",
                ),
                session=session,
                now=now,
                thresholds=limits,
            )
            quotes.append(quote)
            item["post_price"] = quote.price
            item["quote_time"] = quote.market_timestamp
            item["quote_age_seconds"] = quote.quote_age_seconds
            item["quote_session"] = quote.session_state
            item["quality_status"] = quote.quality_status
            item["quote_type"] = quote.quote_type

        if quote is not None and quote.price is not None and ref_close:
            change = (quote.price / ref_close - 1) * 100
            item["change_pct"] = change
            if quote.quality_status not in ("missing", "invalid"):
                covered_weight += weight
                contribution += change * weight
            else:
                missing_data = True
        else:
            item["status"] = "数据缺失"
            missing_data = True
        result["holdings"].append(item)

    first, last = snapshot_time_range(quotes)
    result["snapshot"] = {
        "time_range": [first, last],
        "fetched_at": now,
        "quote_count": len(quotes),
    }
    result["provider"] = payload = provider_status(quotes)
    payload["unavailable"] = intraday.unavailable
    payload["unavailable_reason"] = intraday.unavailable_reason
    payload["attempts"] = intraday.attempts
    payload["capability"] = {
        "provider": capability.provider,
        "kind": capability.kind,
        "min_interval": capability.min_interval,
        "history_days": capability.history_days,
        "rate_limit_per_minute": capability.rate_limit_per_minute,
        "session_states": sorted(capability.session_states),
        "delay_minutes": capability.delay_minutes,
    }
    if intraday.error and not payload.get("error"):
        payload["error"] = intraday.error
        payload["error_kind"] = intraday.error_kind
    result["overall_quality"] = _overall_quality(
        session, quotes, result["provider"]["ok"] and not intraday.unavailable
    )

    if covered_weight > 0:
        result["coverage_ratio"] = round(covered_weight, 4)
        result["covered_weighted_return"] = round(contribution, 4)
        result["known_nav_contribution"] = round(contribution, 4)
        average = contribution / covered_weight
        result["estimate_return"] = round(average, 4)
        result["covered_average_return"] = round(average, 4)
        result["uncovered_weight"] = round(max(0.0, total_weight - covered_weight), 4)
        if missing_data:
            result["messages"].append(
                f"⚠️ 僅 {covered_weight*100:.1f}% 的持倉取得盤後數據；"
                f"預估漲跌為已覆蓋部分平均，對淨值貢獻約 {contribution:+.2f}%"
            )
        else:
            result["messages"].append(
                f"覆蓋 {covered_weight*100:.1f}% 持倉，對淨值貢獻約 {contribution:+.2f}%"
            )
    else:
        result["status"] = "error"
        result["uncovered_weight"] = round(total_weight, 4)
        result["messages"].append("❌ 所有股票均无法获取盘后数据，无法预估")

    if unmapped:
        result["messages"].append(
            "未映射持倉（已排除，不計入覆蓋）：" + "、".join(unmapped)
        )
    if intraday.unavailable and intraday.unavailable_reason.startswith(
            "session-not-supported:"):
        result["messages"].append(
            f"此工作階段不提供盤中報價（{intraday.unavailable_reason}）"
        )
    elif intraday.unavailable_reason == "rate-limited":
        result["messages"].append("已達 provider 速率限制（rate-limited），本輪不抓取新報價")
    if result["provider"]["error"]:
        kind = result["provider"].get("error_kind") or "provider-error"
        result["messages"].append(
            f"provider 失敗（{PROVIDER_NAME}/{kind}）：{result['provider']['error']}"
        )
        if result["provider"]["last_success_at"]:
            result["messages"].append(
                f"上次成功更新：{result['provider']['last_success_at']}"
            )
    spread = timestamp_spread_warning(quotes)
    if spread:
        result["messages"].append(spread)
    if session.session_state is SessionState.UNKNOWN:
        result["messages"].append(
            "日曆未收錄此年份（calendar_coverage_unknown），只顯示最後已知資料"
        )
    elif session.session_state in (SessionState.CLOSED, SessionState.HOLIDAY):
        result["messages"].append("休市：最後已知資料，非即時報價")
    result["messages"].append(COVERED_AVERAGE_DISCLAIMER)
    return result


__all__ = ["COVERED_AVERAGE_DISCLAIMER", "build_market_monitor"]
