# -*- coding: utf-8 -*-
"""Monitor-M5 evaluation: official NAV alignment, pre/post comparisons, report.

The evaluation answers one question honestly: *how wrong was the monitor
estimate, on the sessions we can actually verify?*  Everything here is
deliberately conservative (spec §3.6/§3.7):

* errors are only computed when BOTH the estimate and the official NAV move
  exist -- a missing NAV is reported as missing, never silently treated as 0
  and never replaced by the previous day's move;
* missing prior NAV (``missing-base``) and unpublished NAV (``missing-next``)
  are distinct statuses;
* a small sample never becomes a claim: ``predictive_claim_allowed`` is only
  true when ``sample_n >= min_samples`` (default 20, ruling M5-H), and the
  report always prints the actual sample count.

The module reads the product database strictly read-only
(``connect(path, read_only=True, allow_old_schema=True)``) and never writes it.
It also has no network dependency: price lookups come from the stored
``market_prices`` table, and a missing/absent database degrades to "no data".
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from fa.analysis.monitor_snapshot import COVERAGE_BUCKETS, coverage_bucket
from fa.data.database.connection import DEFAULT_DB_PATH, connect

REPORT_VERSION = "M5"

#: Ruling M5-H: below this many verified samples the report must not claim
#: predictive ability.
MIN_SAMPLES_TO_CLAIM = 20

#: Fixed disclaimer text -- it must always contain 「不得宣稱」.
DISCLAIMER = (
    "本報告只描述歷史誤差分佈；在有效樣本數達到門檻前，不得宣稱監控模型具備"
    "預測能力，也不得據此宣稱任何投資建議。"
)

#: Missing-reason vocabulary used by :func:`evaluate_snapshots`.
MISSING_KNOWN_CONTRIBUTION = "known-contribution-missing"
MISSING_NAV_NOT_PUBLISHED = "nav-not-published"
MISSING_NAV_BASE = "nav-missing-base"
MISSING_CLOSE_PRICE = "close-price-unavailable"
MISSING_OPEN_PRICE = "open-price-unavailable"
MISSING_REFERENCE_PRICE = "reference-price-unavailable"

_PRICE_TYPES = ("adjusted_close", "close+adj_close")

_ET_FALLBACK = timezone(timedelta(hours=-5), name="EST")

try:  # pragma: no cover - depends on the platform tz database
    from zoneinfo import ZoneInfo

    _EXCHANGE_TZ: Any = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001 - Windows without tzdata: fixed EST offset
    _EXCHANGE_TZ = _ET_FALLBACK

_DEFAULT_OPEN = (9, 30)
_DEFAULT_CLOSE = (16, 0)
_EARLY_CLOSE = (13, 0)


# --- reference data -------------------------------------------------------
@dataclass(frozen=True)
class NavPoint:
    """One official NAV observation."""

    nav_date: date
    nav: float
    source: str = ""


@dataclass(frozen=True)
class NavMove:
    """Official NAV move between the two dates surrounding a session."""

    status: str
    session_date: date | None = None
    base_date: date | None = None
    next_date: date | None = None
    base_nav: float | None = None
    next_nav: float | None = None
    actual_move: float | None = None


# --- small helpers --------------------------------------------------------
def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if "T" in text:
            text = text.split("T", 1)[0]
        elif " " in text:
            text = text.split(" ", 1)[0]
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _parse_instant(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return None


def _session_date_of(record: Mapping) -> date | None:
    day = _to_date(record.get("session_date"))
    if day is not None:
        return day
    instant = _parse_instant(record.get("snapshot_at"))
    return instant.date() if instant is not None else None


def _market_state_of(record: Mapping) -> str:
    state = str(record.get("market_state") or "").strip()
    if state:
        return state
    session = record.get("session")
    if isinstance(session, Mapping):
        return str(session.get("session_state") or "").strip() or "UNKNOWN"
    return "UNKNOWN"


def _bucket_of(record: Mapping) -> str:
    bucket = str(record.get("coverage_bucket") or "").strip()
    if bucket in COVERAGE_BUCKETS and bucket:
        return bucket
    return coverage_bucket(_number(record.get("coverage_ratio")))


def _covered_rows(record: Mapping) -> list[Mapping]:
    rows = record.get("holdings") or ()
    return [row for row in rows
            if isinstance(row, Mapping)
            and str(row.get("bucket") or "").strip() == "covered"]


def _record_valid(record: Mapping) -> bool:
    value = record.get("is_valid")
    return True if value is None else bool(value)


def _call_lookup(lookup: Callable[..., Any] | None, ticker: str,
                 day: date | None) -> float | None:
    if lookup is None:
        return None
    try:
        value = lookup(ticker, day)
    except Exception:  # noqa: BLE001 - a lookup must never break the report
        return None
    return _number(value)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return "{:.4f}".format(value)
    return str(value)


# --- official NAV ---------------------------------------------------------
_NAV_SQL = ("SELECT nav_date, nav, source FROM official_nav "
            "WHERE fund_code = ? ORDER BY nav_date")


def _nav_points_from_rows(rows: Iterable[Any]) -> list[NavPoint]:
    by_date: dict[date, NavPoint] = {}
    for row in rows:
        day = _to_date(row[0])
        nav = _number(row[1])
        if day is None or nav is None:
            continue
        source = str(row[2] or "") if len(row) > 2 else ""
        by_date[day] = NavPoint(nav_date=day, nav=nav, source=source)
    return [by_date[day] for day in sorted(by_date)]


def _load_navs_from_db(fund_code: str, db_path: Any) -> list[NavPoint]:
    path = Path(db_path) if db_path is not None else Path(DEFAULT_DB_PATH)
    if not path.is_file():
        return []
    try:
        conn = connect(path, read_only=True, allow_old_schema=True)
    except Exception:  # noqa: BLE001 - a missing/old DB means "no data"
        return []
    try:
        rows = conn.execute(_NAV_SQL, (fund_code,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except sqlite3.Error:  # pragma: no cover
            pass
    return _nav_points_from_rows(rows)


_DATE_HEADERS = ("date", "nav_date", "day", "日期", "净值日期", "淨值日期")
_NAV_HEADERS = ("nav", "unit_nav", "nav_value", "value", "净值", "淨值", "单位净值")


def _read_nav_csv(path: Path) -> list[NavPoint]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = [row for row in csv.reader(handle) if row]
    except (OSError, UnicodeDecodeError, csv.Error):
        return []
    if not rows:
        return []
    header = [cell.strip().lower() for cell in rows[0]]
    date_index = next((index for index, name in enumerate(header)
                       if name in _DATE_HEADERS), None)
    nav_index = next((index for index, name in enumerate(header)
                      if name in _NAV_HEADERS), None)
    body = rows[1:]
    if date_index is None or nav_index is None:
        date_index, nav_index, body = 0, 1, rows
    points: list[NavPoint] = []
    for row in body:
        if len(row) <= max(date_index, nav_index):
            continue
        day = _to_date(row[date_index])
        nav = _number(row[nav_index])
        if day is None or nav is None:
            continue
        points.append(NavPoint(nav_date=day, nav=nav, source="csv"))
    points.sort(key=lambda point: point.nav_date)
    return points


def _csv_candidates(fund_code: str, directory: Path) -> list[Path]:
    names = (
        "{}_daily_nav.csv".format(fund_code),
        "{}_nav.csv".format(fund_code),
        "nav_{}.csv".format(fund_code),
    )
    candidates = [directory / name for name in names]
    candidates.extend(sorted(directory.glob("*{}*nav*.csv".format(fund_code))))
    ordered: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.name.lower()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            ordered.append(candidate)
    return ordered


def _load_navs_from_csv(fund_code: str, save_dir: Any) -> list[NavPoint]:
    if save_dir is None:
        return []
    directory = Path(save_dir)
    if not directory.is_dir():
        return []
    for candidate in _csv_candidates(fund_code, directory):
        points = _read_nav_csv(candidate)
        if points:
            return points
    return []


def load_official_navs(fund_code: str, *, db_path: Any = None,
                       save_dir: Any = None) -> list[NavPoint]:
    """Official NAV history for ``fund_code`` (database first, CSV fallback).

    The database is opened read-only with ``allow_old_schema=True``: reading NAV
    must never migrate or modify the product database.  When the database has no
    rows for the fund, a ``<fund>_daily_nav.csv`` in ``save_dir`` is used.
    """
    code = str(fund_code or "").strip()
    if not code:
        return []
    points = _load_navs_from_db(code, db_path)
    if points:
        return points
    return _load_navs_from_csv(code, save_dir)


def official_nav_move(points: Sequence[NavPoint],
                      session_date: Any) -> NavMove:
    """Pair the session with its base (< session) and next (>= session) NAV."""
    day = _to_date(session_date)
    ordered = sorted(points or (), key=lambda point: point.nav_date)
    if day is None:
        return NavMove(status="missing-next")
    base: NavPoint | None = None
    following: NavPoint | None = None
    for point in ordered:
        if point.nav_date < day:
            base = point
        elif following is None:
            following = point
    if base is None:
        return NavMove(status="missing-base", session_date=day,
                       next_date=following.nav_date if following else None,
                       next_nav=following.nav if following else None)
    if following is None:
        return NavMove(status="missing-next", session_date=day,
                       base_date=base.nav_date, base_nav=base.nav)
    if base.nav == 0:
        return NavMove(status="missing-base", session_date=day,
                       base_date=base.nav_date, base_nav=base.nav,
                       next_date=following.nav_date, next_nav=following.nav)
    return NavMove(status="ok", session_date=day, base_date=base.nav_date,
                   next_date=following.nav_date, base_nav=base.nav,
                   next_nav=following.nav,
                   actual_move=following.nav / base.nav - 1.0)


# --- price lookup ---------------------------------------------------------
_PRICE_SQL = (
    "SELECT COALESCE(adj_close, close) FROM market_prices "
    "WHERE ticker = ? AND price_date <= ? "
    "AND price_type IN ('adjusted_close', 'close+adj_close') "
    "ORDER BY price_date DESC, (adj_close IS NULL) ASC LIMIT 1"
)


def make_price_lookup(db_path: Any = None) -> Callable[[str, date | None], float | None]:
    """Return ``lookup(ticker, day) -> close`` using stored market prices.

    ``adj_close`` is preferred (project-wide convention: it is the total-return
    series), falling back to ``close``.  A missing database -- or any read
    failure -- yields a lookup that returns ``None`` instead of raising, so a
    report is always produced.
    """
    path = Path(db_path) if db_path is not None else Path(DEFAULT_DB_PATH)

    def _missing(ticker: str, day: Any = None) -> float | None:
        return None

    if not path.is_file():
        return _missing
    cache: dict[tuple[str, str | None], float | None] = {}

    def lookup(ticker: str, day: Any = None) -> float | None:
        symbol = str(ticker or "").strip()
        if not symbol:
            return None
        target = _to_date(day)
        key = (symbol, target.isoformat() if target else None)
        if key in cache:
            return cache[key]
        value: float | None = None
        try:
            conn = connect(path, read_only=True, allow_old_schema=True)
        except Exception:  # noqa: BLE001 - degrade to "no price"
            cache[key] = None
            return None
        try:
            for candidate in (symbol, symbol.upper()):
                row = conn.execute(_PRICE_SQL, (
                    candidate, target.isoformat() if target else "9999-12-31",
                )).fetchone()
                if row is not None and row[0] is not None:
                    value = float(row[0])
                    break
        except (sqlite3.Error, TypeError, ValueError):
            value = None
        finally:
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover
                pass
        cache[key] = value
        return value

    return lookup


# --- pre/post market comparisons -----------------------------------------
def _move_over_covered(record: Mapping, price_for: Callable[[str], float | None],
                       *, missing_reason: str) -> tuple[float, list[str], list[str]]:
    """Weighted percentage move over ``covered`` holdings and its gaps."""
    total = 0.0
    missing: list[str] = []
    reasons: set[str] = set()
    for row in _covered_rows(record):
        ticker = str(row.get("ticker") or "").strip()
        weight = _number(row.get("weight"))
        reference = _number(row.get("reference_price"))
        price = price_for(ticker) if ticker else None
        if price is None:
            if ticker:
                missing.append(ticker)
            reasons.add(missing_reason)
            continue
        if reference is None or reference == 0:
            if ticker:
                missing.append(ticker)
            reasons.add(MISSING_REFERENCE_PRICE)
            continue
        if weight is None:
            if ticker:
                missing.append(ticker)
            reasons.add(MISSING_REFERENCE_PRICE)
            continue
        total += (price / reference - 1.0) * 100.0 * weight / 100.0
    return total, sorted(set(missing)), sorted(reasons)


def _empty_post_section() -> dict:
    return {
        "status": "no-data",
        "session_date": None,
        "regular_close_move": None,
        "error": None,
        "missing_tickers": [],
        "missing_reasons": [],
        "covered_weight": None,
    }


def _empty_pre_section() -> dict:
    return {
        "status": "no-data",
        "session_date": None,
        "open_vs_prior_close": None,
        "pre_vs_gap": None,
        "missing_tickers": [],
        "missing_reasons": [],
        "covered_weight": None,
    }


def compare_post_market(record: Mapping,
                        price_lookup: Callable[..., Any] | None = None) -> dict:
    """Compare a post-market estimate with the session's regular close."""
    if not isinstance(record, Mapping):
        return _empty_post_section()
    session_date = _session_date_of(record)
    move, missing, reasons = _move_over_covered(
        record, lambda ticker: _call_lookup(price_lookup, ticker, session_date),
        missing_reason=MISSING_CLOSE_PRICE)
    covered = _covered_rows(record)
    known = _number(record.get("known_nav_contribution"))
    if not covered:
        status = "no-covered-holdings"
    elif missing or reasons:
        status = "missing-prices"
    elif known is None:
        status = "known-contribution-missing"
    else:
        status = "ok"
    complete = status == "ok"
    return {
        "status": status,
        "session_date": session_date.isoformat() if session_date else None,
        "regular_close_move": move if complete else None,
        "error": (known - move) if complete else None,
        "missing_tickers": missing,
        "missing_reasons": reasons,
        "covered_weight": sum(_number(row.get("weight")) or 0.0
                              for row in covered) / 100.0 if covered else None,
    }


def compare_pre_market(records: Any,
                       open_lookup: Callable[..., Any] | None = None,
                       *, open_price_lookup: Callable[..., Any] | None = None) -> dict:
    """Compare pre-market estimates with the realised opening move.

    ``open_lookup(ticker, day)`` supplies the opening price; when it is ``None``
    the comparison reports ``open-price-unavailable`` instead of guessing.
    ``open_price_lookup`` is an alias kept for callers that name it explicitly.
    """
    lookup = open_lookup if open_lookup is not None else open_price_lookup
    if isinstance(records, Mapping):
        items: list[Mapping] = [records]
    else:
        items = [item for item in records or () if isinstance(item, Mapping)]
    if not items:
        return _empty_pre_section()

    move_total = 0.0
    known_total = 0.0
    known_seen = 0
    covered_total = 0.0
    missing: list[str] = []
    reasons: set[str] = set()
    for record in items:
        session_date = _session_date_of(record)
        move, row_missing, row_reasons = _move_over_covered(
            record,
            lambda ticker, day=session_date: _call_lookup(lookup, ticker, day),
            missing_reason=MISSING_OPEN_PRICE)
        move_total += move
        missing.extend(row_missing)
        reasons.update(row_reasons)
        for row in _covered_rows(record):
            covered_total += _number(row.get("weight")) or 0.0
        known = _number(record.get("known_nav_contribution"))
        if known is not None:
            known_total += known
            known_seen += 1

    complete = not missing and not reasons and known_seen > 0
    session_dates = sorted({day for day in
                            (_session_date_of(record) for record in items)
                            if day is not None})
    return {
        "status": "ok" if complete else (
            "missing-prices" if (missing or reasons) else "known-contribution-missing"),
        "session_date": session_dates[-1].isoformat() if session_dates else None,
        "open_vs_prior_close": move_total if complete else None,
        "pre_vs_gap": (known_total - move_total) if complete else None,
        "missing_tickers": sorted(set(missing)),
        "missing_reasons": sorted(reasons),
        "covered_weight": covered_total / 100.0 if covered_total else None,
    }


# --- scoring eligibility (23/5) -------------------------------------------
#: Single source of truth for *which session enters the score*.
#:
#: 23/5 (Nasdaq overnight book 21:00-04:00 ET + the 20:00-21:00 pause) adds two
#: session states that are a **signal layer**: an overnight print is not a
#: valuation input, so letting it into ``sample_n`` / ``mean_abs_error`` would
#: silently move every historical score the moment an overnight provider
#: (Alpaca) starts returning quotes.  Those snapshots are still recorded, still
#: bucketed for audit/charts, and explicitly marked ``scoring_eligible=False``.
#:
#: ``CLOSED`` / ``HOLIDAY`` / ``UNKNOWN`` stay scored on purpose: they existed
#: before 23/5 and excluding them now would change historical numbers, which the
#: bit-for-bit rule forbids.
SCORING_SESSION_STATES = frozenset({
    "PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET",
    "CLOSED", "HOLIDAY", "UNKNOWN",
})
#: Known-but-excluded.  Recognised, recorded, never scored.
NON_SCORING_SESSION_STATES = frozenset({"OVERNIGHT", "PAUSE"})
#: Historical name kept as an alias: it no longer drives scoring, it only
#: *expresses* that these states are known and deliberately excluded.
_OVERNIGHT_STATES = NON_SCORING_SESSION_STATES


def scoring_eligibility(record: Mapping) -> dict:
    """Return the readable scoring verdict for one snapshot record."""
    state = _market_state_of(record) if isinstance(record, Mapping) else "UNKNOWN"
    eligible = state in SCORING_SESSION_STATES
    return {
        "scoring_eligible": eligible,
        "session_state": state,
        "reason": None if eligible else "non-scoring-session",
    }


def scoring_eligible(record: Mapping) -> bool:
    """True when the snapshot belongs to a session that may enter the score."""
    return scoring_eligibility(record)["scoring_eligible"]


def _excluded_entry(record: Mapping) -> dict:
    """Audit row for a recorded-but-unscored snapshot (never silently dropped)."""
    verdict = scoring_eligibility(record)
    day = _session_date_of(record)
    return {
        "snapshot_at": record.get("snapshot_at"),
        "session_date": day.isoformat() if day is not None else None,
        "session_state": verdict["session_state"],
        "scoring_eligible": verdict["scoring_eligible"],
        "reason": verdict["reason"],
    }


# --- time buckets ---------------------------------------------------------
TIME_BUCKETS = ("pre-early", "pre-mid", "pre-late", "regular", "post-early",
                "post-late", "overnight", "pause", "idle", "unknown")
_IDLE_STATES = frozenset({"CLOSED", "HOLIDAY", "UNKNOWN"})


def _exchange_window(record: Mapping) -> tuple[datetime | None, datetime | None]:
    session = record.get("session")
    if not isinstance(session, Mapping):
        session = {}
    day = _session_date_of(record)
    open_at = _parse_instant(session.get("session_open_at"))
    close_at = _parse_instant(session.get("session_close_at"))
    if open_at is None and day is not None:
        open_at = datetime(day.year, day.month, day.day, _DEFAULT_OPEN[0],
                           _DEFAULT_OPEN[1], tzinfo=_EXCHANGE_TZ)
    if close_at is None and day is not None:
        wall = _EARLY_CLOSE if session.get("is_early_close") else _DEFAULT_CLOSE
        close_at = datetime(day.year, day.month, day.day, wall[0], wall[1],
                            tzinfo=_EXCHANGE_TZ)
    if open_at is not None and open_at.tzinfo is None:
        open_at = open_at.replace(tzinfo=timezone.utc)
    if close_at is not None and close_at.tzinfo is None:
        close_at = close_at.replace(tzinfo=timezone.utc)
    return open_at, close_at


def time_bucket(record: Mapping) -> str:
    """Classify the snapshot instant inside its exchange session (ruling M5-G)."""
    if not isinstance(record, Mapping):
        return "unknown"
    state = _market_state_of(record)
    if state in _IDLE_STATES:
        return "idle"
    if state in NON_SCORING_SESSION_STATES:
        return "overnight" if state == "OVERNIGHT" else "pause"
    moment = _parse_instant(record.get("snapshot_at"))
    if moment is None:
        return "unknown"
    open_at, close_at = _exchange_window(record)
    if state == "REGULAR_SESSION":
        return "regular"
    if state == "PRE_MARKET":
        if open_at is None:
            return "unknown"
        minutes = (open_at - moment).total_seconds() / 60.0
        if minutes > 240:
            return "pre-early"
        if minutes > 60:
            return "pre-mid"
        return "pre-late"
    if state == "POST_MARKET":
        if close_at is None:
            return "unknown"
        minutes = (moment - close_at).total_seconds() / 60.0
        return "post-late" if minutes >= 60 else "post-early"
    return "idle"


# --- evaluation report ----------------------------------------------------
def _stats(errors: Sequence[float], missing_n: int = 0,
           *, extended: bool = True) -> dict:
    values = [float(error) for error in errors]
    stats: dict[str, Any] = {
        "sample_n": len(values),
        "missing_n": int(missing_n),
        "mean_abs_error": None,
        "mean_error": None,
    }
    if extended:
        stats["median_abs_error"] = None
        stats["max_abs_error"] = None
    if values:
        absolute = sorted(abs(value) for value in values)
        stats["mean_abs_error"] = sum(absolute) / len(absolute)
        stats["mean_error"] = sum(values) / len(values)
        if extended:
            stats["median_abs_error"] = statistics.median(absolute)
            stats["max_abs_error"] = absolute[-1]
    return stats


def _group_stats(errors: dict[Any, list[float]], missing: dict[Any, int],
                 *, extended: bool = True) -> dict:
    keys = set(errors) | set(missing)
    return {key: _stats(errors.get(key, []), missing.get(key, 0),
                        extended=extended)
            for key in sorted(keys, key=str)}


def _latest_record(records: Sequence[Mapping], state: str) -> Mapping | None:
    candidates = [record for record in records
                  if _record_valid(record) and _market_state_of(record) == state]
    if not candidates:
        return None

    def sort_key(record: Mapping):
        instant = _parse_instant(record.get("snapshot_at"))
        return instant or datetime.min.replace(tzinfo=timezone.utc)

    return max(candidates, key=sort_key)


def _count_by_state(records: Iterable[Mapping]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for record in records:
        counts[_market_state_of(record)] += 1
    return dict(sorted(counts.items()))


def _count_by_bucket(records: Iterable[Mapping]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for record in records:
        counts[time_bucket(record)] += 1
    return dict(sorted(counts.items()))


def evaluate_snapshots(records: Iterable[Mapping],
                       nav_points: Sequence[NavPoint], *,
                       min_samples: int = MIN_SAMPLES_TO_CLAIM,
                       price_lookup: Callable[..., Any] | None = None,
                       open_lookup: Callable[..., Any] | None = None) -> dict:
    """Aggregate verified errors and the small-sample claim gate."""
    items = [record for record in records or () if isinstance(record, Mapping)]
    navs = sorted(nav_points or (), key=lambda point: point.nav_date)
    threshold = int(min_samples if min_samples is not None
                    else MIN_SAMPLES_TO_CLAIM)

    # Only scoring sessions feed the aggregates; anything else is recorded in
    # ``excluded_snapshots`` so a recorded snapshot is never silently dropped.
    scored: list[Mapping] = []
    excluded: list[Mapping] = []
    for record in items:
        if scoring_eligible(record):
            scored.append(record)
        else:
            excluded.append(record)

    bucket_errors: dict[str, list[float]] = defaultdict(list)
    bucket_missing: dict[str, int] = defaultdict(int)
    session_errors: dict[str, list[float]] = defaultdict(list)
    session_missing: dict[str, int] = defaultdict(int)
    time_errors: dict[str, list[float]] = defaultdict(list)
    time_missing: dict[str, int] = defaultdict(int)
    missing_by_reason: dict[str, int] = defaultdict(int)
    nav_alignment = {"ok": 0, "missing-base": 0, "missing-next": 0}
    all_errors: list[float] = []
    invalid_n = 0

    for record in scored:
        if not _record_valid(record):
            invalid_n += 1
            continue
        bucket = _bucket_of(record)
        session = _market_state_of(record)
        slot = time_bucket(record)
        known = _number(record.get("known_nav_contribution"))

        def _mark_missing(reason: str) -> None:
            missing_by_reason[reason] += 1
            bucket_missing[bucket] += 1
            session_missing[session] += 1
            time_missing[slot] += 1

        if known is None:
            _mark_missing(MISSING_KNOWN_CONTRIBUTION)
            continue
        move = official_nav_move(navs, _session_date_of(record))
        nav_alignment[move.status] = nav_alignment.get(move.status, 0) + 1
        if move.status != "ok" or move.actual_move is None:
            _mark_missing(MISSING_NAV_NOT_PUBLISHED
                          if move.status == "missing-next"
                          else MISSING_NAV_BASE)
            continue
        error = known - move.actual_move * 100.0
        bucket_errors[bucket].append(error)
        session_errors[session].append(error)
        time_errors[slot].append(error)
        all_errors.append(error)

    sample_n = len(all_errors)
    for bucket in COVERAGE_BUCKETS:
        bucket_errors.setdefault(bucket, [])
        bucket_missing.setdefault(bucket, 0)

    by_coverage_bucket = _group_stats(bucket_errors, bucket_missing)
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "fund_code": str(items[0].get("fund_code") or "") if items else "",
        "snapshot_n": len(items),
        "sample_n": sample_n,
        "missing_n": sum(missing_by_reason.values()),
        "invalid_n": invalid_n,
        "scored_n": len(scored),
        "excluded_n": len(excluded),
        "scoring_session_states": sorted(SCORING_SESSION_STATES),
        "non_scoring_session_states": sorted(NON_SCORING_SESSION_STATES),
        "excluded_snapshots": [_excluded_entry(record) for record in excluded],
        "excluded_by_session": _count_by_state(excluded),
        "excluded_by_time_bucket": _count_by_bucket(excluded),
        "mean_abs_error": (sum(abs(value) for value in all_errors) / sample_n
                           if sample_n else None),
        "mean_error": sum(all_errors) / sample_n if sample_n else None,
        "missing_by_reason": dict(sorted(missing_by_reason.items())),
        "by_coverage_bucket": by_coverage_bucket,
        "by_session": _group_stats(session_errors, session_missing),
        "by_time_bucket": _group_stats(time_errors, time_missing),
        "nav_alignment": dict(nav_alignment),
        "post_market": _empty_post_section(),
        "pre_market": _empty_pre_section(),
        "min_samples": threshold,
        "predictive_claim_allowed": sample_n >= threshold,
        "disclaimer": DISCLAIMER,
        "warnings": [],
    }

    latest_post = _latest_record(items, "POST_MARKET")
    if latest_post is not None:
        report["post_market"] = compare_post_market(latest_post, price_lookup)
    latest_pre = _latest_record(items, "PRE_MARKET")
    if latest_pre is not None:
        report["pre_market"] = compare_pre_market([latest_pre],
                                                 open_lookup=open_lookup)

    warnings = report["warnings"]
    if not items:
        warnings.append("尚無可評估的快照：請先讓監控寫入 monitor_snapshots.db。")
    if not navs:
        warnings.append("找不到官方 NAV：無法驗證任何估計誤差（不得以 0 代替）。")
    if sample_n < threshold:
        warnings.append(
            "有效樣本數 {} 低於門檻 {}：不得宣稱模型具備預測能力。".format(
                sample_n, threshold))
    if excluded:
        warnings.append(
            "{} 筆隔夜／暫停快照僅記錄、不計分（OVERNIGHT/PAUSE 屬信號層，"
            "不是估值輸入）。".format(len(excluded)))
    return report


# --- rendering ------------------------------------------------------------
def render_markdown(report: Mapping) -> str:
    """Human-readable report; always prints sample sizes and the disclaimer."""
    lines: list[str] = []
    lines.append("# Monitor M5 快照評估報告")
    lines.append("")
    lines.append("- 基金：{}".format(_fmt(report.get("fund_code"))))
    lines.append("- 報告版本：{}".format(_fmt(report.get("report_version"))))
    lines.append("- 快照數（snapshot_n）：{}".format(
        _fmt(report.get("snapshot_n"))))
    lines.append("- 有效樣本數：{}".format(_fmt(report.get("sample_n"))))
    lines.append("- 缺失數：{}".format(_fmt(report.get("missing_n"))))
    lines.append("- 無效快照數：{}".format(_fmt(report.get("invalid_n"))))
    lines.append("- 平均絕對誤差（百分點）：{}".format(
        _fmt(report.get("mean_abs_error"))))
    lines.append("- 平均誤差（百分點，正=高估）：{}".format(
        _fmt(report.get("mean_error"))))
    lines.append("")

    lines.append("## 樣本與缺失")
    lines.append("")
    lines.append("| 項目 | 數值 |")
    lines.append("| --- | --- |")
    lines.append("| 樣本數 | {} |".format(_fmt(report.get("sample_n"))))
    lines.append("| 缺失數 | {} |".format(_fmt(report.get("missing_n"))))
    lines.append("| 無效快照數 | {} |".format(_fmt(report.get("invalid_n"))))
    reasons = report.get("missing_by_reason") or {}
    for reason in sorted(reasons):
        lines.append("| 缺失原因：{} | {} |".format(reason, reasons[reason]))
    lines.append("")

    lines.append("## 依覆蓋率分桶")
    lines.append("")
    lines.append("| 桶 | 樣本數 | 缺失數 | 平均絕對誤差 | 平均誤差 | 中位數 | 最大 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    buckets = report.get("by_coverage_bucket") or {}
    for bucket in COVERAGE_BUCKETS:
        stats = buckets.get(bucket) or {}
        lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
            bucket, _fmt(stats.get("sample_n")), _fmt(stats.get("missing_n")),
            _fmt(stats.get("mean_abs_error")), _fmt(stats.get("mean_error")),
            _fmt(stats.get("median_abs_error")), _fmt(stats.get("max_abs_error"))))
    lines.append("")

    for title, key in (("依盤別（session）", "by_session"),
                       ("依時段（time bucket）", "by_time_bucket")):
        lines.append("## {}".format(title))
        lines.append("")
        lines.append("| 分組 | 樣本數 | 缺失數 | 平均絕對誤差 |")
        lines.append("| --- | --- | --- | --- |")
        groups = report.get(key) or {}
        for name in sorted(groups, key=str):
            stats = groups[name] or {}
            lines.append("| {} | {} | {} | {} |".format(
                name, _fmt(stats.get("sample_n")), _fmt(stats.get("missing_n")),
                _fmt(stats.get("mean_abs_error"))))
        lines.append("")

    post = report.get("post_market") or {}
    pre = report.get("pre_market") or {}
    lines.append("## 盤後與盤前對照")
    lines.append("")
    lines.append("- 盤後：status={}，正規收盤移動={}，誤差={}，缺價={}".format(
        _fmt(post.get("status")), _fmt(post.get("regular_close_move")),
        _fmt(post.get("error")), _fmt(post.get("missing_tickers"))))
    lines.append("- 盤前：status={}，開盤相對前收={}，與估計落差={}，缺價={}".format(
        _fmt(pre.get("status")), _fmt(pre.get("open_vs_prior_close")),
        _fmt(pre.get("pre_vs_gap")), _fmt(pre.get("missing_tickers"))))
    alignment = report.get("nav_alignment") or {}
    lines.append("- 官方 NAV 對齊：{}".format(
        "，".join("{}={}".format(name, alignment[name])
                 for name in sorted(alignment))))
    lines.append("")

    lines.append("## 樣本量與宣稱限制")
    lines.append("")
    lines.append("- 樣本門檻（min_samples）：{}".format(
        _fmt(report.get("min_samples"))))
    lines.append("- 目前有效樣本數：{}".format(_fmt(report.get("sample_n"))))
    lines.append("- predictive_claim_allowed：{}".format(
        bool(report.get("predictive_claim_allowed"))))
    lines.append("- {}".format(report.get("disclaimer") or DISCLAIMER))
    warnings = report.get("warnings") or []
    if warnings:
        lines.append("")
        lines.append("### 警告")
        lines.append("")
        for warning in warnings:
            lines.append("- {}".format(warning))
    lines.append("")
    return "\n".join(lines)


# --- CLI ------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m fa.analysis.monitor_evaluation",
        description="評估 Monitor M5 快照與官方 NAV 的公佈誤差（唯讀，不寫產品庫）")
    parser.add_argument("--fund-code", required=True, help="基金代碼，例如 000369")
    parser.add_argument("--store", default=None,
                        help="快照庫路徑（預設 data/cache/monitor_snapshots.db）")
    parser.add_argument("--db", default=None,
                        help="產品庫路徑（唯讀開啟；預設 data/database/fund_analyzer.db）")
    parser.add_argument("--save-dir", default=None,
                        help="官方 NAV CSV 備援目錄（產品庫查無資料時使用）")
    parser.add_argument("--min-samples", type=int, default=MIN_SAMPLES_TO_CLAIM,
                        help="宣稱預測能力所需的最小樣本數（預設 20）")
    parser.add_argument("--json", action="store_true", help="輸出 JSON（單行）")
    parser.add_argument("--markdown", action="store_true", help="輸出 Markdown")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    from fa.data.quote_repository import load_snapshot, query_snapshots

    rows = query_snapshots(args.store, fund_code=args.fund_code, order="asc")
    records = []
    for row in rows:
        record = load_snapshot(row["snapshot_id"], args.store)
        if record:
            records.append(record)
    navs = load_official_navs(args.fund_code, db_path=args.db,
                              save_dir=args.save_dir)
    report = evaluate_snapshots(records, navs, min_samples=args.min_samples,
                                price_lookup=make_price_lookup(args.db))
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True,
                                    default=str) + "\n")
    else:
        sys.stdout.write(render_markdown(report))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())


__all__ = [
    "DISCLAIMER",
    "MIN_SAMPLES_TO_CLAIM",
    "NavMove",
    "NavPoint",
    "NON_SCORING_SESSION_STATES",
    "REPORT_VERSION",
    "SCORING_SESSION_STATES",
    "TIME_BUCKETS",
    "compare_post_market",
    "compare_pre_market",
    "evaluate_snapshots",
    "load_official_navs",
    "main",
    "make_price_lookup",
    "official_nav_move",
    "render_markdown",
    "scoring_eligibility",
    "scoring_eligible",
    "time_bucket",
]
