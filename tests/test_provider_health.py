# -*- coding: utf-8 -*-
"""QDII-D2 D2-05: provider health from stored evidence."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fa.data.database.repository import Repository
from fa.data.provider_health import (
    ERROR_KINDS,
    HEALTH_STATES,
    provider_health,
)

import importlib.util


def _load_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "provider_health.py"
    spec = importlib.util.spec_from_file_location("provider_health_script", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SCRIPT = _load_script()
KEYS = {
    "provider", "kind", "status", "capability", "delay_minutes",
    "auth_required", "checked_at", "last_success_at", "last_error",
    "error_kind", "stored_last_date", "lag_sessions", "notes",
}


class ProviderHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "x.db"
        Repository(self.path).close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_vocabularies_are_fixed(self) -> None:
        self.assertEqual(set(HEALTH_STATES), {"ok", "degraded", "unknown"})
        self.assertIn("timeout", ERROR_KINDS)
        self.assertIn("db-missing", ERROR_KINDS)

    def test_empty_database_is_unknown_with_every_key(self) -> None:
        info = provider_health("price", database=self.path)
        self.assertEqual(set(info), KEYS)
        self.assertEqual(info["status"], "unknown")
        self.assertIsNone(info["last_success_at"])
        self.assertIsNone(info["stored_last_date"])

    def test_missing_database_is_unknown_and_the_cli_exits_3(self) -> None:
        missing = Path(self._tmp.name) / "nope.db"
        info = provider_health("fx", database=missing)
        self.assertEqual(info["status"], "unknown")
        self.assertEqual(info["error_kind"], "db-missing")
        code = SCRIPT.main(["--kind", "fx", "--database", str(missing), "--json"])
        self.assertEqual(code, 3)

    def test_failed_run_keeps_the_error_and_never_reads_ok(self) -> None:
        repository = Repository(self.path)
        conn = repository.connection
        conn.execute(
            "INSERT INTO data_update_runs (update_id, kind, mode, status, requested_at, "
            "finished_at, errors_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("r1", "price", "missing", "error", "2026-11-25T00:00:00+00:00",
             "2026-11-25T00:01:00+00:00", '["timeout: yahoo"]'))
        conn.commit()
        repository.close()
        info = provider_health("price", database=self.path)
        self.assertIn(info["status"], HEALTH_STATES)
        self.assertNotEqual(info["status"], "ok")
        self.assertIsNotNone(info["last_error"])
        self.assertIn(info["error_kind"], ERROR_KINDS)

    def test_source_opens_the_database_read_only(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "fa" / "data"
                  / "provider_health.py").read_text(encoding="utf-8")
        self.assertIn("mode=ro", source)


if __name__ == "__main__":
    unittest.main()
