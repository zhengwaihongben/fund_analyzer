# -*- coding: utf-8 -*-
"""P3 A5: the research-bundle verification CLI end to end."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from tests.test_research_bundle import _Case

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_research_bundle.py"
LEGACY = ROOT / "docs" / "development" / "g_evidence" / "G6" / "sample_bundle"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120)


def _tamper_price(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "UPDATE market_prices SET close = close + 1.0 "
            "WHERE ticker = 'LLY' AND price_date = "
            "(SELECT MIN(price_date) FROM market_prices WHERE ticker = 'LLY')")
        conn.commit()
    finally:
        conn.close()


class VerifyCliTests(_Case):
    def test_a_valid_directory_exits_zero(self) -> None:
        self.export()
        done = _run(str(self.directory))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("驗證：OK", done.stdout)

    def test_a_valid_zip_exits_zero(self) -> None:
        zip_path = self.export()
        done = _run(str(zip_path))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("驗證：OK", done.stdout)

    def test_a_tampered_report_exits_one(self) -> None:
        self.export()
        report = self.directory / "report.md"
        report.write_text(report.read_text(encoding="utf-8") + "x",
                          encoding="utf-8", newline="\n")
        done = _run(str(self.directory))
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("驗證：FAILED", done.stdout)

    def test_a_missing_path_exits_two(self) -> None:
        done = _run(str(self.base / "missing.zip"))
        self.assertEqual(done.returncode, 2)
        self.assertIn("錯誤", done.stderr)

    def test_json_output_is_parseable(self) -> None:
        self.export()
        done = _run(str(self.directory), "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        payload = json.loads(done.stdout)
        self.assertEqual(
            set(payload),
            {"path", "ok", "bundle_version", "kind", "source_id",
             "schema_version", "git_commit", "files", "warnings",
             "data_snapshot", "error"})
        self.assertTrue(payload["ok"])
        self.assertGreaterEqual(payload["files"], 3)
        self.assertIn(payload["data_snapshot"], ("ok", "skipped"))

    def test_database_mismatch_exits_one(self) -> None:
        self.export()
        _tamper_price(self.path)
        done = _run(str(self.directory), "--database", str(self.path))
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("data_snapshot 不符", done.stdout)

    def test_strict_refuses_a_legacy_manifest(self) -> None:
        target = self.base / "legacy_bundle"
        shutil.copytree(LEGACY, target)
        done = _run(str(target), "--strict")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("驗證：FAILED", done.stdout)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
