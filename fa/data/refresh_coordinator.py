# -*- coding: utf-8 -*-
"""Phase H2: refresh coordinator (planning and execution, no persistence).

The coordinator turns freshness assessments into one deduplicated refresh plan
per cycle, then executes it through an injected fetcher.  It never touches the
database, the filesystem or the network: H4 is the batch that adds persistence.

Two invariants matter more than the mechanics:

* refreshing never rewrites the assessment -- a successful fetch does not turn
  a STALE observation into FRESH, and a failed fetch does not drop its
  ``reason_code`` (recommendation §6: "刷新失敗不能令資料看起來更可靠").
* only FRESH / NOT_EXPECTED / BLOCKED are dropped without asking policy; a
  DELAYED/STALE/UNAVAILABLE observation is refreshed only when its policy says
  ``refresh_on_stale``, while MISSING is always refreshed.
"""
from __future__ import annotations

import time as _time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

from fa.data.freshness import (
    POLICY_VERSION,
    FreshnessAssessment,
    FreshnessPolicy,
    FreshnessState,
    policy_for,
)

REFRESH_STATUSES = ("ok", "failed", "timeout", "rate_limited", "skipped")

#: Dropped reasons that are defined by the spec; ``not-required`` covers a
#: DELAYED/STALE observation whose policy does not refresh on staleness.
DROPPED_REASONS = ("fresh", "not-expected", "blocked", "in-flight", "budget", "not-required")

#: States that always need a fetch, regardless of the policy flag.
_ALWAYS_REFRESH = frozenset({FreshnessState.MISSING})


class RefreshRateLimited(RuntimeError):
    """Provider answered 429 / ``rate-limited``; retrying immediately is wrong."""


@dataclass(frozen=True)
class RefreshNeed:
    """One asset that might need refreshing (priority 0 = do first)."""

    asset_id: str
    data_type: str
    market: str
    priority: int
    assessment: FreshnessAssessment


@dataclass(frozen=True)
class RefreshPlanItem:
    """All assets sharing one ``(data_type, market)`` provider call."""

    key: tuple[str, str]
    asset_ids: tuple[str, ...]
    data_type: str
    market: str
    priority: int
    reason_codes: tuple[str, ...]
    assessments: tuple[FreshnessAssessment, ...]


@dataclass(frozen=True)
class RefreshPlan:
    items: tuple[RefreshPlanItem, ...]
    dropped: tuple[tuple[str, str], ...]
    policy_version: str
    created_at: datetime

    def to_dict(self) -> dict[str, object]:
        return {
            "items": [
                {
                    "key": list(item.key),
                    "asset_ids": list(item.asset_ids),
                    "data_type": item.data_type,
                    "market": item.market,
                    "priority": item.priority,
                    "reason_codes": list(item.reason_codes),
                    "assessments": [entry.to_dict()
                                    for entry in item.assessments],
                }
                for item in self.items
            ],
            "dropped": [list(pair) for pair in self.dropped],
            "policy_version": self.policy_version,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class RefreshItem:
    """Result for one asset; ``assessment`` is always the plan's original."""

    asset_id: str
    data_type: str
    market: str
    status: str
    attempts: int
    error: str = ""
    assessment: FreshnessAssessment | None = None

    def __post_init__(self) -> None:
        if self.status not in REFRESH_STATUSES:
            raise ValueError(f"未知 refresh status：{self.status!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "asset_id": self.asset_id,
            "data_type": self.data_type,
            "market": self.market,
            "status": self.status,
            "attempts": self.attempts,
            "error": self.error,
            "assessment": self.assessment.to_dict() if self.assessment else None,
        }


@dataclass(frozen=True)
class RefreshRun:
    started_at: datetime
    finished_at: datetime
    items: tuple[RefreshItem, ...]

    def counts(self) -> dict[str, int]:
        tally = {status: 0 for status in REFRESH_STATUSES}
        for item in self.items:
            tally[item.status] = tally.get(item.status, 0) + 1
        return tally

    def to_dict(self) -> dict[str, object]:
        return {
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "items": [item.to_dict() for item in self.items],
            "counts": self.counts(),
        }


def _is_tz_aware(moment: datetime) -> bool:
    return moment.tzinfo is not None and moment.utcoffset() is not None


def _needs_refresh(state: FreshnessState, policy: FreshnessPolicy) -> bool:
    if state in _ALWAYS_REFRESH:
        return True
    if state in (FreshnessState.DELAYED, FreshnessState.STALE):
        return bool(policy.refresh_on_stale)
    if state is FreshnessState.UNAVAILABLE:
        return bool(policy.fallback_allowed or policy.refresh_on_stale)
    return False


def plan_refresh(
    needs: Iterable[RefreshNeed],
    *,
    now: datetime,
    in_flight: frozenset[tuple[str, str]] = frozenset(),
    max_per_cycle: int = 50,
) -> RefreshPlan:
    """Merge, filter, sort and budget one refresh cycle."""
    if not _is_tz_aware(now):
        raise ValueError("now 必須是 tz-aware 的 datetime")
    if max_per_cycle <= 0:
        raise ValueError("max_per_cycle 必須大於 0")

    everything = tuple(needs)
    versions = {item.assessment.policy_version for item in everything}
    policy_version = versions.pop() if len(versions) == 1 else "mixed"
    if not versions and not everything:
        policy_version = POLICY_VERSION

    dropped: list[tuple[str, str]] = []
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for need in everything:
        state = need.assessment.state
        if state is FreshnessState.FRESH:
            dropped.append((need.asset_id, "fresh"))
            continue
        if state is FreshnessState.NOT_EXPECTED:
            dropped.append((need.asset_id, "not-expected"))
            continue
        if state is FreshnessState.BLOCKED:
            dropped.append((need.asset_id, "blocked"))
            continue
        policy = policy_for(need.data_type, need.market)
        if not _needs_refresh(state, policy):
            dropped.append((need.asset_id, "not-required"))
            continue
        key = (need.data_type, policy.market)
        bucket = groups.setdefault(key, {
            "priority": need.priority,
            "entries": {},
        })
        bucket["priority"] = min(bucket["priority"], need.priority)
        bucket["entries"][need.asset_id] = need.assessment

    for key in sorted(groups):
        if key in in_flight:
            for asset_id in groups[key]["entries"]:
                dropped.append((asset_id, "in-flight"))
            del groups[key]

    ordered = sorted(
        groups.items(), key=lambda pair: (pair[1]["priority"], pair[0][0], pair[0][1]))

    items: list[RefreshPlanItem] = []
    for key, bucket in ordered:
        if len(items) >= max_per_cycle:
            for asset_id in bucket["entries"]:
                dropped.append((asset_id, "budget"))
            continue
        asset_ids = tuple(sorted(bucket["entries"]))
        assessments = tuple(bucket["entries"][asset_id] for asset_id in asset_ids)
        reason_codes = tuple(sorted({item.reason_code for item in assessments}))
        items.append(RefreshPlanItem(
            key=key,
            asset_ids=asset_ids,
            data_type=key[0],
            market=key[1],
            priority=int(bucket["priority"]),
            reason_codes=reason_codes,
            assessments=assessments,
        ))

    return RefreshPlan(
        items=tuple(items),
        dropped=tuple(dropped),
        policy_version=policy_version,
        created_at=now,
    )


def _wait_for(
    attempt: int,
    backoff_seconds: tuple[float, ...],
    sleep: Callable[[float], None],
) -> None:
    if not backoff_seconds:
        return
    index = min(attempt - 1, len(backoff_seconds) - 1)
    sleep(backoff_seconds[index])


def execute_refresh(
    plan: RefreshPlan,
    fetch: Callable[[str, str, str], Any],
    *,
    now: datetime | None = None,
    timeout_seconds: float = 30.0,
    max_attempts: int = 3,
    backoff_seconds: tuple[float, ...] = (0.5, 1.0),
    sleep: Callable[[float], None] = _time.sleep,
    clock: Callable[[], float] = _time.monotonic,
) -> RefreshRun:
    """Run ``plan`` through ``fetch``; assessments are carried through verbatim."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds 必須大於 0")
    if max_attempts <= 0:
        raise ValueError("max_attempts 必須大於 0")
    started = now if now is not None else datetime.now(timezone.utc)
    if not _is_tz_aware(started):
        raise ValueError("now 必須是 tz-aware 的 datetime")

    results: list[RefreshItem] = []
    for plan_item in plan.items:
        for index, asset_id in enumerate(plan_item.asset_ids):
            assessment = plan_item.assessments[index]
            status = "failed"
            attempts = 0
            error = ""
            began = clock()
            for attempt in range(1, max_attempts + 1):
                attempts = attempt
                if clock() - began > timeout_seconds:
                    status, error = "timeout", "timeout after %.3fs" % timeout_seconds
                    break
                try:
                    fetch(asset_id, plan_item.data_type, plan_item.market)
                except RefreshRateLimited as exc:
                    status, error = "rate_limited", str(exc)
                    break
                except Exception as exc:  # noqa: BLE001 - each failure becomes a row
                    error = f"{type(exc).__name__}: {exc}"
                    if clock() - began > timeout_seconds:
                        status = "timeout"
                        break
                    if attempt < max_attempts:
                        _wait_for(attempt, backoff_seconds, sleep)
                    else:
                        status = "failed"
                    continue
                # The fetch itself can overrun the budget: check after as well as
                # before, so a slow success is reported as a timeout.
                if clock() - began > timeout_seconds:
                    status, error = "timeout", "timeout after %.3fs" % timeout_seconds
                    break
                status, error = "ok", ""
                break
            results.append(RefreshItem(
                asset_id=asset_id,
                data_type=plan_item.data_type,
                market=plan_item.market,
                status=status,
                attempts=attempts,
                error=error,
                assessment=assessment,
            ))

    finished = now if now is not None else datetime.now(timezone.utc)
    return RefreshRun(started_at=started, finished_at=finished, items=tuple(results))


def plan_summary(plan: RefreshPlan) -> Mapping[str, object]:
    return plan.to_dict()


__all__ = [
    "DROPPED_REASONS",
    "REFRESH_STATUSES",
    "RefreshItem",
    "RefreshNeed",
    "RefreshPlan",
    "RefreshPlanItem",
    "RefreshRateLimited",
    "RefreshRun",
    "execute_refresh",
    "plan_refresh",
    "plan_summary",
]
