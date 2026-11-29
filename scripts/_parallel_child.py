# -*- coding: utf-8 -*-
"""Run one test module in a fresh interpreter and report machine-readable counts.

Started by ``scripts/run_tests_parallel.py`` (one child per ``tests/test*.py``
module, never imported into the parent).  The parent gives this process its own
``TEMP``/``TMP``/``TMPDIR`` (a ``tempfile.mkdtemp()`` directory next to the
platform temp root), so two modules can never collide on a temporary file name.

Output contract — the last line is the only thing the parent trusts::

    MODULE_RESULT: tests=12 failures=0 errors=0 skipped=1 seconds=3.42

Everything above it is the ordinary ``unittest`` stream (dots, failure blocks,
the ``Ran 12 tests`` summary) and is kept for a person reading a failed child.
The module is loaded through ``unittest.TestLoader().loadTestsFromName``, so a
module that defines ``load_tests`` behaves exactly as under ``discover``; the
per-module counts therefore add up to the one-process ``discover`` count.

Exit codes: ``0`` green, ``1`` failures or errors, ``2`` the module could not be
loaded (the parent records that as a crash).  The process leaves through
``os._exit`` *after* flushing: a Tk teardown or a lingering poll callback must
never abort the interpreter after the counts were already produced (the same
reason ``scripts/_gui_coverage_child.py`` leaves that way).
"""
from __future__ import annotations

import os
import sys
import time
import traceback
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RESULT_PREFIX = "MODULE_RESULT:"


def _utf8(stream):  # noqa: ANN001, ANN202 - sys.stdout/sys.stderr
    """Never let a non-UTF-8 console code page break a test module's output."""
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8", errors="backslashreplace")
        except (ValueError, OSError):        # pragma: no cover - exotic stream
            pass
    return stream


def _result_line(*, tests: int, failures: int, errors: int, skipped: int,
                 seconds: float) -> str:
    return (f"{RESULT_PREFIX} tests={tests} failures={failures} errors={errors} "
            f"skipped={skipped} seconds={seconds:.2f}")


def run(module_name: str) -> int:
    started = time.perf_counter()
    try:
        suite = unittest.TestLoader().loadTestsFromName(module_name)
    except (ImportError, SyntaxError, ValueError):
        traceback.print_exc()
        print(_result_line(tests=0, failures=0, errors=1, skipped=0,
                           seconds=time.perf_counter() - started))
        return 2
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
    print(_result_line(
        tests=result.testsRun,
        failures=len(result.failures),
        errors=len(result.errors),
        skipped=len(result.skipped),
        seconds=time.perf_counter() - started,
    ))
    return 0 if result.wasSuccessful() else 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    stdout, stderr = _utf8(sys.stdout), _utf8(sys.stderr)
    if len(args) != 1:
        print("usage: _parallel_child.py tests.MODULE", file=stderr)
        return 2
    code = 2
    try:
        code = run(args[0])
    except BaseException:                    # noqa: BLE001 - reported, not raised
        traceback.print_exc()
        code = 2
    finally:
        stdout.flush()
        stderr.flush()
    # Skip interpreter shutdown (Tk widget finalisation, atexit hooks): the
    # counts are already on the pipe and nothing below may turn a green module
    # into a crashed child.
    os._exit(code)
    return code                             # pragma: no cover - unreachable


if __name__ == "__main__":
    raise SystemExit(main())
