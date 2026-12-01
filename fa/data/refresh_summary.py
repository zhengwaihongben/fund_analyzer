# -*- coding: utf-8 -*-
"""Turn provider outcomes into a persisted refresh run (H5-04).

``refresh_summary`` is the glue between :class:`~fa.data.provider_chain.FetchOutcome`
and the append-only ``refresh_items`` / ``data_update_runs`` tables introduced in
schema 13.  It never talks to providers and never writes market data; it only
records what happened so a later review can tell success from silence.
"""
from __future__ import annotations

import dataclasses
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from fa.data import refresh_store
from fa.data.provider_chain import FetchOutcome

#: How a chain outcome becomes one ``refresh_items`` row.
OUTCOME_TO_ITEM_STATUS = {
    "ok": "ok",
    "fallback-ok": "ok",
    "stale": "skipped",
    "failed": "failed",
    "rejected": "skipped",
}
#: Run level status.
RUN_STATUSES = ("completed", "partial", "failed")
#: Item status -> provider bucket.
_ITEM_BUCKETS = {"ok": "ok", "failed": "failed", "skipped": "skipped"}
#: Prefix that marks an item's reason as a fallback note.
_FALLBACK_PREFIX = "fallback:"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _item_reason(outcome: FetchOutcome) -> str:
    status = OUTCOME_TO_ITEM_STATUS.get(outcome.status, "failed")
    if status == "ok":
        return outcome.fallback_reason
    if status == "failed":
        kinds = "+".join(outcome.reasons) or "unknown"
        return f"{outcome.error_kind or 'unknown'}:{kinds}"
    if outcome.status == "stale":
        return "stale-session"
    return "no-qualified-provider"


def _item_provider(outcome: FetchOutcome) -> str:
    if outcome.status in ("ok", "fallback-ok", "stale"):
        return outcome.provider
    if outcome.attempts:
        return outcome.attempts[-1].provider
    return ""


def _provider_summary_from_items(
        items: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per-provider counts from the item rows (the persisted source of truth).

    Both :func:`build_summary` and :func:`load_summary` use this rule, so the
    two agree key by key; a provider that only appears in a losing attempt is
    not counted (the row keeps just the provider finally used).
    """
    summary: dict[str, dict[str, int]] = {}
    for item in items:
        provider = str(item.get("provider") or "")
        bucket = _ITEM_BUCKETS.get(str(item.get("status") or ""))
        if not provider or bucket is None:
            continue
        counts = summary.setdefault(
            provider, {"ok": 0, "failed": 0, "skipped": 0})
        counts[bucket] += 1
    return summary


def _fallback_summary_from_items(
        items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fallback reasons from ok items, in item order."""
    reasons: list[str] = []
    for item in items:
        if item.get("status") != "ok":
            continue
        reason = str(item.get("failure_reason") or "")
        if reason.startswith(_FALLBACK_PREFIX) and reason not in reasons:
            reasons.append(reason)
    return {"used": len(reasons), "reasons": reasons}


def _revision_summary_from_items(
        items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Revision counters from the item rows (only ok rows carry a new id)."""
    with_previous = with_new = changed = 0
    for item in items:
        previous = item.get("previous_revision_id")
        new = item.get("new_revision_id")
        if previous:
            with_previous += 1
        if new:
            with_new += 1
            if new != previous:
                changed += 1
    return {"assets_with_previous": with_previous,
            "assets_with_new": with_new, "changed": changed}


def _errors_from_items(
        items: Sequence[Mapping[str, Any]]) -> list[str]:
    """Distinct failure reasons, keeping the first-seen order of the rows."""
    reasons: list[str] = []
    for item in items:
        if item.get("status") != "failed":
            continue
        reason = str(item.get("failure_reason") or "")
        if reason and reason not in reasons:
            reasons.append(reason)
    return reasons


def _run_status(successful: int, failed: int) -> str:
    if failed and successful:
        return "partial"
    if failed and not successful:
        return "failed"
    return "completed"


@dataclasses.dataclass(frozen=True)
class RefreshSummary:
    """One refresh run, ready to persist."""

    run_id: str
    fund_code: str = ""
    trigger_source: str = ""
    policy_version: str = ""
    requested_at: str = ""
    status: str = "completed"
    requested_count: int = 0
    successful_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    items: tuple[dict[str, Any], ...] = ()
    provider_summary: dict[str, dict[str, int]] = dataclasses.field(default_factory=dict)
    fallback_summary: dict[str, Any] = dataclasses.field(default_factory=dict)
    revision_summary: dict[str, int] = dataclasses.field(default_factory=dict)
    #: Distinct failure reasons in first-seen order.  A list on both paths:
    #: ``build_summary()`` keeps the helper's list and ``load_summary()``
    #: rebuilds it the same way, so the two agree key by key (H5c-F1).
    errors: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "fund_code": self.fund_code,
            "trigger_source": self.trigger_source,
            "policy_version": self.policy_version,
            "requested_at": self.requested_at,
            "status": self.status,
            "requested_count": self.requested_count,
            "successful_count": self.successful_count,
            "failed_count": self.failed_count,
            "skipped_count": self.skipped_count,
            "items": [dict(item) for item in self.items],
            "provider_summary": {
                name: dict(counts) for name, counts in self.provider_summary.items()},
            "fallback_summary": dict(self.fallback_summary),
            "revision_summary": dict(self.revision_summary),
            "errors": list(self.errors),
        }


def build_summary(
    outcomes: Iterable[FetchOutcome],
    *,
    run_id: str,
    fund_code: str = "",
    trigger_source: str = "",
    policy_version: str = "",
    requested_at: str | datetime | None = None,
    markets: Mapping[str, str] | None = None,
    previous_revisions: Mapping[str, str] | None = None,
    new_revisions: Mapping[str, str] | None = None,
) -> RefreshSummary:
    """Summarise chain outcomes into one run (pure)."""
    rows = tuple(outcomes)
    markets = dict(markets or {})
    previous_revisions = dict(previous_revisions or {})
    new_revisions = dict(new_revisions or {})
    stamp = requested_at.isoformat() if isinstance(requested_at, datetime) else (
        str(requested_at) if requested_at else _now())
    items: list[dict[str, Any]] = []
    successful = failed = skipped = 0
    for outcome in rows:
        status = OUTCOME_TO_ITEM_STATUS.get(outcome.status, "failed")
        if status == "ok":
            successful += 1
        elif status == "failed":
            failed += 1
        else:
            skipped += 1
        reason = _item_reason(outcome)
        items.append({
            "asset_id": str(outcome.subject),
            "data_type": str(outcome.kind or "price"),
            "market": markets.get(str(outcome.subject), ""),
            "provider": _item_provider(outcome),
            "previous_revision_id": previous_revisions.get(str(outcome.subject)),
            "new_revision_id": (new_revisions.get(str(outcome.subject))
                                if status == "ok" else None),
            "status": status,
            "failure_reason": reason,
            "attempts": len(outcome.attempts),
            "assessed_state": outcome.status,
            "requested_at": stamp,
            "completed_at": stamp,
        })
    return RefreshSummary(
        run_id=run_id,
        fund_code=str(fund_code or ""),
        trigger_source=str(trigger_source or ""),
        policy_version=str(policy_version or ""),
        requested_at=stamp,
        status=_run_status(successful, failed),
        requested_count=len(items),
        successful_count=successful,
        failed_count=failed,
        skipped_count=skipped,
        items=tuple(items),
        provider_summary=_provider_summary_from_items(items),
        fallback_summary=_fallback_summary_from_items(items),
        revision_summary=_revision_summary_from_items(items),
        errors=_errors_from_items(items),
    )


def persist_summary(conn: sqlite3.Connection, summary: RefreshSummary) -> str:
    """Write the run and its items; returns the run id stored in the database."""
    run_id = refresh_store.record_refresh_run(
        conn,
        fund_code=summary.fund_code,
        trigger_source=summary.trigger_source,
        policy_version=summary.policy_version,
        requested_at=summary.requested_at,
        status=summary.status,
        requested_count=summary.requested_count,
    )
    if summary.items:
        refresh_store.record_refresh_items(
            conn, run_id=run_id, items=[dict(item) for item in summary.items])
    conn.commit()
    return run_id


def _rebuild(record: Any) -> dict[str, Any]:
    items = [
        item.to_dict() if hasattr(item, "to_dict") else dict(item)
        for item in getattr(record, "items", ())
    ]
    successful = sum(1 for item in items if item.get("status") == "ok")
    failed = sum(1 for item in items if item.get("status") == "failed")
    skipped = sum(1 for item in items if item.get("status") == "skipped")
    return {
        "run_id": record.update_id,
        "fund_code": record.fund_code,
        "trigger_source": record.trigger_source,
        "policy_version": record.policy_version,
        "requested_at": record.requested_at,
        "status": record.status,
        "requested_count": len(items),
        "successful_count": successful,
        "failed_count": failed,
        "skipped_count": skipped,
        "items": items,
        "provider_summary": _provider_summary_from_items(items),
        "fallback_summary": _fallback_summary_from_items(items),
        "revision_summary": _revision_summary_from_items(items),
        "errors": _errors_from_items(items),
    }


def load_summary(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """Rebuild one persisted run by id; ``None`` when it is not there."""
    for record in refresh_store.load_refresh_history(conn, limit=1000):
        if record.update_id == run_id:
            return _rebuild(record)
    return None


__all__ = [
    "OUTCOME_TO_ITEM_STATUS",
    "RUN_STATUSES",
    "RefreshSummary",
    "build_summary",
    "load_summary",
    "persist_summary",
]
