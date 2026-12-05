# -*- coding: utf-8 -*-
"""Nasdaq 23/5 overnight session (2026-12-06 rule change).

The rule is gated **per instant** rather than by a feature flag: every instant
before :data:`fa.market.session.OVERNIGHT_EFFECTIVE_FROM` must keep the exact
M1 answer, otherwise point-in-time backtests stop being reproducible.
"""
import dataclasses
import datetime as dt
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from fa.market.profiles import get_market_profile
from fa.market.session import (
    DEFAULT_REFRESH_SECONDS,
    EXCHANGE_TIMEZONE,
    IDLE_REFRESH_SECONDS,
    MARKET_US,
    OVERNIGHT_EFFECTIVE_FROM,
    OVERNIGHT_START,
    PAUSE_START,
    PRE_MARKET_START,
    MarketSession,
    SessionState,
    resolve_session,
    trade_date_for,
)
from fa.utils.calendars import get_calendar

UTC = dt.timezone.utc
ET = ZoneInfo(EXCHANGE_TIMEZONE)


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


def et_instant(day: dt.date, wall: dt.time) -> dt.datetime:
    """The same exchange wall clock instant, expressed in UTC (IANA DST)."""
    return dt.datetime.combine(day, wall, tzinfo=ET).astimezone(UTC)


class GateTests(unittest.TestCase):
    """23/5 starts at 2026-12-06 21:00 ET and never before."""

    def test_the_gate_is_the_first_overnight_open(self):
        self.assertEqual(OVERNIGHT_START, dt.time(21, 0))
        self.assertEqual(PAUSE_START, dt.time(20, 0))
        self.assertEqual(OVERNIGHT_EFFECTIVE_FROM, utc(2026, 12, 7, 2, 0))  # 21:00 EST

    def test_a_2025_overnight_instant_is_still_closed(self):
        session = resolve_session(utc(2025, 6, 3, 1, 30))  # 2025-06-02 21:30 EDT
        self.assertIs(session.session_state, SessionState.CLOSED)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)

    def test_a_2026_sunday_before_the_gate_is_still_closed(self):
        session = resolve_session(utc(2026, 11, 30, 2, 0))  # 2026-11-29 21:00 EST
        self.assertIs(session.session_state, SessionState.CLOSED)

    def test_the_last_minute_before_the_gate_keeps_the_old_answer(self):
        session = resolve_session(utc(2026, 12, 7, 1, 59))  # 2026-12-06 20:59 EST
        self.assertIs(session.session_state, SessionState.CLOSED)
        self.assertEqual(session.session_date, dt.date(2026, 12, 6))
        self.assertEqual(session.trade_date, dt.date(2026, 12, 6))

    def test_the_gate_instant_itself_is_the_first_overnight_session(self):
        session = resolve_session(utc(2026, 12, 7, 2, 0))  # 2026-12-06 21:00 EST
        self.assertIs(session.session_state, SessionState.OVERNIGHT)
        self.assertEqual(session.session_date, dt.date(2026, 12, 6))
        self.assertEqual(session.trade_date, dt.date(2026, 12, 7))
        self.assertEqual(session.refresh_interval_seconds, DEFAULT_REFRESH_SECONDS)


class OvernightWindowTests(unittest.TestCase):
    """The five 23/5 windows and the trade date each of them belongs to."""

    CASES = [
        # (label, exchange wall clock, expected state, expected trade date)
        ("first overnight open", (2026, 12, 6, 21, 0), SessionState.OVERNIGHT, dt.date(2026, 12, 7)),
        ("overnight past midnight", (2026, 12, 7, 0, 0), SessionState.OVERNIGHT, dt.date(2026, 12, 7)),
        ("pre-market boundary kept", (2026, 12, 7, 4, 0), SessionState.PRE_MARKET, dt.date(2026, 12, 7)),
        ("regular close anchor kept", (2026, 12, 7, 16, 0), SessionState.POST_MARKET, dt.date(2026, 12, 7)),
        ("evening pause", (2026, 12, 7, 20, 30), SessionState.PAUSE, dt.date(2026, 12, 8)),
        ("overnight, next trade date", (2026, 12, 7, 22, 0), SessionState.OVERNIGHT, dt.date(2026, 12, 8)),
        ("overnight tail", (2026, 12, 8, 3, 0), SessionState.OVERNIGHT, dt.date(2026, 12, 8)),
    ]

    def test_every_window_and_its_trade_date(self):
        for label, (year, month, day, hour, minute), state, trade in self.CASES:
            with self.subTest(label=label):
                instant = et_instant(dt.date(year, month, day), dt.time(hour, minute))
                session = resolve_session(instant)
                self.assertIs(session.session_state, state)
                self.assertEqual(session.trade_date, trade)

    def test_the_pause_is_not_an_active_session(self):
        session = resolve_session(et_instant(dt.date(2026, 12, 7), dt.time(20, 0)))
        self.assertIs(session.session_state, SessionState.PAUSE)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)
        self.assertEqual(session.session_open_at,
                         et_instant(dt.date(2026, 12, 7), dt.time(20, 0)))
        self.assertEqual(session.session_close_at,
                         et_instant(dt.date(2026, 12, 7), dt.time(21, 0)))

    def test_the_overnight_window_spans_midnight(self):
        evening = resolve_session(et_instant(dt.date(2026, 12, 7), dt.time(21, 0)))
        self.assertEqual(evening.session_open_at,
                         et_instant(dt.date(2026, 12, 7), dt.time(21, 0)))
        self.assertEqual(evening.session_close_at,
                         et_instant(dt.date(2026, 12, 8), dt.time(4, 0)))

        tail = resolve_session(et_instant(dt.date(2026, 12, 8), dt.time(3, 59, 59)))
        self.assertIs(tail.session_state, SessionState.OVERNIGHT)
        self.assertEqual(tail.session_open_at,
                         et_instant(dt.date(2026, 12, 7), dt.time(21, 0)))

    def test_the_existing_boundaries_stay_where_they_were(self):
        cases = [
            (dt.time(3, 59, 59), SessionState.OVERNIGHT),
            (dt.time(4, 0), SessionState.PRE_MARKET),
            (dt.time(9, 29, 59), SessionState.PRE_MARKET),
            (dt.time(9, 30), SessionState.REGULAR_SESSION),
            (dt.time(15, 59, 59), SessionState.REGULAR_SESSION),
            (dt.time(16, 0), SessionState.POST_MARKET),
            (dt.time(19, 59, 59), SessionState.POST_MARKET),
            (dt.time(20, 0), SessionState.PAUSE),
            (dt.time(20, 59, 59), SessionState.PAUSE),
            (dt.time(21, 0), SessionState.OVERNIGHT),
            (dt.time(23, 59, 59), SessionState.OVERNIGHT),
        ]
        for wall, expected in cases:
            with self.subTest(wall=wall):
                session = resolve_session(et_instant(dt.date(2026, 12, 8), wall))
                self.assertIs(session.session_state, expected)


class NoOvernightSessionTests(unittest.TestCase):
    """Where 23/5 deliberately does *not* create a session."""

    def test_friday_night_has_no_next_trade_date(self):
        # 週五 21:00 之後到下週日 21:00 之間沒有 session。
        self.assertIs(
            resolve_session(et_instant(dt.date(2026, 12, 11), dt.time(21, 30))).session_state,
            SessionState.CLOSED,
        )

    def test_friday_evening_is_closed_not_a_maintenance_pause(self):
        # 週五 20:00 之後本週已結束，當晚 21:00 不會開盤 → 不是「維護空窗」。
        session = resolve_session(et_instant(dt.date(2026, 12, 11), dt.time(20, 30)))
        self.assertIs(session.session_state, SessionState.CLOSED)
        # 也刻意不把交易日滾到下週一：那一晚根本沒有成交。
        self.assertEqual(session.trade_date, dt.date(2026, 12, 11))

    def test_saturday_night_stays_closed(self):
        session = resolve_session(et_instant(dt.date(2026, 12, 12), dt.time(21, 30)))
        self.assertIs(session.session_state, SessionState.CLOSED)

    def test_sunday_evening_before_twenty_one_is_still_closed(self):
        session = resolve_session(et_instant(dt.date(2026, 12, 13), dt.time(20, 30)))
        self.assertIs(session.session_state, SessionState.CLOSED)

    def test_the_night_before_a_holiday_has_no_overnight_session(self):
        calendar = get_calendar(MARKET_US)
        eve, holiday = dt.date(2026, 12, 24), dt.date(2026, 12, 25)
        self.assertTrue(calendar.is_trading_day(eve))
        self.assertFalse(calendar.is_trading_day(holiday))
        session = resolve_session(et_instant(eve, dt.time(21, 30)))
        self.assertIs(session.session_state, SessionState.CLOSED)

    def test_a_holiday_night_stays_a_holiday(self):
        session = resolve_session(et_instant(dt.date(2026, 12, 25), dt.time(22, 0)))
        self.assertIs(session.session_state, SessionState.HOLIDAY)


class TradeDateTests(unittest.TestCase):
    def test_overnight_instants_belong_to_the_next_trading_day(self):
        self.assertEqual(
            trade_date_for(et_instant(dt.date(2026, 12, 6), dt.time(21, 0))),
            dt.date(2026, 12, 7),
        )
        self.assertEqual(
            trade_date_for(et_instant(dt.date(2026, 12, 7), dt.time(22, 0))),
            dt.date(2026, 12, 8),
        )

    def test_a_friday_night_stamp_is_not_trading(self):
        # 週五 21:00 之後沒有 session（下次開盤是週日 21:00），所以不滾到下週一。
        friday = dt.date(2026, 12, 11)
        self.assertEqual(trade_date_for(et_instant(friday, dt.time(21, 30))), friday)
        self.assertIs(
            resolve_session(et_instant(friday, dt.time(21, 30))).session_state,
            SessionState.CLOSED,
        )

    def test_the_overnight_tail_keeps_its_own_day(self):
        self.assertEqual(
            trade_date_for(et_instant(dt.date(2026, 12, 8), dt.time(3, 0))),
            dt.date(2026, 12, 8),
        )

    def test_daytime_instants_keep_the_exchange_day(self):
        for wall in (dt.time(0, 0), dt.time(9, 30), dt.time(16, 0), dt.time(19, 59, 59)):
            with self.subTest(wall=wall):
                self.assertEqual(
                    trade_date_for(et_instant(dt.date(2026, 12, 7), wall)),
                    dt.date(2026, 12, 7),
                )

    def test_the_pause_window_belongs_to_the_next_trade_date(self):
        # PAUSE 屬於「再 21 分鐘就要開的那一場」，所以是下一個交易日。
        for wall in (dt.time(20, 0), dt.time(20, 59, 59)):
            with self.subTest(wall=wall):
                self.assertEqual(
                    trade_date_for(et_instant(dt.date(2026, 12, 7), wall)),
                    dt.date(2026, 12, 8),
                )

    def test_before_the_gate_the_trade_date_is_the_old_exchange_day(self):
        # 2025-06-02 21:30 EDT：舊行為就是日曆日，不能因為 23/5 而位移。
        self.assertEqual(
            trade_date_for(utc(2025, 6, 3, 1, 30)), dt.date(2025, 6, 2))

    def test_a_naive_instant_is_rejected(self):
        with self.assertRaises(ValueError):
            trade_date_for(dt.datetime(2026, 12, 7, 22, 0))


class ShapeTests(unittest.TestCase):
    """MarketSession stays a frozen 11-field record; trade_date is a view."""

    def test_the_field_count_is_unchanged(self):
        self.assertEqual(len(dataclasses.fields(MarketSession)), 11)
        self.assertIsInstance(MarketSession.trade_date, property)

    def test_trade_date_is_exposed_in_to_dict(self):
        session = resolve_session(utc(2026, 12, 8, 3, 0))  # 2026-12-07 22:00 EST
        payload = session.to_dict()
        self.assertEqual(payload["trade_date"], "2026-12-08")
        self.assertEqual(payload["session_date"], "2026-12-07")
        self.assertEqual(payload["session_state"], "OVERNIGHT")

    def test_the_enum_members_are_additive(self):
        self.assertEqual(SessionState.OVERNIGHT.value, "OVERNIGHT")
        self.assertEqual(SessionState.PAUSE.value, "PAUSE")


class ProfileTests(unittest.TestCase):
    def test_the_us_profile_declares_the_overnight_window(self):
        profile = get_market_profile("US")
        self.assertIsNotNone(profile)
        self.assertTrue(profile.has_overnight)
        self.assertEqual(profile.overnight, (dt.time(21, 0), dt.time(4, 0)))
        self.assertEqual(profile.overnight_from, dt.date(2026, 12, 6))
        # 官方收盤仍是 16:00：NAV 錨點不動。
        self.assertEqual(profile.regular_close, dt.time(16, 0))
        self.assertEqual(profile.pre_market, (PRE_MARKET_START, dt.time(9, 30)))

    def test_other_markets_do_not_claim_an_overnight_session(self):
        for market in ("HK", "JP", "LSE", "SIX", "XETRA", "EPA", "AMS"):
            with self.subTest(market=market):
                self.assertFalse(get_market_profile(market).has_overnight)


class PauseScopeTests(unittest.TestCase):
    """``PAUSE`` exists only on nights whose 21:00 session really opens."""

    def test_monday_to_thursday_evenings_are_the_pause(self):
        for day in (dt.date(2026, 12, 7), dt.date(2026, 12, 8),
                    dt.date(2026, 12, 9), dt.date(2026, 12, 10)):
            with self.subTest(day=day):
                session = resolve_session(et_instant(day, dt.time(20, 30)))
                self.assertIs(session.session_state, SessionState.PAUSE)
                self.assertEqual(session.trade_date, day + dt.timedelta(days=1))

    def test_friday_2059_is_closed(self):
        session = resolve_session(et_instant(dt.date(2026, 12, 11), dt.time(20, 59, 59)))
        self.assertIs(session.session_state, SessionState.CLOSED)

    def test_the_eve_of_a_holiday_is_not_a_pause(self):
        # 2026-12-24（四，半日 13:00 收）隔天聖誕節：當晚 21:00 不開盤 → CLOSED。
        session = resolve_session(et_instant(dt.date(2026, 12, 24), dt.time(20, 30)))
        self.assertIs(session.session_state, SessionState.CLOSED)
        self.assertEqual(session.trade_date, dt.date(2026, 12, 24))


class SingleTradeDateTests(unittest.TestCase):
    """The trade date has exactly one authority (captain finding F2)."""

    SWEEPS = (
        # 23/5 之前：必須逐位元維持舊答案。
        (dt.date(2026, 11, 24), dt.date(2026, 12, 6)),
        # 閘門與第一個隔夜週（週五 12-11、週日 12-13）。
        (dt.date(2026, 12, 6), dt.date(2026, 12, 16)),
        # 聖誕長假（12-24 半日、12-25 假日、12-26/27 週末）。
        (dt.date(2026, 12, 23), dt.date(2026, 12, 28)),
    )

    @staticmethod
    def _instants(start: dt.date, stop: dt.date):
        instant = et_instant(start, dt.time(0, 0))
        limit = et_instant(stop, dt.time(0, 0))
        step = dt.timedelta(minutes=30)
        while instant < limit:
            yield instant
            instant += step

    def test_half_hour_sweep_agrees_everywhere(self):
        checked = 0
        for start, stop in self.SWEEPS:
            for instant in self._instants(start, stop):
                checked += 1
                self.assertEqual(
                    trade_date_for(instant),
                    resolve_session(instant).trade_date,
                    f"trade date disagrees at {instant.isoformat()}",
                )
        self.assertGreater(checked, 1000)

    def test_pause_only_shows_up_monday_to_thursday(self):
        for start, stop in self.SWEEPS:
            for instant in self._instants(start, stop):
                session = resolve_session(instant)
                if session.session_state is not SessionState.PAUSE:
                    continue
                self.assertIn(session.session_date.weekday(), (0, 1, 2, 3),
                              f"unexpected PAUSE on {session.session_date}")
                self.assertEqual(
                    session.trade_date, session.session_date + dt.timedelta(days=1))

    def test_the_sweep_really_visits_every_state(self):
        seen = set()
        for start, stop in self.SWEEPS:
            for instant in self._instants(start, stop):
                seen.add(resolve_session(instant).session_state)
        self.assertEqual(seen, {
            SessionState.CLOSED, SessionState.OVERNIGHT, SessionState.PAUSE,
            SessionState.PRE_MARKET, SessionState.REGULAR_SESSION,
            SessionState.EARLY_CLOSE, SessionState.POST_MARKET,
            SessionState.HOLIDAY,
        })


class DisabledRuleTests(unittest.TestCase):
    """``FA_US_OVERNIGHT_ENABLED=0`` must fully restore the M1 answers.

    The switch is read by name inside :mod:`fa.market.session`, so the patch
    target is that module attribute — patching ``fa.config.US_OVERNIGHT_ENABLED``
    has no effect (the import binds the value once, at import time).
    """

    def test_switching_the_rule_off_restores_the_old_session(self):
        with mock.patch("fa.market.session.US_OVERNIGHT_ENABLED", False):
            cases = [
                ((2026, 12, 6, 20, 59), SessionState.CLOSED, dt.date(2026, 12, 6)),
                ((2026, 12, 6, 21, 0), SessionState.CLOSED, dt.date(2026, 12, 6)),
                ((2026, 12, 7, 22, 0), SessionState.CLOSED, dt.date(2026, 12, 7)),
                ((2026, 12, 11, 20, 30), SessionState.CLOSED, dt.date(2026, 12, 11)),
                # 白天邊界不受開關影響。
                ((2026, 12, 7, 4, 0), SessionState.PRE_MARKET, dt.date(2026, 12, 7)),
                ((2026, 12, 7, 16, 0), SessionState.POST_MARKET, dt.date(2026, 12, 7)),
            ]
            for (year, month, day, hour, minute), state, trade in cases:
                with self.subTest(instant=f"{year}-{month}-{day} {hour}:{minute}"):
                    instant = et_instant(dt.date(year, month, day), dt.time(hour, minute))
                    session = resolve_session(instant)
                    self.assertIs(session.session_state, state)
                    self.assertEqual(session.trade_date, trade)
                    self.assertEqual(trade_date_for(instant), trade)

    def test_switching_the_rule_off_keeps_the_night_idle(self):
        with mock.patch("fa.market.session.US_OVERNIGHT_ENABLED", False):
            session = resolve_session(et_instant(dt.date(2026, 12, 7), dt.time(1, 0)))
            self.assertIs(session.session_state, SessionState.CLOSED)
            self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)


class Calendar2027Tests(unittest.TestCase):
    """2027 已收錄：第一個跨越 EST→EDT 的 23/5 隔夜時段必須正常。"""

    def test_2027_is_a_covered_year(self):
        self.assertIn(2027, get_calendar(MARKET_US).supported_years)

    def test_the_first_edt_overnight_instant_is_overnight(self):
        # 2027-03-14 21:00 EDT (= 2027-03-15T01:00Z)：第一次 EST→EDT 的隔夜開盤。
        instant = utc(2027, 3, 15, 1, 0)
        session = resolve_session(instant)
        self.assertIs(session.session_state, SessionState.OVERNIGHT)
        self.assertEqual(session.trade_date, dt.date(2027, 3, 15))
        self.assertEqual(trade_date_for(instant), dt.date(2027, 3, 15))
        self.assertEqual(session.refresh_interval_seconds, DEFAULT_REFRESH_SECONDS)

    def test_2027_holidays_do_not_resolve_to_regular_sessions(self):
        days = (dt.date(2027, 1, 1), dt.date(2027, 11, 25), dt.date(2027, 12, 24))
        for day in days:
            with self.subTest(day=day):
                session = resolve_session(et_instant(day, dt.time(10, 0)))
                self.assertIs(session.session_state, SessionState.HOLIDAY)
                self.assertNotIn("unsupported-year", session.calendar_source)

    def test_a_2027_early_close_switches_at_thirteen(self):
        session = resolve_session(et_instant(dt.date(2027, 11, 26), dt.time(13, 0)))
        self.assertIs(session.session_state, SessionState.EARLY_CLOSE)
        self.assertTrue(session.is_early_close)
        self.assertEqual(session.session_close_at, utc(2027, 11, 26, 21, 0))

    def test_2027_overnight_before_the_year_end_trades_on_2027_12_31(self):
        # 12-30（週四）21:00 ET 開的隔夜屬於 12-31；週五夜不跨週，所以這裡只驗
        # 週四夜到週五這個交接（2027-12-31 仍是交易日）。
        instant = et_instant(dt.date(2027, 12, 30), dt.time(21, 0))
        self.assertEqual(instant, utc(2027, 12, 31, 2, 0))
        session = resolve_session(instant)
        self.assertIs(session.session_state, SessionState.OVERNIGHT)
        self.assertEqual(session.trade_date, dt.date(2027, 12, 31))
        self.assertEqual(trade_date_for(instant), session.trade_date)


class CalendarCoverageTests(unittest.TestCase):
    """2027 已收錄；未覆蓋年份（2028 及以後）的行為固定為 ``UNKNOWN``。"""

    def test_an_uncovered_year_resolves_to_unknown(self):
        session = resolve_session(dt.datetime(2035, 3, 15, 15, 0, tzinfo=UTC))
        self.assertIs(session.session_state, SessionState.UNKNOWN)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)
        self.assertIn("unsupported-year:2035", session.calendar_source)
        self.assertEqual(session.trade_date, dt.date(2035, 3, 15))


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
