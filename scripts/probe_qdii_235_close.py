# -*- coding: utf-8 -*-
"""Probe: QDII close semantics under Nasdaq 23/5 (offline, read-only).

Checks the bar-finality and trade-date rules the QDII estimator now relies on:

* a US session is final only after its Closing Cross (16:00 ET, 13:00 ET on a
  half day) plus the configured availability lag;
* the 21:00-24:00 ET window belongs to the **next** trade date, while the
  00:00-04:00 UTC window (19:00-23:00 ET of the previous day) must **not** drift
  to the next day;
* bars that are not final yet are dropped, never stored;
* everything before 2026-12-06 21:00 ET keeps its old UTC calendar date.

Run from the project root:
    python scripts/probe_qdii_235_close.py
Exit code 0 only when every expectation holds.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fa.data import qdii_market as qm  # noqa: E402 - after the sys.path fix

UTC = timezone.utc
mismatches = 0
checked = 0


def expect(label, got, want):
    global mismatches, checked
    checked += 1
    ok = got == want
    print(f"{'ok  ' if ok else 'DIFF'} {label}: got={got!r} want={want!r}")
    if not ok:
        mismatches += 1


def ts(*args) -> int:
    return int(datetime(*args, tzinfo=UTC).timestamp())


def frame(stamps, *, tz="America/New_York", end=None, now=None):
    result = {
        "timestamp": [ts(*stamp) for stamp in stamps],
        "indicators": {
            "quote": [{"close": [100.0 + i for i in range(len(stamps))]}],
            "adjclose": [{"adjclose": [100.0 + i for i in range(len(stamps))]}],
        },
    }
    return qm._frame_from_chart(result, exchange_timezone=tz, end=end, now=now)


def dates(df):
    if df is None:
        return []
    return [value.date() for value in df["Date"]]


def estimator_status(as_of):
    """Run the real estimator on a tiny fixture and return (status, record)."""
    import shutil
    import tempfile
    from pathlib import Path
    from unittest import mock

    import pandas as pd

    from fa.analysis import nav_estimator as nav
    from fa.data.fx_pipeline import FxUpdateOutcome

    tmp = Path(tempfile.mkdtemp(prefix="fa-probe-qdii-"))
    try:
        save = tmp / "000369"
        save.mkdir(parents=True)
        pd.DataFrame(
            {
                "Date": pd.to_datetime(["2026-11-30", "2026-12-01", "2026-12-02"]),
                "NAV": [1.2400, 1.2450, 1.2500],
            }
        ).to_csv(save / "000369_daily_nav.csv", index=False)
        holdings = pd.DataFrame(
            [
                {
                    "ticker": ticker,
                    "name": ticker,
                    "weight": weight,
                    "currency_hint": "USD",
                    "market": "US",
                    "quarter": "2025Q1",
                    "holding_date": "2025-03-31",
                    "disclosure_date": "2025-04-21",
                    "asset_type": "equity",
                }
                for ticker, weight in (("NVO", 0.6), ("MU", 0.4))
            ]
        )
        pairs = [("2026-12-01", 100.0), ("2026-12-02", 104.0), ("2026-12-07", 110.4)]
        quotes = {
            ticker: {
                "status": "ok",
                "symbol": ticker,
                "currency": "USD",
                "exchange": "NYQ",
                "prices": pd.DataFrame({"Date": pd.to_datetime([d for d, _ in pairs]),
                                        "Price": [p for _, p in pairs]}),
                "tried": [ticker],
                "error": None,
            }
            for ticker in ("NVO", "MU")
        }
        fx = {"USD": pd.Series([7.10, 7.10], index=pd.to_datetime(
            ["2026-12-02", "2026-12-07"]), name="USD")}
        portfolio = {
            "holdings": holdings,
            "quarters": ["2025Q1"],
            "quarter": "2025Q1",
            "holding_date": "2025-03-31",
            "disclosure_date": "2025-04-21",
            "source": "probe",
            "cache_hit": False,
            "holdings_scope": "full_portfolio",
            "history_available": False,
        }
        with mock.patch.multiple(
            "fa.analysis.nav_estimator",
            fetch_qdii_holdings=mock.DEFAULT,
            fetch_holding_prices=mock.DEFAULT,
            fetch_fx_rates=mock.DEFAULT,
            update_fx=mock.DEFAULT,
        ) as patched:
            patched["fetch_qdii_holdings"].return_value = portfolio
            patched["fetch_holding_prices"].return_value = quotes
            patched["fetch_fx_rates"].return_value = fx
            patched["update_fx"].return_value = FxUpdateOutcome()
            record = nav.estimate_qdii_nav("000369", save, as_of=as_of)
        return record
    finally:
        shutil.rmtree(tmp, True)


def main() -> int:
    # 1. finality instants: regular close and half-day close, plus the lag
    expect("final_at 2026-12-07 (16:00 ET + 30m)",
           qm.us_bar_final_at(datetime(2026, 12, 7).date()).isoformat(),
           "2026-12-07T21:30:00+00:00")
    expect("final_at 2026-11-27 (13:00 ET half day + 30m)",
           qm.us_bar_final_at(datetime(2026, 11, 27).date()).isoformat(),
           "2026-11-27T18:30:00+00:00")

    # 2. the boundary is inclusive and respects the lag
    day = datetime(2026, 12, 7).date()
    expect("is_final just before cross+lag",
           qm.us_bar_is_final(day, now=datetime(2026, 12, 7, 21, 29, 59,
                                                tzinfo=UTC)), False)
    expect("is_final at cross+lag",
           qm.us_bar_is_final(day, now=datetime(2026, 12, 7, 21, 30, tzinfo=UTC)),
           True)

    # 3. 19:30 ET must stay on 2026-12-07 (the old UTC-date rule said 12-08)
    later = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    expect("post-market bar 19:30 ET -> 2026-12-07",
           dates(frame([(2026, 12, 8, 0, 30)], now=later)), [day])

    # 4. the overnight session 21:00 ET belongs to the next trade date, which
    #    can only settle after *its* own Closing Cross
    settled = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
    expect("overnight bar 21:00 ET -> 2026-12-08",
           dates(frame([(2026, 12, 8, 2, 0)], now=settled)),
           [datetime(2026, 12, 8).date()])

    # 5. a bar for a session that has not closed yet is dropped, never returned
    expect("unfinalised bar dropped",
           dates(frame([(2026, 12, 7, 16, 0)],
                       now=datetime(2026, 12, 7, 20, 0, tzinfo=UTC))), [])

    # 6. requesting end=2026-12-07 trims anything later
    expect("end trims 2026-12-08 bar",
           dates(frame([(2026, 12, 8, 2, 0)], end="2026-12-07", now=later)), [])

    # 7. pre-23/5 bars keep the legacy UTC calendar date (bit-for-bit)
    legacy = datetime(2025, 6, 11, 12, 0, tzinfo=UTC)
    expect("pre-gate bar 2025-06-09 22:00 ET keeps UTC date",
           dates(frame([(2025, 6, 10, 2, 0)], now=legacy)),
           [datetime(2025, 6, 10).date()])

    # 8. Friday night does not roll to Monday
    friday = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)
    expect("Friday 18:30 ET -> 2026-12-11",
           dates(frame([(2026, 12, 11, 23, 30)], now=friday)),
           [datetime(2026, 12, 11).date()])

    # 9. non-US venues are untouched by the US rules
    expect("HK bar keeps its own date",
           dates(frame([(2026, 12, 8, 1, 0)], tz="Asia/Hong_Kong", now=later)),
           [datetime(2026, 12, 8).date()])

    # 10. the estimator itself: it refuses before the cross and estimates after
    before = estimator_status(datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    expect("estimator before 16:00 ET -> awaiting-close",
           before["status"], "awaiting-close")
    expect("awaiting-close names the finality instant",
           before.get("bar_final_at"), "2026-12-07T21:30:00+00:00")
    expect("awaiting-close has no estimated NAV",
           before.get("estimated_nav"), None)
    after = estimator_status(datetime(2026, 12, 8, 2, 0, tzinfo=UTC))
    expect("estimator after the same close -> estimates",
           after["status"] != "awaiting-close", True)
    expect("after the close the target session is unchanged",
           after["target_nav_date"], "2026-12-07")

    print(f"mismatches: {mismatches} / {checked}")
    return 1 if mismatches else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - probe reports, never masks
        print(f"ERROR {type(exc).__name__}: {exc}")
        sys.exit(2)
