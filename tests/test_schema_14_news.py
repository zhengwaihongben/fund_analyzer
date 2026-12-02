# -*- coding: utf-8 -*-
"""Schema migration 14: sector news tables and their repository round-trips."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database import schema as schema_module
from fa.data.database.connection import _split_statements, connect, schema_version
from fa.data.database.repository import DatabaseError, NewsSearchExists, Repository
from fa.data.database.schema import MIGRATION_014, MIGRATIONS, SCHEMA_VERSION

NEW_TABLES = ("asset_sectors", "news_searches", "news_reports")


def _build_v13_database(path: Path) -> None:
    """Replay migrations 1..13 so the file reports schema 13 with real v13 DDL."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            " version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        for version, sql in MIGRATIONS:
            if version > 13:
                break
            for table, additions in schema_module.MIGRATION_COLUMNS.get(
                version, {}
            ).items():
                existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                for name, ddl in additions.items():
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            conn.executescript(sql)
            if version == 12:
                from fa.data.database.connection import _backfill_holdings_revisions

                _backfill_holdings_revisions(conn)
            conn.execute(
                "INSERT OR REPLACE INTO schema_version (version, applied_at)"
                " VALUES (?, ?)",
                (version, "2026-01-01T00:00:00"),
            )
            conn.commit()
    finally:
        conn.close()


class SchemaFourteenSourceTests(unittest.TestCase):
    def test_schema_version_is_fourteen(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 14)

    def test_migration_fourteen_is_registered_and_last(self) -> None:
        self.assertIn((14, MIGRATION_014), MIGRATIONS)
        self.assertEqual(MIGRATIONS[-1][0], 14)

    def test_migration_fourteen_declares_the_three_tables(self) -> None:
        for table in NEW_TABLES:
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", MIGRATION_014)

    def test_migration_fourteen_adds_no_columns(self) -> None:
        self.assertNotIn(14, schema_module.MIGRATION_COLUMNS)

    def test_cache_key_is_unique_and_no_check_constraint(self) -> None:
        self.assertIn("UNIQUE (cache_key)", MIGRATION_014)
        self.assertNotIn("CHECK", MIGRATION_014.upper())


class SchemaFourteenDatabaseTests(unittest.TestCase):
    def test_a_fresh_database_reports_fourteen_and_has_the_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "x.db")
            try:
                self.assertEqual(schema_version(conn), 14)
                names = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertTrue(set(NEW_TABLES) <= names)
            finally:
                conn.close()

    def test_v13_file_upgrades_and_keeps_existing_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            _build_v13_database(path)
            before = sqlite3.connect(path)
            try:
                self.assertEqual(
                    before.execute(
                        "SELECT MAX(version) FROM schema_version"
                    ).fetchone()[0],
                    13,
                )
                before.execute(
                    "INSERT INTO assets (asset_id, ticker, name, asset_type,"
                    " market, currency, exchange, created_at) VALUES"
                    " ('A1', 'AAPL', 'Apple', 'stock', 'US', 'USD', 'NASDAQ',"
                    " '2026-01-01T00:00:00')"
                )
                before.commit()
            finally:
                before.close()

            conn = connect(path)
            try:
                self.assertEqual(schema_version(conn), 14)
                row = conn.execute(
                    "SELECT asset_id, ticker, name FROM assets WHERE asset_id = 'A1'"
                ).fetchone()
                self.assertEqual(tuple(row), ("A1", "AAPL", "Apple"))
                names = {
                    item[0]
                    for item in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                self.assertTrue(set(NEW_TABLES) <= names)
            finally:
                conn.close()


class AssetSectorRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = connect(Path(self._tmp.name) / "x.db")
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "INSERT INTO assets (asset_id, ticker, name, asset_type, market,"
            " currency, exchange, created_at) VALUES ('A1', 'AAPL', 'Apple',"
            " 'stock', 'US', 'USD', 'NASDAQ', '2026-01-01T00:00:00')"
        )
        self.conn.commit()
        self.repo = Repository(conn=self.conn)

    def test_round_trip_and_upsert_overwrites(self) -> None:
        self.repo.save_asset_sector(
            "A1", "yfinance", sector="Technology", industry="Consumer Electronics",
            sector_source="yfinance", sector_confidence=0.7, mapping_version="v1",
        )
        first = self.repo.load_asset_sectors(["A1"], "yfinance")["A1"]
        self.assertEqual(first["sector"], "Technology")
        self.assertEqual(first["sector_confidence"], 0.7)

        self.repo.save_asset_sector(
            "A1", "yfinance", sector="Semiconductors", industry="Chips",
            sector_source="manual", sector_confidence=1.0, mapping_version="v2",
        )
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM asset_sectors WHERE asset_id = 'A1'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)
        second = self.repo.load_asset_sectors(["A1"], "yfinance")["A1"]
        self.assertEqual(second["sector"], "Semiconductors")
        self.assertEqual(second["sector_source"], "manual")

    def test_unresolved_lookup_stores_null_sector(self) -> None:
        self.repo.save_asset_sector(
            "A1", "deepseek", sector=None, sector_source="unresolved"
        )
        loaded = self.repo.load_asset_sectors(["A1"], "deepseek")["A1"]
        self.assertIsNone(loaded["sector"])
        self.assertEqual(loaded["sector_source"], "unresolved")

    def test_empty_and_provider_scoped_lookups(self) -> None:
        self.assertEqual(self.repo.load_asset_sectors([], "yfinance"), {})
        self.repo.save_asset_sector(
            "A1", "yfinance", sector="Banks", sector_source="yfinance"
        )
        self.assertEqual(self.repo.load_asset_sectors(["A1"], "akshare"), {})


class NewsSearchRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = connect(Path(self._tmp.name) / "x.db")
        self.addCleanup(self.conn.close)
        self.repo = Repository(conn=self.conn)

    def _record(self, **overrides: object) -> dict:
        record = {
            "search_id": "s1",
            "fund_code": "F1",
            "sector": "半導體",
            "query": "半導體 產業 新聞",
            "cache_key": "ck-1",
            "window_start": "2026-11-24T00:00:00",
            "window_end": "2026-12-01T00:00:00",
            "provider": "deepseek",
            "status": "ok",
            "result": [{"title": "台積電擴產", "url": "https://example.com/a"}],
            "error": None,
            "requested_at": "2026-12-01T09:30:00",
            "finished_at": "2026-12-01T09:31:00",
        }
        record.update(overrides)
        return record

    def test_round_trip_by_cache_key(self) -> None:
        self.repo.save_news_search(self._record())
        row = self.repo.load_news_search("ck-1")
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["search_id"], "s1")
        self.assertEqual(row["requested_at"], "2026-12-01T09:30:00")
        self.assertIn("台積電擴產", row["result_json"])
        self.assertIsNone(self.repo.load_news_search("missing"))

    def test_cache_key_collision_raises_news_search_exists(self) -> None:
        self.repo.save_news_search(self._record())
        with self.assertRaises(NewsSearchExists) as caught:
            self.repo.save_news_search(self._record(search_id="s2"))
        self.assertIn("ck-1", str(caught.exception))
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM news_searches").fetchone()[0], 1
        )

    def test_list_is_newest_first_and_clamped(self) -> None:
        for index in range(3):
            self.repo.save_news_search(
                self._record(
                    search_id=f"s{index}", cache_key=f"ck{index}",
                    requested_at=f"2026-12-0{index + 1}T09:00:00",
                )
            )
        listed = self.repo.list_news_searches("F1")
        self.assertEqual([row["search_id"] for row in listed], ["s2", "s1", "s0"])
        self.assertEqual(len(self.repo.list_news_searches("F1", limit=0)), 1)
        self.assertEqual(self.repo.list_news_searches("OTHER"), [])


class NewsReportRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = connect(Path(self._tmp.name) / "x.db")
        self.addCleanup(self.conn.close)
        self.repo = Repository(conn=self.conn)

    def _record(self, **overrides: object) -> dict:
        record = {
            "run_id": "r1",
            "fund_code": "F1",
            "holdings_date": "2026-09-30",
            "model": "deepseek-flash",
            "prompt_version": "sector-news-v1",
            "window_days": 7,
            "sectors": ["半導體", "AI 伺服器"],
            "search_ids": ["s1"],
            "citations": [{"title": "台積電擴產", "url": "https://example.com/a"}],
            "report_markdown": "# 產業新聞摘要\n\n內容",
            "status": "ok",
            "created_at": "2026-12-01T09:35:00",
        }
        record.update(overrides)
        return record

    def test_round_trip_by_run_id(self) -> None:
        self.repo.save_news_report(self._record())
        row = self.repo.load_news_report("r1")
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["window_days"], 7)
        self.assertEqual(row["holdings_date"], "2026-09-30")
        self.assertIn("半導體", row["sectors_json"])
        self.assertIn("產業新聞摘要", row["report_markdown"])

    def test_duplicate_run_id_never_overwrites_history(self) -> None:
        self.repo.save_news_report(self._record())
        with self.assertRaises(DatabaseError) as caught:
            self.repo.save_news_report(self._record(report_markdown="# 覆蓋嘗試"))
        self.assertIn("不可覆蓋", str(caught.exception))
        row = self.repo.load_news_report("r1")
        assert row is not None
        self.assertIn("產業新聞摘要", row["report_markdown"])

    def test_list_is_newest_first_and_clamped(self) -> None:
        for index in range(3):
            self.repo.save_news_report(
                self._record(
                    run_id=f"r{index}",
                    created_at=f"2026-12-0{index + 1}T09:00:00",
                )
            )
        listed = self.repo.list_news_reports("F1")
        self.assertEqual([row["run_id"] for row in listed], ["r2", "r1", "r0"])
        self.assertEqual(len(self.repo.list_news_reports("F1", limit=0)), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
