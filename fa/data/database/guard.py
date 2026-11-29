# -*- coding: utf-8 -*-
"""Production-database write protection (incident 2026-11-29 follow-up).

The QDII-D1 probing session accidentally wrote a few estimate runs and quote
rows into ``data/database/fund_analyzer.db`` (see
``docs/development/incident_20261129_production_db_write.md``).  Every script
that can write a database now refuses the production file unless the caller
passes ``--allow-production`` explicitly.

Rules for developers (also recorded in ``docs/development/database_safety.md``):

* probes, tests and rehearsals always run against a *copy* of the database;
* only ``mode=ro`` / ``read_only=True`` connections may open production for
  reading;
* a write tool aimed at production needs ``--allow-production`` (and the
  workflow-specific authorisation flag, e.g. ``--i-have-authorisation``).
"""
from __future__ import annotations

import os
from pathlib import Path

PRODUCTION_ROOT = Path(__file__).resolve().parents[3]
PRODUCTION_DATABASE = PRODUCTION_ROOT / "data" / "database" / "fund_analyzer.db"
_SIDECARS = ("-wal", "-shm")


class ProductionDatabaseError(RuntimeError):
    """The target is the production database but the caller did not opt in."""


#: Alias requested by the t67 guard contract (same exception type).
ProductionDatabaseGuardError = ProductionDatabaseError


def _normalise(path: str | os.PathLike[str]) -> str:
    candidate = Path(path).expanduser()
    try:
        resolved = candidate.resolve()
    except OSError:  # pragma: no cover - resolve rarely fails on POSIX/Windows
        resolved = candidate.absolute()
    text = str(resolved)
    for suffix in _SIDECARS:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return os.path.normcase(text)


def is_production_database(path: str | os.PathLike[str] | None) -> bool:
    """True when *path* names ``data/database/fund_analyzer.db`` (any spelling).

    Relative paths are resolved against the current directory, case is ignored
    on Windows, and the ``-wal`` / ``-shm`` sidecars count as the same database.
    """
    if path is None:
        return False
    try:
        return _normalise(path) == _normalise(PRODUCTION_DATABASE)
    except (TypeError, ValueError):
        return False


def require_writable(
    path: str | os.PathLike[str] | None,
    *,
    allow_production: bool,
    tool: str,
) -> None:
    """Refuse a production target unless the caller passed the opt-in flag.

    Read-only tools should not call this; they open the database with
    ``mode=ro`` / ``read_only=True`` instead.
    """
    if allow_production or not is_production_database(path):
        return
    raise ProductionDatabaseError(
        f"{tool}：目標是正式資料庫 {PRODUCTION_DATABASE}；"
        "探測、測試與演練請改用 DB 複本；若確定要寫入正式庫，請加上 --allow-production"
    )


def require_open(
    path: str | os.PathLike[str] | None,
    *,
    allow_production: bool,
    tool: str,
) -> None:
    """Refuse a read-write open of the production database (t67).

    ``connect()`` applies pending migrations on a read-write connection, so an
    accidental ``Repository(path)`` against production silently rewrites the
    schema.  Callers that really mean it pass ``allow_production=True``.
    """
    if allow_production or not is_production_database(path):
        return
    detected = Path(path).expanduser() if path is not None else PRODUCTION_DATABASE
    raise ProductionDatabaseError(
        f"{tool}：偵測到目標是正式資料庫 {detected}（={PRODUCTION_DATABASE}）；"
        "讀取請改用 read_only=True 搭配 allow_old_schema=True，"
        "確要寫入請加上 --allow-production（Repository(..., allow_production=True)）"
    )


def production_sha256() -> str:
    """SHA-256 of the production database file (for guard tests and reports)."""
    import hashlib

    digest = hashlib.sha256()
    with PRODUCTION_DATABASE.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "PRODUCTION_DATABASE",
    "PRODUCTION_ROOT",
    "ProductionDatabaseError",
    "ProductionDatabaseGuardError",
    "is_production_database",
    "production_sha256",
    "require_open",
    "require_writable",
]
