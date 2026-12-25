# -*- coding: utf-8 -*-
"""Production-database write protection (incident follow-ups 2026-11-29/30).

The tests never touch the real ``data/database/fund_analyzer.db``: a *fake*
production database is built in ``%TEMP%`` and
``guard.PRODUCTION_DATABASE`` is monkeypatched for the whole module, so the
guard logic is exercised on a disposable file (t67).  ``ScriptGuardTests``
still compares the SHA-256 before and after its class to prove nothing wrote it.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REAL_PRODUCTION = ROOT / "data" / "database" / "fund_analyzer.db"
#: Replaced by :func:`setUpModule` with a disposable fake.
PRODUCTION = REAL_PRODUCTION


def _load(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


from fa.data.database import Repository, connect  # noqa: E402
from fa.data.database import guard as guard_module  # noqa: E402

_FAKE_DIR: tempfile.TemporaryDirectory[str] | None = None
_PATCH: mock._patch | None = None


def setUpModule() -> None:
    global PRODUCTION, _FAKE_DIR, _PATCH
    _FAKE_DIR = tempfile.TemporaryDirectory()
    PRODUCTION = Path(_FAKE_DIR.name) / "fund_analyzer.db"
    conn = connect(PRODUCTION)  # initialise a complete schema before patching
    conn.close()
    _PATCH = mock.patch.object(guard_module, "PRODUCTION_DATABASE", PRODUCTION)
    _PATCH.start()


def tearDownModule() -> None:
    if _PATCH is not None:
        _PATCH.stop()
    if _FAKE_DIR is not None:
        _FAKE_DIR.cleanup()


class NormalisationTests(unittest.TestCase):
    def test_the_production_file_is_recognised_by_absolute_path(self) -> None:
        self.assertTrue(guard_module.is_production_database(PRODUCTION))

    def test_a_relative_spelling_is_recognised(self) -> None:
        relative = os.path.relpath(PRODUCTION, Path.cwd())
        self.assertTrue(guard_module.is_production_database(relative))

    def test_the_wal_and_shm_sidecars_count_as_the_same_database(self) -> None:
        for suffix in ("-wal", "-shm"):
            with self.subTest(suffix=suffix):
                self.assertTrue(guard_module.is_production_database(str(PRODUCTION) + suffix))

    def test_case_does_not_matter_on_windows(self) -> None:
        if os.name != "nt":
            self.skipTest("case folding is a Windows rule")
        self.assertTrue(guard_module.is_production_database(str(PRODUCTION).upper()))

    def test_a_copy_is_not_the_production_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "fund_analyzer.db"
            copy.write_bytes(b"")
            self.assertFalse(guard_module.is_production_database(copy))

    def test_a_backup_sibling_is_not_the_production_database(self) -> None:
        sibling = PRODUCTION.with_name(PRODUCTION.name + ".bak-20261129T000000Z")
        self.assertFalse(guard_module.is_production_database(sibling))

    def test_none_is_not_the_production_database(self) -> None:
        self.assertFalse(guard_module.is_production_database(None))


class RequireWritableTests(unittest.TestCase):
    def test_production_without_the_flag_is_refused(self) -> None:
        with self.assertRaises(guard_module.ProductionDatabaseError) as caught:
            guard_module.require_writable(PRODUCTION, allow_production=False, tool="probe")
        message = str(caught.exception)
        self.assertIn("--allow-production", message)
        self.assertIn("DB 複本", message)

    def test_production_with_the_flag_is_allowed(self) -> None:
        guard_module.require_writable(PRODUCTION, allow_production=True, tool="probe")

    def test_a_copy_is_allowed_without_the_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "copy.db"
            guard_module.require_writable(copy, allow_production=False, tool="probe")

    def test_require_open_points_at_the_read_only_recipe(self) -> None:
        with self.assertRaises(guard_module.ProductionDatabaseError) as caught:
            guard_module.require_open(PRODUCTION, allow_production=False, tool="connect")
        message = str(caught.exception)
        self.assertIn("read_only=True", message)
        self.assertIn("allow_old_schema=True", message)
        self.assertIn("--allow-production", message)


class RepositoryGuardTests(unittest.TestCase):
    """``Repository(path)`` and ``connect(path)`` must refuse production."""

    def test_repository_refuses_the_production_file(self) -> None:
        before = _sha256(PRODUCTION)
        with self.assertRaises(guard_module.ProductionDatabaseError) as caught:
            Repository(PRODUCTION)
        message = str(caught.exception)
        self.assertIn(str(PRODUCTION), message)
        self.assertIn("--allow-production", message)
        self.assertIn("read_only=True", message)
        self.assertEqual(_sha256(PRODUCTION), before)

    def test_connect_refuses_the_production_file(self) -> None:
        with self.assertRaises(guard_module.ProductionDatabaseError):
            connect(PRODUCTION)

    def test_read_only_connection_is_allowed(self) -> None:
        conn = connect(PRODUCTION, read_only=True, allow_old_schema=True)
        try:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertIsNotNone(conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone())
        finally:
            conn.close()

    def test_an_explicit_allow_production_opens_for_writing(self) -> None:
        repository = Repository(PRODUCTION, allow_production=True)
        try:
            repository.save_prices("AAPL", [("2026-11-27", 100.0)])
            rows = repository.connection.execute(
                "SELECT price_date FROM market_prices WHERE ticker = 'AAPL'").fetchall()
        finally:
            repository.close()
        self.assertEqual([row[0] for row in rows], ["2026-11-27"])

    def test_a_copy_still_opens_without_the_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "copy.db"
            repository = Repository(copy)
            try:
                repository.save_prices("MSFT", [("2026-11-27", 400.0)])
            finally:
                repository.close()
            self.assertTrue(copy.exists())


class ServiceEntryPointTests(unittest.TestCase):
    """The GUI backtest service must be allowed to open the production file.

    Regression 2026-12-10: ``run_strategy`` built its repository without
    ``allow_production=True``, so every 「執行回測」 died in ``connect`` with
    ``ProductionDatabaseError`` even though backfilling the same file worked.
    """

    def test_default_factory_opens_production_for_writing(self) -> None:
        from fa.application import backtesting as service

        self.assertEqual(service.count_runs(PRODUCTION), 0)


class ScriptGuardTests(unittest.TestCase):
    """Every writer must refuse production without ``--allow-production``."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.before_sha = guard_module.production_sha256()
        cls.p6 = _load("_fa_guard_p6", "p6_empirical_loop.py")
        cls.p2 = _load("_fa_guard_p2", "p2_a2_backfill.py")
        cls.importer = _load("_fa_guard_import", "import_qdii_holdings.py")
        cls.upgrade = _load("_fa_guard_upgrade", "upgrade_database.py")
        cls.ingest = _load("_fa_guard_ingest", "ingest_market_data.py")
        cls.report = _load("_fa_guard_report", "backtest_report.py")

    @classmethod
    def tearDownClass(cls) -> None:
        assert guard_module.production_sha256() == cls.before_sha, (
            "a guard test wrote the production database")

    def test_p6_apply_and_restore_refuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backup = str(Path(tmp) / "missing")
            self.assertEqual(self.p6.main(["apply", "--db", str(PRODUCTION),
                                           "--backup", backup]), 2)
            self.assertEqual(self.p6.main(["restore", "--db", str(PRODUCTION),
                                           "--backup", backup]), 2)

    def test_p6_apply_accepts_the_flag_and_stops_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backup = str(Path(tmp) / "missing")
            code = self.p6.main(["apply", "--db", str(PRODUCTION),
                                 "--backup", backup, "--i-have-authorisation",
                                 "--allow-production"])
            self.assertEqual(code, 1, "the missing backup must be the refusal reason")

    def test_p2_a2_apply_and_restore_refuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            backup = str(Path(tmp) / "missing")
            for command in ("apply", "restore"):
                with self.subTest(command=command):
                    argv = ["p2_a2_backfill.py", command, "--db", str(PRODUCTION),
                            "--backup", backup]
                    with mock.patch.object(sys, "argv", argv):
                        self.assertEqual(self.p2.main(), 2)

    def test_the_qdii_importer_refuses_before_reading_files(self) -> None:
        code = self.importer.main([
            "--database", str(PRODUCTION),
            "--fund", "017436", "--csv", "does-not-exist.csv",
            "--quarter", "2026Q3", "--holding-date", "2026-09-30",
            "--disclosure-date", "2026-10-21", "--disclosure-type", "observed",
            "--dry-run",
        ])
        self.assertEqual(code, 2)

    def test_upgrade_refuses_production_without_the_flag(self) -> None:
        self.assertEqual(self.upgrade.main(["--database", str(PRODUCTION), "--yes"]), 2)

    def test_upgrade_dry_run_does_not_need_the_flag(self) -> None:
        self.assertEqual(self.upgrade.main(["--database", str(PRODUCTION), "--dry-run"]), 0)

    def test_ingest_refuses_production_without_the_flag(self) -> None:
        self.assertEqual(self.ingest.main(["--database", str(PRODUCTION), "--years", "1"]), 2)

    def test_report_run_refuses_production_without_the_flag(self) -> None:
        self.assertEqual(self.report.main(["--db", str(PRODUCTION), "run",
                                           "--spec", "does-not-exist.json"]), 2)


if __name__ == "__main__":
    unittest.main()
