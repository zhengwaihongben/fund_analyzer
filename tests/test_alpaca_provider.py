# -*- coding: utf-8 -*-
"""Alpaca 隔夜 provider（P6）的離線測試。

全部不打真網路：`FakeSession` 取代 `requests.Session`，`FakeResponse` 回可控的
狀態碼／body。測試要釘住的契約有四條：

1. 沒憑證 = ``not-configured``，而且**完全不連網**（fake session 一次都不能被
   呼叫）。
2. ``/bars`` 的請求永遠帶 ``feed=boats``，永遠不會帶隔夜 feed 值（那只是
   latest 端點的參數，對 /bars 會 400/422）。
3. 401 / 403 / 422 / 429 各自給得出可讀原因，不拋例外。
4. 沒有 bar 就是沒有 bar：不合成、不插值、不補前值。
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from fa.data import providers
from fa.data.alpaca_provider import (
    PROVIDER_NAME,
    AlpacaCredentials,
    AlpacaIntradayProvider,
    alpaca_capability,
    fetch_bars,
    parse_bar_time,
)
from fa.data.intraday_provider import (
    IntradayRequest,
    get_intraday_provider,
    reset_intraday_providers,
    session_is_supported,
)
from fa.data.providers import KIND_INTRADAY


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


def et_to_utc(day: str, wall: str) -> datetime:
    """美東壁鐘 → UTC（2026-12 是 EST = UTC-5）。"""
    from zoneinfo import ZoneInfo

    moment = datetime.fromisoformat(f"{day}T{wall}").replace(
        tzinfo=ZoneInfo("America/New_York"))
    return moment.astimezone(timezone.utc)


class FakeResponse:
    """最小可用的 ``requests.Response`` 替身。"""

    def __init__(self, status_code: int = 200, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("body 不是 JSON")
        return self._payload


class FakeSession:
    """記錄每一次呼叫；佇列空了就爆，用來證明「不該連網時真的沒連」。"""

    def __init__(self, responses=()) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({
            "url": url,
            "params": dict(params or {}),
            "headers": dict(headers or {}),
            "timeout": timeout,
        })
        if not self._responses:
            raise AssertionError(f"不預期的請求：{url} {params}")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def bars_payload(rows, next_page_token: str | None = None) -> dict:
    payload: dict = {"bars": {"AAPL": rows}}
    if next_page_token:
        payload["next_page_token"] = next_page_token
    return payload


def one_row(moment: datetime, close: float = 101.5) -> dict:
    return {
        "t": moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "o": 101.0, "h": 102.0, "l": 100.5, "c": close, "v": 1500, "n": 3, "vw": 101.4,
    }


class NotConfiguredTests(unittest.TestCase):
    def setUp(self) -> None:
        import fa.data.alpaca_provider as module

        self._module = module
        self._original = module.resolve_alpaca_credentials
        module.resolve_alpaca_credentials = lambda: ("", "", "none")
        self.addCleanup(setattr, module, "resolve_alpaca_credentials", self._original)

    def test_missing_credentials_is_not_configured_and_never_calls_network(self):
        session = FakeSession()  # 任何請求都會 AssertionError
        provider = AlpacaIntradayProvider(session=session)
        request = IntradayRequest(
            tickers=("AAPL",), session_state="OVERNIGHT",
            as_of=utc(2026, 12, 7, 2, 0), period="5d")

        result = provider.fetch(request)

        self.assertFalse(result.ok)
        self.assertTrue(result.unavailable)
        self.assertEqual(result.unavailable_reason, "not-configured")
        self.assertEqual(result.provider, "alpaca")
        self.assertEqual(session.calls, [], "沒有憑證時不得連網")

    def test_capability_is_not_registered_without_credentials(self):
        def resolve():
            return "", "", "none"

        import fa.config.user_config as user_config

        original_uc = user_config.resolve_alpaca_credentials
        user_config.resolve_alpaca_credentials = resolve
        self.addCleanup(setattr, user_config, "resolve_alpaca_credentials", original_uc)

        self.assertIsNone(providers.capabilities("alpaca", KIND_INTRADAY))
        self.assertFalse(session_is_supported("alpaca", "OVERNIGHT"))
        self.assertEqual(providers.source_priority(KIND_INTRADAY), ("yahoo",),
                         "yahoo 必須仍是預設")


class RequestContractTests(unittest.TestCase):
    def test_bars_request_always_uses_boats_feed(self):
        session = FakeSession([FakeResponse(payload=bars_payload([
            one_row(utc(2026, 12, 7, 2, 0))]))])
        result = fetch_bars(
            ["AAPL"], utc(2026, 12, 7, 0, 0), utc(2026, 12, 7, 4, 0),
            credentials=AlpacaCredentials("PK", "sec"), session=session)

        self.assertTrue(result.ok)
        call = session.calls[0]
        self.assertEqual(call["params"]["feed"], "boats")
        self.assertNotIn("overnight", [str(v).lower() for v in call["params"].values()])
        self.assertEqual(call["params"]["timeframe"], "1Min")
        self.assertEqual(call["params"]["adjustment"], "raw")
        self.assertEqual(call["headers"]["APCA-API-KEY-ID"], "PK")
        self.assertEqual(call["headers"]["APCA-API-SECRET-KEY"], "sec")

    def test_request_never_sends_overnight_for_other_feeds(self):
        session = FakeSession([FakeResponse(payload=bars_payload([]))])
        fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0), utc(2026, 12, 7, 4, 0),
                   credentials=AlpacaCredentials("PK", "sec"), session=session)
        self.assertEqual(len(session.calls), 1)


class ErrorMappingTests(unittest.TestCase):
    def _fetch(self, response):
        session = FakeSession([response])
        return fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                          utc(2026, 12, 7, 4, 0),
                          credentials=AlpacaCredentials("PK", "sec"), session=session)

    def test_401_html_body_is_an_auth_failure_not_a_crash(self):
        result = self._fetch(FakeResponse(
            401, None, "<html><body><h1>401 Authorization Required</h1></body></html>"))
        self.assertFalse(result.ok)
        self.assertEqual(result.unavailable_reason, "auth-failed:401")
        self.assertIn("401", result.error)

    def test_403_is_not_subscribed(self):
        result = self._fetch(FakeResponse(403, {"message": "forbidden"}, "forbidden"))
        self.assertEqual(result.unavailable_reason, "not-subscribed")

    def test_422_is_not_subscribed(self):
        result = self._fetch(FakeResponse(422, {"message": "subscription does not permit"},
                                          "subscription does not permit"))
        self.assertEqual(result.unavailable_reason, "not-subscribed")

    def test_429_is_rate_limited(self):
        result = self._fetch(FakeResponse(429, {"message": "slow down"}, "slow down"))
        self.assertEqual(result.unavailable_reason, "rate-limited:429")

    def test_transport_error_does_not_raise(self):
        import requests

        result = self._fetch(requests.ConnectionError("boom"))
        self.assertFalse(result.ok)
        self.assertEqual(result.unavailable_reason, "transport-error")


class NoSynthesisTests(unittest.TestCase):
    def test_empty_bars_are_not_turned_into_prices(self):
        session = FakeSession([FakeResponse(payload=bars_payload([]))])
        result = fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                            utc(2026, 12, 7, 4, 0),
                            credentials=AlpacaCredentials("PK", "sec"), session=session)
        self.assertFalse(result.ok)
        self.assertEqual(result.unavailable_reason, "no-bars")
        self.assertEqual(result.bars, ())

    def test_missing_close_is_dropped_not_forward_filled(self):
        rows = [{"t": "2026-12-07T02:00:00Z", "o": 1, "h": 1, "l": 1, "c": None, "v": 5}]
        session = FakeSession([FakeResponse(payload=bars_payload(rows))])
        result = fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                            utc(2026, 12, 7, 4, 0),
                            credentials=AlpacaCredentials("PK", "sec"), session=session)
        self.assertFalse(result.ok)
        self.assertEqual(result.unavailable_reason, "no-bars")


class TimestampTests(unittest.TestCase):
    def test_nanosecond_fraction_is_truncated_not_rounded(self):
        parsed = parse_bar_time("2026-12-07T02:00:00.123456789Z")
        self.assertEqual(parsed, utc(2026, 12, 7, 2, 0, 0, 123456))
        self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_six_digit_fraction_is_kept(self):
        parsed = parse_bar_time("2026-12-07T02:00:00.500000-05:00")
        self.assertEqual(parsed, utc(2026, 12, 7, 7, 0, 0, 500000))

    def test_naive_timestamp_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_bar_time("2026-12-07T02:00:00.123456789")


class BarMappingTests(unittest.TestCase):
    def test_bar_carries_ticker_session_state_and_provider(self):
        session = FakeSession([FakeResponse(payload=bars_payload([
            one_row(utc(2026, 12, 7, 2, 0))]))])
        result = fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                            utc(2026, 12, 7, 4, 0),
                            credentials=AlpacaCredentials("PK", "sec"), session=session)
        bar = result.bars[0]
        self.assertEqual(bar.ticker, "AAPL")
        self.assertEqual(bar.provider, "alpaca")
        self.assertEqual(bar.quote_type, "minute_bar")
        self.assertEqual(bar.session_state, "OVERNIGHT")
        self.assertEqual(bar.end - bar.start, timedelta(minutes=1))
        self.assertAlmostEqual(bar.close, 101.5)
        self.assertAlmostEqual(bar.volume, 1500.0)

    def test_last_overnight_bar_is_still_overnight(self):
        # 03:58 ET 的 1 分鐘 bar 結束於 03:59 ET，仍在 04:00 的隔夜邊界內。
        session = FakeSession([FakeResponse(payload=bars_payload([
            one_row(utc(2026, 12, 7, 8, 58))]))])
        result = fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                            utc(2026, 12, 7, 9, 30),
                            credentials=AlpacaCredentials("PK", "sec"), session=session)
        self.assertEqual(result.bars[0].session_state, "OVERNIGHT")

    def test_bar_ending_at_0400_et_is_pre_market(self):
        session = FakeSession([FakeResponse(payload=bars_payload([
            one_row(utc(2026, 12, 7, 8, 59))]))])
        result = fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                            utc(2026, 12, 7, 9, 30),
                            credentials=AlpacaCredentials("PK", "sec"), session=session)
        self.assertEqual(result.bars[0].session_state, "PRE_MARKET")


class PaginationTests(unittest.TestCase):
    def test_next_page_token_is_followed(self):
        first = FakeResponse(payload=bars_payload(
            [one_row(utc(2026, 12, 7, 2, 0))], next_page_token="page-2"))
        second = FakeResponse(payload=bars_payload([one_row(utc(2026, 12, 7, 3, 0))]))
        session = FakeSession([first, second])

        result = fetch_bars(["AAPL"], utc(2026, 12, 7, 0, 0),
                            utc(2026, 12, 7, 4, 0),
                            credentials=AlpacaCredentials("PK", "sec"), session=session)

        self.assertEqual(result.pages, 2)
        self.assertEqual(len(result.bars), 2)
        self.assertEqual(session.calls[1]["params"]["page_token"], "page-2")


class ProviderSurfaceTests(unittest.TestCase):
    def test_capability_declares_overnight(self):
        capability = alpaca_capability()
        self.assertIn("OVERNIGHT", capability.session_states)
        self.assertNotIn("PAUSE", capability.session_states,
                         "PAUSE 是交易所維護空窗，沒有來源能給報價")
        self.assertTrue(capability.auth_required)
        self.assertEqual(capability.provider, PROVIDER_NAME)

    def test_get_intraday_provider_returns_alpaca_but_keeps_yahoo_default(self):
        reset_intraday_providers()
        self.addCleanup(reset_intraday_providers)
        provider = get_intraday_provider("alpaca")
        self.assertEqual(provider.name, "alpaca")
        self.assertEqual(get_intraday_provider().name, "yahoo")

    def test_provider_surfaces_auth_failure_as_a_reason(self):
        session = FakeSession([FakeResponse(401, None, "<html>401</html>")])
        provider = AlpacaIntradayProvider(
            credentials=AlpacaCredentials("PK", "bad"), session=session)
        request = IntradayRequest(tickers=("AAPL",), session_state="OVERNIGHT",
                                  as_of=utc(2026, 12, 7, 2, 0), period="1d")
        result = provider.fetch(request)
        self.assertFalse(result.ok)
        self.assertTrue(result.unavailable)
        self.assertEqual(result.unavailable_reason, "auth-failed:401")
        self.assertIn("401", result.error)

    def test_fetch_with_configured_credentials_returns_bars(self):
        session = FakeSession([FakeResponse(payload=bars_payload([
            one_row(et_to_utc("2026-12-07", "02:00"))]))])
        provider = AlpacaIntradayProvider(
            credentials=AlpacaCredentials("PK", "sec"), session=session)
        request = IntradayRequest(tickers=("AAPL",), session_state="OVERNIGHT",
                                  as_of=utc(2026, 12, 7, 9, 0), period="1d")
        result = provider.fetch(request)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.bars), 1)
        self.assertEqual(session.calls[0]["params"]["start"], "2026-12-06T09:00:00Z")


if __name__ == "__main__":
    unittest.main()
