# -*- coding: utf-8 -*-
"""QDII-D1 migration 12: revisions, provenance columns and backfill."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fa.data.database.connection import _split_statements, connect, schema_version
from fa.data.database.repository import Repository
from fa.data.database.schema import MIGRATIONS, MIGRATION_012, SCHEMA_VERSION
from fa.models.asset import Asset, AssetType
from fa.models.holding import HoldingSnapshot


def _snapshot(weight: float = 0.5) -> HoldingSnapshot:
    return HoldingSnapshot(
        fund_code="000001",
        assets=[Asset(asset_id="A1", name="A", asset_type=AssetType.EQUITY,
                      ticker="A1", market="US", currency="USD", weight=weight)],
        quarter="2025Q1", holding_date=date(2025, 3, 31),
        disclosure_date=date(2025, 4, 21), source="probe",
    )


class SchemaTwelveTests(unittest.TestCase):
    def test_head_version_and_new_tables_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.db"
            conn = connect(path)
            try:
                self.assertEqual(SCHEMA_VERSION, 13)
                self.assertEqual(schema_version(conn), 13)
                names = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                conn.close()
        for name in ("holdings_snapshot_revisions", "holdings_revision_assets",
                     "asset_symbol_mappings"):
            self.assertIn(name, names)

    def test_new_columns_are_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "x.db")
            try:
                expected = {
                    "holdings_snapshots": {
                        "disclosure_date_type", "holdings_scope",
                        "current_revision_id"},
                    "estimation_runs": {
                        "holdings_revision_id", "holdings_pit_status", "strict_pit"},
                    "estimation_results": {
                        "holdings_coverage", "price_coverage", "fx_coverage"},
                }
                for table, columns in expected.items():
                    present = {row[1] for row in conn.execute(
                        f"PRAGMA table_info({table})")}
                    self.assertTrue(columns <= present, (table, columns - present))
            finally:
                conn.close()

    def test_migration_sql_names_the_revision_ledger(self) -> None:
        self.assertIn("raw_payload_hash", MIGRATION_012)
        self.assertIn("holdings_revision_assets", MIGRATION_012)


class BackfillTests(unittest.TestCase):
    def _downgrade_to_eleven(self, path: Path) -> None:
        """Keep a legacy head row, then pretend the file is still schema 11."""
        repository = Repository(path)
        repository.save_snapshot(_snapshot())
        repository.close()
        conn = sqlite3.connect(path)
        try:
            conn.execute(
                "UPDATE holdings_snapshots SET current_revision_id = NULL, "
                "disclosure_date_type = 'unknown', holdings_scope = 'unknown_scope'")
            conn.execute("DELETE FROM holdings_revision_assets")
            conn.execute("DELETE FROM holdings_snapshot_revisions")
            conn.execute("DELETE FROM asset_symbol_mappings")
            # schema_version keeps one row per applied migration; dropping the
            # row is what makes _stored_version() report 11 again.
            conn.execute("DELETE FROM schema_version WHERE version >= 12")
            conn.commit()
        finally:
            conn.close()

    def test_reopening_a_v11_file_backs_up_and_backfills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            self._downgrade_to_eleven(path)
            conn = connect(path)
            try:
                self.assertEqual(schema_version(conn), 13)
                rows = conn.execute(
                    "SELECT revision_no, disclosure_date_type, holdings_scope "
                    "FROM holdings_snapshot_revisions").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][0], 1)
                self.assertEqual(rows[0][1], "unknown")
                self.assertIn(rows[0][2], ("top10", "partial"))
                assets = conn.execute(
                    "SELECT asset_type_source FROM holdings_revision_assets").fetchall()
                self.assertEqual([row[0] for row in assets], ["legacy:unknown"])
                head = conn.execute(
                    "SELECT current_revision_id FROM holdings_snapshots").fetchone()
                self.assertTrue(head[0])
            finally:
                conn.close()
            backups = list(Path(tmp).glob("legacy.db.bak-*"))
            self.assertTrue(backups, "migration must copy the database first")

    def test_backfill_does_not_invent_a_fetch_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            self._downgrade_to_eleven(path)
            conn = connect(path)
            try:
                row = conn.execute(
                    "SELECT fetched_at, available_at FROM holdings_snapshot_revisions"
                ).fetchone()
            finally:
                conn.close()
            self.assertIsNone(row[0])
            self.assertIsNone(row[1])


class IntegrityTests(unittest.TestCase):
    def test_integrity_check_runs_after_the_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.db"
            conn = connect(path)
            try:
                self.assertEqual(
                    conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(
                    conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                conn.close()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
