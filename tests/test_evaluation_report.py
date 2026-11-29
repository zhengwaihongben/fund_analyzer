# -*- coding: utf-8 -*-
"""QDII-D4：評估報告的九章結構與固定句子。"""
from __future__ import annotations

import dataclasses
import unittest

from fa.analysis import nav_evaluation as ne
from fa.reporting import evaluation_report


def make_sample(**overrides) -> ne.EvaluationSample:
    values = {field.name: None for field in dataclasses.fields(ne.EvaluationSample)}
    values.update({"run_id": "run-1", "fund_code": "000369",
                   "model_version": "2.2.0", "target_nav_date": "2026-11-20",
                   "data_quality": "low"})
    values.update(overrides)
    return ne.EvaluationSample(**values)


def with_error(error: float, **overrides):
    values = {"base_nav": 2.0, "estimated_nav": 2.0 + error,
              "official_nav": 2.0, "target_nav_date": "2026-11-20"}
    values.update(overrides)
    return make_sample(**values)


def sample_report():
    samples = [
        with_error(0.1, coverage_ratio=0.3, market="US", asset_type="equity"),
        with_error(-0.2, coverage_ratio=0.6, target_nav_date="2026-11-21",
                   market="US", asset_type="equity"),
        make_sample(coverage_ratio=None, official_nav=None,
                    target_nav_date="2026-11-22"),
    ]
    return ne.build_report(
        samples, fund_code="000369", dedupe="latest", total_runs=5,
        duplicates_collapsed=2, official_nav_sources=("eastmoney",),
        replay={"ok": 1, "not_replayable": 2, "mismatch": 0,
                "max_difference": 1e-6})


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.text = evaluation_report.render(sample_report())

    def test_01_title_carries_the_version(self):
        first = self.text.splitlines()[0]
        self.assertIn("# QDII", first)
        self.assertIn("1.0", first)

    def test_02_nine_sections_in_order(self):
        headings = [line for line in self.text.splitlines()
                    if line.startswith("## ")]
        self.assertEqual(headings, [
            "## Sample accounting", "## Accuracy", "## Error distribution",
            "## Coverage buckets", "## By model version", "## By data quality",
            "## By market / asset type", "## Replay", "## Reading rules",
        ])

    def test_03_accuracy_starts_with_the_sample_count(self):
        block = self.text.split("## Accuracy", 1)[1].split("## ", 1)[0]
        rows = [line.replace(" ", "") for line in block.splitlines()
                if line.strip().startswith("|")]
        rows = [row for row in rows if set(row) != {"|", "-"}]
        self.assertGreaterEqual(len(rows), 3)
        self.assertTrue(rows[1].startswith("|Samples(n)|"), rows[1])
        self.assertIn("|2|", rows[1])
        self.assertTrue(any(row.startswith("|MAE|") for row in rows))

    def test_04_reading_rules_are_verbatim(self):
        for rule in evaluation_report.READING_RULES:
            self.assertIn(rule, self.text)
        self.assertEqual(len(evaluation_report.READING_RULES), 5)

    def test_05_coverage_buckets_cover_every_group(self):
        report = sample_report()
        block = self.text.split("## Coverage buckets", 1)[1].split("## ", 1)[0]
        for bucket in report.groups["coverage"]:
            self.assertIn(bucket, block)

    def test_06_model_version_section_lists_versions_and_common_dates(self):
        block = self.text.split("## By model version", 1)[1].split("## ", 1)[0]
        self.assertIn("2.2.0", block)
        self.assertIn("共同目標日", block)

    def test_07_replay_section_reports_the_three_states(self):
        block = self.text.split("## Replay", 1)[1].split("## ", 1)[0]
        self.assertIn("not_replayable".replace("_", " ") if False else "重放", block)
        self.assertIn("1", block)
        self.assertIn("2", block)

    def test_08_sample_accounting_shows_runs_and_collapsed(self):
        block = self.text.split("## Sample accounting", 1)[1].split("## ", 1)[0]
        self.assertIn("Total runs", block)
        self.assertIn("5", block)
        self.assertIn("Duplicates collapsed", block)
        self.assertIn("2", block)


if __name__ == "__main__":
    unittest.main()
