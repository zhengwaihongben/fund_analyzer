# -*- coding: utf-8 -*-
"""G1-A13 (optional): backfill GBP/CHF on a *copy* of the production DB.

Production is never written.  Prints the before/after coverage, the gap counts
and the update counts so the evidence file can quote them.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fa.application import data_management as service  # noqa: E402
from fa.data.database.repository import Repository  # noqa: E402

SOURCE = ROOT / "data" / "database" / "fund_analyzer.db"
START = date(2023, 11, 27)
END = date(2026, 11, 26)


def _summary(report):
    fx = {row.key: row for row in report.fx}
    return {
        key: (fx[key].rows, fx[key].first_date, fx[key].last_date,
              None if fx[key].coverage is None else round(fx[key].coverage, 4))
        for key in ("GBP", "CHF")
        if key in fx
    }


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "g1a13.db"
        shutil.copy2(SOURCE, copy)
        before_report = service.coverage_report(
            repository_path=copy, start=START, end=END, as_of=END,
            currencies=["GBP", "CHF"],
        )
        before_gaps = service.detect_gaps(before_report)
        print("before fx:", _summary(before_report))
        print("before gaps:", len(before_gaps), [g.kind for g in before_gaps])

        request = service.UpdateRequest(
            currencies=["GBP", "CHF"], start=START, end=END, mode="missing"
        )
        plan = service.plan_update(request, repository_path=copy)
        print("plan segments:", [(seg.scope, seg.keys, seg.start, seg.end) for seg in plan.segments])

        result = service.run_update(plan, repository_path=copy)
        print("ok:", result.ok, "status:", result.status)
        print("inserted/updated/revisions:", result.inserted, result.updated, result.revisions)
        print("errors:", list(result.errors)[:5])
        print("summary:", result.summary_text())

        after_report = service.coverage_report(
            repository_path=copy, start=START, end=END, as_of=END,
            currencies=["GBP", "CHF"],
        )
        after_gaps = service.detect_gaps(after_report)
        print("after fx:", _summary(after_report))
        print("after gaps:", len(after_gaps), [g.kind for g in after_gaps])

        repository = Repository(copy)
        try:
            print("backtest runs:", repository.count_backtest_runs())
            print("update log rows:", len(service.list_update_runs(repository_path=copy)))
        finally:
            repository.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
