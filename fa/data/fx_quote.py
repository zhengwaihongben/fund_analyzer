# -*- coding: utf-8 -*-
"""FX quote layer for the market monitor (Monitor-M3 M3-03 / M3-04).

The monitor needs one thing from the FX world: *what did the CNY rate do between
the reference regular close and now?*  It must never confuse "no data" with
"no change" (ruling M3-04), so a missing or unusable rate is reported as an
explicit :class:`FxResolution` state with ``fx_change=None`` — never ``0.0``.

Three rules are fixed by the rulings and asserted by the tests:

1. a missing/unusable rate is **never** ``0.0``;
2. a stale rate is **never** upgraded to fresh — ``stale-fx`` keeps the row out
   of the covered bucket even though ``fx_change`` is still reported;
3. a currency outside :data:`FX_QUOTE_CONVENTIONS` is **never** treated as CNY.

Daily rows from ``fx_rates`` are a *reference* only (ruling M3-Q3): a latest
point that came from a daily close is always ``stale-fx``, and the inferred
``available_at`` of a daily row is never used as an intraday timestamp.

The repository provider opens the research database strictly read-only; this
module has no write path at all.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol, Sequence
from zoneinfo import ZoneInfo

from fa.data.fx_provider import (
    CHART_URL,
    FX_QUOTE_CONVENTIONS,
    HEADERS,
    FX_RATE_DIRECTION,
    validate_fx_direction,
)
from fa.data.providers import KIND_FX, ProviderCapability, require_capability
from fa.market.quotes import (
    FX_FRESHNESS_THRESHOLDS,
    QUALITY_STATUSES,
    fx_quality_status,
)
from fa.market.session import (
    EARLY_CLOSE_AT,
    EXCHANGE_TIMEZONE,
    REGULAR_CLOSE,
    us_early_closes,
)
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

PROVIDER_YAHOO = "yahoo"

#: Intraday FX interval (M3-Q4); the capability registry advertises the same.
FX_INTRADAY_INTERVAL = "5m"
FX_QUOTE_TYPES = ("fx_intraday", "fx_close")
FX_QUOTE_INTRADAY = "fx_intraday"
FX_QUOTE_CLOSE = "fx_close"

#: ``resolve_fx`` states (first match wins, ruling M3-04).
FX_STATUS_OK = "ok"
FX_STATUS_BASE_CURRENCY = "base_currency"
FX_STATUS_MISSING_CURRENCY = "missing-currency"
FX_STATUS_UNSUPPORTED_CURRENCY = "unsupported-currency"
FX_STATUS_MISSING_REFERENCE = "missing-reference-fx"
FX_STATUS_MISSING = "missing-fx"
FX_STATUS_STALE = "stale-fx"

FX_STATUSES = (
    FX_STATUS_OK,
    FX_STATUS_BASE_CURRENCY,
    FX_STATUS_MISSING_CURRENCY,
    FX_STATUS_UNSUPPORTED_CURRENCY,
    FX_STATUS_MISSING_REFERENCE,
    FX_STATUS_MISSING,
    FX_STATUS_STALE,
)

#: Statuses that mean "this row cannot be covered at all" (M3-07 rule 3).
FX_MISSING_STATUSES = frozenset({
    FX_STATUS_MISSING_CURRENCY,
    FX_STATUS_UNSUPPORTED_CURRENCY,
    FX_STATUS_MISSING_REFERENCE,
    FX_STATUS_MISSING,
})

BASE_CURRENCY = "CNY"

_YAHOO_TIMEOUT = 30.0
_EXCHANGE_TZ = ZoneInfo(EXCHANGE_TIMEZONE)


@dataclass(frozen=True)
class FxQuote:
    """One CNY-per-unit FX observation (all instants tz-aware UTC)."""

    currency: str
    symbol: str = ""
    rate: float = 1.0
    market_timestamp: datetime | None = None
    rate_date: date | None = None
    quote_type: str = FX_QUOTE_CLOSE
    provider: str = ""
    quality_status: str = "missing"
    quote_age_seconds: int | None = None
    direction: str = FX_RATE_DIRECTION

    def __post_init__(self) -> None:
        try:
            rate = float(self.rate)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"FxQuote.rate 必須是數字（{self.rate!r}）") from exc
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"FxQuote.rate 必須是有限正數（{self.rate!r}）")
        stamp = self.market_timestamp
        if not isinstance(stamp, datetime):
            raise ValueError("FxQuote.market_timestamp 必須是 datetime")
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("FxQuote.market_timestamp 需要帶時區的時間（UTC）")
        if self.direction != FX_RATE_DIRECTION:
            raise ValueError(
                f"FxQuote.direction 只接受 {FX_RATE_DIRECTION}（收到 {self.direction!r}）")
        if self.quote_type not in FX_QUOTE_TYPES:
            raise ValueError(
                f"FxQuote.quote_type 必須是 {FX_QUOTE_TYPES} 之一（收到 {self.quote_type!r}）")
        if self.quality_status not in QUALITY_STATUSES:
            raise ValueError(
                f"FxQuote.quality_status 必須是 {QUALITY_STATUSES} 之一"
                f"（收到 {self.quality_status!r}）")
        if self.quote_age_seconds is not None and int(self.quote_age_seconds) < 0:
            raise ValueError("FxQuote.quote_age_seconds 不可為負")

    @property
    def is_intraday(self) -> bool:
        return self.quote_type == FX_QUOTE_INTRADAY


@dataclass(frozen=True)
class FxQuoteRequest:
    """One FX fetch request: the CNY pairs plus both anchor instants."""

    currencies: tuple[str, ...]
    reference_time: datetime
    as_of: datetime


@dataclass(frozen=True)
class FxQuoteFetch:
    """Result of one FX fetch (``ok=False`` is data, not an exception)."""

    provider: str = ""
    series: dict[str, tuple[FxQuote, ...]] = field(default_factory=dict)
    ok: bool = False
    fetched_at: datetime | None = None
    attempts: int = 0
    missing: tuple[str, ...] = ()
    error: str = ""
    unavailable: bool = False
    error_kind: str = ""

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "series": {code: len(points) for code, points in self.series.items()},
            "ok": self.ok,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
            "attempts": self.attempts,
            "missing": list(self.missing),
            "error": self.error,
            "unavailable": self.unavailable,
            "error_kind": self.error_kind,
        }


class FxQuoteProvider(Protocol):
    """Minimal contract the monitor depends on (mirrors IntradayProvider)."""

    name: str
    capability: ProviderCapability

    def fetch(self, request: FxQuoteRequest) -> FxQuoteFetch: ...


@dataclass(frozen=True)
class FxResolution:
    """One currency's reference→latest rate move, or the reason it has none."""

    currency: str
    status: str
    fx_change: float | None = None
    reference_rate: float | None = None
    latest_rate: float | None = None
    reference_time: datetime | None = None
    latest_time: datetime | None = None
    quote_type: str | None = None
    note: str = ""

    @property
    def is_covered(self) -> bool:
        """True only for a fresh, usable rate (M3-07 rule 3/4)."""
        return self.status in (FX_STATUS_OK, FX_STATUS_BASE_CURRENCY)


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC）")
    return instant.astimezone(timezone.utc)


def regular_close_instant(day: date) -> datetime:
    """UTC instant of the US regular close on ``day`` (early close aware)."""
    if not isinstance(day, date):
        raise TypeError("regular_close_instant 需要 date")
    wall = us_early_closes.get(day, REGULAR_CLOSE)
    return datetime.combine(day, wall, tzinfo=_EXCHANGE_TZ).astimezone(timezone.utc)


def _resolution(currency: str, status: str, *, fx_change: float | None = None,
                reference: FxQuote | None = None, latest: FxQuote | None = None,
                note: str = "") -> FxResolution:
    return FxResolution(
        currency=currency,
        status=status,
        fx_change=fx_change,
        reference_rate=reference.rate if reference is not None else None,
        latest_rate=latest.rate if latest is not None else None,
        reference_time=reference.market_timestamp if reference is not None else None,
        latest_time=latest.market_timestamp if latest is not None else None,
        quote_type=latest.quote_type if latest is not None else None,
        note=note,
    )


def _sorted_points(quotes: Sequence[FxQuote]) -> list[FxQuote]:
    return sorted(
        (quote for quote in quotes if isinstance(quote, FxQuote)),
        key=lambda quote: quote.market_timestamp,
    )


def resolve_fx(
    currency: str | None,
    quotes: Sequence[FxQuote],
    *,
    reference_time: datetime,
    as_of: datetime,
    thresholds: dict[str, int] | None = None,
) -> FxResolution:
    """Decide one currency's reference→latest move (ruling M3-04).

    The reference point is the last observation at or before ``reference_time``;
    the latest point must be strictly newer than ``reference_time`` — without a
    newer observation there is no move to report and the row is not covered.
    """
    code = str(currency or "").strip().upper()
    reference_time = _require_aware(reference_time, "reference_time")
    as_of = _require_aware(as_of, "as_of")

    if not code:
        return _resolution(code, FX_STATUS_MISSING_CURRENCY,
                           note="持倉沒有幣別，無法拆解匯率貢獻")
    if code == BASE_CURRENCY:
        return _resolution(code, FX_STATUS_BASE_CURRENCY, fx_change=0.0,
                           note="人民幣計價，匯率貢獻固定為 0")
    if code not in FX_QUOTE_CONVENTIONS:
        return _resolution(code, FX_STATUS_UNSUPPORTED_CURRENCY,
                           note=f"{code} 不在已稽核的匯率對照表，不當成人民幣處理")

    points = _sorted_points(quotes)
    if not points:
        return _resolution(code, FX_STATUS_MISSING, note="完全沒有匯率點")

    references = [p for p in points if p.market_timestamp <= reference_time]
    if not references:
        return _resolution(code, FX_STATUS_MISSING_REFERENCE,
                           note="沒有參考時點之前的匯率點")
    reference = references[-1]

    latests = [p for p in points if p.market_timestamp > reference_time]
    if not latests:
        return _resolution(code, FX_STATUS_MISSING, reference=reference,
                           note="沒有比參考時點更新的匯率點")
    latest = latests[-1]

    rates = (reference.rate, latest.rate)
    if any(not math.isfinite(float(rate)) or float(rate) <= 0 for rate in rates):
        return _resolution(code, FX_STATUS_MISSING, reference=reference,
                           note=f"匯率值不可用 {rates}")

    limits = dict(FX_FRESHNESS_THRESHOLDS)
    if thresholds:
        limits.update(thresholds)
    inferred_quality = fx_quality_status(
        latest.market_timestamp, now=as_of, thresholds=limits)
    fx_change = float(latest.rate) / float(reference.rate) - 1.0

    if not latest.is_intraday:
        return _resolution(
            code, FX_STATUS_STALE, fx_change=fx_change,
            reference=reference, latest=latest,
            note="最新匯率點來自日線參考值（非盤中），依 M3-Q3 一律視為過舊")
    if inferred_quality != "fresh":
        return _resolution(
            code, FX_STATUS_STALE, fx_change=fx_change,
            reference=reference, latest=latest,
            note=f"最新匯率點 {latest.market_timestamp.isoformat()} 為 {inferred_quality}")
    return _resolution(code, FX_STATUS_OK, fx_change=fx_change,
                       reference=reference, latest=latest)


# --- provider status (M2-G style, observable failures) -----------------------

_LAST_ERROR = ""
_LAST_ERROR_KIND = ""
_LAST_SUCCESS_AT: datetime | None = None


def _record_success(instant: datetime) -> None:
    global _LAST_ERROR, _LAST_ERROR_KIND, _LAST_SUCCESS_AT
    _LAST_ERROR = ""
    _LAST_ERROR_KIND = ""
    _LAST_SUCCESS_AT = instant


def _record_error(message: str, kind: str) -> None:
    global _LAST_ERROR, _LAST_ERROR_KIND
    _LAST_ERROR = str(message)
    _LAST_ERROR_KIND = str(kind)


def fx_provider_status() -> dict:
    """Same shape as ``extended_hours_provider.provider_status``."""
    return {
        "provider": PROVIDER_YAHOO,
        "ok": _LAST_SUCCESS_AT is not None and not _LAST_ERROR,
        "error": _LAST_ERROR,
        "error_kind": _LAST_ERROR_KIND,
        "last_success_at": _LAST_SUCCESS_AT.isoformat() if _LAST_SUCCESS_AT else None,
        "quote_count": 0,
    }


def _fetch_chart(symbol: str, *, timeout: float = _YAHOO_TIMEOUT):
    """GET one Yahoo chart payload with the 5-minute FX interval."""
    import requests  # 延遲匯入：沒有網路環境時模組仍可載入

    params = {"interval": FX_INTRADAY_INTERVAL, "range": "5d"}
    try:
        response = requests.get(CHART_URL.format(symbol=symbol), headers=HEADERS,
                                params=params, timeout=timeout)
    except requests.Timeout:
        return None, "timeout"
    except requests.RequestException as exc:
        return None, f"network-error: {exc}"
    except Exception as exc:  # noqa: BLE001 - 網路層一律回報
        return None, f"network-error: {exc}"
    if response.status_code != 200:
        return None, f"http-{response.status_code}"
    try:
        return response.json(), None
    except ValueError:
        return None, "invalid-json"


def _parse_fx_points(payload, currency: str, *, as_of: datetime,
                     provider: str) -> tuple[FxQuote, ...]:
    results = ((payload or {}).get("chart") or {}).get("result") or []
    if not results:
        return ()
    result = results[0]
    stamps = result.get("timestamp") or []
    closes = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    points: list[FxQuote] = []
    seen: dict[datetime, FxQuote] = {}
    for index, stamp in enumerate(stamps):
        close = closes[index] if index < len(closes) else None
        try:
            value = float(close)
            moment = datetime.fromtimestamp(float(stamp), tz=timezone.utc)
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        if not math.isfinite(value) or value <= 0:
            continue
        status, _note = validate_fx_direction(currency, value)
        if status == "reciprocal":
            continue
        age = max(0, int((as_of - moment).total_seconds()))
        seen[moment] = FxQuote(
            currency=currency,
            symbol=FX_QUOTE_CONVENTIONS.get(currency, ""),
            rate=value,
            market_timestamp=moment,
            rate_date=moment.date(),
            quote_type=FX_QUOTE_INTRADAY,
            provider=provider,
            quality_status=fx_quality_status(moment, now=as_of),
            quote_age_seconds=age,
        )
    points = [seen[key] for key in sorted(seen)]
    return tuple(points)


class YahooFxQuoteProvider:
    """Yahoo 5-minute FX adapter behind :class:`FxQuoteProvider`."""

    name = PROVIDER_YAHOO

    def __init__(self, *, http=None, timeout: float = _YAHOO_TIMEOUT) -> None:
        self.capability = require_capability(PROVIDER_YAHOO, KIND_FX)
        self._http = http or _fetch_chart
        self._timeout = timeout

    def fetch(self, request: FxQuoteRequest) -> FxQuoteFetch:
        as_of = _require_aware(request.as_of, "as_of")
        _require_aware(request.reference_time, "reference_time")
        series: dict[str, tuple[FxQuote, ...]] = {}
        missing: list[str] = []
        errors: list[str] = []
        for raw in request.currencies:
            code = str(raw or "").strip().upper()
            if not code or code == BASE_CURRENCY:
                continue
            symbol = FX_QUOTE_CONVENTIONS.get(code)
            if symbol is None:
                missing.append(code)
                errors.append(f"{code}: unsupported-currency")
                continue
            payload, error = self._http(symbol, timeout=self._timeout)
            if error is not None:
                missing.append(code)
                errors.append(f"{code}: {error}")
                continue
            points = _parse_fx_points(payload, code, as_of=as_of, provider=self.name)
            if not points:
                missing.append(code)
                errors.append(f"{code}: no-bars")
                continue
            series[code] = points
        ok = bool(series)
        if ok:
            _record_success(as_of)
        elif errors:
            _record_error("; ".join(errors), "provider-error")
        return FxQuoteFetch(
            provider=self.name,
            series=series,
            ok=ok,
            fetched_at=as_of,
            attempts=1,
            missing=tuple(missing),
            error="; ".join(errors),
            unavailable=False,
            error_kind="" if ok else ("provider-error" if errors else ""),
        )


class RepositoryFxQuoteProvider:
    """``fx_rates`` adapter: daily closes, usable as a reference point only."""

    name = "repository"

    def __init__(self, db_path=None) -> None:
        self.capability = require_capability(PROVIDER_YAHOO, KIND_FX)
        self._db_path = db_path

    def _connect(self):
        from fa.data.database.connection import connect, default_db_path

        path = self._db_path if self._db_path is not None else default_db_path()
        # 唯讀鐵律（M3-12）：研究資料庫只以 read-only 連線開啟。
        return connect(path, read_only=True, allow_old_schema=True)

    def fetch(self, request: FxQuoteRequest) -> FxQuoteFetch:
        as_of = _require_aware(request.as_of, "as_of")
        reference_time = _require_aware(request.reference_time, "reference_time")
        series: dict[str, tuple[FxQuote, ...]] = {}
        missing: list[str] = []
        conn = None
        try:
            conn = self._connect()
            start = (reference_time - timedelta(days=10)).date().isoformat()
            stop = as_of.date().isoformat()
            for raw in request.currencies:
                code = str(raw or "").strip().upper()
                if not code or code == BASE_CURRENCY:
                    continue
                if code not in FX_QUOTE_CONVENTIONS:
                    missing.append(code)
                    continue
                rows = conn.execute(
                    "SELECT rate_date, rate, available_at FROM fx_rates"
                    " WHERE currency = ? AND rate_date BETWEEN ? AND ?"
                    " ORDER BY rate_date",
                    (code, start, stop),
                ).fetchall()
                points: list[FxQuote] = []
                for rate_date, rate, available_at in rows:
                    try:
                        value = float(rate)
                        day = date.fromisoformat(str(rate_date)[:10])
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(value) or value <= 0:
                        continue
                    # 日線只作參考點；available_at 可能是推估，不當成盤中時戳。
                    moment = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)
                    points.append(FxQuote(
                        currency=code,
                        symbol=FX_QUOTE_CONVENTIONS.get(code, ""),
                        rate=value,
                        market_timestamp=moment,
                        rate_date=day,
                        quote_type=FX_QUOTE_CLOSE,
                        provider=self.name,
                        quality_status="stale",
                        quote_age_seconds=None,
                    ))
                if points:
                    series[code] = tuple(points)
                else:
                    missing.append(code)
        except Exception as exc:  # noqa: BLE001 - 顯示層要知道失敗
            log.warning("讀取 fx_rates 失敗: %s", exc)
            return FxQuoteFetch(provider=self.name, ok=False, fetched_at=as_of,
                                attempts=1, missing=tuple(missing),
                                error=str(exc), unavailable=True,
                                error_kind="db-error")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001 - 關閉失敗不影響結果
                    log.debug("關閉唯讀 fx 連線失敗")
        return FxQuoteFetch(provider=self.name, series=series, ok=bool(series),
                            fetched_at=as_of, attempts=1, missing=tuple(missing))


_PROVIDERS: dict[str, FxQuoteProvider] = {}


def get_fx_quote_provider(name: str = PROVIDER_YAHOO) -> FxQuoteProvider:
    """Return the shared FX provider (keeps the rate-limiter-free cache)."""
    key = str(name or PROVIDER_YAHOO)
    if key not in _PROVIDERS:
        if key == PROVIDER_YAHOO:
            _PROVIDERS[key] = YahooFxQuoteProvider()
        elif key in ("repository", "db"):
            _PROVIDERS[key] = RepositoryFxQuoteProvider()
        else:
            raise ValueError(f"M3 只支援 yahoo/repository FX provider（收到 {key}）")
    return _PROVIDERS[key]


def reset_fx_provider_state() -> None:
    """Drop cached providers *and* the observable failure state (tests)."""
    global _LAST_ERROR, _LAST_ERROR_KIND, _LAST_SUCCESS_AT
    _PROVIDERS.clear()
    _LAST_ERROR = ""
    _LAST_ERROR_KIND = ""
    _LAST_SUCCESS_AT = None


__all__ = [
    "BASE_CURRENCY",
    "FX_INTRADAY_INTERVAL",
    "FX_MISSING_STATUSES",
    "FX_QUOTE_CLOSE",
    "FX_QUOTE_INTRADAY",
    "FX_QUOTE_TYPES",
    "FX_RATE_DIRECTION",
    "FX_STATUSES",
    "FX_STATUS_BASE_CURRENCY",
    "FX_STATUS_MISSING",
    "FX_STATUS_MISSING_CURRENCY",
    "FX_STATUS_MISSING_REFERENCE",
    "FX_STATUS_OK",
    "FX_STATUS_STALE",
    "FX_STATUS_UNSUPPORTED_CURRENCY",
    "FxQuote",
    "FxQuoteFetch",
    "FxQuoteProvider",
    "FxQuoteRequest",
    "FxResolution",
    "PROVIDER_YAHOO",
    "RepositoryFxQuoteProvider",
    "YahooFxQuoteProvider",
    "fx_provider_status",
    "get_fx_quote_provider",
    "regular_close_instant",
    "reset_fx_provider_state",
    "resolve_fx",
]
