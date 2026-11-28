# -*- coding: utf-8 -*-
"""Explicit, auditable database upgrades (G6-3).

A viewer must never migrate; an operator decides when a file moves to a newer
schema.  This module exposes the plan (read-only) and an upgrade that requires
confirmation, takes a backup and proves that stored rows were not rewritten.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from fa.data.database.connection import connect, schema_version
from fa.data.database.schema import MIGRATIONS, SCHEMA_VERSION

__all__ = [
    "UpgradeError",
    "UpgradeNotConfirmed",
    "UpgradePlan",
    "UpgradeReport",
    "plan_upgrade",
    "upgrade_database",
]

_TABLE_PATTERN = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)",
                            re.IGNORECASE)

#: Tables whose row count legitimately changes during a migration.
_BOOKKEEPING = frozenset({"schema_version"})


class UpgradeError(RuntimeError):
    """The upgrade cannot be planned or completed safely."""


class UpgradeNotConfirmed(UpgradeError):
    """Writing the file requires ``confirm=True``."""


@dataclass(frozen=True)
class UpgradePlan:
    path: Path
    current: int
    target: int
    migrations: tuple[int, ...]
    tables: tuple[str, ...]

    @property
    def up_to_date(self) -> bool:
        return self.current >= self.target


@dataclass(frozen=True)
class UpgradeReport:
    plan: UpgradePlan
    before_sha256: str
    after_sha256: str
    backup_path: Path | None
    row_counts: Mapping[str, int]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            for name in names}


def _db_path(path: str | Path) -> Path:
    resolved = Path(path)
    if not resolved.exists():
        raise UpgradeError(f"找不到資料庫：{resolved}")
    return resolved


def plan_upgrade(path: str | Path) -> UpgradePlan:
    """Describe the pending migrations without writing anything."""
    resolved = _db_path(path)
    conn = connect(resolved, read_only=True, allow_old_schema=True)
    try:
        current = schema_version(conn)
    finally:
        conn.close()
    if current > SCHEMA_VERSION:
        raise UpgradeError(
            f"資料庫版本 {current} 高於此程式支援的 {SCHEMA_VERSION}；不支援降級")
    pending = [(version, sql) for version, sql in MIGRATIONS
               if current < version <= SCHEMA_VERSION]
    tables: list[str] = []
    for _version, sql in pending:
        for name in _TABLE_PATTERN.findall(sql):
            if name not in tables:
                tables.append(name)
    return UpgradePlan(path=resolved, current=current, target=SCHEMA_VERSION,
                       migrations=tuple(version for version, _ in pending),
                       tables=tuple(tables))


def _backup(resolved: Path, backup_dir: Path | None) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target_dir = Path(backup_dir) if backup_dir else resolved.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{resolved.name}.bak-{stamp}"
    shutil.copy2(resolved, target)
    for suffix in ("-wal", "-shm"):
        side = Path(str(resolved) + suffix)
        if side.exists():
            shutil.copy2(side, Path(str(target) + suffix))
    return target


def upgrade_database(path: str | Path, *, to_version: int | None = None,
                     confirm: bool = False,
                     backup_dir: str | Path | None = None) -> UpgradeReport:
    """Apply pending migrations after a backup; never rewrites stored rows."""
    resolved = _db_path(path)
    if to_version is not None and int(to_version) != SCHEMA_VERSION:
        # ``connect()`` always applies every registered migration, so a
        # partial upgrade target cannot be honoured; refuse instead of
        # silently overshooting it.
        raise UpgradeError(f"目前只支援升級到最新 schema {SCHEMA_VERSION}")
    plan = plan_upgrade(resolved)
    target = SCHEMA_VERSION
    before = _sha256(resolved)
    if plan.current >= target:
        counts = _counts_read_only(resolved)
        return UpgradeReport(plan=plan, before_sha256=before, after_sha256=before,
                             backup_path=None, row_counts=counts)
    if not confirm:
        raise UpgradeNotConfirmed(
            "升級會寫入資料庫；請加 --yes（或 confirm=True）確認")
    backup = _backup(resolved, Path(backup_dir) if backup_dir else None)
    before_counts = _counts_read_only(resolved)
    conn = connect(resolved)
    try:
        applied = schema_version(conn)
        after_counts = _table_counts(conn)
    finally:
        conn.close()
    if applied < target:
        raise UpgradeError(f"升級未完成：schema {applied}，目標 {target}")
    for name, count in before_counts.items():
        if name in _BOOKKEEPING:
            continue
        if after_counts.get(name) != count:
            raise UpgradeError(
                f"升級改動了既有資料表 {name}（{count} → {after_counts.get(name)}）")
    return UpgradeReport(plan=plan, before_sha256=before,
                         after_sha256=_sha256(resolved), backup_path=backup,
                         row_counts=after_counts)


def _counts_read_only(path: Path) -> dict[str, int]:
    conn = connect(path, read_only=True, allow_old_schema=True)
    try:
        return _table_counts(conn)
    finally:
        conn.close()
