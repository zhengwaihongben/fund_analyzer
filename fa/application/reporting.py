# -*- coding: utf-8 -*-
"""Application reporting service (V2.4 Stage D, D-04/D-06/D-07/D-08).

Read-only facade over the persisted records:

* ``render_backtest`` / ``render_estimation`` load a stored run through the
  accepted application services and hand it to the pure renderers;
* ``export_*`` write the same text under ``output/reports``;
* ``history_*`` return the summary rows the GUI lists.

Nothing here calls ``run_backtest`` or the estimator, and every repository
is closed in ``finally`` — importing this module must not start a backtest.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from fa.application import backtesting, estimation
from fa.config import PROJECT_ROOT
from fa.reporting import backtest_report, estimation_report
from fa.reporting.performance import PerformanceReport, analyze_performance
from fa.reporting.run_comparison import (
    RunComparison,
    compare_runs,
    render_comparison,
)
from fa.reporting.multi_comparison import (
    DEFAULT_RANK_METRIC,
    MAX_COMPARE_RUNS,
    MultiRunComparison,
    compare_many_runs,
    render_multi_comparison,
)

REPORTS_DIR = PROJECT_ROOT / "output" / "reports"
BACKTEST_SUFFIX = ".md"
ESTIMATION_SUFFIX = "_estimate.md"
COMPARISON_SUFFIX = ".md"


def history_estimations(fund_code: str | None = None, limit: int = 50,
                        *, repository_path: str | Path | None = None) -> list[dict]:
    return estimation.list_estimates(
        fund_code, limit, db_path=repository_path)


def history_backtests(spec_id: str | None = None, limit: int = 50,
                      *, repository_path: str | Path | None = None) -> list[dict]:
    """Summary rows from the one new read-only repository method."""
    from fa.data.database.repository import Repository

    path = Path(repository_path) if repository_path is not None else backtesting.DEFAULT_DATABASE
    repository = Repository(path, read_only=True)
    try:
        return repository.list_backtest_runs(spec_id, limit)
    finally:
        repository.close()


def render_backtest(run_id: str, *, repository_path: str | Path | None = None) -> str:
    return backtest_report.render(
        backtesting.load_run(run_id, repository_path=repository_path))


def render_estimation(run_id: str, *, repository_path: str | Path | None = None,
                      save_dir: str | Path | None = None) -> str:
    view = estimation.load_estimate(
        run_id, db_path=repository_path, save_dir=save_dir)
    return estimation_report.render(view)


def performance_report(run) -> PerformanceReport:
    """Pure derived view of one already-loaded run (F5).

    No repository is opened here: the caller owns the loaded ``BacktestRun``.
    """
    return analyze_performance(run)


def export_backtest(run_id: str, *, repository_path: str | Path | None = None,
                    target_dir: str | Path | None = None) -> Path:
    text = render_backtest(run_id, repository_path=repository_path)
    return _write(text, run_id, BACKTEST_SUFFIX, target_dir)


def export_estimation(run_id: str, *, repository_path: str | Path | None = None,
                      save_dir: str | Path | None = None,
                      target_dir: str | Path | None = None) -> Path:
    text = render_estimation(
        run_id, repository_path=repository_path, save_dir=save_dir)
    return _write(text, run_id, ESTIMATION_SUFFIX, target_dir)


def compare_backtest_runs(
    left_run_id: str,
    right_run_id: str,
    *,
    repository_path: str | Path | None = None,
) -> RunComparison:
    """Load two persisted runs in one **read-only** repository.

    The comparison is a viewer, so it must never migrate the file it opens: a
    read-only connection is used and an outdated schema raises instead of being
    upgraded (``DatabaseUpgradeRequired``).  A missing path is an error rather
    than a silent fallback to the application's own database.
    """
    left_id = str(left_run_id or "").strip()
    right_id = str(right_run_id or "").strip()
    if not left_id:
        raise LookupError(f"找不到回測紀錄：{left_run_id}")
    if not right_id:
        raise LookupError(f"找不到回測紀錄：{right_run_id}")
    if left_id == right_id:
        raise ValueError("同一筆回測不需要比較")

    from fa.data.database.repository import Repository

    if repository_path is None:
        raise ValueError("比較需要明確指定資料庫路徑")
    repository = Repository(Path(repository_path), read_only=True)
    try:
        left = repository.load_backtest_run(left_id)
        right = repository.load_backtest_run(right_id)
    finally:
        repository.close()
    if left is None:
        raise LookupError(f"找不到回測紀錄：{left_id}")
    if right is None:
        raise LookupError(f"找不到回測紀錄：{right_id}")
    return compare_runs(left, right)


def render_run_comparison(comparison: RunComparison) -> str:
    return render_comparison(comparison)


def export_comparison(
    comparison: RunComparison,
    *,
    target_dir: str | Path | None = None,
) -> Path:
    text = render_run_comparison(comparison)
    name = (f"{comparison.identity.left_run_id}_vs_"
            f"{comparison.identity.right_run_id}")
    return _write(text, name, COMPARISON_SUFFIX, target_dir)


def compare_many_backtest_runs(
    run_ids: Sequence[str],
    *,
    repository_path: str | Path | None = None,
    rank_by: str = DEFAULT_RANK_METRIC,
) -> MultiRunComparison:
    """Load two to six persisted runs in one **read-only** repository."""
    ids = [str(item if item is not None else "").strip() for item in run_ids]
    if len(ids) < 2:
        raise ValueError("多組比較至少需要 2 筆回測")
    if len(ids) > MAX_COMPARE_RUNS:
        raise ValueError(
            f"多組比較最多 {MAX_COMPARE_RUNS} 筆回測（收到 {len(ids)} 筆）")
    seen: set[str] = set()
    for run_id in ids:
        if not run_id:
            raise ValueError("回測 run_id 不可為空")
        if run_id in seen:
            raise ValueError(f"run_id 重複：{run_id}")
        seen.add(run_id)
    if repository_path is None:
        raise ValueError("比較需要明確指定資料庫路徑")

    from fa.data.database.repository import Repository

    repository = Repository(Path(repository_path), read_only=True)
    try:
        runs = []
        for run_id in ids:
            run = repository.load_backtest_run(run_id)
            if run is None:
                raise LookupError(f"找不到回測紀錄：{run_id}")
            runs.append(run)
    finally:
        repository.close()
    return compare_many_runs(runs, rank_by=rank_by)


def render_multi_comparison_report(comparison: MultiRunComparison) -> str:
    return render_multi_comparison(comparison)


def export_multi_comparison(
    comparison: MultiRunComparison,
    *,
    target_dir: str | Path | None = None,
) -> Path:
    text = render_multi_comparison(comparison)
    name = f"multi_comparison_{len(comparison.runs)}runs"
    return _write(text, name, COMPARISON_SUFFIX, target_dir)


def evaluate_qdii(fund_code: str | None = None, *, dedupe: str = "latest",
                  repository_path: str | Path | None = None):
    """QDII 估算準確度評估（QDII-D4）：唯讀載入歷史估算並統計誤差。"""
    from fa.application import evaluation

    return evaluation.evaluate_estimates(
        fund_code, db_path=repository_path, dedupe=dedupe)


def render_evaluation(report) -> str:
    from fa.reporting.evaluation_report import render

    return render(report)


def export_evaluation(report, save_dir: str | Path) -> dict:
    """寫出 Markdown／CSV／JSON 三份評估產物。"""
    from fa.application import evaluation

    return evaluation.write_evaluation_artifacts(report, save_dir)


def render_freshness_report(report) -> str:
    """H6：把唯讀新鮮度 read model 轉成 Markdown。"""
    from fa.application.freshness_report import render_freshness_report as render

    return render(report)


def export_freshness_report(report, save_dir: str | Path) -> dict:
    """H6：寫出 ``freshness_report.md`` 與 ``freshness_report.json``。"""
    from fa.application.freshness_report import export_freshness_report as export

    return export(report, save_dir)


def _write(text: str, run_id: str, suffix: str,
           target_dir: str | Path | None) -> Path:
    directory = Path(target_dir) if target_dir is not None else REPORTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{run_id}{suffix}"
    target.write_text(text, encoding="utf-8", newline="\r\n")
    return target


__all__ = [
    "BACKTEST_SUFFIX",
    "COMPARISON_SUFFIX",
    "ESTIMATION_SUFFIX",
    "REPORTS_DIR",
    "compare_backtest_runs",
    "compare_many_backtest_runs",
    "evaluate_qdii",
    "export_backtest",
    "export_comparison",
    "export_evaluation",
    "export_freshness_report",
    "export_multi_comparison",
    "export_estimation",
    "history_backtests",
    "history_estimations",
    "performance_report",
    "render_backtest",
    "render_estimation",
    "render_evaluation",
    "render_freshness_report",
    "render_run_comparison",
    "render_multi_comparison_report",
]
