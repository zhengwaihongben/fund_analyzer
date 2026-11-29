# -*- coding: utf-8 -*-
"""QDII-D2 D2-11: read-only data quality audit CLI."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fa.data.database.repository import Repository
from fa.models.market_data import PricePoint, PriceSeries

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "audit_qdii_data_quality.py"


def _load():
    spec = importlib.util.spec_from_file_location("audit_quality", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SCRIPT = _load()


class AuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "x.db"
        repository = Repository(self.path)
        repository.save_prices(PriceSeries(
            ticker="AAA", market="US", currency="USD",
            points=[PricePoint(price_date=date(2026, 11, 20), close=10.0),
                    PricePoint(price_date=date(2026, 11, 23), close=10.5),
                    PricePoint(price_date=date(2026, 11, 24), close=11.0)]))
        repository.close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_help_lists_json_and_conflict_flags(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            with self.assertRaises(SystemExit) as ctx:
                SCRIPT.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = buffer.getvalue()
        self.assertIn("--json", text)
        self.assertIn("--check-conflicts", text)

    def test_missing_database_exits_2_without_a_traceback(self) -> None:
        missing = Path(self._tmp.name) / "nope.db"
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = SCRIPT.main(["--database", str(missing), "--json"])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err.getvalue())

    def test_json_report_has_all_sections(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = SCRIPT.main(["--database", str(self.path),
                                "--start", "2026-11-18", "--end", "2026-11-24",
                                "--json"])
        self.assertEqual(code, 0)
        report = json.loads(buffer.getvalue())
        for key in ("meta", "counts", "coverage", "gaps", "freshness",
                    "revisions", "inputs", "provider_health", "conflicts",
                    "summary"):
            self.assertIn(key, report)
        self.assertEqual(report["meta"]["schema_version"], 12)
        self.assertEqual(report["counts"]["market_prices"], 3)
        self.assertEqual(report["inputs"]["runs"], 0)
        self.assertEqual(report["conflicts"], [])

    def test_markdown_is_written_when_requested(self) -> None:
        target = Path(self._tmp.name) / "audit.md"
        with contextlib.redirect_stdout(io.StringIO()):
            code = SCRIPT.main(["--database", str(self.path),
                                "--start", "2026-11-18", "--end", "2026-11-24",
                                "--markdown", str(target)])
        self.assertEqual(code, 0)
        text = target.read_text(encoding="utf-8")
        self.assertIn("# QDII data quality audit", text)
        self.assertIn("schema_version: 12", text)

    def test_script_opens_the_database_read_only(self) -> None:
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("mode=ro", source.replace(" ", ""))
        self.assertNotIn("--apply", source)


if __name__ == "__main__":
    unittest.main()
