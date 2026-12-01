"""H6 end-to-end freshness scenarios (S1-S15), all offline and deterministic."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fa.application import freshness_report
from fa.data import freshness, market_refresh, refresh_coordinator, refresh_store
from fa.data.database import connection as dbconn
from fa.data.provider_adapters import YAHOO_PRICE_SPEC, provider_expectation
from fa.data.provider_chain import ProviderChain
from fa.data.provider_protocol import (
    ProviderRequest,
    ProviderResponse,
    validate_response,
)
from fa.data import refresh_summary

NOW = datetime(2026, 11, 25, 23, 0, tzinfo=timezone.utc)
SESSION = date(2026, 11, 25)
FRESH_STAMP = "2026-11-25T21:00:00+00:00"
STALE_STAMP = "2026-11-21T21:00:00+00:00"


def _database(test: unittest.TestCase) -> Path:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    path = Path(tmp.name) / "fund_analyzer.db"
    conn = dbconn.connect(path)
    try:
        dbconn.initialise(conn)
    finally:
        conn.close()
    return path


def _insert_price(conn: sqlite3.Connection, ticker: str, market: str, stamp: str) -> None:
    conn.execute(
        "INSERT INTO market_prices (ticker, price_date, price_type, close, price_timestamp,"
        " market, currency, source, market_timestamp, available_at, availability_source,"
        " fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            ticker,
            stamp[:10],
            "close",
            100.0,
            stamp,
            market,
            "USD",
            "yahoo",
            stamp,
            stamp,
            "exchange-calendar",
            stamp,
        ),
    )
    conn.commit()


def _bar(session: date, close: float = 100.0) -> dict:
    return {
        "session": session,
        "close": close,
        "adj_close": close - 0.5,
        "market_timestamp": datetime(
            session.year, session.month, session.day, 21, 0, tzinfo=timezone.utc
        ),
        "market": "US",
        "currency": "USD",
    }


def _response(status: str = "ok", bars=None, *, error_kind: str = "") -> ProviderResponse:
    return ProviderResponse(
        provider=YAHOO_PRICE_SPEC.name,
        kind="price",
        status=status,
        subject="AAPL",
        bars=tuple(bars if bars is not None else (_bar(SESSION),)),
        market_timestamp=datetime(2026, 11, 25, 21, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 11, 25, 21, 15, tzinfo=timezone.utc),
        retrieved_at=NOW,
        frequency="1d",
        basis=YAHOO_PRICE_SPEC.price_basis,
        currency="USD",
        error="",
        error_kind=error_kind,
        warnings=(),
        raw={},
    )


class _Stub:
    def __init__(self, name: str, response=None, error: Exception | None = None):
        self.name = name
        self.kind = "price"
        self.spec = YAHOO_PRICE_SPEC
        self.response = response
        self.error = error
        self.calls: list = []

    def fetch(self, request):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.response


def _request() -> ProviderRequest:
    return ProviderRequest(
        kind="price",
        subject="AAPL",
        start=date(2026, 11, 24),
        end=SESSION,
        market="US",
        target_sessions=(SESSION,),
        retrieved_at=NOW,
    )


class FreshnessScenarioTests(unittest.TestCase):
    def test_s01_missing_price_marks_the_asset_missing(self) -> None:
        conn = dbconn.connect(_database(self))
        self.addCleanup(conn.close)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "missing")
        self.assertEqual(rows[0].reason_code, "missing:no-data")

    def test_s02_fresh_price_marks_the_asset_fresh(self) -> None:
        conn = dbconn.connect(_database(self))
        self.addCleanup(conn.close)
        _insert_price(conn, "AAPL", "US", FRESH_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "fresh")
        self.assertEqual(rows[0].reason_code, "")

    def test_s03_stale_price_reports_trading_days(self) -> None:
        conn = dbconn.connect(_database(self))
        self.addCleanup(conn.close)
        _insert_price(conn, "AAPL", "US", STALE_STAMP)
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("AAPL", "daily_price", "US")]
        )
        self.assertEqual(rows[0].state, "stale")
        self.assertGreaterEqual(rows[0].staleness_trading_days or 0, 2)

    def test_s04_empty_provider_response_writes_no_revision(self) -> None:
        conn = dbconn.connect(_database(self))
        self.addCleanup(conn.close)
        result = validate_response(
            _response("empty", ()), YAHOO_PRICE_SPEC, now=NOW, target_sessions=(SESSION,)
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "no-bars")
        self.assertEqual(refresh_store.load_refresh_history(conn), ())

    def test_s05_stale_provider_bar_is_not_written(self) -> None:
        result = validate_response(
            _response("ok", (_bar(date(2026, 11, 24)),)),
            YAHOO_PRICE_SPEC,
            now=NOW,
            target_sessions=(SESSION,),
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.code, "stale-session")
        self.assertGreaterEqual(result.stale_sessions, 1)

    def test_s06_primary_failure_withholds_the_ticker(self) -> None:
        chain = ProviderChain(
            [_Stub("yahoo", error=RuntimeError("no network"))],
            expectation=provider_expectation("price"),
        )
        outcome = chain.fetch(_request(), now=NOW)
        self.assertEqual(outcome.status, "failed")
        self.assertFalse(outcome.usable)
        self.assertTrue(chain.as_price_provider()("AAPL", SESSION, SESSION).error)

    def test_s07_secondary_provider_success_is_a_fallback(self) -> None:
        backup = _Stub("yahoo-alt", response=_response("ok"))
        chain = ProviderChain(
            [_Stub("yahoo", error=RuntimeError("boom")), backup],
            expectation=provider_expectation("price"),
        )
        outcome = chain.fetch(_request(), now=NOW)
        self.assertEqual(outcome.status, "fallback-ok")
        self.assertTrue(outcome.fallback_used)
        summary = refresh_summary.build_summary([outcome], run_id="run-1")
        self.assertTrue(summary.items[0]["failure_reason"].startswith("fallback:"))

    def test_s08_all_providers_failing_keeps_the_error(self) -> None:
        chain = ProviderChain(
            [
                _Stub("yahoo", error=RuntimeError("no network")),
                _Stub("yahoo-alt", error=RuntimeError("timeout")),
            ],
            expectation=provider_expectation("price"),
        )
        outcome = chain.fetch(_request(), now=NOW)
        self.assertEqual(outcome.status, "failed")
        self.assertIn("all-failed", chain.as_price_provider()("AAPL", SESSION, SESSION).error)

    def test_s09_stale_fx_rate_is_visible(self) -> None:
        conn = dbconn.connect(_database(self))
        self.addCleanup(conn.close)
        conn.execute(
            "INSERT INTO fx_rates (currency, rate_date, rate, source, base_currency,"
            " market_timestamp, available_at, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
            ("USD", STALE_STAMP[:10], 7.1, "pboc", "CNY", STALE_STAMP, STALE_STAMP, STALE_STAMP),
        )
        conn.commit()
        rows = freshness_report.asset_freshness_rows(
            conn, now=NOW, assets=[("USD", "fx_rate", "US")]
        )
        self.assertEqual(rows[0].state, "stale")

    def test_s10_us_holiday_is_not_expected(self) -> None:
        holiday = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
        assessment = freshness.assess("AAPL", "daily_price", "US", now=holiday)
        self.assertEqual(assessment.state.value, "not_expected")

    def test_s11_dst_shift_changes_the_expected_time(self) -> None:
        winter = freshness.expected_available_at("US", date(2026, 3, 6), "daily_price")
        summer = freshness.expected_available_at("US", date(2026, 3, 9), "daily_price")
        self.assertEqual(winter.isoformat(), "2026-03-06T21:15:00+00:00")
        self.assertEqual(summer.isoformat(), "2026-03-09T20:15:00+00:00")

    def test_s12_second_refresh_is_blocked_while_in_flight(self) -> None:
        assessment = freshness.assess(
            "AAPL",
            "daily_price",
            "US",
            now=NOW,
            latest_market_timestamp=datetime(2026, 11, 21, 21, 0, tzinfo=timezone.utc),
        )
        need = refresh_coordinator.RefreshNeed("AAPL", "daily_price", "US", 0, assessment)
        first = refresh_coordinator.plan_refresh([need], now=NOW)
        self.assertEqual(len(first.items), 1)
        second = refresh_coordinator.plan_refresh(
            [need], now=NOW, in_flight={first.items[0].key}
        )
        self.assertEqual(second.items, ())
        self.assertEqual(second.dropped[0][0], "AAPL")
        self.assertEqual(second.dropped[0][1], "in-flight")

    def test_s13_parallel_reads_agree(self) -> None:
        path = _database(self)
        conn = dbconn.connect(path)
        _insert_price(conn, "AAPL", "US", STALE_STAMP)
        conn.close()

        results: list[str] = []
        lock = threading.Lock()

        def work() -> None:
            reader = freshness_report.open_read_only(path)
            try:
                report = freshness_report.build_freshness_report(reader, now=NOW)
            finally:
                reader.close()
            with lock:
                results.append(json.dumps(report, sort_keys=True, default=str))

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 4)
        self.assertEqual(len(set(results)), 1)

    def test_s14_unreadable_database_returns_two(self) -> None:
        broken = Path(tempfile.mkdtemp()) / "broken.db"
        broken.write_bytes(b"not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            freshness_report.open_read_only(broken)
        from fa import cli

        args = SimpleNamespace(fund_code="017436", freshness_output=None)
        with mock.patch.object(
            freshness_report, "open_read_only", side_effect=FileNotFoundError("gone")
        ):
            self.assertEqual(cli._run_freshness_report(args), 2)

    def test_s15_replay_keeps_zero_downloads_and_stable_rows(self) -> None:
        path = _database(self)
        conn = dbconn.connect(path)
        self.addCleanup(conn.close)
        _insert_price(conn, "AAPL", "US", STALE_STAMP)
        before = freshness_report.build_freshness_report(conn, now=NOW)
        outcome = market_refresh.refresh_market_data([], None, now=NOW)
        after = freshness_report.build_freshness_report(conn, now=NOW)
        self.assertEqual(outcome.downloads, 0)
        self.assertEqual(
            json.dumps(before, sort_keys=True, default=str),
            json.dumps(after, sort_keys=True, default=str),
        )


if __name__ == "__main__":
    unittest.main()
