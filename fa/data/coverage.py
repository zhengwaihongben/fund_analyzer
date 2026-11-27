# -*- coding: utf-8 -*-
"""Pure coverage arithmetic for the G1 data-management batch.

Nothing here touches SQLite or the network: the service layer turns database
rows into :class:`RawSeries` objects and this module answers two questions —
"how much of the requested window is covered?" and "where exactly are the
holes?" — so both can be unit-tested with hand-built date lists.

Two rules matter for correctness:

* the denominator is always **that instrument's own** trading calendar
  (``calendar_for(market, key)``), never a union of markets;
* a row that exists but has no ``available_at`` is *stored* data, not
  *point-in-time visible* data, so ``unknown_rows`` is counted separately and
  never inflates ``pit_visible_rows``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Sequence

from fa.utils.calendars.base import HolidayCalendar, WEEKEND

#: Status bucket thresholds, matching ``fa.backtesting.models`` quality bands.
THRESHOLD_WARNING = 0.95
THRESHOLD_POOR = 0.80

#: Status values a :class:`CoverageRow` may carry.
STATUSES = ("good", "warning", "poor", "invalid", "missing")

#: Gap kinds a :class:`GapRow` may carry.
GAP_KINDS = (
    "no_rows",
    "missing_start",
    "missing_end",
    "missing_sessions",
    "unknown_availability",
    "stale",
    "duplicate",
)

#: Provider failure categories (:func:`issue_kind`).
ISSUE_KINDS = ("no_data", "network", "invalid", "pit_not_visible", "db_missing", "unknown")

#: Substring table for :func:`issue_kind`, checked in order.
_ISSUE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("no_data", ("no data", "empty", "沒有資料", "沒有取得", "no rows returned")),
    ("network", ("timeout", "timed out", "network", "connection", "ssl", "boom")),
    ("pit_not_visible", ("available_at", "pit", "尚未公布", "not visible")),
    ("db_missing", ("database", "no rows", "not stored", "資料庫沒有")),
    ("invalid", ("invalid", "nan", "格式", "負值")),
)


@dataclass(frozen=True)
class CoverageWindow:
    """The period a coverage report describes."""

    start: date
    end: date
    as_of: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"CoverageWindow: end {self.end} 早於 start {self.start}")
        if self.as_of < self.end:
            raise ValueError(f"CoverageWindow: as_of {self.as_of} 早於 end {self.end}")

    @property
    def days(self) -> int:
        return (self.end - self.start).days


@dataclass(frozen=True)
class RawSeries:
    """One price ticker or FX currency as stored in the database.

    ``rows`` are the stored dates inside the window; ``pit_visible`` the subset
    with a usable ``available_at``.  The service layer fills both from SQL.
    """

    key: str
    market: str = ""
    currency: str = ""
    rows: tuple[date, ...] = ()
    pit_visible: tuple[date, ...] = ()
    unknown_rows: int = 0
    duplicate_rows: int = 0
    last_available_at: datetime | None = None


@dataclass(frozen=True)
class CoverageRow:
    """Coverage of one series over one window."""

    scope: str
    key: str
    market: str
    currency: str
    rows: int
    first_date: date | None
    last_date: date | None
    expected_sessions: int
    covered_sessions: int
    coverage: float | None
    pit_visible_rows: int
    unknown_rows: int
    last_available_at: datetime | None
    status: str
    # Additive extras (documented in ``02_g1_data_management.md``): they let
    # ``detect_gaps`` work from the row alone instead of re-querying the DB.
    missing_dates: tuple[date, ...] = ()
    duplicate_rows: int = 0
    stale_sessions: int = 0

    def __post_init__(self) -> None:
        if self.scope not in ("price", "fx"):
            raise ValueError(f"CoverageRow: 未知 scope {self.scope!r}")
        if self.status not in STATUSES:
            raise ValueError(f"CoverageRow: 未知 status {self.status!r}")
        if self.rows < 0 or self.expected_sessions < 0 or self.covered_sessions < 0:
            raise ValueError("CoverageRow: 列數不可為負")
        if self.covered_sessions > self.expected_sessions:
            raise ValueError("CoverageRow: covered_sessions 不可大於 expected_sessions")
        if self.coverage is not None and not 0.0 <= self.coverage <= 1.0:
            raise ValueError(f"CoverageRow: coverage 必須在 0..1，收到 {self.coverage}")


@dataclass(frozen=True)
class CoverageReport:
    """A read-only snapshot of every requested series."""

    window: CoverageWindow
    generated_at: datetime
    price: tuple[CoverageRow, ...]
    fx: tuple[CoverageRow, ...]
    summary: dict[str, int] = field(default_factory=dict)

    def all_rows(self) -> tuple[CoverageRow, ...]:
        return self.price + self.fx


@dataclass(frozen=True)
class GapRow:
    """One hole in one series."""

    scope: str
    key: str
    kind: str
    start: date | None
    end: date | None
    missing_sessions: int
    sample_dates: tuple[date, ...]
    severity: str
    message: str

    def __post_init__(self) -> None:
        if self.kind not in GAP_KINDS:
            raise ValueError(f"GapRow: 未知 kind {self.kind!r}")
        if self.severity not in ("info", "warning", "error"):
            raise ValueError(f"GapRow: 未知 severity {self.severity!r}")
        if self.missing_sessions < 0:
            raise ValueError("GapRow: missing_sessions 不可為負")


def sessions_between(
    calendar: HolidayCalendar, start: date, end: date
) -> tuple[date, ...]:
    """Trading sessions of ``calendar`` in ``[start, end]`` (inclusive)."""
    if end < start:
        return ()
    days: list[date] = []
    cursor = start
    while cursor <= end:
        if calendar.is_trading_day(cursor):
            days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def weekday_sessions(start: date, end: date) -> tuple[date, ...]:
    """Monday–Friday dates in ``[start, end]``.

    FX has no holiday table in this project (see ``fx_pipeline``), so its
    denominator is the weekday calendar, not a market calendar.
    """
    if end < start:
        return ()
    days: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() not in WEEKEND:
            days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def classify_status(
    coverage: float | None,
    *,
    threshold_warning: float = THRESHOLD_WARNING,
    threshold_poor: float = THRESHOLD_POOR,
) -> str:
    """Map a 0..1 coverage onto ``good``/``warning``/``poor``/``invalid``.

    ``None`` (no expected sessions at all) is reported as ``missing`` so a
    caller cannot mistake "no denominator" for "fully covered".
    """
    if coverage is None:
        return "missing"
    if coverage >= threshold_warning:
        return "good"
    if coverage >= threshold_poor:
        return "warning"
    if coverage > 0.0:
        return "poor"
    return "invalid"


def _calendar_for(scope: str, series: RawSeries, calendar_for: Callable[..., HolidayCalendar]):
    if scope == "fx":
        return None  # weekday calendar, built by the caller of sessions_between
    return calendar_for(series.market or None, series.key)


def _expected_days(
    scope: str,
    series: RawSeries,
    window: CoverageWindow,
    calendar_for: Callable[..., HolidayCalendar],
) -> tuple[date, ...]:
    if scope == "fx":
        return weekday_sessions(window.start, window.end)
    calendar = _calendar_for(scope, series, calendar_for)
    return sessions_between(calendar, window.start, window.end)


def build_coverage_rows(
    series: Sequence[RawSeries],
    *,
    scope: str,
    window: CoverageWindow,
    calendar_for: Callable[..., HolidayCalendar],
) -> tuple[CoverageRow, ...]:
    """Turn stored series into :class:`CoverageRow` objects."""
    if scope not in ("price", "fx"):
        raise ValueError(f"build_coverage_rows: 未知 scope {scope!r}")
    rows: list[CoverageRow] = []
    for item in series:
        expected = _expected_days(scope, item, window, calendar_for)
        present = set(item.rows)
        missing = tuple(day for day in expected if day not in present)
        covered = len(expected) - len(missing)
        coverage = (covered / len(expected)) if expected else None
        in_window_pit = len([day for day in item.pit_visible if day in present])
        if item.rows:
            status = classify_status(coverage)
        else:
            status = "missing"
        rows.append(
            CoverageRow(
                scope=scope,
                key=item.key,
                market=item.market,
                currency=item.currency,
                rows=len(item.rows),
                first_date=min(item.rows) if item.rows else None,
                last_date=max(item.rows) if item.rows else None,
                expected_sessions=len(expected),
                covered_sessions=covered,
                coverage=coverage,
                pit_visible_rows=in_window_pit,
                unknown_rows=item.unknown_rows,
                last_available_at=item.last_available_at,
                status=status,
                missing_dates=missing,
                duplicate_rows=item.duplicate_rows,
            )
        )
    return tuple(rows)


def _last_completed_session(
    calendar: HolidayCalendar | None, day: date
) -> date:
    """Last session that should already be closed relative to ``day``."""
    if calendar is None:
        cursor = day - timedelta(days=1)
        while cursor.weekday() in WEEKEND:
            cursor -= timedelta(days=1)
        return cursor
    if calendar.is_trading_day(day):
        return day
    return calendar.previous_trading_day(day)


def detect_gaps(
    rows: Sequence[CoverageRow],
    *,
    window: CoverageWindow,
    calendar_for: Callable[..., HolidayCalendar],
    threshold: float = THRESHOLD_WARNING,
    freshness_days: int = 3,
) -> tuple[GapRow, ...]:
    """Describe every hole in ``rows``, ordered by severity.

    Additive ``CoverageRow.missing_dates`` is what makes mid-window holes
    detectable without a second database query.
    """
    gaps: list[GapRow] = []
    for row in rows:
        if row.scope == "price":
            calendar: HolidayCalendar | None = calendar_for(row.market or None, row.key)
        else:
            calendar = None
        expected = (
            weekday_sessions(window.start, window.end)
            if calendar is None
            else sessions_between(calendar, window.start, window.end)
        )
        expected_set = set(expected)

        if row.rows == 0:
            gaps.append(
                GapRow(
                    scope=row.scope,
                    key=row.key,
                    kind="no_rows",
                    start=window.start,
                    end=window.end,
                    missing_sessions=len(expected),
                    sample_dates=expected[:5],
                    severity="error",
                    message=f"{row.key}：資料庫沒有任何{_noun(row.scope)}紀錄",
                )
            )
            continue

        first = row.first_date
        last = row.last_date
        if first is not None and first > window.start:
            hole = tuple(day for day in expected if day < first)
            gaps.append(
                GapRow(
                    scope=row.scope,
                    key=row.key,
                    kind="missing_start",
                    start=window.start,
                    end=first - timedelta(days=1),
                    missing_sessions=len(hole),
                    sample_dates=hole[:5],
                    severity="error" if len(hole) > freshness_days else "warning",
                    message=(
                        f"{row.key}：{window.start} 起缺少{_noun(row.scope)}，"
                        f"最早一筆是 {first}（缺 {len(hole)} 個交易日）"
                    ),
                )
            )

        last_needed = _last_completed_session(calendar, window.as_of)
        stale = 0
        if last is not None and last < last_needed:
            missing_end = tuple(day for day in expected if last < day <= last_needed)
            stale = (
                len([day for day in expected if last < day])
                if calendar is None
                else len(
                    [
                        day
                        for day in (
                            weekday_sessions(last + timedelta(days=1), window.as_of)
                            if calendar is None
                            else sessions_between(calendar, last + timedelta(days=1), window.as_of)
                        )
                    ]
                )
            )
            if stale > freshness_days:
                gaps.append(
                    GapRow(
                        scope=row.scope,
                        key=row.key,
                        kind="stale",
                        start=last + timedelta(days=1),
                        end=last_needed,
                        missing_sessions=stale,
                        sample_dates=missing_end[:5],
                        severity="warning",
                        message=(
                            f"{row.key}：最後一筆 {last}，落後 {stale} 個交易日"
                            f"（門檻 {freshness_days}）"
                        ),
                    )
                )
        mid = tuple(
            day
            for day in row.missing_dates
            if day in expected_set
            and (first is None or day > first)
            and (last is None or day < last)
        )
        if mid:
            gaps.append(
                GapRow(
                    scope=row.scope,
                    key=row.key,
                    kind="missing_sessions",
                    start=mid[0],
                    end=mid[-1],
                    missing_sessions=len(mid),
                    sample_dates=mid[:5],
                    severity="error",
                    message=f"{row.key}：中間缺少 {len(mid)} 個交易日的{_noun(row.scope)}",
                )
            )

        if row.unknown_rows:
            gaps.append(
                GapRow(
                    scope=row.scope,
                    key=row.key,
                    kind="unknown_availability",
                    start=row.first_date,
                    end=row.last_date,
                    missing_sessions=0,
                    sample_dates=(),
                    severity="info",
                    message=(
                        f"{row.key}：{row.unknown_rows} 列沒有 available_at，"
                        "不計入 PIT 可見"
                    ),
                )
            )
        if row.duplicate_rows:
            gaps.append(
                GapRow(
                    scope=row.scope,
                    key=row.key,
                    kind="duplicate",
                    start=row.first_date,
                    end=row.last_date,
                    missing_sessions=row.duplicate_rows,
                    sample_dates=(),
                    severity="info",
                    message=f"{row.key}：{row.duplicate_rows} 列沒有 revision 區分的重複資料",
                )
            )
        if row.coverage is not None and row.coverage < threshold and not mid and not (
            first is not None and first > window.start
        ):
            gaps.append(
                GapRow(
                    scope=row.scope,
                    key=row.key,
                    kind="missing_end" if last is not None and last < last_needed else "missing_sessions",
                    start=last + timedelta(days=1) if last is not None else window.start,
                    end=last_needed,
                    missing_sessions=max(0, row.expected_sessions - row.covered_sessions),
                    sample_dates=(),
                    severity="warning",
                    message=(
                        f"{row.key}：覆蓋率 {row.coverage:.2%} 低於門檻 {threshold:.0%}"
                    ),
                )
            )
    order = {"error": 0, "warning": 1, "info": 2}
    gaps.sort(key=lambda gap: (order.get(gap.severity, 3), gap.scope, gap.key, gap.kind))
    return tuple(gaps)


def _noun(scope: str) -> str:
    return "價格" if scope == "price" else "匯率"


def issue_kind(reason: str) -> str:
    """Classify a provider failure string into one of :data:`ISSUE_KINDS`."""
    text = str(reason or "").strip().lower()
    if not text:
        return "unknown"
    for kind, needles in _ISSUE_PATTERNS:
        if any(needle in text for needle in needles):
            return kind
    return "unknown"


__all__ = [
    "GAP_KINDS",
    "ISSUE_KINDS",
    "STATUSES",
    "THRESHOLD_POOR",
    "THRESHOLD_WARNING",
    "CoverageReport",
    "CoverageRow",
    "CoverageWindow",
    "GapRow",
    "RawSeries",
    "build_coverage_rows",
    "classify_status",
    "detect_gaps",
    "issue_kind",
    "sessions_between",
    "weekday_sessions",
]
