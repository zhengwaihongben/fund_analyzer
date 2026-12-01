"""H6 tests for the read-only freshness report model."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fa.application import freshness_report
from fa.data import refresh_store
from fa.data.database import connection as dbconn

NOW = datetime(2026, 11, 25, 23, 0, tzinfo=timezone.utc)
FRESH_STAMP = "2026-11-25T21:00:00+00:00"
STALE_STAMP = "2026-11-21T21:00:00+00:00"
SIX_STAMP = "2026-11-25T16:00:00+00:00"


def _make_database(test: unittest.TestCase) -> Path:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    path = Path(tmp.name) / "fund_analyzer.db"
    conn = dbconn.connect(path)
    try:
        dbconn.initialise(conn)
    finally:
        conn.close()
    return path


def _insert_price(
    conn: sqlite3.Connection,
    ticker: str,
    market: str,
    currency: str,
    stamp: str,
    *,
    close: float = 100.0,
) -> None:
    conn.execute(
        "INSERT INTO market_prices (ticker, price_date, price_type, close, price_timestamp,"
        " market, currency, source, market_timestamp, available_at, availability_source,"
        " fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            ticker,
            stamp[:10],
            "close",
            close,
            stamp,
            market,
            currency,
            "yahoo",
            stamp,
            stamp,
            "exchange-calendar",
            stamp,
        ),
    )
    conn.commit()


class Schema12DatabaseTests(unittest.TestCase):
    def _legacy_database(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "legacy.db"
        conn = sqlite3.connect(path)
        try:
            conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO schema_version (version) VALUES (12)")
            conn.commit()
        finally:
            conn.close()
        return path

    def test_schema_12_notes_and_empty_history(self) -> None:
        path = self._legacy_database()
        conn = freshness_report.open_read_only(path)
        try:
            self.assertEqual(freshness_report.refresh_history_rows(conn, limit=5), ())
            self.assertEqual(freshness_report.provider_health_rows(conn), ())
            report = freshness_report.build_freshness_report(conn, now=NOW)
        finally:
            conn.close()
        self.assertEqual(report["schema_version"], 12)
        self.assertIn("schema 12", " ".join(report["notes"]))
        self.assertEqual(report["history"], ())
        self.assertEqual(report["providers"], ())

    def test_read_only_connection_rejects_writes(self) -> None:
        path = self._legacy_database()
        conn = freshness_report.open_read_only(path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO schema_version (version) VALUES (99)")
        finally:
            conn.close()

    def test_missing_database_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            freshness_report.open_read_only(Path(tempfile.gettempdir()) / "no-such-h6.db")


class AssetRowTests(unittest.TestCase):
    def _open(self) -> tuple[sqlite3.Connection, Path]:
        path = _make_database(self)
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        return conn, path

    def _state(self, conn, stamp: str, market: str = "US", ticker: str = "AAPL") -> str:
        _insert_price(conn, ticker, market, "USD", stamp)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[(ticker, "daily_price", market)]
        )
        self.assertEqual(len(rows), 1)
        return rows[0].state

    def test_fresh_row_has_a_blank_reason(self) -> None:
        conn, _ = self._open()
        _insert_price(conn, "AAPL", "US", "USD", FRESH_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "fresh")
        self.assertEqual(rows[0].reason_code, "")

    def test_stale_row_counts_trading_days(self) -> None:
        conn, _ = self._open()
        _insert_price(conn, "AAPL", "US", "USD", STALE_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "stale")
        self.assertGreaterEqual(rows[0].staleness_trading_days or 0, 1)

    def test_missing_without_rows(self) -> None:
        conn, _ = self._open()
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "missing")

    def test_fallback_calendar_blocks_six(self) -> None:
        conn, _ = self._open()
        _insert_price(conn, "ROP", "SIX", "CHF", SIX_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("ROP", "daily_price", "SIX")]
        )
        self.assertEqual(rows[0].state, "blocked")
        self.assertTrue(rows[0].reason_code.startswith("calendar-unverified:"))

    def test_weekend_is_not_expected(self) -> None:
        conn, _ = self._open()
        saturday = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        rows = freshness_report.asset_freshness_rows(
            conn, now=saturday, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "not_expected")

    def test_unknown_data_type_is_rejected(self) -> None:
        conn, _ = self._open()
        with self.assertRaises(ValueError):
            freshness_report.asset_freshness_rows(
                conn, now=NOW, assets=[("AAPL", "totally_unknown", "US")]
            )

    def test_market_rows_cover_every_market(self) -> None:
        conn, _ = self._open()
        rows = freshness_report.market_freshness_rows(conn, now=NOW)
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertIn(row.state, freshness_report.STATE_TEXT)

    def test_rows_are_sorted_by_severity(self) -> None:
        conn, _ = self._open()
        _insert_price(conn, "AAPL", "US", "USD", FRESH_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn,
            now=NOW,
            assets=[("AAPL", "daily_price", "US"), ("MSFT", "daily_price", "US")],
        )
        self.assertEqual(rows[0].state, "missing")
        self.assertEqual(rows[-1].state, "fresh")

    def test_expected_timestamp_matches_policy(self) -> None:
        from fa.data import freshness

        conn, _ = self._open()
        _insert_price(conn, "AAPL", "US", "USD", FRESH_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        expected = freshness.expected_available_at("US", NOW.date(), "daily_price")
        self.assertEqual(rows[0].expected_available_at, expected.isoformat())


class HistoryTests(unittest.TestCase):
    def _database(self) -> Path:
        return _make_database(self)

    def _seed_run(self, conn: sqlite3.Connection) -> str:
        run_id = refresh_store.record_refresh_run(
            conn,
            fund_code="017436",
            trigger_source="manual",
            policy_version="1.0",
            requested_at=NOW.isoformat(),
            status="partial",
            requested_count=2,
        )
        refresh_store.record_refresh_items(
            conn,
            run_id=run_id,
            items=[
                {
                    "asset_id": "AAPL",
                    "data_type": "daily_price",
                    "market": "US",
                    "provider": "yahoo",
                    "previous_revision_id": "rev-1",
                    "new_revision_id": "rev-2",
                    "status": "ok",
                    "failure_reason": "",
                    "attempts": 1,
                    "assessed_state": "stale",
                },
                {
                    "asset_id": "MSFT",
                    "data_type": "daily_price",
                    "market": "US",
                    "provider": "yahoo",
                    "status": "failed",
                    "failure_reason": "fallback:yahoo->yahoo-alt",
                    "attempts": 2,
                    "assessed_state": "missing",
                },
            ],
        )
        return run_id

    def test_history_rows_carry_items(self) -> None:
        path = self._database()
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        self._seed_run(conn)
        rows = freshness_report.refresh_history_rows(conn, limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]["items"]), 2)
        self.assertIn("previous_revision_id", rows[0]["items"][0])
        self.assertIn("failure_reason", rows[0]["items"][1])

    def test_provider_health_rows(self) -> None:
        path = self._database()
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        refresh_store.upsert_provider_health(
            conn,
            provider="yahoo",
            kind="price",
            health_state="degraded",
            consecutive_failures=3,
        )
        rows = freshness_report.provider_health_rows(conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["health_state"], "degraded")
        self.assertEqual(rows[0]["consecutive_failures"], 3)

    def test_render_mentions_fallback_and_health(self) -> None:
        path = self._database()
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        self._seed_run(conn)
        refresh_store.upsert_provider_health(
            conn,
            provider="yahoo",
            kind="price",
            health_state="degraded",
            consecutive_failures=1,
        )
        report = freshness_report.build_freshness_report(conn, now=NOW)
        text = freshness_report.render_freshness_report(report)
        self.assertIn("資料新鮮度", text)
        self.assertIn("fallback", text.lower())
        self.assertIn("⚠", text)
        self.assertIn("yahoo", text)

    def test_export_writes_markdown_and_json(self) -> None:
        path = self._database()
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        self._seed_run(conn)
        report = freshness_report.build_freshness_report(conn, now=NOW)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        artifacts = freshness_report.export_freshness_report(report, tmp.name)
        markdown = Path(artifacts["markdown"])
        payload = Path(artifacts["json"])
        self.assertTrue(markdown.exists())
        self.assertTrue(payload.exists())
        self.assertIn("資料新鮮度", markdown.read_text(encoding="utf-8"))
        loaded = json.loads(payload.read_text(encoding="utf-8"))
        self.assertEqual(loaded["schema_version"], report["schema_version"])

    def test_report_is_deterministic_for_the_same_now(self) -> None:
        path = self._database()
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        first = freshness_report.build_freshness_report(conn, now=NOW)
        second = freshness_report.build_freshness_report(conn, now=NOW)
        self.assertEqual(
            json.dumps(first, sort_keys=True, default=str),
            json.dumps(second, sort_keys=True, default=str),
        )


if __name__ == "__main__":
    unittest.main()
