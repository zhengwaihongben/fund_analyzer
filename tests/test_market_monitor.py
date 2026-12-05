# -*- coding: utf-8 -*-
"""Market monitor payload tests (Monitor-M1 §5.5)."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from fa.analysis import market_monitor
from fa.data.fx_quote import (
    FX_RATE_DIRECTION,
    FxQuote,
    FxQuoteFetch,
    regular_close_instant,
)
from fa.data.intraday_provider import IntradayFetch
from fa.data.providers import KIND_FX, KIND_INTRADAY, require_capability
from fa.market.quotes import IntradayBar

UTC = dt.timezone.utc
FUND = "017436"
QUARTER_LABEL = "2026年3季度股票投资明细"


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


class _FakeFx:
    """FX provider stub: one reference point and one latest point per currency."""

    name = "fake-fx"
    capability = require_capability("yahoo", KIND_FX)

    def __init__(self, rates=None):
        # currency -> (reference_rate, latest_rate); latest None = reference only
        self._rates = dict(rates or {})

    def fetch(self, request):
        series = {}
        missing = []
        for currency in request.currencies:
            reference_rate, latest_rate = self._rates.get(currency, (7.0, 7.0))
            points = [
                FxQuote(
                    currency=currency,
                    symbol=f"{currency}=X",
                    rate=reference_rate,
                    market_timestamp=request.reference_time,
                    rate_date=request.reference_time.date(),
                    quote_type="fx_intraday",
                    provider=self.name,
                    quality_status="fresh",
                    quote_age_seconds=0,
                    direction=FX_RATE_DIRECTION,
                )
            ]
            if latest_rate is not None:
                points.append(
                    FxQuote(
                        currency=currency,
                        symbol=f"{currency}=X",
                        rate=latest_rate,
                        market_timestamp=request.as_of,
                        rate_date=request.as_of.date(),
                        quote_type="fx_intraday",
                        provider=self.name,
                        quality_status="fresh",
                        quote_age_seconds=0,
                        direction=FX_RATE_DIRECTION,
                    )
                )
            else:
                missing.append(currency)
            series[currency] = tuple(points)
        return FxQuoteFetch(provider=self.name, series=series, ok=True,
                            fetched_at=request.as_of, attempts=1,
                            missing=tuple(missing))


class _FakeProvider:
    """Provider stub: the monitor must not touch vendor module functions."""

    name = "yahoo"
    capability = require_capability("yahoo", KIND_INTRADAY)

    def __init__(self, bars):
        self._bars = bars

    def supports_session(self, session_state: str) -> bool:
        return session_state in self.capability.session_states

    def fetch(self, request):
        return IntradayFetch(
            provider=self.name, bars=tuple(self._bars), ok=bool(self._bars),
            fetched_at=request.as_of, attempts=1)


def _bar(ticker, *, end, close, session="REGULAR_SESSION"):
    ticker = ticker.upper()
    return IntradayBar(
        ticker=ticker,
        provider_symbol=ticker,
        start=end - dt.timedelta(minutes=1),
        end=end,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=1000,
        session_state=session,
        quote_type="minute_bar",
        provider="yfinance",
    )


class _MonitorCase(unittest.TestCase):
    rows = [
        ("NVDA", "NVIDIA", 50.0),
        ("MSFT", "Microsoft", 50.0),
    ]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.save_dir = Path(self._tmp.name)
        self.fx_rates = {}
        frame = pd.DataFrame(
            [
                {"StockCode": code, "Stock": name, "Weight": weight,
                 "Quarter": QUARTER_LABEL, "QuarterLabel": "2026Q3"}
                for code, name, weight in self.rows
            ]
        )
        frame.to_csv(self.save_dir / f"{FUND}_holdings_clean.csv",
                     index=False, encoding="utf-8-sig")
        self.bars = []
        self.closes = {}
        patches = [
            mock.patch.object(market_monitor, "get_intraday_provider",
                              side_effect=lambda: _FakeProvider(self.bars)),
            mock.patch.object(market_monitor, "get_fx_quote_provider",
                              side_effect=lambda *args, **kwargs: _FakeFx(self.fx_rates)),
            mock.patch.object(market_monitor, "fetch_daily_closes",
                              side_effect=lambda tickers, **kwargs: dict(self.closes)),
            mock.patch.object(market_monitor, "_nq_futures_return", return_value=1.0),
            mock.patch.object(market_monitor, "_yesterday_official_return", return_value=0.5),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _bars(self, tickers, **kwargs):
        return tuple(self.bars)

    def build(self, now, **kwargs):
        return market_monitor.build_market_monitor(FUND, self.save_dir, now=now, **kwargs)


class PayloadTests(_MonitorCase):
    def test_a_fresh_regular_session_reports_covered_average_and_contribution(self):
        now = utc(2026, 11, 25, 15, 0)
        self.bars = [
            _bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0),
            _bar("MSFT", end=utc(2026, 11, 25, 14, 59), close=99.5),
        ]
        self.closes = {
            "NVDA": (dt.date(2026, 11, 24), 100.0),
            "MSFT": (dt.date(2026, 11, 24), 100.0),
        }
        data = self.build(now)
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["session"]["session_state"], "REGULAR_SESSION")
        self.assertEqual(data["overall_quality"], "fresh")
        self.assertAlmostEqual(data["estimate_return"], 4.75, places=4)
        self.assertEqual(data["estimate_return"], data["covered_average_return"])
        self.assertAlmostEqual(data["known_nav_contribution"], 4.75, places=4)
        self.assertEqual(data["known_nav_contribution"], data["covered_weighted_return"])
        self.assertAlmostEqual(data["coverage_ratio"], 1.0, places=4)
        self.assertAlmostEqual(data["uncovered_weight"], 0.0, places=4)
        self.assertAlmostEqual(data["disclosed_weight"], 1.0, places=4)
        self.assertAlmostEqual(data["coverage_of_known"], 1.0, places=4)
        self.assertEqual(data["contribution_version"], "M3")
        self.assertEqual(data["coverage_basis"], "fund_total_weight")
        self.assertEqual(data["holdings"][0]["bucket"], "covered")
        self.assertEqual(data["holdings"][0]["currency"], "USD")
        self.assertEqual(data["snapshot"]["quote_count"], 2)
        self.assertIn(market_monitor.COVERED_AVERAGE_DISCLAIMER, data["messages"])
        first = data["holdings"][0]
        self.assertEqual(first["quote_time"], utc(2026, 11, 25, 14, 59))
        self.assertEqual(first["quote_age_seconds"], 60)
        self.assertEqual(first["quality_status"], "fresh")
        self.assertEqual(first["reference_date"], dt.date(2026, 11, 24))

    def test_a_partial_quote_set_lowers_coverage_and_says_so(self):
        now = utc(2026, 11, 25, 15, 0)
        self.bars = [_bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0)]
        self.closes = {"NVDA": (dt.date(2026, 11, 24), 100.0)}
        data = self.build(now)
        self.assertAlmostEqual(data["coverage_ratio"], 0.5, places=4)
        self.assertAlmostEqual(data["uncovered_weight"], 0.5, places=4)
        self.assertAlmostEqual(data["estimate_return"], 10.0, places=4)
        self.assertAlmostEqual(data["known_nav_contribution"], 5.0, places=4)
        self.assertAlmostEqual(data["disclosed_weight"], 1.0, places=4)
        self.assertAlmostEqual(data["coverage_of_known"], 0.5, places=4)
        self.assertTrue(any("僅" in message for message in data["messages"]))
        missing = [item for item in data["holdings"] if item["quote_time"] is None][0]
        self.assertEqual(missing["quality_status"], "missing")
        self.assertEqual(missing["status"], "数据缺失")

    def test_a_closed_session_is_last_known_and_never_flat(self):
        now = utc(2026, 12, 1, 1, 0)
        self.bars = [_bar("NVDA", end=utc(2026, 11, 30, 20, 59), close=110.0)]
        self.closes = {"NVDA": (dt.date(2026, 11, 28), 100.0)}
        data = self.build(now)
        self.assertEqual(data["session"]["session_state"], "CLOSED")
        self.assertEqual(data["overall_quality"], "last_known")
        self.assertEqual(data["holdings"][0]["quality_status"], "last_known")
        self.assertTrue(any("休市" in message for message in data["messages"]))
        joined = " ".join(data["messages"])
        self.assertNotIn("平盤", joined)
        self.assertNotIn("平盘", joined)

    def test_an_early_close_afternoon_is_early_close_and_refreshes_fast(self):
        now = utc(2026, 11, 27, 18, 30)
        self.bars = [_bar("NVDA", end=utc(2026, 11, 27, 18, 29), close=110.0)]
        self.closes = {"NVDA": (dt.date(2026, 11, 27), 100.0)}
        data = self.build(now)
        self.assertEqual(data["session"]["session_state"], "EARLY_CLOSE")
        self.assertEqual(data["session"]["refresh_interval_seconds"], 60)
        self.assertEqual(data["holdings"][0]["quality_status"], "fresh")
        self.assertNotEqual(data["holdings"][0]["quality_status"], "last_known")
        self.assertEqual(data["holdings"][0]["reference_date"], dt.date(2026, 11, 27))

    def test_a_calendar_year_outside_the_table_is_flagged(self):
        now = utc(2028, 1, 4, 15, 0)
        self.bars = [_bar("NVDA", end=utc(2028, 1, 4, 14, 59), close=110.0)]
        self.closes = {"NVDA": (dt.date(2026, 12, 31), 100.0)}
        data = self.build(now)
        self.assertEqual(data["session"]["session_state"], "UNKNOWN")
        self.assertEqual(data["overall_quality"], "last_known")
        self.assertTrue(any("calendar_coverage_unknown" in message
                            for message in data["messages"]))
        self.assertEqual(data["holdings"][0]["reference_type"], "last_completed_close")

    def test_a_provider_failure_is_reported_without_fake_numbers(self):
        now = utc(2026, 11, 25, 15, 0)
        self.bars = []
        with mock.patch.object(
            market_monitor,
            "provider_status",
            return_value={
                "provider": "yfinance",
                "ok": False,
                "error": "TimeoutError",
                "last_success_at": "2026-11-25T14:00:00+00:00",
                "quote_count": 0,
            },
        ):
            data = self.build(now)
        self.assertEqual(data["status"], "error")
        self.assertFalse(data["provider"]["ok"])
        self.assertIsNone(data["estimate_return"])
        self.assertIsNone(data["covered_average_return"])
        self.assertIsNone(data["known_nav_contribution"])
        joined = " ".join(data["messages"])
        self.assertIn("provider 失敗", joined)
        self.assertIn("yfinance", joined)
        self.assertIn("上次成功更新", joined)

    def test_a_close_newer_than_the_reference_date_is_not_used(self):
        now = utc(2026, 11, 25, 15, 0)
        self.bars = [_bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0)]
        self.closes = {"NVDA": (dt.date(2026, 11, 25), 108.0)}
        data = self.build(now)
        self.assertIsNone(data["holdings"][0]["reference_price"])
        self.assertIsNone(data["holdings"][0]["regular_price"])

    def test_the_legacy_keys_keep_the_old_meaning(self):
        now = utc(2026, 11, 25, 15, 0)
        self.bars = [
            _bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0),
            _bar("MSFT", end=utc(2026, 11, 25, 14, 59), close=99.5),
        ]
        self.closes = {
            "NVDA": (dt.date(2026, 11, 24), 100.0),
            "MSFT": (dt.date(2026, 11, 24), 100.0),
        }
        data = self.build(now)
        for key in (
            "estimate_return",
            "covered_weighted_return",
            "coverage_ratio",
            "yesterday_official_return",
            "nq_futures_return",
            "holdings",
        ):
            self.assertIn(key, data)
        self.assertAlmostEqual(data["covered_weighted_return"], 4.75, places=4)
        self.assertEqual(data["yesterday_official_return"], 0.5)
        self.assertEqual(data["nq_futures_return"], 1.0)
        self.assertIn("ticker", data["holdings"][0])
        self.assertIn("name", data["holdings"][0])
        self.assertIn("weight", data["holdings"][0])

    def test_missing_holdings_data_is_an_explicit_error(self):
        (self.save_dir / f"{FUND}_holdings_clean.csv").unlink()
        data = self.build(utc(2026, 11, 25, 15, 0))
        self.assertEqual(data["status"], "error")
        self.assertTrue(any("持倉" in message for message in data["messages"]))

    def test_a_naive_now_is_rejected(self):
        with self.assertRaises(ValueError):
            self.build(dt.datetime(2026, 11, 25, 15, 0))

    def test_unmapped_tickers_are_reported(self):
        frame = pd.DataFrame([
            {"StockCode": "AAPL", "Stock": "Apple", "Weight": 50.0,
             "Quarter": QUARTER_LABEL, "QuarterLabel": "2026Q3"},
            {"StockCode": "600519", "Stock": "Kweichow", "Weight": 10.0,
             "Quarter": QUARTER_LABEL, "QuarterLabel": "2026Q3"},
        ])
        frame.to_csv(self.save_dir / f"{FUND}_holdings_clean.csv",
                     index=False, encoding="utf-8-sig")
        now = utc(2026, 11, 25, 15, 0)
        self.bars = [_bar("AAPL", end=utc(2026, 11, 25, 14, 59), close=110.0)]
        self.closes = {"AAPL": (dt.date(2026, 11, 24), 100.0)}
        data = self.build(now)
        self.assertEqual(data["mapping"]["mapped"], 1)
        self.assertEqual(data["mapping"]["unmapped"], ["600519"])
        self.assertTrue(any("未映射" in message for message in data["messages"]))
        unmapped_item = [h for h in data["holdings"] if h["ticker"] == "600519"][0]
        self.assertEqual(unmapped_item["status"], "未映射（已排除）")
        self.assertEqual(unmapped_item["bucket"], "unsupported")
        self.assertEqual(unmapped_item["bucket_reason"], "unmapped_ticker")
        self.assertAlmostEqual(data["coverage_ratio"], 0.5, places=4)
        self.assertAlmostEqual(data["coverage_of_known"], 0.833333, places=4)
        self.assertAlmostEqual(data["unsupported_weight"], 0.1, places=4)

    def test_as_of_is_the_tz_aware_observation_instant(self):
        now = utc(2026, 11, 25, 15, 0)
        data = self.build(now)
        self.assertIn("as_of", data)
        self.assertEqual(data["as_of"], now.isoformat())
        parsed = dt.datetime.fromisoformat(data["as_of"])
        self.assertIsNotNone(parsed.tzinfo, "as_of must be tz-aware (M5-F)")
        self.assertEqual(parsed, now)

    def test_as_of_is_present_on_the_provider_failure_payload(self):
        now = utc(2026, 11, 25, 15, 0)
        with mock.patch.object(
            market_monitor,
            "provider_status",
            return_value={
                "provider": "yfinance",
                "ok": False,
                "error": "TimeoutError",
                "last_success_at": None,
                "quote_count": 0,
            },
        ):
            data = self.build(now)
        self.assertEqual(data["status"], "error")
        self.assertEqual(data["as_of"], now.isoformat())
        for key in ("status", "fund_code", "session", "snapshot", "provider",
                    "fx_provider", "mapping", "overall_quality", "messages",
                    "holdings", "coverage_ratio", "estimate_return",
                    "covered_average_return", "known_nav_contribution"):
            self.assertIn(key, data, "M5 must not shrink the M1-M4 payload")


class DegradedRoundValidityTests(_MonitorCase):
    """23/5: an unavailable empty round must never look like a valid snapshot."""

    def test_an_unavailable_session_never_produces_a_valid_snapshot(self):
        from fa.analysis import monitor_snapshot

        now = utc(2026, 12, 7, 2, 0)  # OVERNIGHT: the provider declares no quotes
        data = self.build(now)
        record = monitor_snapshot.snapshot_from_payload(data, snapshot_at=now)
        self.assertFalse(data["provider"]["ok"])
        self.assertTrue(data["provider"]["unavailable"])
        self.assertNotEqual(record["provider_status"], "ok")
        self.assertIs(record["is_valid"], False)

    def test_a_healthy_but_empty_round_is_not_valid_either(self):
        from fa.analysis import monitor_snapshot

        now = utc(2026, 11, 25, 15, 0)  # no bars: an empty but pre-event round
        data = self.build(now)
        record = monitor_snapshot.snapshot_from_payload(data, snapshot_at=now)
        self.assertIs(record["is_valid"], False)


class OvernightCapabilityGateTests(_MonitorCase):
    """23/5: the overnight book is a declared provider gap, not an empty result."""

    def test_the_overnight_session_is_never_fetched_and_says_so(self):
        now = utc(2026, 12, 7, 2, 0)  # 2026-12-06 21:00 ET: overnight opens
        calls = []

        class _RecordingProvider(_FakeProvider):
            def fetch(self, request):
                calls.append(request.session_state)
                return super().fetch(request)

        with mock.patch.object(market_monitor, "get_intraday_provider",
                               side_effect=lambda: _RecordingProvider([])):
            data = self.build(now)
        self.assertEqual(data["session"]["session_state"], "OVERNIGHT")
        self.assertIs(data["session_quotes_supported"], False)
        self.assertEqual(data["session_quotes_gap"], ["OVERNIGHT"])
        self.assertEqual(calls, [])
        self.assertIs(data["provider"]["unavailable"], True)
        self.assertEqual(data["provider"]["unavailable_reason"],
                         "session-not-supported:OVERNIGHT")
        self.assertTrue(any("OVERNIGHT" in message for message in data["messages"]))

    def test_pause_is_gated_by_the_same_predicate(self):
        now = utc(2026, 12, 8, 1, 30)  # 2026-12-07 20:30 ET: maintenance pause
        data = self.build(now)
        self.assertEqual(data["session"]["session_state"], "PAUSE")
        self.assertIs(data["session_quotes_supported"], False)
        self.assertIn("PAUSE", data["session_quotes_gap"])

    def test_the_gate_does_not_exist_before_2026_12_06(self):
        now = utc(2025, 6, 10, 1, 30)  # 2025-06-09 21:30 ET: still CLOSED then
        calls = []

        class _RecordingProvider(_FakeProvider):
            def fetch(self, request):
                calls.append(request.session_state)
                return super().fetch(request)

        with mock.patch.object(market_monitor, "get_intraday_provider",
                               side_effect=lambda: _RecordingProvider([])):
            data = self.build(now)
        self.assertEqual(data["session"]["session_state"], "CLOSED")
        self.assertTrue(data["session_quotes_supported"])
        self.assertEqual(data["session_quotes_gap"], [])
        self.assertEqual(calls, ["CLOSED"])  # legacy unconditional fetch


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
