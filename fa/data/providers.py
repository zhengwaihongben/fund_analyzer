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

#: 23/5: sessions that must carry quotes when the venue trades them.  A provider
#: whose ``session_states`` omits one of these is *missing* it.  PAUSE is
#: deliberately absent: the venue is not trading then, so no source can serve it
#: and it must not be reported as a capability gap.
INTRADAY_QUOTE_SESSIONS: frozenset[str] = frozenset({
    "PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET", "OVERNIGHT",
})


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
        notes="yfinance 1m 含盤前盤後（prepost=True），僅近 5 個交易日；"
              "23/5 隔夜段（21:00–04:00 ET）未支援（由 INTRADAY_QUOTE_SESSIONS "
              "減 session_states 推導）",
    ),
)


def _alpaca_capability() -> ProviderCapability | None:
    """Alpaca 的隔夜 capability —— 只有設定好 APCA key 時才算數（P6）。

    opt-in 的判定刻意放在這裡：沒有 key 時 ``capabilities("alpaca", ...)`` 回
    ``None``，於是 ``session_is_supported()`` 自然說「沒有隔夜報價」，監控與
    GUI 沿用既有的誠實降級路徑，不需要任何額外開關。

    延遲 import 是為了兩件事：``providers.py`` 必須能在沒有 ``requests`` 的
    環境下 import（見 ``tests/test_providers.py`` 的
    ``test_registry_still_imports_without_third_party_modules``），以及避免
    ``alpaca_provider`` ↔ ``providers`` 的循環。
    """
    try:
        from fa.config.user_config import resolve_alpaca_credentials
    except Exception:  # noqa: BLE001 - 設定層壞掉不能讓 registry 失效
        return None
    try:
        key_id, secret, _source = resolve_alpaca_credentials()
    except Exception:  # noqa: BLE001 - 同上
        return None
    if not (key_id and secret):
        return None
    try:
        from fa.data.alpaca_provider import alpaca_capability
    except Exception:  # noqa: BLE001 - 例如 requests 缺失
        return None
    return alpaca_capability()


#: Opt-in providers: name -> capability factory.  The factory returns ``None``
#: while the provider is not configured, which is how "declared capability"
#: stays honest without leaking the switch into the call sites.
_OPT_IN_INTRADAY = {"alpaca": lambda: _alpaca_capability()}


def capabilities(provider: str, kind: str) -> ProviderCapability | None:
    """Return the declared capability or ``None`` (never raises)."""
    for item in PROVIDER_CAPABILITIES:
        if item.provider == provider and item.kind == kind:
            return item
    if kind == KIND_INTRADAY:
        factory = _OPT_IN_INTRADAY.get(provider)
        if factory is not None:
            return factory()
    return None


def available_intraday_providers() -> tuple[str, ...]:
    """Intraday providers that are usable *right now* (P7).

    Static declarations first (registry order), then opt-in providers whose
    factory reports a configured credential.  Callers must derive their
    choice from this list plus :func:`capabilities` — never from a hardcoded
    provider name, so adding a provider here is enough to make it selectable.
    """
    out: list[str] = [item.provider for item in PROVIDER_CAPABILITIES
                      if item.kind == KIND_INTRADAY]
    for name, factory in _OPT_IN_INTRADAY.items():
        if name in out:
            continue
        if factory() is not None:
            out.append(name)
    return tuple(out)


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


def market_support(market: str, *, provider: str = "yahoo",
                   kind: str = KIND_PRICE) -> dict:
    """Declared feed support for one market (§13.3), without guessing.

    ``supported`` only says the provider declares the market.  ``usable`` also
    requires a verified calendar, so a market whose profile is ``blocked`` is
    never presented as live even when the feed exists.
    """
    from fa.market.profiles import (STATUS_BLOCKED, get_market_profile)

    profile = get_market_profile(market)
    cap = capabilities(provider, kind)
    declared = bool(cap is not None and (
        not cap.markets or (profile is not None
                            and any(item in cap.markets
                                    for item in profile.provider_markets))))
    sessions = sorted(cap.session_states) if cap is not None else []
    extended = bool({"PRE_MARKET", "POST_MARKET"} & set(sessions))
    payload = {
        "market": profile.market if profile is not None else str(market or ""),
        "provider": provider,
        "kind": kind,
        "profile_status": profile.status if profile is not None else "unknown",
        "declared": cap is not None,
        "supported": declared,
        "usable": bool(declared and profile is not None
                       and profile.status != STATUS_BLOCKED),
        "sessions": sessions,
        "extended_hours": extended,
        "intraday": bool(cap.intraday) if cap is not None else False,
        "delay_minutes": cap.delay_minutes if cap is not None else None,
        "reason": "",
    }
    if profile is None:
        payload["reason"] = f"unknown-market:{market}"
    elif not declared:
        payload["reason"] = f"provider-does-not-declare-market:{profile.market}"
    elif profile.status == STATUS_BLOCKED:
        payload["reason"] = f"calendar-unverified:{profile.market}"
    return payload


def unsupported_sessions(provider: str, kind: str, *,
                         capability: ProviderCapability | None = None) -> frozenset[str]:
    """Sessions ``provider`` declares no quotes for — derived, never a constant.

    The gap is computed from that provider's own ``session_states``, so a
    provider which declares ``OVERNIGHT`` can never also be listed as missing it.
    Pass ``capability`` when the caller already holds it.
    """
    if kind != KIND_INTRADAY:
        return frozenset()
    cap = capability if capability is not None else capabilities(provider, kind)
    if cap is None:
        return frozenset()
    return frozenset(INTRADAY_QUOTE_SESSIONS - frozenset(cap.session_states))


__all__ = [
    "INTRADAY_QUOTE_SESSIONS",
    "KIND_FX", "KIND_INTRADAY", "KIND_PRICE", "KINDS",
    "PROVIDER_CAPABILITIES", "ProviderCapability", "UnsupportedProvider",
    "capabilities", "available_intraday_providers", "market_support",
    "price_asset_types", "providers_for",
    "require_capability", "source_priority", "unsupported_sessions",
]
