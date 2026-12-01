# -*- coding: utf-8 -*-
"""Holdings service tests (Monitor-M3 M3-01 / M3-02 / M3-08)."""
import inspect
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fa.data import holdings_service
from fa.data.database.connection import connect
from fa.data.database.repository import Repository
from fa.data.holdings_service import (
    SCOPE_FULL_PORTFOLIO,
    SCOPE_PARTIAL,
    SCOPE_SOURCE_REVISION,
    SCOPE_TOP10,
    SCOPE_UNKNOWN,
    SOURCE_CSV,
    SOURCE_DB_LEGACY,
    STATUS_MISSING,
    STATUS_OK,
    HoldingRow,
    HoldingsView,
    load_holdings_view,
)
from fa.models.asset import Asset, AssetType
from fa.models.holding import HoldingSnapshot

ROOT = Path(__file__).resolve().parent.parent
CSV_FUND = "017436"
DB_FUND = "000369"


def _row(ticker, **kwargs):
    base = dict(ticker=ticker, name=ticker, weight=0.1, market="US", currency="USD",
                asset_type="equity", asset_type_source="source-declared",
                asset_type_confidence=0.9, holding_date=date(2026, 9, 30),
                disclosure_date=None, disclosure_date_type="unknown", source="db")
    base.update(kwargs)
    return HoldingRow(**base)


def _make_legacy_database(folder, *, rows=3, estimated=1):
    """A minimal schema 11 database: no revision tables, so everything is inferred."""
    path = Path(folder) / "legacy.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(
            "CREATE TABLE holdings_snapshots (snapshot_id TEXT PRIMARY KEY,"
            " fund_code TEXT, quarter TEXT, holding_date TEXT, disclosure_date TEXT,"
            " disclosure_date_estimated INTEGER, source TEXT);"
            "CREATE TABLE assets (asset_id TEXT PRIMARY KEY, ticker TEXT, name TEXT,"
            " asset_type TEXT, market TEXT, currency TEXT);"
            "CREATE TABLE holdings (snapshot_id TEXT, asset_id TEXT, weight REAL);"
        )
        conn.execute(
            "INSERT INTO holdings_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("snap-legacy", DB_FUND, "2025Q1", "2025-03-31", "2025-04-21",
             estimated, "eastmoney-page"),
        )
        for index in range(rows):
            asset_id = f"asset-{index}"
            conn.execute(
                "INSERT INTO assets VALUES (?, ?, ?, ?, ?, ?)",
                (asset_id, f"T{index}", f"Name {index}", "equity", "US", "USD"),
            )
            conn.execute(
                "INSERT INTO holdings VALUES (?, ?, ?)",
                ("snap-legacy", asset_id, 0.1),
            )
        conn.commit()
    finally:
        conn.close()
    return path


_FIXTURE_ASSETS = (
    ("ROP SW", 0.0800, "SIX", "CHF"),
    ("LLY", 0.0700, "US", "USD"),
    ("AAPL", 0.0600, "US", "USD"),
    ("MSFT", 0.0500, "US", "USD"),
    ("NVDA", 0.0450, "US", "USD"),
    ("AMZN", 0.0450, "US", "USD"),
    ("GOOGL", 0.0400, "US", "USD"),
    ("META", 0.0300, "US", "USD"),
    ("AVGO", 0.0200, "US", "USD"),
    ("TSM", 0.0209, "US", "USD"),
)
_FIXTURE_TOTAL_WEIGHT = 0.4609


def _fixture_snapshot(*, scope=SCOPE_TOP10, quarter="2026Q3",
                      holding_date=date(2026, 9, 30),
                      disclosure_date=date(2026, 10, 21)):
    """A ten-row holdings snapshot; ``scope`` is what the revision will claim."""
    assets = [
        Asset(
            asset_id=f"asset-{index}",
            name=f"Name {ticker}",
            asset_type=AssetType.EQUITY,
            ticker=ticker,
            market=market,
            currency=currency,
            weight=weight,
            holding_date=holding_date,
            source="test-fixture",
        )
        for index, (ticker, weight, market, currency) in enumerate(_FIXTURE_ASSETS)
    ]
    return HoldingSnapshot(
        fund_code=DB_FUND,
        assets=assets,
        quarter=quarter,
        holding_date=holding_date,
        disclosure_date=disclosure_date,
        disclosure_date_type="estimated",
        holdings_scope=scope,
        total_reported_weight=_FIXTURE_TOTAL_WEIGHT,
        source="eastmoney-page",
    )


def _make_schema12_database(folder, *, snapshot=None):
    """A self-contained schema 12 database built through the product API.

    The file lives under the caller's ``tempfile`` directory, so the test never
    reads or writes the production database: ``connect`` migrates an empty file
    and ``Repository.save_snapshot`` writes the head row, the holdings mirror
    and the revision (with its revision assets) that the service reads back.
    """
    path = Path(folder) / "schema12.db"
    conn = connect(path)
    try:
        conn.execute(
            "INSERT INTO funds (fund_code, name, is_qdii, source, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (DB_FUND, "Fixture QDII", 1, "test-fixture", "2026-11-01T00:00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    repository = Repository(path)
    try:
        repository.save_snapshot(snapshot if snapshot is not None else _fixture_snapshot())
    finally:
        repository.close()
    return path


class DatabaseHoldingsTests(unittest.TestCase):
    """The schema 12 database path: the current revision owns the provenance.

    The fixture is a temporary database written by this test module.  It must
    not depend on whatever the production database happens to hold today: a
    routine data refresh once changed the newest snapshot's revision scope and
    turned these assertions red even though the service behaved correctly.
    """

    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        self.path = _make_schema12_database(self._folder.name)
        self.view = load_holdings_view(DB_FUND, db_path=self.path)

    def test_the_snapshot_returns_ten_rows_and_the_disclosed_weight(self):
        self.assertEqual(self.view.status, STATUS_OK)
        self.assertTrue(self.view.source.startswith("db"), self.view.source)
        self.assertEqual(len(self.view.rows), 10)
        self.assertAlmostEqual(self.view.total_reported_weight, 0.4609, places=4)
        self.assertAlmostEqual(self.view.disclosed_weight, 0.4609, places=4)
        self.assertAlmostEqual(self.view.undisclosed_weight, 0.5391, places=4)
        self.assertEqual(self.view.quarter, "2026Q3")
        self.assertEqual(self.view.holding_date, date(2026, 9, 30))

    def _current_revision(self):
        conn = holdings_service.connect(self.path, read_only=True, allow_old_schema=True)
        try:
            head = conn.execute(
                "SELECT current_revision_id, holdings_scope, disclosure_date_type"
                " FROM holdings_snapshots WHERE fund_code = ?"
                " ORDER BY quarter DESC, holding_date DESC LIMIT 1",
                (DB_FUND,),
            ).fetchone()
            self.assertIsNotNone(head)
            self.assertTrue(head["current_revision_id"], "schema 12 head must link a revision")
            revision = conn.execute(
                "SELECT revision_id, revision_no, holdings_scope, disclosure_date_type,"
                " disclosure_date FROM holdings_snapshot_revisions WHERE revision_id = ?",
                (head["current_revision_id"],),
            ).fetchone()
            self.assertIsNotNone(revision)
            assets = conn.execute(
                "SELECT COUNT(*) AS total FROM holdings_revision_assets WHERE revision_id = ?",
                (head["current_revision_id"],),
            ).fetchone()
        finally:
            conn.close()
        return head, revision, assets["total"]

    def test_scope_comes_from_the_current_revision(self):
        head, revision, asset_count = self._current_revision()
        self.assertEqual(self.view.holdings_scope, SCOPE_TOP10)
        self.assertEqual(self.view.scope_source, SCOPE_SOURCE_REVISION)
        self.assertNotIn("scope-inferred-count", self.view.warnings)
        self.assertEqual(revision["revision_no"], 1)
        self.assertEqual(revision["holdings_scope"], self.view.holdings_scope)
        self.assertEqual(head["holdings_scope"], self.view.holdings_scope)
        self.assertEqual(asset_count, len(self.view.rows))

    def test_the_scope_label_reports_disclosed_and_undisclosed(self):
        label = self.view.scope_label
        self.assertIn("Top 10", label)
        self.assertIn("46.09", label)
        self.assertIn("53.91", label)

    def test_every_row_carries_market_and_currency_from_the_asset_table(self):
        by_ticker = {row.ticker: row for row in self.view.rows}
        self.assertEqual(by_ticker["ROP SW"].market, "SIX")
        self.assertEqual(by_ticker["ROP SW"].currency, "CHF")
        self.assertEqual(by_ticker["LLY"].currency, "USD")
        self.assertTrue(all(row.asset_type == "equity" for row in self.view.rows))

    def test_the_disclosure_type_comes_from_the_revision(self):
        _head, revision, _asset_count = self._current_revision()
        self.assertEqual(self.view.disclosure_date_type, revision["disclosure_date_type"])
        self.assertEqual(self.view.disclosure_date_type, "estimated")
        self.assertEqual(self.view.disclosure_date, date(2026, 10, 21))
        self.assertNotIn("disclosure-date-estimated", self.view.warnings)

    def test_the_connection_is_read_only_and_allows_the_old_schema(self):
        calls = []
        real_connect = holdings_service.connect

        def spy(path=None, **kwargs):
            calls.append((path, dict(kwargs)))
            return real_connect(path, **kwargs)

        with mock.patch.object(holdings_service, "connect", side_effect=spy):
            load_holdings_view(DB_FUND, db_path=self.path)
        self.assertTrue(calls)
        for _path, kwargs in calls:
            self.assertIs(kwargs.get("read_only"), True)
            self.assertIs(kwargs.get("allow_old_schema"), True)

    def test_a_newer_snapshot_without_scope_evidence_is_unknown(self):
        """Data drift must not turn the older fixture assertions red.

        A routine refresh can append a snapshot whose revision carries no scope
        evidence (``unknown_scope``).  The service then reports the scope as
        unknown for that snapshot while the revision still owns the
        provenance -- the production behaviour observed on 2026-12-01.
        """
        with tempfile.TemporaryDirectory() as folder:
            path = _make_schema12_database(folder)
            repository = Repository(path)
            try:
                repository.save_snapshot(_fixture_snapshot(
                    scope=SCOPE_UNKNOWN,
                    quarter="2026Q4",
                    holding_date=date(2026, 10, 31),
                    disclosure_date=date(2026, 11, 20),
                ))
            finally:
                repository.close()
            view = load_holdings_view(DB_FUND, db_path=path)
        self.assertEqual(view.holdings_scope, SCOPE_UNKNOWN)
        self.assertEqual(view.scope_source, SCOPE_SOURCE_REVISION)
        self.assertNotEqual(view.holdings_scope, SCOPE_TOP10)
        self.assertIn("口徑未知", view.scope_label)
        self.assertEqual(len(view.rows), 10)


class LegacySchemaInferenceTests(unittest.TestCase):
    """A schema 11 database has no revisions: scope and disclosure stay inferred."""

    def test_scope_and_disclosure_are_inferred_without_revisions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = _make_legacy_database(folder, rows=3, estimated=1)
            view = load_holdings_view(DB_FUND, db_path=path)
        self.assertEqual(view.source, SOURCE_DB_LEGACY)
        self.assertEqual(len(view.rows), 3)
        self.assertEqual(view.holdings_scope, SCOPE_TOP10)
        self.assertEqual(view.scope_source, "inferred-count")
        self.assertIn("scope-inferred-count", view.warnings)
        self.assertEqual(view.disclosure_date_type, "estimated")
        self.assertIn("disclosure-date-estimated", view.warnings)

    def test_more_than_ten_rows_is_partial_and_inferred(self):
        with tempfile.TemporaryDirectory() as folder:
            path = _make_legacy_database(folder, rows=11, estimated=0)
            view = load_holdings_view(DB_FUND, db_path=path)
        self.assertEqual(view.holdings_scope, SCOPE_PARTIAL)
        self.assertEqual(view.scope_source, "inferred-count")
        self.assertIn("scope-inferred-count", view.warnings)
        self.assertEqual(view.disclosure_date_type, "observed")
        self.assertNotIn("disclosure-date-estimated", view.warnings)


class CsvHoldingsTests(unittest.TestCase):
    """The clean-CSV path wins whenever the file exists."""

    def test_csv_holdings_use_the_saved_weights(self):
        view = load_holdings_view(CSV_FUND, ROOT / "output" / CSV_FUND)
        self.assertEqual(view.status, STATUS_OK)
        self.assertEqual(view.source, SOURCE_CSV)
        self.assertEqual(len(view.rows), 10)
        self.assertAlmostEqual(view.total_reported_weight, 0.6733, places=4)

    def test_csv_rows_are_percentages_converted_to_fractions(self):
        view = load_holdings_view(CSV_FUND, ROOT / "output" / CSV_FUND)
        for row in view.rows:
            self.assertLessEqual(row.weight, 1.0)
            self.assertGreater(row.weight, 0.0)

    def test_missing_holdings_are_explicit_and_never_raise(self):
        with tempfile.TemporaryDirectory() as folder:
            view = load_holdings_view("999999", folder)
        self.assertEqual(view.status, STATUS_MISSING)
        self.assertEqual(view.rows, ())
        self.assertIn(view.source, ("none", "csv", "db"))

    def test_a_broken_csv_falls_back_without_raising(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "123456_holdings_clean.csv"
            path.write_bytes(b"\xff\xfe\x00broken")
            view = load_holdings_view("123456", folder)
        self.assertEqual(view.status, STATUS_MISSING)
        self.assertEqual(view.rows, ())


class ScopeLabelTests(unittest.TestCase):
    def _view(self, scope, scopes_source="declared", weight=0.6, rows=1):
        return HoldingsView(
            fund_code="X",
            rows=tuple(_row(f"T{index}") for index in range(rows)),
            holdings_scope=scope,
            total_reported_weight=weight,
            quarter="2026Q3",
            holding_date=date(2026, 9, 30),
            disclosure_date=None,
            disclosure_date_type="unknown",
            source="db",
            status=STATUS_OK,
            scope_source=scopes_source,
        )

    def test_full_portfolio_label_uses_the_declared_scope(self):
        label = self._view(SCOPE_FULL_PORTFOLIO).scope_label
        self.assertNotIn("Top 10", label)
        self.assertIn("完整組合", label)
        self.assertIn("60.00", label)

    def test_partial_label_lists_the_undisclosed_share(self):
        label = self._view(SCOPE_PARTIAL, weight=0.4).scope_label
        self.assertIn("部分揭露", label)
        self.assertIn("60.00", label)

    def test_unknown_scope_is_never_presented_as_top_ten(self):
        label = self._view(SCOPE_UNKNOWN).scope_label
        self.assertIn("口徑未知", label)
        self.assertNotIn("Top 10", label)

    def test_weights_are_never_renormalised(self):
        view = self._view(SCOPE_TOP10, weight=0.4609, rows=3)
        self.assertAlmostEqual(view.disclosed_weight, 0.4609, places=6)
        self.assertAlmostEqual(view.undisclosed_weight, 0.5391, places=6)


class AssetTypeTests(unittest.TestCase):
    def test_declared_equity_table_marks_the_row_as_equity(self):
        row = _row("NVDA")
        self.assertTrue(row.is_supported_asset_type)

    def test_unknown_asset_type_is_not_supported_and_keeps_its_weight(self):
        row = _row("AAPL", asset_type="unknown", asset_type_source="", weight=0.1)
        self.assertFalse(row.is_supported_asset_type)
        self.assertAlmostEqual(row.weight, 0.1, places=6)

    def test_the_module_text_mentions_the_supported_types(self):
        self.assertIn("SUPPORTED_ASSET_TYPES", inspect.getsource(holdings_service))

    def test_the_module_has_no_write_verbs(self):
        source = inspect.getsource(holdings_service)
        for verb in ("INSERT INTO", "UPDATE ", "DELETE FROM", "save_snapshot"):
            self.assertNotIn(verb, source)


class RowsFromCsvTests(unittest.TestCase):
    """A partial disclosure keeps every row; nothing is dropped or rescaled."""

    def test_partial_disclosure_keeps_the_weights(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "777777_holdings_clean.csv"
            header = "StockCode,Stock,Weight,Quarter,QuarterLabel\n"
            body = "".join(
                f"T{index},Name{index},5.0,2026年3季度股票投资明细,2026Q3\n"
                for index in range(12))
            path.write_text(header + body, encoding="utf-8-sig")
            view = load_holdings_view("777777", folder)
        self.assertEqual(view.status, STATUS_OK)
        self.assertEqual(len(view.rows), 12)
        self.assertEqual(view.holdings_scope, SCOPE_PARTIAL)
        self.assertAlmostEqual(view.total_reported_weight, 0.6, places=6)


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
