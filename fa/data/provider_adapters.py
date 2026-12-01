# -*- coding: utf-8 -*-
"""Yahoo adapters for the unified provider contract (H5-02).

The existing downloaders already return rich legacy objects; the adapters wrap
them without changing their signatures.  The legacy object is kept verbatim in
``raw["legacy_fetch"]`` so the pipeline can keep its own (hard-won) behaviour
while the chain reasons about one canonical response.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable, Sequence

from fa.data import fx_pipeline, fx_provider, price_pipeline, price_provider, providers
from fa.data.fx_provider import FxFetch
from fa.data.price_provider import PriceFetch
from fa.data.provider_protocol import (
    ProviderExpectation,
    ProviderRequest,
    ProviderResponse,
    ProviderSpec,
    as_utc,
    classify_error,
)
from fa.data.provider_chain import ProviderChain

#: Capability of the only real source wired today.
YAHOO_PRICE_SPEC = ProviderSpec(
    name="yahoo", kind="price", price_basis="close+adj_close", currency=None,
    timezone="EXCHANGE", adjustment="adjusted", trading_calendar="EXCHANGE",
    precision=4, field_semantics="daily-ohlc-close",
)
#: Yahoo's FX series is a daily CNY-per-unit rate.
YAHOO_FX_SPEC = ProviderSpec(
    name="yahoo", kind="fx", price_basis="rate", currency=None, timezone="UTC",
    adjustment="rate", trading_calendar="FX", precision=6,
    field_semantics="cny-per-unit",
)

PriceFetcher = Callable[[str, date, date], PriceFetch]
FxFetcher = Callable[[str, date, date], FxFetch]


def _pipeline_price_fetcher(ticker: str, start: date, end: date) -> PriceFetch:
    """Fetch through the pipeline hook so the configured source stays the source.

    ``price_pipeline`` imports the downloader into its own namespace, and that
    namespace is what the rest of the system (and its tests) replaces when a
    different source is configured.  Resolving it here keeps that single hook
    authoritative instead of bypassing it.
    """
    fetcher = getattr(price_pipeline, "fetch_price_bars", None) or getattr(
        price_provider, "fetch_price_bars", None)
    return fetcher(ticker, start, end)


def _pipeline_fx_fetcher(currency: str, start: date, end: date) -> FxFetch:
    fetcher = getattr(fx_pipeline, "fetch_fx_bars", None) or getattr(
        fx_provider, "fetch_fx_bars", None)
    return fetcher(currency, start, end)


def _delay_minutes(kind: str) -> int:
    capability = providers.capabilities("yahoo", kind)
    value = getattr(capability, "delay_minutes", 0) if capability else 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _infer_available_at(stamp: datetime | None, kind: str) -> datetime | None:
    if stamp is None:
        return None
    return as_utc(stamp) + timedelta(minutes=_delay_minutes(kind))


def _latest(values: Sequence[datetime | None]) -> datetime | None:
    aware = [as_utc(value) for value in values if isinstance(value, datetime)]
    return max(aware) if aware else None


class YahooPriceProvider:
    """Price provider backed by :func:`fa.data.price_provider.fetch_price_bars`."""

    name = "yahoo"
    kind = "price"
    spec = YAHOO_PRICE_SPEC

    def __init__(self, fetcher: PriceFetcher | None = None) -> None:
        self._fetcher = fetcher

    def fetch(self, request: ProviderRequest) -> ProviderResponse:
        fetcher = self._fetcher or _pipeline_price_fetcher
        legacy = fetcher(str(request.subject), request.start, request.end)
        if not isinstance(legacy, PriceFetch):
            raise TypeError(
                f"price fetcher 回傳 {type(legacy).__name__}，不是 PriceFetch")
        bars = tuple(
            {
                "session": bar.trading_date,
                "close": bar.close,
                "adj_close": bar.adj_close,
                "market_timestamp": bar.market_timestamp,
                "market": bar.market,
                "currency": bar.currency,
            }
            for bar in legacy.bars
        )
        stamp = _latest([bar.get("market_timestamp") for bar in bars])
        if legacy.error:
            status = "failed"
        elif bars:
            status = "ok"
        else:
            status = "empty"
        currency = legacy.currency or next(
            (str(bar.get("currency") or "") for bar in bars if bar.get("currency")), "")
        # Only promise adj_close when every bar actually carries it (spec H5-02).
        basis = (self.spec.price_basis
                 if bars and all(bar.get("adj_close") is not None for bar in bars)
                 else "close")
        return ProviderResponse(
            provider=self.name,
            kind=self.kind,
            status=status,
            subject=str(request.subject),
            bars=bars,
            market_timestamp=stamp,
            available_at=_infer_available_at(stamp, self.kind),
            retrieved_at=as_utc(request.retrieved_at),
            frequency="1d",
            basis=basis,
            currency=currency,
            error=str(legacy.error or ""),
            error_kind=classify_error(str(legacy.error or "")) if legacy.error else "",
            warnings=tuple(str(item) for item in (legacy.warnings or ())),
            raw={"legacy_fetch": legacy},
        )


class YahooFxProvider:
    """FX provider backed by :func:`fa.data.fx_provider.fetch_fx_bars`."""

    name = "yahoo"
    kind = "fx"
    spec = YAHOO_FX_SPEC

    def __init__(self, fetcher: FxFetcher | None = None) -> None:
        self._fetcher = fetcher

    def fetch(self, request: ProviderRequest) -> ProviderResponse:
        fetcher = self._fetcher or _pipeline_fx_fetcher
        legacy = fetcher(str(request.subject), request.start, request.end)
        if not isinstance(legacy, FxFetch):
            raise TypeError(
                f"fx fetcher 回傳 {type(legacy).__name__}，不是 FxFetch")
        bars = tuple(
            {
                "session": bar.rate_date,
                "rate": bar.rate,
                "market_timestamp": bar.market_timestamp,
                "currency": "",
            }
            for bar in legacy.bars
        )
        stamp = _latest([bar.get("market_timestamp") for bar in bars])
        if legacy.error:
            status = "failed"
        elif bars:
            status = "ok"
        else:
            status = "empty"
        return ProviderResponse(
            provider=self.name,
            kind=self.kind,
            status=status,
            subject=str(request.subject),
            bars=bars,
            market_timestamp=stamp,
            available_at=_infer_available_at(stamp, self.kind),
            retrieved_at=as_utc(request.retrieved_at),
            frequency="1d",
            basis=self.spec.price_basis,
            currency="",
            error=str(legacy.error or ""),
            error_kind=classify_error(str(legacy.error or "")) if legacy.error else "",
            warnings=tuple(str(item) for item in (legacy.warnings or ())),
            raw={"legacy_fetch": legacy},
        )


def provider_expectation(kind: str) -> ProviderExpectation:
    """The contract the default chain requires of a ``kind`` provider."""
    spec = YAHOO_PRICE_SPEC if kind == "price" else YAHOO_FX_SPEC
    return ProviderExpectation(
        kind=spec.kind,
        price_basis=spec.price_basis,
        currency=spec.currency,
        timezone=spec.timezone,
        adjustment=spec.adjustment,
        trading_calendar=spec.trading_calendar,
        minimum_precision=spec.precision,
        field_semantics=spec.field_semantics,
    )


def default_price_chain(*, fetcher: PriceFetcher | None = None) -> ProviderChain:
    """The production price chain: Yahoo only (H5-A2)."""
    return ProviderChain([YahooPriceProvider(fetcher)],
                         expectation=provider_expectation("price"))


def default_fx_chain(*, fetcher: FxFetcher | None = None) -> ProviderChain:
    """The production FX chain: Yahoo only (H5-A2)."""
    return ProviderChain([YahooFxProvider(fetcher)],
                         expectation=provider_expectation("fx"))


__all__ = [
    "FxFetcher",
    "PriceFetcher",
    "YAHOO_FX_SPEC",
    "YAHOO_PRICE_SPEC",
    "YahooFxProvider",
    "YahooPriceProvider",
    "default_fx_chain",
    "default_price_chain",
    "provider_expectation",
]
