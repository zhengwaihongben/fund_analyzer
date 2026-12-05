# -*- coding: utf-8 -*-
"""Intraday / extended-hours quote cache (Monitor-M2 M2-06, ruling M2-A).

This is a **standalone** sqlite file (``data/cache/intraday_quotes.db`` by
default) with its own ``PRAGMA user_version = 1``.  It is deliberately not part
of the research database: minute quotes must never land in the daily close
tables (spec §19 separation).  A damaged cache is rebuilt with a warning instead
of taking the monitor window down.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

from fa.market.quotes import MarketQuote, QUALITY_STATUSES, QUOTE_TYPES
from fa.market.session import EXCHANGE_TIMEZONE, trade_date_for
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

CACHE_SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "data" / "cache" / "intraday_quotes.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intraday_quotes (
    ticker TEXT NOT NULL,
    provider TEXT NOT NULL,
    quote_type TEXT NOT NULL,
    session_state TEXT NOT NULL,
    market_timestamp TEXT NOT NULL,
    session_date TEXT NOT NULL,
    price REAL,
    quality_status TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    provider_symbol TEXT NOT NULL DEFAULT '',
    market TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    bid REAL,
    ask REAL,
    volume REAL,
    available_at TEXT,
    PRIMARY KEY (ticker, provider, quote_type, market_timestamp)
)
"""


@dataclass(frozen=True)
class SaveResult:
    """Outcome of one :func:`save_quotes` call."""

    inserted: int = 0
    updated: int = 0
    skipped: int = 0

    def to_dict(self) -> dict:
        return {"inserted": self.inserted, "updated": self.updated,
                "skipped": self.skipped}


def database_path(path: str | Path | None = None) -> Path:
    """Default cache path (never under ``data/database``)."""
    return Path(path) if path is not None else DEFAULT_PATH


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("intraday 快取需要帶時區的時間（UTC）")
    return value.astimezone(timezone.utc).isoformat()


def _session_date(quote: MarketQuote) -> str:
    """Cache key for ``quote``: the trade date it belongs to.

    This is a cache key, not PIT history.  Under Nasdaq 23/5 a quote stamped
    21:00-24:00 ET belongs to the next trade date (Friday night → Monday), so
    that leg asks :func:`fa.market.session.trade_date_for`.  Every other stamp
    keeps the historical UTC-date key bit-for-bit — a quote written before the
    2026-12-06 21:00 ET gate is never silently re-dated by a later read, and the
    00:00-04:00 overnight tail already shares its UTC day with its trade date.
    """
    stamp = quote.market_timestamp
    trade = trade_date_for(stamp)
    exchange_day = stamp.astimezone(ZoneInfo(EXCHANGE_TIMEZONE)).date()
    if trade != exchange_day:
        return trade.isoformat()
    return stamp.astimezone(timezone.utc).date().isoformat()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _close_quietly(conn: sqlite3.Connection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except sqlite3.Error:  # pragma: no cover - closing a broken handle
        pass


def _discard_unusable(path: Path) -> None:
    """Remove (or move aside) an unusable cache file without leaking OSError.

    Windows keeps a file locked while a sqlite connection is open, so callers
    must close the connection first.  If the file is still locked by another
    process we move it aside instead of failing the whole rebuild.
    """
    try:
        path.unlink()
        return
    except FileNotFoundError:
        return
    except OSError as exc:
        log.warning("無法刪除損毀的 intraday 快取 %s（%s），改用換名重建", path, exc)
    aside = path.with_name(f"{path.name}.corrupt-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}")
    try:
        os.replace(path, aside)
    except OSError as exc:  # pragma: no cover - both removal paths failed
        raise sqlite3.DatabaseError(
            f"無法重建盤中快取 {path}（{exc}）") from exc
    log.warning("損毀的 intraday 快取已移到 %s", aside)


def _ensure_schema(path: Path) -> sqlite3.Connection:
    """Open the cache, rebuilding it when the file/schema is unusable."""
    path = Path(path)
    conn: sqlite3.Connection | None = None
    try:
        conn = _connect(path)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, CACHE_SCHEMA_VERSION):
            raise sqlite3.DatabaseError(f"user_version={version}")
        conn.execute(_SCHEMA)
        conn.execute(f"PRAGMA user_version = {CACHE_SCHEMA_VERSION}")
        conn.commit()
        return conn
    except sqlite3.DatabaseError as exc:
        log.warning("intraday 快取損毀，重建 %s（原因：%s）", path, exc)
        _close_quietly(conn)
        conn = None
        _discard_unusable(path)
        conn = _connect(path)
        try:
            conn.execute(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {CACHE_SCHEMA_VERSION}")
            conn.commit()
            return conn
        except BaseException:
            _close_quietly(conn)
            raise
    except BaseException:
        _close_quietly(conn)
        raise


def save_quotes(
    path: str | Path | None,
    quotes: Iterable[MarketQuote],
    *,
    fetched_at: datetime,
) -> SaveResult:
    """Upsert quotes idempotently; the same bar saved twice adds no rows."""
    stamp = _iso(fetched_at)
    items = list(quotes)
    if not items:
        return SaveResult()
    conn = _ensure_schema(database_path(path))
    inserted = 0
    updated = 0
    skipped = 0
    try:
        with conn:
            for quote in items:
                key = (quote.ticker, quote.provider, quote.quote_type,
                       _iso(quote.market_timestamp))
                exists = conn.execute(
                    "SELECT 1 FROM intraday_quotes WHERE ticker=? AND provider=?"
                    " AND quote_type=? AND market_timestamp=?",
                    key,
                ).fetchone()
                if exists:
                    updated += 1
                else:
                    inserted += 1
                conn.execute(
                    """
                    INSERT INTO intraday_quotes
                        (ticker, provider, quote_type, session_state,
                         market_timestamp, session_date, price, quality_status,
                         fetched_at, provider_symbol, market, currency, bid, ask,
                         volume, available_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ticker, provider, quote_type, market_timestamp)
                    DO UPDATE SET
                        session_state = excluded.session_state,
                        session_date = excluded.session_date,
                        price = excluded.price,
                        quality_status = excluded.quality_status,
                        fetched_at = excluded.fetched_at,
                        provider_symbol = excluded.provider_symbol,
                        market = excluded.market,
                        currency = excluded.currency,
                        bid = excluded.bid,
                        ask = excluded.ask,
                        volume = excluded.volume,
                        available_at = excluded.available_at
                    """,
                    (
                        quote.ticker, quote.provider, quote.quote_type,
                        quote.session_state, _iso(quote.market_timestamp),
                        _session_date(quote), quote.price, quote.quality_status,
                        stamp, quote.provider_symbol, quote.market,
                        quote.currency, quote.bid, quote.ask, quote.volume,
                        _iso(quote.available_at),
                    ),
                )
    finally:
        conn.close()
    return SaveResult(inserted=inserted, updated=updated, skipped=skipped)


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_quotes(
    path: str | Path | None = None,
    *,
    session_date: date | str | None = None,
    tickers: Sequence[str] | None = None,
) -> tuple[MarketQuote, ...]:
    """Read cached quotes, optionally filtered by session day and tickers."""
    conn = _ensure_schema(database_path(path))
    clauses: list[str] = []
    params: list[object] = []
    if session_date is not None:
        clauses.append("session_date = ?")
        params.append(session_date.isoformat() if hasattr(session_date, "isoformat")
                      else str(session_date))
    if tickers:
        placeholders = ",".join("?" for _ in tickers)
        clauses.append(f"ticker IN ({placeholders})")
        params.extend(str(t) for t in tickers)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        rows = conn.execute(
            "SELECT * FROM intraday_quotes" + where
            + " ORDER BY market_timestamp, ticker",
            params,
        ).fetchall()
    finally:
        conn.close()
    quotes: list[MarketQuote] = []
    for row in rows:
        quote_type = row["quote_type"]
        quality = row["quality_status"]
        quotes.append(MarketQuote(
            ticker=row["ticker"],
            provider_symbol=row["provider_symbol"],
            market=row["market"],
            currency=row["currency"],
            price=row["price"],
            bid=row["bid"],
            ask=row["ask"],
            volume=row["volume"],
            market_timestamp=_parse(row["market_timestamp"]),
            available_at=_parse(row["available_at"]),
            fetched_at=_parse(row["fetched_at"]),
            session_state=row["session_state"],
            quote_type=quote_type if quote_type in QUOTE_TYPES else "minute_bar",
            provider=row["provider"],
            quote_age_seconds=None,
            quality_status=quality if quality in QUALITY_STATUSES else "missing",
        ))
    return tuple(quotes)


__all__ = [
    "CACHE_SCHEMA_VERSION",
    "DEFAULT_PATH",
    "SaveResult",
    "database_path",
    "load_quotes",
    "save_quotes",
]
