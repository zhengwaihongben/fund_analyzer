# -*- coding: utf-8 -*-
"""QDII 估算準確度評估的應用層服務（QDII-D4）。

職責只有三件：以**唯讀**連線把 runs／results／inputs／official_nav 撈出來、
交給 :mod:`fa.analysis.nav_evaluation` 做統計、把三份產物寫到指定目錄。

這裡刻意不用 Repository：

* 評估只需要固定的幾個欄位，自帶 SELECT 比逐一呼叫領域方法清楚；
* Repository 的建構子會碰到 schema 檢查路徑，評估檢視器不應該有機會升級檔案。

連線一律 ``read_only=True`` + ``allow_old_schema=True``——舊 schema 的資料庫
應該直接報錯，而不是被評估工具偷偷遷移。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from fa.analysis import nav_evaluation as core

RUNS_QUERY = """
SELECT r.run_id, r.fund_code, f.fund_type, r.model_version, r.target_nav_date,
       r.base_nav_date, r.created_at, r.holdings_quarter, r.look_ahead_status,
       r.holdings_pit_status, r.strict_pit
FROM estimation_runs AS r
LEFT JOIN funds AS f ON f.fund_code = r.fund_code
{where}
ORDER BY r.target_nav_date, r.run_id
"""

RESULTS_QUERY = """
SELECT run_id, status, base_nav, estimated_nav, estimated_return, coverage_ratio,
       uncovered_weight, data_quality, quality_score
FROM estimation_results
"""

OFFICIAL_QUERY = """
SELECT fund_code, nav_date, nav, source FROM official_nav
"""

INPUTS_QUERY = """
SELECT run_id, payload_json FROM estimation_inputs
"""


def _connect(db_path: str | Path | None):
    from fa.data.database.connection import connect, default_db_path

    path = Path(db_path) if db_path is not None else default_db_path()
    return connect(path, read_only=True, allow_old_schema=True)


def _rows(connection, query: str, params: tuple = ()) -> list[dict]:
    cursor = connection.execute(query, params)
    columns = [description[0] for description in cursor.description or ()]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _load_inputs(connection) -> dict[str, dict]:
    payloads: dict[str, dict] = {}
    for row in _rows(connection, INPUTS_QUERY):
        raw = row.get("payload_json")
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict):
            payloads[str(row.get("run_id") or "")] = parsed
    return payloads


def _official_index(connection) -> dict[tuple[str, str], tuple[float | None, str]]:
    index: dict[tuple[str, str], tuple[float | None, str]] = {}
    for row in _rows(connection, OFFICIAL_QUERY):
        day = core.normalise_nav_date(row.get("nav_date"))
        if not day:
            continue
        nav = row.get("nav")
        try:
            value = float(nav) if nav is not None else None
        except (TypeError, ValueError):
            value = None
        index[(str(row.get("fund_code") or ""), day)] = (
            value, str(row.get("source") or ""))
    return index


def _replay_summary(
    samples: tuple,
    payloads: dict[str, dict],
) -> dict:
    summary = {"ok": 0, "not_replayable": 0, "mismatch": 0, "max_difference": None}
    differences: list[float] = []
    for sample in samples:
        result = core.replay_estimate(
            payloads.get(sample.run_id), stored_nav=sample.estimated_nav)
        if result["status"] != "ok":
            summary["not_replayable"] += 1
            continue
        within = result["within_tolerance"]
        if within is None:
            summary["not_replayable"] += 1
        elif within:
            summary["ok"] += 1
            differences.append(abs(result["difference"]))
        else:
            summary["mismatch"] += 1
            differences.append(abs(result["difference"]))
    if differences:
        summary["max_difference"] = max(differences)
    return summary


def load_evaluation_samples(
    fund_code: str | None = None,
    *,
    db_path: str | Path | None = None,
    dedupe: str = "latest",
):
    """回傳配對後的樣本（不做 replay、不寫檔）。"""
    connection = _connect(db_path)
    try:
        where = "WHERE r.fund_code = ?" if fund_code else ""
        params: tuple = (fund_code,) if fund_code else ()
        runs = _rows(connection, RUNS_QUERY.format(where=where), params)
        results = {str(row.get("run_id") or ""): row
                   for row in _rows(connection, RESULTS_QUERY)}
        official = _official_index(connection)
        payloads = _load_inputs(connection)
    finally:
        connection.close()

    every = core.build_samples(runs, results, official, payloads, dedupe="none")
    kept, _collapsed = core.deduplicate(every, dedupe)
    return kept


def evaluate_estimates(
    fund_code: str | None = None,
    *,
    db_path: str | Path | None = None,
    dedupe: str = "latest",
    replay: bool = True,
):
    """載入、統計並回傳一份 :class:`core.EvaluationReport`。"""
    connection = _connect(db_path)
    try:
        where = "WHERE r.fund_code = ?" if fund_code else ""
        params: tuple = (fund_code,) if fund_code else ()
        runs = _rows(connection, RUNS_QUERY.format(where=where), params)
        results = {str(row.get("run_id") or ""): row
                   for row in _rows(connection, RESULTS_QUERY)}
        official = _official_index(connection)
        payloads = _load_inputs(connection)
    finally:
        connection.close()

    every = core.build_samples(runs, results, official, payloads, dedupe="none")
    samples, collapsed = core.deduplicate(every, dedupe)
    kept = tuple(samples)
    summary = _replay_summary(kept, payloads) if replay else dict(
        core.DEFAULT_REPLAY_SUMMARY)
    sources = [sample.official_nav_source for sample in kept
               if sample.official_nav_source]
    return core.build_report(
        kept,
        fund_code=fund_code or "",
        dedupe=dedupe,
        total_runs=len(every),
        duplicates_collapsed=collapsed,
        official_nav_sources=sources,
        replay=summary,
    )


def _json_payload(report) -> dict[str, Any]:
    return {
        "evaluation_version": report.evaluation_version,
        "fund_code": report.fund_code,
        "dedupe": report.dedupe,
        "total_runs": report.total_runs,
        "duplicates_collapsed": report.duplicates_collapsed,
        "official_nav_sources": list(report.official_nav_sources),
        "metrics": report.metrics,
        "groups": report.groups,
        "versions": report.versions,
        "replay": report.replay,
        "samples": core.sample_records(report.samples),
    }


def write_evaluation_artifacts(report, save_dir: str | Path) -> dict[str, Path]:
    """寫出 Markdown／CSV／JSON 三份產物，回傳 ``{種類: 路徑}``。"""
    from fa.reporting.evaluation_report import render

    directory = Path(save_dir)
    directory.mkdir(parents=True, exist_ok=True)
    prefix = report.fund_code or "all"

    markdown_path = directory / f"{prefix}_qdii_evaluation.md"
    markdown_path.write_text(render(report), encoding="utf-8", newline="\r\n")

    csv_path = directory / f"{prefix}_qdii_evaluation_samples.csv"
    records = core.sample_records(report.samples)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(core.SAMPLE_COLUMNS)
        for record in records:
            writer.writerow([record[column] for column in core.SAMPLE_COLUMNS])

    json_path = directory / f"{prefix}_qdii_evaluation.json"
    json_path.write_text(
        json.dumps(_json_payload(report), ensure_ascii=False, indent=2),
        encoding="utf-8")

    return {"markdown": markdown_path, "csv": csv_path, "json": json_path}


__all__ = [
    "evaluate_estimates",
    "load_evaluation_samples",
    "write_evaluation_artifacts",
]
