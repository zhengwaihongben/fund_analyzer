# -*- coding: utf-8 -*-
"""Unified provider contract (H5-01).

A provider is described by what it can deliver (basis, adjustment, calendar,
precision) and every response is judged against that description before it is
allowed to become stored data.  Compatibility is checked *before* a provider is
called; response validation is checked *after* it answers.  Neither check writes
anything: the module is pure so the chain can be reasoned about and tested
without a database or a network.
"""
from __future__ import annotations

import dataclasses
import math
from datetime import date, datetime, timezone
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

#: Price bases a price provider may declare.
PRICE_BASES = ("close", "adjusted_close", "close+adj_close")
#: FX bases an FX provider may declare.
FX_BASES = ("rate",)
#: Every supported basis.
BASES = ("close", "adjusted_close", "close+adj_close", "rate")
#: Adjustment kinds.
ADJUSTMENTS = ("adjusted", "raw", "rate")
#: Response statuses.
RESPONSE_STATUSES = ("ok", "empty", "failed")
#: Supported frequencies (the refresh path is daily only).
FREQUENCIES = ("1d",)
#: Compatibility violation codes, in reporting order.
VIOLATION_CODES = (
    "kind-mismatch",
    "price-basis-mismatch",
    "currency-mismatch",
    "timezone-mismatch",
    "adjustment-mismatch",
    "trading-calendar-mismatch",
    "precision-insufficient",
    "field-semantics-mismatch",
)
#: Response validation codes.
VALIDATION_CODES = (
    "ok",
    "stale-session",
    "provider-failed",
    "no-bars",
    "missing-market-timestamp",
    "timestamp-without-timezone",
    "missing-available-at",
    "available-before-market",
    "market-timestamp-in-future",
    "invalid-price",
    "missing-currency",
    "missing-frequency",
    "basis-mismatch",
)
#: Validation codes that still yield usable data.
USABLE_CODES = ("ok", "stale-session")
#: Error kinds a provider may report on a failed response.  Mirrors
#: :data:`fa.data.provider_health.ERROR_KINDS`; kept local so this module
#: stays free of the health probe's sqlite/HTTP imports.  A kind outside this
#: table (including a differently cased spelling) is not trusted.
KNOWN_ERROR_KINDS = ("timeout", "network", "http", "invalid-json", "no-data",
                     "db-missing", "unknown")


@dataclasses.dataclass(frozen=True)
class ProviderSpec:
    """What one provider is able to deliver."""

    name: str
    kind: str
    price_basis: str
    currency: str | None
    timezone: str
    adjustment: str
    trading_calendar: str
    precision: int
    field_semantics: str

    def __post_init__(self) -> None:
        name = str(self.name or "").strip()
        if not name:
            raise ValueError("provider name 不得為空")
        if self.kind not in ("price", "fx"):
            raise ValueError(f"未知 provider kind：{self.kind!r}")
        if self.price_basis not in BASES:
            raise ValueError(f"未知 price_basis：{self.price_basis!r}")
        allowed = FX_BASES if self.kind == "fx" else PRICE_BASES
        if self.price_basis not in allowed:
            raise ValueError(
                f"{self.kind} provider 不支援 basis {self.price_basis!r}"
                f"（可用：{', '.join(allowed)}）"
            )
        if self.adjustment not in ADJUSTMENTS:
            raise ValueError(f"未知 adjustment：{self.adjustment!r}")
        if int(self.precision) < 0:
            raise ValueError("precision 不得為負")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "price_basis": self.price_basis,
            "currency": self.currency,
            "timezone": self.timezone,
            "adjustment": self.adjustment,
            "trading_calendar": self.trading_calendar,
            "precision": self.precision,
            "field_semantics": self.field_semantics,
        }


@dataclasses.dataclass(frozen=True)
class ProviderExpectation:
    """What the caller requires; empty fields are wildcards."""

    kind: str = ""
    price_basis: str = ""
    currency: str | None = None
    timezone: str = ""
    adjustment: str = ""
    trading_calendar: str = ""
    minimum_precision: int = 0
    field_semantics: str = ""


@dataclasses.dataclass(frozen=True)
class ProviderRequest:
    """One fetch request, shared by price and FX providers."""

    kind: str
    subject: str
    start: date
    end: date
    market: str = ""
    target_sessions: tuple[date, ...] = ()
    retrieved_at: datetime | None = None


@dataclasses.dataclass(frozen=True)
class ProviderResponse:
    """The canonical answer of any provider."""

    provider: str
    kind: str
    status: str
    subject: str = ""
    bars: tuple[Mapping[str, Any], ...] = ()
    market_timestamp: datetime | None = None
    available_at: datetime | None = None
    retrieved_at: datetime | None = None
    frequency: str = ""
    basis: str = ""
    currency: str = ""
    error: str = ""
    error_kind: str = ""
    warnings: tuple[str, ...] = ()
    raw: Mapping[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "kind": self.kind,
            "status": self.status,
            "subject": self.subject,
            "bars": [dict(bar) for bar in self.bars],
            "market_timestamp": _iso(self.market_timestamp),
            "available_at": _iso(self.available_at),
            "retrieved_at": _iso(self.retrieved_at),
            "frequency": self.frequency,
            "basis": self.basis,
            "currency": self.currency,
            "error": self.error,
            "error_kind": self.error_kind,
            "warnings": list(self.warnings),
            "raw": dict(self.raw),
        }


@dataclasses.dataclass(frozen=True)
class CompatibilityReport:
    """Whether a provider may be asked at all."""

    ok: bool
    violations: tuple[str, ...] = ()
    detail: str = ""


@dataclasses.dataclass(frozen=True)
class ValidationResult:
    """Whether an answer may be used, and how stale it is."""

    ok: bool
    code: str
    detail: str = ""
    stale_sessions: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "detail": self.detail,
            "stale_sessions": self.stale_sessions,
        }


@runtime_checkable
class MarketDataProvider(Protocol):
    """The only interface the chain depends on."""

    name: str
    kind: str
    spec: ProviderSpec

    def fetch(self, request: ProviderRequest) -> ProviderResponse:
        """Return one canonical response; raising means "this provider failed"."""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def as_utc(value: datetime | None) -> datetime | None:
    """Return ``value`` in UTC; naive stamps are assumed to already be UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def classify_error(text: str) -> str:
    """Map free-form provider error text onto the shared error kinds."""
    lowered = str(text or "").lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "timeout"
    if ("connection" in lowered or "network" in lowered or "socket" in lowered
            or "reset" in lowered):
        return "network"
    if "http" in lowered or "status 4" in lowered or "status 5" in lowered:
        return "http"
    if "json" in lowered:
        return "invalid-json"
    if "no data" in lowered or "no-data" in lowered or "no bars" in lowered:
        return "no-data"
    return "unknown"


def check_compatibility(spec: ProviderSpec,
                        expectation: ProviderExpectation) -> CompatibilityReport:
    """Compare a provider spec with what the caller needs.

    An empty expectation is a wildcard.  Violations are reported in
    :data:`VIOLATION_CODES` order so callers get a stable diagnostic.
    """
    violations: list[str] = []
    details: list[str] = []

    def add(code: str, message: str) -> None:
        violations.append(code)
        details.append(f"{code}: {message}")

    if expectation.kind and expectation.kind != spec.kind:
        add("kind-mismatch", f"need {expectation.kind}, provider is {spec.kind}")
    if expectation.price_basis and expectation.price_basis != spec.price_basis:
        add("price-basis-mismatch",
            f"need {expectation.price_basis}, provider gives {spec.price_basis}")
    if expectation.currency is not None and expectation.currency != spec.currency:
        add("currency-mismatch",
            f"need {expectation.currency or '-'}, provider gives {spec.currency or '-'}")
    if expectation.timezone and expectation.timezone != spec.timezone:
        add("timezone-mismatch",
            f"need {expectation.timezone}, provider gives {spec.timezone}")
    if expectation.adjustment and expectation.adjustment != spec.adjustment:
        add("adjustment-mismatch",
            f"need {expectation.adjustment}, provider gives {spec.adjustment}")
    if (expectation.trading_calendar
            and expectation.trading_calendar != spec.trading_calendar):
        add("trading-calendar-mismatch",
            f"need {expectation.trading_calendar}, provider gives {spec.trading_calendar}")
    if (int(expectation.minimum_precision) > 0
            and int(spec.precision) < int(expectation.minimum_precision)):
        add("precision-insufficient",
            f"need {expectation.minimum_precision}, provider gives {spec.precision}")
    if (expectation.field_semantics
            and expectation.field_semantics != spec.field_semantics):
        add("field-semantics-mismatch",
            f"need {expectation.field_semantics}, provider gives {spec.field_semantics}")
    return CompatibilityReport(
        ok=not violations,
        violations=tuple(violations),
        detail="; ".join(details),
    )


def _components(basis: str) -> set[str]:
    return {part.strip() for part in str(basis or "").split("+") if part.strip()}


def _price_key(spec: ProviderSpec) -> str:
    return "rate" if spec.price_basis == "rate" else "close"


def _positive(bar: Mapping[str, Any], key: str) -> tuple[bool, str]:
    try:
        number = float(bar.get(key))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False, f"missing {key}"
    if not math.isfinite(number):
        return False, f"non-finite {key}"
    if number <= 0:
        return False, f"non-positive {key}"
    return True, ""


def _bar_problem(spec: ProviderSpec, bar: Mapping[str, Any],
                 components: set[str]) -> tuple[str, str]:
    if not isinstance(bar.get("session"), date):
        return "no-bars", "bar has no session"
    key = _price_key(spec)
    ok, detail = _positive(bar, key)
    if not ok:
        return "invalid-price", detail
    adjusted = bar.get("adj_close")
    if "adj_close" in components and adjusted is None:
        return "basis-mismatch", "response claims adj_close but a bar has none"
    if adjusted is not None:
        ok, detail = _positive(bar, "adj_close")
        if not ok:
            return "invalid-price", detail
    return "", ""


def validate_response(response: ProviderResponse, spec: ProviderSpec, *,
                      now: datetime, target_sessions: Sequence[date] = ()
                      ) -> ValidationResult:
    """Judge one provider answer without trusting the provider.

    The checks follow the documented order: failure status, empty payload,
    frequency, price basis, currency, timestamps, then the individual bars.
    A response may declare a *subset* of the spec's basis (for example
    ``close`` when a bar carries no ``adj_close``); declaring a basis is only
    a promise that every bar backs it.  A usable answer that does not cover
    every requested session is reported as ``stale-session`` rather than
    rejected — staleness is a freshness question, not a contract violation.
    """
    moment = as_utc(now) or datetime.now(timezone.utc)
    if response.status == "failed":
        reported = str(response.error_kind or "").strip()
        code = reported if reported in KNOWN_ERROR_KINDS else "provider-failed"
        return ValidationResult(False, code,
                                response.error or f"provider failed ({code})")
    if response.status == "empty" or not response.bars:
        return ValidationResult(False, "no-bars", "provider returned no bars")

    if response.frequency not in FREQUENCIES:
        return ValidationResult(False, "missing-frequency",
                                f"frequency = {response.frequency!r}")
    components = _components(response.basis)
    if response.basis and not components <= _components(spec.price_basis):
        return ValidationResult(False, "basis-mismatch",
                                f"spec {spec.price_basis}, response {response.basis}")
    if spec.currency and not response.currency:
        return ValidationResult(False, "missing-currency",
                                f"spec needs {spec.currency}, response has none")

    stamp = response.market_timestamp
    if stamp is None:
        return ValidationResult(False, "missing-market-timestamp",
                                "response has no market timestamp")
    if stamp.tzinfo is None:
        return ValidationResult(False, "timestamp-without-timezone",
                                "market timestamp is naive")
    aware = as_utc(stamp)
    assert aware is not None
    available = response.available_at
    if available is None:
        return ValidationResult(False, "missing-available-at",
                                "response has no availability stamp")
    if available.tzinfo is None:
        return ValidationResult(False, "timestamp-without-timezone",
                                "available_at is naive")
    if as_utc(available) < aware:
        return ValidationResult(False, "available-before-market",
                                "available_at precedes the market timestamp")
    if aware > moment:
        return ValidationResult(False, "market-timestamp-in-future",
                                f"market timestamp {aware.isoformat()} is ahead of now")
    for bar in response.bars:
        code, problem = _bar_problem(spec, bar, components)
        if code:
            return ValidationResult(False, code, problem)

    sessions = [stamp for stamp in _sessions(response.bars)]
    wanted = sorted({day for day in target_sessions})
    if sessions and wanted:
        last = max(sessions)
        stale = [day for day in wanted if day > last]
        if stale:
            return ValidationResult(True, "stale-session",
                                    f"latest bar {last.isoformat()}, wanted "
                                    f"{wanted[-1].isoformat()}",
                                    stale_sessions=len(stale))
    return ValidationResult(True, "ok", "response accepted")


def _sessions(bars: Sequence[Mapping[str, Any]]) -> list[date]:
    out: list[date] = []
    for bar in bars:
        value = bar.get("session")
        if isinstance(value, date) and not isinstance(value, datetime):
            out.append(value)
    return out


__all__ = [
    "ADJUSTMENTS",
    "BASES",
    "CompatibilityReport",
    "FREQUENCIES",
    "FX_BASES",
    "KNOWN_ERROR_KINDS",
    "MarketDataProvider",
    "PRICE_BASES",
    "ProviderExpectation",
    "ProviderRequest",
    "ProviderResponse",
    "ProviderSpec",
    "RESPONSE_STATUSES",
    "USABLE_CODES",
    "VALIDATION_CODES",
    "VIOLATION_CODES",
    "ValidationResult",
    "as_utc",
    "check_compatibility",
    "classify_error",
    "validate_response",
]
