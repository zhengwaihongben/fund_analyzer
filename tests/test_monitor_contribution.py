# -*- coding: utf-8 -*-
"""Monitor contribution decomposition tests (Monitor-M3 M3-05…M3-08).

The worked example of the spec is reproduced verbatim: NVDA 30 % (+10 %),
MSFT 30 % (−5 %), ROP SW 20 % (+5 %, CHF 6.0→6.0), AAPL 10 % (bond table, no
quote), USD 7.0→7.2.  Expected: local 1.5, fx 1.714286, interaction 0.042857,
known 3.257143 and a covered average of 5.428572 — never the same number.

Monitor-M6 note: ROP SW trades on SIX, whose regular-session calendar is still
unverified (Europe is blocked, M6-D), so that row is bucketed ``missing`` with
reason ``calendar-unverified:SIX`` and contributes nothing to the coverage —
only NVDA and MSFT stay covered.
"""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fa.analysis import market_monitor
from fa.data.fx_quote import FX_RATE_DIRECTION, FxQuote, FxQuoteFetch
from fa.data.intraday_provider import IntradayFetch
from fa.data.providers import KIND_FX, KIND_INTRADAY, require_capability
from fa.market.quotes import IntradayBar

UTC = dt.timezone.utc
FUND = "017436"
EQUITY_TABLE = "2026年3季度股票投资明细"
BOND_TABLE = "2026年3季度债券投资明细"
REF_DAY = dt.date(2026, 11, 24)
NOW = dt.datetime(2026, 11, 25, 15, 0, tzinfo=UTC)

ROWS_MAIN = [
    ("NVDA", "NVIDIA", 30.0, EQUITY_TABLE),
    ("MSFT", "Microsoft", 30.0, EQUITY_TABLE),
    ("ROP SW", "Roper", 20.0, EQUITY_TABLE),
    ("AAPL", "Apple", 10.0, BOND_TABLE),
]
FX_MAIN = {"USD": (7.0, 7.2), "CHF": (6.0, 6.0)}


class _FakeIntraday:
    name = "yahoo"
    capability = require_capability("yahoo", KIND_INTRADAY)

    def __init__(self, bars):
        self._bars = tuple(bars)

    def supports_session(self, session_state: str) -> bool:
        return session_state in self.capability.session_states

    def fetch(self, request):
        return IntradayFetch(provider=self.name, bars=self._bars,
                             ok=bool(self._bars), fetched_at=request.as_of,
                             attempts=1)


class _FakeFx:
    name = "fake-fx"
    capability = require_capability("yahoo", KIND_FX)

    def __init__(self, rates):
        self._rates = dict(rates)

    def fetch(self, request):
        series = {}
        missing = []
        for currency in request.currencies:
            reference_rate, latest_rate = self._rates.get(currency, (7.0, 7.0))
            points = [_fx_point(currency, reference_rate, request.reference_time)]
            if latest_rate is None:
                missing.append(currency)
            else:
                points.append(_fx_point(currency, latest_rate, request.as_of))
            series[currency] = tuple(points)
        return FxQuoteFetch(provider=self.name, series=series, ok=True,
                            fetched_at=request.as_of, attempts=1,
                            missing=tuple(missing))


def _fx_point(currency, rate, moment):
    return FxQuote(
        currency=currency, symbol=f"{currency}=X", rate=rate,
        market_timestamp=moment, rate_date=moment.date(),
        quote_type="fx_intraday", provider="fake-fx", quality_status="fresh",
        quote_age_seconds=0, direction=FX_RATE_DIRECTION)


def _bar(ticker, *, end, close):
    ticker = ticker.upper()
    return IntradayBar(
        ticker=ticker, provider_symbol=ticker,
        start=end - dt.timedelta(minutes=1), end=end,
        open=close, high=close, low=close, close=close, volume=1000,
        session_state="REGULAR_SESSION", quote_type="minute_bar",
        provider="yfinance")


class _MonitorFixture(unittest.TestCase):
    rows = ROWS_MAIN
    fx = FX_MAIN

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.save_dir = Path(self._tmp.name)
        self.write_holdings(self.rows)
        self.bars = [
            _bar("NVDA", end=dt.datetime(2026, 11, 25, 14, 59, tzinfo=UTC), close=110.0),
            _bar("MSFT", end=dt.datetime(2026, 11, 25, 14, 59, tzinfo=UTC), close=190.0),
            _bar("ROP.SW", end=dt.datetime(2026, 11, 25, 14, 59, tzinfo=UTC), close=105.0),
        ]
        self.closes = {
            "NVDA": (REF_DAY, 100.0),
            "MSFT": (REF_DAY, 200.0),
            "ROP.SW": (REF_DAY, 100.0),
        }
        patches = [
            mock.patch.object(market_monitor, "get_intraday_provider",
                              side_effect=lambda: _FakeIntraday(self.bars)),
            mock.patch.object(market_monitor, "get_fx_quote_provider",
                              side_effect=lambda *a, **k: _FakeFx(self.fx)),
            mock.patch.object(market_monitor, "fetch_daily_closes",
                              side_effect=lambda tickers, **kwargs: dict(self.closes)),
            mock.patch.object(market_monitor, "_nq_futures_return", return_value=1.0),
            mock.patch.object(market_monitor, "_yesterday_official_return", return_value=0.5),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def write_holdings(self, rows):
        header = "StockCode,Stock,Weight,Quarter,QuarterLabel\n"
        body = "".join(
            f"{code},{name},{weight},{quarter},2026Q3\n"
            for code, name, weight, quarter in rows)
        (self.save_dir / f"{FUND}_holdings_clean.csv").write_text(
            header + body, encoding="utf-8-sig")

    def build(self, now=NOW):
        return market_monitor.build_market_monitor(FUND, self.save_dir, now=now)

    @staticmethod
    def by_ticker(data):
        return {item["ticker"]: item for item in data["holdings"]}


class DecompositionTests(_MonitorFixture):
    def test_the_three_parts_add_up_to_the_known_contribution(self):
        data = self.build()
        known = data["known_nav_contribution"]
        parts = (data["local_contribution"] + data["fx_contribution"]
                 + data["interaction_contribution"])
        self.assertAlmostEqual(known, parts, places=6)

    def test_the_worked_example_numbers_match_the_spec(self):
        data = self.build()
        self.assertAlmostEqual(data["local_contribution"], 1.5, places=6)
        self.assertAlmostEqual(data["fx_contribution"], 1.7142857, places=4)
        self.assertAlmostEqual(data["interaction_contribution"], 0.0428571, places=6)
        self.assertAlmostEqual(data["known_nav_contribution"], 3.257143, places=4)
        self.assertAlmostEqual(data["covered_average_return"], 5.428572, places=4)

    def test_the_covered_average_is_not_the_known_contribution(self):
        data = self.build()
        self.assertNotAlmostEqual(data["known_nav_contribution"],
                                  data["covered_average_return"], places=2)
        self.assertAlmostEqual(
            data["covered_average_return"],
            data["known_nav_contribution"] / data["coverage_ratio"], places=6)
        self.assertEqual(data["estimate_return"], data["covered_average_return"])

    def test_every_covered_row_reports_local_fx_and_cny_changes(self):
        data = self.build()
        covered = [item for item in data["holdings"] if item["bucket"] == "covered"]
        self.assertEqual(len(covered), 2)
        for item in covered:
            for key in ("local_change", "fx_change", "cny_change", "nav_contribution"):
                self.assertIsNotNone(item[key], (item["ticker"], key))
            expected = ((1 + item["local_change"] / 100.0)
                        * (1 + item["fx_change"] / 100.0) - 1.0)
            self.assertAlmostEqual(item["cny_change"] / 100.0, expected, places=12)

    def test_the_cross_term_is_really_accumulated(self):
        data = self.build()
        self.assertGreater(abs(data["interaction_contribution"]), 0.0)
        self.assertAlmostEqual(
            data["known_nav_contribution"],
            (data["local_contribution"] + data["fx_contribution"]
             + data["interaction_contribution"]), places=6)

    def test_the_row_currency_and_market_come_from_the_holding(self):
        row = self.by_ticker(self.build())["ROP SW"]
        self.assertEqual(row["currency"], "CHF")
        self.assertEqual(row["market"], "SIX")
        self.assertEqual(row["fx_change"], 0.0)
        self.assertIsNone(row["local_change"])
        self.assertEqual(row["bucket"], "missing")
        self.assertEqual(row["bucket_reason"], "calendar-unverified:SIX")


class BucketTests(_MonitorFixture):
    def test_the_five_buckets_sum_to_one(self):
        data = self.build()
        weights = data["weights"]
        for bucket in ("covered", "stale", "missing", "unsupported", "undisclosed"):
            self.assertIn(bucket, weights)
            self.assertIsNotNone(weights[bucket])
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=4)

    def test_the_aliases_are_present(self):
        data = self.build()
        for key in ("covered_weight", "stale_weight", "missing_weight",
                    "unsupported_weight", "undisclosed_weight"):
            self.assertIsNotNone(data[key], key)

    def test_an_unsupported_holding_keeps_its_weight(self):
        data = self.build()
        row = self.by_ticker(data)["AAPL"]
        self.assertEqual(row["bucket"], "unsupported")
        self.assertIn("unsupported_asset_type", row["bucket_reason"])
        self.assertEqual(row["weight"], 10.0)
        self.assertIsNone(row["nav_contribution"])
        self.assertAlmostEqual(data["weights"]["unsupported"], 0.1, places=6)

    def test_the_undisclosed_weight_is_the_remainder_of_the_fund(self):
        data = self.build()
        self.assertAlmostEqual(data["disclosed_weight"], 0.9, places=6)
        self.assertAlmostEqual(data["undisclosed_weight"], 0.1, places=6)
        self.assertAlmostEqual(data["weights"]["undisclosed"], 0.1, places=6)

    def test_a_stale_quote_is_not_covered(self):
        self.bars = [
            _bar("NVDA", end=dt.datetime(2026, 11, 25, 14, 50, tzinfo=UTC), close=110.0),
        ]
        self.fx = {"USD": (7.0, 7.0), "CHF": (6.0, 6.0)}
        data = self.build()
        nvda = self.by_ticker(data)["NVDA"]
        self.assertEqual(nvda["bucket"], "stale")
        self.assertNotEqual(nvda["bucket"], "covered")
        self.assertAlmostEqual(data["weights"]["stale"], 0.3, places=6)

    def test_every_non_empty_bucket_is_mentioned_in_the_messages(self):
        data = self.build()
        joined = " ".join(data["messages"])
        self.assertIn("未支援資產", joined)
        self.assertIn("未揭露", joined)


class CoverageTests(_MonitorFixture):
    def test_the_coverage_denominator_is_the_fund_total_weight(self):
        data = self.build()
        self.assertAlmostEqual(data["covered_weight"], 0.6, places=6)
        self.assertAlmostEqual(data["coverage_ratio"], 0.6, places=6)
        self.assertAlmostEqual(data["uncovered_weight"], 0.4, places=6)
        self.assertEqual(data["coverage_basis"], "fund_total_weight")

    def test_total_weight_still_means_the_disclosed_sum(self):
        data = self.build()
        self.assertAlmostEqual(data["total_weight"], 0.9, places=6)

    def test_coverage_of_known_keeps_the_old_basis(self):
        data = self.build()
        self.assertAlmostEqual(data["coverage_of_known"], 0.6666667, places=5)

    def test_the_payload_declares_the_contribution_version(self):
        data = self.build()
        self.assertEqual(data["contribution_version"], "M3")
        self.assertEqual(data["holdings_scope"], "top10")
        self.assertEqual(data["scope_source"], "inferred-count")


class MissingFxTests(_MonitorFixture):
    def setUp(self):
        super().setUp()
        self.fx = {"USD": (7.0, None), "CHF": (6.0, None)}
        self.rows = [
            ("NVDA", "NVIDIA", 50.0, EQUITY_TABLE),
            ("MSFT", "Microsoft", 50.0, EQUITY_TABLE),
        ]
        self.write_holdings(self.rows)
        self.bars = [
            _bar("NVDA", end=dt.datetime(2026, 11, 25, 14, 59, tzinfo=UTC), close=110.0),
            _bar("MSFT", end=dt.datetime(2026, 11, 25, 14, 59, tzinfo=UTC), close=190.0),
        ]

    def test_a_missing_rate_is_none_and_never_zero(self):
        data = self.build()
        for item in data["holdings"]:
            self.assertIsNone(item["fx_change"], item["ticker"])
            self.assertIsNone(item["nav_contribution"], item["ticker"])
            self.assertIsNone(item["cny_change"], item["ticker"])

    def test_a_missing_rate_leaves_nothing_covered(self):
        data = self.build()
        self.assertEqual(data["coverage_ratio"], 0.0)
        self.assertAlmostEqual(data["uncovered_weight"], 1.0, places=6)
        self.assertIsNone(data["known_nav_contribution"])
        self.assertIsNone(data["covered_average_return"])
        self.assertIsNone(data["estimate_return"])
        self.assertIsNone(data["coverage_of_known"])


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
