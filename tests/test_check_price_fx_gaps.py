# -*- coding: utf-8 -*-
"""QDII-D2 D2-12: gap checker for price/FX series."""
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

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_price_fx_gaps.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_gaps", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SCRIPT = _load()


class GapTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "x.db"
        repository = Repository(self.path)
        repository.save_prices(PriceSeries(
            ticker="AAA", market="US", currency="USD",
            points=[PricePoint(price_date=day, close=10.0 + index)
                    for index, day in enumerate(
                        (date(2026, 11, 18), date(2026, 11, 19), date(2026, 11, 20),
                         date(2026, 11, 23), date(2026, 11, 24)))]))
        repository.close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_help_lists_scope_and_fail_on_warning(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            with self.assertRaises(SystemExit) as ctx:
                SCRIPT.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = buffer.getvalue()
        self.assertIn("--scope", text)
        self.assertIn("--fail-on-warning", text)

    def test_complete_series_reports_ok_and_exits_zero(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = SCRIPT.main(["--database", str(self.path),
                                "--start", "2026-11-18", "--end", "2026-11-24",
                                "--scope", "price"])
        self.assertEqual(code, 0)
        self.assertIn("GAPS: OK", buffer.getvalue())

    def test_json_payload_has_the_documented_keys(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = SCRIPT.main(["--database", str(self.path),
                                "--start", "2026-11-18", "--end", "2026-11-24",
                                "--scope", "both", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertIn("issues", payload)
        self.assertIn("window", payload)

    def test_fx_scope_without_rows_exits_zero(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = SCRIPT.main(["--database", str(self.path),
                                "--start", "2026-11-18", "--end", "2026-11-24",
                                "--scope", "fx"])
        self.assertEqual(code, 0)
        self.assertIn("GAPS: OK", buffer.getvalue())

    def test_missing_database_exits_2(self) -> None:
        missing = Path(self._tmp.name) / "nope.db"
        with contextlib.redirect_stderr(io.StringIO()):
            code = SCRIPT.main(["--database", str(missing)])
        self.assertEqual(code, 2)

    def test_script_opens_the_database_read_only(self) -> None:
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("mode=ro", source.replace(" ", ""))
        self.assertIn("GAPS: ", source)


if __name__ == "__main__":
    unittest.main()
