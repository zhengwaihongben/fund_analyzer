# -*- coding: utf-8 -*-
"""Run the whole ``unittest`` suite as one process per module, ``--jobs`` at a time.

``python -m unittest discover -s tests -t .`` runs all 143 test modules in one
interpreter: 2325 tests, ~400-700 s on the development machine, because the
suite mixes GUI/Tk modules, SQLite work and pandas math.  Nothing in the suite
shares state across modules (no ``os.chdir``, no fixed repo-relative write path,
no bound port), so each module can run in its own process and ``N`` modules at a
time.  The child reports the four ``unittest`` counters in a machine-readable
line, so the aggregate is exactly the ``discover`` count.

Usage::

    python scripts/run_tests_parallel.py                     # all modules, 8 jobs
    python scripts/run_tests_parallel.py --jobs 4
    python scripts/run_tests_parallel.py --modules 'test_gui*'
    python scripts/run_tests_parallel.py --jobs 1 --failfast
    python scripts/run_tests_parallel.py --single-module tests.test_utils

Design rules:

* One module == one child process (``scripts/_parallel_child.py``).  A Tk
  teardown crash or a hard ``SystemExit`` can only kill that child.
* Every child gets a private ``TEMP``/``TMP``/``TMPDIR`` from
  ``tempfile.mkdtemp()``; the directory is removed afterwards.
* A child that dies without a readable result counts as ``FAILED`` with the
  last ten ``stderr`` lines attached — the runner itself never raises because a
  module crashed.
* Modules listed in ``--serial-modules`` run alone (no pool) *before* the
  parallel phase; see ``docs/development/test_runner.md`` for why that list is
  empty today and what has to be true before a module is added to it.
* The modules measured to dominate the wall clock (``DEFAULT_HEAVY_MODULES``)
  are dispatched first, so a 300 s module overlaps the rest of the suite instead
  of extending the tail.  Only the order changes; each module still runs once.

Exit codes: ``0`` every module green, ``1`` at least one failure/error/crash,
``2`` the runner itself refused the job (bad pattern, unknown serial module,
unreadable test directory).
"""
from __future__ import annotations

import argparse
import fnmatch
import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
CHILD = Path(__file__).resolve().parent / "_parallel_child.py"
#: Test hook: point the runner at a fake child without editing the real one.
CHILD_SCRIPT_ENV = "FA_TESTRUNNER_CHILD"

MODULE_PATTERN = "test*.py"
#: Every module runs in its own process, so no module needs exclusivity today.
#: A module belongs here only when it needs the whole machine to itself: a fixed
#: port, a fixed path outside ``TEMP``, or a before/after hash of a file another
#: module could write.  ``--serial-modules`` extends this at call time.
DEFAULT_SERIAL_MODULES: tuple[str, ...] = ()
#: Modules that dominate the wall clock, heaviest first, measured 2026-11-30 on
#: 12 cores over 146 modules (`--jobs 4`: 2412 s of module time, 713 s wall).
#: Dispatching them first keeps a 300 s module from starting after everything
#: else and adding its whole duration to the tail: same modules, same counters,
#: shorter wall clock.  A name that no longer exists is ignored.
DEFAULT_HEAVY_MODULES: tuple[str, ...] = (
    "test_research_bundle",          # ~295 s
    "test_verify_research_bundle",   # ~168 s
    "test_compare_runs_cli",         # ~111 s
    "test_gui_backtest_view",        # ~108 s
    "test_g5_readonly",              # ~103 s
    "test_validation_run",           # ~80 s
    "test_reports_history",          # ~45 s
    "test_gui_performance",          # ~44 s
)
DEFAULT_JOBS = min(8, os.cpu_count() or 1)
DEFAULT_TIMEOUT = 900.0
STDERR_TAIL_LINES = 10
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_RUNNER_ERROR = 2

_RESULT_LINE = re.compile(r"^MODULE_RESULT:(?P<body>.*)$", re.MULTILINE)
_FIELD = re.compile(r"(?P<key>[a-z_]+)=(?P<value>-?\d+(?:\.\d+)?)")
_RAN = re.compile(r"^Ran (?P<tests>\d+) tests? in [\d.]+s", re.MULTILINE)
_OUTCOME = re.compile(r"^(?P<verdict>OK|FAILED)(?: \((?P<counts>[^)]*)\))?\s*$",
                      re.MULTILINE)
_OUTCOME_COUNT = re.compile(r"(?P<key>failures|errors|skipped)=(?P<value>\d+)")
_FAILURE_HEAD = re.compile(
    r"^(?:FAIL|ERROR): (?P<name>\S+)(?: \((?P<ident>[^)]+)\))?", re.MULTILINE)
_COUNTERS = ("tests", "failures", "errors", "skipped")


class RunnerError(RuntimeError):
    """The runner cannot start: bad pattern, unknown module, empty selection."""


@dataclass(frozen=True)
class ModuleResult:
    """One module's outcome, in ``unittest`` counters plus the process story."""

    module: str
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    seconds: float = 0.0
    ok: bool = True
    reason: str = ""
    details: tuple[str, ...] = ()
    stderr_tail: tuple[str, ...] = ()

    @property
    def total_bad(self) -> int:
        return self.failures + self.errors


@dataclass
class RunSummary:
    """Everything the report needs: results, wall clock and how many ran."""

    results: tuple[ModuleResult, ...]
    elapsed: float
    jobs: int
    skipped_modules: tuple[str, ...] = ()

    @property
    def tests(self) -> int:
        return sum(item.tests for item in self.results)

    @property
    def failures(self) -> int:
        return sum(item.failures for item in self.results)

    @property
    def errors(self) -> int:
        return sum(item.errors for item in self.results)

    @property
    def skipped(self) -> int:
        return sum(item.skipped for item in self.results)

    @property
    def failed_modules(self) -> tuple[ModuleResult, ...]:
        return tuple(item for item in self.results if not item.ok)

    @property
    def ok(self) -> bool:
        return bool(self.results) and not self.failed_modules and not self.skipped_modules


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------
def module_name(path: Path) -> str:
    """``tests/test_foo.py`` -> ``tests.test_foo`` (the name ``discover`` uses)."""
    return f"tests.{path.stem}"


def discover_modules(root: Path | None = None) -> tuple[str, ...]:
    """Every module ``unittest discover -s tests -t .`` would import, sorted."""
    base = (root or ROOT) / "tests"
    if not base.is_dir():
        raise RunnerError(f"找不到測試目錄：{base}")
    return tuple(sorted(module_name(path) for path in base.glob(MODULE_PATTERN)
                        if path.is_file()))


def _bare(module: str) -> str:
    return module[len("tests."):] if module.startswith("tests.") else module


def select_modules(modules: Sequence[str], spec: str | None) -> list[str]:
    """Apply ``--modules`` (comma separated globs over the dotted or bare name)."""
    if not spec or not spec.strip():
        return list(modules)
    patterns = [item.strip() for item in spec.split(",") if item.strip()]
    if not patterns:
        return list(modules)
    selected = [name for name in modules
                if any(fnmatch.fnmatchcase(name, pattern)
                       or fnmatch.fnmatchcase(_bare(name), pattern)
                       for pattern in patterns)]
    if not selected:
        raise RunnerError(f"--modules {spec!r} 沒有匹配任何模組")
    return selected


def resolve_serial_modules(known: Iterable[str], spec: str | None) -> tuple[str, ...]:
    """Default serial modules plus ``--serial-modules``; unknown names are an error."""
    chosen = {name for name in DEFAULT_SERIAL_MODULES}
    known_set = set(known)
    for item in (spec or "").split(","):
        entry = item.strip()
        if not entry:
            continue
        dotted = entry if entry.startswith("tests.") else f"tests.{entry}"
        if dotted not in known_set:
            raise RunnerError(f"--serial-modules {entry!r} 不是已知的測試模組")
        chosen.add(dotted)
    return tuple(sorted(chosen))


def order_modules(modules: Sequence[str],
                  heavy: Sequence[str] = DEFAULT_HEAVY_MODULES) -> list[str]:
    """Put the measured-heavy modules first, keep everyone else in given order.

    The order only decides *when* a module starts; every module still runs
    exactly once, so the four counters cannot change.  Names in ``heavy`` that
    are not part of ``modules`` (renamed module, ``--modules`` selection) are
    skipped instead of being an error.
    """
    by_bare = {_bare(name): name for name in modules}
    head: list[str] = []
    for name in heavy:
        module = by_bare.get(_bare(name))
        if module is not None and module not in head:
            head.append(module)
    chosen = set(head)
    return head + [name for name in modules if name not in chosen]


# --------------------------------------------------------------------------
# child output
# --------------------------------------------------------------------------
def _structured_counts(text: str) -> dict[str, int] | None:
    """The child's own ``MODULE_RESULT:`` line, if it printed one."""
    for match in reversed(_RESULT_LINE.findall(text or "")):
        fields = {key: float(value)
                  for key, value in _FIELD.findall(match)}
        if all(name in fields for name in _COUNTERS):
            return {name: int(fields[name]) for name in _COUNTERS}
    return None


def _unittest_counts(text: str) -> dict[str, int] | None:
    """Fallback: parse ``Ran 12 tests ...`` + ``OK``/``FAILED (...)`` summary."""
    ran = list(_RAN.finditer(text or ""))
    if not ran:
        return None
    counts = {"tests": int(ran[-1].group("tests")), "failures": 0,
              "errors": 0, "skipped": 0}
    outcome = list(_OUTCOME.finditer((text or "")[ran[-1].end():]))
    if not outcome:                          # killed before the verdict
        return None
    for key, value in _OUTCOME_COUNT.findall(outcome[-1].group("counts") or ""):
        counts[key] = int(value)
    if outcome[-1].group("verdict") == "FAILED" and not (counts["failures"]
                                                         or counts["errors"]):
        counts["failures"] = 1               # fail closed, never call it green
    return counts


def parse_counts(text: str) -> dict[str, int] | None:
    """Four counters from a child's stdout, structured line first."""
    return _structured_counts(text) or _unittest_counts(text)


def _failure_ids(text: str) -> tuple[str, ...]:
    """The dotted test ids from ``FAIL: name (dotted.id)`` / ``ERROR:`` lines."""
    found = (match.group("ident") or match.group("name")
             for match in _FAILURE_HEAD.finditer(text or ""))
    return tuple(dict.fromkeys(found))


def _tail(text: str | None, lines: int = STDERR_TAIL_LINES) -> tuple[str, ...]:
    if not text:
        return ()
    stripped = [line.rstrip() for line in text.strip().splitlines() if line.strip()]
    return tuple(stripped[-lines:])


def parse_child_output(module: str, *, stdout: str = "", stderr: str = "",
                       returncode: int = 0, seconds: float = 0.0,
                       reason: str = "") -> ModuleResult:
    """Turn one finished child into a :class:`ModuleResult`; never raises."""
    counts = parse_counts(stdout or "")
    details = _failure_ids(stdout)
    tail = _tail(stderr)
    unreadable = {"tests": 0, "failures": 0, "errors": 1, "skipped": 0}

    def make(ok: bool, why: str, counters: dict[str, int]) -> ModuleResult:
        return ModuleResult(module=module, seconds=seconds, ok=ok, reason=why,
                            details=details, stderr_tail=tail, **counters)

    if returncode not in (0, 1):
        # A crashed child: keep the counts it managed to print, but never green.
        return make(False, reason or f"子程序離開碼 {returncode}（崩潰）",
                    counts or unreadable)
    if counts is None:
        return make(False, reason or "讀不到子程序結果（沒有結果行也沒有 unittest 摘要）",
                    unreadable)
    if counts["failures"] or counts["errors"]:
        return make(False, reason or f"{counts['failures']} failures, "
                                     f"{counts['errors']} errors", counts)
    if returncode != 0:
        return make(False, reason or f"離開碼 {returncode} 但失敗計數為 0", counts)
    return make(True, "", counts)


# --------------------------------------------------------------------------
# one module
# --------------------------------------------------------------------------
def child_environment(temp_dir: Path, base: dict[str, str] | None = None) -> dict[str, str]:
    """The parent environment with every temp variable pointed at ``temp_dir``."""
    env = dict(os.environ if base is None else base)
    for key in ("TEMP", "TMP", "TMPDIR"):
        env[key] = str(temp_dir)
    return env


def run_module(module: str, *, child: Path | None = None,
               timeout: float = DEFAULT_TIMEOUT) -> ModuleResult:
    """Run one module in a child process with a private temp directory."""
    executable = Path(child or os.environ.get(CHILD_SCRIPT_ENV) or CHILD)
    temp_dir = Path(tempfile.mkdtemp(prefix="fa_testrun_"))
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            [sys.executable, str(executable), module],
            cwd=str(ROOT), env=child_environment(temp_dir),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return ModuleResult(module=module, errors=1, ok=False,
                            seconds=time.perf_counter() - started,
                            reason=f"超過 {timeout:g} 秒未結束（已終止）")
    except OSError as exc:
        return ModuleResult(module=module, errors=1, ok=False,
                            seconds=time.perf_counter() - started,
                            reason=f"無法啟動子程序：{exc}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return parse_child_output(
        module, stdout=completed.stdout, stderr=completed.stderr,
        returncode=completed.returncode,
        seconds=time.perf_counter() - started)


# --------------------------------------------------------------------------
# scheduling
# --------------------------------------------------------------------------
Runner = Callable[[str], ModuleResult]


def _bound_runner(runner: Runner, timeout: float) -> Runner:
    """Bind ``--timeout`` into the real runner; injected fakes keep one argument."""
    if runner is run_module:
        return functools.partial(run_module, timeout=timeout)
    return runner


def run_modules(modules: Sequence[str], *, jobs: int = DEFAULT_JOBS,
                failfast: bool = False,
                serial_modules: Sequence[str] = DEFAULT_SERIAL_MODULES,
                heavy_modules: Sequence[str] = DEFAULT_HEAVY_MODULES,
                timeout: float = DEFAULT_TIMEOUT,
                runner: Runner = run_module,
                progress: Callable[[ModuleResult], None] | None = None,
                ) -> tuple[list[ModuleResult], list[str]]:
    """Run every module; return ``(results, modules_not_started)``.

    ``serial_modules`` run one at a time with no pool alive, before the
    parallel phase.  ``heavy_modules`` are dispatched before the rest of the
    pool queue, heaviest first, so their long runtime overlaps the others.
    ``failfast`` stops scheduling new modules after the first failed one;
    modules already running are allowed to finish.  ``timeout`` is the
    per-module child timeout and applies to the serial and parallel phases
    alike.
    """
    runner = _bound_runner(runner, timeout)
    ordered = list(modules)
    serial_names = set(serial_modules)
    serial = [name for name in ordered if name in serial_names]
    parallel = order_modules([name for name in ordered
                              if name not in serial_names], heavy_modules)
    results: list[ModuleResult] = []
    not_started: list[str] = []
    stopped = False

    def record(result: ModuleResult) -> None:
        results.append(result)
        if progress is not None:
            progress(result)

    for name in serial:
        if stopped:
            not_started.append(name)
            continue
        result = runner(name)
        record(result)
        stopped = failfast and not result.ok
    if stopped:
        # --failfast: everything not yet started is reported, never silently lost.
        not_started.extend(parallel)
        parallel = []
    if parallel:
        if jobs <= 1:
            for name in parallel:
                if stopped:
                    not_started.append(name)
                    continue
                result = runner(name)
                record(result)
                stopped = failfast and not result.ok
        else:
            with ThreadPoolExecutor(max_workers=jobs) as pool:
                queue = deque(parallel)
                running: dict = {}
                try:
                    while queue or running:
                        while queue and len(running) < jobs:
                            name = queue.popleft()
                            running[pool.submit(runner, name)] = name
                        done, _ = wait(tuple(running),
                                       return_when=FIRST_COMPLETED)
                        for future in done:
                            running.pop(future, None)
                            result = future.result()
                            record(result)
                            if failfast and not result.ok:
                                stopped = True
                        if stopped and queue:
                            not_started.extend(queue)
                            queue.clear()
                except BaseException:
                    for future in running:
                        future.cancel()
                    raise
    return results, not_started


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------
def format_report(summary: RunSummary, *, stream=None) -> None:
    """One line per module, a totals line, then the machine-readable RESULT."""
    out = stream if stream is not None else sys.stdout
    results = sorted(summary.results, key=lambda item: item.module)
    width = max([len("module")] + [len(item.module) for item in results])
    out.write(f"{'module'.ljust(width)}  {'tests':>6} {'fail':>5} {'err':>5} "
              f"{'skip':>5} {'secs':>8}  status\n")
    for item in results:
        out.write(f"{item.module.ljust(width)}  {item.tests:>6} {item.failures:>5} "
                  f"{item.errors:>5} {item.skipped:>5} {item.seconds:>8.2f}  "
                  f"{'ok' if item.ok else 'FAILED'}\n")
    failed = summary.failed_modules
    if failed:
        out.write("\n失敗明細:\n")
        for item in failed:
            out.write(f"  {item.module}: {item.reason or 'failed'}\n")
            for detail in item.details:
                out.write(f"    {detail}\n")
            if item.stderr_tail:
                out.write(f"    stderr 尾 {len(item.stderr_tail)} 行:\n")
                for line in item.stderr_tail:
                    out.write(f"      {line}\n")
    if summary.skipped_modules:
        out.write(f"\n未執行模組（--failfast 停止排程）：{len(summary.skipped_modules)}\n")
        for name in summary.skipped_modules:
            out.write(f"  {name}\n")
    out.write("-" * (width + 42) + "\n")
    out.write(f"TOTAL: {len(results)} modules, {summary.tests} tests, "
              f"{summary.failures} failures, {summary.errors} errors, "
              f"{summary.skipped} skipped, {summary.elapsed:.1f}s wall, "
              f"{summary.jobs} jobs\n")
    out.write(f"RESULT: {summary.tests} tests, {summary.failures} failures, "
              f"{summary.errors} errors, {summary.skipped} skipped, "
              f"{summary.elapsed:.1f}s, {summary.jobs} jobs\n")


def _progress_line(result: ModuleResult, done: int, total: int) -> str:
    status = "ok" if result.ok else "FAILED"
    return (f"[{done:>3}/{total}] {status:<6} {result.module} "
            f"({result.tests} tests, {result.seconds:.1f}s)\n")


def exit_code_for(summary: RunSummary) -> int:
    """``0`` all green, ``1`` any failure/error/crash, nothing else."""
    return EXIT_OK if summary.ok else EXIT_FAILED


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the unittest suite one module per process, N at a time.")
    parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS,
                        help=f"modules to run at once (default {DEFAULT_JOBS})")
    parser.add_argument("--modules", default=None, metavar="GLOB",
                        help="comma separated globs over module names, "
                             "e.g. 'test_gui*' or 'tests.test_qdii*'")
    parser.add_argument("--failfast", action="store_true",
                        help="stop scheduling new modules after the first failure")
    parser.add_argument("--serial-modules", default="", metavar="LIST",
                        help="comma separated modules that must run alone")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"per-module timeout in seconds (default {DEFAULT_TIMEOUT:.0f})")
    parser.add_argument("--single-module", default=None, metavar="MODULE",
                        help="run exactly this dotted module (the child path)")
    return parser


def main(argv: list[str] | None = None, *,
         runner: Runner = run_module) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs 必須 >= 1")
    if args.timeout <= 0:
        parser.error("--timeout 必須 > 0")

    if args.single_module:
        name = args.single_module.strip()
        try:
            known = set(discover_modules())
        except RunnerError as exc:
            print(f"runner 錯誤：{exc}", file=sys.stderr)
            return EXIT_RUNNER_ERROR
        if name not in known:
            print(f"runner 錯誤：{name!r} 不是已知的測試模組", file=sys.stderr)
            return EXIT_RUNNER_ERROR
        result = _bound_runner(runner, args.timeout)(name)
        summary = RunSummary(results=(result,), elapsed=result.seconds, jobs=1)
        format_report(summary)
        return exit_code_for(summary)

    try:
        discovered = discover_modules()
        selected = select_modules(discovered, args.modules)
        serial = resolve_serial_modules(discovered, args.serial_modules)
    except RunnerError as exc:
        print(f"runner 錯誤：{exc}", file=sys.stderr)
        return EXIT_RUNNER_ERROR
    if not selected:
        print("runner 錯誤：沒有選到任何測試模組", file=sys.stderr)
        return EXIT_RUNNER_ERROR

    total = len(selected)
    done = 0

    def progress(result: ModuleResult) -> None:
        nonlocal done
        done += 1
        # Progress goes to stdout: a Windows console turns redirected *stderr*
        # into error records, which would drown the report in the acceptance log.
        sys.stdout.write(_progress_line(result, done, total))
        sys.stdout.flush()

    started = time.perf_counter()
    try:
        results, not_started = run_modules(
            selected, jobs=args.jobs, failfast=args.failfast,
            serial_modules=[name for name in serial if name in set(selected)],
            timeout=args.timeout,
            runner=runner, progress=progress)
    except Exception as exc:                 # noqa: BLE001 - runner must not crash
        print(f"runner 錯誤：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_RUNNER_ERROR
    summary = RunSummary(results=tuple(results),
                         elapsed=time.perf_counter() - started, jobs=args.jobs,
                         skipped_modules=tuple(not_started))
    format_report(summary)
    return exit_code_for(summary)


if __name__ == "__main__":
    raise SystemExit(main())
