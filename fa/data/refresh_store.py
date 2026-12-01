# -*- coding: utf-8 -*-
"""Append-only persistence for refresh runs (Phase H4).

The refresh *header* already has a home: :mod:`fa.data.database.schema` stores
every batch update in ``data_update_runs`` (``kind='refresh'`` for refresh
cycles).  This module adds the per-asset detail, provider health snapshots and
freshness-policy snapshots that the estimate pipeline needs in order to explain
*why* a value was refreshed, withheld or degraded.

Design rules (see ``specs/DATA_FRESHNESS_h4_schema_spec.md`` and the binding
rulings H4-B/H4-C/H4-D):

* The store never decides which database to open.  Every function takes a live
  ``sqlite3.Connection`` from the caller; there is no repository wiring here.
* ``refresh_items`` is append-only.  The two ``BEFORE UPDATE``/``BEFORE DELETE``
  triggers live in :data:`APPEND_ONLY_TRIGGERS` rather than in ``MIGRATION_013``
  because the migration runner splits SQL on ``;`` and would cut a
  ``BEGIN … END`` body in half.
* :func:`purge_refresh_history` is the single maintenance exception: it drops
  both triggers, deletes only aged ``kind='refresh'`` rows, rebuilds the
  triggers and commits — all inside one transaction.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

#: ``data_update_runs.kind`` value owned by this module.
KIND_REFRESH = "refresh"

#: Statuses a refresh item may carry (mirrors ``refresh_coordinator`` but stays
#: a plain tuple so this module never imports the coordinator).
ITEM_STATUSES = ("ok", "failed", "timeout", "rate_limited", "skipped")

#: Age after which a refresh run (and its items) may be purged.
DEFAULT_RETENTION_DAYS = 180

#: Rows deleted per statement by :func:`purge_refresh_history`.  A single
#: unbounded ``DELETE`` over a year of per-asset rows would take the write lock
#: for the whole statement; batching keeps each statement (and its WAL frame
#: growth) bounded while staying inside one transaction.
PURGE_BATCH_SIZE = 500

#: Trigger names, kept as constants so purge can drop and rebuild them.
TRIGGER_NO_UPDATE = "trg_refresh_items_no_update"
TRIGGER_NO_DELETE = "trg_refresh_items_no_delete"

#: Append-only guard rails for ``refresh_items``.  Run this once per connection
#: before the first insert; it is idempotent.
APPEND_ONLY_TRIGGERS = f"""
CREATE TRIGGER IF NOT EXISTS {TRIGGER_NO_UPDATE}
BEFORE UPDATE ON refresh_items
BEGIN
    SELECT RAISE(ABORT, 'refresh_items is append-only');
END;

CREATE TRIGGER IF NOT EXISTS {TRIGGER_NO_DELETE}
BEFORE DELETE ON refresh_items
BEGIN
    SELECT RAISE(ABORT, 'refresh_items is append-only');
END;
"""

_ITEM_COLUMNS = (
    "update_id",
    "seq",
    "asset_id",
    "data_type",
    "market",
    "provider",
    "previous_revision_id",
    "new_revision_id",
    "status",
    "failure_reason",
    "attempts",
    "assessed_state",
    "requested_at",
    "completed_at",
)


@dataclass(frozen=True)
class RefreshItemRecord:
    """One persisted line of a refresh run."""

    update_id: str
    seq: int
    asset_id: str
    data_type: str
    market: str = ""
    provider: str = ""
    previous_revision_id: str = ""
    new_revision_id: str = ""
    status: str = ""
    failure_reason: str = ""
    attempts: int = 0
    assessed_state: str = ""
    requested_at: str = ""
    completed_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _ITEM_COLUMNS}


@dataclass(frozen=True)
class RefreshRunRecord:
    """A refresh run plus the items that were recorded for it."""

    update_id: str
    fund_code: str = ""
    trigger_source: str = ""
    policy_version: str = ""
    requested_at: str = ""
    status: str = ""
    items: tuple[RefreshItemRecord, ...] = field(default_factory=tuple)

    @property
    def total_items(self) -> int:
        return len(self.items)

    def to_dict(self) -> dict[str, Any]:
        return {
            "update_id": self.update_id,
            "fund_code": self.fund_code,
            "trigger_source": self.trigger_source,
            "policy_version": self.policy_version,
            "requested_at": self.requested_at,
            "status": self.status,
            "total_items": self.total_items,
            "items": [item.to_dict() for item in self.items],
        }


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_text(value: Any) -> str:
    """Accept ``datetime`` or text; always return an ISO-ish string."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return moment.isoformat(timespec="seconds")
    return _text(value)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def ensure_append_only_triggers(conn: sqlite3.Connection) -> None:
    """Create the two append-only guards (idempotent).

    The guards are installed with ``executescript``, which first commits any
    pending transaction on ``conn`` (Python's documented behaviour).  Callers
    that batch their own writes must therefore commit *before* calling this, or
    accept that their still-open writes are committed here as a side effect.
    """
    if not _table_exists(conn, "refresh_items"):
        return
    conn.executescript(APPEND_ONLY_TRIGGERS)


def _unique_run_id(conn: sqlite3.Connection, base: str) -> str:
    candidate = base
    suffix = 2
    while conn.execute(
        "SELECT 1 FROM data_update_runs WHERE update_id = ?", (candidate,)
    ).fetchone():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def record_refresh_run(
    conn: sqlite3.Connection,
    *,
    fund_code: str,
    trigger_source: str,
    policy_version: str,
    requested_at: Any,
    status: str,
    mode: str = KIND_REFRESH,
    requested_count: int = 0,
) -> str:
    """Write the refresh header row and return its ``update_id``.

    ``requested_count`` is informational: it is stored in ``messages_json`` so
    the run can be correlated with the plan it came from without inventing a
    column for it.
    """
    stamp = _as_text(requested_at) or _now_iso()
    base = f"refresh-{stamp.replace(':', '').replace('-', '')}-{_text(fund_code) or 'all'}"
    update_id = _unique_run_id(conn, base)
    messages = [{"requested_count": int(requested_count)}] if requested_count else []
    conn.execute(
        "INSERT INTO data_update_runs ("
        " update_id, kind, mode, status, requested_at, tickers_json,"
        " messages_json, trigger_source, policy_version)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            update_id,
            KIND_REFRESH,
            _text(mode) or KIND_REFRESH,
            _text(status),
            stamp,
            json.dumps([_text(fund_code)], ensure_ascii=False),
            json.dumps(messages, ensure_ascii=False),
            _text(trigger_source),
            _text(policy_version),
        ),
    )
    conn.commit()
    return update_id


def record_refresh_items(
    conn: sqlite3.Connection, *, run_id: str, items: Iterable[Mapping[str, Any]]
) -> int:
    """Append the per-asset lines for ``run_id``; returns how many were written."""
    ensure_append_only_triggers(conn)
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), -1) FROM refresh_items WHERE update_id = ?",
        (_text(run_id),),
    ).fetchone()
    seq = int(row[0]) + 1 if row and row[0] is not None else 0
    created = _now_iso()
    written = 0
    for item in items:
        status = _text(item.get("status"))
        if status not in ITEM_STATUSES:
            raise ValueError(
                f"未知 refresh item status：{status!r}；可用：{', '.join(ITEM_STATUSES)}"
            )
        new_revision = _text(item.get("new_revision_id"))
        if status != "ok" and new_revision:
            raise ValueError(
                "只有 status='ok' 的項目可以帶 new_revision_id"
                f"（收到 status={status!r}、new_revision_id={new_revision!r}）"
            )
        requested = _as_text(item.get("requested_at")) or created
        completed = _as_text(item.get("completed_at")) or created
        conn.execute(
            "INSERT INTO refresh_items ("
            " update_id, seq, asset_id, data_type, market, provider,"
            " previous_revision_id, new_revision_id, status, failure_reason,"
            " attempts, assessed_state, requested_at, completed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _text(run_id),
                seq,
                _text(item.get("asset_id")),
                _text(item.get("data_type")),
                _text(item.get("market")),
                _text(item.get("provider")),
                _text(item.get("previous_revision_id")),
                new_revision,
                status,
                _text(item.get("failure_reason")),
                int(item.get("attempts") or 0),
                _text(item.get("assessed_state")),
                requested,
                completed,
            ),
        )
        seq += 1
        written += 1
    conn.commit()
    return written


def upsert_provider_health(
    conn: sqlite3.Connection,
    *,
    provider: str,
    kind: str,
    health_state: str,
    consecutive_failures: int = 0,
    last_success_at: Any = None,
    last_failure_at: Any = None,
    last_error_code: str = "",
    detail: str = "",
    last_error: str = "",
) -> None:
    """Persist the latest known state of one provider (single row per pair)."""
    name = _text(provider).strip()
    what = _text(kind).strip()
    if not name or not what:
        raise ValueError("provider 與 kind 不得為空")
    conn.execute(
        "INSERT INTO provider_health ("
        " provider, kind, health_state, consecutive_failures, last_success_at,"
        " last_failure_at, last_error_code, detail, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (provider, kind) DO UPDATE SET"
        " health_state = excluded.health_state,"
        " consecutive_failures = excluded.consecutive_failures,"
        " last_success_at = COALESCE(excluded.last_success_at, provider_health.last_success_at),"
        " last_failure_at = excluded.last_failure_at,"
        " last_error_code = excluded.last_error_code,"
        " detail = excluded.detail,"
        " updated_at = excluded.updated_at",
        (
            name,
            what,
            _text(health_state),
            max(0, int(consecutive_failures or 0)),
            _as_text(last_success_at) or None,
            _as_text(last_failure_at) or None,
            _text(last_error_code),
            _text(detail) or _text(last_error),
            _now_iso(),
        ),
    )
    conn.commit()


def record_policy_version(
    conn: sqlite3.Connection,
    *,
    policy_id: str,
    version: str,
    data_type: str = "",
    market: str = "",
    configuration: Mapping[str, Any],
) -> str:
    """Snapshot one policy; returns the canonical content hash.

    Replaying the same ``(policy_id, version, market)`` is a no-op and returns
    the hash stored first, so the row can never disagree with history.
    """
    payload = json.dumps(
        configuration or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    content_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    row = conn.execute(
        "SELECT content_hash FROM freshness_policy_versions"
        " WHERE policy_id = ? AND version = ? AND market = ?",
        (_text(policy_id), _text(version), _text(market)),
    ).fetchone()
    if row:
        return _text(row[0])
    conn.execute(
        "INSERT INTO freshness_policy_versions ("
        " policy_id, version, data_type, market, content_hash, configuration,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            _text(policy_id),
            _text(version),
            _text(data_type),
            _text(market),
            content_hash,
            payload,
            _now_iso(),
        ),
    )
    conn.commit()
    return content_hash


def load_refresh_history(
    conn: sqlite3.Connection, *, limit: int = 100
) -> tuple[RefreshRunRecord, ...]:
    """Newest refresh runs first; returns ``()`` on a pre-v13 database."""
    if not _table_exists(conn, "data_update_runs") or not _table_exists(
        conn, "refresh_items"
    ):
        return ()
    rows = conn.execute(
        "SELECT update_id, tickers_json, trigger_source, policy_version,"
        " requested_at, status FROM data_update_runs"
        " WHERE kind = ? ORDER BY requested_at DESC, update_id DESC LIMIT ?",
        (KIND_REFRESH, max(0, int(limit))),
    ).fetchall()
    runs: list[RefreshRunRecord] = []
    for row in rows:
        update_id = _text(row[0])
        fund_code = ""
        try:
            tickers = json.loads(row[1] or "[]")
        except (TypeError, ValueError):
            tickers = []
        if isinstance(tickers, list) and tickers:
            fund_code = _text(tickers[0])
        items = conn.execute(
            "SELECT update_id, seq, asset_id, data_type, market, provider,"
            " previous_revision_id, new_revision_id, status, failure_reason,"
            " attempts, assessed_state, requested_at, completed_at FROM refresh_items"
            " WHERE update_id = ? ORDER BY seq ASC",
            (update_id,),
        ).fetchall()
        runs.append(
            RefreshRunRecord(
                update_id=update_id,
                fund_code=fund_code,
                trigger_source=_text(row[2]),
                policy_version=_text(row[3]),
                requested_at=_text(row[4]),
                status=_text(row[5]),
                items=tuple(
                    RefreshItemRecord(
                        update_id=_text(item[0]),
                        seq=int(item[1]),
                        asset_id=_text(item[2]),
                        data_type=_text(item[3]),
                        market=_text(item[4]),
                        provider=_text(item[5]),
                        previous_revision_id=_text(item[6]),
                        new_revision_id=_text(item[7]),
                        status=_text(item[8]),
                        failure_reason=_text(item[9]),
                        attempts=int(item[10] or 0),
                        assessed_state=_text(item[11]),
                        requested_at=_text(item[12]),
                        completed_at=_text(item[13]),
                    )
                    for item in items
                ),
            )
        )
    return tuple(runs)


def purge_refresh_history(
    conn: sqlite3.Connection,
    *,
    now: Any,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> int:
    """Delete aged refresh runs (and their items); returns the run count.

    This is the only place allowed to remove append-only rows: the triggers are
    dropped first, only ``kind='refresh'`` headers older than the retention
    window are deleted (price batches are untouched), and the triggers are
    rebuilt after the last batch.  Because ``ensure_append_only_triggers`` runs
    ``executescript`` (DDL commits implicitly), that rebuild commits the purge
    before the triggers come back: the append-only guard is absent for that
    instant, so a concurrent writer on another connection could slip in.

    Deletes run in :data:`PURGE_BATCH_SIZE` batches (items, then their headers)
    so one purge does not hold the write lock for a single unbounded statement;
    all batches stay inside the same transaction.
    """
    moment = datetime.now(timezone.utc) if now is None else now
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment)
        except ValueError as exc:
            raise ValueError(f"無法解析 now：{now!r}") from exc
    if not isinstance(moment, datetime):
        raise ValueError(f"無法解析 now：{now!r}")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cutoff = (moment - timedelta(days=max(0, int(retention_days)))).isoformat(
        timespec="seconds"
    )
    conn.execute(f"DROP TRIGGER IF EXISTS {TRIGGER_NO_UPDATE}")
    conn.execute(f"DROP TRIGGER IF EXISTS {TRIGGER_NO_DELETE}")
    removed = 0
    while True:
        rows = conn.execute(
            "SELECT update_id FROM data_update_runs"
            " WHERE kind = ? AND requested_at < ?"
            " ORDER BY requested_at LIMIT ?",
            (KIND_REFRESH, cutoff, PURGE_BATCH_SIZE),
        ).fetchall()
        if not rows:
            break
        batch = [row[0] for row in rows]
        placeholders = ",".join("?" for _ in batch)
        conn.execute(
            f"DELETE FROM refresh_items WHERE update_id IN ({placeholders})", batch
        )
        cursor = conn.execute(
            f"DELETE FROM data_update_runs WHERE update_id IN ({placeholders})", batch
        )
        removed += max(cursor.rowcount or 0, 0)
    ensure_append_only_triggers(conn)
    conn.commit()
    return int(removed)


__all__ = [
    "APPEND_ONLY_TRIGGERS",
    "DEFAULT_RETENTION_DAYS",
    "ITEM_STATUSES",
    "KIND_REFRESH",
    "PURGE_BATCH_SIZE",
    "RefreshItemRecord",
    "RefreshRunRecord",
    "TRIGGER_NO_DELETE",
    "TRIGGER_NO_UPDATE",
    "ensure_append_only_triggers",
    "load_refresh_history",
    "purge_refresh_history",
    "record_policy_version",
    "record_refresh_items",
    "record_refresh_run",
    "upsert_provider_health",
]
