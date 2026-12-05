"""H3: the estimator downloads only when the gate says the data is stale.

Every test builds a private SQLite database under ``%TEMP%``; nothing here
touches the production file or the network.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from fa.analysis import nav_estimator
from fa.analysis.nav_estimator import estimate_qdii_nav
from fa.data import fx_pipeline, price_pipeline, refresh_gate
from fa.data.database.repository import Repository
from fa.data.fx_provider import FxBar, FxFetch
from fa.data.price_provider import PriceBar, PriceFetch
from fa.data.fx_pipeline import FxUpdateOutcome
from fa.models.market_data import AvailabilitySource, FxSeries, PricePoint, PriceSeries
from fa.utils.calendars import calendar_for

NOW = dt.datetime(2026, 12, 4, 23, 30, tzinfo=dt.timezone.utc)  # 2026-12-04 18:30 ET
# 固定「閘門時刻」而不是 datetime.now()。原本用真實時鐘，TARGET 每天都不同；
# 更糟的是跑到週末時 ``freshness.assess``（fa/data/freshness.py:446-451）會因為
# 「當地在市場時區不是交易日、且沒有隔夜 session 在跑」直接回
# ``not_expected:no-session``，於是十條刷新測試全部紅掉——那是測試對華爾街日曆的
# 隱性依賴，不是產品行為。固定在週五收盤後（ET 18:30：已過 90 分鐘 grace，
# 因而判 stale 而不是 delayed；FX bar 22:00Z 也已可見），TARGET 永遠是 2026-12-04。
TARGET = refresh_gate.expected_session_for("US", "daily_price", now=NOW)
if TARGET is None:  # pragma: no cover - only if the clock lands before any close
    TARGET = NOW.date() - dt.timedelta(days=3)


def _previous_session(day: dt.date) -> dt.date:
    return calendar_for("US").previous_trading_day(day)


def _sessions(count: int, *, ending: dt.date) -> list[dt.date]:
    out: list[dt.date] = []
    cursor = ending
    while len(out) < count:
        cursor = _previous_session(cursor)
        out.append(cursor)
    return sorted(out)


STALE_SESSIONS = _sessions(3, ending=TARGET)          # ends one session short of TARGET
FRESH_SESSIONS = STALE_SESSIONS + [TARGET]
EARLY_SESSIONS = STALE_SESSIONS[:2]


def _stamp(day: dt.date, hour: int = 21) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, 0, tzinfo=dt.timezone.utc)


def _price_series(ticker: str, days, *, close: float = 100.0, timed: bool = True) -> PriceSeries:
    points = []
    for index, day in enumerate(days):
        stamp = _stamp(day)
        points.append(PricePoint(
            price_date=day,
            close=close + index,
            market_timestamp=stamp if timed else None,
            available_at=stamp + dt.timedelta(minutes=15) if timed else None,
            availability_source=(AvailabilitySource.INFERRED if timed
                                 else AvailabilitySource.UNKNOWN),
            availability_note="test",
            fetched_at=stamp if timed else None,
            market="US",
            currency="USD",
            available_price_type="adjusted_close",
            used_price_type="adjusted_close",
            source="test",
        ))
    return PriceSeries(ticker=ticker, market="US", currency="USD", source="test", points=points)


def _fx_series(currency: str, days, *, rate: float = 7.0) -> FxSeries:
    points = []
    for day in days:
        stamp = _stamp(day, 22)
        points.append(PricePoint(
            price_date=day,
            close=rate,
            market_timestamp=stamp,
            available_at=stamp + dt.timedelta(minutes=15),
            availability_source=AvailabilitySource.INFERRED,
            availability_note="test",
            fetched_at=stamp,
            market="FX",
            currency="CNY",
            available_price_type="fx_close",
            used_price_type="fx_close",
            source="test",
        ))
    return FxSeries.from_bars(currency, points, source="test", base_currency="CNY")


def _price_fetch(ticker: str, day: dt.date, close: float = 101.0) -> PriceFetch:
    return PriceFetch(
        ticker=ticker,
        symbol=ticker,
        market="US",
        currency="USD",
        bars=[PriceBar(trading_date=day, close=close, market_timestamp=_stamp(day),
                       currency="USD", market="US", source="test")],
    )


def _fx_fetch(currency: str, day: dt.date, rate: float = 7.1) -> FxFetch:
    return FxFetch(currency=currency, symbol=currency,
                   bars=[FxBar(rate_date=day, rate=rate, market_timestamp=_stamp(day, 22),
                               source="test")],
                   direction_status="ok")


class RefreshCase(unittest.TestCase):
    price_days = STALE_SESSIONS
    fx_days = FRESH_SESSIONS
    timed_prices = True

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="h3nav_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.save = self.tmp / "000369"
        self.save.mkdir(parents=True)
        self._write_nav()
        self.repository = Repository(self.tmp / "fund.db")
        self.addCleanup(self.repository.close)
        self.repository.save_prices(_price_series("LLY", self.price_days, timed=self.timed_prices))
        self.repository.save_fx(_fx_series("USD", self.fx_days))
        self.portfolio = {
            "holdings": pd.DataFrame([
                {"ticker": "LLY", "name": "礼来", "weight": 0.5, "currency_hint": "USD",
                 "market": "US", "quarter": "2025Q1", "holding_date": "2025-03-31",
                 "disclosure_date": "2025-04-21", "asset_type": "equity"},
            ]),
            "quarters": ["2025Q1"],
            "quarter": "2025Q1",
            "holding_date": "2025-03-31",
            "disclosure_date": "2025-04-21",
            "source": "test",
            "cache_hit": False,
            "holdings_scope": "top10",
            "history_available": False,
        }
        self.price_calls: list[tuple[str, dt.date, dt.date]] = []
        self.fx_calls: list[tuple[str, dt.date, dt.date]] = []

    def _write_nav(self):
        # 只公布到 TARGET 的前一個交易日。目標交易日的官方淨值還沒公告，估算才
        # 真的需要價格，刷新閘門才有作用；若把 TARGET 的 NAV 也寫進來，
        # ``resolve_valuation_dates`` 會正確地短路成 ``up-to-date``（產品行為
        # 沒錯），本檔想驗的「下載決策」就永遠走不到。原本的 fixture 就是寫到
        # TARGET，所以 12 條全部停在 up-to-date 早退。
        # 另外要往後鋪足夠長的歷史：test_weekend/as_of 兩條回放要能只在
        # ``as_of`` 之前找到官方淨值，否則會退化成 no-nav。
        days = _sessions(20, ending=TARGET)
        pd.DataFrame({
            "Date": pd.to_datetime([day.isoformat() for day in days]),
            "NAV": [1.24 + index / 1000 for index in range(len(days))],
        }).to_csv(self.save / "000369_daily_nav.csv", index=False)

    def _price_provider(self, ticker, start, end):
        self.price_calls.append((ticker, start, end))
        return _price_fetch(ticker, TARGET)

    def _fx_provider(self, currency, start, end):
        self.fx_calls.append((currency, start, end))
        return _fx_fetch(currency, TARGET)

    def _run(self, *, as_of=None, refresh_data=None, price_provider=None,
             fx_provider=None, portfolio=None):
        provider = price_provider if price_provider is not None else self._price_provider
        fx_provider = fx_provider if fx_provider is not None else self._fx_provider
        moment = (mock.patch.object(nav_estimator, "_pit_moment", lambda _as_of: NOW)
                  if as_of is None else contextlib.nullcontext())
        with mock.patch.multiple(
            "fa.analysis.nav_estimator",
            fetch_qdii_holdings=mock.DEFAULT,
            fetch_holding_prices=mock.DEFAULT,
            fetch_fx_rates=mock.DEFAULT,
        ) as patched, moment, \
                mock.patch.object(price_pipeline, "fetch_price_bars", provider), \
                mock.patch.object(fx_pipeline, "fetch_fx_bars", fx_provider):
            patched["fetch_qdii_holdings"].return_value = portfolio or self.portfolio
            patched["fetch_holding_prices"].return_value = {}
            patched["fetch_fx_rates"].return_value = {}
            self.patched = patched
            return estimate_qdii_nav(
                "000369",
                self.save,
                as_of=as_of,
                repository=self.repository,
                refresh_data=refresh_data,
                write=False,
            )

    def _status(self, record, ticker="LLY"):
        return (record.get("price_status") or {}).get(ticker, {})


class DownloadDecisionTests(RefreshCase):
    def test_stale_database_triggers_download(self):
        record = self._run()
        self.assertEqual(len(self.price_calls), 1)
        self.assertEqual(self.price_calls[0][0], "LLY")
        self.assertEqual(self._status(record)["status"], "refreshed")
        self.assertEqual(self._status(record)["source"], "refreshed")
        self.assertGreater(record["refresh"]["outcome"]["downloads"], 0)

    def test_fresh_database_does_not_download(self):
        self.repository.save_prices(_price_series("LLY", FRESH_SESSIONS))
        record = self._run()
        self.assertEqual(self.price_calls, [])
        self.assertEqual(self._status(record)["status"], "fresh")
        self.assertEqual(record["refresh"]["trigger_actions"], {"LLY": "skip-fresh"})
        self.assertEqual(record["refresh"]["outcome"]["attempted"], [])

    def test_weekend_does_not_download(self):
        # A Saturday replay is already up to date: no estimate, no download.
        saturday = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.timezone.utc)  # 2026-11-28 is a Saturday
        self.assertNotIn(saturday.weekday(), (0, 1, 2, 3, 4))
        record = self._run(as_of=saturday, refresh_data=True)
        self.assertEqual(self.price_calls, [])
        self.assertEqual(self.fx_calls, [])
        self.assertEqual(record["status"], "up-to-date")
        self.assertNotIn("refresh", record)

    def test_refresh_disabled_keeps_legacy_behaviour(self):
        record = self._run(refresh_data=False)
        self.assertEqual(self.price_calls, [])
        self.assertEqual(self._status(record)["status"], "database")
        self.assertFalse(record["refresh"]["enabled"])

    def test_as_of_replay_does_not_refresh(self):
        replay = dt.datetime(2026, 11, 20, 12, 0, tzinfo=dt.timezone.utc)
        record = self._run(as_of=replay)
        self.assertEqual(self.price_calls, [])
        self.assertFalse((record.get("refresh") or {}).get("enabled", False))

    def test_untimed_series_is_refetched_and_flagged(self):
        # 舊契約（H3）：沒有時戳的舊列「不刷新」，理由是沒有出版證據就無從判斷
        # 新舊；副作用是那筆髒資料永遠留著、每次估算都被跳過。現行契約（untimed
        # 重抓，見 fa/analysis/nav_estimator.py:681-691、743-744）改成：仍然標成
        # ``untimed`` 讓使用者看到「證據不足」，同時把 ticker 排進重抓清單，讓
        # 下一次寫入補上 ``fetched_at``，閘門之後才判得動。``PricePoint`` 每列都
        # 蓋 ``fetched_at``，所以這條分支只能從 predicate 打進來。
        with mock.patch.object(nav_estimator, "_has_timestamps", lambda series: False):
            record = self._run()
        self.assertEqual(self._status(record)["status"], "untimed")
        self.assertEqual(self._status(record)["reason"], "no-availability-evidence")
        refetch = self.patched["fetch_holding_prices"]
        self.assertTrue(refetch.called, "untimed 的列必須排進重抓")
        self.assertIn("LLY", list(refetch.call_args.args[0]))


class RefreshOutcomeTests(RefreshCase):
    def test_refresh_uses_reread_series(self):
        record = self._run()
        stored = self.repository.load_prices("LLY")
        self.assertEqual(stored.points[-1].price_date, TARGET)
        self.assertEqual(self._status(record)["status"], "refreshed")
        self.assertEqual(record["refresh"]["triggers"][0]["state"], "stale")
        self.assertEqual(record["refresh"]["trigger_actions"], {"LLY": "refresh"})

    def test_refresh_appends_revision_only(self):
        before = list(self.repository.load_prices("LLY").points)
        record = self._run()
        after = list(self.repository.load_prices("LLY").points)
        self.assertEqual(after[:len(before)], before)
        self.assertEqual(len(after), len(before) + 1)
        self.assertEqual(after[-1].price_date, TARGET)
        self.assertGreaterEqual(record["refresh"]["outcome"]["downloads"], 1)

    def test_history_is_bitwise_stable(self):
        before = tuple((point.price_date, point.close, point.available_at, point.used_price_type)
                       for point in self.repository.load_prices("LLY").points)
        self._run(refresh_data=False)
        after = tuple((point.price_date, point.close, point.available_at, point.used_price_type)
                      for point in self.repository.load_prices("LLY").points)
        self.assertEqual(before, after)

    def test_refresh_failure_withholds_ticker(self):
        def boom(ticker, start, end):
            self.price_calls.append((ticker, start, end))
            raise RuntimeError("no network")

        record = self._run(price_provider=boom)
        status = self._status(record)
        self.assertEqual(status["status"], "stale-refresh-failed")
        self.assertIn("all-failed", status["reason"])
        outcome = record["refresh"]["outcome"]
        self.assertEqual(outcome["refreshed"], [])
        self.assertEqual(outcome["groups"][0]["skipped"], {"LLY": "exception:no-fallback+all-failed"})
        joined = " ".join(record.get("warnings") or [])
        self.assertIn("價格刷新失敗", joined)

    def test_provider_failure_does_not_retry(self):
        def boom(ticker, start, end):
            self.price_calls.append((ticker, start, end))
            raise RuntimeError("timeout")

        self._run(price_provider=boom)
        self.assertEqual(len(self.price_calls), 1)

    def test_refresh_failure_is_visible_per_holding(self):
        def boom(ticker, start, end):
            raise RuntimeError("rate limited")

        record = self._run(price_provider=boom)
        self.assertEqual(set(record["price_status"]), {"LLY"})
        entry = record["price_status"]["LLY"]
        self.assertEqual(set(entry), {"status", "market", "reason", "source"})
        self.assertEqual(entry["market"], "US")
        self.assertEqual(entry["source"], "database-stale")
        self.assertEqual(record["refresh"]["outcome"]["groups"][0]["market"], "US")


class FxRefreshTests(RefreshCase):
    def test_fx_not_needed_skips(self):
        record = self._run()
        self.assertEqual(self.fx_calls, [])
        fx_report = record["refresh"]["fx"]
        self.assertEqual(fx_report["needed"], [])
        self.assertFalse(fx_report["attempted"])
        self.assertEqual(fx_report["trigger_actions"], {"USD": "skip-fresh"})


class FxFailureTests(RefreshCase):
    fx_days = EARLY_SESSIONS

    def test_partial_success_price_ok_fx_failed(self):
        def boom(currency, start, end):
            self.fx_calls.append((currency, start, end))
            return _fx_fetch(currency, TARGET)

        with mock.patch.object(nav_estimator, "update_fx",
                               side_effect=RuntimeError("fx down")):
            record = self._run(fx_provider=boom)
        self.assertEqual(self._status(record)["status"], "refreshed")
        fx_report = record["refresh"]["fx"]
        self.assertFalse(fx_report["ok"])
        self.assertIn("fx down", fx_report["error"])
        joined = " ".join(record.get("warnings") or [])
        self.assertIn("匯率刷新失敗", joined)
        self.assertTrue(any(item.get("market") == "US" for item in record["refresh"]["outcome"]["groups"]))


if __name__ == "__main__":
    unittest.main()
