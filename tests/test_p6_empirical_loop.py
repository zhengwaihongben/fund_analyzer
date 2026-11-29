# -*- coding: utf-8 -*-
"""P6: the production write path must be auditable before it is authorised."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "p6_empirical_loop.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("_fa_p6_empirical_loop", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


p6 = _load_script()


def _fake_counts() -> dict[str, int]:
    return {table: 1 for table in p6.COUNT_TABLES}


class ExpectedCountsTests(unittest.TestCase):
    def test_expected_after_derives_69_runs(self) -> None:
        expected = p6._expected_after(20)
        self.assertEqual(expected["strategy_backtest_runs"], 69)
        self.assertEqual(p6.expected_runs(20), 20 + 3 + 4 + 42)
        self.assertEqual(expected["validation_folds"], 14)
        self.assertEqual(expected["validation_trials"], 28)


class BackupTests(unittest.TestCase):
    def _fixture(self, base: Path, *, sidecars: bool) -> tuple[Path, Path]:
        db = base / "fund_analyzer.db"
        db.write_bytes(b"database-bytes")
        if sidecars:
            (base / "fund_analyzer.db-wal").write_bytes(b"wal-bytes")
            (base / "fund_analyzer.db-shm").write_bytes(b"shm-bytes")
        return db, base / "out"

    def test_backup_writes_a_manifest_with_three_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db, out = self._fixture(base, sidecars=True)
            with mock.patch.object(p6, "_checks", return_value=(11, 30)), \
                    mock.patch.object(p6, "_counts", return_value=_fake_counts()):
                directory = p6.backup(db, out)
            manifest = json.loads((directory / "backup_manifest.json")
                                  .read_text(encoding="utf-8"))
            self.assertEqual(manifest["kind"], "p6-empirical")
            self.assertEqual(manifest["schema_version"], 11)
            self.assertEqual(manifest["tables"], 30)
            self.assertEqual(manifest["source"]["sha256"], p6.sha256_file(db))
            self.assertEqual(len(manifest["files"]), 3)
            for entry in manifest["files"]:
                self.assertFalse(entry["missing"])
                target = directory / entry["path"]
                self.assertEqual(entry["bytes"], target.stat().st_size)
                self.assertEqual(entry["sha256"], p6.sha256_file(target))
            self.assertEqual(manifest["row_counts"]["data_update_runs"], 1)
            self.assertEqual(manifest["plan"]["strategy_backtest_runs"], 69)
            self.assertEqual(manifest["plan"]["validation_studies_folds"], [7, 7])

    def test_backup_records_missing_sidecars_without_faking_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db, out = self._fixture(base, sidecars=False)
            with mock.patch.object(p6, "_checks", return_value=(11, 30)), \
                    mock.patch.object(p6, "_counts", return_value=_fake_counts()):
                directory = p6.backup(db, out)
            manifest = json.loads((directory / "backup_manifest.json")
                                  .read_text(encoding="utf-8"))
            missing = [entry["path"] for entry in manifest["files"]
                       if entry["missing"]]
            self.assertEqual(missing, ["fund_analyzer.db-wal",
                                       "fund_analyzer.db-shm"])
            self.assertFalse((directory / "fund_analyzer.db-wal").exists())
            self.assertFalse((directory / "fund_analyzer.db-shm").exists())


class VerifyCopyTests(unittest.TestCase):
    def test_verify_copy_rejects_a_wrong_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "loop.db"
            copy.write_bytes(b"copy")
            counts = _fake_counts()
            counts["strategy_backtest_runs"] = 20
            with mock.patch.object(p6, "_checks", return_value=(11, 30)), \
                    mock.patch.object(p6, "_counts", return_value=counts):
                with self.assertRaises(p6.ScriptError) as caught:
                    p6.verify_copy(copy, bundle_dir=Path(tmp) / "bundles")
        self.assertIn("counts 不符", str(caught.exception))
        self.assertIn("strategy_backtest_runs", str(caught.exception))


class ApplyGuardTests(unittest.TestCase):
    def test_apply_refuses_without_authorisation(self) -> None:
        stdout = io.StringIO()
        with self.assertRaises(SystemExit) as caught, \
                contextlib.redirect_stdout(stdout):
            p6.main(["apply", "--db", "missing.db",
                     "--backup", "missing.db"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("APPLY: refused — 需要 --i-have-authorisation",
                      stdout.getvalue())

    def test_apply_refuses_a_backup_from_a_different_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db, out = BackupTests()._fixture(base, sidecars=True)
            with mock.patch.object(p6, "_checks", return_value=(11, 30)), \
                    mock.patch.object(p6, "_counts", return_value=_fake_counts()):
                directory = p6.backup(db, out)
            db.write_bytes(b"changed-after-backup")
            stdout = io.StringIO()
            with self.assertRaises(SystemExit) as caught, \
                    contextlib.redirect_stdout(stdout):
                p6.apply(db, directory / "fund_analyzer.db",
                         i_have_authorisation=True)
            self.assertEqual(caught.exception.code, 2)
            self.assertIn("backup does not match the current database",
                          stdout.getvalue())


class RestoreTests(unittest.TestCase):
    def _backed_up(self, base: Path) -> tuple[Path, Path]:
        db = base / "fund_analyzer.db"
        db.write_bytes(b"original")
        (base / "fund_analyzer.db-wal").write_bytes(b"wal")
        (base / "fund_analyzer.db-shm").write_bytes(b"shm")
        with mock.patch.object(p6, "_checks", return_value=(11, 30)), \
                mock.patch.object(p6, "_counts", return_value=_fake_counts()):
            directory = p6.backup(db, base / "out")
        return db, directory

    def test_restore_round_trips_the_backup_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db, directory = self._backed_up(base)
            original = p6.sha256_file(db)
            db.write_bytes(b"corrupted")
            with contextlib.redirect_stdout(io.StringIO()):
                digest = p6.restore(db, directory)
            self.assertEqual(digest, original)
            self.assertEqual(db.read_bytes(), b"original")
            self.assertTrue((base / "fund_analyzer.db-wal").exists())

    def test_a_failed_copy_leaves_the_original_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db, directory = self._backed_up(base)
            db.write_bytes(b"still-here")
            with mock.patch.object(p6.shutil, "copy2",
                                   side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    p6.restore(db, directory)
            self.assertEqual(db.read_bytes(), b"still-here")
            self.assertFalse(
                (base / "fund_analyzer.db.restore-tmp").exists())

    def test_restore_refuses_a_tampered_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db, directory = self._backed_up(base)
            target = directory / "fund_analyzer.db"
            target.write_bytes(b"tampered")
            with self.assertRaises(p6.ScriptError) as caught:
                p6.restore(db, directory)
        self.assertIn("SHA-256 不符", str(caught.exception))


class VerifyTests(unittest.TestCase):
    def test_verify_rejects_a_database_without_the_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "fund_analyzer.db"
            db.write_bytes(b"empty")
            counts = _fake_counts()
            counts.update({table: 0 for table in p6.COUNT_TABLES})
            with mock.patch.object(p6, "_checks", return_value=(11, 30)), \
                    mock.patch.object(p6, "_counts", return_value=counts):
                with self.assertRaises(p6.ScriptError) as caught:
                    p6.verify(db, bundle_dir=Path(tmp) / "bundles")
        self.assertIn("counts 不符", str(caught.exception))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
