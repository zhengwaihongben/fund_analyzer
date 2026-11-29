# -*- coding: utf-8 -*-
"""Unit tests for the pure coverage arithmetic in :mod:`fa.data.coverage`.

The G1 spec names ``tests/test_data_coverage.py`` for these tests, but that
filename already belongs to the pre-run coverage-check batch (``inspect_data_coverage``
in ``fa.application.backtesting``); keeping the two apart avoids rewriting a
shipped, reviewed test module.  The deviation is recorded in
``02_g1_data_management.md`` §7.
"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone

from fa.data import coverage as module
from fa.utils.calendars import calendar_for

WINDOW = module.CoverageWindow(
    start=date(2024, 1, 2),
    end=date(2024, 1, 31),
    as_of=date(2024, 1, 31),
)


def us_calendar():
    return calendar_for("US")


def gb_calendar():
    return calendar_for("GB")


def series(key, days, *, market="US", currency="USD", pit=None, unknown=0, duplicates=0):
    return module.RawSeries(
        key=key,
        market=market,
        currency=currency,
        rows=tuple(sorted(days)),
        pit_visible=tuple(sorted(days if pit is None else pit)),
        unknown_rows=unknown,
        duplicate_rows=duplicates,
        last_available_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
    )


def build(raw, *, scope="price", window=WINDOW):
    return module.build_coverage_rows(
        [raw], scope=scope, window=window, calendar_for=calendar_for
    )


class CalendarDenominatorTests(unittest.TestCase):
    def test_us_and_gb_use_their_own_sessions(self) -> None:
        start, end = date(2025, 1, 6), date(2025, 1, 10)
        self.assertEqual(len(module.sessions_between(us_calendar(), start, end)), 4)
        self.assertEqual(len(module.sessions_between(gb_calendar(), start, end)), 5)

    def test_weekend_is_never_a_session(self) -> None:
        days = module.benchmark_sessions(date(2024, 1, 5), date(2024, 1, 8), calendar_for)
        self.assertEqual(days, (date(2024, 1, 5), date(2024, 1, 8)))

    def test_benchmark_sessions_matches_the_us_calendar(self) -> None:
        start, end = date(2024, 1, 2), date(2024, 1, 31)
        days = module.benchmark_sessions(start, end, calendar_for)
        self.assertEqual(len(days), 21)
        expected = module.sessions_between(calendar_for("US"), start, end)
        self.assertTrue(set(days).issubset(set(expected)))


class StatusTests(unittest.TestCase):
    def test_bands(self) -> None:
        self.assertEqual(module.classify_status(None), "missing")
        self.assertEqual(module.classify_status(1.0), "good")
        self.assertEqual(module.classify_status(0.95), "good")
        self.assertEqual(module.classify_status(0.9499), "warning")
        self.assertEqual(module.classify_status(0.80), "warning")
        self.assertEqual(module.classify_status(0.5), "poor")
        self.assertEqual(module.classify_status(0.0), "invalid")


class BuildRowTests(unittest.TestCase):
    def test_complete_series_is_good(self) -> None:
        days = module.sessions_between(us_calendar(), WINDOW.start, WINDOW.end)
        row = build(series("LLY", days))[0]
        self.assertEqual(row.status, "good")
        self.assertEqual(row.covered_sessions, row.expected_sessions)
        self.assertEqual(row.coverage, 1.0)
        self.assertEqual(row.first_date, WINDOW.start)

    def test_empty_series_is_missing(self) -> None:
        row = build(series("LLY", []))[0]
        self.assertEqual(row.status, "missing")
        self.assertEqual(row.rows, 0)
        self.assertIsNone(row.first_date)
        self.assertEqual(row.coverage, 0.0)

    def test_mid_window_holes_become_missing_dates(self) -> None:
        days = list(module.sessions_between(us_calendar(), WINDOW.start, WINDOW.end))
        dropped = days[3]
        row = build(series("LLY", days[:3] + days[4:]))[0]
        self.assertIn(dropped, row.missing_dates)
        self.assertLess(row.coverage, 1.0)

    def test_unknown_rows_are_not_pit_visible(self) -> None:
        days = module.sessions_between(us_calendar(), WINDOW.start, WINDOW.end)
        row = build(series("LLY", days, pit=days[:-2], unknown=2))[0]
        self.assertEqual(row.unknown_rows, 2)
        self.assertEqual(row.pit_visible_rows, row.rows - 2)

    def test_fx_denominator_uses_the_benchmark_calendar(self) -> None:
        days = module.benchmark_sessions(WINDOW.start, WINDOW.end, calendar_for)
        self.assertEqual(len(days), 21)
        row = build(series("USD", days, market="", currency="USD"), scope="fx")[0]
        self.assertEqual(row.status, "good")
        self.assertEqual(row.coverage, 1.0)

    def test_benchmark_scope_is_accepted_and_classified(self) -> None:
        days = module.benchmark_sessions(WINDOW.start, WINDOW.end, calendar_for)
        row = build(series(".NDX", days, market="US", currency="USD"), scope="benchmark")[0]
        self.assertEqual(row.status, "good")
        self.assertEqual(row.coverage, 1.0)
        missing = build(
            module.RawSeries(key=".NDX", market="US", currency="USD"), scope="benchmark"
        )[0]
        self.assertEqual(missing.status, "missing")
        self.assertEqual(missing.expected_sessions, 21)


class GapTests(unittest.TestCase):
    def test_no_rows_is_an_error(self) -> None:
        gaps = module.detect_gaps(
            build(series("LLY", [])), window=WINDOW, calendar_for=calendar_for
        )
        self.assertEqual([gap.kind for gap in gaps], ["no_rows"])
        self.assertEqual(gaps[0].severity, "error")

    def test_missing_start_matches_the_gbp_shape(self) -> None:
        window = module.CoverageWindow(
            start=date(2023, 11, 27), end=date(2026, 11, 26), as_of=date(2026, 11, 27)
        )
        stored = module.benchmark_sessions(date(2026, 11, 3), date(2026, 11, 26), calendar_for)
        row = module.build_coverage_rows(
            [series("GBP", stored, market="", currency="GBP")],
            scope="fx",
            window=window,
            calendar_for=calendar_for,
        )[0]
        gaps = module.detect_gaps([row], window=window, calendar_for=calendar_for)
        start = next(gap for gap in gaps if gap.kind == "missing_start")
        self.assertEqual(start.start, date(2023, 11, 27))
        self.assertEqual(start.end, date(2026, 11, 2))
        self.assertEqual(start.missing_sessions, 736)
        self.assertEqual(start.severity, "error")

    def test_mid_session_hole_is_reported(self) -> None:
        days = list(module.sessions_between(us_calendar(), WINDOW.start, WINDOW.end))
        row = build(series("LLY", days[:2] + days[3:]))[0]
        gaps = module.detect_gaps([row], window=WINDOW, calendar_for=calendar_for)
        hole = next(gap for gap in gaps if gap.kind == "missing_sessions")
        self.assertEqual(hole.start, days[2])
        self.assertEqual(hole.missing_sessions, 1)
        self.assertEqual(hole.severity, "error")

    def test_stale_series_is_a_warning(self) -> None:
        window = module.CoverageWindow(
            start=date(2024, 1, 2), end=date(2024, 1, 31), as_of=date(2024, 1, 31)
        )
        sessions = module.sessions_between(us_calendar(), window.start, window.end)
        row = build(series("LLY", sessions[:-10]))[0]
        gaps = module.detect_gaps([row], window=window, calendar_for=calendar_for)
        stale = next(gap for gap in gaps if gap.kind == "stale")
        self.assertEqual(stale.severity, "warning")
        self.assertGreater(stale.missing_sessions, 3)

    def test_duplicate_rows_are_flagged_not_counted(self) -> None:
        days = module.sessions_between(us_calendar(), WINDOW.start, WINDOW.end)
        row = build(series("LLY", days, duplicates=3))[0]
        gaps = module.detect_gaps([row], window=WINDOW, calendar_for=calendar_for)
        duplicate = next(gap for gap in gaps if gap.kind == "duplicate")
        self.assertEqual(duplicate.severity, "info")
        self.assertEqual(row.pit_visible_rows, row.rows)


class IssueKindTests(unittest.TestCase):
    def test_categories(self) -> None:
        cases = {
            "no data returned": "no_data",
            "empty payload": "no_data",
            "request timeout": "network",
            "Connection reset": "network",
            "invalid close": "invalid",
            "NaN in column": "invalid",
            "available_at 缺失": "pit_not_visible",
            "尚未公布": "pit_not_visible",
            "database has no rows": "db_missing",
            "something odd": "unknown",
            "": "unknown",
        }
        for reason, expected in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(module.issue_kind(reason), expected)


class ValidationTests(unittest.TestCase):
    def test_window_rejects_inverted_or_late_ranges(self) -> None:
        with self.assertRaises(ValueError):
            module.CoverageWindow(start=date(2024, 2, 1), end=date(2024, 1, 1), as_of=date(2024, 2, 1))
        with self.assertRaises(ValueError):
            module.CoverageWindow(start=date(2024, 1, 1), end=date(2024, 1, 5), as_of=date(2024, 1, 4))

    def test_row_rejects_bad_status_and_ranges(self) -> None:
        base = dict(
            scope="price",
            key="LLY",
            market="US",
            currency="USD",
            rows=1,
            first_date=WINDOW.start,
            last_date=WINDOW.start,
            expected_sessions=1,
            covered_sessions=1,
            coverage=1.0,
            pit_visible_rows=1,
            unknown_rows=0,
            last_available_at=None,
            status="good",
        )
        module.CoverageRow(**base)
        with self.assertRaises(ValueError):
            module.CoverageRow(**{**base, "status": "great"})
        with self.assertRaises(ValueError):
            module.CoverageRow(**{**base, "coverage": 1.2})
        with self.assertRaises(ValueError):
            module.CoverageRow(**{**base, "covered_sessions": 2})

    def test_benchmark_scope_validates_like_the_others(self) -> None:
        base = dict(
            scope="benchmark",
            key=".NDX",
            market="US",
            currency="USD",
            rows=1,
            first_date=WINDOW.start,
            last_date=WINDOW.start,
            expected_sessions=1,
            covered_sessions=1,
            coverage=1.0,
            pit_visible_rows=1,
            unknown_rows=0,
            last_available_at=None,
            status="good",
        )
        module.CoverageRow(**base)
        with self.assertRaises(ValueError):
            module.CoverageRow(**{**base, "status": "great"})

    def test_build_rejects_unknown_scope(self) -> None:
        with self.assertRaises(ValueError):
            module.build_coverage_rows([], scope="rates", window=WINDOW, calendar_for=calendar_for)


if __name__ == "__main__":
    unittest.main()
