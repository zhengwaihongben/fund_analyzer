# -*- coding: utf-8 -*-
"""A6: the ``scripts/compare_runs.py`` CLI (subprocess, real database)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fa.backtesting import run_backtest
from fa.data.database.repository import Repository
from tests.fixtures.backtesting import NOW, build_store, make_spec

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "compare_runs.py"


class _CliCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "compare.db"
        repository = Repository(self.db)
        try:
            store = build_store(repository, days=40)
            first, _ = run_backtest(
                make_spec(store, sessions=40), repository, now=NOW)
            second, _ = run_backtest(
                make_spec(store, sessions=40, drift_threshold=0.0,
                          spec_id="fixture-secondary"), repository, now=NOW)
            third, _ = run_backtest(
                make_spec(store, sessions=40, drift_threshold=0.02,
                          spec_id="fixture-third"), repository, now=NOW)
        finally:
            repository.close()
        self.run_ids = [first.run_id, second.run_id, third.run_id]

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], cwd=ROOT,
            capture_output=True, text=True, encoding="utf-8", timeout=120)


class HelpTests(_CliCase):
    def test_help_lists_the_options(self) -> None:
        completed = self.run_cli("--help")
        self.assertEqual(completed.returncode, 0)
        for option in ("--runs", "--database", "--rank-by", "--md", "--json"):
            self.assertIn(option, completed.stdout)


class ValidationTests(_CliCase):
    def test_one_run_is_a_usage_error(self) -> None:
        completed = self.run_cli(
            "--runs", self.run_ids[0], "--database", str(self.db))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("至少需要 2 筆回測", completed.stderr)

    def test_seven_runs_are_rejected_before_the_database(self) -> None:
        ids = ",".join([f"run-{index}" for index in range(7)])
        completed = self.run_cli("--runs", ids, "--database", str(self.db))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("最多 6 筆回測", completed.stderr)

    def test_duplicate_ids_are_rejected(self) -> None:
        same = self.run_ids[0]
        completed = self.run_cli(
            "--runs", f"{same},{same}", "--database", str(self.db))
        self.assertEqual(completed.returncode, 2)
        self.assertIn("run_id 重複", completed.stderr)

    def test_missing_run_is_an_io_error(self) -> None:
        completed = self.run_cli(
            "--runs", f"{self.run_ids[0]},does-not-exist",
            "--database", str(self.db))
        self.assertEqual(completed.returncode, 1)
        self.assertIn("找不到回測紀錄", completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)

    def test_missing_database_is_an_io_error(self) -> None:
        missing = Path(self._tmp.name) / "nope.db"
        completed = self.run_cli(
            "--runs", f"{self.run_ids[0]},{self.run_ids[1]}",
            "--database", str(missing))
        self.assertEqual(completed.returncode, 1)
        self.assertIn("找不到資料庫", completed.stderr)


class OutputTests(_CliCase):
    def test_json_contract(self) -> None:
        completed = self.run_cli(
            "--runs", f"{self.run_ids[0]},{self.run_ids[1]}",
            "--database", str(self.db), "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(len(payload["run_ids"]), 2)
        self.assertEqual(payload["rank_by"], "sharpe")
        self.assertEqual(payload["alignment"], "intersection")
        self.assertEqual(len(payload["runs"]), 2)
        entry = payload["runs"][0]
        for key in ("rank", "run_id", "spec_id", "model_version", "start",
                    "end", "sessions", "aligned_sessions", "total_return",
                    "metrics", "benchmark", "excess_return", "grade",
                    "data_fingerprint"):
            self.assertIn(key, entry)

    def test_markdown_goes_to_stdout(self) -> None:
        completed = self.run_cli(
            "--runs", f"{self.run_ids[0]},{self.run_ids[1]},{self.run_ids[2]}",
            "--database", str(self.db))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(completed.stdout.startswith("# 多組回測比較（3 筆"))

    def test_md_writes_utf8_crlf_and_reports_the_path(self) -> None:
        target = Path(self._tmp.name) / "out" / "comparison.md"
        completed = self.run_cli(
            "--runs", f"{self.run_ids[0]},{self.run_ids[1]}",
            "--database", str(self.db), "--md", str(target))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("已匯出：", completed.stdout)
        raw = target.read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertIn("# 多組回測比較".encode("utf-8"), raw)


if __name__ == "__main__":
    unittest.main()
