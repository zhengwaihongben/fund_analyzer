# -*- coding: utf-8 -*-
"""Stage E second tier: line coverage for ``fa/gui`` without one-process Tk.

The core coverage gate (``scripts/coverage_core.py``) deliberately excludes GUI
tests: tearing Tk down under ``sys.settrace`` aborts the interpreter.  This
script measures each ``fa/gui`` module from a separate child process per GUI test
file, so a Tk teardown can only kill that child (which writes its JSON payload
and exits with ``os._exit``); the parent still gets the numbers and writes a
report.  It is a *tier-2* gate: it only runs when the GUI test subset is already
green, and it is not part of every batch's fast feedback loop.

Run with::

    python scripts/gui_coverage.py [--threshold 0.60] [--module-threshold 0.30]
                                   [--min-tests 328] [--jobs 1] [--dry-run]
                                   [--report PATH | --no-write]

By default the script only prints the report-line summary and does **not** write
``docs/development/gui_coverage.md``: a per-batch check must never overwrite the
committed evidence with a negative run such as ``--threshold 1.01``.  Pass
``--report PATH`` to write the report explicitly, or ``--no-write`` to say so
out loud.
"""
from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REPORT = ROOT / "docs" / "development" / "gui_coverage.md"
CHILD = ROOT / "scripts" / "_gui_coverage_child.py"

DEFAULT_THRESHOLD = 0.60
DEFAULT_MODULE_THRESHOLD = 0.30
DEFAULT_MIN_TESTS = 328
# test modules that exercise fa/gui without the test_gui* naming convention
EXTRA_GUI_TESTS = ("test_reports_history.py",)

_RESULT_TIMEOUT = 180.0


class GuiCoverageError(RuntimeError):
    """A child result is unusable (missing fields, bad JSON, crash)."""


def executable_lines(path: Path) -> set[int]:
    """Line numbers of the executable statements in one module (no deps)."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt):
            continue
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            continue                         # a bare docstring is not work
        lines.add(node.lineno)
    return lines


def discover_gui_modules(root: Path | None = None) -> tuple[Path, ...]:
    base = (root or ROOT) / "fa" / "gui"
    return tuple(sorted(path for path in base.glob("*.py")
                        if path.name != "__init__.py"))


def discover_gui_tests(root: Path | None = None) -> tuple[Path, ...]:
    base = (root or ROOT) / "tests"
    modules = [path for path in base.glob("test_gui*.py")]
    # A few GUI windows are exercised by conventionally named test modules
    # (reports history predates the test_gui* naming); include them so every
    # fa/gui/*.py module has a measured executable line.
    for name in EXTRA_GUI_TESTS:
        candidate = base / name
        if candidate.exists():
            modules.append(candidate)
    return tuple(sorted(modules))


def count_test_methods(paths: Sequence[Path]) -> int:
    """Count ``test_*`` methods without importing the modules (no Tk needed)."""
    total = 0
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError):       # pragma: no cover - broken checkout
            continue
        total += sum(1 for node in ast.walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and node.name.startswith("test_"))
    return total


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:                       # a test file outside the repo
        return path.name


def _executable_sets() -> dict[str, set[int]]:
    return {_relative(path): executable_lines(path)
            for path in discover_gui_modules()}


def parse_result(payload: object, *, module: str) -> dict:
    """Validate one child payload; never let a missing key escape as KeyError."""
    if not isinstance(payload, dict):
        raise GuiCoverageError(f"{module}: 子程序輸出不是物件")
    for key in ("tests_run", "hits"):
        if key not in payload:
            raise GuiCoverageError(f"{module}: 子程序輸出缺少 {key}")
    hits = payload["hits"]
    if not isinstance(hits, dict):
        raise GuiCoverageError(f"{module}: hits 必須是物件")
    cleaned: dict[str, list[int]] = {}
    for name, lines in hits.items():
        if not isinstance(lines, (list, tuple)):
            raise GuiCoverageError(f"{module}: hits[{name}] 必須是行號清單")
        cleaned[str(name)] = [int(number) for number in lines]
    failures = len(payload.get("failures") or []) + len(payload.get("errors") or [])
    detail = [f"{module}: {test}" for test in
              (payload.get("failures") or []) + (payload.get("errors") or [])]
    return {"module": module, "tests_run": int(payload["tests_run"]),
            "failures": failures, "detail": detail, "hits": cleaned}


def _failure(module: str, reason: str) -> dict:
    return {"module": module, "tests_run": 0, "failures": 1,
            "detail": [f"{module}: {reason}"], "hits": {}}


def run_module(path: Path, *, timeout: float = _RESULT_TIMEOUT) -> dict:
    """Run one GUI test module in its own process and return its coverage dict."""
    module = _relative(path)
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as handle:
        output = Path(handle.name)
    try:
        completed = subprocess.run(
            [sys.executable, str(CHILD), str(path), str(output)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            payload = None
            missing = str(exc)
        if payload is not None:
            # Read the payload before the exit code: Tk teardown can abort the
            # child *after* it has fsync'ed its JSON, and those numbers are
            # still valid (the child leaves through os._exit(0) for exactly
            # this reason; the check keeps older children working too).
            return parse_result(payload, module=module)
        if completed.returncode not in (0, 1):
            tail = " / ".join(completed.stderr.strip().splitlines()[-3:])
            return _failure(module, f"子程序離開碼 {completed.returncode}（{tail}）")
        return _failure(module, f"讀不到子程序 JSON：{missing}")
    except subprocess.TimeoutExpired:
        return _failure(module, f"超過 {timeout:.0f} 秒")
    except OSError as exc:
        return _failure(module, f"無法啟動子程序：{exc}")
    finally:
        output.unlink(missing_ok=True)


@dataclass(frozen=True)
class ModuleCoverage:
    module: str
    executable: int
    executed: int

    @property
    def ratio(self) -> float:
        return self.executed / self.executable if self.executable else 1.0


@dataclass(frozen=True)
class CoverageSummary:
    modules: tuple[ModuleCoverage, ...]
    tests_run: int
    failures: int
    failures_detail: tuple[str, ...] = ()

    @property
    def executable(self) -> int:
        return sum(module.executable for module in self.modules)

    @property
    def executed(self) -> int:
        return sum(module.executed for module in self.modules)

    @property
    def ratio(self) -> float:
        return self.executed / self.executable if self.executable else 1.0


def aggregate(results: Sequence[Mapping[str, object]], *,
              executables: Mapping[str, set[int]] | None = None) -> CoverageSummary:
    """Union every module's hits across test modules; sum tests and failures."""
    executable_sets = dict(executables) if executables is not None else _executable_sets()
    hits: dict[str, set[int]] = {module: set() for module in executable_sets}
    tests_run = 0
    failures = 0
    detail: list[str] = []
    for result in results:
        tests_run += int(result.get("tests_run", 0) or 0)
        failures += int(result.get("failures", 0) or 0)
        detail.extend(str(item) for item in (result.get("detail") or ()))
        for module, lines in (result.get("hits") or {}).items():
            if module not in hits:
                continue
            hits[module].update(int(number) for number in lines)
    modules = tuple(
        ModuleCoverage(module=module, executable=len(lines),
                       executed=len(hits[module] & lines))
        for module, lines in sorted(executable_sets.items())
    )
    return CoverageSummary(modules=modules, tests_run=tests_run, failures=failures,
                           failures_detail=tuple(detail))


def failed_checks(summary: CoverageSummary, *, threshold: float,
                  module_threshold: float, min_tests: int) -> tuple[str, ...]:
    """Every failed gate check, in a stable order (aggregate last)."""
    checks: list[str] = []
    if summary.failures:
        checks.append(f"{summary.failures} 個測試失敗或子程序錯誤")
    if summary.tests_run < min_tests:
        checks.append(f"只跑了 {summary.tests_run} 個測試（門檻 {min_tests}）")
    for module in summary.modules:
        if module.ratio < module_threshold:
            checks.append(f"{module.module} 覆蓋率 {module.ratio:.1%}"
                          f" < {module_threshold:.0%}")
    if summary.ratio < threshold:
        checks.append(f"整體覆蓋率 {summary.ratio:.1%} < {threshold:.0%}")
    return tuple(checks)


def _report_text(summary: CoverageSummary, *, threshold: float,
                 module_threshold: float, min_tests: int,
                 checks: Sequence[str]) -> str:
    lines = [
        "# Stage E — GUI module coverage (second tier)",
        "",
        "Measured by `scripts/gui_coverage.py`, one child process per",
        "`tests/test_gui*.py` module because Tk teardown aborts `sys.settrace` in a",
        "single process. **Line coverage only, not branch coverage.**",
        "",
        f"- Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"- Python: {sys.version.split()[0]}",
        f"- GUI test modules: {len(discover_gui_tests())}",
        f"- Tests run: {summary.tests_run}, failures/errors: {summary.failures}",
        f"- Thresholds: aggregate {threshold:.0%}, per module {module_threshold:.0%}, "
        f"minimum {min_tests} tests",
        "",
        "| Module | Executable lines | Executed | Coverage | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for module in summary.modules:
        status = "ok" if module.ratio >= module_threshold else "below"
        lines.append(f"| `{module.module}` | {module.executable} | "
                     f"{module.executed} | {module.ratio:.1%} | {status} |")
    lines += [
        "",
        f"- **Total: {summary.executed}/{summary.executable} = {summary.ratio:.1%}**",
        "",
    ]
    if checks:
        lines.append("Failed checks:")
        lines += [f"- {check}" for check in checks]
    else:
        lines.append("Every GUI module meets the per-module threshold and the "
                     "aggregate gate.")
    lines += [
        "",
        "## Relation to `scripts/coverage_core.py`",
        "",
        "The core gate measures ten financial modules at 90 % in a single process and",
        "excludes `tests/test_gui*`: Tk teardown under `sys.settrace` aborts the",
        "interpreter (`Tcl_AsyncDelete`). This second tier covers `fa/gui/*.py` by",
        "running each GUI test module in its own process, which costs a GUI suite run",
        "and is therefore reserved for the release gate, not every batch delivery.",
        "GUI code has no bearing on backtesting or analysis semantics, so thresholds",
        "are lower: 60 % aggregate and 30 % per module.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage E GUI coverage (tier 2)")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                        help="aggregate line-coverage threshold")
    parser.add_argument("--module-threshold", type=float,
                        default=DEFAULT_MODULE_THRESHOLD,
                        help="per-module line-coverage threshold")
    parser.add_argument("--min-tests", type=int, default=DEFAULT_MIN_TESTS,
                        help="minimum number of executed tests")
    parser.add_argument("--jobs", type=int, default=1,
                        help="parallel GUI test modules (default 1)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the discovered modules/tests and exit")
    parser.add_argument("--report", type=Path, default=None,
                        help="write the report to this path (default: do not write)")
    parser.add_argument("--no-write", action="store_true",
                        help="never write the committed report (the safe default)")
    args = parser.parse_args(argv)
    if args.report is not None and args.no_write:
        parser.error("--report 與 --no-write 不可同時使用")

    modules = discover_gui_modules()
    tests = discover_gui_tests()
    if args.dry_run:
        print(f"GUI modules: {len(modules)}")
        for path in modules:
            print(f"  {_relative(path)}")
        print(f"GUI tests: {count_test_methods(tests)} ({len(tests)} files)")
        for path in tests:
            print(f"  {_relative(path)}")
        return 0

    if args.jobs > 1:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(run_module, tests))
    else:
        results = [run_module(path) for path in tests]

    summary = aggregate(results)
    checks = failed_checks(summary, threshold=args.threshold,
                           module_threshold=args.module_threshold,
                           min_tests=args.min_tests)
    text = _report_text(summary, threshold=args.threshold,
                        module_threshold=args.module_threshold,
                        min_tests=args.min_tests, checks=checks)
    if args.report is not None:
        report = Path(args.report)
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(text, encoding="utf-8", newline="\r\n")
        print(f"報告已寫入：{report}")
    print(text)
    if checks:
        print(f"GUI: {len(checks)} CHECK(S) FAILED")
        return 1
    print("GUI: ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
