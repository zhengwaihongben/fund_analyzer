# -*- coding: utf-8 -*-
"""Tests for ``scripts/upgrade_production_to_schema12.py`` (S12-09).

Every test builds its own throw-away schema-11 database under ``%TEMP%``; the
production database is never opened.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.application import database_admin as database_admin_module  # noqa: E402
from fa.data.database import connection as connection_module  # noqa: E402
from fa.data.database import guard as guard_module  # noqa: E402
from fa.data.database.connection import (  # noqa: E402
    MIGRATION_COLUMNS,
    MIGRATIONS,
    _apply_columns,
    _current_version,
    _split_statements,
)
from fa.data.database.schema import SCHEMA_VERSION  # noqa: E402


def _load(name: str, filename: str):
    path = ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_schema11(path: Path) -> str:
    """Create a minimal but valid schema-11 database with one snapshot."""
    conn = sqlite3.connect(str(path))
    try:
        conn.row_factory = sqlite3.Row
        _current_version(conn)  # creates schema_version
        for version, sql in MIGRATIONS:
            if version > 11:  # fixture must stay schema 11
                break
            _apply_columns(conn, MIGRATION_COLUMNS.get(version, {}))
            for statement in _split_statements(sql):
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                         (version, "2026-01-01T00:00:00Z"))
        conn.execute(
            "INSERT INTO funds (fund_code, name, is_qdii, source, updated_at) VALUES (?,?,?,?,?)",
            ("017436", "Test Fund", 1, "eastmoney", "2026-01-01T00:00:00Z"))
        for index, (asset_id, ticker, weight) in enumerate(
                (("a1", "AAPL", 0.45), ("a2", "MSFT", 0.35))):
            conn.execute(
                "INSERT INTO assets (asset_id, ticker, name, asset_type, market, "
                "currency, created_at) VALUES (?,?,?,?,?,?,?)",
                (asset_id, ticker, ticker, "equity", "US", "USD",
                 f"2026-01-0{index + 1}T00:00:00Z"))
        conn.execute(
            "INSERT INTO holdings_snapshots (snapshot_id, fund_code, quarter, "
            "holding_date, disclosure_date, disclosure_date_estimated, source, "
            "created_at) VALUES (?,?,?,?,?,?,?,?)",
            ("snap1", "017436", "2026Q3", "2026-09-30", "2026-10-21", 1,
             "eastmoney-page", "2026-10-21T00:00:00Z"))
        for asset_id, weight in (("a1", 0.45), ("a2", 0.35)):
            conn.execute(
                "INSERT INTO holdings (snapshot_id, asset_id, weight) VALUES (?,?,?)",
                ("snap1", asset_id, weight))
        conn.commit()
    finally:
        conn.close()
    return _sha256(path)


def _pin_head_at_schema12() -> list:
    """Temporarily pin the in-process head at schema 12 (H4-E.1).

    Migration 013 raises ``SCHEMA_VERSION`` to 13, but this module exercises the
    historical v11 → v12 tool whose ``TARGET_SCHEMA`` is 12 and whose ``V1``
    check demands ``schema_version = [1 .. 12]``.  For the duration of one test
    the registered migrations are trimmed to ``<= 12`` and the version constant
    the connection layer compares against is set to 12, so the upgrade still
    rehearses the real v11 → v12 path.  The patchers are started by ``setUp`` and
    stopped by ``addCleanup``; ``test_the_global_head_is_still_schema_13`` proves
    that nothing leaks into other modules.
    """
    trimmed = tuple((version, sql) for version, sql in MIGRATIONS if version <= 12)
    return [
        mock.patch.object(connection_module, "MIGRATIONS", trimmed),
        mock.patch.object(connection_module, "SCHEMA_VERSION", 12),
        mock.patch.object(database_admin_module, "MIGRATIONS", trimmed),
        mock.patch.object(database_admin_module, "SCHEMA_VERSION", 12),
    ]


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="s12_test_"))
        self.addCleanup(self._cleanup)
        self.database = self.tmp / "fund_analyzer.db"
        self.source_sha = _make_schema11(self.database)
        self.backups = self.tmp / "backups"
        self.module = _load("upgrade_production_to_schema12", "upgrade_production_to_schema12.py")

    def _cleanup(self) -> None:
        import shutil
        for path in sorted(self.tmp.rglob("*"), reverse=True):
            try:
                path.unlink()
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *argv: str) -> int:
        return self.module.main(list(argv))

    def _upgrade(self) -> int:
        return self._run("--database", str(self.database), "--backup-dir",
                         str(self.backups), "--expect-sha", self.source_sha,
                         "--yes", "--no-verify-bundles")

    def _backup_dir(self) -> Path:
        groups = sorted(self.backups.glob("schema12_*"))
        self.assertTrue(groups, "backup directory missing")
        return groups[-1]


class _Schema12HeadTests(_Case):
    """Base for tests that run the v11 → v12 upgrade itself."""

    def setUp(self) -> None:
        super().setUp()
        for patcher in _pin_head_at_schema12():
            patcher.start()
            self.addCleanup(patcher.stop)


class DryRunTests(_Case):
    def test_dry_run_reports_plan_without_touching_the_file(self) -> None:
        before = _sha256(self.database)
        self.assertEqual(self._run("--database", str(self.database), "--dry-run"), 0)
        self.assertEqual(_sha256(self.database), before)


class VerifyOnlyTests(_Case):
    def test_verify_only_rejects_schema_11(self) -> None:
        self.assertEqual(self._run("--database", str(self.database), "--verify-only"), 1)


class UpgradeTests(_Schema12HeadTests):
    def test_upgrade_writes_report_and_passes_verify_only(self) -> None:
        self.assertEqual(self._upgrade(), 0)
        report = json.loads((self._backup_dir() / "upgrade_report.json").read_text("utf-8"))
        self.assertEqual(report["result"], "OK")
        self.assertTrue(report["rehearsal"]["counts_ok"])
        self.assertTrue(report["rehearsal"]["backfill_ok"])
        self.assertIs(report["identical_except_wallclock"], True)
        self.assertNotEqual(report["after"]["sha256"], self.source_sha)
        self.assertEqual(report["after"]["sha256"], _sha256(self.database))
        self.assertEqual(self._run("--database", str(self.database), "--verify-only",
                                   "--backup-dir", str(self.backups)), 0)

    def test_two_rehearsals_are_identical_except_wall_clock(self) -> None:
        self.assertEqual(self._upgrade(), 0)
        report = json.loads((self._backup_dir() / "upgrade_report.json").read_text("utf-8"))
        self.assertIn("rehearsal_2", report)
        self.assertIs(report["identical_except_wallclock"], True)


class RestoreTests(_Schema12HeadTests):
    def test_restore_round_trip_returns_to_the_source_bytes(self) -> None:
        upgraded = _sha256(self.database) if self._upgrade() == 0 else ""
        self.assertNotEqual(upgraded, self.source_sha)
        backup_dir = self._backup_dir()
        self.assertEqual(self._run("--database", str(self.database), "--backup-dir",
                                   str(self.backups), "--restore-from", str(backup_dir),
                                   "--allow-production", "--yes"), 0)
        self.assertEqual(_sha256(self.database), self.source_sha)


class GuardTests(_Case):
    def test_production_database_is_refused_without_allow_production(self) -> None:
        fake = self.database
        before = _sha256(fake)
        with mock.patch.object(guard_module, "PRODUCTION_DATABASE", fake.resolve()):
            code = self.module.main(["--database", str(fake), "--backup-dir",
                                     str(self.backups), "--expect-sha", before, "--yes"])
        self.assertEqual(code, 2)
        self.assertEqual(_sha256(fake), before)


class RehearsalFailureTests(_Case):
    def test_rehearsal_failure_stops_before_writing(self) -> None:
        before = _sha256(self.database)
        with mock.patch.object(self.module, "upgrade_database",
                               side_effect=self.module.UpgradeError("boom")):
            code = self._upgrade()
        self.assertEqual(code, 1)
        self.assertEqual(_sha256(self.database), before)
        groups = list(self.backups.glob("schema12_*"))
        self.assertTrue(groups)  # the backup is taken before the rehearsal
        self.assertFalse((groups[0] / "upgrade_report.json").exists())


class GlobalHeadTests(unittest.TestCase):
    """H4-E.1: the schema-12 pin must not leak out of the tests above."""

    def test_the_global_head_is_still_schema_13(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="s12_head_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        self.assertEqual(SCHEMA_VERSION, 14)
        self.assertEqual(connection_module.SCHEMA_VERSION, 14)
        self.assertEqual(database_admin_module.SCHEMA_VERSION, 14)
        self.assertEqual(max(version for version, _sql in MIGRATIONS), 14)
        conn = connection_module.connect(tmp / "fresh.db")
        try:
            self.assertEqual(connection_module.schema_version(conn), SCHEMA_VERSION)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
