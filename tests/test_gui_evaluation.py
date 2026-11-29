# -*- coding: utf-8 -*-
"""QDII-D4：GUI 評估視窗的純函式。"""
from __future__ import annotations

import dataclasses
import unittest

from fa.analysis import nav_evaluation as ne
from fa.gui import evaluation_window as window


def make_sample(**overrides) -> ne.EvaluationSample:
    values = {field.name: None for field in dataclasses.fields(ne.EvaluationSample)}
    values.update({"run_id": "run-1", "fund_code": "000369",
                   "model_version": "2.2.0", "target_nav_date": "2026-11-20",
                   "data_quality": "low"})
    values.update(overrides)
    return ne.EvaluationSample(**values)


def sample_report():
    samples = [
        make_sample(base_nav=2.0, estimated_nav=2.1, official_nav=2.0,
                    coverage_ratio=0.3, target_nav_date="2026-11-20"),
        make_sample(base_nav=2.0, estimated_nav=None, official_nav=2.0,
                    coverage_ratio=0.6, target_nav_date="2026-11-21"),
        make_sample(base_nav=2.0, estimated_nav=2.0, official_nav=None,
                    coverage_ratio=None, target_nav_date="2026-11-22"),
    ]
    return ne.build_report(samples, fund_code="000369", total_runs=3)


class EvaluationWindowTests(unittest.TestCase):
    def test_01_columns_are_key_title_width_triples(self):
        columns = window.EVALUATION_COLUMNS
        self.assertGreaterEqual(len(columns), 8)
        for column in columns:
            self.assertEqual(len(column), 3)
        self.assertIn("state", [column[0] for column in columns])

    def test_02_rows_match_sample_count_and_column_count(self):
        report = sample_report()
        rows = window.evaluation_rows(report)
        self.assertEqual(len(rows), len(report.samples))
        for row in rows:
            self.assertEqual(len(row), len(window.EVALUATION_COLUMNS))
            self.assertTrue(all(isinstance(value, str) for value in row))

    def test_03_state_labels_are_chinese(self):
        report = sample_report()
        rows = window.evaluation_rows(report)
        labels = {row[2] for row in rows}
        self.assertEqual(labels, {"計入", "排除", "待官方 NAV"})

    def test_04_group_rows_list_every_bucket(self):
        report = sample_report()
        rows = window.group_rows(report, "coverage")
        self.assertGreaterEqual(len(rows), 2)
        self.assertGreaterEqual(len(rows[0]), 3)
        buckets = [row[0] for row in rows[1:]]
        for bucket in report.groups["coverage"]:
            self.assertIn(bucket, buckets)
        widths = {len(row) for row in rows}
        self.assertEqual(len(widths), 1)

    def test_05_unknown_dimension_is_rejected(self):
        with self.assertRaises(ValueError):
            window.group_rows(sample_report(), "nope")


if __name__ == "__main__":
    unittest.main()
