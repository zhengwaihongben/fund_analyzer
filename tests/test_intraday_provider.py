# -*- coding: utf-8 -*-
"""Monitor-M2 M2-04/M2-07: intraday provider interface and its unavailable answers."""
from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from fa.data import providers
from fa.data.intraday_provider import (
    IntradayFetch,
    IntradayRequest,
    RateLimiter,
    RetryPolicy,
    UNAVAILABLE_RATE_LIMITED,
    UNAVAILABLE_SESSION_PREFIX,
    YahooIntradayProvider,
    get_intraday_provider,
    select_session_provider,
    supporting_intraday_providers,
)
from fa.data.providers import KIND_INTRADAY, ProviderCapability
from fa.market.quotes import IntradayBar

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 27, 22, 0, tzinfo=UTC)


def _bar(ticker="AAPL", *, end=None, close=100.0) -> IntradayBar:
    stamp = end or dt.datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
    return IntradayBar(
        ticker=ticker, provider_symbol=ticker, start=stamp - dt.timedelta(minutes=1),
        end=stamp, open=close, high=close, low=close, close=close, volume=10,
        session_state="REGULAR_SESSION", quote_type="minute_bar", provider="yahoo")


class _Recorder:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def __call__(self, tickers, *, fetched_at, period="5d"):
        self.calls += 1
        item = self.results.pop(0) if self.results else ()
        if isinstance(item, BaseException):
            raise item
        return item


class IntradayProviderTests(unittest.TestCase):
    def test_an_unsupported_session_never_calls_the_vendor(self) -> None:
        recorder = _Recorder([(_bar(),)])
        provider = YahooIntradayProvider(fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL",), "CLOSED", NOW))
        self.assertFalse(result.ok)
        self.assertTrue(result.unavailable)
        self.assertEqual(result.unavailable_reason,
                         f"{UNAVAILABLE_SESSION_PREFIX}CLOSED")
        self.assertEqual(result.attempts, 0)
        self.assertEqual(result.bars, ())
        self.assertEqual(recorder.calls, 0)

    def test_a_supported_session_returns_bars(self) -> None:
        recorder = _Recorder([(_bar("AAPL"), _bar("MSFT"))])
        provider = YahooIntradayProvider(fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL", "MSFT"), "REGULAR_SESSION", NOW))
        self.assertTrue(result.ok)
        self.assertFalse(result.unavailable)
        self.assertEqual(len(result.bars), 2)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.fetched_at, NOW)

    def test_a_vendor_exception_is_an_error_not_unavailable(self) -> None:
        recorder = _Recorder([RuntimeError("boom"), RuntimeError("boom")])
        provider = YahooIntradayProvider(retry=RetryPolicy(max_attempts=2,
                                                           backoff_seconds=(0,)),
                                         fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL",), "REGULAR_SESSION", NOW))
        self.assertFalse(result.ok)
        self.assertFalse(result.unavailable)
        self.assertIn("boom", result.error)
        self.assertEqual(result.attempts, 2)

    def test_an_empty_request_is_unavailable_no_tickers(self) -> None:
        recorder = _Recorder([()])
        provider = YahooIntradayProvider(fetch=recorder)
        result = provider.fetch(IntradayRequest((), "REGULAR_SESSION", NOW))
        self.assertTrue(result.unavailable)
        self.assertEqual(result.unavailable_reason, "no-tickers")
        self.assertEqual(result.attempts, 0)

    def test_being_rate_limited_is_not_reported_as_no_data(self) -> None:
        recorder = _Recorder([(_bar(),)])
        limiter = RateLimiter(1, clock=lambda: 0.0)
        self.assertTrue(limiter.acquire())
        provider = YahooIntradayProvider(rate_limiter=limiter, fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL",), "REGULAR_SESSION", NOW))
        self.assertTrue(result.unavailable)
        self.assertEqual(result.unavailable_reason, UNAVAILABLE_RATE_LIMITED)
        self.assertFalse(result.ok)
        self.assertEqual(recorder.calls, 0)

    def test_the_shared_provider_supports_intraday_sessions(self) -> None:
        provider = get_intraday_provider()
        self.assertTrue(provider.supports_session("POST_MARKET"))
        self.assertTrue(provider.supports_session("EARLY_CLOSE"))
        self.assertFalse(provider.supports_session("HOLIDAY"))


class SessionSupportPredicateTests(unittest.TestCase):
    """One predicate decides support: the flag and ``fetch`` must never disagree."""

    def test_the_helper_matches_what_fetch_answers(self) -> None:
        from fa.data.intraday_provider import session_is_supported

        provider = get_intraday_provider()
        for state in ("PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET"):
            self.assertTrue(session_is_supported(provider, state), state)
        for state in ("OVERNIGHT", "PAUSE", "CLOSED", "HOLIDAY"):
            self.assertFalse(session_is_supported(provider, state), state)
            result = provider.fetch(IntradayRequest(("AAPL",), state, NOW))
            self.assertTrue(result.unavailable, state)
            self.assertEqual(result.unavailable_reason,
                             f"{UNAVAILABLE_SESSION_PREFIX}{state}")

    def test_a_capability_only_provider_still_answers(self) -> None:
        from fa.data.intraday_provider import session_is_supported
        from fa.data.providers import KIND_INTRADAY, ProviderCapability

        class _CapabilityOnly:
            capability = ProviderCapability(
                provider="future", kind=KIND_INTRADAY,
                session_states=frozenset({"REGULAR_SESSION", "OVERNIGHT"}))

        self.assertTrue(session_is_supported(_CapabilityOnly(), "OVERNIGHT"))
        self.assertFalse(session_is_supported(_CapabilityOnly(), "PAUSE"))


class _StubProvider:
    """Minimal ``IntradayProvider`` for selection tests (no network)."""

    def __init__(self, name: str, states, bars=()):
        self.name = name
        self.capability = ProviderCapability(
            provider=name, kind=KIND_INTRADAY,
            session_states=frozenset(states))
        self._bars = tuple(bars)
        self.sessions_seen: list[str] = []

    def supports_session(self, session_state: str) -> bool:
        return session_state in self.capability.session_states

    def fetch(self, request):
        self.sessions_seen.append(request.session_state)
        return IntradayFetch(provider=self.name, bars=self._bars, ok=True,
                             fetched_at=request.as_of, attempts=1)


def _stub_registry(monkeypatch, mapping):
    """Register ``name -> capability`` and build providers from the same map."""
    def _capabilities(name, kind):
        if kind != KIND_INTRADAY:
            return None
        return mapping.get(name)

    def _available():
        return tuple(mapping)

    monkeypatch.setattr(providers, "available_intraday_providers", _available)
    monkeypatch.setattr(providers, "capabilities", _capabilities)


def _stub_registry(monkeypatch, mapping):
    """Register ``name -> capability`` and build providers from the same map."""
    def _capabilities(name, kind):
        if kind != KIND_INTRADAY:
            return None
        return mapping.get(name)

    def _available():
        return tuple(mapping)

    monkeypatch.setattr(providers, "available_intraday_providers", _available)
    monkeypatch.setattr(providers, "capabilities", _capabilities)


class SelectSessionProviderTests(unittest.TestCase):
    """P7: provider choice is derived from capability + session support."""

    def test_the_default_wins_when_it_declares_the_session(self):
        default = _StubProvider("yahoo", {"REGULAR_SESSION"})
        alt = _StubProvider("beta-feed", {"REGULAR_SESSION", "OVERNIGHT"})
        built = []

        def factory(name):
            built.append(name)
            return alt

        chosen, switched = select_session_provider(
            "REGULAR_SESSION", default=default, factory=factory)
        self.assertIs(chosen, default)
        self.assertFalse(switched)
        self.assertEqual(built, [])  # nothing else was even constructed

    def test_a_configured_alternative_serves_the_unsupported_session(self):
        default = _StubProvider("yahoo", {"REGULAR_SESSION"})
        alt = _StubProvider("beta-feed", {"OVERNIGHT"})
        with mock.patch.object(
            providers, "available_intraday_providers",
            return_value=("yahoo", "beta-feed"),
        ), mock.patch.object(
            providers, "capabilities",
            side_effect=lambda name, kind: (
                None if kind != KIND_INTRADAY else
                {"yahoo": default.capability,
                 "beta-feed": alt.capability}.get(name)),
        ):
            chosen, switched = select_session_provider(
                "OVERNIGHT", default=default,
                factory=lambda name: alt)
        self.assertIs(chosen, alt)
        self.assertTrue(switched)

    def test_no_declaring_provider_keeps_the_default_and_degrades(self):
        default = _StubProvider("yahoo", {"REGULAR_SESSION"})
        other = _StubProvider("beta-feed", {"POST_MARKET"})
        with mock.patch.object(
            providers, "available_intraday_providers",
            return_value=("yahoo", "beta-feed"),
        ), mock.patch.object(
            providers, "capabilities",
            side_effect=lambda name, kind: (
                None if kind != KIND_INTRADAY else
                {"yahoo": default.capability,
                 "beta-feed": other.capability}.get(name)),
        ):
            chosen, switched = select_session_provider(
                "OVERNIGHT", default=default, factory=lambda name: other)
        self.assertIs(chosen, default)
        self.assertFalse(switched)

    def test_the_default_is_excluded_from_the_candidate_scan(self):
        default = _StubProvider("yahoo", set())
        with mock.patch.object(
            providers, "available_intraday_providers",
            return_value=("yahoo",),
        ), mock.patch.object(
            providers, "capabilities",
            side_effect=lambda name, kind: (
                None if kind != KIND_INTRADAY else default.capability),
        ):
            self.assertEqual(
                supporting_intraday_providers("OVERNIGHT", exclude="yahoo"), ())


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
