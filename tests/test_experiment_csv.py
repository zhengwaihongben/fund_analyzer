# -*- coding: utf-8 -*-
"""A7: the variant-level experiment CSV (pure writer + path helpers)."""
from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fa.application import experiments as service
from fa.reporting import experiment_csv as module


def result(variant_no: int, *, status: str = "completed",
           run_id: str | None = "run-1", params=None, metrics=None,
           grade: str | None = "ok", anomalies: int = 0,
           error: str | None = None) -> service.ExperimentResult:
    return service.ExperimentResult(
        variant_no=variant_no,
        params=params if params is not None else {"drift_threshold": 0.0},
        status=status,
        run_id=run_id,
        metrics=metrics if metrics is not None else {"sharpe": 1.5},
        quality_grade=grade,
        anomaly_count=anomalies,
        error=error,
    )


class FieldnameTests(unittest.TestCase):
    def test_fixed_head_and_sorted_unions(self) -> None:
        results = [
            result(1, params={"b": 2, "a": 1},
                   metrics={"sharpe": 1.0, "cagr": 0.1}),
            result(2, params={"c": 3}, metrics={"max_drawdown": -0.2}),
        ]
        names = module.result_fieldnames(results)
        self.assertEqual(names[:3], ("variant_no", "status", "run_id"))
        self.assertEqual(names[-3:],
                         ("quality_grade", "anomaly_count", "error"))
        self.assertLess(names.index("a"), names.index("b"))
        self.assertLess(names.index("b"), names.index("c"))
        self.assertLess(names.index("cagr"), names.index("max_drawdown"))
        self.assertLess(names.index("max_drawdown"), names.index("sharpe"))

    def test_empty_results_keep_a_header(self) -> None:
        text = module.results_to_csv([])
        lines = text.split("\r\n")
        self.assertEqual(len(lines), 2)  # header + trailing empty part
        self.assertTrue(text.endswith("\r\n"))
        self.assertEqual(text.count("\r\n"), 1)


class RowTests(unittest.TestCase):
    def test_all_variants_are_exported_with_none_as_empty(self) -> None:
        results = [
            result(1, status="completed", run_id="run-1",
                   metrics={"sharpe": 1.5}),
            result(2, status="failed", run_id=None, metrics=None,
                   error="boom"),
            result(3, status="reused", run_id="run-1",
                   metrics={"sharpe": 0.0}),
        ]
        text = module.results_to_csv(results)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0][0], "variant_no")
        self.assertEqual(len(rows), 4)  # header + three variants
        header = rows[0]
        self.assertEqual(rows[1][header.index("status")], "completed")
        self.assertEqual(rows[2][header.index("status")], "failed")
        self.assertEqual(rows[2][header.index("run_id")], "")
        self.assertEqual(rows[2][header.index("error")], "boom")
        self.assertEqual(rows[3][header.index("status")], "reused")

    def test_values_are_quoted_and_json_encoded(self) -> None:
        params = {"note": "a,b\"c", "nested": {"k": [1, 2]}}
        results = [result(1, params=params,
                          metrics={"sharpe": 1.2345678901234567,
                                   "hit_rate": None})]
        text = module.results_to_csv(results)
        rows = list(csv.reader(io.StringIO(text)))
        header = rows[0]
        self.assertEqual(rows[1][header.index("note")], "a,b\"c")
        self.assertEqual(json.loads(rows[1][header.index("nested")]),
                         {"k": [1, 2]})
        self.assertEqual(rows[1][header.index("sharpe")], "1.23456789012")
        self.assertEqual(rows[1][header.index("hit_rate")], "")

    def test_integers_and_bools(self) -> None:
        results = [result(1, params={"window": 20, "flag": False})]
        rows = list(csv.reader(io.StringIO(
            module.results_to_csv(results))))
        header = rows[0]
        self.assertEqual(rows[1][header.index("variant_no")], "1")
        self.assertEqual(rows[1][header.index("window")], "20")
        self.assertEqual(rows[1][header.index("flag")], "false")


class WriteTests(unittest.TestCase):
    def test_write_csv_uses_a_bom_and_crlf(self) -> None:
        results = [result(1)]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out" / "results.csv"
            written = module.write_csv(
                target, module.results_to_csv(results))
            raw = written.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw)

    def test_path_helpers(self) -> None:
        path = service.results_csv_path("experiment-9")
        self.assertTrue(str(path).endswith("experiment-9_results.csv"))
        self.assertIn("output", str(path))
        with self.assertRaises(ValueError):
            service.results_csv_path("   ")
        with tempfile.TemporaryDirectory() as tmp:
            custom = service.results_csv_path("x", target_dir=tmp)
            self.assertEqual(Path(custom), Path(tmp) / "x_results.csv")

    def test_export_refuses_to_overwrite_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "experiment-1_results.csv"
            target.write_text("old", encoding="utf-8")
            with mock.patch.object(service, "experiment_results", return_value=[]):
                with self.assertRaises(FileExistsError) as error:
                    service.export_results_csv(
                        "experiment-1", target_dir=tmp)
            self.assertIn("如需覆寫請傳 overwrite=True", str(error.exception))

    def test_a_missing_experiment_wins_over_an_existing_csv(self) -> None:
        """P4 review ④: an unknown run must be reported before the overwrite check."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "experiment-1_results.csv"
            target.write_text("old", encoding="utf-8")
            missing = service.ExperimentNotFound("找不到實驗: experiment-1")
            with mock.patch.object(
                    service, "experiment_results", side_effect=missing):
                with self.assertRaises(service.ExperimentNotFound):
                    service.export_results_csv(
                        "experiment-1", target_dir=tmp)


if __name__ == "__main__":
    unittest.main()
