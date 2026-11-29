# -*- coding: utf-8 -*-
"""G6-3: upgrades are explicit, backed up and never rewrite stored rows."""

from __future__ import annotations

import contextlib
import hashlib
import io
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.application import database_admin
from fa.data.database.connection import schema_version
from fa.data.database.schema import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "docs" / "development" / "v2.2.3_baseline" / "database_backup.db"
SEVEN = ROOT / "data" / "database" / "fund_analyzer.db.bak-20261126"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_script():
    """Load scripts/upgrade_database.py by path (the name `scripts` is taken)."""
    import importlib.util

    path = ROOT / "scripts" / "upgrade_database.py"
    spec = importlib.util.spec_from_file_location("_fa_upgrade_database", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(path))
    try:
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'")]
        return {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
                for name in names}
    finally:
        conn.close()


class _Fixture(unittest.TestCase):
    source = BASELINE

    def setUp(self) -> None:
        if not self.source.exists():  # pragma: no cover - repository fixture
            self.skipTest(f"缺少測試資料庫：{self.source}")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "upgrade.db"
        shutil.copy2(self.source, self.path)
        conn = sqlite3.connect(str(self.path))
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
        for suffix in ("-wal", "-shm"):
            side = Path(str(self.path) + suffix)
            if side.exists():
                side.unlink()


class PlanTests(_Fixture):
    def test_a_plan_reports_pending_migrations_without_writing(self) -> None:
        before = _digest(self.path)
        plan = database_admin.plan_upgrade(self.path)
        self.assertEqual(plan.target, SCHEMA_VERSION)
        self.assertLess(plan.current, plan.target)
        self.assertEqual(plan.migrations[-1], SCHEMA_VERSION)
        self.assertTrue(plan.migrations == tuple(range(plan.current + 1,
                                                      SCHEMA_VERSION + 1)))
        self.assertIn("research_experiments", plan.tables)
        self.assertEqual(_digest(self.path), before)

    def test_a_current_database_has_no_pending_work(self) -> None:
        database_admin.upgrade_database(self.path, confirm=True)
        plan = database_admin.plan_upgrade(self.path)
        self.assertTrue(plan.up_to_date)
        self.assertEqual(plan.migrations, ())

    def test_a_missing_file_is_reported(self) -> None:
        with self.assertRaises(database_admin.UpgradeError):
            database_admin.plan_upgrade(Path(self._tmp.name) / "nope.db")

    def test_an_unknown_target_is_refused(self) -> None:
        with self.assertRaises(database_admin.UpgradeError) as caught:
            database_admin.upgrade_database(self.path, to_version=99, confirm=True)
        self.assertIn("只支援升級到最新", str(caught.exception))


class UpgradeTests(_Fixture):
    def test_confirm_is_required_and_nothing_changes(self) -> None:
        before = _digest(self.path)
        with self.assertRaises(database_admin.UpgradeNotConfirmed):
            database_admin.upgrade_database(self.path)
        self.assertEqual(_digest(self.path), before)

    def test_an_upgrade_backs_up_and_keeps_every_row(self) -> None:
        before_rows = _counts(self.path)
        report = database_admin.upgrade_database(self.path, confirm=True)
        self.assertIsNotNone(report.backup_path)
        self.assertTrue(report.backup_path.exists())
        self.assertEqual(_digest(report.backup_path), report.before_sha256)
        self.assertNotEqual(report.before_sha256, report.after_sha256)
        conn = sqlite3.connect(str(self.path))
        try:
            stored = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
            self.assertEqual(stored, SCHEMA_VERSION)
        finally:
            conn.close()
        after_rows = _counts(self.path)
        for name, count in before_rows.items():
            if name == "schema_version":
                continue
            self.assertEqual(after_rows[name], count, name)
        self.assertGreater(len(after_rows), len(before_rows))

    def test_a_partial_target_is_refused_and_nothing_changes(self) -> None:
        current = database_admin.plan_upgrade(self.path).current
        before = _digest(self.path)
        before_rows = _counts(self.path)
        with self.assertRaises(database_admin.UpgradeError) as caught:
            database_admin.upgrade_database(self.path, to_version=current + 1,
                                            confirm=True)
        self.assertIn("只支援升級到最新", str(caught.exception))
        self.assertEqual(_digest(self.path), before)
        self.assertEqual(_counts(self.path), before_rows)
        self.assertEqual(database_admin.plan_upgrade(self.path).current, current)

    def test_the_latest_version_is_still_accepted(self) -> None:
        report = database_admin.upgrade_database(self.path,
                                                 to_version=SCHEMA_VERSION,
                                                 confirm=True)
        self.assertEqual(report.plan.target, SCHEMA_VERSION)

    def test_a_second_upgrade_is_idempotent(self) -> None:
        database_admin.upgrade_database(self.path, confirm=True)
        backups = len(list(self.path.parent.glob(self.path.name + ".bak-*")))
        again = database_admin.upgrade_database(self.path, confirm=True)
        self.assertIsNone(again.backup_path)
        self.assertEqual(again.before_sha256, again.after_sha256)
        self.assertEqual(len(list(self.path.parent.glob(self.path.name + ".bak-*"))),
                         backups)


class ScriptTests(_Fixture):
    def _run(self, *argv: str) -> tuple[int, str]:
        module = _load_script()

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = module.main(["--database", str(self.path), *argv])
        return code, buffer.getvalue()

    def test_dry_run_prints_the_plan_and_writes_nothing(self) -> None:
        before = _digest(self.path)
        code, output = self._run("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("目標 schema", output)
        self.assertEqual(_digest(self.path), before)

    def test_without_yes_the_script_exits_two(self) -> None:
        before = _digest(self.path)
        code, output = self._run()
        self.assertEqual(code, 2)
        self.assertIn("--yes", output)
        self.assertEqual(_digest(self.path), before)

    def test_yes_performs_the_upgrade(self) -> None:
        code, output = self._run("--yes")
        self.assertEqual(code, 0)
        self.assertIn("備份", output)
        self.assertEqual(database_admin.plan_upgrade(self.path).current, SCHEMA_VERSION)


class BackupRetentionTests(_Fixture):
    """P5: upgrade backups report their size and are pruned to ``keep`` groups."""

    def _write_group(self, directory: Path, stamp: str, *,
                     sidecar: bool = False) -> list[Path]:
        directory.mkdir(parents=True, exist_ok=True)
        files = []
        for suffix in [""] + (["-wal"] if sidecar else []):
            path = directory / f"upgrade.db.bak-{stamp}{suffix}"
            path.write_bytes(f"old backup {stamp}{suffix}".encode("utf-8"))
            files.append(path)
        return files

    def test_prune_keeps_the_newest_three_groups(self) -> None:
        directory = Path(self._tmp.name) / "backups"
        stamps = [f"2026010{index}T000000Z" for index in range(1, 6)]
        for stamp in stamps:
            self._write_group(directory, stamp, sidecar=(stamp == stamps[-1]))
        removed = database_admin.prune_backups(directory, "upgrade.db", keep=3)
        self.assertEqual(len(removed), 2)
        remaining = sorted(path.name for path in directory.iterdir())
        self.assertEqual(remaining, [
            f"upgrade.db.bak-{stamp}" for stamp in stamps[-3:]
        ] + [f"upgrade.db.bak-{stamps[-1]}-wal"])

    def test_prune_protects_the_fresh_backup(self) -> None:
        directory = Path(self._tmp.name) / "backups"
        stamps = [f"2026010{index}T000000Z" for index in range(1, 6)]
        for stamp in stamps:
            self._write_group(directory, stamp)
        protected = directory / f"upgrade.db.bak-{stamps[0]}"
        removed = database_admin.prune_backups(directory, "upgrade.db", keep=1,
                                               protect=protected)
        self.assertEqual(len(removed), 3)
        remaining = sorted(path.name for path in directory.iterdir())
        self.assertEqual(remaining, [f"upgrade.db.bak-{stamps[0]}",
                                     f"upgrade.db.bak-{stamps[-1]}"])

    def test_prune_zero_keeps_everything(self) -> None:
        directory = Path(self._tmp.name) / "backups"
        stamps = [f"2026010{index}T000000Z" for index in range(1, 6)]
        for stamp in stamps:
            self._write_group(directory, stamp)
        self.assertEqual(database_admin.prune_backups(directory, "upgrade.db", keep=0),
                         ())
        self.assertEqual(len(list(directory.iterdir())), 5)

    def test_an_upgrade_reports_the_backup_size_and_prunes_old_backups(self) -> None:
        directory = Path(self._tmp.name) / "backups"
        directory.mkdir()
        old = [directory / f"upgrade.db.bak-2025010{index}T000000Z"
               for index in range(1, 4)]
        for path in old:
            path.write_bytes(b"old backup")
        report = database_admin.upgrade_database(
            self.path, confirm=True, backup_dir=directory, keep_backups=1)
        self.assertIsNotNone(report.backup_path)
        backup_files = [report.backup_path] + [
            Path(str(report.backup_path) + suffix)
            for suffix in ("-wal", "-shm")
            if Path(str(report.backup_path) + suffix).exists()
        ]
        self.assertEqual(report.backup_size_bytes,
                         sum(path.stat().st_size for path in backup_files))
        self.assertGreater(report.backup_size_bytes, 0)
        self.assertEqual(len(report.removed_backups), 3)
        self.assertTrue(report.backup_path.exists())
        self.assertFalse(any(path.exists() for path in old))


@unittest.skipUnless(SEVEN.exists(), "需要 schema 7 備份")
class SchemaSevenTests(_Fixture):
    source = SEVEN

    def test_the_real_backup_upgrades_to_the_current_schema(self) -> None:
        plan = database_admin.plan_upgrade(self.path)
        self.assertLess(plan.current, SCHEMA_VERSION)
        before_rows = _counts(self.path)
        report = database_admin.upgrade_database(self.path, confirm=True)
        self.assertIsNotNone(report.backup_path)
        after_rows = _counts(self.path)
        for name, count in before_rows.items():
            if name == "schema_version":
                continue
            self.assertEqual(after_rows[name], count, name)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
