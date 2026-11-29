# -*- coding: utf-8 -*-
"""Post-market estimate (thin wrapper over :mod:`fa.analysis.market_monitor`).

``fetch_post_market_estimate`` keeps its historical return keys; the monitor
builder adds session, quote freshness, reference price and the D5 keys.  It is
not a fund NAV estimate: ``estimate_return`` is the covered-average move.

Monitor-M5 adds opt-in persistence: with ``persist=True`` the payload is frozen
into a snapshot record (``fa.analysis.monitor_snapshot``) and written to the
snapshot store (``fa.data.quote_repository``).  Persistence never changes the
payload semantics and never raises: a broken cache only sets
``snapshot_saved``/``snapshot_error``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fa.analysis.market_monitor import build_market_monitor


def persist_snapshot(payload: dict, *, store_path: Any = None) -> dict:
    """Freeze ``payload`` into a snapshot and store it; never raises.

    Returns the three bookkeeping keys that are merged into the caller's
    payload: ``snapshot_saved``, ``snapshot_id`` and ``snapshot_error``.
    """
    outcome: dict[str, Any] = {
        "snapshot_saved": False,
        "snapshot_id": "",
        "snapshot_error": "",
    }
    try:
        from fa.analysis.monitor_snapshot import snapshot_from_payload
        from fa.data import quote_repository

        record = snapshot_from_payload(payload)
        outcome["snapshot_id"] = record["snapshot_id"]
        result = quote_repository.save_snapshot(record, store_path)
        outcome["snapshot_saved"] = bool(result.saved)
        outcome["snapshot_id"] = result.snapshot_id or record["snapshot_id"]
        outcome["snapshot_error"] = "" if result.saved else (
            result.reason or "snapshot was not saved")
    except Exception as exc:  # noqa: BLE001 - a cache must never break the GUI
        outcome["snapshot_error"] = "{}: {}".format(type(exc).__name__, exc)
    return outcome


def fetch_post_market_estimate(
    fund_code: str,
    save_dir: Path,
    *,
    now: datetime | None = None,
    persist: bool = False,
    store_path: Any = None,
) -> dict:
    """Return the market-monitor payload for ``fund_code``.

    ``now`` is the injected UTC instant (defaults to the current time); tests
    pin it.  Legacy keys (``estimate_return``, ``coverage_ratio`` …) keep their
    old meaning: ``estimate_return`` is the **covered holdings average**, not a
    fund-level estimate.

    ``persist`` asks the wrapper to store a Monitor-M5 snapshot; ``store_path``
    overrides the snapshot store (default ``data/cache/monitor_snapshots.db``).
    The returned payload keeps every existing key and only gains
    ``snapshot_saved`` / ``snapshot_id`` / ``snapshot_error``.
    """
    moment = now if now is not None else datetime.now(timezone.utc)
    result = build_market_monitor(fund_code, save_dir, now=moment)
    if not persist:
        return result
    result.update(persist_snapshot(result, store_path=store_path))
    return result


__all__ = ["fetch_post_market_estimate", "persist_snapshot"]
