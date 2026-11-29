# -*- coding: utf-8 -*-
"""Monitor-M2 M2-07: retry policy and rate limiter (no sleeping in tests)."""
from __future__ import annotations

import datetime as dt
import unittest

from fa.data.intraday_provider import (
    ERROR_KIND_RETRY_EXHAUSTED,
    IntradayRequest,
    RateLimiter,
    RetryPolicy,
    YahooIntradayProvider,
)
from fa.market.quotes import IntradayBar

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 27, 14, 32, tzinfo=UTC)


def _bar() -> IntradayBar:
    stamp = dt.datetime(2026, 11, 27, 14, 31, tzinfo=UTC)
    return IntradayBar(
        ticker="AAPL", provider_symbol="AAPL", start=stamp - dt.timedelta(minutes=1),
        end=stamp, open=1.0, high=1.0, low=1.0, close=1.0, volume=1,
        session_state="REGULAR_SESSION", quote_type="minute_bar", provider="yahoo")


class _Sequence:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def __call__(self, tickers, *, fetched_at, period="5d"):
        self.calls += 1
        item = self.results.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class RetryTests(unittest.TestCase):
    def test_transient_failures_are_retried_to_the_limit(self) -> None:
        recorder = _Sequence([RuntimeError("net"), RuntimeError("net")])
        provider = YahooIntradayProvider(
            retry=RetryPolicy(max_attempts=2, backoff_seconds=(0.0,)),
            fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL",), "REGULAR_SESSION", NOW))
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.error_kind, ERROR_KIND_RETRY_EXHAUSTED)
        self.assertEqual(recorder.calls, 2)

    def test_the_second_attempt_can_succeed(self) -> None:
        recorder = _Sequence([RuntimeError("net"), (_bar(),)])
        provider = YahooIntradayProvider(
            retry=RetryPolicy(max_attempts=3, backoff_seconds=(0.0, 0.0)),
            fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL",), "REGULAR_SESSION", NOW))
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(result.bars), 1)

    def test_rate_limited_requests_do_not_reach_the_vendor(self) -> None:
        recorder = _Sequence([(_bar(),)])
        limiter = RateLimiter(1, clock=lambda: 1.0)
        limiter.acquire()
        provider = YahooIntradayProvider(rate_limiter=limiter, fetch=recorder)
        result = provider.fetch(IntradayRequest(("AAPL",), "REGULAR_SESSION", NOW))
        self.assertTrue(result.unavailable)
        self.assertEqual(result.unavailable_reason, "rate-limited")
        self.assertEqual(recorder.calls, 0)

    def test_policy_bounds_the_total_wait(self) -> None:
        policy = RetryPolicy()
        self.assertLessEqual(policy.max_total_wait, 1.5)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
