# -*- coding: utf-8 -*-
"""QDII-D1 audit script: revision counts and the strict exit code."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fa.data.database.connection import connect
from fa.data.database.repository import Repository
from fa.data.database.holdings_history import HoldingRevision
from fa.models.asset import Asset, AssetType

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_qdii_holdings.py"


def _load():
    spec = importlib.util.spec_from_file_location("audit_qdii_holdings", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _revision(kind: str, revision_no: int = 0) -> HoldingRevision:
    asset = Asset(asset_id="AAPL", name="Apple", asset_type=AssetType.EQUITY,
                  ticker="AAPL", market="US", currency="USD", weight=0.1)
    return HoldingRevision(
        fund_code="017436", quarter="2026Q3", revision_id=f"rev-{kind}",
        revision_no=revision_no, holding_date=date(2026, 9, 30),
        disclosure_date=date(2026, 10, 21), disclosure_date_type=kind,
        disclosure_source="eastmoney" if kind == "observed" else "rule:quarter_end+21",
        disclosure_evidence="sha256:abc" if kind == "observed" else "",
        source="probe", holdings_scope="partial", total_reported_weight=0.1,
        assets=[asset],
    )


class AuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.database = Path(self._tmp.name) / "x.db"
        connect(self.database).close()
        self.repository = Repository(self.database)
        self.module = _load()

    def tearDown(self) -> None:
        self.repository.close()
        self._tmp.cleanup()

    def _run(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.module.main(["--database", str(self.database), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_estimated_revision_is_listed_and_lenient_by_default(self) -> None:
        self.repository.save_snapshot_revision(_revision("estimated"))
        code, out, _ = self._run()
        self.assertEqual(code, 0)
        self.assertIn("017436 2026Q3", out)
        self.assertIn("latest_revision_no=1", out)
        self.assertIn("pit_status=estimated-disclosure", out)
        self.assertIn("AUDIT: OK", out)

    def test_strict_mode_fails_on_estimated_dates(self) -> None:
        self.repository.save_snapshot_revision(_revision("estimated"))
        code, _, err = self._run("--strict")
        self.assertEqual(code, 1)
        self.assertIn("AUDIT: FAILED", err)

    def test_observed_revision_passes_strict_mode(self) -> None:
        self.repository.save_snapshot_revision(_revision("observed"))
        code, _, _ = self._run("--strict")
        self.assertEqual(code, 0)

    def test_json_mode_reports_both_quarters(self) -> None:
        self.repository.save_snapshot_revision(_revision("observed"))
        code, out, _ = self._run("--json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        entry = payload["entries"][0]
        self.assertEqual(entry["fund_code"], "017436")
        self.assertEqual(entry["latest_revision_no"], 1)
        self.assertEqual(entry["disclosure_date_types"], ["observed"])
        self.assertEqual(entry["pit_status"], "verified-safe")


class RawProvenanceTests(unittest.TestCase):
    """QD2-F1: raw payload hash/path must be audited, not just counted."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.database = Path(self._tmp.name) / "x.db"
        connect(self.database).close()
        self.repository = Repository(self.database)
        self.module = _load()
        self.repository.save_snapshot_revision(_revision("observed"))

    def tearDown(self) -> None:
        self.repository.close()
        self._tmp.cleanup()

    def _run(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.module.main(["--database", str(self.database), *extra])
        return code, out.getvalue(), err.getvalue()

    def _corrupt(self, hash_value: str, path_value: str) -> None:
        self.repository._conn.execute(
            "UPDATE holdings_snapshot_revisions SET raw_payload_hash = ?, "
            "raw_payload_path = ?",
            (hash_value, path_value),
        )
        self.repository._conn.commit()

    def test_absent_hash_and_path_is_informational(self) -> None:
        code, out, err = self._run()
        self.assertEqual(code, 0)
        self.assertIn("raw_absent", out)
        self.assertNotIn("raw_hash_invalid", out)
        self.assertNotIn("raw_missing", out)
        self.assertEqual(err, "")

    def test_invalid_hash_and_missing_path_fail_the_audit(self) -> None:
        self._corrupt("deadbeef", "data/qdii_raw/017436/does_not_exist.json")
        code, out, err = self._run()
        self.assertEqual(code, 1)
        self.assertIn("raw_hash_invalid", out)
        self.assertIn("raw_missing", out)
        self.assertIn("AUDIT: FAILED", err)

    def test_valid_hash_and_existing_path_pass(self) -> None:
        payload = Path(self._tmp.name) / "payload.json"
        payload.write_text("{}", encoding="utf-8")
        self._corrupt("a" * 64, str(payload))
        code, out, _ = self._run()
        self.assertEqual(code, 0)
        self.assertNotIn("raw_hash_invalid", out)
        self.assertNotIn("raw_missing", out)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
