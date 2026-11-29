# -*- coding: utf-8 -*-
"""QDII-D4：``fa.analysis.nav_evaluation`` 的純函式契約（T-01…T-22）。"""
from __future__ import annotations

import dataclasses
import unittest
from datetime import date

from fa.analysis import nav_evaluation as ne

FIELD_NAMES = (
    "run_id", "fund_code", "fund_type", "model_version", "created_at",
    "target_nav_date", "base_nav_date", "base_nav", "estimated_nav",
    "estimated_return", "official_nav", "official_nav_source",
    "coverage_ratio", "uncovered_weight", "data_quality", "quality_score",
    "holdings_scope", "holdings_quarter", "disclosure_date",
    "disclosure_date_estimated", "look_ahead_status", "holdings_pit_status",
    "strict_pit", "status", "market", "asset_type", "price_provider",
    "fx_provider", "stale_price_weight", "stale_fx_weight",
    "mapping_failure_weight",
)


def make_sample(**overrides) -> ne.EvaluationSample:
    values: dict = {}
    for field in dataclasses.fields(ne.EvaluationSample):
        if field.type is bool or field.type == "bool":
            values[field.name] = False
        elif field.name.endswith(("_ratio", "_weight", "_score", "_nav",
                                  "_error", "_return", "_difference")):
            values[field.name] = None
        else:
            values[field.name] = None
    values.update({
        "run_id": "run-1",
        "fund_code": "000369",
        "model_version": "2.2.0",
        "created_at": "2026-11-20T01:00:00",
        "target_nav_date": "2026-11-20",
        "data_quality": "low",
    })
    values.update(overrides)
    return ne.EvaluationSample(**values)


def with_error(error: float, *, official: float = 2.0, **overrides):
    return make_sample(base_nav=official, estimated_nav=official + error,
                       official_nav=official, **overrides)


class ConstantTests(unittest.TestCase):
    def test_01_public_constants(self):
        self.assertEqual(ne.EVALUATION_VERSION, "1.0")
        self.assertEqual(ne.COVERAGE_BUCKET_EDGES, (0.0, 0.25, 0.5, 0.75))
        self.assertEqual(ne.COVERAGE_BUCKET_LABELS,
                         ("0-25%", "25-50%", "50-75%", "75-100%"))
        self.assertEqual(ne.ERROR_QUANTILES, (50, 90, 95))
        self.assertEqual(ne.REPLAY_NAV_TOLERANCE, 1e-4)
        self.assertEqual((ne.STATE_INCLUDED, ne.STATE_PENDING, ne.STATE_EXCLUDED),
                         ("included", "pending", "excluded"))
        self.assertEqual(
            (ne.REASON_OFFICIAL_MISSING, ne.REASON_ESTIMATE_MISSING,
             ne.REASON_OFFICIAL_NOT_POSITIVE),
            ("official-nav-missing", "estimate-missing",
             "official-nav-not-positive"))
        self.assertEqual(ne.UNKNOWN_LABEL, "unknown")
        self.assertEqual(ne.GROUP_KEYS, (
            "coverage", "data_quality", "fund_type", "holdings_scope",
            "holdings_quarter", "model_version", "fund_code", "market",
            "asset_type", "price_provider", "fx_provider"))
        self.assertIn("__all__", vars(ne))

    def test_02_sample_fields_are_frozen_and_ordered(self):
        self.assertTrue(dataclasses.is_dataclass(ne.EvaluationSample))
        self.assertEqual(tuple(f.name for f in dataclasses.fields(ne.EvaluationSample)),
                         FIELD_NAMES)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            make_sample().run_id = "other"  # type: ignore[misc]

    def test_03_error_properties_are_not_fields(self):
        names = {f.name for f in dataclasses.fields(ne.EvaluationSample)}
        for name in ("state", "exclusion_reason", "error", "absolute_error",
                     "relative_error"):
            self.assertNotIn(name, names)
            self.assertIsInstance(getattr(ne.EvaluationSample, name), property)


class StateMachineTests(unittest.TestCase):
    def test_04_included_sample_carries_both_errors(self):
        sample = with_error(0.1)
        self.assertEqual(sample.state, ne.STATE_INCLUDED)
        self.assertEqual(sample.exclusion_reason, "")
        self.assertAlmostEqual(sample.error, 0.1)
        self.assertAlmostEqual(sample.absolute_error, 0.1)
        self.assertAlmostEqual(sample.relative_error, 0.05)

    def test_05_error_keeps_its_sign(self):
        sample = with_error(-0.1)
        self.assertLess(sample.error, 0)
        self.assertAlmostEqual(sample.absolute_error, 0.1)
        self.assertAlmostEqual(sample.relative_error, -0.05)

    def test_06_pending_takes_priority_over_missing_estimate(self):
        sample = make_sample(estimated_nav=None, official_nav=None)
        self.assertEqual(sample.state, ne.STATE_PENDING)
        self.assertEqual(sample.exclusion_reason, ne.REASON_OFFICIAL_MISSING)
        self.assertIsNone(sample.error)
        self.assertIsNone(sample.absolute_error)
        self.assertIsNone(sample.relative_error)

    def test_07_missing_estimate_is_excluded(self):
        sample = make_sample(estimated_nav=None, official_nav=2.0)
        self.assertEqual(sample.state, ne.STATE_EXCLUDED)
        self.assertEqual(sample.exclusion_reason, ne.REASON_ESTIMATE_MISSING)

    def test_08_non_positive_official_is_excluded_without_relative_error(self):
        sample = make_sample(estimated_nav=2.1, official_nav=0.0)
        self.assertEqual(sample.state, ne.STATE_EXCLUDED)
        self.assertEqual(sample.exclusion_reason,
                         ne.REASON_OFFICIAL_NOT_POSITIVE)
        self.assertIsNotNone(sample.error)
        self.assertIsNone(sample.relative_error)


class MetricsTests(unittest.TestCase):
    def test_09_basic_metrics_use_included_samples_only(self):
        samples = [with_error(0.1), with_error(-0.1), with_error(0.0),
                   make_sample(estimated_nav=None)]
        metrics = ne.compute_error_metrics(samples)
        self.assertEqual((metrics["n"], metrics["pending"], metrics["excluded"],
                          metrics["total"]), (3, 1, 0, 4))
        self.assertAlmostEqual(metrics["mae"], 0.2 / 3)
        self.assertAlmostEqual(metrics["rmse"], (0.02 / 3) ** 0.5)
        self.assertAlmostEqual(metrics["mean_error"], 0.0)
        self.assertAlmostEqual(metrics["max_abs_error"], 0.1)

    def test_10_empty_metrics_are_none_not_zero(self):
        metrics = ne.compute_error_metrics([])
        self.assertEqual(metrics["n"], 0)
        for key in ("mae", "rmse", "mean_error", "max_abs_error", "mape",
                    "mean_coverage", "median_coverage", "first_target_date",
                    "last_target_date"):
            self.assertIsNone(metrics[key], key)
        self.assertEqual(metrics["zero_return_count"], 0)

    def test_11_mape_is_a_percentage_and_ignores_non_positive_nav(self):
        self.assertAlmostEqual(
            ne.compute_error_metrics([with_error(0.1)])["mape"], 5.0)
        excluded = ne.compute_error_metrics(
            [make_sample(estimated_nav=2.1, official_nav=0.0)])
        self.assertIsNone(excluded["mape"])

    def test_12_quantiles_are_linearly_interpolated(self):
        metrics = ne.compute_error_metrics(
            [with_error(0.0, official=100.0), with_error(10.0, official=100.0)])
        absolute = metrics["absolute_error_quantiles"]
        relative = metrics["relative_error_quantiles"]
        self.assertEqual(set(absolute), {50, 90, 95})
        self.assertAlmostEqual(absolute[50], 5.0)
        self.assertAlmostEqual(absolute[90], 9.0)
        self.assertAlmostEqual(absolute[95], 9.5)
        self.assertAlmostEqual(relative[50], 5.0)
        self.assertAlmostEqual(relative[95], 9.5)

    def test_13_coverage_aggregates_skip_missing_values(self):
        samples = [make_sample(coverage_ratio=0.30), make_sample(coverage_ratio=0.50),
                   make_sample(coverage_ratio=None)]
        metrics = ne.compute_error_metrics(samples)
        self.assertAlmostEqual(metrics["mean_coverage"], 0.4)
        self.assertAlmostEqual(metrics["median_coverage"], 0.4)
        empty = ne.compute_error_metrics([make_sample(coverage_ratio=None)])
        self.assertIsNone(empty["mean_coverage"])
        self.assertIsNone(empty["median_coverage"])

    def test_14_zero_return_count_uses_tolerance_and_included_state(self):
        samples = [make_sample(base_nav=2.0, estimated_nav=2.0, official_nav=2.0),
                   make_sample(base_nav=1.0, estimated_nav=1.0000000001,
                               official_nav=1.0),
                   make_sample(base_nav=1.0, estimated_nav=1.0, official_nav=None)]
        self.assertEqual(ne.compute_error_metrics(samples)["zero_return_count"], 2)


class BucketTests(unittest.TestCase):
    def test_15_bucket_boundaries(self):
        cases = {None: "unknown", -0.1: "unknown", 0.0: "0-25%",
                 0.2499: "0-25%", 0.25: "25-50%", 0.4999: "25-50%",
                 0.5: "50-75%", 0.7499: "50-75%", 0.75: "75-100%",
                 1.0: "75-100%", 1.5: "75-100%"}
        for value, expected in cases.items():
            self.assertEqual(ne.coverage_bucket(value), expected, value)
        self.assertEqual(ne.coverage_bucket("0.3"), "unknown")

    def test_16_groups_keep_every_sample_and_sort_unknown_last(self):
        samples = [
            with_error(0.1, market="NYQ", coverage_ratio=0.3),
            with_error(0.2, market="NYQ", coverage_ratio=0.3),
            with_error(0.3, market="", coverage_ratio=0.9),
            make_sample(market="AMS", coverage_ratio=0.6,
                        base_nav=2.0, estimated_nav=2.4),
        ]
        groups = ne.group_error_metrics(samples, "market")
        self.assertEqual(list(groups), ["AMS", "NYQ", "unknown"] )
        self.assertEqual(groups["NYQ"]["n"], 2)
        self.assertEqual(groups["unknown"]["n"], 1)
        self.assertEqual(groups["AMS"]["pending"], 1)
        buckets = ne.group_error_metrics(samples, "coverage")
        self.assertEqual(buckets["25-50%"]["n"], 2)
        self.assertEqual(buckets["50-75%"]["pending"], 1)

    def test_17_grouping_rejects_unknown_dimension(self):
        with self.assertRaises(ValueError):
            ne.group_error_metrics([], "nope")

    def test_18_group_counts_are_conserved_for_every_dimension(self):
        samples = [with_error(0.1), with_error(-0.2), make_sample(official_nav=None)]
        metrics = ne.compute_error_metrics(samples)
        for key in ne.GROUP_KEYS:
            groups = ne.group_error_metrics(samples, key)
            self.assertEqual(sum(b["n"] for b in groups.values()), metrics["n"], key)
            self.assertEqual(sum(b["pending"] for b in groups.values()),
                             metrics["pending"], key)
            self.assertEqual(sum(b["excluded"] for b in groups.values()),
                             metrics["excluded"], key)


class ComparisonTests(unittest.TestCase):
    def test_19_versions_are_sorted_and_common_dates_need_two_versions(self):
        samples = [
            with_error(0.1, model_version="2.2.0", target_nav_date="2026-11-13"),
            with_error(0.2, model_version="2.0.0", target_nav_date="2026-11-13"),
            with_error(0.3, model_version="2.2.0", target_nav_date="2026-11-19"),
            with_error(0.4, model_version="2.0.0", target_nav_date="2026-11-19"),
            make_sample(model_version="2.0.0", target_nav_date="2026-11-18",
                        official_nav=None),
        ]
        result = ne.compare_model_versions(samples)
        self.assertEqual([entry["model_version"] for entry in result["versions"]],
                         ["2.0.0", "2.2.0"])
        self.assertEqual(result["common_target_dates"],
                         ["2026-11-13", "2026-11-19"])
        self.assertEqual(ne.compare_model_versions([]),
                         {"versions": [], "common_target_dates": []})


class DateTests(unittest.TestCase):
    def test_20_nav_date_normalisation(self):
        for value in ("2026-11-25T00:00:00", "2026-11-25 00:00:00",
                      "2026-11-25", date(2026, 11, 25)):
            self.assertEqual(ne.normalise_nav_date(value), "2026-11-25", value)
        for value in (None, "", "not-a-date"):
            self.assertIsNone(ne.normalise_nav_date(value), value)


class SampleBuildTests(unittest.TestCase):
    def _runs_data(self):
        runs = [{
            "run_id": "run-1", "fund_code": "000369", "model_version": "2.2.0",
            "target_nav_date": "2026-11-20T00:00:00",
            "base_nav_date": "2026-11-19", "created_at": "2026-11-20T01:00:00",
            "holdings_quarter": "2026Q3", "look_ahead_status": "unsafe",
            "holdings_pit_status": "unknown", "strict_pit": 0,
        }]
        results = {"run-1": {"run_id": "run-1", "status": "partial",
                             "base_nav": 2.0, "estimated_nav": 2.1,
                             "estimated_return": 0.05, "coverage_ratio": 0.4,
                             "uncovered_weight": 0.6, "data_quality": "low",
                             "quality_score": 0.4}}
        official = {("000369", "2026-11-20"): (2.0, "eastmoney")}
        inputs = {"run-1": {"holdings": {"scope": "top10"},
                            "assets": [{"ticker": "AAPL", "weight": 0.4,
                                        "market": "US", "asset_type": "equity",
                                        "status": "ok", "return_cny": 0.05}],
                            "base_nav": 2.0}}
        return runs, results, official, inputs

    def test_21_samples_pair_on_exact_official_date_and_carry_facts(self):
        runs, results, official, inputs = self._runs_data()
        samples = ne.build_samples(runs, results, official, inputs)
        self.assertEqual(len(samples), 1)
        sample = samples[0]
        self.assertEqual(sample.state, ne.STATE_INCLUDED)
        self.assertEqual(sample.target_nav_date, "2026-11-20")
        self.assertEqual(sample.official_nav_source, "eastmoney")
        self.assertEqual(sample.holdings_scope, "top10")
        self.assertEqual(sample.created_at, "2026-11-20T01:00:00")
        missing = ne.build_samples(runs, results, {}, inputs)
        self.assertEqual(missing[0].state, ne.STATE_PENDING)
        self.assertEqual(missing[0].exclusion_reason, ne.REASON_OFFICIAL_MISSING)

    def test_22_deduplicate_keeps_the_latest_run_per_day(self):
        samples = [
            with_error(0.1, run_id="old", created_at="2026-11-20T00:00:00"),
            with_error(0.2, run_id="new", created_at="2026-11-20T05:00:00"),
            with_error(0.3, run_id="other", target_nav_date="2026-11-21"),
        ]
        kept, collapsed = ne.deduplicate(samples, "latest")
        self.assertEqual([sample.run_id for sample in kept], ["new", "other"])
        self.assertEqual(collapsed, 1)
        every, none_collapsed = ne.deduplicate(samples, "none")
        self.assertEqual((len(every), none_collapsed), (3, 0))
        with self.assertRaises(ValueError):
            ne.deduplicate(samples, "median")


class SnapshotAndReplayTests(unittest.TestCase):
    def test_23_snapshot_facts_collect_weights_and_providers(self):
        payload = {
            "holdings": {"scope": "top10", "quarter": "2026Q3",
                         "disclosure_date": "2026-10-21", "estimated": True},
            "assets": [
                {"ticker": "AAPL", "weight": 0.30, "market": "US",
                 "asset_type": "equity", "status": "stale-price"},
                {"ticker": "LLY", "weight": 0.10, "market": "US",
                 "asset_type": "equity", "status": "stale-base-price"},
                {"ticker": "XYZ", "weight": 0.05, "market": "SW",
                 "asset_type": "equity", "status": "unsupported-asset"},
                {"ticker": "ABC", "weight": 0.02, "market": "SW",
                 "asset_type": "equity", "status": "stale-fx"},
            ],
        }
        facts = ne.snapshot_facts(payload)
        self.assertEqual(facts["holdings_scope"], "top10")
        self.assertEqual(facts["holdings_quarter"], "2026Q3")
        self.assertTrue(facts["disclosure_date_estimated"])
        self.assertEqual(facts["market"], "US")
        self.assertAlmostEqual(facts["stale_price_weight"], 0.40)
        self.assertAlmostEqual(facts["stale_fx_weight"], 0.02)
        self.assertAlmostEqual(facts["mapping_failure_weight"], 0.05)
        self.assertEqual(facts["price_provider"], "")
        with_providers = dict(payload, providers={"price": "akshare", "fx": "pboc"})
        self.assertEqual(ne.snapshot_facts(with_providers)["price_provider"],
                         "akshare")
        self.assertIsNone(ne.snapshot_facts({})["stale_price_weight"])
        legacy = ne.snapshot_facts({"holdings": [{"ticker": "AAPL"}]})
        self.assertEqual(legacy["holdings_scope"], "")

    def test_24_replay_reproduces_the_saved_nav(self):
        payload = {"base_nav": 2.0, "assets": [
            {"weight": 0.5, "return_cny": 0.10, "status": "ok"},
            {"weight": 0.5, "return_cny": -0.02, "status": "ok"},
            {"weight": 0.2, "return_cny": None, "status": "ok"},
        ]}
        result = ne.replay_estimate(payload)
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["estimated_nav"], 2.08)
        self.assertEqual(result["assets_used"], 2)
        self.assertIsNone(result["within_tolerance"])
        self.assertTrue(ne.replay_estimate(
            payload, stored_nav=2.08003)["within_tolerance"])
        far = ne.replay_estimate(payload, stored_nav=2.2)
        self.assertFalse(far["within_tolerance"])
        self.assertAlmostEqual(far["difference"], 0.12)

    def test_25_replay_reports_unavailable_reasons(self):
        empty = ne.replay_estimate({"base_nav": 2.0, "assets": []})
        self.assertEqual(empty["status"], "not-replayable")
        self.assertEqual(empty["reason"], "snapshot-has-no-valued-assets")
        self.assertIsNone(empty["estimated_nav"])
        no_base = ne.replay_estimate({"assets": [{"weight": 1.0,
                                                  "return_cny": 0.1}]})
        self.assertEqual(no_base["reason"], "snapshot-has-no-base-nav")

    def test_26_sample_records_follow_the_column_order(self):
        records = ne.sample_records([with_error(0.1)])
        self.assertEqual(tuple(records[0]), ne.SAMPLE_COLUMNS)
        self.assertAlmostEqual(records[0]["error"], 0.1)
        self.assertAlmostEqual(records[0]["relative_error"], 0.05)
        self.assertEqual(records[0]["state"], "included")


class ReportTests(unittest.TestCase):
    def test_27_report_invariants(self):
        samples = [with_error(0.1), with_error(-0.2), make_sample(official_nav=None)]
        report = ne.build_report(samples, fund_code="000369", dedupe="latest",
                                 total_runs=5, duplicates_collapsed=2,
                                 replay={"ok": 1, "not_replayable": 2,
                                         "mismatch": 0, "max_difference": 1e-6})
        self.assertEqual(report.total_runs - report.duplicates_collapsed,
                         len(report.samples))
        self.assertEqual(len(report.samples),
                         report.metrics["n"] + report.metrics["pending"]
                         + report.metrics["excluded"])
        self.assertEqual(set(report.groups), set(ne.GROUP_KEYS))
        totals = sum(entry["metrics"]["n"] for entry in report.versions["versions"])
        self.assertEqual(totals, report.metrics["n"])
        replay = report.replay
        self.assertEqual(replay["ok"] + replay["not_replayable"]
                         + replay["mismatch"], len(report.samples))
        self.assertEqual(report.evaluation_version, "1.0")


if __name__ == "__main__":
    unittest.main()
