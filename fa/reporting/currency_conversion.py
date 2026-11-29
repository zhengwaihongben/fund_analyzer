# -*- coding: utf-8 -*-
"""Common-base-currency conversion for cross-currency run comparison (B16).

The engine currently only produces CNY-based backtests
(``fa/backtesting/models.py``), so this module is a contract for the day a
foreign-currency run exists: given two per-session CNY-per-unit FX series it
converts a run's equity totals into a shared base currency, with an explicit
staleness cap and an explicit missing-rate policy.

The FX direction is the stored one: ``fx_rates.rate`` is **CNY per 1 unit of
the foreign currency** (``fa/models/market_data.py:406``).  A factor ``C → B``
is therefore ``rate(C) / rate(B)``, with ``rate(CNY) = 1`` by definition; no
CNY row is ever synthesised or written.

Contract (P6 §3.3):

* a session with an FX row resolves exactly; otherwise the nearest *strictly
  earlier* row is used, up to ``MAX_STALENESS_SESSIONS`` FX trading days;
* missing sessions are tolerated only while the ratio is ≤ 2 % **and** the
  absolute count is ≤ 10; the kept series then drops the unrated sessions;
* anything worse raises :class:`MissingFxError` with an actionable message;
* the arithmetic stays float64 throughout — no intermediate rounding.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Mapping, Sequence

BASE_CURRENCY = "CNY"
MAX_STALENESS_SESSIONS = 5
MAX_MISSING_SESSIONS = 10
MAX_MISSING_RATIO = 0.02


class MissingFxError(ValueError):
    """The requested window cannot be converted with the available FX rows."""


def _currency(value: object) -> str:
    return str(value or "").strip().upper()


def _rate_value(value: object) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"匯率必須是數值：{value!r}") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"匯率必須是有限數值：{value!r}")
    if number <= 0.0:
        raise ValueError(f"匯率必須大於零：{value!r}")
    return number


@dataclass(frozen=True)
class RatePoint:
    """One FX observation: CNY per unit on a London trading date."""

    session: date
    rate: float

    def __post_init__(self) -> None:
        if isinstance(self.session, datetime) or not isinstance(self.session, date):
            raise ValueError(f"匯率日期必須是 date：{self.session!r}")
        object.__setattr__(self, "rate", _rate_value(self.rate))


@dataclass(frozen=True)
class RateTable:
    """All FX observations of one currency, sorted by session."""

    currency: str
    base_currency: str = BASE_CURRENCY
    points: tuple[RatePoint, ...] = ()
    source: str = "fx_rates"

    def __post_init__(self) -> None:
        points = tuple(sorted(self.points, key=lambda point: point.session))
        object.__setattr__(self, "currency", _currency(self.currency))
        object.__setattr__(self, "base_currency",
                           _currency(self.base_currency) or BASE_CURRENCY)
        object.__setattr__(self, "points", points)


@dataclass(frozen=True)
class ConversionGap:
    """One session that had to be dropped from the converted series."""

    session: date
    reason: str                           # "no-rate" / "stale" / "missing-currency"


@dataclass(frozen=True)
class ConversionBasis:
    """What the conversion used, so the report can state it."""

    base_currency: str
    currencies: tuple[str, ...]
    first_rate_date: date
    last_rate_date: date
    max_staleness_sessions: int
    gaps: tuple[ConversionGap, ...] = ()


@dataclass(frozen=True)
class ConvertedSeries:
    """Converted equity totals plus the basis that produced them."""

    sessions: tuple[date, ...]
    totals: tuple[float, ...]
    basis: ConversionBasis


def _weekday_gap(start: date, end: date) -> int:
    """Number of Monday–Friday dates in ``(start, end]``.

    ``fx_rates`` is a London daily series without a holiday calendar, so the
    five-session staleness cap is counted on weekdays.
    """
    if end <= start:
        return 0
    span = (end - start).days
    if span > 60:                          # far outside the cap; keep it cheap
        return span
    total = 0
    day = start + timedelta(days=1)
    while day <= end:
        if day.weekday() < 5:
            total += 1
        day += timedelta(days=1)
    return total


def rate_on(table: RateTable, session: date,
            *, max_staleness_sessions: int = MAX_STALENESS_SESSIONS
            ) -> RatePoint | None:
    """The rate for ``session``: exact, or the nearest earlier one within the cap."""
    if isinstance(session, datetime) or not isinstance(session, date):
        raise ValueError(f"session 必須是 date：{session!r}")
    points = table.points
    if not points:
        return None
    found: RatePoint | None = None
    for point in points:
        if point.session <= session:
            found = point
        else:
            break
    if found is None:
        return None
    if found.session == session:
        return found
    if _weekday_gap(found.session, session) > max_staleness_sessions:
        return None
    return found


def _table_map(tables: Mapping[str, RateTable]) -> dict[str, RateTable]:
    return {_currency(key): value for key, value in tables.items()}


def cross_rate(*, currency: str, base_currency: str, session: date,
               tables: Mapping[str, RateTable],
               max_staleness_sessions: int = MAX_STALENESS_SESSIONS
               ) -> float | None:
    """The factor turning ``currency`` amounts into ``base_currency`` amounts."""
    source = _currency(currency)
    target = _currency(base_currency) or BASE_CURRENCY
    if not source or not target:
        return None
    if source == target:
        return 1.0
    tables = _table_map(tables)

    def _cny_rate(code: str) -> float | None:
        if code == BASE_CURRENCY:
            return 1.0
        table = tables.get(code)
        if table is None or not table.points:
            return None
        point = rate_on(table, session,
                        max_staleness_sessions=max_staleness_sessions)
        return None if point is None else point.rate

    source_rate = _cny_rate(source)
    target_rate = _cny_rate(target)
    if source_rate is None or target_rate is None:
        return None
    return source_rate / target_rate


def _gap_reason(tables: Mapping[str, RateTable], *, currency: str,
                base_currency: str, session: date) -> str:
    tables = _table_map(tables)
    wanted = [code for code in (currency, base_currency)
              if code != BASE_CURRENCY]
    for code in wanted:
        table = tables.get(code)
        if table is None or not table.points:
            return "missing-currency"
    for code in wanted:
        table = tables[code]
        if not any(point.session <= session for point in table.points):
            return "no-rate"
    return "stale"


def _rate_date(tables: Mapping[str, RateTable], code: str, session: date,
               *, max_staleness_sessions: int) -> date | None:
    if code == BASE_CURRENCY:
        return session
    table = _table_map(tables).get(code)
    if table is None:
        return None
    point = rate_on(table, session,
                    max_staleness_sessions=max_staleness_sessions)
    return None if point is None else point.session


def _missing_message(*, currency: str, base_currency: str, first: date,
                     last: date, missing: int, total: int,
                     max_staleness_sessions: int) -> str:
    return (
        f"無法比較跨幣種 run：缺少 {currency}→{base_currency} 在 "
        f"{first.isoformat()}–{last.isoformat()} 的匯率（缺 {missing}/{total} "
        f"個交易日，上限 {max_staleness_sessions} 個交易日回退）。\n"
        "請在 GUI「資料管理 → 更新」頁籤以模式「缺失補齊」補 "
        f"{currency}（{first.isoformat()}–{last.isoformat()}），\n"
        "或先執行 fa.application.data_management.plan_update("
        'UpdateRequest(currencies=["' + f"{currency}" + '"], mode="missing", '
        f"start=date({first.isoformat()}), end=date({last.isoformat()}))) "
        "檢視補齊計畫。"
    )


def gap_summary(gaps: Sequence[ConversionGap], *, limit: int = 3) -> str:
    """The warning shown when tolerated gaps were dropped."""
    dates = "、".join(gap.session.isoformat() for gap in gaps[:limit])
    return f"已排除 {len(gaps)} 個缺少匯率的交易日：{dates}"


def convert_totals(sessions: Sequence[date], totals: Sequence[float], *,
                   currency: str, base_currency: str = BASE_CURRENCY,
                   tables: Mapping[str, RateTable],
                   max_staleness_sessions: int = MAX_STALENESS_SESSIONS,
                   max_missing_sessions: int = MAX_MISSING_SESSIONS,
                   max_missing_ratio: float = MAX_MISSING_RATIO) -> ConvertedSeries:
    """Convert per-session totals into ``base_currency`` under the P6 contract."""
    session_tuple = tuple(sessions)
    total_tuple = tuple(float(value) for value in totals)
    if len(session_tuple) != len(total_tuple):
        raise ValueError("sessions 與 totals 長度不同")
    source = _currency(currency)
    target = _currency(base_currency) or BASE_CURRENCY
    if not session_tuple:
        return ConvertedSeries(
            sessions=(), totals=(),
            basis=ConversionBasis(base_currency=target, currencies=(source,),
                                  first_rate_date=date.min,
                                  last_rate_date=date.min,
                                  max_staleness_sessions=max_staleness_sessions))
    if source == target:
        return ConvertedSeries(
            sessions=session_tuple, totals=total_tuple,
            basis=ConversionBasis(base_currency=target, currencies=(source,),
                                  first_rate_date=session_tuple[0],
                                  last_rate_date=session_tuple[-1],
                                  max_staleness_sessions=max_staleness_sessions))

    kept_sessions: list[date] = []
    kept_totals: list[float] = []
    gaps: list[ConversionGap] = []
    rate_dates: list[date] = []
    wanted = [code for code in (source, target) if code != BASE_CURRENCY]
    for session, total in zip(session_tuple, total_tuple):
        factor = cross_rate(currency=source, base_currency=target,
                            session=session, tables=tables,
                            max_staleness_sessions=max_staleness_sessions)
        if factor is None:
            gaps.append(ConversionGap(
                session=session,
                reason=_gap_reason(tables, currency=source,
                                   base_currency=target, session=session)))
            continue
        kept_sessions.append(session)
        kept_totals.append(total * factor)
        stamp = max(rate_date for rate_date in
                    (_rate_date(tables, code, session,
                                max_staleness_sessions=max_staleness_sessions)
                     for code in wanted) if rate_date is not None)
        rate_dates.append(stamp)

    total_sessions = len(session_tuple)
    if gaps and (len(gaps) > max_missing_sessions
                 or len(gaps) / total_sessions > max_missing_ratio):
        raise MissingFxError(_missing_message(
            currency=source, base_currency=target,
            first=session_tuple[0], last=session_tuple[-1],
            missing=len(gaps), total=total_sessions,
            max_staleness_sessions=max_staleness_sessions))

    basis = ConversionBasis(
        base_currency=target, currencies=tuple(wanted),
        first_rate_date=rate_dates[0] if rate_dates else session_tuple[0],
        last_rate_date=rate_dates[-1] if rate_dates else session_tuple[-1],
        max_staleness_sessions=max_staleness_sessions,
        gaps=tuple(gaps))
    return ConvertedSeries(sessions=tuple(kept_sessions),
                           totals=tuple(kept_totals), basis=basis)


def require_basis(converted: ConvertedSeries) -> None:
    """Reject a converted series whose gaps exceed the absolute tolerance."""
    gaps = converted.basis.gaps
    if len(gaps) <= MAX_MISSING_SESSIONS:
        return
    first = gaps[0].session
    last = gaps[-1].session
    currency = (converted.basis.currencies[0]
                if converted.basis.currencies else "?")
    raise MissingFxError(_missing_message(
        currency=currency, base_currency=converted.basis.base_currency,
        first=first, last=last, missing=len(gaps),
        total=len(converted.sessions) + len(gaps),
        max_staleness_sessions=converted.basis.max_staleness_sessions))


__all__ = [
    "BASE_CURRENCY",
    "MAX_MISSING_RATIO",
    "MAX_MISSING_SESSIONS",
    "MAX_STALENESS_SESSIONS",
    "ConversionBasis",
    "ConversionGap",
    "ConvertedSeries",
    "MissingFxError",
    "RatePoint",
    "RateTable",
    "convert_totals",
    "cross_rate",
    "gap_summary",
    "rate_on",
    "require_basis",
]
