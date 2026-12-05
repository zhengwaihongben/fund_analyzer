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
from fa.data.providers import (
    INTRADAY_QUOTE_SESSIONS,
    KIND_FX,
    KIND_INTRADAY,
    ProviderCapability,
    require_capability,
)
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
            # P7 hermetic default: only the built-in feed is configured, so the
            # suite never depends on a developer's Alpaca credential.
            mock.patch("fa.data.providers.available_intraday_providers",
                       return_value=("yahoo",)),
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


class _DeclaredProvider:
    """A provider that declares the overnight session (P7)."""

    def __init__(self, name="alpaca", states=None, bars=()):
        self.name = name
        self.capability = ProviderCapability(
            provider=name, kind=KIND_INTRADAY,
            session_states=frozenset(states or INTRADAY_QUOTE_SESSIONS))
        self._bars = tuple(bars)
        self.sessions_seen = []

    def supports_session(self, session_state: str) -> bool:
        return session_state in self.capability.session_states

    def fetch(self, request):
        self.sessions_seen.append(request.session_state)
        return IntradayFetch(provider=self.name, bars=self._bars,
                             ok=bool(self._bars), fetched_at=request.as_of,
                             attempts=1)


class OvernightProviderSelectionTests(_MonitorCase):
    """P7: a configured overnight provider takes the session over."""

    def _switch_to(self, stub):
        patches = [
            mock.patch("fa.data.providers.available_intraday_providers",
                       return_value=("yahoo", stub.name)),
            mock.patch(
                "fa.data.providers.capabilities",
                side_effect=lambda name, kind: (
                    None if kind != KIND_INTRADAY else
                    {"yahoo": _FakeProvider.capability,
                     stub.name: stub.capability}.get(name))),
            mock.patch("fa.data.intraday_provider.get_intraday_provider",
                       side_effect=lambda name="yahoo": stub),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_without_a_credential_the_payload_keeps_the_degraded_path(self):
        data = self.build(utc(2026, 12, 7, 2, 0))
        self.assertEqual(data["session"]["session_state"], "OVERNIGHT")
        self.assertNotIn("session_quotes_provider", data)
        self.assertEqual(data["session_quotes_gap"], ["OVERNIGHT"])
        self.assertEqual(data["provider"]["provider"], "yfinance")
        self.assertEqual(data["provider"]["unavailable_reason"],
                         "session-not-supported:OVERNIGHT")
        self.assertEqual(data["holdings"][0]["provider"], "yfinance")

    def test_a_configured_overnight_provider_takes_the_session_over(self):
        now = utc(2026, 12, 7, 2, 0)
        stub = _DeclaredProvider(bars=[
            _bar("NVDA", end=utc(2026, 12, 7, 1, 59), close=110.0,
                 session="OVERNIGHT"),
        ])
        self._switch_to(stub)
        self.closes = {"NVDA": (dt.date(2026, 12, 4), 100.0)}
        data = self.build(now)

        self.assertEqual(data["session"]["session_state"], "OVERNIGHT")
        self.assertIs(data["session_quotes_supported"], True)
        self.assertEqual(data["session_quotes_gap"], [])
        self.assertEqual(data["session_quotes_provider"], "alpaca")
        self.assertEqual(data["provider"]["provider"], "alpaca")
        self.assertEqual(stub.sessions_seen, ["OVERNIGHT"])
        nvda = data["holdings"][0]
        self.assertEqual(nvda["provider"], "alpaca")
        self.assertEqual(nvda["post_price"], 110.0)
        missing = [h for h in data["holdings"] if h["ticker"] == "MSFT"][0]
        self.assertIsNone(missing["post_price"])  # never synthesised
        self.assertEqual(missing["quality_status"], "missing")
        self.assertTrue(any("alpaca" in message for message in data["messages"]))

    def test_the_choice_follows_the_registry_not_a_provider_name(self):
        now = utc(2026, 12, 7, 2, 0)
        stub = _DeclaredProvider(name="beta-feed", bars=[
            _bar("NVDA", end=utc(2026, 12, 7, 1, 59), close=110.0,
                 session="OVERNIGHT"),
        ])
        self._switch_to(stub)
        self.closes = {"NVDA": (dt.date(2026, 12, 4), 100.0)}
        data = self.build(now)
        self.assertEqual(data["session_quotes_provider"], "beta-feed")
        self.assertEqual(data["session_quotes_gap"], [])


class QuoteBasisTests(_MonitorCase):
    """P9: the settlement price only exists after the 16:00 closing cross."""

    def _regular_bars(self):
        self.bars = [
            _bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0),
            _bar("MSFT", end=utc(2026, 11, 25, 14, 59), close=99.5),
        ]
        self.closes = {
            "NVDA": (dt.date(2026, 11, 24), 100.0),
            "MSFT": (dt.date(2026, 11, 24), 90.0),
        }

    def test_a_live_quote_before_the_close_is_never_a_settlement_price(self):
        self._regular_bars()
        data = self.build(utc(2026, 11, 25, 15, 0))  # 10:00 ET
        row = data["holdings"][0]
        self.assertEqual(row["quote_basis"], "live")
        self.assertFalse(row["quote_basis_final"])
        self.assertFalse(row["quote_basis_usable"])
        self.assertIsNone(row["settlement_price"])
        self.assertEqual(row["post_price"], 110.0)  # 報價照樣顯示
        self.assertEqual(row["quote_basis_label"], "盘中(未定稿)")

    def test_after_the_close_the_same_bar_becomes_the_settlement_price(self):
        self._regular_bars()
        data = self.build(utc(2026, 11, 25, 21, 5))  # 16:05 ET
        row = data["holdings"][0]
        self.assertEqual(row["quote_basis"], "session-close")
        self.assertTrue(row["quote_basis_final"])
        self.assertTrue(row["quote_basis_usable"])
        self.assertEqual(row["settlement_price"], 110.0)

    def test_a_row_without_a_bar_says_unavailable_instead_of_borrowing_a_price(self):
        self._regular_bars()
        self.bars = self.bars[:1]  # MSFT 沒有 bar
        data = self.build(utc(2026, 11, 25, 21, 5))
        missing = [row for row in data["holdings"]
                   if row["ticker"] == "MSFT"][0]
        self.assertEqual(missing["quote_basis"], "unavailable")
        self.assertIsNone(missing["settlement_price"])


class OvernightSettlementTests(OvernightProviderSelectionTests):
    """P9/C3: an overnight bar is never the current trade date's settlement."""

    def test_the_overnight_bar_never_becomes_the_settlement_price(self):
        now = utc(2026, 12, 8, 2, 0)  # 2026-12-07 21:00 ET
        stub = _DeclaredProvider(bars=[
            _bar("NVDA", end=utc(2026, 12, 8, 1, 59), close=111.0,
                 session="OVERNIGHT"),
        ])
        self._switch_to(stub)
        self.closes = {"NVDA": (dt.date(2026, 12, 4), 100.0)}
        data = self.build(now)
        row = data["holdings"][0]
        self.assertEqual(data["session"]["session_state"], "OVERNIGHT")
        self.assertEqual(row["quote_basis"], "overnight")
        self.assertFalse(row["quote_basis_final"])
        self.assertFalse(row["quote_basis_usable"])
        self.assertIsNone(row["settlement_price"])
        self.assertIsNotNone(row["post_price"])  # 隔夜報價可以顯示
        self.assertEqual(row["quote_basis_label"], "隔夜(下一交易日)")


class MonitorRunRecordingTests(_MonitorCase):
    """P9/C5-C6: a run is recorded into the existing snapshot store."""

    def _recorder(self):
        from fa.analysis.monitor_run import RunRecorder
        from fa.data import quote_repository

        db_path = self.save_dir / "monitor_runs.db"
        self.db_path = db_path
        return RunRecorder(
            saver=lambda record: quote_repository.save_snapshot(record, db_path))

    def test_a_run_is_written_and_read_back_after_a_restart(self):
        self.bars = [
            _bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0),
            _bar("MSFT", end=utc(2026, 11, 25, 14, 59), close=99.5),
        ]
        self.closes = {
            "NVDA": (dt.date(2026, 11, 24), 100.0),
            "MSFT": (dt.date(2026, 11, 24), 90.0),
        }
        data = self.build(utc(2026, 11, 25, 21, 5), run_recorder=self._recorder())
        self.assertTrue(data["run"]["saved"])
        self.assertEqual(data["run"]["kind"], "post-market-monitor")
        self.assertEqual(data["run"]["session_state"], "POST_MARKET")
        self.assertTrue(data["run"]["run_id"].startswith("post-market-monitor:"))

        from fa.analysis.monitor_run import load_run

        stored = load_run(data["run"]["snapshot_id"], self.db_path)
        self.assertIsNotNone(stored)  # 從 DB 讀回（模擬重啟）
        self.assertEqual(stored["run_id"], data["run"]["run_id"])
        self.assertEqual(stored["quote_basis_counts"], {"session-close": 2})

    def test_the_payload_has_no_run_section_without_a_recorder(self):
        self.bars = [
            _bar("NVDA", end=utc(2026, 11, 25, 14, 59), close=110.0),
            _bar("MSFT", end=utc(2026, 11, 25, 14, 59), close=99.5),
        ]
        self.closes = {
            "NVDA": (dt.date(2026, 11, 24), 100.0),
            "MSFT": (dt.date(2026, 11, 24), 90.0),
        }
        data = self.build(utc(2026, 11, 25, 21, 5))
        self.assertNotIn("run", data)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
