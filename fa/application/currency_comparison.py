# -*- coding: utf-8 -*-
"""Cross-currency run comparison on a shared base currency (B16).

The engine stores CNY-based runs only (``BacktestRun.base_currency`` must be
CNY), so the cross-currency path is defensive: it reads two persisted runs
read-only, converts each equity series into the requested base currency with
:mod:`fa.reporting.currency_conversion`, and then reuses the existing
:func:`fa.reporting.run_comparison.compare_runs`.  Same-currency comparisons
are delegated to ``compare_runs`` unchanged — no FX is loaded and the rendered
report is byte-identical to the existing one.
"""
from __future__ import annotations

from dataclasses import dataclass, is_dataclass, replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from fa.application import backtesting as backtesting_service
from fa.data.database.repository import Repository
from fa.reporting import currency_conversion as conversion
from fa.reporting.run_comparison import (CURRENCY_WARNING, RunComparison,
                                         compare_runs, render_comparison)

SUPPORTED_BASE_CURRENCIES = ("CNY", "USD", "CHF", "GBP")


@dataclass(frozen=True)
class CurrencyComparison:
    """A comparison plus the conversion basis that produced it."""

    comparison: RunComparison
    basis: conversion.ConversionBasis | None
    converted_currencies: tuple[str, ...]
    note: str


def _currency(value: object) -> str:
    return str(value or "").strip().upper()


def _tables_for(repository_path: str | Path, currencies: tuple[str, ...],
                start: date, end: date) -> dict[str, conversion.RateTable]:
    tables: dict[str, conversion.RateTable] = {}
    with Repository(Path(repository_path), read_only=True) as repository:
        for currency in currencies:
            series = repository.load_fx(currency, start, end)
            tables[currency] = conversion.RateTable(
                currency=currency,
                points=tuple(conversion.RatePoint(session=point.price_date,
                                                  rate=point.close)
                             for point in series.points),
                source="fx_rates")
    return tables


def _with_total(point: Any, total: float) -> Any:
    if is_dataclass(point):
        return replace(point, total_base=total)
    fields = dict(vars(point))
    fields["total_base"] = total
    return SimpleNamespace(**fields)


def _converted_run(run: Any, *, base_currency: str,
                   tables: Mapping[str, conversion.RateTable]
                   ) -> tuple[Any, conversion.ConvertedSeries]:
    points = tuple(run.equity_curve)
    sessions = tuple(point.session for point in points)
    totals = tuple(point.total_base for point in points)
    converted = conversion.convert_totals(
        sessions, totals, currency=run.base_currency,
        base_currency=base_currency, tables=tables)
    by_session = dict(zip(converted.sessions, converted.totals))
    kept = tuple(_with_total(point, by_session[point.session])
                 for point in points if point.session in by_session)
    if is_dataclass(run):
        return replace(run, equity_curve=kept, base_currency=base_currency), converted
    fields = dict(vars(run))
    fields["equity_curve"] = kept
    fields["base_currency"] = base_currency
    return SimpleNamespace(**fields), converted


def _combined_basis(base_currency: str,
                    currencies: tuple[str, ...],
                    bases: tuple[conversion.ConversionBasis, ...]
                    ) -> conversion.ConversionBasis:
    gaps = tuple(gap for basis in bases for gap in basis.gaps)
    first = min(basis.first_rate_date for basis in bases)
    last = max(basis.last_rate_date for basis in bases)
    return conversion.ConversionBasis(
        base_currency=base_currency, currencies=currencies,
        first_rate_date=first, last_rate_date=last,
        max_staleness_sessions=conversion.MAX_STALENESS_SESSIONS, gaps=gaps)


def compare_runs_in_base(left_run_id: str, right_run_id: str, *,
                         repository_path: str | Path | None = None,
                         base_currency: str = conversion.BASE_CURRENCY
                         ) -> CurrencyComparison:
    """Compare two persisted runs after converting both to ``base_currency``."""
    if repository_path is None:
        raise ValueError("比較需要明確指定資料庫路徑")
    base = _currency(base_currency) or conversion.BASE_CURRENCY
    if base not in SUPPORTED_BASE_CURRENCIES:
        raise ValueError(
            "不支援的基準貨幣：" + (base or "(空白)")
            + f"（支援 {'、'.join(SUPPORTED_BASE_CURRENCIES)}）")
    left = backtesting_service.load_run(str(left_run_id), repository_path,
                                        read_only=True)
    right = backtesting_service.load_run(str(right_run_id), repository_path,
                                         read_only=True)
    left_currency = _currency(left.base_currency)
    right_currency = _currency(right.base_currency)

    if left_currency == right_currency:
        comparison = compare_runs(left, right)
        return CurrencyComparison(
            comparison=comparison, basis=None, converted_currencies=(),
            note=f"兩筆 run 都以 {left_currency} 計價，無需換算。")

    needed = tuple(sorted({currency for currency in (left_currency,
                                                     right_currency)
                           if currency != conversion.BASE_CURRENCY}))
    start = min(left.start, right.start)
    end = max(left.end, right.end)
    tables = _tables_for(repository_path, needed, start, end)
    converted_left, left_series = _converted_run(
        left, base_currency=base, tables=tables)
    converted_right, right_series = _converted_run(
        right, base_currency=base, tables=tables)
    comparison = compare_runs(converted_left, converted_right)
    comparison = replace(
        comparison,
        warnings=tuple(warning for warning in comparison.warnings
                       if warning != CURRENCY_WARNING))
    basis = _combined_basis(base, needed,
                            (left_series.basis, right_series.basis))
    return CurrencyComparison(comparison=comparison, basis=basis,
                              converted_currencies=needed, note="")


def render_currency_comparison(result: CurrencyComparison) -> str:
    """``render_comparison`` plus the conversion-basis section when converted."""
    text = render_comparison(result.comparison)
    basis = result.basis
    if basis is None:
        return text
    lines = [
        "## 換算基準",
        "",
        f"基準貨幣：{basis.base_currency}",
        "來源：fx_rates（每單位外幣折 CNY）",
        f"匯率首末日：{basis.first_rate_date.isoformat()}…"
        f"{basis.last_rate_date.isoformat()}",
        f"最大回退：{basis.max_staleness_sessions} 個交易日",
        f"已排除：{len(basis.gaps)} 個交易日",
        "",
    ]
    return text + "\n".join(lines) + "\n"


__all__ = [
    "SUPPORTED_BASE_CURRENCIES",
    "CurrencyComparison",
    "compare_runs_in_base",
    "render_currency_comparison",
]
