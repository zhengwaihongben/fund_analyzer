# -*- coding: utf-8 -*-
"""Market session and quote primitives (Monitor-M1).

The package is deliberately free of I/O: :mod:`fa.market.session` maps an
instant onto a US session state, and :mod:`fa.market.quotes` models a quote and
its freshness.  Provider access lives in :mod:`fa.data.extended_hours_provider`.
"""
from __future__ import annotations

from fa.market.quotes import (
    FRESHNESS_THRESHOLDS,
    QUALITY_STATUSES,
    QUOTE_TYPES,
    QUOTE_SPREAD_WARNING_SECONDS,
    IntradayBar,
    MarketQuote,
    ReferencePrice,
    classify_quote,
    quote_age_seconds,
    reference_price,
    snapshot_time_range,
    timestamp_spread_warning,
)
from fa.market.session import (
    EARLY_CLOSE_AT,
    EXCHANGE_TIMEZONE,
    MARKET_US,
    POST_MARKET_END,
    PRE_MARKET_START,
    REGULAR_CLOSE,
    REGULAR_OPEN,
    MarketSession,
    SessionState,
    calendar_coverage_for,
    resolve_session,
    us_early_closes,
)

__all__ = [
    "EARLY_CLOSE_AT",
    "EXCHANGE_TIMEZONE",
    "FRESHNESS_THRESHOLDS",
    "MARKET_US",
    "MarketQuote",
    "MarketSession",
    "POST_MARKET_END",
    "PRE_MARKET_START",
    "QUALITY_STATUSES",
    "QUOTE_SPREAD_WARNING_SECONDS",
    "QUOTE_TYPES",
    "REGULAR_CLOSE",
    "REGULAR_OPEN",
    "ReferencePrice",
    "SessionState",
    "IntradayBar",
    "calendar_coverage_for",
    "classify_quote",
    "quote_age_seconds",
    "reference_price",
    "resolve_session",
    "snapshot_time_range",
    "timestamp_spread_warning",
    "us_early_closes",
]
