# -*- coding: utf-8 -*-
"""QDII-D4：``fa.application.evaluation`` 的唯讀服務層。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.analysis import nav_evaluation as ne
from fa.application import evaluation

SCHEMA = """
CREATE TABLE funds (fund_code TEXT PRIMARY KEY, name TEXT, fund_type TEXT,
                    is_qdii INTEGER, source TEXT, updated_at TEXT);
CREATE TABLE estimation_runs (run_id TEXT PRIMARY KEY, fund_code TEXT,
    model_version TEXT, target_nav_date TEXT, base_nav_date TEXT,
    created_at TEXT, holdings_quarter TEXT, look_ahead_status TEXT,
    holdings_pit_status TEXT, strict_pit INTEGER);
CREATE TABLE estimation_results (run_id TEXT PRIMARY KEY, status TEXT,
    base_nav REAL, estimated_nav REAL, estimated_return REAL,
    coverage_ratio REAL, uncovered_weight REAL, data_quality TEXT,
    quality_score REAL);
CREATE TABLE estimation_inputs (run_id TEXT PRIMARY KEY, payload_json TEXT);
CREATE TABLE official_nav (fund_code TEXT, nav_date TEXT, nav REAL,
    source TEXT);
"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


class EvaluationServiceTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="d4_service_"))
        self.db = self.folder / "fixture.db"
        payloads = {
            "run-a": {"base_nav": 2.0, "holdings": {"scope": "top10"},
                      "assets": [{"weight": 1.0, "return_cny": 0.05,
                                  "status": "ok",
                                  "market": "US", "asset_type": "equity"}]},
            "run-b": {"base_nav": 2.0, "holdings": {"scope": "top10"},
                      "assets": []},
        }
        rows = [
            ("run-a", "000369", "2.2.0", "2026-11-19T00:00:00", "2026-11-18",
             "2026-11-19T01:00:00", "2026Q3", "unsafe", "unknown", 0),
            ("run-b", "000369", "2.2.0", "2026-11-18T00:00:00", "2026-11-17",
             "2026-11-18T01:00:00", "2026Q3", "unsafe", "unknown", 0),
            ("run-c", "017436", "2.2.0", "2026-11-18T00:00:00", "2026-11-17",
             "2026-11-18T02:00:00", "2026Q3", "unsafe", "unknown", 0),
        ]
        results = [
            ("run-a", "partial", 2.0, 2.1, 0.05, 0.9, 0.1, "low", 0.4),
            ("run-b", "partial", 2.0, 2.0, 0.0, 0.5, 0.5, "low", 0.4),
            ("run-c", "partial", 1.5, 1.52, 0.013, 0.8, 0.2, "medium", 0.6),
        ]
        connection = sqlite3.connect(self.db)
        connection.executescript(SCHEMA)
        connection.execute("INSERT INTO funds VALUES ("
                           "'000369','x','QDII',1,'test','2026-11-20')")
        connection.executemany("INSERT INTO estimation_runs VALUES "
                               "(?,?,?,?,?,?,?,?,?,?)", rows)
        connection.executemany("INSERT INTO estimation_results VALUES "
                               "(?,?,?,?,?,?,?,?,?)", results)
        connection.executemany(
            "INSERT INTO estimation_inputs VALUES (?,?)",
            [(run_id, json.dumps(payload, ensure_ascii=False))
             for run_id, payload in payloads.items()])
        connection.executemany(
            "INSERT INTO official_nav VALUES (?,?,?,?)",
            [("000369", "2026-11-19T00:00:00", 2.0, "eastmoney"),
             ("017436", "2026-11-18T00:00:00", 1.5, "eastmoney")])
        connection.commit()
        connection.close()

    def tearDown(self):
        import shutil

        shutil.rmtree(self.folder, ignore_errors=True)

    def test_01_load_samples_matches_by_exact_date(self):
        samples = evaluation.load_evaluation_samples(db_path=self.db)
        self.assertEqual(len(samples), 3)
        included = [s for s in samples if s.state == ne.STATE_INCLUDED]
        self.assertEqual(len(included), 2)
        pending = [s for s in samples if s.state == ne.STATE_PENDING]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].exclusion_reason, ne.REASON_OFFICIAL_MISSING)

    def test_02_fund_filter_limits_runs(self):
        samples = evaluation.load_evaluation_samples("017436", db_path=self.db)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].fund_code, "017436")

    def test_03_report_accounts_for_every_run(self):
        report = evaluation.evaluate_estimates(db_path=self.db, dedupe="none")
        self.assertEqual(report.total_runs, 3)
        self.assertEqual(report.duplicates_collapsed, 0)
        self.assertEqual(len(report.samples), 3)
        self.assertEqual(report.metrics["total"], 3)
        self.assertEqual(set(report.groups), set(ne.GROUP_KEYS))

    def test_04_replay_summary_covers_every_sample(self):
        report = evaluation.evaluate_estimates(db_path=self.db)
        replay = report.replay
        self.assertEqual(set(replay), {"ok", "not_replayable", "mismatch",
                                       "max_difference"})
        self.assertEqual(replay["ok"] + replay["not_replayable"]
                         + replay["mismatch"], len(report.samples))
        self.assertGreaterEqual(replay["ok"], 1)
        self.assertEqual(replay["not_replayable"], 2)

    def test_05_dedupe_latest_keeps_one_row_per_target_date(self):
        report = evaluation.evaluate_estimates(db_path=self.db, dedupe="latest")
        self.assertEqual(len(report.samples), 3)
        every = evaluation.evaluate_estimates(db_path=self.db, dedupe="none")
        self.assertEqual(len(every.samples), 3)

    def test_06_source_is_read_only_and_the_file_is_untouched(self):
        before = _sha256(self.db)
        evaluation.evaluate_estimates(db_path=self.db)
        self.assertEqual(_sha256(self.db), before)

    def test_07_a_write_through_the_service_connection_is_rejected(self):
        connection = evaluation._connect(self.db)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute(
                    "UPDATE official_nav SET nav = 9.9 WHERE fund_code='000369'")
        finally:
            connection.close()

    def test_08_artifacts_are_three_files(self):
        report = evaluation.evaluate_estimates(db_path=self.db)
        target = self.folder / "out"
        paths = evaluation.write_evaluation_artifacts(report, target)
        self.assertEqual(len(paths), 3)
        prefix = report.fund_code or "all"
        self.assertEqual(sorted(path.name for path in paths.values()), sorted([
            f"{prefix}_qdii_evaluation.md",
            f"{prefix}_qdii_evaluation_samples.csv",
            f"{prefix}_qdii_evaluation.json",
        ]))
        self.assertTrue((target / f"{prefix}_qdii_evaluation.md").exists())

    def test_09_csv_and_json_are_well_formed(self):
        report = evaluation.evaluate_estimates(db_path=self.db)
        paths = evaluation.write_evaluation_artifacts(report, self.folder / "out2")
        text = Path(paths["csv"]).read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(text[0], ",".join(ne.SAMPLE_COLUMNS))
        self.assertEqual(len(text) - 1, len(report.samples))
        payload = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
        for key in ("evaluation_version", "fund_code", "dedupe", "total_runs",
                    "duplicates_collapsed", "official_nav_sources", "metrics",
                    "groups", "versions", "replay", "samples"):
            self.assertIn(key, payload)


if __name__ == "__main__":
    unittest.main()
