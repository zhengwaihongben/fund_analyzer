# -*- coding: utf-8 -*-
"""Extended-hours provider interface (Monitor-M2 M2-04 / M2-07).

The monitor talks to :class:`IntradayProvider` objects instead of module-level
vendor functions, so "this provider does not serve this session" is an explicit
``unavailable`` answer — never a silent empty result (ruling M2-E).

Retry (ruling M2-B) applies only to *transient* fetch failures (network, empty
response, 5xx class); argument/parse errors are not retried.  Every attempt is
observable: the returned ``attempts`` counts calls and an exhausted retry leaves
``error_kind="retry-exhausted"``.  Rate limiting (ruling M2-C) is a token bucket
with an injectable clock; being throttled is ``unavailable_reason="rate-limited"``,
never "no data" or ``last_known``.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol, Sequence

from fa.data.extended_hours_provider import (
    ERROR_KIND_NO_TICKERS,
    fetch_intraday_bars,
    provider_status,
)
from fa.data.providers import KIND_INTRADAY, ProviderCapability, require_capability
from fa.market.quotes import IntradayBar

PROVIDER_YAHOO = "yahoo"
ERROR_KIND_RETRY_EXHAUSTED = "retry-exhausted"
UNAVAILABLE_SESSION_PREFIX = "session-not-supported:"
UNAVAILABLE_RATE_LIMITED = "rate-limited"
UNAVAILABLE_NO_TICKERS = ERROR_KIND_NO_TICKERS


@dataclass(frozen=True)
class IntradayRequest:
    """One intraday fetch request (all instants aware UTC)."""

    tickers: tuple[str, ...]
    session_state: str
    as_of: datetime
    period: str = "5d"


@dataclass(frozen=True)
class IntradayFetch:
    """Result of one fetch: data, a limitation, or a hard error."""

    provider: str
    bars: tuple[IntradayBar, ...] = ()
    ok: bool = False
    unavailable: bool = False
    unavailable_reason: str = ""
    error: str = ""
    fetched_at: datetime | None = None
    attempts: int = 0
    error_kind: str = ""

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "bars": len(self.bars),
            "ok": self.ok,
            "unavailable": self.unavailable,
            "unavailable_reason": self.unavailable_reason,
            "error": self.error,
            "fetched_at": self.fetched_at.isoformat() if self.fetched_at else None,
            "attempts": self.attempts,
            "error_kind": self.error_kind,
        }


class IntradayProvider(Protocol):
    """Minimal contract the monitor depends on."""

    name: str
    capability: ProviderCapability

    def supports_session(self, session_state: str) -> bool: ...

    def fetch(self, request: IntradayRequest) -> IntradayFetch: ...


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retries: at most ``max_attempts`` calls and ≤ 1.5 s total wait."""

    max_attempts: int = 3
    backoff_seconds: tuple[float, ...] = (0.5, 1.0)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("RetryPolicy.max_attempts 必須 ≥ 1")
        if any(delay < 0 for delay in self.backoff_seconds):
            raise ValueError("RetryPolicy.backoff_seconds 不可為負")

    def delay_for(self, attempt: int) -> float:
        """Wait after failed ``attempt`` (1-based); the last retry does not wait."""
        if attempt - 1 < len(self.backoff_seconds):
            return self.backoff_seconds[attempt - 1]
        return self.backoff_seconds[-1] if self.backoff_seconds else 0.0

    @property
    def max_total_wait(self) -> float:
        return float(sum(self.backoff_seconds[: max(0, self.max_attempts - 1)]))


class RateLimiter:
    """Sliding-window limiter; the clock is injectable so tests never sleep."""

    def __init__(self, rate_per_minute: int, *, clock=time.monotonic,
                 window_seconds: float = 60.0) -> None:
        if rate_per_minute < 1:
            raise ValueError("RateLimiter.rate_per_minute 必須 ≥ 1")
        self.rate_per_minute = int(rate_per_minute)
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._stamps: deque[float] = deque()

    def acquire(self) -> bool:
        now = float(self._clock())
        while self._stamps and now - self._stamps[0] >= self.window_seconds:
            self._stamps.popleft()
        if len(self._stamps) >= self.rate_per_minute:
            return False
        self._stamps.append(now)
        return True


def _require_aware(instant: datetime, name: str) -> datetime:
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError(f"{name} 需要帶時區的時間（UTC）")
    return instant.astimezone(timezone.utc)


class YahooIntradayProvider:
    """yfinance adapter behind the :class:`IntradayProvider` contract."""

    name = PROVIDER_YAHOO

    def __init__(self, *, retry: RetryPolicy | None = None,
                 rate_limiter: RateLimiter | None = None,
                 sleep=None, fetch=None) -> None:
        self.capability = require_capability(PROVIDER_YAHOO, KIND_INTRADAY)
        self.retry = retry or RetryPolicy()
        self.rate_limiter = rate_limiter
        self._sleep = sleep or time.sleep
        self._fetch = fetch or fetch_intraday_bars

    def supports_session(self, session_state: str) -> bool:
        return str(session_state) in self.capability.session_states

    def _unavailable(self, reason: str, *, as_of: datetime,
                     error: str = "", kind: str = "") -> IntradayFetch:
        return IntradayFetch(
            provider=self.name,
            bars=(),
            ok=False,
            unavailable=True,
            unavailable_reason=reason,
            error=error,
            fetched_at=as_of,
            attempts=0,
            error_kind=kind,
        )

    def fetch(self, request: IntradayRequest) -> IntradayFetch:
        as_of = _require_aware(request.as_of, "as_of")
        tickers = tuple(str(t) for t in request.tickers if t)

        if not self.supports_session(request.session_state):
            # No ``kind`` on purpose: this answer predates 23/5 and its
            # ``provider_status`` ("unavailable") is part of the pre-event
            # snapshot digest verified in t7.  The 23/5 gated path in the
            # monitor builds its own IntradayFetch with
            # ``error_kind="session-not-supported"``, so the overnight/pause
            # answer stays identifiable without changing legacy payloads.
            return self._unavailable(
                f"{UNAVAILABLE_SESSION_PREFIX}{request.session_state}", as_of=as_of)

        if not tickers:
            # 仍要留下 provider 錯誤痕跡（M2-02），但對呼叫端是 unavailable。
            self._fetch((), fetched_at=as_of)
            return self._unavailable(UNAVAILABLE_NO_TICKERS, as_of=as_of,
                                     kind=UNAVAILABLE_NO_TICKERS)

        if self.rate_limiter is not None and not self.rate_limiter.acquire():
            return self._unavailable(UNAVAILABLE_RATE_LIMITED, as_of=as_of,
                                     kind=UNAVAILABLE_RATE_LIMITED)

        error = ""
        kind = ""
        for attempt in range(1, self.retry.max_attempts + 1):
            try:
                bars = self._fetch(tickers, fetched_at=as_of, period=request.period)
            except ValueError:
                raise
            except Exception as exc:  # noqa: BLE001 - 暫時性失敗才重試
                error = f"{type(exc).__name__}: {exc}"
                kind = "provider-error"
                bars = ()
            else:
                if bars:
                    return IntradayFetch(
                        provider=self.name,
                        bars=tuple(bars),
                        ok=True,
                        unavailable=False,
                        fetched_at=as_of,
                        attempts=attempt,
                    )
                status = provider_status(())
                error = status.get("error") or "provider 回傳空資料"
                kind = status.get("error_kind") or "provider-error"
                if kind == ERROR_KIND_NO_TICKERS:
                    return self._unavailable(UNAVAILABLE_NO_TICKERS, as_of=as_of,
                                             error=error, kind=kind)
            if attempt < self.retry.max_attempts:
                delay = self.retry.delay_for(attempt)
                if delay > 0:
                    self._sleep(delay)

        exhausted = self.retry.max_attempts
        return IntradayFetch(
            provider=self.name,
            bars=(),
            ok=False,
            unavailable=False,
            error=error or "provider 重試後仍無資料",
            fetched_at=as_of,
            attempts=exhausted,
            error_kind=ERROR_KIND_RETRY_EXHAUSTED,
        )


def session_is_supported(provider, session_state: str) -> bool:
    """Single predicate: does ``provider`` serve quotes for this session?

    ``YahooIntradayProvider.fetch`` answers exactly this question before it
    returns ``session-not-supported:<state>``, so callers (the monitor's
    ``session_quotes_supported`` flag, the GUI) derive from the same source
    instead of keeping a second copy of the state list.
    """
    supports = getattr(provider, "supports_session", None)
    if callable(supports):
        return bool(supports(session_state))
    capability = getattr(provider, "capability", None)
    declared = frozenset(getattr(capability, "session_states", ()) or ())
    return str(session_state) in declared


_PROVIDERS: dict[str, IntradayProvider] = {}
PROVIDER_ALPACA = "alpaca"


def get_intraday_provider(name: str = PROVIDER_YAHOO) -> IntradayProvider:
    """Return the shared provider (keeps the rate limiter state).

    ``alpaca`` 是 opt-in 的隔夜 provider（P6）：沒有 APCA key 時它仍可被建立，
    但 ``fetch()`` 會回 ``not-configured``，不會連網、也不會改變 yahoo 的預設
    地位。
    """
    key = str(name or PROVIDER_YAHOO)
    if key not in _PROVIDERS:
        if key == PROVIDER_ALPACA:
            from fa.data.alpaca_provider import AlpacaIntradayProvider

            _PROVIDERS[key] = AlpacaIntradayProvider()
            return _PROVIDERS[key]
        if key != PROVIDER_YAHOO:
            raise ValueError(f"未支援的 intraday provider（收到 {key}）")
        _PROVIDERS[key] = YahooIntradayProvider(
            rate_limiter=RateLimiter(60))
    return _PROVIDERS[key]


def supporting_intraday_providers(session_state: str, *,
                                  exclude: str | None = None) -> tuple[str, ...]:
    """Usable intraday providers whose capability declares ``session_state``.

    Derived from the registry (:func:`fa.data.providers.available_intraday_providers`
    + :func:`fa.data.providers.capabilities`), so a provider becomes selectable
    by declaring the session — no per-provider branch here.
    """
    from fa.data.providers import (
        KIND_INTRADAY,
        available_intraday_providers,
        capabilities,
    )

    out: list[str] = []
    for name in available_intraday_providers():
        if exclude is not None and name == exclude:
            continue
        capability = capabilities(name, KIND_INTRADAY)
        if capability is None:
            continue
        if session_state in frozenset(capability.session_states or ()):
            out.append(name)
    return tuple(out)


def select_session_provider(
    session_state: str,
    *,
    default: IntradayProvider | None = None,
    factory=None,
) -> tuple[IntradayProvider, bool]:
    """Pick the provider that can serve ``session_state``.

    Returns ``(provider, switched)``.  The default provider wins whenever it
    declares the session — that keeps the pre-23/5 and no-credential paths
    byte-identical.  Only when it does not does the selection fall through to
    the first registry provider that does (opt-in providers are registered
    only once configured).  When nobody declares it, the default is returned
    unchanged so callers degrade honestly instead of guessing.
    """
    preferred = default if default is not None else get_intraday_provider()
    if session_is_supported(preferred, session_state):
        return preferred, False
    build = factory or get_intraday_provider
    exclude = getattr(preferred, "name", None)
    for name in supporting_intraday_providers(session_state, exclude=exclude):
        try:
            candidate = build(name)
        except Exception:  # noqa: BLE001 - 建不起來就換下一個，不影響降級路徑
            continue
        if session_is_supported(candidate, session_state):
            return candidate, True
    return preferred, False


def reset_intraday_providers() -> None:
    """Drop cached providers (tests)."""
    _PROVIDERS.clear()


__all__ = [
    "ERROR_KIND_RETRY_EXHAUSTED",
    "IntradayFetch",
    "IntradayProvider",
    "IntradayRequest",
    "PROVIDER_ALPACA",
    "PROVIDER_YAHOO",
    "RateLimiter",
    "RetryPolicy",
    "UNAVAILABLE_NO_TICKERS",
    "UNAVAILABLE_RATE_LIMITED",
    "UNAVAILABLE_SESSION_PREFIX",
    "YahooIntradayProvider",
    "get_intraday_provider",
    "reset_intraday_providers",
    "select_session_provider",
    "session_is_supported",
    "supporting_intraday_providers",
]
