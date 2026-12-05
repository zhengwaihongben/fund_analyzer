# -*- coding: utf-8 -*-
"""Monitor-M2 M2-06/M2-09: standalone intraday cache, daily closes untouched."""
from __future__ import annotations

import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fa.data.database.repository import Repository
from fa.data.intraday_repository import (
    DEFAULT_PATH,
    database_path,
    load_quotes,
    save_quotes,
)
from fa.market.quotes import MarketQuote
from fa.market.session import resolve_session, trade_date_for

UTC = dt.timezone.utc
STAMP = dt.datetime(2026, 11, 27, 14, 30, tzinfo=UTC)


def _quote(ticker="AAPL", *, ts=None, price=1.0, session="REGULAR_SESSION"):
    stamp = ts or STAMP
    return MarketQuote(
        ticker=ticker, provider_symbol=ticker, market="US", currency="USD",
        price=price, bid=None, ask=None, volume=1, market_timestamp=stamp,
        available_at=None, fetched_at=stamp.replace(minute=31),
        session_state=session, quote_type="minute_bar", provider="yahoo",
        quote_age_seconds=None, quality_status="fresh")


class IntradayRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _path(self, name="intraday.db") -> Path:
        return self.dir / name

    def test_round_trip(self) -> None:
        path = self._path()
        save_quotes(path, (_quote(),), fetched_at=STAMP)
        rows = load_quotes(path)
        self.assertEqual(len(rows), 1)
        quote = rows[0]
        self.assertEqual(quote.ticker, "AAPL")
        self.assertEqual(quote.price, 1.0)
        self.assertEqual(quote.market_timestamp, STAMP)
        self.assertEqual(quote.session_state, "REGULAR_SESSION")
        self.assertEqual(quote.quote_type, "minute_bar")

    def test_saving_twice_is_idempotent(self) -> None:
        path = self._path()
        first = save_quotes(path, (_quote(),), fetched_at=STAMP)
        second = save_quotes(path, (_quote(),), fetched_at=STAMP)
        self.assertEqual(first.inserted, 1)
        self.assertEqual(second.inserted, 0)
        self.assertEqual(len(load_quotes(path)), 1)

    def test_session_date_filter(self) -> None:
        path = self._path()
        day_one = _quote("AAPL", ts=STAMP)
        day_two = _quote("AAPL", ts=STAMP + dt.timedelta(days=1))
        save_quotes(path, (day_one, day_two), fetched_at=STAMP)
        only = load_quotes(path, session_date=STAMP.date())
        self.assertEqual(len(only), 1)
        self.assertEqual(only[0].market_timestamp, STAMP)

    def test_235_friday_overnight_quote_is_keyed_by_trade_date(self) -> None:
        """Friday 2026-12-11 22:00 ET (Saturday 03:00Z) is CLOSED, not a session.

        23/5 has no Friday overnight session — the next one opens Sunday 21:00 —
        so this instant cannot carry a live quote.  Kept as a defensive
        assertion: a stray stamp keeps the historical UTC cache key, must NOT
        roll into the following Monday, and both trade-date authorities must
        agree even on that garbage input.
        """
        path = self._path()
        stamp = dt.datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
        session = resolve_session(stamp)
        self.assertEqual(session.session_state.value, "CLOSED")
        self.assertEqual(trade_date_for(stamp), session.trade_date)
        self.assertEqual(trade_date_for(stamp), dt.date(2026, 12, 11))
        save_quotes(path, (_quote(ts=stamp, session="CLOSED"),), fetched_at=stamp)
        self.assertEqual(len(load_quotes(path, session_date=dt.date(2026, 12, 12))), 1)
        self.assertEqual(len(load_quotes(path, session_date=dt.date(2026, 12, 11))), 0)
        self.assertEqual(len(load_quotes(path, session_date=dt.date(2026, 12, 14))), 0)

    def test_235_gate_keeps_the_historical_utc_cache_key(self) -> None:
        """Before the gate the key stays the UTC date, so stored rows are not re-dated."""
        path = self._path()
        # 2026-11-14T01:30Z is 2026-11-13 20:30 ET: UTC day ≠ exchange day.
        stamp = dt.datetime(2026, 11, 14, 1, 30, tzinfo=UTC)
        save_quotes(path, (_quote(ts=stamp),), fetched_at=stamp)
        self.assertEqual(len(load_quotes(path, session_date=dt.date(2026, 11, 14))), 1)
        self.assertEqual(len(load_quotes(path, session_date=dt.date(2026, 11, 13))), 0)

    def test_the_default_path_is_not_the_research_database(self) -> None:
        text = str(database_path()).replace("\\", "/")
        self.assertNotIn("data/database/fund_analyzer.db", text)
        self.assertIn("data/cache", text)
        self.assertNotEqual(database_path(), DEFAULT_PATH.parent / "fund_analyzer.db")

    def test_a_corrupt_cache_is_rebuilt_instead_of_raising(self) -> None:
        """MONM2-F1/F2: garbage bytes must not leak PermissionError on Windows."""
        path = self._path("corrupt.db")
        garbage = b"this is definitely not a sqlite database" * 50
        path.write_bytes(garbage)
        self.assertGreater(len(path.read_bytes()), 0)

        rows = load_quotes(path)  # must not raise PermissionError / DatabaseError
        self.assertEqual(rows, ())
        self.assertEqual(self._user_version(path), 1)
        self.assertNotEqual(path.read_bytes()[:16], garbage[:16])

        result = save_quotes(path, (_quote("AAPL"),), fetched_at=STAMP)
        self.assertEqual(result.inserted, 1)
        self.assertEqual([q.ticker for q in load_quotes(path)], ["AAPL"])

    def test_an_unsupported_user_version_is_rebuilt(self) -> None:
        path = self._path("future.db")
        save_quotes(path, (_quote(),), fetched_at=STAMP)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("PRAGMA user_version = 99")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self._user_version(path), 99)
        self.assertEqual(load_quotes(path), ())
        self.assertEqual(self._user_version(path), 1)

    @staticmethod
    def _user_version(path: Path) -> int:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            return conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()

    def test_saving_intraday_quotes_does_not_touch_market_prices(self) -> None:
        db = self.dir / "fund.db"
        repo = Repository(db)
        # 未關閉的 Repository 會鎖住 fund.db，Windows 上會讓 TemporaryDirectory
        # 清理時炸 PermissionError（base commit 起就紅，與 23/5 無關）。
        self.addCleanup(repo.close)
        repo.save_prices("AAPL", [("2026-11-27", 100.0)])
        before = self._price_rows(db)
        self.assertEqual(len(before), 1)
        save_quotes(self._path(), (_quote(), _quote("MSFT"),
                                   _quote("NVDA")), fetched_at=STAMP)
        self.assertEqual(self._price_rows(db), before)
        self.assertFalse((db.parent / "intraday_quotes.db").exists())

    @staticmethod
    def _price_rows(db: Path):
        conn = sqlite3.connect(str(db))
        try:
            return conn.execute(
                "SELECT * FROM market_prices ORDER BY ticker, price_date").fetchall()
        finally:
            conn.close()


if __name__ == "__main__":  # pragma: no cover - manual runs
    unittest.main()
