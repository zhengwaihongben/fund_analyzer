# -*- coding: utf-8 -*-
"""Repository: typed models in, database rows out (and back).

Everything that touches SQL lives here, so the analysis layer never sees a
cursor.  The one invariant the repository protects is that a finished estimate
is never overwritten: writing an existing ``run_id`` raises
:class:`DuplicateRunError` instead of silently replacing history.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from fa.config import PRICE_REVISION_TOLERANCE
from fa.data.database.connection import DatabaseError, connect, dumps, loads
from fa.data.revision_reasons import DEFAULT_REVISION_REASON, REVISION_REASONS
from fa.data.database.holdings_history import (
    PROVIDER_YAHOO,
    HoldingRevision,
    asset_from_row,
    content_digest,
    revision_from_row,
    revision_id_for,
)
from fa.data.price_canonical import PIT_AVAILABILITY_SOURCES, version_key
from fa.models.asset import Asset, AssetType
from fa.models.estimation import EstimationResult, EstimationRun
from fa.models.holding import HoldingSnapshot
from fa.models.market_data import (
    AvailabilitySource,
    FxSeries,
    PricePoint,
    PriceSeries,
    iso_utc,
)


def _is_sha256(value: str) -> bool:
    """True when ``value`` is a lowercase sha256 hex digest (D2-03 D-A)."""
    return len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _raw_payload_fields(revision) -> tuple[str, str, list[str]]:
    """Split revision raw-payload columns into (hash, path, legacy warnings).

    Rows written before D2-03 stored the canonical content digest in
    ``raw_payload_hash`` and the caller's hash in ``raw_payload_path``.  A
    non-hex hash therefore means "legacy row": the value is really a path and
    the snapshot exposes it as ``raw_payload_path`` with a clear warning
    instead of raising (the DB is not rewritten).
    """
    warnings: list[str] = []
    raw_hash = str(getattr(revision, "raw_payload_hash", "") or "")
    raw_path = str(getattr(revision, "raw_payload_path", "") or "")
    if raw_hash and not _is_sha256(raw_hash):
        raw_path = raw_hash or raw_path
        raw_hash = ""
        warnings.append("legacy-raw-payload-path")
    return raw_hash, raw_path, warnings


def _revision_reason(reason: str, detail: str) -> str:
    """Return the reason stored on a new revision row (D2-10, ruling D-F).

    An explicit reason must come from :data:`REVISION_REASONS`; anything else
    is a programming error and raises instead of silently writing a new
    vocabulary.  Without an explicit reason the historical descriptive text is
    kept, so rows written before this batch stay auditable rather than being
    rewritten into a vocabulary they never used.
    """
    cleaned = str(reason or "").strip()
    if not cleaned:
        return detail or DEFAULT_REVISION_REASON
    if cleaned not in REVISION_REASONS:
        raise DatabaseError(
            f"未知 revision reason：{cleaned}；可用：{', '.join(REVISION_REASONS)}")
    return cleaned


def _summarise_revisions(rows, *, key_column: str) -> dict:
    by_reason: dict[str, int] = {}
    by_key: dict[str, int] = {}
    total = 0
    for row in rows:
        key = str(row[key_column] or "")
        reason = str(row["reason"] or "") or "<blank>"
        count = int(row["n"])
        total += count
        by_reason[reason] = by_reason.get(reason, 0) + count
        by_key[key] = by_key.get(key, 0) + count
    return {"total": total, "by_reason": by_reason, "by_ticker": by_key}


def snapshot_from_assets(revision: HoldingRevision,
                         snapshot_id: str | None = None) -> HoldingSnapshot:
    """Build the head-row snapshot that mirrors one revision (migration path)."""
    return HoldingSnapshot(
        fund_code=revision.fund_code,
        assets=list(revision.assets),
        quarter=revision.quarter,
        holding_date=revision.holding_date,
        disclosure_date=revision.disclosure_date,
        disclosure_date_type=revision.disclosure_date_type,
        disclosure_source=revision.disclosure_source,
        disclosure_confidence=revision.disclosure_confidence,
        disclosure_evidence=revision.disclosure_evidence,
        disclosure_checked_at=revision.disclosure_checked_at,
        holdings_scope=revision.holdings_scope,
        total_reported_weight=revision.total_reported_weight,
        source=revision.source,
        source_url=revision.source_url,
        source_record_id=revision.source_record_id,
        fetched_at=revision.fetched_at,
        available_at=revision.available_at,
        raw_payload_hash=revision.raw_payload_hash or "",
        raw_payload_path=revision.raw_payload_path or "",
    )


class DuplicateRunError(DatabaseError):
    """A run with this ``run_id`` already exists; history is append-only."""


class NewsSearchExists(DatabaseError):
    """同一個 cache_key 已存在 → 呼叫端視為快取命中。"""


def _news_record_get(record: Any, name: str, default: Any = None) -> Any:
    """Read one field from a dataclass or a mapping; ``None`` means "use default"."""
    if hasattr(record, name):
        value = getattr(record, name)
        return default if value is None else value
    if hasattr(record, "get"):
        value = record.get(name, default)
        return default if value is None else value
    return default


def _naive_iso(value: Any) -> str | None:
    """Normalise a timestamp to the naive-local ISO string the schema stores."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone().replace(tzinfo=None)
        return value.isoformat(timespec="seconds")
    return str(value)


class StrategyNameTaken(DatabaseError):
    """Another strategy already uses this name (ASCII case-insensitive)."""

    def __init__(self, name: str) -> None:
        super().__init__(f"策略名稱已被使用: {name}")


def _required_dt(value: Any, label: str) -> datetime:
    if not isinstance(value, datetime):
        raise DatabaseError(f"{label} 必須是 datetime: {value!r}")
    if value.tzinfo is None:
        raise DatabaseError(f"{label} 必須帶時區: {value!r}")
    return value


def _as_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value)[:10])


def _as_dt(value: Any) -> datetime | None:
    """Parse a stored ISO timestamp, returning ``None`` for empty values."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


#: Fields whose change on re-download means the previous observation was wrong:
#: the superseded row is copied into ``price_revisions`` first.  Availability
#: metadata (``available_at`` / ``availability_source`` / ``availability_note`` /
#: ``source`` / ``market`` / ``currency`` / ``fetched_at``) is *enrichment* and
#: deliberately does **not** trigger a revision: it can only be filled in later,
#: and treating it as a correction would flood the ledger.
REVISION_NUMERIC_FIELDS = ("close", "adj_close", "dividend", "split")

# ``PIT_AVAILABILITY_SOURCES`` and ``version_key`` come from
# ``fa/data/price_canonical.py`` (imported above): the whitelist and the
# canonical-version rule have exactly one definition, shared with the pipeline,
# so a query and a cache decision can never disagree about what counts as usable.


def _range_pair(row: Any) -> tuple[date | None, date | None]:
    """``(MIN, MAX)`` dates from an aggregate row, tolerant of NULL."""
    if row is None:
        return None, None
    return _as_date(row["first_date"]), _as_date(row["last_date"])


def _close_enough(left: Any, right: Any, tolerance: float = 1e-9) -> bool:
    """Whether two stored prices are the same number (``None`` equals ``None``)."""
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    try:
        return abs(float(left) - float(right)) <= tolerance
    except (TypeError, ValueError):
        return False


def _timestamp_corrected(stored: Any, incoming: datetime | None) -> bool:
    """Whether a known stored ``market_timestamp`` is being *changed*.

    ``NULL → value`` is enrichment (the vendor only now told us the instant);
    two different known instants are a correction of the observation itself.
    """
    if incoming is None:
        return False
    previous = _as_dt(stored)
    if previous is None:
        return False
    return previous.astimezone(timezone.utc) != incoming.astimezone(timezone.utc)


def _fx_revision_fields(
    row: Any, point: PricePoint, tolerance: float = PRICE_REVISION_TOLERANCE
) -> list[str]:
    """Which fields of an existing FX row the incoming bar actually corrects.

    Only two things make the previous observation *wrong*:

    * ``rate`` — a different number for the same trading date beyond the
      tolerance (float noise must not create a revision);
    * ``market_timestamp`` — a known instant being replaced by another known
      instant.

    Filling in ``available_at`` / ``availability_source`` later is not a
    correction: it is information that did not exist before.  Reporting an
    empty list therefore means "nothing to ledger, just refresh the row".
    """
    changed: list[str] = []
    if not _close_enough(row["rate"], point.value, tolerance):
        changed.append("rate")
    if _timestamp_corrected(row["market_timestamp"], point.market_timestamp):
        changed.append("market_timestamp")
    return changed


def _legacy_price_series(ticker: str, points: Iterable[Any]) -> PriceSeries:
    """Build a :class:`PriceSeries` from legacy ``(date, close)`` pairs."""
    built: list[PricePoint] = []
    for point in points:
        if isinstance(point, PricePoint):
            built.append(point)
            continue
        day, close = point[0], point[1]
        if isinstance(day, str):
            day = date.fromisoformat(day)
        built.append(PricePoint(price_date=day, close=float(close)))
    return PriceSeries(ticker=str(ticker), points=built)


def snapshot_id_for(fund_code: str, quarter: str) -> str:
    raw = f"{fund_code}|{quarter}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:20]


class Repository:
    """Storage facade over the V2 SQLite schema."""

    def __init__(self, path: str | Path | None = None,
                 conn: sqlite3.Connection | None = None, *,
                 read_only: bool = False,
                 allow_production: bool = False):
        """Open (or wrap) a database.

        A read-write open of the production database is refused unless
        ``allow_production=True`` is passed: ``connect()`` applies pending
        migrations, so ``Repository(path)`` aimed at production rewrites the
        schema by accident (second incident, 2026-11-30).  Read production with
        ``connect(path, read_only=True, allow_old_schema=True)`` and wrap that
        connection instead.
        """
        if conn is None:
            self._conn = connect(
                path, read_only=read_only, allow_production=allow_production)
        else:
            self._conn = conn
        self._owns_conn = conn is None
        self._read_only = conn is not None or read_only

    # -- lifecycle -------------------------------------------------------------
    #: Revision reason vocabulary (D2-10): every new row carries one of these.
    REVISION_REASONS = REVISION_REASONS
    DEFAULT_REVISION_REASON = DEFAULT_REVISION_REASON

    @staticmethod
    def _validated_revision_reason(reason: str, detail: str) -> str:
        """Validate an explicit reason; blank keeps the legacy detail."""
        cleaned = str(reason or "").strip()
        if not cleaned:
            return detail or DEFAULT_REVISION_REASON
        if cleaned not in REVISION_REASONS:
            raise DatabaseError(
                f"未知 revision reason：{cleaned}；可用：{', '.join(REVISION_REASONS)}")
        return cleaned

    @property
    def connection(self) -> sqlite3.Connection:
        """The underlying sqlite3 connection (read-mostly diagnostics/audits).

        Exposed so scripts and checks can inspect rows the repository API does
        not model yet; callers must leave transactions to the repository.
        """
        return self._conn

    def close(self) -> None:
        if self._owns_conn:
            self._conn.close()

    def __enter__(self) -> "Repository":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- funds -----------------------------------------------------------------
    def upsert_fund(
        self,
        fund_code: str,
        name: str | None = None,
        fund_type: str | None = None,
        is_qdii: bool | None = None,
        source: str | None = None,
    ) -> None:
        code = str(fund_code).strip()
        if not code:
            raise DatabaseError("fund_code 不可為空")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO funds (fund_code, name, fund_type, is_qdii, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(fund_code) DO UPDATE SET
                    name = COALESCE(excluded.name, funds.name),
                    fund_type = COALESCE(excluded.fund_type, funds.fund_type),
                    is_qdii = COALESCE(excluded.is_qdii, funds.is_qdii),
                    source = COALESCE(excluded.source, funds.source),
                    updated_at = excluded.updated_at
                """,
                (
                    code,
                    name,
                    fund_type,
                    None if is_qdii is None else (1 if is_qdii else 0),
                    source,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def load_fund(self, fund_code: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM funds WHERE fund_code = ?", (str(fund_code).strip(),)
        ).fetchone()
        return dict(row) if row else None

    # -- holdings --------------------------------------------------------------
    def save_snapshot(self, snapshot: HoldingSnapshot) -> str:
        snapshot.validate()
        snapshot_id = snapshot_id_for(snapshot.fund_code, snapshot.quarter or "")
        self.upsert_fund(snapshot.fund_code, source=snapshot.source)
        with self._conn:
            # The head row must exist before the revision (revisions.snapshot_id
            # is a foreign key); the revision then fills current_revision_id.
            self._ensure_head(snapshot, snapshot_id)
            revision = self._record_revision(snapshot, snapshot_id)
            head_moved = self._advance_head(snapshot, snapshot_id, revision)
            for asset in snapshot.assets:
                self._conn.execute(
                    """
                    INSERT INTO assets
                        (asset_id, ticker, name, asset_type, market, currency, exchange, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(asset_id) DO UPDATE SET
                        ticker = excluded.ticker,
                        name = excluded.name,
                        asset_type = excluded.asset_type,
                        market = excluded.market,
                        currency = excluded.currency,
                        exchange = excluded.exchange
                    """,
                    (
                        asset.asset_id,
                        asset.ticker,
                        asset.name,
                        asset.asset_type.value,
                        asset.market,
                        asset.currency,
                        asset.exchange,
                        datetime.now().isoformat(timespec="seconds"),
                    ),
                )
            # D2-01: only the head revision owns the holdings mirror; an
            # older re-import must not mix its assets into the current head.
            if head_moved:
                self._sync_head_holdings(snapshot_id, revision.revision_id)
        return snapshot_id

    def _sync_head_holdings(self, snapshot_id: str, head_revision_id: str) -> None:
        """Rebuild the ``holdings`` mirror from the head revision (D2-01).

        The mirror exists for older readers that join ``holdings`` directly, so
        it must always describe the *current* head revision: an import that
        replays an older disclosure must not leave stale assets behind.  Assets
        rows are shared and never deleted (``holdings.asset_id`` is a foreign
        key); only the per-snapshot weight rows are rebuilt.
        """
        self._conn.execute(
            "DELETE FROM holdings WHERE snapshot_id = ?", (snapshot_id,))
        self._conn.execute(
            """
            INSERT OR IGNORE INTO assets
                (asset_id, ticker, name, asset_type, market, currency, created_at)
            SELECT asset_id, ticker, name,
                   COALESCE(NULLIF(asset_type, ''), 'unknown'), market, currency, ?
            FROM holdings_revision_assets
            WHERE revision_id = ?
            """,
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),
             head_revision_id))
        self._conn.execute(
            """
            INSERT OR REPLACE INTO holdings (snapshot_id, asset_id, weight)
            SELECT ?, asset_id, weight
            FROM holdings_revision_assets
            WHERE revision_id = ?
            """,
            (snapshot_id, head_revision_id))

    def _write_head(self, snapshot: HoldingSnapshot, snapshot_id: str,
                    revision_id: str) -> None:
        self._conn.execute(
            """
            INSERT INTO holdings_snapshots
                (snapshot_id, fund_code, quarter, holding_date, disclosure_date,
                 disclosure_date_estimated, disclosure_date_type, holdings_scope,
                 current_revision_id, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_id) DO UPDATE SET
                holding_date = excluded.holding_date,
                disclosure_date = excluded.disclosure_date,
                disclosure_date_estimated = excluded.disclosure_date_estimated,
                disclosure_date_type = excluded.disclosure_date_type,
                holdings_scope = excluded.holdings_scope,
                current_revision_id = excluded.current_revision_id,
                source = excluded.source
            """,
            (
                snapshot_id,
                snapshot.fund_code,
                snapshot.quarter or "",
                snapshot.holding_date.isoformat(),
                snapshot.disclosure_date.isoformat(),
                1 if snapshot.disclosure_date_estimated else 0,
                snapshot.disclosure_date_type,
                snapshot.holdings_scope,
                revision_id,
                snapshot.source,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    def _head_row(self, snapshot_id: str):
        """The head row plus the material needed to compare revision order."""
        return self._conn.execute(
            """
            SELECT h.*, r.revision_no AS current_revision_no,
                   r.created_at AS current_created_at
              FROM holdings_snapshots h
              LEFT JOIN holdings_snapshot_revisions r
                     ON r.revision_id = h.current_revision_id
             WHERE h.snapshot_id = ?
            """,
            (snapshot_id,),
        ).fetchone()

    def _ensure_head(self, snapshot: HoldingSnapshot, snapshot_id: str) -> None:
        """Create the head row when it is missing; never overwrite it (F2)."""
        self._conn.execute(
            """
            INSERT OR IGNORE INTO holdings_snapshots
                (snapshot_id, fund_code, quarter, holding_date, disclosure_date,
                 disclosure_date_estimated, disclosure_date_type, holdings_scope,
                 current_revision_id, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot_id,
                snapshot.fund_code,
                snapshot.quarter or "",
                snapshot.holding_date.isoformat(),
                snapshot.disclosure_date.isoformat(),
                1 if snapshot.disclosure_date_estimated else 0,
                snapshot.disclosure_date_type,
                snapshot.holdings_scope,
                None,
                snapshot.source,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    def _advance_head(self, snapshot: HoldingSnapshot, snapshot_id: str,
                      revision: HoldingRevision) -> bool:
        """Point the head at ``revision`` only when it is newer (QD1-F2).

        Ordering is ``(disclosure_date, revision_no, created_at)`` — the same
        order a reader uses to answer "which version is current".  Re-importing
        an older revision therefore appends to the history without moving the
        head backwards.
        """
        existing = self._head_row(snapshot_id)
        if existing is not None and existing["current_revision_id"]:
            current_key = (
                existing["disclosure_date"] or "",
                int(existing["current_revision_no"] or 0),
                existing["current_created_at"] or "",
            )
            candidate_key = (
                revision.disclosure_date.isoformat() if revision.disclosure_date else "",
                int(revision.revision_no or 0),
                (revision.created_at.isoformat(timespec="seconds")
                 if revision.created_at else ""),
            )
            if candidate_key <= current_key:
                return False
        self._write_head(snapshot, snapshot_id, revision.revision_id)
        return True

    def _latest_revision(self, fund_code: str, quarter: str):
        return self._conn.execute(
            """
            SELECT * FROM holdings_snapshot_revisions
             WHERE fund_code = ? AND quarter = ?
             ORDER BY revision_no DESC LIMIT 1
            """,
            (str(fund_code), str(quarter or "")),
        ).fetchone()

    def _record_revision(self, snapshot: HoldingSnapshot,
                         snapshot_id: str) -> HoldingRevision:
        """Append a revision when the content changed; reuse it otherwise.

        The same content with the same ``fetched_at`` hashes to the same id, so
        a retried import is idempotent (D1).  A real change to any asset, date,
        scope or provenance field produces the next ``revision_no`` for this
        (fund, quarter); the head is advanced separately via
        :meth:`_advance_head`.
        """
        digest = content_digest(
            fund_code=snapshot.fund_code, quarter=snapshot.quarter or "",
            holding_date=snapshot.holding_date,
            disclosure_date=snapshot.disclosure_date,
            disclosure_date_type=snapshot.disclosure_date_type,
            source=snapshot.source, assets=snapshot.assets,
            holdings_scope=snapshot.holdings_scope,
            disclosure_evidence=snapshot.disclosure_evidence,
            source_url=snapshot.source_url,
            source_record_id=snapshot.source_record_id)
        revision_id = revision_id_for(snapshot.fund_code, snapshot.quarter or "",
                                      digest, snapshot.fetched_at)
        existing = self._conn.execute(
            "SELECT * FROM holdings_snapshot_revisions WHERE revision_id = ?",
            (revision_id,)).fetchone()
        if existing is not None:
            return revision_from_row(existing)
        latest = self._latest_revision(snapshot.fund_code, snapshot.quarter or "")
        revision_no = int(latest["revision_no"]) + 1 if latest else 1
        revision = HoldingRevision(
            fund_code=snapshot.fund_code,
            quarter=snapshot.quarter or "",
            revision_id=revision_id,
            revision_no=revision_no,
            holding_date=snapshot.holding_date,
            disclosure_date=snapshot.disclosure_date,
            disclosure_date_type=snapshot.disclosure_date_type,
            disclosure_source=snapshot.disclosure_source,
            disclosure_confidence=snapshot.disclosure_confidence,
            disclosure_evidence=snapshot.disclosure_evidence,
            disclosure_checked_at=snapshot.disclosure_checked_at,
            source=snapshot.source,
            source_url=snapshot.source_url,
            source_record_id=snapshot.source_record_id,
            fetched_at=snapshot.fetched_at,
            available_at=snapshot.available_at,
            raw_payload_hash=(snapshot.raw_payload_hash
                              if _is_sha256(snapshot.raw_payload_hash) else ""),
            raw_payload_path=snapshot.raw_payload_path,
            holdings_scope=snapshot.holdings_scope,
            total_reported_weight=float(snapshot.total_reported_weight
                                       or snapshot.total_weight),
            assets=list(snapshot.assets),
        )
        self._insert_revision(snapshot_id, revision)
        return revision

    def _insert_revision(self, snapshot_id: str, revision: HoldingRevision) -> None:
        self._conn.execute(
            """
            INSERT INTO holdings_snapshot_revisions
                (revision_id, snapshot_id, fund_code, quarter, revision_no,
                 holding_date, disclosure_date, disclosure_date_type,
                 disclosure_source, disclosure_confidence, disclosure_evidence,
                 disclosure_checked_at, source, source_url, source_record_id,
                 fetched_at, available_at, raw_payload_hash, raw_payload_path,
                 holdings_scope, total_reported_weight, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                revision.revision_id, snapshot_id, revision.fund_code,
                revision.quarter, revision.revision_no,
                revision.holding_date.isoformat() if revision.holding_date else "",
                revision.disclosure_date.isoformat() if revision.disclosure_date else None,
                revision.disclosure_date_type,
                revision.disclosure_source or None,
                revision.disclosure_confidence,
                revision.disclosure_evidence or None,
                (revision.disclosure_checked_at.isoformat()
                 if revision.disclosure_checked_at else None),
                revision.source or None,
                revision.source_url or None,
                revision.source_record_id or None,
                revision.fetched_at.isoformat() if revision.fetched_at else None,
                revision.available_at.isoformat() if revision.available_at else None,
                revision.raw_payload_hash or None,
                revision.raw_payload_path or None,
                revision.holdings_scope,
                float(revision.total_reported_weight or 0.0),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        for asset in revision.assets:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO holdings_revision_assets
                    (revision_id, asset_id, name, ticker, identifier, weight,
                     asset_type, asset_type_source, asset_type_confidence,
                     market, currency)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    revision.revision_id, asset.asset_id, asset.name,
                    asset.ticker, asset.identifier or asset.ticker or "",
                    float(asset.weight), asset.asset_type.value,
                    asset.asset_type_source or "", asset.asset_type_confidence,
                    asset.market, asset.currency,
                ),
            )

    def save_snapshot_revision(self, revision: HoldingRevision) -> str:
        """Store one revision (creating the head row when necessary).

        A revision that is already present is a no-op for the head (QD1-F2): an
        import that replays an older version must not move
        ``current_revision_id`` backwards.
        """
        if not revision.fund_code or not revision.quarter:
            raise DatabaseError("revision 需要 fund_code 與 quarter")
        snapshot_id = snapshot_id_for(revision.fund_code, revision.quarter)
        self.upsert_fund(revision.fund_code, source=revision.source)
        head = snapshot_from_assets(revision, snapshot_id)
        with self._conn:
            self._ensure_head(head, snapshot_id)
            existing = self._conn.execute(
                "SELECT 1 FROM holdings_snapshot_revisions WHERE revision_id = ?",
                (revision.revision_id,)).fetchone()
            if existing is not None:
                return revision.revision_id
            latest = self._latest_revision(revision.fund_code, revision.quarter)
            revision.revision_no = (int(latest["revision_no"]) + 1) if latest else 1
            self._insert_revision(snapshot_id, revision)
            if self._advance_head(head, snapshot_id, revision):
                self._sync_head_holdings(snapshot_id, revision.revision_id)
        return revision.revision_id

    def load_snapshot_revisions(self, fund_code: str,
                                quarter: str | None = None) -> list[HoldingRevision]:
        sql = ("SELECT * FROM holdings_snapshot_revisions WHERE fund_code = ?")
        params = [str(fund_code).strip()]
        if quarter is not None:
            sql += " AND quarter = ?"
            params.append(str(quarter))
        sql += " ORDER BY holding_date ASC, revision_no ASC"
        out: list[HoldingRevision] = []
        for row in self._conn.execute(sql, params).fetchall():
            revision = revision_from_row(row, self._revision_assets(row["revision_id"]))
            raw_hash, raw_path, warnings = _raw_payload_fields(revision)
            revision.raw_payload_hash = raw_hash
            revision.raw_payload_path = raw_path
            revision.warnings = warnings
            out.append(revision)
        return out

    def snapshot_revision_as_of(self, fund_code: str,
                                day: date) -> HoldingRevision | None:
        """Newest revision publicly disclosed on or before ``day`` (PIT)."""
        row = self._conn.execute(
            """
            SELECT * FROM holdings_snapshot_revisions
             WHERE fund_code = ? AND disclosure_date IS NOT NULL
               AND disclosure_date <= ? AND holding_date <= ?
             ORDER BY holding_date DESC, revision_no DESC LIMIT 1
            """,
            (str(fund_code).strip(), day.isoformat(), day.isoformat()),
        ).fetchone()
        if row is None:
            return None
        revision = revision_from_row(row, self._revision_assets(row["revision_id"]))
        raw_hash, raw_path, warnings = _raw_payload_fields(revision)
        revision.raw_payload_hash = raw_hash
        revision.raw_payload_path = raw_path
        revision.warnings = warnings
        return revision

    # -- asset symbol mappings -------------------------------------------------
    def save_symbol_mapping(self, asset_id: str, provider: str,
                            provider_symbol: str, *, source: str = "manual",
                            version: str = "", status: str = "mapped") -> None:
        self._conn.execute(
            """
            INSERT INTO asset_symbol_mappings
                (asset_id, provider, provider_symbol, mapping_source,
                 mapping_version, mapping_status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(asset_id, provider) DO UPDATE SET
                provider_symbol = excluded.provider_symbol,
                mapping_source = excluded.mapping_source,
                mapping_version = excluded.mapping_version,
                mapping_status = excluded.mapping_status,
                updated_at = excluded.updated_at
            """,
            (str(asset_id), str(provider), str(provider_symbol), source,
             version, status, datetime.now().isoformat(timespec="seconds")),
        )
        self._conn.commit()

    def load_symbol_mapping(self, asset_id: str, provider: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM asset_symbol_mappings WHERE asset_id = ? AND provider = ?",
            (str(asset_id), str(provider))).fetchone()
        return dict(row) if row else None

    def list_symbol_mappings(self, provider: str = "yahoo") -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM asset_symbol_mappings WHERE provider = ? "
            "ORDER BY asset_id", (str(provider),)).fetchall()
        return [dict(row) for row in rows]

    def load_snapshots(self, fund_code: str) -> list[HoldingSnapshot]:
        rows = self._conn.execute(
            """
            SELECT * FROM holdings_snapshots
            WHERE fund_code = ?
            ORDER BY holding_date ASC
            """,
            (str(fund_code).strip(),),
        ).fetchall()
        return [self._snapshot_from_row(row) for row in rows]

    def snapshot_as_of(self, fund_code: str, day: date) -> HoldingSnapshot | None:
        """Newest snapshot disclosed on or before ``day`` (point-in-time)."""
        rows = self._conn.execute(
            """
            SELECT h.*, r.revision_no AS current_revision_no,
                   r.created_at AS current_created_at
              FROM holdings_snapshots h
              LEFT JOIN holdings_snapshot_revisions r
                     ON r.revision_id = h.current_revision_id
             WHERE h.fund_code = ? AND h.disclosure_date <= ? AND h.holding_date <= ?
             ORDER BY h.holding_date DESC, h.disclosure_date DESC,
                      COALESCE(r.revision_no, 0) DESC,
                      COALESCE(r.created_at, '') DESC
             LIMIT 1
            """,
            (str(fund_code).strip(), day.isoformat(), day.isoformat()),
        ).fetchall()
        return self._snapshot_from_row(rows[0]) if rows else None

    def _head_assets(self, snapshot_id: str) -> list[Asset]:
        rows = self._conn.execute(
            """
            SELECT a.*, h.weight, m.provider_symbol, m.mapping_status
              FROM holdings h
              JOIN assets a ON a.asset_id = h.asset_id
              LEFT JOIN asset_symbol_mappings m
                     ON m.asset_id = h.asset_id AND m.provider = ?
             WHERE h.snapshot_id = ?
             ORDER BY h.weight DESC
            """,
            (PROVIDER_YAHOO, snapshot_id),
        ).fetchall()
        return [asset_from_row(item) for item in rows]

    def _revision_assets(self, revision_id: str) -> list[sqlite3.Row]:
        return self._conn.execute(
            """
            SELECT ra.*, m.provider_symbol, m.mapping_status
              FROM holdings_revision_assets ra
              LEFT JOIN asset_symbol_mappings m
                     ON m.asset_id = ra.asset_id AND m.provider = ?
             WHERE ra.revision_id = ?
             ORDER BY ra.weight DESC, ra.asset_id ASC
            """,
            (PROVIDER_YAHOO, revision_id),
        ).fetchall()

    def _snapshot_from_row(self, row: sqlite3.Row) -> HoldingSnapshot:
        revision = None
        if row["current_revision_id"]:
            revision_row = self._conn.execute(
                "SELECT * FROM holdings_snapshot_revisions WHERE revision_id = ?",
                (row["current_revision_id"],)).fetchone()
            if revision_row is not None:
                revision = revision_from_row(
                    revision_row,
                    self._revision_assets(revision_row["revision_id"]))
        assets = (list(revision.assets) if revision is not None
                  else self._head_assets(row["snapshot_id"]))
        estimated = (bool(revision.derived_estimated) if revision is not None
                     else bool(row["disclosure_date_estimated"]))
        raw_hash, raw_path, payload_warnings = _raw_payload_fields(revision)
        return HoldingSnapshot(
            fund_code=row["fund_code"],
            assets=assets,
            quarter=row["quarter"],
            holding_date=_as_date(row["holding_date"]),
            disclosure_date=_as_date(row["disclosure_date"]),
            disclosure_date_estimated=estimated,
            disclosure_date_type=(revision.disclosure_date_type if revision is not None
                                  else row["disclosure_date_type"] or "unknown"),
            disclosure_source=(revision.disclosure_source if revision is not None else ""),
            disclosure_confidence=(revision.disclosure_confidence
                                   if revision is not None else None),
            disclosure_evidence=(revision.disclosure_evidence
                                 if revision is not None else ""),
            disclosure_checked_at=(revision.disclosure_checked_at
                                   if revision is not None else None),
            holdings_scope=(revision.holdings_scope if revision is not None
                            else row["holdings_scope"] or "unknown_scope"),
            total_reported_weight=(revision.total_reported_weight
                                   if revision is not None else 0.0),
            source=row["source"] or "",
            source_url=(revision.source_url if revision is not None else ""),
            source_record_id=(revision.source_record_id if revision is not None else ""),
            fetched_at=(revision.fetched_at if revision is not None else None),
            available_at=(revision.available_at if revision is not None else None),
            raw_payload_hash=raw_hash,
            raw_payload_path=raw_path,
            warnings=payload_warnings,
        )

    # -- market prices ---------------------------------------------------------
    def save_prices(self, series: "PriceSeries | str",
                    points: Iterable[Any] | None = None) -> int:
        # 兼容舊式 (ticker, [(date, close), …]) 呼叫（Monitor-M2 驗收腳本與
        # 既有外部腳本仍可能這樣呼叫）；新式一律傳 PriceSeries。
        if isinstance(series, str):
            series = _legacy_price_series(series, points or ())
        if not series.points:
            return 0
        with self._conn:
            revisions = self._record_price_revisions(series)
            self._conn.executemany(
                """
                INSERT INTO market_prices
                    (ticker, price_date, price_type, close, adj_close,
                     market_timestamp, available_at, availability_source, availability_note,
                     fetched_at, first_fetched_at, market, currency, source,
                     dividend, split, price_timestamp, retrieved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker, price_date, price_type) DO UPDATE SET
                    close = excluded.close,
                    adj_close = excluded.adj_close,
                    market_timestamp = COALESCE(excluded.market_timestamp,
                                                market_prices.market_timestamp),
                    available_at = COALESCE(excluded.available_at, market_prices.available_at),
                    availability_source = CASE
                        WHEN excluded.availability_source = 'unknown'
                        THEN market_prices.availability_source
                        ELSE excluded.availability_source END,
                    availability_note = COALESCE(NULLIF(excluded.availability_note, ''),
                                                 market_prices.availability_note),
                    fetched_at = COALESCE(excluded.fetched_at, market_prices.fetched_at),
                    first_fetched_at = COALESCE(market_prices.first_fetched_at,
                                                excluded.first_fetched_at),
                    market = COALESCE(NULLIF(excluded.market, ''), market_prices.market),
                    currency = COALESCE(NULLIF(excluded.currency, ''), market_prices.currency),
                    source = COALESCE(NULLIF(excluded.source, ''), market_prices.source),
                    dividend = COALESCE(excluded.dividend, market_prices.dividend),
                    split = COALESCE(excluded.split, market_prices.split),
                    -- 舊欄位同步鏡射，但不可被「沒有帶時間」的新點清空：
                    -- V2.2 讀取路徑仍然只認 price_timestamp / retrieved_at。
                    price_timestamp = COALESCE(excluded.price_timestamp,
                                               market_prices.price_timestamp),
                    retrieved_at = COALESCE(excluded.retrieved_at,
                                            market_prices.retrieved_at)
                """,
                [
                    self._price_row(series, point, revisions)
                    for point in series.points
                ],
            )
        return len(series.points)

    def _price_row(
        self,
        series: PriceSeries,
        point: PricePoint,
        revisions: dict[tuple[str, str], str],
    ) -> tuple[Any, ...]:
        """One ``market_prices`` row, with availability corrected for revisions.

        A revised number only became knowable when the re-download happened, so
        its ``available_at`` is pushed forward to ``replaced_at`` when the stored
        availability is earlier.  Pushing it back (or inheriting the original
        bar's availability) would make the corrected value visible in the past
        and quietly rewrite history for anyone replaying that date.
        """
        available = point.available_at
        replaced = revisions.get((point.price_date.isoformat(), point.available_price_type))
        if replaced is not None and available is not None:
            replaced_at = _as_dt(replaced)
            if replaced_at is not None and replaced_at > available:
                available = replaced_at
        return (
            series.ticker,
            point.price_date.isoformat(),
            # market_prices.price_type 存的是「來源提供了什麼」，不是
            # 「這次計算用了什麼」；用 price_type 別名會在計算後把
            # used 寫進來，讓同一根 K 線在不同 run 之間換 key。
            point.available_price_type,
            float(point.close),
            None if point.adj_close is None else float(point.adj_close),
            iso_utc(point.market_timestamp),
            iso_utc(available),
            point.availability_source.value,
            point.availability_note or None,
            iso_utc(point.fetched_at),
            iso_utc(point.fetched_at),
            point.market or series.market,
            point.currency or series.currency,
            point.source or series.source,
            point.dividend,
            point.split,
            # 舊欄位同步鏡射，讓 V2.2 的讀取路徑仍拿得到時間。
            iso_utc(point.market_timestamp),
            iso_utc(point.fetched_at),
        )

    def _record_price_revisions(self, series: PriceSeries, *,
                                reason: str = "") -> dict[tuple[str, str], str]:
        """Keep the superseded row when a re-download changes the observation.

        Trigger fields are ``close``, ``adj_close``, ``dividend`` and ``split``
        (a corrected corporate action changes the return just as much as a
        corrected close) plus ``market_timestamp`` when both the stored and the
        incoming value are known and differ.  Filling a previously unknown
        availability timestamp, note or source is *enrichment*, not a
        correction, so it does not create a revision row.

        Returns ``{(price_date, price_type): replaced_at}`` for the rows that were
        superseded, which :meth:`save_prices` needs to push the new value's
        ``available_at`` forward to the moment the revision happened.
        """
        revisions: dict[tuple[str, str], str] = {}
        dates = sorted({point.price_date for point in series.points})
        if not dates:
            return revisions
        rows = self._conn.execute(
            "SELECT * FROM market_prices WHERE ticker = ? AND price_date BETWEEN ? AND ?",
            (series.ticker, dates[0].isoformat(), dates[-1].isoformat()),
        ).fetchall()
        existing = {(row["price_date"], row["price_type"]): row for row in rows}
        now = iso_utc(datetime.now(timezone.utc))
        for point in series.points:
            previous = existing.get((point.price_date.isoformat(), point.available_price_type))
            if previous is None:
                continue
            # close / adj_close 直接覆寫；dividend / split 走 COALESCE。後者傳 None
            # 表示「這次沒有提供」，資料庫會保留舊值，因此要比較的是「寫入後實際
            # 生效的值」，否則會記下一筆根本沒發生的修訂。
            direct = ("close", "adj_close")
            changed = [
                name for name in direct
                if not _close_enough(previous[name], getattr(point, name))
            ]
            for name in REVISION_NUMERIC_FIELDS:
                if name in direct:
                    continue
                incoming = getattr(point, name)
                effective = previous[name] if incoming is None else incoming
                if not _close_enough(previous[name], effective):
                    changed.append(name)
            if _timestamp_corrected(previous["market_timestamp"], point.market_timestamp):
                changed.append("market_timestamp")
            if not changed:
                continue
            self._conn.execute(
                """
                INSERT INTO price_revisions
                    (ticker, price_date, price_type, close, adj_close, market_timestamp,
                     available_at, availability_source, availability_note, fetched_at,
                     first_fetched_at, market, currency, source, dividend, split,
                     replaced_at, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    previous["ticker"],
                    previous["price_date"],
                    previous["price_type"],
                    previous["close"],
                    previous["adj_close"],
                    previous["market_timestamp"],
                    previous["available_at"],
                    previous["availability_source"],
                    previous["availability_note"],
                    previous["fetched_at"],
                    previous["first_fetched_at"],
                    previous["market"],
                    previous["currency"],
                    previous["source"],
                    previous["dividend"],
                    previous["split"],
                    now,
                    self._validated_revision_reason(
                        reason, "re-download replaced the stored " + ", ".join(changed)),
                ),
            )
            revisions[(previous["price_date"], previous["price_type"])] = now
        return revisions

    def load_prices(
        self, ticker: str, start: date | None = None, end: date | None = None
    ) -> PriceSeries:
        sql = "SELECT * FROM market_prices WHERE ticker = ?"
        params: list[Any] = [str(ticker)]
        if start:
            sql += " AND price_date >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND price_date <= ?"
            params.append(end.isoformat())
        sql += " ORDER BY price_date ASC, price_type ASC"
        rows = self._conn.execute(sql, params).fetchall()
        points = [self._price_point_from_row(row) for row in rows]
        market = points[0].market if points else ""
        currency = points[0].currency if points else ""
        source = points[0].source if points else ""
        return PriceSeries.from_points(
            ticker, points, market=market, currency=currency, source=source
        )

    @staticmethod
    def _price_point_from_row(row: Any) -> PricePoint:
        """Build a :class:`PricePoint` from a ``market_prices`` row.

        Shared with :meth:`prices_as_of`, whose rows come from a union of
        ``market_prices`` and ``price_revisions`` and therefore carry every
        column of the former.
        """
        keys = row.keys()
        return PricePoint(
            price_date=_as_date(row["price_date"]),
            close=row["close"],
            adj_close=row["adj_close"],
            market_timestamp=_as_dt(
                row["market_timestamp"] if "market_timestamp" in keys
                else row["price_timestamp"]
            ),
            available_at=_as_dt(row["available_at"] if "available_at" in keys else None),
            availability_source=(
                row["availability_source"] if "availability_source" in keys
                else AvailabilitySource.UNKNOWN
            ),
            availability_note=(
                row["availability_note"] if "availability_note" in keys else ""
            ) or "",
            fetched_at=_as_dt(
                row["fetched_at"] if "fetched_at" in keys else row["retrieved_at"]
            ),
            market=row["market"] or "",
            currency=row["currency"] or "",
            available_price_type=row["price_type"],
            source=row["source"] or "",
            dividend=row["dividend"] if "dividend" in keys else None,
            split=row["split"] if "split" in keys else None,
            revision_id=(
                int(row["revision_id"] or 0) if "revision_id" in keys else 0
            ),
        )

    # -- point-in-time prices --------------------------------------------------
    def count_price_revisions(
        self, ticker: str, start: date | None = None, end: date | None = None
    ) -> int:
        """Number of superseded price rows recorded for ``ticker``."""
        sql = "SELECT COUNT(*) AS n FROM price_revisions WHERE ticker = ?"
        params: list[Any] = [str(ticker)]
        if start is not None:
            sql += " AND price_date >= ?"
            params.append(start.isoformat())
        if end is not None:
            sql += " AND price_date <= ?"
            params.append(end.isoformat())
        row = self._conn.execute(sql, params).fetchone()
        return int(row["n"])

    def prices_as_of(
        self,
        ticker: str,
        as_of: datetime,
        start: date | None = None,
        end: date | None = None,
    ) -> PriceSeries:
        """Read the price version that was public at ``as_of``.

        Every candidate must satisfy both conditions: it was published by
        ``as_of`` (``available_at <= as_of``) and, if it has since been
        superseded, it had not been replaced yet (``replaced_at > as_of``).  The
        current row has no ``replaced_at``, treated as +∞.  Without the second
        condition a re-download would rewrite what a backtest could have known
        on an old date — precisely the look-ahead this foundation exists to
        prevent.

        The two instant comparisons run in Python on timezone-aware datetimes,
        not in SQL.  ``julianday()`` is a double and near 2026 an ulp is roughly
        40 µs, so ``available_at - 1 µs`` and ``available_at`` compare equal there
        and a price would become visible before publication; string comparison is
        no better because ``iso_utc()`` trims trailing zeros (``…00Z`` sorts after
        ``…00.5Z``).  Neither can honour the contract at microsecond precision.

        The optional ``start``/``end`` window, in contrast, is a plain trading
        date, so it is pushed into both branches of the UNION: without it a
        two-year backtest read every stored year of that ticker only to discard
        the extra dates in Python.
        """
        if not isinstance(as_of, datetime):
            raise DatabaseError("prices_as_of(as_of=…) 必須是帶時區的 datetime")
        if as_of.tzinfo is None:
            raise DatabaseError("prices_as_of(as_of=…) 必須帶時區")
        moment = as_of.astimezone(timezone.utc)
        whitelist = ", ".join("?" for _ in PIT_AVAILABILITY_SOURCES)
        date_filter = ""
        date_params: list[str] = []
        if start is not None:
            date_filter += " AND price_date >= ?"
            date_params.append(start.isoformat())
        if end is not None:
            date_filter += " AND price_date <= ?"
            date_params.append(end.isoformat())
        union = f"""
            SELECT ticker, price_date, price_type, close, adj_close, market_timestamp,
                   available_at, availability_source, availability_note, fetched_at,
                   first_fetched_at, market, currency, source, dividend, split,
                   0 AS revision_id, NULL AS superseded_at
              FROM market_prices
             WHERE ticker = ?
               AND available_at IS NOT NULL
               AND availability_source IN ({whitelist}){date_filter}
            UNION ALL
            SELECT ticker, price_date, price_type, close, adj_close, market_timestamp,
                   available_at, availability_source, availability_note, fetched_at,
                   first_fetched_at, market, currency, source, dividend, split,
                   revision_id, replaced_at AS superseded_at
              FROM price_revisions
             WHERE ticker = ?
               AND available_at IS NOT NULL
               AND availability_source IN ({whitelist}){date_filter}
        """
        params: list[Any] = [
            str(ticker), *PIT_AVAILABILITY_SOURCES, *date_params,
            str(ticker), *PIT_AVAILABILITY_SOURCES, *date_params,
        ]
        rows = self._conn.execute(union, params).fetchall()

        best: dict[str, Any] = {}
        for row in rows:
            available = _as_dt(row["available_at"])
            if available is None or available > moment:
                continue
            superseded = _as_dt(row["superseded_at"])
            if superseded is not None and superseded <= moment:
                continue
            key = row["price_date"]
            current = best.get(key)
            if current is None or self._pit_preference(row) >= self._pit_preference(current):
                best[key] = row
        points = [
            self._price_point_from_row(best[key]) for key in sorted(best)
        ]
        market = points[0].market if points else ""
        currency = points[0].currency if points else ""
        source = points[0].source if points else ""
        return PriceSeries.from_points(
            ticker, points, market=market, currency=currency, source=source
        )

    @staticmethod
    def _pit_preference(row: Any) -> tuple[datetime, int, int, int, str]:
        """Order two visible versions of the same date.

        Delegates to :func:`fa.data.price_canonical.version_key`, the same pure
        rule the price pipeline uses to choose the canonical version of a trading
        date.  Later availability wins (fresher evidence at that instant); on a
        tie prefer ``adj_close``, then the richer price type, then a revision row,
        and finally the type name so the order never depends on row order.

        The availability instant is parsed before comparing: stored ISO strings
        differ in fractional precision (``iso_utc()`` trims zeros), so comparing
        the raw text would misorder ``…00Z`` against ``…00.5Z``.
        """
        return version_key(
            _as_dt(row["available_at"]),
            row["adj_close"],
            row["price_type"],
            bool(row["revision_id"]),
        )

    # -- FX --------------------------------------------------------------------
    def save_fx(self, series: FxSeries) -> int:
        """Upsert an FX series and ledger the versions it replaces.

        Returns the number of rows written (the V2.2 contract is unchanged).
        A row only becomes a *revision* when that trading date already exists
        and the vendor now reports a materially different number; a first
        write, an identical re-download, or filling in an availability time
        that was unknown before is enrichment.  A date the vendor stops
        reporting is never deleted, and a bar without time information is
        stored as-is rather than being given an invented timestamp.
        """
        if not series.points:
            return 0
        base = str(series.base_currency or "").strip().upper()
        if not base:
            raise DatabaseError(
                f"FX 序列 {series.currency} 未聲明 base_currency；"
                "匯率方向必須由來源明確聲明（本專案只接受 CNY 基準），不可預設")
        if base != "CNY":
            raise DatabaseError(
                f"FX 序列 {series.currency} 的 base_currency 為 {base}；"
                "本專案只儲存 CNY 基準（FX = CNY per 1 單位外幣），"
                "其他方向會被讀成反向報酬")
        replaced_at = datetime.now(timezone.utc)
        with self._conn:
            self._record_fx_revisions(series, replaced_at=replaced_at)
            self._conn.executemany(
                """
                INSERT INTO fx_rates
                    (currency, rate_date, rate, source, retrieved_at, base_currency,
                     market_timestamp, available_at, availability_source,
                     availability_note, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(currency, rate_date) DO UPDATE SET
                    rate = excluded.rate,
                    source = excluded.source,
                    retrieved_at = excluded.retrieved_at,
                    base_currency = excluded.base_currency,
                    market_timestamp = COALESCE(excluded.market_timestamp,
                                                fx_rates.market_timestamp),
                    available_at = COALESCE(excluded.available_at, fx_rates.available_at),
                    availability_source = CASE
                        WHEN excluded.availability_source = 'unknown'
                        THEN fx_rates.availability_source
                        ELSE excluded.availability_source END,
                    availability_note = COALESCE(NULLIF(excluded.availability_note, ''),
                                                 fx_rates.availability_note),
                    fetched_at = COALESCE(excluded.fetched_at, fx_rates.fetched_at)
                """,
                [
                    (
                        series.currency,
                        point.price_date.isoformat(),
                        float(point.value),
                        point.source or series.source,
                        iso_utc(point.fetched_at),
                        base,
                        iso_utc(point.market_timestamp),
                        iso_utc(point.available_at),
                        point.availability_source.value,
                        point.availability_note or None,
                        iso_utc(point.fetched_at),
                    )
                    for point in series.points
                ],
            )
        return len(series.points)

    def _record_fx_revisions(self, series: FxSeries, *, replaced_at: datetime,
                             reason: str = "") -> int:
        """Copy superseded FX rows into ``fx_revisions`` before they are overwritten.

        The copy is of the **stored** row — its own rate and its own
        ``market_timestamp`` / ``available_at`` / ``availability_source`` /
        ``source`` / ``fetched_at`` — never of the incoming bar: the whole point
        of the ledger is to preserve what the previous observation claimed.
        """
        dates = sorted({point.price_date for point in series.points})
        rows = self._conn.execute(
            "SELECT * FROM fx_rates WHERE currency = ? AND rate_date BETWEEN ? AND ?",
            (series.currency, dates[0].isoformat(), dates[-1].isoformat()),
        ).fetchall()
        stored = {row["rate_date"]: row for row in rows}
        written = 0
        for point in series.points:
            row = stored.get(point.price_date.isoformat())
            if row is None:
                continue
            changed = _fx_revision_fields(row, point)
            if not changed:
                continue
            keys = row.keys()
            self._conn.execute(
                """
                INSERT INTO fx_revisions
                    (currency, rate_date, rate, base_currency, market_timestamp,
                     available_at, availability_source, source, fetched_at,
                     replaced_at, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["currency"],
                    row["rate_date"],
                    row["rate"],
                    (row["base_currency"] or "CNY")
                    if "base_currency" in keys else "CNY",
                    row["market_timestamp"] if "market_timestamp" in keys else None,
                    row["available_at"] if "available_at" in keys else None,
                    (row["availability_source"] or "unknown")
                    if "availability_source" in keys else "unknown",
                    row["source"],
                    (row["fetched_at"] or row["retrieved_at"])
                    if "fetched_at" in keys else row["retrieved_at"],
                    iso_utc(replaced_at),
                    self._validated_revision_reason(
                        reason, "fx revision replaced " + ", ".join(changed)),
                ),
            )
            written += 1
        return written

    def price_revision_summary(self) -> dict:
        """Counts of stored price revisions by reason and ticker (D2-10)."""
        rows = self._conn.execute(
            "SELECT ticker, reason, COUNT(*) AS n FROM price_revisions "
            "GROUP BY ticker, reason").fetchall()
        return _summarise_revisions(rows, key_column="ticker")

    def fx_revision_summary(self) -> dict:
        """Counts of stored FX revisions by reason and key (D2-10)."""
        rows = self._conn.execute(
            "SELECT currency AS ticker, reason, COUNT(*) AS n FROM fx_revisions "
            "GROUP BY currency, reason").fetchall()
        return _summarise_revisions(rows, key_column="ticker")

    @staticmethod
    def _fx_point_from_row(row: Any) -> PricePoint:
        """Rebuild one FX bar, keeping every time field the row carries."""
        keys = row.keys()
        fetched = row["fetched_at"] if "fetched_at" in keys else None
        return PricePoint(
            price_date=_as_date(row["rate_date"]),
            close=row["rate"],
            market="FX",
            currency="CNY",
            available_price_type="fx_close",
            used_price_type="fx_close",
            source=row["source"] or "",
            market_timestamp=_as_dt(
                row["market_timestamp"] if "market_timestamp" in keys else None
            ),
            available_at=_as_dt(
                row["available_at"] if "available_at" in keys else None
            ),
            availability_source=(
                row["availability_source"] if "availability_source" in keys
                else AvailabilitySource.UNKNOWN
            ),
            availability_note=(
                row["availability_note"] if "availability_note" in keys else ""
            ) or "",
            fetched_at=_as_dt(fetched or row["retrieved_at"]),
        )

    @staticmethod
    def _fx_base_of(rows: list[Any]) -> str:
        if rows and "base_currency" in rows[0].keys() and rows[0]["base_currency"]:
            return rows[0]["base_currency"]
        # fx_rates 只存 CNY 基準（FX_TICKERS 的約定），所以基準是明確的，不是預設值。
        return "CNY"

    def load_fx(self, currency: str, start: date | None = None, end: date | None = None) -> FxSeries:
        sql = "SELECT * FROM fx_rates WHERE currency = ?"
        params: list[Any] = [str(currency).upper()]
        if start:
            sql += " AND rate_date >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND rate_date <= ?"
            params.append(end.isoformat())
        sql += " ORDER BY rate_date ASC"
        rows = self._conn.execute(sql, params).fetchall()
        points = [self._fx_point_from_row(row) for row in rows]
        return FxSeries(currency=str(currency).upper(), points=points,
                        base_currency=self._fx_base_of(rows), source="database")

    def fx_as_of(
        self,
        currency: str,
        as_of: datetime,
        start: date | None = None,
        end: date | None = None,
    ) -> FxSeries:
        """Point-in-time FX series: only rates that were public at ``as_of``.

        The visibility gate is ``available_at`` alone — *when the number became
        knowable* — never the calendar date the caller happens to have in its
        own timezone.  Filtering on ``rate_date <= as_of.date()`` used to drop
        rows that were already public whenever the caller's local date sat one
        day behind London (e.g. ``2026-11-16T23:30-08:00`` is
        ``2026-11-17T07:30Z``, after a ``2026-11-17`` bar became available at
        ``00:30Z``).  ``rate_date`` is a London trading date, so comparing it to
        the caller's local date was never a valid PIT rule.

        ``start`` / ``end`` stay available as an explicit window on the trading
        date when the caller asks for one; they are not a visibility rule.

        A row is visible only when it carries a real publication instant from
        one of the four-state model's *usable* sources (whitelist, not "any
        string except unknown").  Legacy rows without availability information
        stay readable through :meth:`load_fx` (V2.2 behaviour) but are
        deliberately invisible here — an FX rate whose availability nobody
        recorded cannot be used to prove a backtest.
        """
        if not isinstance(as_of, datetime):
            raise DatabaseError(
                "fx_as_of 的 as_of 必須是 datetime；只給日期無法判斷當天稍晚的公告")
        if as_of.tzinfo is None:
            raise DatabaseError(
                "fx_as_of 的 as_of 必須帶時區（naive datetime 無法與 available_at 比較）")
        code = str(currency or "").strip().upper()
        if not code:
            raise DatabaseError("fx_as_of 需要貨幣代碼")
        placeholders = ", ".join("?" for _ in PIT_AVAILABILITY_SOURCES)
        sql = (
            "SELECT * FROM fx_rates WHERE currency = ?"
            " AND available_at IS NOT NULL"
            f" AND availability_source IN ({placeholders})"
            # julianday() 會解析 ISO 文字裡的時區與小數秒；字串比較會在
            # "…00Z" 與 "…00.5Z" 這種情況下排錯順序。
            " AND julianday(available_at) <= julianday(?)"
        )
        params: list[Any] = [code, *PIT_AVAILABILITY_SOURCES, iso_utc(as_of)]
        if start:
            sql += " AND rate_date >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND rate_date <= ?"
            params.append(end.isoformat())
        sql += " ORDER BY rate_date ASC"
        rows = self._conn.execute(sql, params).fetchall()
        points = [self._fx_point_from_row(row) for row in rows]
        return FxSeries(currency=code, points=points,
                        base_currency=self._fx_base_of(rows), source="database")

    def count_fx_revisions(
        self, currency: str, start: date | None = None, end: date | None = None
    ) -> int:
        sql = "SELECT COUNT(*) AS n FROM fx_revisions WHERE currency = ?"
        params: list[Any] = [str(currency).upper()]
        if start:
            sql += " AND rate_date >= ?"
            params.append(start.isoformat())
        if end:
            sql += " AND rate_date <= ?"
            params.append(end.isoformat())
        row = self._conn.execute(sql, params).fetchone()
        return int(row["n"]) if row else 0

    def last_fx_date(self, currency: str) -> date | None:
        row = self._conn.execute(
            "SELECT MAX(rate_date) AS day FROM fx_rates WHERE currency = ?",
            (str(currency).upper(),),
        ).fetchone()
        return _as_date(row["day"]) if row else None

    # -- official NAV ----------------------------------------------------------
    def save_official_nav(
        self, fund_code: str, rows: Iterable[tuple[date, float]], source: str = "eastmoney"
    ) -> int:
        payload = [
            (str(fund_code).strip(), day.isoformat(), float(nav), source)
            for day, nav in rows
        ]
        if not payload:
            return 0
        self.upsert_fund(fund_code, source=source)
        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO official_nav (fund_code, nav_date, nav, source)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(fund_code, nav_date) DO UPDATE SET
                    nav = excluded.nav, source = excluded.source
                """,
                payload,
            )
        return len(payload)

    def load_official_nav(self, fund_code: str) -> list[tuple[date, float]]:
        rows = self._conn.execute(
            "SELECT nav_date, nav FROM official_nav WHERE fund_code = ? ORDER BY nav_date ASC",
            (str(fund_code).strip(),),
        ).fetchall()
        return [(_as_date(row["nav_date"]), row["nav"]) for row in rows]

    def nav_on_or_before(self, fund_code: str, day: date) -> tuple[date, float] | None:
        # nav_date 可能是 "YYYY-MM-DD" 或 "YYYY-MM-DDT00:00:00"（importer 寫入
        # str(datetime)）；直接比字串會把當日的時間戳判成「大於當日」，因此在
        # SQL 端統一取前 10 碼比較，查詢日當天必須被包含。
        row = self._conn.execute(
            """
            SELECT nav_date, nav FROM official_nav
            WHERE fund_code = ? AND substr(nav_date, 1, 10) <= ?
            ORDER BY substr(nav_date, 1, 10) DESC, nav_date DESC LIMIT 1
            """,
            (str(fund_code).strip(), day.isoformat()),
        ).fetchone()
        if not row:
            return None
        return _as_date(row["nav_date"]), row["nav"]

    # -- estimation runs -------------------------------------------------------
    def save_estimation(
        self,
        run: EstimationRun,
        inputs: dict[str, Any],
        result: EstimationResult,
    ) -> str:
        if result.run_id != run.run_id:
            raise DatabaseError("result.run_id 與 run.run_id 不一致")
        existing = self._conn.execute(
            "SELECT 1 FROM estimation_runs WHERE run_id = ?", (run.run_id,)
        ).fetchone()
        if existing:
            raise DuplicateRunError(f"估算 {run.run_id} 已存在，歷史紀錄不可覆蓋")
        self.upsert_fund(run.fund_code, source=run.holdings_source or "estimate")
        run_row = run.to_row()
        result_row = result.to_row()
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO estimation_runs
                        (run_id, fund_code, mode, model_version, trade_date, target_nav_date,
                         base_nav_date, as_of, created_at, holdings_snapshot_id, look_ahead_safe,
                         look_ahead_status, timezone, cutoff, holdings_source, holdings_quarter)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run.run_id,
                        run.fund_code,
                        run.mode,
                        run.model_version,
                        run.trade_date.isoformat(),
                        run.target_nav_date.isoformat(),
                        run.base_nav_date.isoformat() if run.base_nav_date else None,
                        run.as_of.isoformat() if run.as_of else None,
                        run.created_at.isoformat(timespec="seconds"),
                        None,
                        1 if run.look_ahead_safe else 0,
                        run.look_ahead_status.value,
                        run.timezone,
                        run.cutoff,
                        run.holdings_source,
                        run.holdings_quarter,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO estimation_inputs (run_id, payload_json) VALUES (?, ?)",
                    (run.run_id, dumps(inputs)),
                )
                self._conn.execute(
                    """
                    INSERT INTO estimation_results
                        (run_id, status, base_nav, estimated_nav, estimated_return,
                         coverage_ratio, uncovered_weight, local_contribution, fx_contribution,
                         data_quality, quality_score, message, warnings_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result.run_id,
                        result.status.value,
                        result.base_nav,
                        result.estimated_nav,
                        result.estimated_return,
                        result.coverage_ratio,
                        result.uncovered_weight,
                        result.local_contribution,
                        result.fx_contribution,
                        result.data_quality,
                        result.quality_score,
                        result.message,
                        dumps(result.warnings),
                    ),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入估算紀錄失敗: {exc}") from exc
        return run.run_id

    def load_estimation(self, run_id: str) -> dict | None:
        row = self._conn.execute(
            """
            SELECT r.*, s.status AS status, s.base_nav, s.estimated_nav,
                   s.estimated_return, s.coverage_ratio, s.uncovered_weight,
                   s.local_contribution, s.fx_contribution, s.data_quality,
                   s.quality_score, s.message, s.warnings_json
            FROM estimation_runs r
            LEFT JOIN estimation_results s ON s.run_id = r.run_id
            WHERE r.run_id = ?
            """,
            (run_id,),
        ).fetchone()
        if not row:
            return None
        payload = dict(row)
        payload["warnings"] = loads(payload.pop("warnings_json") or "[]")
        return payload

    def estimation_inputs(self, run_id: str) -> dict:
        row = self._conn.execute(
            "SELECT payload_json FROM estimation_inputs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if not row:
            return {}
        return loads(row["payload_json"])

    def list_estimations(self, fund_code: str | None = None, limit: int = 50) -> list[dict]:
        sql = """
            SELECT r.run_id, r.fund_code, r.target_nav_date, r.base_nav_date, r.created_at,
                   r.model_version, s.status, s.estimated_nav, s.estimated_return,
                   s.coverage_ratio, s.data_quality
            FROM estimation_runs r
            LEFT JOIN estimation_results s ON s.run_id = r.run_id
        """
        params: list[Any] = []
        if fund_code:
            sql += " WHERE r.fund_code = ?"
            params.append(str(fund_code).strip())
        sql += " ORDER BY r.target_nav_date DESC, r.created_at DESC LIMIT ?"
        params.append(int(limit))
        return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    # -- backtests -------------------------------------------------------------
    def save_backtest_results(
        self, run_id: str, metrics_by_group: dict[str, dict[str, Any]]
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        payload = [
            (
                run_id,
                str(group),
                int(metrics.get("n") or 0),
                metrics.get("mae"),
                metrics.get("rmse"),
                metrics.get("mean_error"),
                metrics.get("max_abs_error"),
                now,
            )
            for group, metrics in metrics_by_group.items()
        ]
        if not payload:
            return 0
        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO backtest_results
                    (run_id, group_key, n, mae, rmse, mean_error, max_abs_error, computed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, group_key) DO UPDATE SET
                    n = excluded.n, mae = excluded.mae, rmse = excluded.rmse,
                    mean_error = excluded.mean_error, max_abs_error = excluded.max_abs_error,
                    computed_at = excluded.computed_at
                """,
                payload,
            )
        return len(payload)

    def load_backtest_results(self, run_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM backtest_results WHERE run_id = ? ORDER BY group_key", (run_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    # -- V2.3.2 strategy backtests (Stage D, Migration 004) --------------------
    def price_metadata(self, ticker: str) -> tuple[str, str] | None:
        """``(market, currency)`` declared by the stored rows for ``ticker``.

        Used for instruments the strategy does not hold (the benchmark),
        whose venue and currency must come from stored metadata rather than
        from the ticker's shape.  ``None`` means no row at all.
        """
        code = str(ticker or "").strip().upper()
        if not code:
            return None
        rows = self._conn.execute(
            "SELECT market, currency FROM market_prices WHERE ticker = ? "
            "ORDER BY price_date DESC LIMIT 10", (code,)).fetchall()
        for row in rows:
            market = str(row["market"] or "").strip()
            currency = str(row["currency"] or "").strip()
            if market or currency:
                return market, currency
        return None

    def price_history_counts(
        self,
        ticker: str,
        start: date | None = None,
        end: date | None = None,
    ) -> dict[str, Any]:
        """How much price history ``ticker`` holds, and when it was published.

        Read-only and *not* PIT filtered: the momentum preflight needs to tell
        "the database never held 2023 prices" apart from "it does, but they were
        not public at the decision instant" (F1-1).  A backtest never uses this
        to price anything — it only labels the failure.

        Returns ``rows`` (all stored versions in the date window),
        ``first_price_date``, ``first_available_at`` (earliest verified
        availability instant, or ``None`` when every row is still ``unknown``),
        ``markets`` and ``currencies`` as sorted distinct lists.
        """
        filters = ["ticker = ?"]
        params: list[Any] = [str(ticker or "").strip().upper()]
        if start is not None:
            filters.append("price_date >= ?")
            params.append(start.isoformat())
        if end is not None:
            filters.append("price_date <= ?")
            params.append(end.isoformat())
        where = " AND ".join(filters)
        row = self._conn.execute(
            f"SELECT COUNT(*) AS rows, MIN(price_date) AS first_date "
            f"FROM market_prices WHERE {where}", params).fetchone()
        first_available = None
        for candidate in self._conn.execute(
            "SELECT available_at FROM market_prices "
            f"WHERE {where} AND available_at IS NOT NULL "
            "ORDER BY available_at LIMIT 1", params).fetchall():
            first_available = _as_dt(candidate["available_at"])
            if first_available is not None:
                break
        markets = [str(item["market"]) for item in self._conn.execute(
            f"SELECT DISTINCT market FROM market_prices WHERE {where} "
            "AND market IS NOT NULL AND market <> '' ORDER BY market", params)]
        currencies = [str(item["currency"]) for item in self._conn.execute(
            f"SELECT DISTINCT currency FROM market_prices WHERE {where} "
            "AND currency IS NOT NULL AND currency <> '' ORDER BY currency", params)]
        first_date = row["first_date"] if row is not None else None
        return {
            "ticker": params[0],
            "rows": int(row["rows"]) if row is not None else 0,
            "first_price_date": (
                date.fromisoformat(str(first_date)) if first_date else None
            ),
            "first_available_at": first_available,
            "markets": markets,
            "currencies": currencies,
        }

    def price_date_range(
        self, ticker: str, *, market: str | None = None
    ) -> tuple[date | None, date | None]:
        """First and last stored price date for ``ticker`` (no PIT filter).

        Read-only; used by the pre-run coverage warning, never to price a
        backtest.  ``market`` restricts the check to one venue: a ticker stored
        in two venues must not inherit the other venue's coverage.  ``None`` on
        both sides means the ticker has no rows at all.
        """
        sql = (
            "SELECT MIN(price_date) AS first_date, MAX(price_date) AS last_date "
            "FROM market_prices WHERE ticker = ?")
        params: list[str] = [str(ticker or "").strip().upper()]
        if market:
            sql += " AND market = ?"
            params.append(str(market).strip().upper())
        row = self._conn.execute(sql, tuple(params)).fetchone()
        return _range_pair(row)

    def fx_date_range(self, currency: str) -> tuple[date | None, date | None]:
        """First and last stored FX date for ``currency`` (no PIT filter)."""
        row = self._conn.execute(
            "SELECT MIN(rate_date) AS first_date, MAX(rate_date) AS last_date "
            "FROM fx_rates WHERE currency = ?",
            (str(currency or "").strip().upper(),)).fetchone()
        return _range_pair(row)

    def save_backtest_run(self, run: Any) -> None:
        """Persist one strategy backtest and all of its rows atomically.

        The run, its metrics, every trade and every equity point are written in
        a single transaction: a failure leaves no partially stored run, which is
        what lets :func:`fa.backtesting.runner.run_backtest` claim idempotency
        (spec §4.4 / §8).
        """
        from fa.backtesting.models import BacktestRun

        if not isinstance(run, BacktestRun):
            raise DatabaseError(f"save_backtest_run 需要 BacktestRun: {run!r}")
        metrics = run.metrics.as_dict()
        trade_rows = [
            (
                run.run_id,
                index,
                trade.session.isoformat(),
                trade.ticker,
                trade.side,
                float(trade.quantity),
                float(trade.price_local),
                trade.price_source or "",
                None if trade.fx_rate is None else float(trade.fx_rate),
                trade.fx_source,
                float(trade.gross_base),
                float(trade.commission_base),
                float(trade.slippage_base),
                float(trade.fx_spread_base),
                float(trade.net_base),
                trade.reason,
            )
            for index, trade in enumerate(run.trades)
        ]
        equity_rows = [
            (
                run.run_id,
                point.session.isoformat(),
                float(point.cash_base),
                float(point.holdings_base),
                float(point.total_base),
                float(point.exposure),
                point.benchmark_base,
                point.drawdown,
            )
            for point in run.equity_curve
        ]
        # F2: diagnostics are stored next to the run they explain.  An event is
        # an output, never an input, so nothing here reaches the fingerprint.
        rebalance_rows = [
            (
                run.run_id,
                index,
                event.session.isoformat(),
                None if event.execution_session is None
                else event.execution_session.isoformat(),
                event.status,
                None if event.decision_instant is None
                else iso_utc(event.decision_instant),
                event.equity_base,
                event.cash_base,
                event.drift,
                json.dumps(dict(event.target_weights), ensure_ascii=False,
                           sort_keys=True),
                int(event.orders_attempted),
                int(event.orders_executed),
                int(event.orders_skipped),
                event.note,
            )
            for index, event in enumerate(run.rebalances)
        ]
        order_rows = [
            (
                run.run_id,
                index,
                event.session.isoformat(),
                event.ticker,
                event.side,
                event.status,
                event.target_weight,
                event.target_value_base,
                event.delta_value_base,
                event.requested_quantity,
                float(event.executed_quantity),
                event.price_local,
                event.price_source,
                event.fx_rate,
                event.fx_source,
                float(event.gross_base),
                float(event.costs_base),
                event.note,
            )
            for index, event in enumerate(run.orders)
        ]
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO strategy_backtest_runs
                        (run_id, spec_id, model_version, start_date, end_date,
                         base_currency, universe_json, spec_json, costs_json,
                         data_fingerprint, look_ahead_status, created_at,
                         anomalies_json, strategy_version_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run.run_id,
                        run.spec_id,
                        run.model_version,
                        run.start.isoformat(),
                        run.end.isoformat(),
                        run.base_currency,
                        run.universe_json,
                        run.spec_json,
                        run.costs_json,
                        run.data_fingerprint,
                        run.look_ahead_status,
                        iso_utc(run.created_at),
                        json.dumps(list(run.anomalies), ensure_ascii=False),
                        getattr(run, "strategy_version_id", None),
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO strategy_backtest_metrics
                        (run_id, sessions, cagr, annualised_vol, sharpe, sortino,
                         max_drawdown, calmar, turnover, hit_rate, exposure,
                         cost_drag, trades, total_costs_base)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run.run_id,
                        int(metrics["sessions"]),
                        metrics["cagr"],
                        metrics["annualised_vol"],
                        metrics["sharpe"],
                        metrics["sortino"],
                        metrics["max_drawdown"],
                        metrics["calmar"],
                        metrics["turnover"],
                        metrics["hit_rate"],
                        metrics["exposure"],
                        metrics["cost_drag"],
                        int(metrics["trades"]),
                        float(metrics["total_costs_base"]),
                    ),
                )
                if trade_rows:
                    self._conn.executemany(
                        """
                        INSERT INTO strategy_backtest_trades
                            (run_id, seq, session, ticker, side, quantity,
                             price_local, price_source, fx_rate, fx_source,
                             gross_base, commission_base, slippage_base,
                             fx_spread_base, net_base, reason)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        trade_rows,
                    )
                self._conn.executemany(
                    """
                    INSERT INTO strategy_backtest_equity
                        (run_id, session, cash_base, holdings_base, total_base,
                         exposure, benchmark_base, drawdown)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    equity_rows,
                )
                if rebalance_rows:
                    self._conn.executemany(
                        """
                        INSERT INTO strategy_backtest_rebalances
                            (run_id, seq, session, execution_session, status,
                             decision_instant, equity_base, cash_base, drift,
                             target_weights_json, orders_attempted,
                             orders_executed, orders_skipped, note)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rebalance_rows,
                    )
                if order_rows:
                    self._conn.executemany(
                        """
                        INSERT INTO strategy_backtest_orders
                            (run_id, seq, session, ticker, side, status,
                             target_weight, target_value_base, delta_value_base,
                             requested_quantity, executed_quantity, price_local,
                             price_source, fx_rate, fx_source, gross_base,
                             costs_base, note)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        order_rows,
                    )
                # F3: the quality summary joins the same transaction.  A failure
                # here therefore rolls the whole run back, exactly like a trade
                # row failure (F3-A16), so a stored run always carries its own
                # diagnosis when one was computed.
                if run.quality is not None:
                    quality = run.quality
                    self._conn.execute(
                        """
                        INSERT INTO strategy_backtest_quality
                            (run_id, grade, score, price_coverage, fx_coverage,
                             momentum_coverage, report_json, computed_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run.run_id,
                            quality.grade,
                            float(quality.score),
                            float(quality.price_coverage),
                            None if quality.fx_coverage is None
                            else float(quality.fx_coverage),
                            None if quality.momentum_coverage is None
                            else float(quality.momentum_coverage),
                            json.dumps(quality.to_dict(), ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":")),
                            iso_utc(run.created_at),
                        ),
                    )
        except sqlite3.IntegrityError as exc:
            raise DuplicateRunError(
                f"回測 {run.run_id} 已存在，不可覆寫: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入回測 {run.run_id} 失敗: {exc}") from exc

    def load_backtest_run(self, run_id: str) -> Any:
        """Rebuild a stored backtest, or ``None`` when it was never written."""
        from fa.backtesting.models import (
            BacktestMetrics,
            BacktestRun,
            EquityPoint,
            OrderEvent,
            RebalanceEvent,
            Trade,
        )

        row = self._conn.execute(
            """
            SELECT r.*, m.sessions, m.cagr, m.annualised_vol, m.sharpe, m.sortino,
                   m.max_drawdown, m.calmar, m.turnover, m.hit_rate, m.exposure,
                   m.cost_drag, m.trades AS metrics_trades, m.total_costs_base
            FROM strategy_backtest_runs r
            LEFT JOIN strategy_backtest_metrics m ON m.run_id = r.run_id
            WHERE r.run_id = ?
            """,
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        trade_rows = self._conn.execute(
            """
            SELECT * FROM strategy_backtest_trades
            WHERE run_id = ? ORDER BY seq
            """,
            (run_id,),
        ).fetchall()
        equity_rows = self._conn.execute(
            """
            SELECT * FROM strategy_backtest_equity
            WHERE run_id = ? ORDER BY session
            """,
            (run_id,),
        ).fetchall()
        metrics = BacktestMetrics(
            sessions=int(row["sessions"] or 0),
            trades=int(row["metrics_trades"] or 0),
            cagr=row["cagr"],
            annualised_vol=row["annualised_vol"],
            sharpe=row["sharpe"],
            sortino=row["sortino"],
            max_drawdown=row["max_drawdown"],
            calmar=row["calmar"],
            turnover=row["turnover"],
            hit_rate=row["hit_rate"],
            exposure=row["exposure"],
            cost_drag=row["cost_drag"],
            total_costs_base=float(row["total_costs_base"] or 0.0),
        )
        trades = tuple(
            Trade(
                session=_as_date(item["session"]),
                ticker=item["ticker"],
                side=item["side"],
                quantity=float(item["quantity"]),
                price_local=float(item["price_local"]),
                price_source=item["price_source"] or "",
                fx_rate=None if item["fx_rate"] is None else float(item["fx_rate"]),
                fx_source=item["fx_source"],
                gross_base=float(item["gross_base"]),
                commission_base=float(item["commission_base"]),
                slippage_base=float(item["slippage_base"]),
                fx_spread_base=float(item["fx_spread_base"]),
                net_base=float(item["net_base"]),
                reason=item["reason"] or "",
            )
            for item in trade_rows
        )
        equity_curve = tuple(
            EquityPoint(
                session=_as_date(item["session"]),
                cash_base=float(item["cash_base"]),
                holdings_base=float(item["holdings_base"]),
                total_base=float(item["total_base"]),
                exposure=float(item["exposure"]),
                benchmark_base=item["benchmark_base"],
                drawdown=item["drawdown"],
            )
            for item in equity_rows
        )
        rebalance_rows = self._conn.execute(
            """
            SELECT * FROM strategy_backtest_rebalances
            WHERE run_id = ? ORDER BY seq
            """,
            (run_id,),
        ).fetchall()
        order_rows = self._conn.execute(
            """
            SELECT * FROM strategy_backtest_orders
            WHERE run_id = ? ORDER BY seq
            """,
            (run_id,),
        ).fetchall()
        rebalances = tuple(
            RebalanceEvent(
                session=_as_date(item["session"]),
                status=item["status"],
                execution_session=(None if item["execution_session"] is None
                                   else _as_date(item["execution_session"])),
                decision_instant=(None if item["decision_instant"] is None
                                  else _as_dt(item["decision_instant"])),
                equity_base=item["equity_base"],
                cash_base=item["cash_base"],
                drift=item["drift"],
                target_weights=json.loads(item["target_weights_json"] or "{}"),
                orders_attempted=int(item["orders_attempted"] or 0),
                orders_executed=int(item["orders_executed"] or 0),
                orders_skipped=int(item["orders_skipped"] or 0),
                note=item["note"] or "",
            )
            for item in rebalance_rows
        )
        orders = tuple(
            OrderEvent(
                session=_as_date(item["session"]),
                ticker=item["ticker"],
                side=item["side"] or "",
                status=item["status"],
                target_weight=item["target_weight"],
                target_value_base=item["target_value_base"],
                delta_value_base=item["delta_value_base"],
                requested_quantity=item["requested_quantity"],
                executed_quantity=float(item["executed_quantity"] or 0.0),
                price_local=item["price_local"],
                price_source=item["price_source"],
                fx_rate=item["fx_rate"],
                fx_source=item["fx_source"],
                gross_base=float(item["gross_base"] or 0.0),
                costs_base=float(item["costs_base"] or 0.0),
                note=item["note"] or "",
            )
            for item in order_rows
        )
        created_at = _as_dt(row["created_at"])
        if created_at is None:
            raise DatabaseError(f"回測 {run_id} 的 created_at 無法解析")
        quality = self._load_backtest_quality(run_id)
        return BacktestRun(
            run_id=row["run_id"],
            spec_id=row["spec_id"],
            model_version=row["model_version"],
            start=_as_date(row["start_date"]),
            end=_as_date(row["end_date"]),
            base_currency=row["base_currency"] or "CNY",
            universe_json=row["universe_json"],
            spec_json=row["spec_json"],
            costs_json=row["costs_json"],
            data_fingerprint=row["data_fingerprint"],
            look_ahead_status=row["look_ahead_status"] or "unknown",
            created_at=created_at,
            metrics=metrics,
            trades=trades,
            equity_curve=equity_curve,
            anomalies=tuple(json.loads(row["anomalies_json"] or "[]")),
            rebalances=rebalances,
            orders=orders,
            quality=quality,
            strategy_version_id=row["strategy_version_id"],
        )

    def _load_backtest_quality(self, run_id: str) -> Any:
        """Rebuild the stored quality report, or ``None`` for a pre-F3 run.

        A missing row is normal (F3 §4.2): the report is a diagnosis added in
        Stage F3, and old runs must load exactly as before rather than fail or be
        given a guessed summary.
        """
        from fa.backtesting.models import DataQualityReport

        row = self._conn.execute(
            """
            SELECT report_json FROM strategy_backtest_quality
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        if row is None or not row["report_json"]:
            return None
        try:
            payload = json.loads(row["report_json"])
        except (TypeError, ValueError) as exc:
            raise DatabaseError(
                f"回測 {run_id} 的資料品質紀錄無法解析: {exc}") from exc
        return DataQualityReport.from_dict(payload)

    def count_backtest_runs(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM strategy_backtest_runs").fetchone()
        return int(row["n"] if row else 0)

    def list_backtest_runs(self, spec_id: str | None = None,
                           limit: int = 50) -> list[dict]:
        """Read-only summary rows, newest first, for history browsing.

        Only the four tables written by Migration 004 are read, and only
        with bound parameters: the numbers in ``strategy_backtest_metrics``
        were computed by the runner and are reported as stored, never
        recomputed here.  Ordering is ``created_at DESC, run_id DESC`` so a
        re-run of the same strategy sorts before its original, while a
        second call with the same arguments is idempotent.
        """
        try:
            size = int(limit)
        except (TypeError, ValueError) as exc:
            raise DatabaseError(f"limit 必須是整數: {limit!r}") from exc
        if isinstance(limit, bool):
            raise DatabaseError(f"limit 必須是整數: {limit!r}")
        size = max(1, min(size, 200))
        sql = [
            "SELECT r.run_id, r.spec_id, r.model_version, r.start_date,",
            "       r.end_date, r.base_currency, r.created_at,",
            "       r.look_ahead_status, r.data_fingerprint,",
            "       m.sessions, m.trades, m.cagr, m.max_drawdown,",
            "       m.total_costs_base",
            "  FROM strategy_backtest_runs r",
            "  LEFT JOIN strategy_backtest_metrics m ON m.run_id = r.run_id",
        ]
        params: list[Any] = []
        if spec_id is not None and str(spec_id).strip():
            sql.append(" WHERE r.spec_id = ?")
            params.append(str(spec_id).strip())
        sql.append(" ORDER BY r.created_at DESC, r.run_id DESC LIMIT ?")
        params.append(size)
        try:
            rows = self._conn.execute("\n".join(sql), params).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"讀取回測清單失敗: {exc}") from exc
        result = []
        for row in rows:
            result.append({
                "run_id": row["run_id"],
                "spec_id": row["spec_id"],
                "model_version": row["model_version"],
                "start": _as_date(row["start_date"]),
                "end": _as_date(row["end_date"]),
                "base_currency": row["base_currency"] or "CNY",
                "created_at": _as_dt(row["created_at"]),
                "look_ahead_status": row["look_ahead_status"] or "unknown",
                "data_fingerprint": row["data_fingerprint"],
                "sessions": int(row["sessions"] or 0),
                "trades": int(row["trades"] or 0),
                "cagr": row["cagr"],
                "max_drawdown": row["max_drawdown"],
                "total_costs_base": row["total_costs_base"],
            })
        return result

    # -- strategy definitions (F6) --------------------------------------------
    def list_strategies(self) -> list[dict]:
        """Every saved strategy, newest update first.

        Corrupt ``spec_json`` is not judged here: the caller decides whether a
        row is readable, so the list itself can never fail because of one bad
        row.
        """
        try:
            rows = self._conn.execute(
                """
                SELECT strategy_id, name, description, spec_json,
                       created_at, updated_at, current_version_id
                FROM strategy_definitions
                ORDER BY updated_at DESC, strategy_id
                """
            ).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"讀取策略清單失敗: {exc}") from exc
        return [
            {
                "strategy_id": row["strategy_id"],
                "name": row["name"],
                "description": row["description"] or "",
                "spec_json": row["spec_json"],
                "created_at": _as_dt(row["created_at"]),
                "updated_at": _as_dt(row["updated_at"]),
                "current_version_id": row["current_version_id"],
            }
            for row in rows
        ]

    def load_strategy(self, strategy_id: str) -> dict | None:
        """One saved strategy (``None`` when the id is unknown)."""
        try:
            row = self._conn.execute(
                """
                SELECT strategy_id, name, description, spec_json,
                       created_at, updated_at, current_version_id
                FROM strategy_definitions
                WHERE strategy_id = ?
                """,
                (str(strategy_id),),
            ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"讀取策略失敗: {exc}") from exc
        if row is None:
            return None
        return {
            "strategy_id": row["strategy_id"],
            "name": row["name"],
            "description": row["description"] or "",
            "spec_json": row["spec_json"],
            "created_at": _as_dt(row["created_at"]),
            "updated_at": _as_dt(row["updated_at"]),
            "current_version_id": row["current_version_id"],
        }

    def insert_strategy(self, strategy_id: str, name: str, description: str,
                        spec_json: str, created_at: datetime,
                        updated_at: datetime) -> None:
        """Insert one definition; a duplicate name raises ``StrategyNameTaken``."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO strategy_definitions
                        (strategy_id, name, description, spec_json,
                         created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(strategy_id),
                        str(name),
                        str(description),
                        str(spec_json),
                        iso_utc(_required_dt(created_at, "created_at")),
                        iso_utc(_required_dt(updated_at, "updated_at")),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise StrategyNameTaken(str(name)) from exc
            raise DatabaseError(f"新增策略失敗: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"新增策略失敗: {exc}") from exc

    def update_strategy(self, strategy_id: str, name: str, description: str,
                        spec_json: str, updated_at: datetime) -> bool:
        """Replace name/description/spec; ``False`` when the id is unknown."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE strategy_definitions
                       SET name = ?, description = ?, spec_json = ?, updated_at = ?
                     WHERE strategy_id = ?
                    """,
                    (
                        str(name),
                        str(description),
                        str(spec_json),
                        iso_utc(_required_dt(updated_at, "updated_at")),
                        str(strategy_id),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise StrategyNameTaken(str(name)) from exc
            raise DatabaseError(f"更新策略失敗: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新策略失敗: {exc}") from exc
        return cursor.rowcount > 0

    def delete_strategy(self, strategy_id: str) -> bool:
        """Delete one definition; backtest runs are never touched."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    "DELETE FROM strategy_definitions WHERE strategy_id = ?",
                    (str(strategy_id),),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"刪除策略失敗: {exc}") from exc
        return cursor.rowcount > 0

    # -- G2: append-only strategy versions ------------------------------------
    def create_strategy_with_version(
        self,
        *,
        strategy_id: str,
        name: str,
        description: str,
        spec_json: str,
        version_id: str,
        created_at: datetime,
        note: str = "",
    ) -> None:
        """Insert a definition and its v1 row in one transaction."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO strategy_definitions
                        (strategy_id, name, description, spec_json,
                         created_at, updated_at, current_version_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(strategy_id),
                        str(name),
                        str(description),
                        str(spec_json),
                        iso_utc(_required_dt(created_at, "created_at")),
                        iso_utc(_required_dt(created_at, "created_at")),
                        str(version_id),
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO strategy_versions
                        (version_id, strategy_id, version_no, spec_json,
                         note, created_at)
                    VALUES (?, ?, 1, ?, ?, ?)
                    """,
                    (
                        str(version_id),
                        str(strategy_id),
                        str(spec_json),
                        str(note),
                        iso_utc(_required_dt(created_at, "created_at")),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise StrategyNameTaken(str(name)) from exc
            raise DatabaseError(f"新增策略版本失敗: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"新增策略版本失敗: {exc}") from exc

    def update_strategy_metadata(
        self,
        strategy_id: str,
        *,
        name: str,
        description: str,
        updated_at: datetime,
    ) -> bool:
        """Update only name/description/updated_at; never spec or version."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE strategy_definitions
                       SET name = ?, description = ?, updated_at = ?
                     WHERE strategy_id = ?
                    """,
                    (
                        str(name),
                        str(description),
                        iso_utc(_required_dt(updated_at, "updated_at")),
                        str(strategy_id),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" in str(exc):
                raise StrategyNameTaken(str(name)) from exc
            raise DatabaseError(f"更新策略名稱失敗: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新策略名稱失敗: {exc}") from exc
        return cursor.rowcount > 0

    def append_strategy_version(
        self,
        *,
        version_id: str,
        strategy_id: str,
        version_no: int,
        spec_json: str,
        note: str,
        created_at: datetime,
        current_updated_at: datetime,
    ) -> None:
        """Insert a new version and move the definition's current pointer."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO strategy_versions
                        (version_id, strategy_id, version_no, spec_json,
                         note, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(version_id),
                        str(strategy_id),
                        int(version_no),
                        str(spec_json),
                        str(note),
                        iso_utc(_required_dt(created_at, "created_at")),
                    ),
                )
                self._conn.execute(
                    """
                    UPDATE strategy_definitions
                       SET spec_json = ?, current_version_id = ?, updated_at = ?
                     WHERE strategy_id = ?
                    """,
                    (
                        str(spec_json),
                        str(version_id),
                        iso_utc(_required_dt(current_updated_at, "current_updated_at")),
                        str(strategy_id),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DatabaseError(f"新增策略版本失敗: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"新增策略版本失敗: {exc}") from exc

    def list_strategy_versions(self, strategy_id: str) -> list[dict]:
        """Every version of one strategy, oldest first."""
        try:
            rows = self._conn.execute(
                """
                SELECT version_id, strategy_id, version_no, spec_json,
                       note, created_at
                FROM strategy_versions
                WHERE strategy_id = ?
                ORDER BY version_no ASC
                """,
                (str(strategy_id),),
            ).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"讀取策略版本失敗: {exc}") from exc
        return [
            {
                "version_id": row["version_id"],
                "strategy_id": row["strategy_id"],
                "version_no": int(row["version_no"]),
                "spec_json": row["spec_json"],
                "note": row["note"] or "",
                "created_at": _as_dt(row["created_at"]),
            }
            for row in rows
        ]

    def load_strategy_version(self, version_id: str) -> dict | None:
        """One version (``None`` when the id is unknown)."""
        try:
            row = self._conn.execute(
                """
                SELECT version_id, strategy_id, version_no, spec_json,
                       note, created_at
                FROM strategy_versions
                WHERE version_id = ?
                """,
                (str(version_id),),
            ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"讀取策略版本失敗: {exc}") from exc
        if row is None:
            return None
        return {
            "version_id": row["version_id"],
            "strategy_id": row["strategy_id"],
            "version_no": int(row["version_no"]),
            "spec_json": row["spec_json"],
            "note": row["note"] or "",
            "created_at": _as_dt(row["created_at"]),
        }

    def count_runs_for_strategy(self, strategy_id: str) -> int:
        """Number of runs that reference any version of this strategy."""
        try:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM strategy_backtest_runs r
                JOIN strategy_versions v ON v.version_id = r.strategy_version_id
                WHERE v.strategy_id = ?
                """,
                (str(strategy_id),),
            ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"統計策略回測失敗: {exc}") from exc
        return int(row["n"] or 0)

    def count_runs_for_version(self, version_id: str) -> int:
        """Number of runs that reference one specific version."""
        try:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM strategy_backtest_runs "
                "WHERE strategy_version_id = ?",
                (str(version_id),),
            ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"統計版本回測失敗: {exc}") from exc
        return int(row["n"] or 0)

    def delete_strategy_with_versions(self, strategy_id: str) -> bool:
        """Delete versions then the definition (runs are never touched)."""
        try:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM strategy_versions WHERE strategy_id = ?",
                    (str(strategy_id),),
                )
                cursor = self._conn.execute(
                    "DELETE FROM strategy_definitions WHERE strategy_id = ?",
                    (str(strategy_id),),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"刪除策略失敗: {exc}") from exc
        return cursor.rowcount > 0


    def save_data_update_run(self, record: Any) -> None:
        """Append one row to ``data_update_runs``.

        ``record`` is a mapping with the columns of Migration 008; JSON fields
        accept Python objects and are serialised canonically, timestamps accept
        aware datetimes.  The service layer decides what each failure looks
        like — this method never interprets the outcome.
        """
        get = record.get if hasattr(record, "get") else None
        if get is None:
            raise DatabaseError(f"save_data_update_run 需要 mapping: {record!r}")

        def text(name: str, default: str = "") -> str:
            value = get(name, default)
            return str(value) if value is not None else default

        def count(name: str) -> int:
            value = get(name, 0)
            try:
                return max(0, int(value))
            except (TypeError, ValueError) as exc:
                raise DatabaseError(f"data_update_runs.{name} 必須是整數: {value!r}") from exc

        def payload(name: str, default: Any) -> str:
            value = get(name, default)
            if value is None:
                value = default
            return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

        update_id = text("update_id").strip()
        if not update_id:
            raise DatabaseError("data_update_runs.update_id 不可為空")
        kind = text("kind", "mixed").strip().lower()
        mode = text("mode", "missing").strip().lower()
        status = text("status", "failed").strip().lower()
        if kind not in ("price", "fx", "mixed", "inventory"):
            raise DatabaseError(f"data_update_runs.kind 未知: {kind!r}")
        if mode not in ("missing", "incremental", "backfill"):
            raise DatabaseError(f"data_update_runs.mode 未知: {mode!r}")
        if status not in ("completed", "partial", "failed", "dry_run"):
            raise DatabaseError(f"data_update_runs.status 未知: {status!r}")
        requested_at = iso_utc(_required_dt(get("requested_at"), "requested_at"))
        finished_raw = get("finished_at")
        finished_at = (
            None if finished_raw in (None, "")
            else iso_utc(_required_dt(finished_raw, "finished_at"))
        )
        window_start = get("window_start")
        window_end = get("window_end")
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO data_update_runs (
                        update_id, kind, mode, status, requested_at, finished_at,
                        tickers_json, currencies_json, benchmarks_json,
                        window_start, window_end,
                        inserted, updated, revisions,
                        skipped_json, errors_json, messages_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        update_id,
                        kind,
                        mode,
                        status,
                        requested_at,
                        finished_at,
                        payload("tickers", []),
                        payload("currencies", []),
                        payload("benchmarks", []),
                        window_start.isoformat() if hasattr(window_start, "isoformat") else window_start,
                        window_end.isoformat() if hasattr(window_end, "isoformat") else window_end,
                        count("inserted"),
                        count("updated"),
                        count("revisions"),
                        payload("skipped", {}),
                        payload("errors", []),
                        payload("messages", []),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DatabaseError(f"新增資料更新紀錄失敗（update_id 重複？）: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"新增資料更新紀錄失敗: {exc}") from exc

    def list_data_update_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Most recent update records, newest first (``limit`` clamped 1..200)."""
        bounded = max(1, min(200, int(limit)))
        rows = self._conn.execute(
            "SELECT * FROM data_update_runs "
            "ORDER BY requested_at DESC, update_id DESC LIMIT ?",
            (bounded,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            for key, default in (
                ("tickers_json", []),
                ("currencies_json", []),
                ("benchmarks_json", []),
                ("skipped_json", {}),
                ("errors_json", []),
                ("messages_json", []),
            ):
                record[key] = json.loads(record.get(key) or json.dumps(default))
            record["requested_at"] = _as_dt(record.get("requested_at"))
            record["finished_at"] = _as_dt(record.get("finished_at"))
            result.append(record)
        return result

    def count_data_update_runs(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM data_update_runs").fetchone()
        return int(row["n"]) if row is not None else 0

    # -- G1: read-only coverage inputs ----------------------------------------
    def coverage_price_rows(
        self, *, start: date | None = None, end: date | None = None
    ) -> list[dict[str, Any]]:
        """Grouped price rows for the coverage report (read-only).

        Returns one dict per ``(ticker, market, currency)`` with the stored
        dates, the point-in-time visible subset, the count of rows without a
        usable ``available_at`` and the number of duplicate dates.  No PIT
        filtering happens here: coverage needs the *stored* shape as well.
        """
        sql = (
            "SELECT ticker, market, currency, price_date, available_at, availability_source "
            "FROM market_prices WHERE 1 = 1")
        params: list[str] = []
        if start is not None:
            sql += " AND price_date >= ?"
            params.append(start.isoformat())
        if end is not None:
            sql += " AND price_date <= ?"
            params.append(end.isoformat())
        sql += " ORDER BY ticker, market, price_date"
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in self._conn.execute(sql, tuple(params)):
            ticker = str(row["ticker"] or "")
            market = str(row["market"] or "")
            currency = str(row["currency"] or "")
            bucket = groups.setdefault(
                (ticker, market, currency),
                {"key": ticker, "market": market, "currency": currency,
                 "dates": [], "pit_dates": [], "unknown_rows": 0,
                 "last_available_at": None},
            )
            day = _as_date(row["price_date"])
            if day is None:
                continue
            bucket["dates"].append(day)
            available = _as_dt(row["available_at"])
            source = str(row["availability_source"] or "unknown").strip().lower()
            if available is not None and source in PIT_AVAILABILITY_SOURCES:
                bucket["pit_dates"].append(day)
                if bucket["last_available_at"] is None or available > bucket["last_available_at"]:
                    bucket["last_available_at"] = available
            else:
                bucket["unknown_rows"] += 1
        result: list[dict[str, Any]] = []
        for bucket in groups.values():
            unique = len(set(bucket["dates"]))
            bucket["duplicate_rows"] = len(bucket["dates"]) - unique
            result.append(bucket)
        return result

    def coverage_fx_rows(
        self, *, start: date | None = None, end: date | None = None
    ) -> list[dict[str, Any]]:
        """Grouped FX rows for the coverage report (read-only)."""
        sql = (
            "SELECT currency, rate_date, available_at, availability_source "
            "FROM fx_rates WHERE 1 = 1")
        params: list[str] = []
        if start is not None:
            sql += " AND rate_date >= ?"
            params.append(start.isoformat())
        if end is not None:
            sql += " AND rate_date <= ?"
            params.append(end.isoformat())
        sql += " ORDER BY currency, rate_date"
        groups: dict[str, dict[str, Any]] = {}
        for row in self._conn.execute(sql, tuple(params)):
            currency = str(row["currency"] or "")
            bucket = groups.setdefault(
                currency,
                {"key": currency, "market": "", "currency": currency,
                 "dates": [], "pit_dates": [], "unknown_rows": 0,
                 "last_available_at": None},
            )
            day = _as_date(row["rate_date"])
            if day is None:
                continue
            bucket["dates"].append(day)
            available = _as_dt(row["available_at"])
            source = str(row["availability_source"] or "unknown").strip().lower()
            if available is not None and source in PIT_AVAILABILITY_SOURCES:
                bucket["pit_dates"].append(day)
                if bucket["last_available_at"] is None or available > bucket["last_available_at"]:
                    bucket["last_available_at"] = available
            else:
                bucket["unknown_rows"] += 1
        result: list[dict[str, Any]] = []
        for bucket in groups.values():
            unique = len(set(bucket["dates"]))
            bucket["duplicate_rows"] = len(bucket["dates"]) - unique
            result.append(bucket)
        return result

    # -- P3: raw rows for the research-bundle data snapshot ------------------
    def snapshot_price_rows(
        self, *, start: date, end: date
    ) -> list[tuple[str, str, str, float, float | None]]:
        """Raw price rows in the window, in canonical (ticker, date, type) order.

        Read-only: this is the data behind a research bundle's ``data_snapshot``
        digest, so the column set and ORDER BY must stay identical to the
        rebuild SQL the manifest records.
        """
        sql = (
            "SELECT ticker, price_date, price_type, close, adj_close "
            "FROM market_prices WHERE price_date >= ? AND price_date <= ? "
            "ORDER BY ticker, price_date, price_type"
        )
        return [
            (str(row[0]), str(row[1]), str(row[2]), float(row[3]),
             None if row[4] is None else float(row[4]))
            for row in self._conn.execute(sql, (start.isoformat(), end.isoformat()))
        ]

    def snapshot_fx_rows(self, *, start: date, end: date) -> list[tuple[str, str, float]]:
        """Raw FX rows in the window, in canonical (currency, date) order."""
        sql = (
            "SELECT currency, rate_date, rate FROM fx_rates "
            "WHERE rate_date >= ? AND rate_date <= ? "
            "ORDER BY currency, rate_date"
        )
        return [
            (str(row[0]), str(row[1]), float(row[2]))
            for row in self._conn.execute(sql, (start.isoformat(), end.isoformat()))
        ]

    # -- G3: research experiments -------------------------------------
    def create_experiment(self, *, experiment_id: str, name: str,
                          objective: str, base_strategy_id: str,
                          base_version_id: str, base_spec_json: str,
                          parameter_space_json: str, evaluation_start: str,
                          evaluation_end: str, benchmark: str | None,
                          selection_metric: str, max_runs: int, policy: str,
                          status: str, created_at: str) -> None:
        """Insert one experiment definition (draft)."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO research_experiments
                        (experiment_id, name, objective, base_strategy_id,
                         base_version_id, base_spec_json, parameter_space_json,
                         evaluation_start, evaluation_end, benchmark,
                         selection_metric, max_runs, policy, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (experiment_id, name, objective, base_strategy_id,
                     base_version_id, base_spec_json, parameter_space_json,
                     evaluation_start, evaluation_end, benchmark,
                     selection_metric, int(max_runs), policy, status,
                     created_at),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"建立實驗失敗: {exc}") from exc

    def update_experiment_definition(self, experiment_id: str, *, name: str,
                                     objective: str,
                                     parameter_space_json: str,
                                     evaluation_start: str,
                                     evaluation_end: str,
                                     benchmark: str | None,
                                     selection_metric: str, max_runs: int,
                                     policy: str) -> bool:
        """Rewrite a draft definition; the caller has already checked status."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE research_experiments
                       SET name = ?, objective = ?, parameter_space_json = ?,
                           evaluation_start = ?, evaluation_end = ?,
                           benchmark = ?, selection_metric = ?, max_runs = ?,
                           policy = ?
                     WHERE experiment_id = ? AND status = 'draft'
                    """,
                    (name, objective, parameter_space_json, evaluation_start,
                     evaluation_end, benchmark, selection_metric,
                     int(max_runs), policy, experiment_id),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新實驗失敗: {exc}") from exc
        return cursor.rowcount > 0

    def load_experiment(self, experiment_id: str) -> dict | None:
        """One experiment row as a dict (counts filled in), or None."""
        row = self._conn.execute(
            """
            SELECT e.*,
                   (SELECT COUNT(*) FROM research_experiment_runs r
                     WHERE r.experiment_id = e.experiment_id) AS total_variants,
                   (SELECT COUNT(*) FROM research_experiment_runs r
                     WHERE r.experiment_id = e.experiment_id
                       AND r.status IN ('completed', 'reused')) AS completed_variants,
                   (SELECT COUNT(*) FROM research_experiment_runs r
                     WHERE r.experiment_id = e.experiment_id
                       AND r.status = 'failed') AS failed_variants
              FROM research_experiments e
             WHERE e.experiment_id = ?
            """,
            (str(experiment_id),),
        ).fetchone()
        if row is None:
            return None
        return _experiment_record(row)

    def list_experiments(self, limit: int = 50) -> list[dict]:
        """Newest first; ``limit`` is clamped to 1..200."""
        count = max(1, min(int(limit), 200))
        rows = self._conn.execute(
            """
            SELECT e.*,
                   (SELECT COUNT(*) FROM research_experiment_runs r
                     WHERE r.experiment_id = e.experiment_id) AS total_variants,
                   (SELECT COUNT(*) FROM research_experiment_runs r
                     WHERE r.experiment_id = e.experiment_id
                       AND r.status IN ('completed', 'reused')) AS completed_variants,
                   (SELECT COUNT(*) FROM research_experiment_runs r
                     WHERE r.experiment_id = e.experiment_id
                       AND r.status = 'failed') AS failed_variants
              FROM research_experiments e
             ORDER BY e.created_at DESC, e.experiment_id DESC
             LIMIT ?
            """,
            (count,),
        ).fetchall()
        return [_experiment_record(row) for row in rows]

    def replace_experiment_plan(self, experiment_id: str,
                                variants: Any) -> None:
        """Replace all variant rows in one transaction and mark the experiment ready."""
        try:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM research_experiment_runs WHERE experiment_id = ?",
                    (str(experiment_id),),
                )
                self._conn.executemany(
                    """
                    INSERT INTO research_experiment_runs
                        (experiment_id, variant_no, params_json, spec_json,
                         status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (str(experiment_id), int(item["variant_no"]),
                         item["params_json"], item["spec_json"],
                         str(item.get("status") or "pending"),
                         item["created_at"])
                        for item in variants
                    ],
                )
                self._conn.execute(
                    "UPDATE research_experiments SET status = 'ready' "
                    "WHERE experiment_id = ?",
                    (str(experiment_id),),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入實驗組合失敗: {exc}") from exc

    def update_experiment_status(self, experiment_id: str, *, status: str,
                                 started_at: str | None = None,
                                 finished_at: str | None = None,
                                 preflight_json: str | None = None) -> bool:
        """Move an experiment through its lifecycle."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE research_experiments
                       SET status = ?,
                           finished_at = COALESCE(?, finished_at),
                           preflight_json = COALESCE(?, preflight_json)
                     WHERE experiment_id = ?
                    """,
                    (status, finished_at, preflight_json,
                     str(experiment_id)),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新實驗狀態失敗: {exc}") from exc
        return cursor.rowcount > 0

    def list_experiment_runs(self, experiment_id: str) -> list[dict]:
        """Variant rows in plan order."""
        rows = self._conn.execute(
            """
            SELECT * FROM research_experiment_runs
             WHERE experiment_id = ? ORDER BY variant_no
            """,
            (str(experiment_id),),
        ).fetchall()
        result: list[dict] = []
        for row in rows:
            record = dict(row)
            record["created_at"] = _as_dt(record["created_at"])
            record["started_at"] = _as_dt(record["started_at"])
            record["finished_at"] = _as_dt(record["finished_at"])
            result.append(record)
        return result

    def update_experiment_run(self, experiment_id: str, variant_no: int, *,
                              status: str, run_id: str | None = None,
                              error: str | None = None,
                              started_at: str | None = None,
                              finished_at: str | None = None) -> bool:
        """Update one variant row; finished runs are never deleted."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE research_experiment_runs
                       SET status = ?,
                           run_id = COALESCE(?, run_id),
                           error = COALESCE(?, error),
                           finished_at = COALESCE(?, finished_at)
                     WHERE experiment_id = ? AND variant_no = ?
                    """,
                    (status, run_id, error, finished_at,
                     str(experiment_id), int(variant_no)),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新實驗組合狀態失敗: {exc}") from exc
        return cursor.rowcount > 0

    def count_experiments_for_strategy(self, strategy_id: str) -> int:
        """Experiments whose base strategy is this definition."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM research_experiments "
            "WHERE base_strategy_id = ?",
            (str(strategy_id),),
        ).fetchone()
        return int(row["n"] or 0)

    def count_experiments_for_version(self, version_id: str) -> int:
        """Experiments whose base version is this version."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM research_experiments "
            "WHERE base_version_id = ?",
            (str(version_id),),
        ).fetchone()
        return int(row["n"] or 0)

    def delete_draft_experiment(self, experiment_id: str) -> bool:
        """Delete a draft or a variant-less failed experiment.

        A ``failed`` experiment with no variant rows can be removed so a broken
        definition does not accumulate; anything with variants (or any other
        status) is refused.
        """
        try:
            with self._conn:
                cursor = self._conn.execute(
                    "DELETE FROM research_experiments "
                    "WHERE experiment_id = ? AND status IN ('draft', 'failed') "
                    "AND NOT EXISTS (SELECT 1 FROM research_experiment_runs r "
                    "                 WHERE r.experiment_id = "
                    "                       research_experiments.experiment_id)",
                    (str(experiment_id),),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"刪除實驗失敗: {exc}") from exc
        return cursor.rowcount > 0


    # -- G4 validation studies ------------------------------------------------
    def create_validation_study(self, *, study_id: str, name: str,
                                base_strategy_id: str, base_version_id: str,
                                base_spec_json: str, config_json: str,
                                parameter_space_json: str, start_date: str,
                                end_date: str, benchmark: str | None,
                                selection_metric: str, status: str,
                                created_at: str) -> None:
        """Insert one walk-forward study definition (draft)."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO validation_studies
                        (study_id, name, base_strategy_id, base_version_id,
                         base_spec_json, config_json, parameter_space_json,
                         start_date, end_date, benchmark, selection_metric,
                         status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (study_id, name, base_strategy_id, base_version_id,
                     base_spec_json, config_json, parameter_space_json,
                     start_date, end_date, benchmark, selection_metric,
                     status, created_at),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"建立驗證研究失敗: {exc}") from exc

    def update_validation_study_definition(self, study_id: str, *, name: str,
                                           config_json: str,
                                           parameter_space_json: str,
                                           start_date: str, end_date: str,
                                           benchmark: str | None,
                                           selection_metric: str) -> bool:
        """Rewrite a draft study; frozen studies are refused by the caller."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE validation_studies
                       SET name = ?, config_json = ?, parameter_space_json = ?,
                           start_date = ?, end_date = ?, benchmark = ?,
                           selection_metric = ?
                     WHERE study_id = ? AND status = 'draft'
                    """,
                    (name, config_json, parameter_space_json, start_date,
                     end_date, benchmark, selection_metric, study_id),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新驗證研究失敗: {exc}") from exc
        return cursor.rowcount > 0

    def load_validation_study(self, study_id: str) -> dict | None:
        """One study row with fold counts, or None."""
        row = self._conn.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM validation_folds f
                     WHERE f.study_id = s.study_id) AS total_folds,
                   (SELECT COUNT(*) FROM validation_folds f
                     WHERE f.study_id = s.study_id
                       AND f.status = 'completed') AS completed_folds,
                   (SELECT COUNT(*) FROM validation_folds f
                     WHERE f.study_id = s.study_id
                       AND f.status = 'failed') AS failed_folds
              FROM validation_studies s
             WHERE s.study_id = ?
            """,
            (str(study_id),),
        ).fetchone()
        if row is None:
            return None
        return _validation_study_record(row)

    def list_validation_studies(self, limit: int = 50) -> list[dict]:
        """Newest first; ``limit`` is clamped to 1..200."""
        count = max(1, min(int(limit), 200))
        rows = self._conn.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM validation_folds f
                     WHERE f.study_id = s.study_id) AS total_folds,
                   (SELECT COUNT(*) FROM validation_folds f
                     WHERE f.study_id = s.study_id
                       AND f.status = 'completed') AS completed_folds,
                   (SELECT COUNT(*) FROM validation_folds f
                     WHERE f.study_id = s.study_id
                       AND f.status = 'failed') AS failed_folds
              FROM validation_studies s
             ORDER BY s.created_at DESC, s.study_id DESC
             LIMIT ?
            """,
            (count,),
        ).fetchall()
        return [_validation_study_record(row) for row in rows]

    def update_validation_study_status(
            self, study_id: str, *, status: str,
            started_at: str | None = None, finished_at: str | None = None,
            summary_json: str | None = None) -> bool:
        """Move a study through its lifecycle (summary is COALESCEd)."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE validation_studies
                       SET status = ?,
                           started_at = COALESCE(?, started_at),
                           finished_at = COALESCE(?, finished_at),
                           summary_json = COALESCE(?, summary_json)
                     WHERE study_id = ?
                    """,
                    (status, started_at, finished_at, summary_json,
                     str(study_id)),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新驗證狀態失敗: {exc}") from exc
        return cursor.rowcount > 0

    def replace_validation_plan(self, study_id: str, folds: Any) -> None:
        """Replace folds (and any trials) in one transaction; mark ready."""
        try:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM validation_trials WHERE study_id = ?",
                    (str(study_id),))
                self._conn.execute(
                    "DELETE FROM validation_folds WHERE study_id = ?",
                    (str(study_id),))
                self._conn.executemany(
                    """
                    INSERT INTO validation_folds
                        (study_id, fold_no, train_start, train_end, test_start,
                         test_end, status, coverage_json, error, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (str(study_id), int(item["fold_no"]),
                         item["train_start"], item["train_end"],
                         item["test_start"], item["test_end"],
                         str(item.get("status") or "pending"),
                         item.get("coverage_json") or "{}",
                         item.get("error"),
                         item["created_at"])
                        for item in folds
                    ],
                )
                self._conn.execute(
                    "UPDATE validation_studies SET status = 'ready' "
                    "WHERE study_id = ?",
                    (str(study_id),),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入驗證折失敗: {exc}") from exc

    def list_validation_folds(self, study_id: str) -> list[dict]:
        """Fold rows in plan order."""
        rows = self._conn.execute(
            """
            SELECT * FROM validation_folds
             WHERE study_id = ? ORDER BY fold_no
            """,
            (str(study_id),),
        ).fetchall()
        return [_validation_fold_record(row) for row in rows]

    def update_validation_fold(self, study_id: str, fold_no: int, *,
                               status: str,
                               selected_params_json: str | None = None,
                               selected_trial_no: int | None = None,
                               is_run_id: str | None = None,
                               oos_run_id: str | None = None,
                               is_metrics_json: str | None = None,
                               oos_metrics_json: str | None = None,
                               coverage_json: str | None = None,
                               significance_json: str | None = None,
                               error: str | None = None,
                               started_at: str | None = None,
                               finished_at: str | None = None) -> bool:
        """Update one fold row; finished runs are never deleted."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE validation_folds
                       SET status = ?,
                           selected_params_json =
                               COALESCE(?, selected_params_json),
                           selected_trial_no = COALESCE(?, selected_trial_no),
                           is_run_id = COALESCE(?, is_run_id),
                           oos_run_id = COALESCE(?, oos_run_id),
                           is_metrics_json = COALESCE(?, is_metrics_json),
                           oos_metrics_json = COALESCE(?, oos_metrics_json),
                           coverage_json = COALESCE(?, coverage_json),
                           significance_json =
                               COALESCE(?, significance_json),
                           error = COALESCE(?, error),
                           finished_at = COALESCE(?, finished_at)
                     WHERE study_id = ? AND fold_no = ?
                    """,
                    (status, selected_params_json, selected_trial_no,
                     is_run_id, oos_run_id, is_metrics_json, oos_metrics_json,
                     coverage_json, significance_json, error,
                     finished_at, str(study_id), int(fold_no)),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新驗證折狀態失敗: {exc}") from exc
        return cursor.rowcount > 0

    def replace_validation_trials(self, study_id: str, fold_no: int,
                                  trials: Any) -> None:
        """Replace one fold's trial rows (used before each fold runs)."""
        try:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM validation_trials "
                    "WHERE study_id = ? AND fold_no = ?",
                    (str(study_id), int(fold_no)))
                self._conn.executemany(
                    """
                    INSERT INTO validation_trials
                        (study_id, fold_no, trial_no, params_json, spec_json,
                         status, run_id, metrics_json, error, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (str(study_id), int(fold_no), int(item["trial_no"]),
                         item["params_json"], item["spec_json"],
                         str(item.get("status") or "pending"),
                         item.get("run_id"), item.get("metrics_json") or "{}",
                         item.get("error"), item["created_at"])
                        for item in trials
                    ],
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入驗證組合失敗: {exc}") from exc

    def update_validation_trial(self, study_id: str, fold_no: int,
                                trial_no: int, *, status: str,
                                run_id: str | None = None,
                                metrics_json: str | None = None,
                                error: str | None = None,
                                finished_at: str | None = None) -> bool:
        """Update one trial row (status, run id, metrics)."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    """
                    UPDATE validation_trials
                       SET status = ?,
                           run_id = COALESCE(?, run_id),
                           metrics_json = COALESCE(?, metrics_json),
                           error = COALESCE(?, error),
                           finished_at = COALESCE(?, finished_at)
                     WHERE study_id = ? AND fold_no = ? AND trial_no = ?
                    """,
                    (status, run_id, metrics_json, error, finished_at,
                     str(study_id), int(fold_no), int(trial_no)),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"更新驗證組合狀態失敗: {exc}") from exc
        return cursor.rowcount > 0

    def list_validation_trials(self, study_id: str,
                               fold_no: int | None = None) -> list[dict]:
        """Trial rows in (fold, trial) order, optionally for one fold."""
        if fold_no is None:
            rows = self._conn.execute(
                """
                SELECT * FROM validation_trials
                 WHERE study_id = ? ORDER BY fold_no, trial_no
                """,
                (str(study_id),),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM validation_trials
                 WHERE study_id = ? AND fold_no = ?
                 ORDER BY trial_no
                """,
                (str(study_id), int(fold_no)),
            ).fetchall()
        return [_validation_trial_record(row) for row in rows]

    def count_studies_for_strategy(self, strategy_id: str) -> int:
        """Validation studies whose base strategy is this definition."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM validation_studies "
            "WHERE base_strategy_id = ?",
            (str(strategy_id),),
        ).fetchone()
        return int(row["n"] or 0)

    def count_studies_for_version(self, version_id: str) -> int:
        """Validation studies whose base version is this version."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM validation_studies "
            "WHERE base_version_id = ?",
            (str(version_id),),
        ).fetchone()
        return int(row["n"] or 0)

    def delete_validation_study(self, study_id: str) -> bool:
        """Delete a draft or fold-less failed study; never deletes runs."""
        try:
            with self._conn:
                cursor = self._conn.execute(
                    "DELETE FROM validation_studies "
                    "WHERE study_id = ? AND status IN ('draft', 'failed') "
                    "AND NOT EXISTS (SELECT 1 FROM validation_folds f "
                    "                WHERE f.study_id = "
                    "                      validation_studies.study_id)",
                    (str(study_id),),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"刪除驗證研究失敗: {exc}") from exc
        return cursor.rowcount > 0

    def _ensure_asset_row(self, asset_id: str) -> None:
        """Create a minimal ``assets`` row when the asset is unknown.

        Fund holdings imported from a CSV never pass through
        ``save_snapshot``, so their ``asset_id`` may have no ``assets`` row
        and ``asset_sectors.asset_id`` (a foreign key) would reject the
        insert.  ``assets`` rows are shared and never deleted, so an
        ``INSERT OR IGNORE`` stub is safe: an existing row keeps every value
        it already has, and a new one gets the same ``asset_type='unknown'``
        fallback ``_sync_head_holdings`` uses.
        """
        info = self._conn.execute("PRAGMA table_info(assets)").fetchall()
        present = {row["name"] for row in info}
        required = [
            row["name"] for row in info
            if row["notnull"] and row["dflt_value"] is None
        ]
        now = datetime.now().isoformat(timespec="seconds")
        values = {
            "asset_id": str(asset_id),
            "asset_type": "unknown",
            "created_at": now,
            "updated_at": now,
        }
        columns = ["asset_id"]
        params = [str(asset_id)]
        for column in [*required, *("created_at", "updated_at")]:
            if column == "asset_id" or column in columns or column not in present:
                continue
            columns.append(column)
            params.append(values.get(column, ""))
        placeholders = ", ".join("?" for _ in columns)
        self._conn.execute(
            f"INSERT OR IGNORE INTO assets ({', '.join(columns)}) "
            f"VALUES ({placeholders})",
            params,
        )

    def save_asset_sector(self, asset_id: str, provider: str, *, sector: str | None,
                          industry: str | None = None, sector_source: str,
                          sector_confidence: float | None = None,
                          mapping_version: str | None = None) -> None:
        """Upsert one asset's sector classification for one provider."""
        try:
            with self._conn:
                self._ensure_asset_row(asset_id)
                self._conn.execute(
                    """
                    INSERT INTO asset_sectors
                        (asset_id, provider, sector, industry, sector_source,
                         sector_confidence, mapping_version, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(asset_id, provider) DO UPDATE SET
                        sector = excluded.sector,
                        industry = excluded.industry,
                        sector_source = excluded.sector_source,
                        sector_confidence = excluded.sector_confidence,
                        mapping_version = excluded.mapping_version,
                        updated_at = excluded.updated_at
                    """,
                    (str(asset_id), str(provider), sector, industry,
                     str(sector_source),
                     None if sector_confidence is None else float(sector_confidence),
                     mapping_version,
                     datetime.now().isoformat(timespec="seconds")),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入資產產業分類失敗: {exc}") from exc

    def load_asset_sectors(self, asset_ids: "Sequence[str]",
                           provider: str) -> dict[str, dict]:
        """Sector rows for the given assets under one provider."""
        keys = [str(asset_id) for asset_id in asset_ids]
        if not keys:
            return {}
        placeholders = ", ".join("?" for _ in keys)
        rows = self._conn.execute(
            f"""
            SELECT asset_id, sector, industry, sector_source, sector_confidence,
                   mapping_version, updated_at
              FROM asset_sectors
             WHERE provider = ? AND asset_id IN ({placeholders})
            """,
            [str(provider), *keys],
        ).fetchall()
        return {
            row["asset_id"]: {
                "sector": row["sector"],
                "industry": row["industry"],
                "sector_source": row["sector_source"],
                "sector_confidence": row["sector_confidence"],
                "mapping_version": row["mapping_version"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        }

    def save_news_search(self, record: Any) -> None:
        """Record one news search; a repeated cache key raises NewsSearchExists."""
        if not (hasattr(record, "get") or hasattr(record, "search_id")):
            raise DatabaseError(f"save_news_search 需要 dataclass 或 mapping: {record!r}")
        search_id = str(_news_record_get(record, "search_id", "")).strip()
        if not search_id:
            raise DatabaseError("news_searches.search_id 不可為空")
        cache_key = str(_news_record_get(record, "cache_key", "")).strip()
        if not cache_key:
            raise DatabaseError("news_searches.cache_key 不可為空")
        fund_code = str(_news_record_get(record, "fund_code", "")).strip()
        if not fund_code:
            raise DatabaseError("news_searches.fund_code 不可為空")
        query = str(_news_record_get(record, "query", "")).strip()
        if not query:
            raise DatabaseError("news_searches.query 不可為空")
        provider = str(_news_record_get(record, "provider", "")).strip()
        if not provider:
            raise DatabaseError("news_searches.provider 不可為空")
        status = str(_news_record_get(record, "status", "failed")).strip().lower()
        if status not in ("ok", "empty", "failed"):
            raise DatabaseError(f"news_searches.status 未知: {status!r}")
        requested_at = _naive_iso(_news_record_get(record, "requested_at", None))
        if not requested_at:
            raise DatabaseError("news_searches.requested_at 不可為空")
        result = _news_record_get(record, "result", None)
        if result is None:
            result = _news_record_get(record, "result_json", None)
        result_json = ("[]" if result is None else
                       result if isinstance(result, str) else
                       json.dumps(result, ensure_ascii=False, sort_keys=True))
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO news_searches
                        (search_id, fund_code, sector, query, cache_key,
                         window_start, window_end, provider, status, result_json,
                         error, requested_at, finished_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (search_id, fund_code,
                     _news_record_get(record, "sector", None), query, cache_key,
                     _naive_iso(_news_record_get(record, "window_start", None)),
                     _naive_iso(_news_record_get(record, "window_end", None)),
                     provider, status, result_json,
                     _news_record_get(record, "error", None), requested_at,
                     _naive_iso(_news_record_get(record, "finished_at", None))),
                )
        except sqlite3.IntegrityError as exc:
            if "cache_key" in str(exc):
                raise NewsSearchExists(
                    f"新聞搜尋已存在（cache_key={cache_key}），視為快取命中: {exc}"
                ) from exc
            raise DatabaseError(f"新增新聞搜尋紀錄失敗: {exc}") from exc
        except sqlite3.Error as exc:
            raise DatabaseError(f"新增新聞搜尋紀錄失敗: {exc}") from exc

    def load_news_search(self, cache_key: str) -> dict | None:
        """One stored search by cache key, or None."""
        row = self._conn.execute(
            "SELECT * FROM news_searches WHERE cache_key = ?", (str(cache_key),)
        ).fetchone()
        return dict(row) if row else None

    def list_news_searches(self, fund_code: str, limit: int = 50) -> list[dict]:
        """Searches for one fund, newest first."""
        bounded = max(1, min(200, int(limit)))
        rows = self._conn.execute(
            "SELECT * FROM news_searches WHERE fund_code = ? "
            "ORDER BY requested_at DESC, search_id DESC LIMIT ?",
            (str(fund_code).strip(), bounded),
        ).fetchall()
        return [dict(row) for row in rows]

    def save_news_report(self, record: Any) -> None:
        """Insert one report; a repeated run id never overwrites history."""
        if not (hasattr(record, "get") or hasattr(record, "run_id")):
            raise DatabaseError(f"save_news_report 需要 dataclass 或 mapping: {record!r}")
        run_id = str(_news_record_get(record, "run_id", "")).strip()
        if not run_id:
            raise DatabaseError("news_reports.run_id 不可為空")
        existing = self._conn.execute(
            "SELECT 1 FROM news_reports WHERE run_id = ?", (run_id,)
        ).fetchone()
        if existing:
            raise DatabaseError(f"新聞報告 {run_id} 已存在，歷史紀錄不可覆蓋")
        fund_code = str(_news_record_get(record, "fund_code", "")).strip()
        if not fund_code:
            raise DatabaseError("news_reports.fund_code 不可為空")
        model = str(_news_record_get(record, "model", "")).strip()
        if not model:
            raise DatabaseError("news_reports.model 不可為空")
        prompt_version = str(_news_record_get(record, "prompt_version", "")).strip()
        if not prompt_version:
            raise DatabaseError("news_reports.prompt_version 不可為空")
        status = str(_news_record_get(record, "status", "failed")).strip().lower()
        if status not in ("ok", "partial", "failed"):
            raise DatabaseError(f"news_reports.status 未知: {status!r}")
        created_at = _naive_iso(_news_record_get(record, "created_at", None))
        if not created_at:
            raise DatabaseError("news_reports.created_at 不可為空")

        def payload(*names: str) -> str:
            for name in names:
                value = _news_record_get(record, name, None)
                if value is not None:
                    return (value if isinstance(value, str)
                            else json.dumps(value, ensure_ascii=False, sort_keys=True))
            return "[]"

        report_markdown = str(_news_record_get(record, "report_markdown", "") or "")
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO news_reports
                        (run_id, fund_code, holdings_date, model, prompt_version,
                         window_days, sectors_json, search_ids_json, citations_json,
                         report_markdown, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, fund_code,
                     _news_record_get(record, "holdings_date", None), model,
                     prompt_version,
                     int(_news_record_get(record, "window_days", 7)),
                     payload("sectors", "sectors_json"),
                     payload("search_ids", "search_ids_json"),
                     payload("citations", "citations_json"),
                     report_markdown, status, created_at),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"寫入新聞報告失敗: {exc}") from exc

    def load_news_report(self, run_id: str) -> dict | None:
        """One stored report by run id, or None."""
        row = self._conn.execute(
            "SELECT * FROM news_reports WHERE run_id = ?", (str(run_id),)
        ).fetchone()
        return dict(row) if row else None

    def list_news_reports(self, fund_code: str, limit: int = 20) -> list[dict]:
        """Reports for one fund, newest first."""
        bounded = max(1, min(200, int(limit)))
        rows = self._conn.execute(
            "SELECT * FROM news_reports WHERE fund_code = ? "
            "ORDER BY created_at DESC, run_id DESC LIMIT ?",
            (str(fund_code).strip(), bounded),
        ).fetchall()
        return [dict(row) for row in rows]


def _experiment_record(row: Any) -> dict[str, Any]:
    """Normalise one ``research_experiments`` row (dates, counts)."""
    record = dict(row)
    record["created_at"] = _as_dt(record["created_at"])
    record["started_at"] = _as_dt(record["started_at"])
    record["finished_at"] = _as_dt(record["finished_at"])
    record["evaluation_start"] = _as_date(record["evaluation_start"])
    record["evaluation_end"] = _as_date(record["evaluation_end"])
    return record


def _validation_study_record(row: Any) -> dict[str, Any]:
    """Normalise one ``validation_studies`` row."""
    record = dict(row)
    record["created_at"] = _as_dt(record["created_at"])
    record["started_at"] = _as_dt(record["started_at"])
    record["finished_at"] = _as_dt(record["finished_at"])
    record["start_date"] = _as_date(record["start_date"])
    record["end_date"] = _as_date(record["end_date"])
    return record


def _validation_fold_record(row: Any) -> dict[str, Any]:
    """Normalise one ``validation_folds`` row."""
    record = dict(row)
    record["train_start"] = _as_date(record["train_start"])
    record["train_end"] = _as_date(record["train_end"])
    record["test_start"] = _as_date(record["test_start"])
    record["test_end"] = _as_date(record["test_end"])
    record["created_at"] = _as_dt(record["created_at"])
    record["finished_at"] = _as_dt(record["finished_at"])
    return record


def _validation_trial_record(row: Any) -> dict[str, Any]:
    """Normalise one ``validation_trials`` row."""
    record = dict(row)
    record["created_at"] = _as_dt(record["created_at"])
    record["finished_at"] = _as_dt(record["finished_at"])
    return record
