# -*- coding: utf-8 -*-
"""Live verification of the backfill on a copy of the production database.

Copies ``data/database/fund_analyzer.db`` to
``data/database/fund_analyzer_backfill_test.db``, runs the plan built from the
reported failing strategy, then re-reads coverage and runs the backtest on the
copy. The production database is never written.
"""
from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

from fa.application import backtesting as service
from fa.application import data_backfill
from fa.backtesting.models import Instrument, RebalanceRule, StrategySpec, Weighting
from fa.backtesting.runner import run_backtest
from fa.data.database.connection import DEFAULT_DB_PATH
from fa.data.database.repository import Repository

ROOT = Path.cwd()
COPY = ROOT / "data" / "database" / "fund_analyzer_backfill_test.db"


def make_spec() -> StrategySpec:
    return StrategySpec(
        spec_id="backfill-test",
        universe=(
            Instrument("LLY", "US", "USD"),
            Instrument("UNH", "US", "USD"),
            Instrument("AZN", "GB", "GBP"),
        ),
        start=date(2024, 6, 15),
        end=date(2026, 11, 24),
        initial_capital=3_000.0,
        weighting=Weighting.EQUAL,
        rebalance=RebalanceRule(frequency="weekly", anchor=2),
        benchmark=".NDX",
    )


def counts(path: Path) -> dict[str, int]:
    repository = Repository(path)
    try:
        row = repository._conn.execute(
            "SELECT (SELECT COUNT(*) FROM market_prices), "
            "(SELECT COUNT(*) FROM fx_rates), "
            "(SELECT COUNT(*) FROM price_revisions)").fetchone()
        return {"market_prices": row[0], "fx_rates": row[1],
                "price_revisions": row[2]}
    finally:
        repository.close()


def anomaly_kinds(run) -> dict[str, int]:
    kinds: dict[str, int] = {}
    for line in run.anomalies:
        key = line.split(":", 1)[0]
        kinds[key] = kinds.get(key, 0) + 1
    return kinds


def main() -> int:
    spec = make_spec()
    plan = data_backfill.plan_backfill(spec)
    print("plan", plan.tickers, plan.benchmark, plan.currencies,
          plan.start, plan.end)

    if COPY.exists():
        COPY.unlink()
    shutil.copy2(DEFAULT_DB_PATH, COPY)
    before = counts(COPY)
    coverage_before = service.inspect_data_coverage(spec, repository_path=COPY)
    print("coverage before", coverage_before)

    result = data_backfill.run_backfill(plan, repository_path=COPY)
    print("backfill ok", result.ok)
    print(result.summary_text())
    after = counts(COPY)
    print("counts", before, "->", after)
    for line in result.messages:
        print("  msg", line)

    coverage_after = service.inspect_data_coverage(spec, repository_path=COPY)
    print("coverage after", coverage_after)

    repository = Repository(COPY)
    try:
        run, created = run_backtest(spec, repository)
    finally:
        repository.close()
    print("run", run.run_id[:12], "created", created,
          "points", len(run.equity_curve), "trades", len(run.trades))
    print("anomalies", len(run.anomalies), anomaly_kinds(run))
    print("cagr", run.metrics.cagr, "maxdd", run.metrics.max_drawdown)
    print("quality", run.quality.grade if run.quality else None)
    print("counts after backtest", counts(COPY))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
