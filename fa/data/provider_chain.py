# -*- coding: utf-8 -*-
"""Primary -> fallback provider chain (H5-03).

The chain is deliberately boring: check compatibility, call, validate, and only
move on when the previous provider *failed*.  Staleness never triggers a
fallback (H5-E2) and a rejection never costs a download.  When nothing works the
outcome says so explicitly (``failed`` / ``rejected`` plus reasons) instead of
pretending an empty answer is success (H5-B2).
"""
from __future__ import annotations

import dataclasses
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Sequence

from fa.data import refresh_store
from fa.data.fx_provider import FxBar, FxFetch
from fa.data.price_provider import PriceBar, PriceFetch
from fa.data.provider_protocol import (
    CompatibilityReport,
    ProviderExpectation,
    ProviderRequest,
    ProviderResponse,
    ProviderSpec,
    as_utc,
    check_compatibility,
    validate_response,
)

#: Outcomes of one chain call.
CHAIN_STATUSES = ("ok", "stale", "fallback-ok", "failed", "rejected")
#: Outcomes of one provider attempt.
ATTEMPT_STATUSES = ("ok", "stale", "failed", "rejected")
#: Reasons that explain why no fallback was possible.
NO_FALLBACK_REASONS = ("no-fallback", "no-qualified-provider")


@dataclasses.dataclass(frozen=True)
class ProviderAttempt:
    """One provider's turn in the chain."""

    provider: str
    status: str
    code: str = ""
    detail: str = ""
    compatibility_ok: bool = True
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "status": self.status,
            "code": self.code,
            "detail": self.detail,
            "compatibility_ok": self.compatibility_ok,
            "duration_ms": round(float(self.duration_ms), 3),
        }


@dataclasses.dataclass(frozen=True)
class FetchOutcome:
    """The chain's answer for one request."""

    subject: str
    kind: str
    status: str
    provider: str = ""
    basis: str = ""
    fallback_used: bool = False
    attempts: tuple[ProviderAttempt, ...] = ()
    reasons: tuple[str, ...] = ()
    stale_sessions: int = 0
    response: ProviderResponse | None = None
    error_kind: str = ""

    @property
    def usable(self) -> bool:
        return self.status in ("ok", "fallback-ok", "stale")

    @property
    def fallback_reason(self) -> str:
        if not self.fallback_used or not self.attempts:
            return ""
        return f"fallback:{self.attempts[0].provider}->{self.provider}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "kind": self.kind,
            "status": self.status,
            "provider": self.provider,
            "basis": self.basis,
            "fallback_used": self.fallback_used,
            "fallback_reason": self.fallback_reason,
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "reasons": list(self.reasons),
            "stale_sessions": self.stale_sessions,
            "error_kind": self.error_kind,
            "response": self.response.to_dict() if self.response else None,
        }


def _error_text(outcome: FetchOutcome) -> str:
    kind = outcome.error_kind or outcome.status
    return f"{kind}:{'+'.join(outcome.reasons)}"


class ProviderChain:
    """Try providers in order until one returns usable data."""

    def __init__(self, providers: Iterable[Any], *,
                 expectation: ProviderExpectation | None = None) -> None:
        self._providers = tuple(providers)
        self._expectation = expectation
        self._last: FetchOutcome | None = None

    @property
    def providers(self) -> tuple[Any, ...]:
        return self._providers

    @property
    def expectation(self) -> ProviderExpectation | None:
        return self._expectation

    @property
    def kind(self) -> str:
        if self._expectation is not None and self._expectation.kind:
            return self._expectation.kind
        return self._providers[0].kind if self._providers else ""

    def log(self) -> tuple[dict[str, Any], ...]:
        """Attempts of the last call, oldest first."""
        if self._last is None:
            return ()
        return tuple(attempt.to_dict() for attempt in self._last.attempts)

    def fetch(self, request: ProviderRequest, *,
              now: datetime | None = None) -> FetchOutcome:
        moment = as_utc(now) or datetime.now(timezone.utc)
        attempts: list[ProviderAttempt] = []
        for index, provider in enumerate(self._providers):
            name = str(getattr(provider, "name", "") or "")
            spec = getattr(provider, "spec", None)
            report = (check_compatibility(spec, self._expectation)
                      if self._expectation is not None
                      else CompatibilityReport(ok=True))
            if spec is None or not report.ok:
                violations = report.violations or ("missing-spec",)
                attempts.append(ProviderAttempt(
                    name, "rejected", ";".join(violations), report.detail,
                    compatibility_ok=False))
                continue
            began = time.monotonic()
            try:
                response = provider.fetch(request)
            except Exception as exc:  # noqa: BLE001 - a provider failing is data
                attempts.append(ProviderAttempt(
                    name, "failed", "exception", f"{type(exc).__name__}: {exc}",
                    duration_ms=(time.monotonic() - began) * 1000.0))
                continue
            duration = (time.monotonic() - began) * 1000.0
            if not isinstance(response, ProviderResponse):
                attempts.append(ProviderAttempt(
                    name, "failed", "provider-contract",
                    f"回傳 {type(response).__name__}", duration_ms=duration))
                continue
            result = validate_response(response, spec, now=moment,
                                       target_sessions=request.target_sessions)
            if result.code == "stale-session":
                attempts.append(ProviderAttempt(
                    name, "stale", result.code, result.detail,
                    duration_ms=duration))
                return self._done(FetchOutcome(
                    subject=str(request.subject), kind=request.kind, status="stale",
                    provider=name, basis=response.basis, fallback_used=False,
                    attempts=tuple(attempts), reasons=("stale-session",),
                    stale_sessions=result.stale_sessions, response=response))
            if not result.ok:
                attempts.append(ProviderAttempt(
                    name, "failed", result.code, result.detail,
                    duration_ms=duration))
                continue
            attempts.append(ProviderAttempt(
                name, "ok", "ok", "", duration_ms=duration))
            return self._done(FetchOutcome(
                subject=str(request.subject), kind=request.kind,
                status="ok" if index == 0 else "fallback-ok",
                provider=name, basis=response.basis, fallback_used=index > 0,
                attempts=tuple(attempts), stale_sessions=result.stale_sessions,
                response=response))
        return self._done(self._exhausted(request, attempts))

    def _done(self, outcome: FetchOutcome) -> FetchOutcome:
        self._last = outcome
        return outcome

    def _exhausted(self, request: ProviderRequest,
                   attempts: Sequence[ProviderAttempt]) -> FetchOutcome:
        failed = [attempt for attempt in attempts if attempt.status == "failed"]
        rejected = [attempt for attempt in attempts if attempt.status == "rejected"]
        only_first_tried = len(attempts) <= 1 or all(
            attempt.status == "rejected" for attempt in attempts[1:])
        reasons: list[str] = []
        if only_first_tried:
            reasons.append("no-fallback")
        if failed:
            reasons.append("all-failed")
        if rejected:
            reasons.append("no-qualified-provider")
        status = "rejected" if rejected and not failed else "failed"
        error_kind = (failed[-1].code if failed
                      else (rejected[-1].code if rejected else "unknown"))
        return FetchOutcome(
            subject=str(request.subject), kind=request.kind, status=status,
            attempts=tuple(attempts), reasons=tuple(reasons),
            error_kind=error_kind)

    # ------------------------------------------------------------------ #
    # health
    # ------------------------------------------------------------------ #
    def record_health(self, conn: sqlite3.Connection, *,
                      now: datetime | None = None) -> int:
        """Persist the last call's per-provider result; returns rows written."""
        outcome = self._last
        if outcome is None:
            return 0
        moment = as_utc(now) or datetime.now(timezone.utc)
        stamp = moment.isoformat()
        written = 0
        for attempt in outcome.attempts:
            if attempt.status == "rejected":
                continue
            if attempt.status in ("ok", "stale"):
                refresh_store.upsert_provider_health(
                    conn, provider=attempt.provider, kind=self.kind,
                    health_state="ok", consecutive_failures=0,
                    last_success_at=stamp, last_failure_at=None,
                    last_error_code="")
            else:
                previous = self.load_health(conn, attempt.provider, self.kind) or {}
                failures = int(previous.get("consecutive_failures") or 0) + 1
                refresh_store.upsert_provider_health(
                    conn, provider=attempt.provider, kind=self.kind,
                    health_state="degraded", consecutive_failures=failures,
                    last_success_at=None, last_failure_at=stamp,
                    last_error_code=attempt.code, detail=attempt.detail)
            written += 1
        return written

    @staticmethod
    def load_health(conn: sqlite3.Connection, provider: str,
                    kind: str) -> dict[str, Any] | None:
        """Read one ``(provider, kind)`` row; ``None`` when absent."""
        try:
            row = conn.execute(
                "SELECT provider, kind, health_state, consecutive_failures,"
                " last_success_at, last_failure_at, last_error_code, detail,"
                " updated_at FROM provider_health"
                " WHERE provider = ? AND kind = ?", (provider, kind)).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        return {
            "provider": str(row[0]),
            "kind": str(row[1]),
            "health_state": str(row[2]),
            "consecutive_failures": int(row[3] or 0),
            "last_success_at": row[4],
            "last_failure_at": row[5],
            "last_error_code": str(row[6] or ""),
            "detail": str(row[7] or ""),
            "updated_at": row[8],
        }

    # ------------------------------------------------------------------ #
    # legacy projections
    # ------------------------------------------------------------------ #
    def as_price_provider(self) -> Callable[[str, date, date], PriceFetch]:
        """Project the chain onto the ``price_pipeline`` provider hook."""

        def fetch_price(ticker: str, start: date, end: date) -> PriceFetch:
            request = ProviderRequest(
                kind="price", subject=str(ticker), start=start, end=end,
                target_sessions=(end,), retrieved_at=datetime.now(timezone.utc))
            outcome = self.fetch(request)
            if not outcome.usable:
                return PriceFetch(ticker=str(ticker), error=_error_text(outcome))
            return _price_fetch(outcome, str(ticker))

        return fetch_price

    def as_fx_provider(self) -> Callable[[str, date, date], FxFetch]:
        """Project the chain onto the ``fx_pipeline`` provider hook.

        A fallback FX provider is refused outright (H5-D2): the persistence
        layer would label the bars with the primary provider's name, which is
        worse than failing.
        """

        def fetch_fx(currency: str, start: date, end: date) -> FxFetch:
            request = ProviderRequest(
                kind="fx", subject=str(currency), start=start, end=end,
                retrieved_at=datetime.now(timezone.utc))
            outcome = self.fetch(request)
            if outcome.fallback_used:
                return FxFetch(
                    currency=str(currency),
                    error=f"fallback-not-persistable:{outcome.provider}")
            if not outcome.usable:
                return FxFetch(currency=str(currency), error=_error_text(outcome))
            return _fx_fetch(outcome, str(currency))

        return fetch_fx


def _price_fetch(outcome: FetchOutcome, ticker: str) -> PriceFetch:
    response = outcome.response
    assert response is not None
    legacy = response.raw.get("legacy_fetch") if response.raw else None
    warnings = list(response.warnings)
    if outcome.status == "stale":
        warnings.append("provider-chain:stale")
    if isinstance(legacy, PriceFetch):
        return dataclasses.replace(
            legacy,
            provider=outcome.provider,
            fallback_used=outcome.fallback_used,
            fallback_reason=outcome.fallback_reason,
            warnings=list(legacy.warnings) + warnings)
    bars = [
        PriceBar(
            trading_date=bar["session"],
            close=float(bar["close"]),
            market_timestamp=bar["market_timestamp"],
            adj_close=(float(bar["adj_close"]) if bar.get("adj_close") is not None
                       else None),
            currency=str(bar.get("currency") or response.currency or ""),
            market=str(bar.get("market") or ""),
            source=outcome.provider,
        )
        for bar in response.bars
    ]
    return PriceFetch(
        ticker=ticker,
        symbol=ticker,
        market=str(bars[0].market if bars else ""),
        currency=response.currency,
        bars=bars,
        provider=outcome.provider,
        fallback_used=outcome.fallback_used,
        fallback_reason=outcome.fallback_reason,
        warnings=warnings,
    )


def _fx_fetch(outcome: FetchOutcome, currency: str) -> FxFetch:
    response = outcome.response
    assert response is not None
    bars = [
        FxBar(
            rate_date=bar["session"],
            rate=float(bar["rate"]),
            market_timestamp=bar["market_timestamp"],
            source=outcome.provider,
        )
        for bar in response.bars
    ]
    return FxFetch(currency=currency, symbol=currency, bars=bars)


__all__ = [
    "ATTEMPT_STATUSES",
    "CHAIN_STATUSES",
    "FetchOutcome",
    "NO_FALLBACK_REASONS",
    "ProviderAttempt",
    "ProviderChain",
]
