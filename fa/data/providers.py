# -*- coding: utf-8 -*-
"""Provider capability registry (QDII-D2 D2-04).

The registry answers one question before any network call: *can this provider
deliver this kind of data, for these markets, with this quality?*  It imports
the standard library only, performs no I/O and never guesses: a capability is
declared here only when the code behind it actually implements the behaviour.

D-B ruling: only yahoo is declared in this batch.  ``source_priority`` still
returns a sequence so a second provider can be added without changing callers.
"""
from __future__ import annotations

from dataclasses import dataclass, field

KIND_PRICE = "price"
KIND_FX = "fx"
KIND_INTRADAY = "intraday"
KINDS = (KIND_PRICE, KIND_FX, KIND_INTRADAY)


class UnsupportedProvider(RuntimeError):
    """Raised when a caller asks for a capability no provider declares."""


@dataclass(frozen=True)
class ProviderCapability:
    """What one provider can deliver for one kind of data."""

    provider: str
    kind: str
    markets: frozenset[str] = field(default_factory=frozenset)
    asset_types: frozenset[str] = field(default_factory=frozenset)
    daily_bars: bool = False
    adjusted_close: bool = False
    dividends: bool = False
    splits: bool = False
    intraday: bool = False
    fx_pairs: bool = False
    tz_metadata: bool = False
    delay_minutes: int = 0
    auth_required: bool = False
    notes: str = ""
    # --- Monitor-M2 (M2-03): session/granularity/rate-limit declaration -----
    session_states: frozenset[str] = field(default_factory=frozenset)
    min_interval: str = "1d"
    history_days: int = 0
    has_timestamp: bool = True
    has_bid_ask: bool = False
    rate_limit_per_minute: int = 0


PROVIDER_CAPABILITIES: tuple[ProviderCapability, ...] = (
    ProviderCapability(
        provider="yahoo",
        kind=KIND_PRICE,
        markets=frozenset({"US", "HK", "SW", "LSE"}),
        asset_types=frozenset({"equity", "etf", "equity_etf", "bond_etf"}),
        daily_bars=True,
        adjusted_close=True,
        dividends=True,
        splits=True,
        intraday=False,
        fx_pairs=False,
        tz_metadata=True,
        delay_minutes=15,
        auth_required=False,
        notes="延遲報價；日線含調整收盤；無盤中分鐘線與外匯",
        min_interval="1d",
        history_days=3650,
        has_bid_ask=False,
        rate_limit_per_minute=60,
    ),
    ProviderCapability(
        provider="yahoo",
        kind=KIND_FX,
        markets=frozenset({"FX"}),
        asset_types=frozenset(),
        daily_bars=True,
        adjusted_close=False,
        dividends=False,
        splits=False,
        intraday=True,
        fx_pairs=True,
        tz_metadata=False,
        delay_minutes=15,
        auth_required=False,
        notes="匯率以 CNY per unit 儲存（D2-08）；5 分鐘盤中序列（M3-Q4），"
              "日線僅作參考點",
        min_interval="5m",
        history_days=30,
        has_timestamp=True,
        has_bid_ask=False,
        rate_limit_per_minute=60,
    ),
    ProviderCapability(
        provider="yahoo",
        kind=KIND_INTRADAY,
        markets=frozenset({"US"}),
        asset_types=frozenset({"equity", "equity_etf"}),
        intraday=True,
        tz_metadata=True,
        delay_minutes=15,
        auth_required=False,
        session_states=frozenset({
            "PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET",
        }),
        min_interval="1m",
        history_days=5,
        has_timestamp=True,
        has_bid_ask=False,
        rate_limit_per_minute=60,
        notes="yfinance 1m 含盤前盤後（prepost=True），僅近 5 個交易日",
    ),
)


def capabilities(provider: str, kind: str) -> ProviderCapability | None:
    """Return the declared capability or ``None`` (never raises)."""
    for item in PROVIDER_CAPABILITIES:
        if item.provider == provider and item.kind == kind:
            return item
    return None


def require_capability(provider: str, kind: str) -> ProviderCapability:
    """Return the capability or raise :class:`UnsupportedProvider`."""
    found = capabilities(provider, kind)
    if found is not None:
        return found
    known = sorted({item.provider for item in PROVIDER_CAPABILITIES
                    if item.kind == kind})
    raise UnsupportedProvider(
        f"{provider} 沒有宣告 {kind} 能力；可用 provider：{', '.join(known) or '（無）'}")


def providers_for(kind: str, *, market: str | None = None,
                  asset_type: str | None = None) -> tuple[str, ...]:
    """Providers that declare ``kind`` (optionally for a market/asset type)."""
    out: list[str] = []
    for item in PROVIDER_CAPABILITIES:
        if item.kind != kind:
            continue
        if market is not None and item.markets and market not in item.markets:
            continue
        if asset_type is not None and item.asset_types and asset_type not in item.asset_types:
            continue
        if item.provider not in out:
            out.append(item.provider)
    return tuple(out)


def price_asset_types() -> frozenset[str]:
    """Asset-type values at least one price provider declares (D5-10).

    Derived from :data:`PROVIDER_CAPABILITIES` so the registry stays the single
    source; a type without a price provider is never "priced $x".
    """
    served: set[str] = set()
    for item in PROVIDER_CAPABILITIES:
        if item.kind == KIND_PRICE:
            served.update(item.asset_types)
    return frozenset(served)


def source_priority(kind: str, *, market: str | None = None) -> tuple[str, ...]:
    """Provider preference order for ``kind`` (D-B: only yahoo today)."""
    return providers_for(kind, market=market)


__all__ = [
    "KIND_FX", "KIND_INTRADAY", "KIND_PRICE", "KINDS",
    "PROVIDER_CAPABILITIES", "ProviderCapability", "UnsupportedProvider",
    "capabilities", "price_asset_types", "providers_for", "require_capability",
    "source_priority",
]
