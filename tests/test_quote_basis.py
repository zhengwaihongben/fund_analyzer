# -*- coding: utf-8 -*-
"""報價基準（P9）：表格覆蓋率與三種基準的判決。"""
import datetime as dt
import unittest

from fa.analysis.quote_basis import (
    BASIS_BY_SESSION,
    QUOTE_BASIS_LIVE,
    QUOTE_BASIS_OVERNIGHT,
    QUOTE_BASIS_PRIOR_SESSION,
    QUOTE_BASIS_SESSION_CLOSE,
    QUOTE_BASIS_UNAVAILABLE,
    classify_bar_basis,
    close_instant,
    is_final,
    settlement_price,
)
from fa.market.session import SessionState

UTC = dt.timezone.utc


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


class SessionStateCoverageTests(unittest.TestCase):
    def test_every_declared_session_state_has_a_row(self):
        for state in SessionState:
            self.assertIn(state.value, BASIS_BY_SESSION)

    def test_an_unregistered_session_state_fails_loudly(self):
        basis = classify_bar_basis(
            session_state="SOMETHING_NEW",
            trade_date=dt.date(2026, 12, 7),
            bar_trade_date=dt.date(2026, 12, 7),
            now=utc(2026, 12, 7, 18, 0),
        )
        self.assertEqual(basis.kind, QUOTE_BASIS_UNAVAILABLE)
        self.assertFalse(basis.usable_for_settlement)
        self.assertIn("unknown-session-state", basis.reason)


class FinalityTests(unittest.TestCase):
    def test_the_close_is_1600_exchange_time(self):
        moment = close_instant(dt.date(2026, 12, 7))
        self.assertEqual(moment.hour, 16)
        self.assertEqual(moment.minute, 0)
        self.assertEqual(moment.utcoffset(), dt.timedelta(hours=-5))  # EST

    def test_a_bar_is_final_only_after_the_closing_cross(self):
        day = dt.date(2026, 12, 7)
        self.assertFalse(is_final(day, utc(2026, 12, 7, 20, 59)))  # 15:59 ET
        self.assertTrue(is_final(day, utc(2026, 12, 7, 21, 0)))    # 16:00 ET

    def test_a_day_without_a_trade_date_is_never_final(self):
        self.assertFalse(is_final(None, utc(2026, 12, 7, 22, 0)))


class ClassifyTests(unittest.TestCase):
    day = dt.date(2026, 12, 7)

    def _classify(self, *, state, bar, now):
        return classify_bar_basis(
            session_state=state, trade_date=self.day,
            bar_trade_date=bar, now=now)

    def test_a_live_bar_before_the_close_is_not_usable(self):
        basis = self._classify(
            state=SessionState.REGULAR_SESSION.value, bar=self.day,
            now=utc(2026, 12, 7, 18, 0))  # 13:00 ET
        self.assertEqual(basis.kind, QUOTE_BASIS_LIVE)
        self.assertFalse(basis.final)
        self.assertFalse(basis.usable_for_settlement)
        self.assertIsNone(settlement_price(101.0, basis))

    def test_the_same_bar_after_the_close_is_the_session_close(self):
        basis = self._classify(
            state=SessionState.POST_MARKET.value, bar=self.day,
            now=utc(2026, 12, 7, 21, 30))  # 16:30 ET
        self.assertEqual(basis.kind, QUOTE_BASIS_SESSION_CLOSE)
        self.assertTrue(basis.usable_for_settlement)
        self.assertEqual(settlement_price(101.0, basis), 101.0)

    def test_an_earlier_days_bar_is_a_prior_session_price(self):
        basis = self._classify(
            state=SessionState.REGULAR_SESSION.value,
            bar=self.day - dt.timedelta(days=1),
            now=utc(2026, 12, 7, 18, 0))
        self.assertEqual(basis.kind, QUOTE_BASIS_PRIOR_SESSION)
        self.assertTrue(basis.final)
        self.assertFalse(basis.usable_for_settlement)

    def test_the_overnight_bar_belongs_to_the_next_trade_date(self):
        basis = self._classify(
            state=SessionState.OVERNIGHT.value, bar=self.day,
            now=utc(2026, 12, 8, 2, 0))  # 12-07 21:00 ET
        self.assertEqual(basis.kind, QUOTE_BASIS_OVERNIGHT)
        self.assertFalse(basis.final)
        self.assertFalse(basis.usable_for_settlement)
        self.assertIsNone(settlement_price(111.0, basis))

    def test_a_future_dated_bar_is_unavailable_not_live(self):
        basis = self._classify(
            state=SessionState.REGULAR_SESSION.value,
            bar=self.day + dt.timedelta(days=1),
            now=utc(2026, 12, 7, 18, 0))
        self.assertEqual(basis.kind, QUOTE_BASIS_UNAVAILABLE)

    def test_a_missing_bar_date_or_instant_is_unavailable(self):
        self.assertEqual(
            self._classify(state=SessionState.REGULAR_SESSION.value,
                           bar=None, now=utc(2026, 12, 7, 18, 0)).kind,
            QUOTE_BASIS_UNAVAILABLE)

    def test_unsettled_bases_never_yield_a_price(self):
        for state, bar, now in [
            (SessionState.REGULAR_SESSION.value, self.day, utc(2026, 12, 7, 15, 0)),
            (SessionState.OVERNIGHT.value, self.day, utc(2026, 12, 8, 2, 0)),
        ]:
            basis = classify_bar_basis(
                session_state=state, trade_date=self.day,
                bar_trade_date=bar, now=now)
            self.assertIsNone(settlement_price(100.0, basis))


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
