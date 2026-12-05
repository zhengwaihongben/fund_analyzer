# -*- coding: utf-8 -*-
"""US session resolver tests (Monitor-M1 §3.4)."""
import dataclasses
import datetime as dt
import unittest
from zoneinfo import ZoneInfo

from fa.market.session import (
    DEFAULT_REFRESH_SECONDS,
    EARLY_CLOSE_AT,
    EXCHANGE_TIMEZONE,
    IDLE_REFRESH_SECONDS,
    MARKET_US,
    POST_MARKET_END,
    PRE_MARKET_START,
    REGULAR_CLOSE,
    REGULAR_OPEN,
    MarketSession,
    SessionState,
    calendar_coverage_for,
    resolve_session,
    us_early_closes,
)
from fa.utils.calendars import get_calendar

UTC = dt.timezone.utc
ET = ZoneInfo(EXCHANGE_TIMEZONE)


def utc(*args) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


def et_to_utc(day: dt.date, wall: dt.time) -> dt.datetime:
    """The same exchange wall clock instant, expressed in UTC (IANA DST)."""
    return dt.datetime.combine(day, wall, tzinfo=ET).astimezone(UTC)


class SessionWindowTests(unittest.TestCase):
    def test_the_exchange_windows_are_the_ones_from_the_spec(self):
        self.assertEqual(PRE_MARKET_START, dt.time(4, 0))
        self.assertEqual(REGULAR_OPEN, dt.time(9, 30))
        self.assertEqual(REGULAR_CLOSE, dt.time(16, 0))
        self.assertEqual(EARLY_CLOSE_AT, dt.time(13, 0))
        self.assertEqual(POST_MARKET_END, dt.time(20, 0))
        self.assertEqual(EXCHANGE_TIMEZONE, "America/New_York")
        self.assertEqual(MARKET_US, "US")

    def test_a_naive_instant_is_rejected(self):
        with self.assertRaises(ValueError) as raised:
            resolve_session(dt.datetime(2026, 11, 27, 15, 0))
        self.assertIn("需要帶時區的時間", str(raised.exception))

    def test_another_market_is_rejected(self):
        with self.assertRaises(ValueError) as raised:
            resolve_session(utc(2026, 11, 27, 15, 0), market="HK")
        self.assertIn("只支援美股", str(raised.exception))


class SessionStateTests(unittest.TestCase):
    def test_pre_market_before_the_open(self):
        session = resolve_session(utc(2026, 11, 27, 9, 0))
        self.assertIs(session.session_state, SessionState.PRE_MARKET)
        self.assertEqual(session.refresh_interval_seconds, DEFAULT_REFRESH_SECONDS)

    def test_pre_market_one_minute_before_the_open(self):
        session = resolve_session(utc(2026, 11, 27, 14, 29))
        self.assertIs(session.session_state, SessionState.PRE_MARKET)

    def test_regular_session_starts_exactly_at_the_open(self):
        session = resolve_session(utc(2026, 11, 25, 14, 30))
        self.assertIs(session.session_state, SessionState.REGULAR_SESSION)
        self.assertIsNotNone(session.session_open_at)
        self.assertIsNotNone(session.session_close_at)

    def test_post_market_after_the_regular_close(self):
        session = resolve_session(utc(2026, 11, 25, 21, 0))
        self.assertIs(session.session_state, SessionState.POST_MARKET)
        self.assertFalse(session.is_early_close)

    def test_post_market_last_minute(self):
        session = resolve_session(utc(2026, 11, 25, 21, 59))
        self.assertIs(session.session_state, SessionState.POST_MARKET)

    def test_closed_after_the_post_market_window(self):
        session = resolve_session(utc(2026, 12, 1, 1, 0))
        self.assertIs(session.session_state, SessionState.CLOSED)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)
        self.assertGreaterEqual(session.refresh_interval_seconds, 300)

    def test_a_holiday_is_reported_as_holiday_not_closed(self):
        session = resolve_session(utc(2026, 11, 26, 16, 0))
        self.assertIs(session.session_state, SessionState.HOLIDAY)
        self.assertTrue(session.is_holiday)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)

    def test_an_early_close_day_is_early_close_at_thirteen_hundred(self):
        session = resolve_session(utc(2026, 11, 27, 18, 0))
        self.assertIs(session.session_state, SessionState.EARLY_CLOSE)
        self.assertTrue(session.is_early_close)

    def test_an_early_close_day_trades_as_a_regular_session_until_thirteen(self):
        session = resolve_session(utc(2026, 11, 27, 17, 59))
        self.assertIs(session.session_state, SessionState.REGULAR_SESSION)
        self.assertTrue(session.is_early_close)

    def test_an_early_close_day_switches_to_early_close_right_after_thirteen(self):
        session = resolve_session(utc(2026, 11, 27, 18, 0, 1))
        self.assertIs(session.session_state, SessionState.EARLY_CLOSE)

    def test_an_early_close_day_is_still_early_close_just_before_sixteen(self):
        session = resolve_session(utc(2026, 11, 27, 20, 59, 59))
        self.assertIs(session.session_state, SessionState.EARLY_CLOSE)
        self.assertEqual(session.session_open_at, utc(2026, 11, 27, 18, 0))
        self.assertEqual(session.session_close_at, utc(2026, 11, 27, 21, 0))

    def test_an_early_close_day_becomes_post_market_at_sixteen(self):
        session = resolve_session(utc(2026, 11, 27, 21, 0))
        self.assertIs(session.session_state, SessionState.POST_MARKET)
        self.assertTrue(session.is_early_close)

    def test_a_year_outside_the_verified_calendar_is_unknown(self):
        session = resolve_session(utc(2028, 1, 4, 15, 0))
        self.assertIs(session.session_state, SessionState.UNKNOWN)
        self.assertIn("unsupported-year:2028", session.calendar_source)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)

    def test_the_calendar_source_names_the_verified_range(self):
        session = resolve_session(utc(2026, 11, 27, 15, 0))
        self.assertIn("USCalendar(2023-2027)", session.calendar_source)
        self.assertIn("us_early_closes(2023-2027)", session.calendar_source)


class SessionBoundaryTests(unittest.TestCase):
    """Exact minutes either side of every window edge (wall clock in ET)."""

    #: 2026-12-01 is a plain Tuesday: no holiday, no early close.
    DAY = dt.date(2026, 12, 1)

    def test_one_minute_before_the_pre_market_is_closed_not_pre_market(self):
        session = resolve_session(utc(2026, 12, 1, 8, 59))  # 03:59 EST
        self.assertIsNot(session.session_state, SessionState.PRE_MARKET)
        self.assertIs(session.session_state, SessionState.CLOSED)
        self.assertEqual(session.session_date, self.DAY)
        self.assertEqual(session.refresh_interval_seconds, IDLE_REFRESH_SECONDS)
        self.assertIsNone(session.session_open_at)

    def test_the_pre_market_opens_exactly_at_four(self):
        session = resolve_session(utc(2026, 12, 1, 9, 0))  # 04:00 EST
        self.assertIs(session.session_state, SessionState.PRE_MARKET)
        self.assertEqual(session.session_open_at, utc(2026, 12, 1, 9, 0))
        self.assertEqual(session.session_close_at, utc(2026, 12, 1, 14, 30))
        self.assertEqual(session.refresh_interval_seconds, DEFAULT_REFRESH_SECONDS)

    def test_one_minute_after_the_regular_close_is_post_market(self):
        session = resolve_session(utc(2026, 12, 1, 21, 1))  # 16:01 EST
        self.assertIs(session.session_state, SessionState.POST_MARKET)
        self.assertEqual(session.session_date, self.DAY)
        self.assertEqual(session.session_open_at, utc(2026, 12, 1, 21, 0))
        self.assertEqual(session.session_close_at, utc(2026, 12, 2, 1, 0))

    def test_the_post_market_ends_at_twenty_eastern(self):
        last_minute = resolve_session(utc(2026, 12, 2, 0, 59))  # 19:59 EST
        self.assertIs(last_minute.session_state, SessionState.POST_MARKET)
        self.assertEqual(last_minute.session_date, self.DAY)
        self.assertEqual(last_minute.refresh_interval_seconds,
                         DEFAULT_REFRESH_SECONDS)

        twenty = resolve_session(utc(2026, 12, 2, 1, 0))  # 20:00 EST
        self.assertIs(twenty.session_state, SessionState.CLOSED)
        self.assertEqual(twenty.session_date, self.DAY)
        self.assertEqual(twenty.refresh_interval_seconds, IDLE_REFRESH_SECONDS)


class DstWallClockTests(unittest.TestCase):
    """The ET wall clock decides the state, never a fixed UTC offset."""

    #: DST starts 2026-03-08 (Sunday): Friday 3/6 is EST (UTC-5), Monday 3/9
    #: is EDT (UTC-4).  Both days are plain trading days (verified calendar).
    EST_DAY = dt.date(2026, 3, 6)
    EDT_DAY = dt.date(2026, 3, 9)
    #: DST ends 2026-11-01 (Sunday): Friday 10/30 is EDT (UTC-4), Monday
    #: 11/02 is EST (UTC-5).  Both plain trading days, no early close.
    FALL_EDT_DAY = dt.date(2026, 10, 30)
    FALL_EST_DAY = dt.date(2026, 11, 2)

    def test_the_spring_forward_pair_maps_to_the_expected_utc_instants(self):
        self.assertEqual(et_to_utc(self.EST_DAY, dt.time(9, 29)),
                         utc(2026, 3, 6, 14, 29))
        self.assertEqual(et_to_utc(self.EST_DAY, dt.time(9, 30)),
                         utc(2026, 3, 6, 14, 30))
        self.assertEqual(et_to_utc(self.EDT_DAY, dt.time(9, 29)),
                         utc(2026, 3, 9, 13, 29))
        self.assertEqual(et_to_utc(self.EDT_DAY, dt.time(9, 30)),
                         utc(2026, 3, 9, 13, 30))

    def test_est_side_is_pre_market_until_the_open(self):
        before = resolve_session(utc(2026, 3, 6, 14, 29))  # 09:29 EST
        self.assertIs(before.session_state, SessionState.PRE_MARKET)
        self.assertEqual(before.session_date, self.EST_DAY)
        self.assertEqual(before.session_close_at, utc(2026, 3, 6, 14, 30))

        opened = resolve_session(utc(2026, 3, 6, 14, 30))  # 09:30 EST
        self.assertIs(opened.session_state, SessionState.REGULAR_SESSION)
        self.assertEqual(opened.session_open_at, utc(2026, 3, 6, 14, 30))
        self.assertEqual(opened.session_close_at, utc(2026, 3, 6, 21, 0))

    def test_edt_side_is_pre_market_until_the_open(self):
        before = resolve_session(utc(2026, 3, 9, 13, 29))  # 09:29 EDT
        self.assertIs(before.session_state, SessionState.PRE_MARKET)
        self.assertEqual(before.session_date, self.EDT_DAY)
        self.assertEqual(before.session_close_at, utc(2026, 3, 9, 13, 30))

        opened = resolve_session(utc(2026, 3, 9, 13, 30))  # 09:30 EDT
        self.assertIs(opened.session_state, SessionState.REGULAR_SESSION)
        self.assertEqual(opened.session_open_at, utc(2026, 3, 9, 13, 30))
        self.assertEqual(opened.session_close_at, utc(2026, 3, 9, 20, 0))

    def test_the_same_utc_minute_is_an_hour_apart_on_the_wall_clock(self):
        cases = [
            # (UTC instant, ET date, ET wall clock, expected state)
            (utc(2026, 3, 6, 13, 30), self.EST_DAY, dt.time(8, 30),
             SessionState.PRE_MARKET),
            (utc(2026, 3, 9, 13, 30), self.EDT_DAY, dt.time(9, 30),
             SessionState.REGULAR_SESSION),
            (utc(2026, 3, 6, 14, 30), self.EST_DAY, dt.time(9, 30),
             SessionState.REGULAR_SESSION),
            (utc(2026, 3, 9, 14, 30), self.EDT_DAY, dt.time(10, 30),
             SessionState.REGULAR_SESSION),
        ]
        for instant, day, wall, expected in cases:
            with self.subTest(instant=instant):
                local = instant.astimezone(ET)
                self.assertEqual(local.date(), day)
                self.assertEqual(local.time(), wall)
                self.assertIs(resolve_session(instant).session_state, expected)

    # -- fall back (EDT -> EST, DST ends 2026-11-01) ---------------------
    def test_the_fall_back_pair_maps_to_the_expected_utc_instants(self):
        self.assertEqual(et_to_utc(self.FALL_EDT_DAY, dt.time(9, 29)),
                         utc(2026, 10, 30, 13, 29))
        self.assertEqual(et_to_utc(self.FALL_EDT_DAY, dt.time(9, 30)),
                         utc(2026, 10, 30, 13, 30))
        self.assertEqual(et_to_utc(self.FALL_EST_DAY, dt.time(9, 29)),
                         utc(2026, 11, 2, 14, 29))
        self.assertEqual(et_to_utc(self.FALL_EST_DAY, dt.time(9, 30)),
                         utc(2026, 11, 2, 14, 30))

    def test_the_edt_side_before_the_fall_back_is_pre_market_until_the_open(self):
        before = resolve_session(utc(2026, 10, 30, 13, 29))  # 09:29 EDT
        self.assertIs(before.session_state, SessionState.PRE_MARKET)
        self.assertEqual(before.session_date, self.FALL_EDT_DAY)
        self.assertEqual(before.session_close_at, utc(2026, 10, 30, 13, 30))

        opened = resolve_session(utc(2026, 10, 30, 13, 30))  # 09:30 EDT
        self.assertIs(opened.session_state, SessionState.REGULAR_SESSION)
        self.assertEqual(opened.session_open_at, utc(2026, 10, 30, 13, 30))
        self.assertEqual(opened.session_close_at, utc(2026, 10, 30, 20, 0))

    def test_the_est_side_after_the_fall_back_is_pre_market_until_the_open(self):
        before = resolve_session(utc(2026, 11, 2, 14, 29))  # 09:29 EST
        self.assertIs(before.session_state, SessionState.PRE_MARKET)
        self.assertEqual(before.session_date, self.FALL_EST_DAY)
        self.assertEqual(before.session_close_at, utc(2026, 11, 2, 14, 30))

        opened = resolve_session(utc(2026, 11, 2, 14, 30))  # 09:30 EST
        self.assertIs(opened.session_state, SessionState.REGULAR_SESSION)
        self.assertEqual(opened.session_open_at, utc(2026, 11, 2, 14, 30))
        self.assertEqual(opened.session_close_at, utc(2026, 11, 2, 21, 0))

    def test_the_same_utc_minute_moves_an_hour_after_the_fall_back(self):
        cases = [
            # (UTC instant, ET date, ET wall clock, expected state)
            (utc(2026, 10, 30, 13, 30), self.FALL_EDT_DAY, dt.time(9, 30),
             SessionState.REGULAR_SESSION),
            (utc(2026, 11, 2, 13, 30), self.FALL_EST_DAY, dt.time(8, 30),
             SessionState.PRE_MARKET),
            (utc(2026, 10, 30, 14, 30), self.FALL_EDT_DAY, dt.time(10, 30),
             SessionState.REGULAR_SESSION),
            (utc(2026, 11, 2, 14, 30), self.FALL_EST_DAY, dt.time(9, 30),
             SessionState.REGULAR_SESSION),
        ]
        for instant, day, wall, expected in cases:
            with self.subTest(instant=instant):
                local = instant.astimezone(ET)
                self.assertEqual(local.date(), day)
                self.assertEqual(local.time(), wall)
                self.assertIs(resolve_session(instant).session_state, expected)


class EarlyCloseWindowTests(unittest.TestCase):
    """Captain ruling A1: EARLY_CLOSE covers [13:00, 16:00) on a half day."""

    def test_the_half_day_quartet(self):
        cases = [
            (utc(2026, 11, 27, 17, 59, 59), SessionState.REGULAR_SESSION),
            (utc(2026, 11, 27, 18, 0), SessionState.EARLY_CLOSE),
            (utc(2026, 11, 27, 20, 59, 59), SessionState.EARLY_CLOSE),
            (utc(2026, 11, 27, 21, 0), SessionState.POST_MARKET),
        ]
        for instant, expected in cases:
            with self.subTest(instant=instant):
                session = resolve_session(instant)
                self.assertIs(session.session_state, expected)
                self.assertEqual(session.refresh_interval_seconds,
                                 DEFAULT_REFRESH_SECONDS if expected is not SessionState.CLOSED
                                 else IDLE_REFRESH_SECONDS)

    def test_a_normal_day_keeps_the_same_quartet_regular_until_sixteen(self):
        cases = [
            (utc(2026, 11, 25, 17, 59, 59), SessionState.REGULAR_SESSION),
            (utc(2026, 11, 25, 18, 0), SessionState.REGULAR_SESSION),
            (utc(2026, 11, 25, 20, 59, 59), SessionState.REGULAR_SESSION),
            (utc(2026, 11, 25, 21, 0), SessionState.POST_MARKET),
        ]
        for instant, expected in cases:
            with self.subTest(instant=instant):
                session = resolve_session(instant)
                self.assertIs(session.session_state, expected)
                self.assertFalse(session.is_early_close)

    def test_every_early_close_day_reaches_the_early_close_window(self):
        calendar = get_calendar("US")
        for day in us_early_closes:
            with self.subTest(day=day):
                close_utc = dt.datetime.combine(
                    day, dt.time(13, 0), tzinfo=ZoneInfo(EXCHANGE_TIMEZONE)
                ).astimezone(UTC)
                session = resolve_session(close_utc)
                self.assertIs(session.session_state, SessionState.EARLY_CLOSE)
                self.assertTrue(calendar.is_trading_day(day))


class CalendarCoverageTests(unittest.TestCase):
    def test_a_2026_day_is_covered(self):
        coverage = calendar_coverage_for(dt.date(2026, 11, 27))
        self.assertTrue(coverage.covered)

    def test_a_2028_day_is_not_covered(self):
        coverage = calendar_coverage_for(dt.date(2028, 1, 4))
        self.assertFalse(coverage.covered)
        self.assertIn(2028, coverage.unsupported_years)


class MarketSessionShapeTests(unittest.TestCase):
    def test_the_session_exposes_eleven_fields(self):
        self.assertEqual(len(dataclasses.fields(MarketSession)), 11)
        session = resolve_session(utc(2026, 11, 25, 15, 0))
        self.assertIsInstance(session, MarketSession)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            session.market = "HK"  # type: ignore[misc]

    def test_to_dict_serialises_utc_iso_instants(self):
        session = resolve_session(utc(2026, 11, 25, 15, 0), now=utc(2026, 11, 25, 15, 1))
        payload = session.to_dict()
        self.assertEqual(payload["session_state"], "REGULAR_SESSION")
        self.assertEqual(payload["market"], "US")
        self.assertEqual(payload["session_date"], "2026-11-25")
        self.assertEqual(payload["resolved_at"], "2026-11-25T15:01:00+00:00")
        self.assertTrue(payload["session_open_at"].endswith("+00:00"))
        self.assertEqual(payload["refresh_interval_seconds"], DEFAULT_REFRESH_SECONDS)

    def test_now_only_fills_resolved_at(self):
        session = resolve_session(utc(2026, 11, 25, 15, 0), now=utc(2026, 11, 25, 18, 30))
        self.assertEqual(session.resolved_at, utc(2026, 11, 25, 18, 30))
        self.assertIs(session.session_state, SessionState.REGULAR_SESSION)


class EarlyCloseTableTests(unittest.TestCase):
    def test_every_entry_carries_the_early_close_time(self):
        self.assertTrue(us_early_closes)
        for day, close_at in us_early_closes.items():
            self.assertEqual(close_at, dt.time(13, 0), day)
            self.assertIn(day.year, (2023, 2024, 2025, 2026, 2027), day)
            self.assertTrue(get_calendar("US").is_trading_day(day), day)

    def test_the_verified_years_are_all_present(self):
        years = {day.year for day in us_early_closes}
        self.assertEqual(years, {2023, 2024, 2025, 2026, 2027})
        self.assertEqual(len(us_early_closes), 13)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
