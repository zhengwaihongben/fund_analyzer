# -*- coding: utf-8 -*-
"""SQLite connection management and migration runner for the V2 data layer.

Every migration runs inside one explicit transaction.  That matters because
``sqlite3.executescript()`` issues an implicit COMMIT before executing, which
silently destroys atomicity — an interrupted upgrade would leave half a schema
behind.  Here the SQL body is split into single statements and executed with
``conn.execute`` between ``BEGIN IMMEDIATE`` and ``COMMIT``.
"""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote

from fa.config import PROJECT_ROOT
from fa.data.database.guard import require_open
from fa.data.database.schema import (
    MIGRATION_COLUMNS,
    MIGRATIONS,
    REVIEW_COLUMN_REPAIRS,
    SCHEMA_VERSION,
)

log = logging.getLogger(__name__)

#: Default database location (code and data are kept apart on disk).
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "database" / "fund_analyzer.db"


class DatabaseError(RuntimeError):
    """Raised when the database cannot be opened, migrated or written."""


class DatabaseUpgradeRequired(DatabaseError):
    """The file on disk is older than this build's schema.

    Read-only callers must never migrate: an old file is reported instead, so a
    viewer cannot silently rewrite (and half-upgrade) a user's database.
    """


class ReadOnlyWALUnavailable(DatabaseError):
    """A non-empty WAL cannot be read safely without its shared-memory file.

    Reading such a database through ``immutable=1`` would silently return the
    last checkpointed snapshot, hiding committed rows.  The viewer refuses
    instead, and asks the operator to checkpoint or upgrade first.
    """


def default_db_path() -> Path:
    return Path(DEFAULT_DB_PATH)


def connect(path: str | Path | None = None, *, read_only: bool = False,
            allow_old_schema: bool = False,
            allow_production: bool = False) -> sqlite3.Connection:
    """Open the database, returning a ready connection.

    ``read_only=True`` opens the file with ``mode=ro`` (SQLite URI), so the
    operating system — not just a pragma — refuses writes.  It never runs a
    migration and refuses a path-less call: the caller must name the file it
    wants to inspect.  An outdated file raises
    :class:`DatabaseUpgradeRequired` instead of being upgraded behind the user's
    back.  ``PRAGMA query_only`` is kept as a second line of defence.

    A read-write connection to the production database is refused unless the
    caller passes ``allow_production=True`` (t67; see
    :mod:`fa.data.database.guard`).
    """
    if read_only and not path:
        raise DatabaseError("唯讀連線需要明確的資料庫路徑")
    db_path = Path(path) if path else default_db_path()
    if not read_only:
        require_open(db_path, allow_production=allow_production, tool="connect")
    if read_only and not db_path.exists():
        raise DatabaseError(f"找不到資料庫：{db_path}")
    if not read_only:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if read_only:
            conn = _connect_read_only(db_path)
        else:
            conn = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:  # pragma: no cover - filesystem failure
        raise DatabaseError(f"無法開啟資料庫 {db_path}: {exc}") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if read_only:
        version = _stored_version(conn)
        if version < SCHEMA_VERSION and not allow_old_schema:
            conn.close()
            raise DatabaseUpgradeRequired(
                f"此資料庫尚未升級（目前 schema {version}，需要 {SCHEMA_VERSION}）："
                f"{db_path}。唯讀檢視不會自動遷移，請先執行 "
                f"python scripts/upgrade_database.py --database \"{db_path}\" --yes")
        conn.execute("PRAGMA query_only = ON")
        return conn
    conn.execute("PRAGMA journal_mode = WAL")
    version = _stored_version(conn)
    if 0 < version < SCHEMA_VERSION:
        # QDII-D1: never migrate an existing file without a recoverable copy of
        # its db and sidecars.  A brand-new empty database has nothing to lose.
        _backup_before_migration(db_path)
    initialise(conn)
    return conn


def _migration_backup_paths(db_path: Path) -> tuple[Path, ...]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = Path(str(db_path) + f".bak-{stamp}")
    paths = [base]
    for suffix in ("-wal", "-shm"):
        if Path(str(db_path) + suffix).exists():
            paths.append(Path(str(base) + suffix))
    return tuple(paths)


def _backup_before_migration(db_path: Path) -> tuple[Path, ...]:
    """Copy the database (and existing sidecars) before an implicit upgrade."""
    sources = [db_path]
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            sources.append(sidecar)
    targets = _migration_backup_paths(db_path)
    created: list[Path] = []
    try:
        for source, target in zip(sources, targets):
            shutil.copy2(source, target)
            created.append(target)
    except OSError as exc:
        for path in created:
            path.unlink(missing_ok=True)
        raise DatabaseError(f"升級前備份失敗（{db_path}）: {exc}") from exc
    log.info("升級前已備份資料庫：%s", ", ".join(path.name for path in created))
    return tuple(created)


def _read_only_uri(db_path: Path) -> str:
    """SQLite URI that opens ``db_path`` with the OS-level read-only flag."""
    quoted = quote(db_path.resolve().as_posix(), safe="/:")
    return f"file:{quoted}?mode=ro"


def _sidecar(db_path: Path, suffix: str) -> Path:
    return Path(str(db_path) + suffix)


def _size_or_zero(path: Path) -> int:
    """File size in bytes, or 0 when the file is absent.

    ``exists()`` followed by ``stat()`` is a TOCTOU race: another process (or the
    test runner's parallel workers) can remove a ``-wal`` between the two calls.
    Measuring directly and tolerating ``FileNotFoundError`` keeps the semantics
    ("no -wal means no uncheckpointed rows") without ever raising.
    """
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _connect_read_only(db_path: Path) -> sqlite3.Connection:
    """Open ``db_path`` read-only without ever writing it.

    ``mode=ro`` lets SQLite read the WAL itself, but only while the shared
    memory file exists.  A non-empty WAL without ``-shm`` is refused: the
    ``immutable`` shortcut would return the last checkpointed snapshot and hide
    committed rows.  Only when the WAL is absent or empty may a failed
    ``mode=ro`` fall back to ``immutable=1``.
    """
    wal = _sidecar(db_path, "-wal")
    shm = _sidecar(db_path, "-shm")
    wal_size = _size_or_zero(wal)
    if wal_size > 0:
        if not shm.exists():
            raise ReadOnlyWALUnavailable(
                f"資料庫有未 checkpoint 的 WAL（{wal_size} bytes），但找不到 -shm；\n"
                "唯讀檢視無法安全讀取最新資料，也不會自動 checkpoint 或改用 immutable=1\n"
                "（那會靜默回退到最後 checkpoint）。請依序處理：\n"
                "(1) 關閉所有寫入者（GUI、CLI、背景腳本）後重試；\n"
                "(2) 或執行 python scripts/upgrade_database.py "
                f"--database \"{db_path}\" --yes\n"
                "    （會 checkpoint 並備份 -wal/-shm）；\n"
                "(3) 複製資料庫時請連同 -wal 與 -shm 一起複製。")
        try:
            return sqlite3.connect(_read_only_uri(db_path), uri=True)
        except sqlite3.OperationalError as exc:
            raise ReadOnlyWALUnavailable(
                "資料庫有未 checkpoint 的 WAL，唯讀連線無法取得共享鎖；"
                f"請先 checkpoint 後再試（{exc}）") from exc
    try:
        return sqlite3.connect(_read_only_uri(db_path), uri=True)
    except sqlite3.OperationalError:
        log.warning("唯讀開啟改用 immutable=1（WAL 不存在或為空）：%s", db_path)
        return sqlite3.connect(_read_only_uri(db_path) + "&immutable=1", uri=True)


def _stored_version(conn: sqlite3.Connection) -> int:
    """Version already on disk; 0 when the schema table has not been created."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if row is None:
        return 0
    value = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    return int(value["v"]) if value and value["v"] is not None else 0


def _current_version(conn: sqlite3.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    row = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    return int(row["v"]) if row and row["v"] is not None else 0


def _split_statements(sql: str) -> Iterable[str]:
    """Split a migration body into single statements, dropping ``--`` comments."""
    for chunk in str(sql or "").split(";"):
        lines = [
            line for line in chunk.splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        statement = "\n".join(lines).strip()
        if statement:
            yield statement


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _apply_columns(
    conn: sqlite3.Connection, columns: dict[str, dict[str, str]]
) -> None:
    """Add missing columns (SQLite has no ``ADD COLUMN IF NOT EXISTS``)."""
    for table, additions in columns.items():
        existing = _table_columns(conn, table)
        if not existing:
            continue  # table created by the SQL body will already have them
        for name, ddl in additions.items():
            if name in existing:
                continue
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            log.debug("遷移新增欄位 %s.%s", table, name)


def initialise(
    conn: sqlite3.Connection,
    *,
    _statement_hook: Callable[[str], None] | None = None,
) -> int:
    """Apply every pending migration; returns the resulting schema version.

    ``_statement_hook`` is a test seam used by the fault-injection tests: it is
    called with each statement right before execution, so a test can raise and
    assert that the whole migration rolled back.
    """
    version = _current_version(conn)
    for migration_version, sql in MIGRATIONS:
        if migration_version <= version:
            continue
        log.info("套用資料庫遷移 v%s", migration_version)
        if conn.in_transaction:
            conn.rollback()
        try:
            conn.execute("BEGIN IMMEDIATE")
            _apply_columns(conn, MIGRATION_COLUMNS.get(migration_version, {}))
            for statement in _split_statements(sql):
                if _statement_hook is not None:
                    _statement_hook(statement)
                conn.execute(statement)
            if migration_version == 12:
                _backfill_holdings_revisions(conn)
            conn.execute(
                "INSERT OR REPLACE INTO schema_version (version, applied_at) VALUES (?, ?)",
                (migration_version, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
        except Exception as exc:  # sqlite or injected failure
            conn.rollback()
            raise DatabaseError(f"資料庫遷移 v{migration_version} 失敗: {exc}") from exc
        version = migration_version
    # Deliberately narrow repair: `anomalies_json` was added to Migration 004
    # while V2.3.2 was still under review, so a database created by the earlier
    # build reports version 4 without the column.  Only this explicit list is
    # repaired.  Re-adding a Migration 002 column here would leave its backfill
    # SQL unrun and the database half-migrated, so MIGRATION_COLUMNS is never
    # replayed for an already-applied migration.
    if version >= 4:
        try:
            conn.execute("BEGIN IMMEDIATE")
            _apply_columns(conn, REVIEW_COLUMN_REPAIRS)
            conn.commit()
        except Exception as exc:  # pragma: no cover - defensive
            conn.rollback()
            raise DatabaseError(f"資料庫欄位修補失敗: {exc}") from exc
    _verify_integrity(conn)
    return version


def _verify_integrity(conn: sqlite3.Connection) -> None:
    """Run the two SQLite integrity checks required after any migration."""
    row = conn.execute("PRAGMA integrity_check").fetchone()
    result = str(row[0]) if row else "unknown"
    if result.lower() != "ok":
        raise DatabaseError(f"資料庫遷移後完整性檢查失敗: {result}")
    broken = conn.execute("PRAGMA foreign_key_check").fetchall()
    if broken:
        first = tuple(broken[0])
        raise DatabaseError(f"資料庫遷移後完整性檢查失敗: foreign_key_check {first}")


def _backfill_holdings_revisions(conn: sqlite3.Connection) -> None:
    """Materialise one revision for every legacy head row (idempotent).

    Runs inside the v12 migration transaction.  Provenance timestamps stay
    NULL: the old schema never recorded when the payload was fetched, and
    inventing ``fetched_at = created_at`` would fabricate history.
    """
    from fa.data.database.holdings_history import (  # local: avoid import cycle
        PROVIDER_YAHOO, content_digest, revision_id_for)
    from fa.data.qdii_market import SYMBOL_OVERRIDES
    from fa.models.asset import Asset, AssetType

    heads = conn.execute(
        "SELECT * FROM holdings_snapshots WHERE current_revision_id IS NULL"
    ).fetchall()
    for head in heads:
        snapshot_id = head["snapshot_id"]
        rows = conn.execute(
            """
            SELECT a.asset_id, a.ticker, a.name, a.asset_type, a.market,
                   a.currency, h.weight
              FROM holdings h JOIN assets a ON a.asset_id = h.asset_id
             WHERE h.snapshot_id = ? ORDER BY a.asset_id
            """,
            (snapshot_id,),
        ).fetchall()
        assets = [
            Asset(asset_id=row["asset_id"],
                  name=row["name"] or row["asset_id"],
                  asset_type=AssetType.parse(row["asset_type"]),
                  ticker=row["ticker"], market=row["market"],
                  currency=row["currency"] or "", weight=row["weight"],
                  asset_type_source="legacy:unknown")
            for row in rows
        ]
        total = sum(float(asset.weight) for asset in assets)
        scope = head["holdings_scope"] or "unknown_scope"
        if scope == "unknown_scope":
            scope = "top10" if len(assets) <= 10 else "partial"
        dtype = head["disclosure_date_type"] or "unknown"
        digest = content_digest(
            fund_code=head["fund_code"], quarter=head["quarter"],
            holding_date=head["holding_date"], disclosure_date=head["disclosure_date"],
            disclosure_date_type=dtype, source=head["source"] or "", assets=assets,
            holdings_scope=scope)
        revision_id = revision_id_for(head["fund_code"], head["quarter"], digest)
        conn.execute(
            """
            INSERT OR IGNORE INTO holdings_snapshot_revisions
                (revision_id, snapshot_id, fund_code, quarter, revision_no,
                 holding_date, disclosure_date, disclosure_date_type, source,
                 holdings_scope, total_reported_weight, created_at)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
            """,
            (revision_id, snapshot_id, head["fund_code"], head["quarter"],
             head["holding_date"], head["disclosure_date"], dtype,
             head["source"], scope, total,
             datetime.now().isoformat(timespec="seconds")),
        )
        for asset in assets:
            conn.execute(
                """
                INSERT OR IGNORE INTO holdings_revision_assets
                    (revision_id, asset_id, name, ticker, identifier, weight,
                     asset_type, asset_type_source, asset_type_confidence,
                     market, currency)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'legacy:unknown', NULL, ?, ?)
                """,
                (revision_id, asset.asset_id, asset.name, asset.ticker,
                 asset.ticker or asset.asset_id, float(asset.weight),
                 asset.asset_type.value, asset.market, asset.currency),
            )
        conn.execute(
            "UPDATE holdings_snapshots SET current_revision_id = ? WHERE snapshot_id = ?",
            (revision_id, snapshot_id))
    # Seed provider mappings from the legacy override table (D8): the new code
    # reads the table first and only falls back to SYMBOL_OVERRIDES.
    now = datetime.now().isoformat(timespec="seconds")
    for asset in conn.execute("SELECT asset_id, ticker FROM assets").fetchall():
        ticker = (asset["ticker"] or "").strip().upper()
        symbol = SYMBOL_OVERRIDES.get(ticker) or ticker
        status = "mapped" if symbol else "unmapped"
        conn.execute(
            """
            INSERT OR IGNORE INTO asset_symbol_mappings
                (asset_id, provider, provider_symbol, mapping_source,
                 mapping_version, mapping_status, updated_at)
            VALUES (?, ?, ?, 'legacy:override-table', 'v1', ?, ?)
            """,
            (asset["asset_id"], PROVIDER_YAHOO, symbol or ticker, status, now),
        )


def schema_version(conn: sqlite3.Connection) -> int:
    return _current_version(conn)


def expected_version() -> int:
    return SCHEMA_VERSION


def dumps(payload: object) -> str:
    """Stable JSON for the replayable input snapshot."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def loads(text: str) -> dict:
    return json.loads(text) if text else {}
