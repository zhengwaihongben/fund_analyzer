# -*- coding: utf-8 -*-
"""Probe: does the US session model see Nasdaq's 23/5 overnight session?

Minimal verification for the 2026-12-06 rule change. Read-only: prints a
table of expected-vs-actual and exits 1 if any instant disagrees.

Usage:  python scripts/probe_us_235_sessions.py
"""
import datetime as dt
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fa.data.price_provider import bar_trading_date  # noqa: E402
from fa.market.session import EXCHANGE_TIMEZONE, resolve_session  # noqa: E402

UTC = dt.timezone.utc
ET = ZoneInfo(EXCHANGE_TIMEZONE)


def et_instant(day: dt.date, wall: dt.time) -> dt.datetime:
    return dt.datetime.combine(day, wall, tzinfo=ET).astimezone(UTC)


def expected(instant: dt.datetime):
    """Nasdaq 23/5 as of 2026-12-06: overt 21:00-04:00, pre 04:00-09:30,
    reg 09:30-16:00, post 16:00-20:00, pause 20:00-21:00 (ET)."""
    local = instant.astimezone(ET)
    day, wall = local.date(), local.time()
    trade_date = day
    if wall >= dt.time(21, 0):
        state, trade_date = "OVERNIGHT", day + dt.timedelta(days=1)
    elif wall >= dt.time(20, 0):
        state, trade_date = "PAUSE", day + dt.timedelta(days=1)
    elif wall >= dt.time(16, 0):
        state = "POST_MARKET"
    elif wall >= dt.time(9, 30):
        state = "REGULAR_SESSION"
    elif wall >= dt.time(4, 0):
        state = "PRE_MARKET"
    else:  # 00:00-04:00 continues the session that opened the evening before
        state, trade_date = "OVERNIGHT", day
    if day.weekday() >= 5 and not (wall >= dt.time(21, 0)):
        state = "CLOSED_WEEKEND"
    return state, trade_date


CASES = [
    ("first 23/5 session opens", dt.date(2026, 12, 6), dt.time(21, 0)),
    ("overnight, past midnight", dt.date(2026, 12, 7), dt.time(0, 0)),
    ("pre-market boundary kept", dt.date(2026, 12, 7), dt.time(4, 0)),
    ("regular close anchor kept", dt.date(2026, 12, 7), dt.time(16, 0)),
    ("evening pause", dt.date(2026, 12, 7), dt.time(20, 30)),
    ("overnight, next trade date", dt.date(2026, 12, 7), dt.time(22, 0)),
    ("overnight tail, 03:00", dt.date(2026, 12, 8), dt.time(3, 0)),
]


def main() -> int:
    bad = 0
    print(f"{'case':28} {'ET wall':17} {'expect':16} {'actual':16} trade_date")
    print("-" * 104)
    for label, day, wall in CASES:
        instant = et_instant(day, wall)
        want_state, want_trade = expected(instant)
        session = resolve_session(instant)
        got_state, got_trade = session.session_state.value, session.session_date
        ok = got_state == want_state and got_trade == want_trade
        bad += 0 if ok else 1
        flag = "  " if ok else "!!"
        print(
            f"{flag}{label:26} {day} {wall:%H:%M}  {want_state:16} {got_state:16} "
            f"{want_trade} vs {got_trade}"
        )

    print("-" * 104)
    stamp = et_instant(dt.date(2026, 12, 6), dt.time(21, 0))
    got = bar_trading_date(stamp, EXCHANGE_TIMEZONE)
    print(f"bar_trading_date({stamp.isoformat()}) = {got}  (23/5 rule: 2026-12-07)")
    bad += 0 if got == dt.date(2026, 12, 7) else 1
    print("-" * 104)
    print(f"mismatches: {bad} / {len(CASES) + 1}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
