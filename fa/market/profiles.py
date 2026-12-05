# -*- coding: utf-8 -*-
"""Per-market definitions for Monitor-M6 (multi-market expansion).

Every market is described **independently** (recommendation §18): its exchange
timezone, its regular session windows (a lunch break is expressed as two
windows, never as one long window), its currency/FX code, the holiday calendar
that backs it, the provider markets that actually declare support, and an
explicit :attr:`MarketProfile.status`:

``live``
    Calendar table verified and at least the daily-bar capability declared.
``preview``
    Calendar verified, but the provider does not declare the market yet.  The
    session can be resolved (useful for "this market is open but we have no
    feed"), yet nothing may be shown as a live quote.
``blocked``
    No verified holiday table.  The session resolver answers ``UNKNOWN`` and the
    monitor must not pretend the market is open or closed.

The windows are exchange wall-clock times.  Nothing here looks at the machine
timezone.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
from types import MappingProxyType
from typing import Mapping

from fa.market.session import (
    OVERNIGHT_START,
    PRE_MARKET_START,
    us_early_closes,
)

PROFILE_VERSION = "M6"

STATUS_LIVE = "live"
STATUS_PREVIEW = "preview"
STATUS_BLOCKED = "blocked"


@dataclass(frozen=True)
class MarketProfile:
    """One market's independent session/timezone/provider definition."""

    market: str
    exchange_timezone: str
    calendar_market: str
    currency: str
    session_windows: tuple[tuple[time, time], ...]
    pre_market: tuple[time, time] | None = None
    post_market: tuple[time, time] | None = None
    #: 23/5 隔夜 session 的壁鐘區間（跨午夜：21:00 -> 04:00）。None = 該市場沒有隔夜交易。
    overnight: tuple[time, time] | None = None
    #: 隔夜 session 的生效日（含當日 21:00 ET 開的第一個 session）。
    overnight_from: date | None = None
    early_closes: Mapping[date, time] = field(default_factory=dict)
    status: str = STATUS_LIVE
    provider_markets: tuple[str, ...] = ()
    note: str = ""

    @property
    def has_lunch_break(self) -> bool:
        """True when the trading day is split into two regular windows."""
        return len(self.session_windows) > 1

    @property
    def has_overnight(self) -> bool:
        """True when the market trades an overnight session (23/5)."""
        return self.overnight is not None

    @property
    def regular_open(self) -> time:
        return self.session_windows[0][0]

    @property
    def regular_close(self) -> time:
        return self.session_windows[-1][1]

    @property
    def calendar_verified(self) -> bool:
        """``blocked`` profiles have no verified holiday table by definition."""
        return self.status != STATUS_BLOCKED


_EMPTY_CLOSES: Mapping[date, time] = MappingProxyType({})

MARKET_PROFILES: dict[str, MarketProfile] = {
    "US": MarketProfile(
        market="US",
        exchange_timezone="America/New_York",
        calendar_market="US",
        currency="USD",
        session_windows=((time(9, 30), time(16, 0)),),
        pre_market=(time(4, 0), time(9, 30)),
        post_market=(time(16, 0), time(20, 0)),
        overnight=(OVERNIGHT_START, PRE_MARKET_START),
        overnight_from=date(2026, 12, 6),
        early_closes=MappingProxyType(dict(us_early_closes)),
        status=STATUS_LIVE,
        provider_markets=("US",),
        note="M1 行為基準；早收日 13:00（us_early_closes）；2026-12-06 起 23/5 隔夜 21:00-04:00，20:00-21:00 維護空窗",
    ),
    "HK": MarketProfile(
        market="HK",
        exchange_timezone="Asia/Hong_Kong",
        calendar_market="HK",
        currency="HKD",
        session_windows=((time(9, 30), time(12, 0)), (time(13, 0), time(16, 0))),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_LIVE,
        provider_markets=("HK",),
        note="HKEX 午休 12:00–13:00；provider 只宣告日線，盤中列為 unavailable",
    ),
    "JP": MarketProfile(
        market="JP",
        exchange_timezone="Asia/Tokyo",
        calendar_market="JP",
        currency="JPY",
        session_windows=((time(9, 0), time(11, 30)), (time(12, 30), time(15, 30))),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_PREVIEW,
        provider_markets=("JP",),
        note="TSE 2024-11-05 起收盤 15:30；provider 未宣告 JP，只能顯示『未支援』",
    ),
    "LSE": MarketProfile(
        market="LSE",
        exchange_timezone="Europe/London",
        calendar_market="GB",
        currency="GBP",
        session_windows=((time(8, 0), time(16, 30)),),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_BLOCKED,
        provider_markets=("LSE",),
        note="沒有經核實的英國假期表（get_calendar 回 weekend-only fallback）",
    ),
    "SIX": MarketProfile(
        market="SIX",
        exchange_timezone="Europe/Zurich",
        calendar_market="CH",
        currency="CHF",
        session_windows=((time(9, 0), time(17, 20)),),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_BLOCKED,
        provider_markets=("SW",),
        note="沒有經核實的瑞士假期表（weekend-only fallback）",
    ),
    "XETRA": MarketProfile(
        market="XETRA",
        exchange_timezone="Europe/Berlin",
        calendar_market="DE",
        currency="EUR",
        session_windows=((time(9, 0), time(17, 30)),),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_BLOCKED,
        provider_markets=("DE",),
        note="沒有經核實的德國假期表；provider 亦未宣告 DE",
    ),
    "EPA": MarketProfile(
        market="EPA",
        exchange_timezone="Europe/Paris",
        calendar_market="FR",
        currency="EUR",
        session_windows=((time(9, 0), time(17, 30)),),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_BLOCKED,
        provider_markets=("PA",),
        note="沒有經核實的法國假期表；provider 亦未宣告 PA",
    ),
    "AMS": MarketProfile(
        market="AMS",
        exchange_timezone="Europe/Amsterdam",
        calendar_market="NL",
        currency="EUR",
        session_windows=((time(9, 0), time(17, 30)),),
        early_closes=_EMPTY_CLOSES,
        status=STATUS_BLOCKED,
        provider_markets=("AS",),
        note="沒有經核實的荷蘭假期表；provider 亦未宣告 AS",
    ),
}

#: Exchange/alias labels seen in holdings or provider capabilities.
_MARKET_ALIASES = {
    "US": "US", "NYSE": "US", "NASDAQ": "US", "AMEX": "US",
    "HK": "HK", "HKEX": "HK", "HKG": "HK", "HKSE": "HK",
    "JP": "JP", "TSE": "JP", "TYO": "JP", "JPX": "JP", "TOKYO": "JP",
    "LSE": "LSE", "LONDON": "LSE", "GB": "LSE", "UK": "LSE", "EU": "LSE",
    "EUROPE": "LSE",
    "SIX": "SIX", "SW": "SIX", "CH": "SIX", "ZURICH": "SIX",
    "XETRA": "XETRA", "DE": "XETRA", "ETR": "XETRA", "GERMANY": "XETRA",
    "EPA": "EPA", "PA": "EPA", "PARIS": "EPA", "FR": "EPA",
    "AMS": "AMS", "AS": "AMS", "AMSTERDAM": "AMS", "NL": "AMS",
}

#: Yahoo exchange suffix -> market code (used for daily-bar date conversion).
SUFFIX_MARKET = {
    ".SW": "SIX", ".L": "LSE", ".DE": "XETRA", ".PA": "EPA",
    ".AS": "AMS", ".T": "JP", ".HK": "HK", ".TO": "TSX", ".AX": "ASX",
}


def get_market_profile(market: str | None) -> MarketProfile | None:
    """Return the profile for ``market`` (alias tolerant), or ``None``."""
    text = str(market or "").strip().upper().replace(" ", "")
    if not text:
        return None
    key = _MARKET_ALIASES.get(text, text)
    return MARKET_PROFILES.get(key)


def list_market_profiles() -> tuple[MarketProfile, ...]:
    return tuple(MARKET_PROFILES[key] for key in sorted(MARKET_PROFILES))


def market_for_symbol(symbol: str) -> str:
    """Market implied by a provider symbol suffix (defaults to ``US``)."""
    text = str(symbol or "").strip().upper()
    for suffix, market in SUFFIX_MARKET.items():
        if text.endswith(suffix):
            return market
    return "US"


def market_timezone(market: str | None) -> str:
    """IANA timezone for ``market`` (``UTC`` when the market is unknown)."""
    profile = get_market_profile(market)
    return profile.exchange_timezone if profile is not None else "UTC"


__all__ = [
    "MARKET_PROFILES",
    "PROFILE_VERSION",
    "STATUS_BLOCKED",
    "STATUS_LIVE",
    "STATUS_PREVIEW",
    "SUFFIX_MARKET",
    "MarketProfile",
    "get_market_profile",
    "list_market_profiles",
    "market_for_symbol",
    "market_timezone",
]
