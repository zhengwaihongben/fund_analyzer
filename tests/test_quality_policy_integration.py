# -*- coding: utf-8 -*-
"""QDII-D3 quality *wiring* tests (D3-05, D3-07, D3-08, D3-09, D3-11).

``tests/test_quality_policy.py`` pins the pure policy module; this file pins the
places that consume it:

* ``fa.analysis.nav_estimator`` calls the new assessment exactly once and stores
  ``quality`` + ``quality_policy`` on the record (D3-05).
* ``EstimationView.quality`` / ``quality_source`` and ``quality_detail`` (D3-07),
  including the "明細不可得" fallback for DB-only reads (裁決 D3-B).
* GUI headline/summary/detail lines (D3-08) and the Markdown report (D3-09).
* ``formatting.quality_text`` understands ``unusable`` while still tolerating
  the legacy ``partial`` / ``ok`` values (D3-11).
"""
from __future__ import annotations

import ast
import pathlib
import unittest
from typing import Any

from fa.application.estimation import EstimationView, quality_detail
from fa.gui import formatting
from fa.gui.qdii_estimate import headline_text, quality_lines, summary_fields
from fa.reporting import estimation_report
from fa.utils.data_quality import (
    QUALITY_BLOCKING_LABELS,
    QUALITY_DIMENSIONS,
    QualityGrade,
    QualityReport,
    output_policy,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]
NAV_ESTIMATOR = ROOT / "fa" / "analysis" / "nav_estimator.py"

_DIMENSION_NAMES = {
    "holdings": "持倉", "price": "價格", "fx": "匯率",
    "mapping": "對應", "pit": "時點", "valuation": "估值範圍",
}


def _quality(dimensions: int = 6, status: str = "ok", coverage: float = 1.0) -> dict[str, Any]:
    return {
        "grade": QualityGrade.HIGH.value,
        "score": 100.0,
        "dimensions": [
            {"name": name, "status": status, "coverage": coverage, "detail": "d"}
            for name in list(QUALITY_DIMENSIONS)[:dimensions]
        ],
        "blocking_reasons": [],
    }


def _policy(grade: str, show: bool = True, emphasis: str = "normal") -> dict[str, Any]:
    return {"grade": grade, "show_point_estimate": show, "emphasis": emphasis,
            "banner": "banner", "blocking_reasons": []}


def _view(**overrides: Any) -> EstimationView:
    record = {
        "run_id": "d3-integration",
        "fund_code": "000001",
        "model_version": "2.2.0",
        "status": "estimated",
        "estimated_nav": 2.0,
        "estimated_return": 0.01,
        "coverage_ratio": 1.0,
        "uncovered_weight": 0.0,
        "base_nav": 1.98,
        "data_quality": "high",
        "quality_score": 100.0,
    }
    record.update(overrides.pop("record", {}) or {})
    return EstimationView(mode=overrides.pop("mode", "stored"), record=record,
                          inputs=overrides.pop("inputs", {}),
                          warnings=overrides.pop("warnings", []),
                          asset_rows=overrides.pop("asset_rows", []),
                          quality=overrides.pop("quality", {}),
                          quality_source=overrides.pop("quality_source", ""))


class NavEstimatorWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = NAV_ESTIMATOR.read_text(encoding="utf-8")
        self.tree = ast.parse(self.source)

    def test_estimator_calls_the_new_assessment_once_and_the_old_one_never(self) -> None:
        called = [
            node.func.id for node in ast.walk(self.tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        ]
        self.assertEqual(called.count("assess_qdii_quality"), 1)
        self.assertEqual(called.count("assess_quality"), 0)

    def test_record_carries_quality_and_quality_policy(self) -> None:
        self.assertIn('"data_quality": quality.grade.value', self.source)
        self.assertIn('"quality_policy": policy.to_dict()', self.source)

    def test_policy_payload_has_the_documented_five_keys(self) -> None:
        policy = output_policy(QualityReport(
            grade=QualityGrade.UNUSABLE,
            blocking_reasons=["valuation-coverage-below-floor"]))
        payload = policy.to_dict()
        self.assertEqual(
            set(payload),
            {"grade", "show_point_estimate", "emphasis", "banner", "blocking_reasons"})
        self.assertFalse(payload["show_point_estimate"])
        # data_quality 寫入值域受限在 QualityGrade（舊列不回寫，裁決 D3-D）。
        self.assertIn(payload["grade"], {grade.value for grade in QualityGrade})


class QualityDetailTests(unittest.TestCase):
    def test_record_quality_wins(self) -> None:
        detail, source = quality_detail(
            {"run_id": "r1", "quality": {"grade": "low"}}, {})
        self.assertEqual(detail, {"grade": "low"})
        self.assertEqual(source, "record")

    def test_inputs_snapshot_is_the_fallback(self) -> None:
        detail, source = quality_detail(
            {"run_id": "r1"},
            {"snapshots": {"r1": {"quality": {"grade": "high"}}}})
        self.assertEqual(detail, {"grade": "high"})
        self.assertEqual(source, "inputs-snapshot")

    def test_db_only_read_reports_no_detail(self) -> None:
        # 裁決 D3-B：不得靜默空 dict，呼叫端要能判斷「明細不可得」。
        self.assertEqual(quality_detail({"run_id": "r1"}, {}), ({}, ""))
        self.assertEqual(quality_detail({"run_id": "r1"}, None), ({}, ""))

    def test_estimation_view_exposes_the_fields(self) -> None:
        fields = EstimationView.__dataclass_fields__
        self.assertIn("quality", fields)
        self.assertIn("quality_source", fields)
        view = _view(quality={"grade": "low"}, quality_source="record")
        self.assertEqual(view.as_dict()["quality"], {"grade": "low"})
        self.assertEqual(view.as_dict()["quality_source"], "record")
        self.assertEqual(_view().quality, {})


class FormattingTests(unittest.TestCase):
    def test_unusable_is_in_the_shared_vocabulary(self) -> None:
        self.assertEqual(formatting.quality_text("unusable"), "不可用")
        self.assertEqual(formatting.quality_text(QualityGrade.UNUSABLE.value), "不可用")
        self.assertEqual(formatting.quality_text("high"), "高")

    def test_legacy_values_are_still_displayed_as_stored(self) -> None:
        # 裁決 D3-D：舊列 partial/ok 原樣顯示，不改寫。
        self.assertEqual(formatting.quality_text("partial"), "部分覆蓋")
        self.assertEqual(formatting.quality_text("ok"), "正常")


class GuiHeadlineTests(unittest.TestCase):
    def test_estimated_high_has_no_quality_suffix(self) -> None:
        view = _view(record={"data_quality": "high", "estimated_return": 0.0123},
                     quality=_quality())
        self.assertEqual(headline_text(view), ("估算漲跌 +1.23%", ""))

    def test_low_grade_is_muted_and_labelled(self) -> None:
        view = _view(
            mode="live",
            record={"data_quality": "low", "estimated_return": 0.0123,
                    "quality_policy": {
                        "grade": "low", "show_point_estimate": True,
                        "emphasis": "muted", "banner": "b",
                        "blocking_reasons": ["price-coverage-low"]}})
        self.assertEqual(headline_text(view), ("估算漲跌 +1.23%（偏低）", "muted"))

    def test_unusable_never_shows_a_number(self) -> None:
        view = _view(
            mode="live",
            record={"data_quality": "unusable", "estimated_return": 0.5,
                    "quality_policy": {
                        "grade": "unusable", "show_point_estimate": False,
                        "emphasis": "suppressed", "banner": "b",
                        "blocking_reasons": ["valuation-coverage-below-floor"]}})
        self.assertEqual(headline_text(view), ("無法估算（品質不可用）", "muted"))

    def test_non_estimated_status_keeps_the_status_text(self) -> None:
        # 此分支沿用既有 status_text（D3 不改寫狀態詞彙），只確認仍是低強調。
        view = _view(record={"status": "insufficient-data", "estimated_return": None})
        text, emphasis = headline_text(view)
        self.assertTrue(text.startswith("無法估算（"))
        self.assertTrue(text.endswith("）"))
        self.assertIn("insufficient-data", text)
        self.assertEqual(emphasis, "muted")


class GuiQualityLinesTests(unittest.TestCase):
    def test_first_lines_are_grade_reasons_and_policy(self) -> None:
        view = _view(
            mode="live",
            inputs={},
            record={"status": "estimated", "estimated_return": 0.01,
                    "data_quality": "low", "holdings_scope": "top10",
                    "quality_policy": {
                        "grade": "low", "show_point_estimate": True,
                        "emphasis": "muted", "banner": "低度可信",
                        "blocking_reasons": ["price-coverage-low",
                                             "holdings-scope-partial"]}})
        lines = quality_lines(view)
        self.assertGreaterEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("品質等級：偏低（low）"))
        self.assertTrue(lines[1].startswith("阻斷原因："))
        self.assertIn(QUALITY_BLOCKING_LABELS["price-coverage-low"], lines[1])
        self.assertIn("(price-coverage-low)", lines[1].replace("（", "(").replace("）", ")"))
        self.assertTrue(lines[2].startswith("輸出政策："))
        self.assertIn("Top 10 揭露", "\n".join(lines))

    def test_missing_reasons_are_stated_not_omitted(self) -> None:
        view = _view(record={"data_quality": "high"}, quality=_quality())
        lines = quality_lines(view)
        self.assertTrue(lines[1].startswith("阻斷原因："))
        self.assertIn("（無）", lines[1])

    def test_enum_grade_is_rendered_as_text(self) -> None:
        # QD3-F1: a QualityGrade member in the policy/record must not surface
        # as ``QualityGrade.UNUSABLE`` in the GUI line.
        view = _view(record={
            "status": "estimated", "estimated_return": 0.01,
            "data_quality": QualityGrade.UNUSABLE,
            "quality_policy": _policy(QualityGrade.UNUSABLE, show=False,
                                      emphasis="suppressed")})
        lines = quality_lines(view)
        self.assertEqual(lines[0], "品質等級：不可用（unusable）")
        self.assertNotIn("QualityGrade", lines[0])


class GuiSummaryTests(unittest.TestCase):
    def test_summary_shows_the_score(self) -> None:
        view = _view(record={"data_quality": "low", "quality_score": 42.5},
                     quality={"grade": "low"})
        fields = dict(summary_fields(view))
        self.assertEqual(fields["資料品質"], "偏低（42.5）")

    def test_summary_marks_a_suppressed_estimate(self) -> None:
        view = _view(record={"data_quality": "unusable", "quality_score": 5.0,
                             "quality_policy": _policy("unusable", show=False,
                                                       emphasis="suppressed")})
        fields = dict(summary_fields(view))
        self.assertTrue(fields["資料品質"].startswith("不可用（5.0）"))
        self.assertIn("不可用", fields["資料品質"])


class ReportRenderTests(unittest.TestCase):
    def test_high_grade_report_has_the_dimension_table(self) -> None:
        view = _view(quality=_quality(), quality_source="record",
                     record={"quality_policy": _policy("high"), "data_quality": "high"})
        text = estimation_report.render(view)
        self.assertIn("### Quality dimensions", text)
        self.assertIn("### Blocking reasons", text)
        self.assertIn("Quality grade: high", text)
        self.assertIn("Point estimate shown: 是", text)
        positions = [text.find(f"| {label} |") for label in _DIMENSION_NAMES.values()]
        self.assertNotIn(-1, positions)
        self.assertEqual(positions, sorted(positions))

    def test_unusable_grade_hides_the_point_estimate(self) -> None:
        policy = {"grade": "unusable", "show_point_estimate": False,
                  "emphasis": "suppressed", "banner": "b",
                  "blocking_reasons": ["valuation-coverage-below-floor"]}
        quality = _quality(dimensions=1, status="fail", coverage=1.0)
        quality["grade"] = "unusable"
        quality["score"] = 5.0
        quality["dimensions"] = quality["dimensions"] + [
            {"name": "valuation", "status": "fail", "coverage": 0.05, "detail": "d"}]
        view = _view(record={"estimated_nav": 2.8, "estimated_return": 0.5,
                             "data_quality": "unusable", "quality_score": 5.0,
                             "quality_policy": policy},
                     quality=quality, quality_source="record")
        text = estimation_report.render(view)
        nav = text.split("## Asset contributions")[0]
        self.assertIn("| Estimated NAV | — |", nav)
        self.assertIn("| Estimated return | — |", nav)
        self.assertNotIn("2.8", nav)
        self.assertIn("Point estimate shown: 否", text)
        self.assertIn("`valuation-coverage-below-floor`", text)

    def test_missing_detail_says_so_instead_of_an_empty_table(self) -> None:
        view = _view(record={"data_quality": "medium", "quality_score": 70.0})
        text = estimation_report.render(view)
        self.assertIn(estimation_report.QUALITY_DETAIL_MISSING_TEXT, text)
        self.assertNotIn("| Dimension | Status | Coverage | Detail |", text)
        self.assertIn("Point estimate shown: 是", text)


if __name__ == "__main__":
    unittest.main()
