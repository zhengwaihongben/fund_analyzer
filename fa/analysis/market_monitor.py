# -*- coding: utf-8 -*-
"""Market monitor payload (Monitor-M1 §5.3, Monitor-M3 M3-05…M3-08).

Builds one dict from the latest holdings view plus the extended-hours and FX
providers: session state, per-holding quote freshness, the three-part
``local``/``fx``/``interaction`` decomposition of each holding's CNY move, the
five-bucket weight split and the coverage numbers.

Two invariants are load-bearing and must not drift:

* ``r_cny = (1 + r_local) * (1 + r_fx) - 1`` — the same helpers as
  :mod:`fa.analysis.portfolio_return`, never a second formula.  Hence
  ``known_nav_contribution == local_contribution + fx_contribution +
  interaction_contribution`` exactly (ruling M3-05).
* ``coverage_ratio`` divides by the **fund total weight** (1.0), not by the
  disclosed Top-10 weight (ruling M3-Q2); ``disclosed_weight`` /
  ``coverage_of_known`` carry the old basis.  ``total_weight`` still means
  "sum of the disclosed weights" and must not be re-normalised to 1.0.

Legacy keys (``estimate_return``, ``covered_weighted_return``,
``known_nav_contribution``) keep their M1/M2 meaning so the old GUI path and
``fa.__init__`` lazy export keep working.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from fa.analysis.monitor_run import RunRecorder, build_run_meta
from fa.analysis.portfolio_return import combine_returns, price_return
from fa.analysis.quote_basis import classify_bar_basis, settlement_price
from fa.data.extended_hours_provider import (
    PROVIDER_NAME,
    fetch_daily_close_history,
    fetch_daily_closes,
    provider_status,
)
from fa.data.intraday_provider import select_session_provider, session_is_supported
from fa.data.providers import KIND_INTRADAY, unsupported_sessions
from fa.data.fx_quote import (
    FX_MISSING_STATUSES,
    FX_STATUS_OK,
    FX_STATUS_STALE,
    FxQuoteFetch,
    FxQuoteRequest,
    regular_close_instant,
    resolve_fx,
    get_fx_quote_provider,
)
from fa.data.holdings_service import (
    STATUS_OK,
    HoldingRow,
    HoldingsView,
    load_holdings_view,
)
from fa.data.intraday_provider import (
    UNAVAILABLE_SESSION_PREFIX,
    IntradayFetch,
    IntradayRequest,
    get_intraday_provider,
)
from fa.data.providers import KIND_INTRADAY, market_support
from fa.data.ticker_mapping import TickerMapping, resolve_tickers
from fa.market.multi_market import (
    FX_REFERENCE_SKEW_WARNING_SECONDS,
    MultiMarketSession,
    classify_quote_for_market,
    fx_reference_skew_seconds,
    market_reference_instant,
    reference_price_for,
    resolve_market_session,
    unknown_market_session,
)
from fa.market.profiles import (
    STATUS_PREVIEW,
    get_market_profile,
    market_for_symbol,
)
from fa.market.quotes import (
    FRESHNESS_THRESHOLDS,
    MarketQuote,
    classify_quote,
    reference_price,
    snapshot_time_range,
    timestamp_spread_warning,
)
from fa.market.session import (
    MarketSession,
    SessionState,
    resolve_session,
    trade_date_for,
)
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

COVERED_AVERAGE_DISCLAIMER = (
    "estimate_return 是已覆蓋持倉平均，不是基金預估漲幅"
)

#: Payload schema marker: M3 changes the coverage denominator (ruling M3-Q2).
CONTRIBUTION_VERSION = "M3"
COVERAGE_BASIS = "fund_total_weight"

#: Five exclusive buckets, first match wins (M3-07).
BUCKET_COVERED = "covered"
BUCKET_STALE = "stale"
BUCKET_MISSING = "missing"
BUCKET_UNSUPPORTED = "unsupported"
BUCKET_UNDISCLOSED = "undisclosed"
BUCKETS = (BUCKET_COVERED, BUCKET_STALE, BUCKET_MISSING, BUCKET_UNSUPPORTED,
           BUCKET_UNDISCLOSED)

REASON_OK = "ok"
REASON_UNMAPPED = "unmapped_ticker"
REASON_UNSUPPORTED_ASSET = "unsupported_asset_type"
REASON_STALE_FX = "stale-fx"
REASON_MISSING_QUOTE = "missing-quote"
REASON_MISSING_REFERENCE = "missing-reference-price"

STATUS_TEXT = {
    BUCKET_COVERED: "已覆盖",
    BUCKET_STALE: "報價過舊",
    BUCKET_MISSING: "数据缺失",
    BUCKET_UNSUPPORTED: "未支援資產類型",
    BUCKET_UNDISCLOSED: "未揭露",
}

#: Machine-readable status per bucket (§15.3: fresh/stale/missing/unsupported).
STATUS_CODE = {
    BUCKET_COVERED: "fresh",
    BUCKET_STALE: "stale",
    BUCKET_MISSING: "missing",
    BUCKET_UNSUPPORTED: "unsupported",
    BUCKET_UNDISCLOSED: "undisclosed",
}

#: Currency implied by the market when the holding row carries none (M4-03).
_MARKET_CURRENCY = {"US": "USD", "HK": "HKD", "SIX": "CHF", "LSE": "GBP"}

#: ``market_and_currency`` names the exchange; §15.3 shows the market code.
_MARKET_ALIASES = {"HKEX": "HK"}

_LAST_KNOWN_STATES = frozenset({
    SessionState.CLOSED,
    SessionState.HOLIDAY,
    SessionState.UNKNOWN,
})

_QUOTE_MISSING_QUALITIES = frozenset({"missing", "invalid"})
_QUOTE_STALE_QUALITIES = frozenset({"stale", "last_known", "invalid"})

_NAV_ENCODINGS = ("utf-8-sig", "utf-8", "gbk")


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC）")
    return instant.astimezone(timezone.utc)


def _yesterday_official_return(fund_code: str, save_dir: Path) -> float | None:
    """Last official NAV day-over-day move from the daily NAV CSV (stdlib only)."""
    nav_csv = Path(save_dir) / f"{fund_code}_daily_nav.csv"
    if not nav_csv.is_file():
        return None
    rows: list[dict] = []
    for encoding in _NAV_ENCODINGS:
        try:
            with nav_csv.open("r", encoding=encoding, newline="") as handle:
                rows = [dict(row) for row in csv.DictReader(handle)]
            break
        except UnicodeDecodeError:
            continue
        except Exception as exc:  # noqa: BLE001 - 只是輔助資訊
            log.warning("[%s] 讀取昨日淨值失敗: %s", fund_code, exc)
            return None
    try:
        if len(rows) >= 2:
            last = float(rows[-1]["NAV"])
            prev = float(rows[-2]["NAV"])
            if prev:
                return (last / prev - 1) * 100
    except Exception as exc:  # noqa: BLE001 - 只是輔助資訊
        log.warning("[%s] 解析昨日淨值失敗: %s", fund_code, exc)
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


def _bucket_for_row(
    row: HoldingRow,
    mapping: TickerMapping | None,
    fx_status: str,
    quote: MarketQuote | None,
) -> tuple[str, str]:
    """Five-bucket classification, first match wins (M3-07)."""
    if mapping is None or not mapping.mapped:
        return BUCKET_UNSUPPORTED, REASON_UNMAPPED
    if not row.is_supported_asset_type:
        return BUCKET_UNSUPPORTED, REASON_UNSUPPORTED_ASSET
    if fx_status in FX_MISSING_STATUSES:
        return BUCKET_MISSING, fx_status
    if fx_status == FX_STATUS_STALE:
        return BUCKET_STALE, REASON_STALE_FX
    if quote is None or quote.price is None:
        return BUCKET_MISSING, REASON_MISSING_QUOTE
    if quote.quality_status in _QUOTE_MISSING_QUALITIES:
        return BUCKET_MISSING, REASON_MISSING_QUOTE
    if quote.quality_status in _QUOTE_STALE_QUALITIES:
        return BUCKET_STALE, quote.quality_status
    return BUCKET_COVERED, REASON_OK


def _status_text(bucket: str, reason: str) -> str:
    if bucket == BUCKET_UNSUPPORTED and reason == REASON_UNMAPPED:
        return "未映射（已排除）"
    if bucket == BUCKET_MISSING and reason == REASON_MISSING_REFERENCE:
        return "数据缺失"
    return STATUS_TEXT.get(bucket, "")


def _market_code(value) -> str | None:
    """Normalise a market label to the short code shown in the table (M4-03)."""
    text = str(value or "").strip().upper()
    if not text:
        return None
    return _MARKET_ALIASES.get(text, text)


def _capability_payload(capability) -> dict:
    return {
        "provider": capability.provider,
        "kind": capability.kind,
        "min_interval": capability.min_interval,
        "history_days": capability.history_days,
        "rate_limit_per_minute": capability.rate_limit_per_minute,
        "session_states": sorted(capability.session_states),
        "delay_minutes": capability.delay_minutes,
    }


def _empty_payload(fund_code: str, session: MarketSession, now: datetime, *,
                   yesterday: float | None, nq: float | None) -> dict:
    return {
        "status": "success",
        "fund_code": fund_code,
        # Monitor-M5: the observation instant, frozen so that a snapshot can be
        # identified and stored later without re-reading the wall clock.
        "as_of": now.isoformat(),
        "session": session.to_dict(),
        "markets": {},
        "snapshot": {"time_range": [None, None], "fetched_at": now, "quote_count": 0},
        "fx_reference_by_market": {},
        "fx_reference_skew_seconds": None,
        "provider": provider_status(()),
        "fx_provider": {"provider": "", "ok": False, "missing": []},
        "mapping": {"mapped": 0, "unmapped": [], "fallbacks": []},
        "overall_quality": "missing",
        "messages": [],
        # 23/5: False when the intraday provider does not declare the current
        # session (the overnight book) — the empty quotes are expected there,
        # not a provider failure.
        "session_quotes_supported": True,
        # 23/5: named capability gaps for this session (see fa.data.providers);
        # empty when the provider declares the session.
        "session_quotes_gap": [],
        "yesterday_official_return": yesterday,
        "estimate_return": None,
        "covered_average_return": None,
        "known_nav_contribution": None,
        "covered_weighted_return": None,
        "coverage_ratio": None,
        "uncovered_weight": None,
        "total_weight": None,
        "nq_futures_return": nq,
        "holdings": [],
        "contribution_version": CONTRIBUTION_VERSION,
        "coverage_basis": COVERAGE_BASIS,
        "coverage_of_known": None,
        "covered_weight": None,
        "local_contribution": None,
        "fx_contribution": None,
        "interaction_contribution": None,
        "weights": {},
        "stale_weight": None,
        "missing_weight": None,
        "unsupported_weight": None,
        "undisclosed_weight": None,
        "holdings_scope": None,
        "scope_label": None,
        "scope_source": None,
        "disclosed_weight": None,
        "quarter": None,
        "holding_date": None,
        "disclosure_date": None,
        "disclosure_date_type": "unknown",
    }


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _apply_quote_basis(item: dict, *, session_state: str, trade_date,
                       bar_end, price, now: datetime) -> None:
    """把 P9 的基準判決寫進行別（沒有 bar 時也留下明確的 unavailable）。"""
    basis = classify_bar_basis(
        session_state=session_state,
        trade_date=trade_date,
        bar_trade_date=(trade_date_for(bar_end) if bar_end is not None else None),
        now=now,
    )
    item["quote_basis"] = basis.kind
    item["quote_basis_label"] = basis.label
    item["quote_basis_final"] = basis.final
    item["quote_basis_usable"] = basis.usable_for_settlement
    item["quote_basis_reason"] = basis.reason
    item["settlement_price"] = settlement_price(price, basis)


def _scope_payload(view: HoldingsView) -> dict:
    return {
        "holdings_scope": view.holdings_scope,
        "scope_label": view.scope_label,
        "scope_source": view.scope_source,
        "disclosed_weight": round(view.disclosed_weight, 6),
        "undisclosed_weight": round(view.undisclosed_weight, 6),
        "quarter": view.quarter,
        "holding_date": _iso(view.holding_date),
        "disclosure_date": _iso(view.disclosure_date),
        "disclosure_date_type": view.disclosure_date_type,
    }


def _fx_request(view: HoldingsView, reference_time: datetime,
                now: datetime) -> FxQuoteRequest:
    currencies = sorted({
        str(row.currency or "").strip().upper()
        for row in view.rows
        if str(row.currency or "").strip()
    })
    return FxQuoteRequest(currencies=tuple(currencies),
                          reference_time=reference_time, as_of=now)


def _fetch_fx(view: HoldingsView, reference_time: datetime,
              now: datetime) -> FxQuoteFetch:
    """Fetch FX points once for every currency in the view (never raises)."""
    try:
        provider = get_fx_quote_provider()
        return provider.fetch(_fx_request(view, reference_time, now))
    except Exception as exc:  # noqa: BLE001 - 匯率只是拆解輸入，不讓例外穿出
        log.warning("匯率 provider 失敗: %s", exc)
        return FxQuoteFetch(provider="", ok=False, fetched_at=now,
                            missing=(), error=f"{type(exc).__name__}: {exc}",
                            unavailable=True, error_kind="provider-error")


#: 23/5: sessions that only exist after 2026-12-06 21:00 ET.  Legacy states keep
#: the unconditional fetch so the pre-event payload stays bit-identical.
_GATED_SESSION_STATES = frozenset({"OVERNIGHT", "PAUSE"})


def _declares_session_quotes(session_state: str, capability, provider=None) -> bool:
    """Whether quotes for ``session_state`` can be requested at all.

    Single source of truth: :func:`fa.data.intraday_provider.session_is_supported`
    — the same predicate ``fetch`` uses before answering
    ``session-not-supported:<state>``.  No second copy of the state list.
    """
    if session_state not in _GATED_SESSION_STATES:
        return True
    if provider is not None:
        return session_is_supported(provider, session_state)
    declared = getattr(capability, "session_states", ()) or ()
    return session_state in frozenset(declared)


def build_market_monitor(
    fund_code: str,
    save_dir: Path,
    *,
    now: datetime | None = None,
    calendar=None,
    thresholds=None,
    run_recorder: RunRecorder | None = None,
) -> dict:
    """Session + quotes + reference prices + the M3 contribution decomposition."""
    now = _require_aware(now, "now") if now is not None else datetime.now(timezone.utc)
    session = resolve_session(now, calendar=calendar)
    limits = dict(FRESHNESS_THRESHOLDS)
    if thresholds:
        limits.update(thresholds)
    reference = reference_price(session, calendar=calendar)
    provider = get_intraday_provider()
    capability = provider.capability

    # M6: one resolved session per market.  The US entry is the M1 session (the
    # resolver delegates), so global M1/M2/M5 behaviour is unchanged.
    market_sessions: dict[str, MultiMarketSession] = {
        "US": resolve_market_session(now, "US", calendar=calendar),
    }

    def _session_for(market: str) -> MultiMarketSession:
        key = _market_code(market) or "US"
        resolved = market_sessions.get(key)
        if resolved is None:
            try:
                resolved = resolve_market_session(now, key)
            except ValueError:
                resolved = unknown_market_session(now, key)
            market_sessions[key] = resolved
        return resolved

    result = _empty_payload(
        fund_code, session, now,
        yesterday=_yesterday_official_return(fund_code, save_dir),
        nq=_nq_futures_return(),
    )

    view = load_holdings_view(fund_code, save_dir)
    if view.status != STATUS_OK or not view.rows:
        result["status"] = "error"
        result["messages"].append("找不到持倉數據，請先在主界面運行一次分析。")
        return result

    result.update(_scope_payload(view))

    raw_codes = [row.ticker for row in view.rows]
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
        result["messages"].append("持倉中沒有可映射的美股/港股代碼。")
        return result

    reference_time = regular_close_instant(
        reference.price_date or (session.session_date))
    fx_fetch = _fetch_fx(view, reference_time, now)
    result["fx_provider"] = {
        **fx_fetch.to_dict(),
        "reference_time": reference_time.isoformat(),
    }

    closes = fetch_daily_closes(tickers)
    # M6: the intraday feed only declares the US session market.  Non-US tickers
    # are never sent under a US session (that would relabel their bars).
    intraday_tickers = tuple(
        ticker for ticker in tickers if market_for_symbol(ticker) == "US")
    session_state = session.session_state.value
    # P7: the configured default may not cover this session while another
    # *configured* provider does (e.g. an opt-in overnight feed).  The choice is
    # derived from the provider registry, never from a provider name; when the
    # default already declares the session this is a no-op.
    provider, switched = select_session_provider(session_state, default=provider)
    if switched:
        capability = provider.capability
        result["session_quotes_provider"] = getattr(provider, "name", "")
        result["messages"].append(
            f"{session_state} 時段改由 {getattr(provider, 'name', '?')} 取得盤中報價"
            "（預設 provider 未宣告此 session；僅本輪報價，NAV 錨點不變）")
    capability_payload = _capability_payload(capability)
    quote_provider = (getattr(provider, "name", PROVIDER_NAME)
                      if switched else PROVIDER_NAME)
    # 23/5: the declared capability may not reach the overnight session.  Ask the
    # provider only when it says it covers this state; otherwise degrade loudly
    # instead of reporting an unsupported state's empty result as a failure.
    supported = _declares_session_quotes(session_state, capability, provider)
    result["session_quotes_supported"] = supported
    if supported:
        intraday = provider.fetch(
            IntradayRequest(
                tickers=intraday_tickers,
                session_state=session_state,
                as_of=now,
            )
        )
    else:
        declared_states = frozenset(
            getattr(capability, "session_states", ()) or ())
        gap = sorted(unsupported_sessions(
            getattr(provider, "name", PROVIDER_NAME), KIND_INTRADAY,
            capability=capability) | {session_state})
        intraday = IntradayFetch(
            provider=getattr(provider, "name", PROVIDER_NAME),
            ok=False,
            unavailable=True,
            unavailable_reason=f"{UNAVAILABLE_SESSION_PREFIX}{session_state}",
            fetched_at=now,
            error_kind="session-not-supported",
        )
        result["session_quotes_gap"] = gap
        result["messages"].append(
            f"{session_state} 時段：盤中報價 provider 未宣告支援"
            f"（宣告：{', '.join(sorted(declared_states)) or '無'}；"
            f"明確缺項：{', '.join(gap) or '無'}）；"
            "本輪沒有盤中報價，覆蓋率 0 屬預期，NAV 錨點仍是 16:00 收盤競價"
        )
        log.warning(
            "intraday provider %s does not declare session %s; serving a "
            "degraded snapshot (no intraday quotes)",
            getattr(provider, "name", "?"), session_state)
    bars = intraday.bars

    last_bar: dict[str, object] = {}
    for bar in bars:
        current = last_bar.get(bar.ticker)
        if current is None or bar.end >= current.end:
            last_bar[bar.ticker] = bar

    total_weight = sum(row.weight for row in view.rows)
    result["total_weight"] = round(total_weight, 6)
    disclosed = view.disclosed_weight

    bucket_weight = {bucket: 0.0 for bucket in BUCKETS}
    quotes: list[MarketQuote] = []
    local_contribution = 0.0
    fx_contribution = 0.0
    interaction_contribution = 0.0
    cross_market = False
    market_stats: dict[str, dict] = {}

    for row in view.rows:
        raw = row.ticker
        weight = row.weight
        currency = str(row.currency or "").strip().upper()
        mapping = mapping_by_raw.get(raw)
        item = {
            "ticker": raw,
            "name": row.name,
            "weight": weight * 100,
            "currency": None,
            "market": None,
            "status_code": "missing",
            "asset_type": row.asset_type_value,
            "regular_price": None,
            "post_price": None,
            "change_pct": None,
            "local_change": None,
            "fx_change": None,
            "cny_change": None,
            "nav_contribution": None,
            "status": "",
            "bucket": BUCKET_MISSING,
            "bucket_reason": "",
            "quote_time": None,
            "quote_age_seconds": None,
            "quote_session": session.session_state.value,
            "market_session_phase": None,
            "market_timezone": None,
            "market_session_date": None,
            "market_calendar_verified": False,
            "quality_status": "missing",
            "reference_date": reference.price_date,
            "reference_price": None,
            "reference_type": reference.reference_type,
            "provider": PROVIDER_NAME,
            "quote_type": None,
            "fx_status": "",
            "fx_note": "",
            "fx_quote_type": None,
            "fx_reference_rate": None,
            "fx_latest_rate": None,
            "fx_reference_time": None,
            "mapping_source": mapping.source if mapping else "",
            "mapping_reason": mapping.reason if mapping else "",
        }

        if row.market and row.market not in ("US", ""):
            cross_market = True

        if mapping is None or not mapping.mapped:
            item["bucket"] = BUCKET_UNSUPPORTED
            item["bucket_reason"] = REASON_UNMAPPED
            item["status_code"] = "unsupported"
            item["status"] = _status_text(item["bucket"], item["bucket_reason"])
            bucket_weight[BUCKET_UNSUPPORTED] += weight
            result["holdings"].append(item)
            continue

        ticker = ticker_map[raw]
        market_key = (_market_code(row.market)
                      or _market_code(mapping.market)
                      or market_for_symbol(ticker))
        market_session = _session_for(market_key)
        profile = get_market_profile(market_session.market)
        item["market"] = market_session.market
        item["currency"] = (currency
                            or _MARKET_CURRENCY.get(item["market"])
                            or (profile.currency if profile is not None else None)
                            or (mapping.currency or None))
        item["market_session_phase"] = market_session.phase.value
        item["market_timezone"] = market_session.exchange_timezone
        item["market_session_date"] = market_session.session_date
        item["market_calendar_verified"] = market_session.calendar_verified
        item["quote_session"] = market_session.session_state.value
        item["provider_symbol"] = ticker

        if market_session.market == "US":
            row_reference = reference
        else:
            row_reference = reference_price_for(market_session)
        if row_reference is None:
            ref_day, ref_close = None, None
        else:
            ref_day, ref_close = _reference_value(
                closes, ticker, row_reference.price_date)
        item["reference_date"] = ref_day
        item["reference_price"] = ref_close
        item["regular_price"] = ref_close
        item["reference_type"] = (row_reference.reference_type
                                  if row_reference is not None
                                  else "unverified_market")

        # M6: FX is aligned to *this market's* reference close, not one global
        # US close; a 6h+ skew is surfaced.
        fx_reference_time = market_reference_instant(market_session) or reference_time
        item["fx_reference_time"] = fx_reference_time
        fx = resolve_fx(
            item["currency"] or "",
            fx_fetch.series.get(item["currency"] or "", ()),
            reference_time=fx_reference_time,
            as_of=now,
        )
        item["fx_status"] = fx.status
        item["fx_note"] = fx.note
        item["fx_quote_type"] = fx.quote_type
        item["fx_reference_rate"] = fx.reference_rate
        item["fx_latest_rate"] = fx.latest_rate

        bar = last_bar.get(ticker)
        quote = None
        if bar is not None:
            quote = classify_quote_for_market(
                MarketQuote(
                    ticker=raw,
                    provider_symbol=ticker,
                    market=market_session.market,
                    currency=item["currency"] or "USD",
                    price=bar.close,
                    bid=None,
                    ask=None,
                    volume=bar.volume,
                    market_timestamp=bar.end,
                    available_at=None,
                    fetched_at=now,
                    session_state=market_session.session_state.value,
                    quote_type=bar.quote_type,
                    provider=quote_provider,
                    quote_age_seconds=None,
                    quality_status="missing",
                ),
                session=market_session,
                now=now,
                thresholds=limits if market_session.market == "US" else None,
            )
            quotes.append(quote)
            item["post_price"] = quote.price
            item["quote_time"] = quote.market_timestamp
            item["quote_age_seconds"] = quote.quote_age_seconds
            item["quote_session"] = quote.session_state
            item["quality_status"] = quote.quality_status
            item["quote_type"] = quote.quote_type
            if switched:
                item["provider"] = quote.provider

        _apply_quote_basis(
            item,
            session_state=market_session.session_state.value,
            trade_date=market_session.trade_date,
            bar_end=(bar.end if bar is not None else None),
            price=(quote.price if quote is not None else None),
            now=now,
        )

        bucket, reason = _bucket_for_row(row, mapping, fx.status, quote)
        if not market_session.calendar_verified:
            bucket, reason = (BUCKET_MISSING,
                              f"calendar-unverified:{market_session.market}")
        elif bucket == BUCKET_COVERED and ref_close is None:
            bucket, reason = BUCKET_MISSING, REASON_MISSING_REFERENCE
        if (quote is None and market_session.is_active
                and market_session.market != "US"):
            bucket, reason = (BUCKET_MISSING,
                              f"provider-unsupported:intraday:"
                              f"{market_session.market}")
        item["bucket"] = bucket
        item["bucket_reason"] = reason
        item["status"] = _status_text(bucket, reason)
        bucket_weight[bucket] += weight

        r_local = None
        if quote is not None and quote.price is not None and ref_close:
            r_local = price_return(ref_close, quote.price)
            item["local_change"] = round(r_local * 100, 4)
        if fx.fx_change is not None:
            item["fx_change"] = round(fx.fx_change * 100, 4)
        if item["local_change"] is not None and item["fx_change"] is not None:
            item["cny_change"] = combine_returns(
                item["local_change"] / 100.0, item["fx_change"] / 100.0) * 100
            item["change_pct"] = item["cny_change"]

        if (bucket == BUCKET_COVERED and r_local is not None
                and fx.fx_change is not None and item["cny_change"] is not None):
            item["nav_contribution"] = round(
                weight * (item["cny_change"] / 100.0) * 100, 4)
            local_contribution += weight * r_local * 100
            fx_contribution += weight * fx.fx_change * 100
            interaction_contribution += weight * r_local * fx.fx_change * 100
        if item.get("post_price") is None:
            item["status_code"] = "missing"
        elif item["quality_status"] in ("fresh", "stale", "last_known"):
            item["status_code"] = item["quality_status"]
        else:
            item["status_code"] = "missing"
        stat = market_stats.setdefault(
            market_session.market,
            {"quotes": [], "rows": 0, "missing": 0, "stale": 0})
        stat["rows"] += 1
        if quote is not None:
            stat["quotes"].append(quote)
        if item["quality_status"] in ("missing", "invalid"):
            stat["missing"] += 1
        elif item["quality_status"] == "stale":
            stat["stale"] += 1
        result["holdings"].append(item)

    bucket_weight[BUCKET_UNDISCLOSED] = max(0.0, 1.0 - disclosed)

    markets_payload: dict[str, dict] = {}
    fx_reference_by_market: dict[str, str] = {}
    for market, resolved in sorted(market_sessions.items()):
        stat = market_stats.get(
            market, {"quotes": (), "rows": 0, "missing": 0, "stale": 0})
        first, last = snapshot_time_range(stat["quotes"])
        span = (int((last - first).total_seconds())
                if first is not None and last is not None else None)
        if market == "US":
            market_reference = reference
        else:
            market_reference = reference_price_for(resolved)
        reference_instant = market_reference_instant(resolved)
        if reference_instant is not None:
            fx_reference_by_market[market] = reference_instant.isoformat()
        entry = resolved.to_dict()
        entry.update({
            "row_count": stat["rows"],
            "quote_count": len(stat["quotes"]),
            "quote_time_range": [first, last],
            "time_span_seconds": span,
            "stale_count": stat["stale"],
            "missing_count": stat["missing"],
            "provider_support": market_support(market),
            "intraday_support": market_support(market, kind=KIND_INTRADAY),
            "reference_date": (market_reference.price_date.isoformat()
                               if market_reference is not None else None),
            "reference_instant": (reference_instant.isoformat()
                                  if reference_instant is not None else None),
        })
        markets_payload[market] = entry
    result["markets"] = markets_payload
    result["fx_reference_by_market"] = fx_reference_by_market
    skew = fx_reference_skew_seconds(
        {key: datetime.fromisoformat(value)
         for key, value in fx_reference_by_market.items()})
    result["fx_reference_skew_seconds"] = skew
    if skew is not None and skew >= FX_REFERENCE_SKEW_WARNING_SECONDS:
        result["messages"].append(
            f"各市場參考收盤時間相差 {skew / 3600:.1f} 小時（FX 對齊以各市場自己的"
            "最近一次正式收盤為準），snapshot 不可視為同一時刻的報價")
    covered_weight = bucket_weight[BUCKET_COVERED]
    coverage_ratio = round(covered_weight, 4)
    weights = {bucket: round(value, 6) for bucket, value in bucket_weight.items()}

    coverage_of_known = None
    if disclosed > 0 and covered_weight > 0:
        coverage_of_known = round(covered_weight / disclosed, 6)

    result["weights"] = weights
    result["covered_weight"] = round(covered_weight, 6)
    result["stale_weight"] = weights[BUCKET_STALE]
    result["missing_weight"] = weights[BUCKET_MISSING]
    result["unsupported_weight"] = weights[BUCKET_UNSUPPORTED]
    result["undisclosed_weight"] = weights[BUCKET_UNDISCLOSED]
    result["coverage_ratio"] = coverage_ratio
    result["coverage_of_known"] = coverage_of_known
    result["uncovered_weight"] = round(max(0.0, 1.0 - covered_weight), 4)

    if covered_weight > 0:
        local_value = round(local_contribution, 6)
        fx_value = round(fx_contribution, 6)
        interaction_value = round(interaction_contribution, 6)
        known = round(local_value + fx_value + interaction_value, 6)
        average = round(known / covered_weight, 6)
        result["local_contribution"] = local_value
        result["fx_contribution"] = fx_value
        result["interaction_contribution"] = interaction_value
        result["known_nav_contribution"] = known
        result["covered_weighted_return"] = known
        result["covered_average_return"] = average
        result["estimate_return"] = average
    else:
        result["status"] = "error"
        result["uncovered_weight"] = 1.0
        result["messages"].append("❌ 所有股票均无法获取盘后数据，无法预估")

    _append_bucket_messages(result, view, weights, bucket_weight,
                            covered_weight, disclosed)
    if cross_market:
        unverified = sorted(key for key, resolved in market_sessions.items()
                            if not resolved.calendar_verified)
        preview = sorted(key for key, resolved in market_sessions.items()
                         if resolved.status == STATUS_PREVIEW)
        parts = [
            "市場時段（market-session）：每個市場以各自交易所時區與 session "
            "判定報價新舊，snapshot 不代表同一時刻的報價",
        ]
        if unverified:
            parts.append("未核實日曆：" + "、".join(unverified)
                         + "（只以日線收盤呈現，不視為即時）")
        if preview:
            parts.append("preview（provider 未宣告）：" + "、".join(preview))
        result["messages"].append("；".join(parts))
    _append_provider_messages(result, intraday, provider_status(quotes),
                              quotes, session, capability_payload,
                              served_by=quote_provider if switched else None)
    result["snapshot"]["market_time_ranges"] = {
        key: entry["quote_time_range"] for key, entry in markets_payload.items()}
    if unmapped:
        result["messages"].append(
            "未映射持倉（已排除，不計入覆蓋）：" + "、".join(unmapped)
        )
    if fx_fetch.error:
        result["messages"].append(
            f"匯率資料不完整（{fx_fetch.provider or 'fx'}）：{fx_fetch.error}")
    result["messages"].append(COVERED_AVERAGE_DISCLAIMER)
    if run_recorder is not None:
        # P9：一次 run 的事實（run_id/狀態/起訖/session/基準分布）併進同一筆
        # snapshot；寫入失敗不得讓監控結果失效，所以只把判決附在旁邊。
        result["run"] = build_run_meta(result, started_at=now)
        saved = run_recorder.save_run(result, started_at=now)
        result["run"]["saved"] = bool(saved.saved)
        result["run"]["snapshot_id"] = saved.snapshot_id
        if not saved.saved:
            result["run"]["save_reason"] = saved.reason
    return result


def _append_bucket_messages(result: dict, view: HoldingsView, weights: dict,
                            bucket_weight: dict, covered_weight: float,
                            disclosed: float) -> None:
    unsupported_samples = [
        f"{item['ticker']}：{item['bucket_reason']}"
        for item in result["holdings"]
        if item["bucket"] == BUCKET_UNSUPPORTED
    ]
    if bucket_weight[BUCKET_UNSUPPORTED]:
        shown = "、".join(unsupported_samples[:3])
        if len(unsupported_samples) > 3:
            shown += "…"
        result["messages"].append(
            f"未支援資產 {bucket_weight[BUCKET_UNSUPPORTED] * 100:.2f}%"
            + (f"（{shown}）" if shown else ""))
    if bucket_weight[BUCKET_STALE]:
        result["messages"].append(f"報價過舊 {bucket_weight[BUCKET_STALE] * 100:.2f}%")
    if bucket_weight[BUCKET_MISSING]:
        result["messages"].append(f"資料缺失 {bucket_weight[BUCKET_MISSING] * 100:.2f}%")
    if bucket_weight[BUCKET_UNDISCLOSED]:
        result["messages"].append(
            f"未揭露 {bucket_weight[BUCKET_UNDISCLOSED] * 100:.2f}%"
            f"（口徑：{view.holdings_scope}）")
    if covered_weight > 0:
        known = result.get("known_nav_contribution")
        if known is not None:
            result["messages"].append(
                f"覆蓋 {covered_weight * 100:.1f}% 基金總權重，對淨值貢獻約 {known:+.2f}%"
            )
            if covered_weight < disclosed - 1e-9:
                result["messages"].append(
                    f"⚠️ 僅 {covered_weight * 100:.1f}% 的持倉取得盤後數據；"
                    f"預估漲跌為已覆蓋部分平均，對淨值貢獻約 {known:+.2f}%"
                )


def _append_provider_messages(result: dict, intraday, payload: dict,
                              quotes: list[MarketQuote],
                              session: MarketSession,
                              capability_payload: dict,
                              served_by: str | None = None) -> None:
    first, last = snapshot_time_range(quotes)
    result["snapshot"] = {
        "time_range": [first, last],
        "fetched_at": result["snapshot"]["fetched_at"],
        "quote_count": len(quotes),
    }
    provider_payload = dict(payload)
    provider_payload["unavailable"] = intraday.unavailable
    provider_payload["unavailable_reason"] = intraday.unavailable_reason
    provider_payload["attempts"] = intraday.attempts
    provider_payload["capability"] = capability_payload
    # P7: ``provider_status()`` is the default feed's health record.  When this
    # round was served by another provider, the name must follow the data.
    if served_by:
        provider_payload["provider"] = served_by
    if intraday.error and not provider_payload.get("error"):
        provider_payload["error"] = intraday.error
        provider_payload["error_kind"] = intraday.error_kind
    result["provider"] = provider_payload
    result["overall_quality"] = _overall_quality(
        session, quotes, provider_payload["ok"] and not intraday.unavailable
    )
    if intraday.unavailable and intraday.unavailable_reason.startswith(
            "session-not-supported:"):
        result["messages"].append(
            f"此工作階段不提供盤中報價（{intraday.unavailable_reason}）"
        )
    elif intraday.unavailable_reason == "rate-limited":
        result["messages"].append("已達 provider 速率限制（rate-limited），本輪不抓取新報價")
    if provider_payload.get("error"):
        kind = provider_payload.get("error_kind") or "provider-error"
        result["messages"].append(
            f"provider 失敗（{PROVIDER_NAME}/{kind}）：{provider_payload['error']}"
        )
        if provider_payload.get("last_success_at"):
            result["messages"].append(
                f"上次成功更新：{provider_payload['last_success_at']}"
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


__all__ = [
    "BUCKETS",
    "CONTRIBUTION_VERSION",
    "COVERAGE_BASIS",
    "COVERED_AVERAGE_DISCLAIMER",
    "build_market_monitor",
]
