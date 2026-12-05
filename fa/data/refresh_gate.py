# -*- coding: utf-8 -*-
"""Refresh decisions for the estimation path (Phase H3, H3-01).

The estimator asks one question per observed series: *may this estimate spend a
provider call on it?*  That decision is pure policy — it needs the freshness
verdict (H1 :mod:`fa.data.freshness`), the market calendar and the clock, but no
database, no network and no file I/O.  Keeping it here means the rule order is
testable by enumeration and the de-duplication rule lives in exactly one place.

The order of :func:`decide` is a contract (spec H3-01): a fresh series never
pays for a download, a weekend never pays, and a series that is merely inside
the provider's publication delay (``delayed``) is left alone — the data does not
exist yet, so asking early only burns rate limit.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from fa.data.freshness import FreshnessState, expected_available_at
from fa.utils.calendars import calendar_for

#: Every action :func:`decide` can return.  Closed vocabulary, order is fixed.
GATE_ACTIONS = (
    "refresh",
    "skip-fresh",
    "skip-delayed",
    "skip-not-expected",
    "skip-blocked",
    "skip-provider-unavailable",
)

#: How far back :func:`expected_session_for` looks for a published session.
SESSION_LOOKBACK_DAYS = 21

#: FX has no venue of its own; anchor it on the US close (ruling H-K).
FX_ANCHOR_MARKET = "US"

_PENDING_ACTIONS = frozenset({"stale", "missing"})
_SKIP_ACTIONS = {
    FreshnessState.FRESH.value: "skip-fresh",
    FreshnessState.NOT_EXPECTED.value: "skip-not-expected",
    FreshnessState.DELAYED.value: "skip-delayed",
    FreshnessState.UNAVAILABLE.value: "skip-provider-unavailable",
}


def _state_value(state: object) -> str:
    value = getattr(state, "value", state)
    return str(value or "").strip().lower()


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


@dataclass(frozen=True)
class RefreshTrigger:
    """One asset/data-type decision, carrying enough context to group it."""

    asset_id: str
    data_type: str
    market: str
    action: str
    state: str
    reason_code: str = ""
    expected_available_at: datetime | None = None
    target_session: date | None = None
    calendar_fallback: bool = False

    def __post_init__(self) -> None:
        if self.action not in GATE_ACTIONS:
            raise ValueError(f"未知 refresh action：{self.action!r}")

    @property
    def wants_refresh(self) -> bool:
        return self.action == "refresh"

    def to_dict(self) -> dict[str, object]:
        return {
            "asset_id": self.asset_id,
            "data_type": self.data_type,
            "market": self.market,
            "action": self.action,
            "state": self.state,
            "reason_code": self.reason_code,
            "expected_available_at": _iso(self.expected_available_at),
            "target_session": self.target_session.isoformat()
            if self.target_session is not None else None,
            "calendar_fallback": bool(self.calendar_fallback),
        }


@dataclass(frozen=True)
class RefreshGroup:
    """Triggers that one provider call can satisfy."""

    data_type: str
    market: str
    target_session: date | None
    asset_ids: tuple[str, ...]
    triggers: tuple[RefreshTrigger, ...]

    @property
    def key(self) -> tuple[str, str, str]:
        return (
            self.data_type,
            self.market,
            self.target_session.isoformat() if self.target_session is not None else "",
        )


def expected_session_for(market: str, data_type: str, *, now: datetime) -> date | None:
    """Newest session whose data is already published at ``now``.

    ``None`` means "cannot tell" (unknown market, missing calendar, no trading
    day inside the lookback window); callers must not read it as "today".

    23/5：``now`` 在隔夜/維護段時，「下一個交易日」已經在跑但還沒經過 16:00 ET
    Closing Cross，其收盤資料不算已公布；判定交給
    :func:`fa.data.freshness.expected_available_at` 的 ``now`` 閘門，這裡只負責
    把 ``now`` 傳下去（不得自行複製 session 規則）。
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必須是 tz-aware 的 datetime")
    try:
        calendar = calendar_for(market=market)
    except Exception:  # noqa: BLE001 - 日曆缺失不該讓估值整體失敗
        return None
    cursor = now.date()
    for _ in range(SESSION_LOOKBACK_DAYS):
        try:
            if not calendar.is_trading_day(cursor):
                cursor -= timedelta(days=1)
                continue
            expected = expected_available_at(
                market, cursor, data_type, calendar=calendar, now=now)
        except Exception:  # noqa: BLE001 - 同上
            return None
        if expected is not None and expected <= now:
            return cursor
        cursor -= timedelta(days=1)
    return None


def decide(assessment, *, now: datetime, target_session=None,
           allow_calendar_fallback: bool = True) -> RefreshTrigger:
    """Apply the seven ordered rules of spec H3-01 to one assessment."""
    state = _state_value(getattr(assessment, "state", ""))
    reason = str(getattr(assessment, "reason_code", "") or "")
    action = _SKIP_ACTIONS.get(state)
    calendar_fallback = False
    if action is None and state == "blocked":
        if reason.startswith("calendar-unverified:") and allow_calendar_fallback:
            action = "refresh"
            calendar_fallback = True
        else:
            action = "skip-blocked"
    if action is None:
        action = "refresh" if state in _PENDING_ACTIONS else "skip-blocked"
    return RefreshTrigger(
        asset_id=str(getattr(assessment, "asset_id", "") or ""),
        data_type=str(getattr(assessment, "data_type", "") or ""),
        market=str(getattr(assessment, "market", "") or ""),
        action=action,
        state=state,
        reason_code=reason,
        expected_available_at=getattr(assessment, "expected_available_at", None),
        target_session=target_session,
        calendar_fallback=calendar_fallback,
    )


def group(triggers) -> tuple[RefreshGroup, ...]:
    """Collapse refresh-wanting triggers into one group per provider request."""
    buckets: dict[tuple[str, str, date | None], list[RefreshTrigger]] = {}
    for trigger in triggers:
        if not getattr(trigger, "wants_refresh", False):
            continue
        key = (trigger.data_type, trigger.market, trigger.target_session)
        buckets.setdefault(key, []).append(trigger)
    groups = []
    for (data_type, market, session), members in buckets.items():
        ordered = tuple(sorted(members, key=lambda item: item.asset_id))
        groups.append(
            RefreshGroup(
                data_type=data_type,
                market=market,
                target_session=session,
                asset_ids=tuple(sorted({item.asset_id for item in ordered})),
                triggers=ordered,
            )
        )
    return tuple(sorted(groups, key=lambda item: item.key))


def plan(assessments, *, now: datetime,
         allow_calendar_fallback: bool = True
         ) -> tuple[tuple[RefreshTrigger, ...], tuple[RefreshGroup, ...]]:
    """Decide every assessment, then group the ones that want a download."""
    triggers = tuple(
        decide(assessment, now=now, allow_calendar_fallback=allow_calendar_fallback)
        for assessment in assessments
    )
    return triggers, group(triggers)


__all__ = [
    "FX_ANCHOR_MARKET",
    "GATE_ACTIONS",
    "RefreshGroup",
    "RefreshTrigger",
    "SESSION_LOOKBACK_DAYS",
    "decide",
    "expected_session_for",
    "group",
    "plan",
]
