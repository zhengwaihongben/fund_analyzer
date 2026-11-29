# -*- coding: utf-8 -*-
"""Cash return calculator.

``1 + r_cash = (1 + y / 365) ** Δd`` — a fixed annual rate compounded over the
actual number of calendar days between the two valuation dates (V2.2 does not
model a daily rate curve).

The rate must come from somewhere explicit: ``policy_rate``, ``market_rate`` or
``manual``.  When none is available the configured assumption is used, recorded
as ``source="assumption"`` and flagged with a warning — a missing rate is never
silently turned into 0 %.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from fa.analysis.returns.base import (
    ReturnCalculatorError,
    convert_to_cny,
    cny_return,
)
from fa.config import CASH_ASSUMPTION_RATE
from fa.models.asset import Asset, AssetType, normalise_currency
from fa.models.market_data import FxSeries, PriceSeries
from fa.models.return_result import AssetReturnResult, ReturnStatus

#: Sources that are known and may be used as-is (``assumption`` is generated
#: below, not declared by a caller).
RATE_SOURCES = ("policy_rate", "market_rate", "manual", "assumption")

#: A declared source outside RATE_SOURCES is kept but marked, never rewritten
#: to "manual" (QDII-D5-04).
UNVERIFIED_RATE_SOURCE = "unverified"


def cash_return(annual_rate: float, days: int) -> float:
    """Compound a fixed annual rate over ``days`` calendar days.

    ``days`` must be positive: a zero or negative holding period is an input
    error, not a 0 % return.
    """
    if days <= 0:
        raise ReturnCalculatorError(f"現金計息天數必須為正，收到 {days}")
    return (1.0 + annual_rate / 365.0) ** days - 1.0


class CashReturnCalculator:
    """Fixed-rate cash accrual, converted to CNY when the cash is foreign."""

    asset_types = frozenset({AssetType.CASH})

    def calculate(
        self,
        asset: Asset,
        *,
        base_date: date,
        target_date: date,
        prices: PriceSeries | None,
        fx: FxSeries | None,
        calendar: Any = None,
    ) -> AssetReturnResult:
        if not isinstance(asset, Asset):
            raise ReturnCalculatorError("calculate() 需要 Asset 物件")

        currency = normalise_currency(asset.currency)
        warnings: list[str] = []
        rate = asset.interest_rate
        source = (asset.interest_rate_source or "").strip().lower()
        if rate is None:
            rate = CASH_ASSUMPTION_RATE
            source = "assumption"
            warnings.append(
                f"現金缺少利率來源，改用假設年利率 {rate * 100:.2f}%（assumption）"
            )
        elif source and source not in RATE_SOURCES:
            # QDII-D5-04: 未知來源不得被靜默合法化；保留原始利率，但標記為
            # unverified，讓品質層與使用者看得到「這個利率沒有被驗證」。
            warnings.append(
                f"現金利率來源 {asset.interest_rate_source!r} 不在已知清單"
                f"（{'、'.join(name for name in RATE_SOURCES if name != 'assumption')}），"
                f"標記為 unverified 並保留原始利率")
            source = UNVERIFIED_RATE_SOURCE
        elif not source:
            source = "manual"
        rate = float(rate)

        days = (target_date - base_date).days
        if days <= 0:
            return AssetReturnResult(
                asset_id=asset.asset_id,
                status=ReturnStatus.INVALID_INPUT,
                weight=asset.weight,
                currency=currency,
                warnings=[f"現金計息天數必須為正（收到 {days} 天），無法估值"],
                extra={"annual_rate": rate, "rate_source": source, "days": days},
            )
        local = cash_return(rate, days)

        fx_outcome = convert_to_cny(currency, fx, base_date, target_date, calendar=calendar)
        warnings.extend(fx_outcome.warnings)
        if not fx_outcome.ok:
            return AssetReturnResult(
                asset_id=asset.asset_id,
                status=fx_outcome.status,
                weight=asset.weight,
                currency=currency,
                local_return=local,
                base_fx_date=fx_outcome.base_fx_date,
                target_fx_date=fx_outcome.target_fx_date,
                warnings=warnings,
                extra={"annual_rate": rate, "rate_source": source, "days": days},
            )

        return AssetReturnResult(
            asset_id=asset.asset_id,
            # 過期的匯率仍然可用，但狀態必須一路傳到 Data Quality，否則這部分
            # 權重不會被計入 stale_weight。
            status=fx_outcome.status,
            weight=asset.weight,
            currency=currency,
            local_return=local,
            fx_return=fx_outcome.fx_return,
            return_cny=cny_return(local, fx_outcome.fx_return or 0.0),
            base_fx_date=fx_outcome.base_fx_date,
            target_fx_date=fx_outcome.target_fx_date,
            warnings=warnings,
            extra={"annual_rate": rate, "rate_source": source, "days": days},
        )


__all__ = [
    "CashReturnCalculator",
    "cash_return",
    "RATE_SOURCES",
    "UNVERIFIED_RATE_SOURCE",
]
