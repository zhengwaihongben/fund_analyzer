# -*- coding: utf-8 -*-
"""B10: pure tests for the tier-2 GUI coverage gate (no Tk, no subprocesses)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_fa_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses resolves types through sys.modules[cls.__module__].
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


coverage = _load_script("gui_coverage")


class AggregateTests(unittest.TestCase):
    def test_aggregate_unions_hits_and_sums_tests(self) -> None:
        executables = {"fa/gui/a.py": {1, 2, 3}}
        summary = coverage.aggregate([
            {"tests_run": 2, "hits": {"fa/gui/a.py": [1]}},
            {"tests_run": 3, "hits": {"fa/gui/a.py": [2]}},
        ], executables=executables)
        self.assertEqual(summary.tests_run, 5)
        self.assertEqual(summary.modules[0].executed, 2)
        self.assertEqual(summary.modules[0].executable, 3)
        self.assertAlmostEqual(summary.ratio, 2 / 3)


class GateTests(unittest.TestCase):
    def _summary(self, *, hits=None, tests_run=10, failures=0,
                 executables=None) -> coverage.CoverageSummary:
        executables = executables or {"fa/gui/a.py": {1, 2, 3, 4}}
        return coverage.aggregate(
            [{"tests_run": tests_run, "failures": failures,
              "hits": {"fa/gui/a.py": hits if hits is not None else [1, 2, 3]}}],
            executables=executables)

    def test_a_child_failure_fails_the_gate(self) -> None:
        checks = coverage.failed_checks(self._summary(failures=1), threshold=0.5,
                                        module_threshold=0.0, min_tests=0)
        self.assertTrue(any("失敗" in check for check in checks))

    def test_a_module_below_its_threshold_fails_the_gate(self) -> None:
        checks = coverage.failed_checks(self._summary(hits=[1]), threshold=0.1,
                                        module_threshold=0.30, min_tests=0)
        self.assertTrue(any("fa/gui/a.py" in check for check in checks))

    def test_an_aggregate_below_the_threshold_fails_the_gate(self) -> None:
        checks = coverage.failed_checks(self._summary(hits=[1, 2]), threshold=0.9,
                                        module_threshold=0.0, min_tests=0)
        self.assertTrue(any("整體" in check for check in checks))

    def test_a_missing_child_field_is_an_explicit_error(self) -> None:
        with self.assertRaises(coverage.GuiCoverageError):
            coverage.parse_result({}, module="fa/gui/a.py")
        with self.assertRaises(coverage.GuiCoverageError):
            coverage.parse_result({"tests_run": 1}, module="fa/gui/a.py")


class DryRunTests(unittest.TestCase):
    def test_dry_run_lists_modules_and_tests_without_writing_a_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "gui_coverage.md"
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = coverage.main(["--dry-run", "--report", str(report)])
            self.assertEqual(code, 0)
            self.assertFalse(report.exists())
            output = buffer.getvalue()
            self.assertIn("GUI modules:", output)
            self.assertIn("fa/gui/", output)
            self.assertIn("GUI tests:", output)
            self.assertIn("tests/test_gui", output)


class WriteTests(unittest.TestCase):
    """P6.1 F2: a per-batch run must not overwrite the committed report."""

    def _run(self, argv):
        fake = {"module": "tests/test_gui_launcher.py", "tests_run": 400,
                "failures": 0, "detail": [], "hits": {}}
        with mock.patch.object(coverage, "discover_gui_tests",
                               return_value=(ROOT / "tests" / "test_gui_launcher.py",)), \
                mock.patch.object(coverage, "run_module", return_value=fake), \
                contextlib.redirect_stdout(io.StringIO()):
            return coverage.main(argv)

    def test_the_default_run_leaves_the_committed_report_alone(self) -> None:
        target = ROOT / "docs" / "development" / "gui_coverage.md"
        before = target.read_bytes()
        self.assertIn(self._run([]), (0, 1))
        self.assertEqual(target.read_bytes(), before)

    def test_the_report_is_written_only_when_a_path_is_given(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "gui_coverage.md"
            self._run(["--report", str(target)])
            self.assertTrue(target.is_file())

    def test_no_write_cannot_be_combined_with_a_report_path(self) -> None:
        with self.assertRaises(SystemExit):
            self._run(["--no-write", "--report", "x.md"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
