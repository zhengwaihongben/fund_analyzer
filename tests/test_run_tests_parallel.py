# -*- coding: utf-8 -*-
"""Tests for ``scripts/run_tests_parallel.py``: parsing, crashes and exit codes.

This module never runs the real suite (that is the point of the runner it
tests): the child is either a fake script written into a temporary directory or
the runner's own scheduler driven by an injected fake runner, so the file stays
fast and cannot recurse into ``unittest discover``.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_fa_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


parallel = _load_script("run_tests_parallel")

STRUCTURED = "MODULE_RESULT: tests=12 failures=0 errors=0 skipped=2 seconds=3.42"
GREEN_STDOUT = (
    "............\n"
    "----------------------------------------------------------------------\n"
    "Ran 12 tests in 3.420s\n"
    "\n"
    "OK (skipped=2)\n"
    f"{STRUCTURED}\n"
)


class ParseCountsTests(unittest.TestCase):
    def test_structured_line_carries_the_four_counters(self) -> None:
        counts = parallel.parse_counts(GREEN_STDOUT)
        self.assertEqual(counts, {"tests": 12, "failures": 0, "errors": 0,
                                  "skipped": 2})

    def test_structured_line_wins_over_the_unittest_summary(self) -> None:
        text = ("Ran 3 tests in 0.500s\n\nFAILED (failures=9, errors=9)\n"
                "MODULE_RESULT: tests=3 failures=0 errors=0 skipped=0 seconds=0.5\n")
        self.assertEqual(parallel.parse_counts(text)["failures"], 0)

    def test_last_structured_line_wins(self) -> None:
        text = ("MODULE_RESULT: tests=1 failures=1 errors=0 skipped=0 seconds=1\n"
                "MODULE_RESULT: tests=2 failures=0 errors=0 skipped=0 seconds=2\n")
        self.assertEqual(parallel.parse_counts(text)["tests"], 2)


class UnittestSummaryFallbackTests(unittest.TestCase):
    """A plain ``python -m unittest tests.x`` child has no structured line."""

    def test_ok_summary_is_parsed(self) -> None:
        counts = parallel.parse_counts("Ran 7 tests in 1.200s\n\nOK (skipped=2)\n")
        self.assertEqual(counts, {"tests": 7, "failures": 0, "errors": 0,
                                  "skipped": 2})

    def test_ok_summary_without_skips_is_parsed(self) -> None:
        counts = parallel.parse_counts("Ran 7 tests in 1.200s\n\nOK\n")
        self.assertEqual(counts["skipped"], 0)

    def test_failed_summary_counts_failures_and_errors(self) -> None:
        counts = parallel.parse_counts(
            "Ran 9 tests in 1.500s\n\nFAILED (failures=2, errors=3, skipped=4)\n")
        self.assertEqual(counts, {"tests": 9, "failures": 2, "errors": 3,
                                  "skipped": 4})

    def test_missing_verdict_line_is_not_a_result(self) -> None:
        self.assertIsNone(parallel.parse_counts("Ran 9 tests in 1.500s\n"))

    def test_empty_output_is_not_a_result(self) -> None:
        self.assertIsNone(parallel.parse_counts(""))

    def test_failed_verdict_without_counts_fails_closed(self) -> None:
        counts = parallel.parse_counts("Ran 1 test in 0.100s\n\nFAILED\n")
        self.assertEqual(counts["failures"], 1)


class ChildOutcomeTests(unittest.TestCase):
    def test_green_child_is_ok(self) -> None:
        result = parallel.parse_child_output("tests.test_a", stdout=GREEN_STDOUT,
                                             returncode=0, seconds=3.5)
        self.assertTrue(result.ok)
        self.assertEqual((result.tests, result.skipped), (12, 2))

    def test_failing_child_is_failed_and_keeps_the_test_ids(self) -> None:
        stdout = ("F\n"
                  "======================================================================\n"
                  "FAIL: test_one (tests.test_a.Case.test_one)\n"
                  "ERROR: test_two (tests.test_a.Case.test_two)\n"
                  "Ran 2 tests in 0.100s\n\nFAILED (failures=1, errors=1)\n"
                  "MODULE_RESULT: tests=2 failures=1 errors=1 skipped=0 seconds=0.1\n")
        result = parallel.parse_child_output("tests.test_a", stdout=stdout,
                                             returncode=1, seconds=0.2)
        self.assertFalse(result.ok)
        self.assertEqual((result.failures, result.errors), (1, 1))
        self.assertIn("tests.test_a.Case.test_one", result.details)
        self.assertIn("tests.test_a.Case.test_two", result.details)

    def test_crash_without_output_is_failed_with_a_ten_line_stderr_tail(self) -> None:
        stderr = "\n".join(f"traceback line {number}" for number in range(14))
        result = parallel.parse_child_output("tests.test_crash", stderr=stderr,
                                             returncode=3, seconds=0.4)
        self.assertFalse(result.ok)
        self.assertEqual(result.errors, 1)
        self.assertEqual(len(result.stderr_tail), 10)
        self.assertEqual(result.stderr_tail[-1], "traceback line 13")
        self.assertIn("3", result.reason)

    def test_crash_after_the_result_line_keeps_the_counts_but_fails(self) -> None:
        result = parallel.parse_child_output(
            "tests.test_half", stdout=GREEN_STDOUT, returncode=139, seconds=9.0)
        self.assertFalse(result.ok)
        self.assertEqual(result.tests, 12)      # the numbers it did produce
        self.assertIn("139", result.reason)

    def test_exit_one_with_zero_counters_is_not_green(self) -> None:
        result = parallel.parse_child_output("tests.test_x", stdout=GREEN_STDOUT,
                                             returncode=1, seconds=1.0)
        self.assertFalse(result.ok)

    def test_unreadable_child_is_failed_not_green(self) -> None:
        result = parallel.parse_child_output("tests.test_x", stdout="",
                                             returncode=0, seconds=1.0)
        self.assertFalse(result.ok)
        self.assertEqual(result.errors, 1)

    def test_skips_alone_stay_green(self) -> None:
        result = parallel.parse_child_output("tests.test_x", stdout=GREEN_STDOUT,
                                             returncode=0)
        self.assertTrue(result.ok)


class SchedulingTests(unittest.TestCase):
    """``run_modules`` with an injected runner: serial, jobs, failfast."""

    def _summary(self, **kwargs):
        return parallel.RunSummary(**kwargs)

    def _module(self, name: str, *, ok: bool = True):
        return parallel.ModuleResult(module=name, tests=1, ok=ok,
                                     reason="" if ok else "boom")

    def test_jobs_one_runs_one_module_at_a_time(self) -> None:
        active = 0
        peak = 0
        lock = threading.Lock()

        def fake(name: str):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.01)
            with lock:
                active -= 1
            return self._module(name)

        modules = [f"tests.test_{index}" for index in range(6)]
        results, not_started = parallel.run_modules(modules, jobs=1, runner=fake)
        self.assertEqual(len(results), 6)
        self.assertEqual(not_started, [])
        self.assertEqual(peak, 1)

    def test_jobs_above_one_actually_overlaps(self) -> None:
        active = 0
        peak = 0
        lock = threading.Lock()

        def fake(name: str):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.08)
            with lock:
                active -= 1
            return self._module(name)

        modules = [f"tests.test_{index}" for index in range(8)]
        results, _ = parallel.run_modules(modules, jobs=4, runner=fake)
        self.assertEqual(len(results), 8)
        self.assertGreater(peak, 1)

    def test_serial_module_runs_alone_and_first(self) -> None:
        serial = "tests.test_b"
        active = 0
        peak_outside = 0
        overlap = False
        order: list[str] = []
        lock = threading.Lock()

        def fake(name: str):
            nonlocal active, peak_outside, overlap
            with lock:
                active += 1
                order.append(name)
                if name == serial:
                    overlap = active > 1
                else:
                    peak_outside = max(peak_outside, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return self._module(name)

        modules = ["tests.test_a", serial, "tests.test_c", "tests.test_d"]
        parallel.run_modules(modules, jobs=3, serial_modules=[serial],
                             runner=fake)
        self.assertEqual(order[0], serial)      # nothing else was running
        self.assertFalse(overlap)
        self.assertGreater(peak_outside, 1)     # the rest still overlap

    def test_failfast_stops_scheduling_new_modules(self) -> None:
        calls: list[str] = []

        def fake(name: str):
            calls.append(name)
            return self._module(name, ok=False)

        modules = [f"tests.test_{index}" for index in range(10)]
        results, not_started = parallel.run_modules(modules, jobs=1,
                                                    failfast=True, runner=fake)
        self.assertEqual(calls, ["tests.test_0"])
        self.assertEqual(len(results), 1)
        self.assertEqual(not_started, modules[1:])

    def test_every_module_runs_exactly_once(self) -> None:
        def fake(name: str):
            return self._module(name)

        modules = [f"tests.test_{index}" for index in range(20)]
        results, _ = parallel.run_modules(modules, jobs=4, runner=fake)
        self.assertEqual(sorted(item.module for item in results), sorted(modules))

    def test_heavy_modules_are_dispatched_before_the_rest(self) -> None:
        order: list[str] = []

        def fake(name: str):
            order.append(name)
            return self._module(name)

        modules = ["tests.test_a", "tests.test_research_bundle",
                   "tests.test_b", "tests.test_verify_research_bundle"]
        parallel.run_modules(modules, jobs=1, runner=fake,
                             heavy_modules=["test_verify_research_bundle",
                                            "test_research_bundle"])
        self.assertEqual(order[:2], ["tests.test_verify_research_bundle",
                                     "tests.test_research_bundle"])
        self.assertEqual(order[2:], ["tests.test_a", "tests.test_b"])

    def test_a_heavy_module_that_is_gone_is_ignored(self) -> None:
        order: list[str] = []

        def fake(name: str):
            order.append(name)
            return self._module(name)

        modules = ["tests.test_a", "tests.test_b"]
        results, _ = parallel.run_modules(modules, jobs=2, runner=fake,
                                          heavy_modules=["test_renamed"])
        self.assertEqual(order, modules)
        self.assertEqual(sorted(item.module for item in results), modules)


class ExitCodeTests(unittest.TestCase):
    def test_all_green_is_zero(self) -> None:
        summary = parallel.RunSummary(results=(
            parallel.ModuleResult(module="tests.a", tests=3, ok=True),),
            elapsed=1.0, jobs=4)
        self.assertEqual(parallel.exit_code_for(summary), 0)

    def test_a_failure_is_one(self) -> None:
        summary = parallel.RunSummary(results=(
            parallel.ModuleResult(module="tests.a", tests=3, failures=1, ok=False),),
            elapsed=1.0, jobs=4)
        self.assertEqual(parallel.exit_code_for(summary), 1)

    def test_a_crash_is_one(self) -> None:
        summary = parallel.RunSummary(results=(
            parallel.ModuleResult(module="tests.a", errors=1, ok=False),),
            elapsed=1.0, jobs=4)
        self.assertEqual(parallel.exit_code_for(summary), 1)

    def test_modules_skipped_by_failfast_are_not_green(self) -> None:
        summary = parallel.RunSummary(
            results=(parallel.ModuleResult(module="tests.a", tests=1, ok=True),),
            elapsed=1.0, jobs=4, skipped_modules=("tests.b",))
        self.assertEqual(parallel.exit_code_for(summary), 1)

    def test_an_empty_run_is_not_green(self) -> None:
        summary = parallel.RunSummary(results=(), elapsed=0.0, jobs=1)
        self.assertEqual(parallel.exit_code_for(summary), 1)


class MainTests(unittest.TestCase):
    """End-to-end through ``main`` with a fake runner: no real suite is run."""

    def _run(self, argv: list[str], fake):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = parallel.main(argv, runner=fake)
        return code, out.getvalue()

    def test_green_runner_exits_zero(self) -> None:
        def fake(name: str):
            return parallel.ModuleResult(module=name, tests=1, ok=True)

        code, text = self._run(["--jobs", "4"], fake)
        self.assertEqual(code, 0)
        self.assertTrue(text.strip().splitlines()[-1].startswith("RESULT: "))

    def test_failing_runner_exits_one(self) -> None:
        def fake(name: str):
            return parallel.ModuleResult(module=name, tests=1, failures=1, ok=False,
                                         reason="1 failures")

        code, text = self._run(["--jobs", "1"], fake)
        self.assertEqual(code, 1)
        self.assertIn("失敗明細", text)

    def test_every_discovered_module_is_handed_to_the_runner(self) -> None:
        seen: list[str] = []

        def fake(name: str):
            seen.append(name)
            return parallel.ModuleResult(module=name, ok=True)

        code, _ = self._run(["--jobs", "4", "--modules", "test_u*"], fake)
        self.assertEqual(code, 0)
        expected = parallel.select_modules(parallel.discover_modules(), "test_u*")
        self.assertEqual(sorted(seen), sorted(expected))

    def test_unknown_glob_is_a_runner_error(self) -> None:
        def fake(name: str):                  # pragma: no cover - never called
            raise AssertionError("runner must not be called")

        code, _ = self._run(["--modules", "no_such_module*"], fake)
        self.assertEqual(code, 2)

    def test_unknown_serial_module_is_a_runner_error(self) -> None:
        def fake(name: str):                  # pragma: no cover - never called
            raise AssertionError("runner must not be called")

        code, _ = self._run(["--serial-modules", "no_such_module"], fake)
        self.assertEqual(code, 2)

    def test_single_module_runs_exactly_one(self) -> None:
        seen: list[str] = []

        def fake(name: str):
            seen.append(name)
            return parallel.ModuleResult(module=name, tests=1, ok=True)

        name = parallel.discover_modules()[0]
        code, text = self._run(["--single-module", name], fake)
        self.assertEqual(code, 0)
        self.assertEqual(seen, [name])
        self.assertEqual(len([line for line in text.splitlines()
                              if line.startswith("tests.")]), 1)

    def test_single_module_unknown_name_is_a_runner_error(self) -> None:
        code, _ = self._run(["--single-module", "tests.no_such_module"],
                            lambda name: parallel.ModuleResult(module=name, ok=True))
        self.assertEqual(code, 2)


class ReportTests(unittest.TestCase):
    def _report(self, summary) -> list[str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            parallel.format_report(summary)
        return out.getvalue().splitlines()

    def test_one_line_per_module_and_result_last(self) -> None:
        summary = parallel.RunSummary(results=(
            parallel.ModuleResult(module="tests.test_b", tests=5, seconds=1.0),
            parallel.ModuleResult(module="tests.test_a", tests=7, skipped=2,
                                  seconds=2.0),
        ), elapsed=3.0, jobs=4)
        lines = self._report(summary)
        self.assertEqual(lines[-1],
                         "RESULT: 12 tests, 0 failures, 0 errors, 2 skipped, "
                         "3.0s, 4 jobs")
        module_lines = [line for line in lines if line.startswith("tests.test_")]
        self.assertEqual(len(module_lines), 2)
        self.assertTrue(lines[-2].startswith("TOTAL: 2 modules"))

    def test_failure_detail_carries_the_stderr_tail(self) -> None:
        summary = parallel.RunSummary(results=(
            parallel.ModuleResult(module="tests.test_x", errors=1, ok=False,
                                  reason="子程序離開碼 3（崩潰）",
                                  details=("FAIL: test_y (tests.test_x.Case.test_y)",),
                                  stderr_tail=("line 1", "line 2")),
        ), elapsed=1.0, jobs=2)
        text = "\n".join(self._report(summary))
        self.assertIn("失敗明細", text)
        self.assertIn("子程序離開碼 3", text)
        self.assertIn("tests.test_x.Case.test_y", text)
        self.assertIn("stderr 尾 2 行", text)
        self.assertIn("line 2", text)


class SelectionTests(unittest.TestCase):
    def test_discovery_sees_every_test_module(self) -> None:
        expected = sorted(path.stem for path in (ROOT / "tests").glob("test*.py"))
        self.assertEqual([name.split(".", 1)[1]
                          for name in parallel.discover_modules()], expected)

    def test_glob_matches_bare_and_dotted_names(self) -> None:
        modules = ["tests.test_gui_a", "tests.test_core"]
        self.assertEqual(parallel.select_modules(modules, "test_gui*"),
                         ["tests.test_gui_a"])
        self.assertEqual(parallel.select_modules(modules, "tests.test_core"),
                         ["tests.test_core"])
        self.assertEqual(parallel.select_modules(modules, None), modules)

    def test_glob_without_matches_is_an_error(self) -> None:
        with self.assertRaises(parallel.RunnerError):
            parallel.select_modules(["tests.test_a"], "nothing*")

    def test_serial_modules_accept_bare_and_dotted_names(self) -> None:
        known = ["tests.test_a", "tests.test_b"]
        self.assertEqual(parallel.resolve_serial_modules(known, "test_a"),
                         ("tests.test_a",))
        self.assertEqual(parallel.resolve_serial_modules(known, "tests.test_b,"),
                         ("tests.test_b",))
        self.assertEqual(parallel.resolve_serial_modules(known, ""), ())

    def test_unknown_serial_module_is_an_error(self) -> None:
        with self.assertRaises(parallel.RunnerError):
            parallel.resolve_serial_modules(["tests.test_a"], "test_typo")


class ChildEnvironmentTests(unittest.TestCase):
    def test_every_temp_variable_points_at_the_private_directory(self) -> None:
        base = {"TEMP": "old", "TMP": "old", "TMPDIR": "old", "PATH": "keep"}
        env = parallel.child_environment(Path("private-dir"), base)
        for key in ("TEMP", "TMP", "TMPDIR"):
            self.assertEqual(env[key], str(Path("private-dir")))
        self.assertEqual(env["PATH"], "keep")
        self.assertEqual(base["TEMP"], "old")   # the base mapping is not mutated


class ChildProcessTests(unittest.TestCase):
    """The real child process path, pointed at a fake child script."""

    def _fake_child(self, directory: Path, body: str) -> Path:
        path = directory / "fake_child.py"
        path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
        return path

    def test_private_temp_directory_is_used_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            record = directory / "seen_temp.txt"
            child = self._fake_child(directory, f"""
                import os, pathlib, sys
                pathlib.Path({str(record)!r}).write_text(os.environ["TEMP"],
                                                        encoding="utf-8")
                print("MODULE_RESULT: tests=3 failures=0 errors=0 skipped=1 "
                      "seconds=0.01")
                sys.exit(0)
            """)
            result = parallel.run_module("tests.fake", child=child, timeout=120)
            self.assertTrue(result.ok)
            self.assertEqual((result.tests, result.skipped), (3, 1))
            private = Path(record.read_text(encoding="utf-8"))
            self.assertTrue(private.name.startswith("fa_testrun_"))
            self.assertFalse(private.exists())          # removed afterwards
            self.assertNotEqual(str(private), os.environ.get("TEMP"))

    def test_crashing_child_is_failed_with_a_ten_line_stderr_tail(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            child = self._fake_child(Path(name), """
                import sys
                for number in range(14):
                    print(f"boom {number}", file=sys.stderr)
                sys.exit(3)
            """)
            result = parallel.run_module("tests.fake", child=child, timeout=120)
            self.assertFalse(result.ok)
            self.assertEqual(result.errors, 1)
            self.assertEqual(len(result.stderr_tail), 10)
            self.assertEqual(result.stderr_tail[-1], "boom 13")
            self.assertIn("3", result.reason)

    def test_a_child_that_cannot_start_is_failed_not_raised(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            missing = Path(name) / "does_not_exist.py"
            result = parallel.run_module("tests.fake", child=missing, timeout=120)
            self.assertFalse(result.ok)
            self.assertEqual(result.errors, 1)
            self.assertTrue(result.reason)

    def test_a_hanging_child_times_out(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            child = self._fake_child(Path(name), """
                import time
                time.sleep(30)
            """)
            result = parallel.run_module("tests.fake", child=child, timeout=0.5)
            self.assertFalse(result.ok)
            self.assertIn("0.5", result.reason)   # "超過 0.5 秒未結束" wording
            self.assertIn("秒", result.reason)


class TimeoutPlumbingTests(unittest.TestCase):
    """``--timeout`` must reach ``run_module`` (TESTRUNNER-F1)."""

    def test_run_modules_binds_the_timeout_for_the_real_runner(self) -> None:
        bound = parallel._bound_runner(parallel.run_module, 1.5)
        self.assertEqual(bound.keywords["timeout"], 1.5)

    def test_an_injected_runner_is_not_re_bound(self) -> None:
        def fake(name: str):
            return parallel.ModuleResult(module=name, ok=True)

        self.assertIs(parallel._bound_runner(fake, 1.0), fake)


class CliTimeoutTests(unittest.TestCase):
    """The CLI itself must enforce ``--timeout`` against a hanging child."""

    def _run_cli(self, arguments: list[str]) -> tuple[int, str, float]:
        with tempfile.TemporaryDirectory() as name:
            child = Path(name) / "hanging_child.py"
            child.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
            env = dict(os.environ)
            env[parallel.CHILD_SCRIPT_ENV] = str(child)
            started = time.perf_counter()
            completed = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "run_tests_parallel.py"),
                 *arguments],
                cwd=str(ROOT), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60)
            elapsed = time.perf_counter() - started
        return completed.returncode, completed.stdout, elapsed

    def test_single_module_honours_the_timeout(self) -> None:
        module = parallel.discover_modules()[0]
        code, text, elapsed = self._run_cli(
            ["--single-module", module, "--timeout", "1"])
        self.assertLess(elapsed, 5.0)
        self.assertNotEqual(code, 0)
        self.assertIn("FAILED", text)
        self.assertIn("超過 1 秒未結束", text)

    def test_multi_module_path_honours_the_timeout(self) -> None:
        code, text, elapsed = self._run_cli(
            ["--modules", "test_models*", "--jobs", "1", "--timeout", "1"])
        self.assertLess(elapsed, 5.0)
        self.assertNotEqual(code, 0)
        self.assertIn("FAILED", text)
        self.assertIn("超過 1 秒未結束", text)


if __name__ == "__main__":
    unittest.main()
