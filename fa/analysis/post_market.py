# -*- coding: utf-8 -*-
"""Post-market estimate (thin wrapper over :mod:`fa.analysis.market_monitor`).

``fetch_post_market_estimate`` keeps its historical return keys; the monitor
builder adds session, quote freshness, reference price and the D5 keys.  It is
not a fund NAV estimate: ``estimate_return`` is the covered-average move.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fa.analysis.market_monitor import build_market_monitor


def fetch_post_market_estimate(
    fund_code: str, save_dir: Path, *, now: datetime | None = None
) -> dict:
    """Return the market-monitor payload for ``fund_code``.

    ``now`` is the injected UTC instant (defaults to the current time); tests
    pin it.  Legacy keys (``estimate_return``, ``coverage_ratio`` …) keep their
    old meaning: ``estimate_return`` is the **covered holdings average**, not a
    fund-level estimate.
    """
    moment = now if now is not None else datetime.now(timezone.utc)
    return build_market_monitor(fund_code, save_dir, now=moment)


__all__ = ["fetch_post_market_estimate"]
