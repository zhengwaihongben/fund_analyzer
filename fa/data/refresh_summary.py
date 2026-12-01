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


def _provider_counts(outcomes: Sequence[FetchOutcome]) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    for outcome in outcomes:
        for attempt in outcome.attempts:
            if attempt.status == "ok":
                bucket = "ok"
            elif attempt.status == "failed":
                bucket = "failed"
            else:  # rejected / stale: the provider was not used for data
                bucket = "skipped"
            counts = summary.setdefault(
                attempt.provider, {"ok": 0, "failed": 0, "skipped": 0})
            counts[bucket] += 1
    return summary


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
    errors: tuple[str, ...] = ()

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
    errors: list[str] = []
    fallback_reasons: list[str] = []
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
        if status == "failed" and reason not in errors:
            errors.append(reason)
        if outcome.fallback_used and outcome.fallback_reason:
            if outcome.fallback_reason not in fallback_reasons:
                fallback_reasons.append(outcome.fallback_reason)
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
    changed = sum(
        1 for subject, revision in new_revisions.items()
        if previous_revisions.get(subject) != revision)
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
        provider_summary=_provider_counts(rows),
        fallback_summary={"used": len(fallback_reasons),
                          "reasons": fallback_reasons},
        revision_summary={
            "assets_with_previous": sum(
                1 for subject in new_revisions if previous_revisions.get(subject)),
            "assets_with_new": len(new_revisions),
            "changed": changed,
        },
        errors=tuple(errors),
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


_ITEM_BUCKETS = {"ok": "ok", "failed": "failed", "skipped": "skipped"}
_FALLBACK_PREFIX = "fallback:"


def _rebuilt_provider_summary(
        items: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per-provider counts rebuilt from the stored item rows."""
    summary: dict[str, dict[str, int]] = {}
    for item in items:
        provider = str(item.get("provider") or "")
        bucket = _ITEM_BUCKETS.get(str(item.get("status") or ""))
        if not provider or bucket is None:
            continue
        row = summary.setdefault(provider, {"ok": 0, "failed": 0, "skipped": 0})
        row[bucket] += 1
    return summary


def _rebuilt_fallback_summary(
        items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Fallback reasons rebuilt from ok items that record one."""
    reasons: list[str] = []
    for item in items:
        if item.get("status") != "ok":
            continue
        reason = str(item.get("failure_reason") or "")
        if reason.startswith(_FALLBACK_PREFIX) and reason not in reasons:
            reasons.append(reason)
    return {"used": len(reasons), "reasons": reasons}


def _rebuilt_revision_summary(
        items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Revision counters rebuilt from the stored item rows."""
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


def _rebuilt_errors(items: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Distinct failure reasons of failed items, in a fixed order."""
    reasons = {str(item.get("failure_reason") or "")
               for item in items if item.get("status") == "failed"}
    reasons.discard("")
    return tuple(sorted(reasons))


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
        "provider_summary": _rebuilt_provider_summary(items),
        "fallback_summary": _rebuilt_fallback_summary(items),
        "revision_summary": _rebuilt_revision_summary(items),
        "errors": _rebuilt_errors(items),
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
