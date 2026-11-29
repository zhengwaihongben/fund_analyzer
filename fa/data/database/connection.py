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
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote

from fa.config import PROJECT_ROOT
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
            allow_old_schema: bool = False) -> sqlite3.Connection:
    """Open the database, returning a ready connection.

    ``read_only=True`` opens the file with ``mode=ro`` (SQLite URI), so the
    operating system — not just a pragma — refuses writes.  It never runs a
    migration and refuses a path-less call: the caller must name the file it
    wants to inspect.  An outdated file raises
    :class:`DatabaseUpgradeRequired` instead of being upgraded behind the user's
    back.  ``PRAGMA query_only`` is kept as a second line of defence.
    """
    if read_only and not path:
        raise DatabaseError("唯讀連線需要明確的資料庫路徑")
    db_path = Path(path) if path else default_db_path()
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
    initialise(conn)
    return conn


def _read_only_uri(db_path: Path) -> str:
    """SQLite URI that opens ``db_path`` with the OS-level read-only flag."""
    quoted = quote(db_path.resolve().as_posix(), safe="/:")
    return f"file:{quoted}?mode=ro"


def _sidecar(db_path: Path, suffix: str) -> Path:
    return Path(str(db_path) + suffix)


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
    wal_size = wal.stat().st_size if wal.exists() else 0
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
    return version


def schema_version(conn: sqlite3.Connection) -> int:
    return _current_version(conn)


def expected_version() -> int:
    return SCHEMA_VERSION


def dumps(payload: object) -> str:
    """Stable JSON for the replayable input snapshot."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def loads(text: str) -> dict:
    return json.loads(text) if text else {}
