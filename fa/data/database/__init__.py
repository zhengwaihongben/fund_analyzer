# -*- coding: utf-8 -*-
"""V2 database layer: schema, connection/migration and repository."""
from __future__ import annotations

from fa.data.database.connection import (
    DEFAULT_DB_PATH,
    DatabaseError,
    DatabaseUpgradeRequired,
    ReadOnlyWALUnavailable,
    connect,
    default_db_path,
    initialise,
    schema_version,
)
from fa.data.database.guard import (
    PRODUCTION_DATABASE,
    ProductionDatabaseError,
    ProductionDatabaseGuardError,
    is_production_database,
    require_open,
    require_writable,
)
from fa.data.database.repository import DuplicateRunError, Repository, snapshot_id_for
from fa.data.database.schema import MIGRATIONS, SCHEMA_VERSION

__all__ = [
    "DEFAULT_DB_PATH",
    "DatabaseError",
    "DatabaseUpgradeRequired",
    "ReadOnlyWALUnavailable",
    "connect",
    "default_db_path",
    "initialise",
    "schema_version",
    "DuplicateRunError",
    "Repository",
    "snapshot_id_for",
    "MIGRATIONS",
    "SCHEMA_VERSION",
    "PRODUCTION_DATABASE",
    "ProductionDatabaseError",
    "ProductionDatabaseGuardError",
    "is_production_database",
    "require_open",
    "require_writable",
]
