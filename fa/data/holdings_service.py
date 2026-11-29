# -*- coding: utf-8 -*-
"""Holdings view service (Monitor-M3 M3-01/M3-02/M3-08).

One entry point for "what does this fund hold, and what does the disclosure
actually cover?" — the market monitor no longer reads the clean CSV itself and
never talks to sqlite directly.

Read order (the only order, ruling M3-Q1):

1. ``save_dir/<fund>_holdings_clean.csv`` when ``save_dir`` is given and the
   file exists (``source="csv"``);
2. otherwise the research database: ``Repository.snapshot_as_of`` first, and on
   an old schema (no ``holdings_snapshot_revisions`` table / no
   ``holdings_scope`` column) a read-only SQL fallback over
   ``holdings_snapshots`` + ``holdings`` + ``assets`` (``source="db:legacy"``);
3. neither → ``status="missing"`` with no rows, never an exception.

Every connection is ``connect(path, read_only=True, allow_old_schema=True)``:
this module must not be able to write to the research database (ruling M3-12).

A clean CSV with no asset-type evidence at all (no ``Quarter``/``QuarterLabel``/
``asset_type`` column) is the legacy Top-10 equity layout, so its rows default to
``equity`` with ``asset_type_source="legacy-default"``; only a real table label
can mark a holding as an unsupported asset type.

Schema 11 stores no ``holdings_scope``, so the scope is *inferred from the row
count* (≤ 10 → ``top10``, more → ``partial``) and that inference is always
reported through ``scope_source`` plus a warning.  ``full_portfolio`` only ever
comes from an explicit declaration (``declared_scope``), because guessing "the
whole portfolio" from a partial disclosure would overstate coverage.
"""
from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

from fa.data.database.connection import connect, default_db_path
from fa.data.database.repository import Repository
from fa.data.qdii_holdings import EQUITY_TABLE_MARKER, market_and_currency
from fa.models.asset import AssetType, SUPPORTED_ASSET_TYPES
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

SCOPE_TOP10 = "top10"
SCOPE_PARTIAL = "partial"
SCOPE_FULL_PORTFOLIO = "full_portfolio"
SCOPE_UNKNOWN = "unknown_scope"
HOLDINGS_SCOPES = (SCOPE_TOP10, SCOPE_PARTIAL, SCOPE_FULL_PORTFOLIO, SCOPE_UNKNOWN)

SCOPE_SOURCE_REVISION = "revision"
SCOPE_SOURCE_INFERRED = "inferred-count"
SCOPE_SOURCE_DECLARED = "declared"
SCOPE_SOURCE_UNKNOWN = "unknown"

SOURCE_CSV = "csv"
SOURCE_DB_LEGACY = "db:legacy"
SOURCE_NONE = "none"

STATUS_OK = "ok"
STATUS_MISSING = "missing"

WARNING_LEGACY_SCHEMA = "legacy-schema-holdings"
WARNING_SCOPE_INFERRED = "scope-inferred-count"

#: ``asset_type_source`` for a holdings CSV that carries **no** asset-type
#: evidence at all (no ``Quarter``/``QuarterLabel``/``asset_type`` column).
#: Such a file is the legacy Top-10 equity layout, not a declaration of an
#: unsupported asset, so it must not silently lose its whole weight to the
#: ``unsupported`` bucket (Monitor-M4 alignment, spec §4 observation fixture).
ASSET_SOURCE_LEGACY_DEFAULT = "legacy-default"

_ASSET_TYPE_COLUMNS = ("Quarter", "QuarterLabel", "asset_type")

#: Eastmoney's Top-10 disclosure table; a fund filing more rows than this is a
#: partial disclosure of a larger portfolio (M3-Q1).
TOP_N_DISCLOSURE = 10

CLEAN_SUFFIX = "_holdings_clean.csv"

_CSV_ENCODINGS = ("utf-8-sig", "utf-8", "gbk")


@dataclass(frozen=True)
class HoldingRow:
    """One disclosed holding, normalised to a ``0..1`` weight fraction."""

    ticker: str
    name: str = ""
    weight: float = 0.0
    market: str = ""
    currency: str = ""
    asset_type: str | None = None
    asset_type_source: str = ""
    asset_type_confidence: float | None = None
    holding_date: date | None = None
    disclosure_date: date | None = None
    disclosure_date_type: str = "unknown"
    source: str = ""

    @property
    def asset_type_value(self) -> str:
        value = self.asset_type
        if isinstance(value, AssetType):
            return value.value
        return str(value or "")

    @property
    def is_supported_asset_type(self) -> bool:
        """True only for the asset types the estimator is allowed to price."""
        return self.asset_type_value in {str(item.value) for item in SUPPORTED_ASSET_TYPES}


@dataclass(frozen=True)
class HoldingsView:
    """The disclosed holdings of one fund plus the disclosure-scope metadata."""

    fund_code: str
    rows: tuple[HoldingRow, ...] = ()
    holdings_scope: str = SCOPE_UNKNOWN
    total_reported_weight: float = 0.0
    quarter: str | None = None
    holding_date: date | None = None
    disclosure_date: date | None = None
    disclosure_date_type: str = "unknown"
    source: str = SOURCE_NONE
    status: str = STATUS_MISSING
    scope_source: str = SCOPE_SOURCE_UNKNOWN
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def disclosed_weight(self) -> float:
        """Weight of the disclosed holdings (the old coverage denominator)."""
        return self.total_reported_weight

    @property
    def undisclosed_weight(self) -> float:
        """Share of the fund that the latest disclosure does not show."""
        return max(0.0, 1.0 - self.disclosed_weight)

    @property
    def scope_label(self) -> str:
        """Human label naming the scope and the disclosed/undisclosed split."""
        count = len(self.rows)
        disclosed = self.disclosed_weight
        undisclosed = self.undisclosed_weight
        scope = self.holdings_scope or SCOPE_UNKNOWN
        if scope == SCOPE_TOP10:
            return (f"Top 10 holdings monitor（{count} 檔／已揭露 {disclosed:.2%}／"
                    f"未揭露 {undisclosed:.2%}）")
        if scope == SCOPE_PARTIAL:
            return (f"部分揭露（{count} 檔／已揭露 {disclosed:.2%}／"
                    f"未揭露 {undisclosed:.2%}）")
        if scope == SCOPE_FULL_PORTFOLIO:
            return f"完整組合（{count} 檔／已揭露 {disclosed:.2%}）"
        return f"口徑未知（{count} 檔／已揭露 {disclosed:.2%}）"


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _clean_csv_path(fund_code: str, save_dir) -> Path | None:
    if save_dir is None:
        return None
    folder = Path(save_dir)
    candidate = folder / f"{fund_code}{CLEAN_SUFFIX}"
    return candidate if candidate.is_file() else None


def _declared_asset_type(quarter_label: str) -> tuple[str, str, float | None]:
    """Asset type declared by the source table (mirrors qdii_holdings M3-08).

    Only the 「股票投资明细」 table label is evidence; everything else stays
    ``unknown`` so an unsupported holding keeps its weight instead of being
    silently re-classified as equity.
    """
    label = str(quarter_label or "")
    if EQUITY_TABLE_MARKER in label:
        return (AssetType.EQUITY.value,
                f"source-declared:{EQUITY_TABLE_MARKER}", 0.9)
    return (AssetType.UNKNOWN.value, "", None)


def _parse_weight(value) -> float | None:
    try:
        return float(str(value).strip()) / 100.0
    except (TypeError, ValueError):
        return None


def _read_csv_rows(path: Path) -> list[dict]:
    last_error: Exception | None = None
    for encoding in _CSV_ENCODINGS:
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                return [dict(row) for row in csv.DictReader(handle)]
        except UnicodeDecodeError as exc:  # try the next encoding
            last_error = exc
            continue
        except OSError as exc:
            last_error = exc
            break
    if last_error is not None:
        log.warning("讀取持倉 CSV 失敗 %s: %s", path, last_error)
    return []


def _scope_for_count(count: int, declared_scope: str | None) -> tuple[str, str]:
    """(holdings_scope, scope_source) for a disclosure of ``count`` rows."""
    declared = str(declared_scope or "").strip()
    if declared in HOLDINGS_SCOPES:
        return declared, SCOPE_SOURCE_DECLARED
    if count <= 0:
        return SCOPE_UNKNOWN, SCOPE_SOURCE_UNKNOWN
    if count <= TOP_N_DISCLOSURE:
        return SCOPE_TOP10, SCOPE_SOURCE_INFERRED
    return SCOPE_PARTIAL, SCOPE_SOURCE_INFERRED


def _warnings_for(scope_source: str, extra: Iterable[str] = ()) -> tuple[str, ...]:
    warnings = list(extra)
    if scope_source == SCOPE_SOURCE_INFERRED:
        warnings.append(WARNING_SCOPE_INFERRED)
    return tuple(warnings)


def _view_from_csv(fund_code: str, path: Path, *, declared_scope=None) -> HoldingsView:
    records = _read_csv_rows(path)
    # A bare ``StockCode,Stock,Weight`` file declares nothing about asset types;
    # only a real table label (or an explicit asset_type column) can mark a row
    # as something other than the legacy equity default.
    header = {str(key).strip() for key in records[0].keys()} if records else set()
    has_type_evidence = any(column in header for column in _ASSET_TYPE_COLUMNS)
    rows: list[HoldingRow] = []
    quarter_labels: list[str] = []
    for record in records:
        ticker = str(record.get("StockCode") or "").strip()
        if not ticker:
            continue
        weight = _parse_weight(record.get("Weight"))
        if weight is None:
            continue
        market, currency = market_and_currency(ticker)
        quarter_label = str(record.get("Quarter") or record.get("QuarterLabel") or "")
        if quarter_label:
            quarter_labels.append(quarter_label)
        if has_type_evidence:
            asset_type, asset_source, confidence = _declared_asset_type(quarter_label)
        else:
            asset_type = AssetType.EQUITY.value
            asset_source = ASSET_SOURCE_LEGACY_DEFAULT
            confidence = None
        rows.append(HoldingRow(
            ticker=ticker,
            name=str(record.get("Stock") or "").strip(),
            weight=weight,
            market=str(market or ""),
            currency=str(currency or ""),
            asset_type=asset_type,
            asset_type_source=asset_source,
            asset_type_confidence=confidence,
            holding_date=None,
            disclosure_date=None,
            disclosure_date_type="unknown",
            source=SOURCE_CSV,
        ))

    total = round(sum(row.weight for row in rows), 6)
    scope, scope_source = _scope_for_count(len(rows), declared_scope)
    quarter = str(records[0].get("QuarterLabel") or "").strip() or None if records else None
    return HoldingsView(
        fund_code=fund_code,
        rows=tuple(rows),
        holdings_scope=scope,
        total_reported_weight=total,
        quarter=quarter,
        holding_date=None,
        disclosure_date=None,
        disclosure_date_type="unknown",
        source=SOURCE_CSV,
        status=STATUS_OK if rows else STATUS_MISSING,
        scope_source=scope_source,
        warnings=_warnings_for(scope_source),
    )


def _legacy_warnings(existing: Iterable[str] = ()) -> tuple[str, ...]:
    return tuple(list(existing) + [WARNING_LEGACY_SCHEMA])


def _disclosure_type(estimated) -> str:
    return "estimated" if int(estimated or 0) else "observed"


_LEGACY_SNAPSHOT_SQL = (
    "SELECT snapshot_id, quarter, holding_date, disclosure_date,"
    " disclosure_date_estimated, source"
    " FROM holdings_snapshots WHERE fund_code = ?"
    " ORDER BY quarter DESC, holding_date DESC LIMIT 1"
)
_LEGACY_ROWS_SQL = (
    "SELECT h.weight, a.ticker, a.name, a.asset_type, a.market, a.currency"
    " FROM holdings h JOIN assets a ON a.asset_id = h.asset_id"
    " WHERE h.snapshot_id = ? ORDER BY h.weight DESC"
)


def _legacy_snapshot(conn: sqlite3.Connection, fund_code: str):
    row = conn.execute(_LEGACY_SNAPSHOT_SQL, (fund_code,)).fetchone()
    return row


def _legacy_rows(conn: sqlite3.Connection, snapshot_id: str) -> list[HoldingRow]:
    rows: list[HoldingRow] = []
    for weight, ticker, name, asset_type, market, currency in conn.execute(
            _LEGACY_ROWS_SQL, (snapshot_id,)):
        rows.append(HoldingRow(
            ticker=str(ticker or ""),
            name=str(name or ""),
            weight=float(weight or 0.0),
            market=str(market or ""),
            currency=str(currency or ""),
            asset_type=str(asset_type or "") or None,
            asset_type_source="legacy:unknown",
            asset_type_confidence=None,
            holding_date=None,
            disclosure_date=None,
            disclosure_date_type="unknown",
            source=SOURCE_DB_LEGACY,
        ))
    return rows


def _view_from_legacy_db(conn: sqlite3.Connection, fund_code: str, *,
                         declared_scope=None) -> HoldingsView | None:
    snapshot = _legacy_snapshot(conn, fund_code)
    if snapshot is None:
        return None
    snapshot_id, quarter, holding_date, disclosure_date, estimated, source = tuple(snapshot)
    rows = _legacy_rows(conn, str(snapshot_id))
    if not rows:
        return None
    total = round(sum(row.weight for row in rows), 6)
    scope, scope_source = _scope_for_count(len(rows), declared_scope)
    disclosure_type = _disclosure_type(estimated)
    rows = [
        HoldingRow(
            ticker=row.ticker, name=row.name, weight=row.weight, market=row.market,
            currency=row.currency, asset_type=row.asset_type,
            asset_type_source=row.asset_type_source,
            asset_type_confidence=row.asset_type_confidence,
            holding_date=_as_date(holding_date),
            disclosure_date=_as_date(disclosure_date),
            disclosure_date_type=disclosure_type,
            source=SOURCE_DB_LEGACY,
        )
        for row in rows
    ]
    return HoldingsView(
        fund_code=fund_code,
        rows=tuple(rows),
        holdings_scope=scope,
        total_reported_weight=total,
        quarter=str(quarter or "") or None,
        holding_date=_as_date(holding_date),
        disclosure_date=_as_date(disclosure_date),
        disclosure_date_type=disclosure_type,
        source=SOURCE_DB_LEGACY,
        status=STATUS_OK,
        scope_source=scope_source,
        warnings=_warnings_for(
            scope_source, [_disclosure_warning(disclosure_type)]),
    )


def _disclosure_warning(disclosure_type: str) -> str:
    return "disclosure-date-estimated" if disclosure_type == "estimated" else ""


def _as_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    text = str(value)
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _rows_from_snapshot(snapshot) -> list[HoldingRow]:
    rows: list[HoldingRow] = []
    for asset in getattr(snapshot, "assets", ()) or ():
        asset_type = getattr(asset, "asset_type", None)
        value = asset_type.value if isinstance(asset_type, AssetType) else str(asset_type or "")
        rows.append(HoldingRow(
            ticker=str(getattr(asset, "ticker", "") or getattr(asset, "asset_id", "") or ""),
            name=str(getattr(asset, "name", "") or ""),
            weight=float(getattr(asset, "weight", 0.0) or 0.0),
            market=str(getattr(asset, "market", "") or ""),
            currency=str(getattr(asset, "currency", "") or ""),
            asset_type=value or None,
            asset_type_source=str(getattr(asset, "asset_type_source", "") or ""),
            asset_type_confidence=getattr(asset, "asset_type_confidence", None),
            holding_date=_as_date(getattr(asset, "holding_date", None)),
            disclosure_date=_as_date(getattr(snapshot, "disclosure_date", None)),
            disclosure_date_type=str(
                getattr(snapshot, "disclosure_date_type", "unknown") or "unknown"),
            source=f"db:{getattr(snapshot, 'quarter', '') or 'unknown'}",
        ))
    return rows


def _view_from_snapshot(fund_code: str, snapshot, *, declared_scope=None) -> HoldingsView:
    rows = _rows_from_snapshot(snapshot)
    total = round(float(getattr(snapshot, "total_reported_weight", 0.0) or
                        sum(row.weight for row in rows)), 6)
    revision_scope = str(getattr(snapshot, "holdings_scope", "") or "").strip()
    if revision_scope in HOLDINGS_SCOPES:
        scope, scope_source = revision_scope, SCOPE_SOURCE_REVISION
    else:
        scope, scope_source = _scope_for_count(len(rows), declared_scope)
    return HoldingsView(
        fund_code=fund_code,
        rows=tuple(rows),
        holdings_scope=scope,
        total_reported_weight=total,
        quarter=str(getattr(snapshot, "quarter", "") or "") or None,
        holding_date=_as_date(getattr(snapshot, "holding_date", None)),
        disclosure_date=_as_date(getattr(snapshot, "disclosure_date", None)),
        disclosure_date_type=str(
            getattr(snapshot, "disclosure_date_type", "unknown") or "unknown"),
        source=f"db:{getattr(snapshot, 'quarter', '') or 'unknown'}",
        status=STATUS_OK if rows else STATUS_MISSING,
        scope_source=scope_source,
        warnings=_warnings_for(scope_source),
    )


def _view_from_db(fund_code: str, *, db_path=None, repository=None,
                  declared_scope=None) -> HoldingsView | None:
    """Repository first, read-only SQL fallback for an old (schema 11) database."""
    conn = None
    repo = repository
    try:
        if repo is None:
            path = Path(db_path) if db_path is not None else default_db_path()
            conn = connect(path, read_only=True, allow_old_schema=True)
            repo = Repository(conn=conn)
        snapshot = repo.snapshot_as_of(fund_code, _utc_today())
    except (sqlite3.OperationalError, KeyError, sqlite3.DatabaseError) as exc:
        log.info("持倉快照不可用（%s: %s），改用唯讀舊 schema 查詢", type(exc).__name__, exc)
        snapshot = None
    except FileNotFoundError as exc:
        log.info("研究資料庫不存在（%s），視為無持倉資料", exc)
        return None
    finally:
        pass

    try:
        if snapshot is not None:
            view = _view_from_snapshot(fund_code, snapshot, declared_scope=declared_scope)
            if view.rows:
                return view
        if conn is None and repository is None:
            path = Path(db_path) if db_path is not None else default_db_path()
            conn = connect(path, read_only=True, allow_old_schema=True)
        if conn is None:
            conn = getattr(repo, "_conn", None)
        if conn is None:
            return None
        return _view_from_legacy_db(conn, fund_code, declared_scope=declared_scope)
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover - close is best effort
                log.debug("關閉唯讀持倉連線失敗")


def _empty_view(fund_code: str, *, declared_scope=None) -> HoldingsView:
    scope, scope_source = _scope_for_count(0, declared_scope)
    return HoldingsView(
        fund_code=fund_code,
        rows=(),
        holdings_scope=scope,
        total_reported_weight=0.0,
        quarter=None,
        holding_date=None,
        disclosure_date=None,
        disclosure_date_type="unknown",
        source=SOURCE_NONE,
        status=STATUS_MISSING,
        scope_source=scope_source,
        warnings=(),
    )


def load_holdings_view(
    fund_code: str,
    save_dir=None,
    *,
    db_path=None,
    repository=None,
    declared_scope: str | None = None,
) -> HoldingsView:
    """Load the holdings view for ``fund_code`` (CSV first, then read-only DB)."""
    code = str(fund_code or "").strip()
    csv_path = _clean_csv_path(code, save_dir)
    if csv_path is not None:
        try:
            return _view_from_csv(code, csv_path, declared_scope=declared_scope)
        except Exception as exc:  # noqa: BLE001 - 顯示層要知道讀取失敗
            log.warning("持倉 CSV 解析失敗 %s: %s", csv_path, exc)
            return _empty_view(code, declared_scope=declared_scope)
    try:
        view = _view_from_db(code, db_path=db_path, repository=repository,
                             declared_scope=declared_scope)
    except Exception as exc:  # noqa: BLE001 - 永不因持倉來源拋錯
        log.warning("讀取持倉快照失敗 %s: %s", exc)
        view = None
    if view is None or not view.rows:
        return _empty_view(code, declared_scope=declared_scope)
    return view


__all__ = [
    "ASSET_SOURCE_LEGACY_DEFAULT",
    "CLEAN_SUFFIX",
    "HOLDINGS_SCOPES",
    "HoldingRow",
    "HoldingsView",
    "SCOPE_FULL_PORTFOLIO",
    "SCOPE_PARTIAL",
    "SCOPE_SOURCE_DECLARED",
    "SCOPE_SOURCE_INFERRED",
    "SCOPE_SOURCE_REVISION",
    "SCOPE_SOURCE_UNKNOWN",
    "SCOPE_TOP10",
    "SCOPE_UNKNOWN",
    "SOURCE_CSV",
    "SOURCE_DB_LEGACY",
    "SOURCE_NONE",
    "STATUS_MISSING",
    "STATUS_OK",
    "WARNING_LEGACY_SCHEMA",
    "WARNING_SCOPE_INFERRED",
    "load_holdings_view",
]
