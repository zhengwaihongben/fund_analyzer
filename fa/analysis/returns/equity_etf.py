# -*- coding: utf-8 -*-
"""Equity ETF return calculator (QDII-D5).

An equity ETF is priced exactly like an ETF: adjusted close (total return on the
price leg) and the same exchange/currency identification.  QDII-D1 added
``equity_etf`` to :data:`fa.models.asset.SUPPORTED_ASSET_TYPES` but no
calculator followed, so a declared equity ETF was silently excluded as
``unsupported-asset``.  QDII-D5-02 closes that gap without inventing a new
formula.
"""
from __future__ import annotations

from fa.analysis.returns.etf import EtfReturnCalculator
from fa.models.asset import AssetType


class EquityEtfReturnCalculator(EtfReturnCalculator):
    """``r_local = P1 / P0 - 1`` on adjusted close, with ETF identification."""

    asset_types = frozenset({AssetType.EQUITY_ETF})


__all__ = ["EquityEtfReturnCalculator"]
