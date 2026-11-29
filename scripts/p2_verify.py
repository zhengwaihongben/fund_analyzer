# -*- coding: utf-8 -*-
"""P2 one-key verification: read-only, re-runnable, prints PASS/FAIL per check.

    python scripts/p2_verify.py                 # auto phase (core checks only)
    python scripts/p2_verify.py --phase before  # A2 not applied yet
    python scripts/p2_verify.py --phase after   # A2 applied

Exit code 0 and ``P2: ALL CHECKS PASSED`` only when every check passes.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import data_management as service  # noqa: E402
from fa.data import coverage  # noqa: E402
from fa.gui.data_management_window import coverage_rows  # noqa: E402
from fa.utils.calendars import calendar_for  # noqa: E402

DB = ROOT / "data" / "database" / "fund_analyzer.db"
WINDOW = (date(2023, 11, 27), date(2026, 11, 26))
AS_OF = date(2026, 11, 27)
FAILS: list[str] = []


def check(cid: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"PASS {cid} {detail}")
    else:
        FAILS.append(cid)
        print(f"FAIL {cid} {detail}")


def _report(**kwargs):
    return service.coverage_report(
        repository_path=DB, start=WINDOW[0], end=WINDOW[1], as_of=AS_OF, **kwargs
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("auto", "before", "after"), default="auto")
    args = parser.parse_args()

    has_benchmark = hasattr(coverage, "benchmark_sessions")
    has_weekday = hasattr(coverage, "weekday_sessions")
    check("C1", has_benchmark and not has_weekday,
          f"benchmark_sessions={has_benchmark} weekday_sessions={has_weekday}")

    sessions = (
        coverage.benchmark_sessions(WINDOW[0], WINDOW[1], calendar_for)
        if has_benchmark else ()
    )
    check("C2", len(sessions) == 753, f"len={len(sessions)}")

    benchmark = _report(benchmarks=[".NDX"]).benchmark
    row = benchmark[0] if benchmark else None
    ok = (
        row is not None
        and row.key == ".NDX"
        and row.rows == 752
        and row.expected_sessions == 753
        and (row.coverage or 0.0) >= 0.99
        and row.status == "good"
    )
    check("C3", ok, f"{row}")

    gbp = _report(currencies=["GBP"]).fx
    expected = gbp[0].expected_sessions if gbp else None
    check("C4", expected == 753, f"GBP expected={expected}")

    currencies = {entry.key: entry for entry in _report(currencies=["GBP", "CHF"]).fx}
    if args.phase == "before":
        condition = all(
            row.coverage is not None and row.coverage < 0.05
            for row in currencies.values()
        )
        detail = ", ".join(
            f"{key} {row.coverage:.4f}" for key, row in currencies.items()
        )
    elif args.phase == "after":
        condition = all(
            row.coverage is not None
            and row.coverage >= 0.95
            and row.expected_sessions == 753
            for row in currencies.values()
        )
        detail = ", ".join(
            f"{key} {row.covered_sessions}/{row.expected_sessions}={row.coverage:.4f}"
            for key, row in currencies.items()
        )
    else:
        condition = len(currencies) == 2 and all(
            row.expected_sessions == 753
            and row.coverage is not None
            and 0.0 <= row.coverage <= 1.0
            for row in currencies.values()
        )
        detail = ", ".join(
            f"{key} {row.expected_sessions}/{row.coverage:.4f}" for key, row in currencies.items()
        )
    check("C5", condition, f"phase={args.phase} {detail}")

    gui = (ROOT / "fa" / "gui" / "data_management_window.py").read_text(encoding="utf-8")
    check("C6", gui.count("基準") >= 2 and "benchmark_var" in gui,
          f"基準={gui.count('基準')} benchmark_var={'benchmark_var' in gui}")

    bench_row = benchmark[0] if benchmark else None
    first = coverage_rows(SimpleNamespace(price=(), fx=(), benchmark=(bench_row,)))[0][0]
    check("C7", first == "基準", f"first={first!r}")

    g1_spec = (
        ROOT / "docs" / "technical_specification" / "G" / "02_g1_data_management.md"
    ).read_text(encoding="utf-8")
    check("C8", "### 4.1" in g1_spec and "benchmark_sessions" in g1_spec,
          f"4.1={'### 4.1' in g1_spec} benchmark_sessions={'benchmark_sessions' in g1_spec}")

    evidence = (
        ROOT / "docs" / "development" / "g_evidence" / "G1_data_management.md"
    ).read_text(encoding="utf-8")
    backlog = (ROOT / "docs" / "development" / "backlog.md").read_text(encoding="utf-8")
    check("C9", "P2 追記" in evidence and "P2 — data coverage fixes" in backlog,
          f"evidence={'P2 追記' in evidence} backlog={'P2 — data coverage fixes' in backlog}")

    script = ROOT / "scripts" / "p2_a2_backfill.py"
    evidence_doc = ROOT / "docs" / "development" / "g_evidence" / "P2_data_coverage.md"
    check("C10", script.exists() and evidence_doc.exists(),
          f"script={script.exists()} evidence_doc={evidence_doc.exists()}")

    completed = subprocess.run(
        [sys.executable, "-m", "unittest", "tests.test_coverage",
         "tests.test_data_management", "-q"],
        cwd=ROOT,
    )
    check("C11", completed.returncode == 0, f"unittest exit={completed.returncode}")

    if FAILS:
        print(f"P2: FAILED ({len(FAILS)})")
        return 1
    print("P2: ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
