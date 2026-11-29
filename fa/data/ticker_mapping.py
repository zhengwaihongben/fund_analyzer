# -*- coding: utf-8 -*-
"""Canonical ticker mapping (Monitor-M2 M2-05).

String decisions only — no network, no provider call.  The decision order is:

1. ``qdii_market.SYMBOL_OVERRIDES`` (``source="override"``)
2. legacy :func:`fa.utils.tickers.to_yf_ticker` for HK/US codes (``"legacy"``)
3. a code that already carries an exchange suffix declared by the provider
   (``source="suffix"``)
4. unmapped with a fixed ``reason`` (``"unsupported-market"`` /
   ``"no-provider-mapping"`` / ``"empty"``)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from fa.data.providers import KIND_PRICE, capabilities
from fa.data.qdii_market import (
    FALLBACK_SUFFIXES,
    SYMBOL_OVERRIDES,
    normalise_currency,
)
from fa.utils.tickers import to_yf_ticker

SUFFIX_MARKET = {
    ".HK": "HK",
    ".SW": "SW",
    ".L": "LSE",
}

SOURCE_OVERRIDE = "override"
SOURCE_LEGACY = "legacy"
SOURCE_SUFFIX = "suffix"
SOURCE_UNMAPPED = "unmapped"

REASON_UNSUPPORTED_MARKET = "unsupported-market"
REASON_NO_PROVIDER_MAPPING = "no-provider-mapping"
REASON_EMPTY = "empty"


@dataclass(frozen=True)
class TickerMapping:
    """One raw holding code resolved against a provider's declared markets."""

    raw: str
    provider_symbol: str = ""
    market: str = ""
    currency: str = ""
    source: str = SOURCE_UNMAPPED
    mapped: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "raw": self.raw,
            "provider_symbol": self.provider_symbol,
            "market": self.market,
            "currency": self.currency,
            "source": self.source,
            "mapped": self.mapped,
            "reason": self.reason,
        }


def _declared_markets(provider: str) -> frozenset[str]:
    cap = capabilities(provider, KIND_PRICE)
    return cap.markets if cap is not None else frozenset()


def _unmapped(raw: str, reason: str) -> TickerMapping:
    return TickerMapping(raw=raw, source=SOURCE_UNMAPPED, reason=reason)


def resolve_ticker(raw: str, *, provider: str = "yahoo") -> TickerMapping:
    """Resolve one raw holding code into a provider symbol (never raises)."""
    text = str(raw or "").strip()
    if not text:
        return _unmapped(text, REASON_EMPTY)
    key = text.upper().replace(" ", "")
    markets = _declared_markets(provider)

    override = SYMBOL_OVERRIDES.get(key) or SYMBOL_OVERRIDES.get(text.upper())
    if override:
        market = ""
        for suffix, suffix_market in SUFFIX_MARKET.items():
            if override.upper().endswith(suffix):
                market = suffix_market
                break
        if market and markets and market not in markets:
            return _unmapped(text, REASON_UNSUPPORTED_MARKET)
        return TickerMapping(
            raw=text,
            provider_symbol=override,
            market=market,
            currency=normalise_currency(None, override) or "",
            source=SOURCE_OVERRIDE,
            mapped=True,
        )

    legacy = to_yf_ticker(text)
    if legacy:
        market = "HK" if legacy.upper().endswith(".HK") else "US"
        if markets and market not in markets:
            return _unmapped(text, REASON_UNSUPPORTED_MARKET)
        return TickerMapping(
            raw=text,
            provider_symbol=legacy,
            market=market,
            currency=normalise_currency(None, legacy) or "",
            source=SOURCE_LEGACY,
            mapped=True,
        )

    if " " in text.strip():
        head, _, tail = text.strip().rpartition(" ")
        spaced = head.strip().upper().replace(" ", "") + "." + tail.strip().upper()
        for suffix in FALLBACK_SUFFIXES:
            if spaced.endswith(suffix):
                key = spaced
                break

    for suffix in FALLBACK_SUFFIXES:
        if key.endswith(suffix):
            market = SUFFIX_MARKET.get(suffix, "")
            if not markets or market not in markets:
                return _unmapped(text, REASON_UNSUPPORTED_MARKET)
            return TickerMapping(
                raw=text,
                provider_symbol=key,
                market=market,
                currency=normalise_currency(None, key) or "",
                source=SOURCE_SUFFIX,
                mapped=True,
            )

    if key.isdigit() and len(key) > 5:
        return _unmapped(text, REASON_UNSUPPORTED_MARKET)
    return _unmapped(text, REASON_NO_PROVIDER_MAPPING)


def resolve_tickers(raws: Iterable[str], *, provider: str = "yahoo") -> tuple[TickerMapping, ...]:
    """Resolve every code, preserving input order and never dropping an entry."""
    return tuple(resolve_ticker(raw, provider=provider) for raw in raws)


__all__ = [
    "REASON_EMPTY",
    "REASON_NO_PROVIDER_MAPPING",
    "REASON_UNSUPPORTED_MARKET",
    "SOURCE_LEGACY",
    "SOURCE_OVERRIDE",
    "SOURCE_SUFFIX",
    "SOURCE_UNMAPPED",
    "TickerMapping",
    "resolve_ticker",
    "resolve_tickers",
]
