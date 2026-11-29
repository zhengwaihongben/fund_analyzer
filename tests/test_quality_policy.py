# -*- coding: utf-8 -*-
"""QDII-D3 estimation-quality policy (D3-01 … D3-04).

This module pins the new quality vocabulary, the named thresholds and the
six-dimension assessment used by the QDII estimation path:

* ``QualityGrade.UNUSABLE`` and the dimension vocabulary (D3-01/D3-02).
* ``QualityDimension`` / ``QualityPolicy`` serialisation (D3-03).
* ``assess_qdii_quality`` decision rules and their boundaries (D3-04).

The thresholds are **defaults**: QDII-D4 is expected to calibrate them against
historical samples, so the tests assert the documented values rather than a
"correct" one. ``assess_quality`` (the frozen compatibility layer) is covered by
``tests/test_models.py`` and must keep its old behaviour (D3-06).
"""
from __future__ import annotations

import unittest
from datetime import date
from types import SimpleNamespace

from fa.data.quality_policy import assess_qdii_quality
from fa.models.return_result import MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE
from fa.utils.calendars import get_calendar
from fa.utils.data_quality import (
    DIMENSION_FAIL,
    DIMENSION_OK,
    DIMENSION_STATUSES,
    DIMENSION_UNKNOWN,
    DIMENSION_WARN,
    QUALITY_BLOCKING_LABELS,
    QUALITY_BLOCKING_REASONS,
    QUALITY_DIMENSION_LABELS,
    QUALITY_DIMENSIONS,
    QUALITY_GRADE_LABELS,
    QUALITY_LOW_FX_COVERAGE,
    QUALITY_LOW_HOLDINGS_COVERAGE,
    QUALITY_LOW_PRICE_COVERAGE,
    QUALITY_LOW_VALUATION_COVERAGE,
    QUALITY_UNCOVERED_THRESHOLD,
    QUALITY_UNUSABLE_VALUATION_COVERAGE,
    QualityDimension,
    QualityGrade,
    QualityPolicy,
    QualityReport,
    grade_for,
    output_policy,
)

FULL_PORTFOLIO = {"holdings_scope": "full_portfolio", "pit_status": "verified-safe"}
AS_OF = date(2025, 6, 10)
US_CALENDAR = get_calendar("US")


def _row(status: str = "ok", weight: float = 1.0, asset_type: str = "stock",
         currency: str = "USD", **fields: object) -> dict[str, object]:
    data: dict[str, object] = {
        "status": status, "weight": weight,
        "asset_type": asset_type, "currency": currency,
    }
    data.update(fields)
    return data


def _valuation(coverage: float, uncovered: float | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        holdings_coverage=1.0,
        price_coverage=1.0,
        fx_coverage=1.0,
        valuation_coverage=coverage,
        uncovered_weight=(1.0 - coverage) if uncovered is None else uncovered,
    )


def _trading_day_back(sessions: int, start: date = AS_OF) -> date:
    """``start`` 之前第 ``sessions`` 個交易日（含跨週末）。"""
    day = start
    for _ in range(sessions + 1):
        day = US_CALENDAR.previous_trading_day(day)
    return day


def _codes(report: QualityReport) -> list[str]:
    return list(report.blocking_reasons)


class QualityVocabularyTests(unittest.TestCase):
    def test_dimensions_are_the_six_ordered_axes(self) -> None:
        self.assertEqual(
            QUALITY_DIMENSIONS,
            ("holdings", "price", "fx", "mapping", "pit", "valuation"))
        self.assertEqual(set(QUALITY_DIMENSION_LABELS), set(QUALITY_DIMENSIONS))
        self.assertEqual(DIMENSION_STATUSES, ("ok", "warn", "fail", "unknown"))

    def test_dimension_requires_a_known_name_and_status(self) -> None:
        with self.assertRaises(ValueError):
            QualityDimension("bench")
        with self.assertRaises(ValueError):
            QualityDimension("price", "bad")
        unknown = QualityDimension("fx")
        self.assertEqual(unknown.status, DIMENSION_UNKNOWN)
        self.assertIsNone(unknown.coverage)
        priced = QualityDimension("price", DIMENSION_FAIL, 0.25, "x")
        self.assertEqual(
            priced.to_dict(),
            {"name": "price", "status": "fail", "coverage": 0.25, "detail": "x"})

    def test_grade_has_unusable_and_every_grade_has_a_label(self) -> None:
        self.assertEqual(QualityGrade.UNUSABLE.value, "unusable")
        self.assertIs(QualityGrade("unusable"), QualityGrade.UNUSABLE)
        self.assertFalse(QualityGrade.UNUSABLE.is_usable)
        self.assertTrue(QualityGrade.HIGH.is_usable)
        self.assertEqual(set(QUALITY_GRADE_LABELS), {g.value for g in QualityGrade})

    def test_from_score_stays_available_but_is_documented_deprecated(self) -> None:
        # 裁決 D3-06：舊入口保留，但不得是唯一入口。
        self.assertIs(QualityGrade.from_score(90.0), QualityGrade.HIGH)
        self.assertIs(QualityGrade.from_score(10.0), QualityGrade.LOW)
        self.assertIn("deprecat", (QualityGrade.from_score.__doc__ or "").lower())

    def test_thresholds_are_named_floats(self) -> None:
        expected = {
            "QUALITY_UNUSABLE_VALUATION_COVERAGE": 0.10,
            "QUALITY_LOW_HOLDINGS_COVERAGE": 0.50,
            "QUALITY_LOW_VALUATION_COVERAGE": 0.50,
            "QUALITY_LOW_PRICE_COVERAGE": 0.50,
            "QUALITY_LOW_FX_COVERAGE": 0.50,
            "QUALITY_UNCOVERED_THRESHOLD": 0.001,
        }
        actual = {
            "QUALITY_UNUSABLE_VALUATION_COVERAGE": QUALITY_UNUSABLE_VALUATION_COVERAGE,
            "QUALITY_LOW_HOLDINGS_COVERAGE": QUALITY_LOW_HOLDINGS_COVERAGE,
            "QUALITY_LOW_VALUATION_COVERAGE": QUALITY_LOW_VALUATION_COVERAGE,
            "QUALITY_LOW_PRICE_COVERAGE": QUALITY_LOW_PRICE_COVERAGE,
            "QUALITY_LOW_FX_COVERAGE": QUALITY_LOW_FX_COVERAGE,
            "QUALITY_UNCOVERED_THRESHOLD": QUALITY_UNCOVERED_THRESHOLD,
        }
        for name, value in actual.items():
            with self.subTest(name=name):
                self.assertIsInstance(value, float)
                self.assertAlmostEqual(value, expected[name], places=12)

    def test_unusable_floor_matches_the_return_calculator_floor(self) -> None:
        # 同源：估算端與報酬計算端不得各自漂移。
        self.assertEqual(
            QUALITY_UNUSABLE_VALUATION_COVERAGE,
            MIN_VALUATION_COVERAGE_FOR_POINT_ESTIMATE)

    def test_blocking_reason_vocabulary_is_closed_and_labelled(self) -> None:
        codes = QUALITY_BLOCKING_REASONS
        # D5-09 added mapping-asset-type-deferred to the closed vocabulary.
        self.assertEqual(len(codes), 20)
        self.assertEqual(len(set(codes)), 20)
        self.assertEqual(codes[0], "no-usable-holdings")
        self.assertEqual(codes[-1], "uncovered-weight")
        self.assertEqual(set(QUALITY_BLOCKING_LABELS), set(codes))
        self.assertIn("valuation-coverage-below-floor", codes)
        self.assertIn("valuation-coverage-low", codes)
        self.assertIn("price-stale", codes)
        self.assertIn("mapping-asset-type-deferred", codes)
        for code in codes:
            with self.subTest(code=code):
                self.assertTrue(QUALITY_BLOCKING_LABELS[code])

    def test_blocking_vocabulary_orders_price_stale_before_scope_partial(self) -> None:
        # 排序是辭彙表順序（不是插入順序）；此對照組固定方向。
        index = {code: position for position, code in enumerate(QUALITY_BLOCKING_REASONS)}
        self.assertLess(index["price-stale"], index["holdings-scope-partial"])


class QualityReportTests(unittest.TestCase):
    def test_empty_report_is_constructible_and_serialisable(self) -> None:
        report = QualityReport()
        self.assertEqual(report.dimensions, [])
        self.assertEqual(report.blocking_reasons, [])
        self.assertIsNone(report.dimension("price"))
        data = report.to_dict()
        self.assertEqual(
            set(data),
            {"grade", "score", "coverage_ratio", "stale_weight", "excluded_weight",
             "assumption_weight", "calendar_fallback", "reasons", "dimensions",
             "blocking_reasons", "policy"})
        self.assertEqual(data["dimensions"], [])
        self.assertEqual(data["blocking_reasons"], [])
        self.assertEqual(data["policy"]["grade"], QualityGrade.UNKNOWN.value)
        self.assertIn("show_point_estimate", data["policy"])

    def test_dimension_lookup_returns_the_named_axis(self) -> None:
        report = QualityReport(
            dimensions=[QualityDimension("price", DIMENSION_WARN, 0.75, "d")],
            blocking_reasons=["price-stale"])
        found = report.dimension("price")
        self.assertIsNotNone(found)
        self.assertEqual(found.coverage, 0.75)
        self.assertIsNone(report.dimension("valuation"))

    def test_policy_property_matches_output_policy(self) -> None:
        report = QualityReport(grade=QualityGrade.LOW, blocking_reasons=["price-coverage-low"])
        self.assertEqual(report.policy.to_dict(), output_policy(report).to_dict())
        self.assertTrue(report.policy.show_point_estimate)
        self.assertEqual(report.policy.emphasis, "muted")

    def test_policy_rejects_an_unknown_emphasis(self) -> None:
        with self.assertRaises(ValueError):
            QualityPolicy(QualityGrade.LOW, True, "loud", "banner")
        policy = QualityPolicy(
            QualityGrade.LOW, True, "muted", "banner", ("price-coverage-low",))
        self.assertEqual(
            policy.to_dict(),
            {"grade": "low", "show_point_estimate": True, "emphasis": "muted",
             "banner": "banner", "blocking_reasons": ["price-coverage-low"]})


class GradeForTests(unittest.TestCase):
    def test_clean_dimensions_grade_high(self) -> None:
        dims = [QualityDimension(name) for name in QUALITY_DIMENSIONS]
        self.assertIs(grade_for(dims, []), QualityGrade.HIGH)

    def test_warn_dimension_or_warn_code_grade_medium(self) -> None:
        dims = [QualityDimension(name) for name in QUALITY_DIMENSIONS]
        dims[3] = QualityDimension("mapping", DIMENSION_WARN, 1.0, "d")
        self.assertIs(grade_for(dims, []), QualityGrade.MEDIUM)
        clean = [QualityDimension(name) for name in QUALITY_DIMENSIONS]
        self.assertIs(grade_for(clean, ["price-stale"]), QualityGrade.MEDIUM)

    def test_low_code_dominates_medium(self) -> None:
        dims = [QualityDimension(name) for name in QUALITY_DIMENSIONS]
        self.assertIs(
            grade_for(dims, ["price-stale", "price-coverage-low"]),
            QualityGrade.LOW)

    def test_unusable_code_dominates_everything(self) -> None:
        dims = [QualityDimension(name) for name in QUALITY_DIMENSIONS]
        self.assertIs(
            grade_for(dims, ["valuation-coverage-below-floor"]),
            QualityGrade.UNUSABLE)
        self.assertIs(
            grade_for(dims, ["pit-unsafe", "price-stale"]),
            QualityGrade.UNUSABLE)

    def test_fail_dimension_without_code_degrades_conservatively(self) -> None:
        dims = [QualityDimension(name) for name in QUALITY_DIMENSIONS]
        dims[4] = QualityDimension("pit", DIMENSION_FAIL)
        self.assertIs(grade_for(dims, []), QualityGrade.LOW)


class OutputPolicyTests(unittest.TestCase):
    def test_grade_maps_to_show_and_emphasis(self) -> None:
        expected = {
            QualityGrade.HIGH: (True, "normal"),
            QualityGrade.MEDIUM: (True, "normal"),
            QualityGrade.LOW: (True, "muted"),
            QualityGrade.UNUSABLE: (False, "suppressed"),
            QualityGrade.UNKNOWN: (True, "muted"),
        }
        for grade, (show, emphasis) in expected.items():
            with self.subTest(grade=grade.value):
                policy = output_policy(QualityReport(grade=grade))
                self.assertIs(policy.show_point_estimate, show)
                self.assertEqual(policy.emphasis, emphasis)
                self.assertTrue(policy.banner)

    def test_policy_carries_the_blocking_reasons(self) -> None:
        report = QualityReport(
            grade=QualityGrade.UNUSABLE,
            blocking_reasons=["valuation-coverage-below-floor"])
        policy = output_policy(report)
        self.assertEqual(
            policy.blocking_reasons, ("valuation-coverage-below-floor",))


class AssessQdiiQualityTests(unittest.TestCase):
    def test_full_portfolio_with_complete_data_is_high(self) -> None:
        report = assess_qdii_quality(
            [_row(weight=0.5), _row(weight=0.5, asset_type="etf")],
            holdings=dict(FULL_PORTFOLIO))
        self.assertEqual([item.name for item in report.dimensions], list(QUALITY_DIMENSIONS))
        self.assertIs(report.grade, QualityGrade.HIGH)
        self.assertEqual(report.blocking_reasons, [])
        self.assertEqual({item.status for item in report.dimensions}, {DIMENSION_OK})
        self.assertTrue(report.policy.show_point_estimate)

    def test_unusable_below_the_valuation_floor(self) -> None:
        report = assess_qdii_quality(
            [_row()], valuation=_valuation(0.05), holdings=dict(FULL_PORTFOLIO))
        self.assertIs(report.grade, QualityGrade.UNUSABLE)
        self.assertIn("valuation-coverage-below-floor", report.blocking_reasons)
        self.assertFalse(report.policy.show_point_estimate)

    def test_valuation_floor_boundary(self) -> None:
        below = assess_qdii_quality(
            [_row()], valuation=_valuation(0.0999), holdings=dict(FULL_PORTFOLIO))
        self.assertIs(below.grade, QualityGrade.UNUSABLE)
        self.assertIn("valuation-coverage-below-floor", below.blocking_reasons)
        edge = assess_qdii_quality(
            [_row()], valuation=_valuation(QUALITY_UNUSABLE_VALUATION_COVERAGE),
            holdings=dict(FULL_PORTFOLIO))
        self.assertIs(edge.grade, QualityGrade.LOW)
        self.assertIn("valuation-coverage-low", edge.blocking_reasons)
        self.assertNotIn("valuation-coverage-below-floor", edge.blocking_reasons)

    def test_valuation_low_boundary(self) -> None:
        below = assess_qdii_quality(
            [_row()], valuation=_valuation(0.4999), holdings=dict(FULL_PORTFOLIO))
        self.assertIs(below.grade, QualityGrade.LOW)
        self.assertIn("valuation-coverage-low", below.blocking_reasons)
        edge = assess_qdii_quality(
            [_row()], valuation=_valuation(QUALITY_LOW_VALUATION_COVERAGE),
            holdings=dict(FULL_PORTFOLIO))
        self.assertNotIn("valuation-coverage-low", edge.blocking_reasons)
        # 未覆蓋權重仍在，所以不是 high，但不再是 low。
        self.assertIs(edge.grade, QualityGrade.MEDIUM)
        self.assertIn("uncovered-weight", edge.blocking_reasons)

    def test_stale_price_only_lowers_to_medium(self) -> None:
        report = assess_qdii_quality(
            [_row(status="stale-price", weight=0.5), _row(weight=0.5)],
            holdings=dict(FULL_PORTFOLIO))
        self.assertIs(report.grade, QualityGrade.MEDIUM)
        self.assertIn("price-stale", report.blocking_reasons)
        self.assertTrue(report.policy.show_point_estimate)

    def test_freshness_lag_beyond_two_sessions_adds_price_stale(self) -> None:
        def report_for(lag: int) -> QualityReport:
            return assess_qdii_quality(
                [_row(target_price_date=_trading_day_back(lag),
                      target_fx_date=_trading_day_back(0))],
                as_of=AS_OF,
                holdings=dict(FULL_PORTFOLIO))

        self.assertIs(report_for(2).grade, QualityGrade.HIGH)
        stale = report_for(3)
        self.assertIn("price-stale", stale.blocking_reasons)
        self.assertIs(stale.grade, QualityGrade.MEDIUM)

    def test_uncovered_weight_threshold_boundary(self) -> None:
        at_edge = assess_qdii_quality(
            [_row()],
            valuation=_valuation(1.0 - QUALITY_UNCOVERED_THRESHOLD, QUALITY_UNCOVERED_THRESHOLD),
            holdings=dict(FULL_PORTFOLIO))
        self.assertNotIn("uncovered-weight", at_edge.blocking_reasons)
        self.assertIs(at_edge.grade, QualityGrade.HIGH)
        above = assess_qdii_quality(
            [_row()], valuation=_valuation(0.998, 0.002),
            holdings=dict(FULL_PORTFOLIO))
        self.assertIn("uncovered-weight", above.blocking_reasons)
        self.assertIs(above.grade, QualityGrade.MEDIUM)

    def test_top10_scope_caps_the_grade_at_medium(self) -> None:
        report = assess_qdii_quality(
            [_row()],
            holdings={"holdings_scope": "top10", "pit_status": "verified-safe"})
        self.assertIs(report.grade, QualityGrade.MEDIUM)
        self.assertIn("holdings-scope-partial", report.blocking_reasons)
        self.assertEqual(report.dimension("holdings").status, DIMENSION_WARN)

    def test_pit_unsafe_is_unusable(self) -> None:
        report = assess_qdii_quality(
            [_row()],
            holdings={"holdings_scope": "full_portfolio", "pit_status": "unsafe"})
        self.assertIs(report.grade, QualityGrade.UNUSABLE)
        self.assertIn("pit-unsafe", report.blocking_reasons)
        self.assertFalse(report.policy.show_point_estimate)

    def test_degraded_provider_is_a_warning(self) -> None:
        report = assess_qdii_quality(
            [_row()], holdings=dict(FULL_PORTFOLIO),
            providers={"price": {"status": "degraded"}})
        self.assertIs(report.grade, QualityGrade.MEDIUM)
        self.assertIn("provider-degraded", report.blocking_reasons)

    def test_blocking_reasons_follow_the_vocabulary_order(self) -> None:
        report = assess_qdii_quality(
            [_row(status="stale-price", weight=0.5, asset_type="stock"),
             _row(weight=0.5)],
            holdings={"holdings_scope": "top10", "pit_status": "verified-safe"})
        codes = _codes(report)
        self.assertIn("price-stale", codes)
        self.assertIn("holdings-scope-partial", codes)
        self.assertLess(codes.index("price-stale"), codes.index("holdings-scope-partial"))

    def test_base_nav_staleness_and_calendar_fallback_are_context_codes(self) -> None:
        report = assess_qdii_quality(
            [_row()], holdings=dict(FULL_PORTFOLIO),
            base_nav_fresh=False, calendar_fallback=True)
        self.assertIn("base-nav-stale", report.blocking_reasons)
        self.assertIn("calendar-fallback", report.blocking_reasons)
        self.assertIs(report.grade, QualityGrade.MEDIUM)

    def test_no_usable_rows_is_unusable(self) -> None:
        report = assess_qdii_quality(
            [_row(status="missing-price"), _row(status="missing-fx")],
            holdings=dict(FULL_PORTFOLIO))
        self.assertIs(report.grade, QualityGrade.UNUSABLE)
        self.assertIn("no-usable-holdings", report.blocking_reasons)
        self.assertEqual(report.blocking_reasons[0], "no-usable-holdings")


if __name__ == "__main__":
    unittest.main()
