"""G6-2: a read-only viewer must see committed WAL rows, or refuse loudly."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fa.data.database.connection import (
    ReadOnlyWALUnavailable,
    connect,
    schema_version,
)
from fa.data.database.repository import Repository


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sidecar(path: Path, suffix: str) -> Path:
    return Path(str(path) + suffix)


class _WalCase(unittest.TestCase):
    """A schema-11 database plus a writer that leaves an uncheckpointed WAL."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "wal.db"
        repository = Repository(self.path)
        repository.close()
        self.writer = sqlite3.connect(str(self.path))
        self.writer.execute("PRAGMA journal_mode = WAL")
        self.writer.execute("CREATE TABLE wal_probe (x INTEGER NOT NULL)")
        self.writer.executemany("INSERT INTO wal_probe (x) VALUES (?)",
                                [(1,), (2,)])
        self.writer.commit()

    def tearDown(self) -> None:
        try:
            self.writer.close()
        except sqlite3.Error:
            pass
        super().tearDown()

    def _copy_without_shm(self) -> Path:
        target = Path(self._tmp.name) / "no_shm" / "copy.db"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.path, target)
        wal = _sidecar(self.path, "-wal")
        if wal.exists():
            shutil.copy2(wal, _sidecar(target, "-wal"))
        return target


class OpenWalTests(_WalCase):
    def test_a_live_wal_is_visible_through_a_read_only_connection(self) -> None:
        self.assertGreater(_sidecar(self.path, "-wal").stat().st_size, 0)
        self.assertTrue(_sidecar(self.path, "-shm").exists())
        conn = connect(self.path, read_only=True)
        try:
            rows = conn.execute("SELECT COUNT(*) FROM wal_probe").fetchone()[0]
            version = schema_version(conn)
        finally:
            conn.close()
        self.assertEqual(rows, 2)
        self.assertEqual(version, 12)

    def test_a_wal_without_its_shm_is_refused(self) -> None:
        copy = self._copy_without_shm()
        self.assertGreater(_sidecar(copy, "-wal").stat().st_size, 0)
        self.assertFalse(_sidecar(copy, "-shm").exists())
        before = _digest(copy)
        with self.assertRaises(ReadOnlyWALUnavailable) as caught:
            connect(copy, read_only=True)
        self.assertIn("WAL", str(caught.exception))
        self.assertIn("upgrade_database.py", str(caught.exception))
        self.assertEqual(_digest(copy), before)
        self.assertFalse(_sidecar(copy, "-shm").exists())

    def test_the_refusal_lists_the_recovery_steps(self) -> None:
        copy = self._copy_without_shm()
        with self.assertRaises(ReadOnlyWALUnavailable) as caught:
            connect(copy, read_only=True)
        message = str(caught.exception)
        self.assertIn("關閉所有寫入者", message)
        self.assertIn("複製資料庫時請連同 -wal 與 -shm", message)
        self.assertIn("immutable=1", message)

    def test_an_empty_wal_is_read_normally(self) -> None:
        self.writer.close()                      # checkpoint into the main file
        wal = _sidecar(self.path, "-wal")
        wal.write_bytes(b"")                     # a zero-length WAL is harmless
        conn = connect(self.path, read_only=True)
        try:
            rows = conn.execute("SELECT COUNT(*) FROM wal_probe").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, 2)

    def test_a_read_only_connection_cannot_write(self) -> None:
        conn = connect(self.path, read_only=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_fail (x INTEGER)")
        finally:
            conn.close()

    def test_the_source_database_is_never_modified(self) -> None:
        before = _digest(self.path)
        wal_before = _digest(_sidecar(self.path, "-wal"))
        conn = connect(self.path, read_only=True)
        conn.execute("SELECT COUNT(*) FROM wal_probe").fetchone()
        conn.close()
        self.assertEqual(_digest(self.path), before)
        self.assertEqual(_digest(_sidecar(self.path, "-wal")), wal_before)


class VanishingWalTests(_WalCase):
    """TOCTOU: another process can remove ``-wal`` between exists() and stat()."""

    def test_a_wal_that_disappears_before_stat_is_treated_as_empty(self) -> None:
        wal = _sidecar(self.path, "-wal")
        self.assertGreater(wal.stat().st_size, 0)
        original_stat = Path.stat
        original_exists = Path.exists

        def vanishing_stat(path: Path, *args, **kwargs):
            if path == wal:
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return original_stat(path, *args, **kwargs)

        def exists_just_before(path: Path) -> bool:
            # exists() already answered True; the file vanishes before stat().
            if path == wal:
                return True
            return original_exists(path)

        with mock.patch.object(Path, "stat", vanishing_stat), \
                mock.patch.object(Path, "exists", exists_just_before):
            conn = connect(self.path, read_only=True)
            try:
                rows = conn.execute("SELECT COUNT(*) FROM wal_probe").fetchone()[0]
            finally:
                conn.close()
        self.assertEqual(rows, 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
