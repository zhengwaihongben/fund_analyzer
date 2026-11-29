# -*- coding: utf-8 -*-
"""G1 data-management service: coverage, gap detection, planned updates.

This module is the only place the Data Management GUI is allowed to talk to:
it owns the :class:`~fa.data.database.repository.Repository` handle, turns
database rows into pure coverage observations (``fa.data.coverage``), plans
minimal downloads and executes them through the existing price/FX pipelines.

Rules that keep the batch honest (spec §4.2):

* ``repository_path`` is mandatory — an empty value raises instead of silently
  opening the production database;
* coverage and planning are read-only;
* an updater's ``skipped`` rows and exceptions both make the result
  ``ok=False``; a partial download is never reported as "completed";
* the audit row is written after the data, so a logging failure is reported as
  ``log_error`` without pretending the download did not happen.
"""
from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote

from fa import config
from fa.application.backtesting import benchmark_currency, normalise_benchmark
from fa.config import PROJECT_ROOT
from fa.data import coverage as coverage_module
from fa.data.coverage import (
    CoverageReport,
    CoverageRow,
    CoverageWindow,
    GapRow,
    RawSeries,
)
from fa.data.database.repository import Repository
from fa.data.fx_pipeline import FxRequest, FxUpdateOutcome, update_fx
from fa.data.price_pipeline import PriceRequest, PriceUpdateOutcome, update_prices
from fa.utils.calendars import calendar_for

#: Default database used only when the caller supplies one explicitly.
DEFAULT_DATABASE = PROJECT_ROOT / "data" / "database" / "fund_analyzer.db"

#: Update modes accepted by :class:`UpdateRequest`.
UPDATE_MODES = ("missing", "incremental", "backfill")

#: Empty-plan wording shared by the service and the GUI.
EMPTY_PLAN_TEXT = "資料已完整，無需更新"


def _require_repository_path(repository_path: Any) -> Path:
    """Reject missing/blank paths instead of falling back to production."""
    if repository_path is None or not str(repository_path).strip():
        raise ValueError("repository_path 必須明確指定，不可落回 production DB")
    return Path(str(repository_path))


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _read_only_connection(path: Path) -> sqlite3.Connection:
    """Open ``path`` with ``mode=ro`` so coverage/planning never migrate or write."""
    uri = f"file:{quote(path.as_posix())}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise ValueError(f"無法以唯讀模式開啟資料庫 {path}: {exc}") from exc
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection



@dataclass(frozen=True)
class UpdateRequest:
    """What the user asked to update."""

    tickers: tuple[str, ...] = ()
    currencies: tuple[str, ...] = ()
    benchmarks: tuple[str, ...] = ()
    start: date | None = None
    end: date | None = None
    mode: str = "missing"
    dry_run: bool = False

    def __post_init__(self) -> None:
        if self.mode not in UPDATE_MODES:
            raise ValueError(f"UpdateRequest: 未知 mode {self.mode!r}")
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError(f"UpdateRequest: end {self.end} 早於 start {self.start}")


@dataclass(frozen=True)
class UpdateSegment:
    """One contiguous download request for a group of keys."""

    scope: str
    keys: tuple[str, ...]
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.scope not in ("price", "fx"):
            raise ValueError(f"UpdateSegment: 未知 scope {self.scope!r}")
        if not self.keys:
            raise ValueError("UpdateSegment: keys 不可為空")
        if self.end < self.start:
            raise ValueError(f"UpdateSegment: end {self.end} 早於 start {self.start}")


@dataclass(frozen=True)
class UpdatePlan:
    """A read-only plan: what would be downloaded, and what is skipped."""

    request: UpdateRequest
    segments: tuple[UpdateSegment, ...] = ()
    skipped: tuple[str, ...] = ()
    messages: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.segments

    def describe(self) -> tuple[str, ...]:
        lines: list[str] = []
        for segment in self.segments:
            kind = "價格" if segment.scope == "price" else "匯率"
            lines.append(
                f"{kind}：{'、'.join(segment.keys)} "
                f"{segment.start} … {segment.end}"
            )
        lines.extend(self.skipped)
        lines.extend(self.messages)
        if not lines:
            lines.append(EMPTY_PLAN_TEXT)
        return tuple(lines)


@dataclass(frozen=True)
class UpdateResult:
    """What one :func:`run_update` actually did."""

    plan: UpdatePlan
    update_id: str | None
    prices: PriceUpdateOutcome | None
    fx: FxUpdateOutcome | None
    ok: bool
    inserted: int = 0
    updated: int = 0
    revisions: int = 0
    errors: tuple[str, ...] = ()
    messages: tuple[str, ...] = ()
    log_error: str | None = None

    @property
    def status(self) -> str:
        if self.plan.request.dry_run:
            return "dry_run"
        if self.ok:
            return "completed"
        if self.inserted or self.updated or self.revisions:
            return "partial"
        return "failed"

    def summary_text(self) -> str:
        if self.plan.is_empty and not self.plan.request.dry_run:
            return EMPTY_PLAN_TEXT
        if self.plan.request.dry_run:
            return "（試跑）未下載任何資料"
        if self.ok:
            scopes = {segment.scope for segment in self.plan.segments}
            label = "價格與匯率" if len(scopes) > 1 else ("匯率" if scopes == {"fx"} else "價格")
            return (
                f"資料補齊完成：{label}新增 {self.inserted} 筆、更新 {self.updated} 筆、"
                f"revision {self.revisions} 筆。"
            )
        reason = self.errors[0] if self.errors else "未知原因"
        if self.inserted or self.updated:
            return (
                f"資料補齊部分失敗：{reason}；已寫入 {self.inserted} 筆、"
                f"更新 {self.updated} 筆。"
            )
        return f"資料補齊失敗：{reason}；未變更既有資料。"


def _raw_series(items: Iterable[dict[str, Any]]) -> tuple[RawSeries, ...]:
    return tuple(
        RawSeries(
            key=str(item.get("key") or ""),
            market=str(item.get("market") or ""),
            currency=str(item.get("currency") or ""),
            rows=tuple(item.get("dates") or ()),
            pit_visible=tuple(item.get("pit_dates") or ()),
            unknown_rows=int(item.get("unknown_rows") or 0),
            duplicate_rows=int(item.get("duplicate_rows") or 0),
            last_available_at=item.get("last_available_at"),
        )
        for item in items
    )


def _benchmark_series(
    repository: Repository,
    codes: Iterable[str],
    stored_items: Iterable[dict[str, Any]],
) -> tuple[RawSeries, ...]:
    """One raw series per requested benchmark, even when it has no rows.

    Stored rows are merged into a single series; a missing ticker still
    yields a row (``rows=0``, ``status='missing'``) so the gap is visible.
    """
    stored = list(stored_items)
    series: list[RawSeries] = []
    for code in codes:
        matches = [
            item
            for item in stored
            if str(item.get("key") or "").strip().upper() == code.upper()
        ]
        if matches:
            dates = tuple(
                sorted({day for item in matches for day in item.get("dates") or ()})
            )
            pit_dates = tuple(
                sorted({day for item in matches for day in item.get("pit_dates") or ()})
            )
            markets = [str(item.get("market") or "") for item in matches if item.get("market")]
            currencies = [
                str(item.get("currency") or "") for item in matches if item.get("currency")
            ]
            available = [
                item.get("last_available_at")
                for item in matches
                if item.get("last_available_at")
            ]
            series.append(
                RawSeries(
                    key=code,
                    market=markets[0] if markets else coverage_module.BENCHMARK_MARKET,
                    currency=currencies[0] if currencies else (benchmark_currency(code) or ""),
                    rows=dates,
                    pit_visible=pit_dates,
                    unknown_rows=sum(int(item.get("unknown_rows") or 0) for item in matches),
                    duplicate_rows=sum(
                        int(item.get("duplicate_rows") or 0) for item in matches
                    ),
                    last_available_at=max(available) if available else None,
                )
            )
            continue
        metadata = repository.price_metadata(code)
        market = str(metadata[0] or "") if metadata else ""
        currency = str(metadata[1] or "") if metadata else ""
        series.append(
            RawSeries(
                key=code,
                market=market or coverage_module.BENCHMARK_MARKET,
                currency=currency or (benchmark_currency(code) or ""),
            )
        )
    return tuple(series)


def coverage_report(
    *,
    repository_path: Path | str,
    start: date | None = None,
    end: date | None = None,
    as_of: date | None = None,
    tickers: Iterable[str] | None = None,
    currencies: Iterable[str] | None = None,
    benchmarks: Iterable[str] | None = None,
) -> CoverageReport:
    """Build a read-only coverage report for stored price/benchmark/FX data."""
    path = _require_repository_path(repository_path)
    as_of_day = as_of or _today()
    end_day = end or as_of_day
    if start is None:
        start = end_day - timedelta(days=365 * int(config.DATA_COVERAGE_WINDOW_YEARS))
    window = CoverageWindow(start=start, end=end_day, as_of=as_of_day)
    wanted_tickers = {item.strip().upper() for item in (tickers or ()) if item.strip()}
    wanted_currencies = {item.strip().upper() for item in (currencies or ()) if item.strip()}
    wanted_benchmarks: list[str] = []
    seen_benchmarks: set[str] = set()
    for item in benchmarks or ():
        text = str(item or "").strip()
        if not text:
            continue
        code = normalise_benchmark(text) or text
        if code.upper() in seen_benchmarks:
            continue
        seen_benchmarks.add(code.upper())
        wanted_benchmarks.append(code)

    connection = _read_only_connection(path)
    repository = Repository(conn=connection)
    try:
        all_price_items = repository.coverage_price_rows(start=window.start, end=window.end)
        fx_items = repository.coverage_fx_rows(start=window.start, end=window.end)
        benchmark_series = _benchmark_series(repository, wanted_benchmarks, all_price_items)
    finally:
        connection.close()

    price_items = all_price_items
    if wanted_tickers:
        price_items = [item for item in price_items if item["key"].upper() in wanted_tickers]
    if wanted_currencies:
        fx_items = [item for item in fx_items if item["key"].upper() in wanted_currencies]

    price_rows = coverage_module.build_coverage_rows(
        _raw_series(price_items), scope="price", window=window, calendar_for=calendar_for
    )
    fx_rows = coverage_module.build_coverage_rows(
        _raw_series(fx_items), scope="fx", window=window, calendar_for=calendar_for
    )
    benchmark_rows = coverage_module.build_coverage_rows(
        benchmark_series, scope="benchmark", window=window, calendar_for=calendar_for
    )
    summary: dict[str, int] = {status: 0 for status in coverage_module.STATUSES}
    for row in price_rows + fx_rows + benchmark_rows:
        summary[row.status] = summary.get(row.status, 0) + 1
    return CoverageReport(
        window=window,
        generated_at=datetime.now(timezone.utc),
        price=price_rows,
        fx=fx_rows,
        benchmark=benchmark_rows,
        summary=summary,
    )


def detect_gaps(
    report: CoverageReport, *, threshold: float = coverage_module.THRESHOLD_WARNING
) -> tuple[GapRow, ...]:
    """Describe every hole in ``report`` (pure; no database access)."""
    return coverage_module.detect_gaps(
        report.all_rows(),
        window=report.window,
        calendar_for=calendar_for,
        threshold=threshold,
        freshness_days=int(config.DATA_FRESHNESS_DAYS),
    )


def _stored_dates(
    repository: Repository, *, scope: str, key: str, start: date, end: date
) -> tuple[date, ...]:
    if scope == "price":
        items = repository.coverage_price_rows(start=start, end=end)
        for item in items:
            if item["key"].upper() == key.upper():
                return tuple(sorted(item["dates"]))
        return ()
    items = repository.coverage_fx_rows(start=start, end=end)
    for item in items:
        if item["key"].upper() == key.upper():
            return tuple(sorted(item["dates"]))
    return ()


def _expected_dates(scope: str, key: str, market: str, start: date, end: date) -> tuple[date, ...]:
    if scope == "fx":
        return coverage_module.benchmark_sessions(start, end, calendar_for)
    return coverage_module.sessions_between(calendar_for(market, key), start, end)


def _segments_for_key(
    scope: str,
    key: str,
    market: str,
    stored: tuple[date, ...],
    *,
    request: UpdateRequest,
    first: date,
    last: date,
) -> list[tuple[date, date]]:
    """Missing ranges for one key under the requested mode."""
    stored_set = set(stored)
    if request.mode == "incremental":
        if not stored:
            return [(first, last)]
        tail_start = max(stored) + timedelta(days=1)
        if tail_start > last:
            return []
        return [(tail_start, last)]
    if request.mode == "missing" and stored:
        windows: list[tuple[date, date]] = []
        if min(stored) > first:
            windows.append((first, min(stored) - timedelta(days=1)))
        if max(stored) < last:
            windows.append((max(stored) + timedelta(days=1), last))
        expected = _expected_dates(scope, key, market, first, last)
        holes = [day for day in expected if day not in stored_set]
        if holes:
            windows.append((holes[0], holes[-1]))
        return _merge(windows)
    # "backfill" (and "missing" with no stored data): everything not stored.
    expected = _expected_dates(scope, key, market, first, last)
    holes = [day for day in expected if day not in stored_set]
    if not holes:
        return []
    return [(holes[0], holes[-1])]


def _merge(windows: list[tuple[date, date]]) -> list[tuple[date, date]]:
    if not windows:
        return []
    windows = sorted(windows)
    merged = [windows[0]]
    for start, end in windows[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + timedelta(days=1):
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def plan_update(request: UpdateRequest, *, repository_path: Path | str) -> UpdatePlan:
    """Work out which downloads ``request`` needs (read-only)."""
    path = _require_repository_path(repository_path)
    start = request.start
    end = request.end or _today()
    if start is None:
        start = end - timedelta(days=365 * int(config.DATA_COVERAGE_WINDOW_YEARS))
    if end < start:
        raise ValueError(f"plan_update: end {end} 早於 start {start}")

    tickers = [item.strip().upper() for item in request.tickers if item and item.strip()]
    currencies = [item.strip().upper() for item in request.currencies if item and item.strip()]
    benchmarks = list(
        dict.fromkeys(
            normalise_benchmark(item.strip()) or item.strip()
            for item in request.benchmarks
            if item and item.strip()
        )
    )
    if tuple(benchmarks) != tuple(request.benchmarks):
        request = replace(request, benchmarks=tuple(benchmarks))

    segments: list[UpdateSegment] = []
    skipped: list[str] = []
    messages: list[str] = []

    connection = _read_only_connection(path)
    repository = Repository(conn=connection)
    try:
        price_targets: list[tuple[str, str]] = []
        benchmark_set = set(benchmarks)
        for ticker in dict.fromkeys(tickers + benchmarks):
            metadata = repository.price_metadata(ticker)
            market = metadata[0] if metadata else ""
            if not market and ticker in benchmark_set:
                market = coverage_module.BENCHMARK_MARKET
            price_targets.append((ticker, market))
        for ticker, market in price_targets:
            stored = _stored_dates(repository, scope="price", key=ticker, start=start, end=end)
            for window_start, window_end in _segments_for_key(
                "price", ticker, market, stored, request=request, first=start, last=end
            ):
                segments.append(
                    UpdateSegment(scope="price", keys=(ticker,), start=window_start, end=window_end)
                )
        for currency in dict.fromkeys(currencies):
            if currency == "CNY":
                skipped.append("CNY：基準貨幣，不需要下載匯率")
                continue
            stored = _stored_dates(repository, scope="fx", key=currency, start=start, end=end)
            for window_start, window_end in _segments_for_key(
                "fx", currency, "", stored, request=request, first=start, last=end
            ):
                segments.append(
                    UpdateSegment(scope="fx", keys=(currency,), start=window_start, end=window_end)
                )
    finally:
        connection.close()

    merged = _coalesce(segments)
    if not merged:
        messages.append(EMPTY_PLAN_TEXT)
    return UpdatePlan(
        request=request,
        segments=tuple(merged),
        skipped=tuple(skipped),
        messages=tuple(messages),
    )


def _coalesce(segments: list[UpdateSegment]) -> list[UpdateSegment]:
    """Merge segments sharing the same scope and window (one request each)."""
    buckets: dict[tuple[str, date, date], list[str]] = {}
    order: list[tuple[str, date, date]] = []
    for segment in segments:
        key = (segment.scope, segment.start, segment.end)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        for name in segment.keys:
            if name not in buckets[key]:
                buckets[key].append(name)
    return [
        UpdateSegment(scope=scope, keys=tuple(buckets[(scope, start, end)]), start=start, end=end)
        for scope, start, end in order
    ]


def _outcome_counts(outcome: Any) -> tuple[int, int, int]:
    return (
        int(getattr(outcome, "inserted", 0) or 0),
        int(getattr(outcome, "updated", 0) or 0),
        int(getattr(outcome, "revisions", 0) or 0),
    )


def _collect_problems(outcome: Any, label: str, errors: list[str]) -> None:
    skipped = getattr(outcome, "skipped", None) or {}
    for key, reason in skipped.items():
        errors.append(f"{key}：下載失敗（{reason}）")
    if not getattr(outcome, "series", None) and not skipped:
        errors.append(f"{label}：沒有取得任何序列")


def run_update(
    plan: UpdatePlan,
    *,
    repository_path: Path | str,
    price_updater: Callable[..., PriceUpdateOutcome] | None = None,
    fx_updater: Callable[..., FxUpdateOutcome] | None = None,
    now: datetime | None = None,
) -> UpdateResult:
    """Execute ``plan`` through the real pipelines and log the outcome."""
    path = _require_repository_path(repository_path)
    stamp = now or datetime.now(timezone.utc)
    if plan.request.dry_run:
        return UpdateResult(
            plan=plan,
            update_id=None,
            prices=None,
            fx=None,
            ok=True,
            messages=("（試跑）未下載任何資料",),
        )
    if plan.is_empty:
        return UpdateResult(
            plan=plan,
            update_id=None,
            prices=None,
            fx=None,
            ok=True,
            messages=(EMPTY_PLAN_TEXT,),
        )

    errors: list[str] = []
    messages: list[str] = []
    prices: PriceUpdateOutcome | None = None
    fx: FxUpdateOutcome | None = None
    repository = Repository(path, allow_production=True)
    try:
        for segment in plan.segments:
            if segment.scope == "price":
                try:
                    prices = (price_updater or update_prices)(
                        PriceRequest(
                            tickers=list(segment.keys),
                            start=segment.start,
                            end=segment.end,
                        ),
                        repository,
                        now=stamp,
                    )
                except Exception as exc:  # network/vendor/invalid — never abort the rest
                    errors.append(f"{'、'.join(segment.keys)}：下載失敗（{exc}）")
                    continue
                _collect_problems(prices, "價格", errors)
                inserted, updated, revisions = _outcome_counts(prices)
                messages.append(
                    f"價格：新增 {inserted}、更新 {updated}、revision {revisions}"
                )
            else:
                try:
                    fx = (fx_updater or update_fx)(
                        FxRequest(
                            currencies=list(segment.keys),
                            start=segment.start,
                            end=segment.end,
                        ),
                        repository,
                        now=stamp,
                    )
                except Exception as exc:
                    errors.append(f"{'、'.join(segment.keys)}：下載失敗（{exc}）")
                    continue
                _collect_problems(fx, "匯率", errors)
                inserted, updated, revisions = _outcome_counts(fx)
                messages.append(
                    f"匯率：新增 {inserted}、更新 {updated}、revision {revisions}"
                )
    finally:
        repository.close()

    inserted = sum(_outcome_counts(item)[0] for item in (prices, fx) if item is not None)
    updated = sum(_outcome_counts(item)[1] for item in (prices, fx) if item is not None)
    revisions = sum(_outcome_counts(item)[2] for item in (prices, fx) if item is not None)
    ok = not errors

    update_id = uuid.uuid4().hex
    record = {
        "update_id": update_id,
        "kind": "mixed" if plan.segments and {s.scope for s in plan.segments} == {"price", "fx"}
        else ("price" if all(s.scope == "price" for s in plan.segments) else "fx"),
        "mode": plan.request.mode,
        "status": "completed" if ok else ("partial" if (inserted or updated) else "failed"),
        "requested_at": stamp,
        "finished_at": datetime.now(timezone.utc),
        "tickers": [key for s in plan.segments if s.scope == "price" for key in s.keys],
        "currencies": [key for s in plan.segments if s.scope == "fx" for key in s.keys],
        "benchmarks": list(plan.request.benchmarks),
        "window_start": min(s.start for s in plan.segments),
        "window_end": max(s.end for s in plan.segments),
        "inserted": inserted,
        "updated": updated,
        "revisions": revisions,
        "skipped": {
            key: reason
            for outcome in (prices, fx)
            if outcome is not None
            for key, reason in (getattr(outcome, "skipped", None) or {}).items()
        },
        "errors": errors,
        "messages": messages,
    }
    log_error: str | None = None
    try:
        repository = Repository(path, allow_production=True)
        try:
            repository.save_data_update_run(record)
        finally:
            repository.close()
    except Exception as exc:  # logging must not undo a completed download
        log_error = f"更新紀錄寫入失敗：{exc}"

    return UpdateResult(
        plan=plan,
        update_id=update_id,
        prices=prices,
        fx=fx,
        ok=ok,
        inserted=inserted,
        updated=updated,
        revisions=revisions,
        errors=tuple(errors),
        messages=tuple(messages),
        log_error=log_error,
    )


def list_update_runs(
    *, repository_path: Path | str, limit: int = 50
) -> tuple[dict[str, Any], ...]:
    """Recent update records, newest first."""
    path = _require_repository_path(repository_path)
    repository = Repository(path, allow_production=True)
    try:
        return tuple(repository.list_data_update_runs(limit=limit))
    finally:
        repository.close()


__all__ = [
    "DEFAULT_DATABASE",
    "EMPTY_PLAN_TEXT",
    "UPDATE_MODES",
    "UpdatePlan",
    "UpdateRequest",
    "UpdateResult",
    "UpdateSegment",
    "coverage_report",
    "detect_gaps",
    "list_update_runs",
    "plan_update",
    "run_update",
]
