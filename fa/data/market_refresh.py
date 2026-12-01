# -*- coding: utf-8 -*-
"""Run the refresh requests decided by :mod:`fa.data.refresh_gate` (H3-02).

One entry point turns a set of triggers into *one* pipeline call per group,
prices before FX, and never lets a provider problem escape into the estimate.
What this module does **not** decide is whether the data actually arrived: the
provider can answer 200 with no new bar, so "did the tail reach the target
session" is judged by the estimator after it re-reads the point-in-time view.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from fa.data import fx_pipeline, price_pipeline
from fa.data import refresh_gate
from fa.data.fx_pipeline import FxRequest
from fa.data.price_pipeline import PriceRequest
from fa.data.provider_adapters import default_fx_chain, default_price_chain

#: Download window for a refresh: the recent gap, not the whole valuation window.
REFRESH_LOOKBACK_DAYS = 10


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


#: Ranked skip-reason codes, most important first.  A group-level ``reason``
#: must name the *cause* the operator needs to act on, not whichever asset
#: happens to sort first: a provider outage outranks a stale-session skip, and
#: both outrank a benign "this currency is the base currency" skip.  Codes are
#: the part before ``":"`` (e.g. ``provider-error: no network``); unknown codes
#: rank after every known one and then sort alphabetically.
SKIP_REASON_PRIORITY = (
    "provider-error",
    "provider-contract",
    "database-error",
    "invalid-series",
    "market-mismatch",
    "currency-mismatch",
    "stale-session",
    "no-usable-bars",
    "no-bars",
    "base-currency",
    "unsupported-currency",
)


def _skip_code(reason: str) -> str:
    """Return the machine code of a skip reason (text before the first colon)."""
    return str(reason).split(":", 1)[0].strip()


def _skip_rank(reason: str) -> tuple[int, str, str]:
    code = _skip_code(reason)
    try:
        rank = SKIP_REASON_PRIORITY.index(code)
    except ValueError:
        rank = len(SKIP_REASON_PRIORITY)
    return (rank, code, reason)


def _skip_reason(skipped: dict[str, str]) -> str:
    """Primary skip reason for the group-level ``reason`` (see ``SKIP_REASON_PRIORITY``)."""
    reasons = [
        str(value).strip() for value in skipped.values() if str(value or "").strip()
    ]
    if not reasons:
        return "all-assets-skipped"
    return sorted(reasons, key=_skip_rank)[0]


@dataclass
class RefreshGroupResult:
    """Outcome of one provider request (one ``(data_type, market, session)``)."""

    data_type: str
    market: str
    target_session: date | None
    asset_ids: tuple[str, ...]
    ok: bool = False
    downloads: int = 0
    inserted: int = 0
    updated: int = 0
    revisions: int = 0
    error: str = ""
    status: str = ""
    reason: str = ""
    skipped: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def refreshed_assets(self) -> tuple[str, ...]:
        """Assets the pipeline did not report as skipped (meaningful when ok)."""
        if not self.ok:
            return ()
        return tuple(asset for asset in self.asset_ids if asset not in self.skipped)

    def to_dict(self) -> dict[str, object]:
        return {
            "data_type": self.data_type,
            "market": self.market,
            "target_session": (self.target_session.isoformat()
                               if self.target_session is not None else None),
            "asset_ids": list(self.asset_ids),
            "ok": self.ok,
            "downloads": self.downloads,
            "inserted": self.inserted,
            "updated": self.updated,
            "revisions": self.revisions,
            "error": self.error,
            "status": self.status,
            "reason": self.reason,
            "skipped": dict(self.skipped),
            "warnings": list(self.warnings),
        }


@dataclass
class RefreshOutcome:
    """All refresh work of one estimate."""

    groups: tuple[RefreshGroupResult, ...] = ()
    requested: tuple[str, ...] = ()

    @property
    def downloads(self) -> int:
        return sum(group.downloads for group in self.groups)

    @property
    def ok(self) -> bool:
        return bool(self.requested) and all(group.ok for group in self.groups)

    @property
    def failed(self) -> tuple[RefreshGroupResult, ...]:
        return tuple(group for group in self.groups if not group.ok)

    @property
    def status(self) -> str:
        """``ok`` / ``failed`` / ``skipped`` for the whole cycle (H3-F1)."""
        if not self.groups:
            return "skipped"
        if self.ok:
            return "ok"
        if any(group.status != "skipped" for group in self.groups):
            return "failed"
        return "skipped"

    @property
    def reason(self) -> str:
        for group in self.groups:
            if not group.ok and group.reason:
                return group.reason
        return ""

    @property
    def refreshed(self) -> tuple[str, ...]:
        assets: list[str] = []
        for group in self.groups:
            assets.extend(group.refreshed_assets)
        return tuple(assets)

    def for_data_type(self, data_type: str) -> "RefreshOutcome":
        chosen = tuple(group for group in self.groups if group.data_type == data_type)
        requested: list[str] = []
        for group in chosen:
            requested.extend(group.asset_ids)
        return RefreshOutcome(groups=chosen, requested=tuple(sorted(set(requested))))

    def to_dict(self) -> dict[str, object]:
        return {
            "attempted": list(self.requested),
            "downloads": self.downloads,
            "ok": self.ok,
            "status": self.status,
            "reason": self.reason,
            "refreshed": list(self.refreshed),
            "failed": [group.to_dict() for group in self.failed],
            "groups": [group.to_dict() for group in self.groups],
        }


def _window(target_session: date | None, now: datetime,
            lookback_days: int) -> tuple[date, date]:
    end = target_session if target_session is not None else now.date()
    return end - timedelta(days=lookback_days), end


def _requested(groups) -> tuple[str, ...]:
    assets: list[str] = []
    for group in groups:
        assets.extend(group.asset_ids)
    return tuple(sorted(set(assets)))


def refresh_prices(groups, repository, *, provider=None, now,
                   lookback_days: int = REFRESH_LOOKBACK_DAYS) -> RefreshOutcome:
    """One :func:`price_pipeline.update_prices` call per price group."""
    if repository is None:
        return RefreshOutcome()
    if provider is None:
        provider = default_price_chain().as_price_provider()
    results: list[RefreshGroupResult] = []
    for group in groups:
        start, end = _window(group.target_session, now, lookback_days)
        result = RefreshGroupResult(
            data_type="daily_price",
            market=group.market,
            target_session=group.target_session,
            asset_ids=tuple(group.asset_ids),
        )
        try:
            outcome = price_pipeline.update_prices(
                PriceRequest(tickers=list(group.asset_ids), start=start, end=end),
                repository,
                provider=provider,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001 - 刷新失敗不得讓估值失敗
            result.error = _error_text(exc)
            result.status = "failed"
            result.reason = result.error
            result.skipped = {asset: result.error for asset in group.asset_ids}
        else:
            skipped = dict(getattr(outcome, "skipped", {}) or {})
            attempts = int(getattr(outcome, "downloads", 0) or 0)
            refreshed = [asset for asset in group.asset_ids if asset not in skipped]
            result.inserted = int(getattr(outcome, "inserted", 0) or 0)
            result.updated = int(getattr(outcome, "updated", 0) or 0)
            result.revisions = int(getattr(outcome, "revisions", 0) or 0)
            result.skipped = skipped
            result.warnings = list(getattr(outcome, "warnings", []) or [])
            if refreshed:
                # H3-F1: skipped tickers were counted as downloads by the
                # pipeline before it knew the answer; they must not inflate it.
                result.ok = True
                result.status = "ok"
                result.reason = ""
                result.downloads = max(
                    0, attempts - sum(1 for asset in group.asset_ids if asset in skipped))
            else:
                # A pipeline call that skipped every asset refreshed nothing.
                result.ok = False
                result.status = "skipped"
                result.reason = _skip_reason(skipped)
                result.downloads = 0
        results.append(result)
    return RefreshOutcome(groups=tuple(results), requested=_requested(groups))


def refresh_fx(groups, repository, *, provider=None, now,
               lookback_days: int = REFRESH_LOOKBACK_DAYS) -> RefreshOutcome:
    """One :func:`fx_pipeline.update_fx` call per FX group."""
    if repository is None:
        return RefreshOutcome()
    if provider is None:
        provider = default_fx_chain().as_fx_provider()
    results: list[RefreshGroupResult] = []
    for group in groups:
        start, end = _window(group.target_session, now, lookback_days)
        result = RefreshGroupResult(
            data_type="fx_rate",
            market=group.market,
            target_session=group.target_session,
            asset_ids=tuple(group.asset_ids),
        )
        try:
            outcome = fx_pipeline.update_fx(
                FxRequest(currencies=list(group.asset_ids), start=start, end=end),
                repository,
                provider=provider,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001 - 同上
            result.error = _error_text(exc)
            result.status = "failed"
            result.reason = result.error
            result.skipped = {asset: result.error for asset in group.asset_ids}
        else:
            skipped = dict(getattr(outcome, "skipped", {}) or {})
            attempts = int(getattr(outcome, "downloads", 0) or 0)
            refreshed = [asset for asset in group.asset_ids if asset not in skipped]
            result.inserted = int(getattr(outcome, "inserted", 0) or 0)
            result.updated = int(getattr(outcome, "updated", 0) or 0)
            result.revisions = int(getattr(outcome, "revisions", 0) or 0)
            result.skipped = skipped
            result.warnings = list(getattr(outcome, "warnings", []) or [])
            if refreshed:
                result.ok = True
                result.status = "ok"
                result.reason = ""
                result.downloads = max(
                    0, attempts - sum(1 for asset in group.asset_ids if asset in skipped))
            else:
                result.ok = False
                result.status = "skipped"
                result.reason = _skip_reason(skipped)
                result.downloads = 0
        results.append(result)
    return RefreshOutcome(groups=tuple(results), requested=_requested(groups))


def refresh_market_data(triggers, repository, *, now,
                        price_provider=None, fx_provider=None,
                        lookback_days: int = REFRESH_LOOKBACK_DAYS) -> RefreshOutcome:
    """Refresh everything the triggers ask for: prices first, then FX."""
    if repository is None:
        return RefreshOutcome()
    groups = refresh_gate.group(triggers)
    price_groups = tuple(group for group in groups if group.data_type == "daily_price")
    fx_groups = tuple(group for group in groups if group.data_type == "fx_rate")
    results: list[RefreshGroupResult] = []
    if price_groups:
        results.extend(refresh_prices(
            price_groups, repository, provider=price_provider, now=now,
            lookback_days=lookback_days).groups)
    if fx_groups:
        results.extend(refresh_fx(
            fx_groups, repository, provider=fx_provider, now=now,
            lookback_days=lookback_days).groups)
    requested: list[str] = []
    for group in results:
        requested.extend(group.asset_ids)
    return RefreshOutcome(groups=tuple(results), requested=tuple(sorted(set(requested))))


__all__ = [
    "REFRESH_LOOKBACK_DAYS",
    "RefreshGroupResult",
    "RefreshOutcome",
    "refresh_fx",
    "refresh_market_data",
    "refresh_prices",
]
