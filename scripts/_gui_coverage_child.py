# -*- coding: utf-8 -*-
"""Run one GUI test module under a tracer and write its coverage JSON.

The parent (``scripts/gui_coverage.py``) starts this in a fresh interpreter per
``tests/test_gui*.py`` module.  Tk is torn down inside the child; writing the
payload first and leaving through ``os._exit`` keeps a Tk teardown crash or a
lingering poll callback from aborting the interpreter before the data is saved.
"""
from __future__ import annotations

import gc
import importlib.util
import io
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _targets() -> dict[str, str]:
    targets: dict[str, str] = {}
    for path in sorted((ROOT / "fa" / "gui").glob("*.py")):
        if path.name == "__init__.py":
            continue
        targets[os.path.normcase(str(path.resolve()))] = \
            path.relative_to(ROOT).as_posix()
    return targets


def main() -> int:
    if len(sys.argv) != 3:  # pragma: no cover - parent always passes both
        print("usage: _gui_coverage_child.py TEST_MODULE OUTPUT_JSON",
              file=sys.stderr)
        return 2
    module_path = Path(sys.argv[1]).resolve()
    output = Path(sys.argv[2])
    # Tk widgets created in worker threads must not be finalised during the
    # run (Tcl_AsyncDelete aborts the interpreter); os._exit below skips the
    # shutdown GC entirely, so collecting during the tests buys nothing.
    gc.disable()
    targets = _targets()
    hits: dict[str, set[int]] = {name: set() for name in targets.values()}

    def tracer(frame, event, arg):          # noqa: ANN001 - trace protocol
        key = targets.get(os.path.normcase(frame.f_code.co_filename))
        if key is None:
            return None
        if event == "line":
            hits[key].add(frame.f_lineno)
        return tracer

    spec = importlib.util.spec_from_file_location("_gui_coverage_test", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    result = None
    sys.settrace(tracer)
    try:
        spec.loader.exec_module(module)
        suite = unittest.TestLoader().loadTestsFromModule(module)
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    finally:
        sys.settrace(None)

    payload = {
        "tests_run": result.testsRun if result is not None else 0,
        "failures": [test.id() for test, _ in (result.failures if result else ())],
        "errors": [test.id() for test, _ in (result.errors if result else ())],
        "hits": {name: sorted(lines) for name, lines in hits.items()},
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with output.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    # Never let interpreter shutdown run Tk's teardown: a poll callback or a
    # widget finalised from another thread can abort the process right here.
    os._exit(0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
