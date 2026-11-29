# -*- coding: utf-8 -*-
"""QDII-D1 CSV/JSON importer: validation, dry-run and revision append."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database.connection import connect
from fa.data.database.repository import Repository

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import_qdii_holdings.py"


def _load():
    spec = importlib.util.spec_from_file_location("import_qdii_holdings", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class ImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.database = self.dir / "x.db"
        connect(self.database).close()
        self.csv = self.dir / "holdings.csv"
        self.csv.write_text(
            "ticker,name,weight,asset_type,market,currency\n"
            "AAPL,Apple,0.06,equity,US,USD\n"
            "MSFT,Microsoft,0.04,equity,US,USD\n",
            encoding="utf-8",
        )
        self.module = _load()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, *extra, csv_path=None):
        out, err = io.StringIO(), io.StringIO()
        argv = [
            "--database", str(self.database), "--fund", "017436",
            "--csv", str(csv_path or self.csv), "--quarter", "2026Q3",
            "--holding-date", "2026-09-30", "--disclosure-date", "2026-10-21",
            *extra,
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.module.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_apply_stores_one_revision_with_provenance(self) -> None:
        code, out, _ = self._run(
            "--disclosure-type", "observed", "--disclosure-source", "eastmoney",
            "--disclosure-evidence", "sha256:abc", "--scope", "partial", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("IMPORT: OK revision_id=", out)
        repository = Repository(self.database)
        try:
            revisions = repository.load_snapshot_revisions("017436", "2026Q3")
            self.assertEqual(len(revisions), 1)
            revision = revisions[0]
            self.assertEqual(revision.disclosure_date_type, "observed")
            self.assertEqual(revision.disclosure_source, "eastmoney")
            self.assertEqual(revision.holdings_scope, "partial")
            self.assertEqual(revision.total_reported_weight, 0.1)
            self.assertTrue(revision.raw_payload_path.startswith("data/qdii_raw/"))
        finally:
            repository.close()

    def test_apply_writes_symbol_mappings_with_source_and_version(self) -> None:
        code, _, _ = self._run("--disclosure-type", "estimated", "--apply")
        self.assertEqual(code, 0)
        repository = Repository(self.database)
        try:
            mappings = repository.list_symbol_mappings("yahoo")
            by_asset = {item["asset_id"]: item for item in mappings}
            self.assertEqual(sorted(by_asset), ["AAPL", "MSFT"])
            for asset_id in ("AAPL", "MSFT"):
                self.assertEqual(by_asset[asset_id]["provider_symbol"], asset_id)
                self.assertEqual(by_asset[asset_id]["mapping_source"], "import")
                self.assertEqual(by_asset[asset_id]["mapping_version"], "1")
                self.assertEqual(by_asset[asset_id]["mapping_status"], "mapped")
            revision = repository.load_snapshot_revisions("017436", "2026Q3")[0]
            for asset in revision.assets:
                self.assertEqual(asset.provider_symbol, asset.asset_id)
                self.assertEqual(asset.mapping_status, "mapped")
        finally:
            repository.close()

    def test_dry_run_writes_nothing(self) -> None:
        code, out, _ = self._run("--disclosure-type", "estimated", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("DRY-RUN", out)
        repository = Repository(self.database)
        try:
            self.assertEqual(repository.load_snapshot_revisions("017436"), [])
        finally:
            repository.close()

    def test_observed_without_evidence_is_refused(self) -> None:
        code, _, err = self._run(
            "--disclosure-type", "observed", "--disclosure-source", "eastmoney",
            "--disclosure-evidence", "", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("disclosure-source", err)

    def test_weight_sum_over_one_is_refused(self) -> None:
        bad = self.dir / "bad.csv"
        bad.write_text("ticker,name,weight\nA,A,0.7\nB,B,0.5\n", encoding="utf-8")
        code, _, err = self._run("--disclosure-type", "estimated", "--apply",
                                 csv_path=bad)
        self.assertEqual(code, 2)
        self.assertIn("超過 100%", err)

    def test_duplicate_asset_id_is_refused(self) -> None:
        bad = self.dir / "dup.csv"
        bad.write_text("ticker,name,weight\nA,A,0.2\nA,B,0.3\n", encoding="utf-8")
        code, _, err = self._run("--disclosure-type", "estimated", "--apply",
                                 csv_path=bad)
        self.assertEqual(code, 2)
        self.assertIn("重複", err)

    def test_old_schema_is_refused_before_writing(self) -> None:
        old = self.dir / "old.db"
        conn = sqlite3.connect(old)
        conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO schema_version VALUES (11)")
        conn.commit()
        conn.close()
        out, err = io.StringIO(), io.StringIO()
        argv = [
            "--database", str(old), "--fund", "017436", "--csv", str(self.csv),
            "--quarter", "2026Q3", "--holding-date", "2026-09-30",
            "--disclosure-date", "2026-10-21",
            "--disclosure-type", "estimated", "--apply",
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.module.main(argv)
        self.assertEqual(code, 2)
        self.assertIn("upgrade_database", err.getvalue())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
