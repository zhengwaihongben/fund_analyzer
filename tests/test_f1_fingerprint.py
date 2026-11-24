# -*- coding: utf-8 -*-
"""F1-5 — the momentum fingerprint must hash the engine's own observations.

Most tests change real rows and then compare fingerprints; none of them mocks
``fingerprint_session_payload()``.  The invalid-``adj_close`` case is the
exception: it replaces one row inside a ``DataAccess`` stub, because the
synthetic store's writer refuses to persist an adjusted close of 0.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from fa.backtesting import run_backtest
from fa.backtesting.data_access import DataAccess
from fa.backtesting.models import (Instrument, RebalanceRule, StrategySpec,
                                   Weighting)
from fa.backtesting.momentum_observations import collect_observations
from fa.backtesting.runner import _window_points, fingerprint_session_payload
from fa.data.database.repository import Repository
from fa.models.market_data import PriceSeries
from fa.utils.calendars import calendar_for
from tests.fixtures.backtesting import fx_series, price_point, trading_days

WINDOW = 20
DAYS = trading_days(90, start=date(2024, 10, 1))
US = calendar_for("US")
SESSIONS = [day for day in DAYS if US.is_trading_day(day)]
START = next(day for day in SESSIONS if day >= date(2025, 1, 6))
END = START + timedelta(days=18)
WEEKEND = date(2025, 1, 4)
TICKER = "AAA"

# These four constants are hashes of the *session payload*, not of
# ``BacktestRun.data_fingerprint`` (which also covers spec/runtime/FX layout).
# Measured on the pre-fix rule (``points[-width-1:]``) with a clean fixture and
# reproduced by the fixed code: a clean window has no dropped rows, so both
# selections coincide and the payload must not move.
CLEAN_MOMENTUM_PAYLOAD = "7e307ed9405f61806604265fa0067ee2f8661d59be850c3611b57579e8bc9ece"
# This fixture holds one instrument, so EQUAL and FIXED hash the same price
# payload; what matters is that neither gains a ``momentum_window`` role.
EQUAL_PAYLOAD = "26e0f7a6b1aeaefecd7142d192309bf637e1d43f24ce2879a6ac66b0596ebdea"
FIXED_PAYLOAD = EQUAL_PAYLOAD


def _spec() -> StrategySpec:
    return StrategySpec(
        spec_id="f15",
        universe=(Instrument(TICKER, "US", "USD"),),
        weighting=Weighting.MOMENTUM,
        start=START,
        end=END,
        initial_capital=100_000.0,
        rebalance=RebalanceRule(frequency="daily", anchor=None),
        momentum_window=WINDOW,
        drift_threshold=0.0,
    )


class WarmupFingerprintCase(unittest.TestCase):
    dirty = True

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp(prefix="f15-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.repository = Repository(Path(self.tmpdir) / "fund_analyzer.db")
        self.addCleanup(self.repository.close)
        self._seed()

    # -- fixture ------------------------------------------------------
    def _seed(self) -> None:
        days = [day for day in DAYS if day <= END + timedelta(days=10)]
        self.repository.save_fx(fx_series("USD", days, {day: 7.0 for day in days}))
        points = [price_point(day, 100.0 + index, ticker=TICKER)
                  for index, day in enumerate(SESSIONS)]
        if self.dirty:
            points.append(price_point(WEEKEND, 55.0, ticker=TICKER))
        self.repository.save_prices(PriceSeries.from_points(
            TICKER, points, market="US", currency="USD", source="yahoo"))

    def _modify(self, day: date, close: float) -> None:
        self.repository._conn.execute(
            "UPDATE market_prices SET close = ?, adj_close = ? "
            "WHERE ticker = ? AND price_date = ?",
            (close, close, TICKER, day.isoformat()))
        self.repository._conn.commit()

    def _insert_extra(self, day: date, close: float) -> None:
        self.repository.save_prices(PriceSeries.from_points(
            TICKER, [price_point(day, close, ticker=TICKER)],
            market="US", currency="USD", source="yahoo"))

    # -- measurements -------------------------------------------------
    def _instant(self) -> datetime:
        return US.session(START).close + timedelta(minutes=30)

    def _payload(self, access=None) -> dict:
        return fingerprint_session_payload(
            _spec(), access or DataAccess(self.repository), START,
            instant=self._instant(), rebalance_days={START}, window=WINDOW)

    def _fingerprint(self, access=None) -> str:
        return hashlib.sha256(
            json.dumps(self._payload(access), sort_keys=True).encode()).hexdigest()

    def _engine_dates(self) -> list[date]:
        observations = collect_observations(
            Instrument(TICKER, "US", "USD"),
            self.repository.prices_as_of(
                TICKER, self._instant(), end=START).points,
            session=START, calendar=US)
        return [item.price_date for item in observations.observations]

    def _fingerprint_dates(self) -> list[date]:
        return [date.fromisoformat(row["date"])
                for row in self._payload()["prices"]
                if row.get("role") == "momentum_window"]

    def _used_warmup_day(self) -> date:
        return self._engine_dates()[-WINDOW - 1]


class WarmupFingerprintTests(WarmupFingerprintCase):
    def test_f1_5_a_used_warmup_price_moves_the_fingerprint(self):
        before = self._fingerprint()
        day = self._used_warmup_day()
        self._modify(day, 999.0)
        self.assertNotEqual(self._fingerprint(), before)

    def test_f1_5_a_non_session_row_does_not_move_the_fingerprint(self):
        before = self._fingerprint()
        self._modify(WEEKEND, 777.0)
        self.assertEqual(self._fingerprint(), before)

    def test_f1_5_a_row_outside_the_window_does_not_move_the_fingerprint(self):
        early = SESSIONS[0]
        self._insert_extra(early, 42.0)
        before = self._fingerprint()
        self._modify(early, 43.0)
        self.assertEqual(self._fingerprint(), before)

    def test_f1_5_fingerprint_window_matches_collect_observations(self):
        self.assertEqual(self._fingerprint_dates()[-WINDOW - 1:],
                         self._engine_dates()[-WINDOW - 1:])
        self.assertEqual(len(self._fingerprint_dates()), WINDOW + 1)

class InvalidAdjCloseTests(WarmupFingerprintCase):
    """The invalid-``adj_close`` case needs a **clean** fixture.

    The broken day has to sit inside the last 21 sessions. With the dirty
    fixture the non-session row already changes the payload, so a failure here
    would prove defect B (non-session) rather than the invalid-price branch.
    """

    dirty = False

    _POINT_FIELDS = (
        "price_date", "close", "adj_close", "market_timestamp", "available_at",
        "availability_source", "availability_note", "fetched_at", "market",
        "currency", "available_price_type", "used_price_type", "source",
        "dividend", "split", "revision_id",
    )

    def _access(self, broken_day=None, dropped_day=None):
        from fa.models.market_data import PricePoint, PriceSeries

        outer = self

        class _Access(DataAccess):
            def prices(self, instrument, as_of, start=None, end=None):
                series = super().prices(instrument, as_of, start=start, end=end)
                points = []
                for point in series.points:
                    if point.price_date == dropped_day:
                        continue
                    if point.price_date != broken_day:
                        points.append(point)
                        continue
                    broken = PricePoint.__new__(PricePoint)
                    for field in outer._POINT_FIELDS:
                        object.__setattr__(broken, field, getattr(point, field))
                    object.__setattr__(broken, "adj_close", 0.0)
                    points.append(broken)
                return PriceSeries.from_points(
                    series.ticker, points, market=series.market,
                    currency=series.currency, source=series.source)

        return _Access(self.repository)

    def test_f1_5_an_invalid_adj_close_row_is_excluded_and_not_hashed(self):
        broken_day = self._used_warmup_day()
        self.assertEqual(broken_day, date(2024, 12, 5))
        self.assertIn(broken_day, self._engine_dates()[-WINDOW - 1:])

        access = self._access(broken_day=broken_day)
        instrument = Instrument(TICKER, "US", "USD")
        window = _window_points(
            instrument,
            access.prices(instrument, self._instant(), end=START).points,
            START, WINDOW)

        # The engine drops the row and reaches one session further back, so the
        # window still holds 21 valid observations and no longer starts at the
        # clean window's first day.
        self.assertEqual(len(window), WINDOW + 1)
        self.assertNotIn(broken_day, [point.price_date for point in window])
        self.assertEqual(window[0].price_date, self._engine_dates()[-WINDOW - 2])

        broken_hash = self._fingerprint(access=access)
        dropped_hash = self._fingerprint(access=self._access(dropped_day=broken_day))
        self.assertEqual(broken_hash, dropped_hash)
        self.assertNotEqual(broken_hash, CLEAN_MOMENTUM_PAYLOAD)


class CleanWarmupFingerprintTests(WarmupFingerprintCase):
    dirty = False

    def test_f1_5_clean_momentum_fingerprint_is_unchanged(self):
        self.assertEqual(self._fingerprint(), CLEAN_MOMENTUM_PAYLOAD)

    def test_f1_5_rule_weightings_hash_no_momentum_window(self):
        for weighting, expected in (
                (Weighting.EQUAL, EQUAL_PAYLOAD),
                (Weighting.FIXED, FIXED_PAYLOAD)):
            with self.subTest(weighting=weighting):
                spec = StrategySpec(
                    spec_id="f15-b37", universe=(Instrument(TICKER, "US", "USD"),),
                    weighting=weighting, start=START, end=END,
                    initial_capital=100_000.0,
                    rebalance=RebalanceRule(frequency="daily", anchor=None),
                    target_weights={} if weighting is Weighting.EQUAL
                    else {TICKER: 1.0},
                    drift_threshold=0.0)
                payload = fingerprint_session_payload(
                    spec, DataAccess(self.repository), START,
                    instant=self._instant(), rebalance_days={START})
                roles = {row.get("role") for row in payload["prices"]}
                self.assertNotIn("momentum_window", roles)
                self.assertEqual(
                    hashlib.sha256(
                        json.dumps(payload, sort_keys=True).encode()).hexdigest(),
                    expected)


class RunIdReuseTests(WarmupFingerprintCase):
    def test_f1_5_a_warmup_price_change_creates_a_new_run_not_a_reuse(self):
        repository = self.repository
        first, created = run_backtest(_spec(), repository)
        self.assertTrue(created)
        self._modify(self._used_warmup_day(), 999.0)
        second, created_again = run_backtest(_spec(), repository)
        self.assertTrue(created_again)
        self.assertNotEqual(second.run_id, first.run_id)
        self.assertIsNotNone(repository.load_backtest_run(first.run_id))
        self.assertIsNotNone(repository.load_backtest_run(second.run_id))


if __name__ == "__main__":
    unittest.main()
