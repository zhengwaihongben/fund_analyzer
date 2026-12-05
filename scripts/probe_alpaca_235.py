# -*- coding: utf-8 -*-
"""探針：Alpaca（BOATS）在 23/5 隔夜時段到底給不給得出 1 分鐘 bar？

只讀：不寫 DB、不寫輸出目錄、不呼叫任何會改狀態的 API。用途是「先問清楚、
再決定要不要接」。exit code：0 = 有憑證且拿到隔夜資料；1 = 有憑證但沒資料或
出錯；2 = 沒憑證（opt-in 未啟用，這是合法狀態）。

用法::

    python scripts/probe_alpaca_235.py                # 預設看最近一個隔夜窗口
    python scripts/probe_alpaca_235.py --ticker NVDA --tickers AAPL,MSFT,SPY
    python scripts/probe_alpaca_235.py --date 2026-12-07   # 指定交易日
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fa.config.user_config import resolve_alpaca_credentials  # noqa: E402
from fa.data import providers  # noqa: E402
from fa.data.alpaca_provider import (  # noqa: E402
    AlpacaCredentials,
    fetch_bars,
)
from fa.market.session import EXCHANGE_TIMEZONE, trade_date_for  # noqa: E402

OVERNIGHT_START_HOUR = 21
OVERNIGHT_END_HOUR = 4


def overnight_window(trade_day: str | None = None) -> tuple[datetime, datetime]:
    """回傳 ``(start, end)``：某個交易日的隔夜窗口（21:00–04:00 ET，換成 UTC）。

    沒給 ``trade_day`` 就用「現在」所在（或剛結束）的那一個窗口。
    """
    from zoneinfo import ZoneInfo

    eastern = ZoneInfo(EXCHANGE_TIMEZONE)
    if trade_day:
        day = datetime.fromisoformat(trade_day).date()
        start_local = datetime(day.year, day.month, day.day,
                               OVERNIGHT_START_HOUR, tzinfo=eastern)
        end_local = start_local + timedelta(hours=7)
        return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)

    now_local = datetime.now(timezone.utc).astimezone(eastern)
    if now_local.hour < OVERNIGHT_END_HOUR:  # 凌晨：窗口從昨晚開始
        start_local = (now_local - timedelta(days=1)).replace(
            hour=OVERNIGHT_START_HOUR, minute=0, second=0, microsecond=0)
    elif now_local.hour >= OVERNIGHT_START_HOUR:  # 晚上：窗口今晚開始
        start_local = now_local.replace(
            hour=OVERNIGHT_START_HOUR, minute=0, second=0, microsecond=0)
    else:  # 白天：最近一個已結束的窗口是昨晚
        start_local = (now_local - timedelta(days=1)).replace(
            hour=OVERNIGHT_START_HOUR, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(hours=7)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Probe Alpaca BOATS overnight bars")
    parser.add_argument("--ticker", default="AAPL", help="單一 ticker")
    parser.add_argument("--tickers", default="", help="逗號分隔的多個 ticker（覆寫 --ticker）")
    parser.add_argument("--date", default="", help="交易日 YYYY-MM-DD（預設：最近的隔夜窗口）")
    args = parser.parse_args(argv)

    tickers = ([item.strip().upper() for item in args.tickers.split(",") if item.strip()]
               or [args.ticker.strip().upper()])
    start, end = overnight_window(args.date or None)

    print("== Alpaca 23/5 overnight probe ==")
    print(f"window : {start.isoformat()} → {end.isoformat()} (UTC)")
    print(f"tickers: {', '.join(tickers)}")

    key_id, secret, source = resolve_alpaca_credentials()
    capability = providers.capabilities("alpaca", providers.KIND_INTRADAY)
    print(f"creds  : {'yes' if key_id and secret else 'no'} (source={source})")
    print(f"registry: {'declared' if capability else 'not declared (opt-in 未啟用)'}")
    if not (key_id and secret):
        print("\n沒有 Alpaca 憑證 → not-configured，不連網。")
        print("設定方式：FA_ALPACA_KEY_ID / FA_ALPACA_SECRET 環境變數，")
        print("或用 fa.config.user_config.set_alpaca_credentials(key_id, secret)。")
        return 2

    result = fetch_bars(tickers, start, end,
                        credentials=AlpacaCredentials(key_id, secret))
    print(f"\nstatus : ok={result.ok} http={result.status_code} pages={result.pages} "
          f"bars={len(result.bars)}")
    if result.unavailable_reason:
        print(f"reason : {result.unavailable_reason}")
    if result.error:
        print(f"error  : {result.error}")
    if not result.bars:
        print("\n沒有拿到任何 BOATS bar —— 這個窗口可能沒有成交、或方案不含 BOATS 歷史。")
        print("不要合成價格；呼叫端應走 unavailable 降級。")
        return 1

    by_ticker: dict[str, list] = {}
    for bar in result.bars:
        by_ticker.setdefault(bar.ticker, []).append(bar)
    for ticker, rows in sorted(by_ticker.items()):
        rows.sort(key=lambda item: item.start)
        first, last = rows[0], rows[-1]
        states = sorted({row.session_state for row in rows})
        print(f"\n{ticker}: {len(rows)} bars  {first.start.isoformat()} → {last.end.isoformat()}")
        print(f"  session states: {', '.join(states)}")
        print(f"  trade_date_for(last.end) = {trade_date_for(last.end).isoformat()}")
        print(f"  last close = {last.close}")
    print("\n完成：資料可直接餵給 market_monitor 的隔夜分支（P6 之後）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
