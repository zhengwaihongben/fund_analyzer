# -*- coding: utf-8 -*-
"""Phase H1: per-market data freshness policy and assessment.

This module is the single entry point that answers three separate questions
(recommendation §3.2):

* may this data be used?  -> :attr:`FreshnessState.is_usable`
* must it be refreshed?   -> ``policy.refresh_on_stale`` plus a DELAYED/STALE state
* must it be disclosed?   -> any state other than FRESH

It is deliberately **pure**: no database, no network, no file writes.  The
state vocabulary is new and isolated from the quote-quality vocabulary in
`fa/market/quotes.py` (that one describes a quote's own quality; freshness
describes whether a data type finished the update it should have had).

Two rules that the rest of the project must not violate:

* ``expected_available_at`` answers "earliest moment the data should exist" and
  **does not include grace**.  Grace only widens the DELAYED window inside
  :func:`assess`.
* A weekend or holiday is ``NOT_EXPECTED``, never ``STALE`` and never
  ``MISSING``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from fa.data.providers import KIND_PRICE, PROVIDER_CAPABILITIES
from fa.market.profiles import get_market_profile
from fa.market.session import (
    MARKET_US,
    SessionState,
    resolve_session,
    trade_date_for,
)
from fa.utils.calendars import HolidayCalendar, calendar_for, calendar_is_fallback

POLICY_VERSION = "1.0"

#: Fallback provider delay when the provider does not declare the market.
#: Kept aligned with ``fa.market.multi_market._FALLBACK_DELAY_MINUTES``.
DEFAULT_PROVIDER_DELAY_MINUTES = 15

DATA_TYPES = ("daily_price", "fx_rate", "official_nav", "holdings", "market_calendar")
MARKETS = ("US", "HK", "JP", "LSE", "SIX", "XETRA", "EPA", "AMS")
EXPECTED_UPDATE_RULES = ("next_trading_day", "every_session", "event_driven", "low_frequency")
STRICTNESSES = ("strict", "normal", "lenient")


class FreshnessState(str, Enum):
    """Seven freshness states (lower-case values; see ruling H-A)."""

    FRESH = "fresh"
    DELAYED = "delayed"
    STALE = "stale"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"
    BLOCKED = "blocked"
    NOT_EXPECTED = "not_expected"

    @property
    def is_usable(self) -> bool:
        """True when the data may be used as-is (FRESH/DELAYED/NOT_EXPECTED)."""
        return self in USABLE_STATES


FRESHNESS_STATES = tuple(state.value for state in FreshnessState)
USABLE_STATES = frozenset({
    FreshnessState.FRESH,
    FreshnessState.DELAYED,
    FreshnessState.NOT_EXPECTED,
})

REASON_CODES = (
    "fresh:up-to-date",
    "delayed:within-grace",
    "stale:missed-update",
    "missing:no-data",
    "provider-unavailable",
    "not_expected:no-session",
    "unknown-market:",
    "calendar-unverified:",
)


@dataclass(frozen=True)
class FreshnessPolicy:
    """Nine-field policy row (one per data type and market)."""

    data_type: str
    market: str
    expected_update_rule: str
    grace_period_minutes: int
    max_staleness_trading_days: int
    refresh_on_stale: bool
    fallback_allowed: bool
    strictness: str
    policy_version: str = POLICY_VERSION

    def __post_init__(self) -> None:
        if self.data_type not in DATA_TYPES:
            raise ValueError(f"未知 data_type：{self.data_type!r}；可用：{DATA_TYPES}")
        if self.expected_update_rule not in EXPECTED_UPDATE_RULES:
            raise ValueError(
                f"未知 expected_update_rule：{self.expected_update_rule!r}；"
                f"可用：{EXPECTED_UPDATE_RULES}")
        if self.strictness not in STRICTNESSES:
            raise ValueError(
                f"未知 strictness：{self.strictness!r}；可用：{STRICTNESSES}")
        if self.grace_period_minutes < 0:
            raise ValueError("grace_period_minutes 不得為負")
        if self.max_staleness_trading_days < 0:
            raise ValueError("max_staleness_trading_days 不得為負")

    def to_dict(self) -> dict[str, object]:
        return {
            "data_type": self.data_type,
            "market": self.market,
            "expected_update_rule": self.expected_update_rule,
            "grace_period_minutes": self.grace_period_minutes,
            "max_staleness_trading_days": self.max_staleness_trading_days,
            "refresh_on_stale": self.refresh_on_stale,
            "fallback_allowed": self.fallback_allowed,
            "strictness": self.strictness,
            "policy_version": self.policy_version,
        }


#: Per-data-type template; the market axis only changes the fallback wording.
_TEMPLATES: dict[str, dict[str, Any]] = {
    "daily_price": dict(
        expected_update_rule="every_session", grace_period_minutes=90,
        max_staleness_trading_days=1, refresh_on_stale=True,
        fallback_allowed=True, strictness="normal"),
    "fx_rate": dict(
        expected_update_rule="every_session", grace_period_minutes=15,
        max_staleness_trading_days=1, refresh_on_stale=True,
        fallback_allowed=True, strictness="normal"),
    "official_nav": dict(
        expected_update_rule="next_trading_day", grace_period_minutes=240,
        max_staleness_trading_days=3, refresh_on_stale=True,
        fallback_allowed=True, strictness="strict"),
    "holdings": dict(
        expected_update_rule="low_frequency", grace_period_minutes=1440,
        max_staleness_trading_days=30, refresh_on_stale=False,
        fallback_allowed=False, strictness="strict"),
    "market_calendar": dict(
        expected_update_rule="event_driven", grace_period_minutes=1440,
        max_staleness_trading_days=365, refresh_on_stale=False,
        fallback_allowed=False, strictness="lenient"),
}


def _build_policies() -> dict[tuple[str, str], FreshnessPolicy]:
    table: dict[tuple[str, str], FreshnessPolicy] = {}
    for data_type in DATA_TYPES:
        for market in MARKETS:
            table[(data_type, market)] = FreshnessPolicy(
                data_type=data_type, market=market, **_TEMPLATES[data_type])
    return table


#: 40 explicit rows (5 data types x 8 markets); ruling H-C forbids hiding gaps
#: behind the fallback, so every combination is registered up front.
POLICIES: dict[tuple[str, str], FreshnessPolicy] = _build_policies()

#: Data-type defaults used only for markets that are not registered.
_DEFAULT_POLICIES: dict[str, FreshnessPolicy] = {
    data_type: FreshnessPolicy(data_type=data_type, market="*", **_TEMPLATES[data_type])
    for data_type in DATA_TYPES
}


def _policy_key(market: str) -> str:
    profile = get_market_profile(market)
    if profile is not None:
        return profile.market
    return str(market or "").strip().upper()


def policy_for(data_type: str, market: str) -> FreshnessPolicy:
    """Policy row for ``(data_type, market)``; unknown market -> ``"*"`` row."""
    if data_type not in DATA_TYPES:
        raise ValueError(f"未知 data_type：{data_type!r}；可用：{DATA_TYPES}")
    return POLICIES.get((data_type, _policy_key(market)), _DEFAULT_POLICIES[data_type])


def provider_delay_minutes(market: str, provider: str = "yahoo") -> int:
    """Provider's declared delay for ``market`` (price kind), else the default."""
    code = _policy_key(market)
    for capability in PROVIDER_CAPABILITIES:
        if (capability.provider == provider and capability.kind == KIND_PRICE
                and code in capability.markets):
            return int(capability.delay_minutes)
    return DEFAULT_PROVIDER_DELAY_MINUTES


def _market_tz(profile) -> ZoneInfo:
    return ZoneInfo(profile.exchange_timezone)


#: Venue zone names that resolve to the US session model (23/5 aware).
_US_SESSION_ZONES = frozenset({"America/New_York", "US/Eastern"})


def _is_us_venue(profile) -> bool:
    """``profile`` 的固定交易所時區是否走美股 session 模型。

    刻意只認 profile 的固定時區（``fa/market/profiles.py`` 給的是
    ``America/New_York``）：本模組只回答「這是不是美股 venue」，從不接觸 vendor
    回報的時區字串。``EST``/``EDT``/``America/Detroit`` 之類的別名映射到美股，
    由 P1 的 :data:`fa.data.price_provider._US_SESSION_ALIASES` 負責；此處不複製
    第二份表，也不 import 它（該模組會拉進 ``requests``，而本模組契約要求
    pure、無網路依賴）。交叉說明見 docs/development/23_5_gate.md「時區別名」。
    """
    return str(getattr(profile, "exchange_timezone", "")).strip() in _US_SESSION_ZONES


def live_session_state(market: str, *, now: datetime) -> SessionState | None:
    """US session state at ``now``; ``None`` for venues without a session model.

    23/5 的權威實作在 :mod:`fa.market.session`（含 OVERNIGHT/PAUSE 與
    2026-12-06 21:00 ET 的 per-instant 閘門）。這裡只轉呼叫，不複製規則。
    """
    profile = get_market_profile(market)
    if profile is None or not _is_us_venue(profile):
        return None
    try:
        return resolve_session(now, market=MARKET_US).session_state
    except Exception:  # noqa: BLE001 - session 模型缺失不該讓新鮮度整體失敗
        return None


def bar_trade_date(moment: datetime, market: str) -> date:
    """Trade date a venue daily bar stamped ``moment`` belongs to.

    US 走 23/5 的 :func:`fa.market.session.trade_date_for`（閘門前＝ET 曆日，
    逐位元不變；21:00 ET 之後歸下一交易日）。其他市場沒有隔夜段，維持
    交易所當地曆日。
    """
    profile = get_market_profile(market)
    if profile is None:
        return moment.astimezone(timezone.utc).date()
    if _is_us_venue(profile):
        return trade_date_for(moment)
    return moment.astimezone(_market_tz(profile)).date()


def expected_available_at(
    market: str,
    trading_date: date,
    data_type: str,
    *,
    provider: str = "yahoo",
    policy: FreshnessPolicy | None = None,
    calendar: HolidayCalendar | None = None,
    now: datetime | None = None,
) -> datetime | None:
    """Earliest UTC instant at which ``data_type`` should be available.

    ``expected = close_utc + provider_delay_minutes``; **grace is not added**
    (ruling H-B).  Non-trading days and unknown markets return ``None``.

    ``now`` 是可選的 23/5 閘門（``None`` 時行為與過去完全相同）：當 ``now``
    落在 OVERNIGHT(21:00-04:00) 或 PAUSE(20:00-21:00)、且 ``trading_date``
    正是「正在跑的那個交易日」時，回 ``None``——那場 session 還沒經過 16:00 ET
    Closing Cross，它的收盤價此刻不可能已公布，不能把「今天 16:00 那場」當成
    最新已公布會話（決策 A：未定稿不可用）。
    """
    if policy is None:
        policy_for(data_type, market)  # validates the data type
    profile = get_market_profile(market)
    if profile is None:
        return None
    cal = calendar if calendar is not None else calendar_for(market=market)
    if not cal.is_trading_day(trading_date):
        return None
    if now is not None and _is_us_venue(profile):
        live = live_session_state(profile.market, now=now)
        if (live in (SessionState.OVERNIGHT, SessionState.PAUSE)
                and trade_date_for(now) == trading_date):
            return None
    close_local = profile.early_closes.get(trading_date, profile.regular_close)
    close_utc = datetime.combine(
        trading_date, close_local, tzinfo=_market_tz(profile)).astimezone(timezone.utc)
    delay = provider_delay_minutes(profile.market, provider)
    return close_utc + timedelta(minutes=delay)


def _is_tz_aware(moment: datetime) -> bool:
    return moment.tzinfo is not None and moment.utcoffset() is not None


def _reason_is_known(reason: str) -> bool:
    if reason in REASON_CODES:
        return True
    return any(reason.startswith(prefix) for prefix in REASON_CODES if prefix.endswith(":"))


@dataclass(frozen=True)
class FreshnessAssessment:
    """Eleven-field verdict for one asset/data-type/market at one instant."""

    asset_id: str
    data_type: str
    market: str
    state: FreshnessState
    latest_market_timestamp: datetime | None
    latest_available_at: datetime | None
    latest_fetched_at: datetime | None
    expected_available_at: datetime | None
    staleness_trading_days: int | None
    reason_code: str
    policy_version: str

    def __post_init__(self) -> None:
        if not _reason_is_known(self.reason_code):
            raise ValueError(f"未登記 reason_code：{self.reason_code!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "asset_id": self.asset_id,
            "data_type": self.data_type,
            "market": self.market,
            "state": self.state.value,
            "latest_market_timestamp": _iso(self.latest_market_timestamp),
            "latest_available_at": _iso(self.latest_available_at),
            "latest_fetched_at": _iso(self.latest_fetched_at),
            "expected_available_at": _iso(self.expected_available_at),
            "staleness_trading_days": self.staleness_trading_days,
            "reason_code": self.reason_code,
            "policy_version": self.policy_version,
        }


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def _last_expected_session(
    market: str,
    data_type: str,
    *,
    now: datetime,
    policy: FreshnessPolicy,
    calendar: HolidayCalendar,
    today: date,
) -> tuple[date, datetime]:
    """Most recent trading day whose expected-available instant has passed."""
    cursor = today
    for _ in range(400):
        if calendar.is_trading_day(cursor):
            expected = expected_available_at(
                market, cursor, data_type, policy=policy, calendar=calendar, now=now)
            if expected is not None and expected <= now:
                return cursor, expected
        cursor = calendar.previous_trading_day(cursor)
    raise ValueError(f"{market}: 找不到 {today} 之前已到期的交易日")


def _bar_covers_session(
    profile,
    data_type: str,
    bar_timestamp: datetime,
    session: date,
    *,
    now: datetime,
    calendar: HolidayCalendar,
    policy: FreshnessPolicy,
) -> bool:
    """Is ``bar_timestamp`` evidence for the *close* of ``session``?

    23/5 之後同一根日線 bar 可能屬於比 ``session`` 更晚的交易日（21:00 ET
    D → trade date D+1），而 D+1 的 16:00 ET 收盤還沒發生：那種列印既不是
    D 的收盤價，也不是 D+1 的收盤價，因此不得讓 ``session`` 看起來已覆蓋。
    """
    bar_day = bar_trade_date(bar_timestamp, profile.market)
    if bar_day < session:
        return False
    if bar_day == session:
        return True
    # 防禦性分支，但**可達**：session 來自 `_last_expected_session`（最新
    # 已到期的交易日），而 23/5 之後 bar 的 trade date 可能是它的下一個交易日
    # （21:00 ET 的隔夜列印 → D+1）。見
    # tests/test_freshness.py::test_overnight_bar_does_not_cover_the_unfinished_session。
    # 必須帶 now：否則「正在跑、還沒過 16:00 ET」的那個交易日會被當成一般
    # 交易日算出 expected，日後調整呼叫順序就可能悄悄變成 True。
    expected = expected_available_at(
        profile.market, bar_day, data_type,
        policy=policy, calendar=calendar, now=now)
    return expected is not None and expected <= now


def assess(
    asset_id: str,
    data_type: str,
    market: str,
    *,
    now: datetime,
    latest_market_timestamp: datetime | None = None,
    latest_available_at: datetime | None = None,
    latest_fetched_at: datetime | None = None,
    provider_available: bool | None = None,
    calendar: HolidayCalendar | None = None,
    policy: FreshnessPolicy | None = None,
) -> FreshnessAssessment:
    """Classify one observation.  The order of the rules is fixed (spec H1-05)."""
    if not _is_tz_aware(now):
        raise ValueError("now 必須是 tz-aware 的 datetime")
    resolved = policy if policy is not None else policy_for(data_type, market)
    profile = get_market_profile(market)

    def verdict(
        state: FreshnessState,
        reason: str,
        *,
        expected: datetime | None = None,
        staleness: int | None = None,
    ) -> FreshnessAssessment:
        return FreshnessAssessment(
            asset_id=asset_id,
            data_type=data_type,
            market=profile.market if profile is not None else str(market or "").upper(),
            state=state,
            latest_market_timestamp=latest_market_timestamp,
            latest_available_at=latest_available_at,
            latest_fetched_at=latest_fetched_at,
            expected_available_at=expected,
            staleness_trading_days=staleness,
            reason_code=reason,
            policy_version=resolved.policy_version,
        )

    if profile is None:
        return verdict(
            FreshnessState.BLOCKED, f"unknown-market:{str(market or '').strip().upper()}")

    cal = calendar if calendar is not None else calendar_for(market=market)
    if calendar_is_fallback(cal):
        return verdict(FreshnessState.BLOCKED, f"calendar-unverified:{profile.market}")

    today = now.astimezone(_market_tz(profile)).date()
    market_closed = False
    if not cal.is_trading_day(today):
        # 23/5 唯一「開在非交易日上」的 session：週日 21:00 ET 起的隔夜段，
        # 服務週一。此時仍有一個 session 在跑，不能報 NOT_EXPECTED。
        if live_session_state(profile.market, now=now) is not SessionState.OVERNIGHT:
            # 休市 ≠ 沒事要做：前一場已經收盤、資料早就該有了。這裡只標記
            # 「現在沒有 session 在跑」，是否 NOT_EXPECTED 留到下面用
            # covered／grace 判斷——落後一個已收盤 session 一律往下走，
            # 落到 stale:missed-update（t16 回報的缺口：休市時永遠不補抓）。
            market_closed = True

    if (latest_market_timestamp is None and latest_available_at is None
            and latest_fetched_at is None):
        # 「完全沒有任何觀測」與「有觀測但落後」不同：休市時連一場該有的
        # 資料都無從判斷（可能是新標的／從未抓過），維持原本的 not_expected，
        # 不把整批無資料的標的變成待刷新。
        if market_closed:
            return verdict(FreshnessState.NOT_EXPECTED, "not_expected:no-session")
        return verdict(FreshnessState.MISSING, "missing:no-data")

    session, expected = _last_expected_session(
        profile.market, data_type, now=now, policy=resolved, calendar=cal, today=today)

    if provider_available is False:
        return verdict(
            FreshnessState.UNAVAILABLE, "provider-unavailable", expected=expected)

    covered = (
        latest_market_timestamp is not None
        and _bar_covers_session(
            profile, data_type, latest_market_timestamp, session,
            now=now, calendar=cal, policy=resolved)
    )
    if covered:
        if market_closed:
            # 休市且最新已到期的那場已覆蓋：這才是真正的「還沒到期、不必抓」。
            return verdict(FreshnessState.NOT_EXPECTED, "not_expected:no-session")
        return verdict(
            FreshnessState.FRESH, "fresh:up-to-date", expected=expected, staleness=0)

    grace = timedelta(minutes=resolved.grace_period_minutes)
    if now <= expected + grace:
        if market_closed:
            return verdict(FreshnessState.NOT_EXPECTED, "not_expected:no-session")
        return verdict(
            FreshnessState.DELAYED, "delayed:within-grace", expected=expected)

    if latest_market_timestamp is None:
        # Only a fetch timestamp is known: it says when we asked, not which
        # session the data belongs to, so the trading-day distance is unknown.
        return verdict(
            FreshnessState.STALE,
            "stale:missed-update",
            expected=expected,
            staleness=None,
        )
    latest_session = (
        bar_trade_date(latest_market_timestamp, profile.market)
        if latest_market_timestamp is not None
        else None
    )
    return verdict(
        FreshnessState.STALE,
        "stale:missed-update",
        expected=expected,
        staleness=cal.sessions_stale(latest_session, session),
    )


def freshness_summary(assessment: FreshnessAssessment) -> Mapping[str, object]:
    """Convenience wrapper used by callers that only have ``to_dict``."""
    return assessment.to_dict()


__all__ = [
    "DATA_TYPES",
    "DEFAULT_PROVIDER_DELAY_MINUTES",
    "EXPECTED_UPDATE_RULES",
    "FRESHNESS_STATES",
    "FreshnessAssessment",
    "FreshnessPolicy",
    "FreshnessState",
    "MARKETS",
    "POLICIES",
    "POLICY_VERSION",
    "REASON_CODES",
    "STRICTNESSES",
    "USABLE_STATES",
    "assess",
    "bar_trade_date",
    "expected_available_at",
    "freshness_summary",
    "live_session_state",
    "policy_for",
    "provider_delay_minutes",
]
