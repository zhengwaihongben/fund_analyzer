#!/usr/bin/env python
"""23/5 上線後的校準探針（觀測，不是自動修復）。

用途：2026-12-07（北京 10:00 = 美東 12-06 21:00）23/5 生效後，用真實資料
一次性確認「我們對新交易時段的假設」還成立。判定表 6 項，每項 FAIL 都印出
「該改哪個檔案」。

兩個模式：
  * ``--self-test``（離線）：只用內建 fixture 斷言判定表，不連網、不讀寫 DB。
  * 預設（活體）：只讀。會打一次網路（Yahoo 日線戳記），不寫 DB、不寫 output。

刻意破壞驗證：``--self-test --inject-failure`` 會把「21:00–04:00 應為
OVERNIGHT」的期待值改成 CLOSED，因此第 1 項必然 FAIL、行程 exit 1 —— 用來
證明探針真的會抓到回歸，而不是永遠綠。

用法::

    python scripts/probe_235_live_check.py --self-test
    python scripts/probe_235_live_check.py            # 活體，只讀
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.config import PRICE_AVAILABILITY_LAG_MINUTES  # noqa: E402
from fa.analysis.market_monitor import _declares_session_quotes  # noqa: E402
from fa.data.intraday_provider import get_intraday_provider  # noqa: E402
from fa.data.price_provider import bar_trading_date  # noqa: E402
from fa.data.providers import (  # noqa: E402
    INTRADAY_QUOTE_SESSIONS,
    KIND_INTRADAY,
    unsupported_sessions,
)
from fa.data.qdii_market import us_bar_final_at, us_bar_is_final  # noqa: E402
from fa.market.session import (  # noqa: E402
    EARLY_CLOSE_AT,
    OVERNIGHT_EFFECTIVE_FROM,
    POST_MARKET_END,
    PRE_MARKET_START,
    REGULAR_CLOSE,
    REGULAR_OPEN,
    resolve_session,
    trade_date_for,
    us_early_closes,
)
from fa.utils.calendars import calendar_for  # noqa: E402

NY = ZoneInfo("America/New_York")
BEIJING = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc

#: 23/5 的隔夜窗（美東壁鐘）。
OVERNIGHT_START = time(21, 0)
OVERNIGHT_END = time(4, 0)
#: 隔夜段成交歸屬「下一個交易日」的起點（美東壁鐘）。
TRADE_DATE_ROLLS_AT = time(21, 0)

#: 每項 FAIL 要指名的修法位置（t14 手冊逐條對應）。
FIX_SESSION = "fa/market/session.py（resolve_session / trade_date_for）"
FIX_PRICE = "fa/data/price_provider.py（bar_trading_date）"
FIX_QDII = "fa/data/qdii_market.py（us_bar_final_at / us_bar_is_final）或 fa/analysis/nav_estimator.py"
FIX_MONITOR = "fa/data/providers.py（yahoo session_states）／ fa/analysis/market_monitor.py（_declares_session_quotes）"
FIX_ANCHOR = "fa/market/session.py（REGULAR_CLOSE / us_early_closes）／ fa/data/qdii_market.py（us_bar_final_at）"

INJECTED: set[str] = set()


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


def at(day: date, wall: time, tz: ZoneInfo = NY) -> datetime:
    return datetime.combine(day, wall, tzinfo=tz)


# ---------------------------------------------------------------------------
# 獨立實作的規格（探針的期待值不叫用產品邏輯，才抓得到產品漂移）
# ---------------------------------------------------------------------------
def expected(instant: datetime) -> tuple[str, date]:
    """23/5 規格的獨立實作：回 (session state, trade date)。

    隔夜段只在「今晚接得到下一個交易日」時存在（週一至週四夜 + 週日 21:00
    接週一）；週五夜與假日前夜沒有隔夜。00:00–04:00 的尾巴屬於「當天」這個
    交易日的 session。
    """
    local = instant.astimezone(NY)
    wall = local.time()
    day = local.date()
    calendar = calendar_for("US")
    trading = calendar.is_trading_day(day)
    next_day = _next_trading_day(day)
    overnight_tonight = next_day == day + timedelta(days=1)

    if wall >= OVERNIGHT_START:          # 21:00–24:00
        if "session" in INJECTED:
            return "CLOSED", day
        if overnight_tonight:
            return "OVERNIGHT", next_day
        return "CLOSED", day
    if wall < OVERNIGHT_END:             # 00:00–04:00（前晚 session 的尾巴）
        if "session" in INJECTED:
            return "CLOSED", day
        return ("OVERNIGHT", day) if trading else ("CLOSED", day)
    if not trading:
        return "HOLIDAY", day
    if wall < PRE_MARKET_START:
        return "CLOSED", day
    if wall < REGULAR_OPEN:
        return "PRE_MARKET", day
    close = us_early_closes.get(day) or REGULAR_CLOSE
    if wall < close:
        return "REGULAR_SESSION", day
    if close != REGULAR_CLOSE and wall < REGULAR_CLOSE:
        return "EARLY_CLOSE", day
    if wall < POST_MARKET_END:
        return "POST_MARKET", day
    if overnight_tonight:                # 20:00–21:00 維護空窗（週一至週四）
        return "PAUSE", next_day
    return "CLOSED", day


def _next_trading_day(day: date) -> date:
    calendar = calendar_for("US")
    for offset in range(1, 15):
        candidate = day + timedelta(days=offset)
        if calendar.is_trading_day(candidate):
            return candidate
    return day + timedelta(days=1)


def _previous_trading_day(day: date) -> date:
    calendar = calendar_for("US")
    for offset in range(1, 15):
        candidate = day - timedelta(days=offset)
        if calendar.is_trading_day(candidate):
            return candidate
    return day - timedelta(days=1)


# ---------------------------------------------------------------------------
# 判定表
# ---------------------------------------------------------------------------
class Check:
    def __init__(self, key: str, title: str, fix: str) -> None:
        self.key = key
        self.title = title
        self.fix = fix


CHECKS = (
    Check("session", "當下 session 與 trade date 符合 23/5 規則", FIX_SESSION),
    Check("yahoo", "Yahoo 日線戳記仍在開盤鐘（未改成收盤時刻）", FIX_PRICE),
    Check("qdii", "QDII 估算在未定稿窗口回 awaiting-close", FIX_QDII),
    Check("monitor", "盤後監控在 OVERNIGHT 段標 session_quotes_gap 且不請求 provider", FIX_MONITOR),
    Check("anchor", "16:00 ET 收盤仍是 bar_final_at 的唯一基準（半日 13:00）", FIX_ANCHOR),
    Check("legacy", "既有兩支探針仍 0 mismatches", "scripts/probe_us_235_sessions.py / scripts/probe_qdii_235_close.py"),
)


SESSION_INSTANTS = (
    # 生效瞬間：12-06（週日）21:00 ET = 12-07 02:00Z，第一個隔夜 session
    utc(2026, 12, 7, 2, 0),
    # 隔夜尾巴 03:59 ET 仍在隔夜段
    utc(2026, 12, 7, 8, 59),
    # 04:00 ET 切回盤前
    utc(2026, 12, 7, 9, 0),
    # 開盤
    utc(2026, 12, 7, 14, 30),
    # 16:00 ET Closing Cross → 盤後
    utc(2026, 12, 7, 21, 0),
    # 20:00 ET 維護空窗（週一）
    utc(2026, 12, 8, 1, 0),
    # 20:59 ET 仍在空窗
    utc(2026, 12, 8, 1, 59),
    # 21:00 ET 進入隔夜，交易日滾到 12-08
    utc(2026, 12, 8, 2, 0),
    # 週五 20:30 ET：沒有隔夜 session，回 CLOSED 且交易日不滾動
    utc(2026, 12, 12, 1, 30),
)

YAHOO_CASES = (
    # Yahoo 的美股日線戳記 = 開盤鐘（EST 14:30Z / EDT 13:30Z）
    (utc(2026, 12, 7, 14, 30), date(2026, 12, 7)),
    (utc(2026, 12, 8, 14, 30), date(2026, 12, 8)),
)


def check_session(now: datetime | None, *, fixtures: bool) -> tuple[bool, str]:
    cases = SESSION_INSTANTS if fixtures else (now,)
    problems: list[str] = []
    lines: list[str] = []
    for instant in cases:
        want_state, want_date = expected(instant)
        session = resolve_session(instant)
        got_state = session.session_state.value
        got_date = trade_date_for(instant)
        local = instant.astimezone(NY)
        lines.append(f"{local:%m-%d %H:%M} ET → {got_state}/{got_date}")
        if got_state != want_state:
            problems.append(f"{local:%m-%d %H:%M} ET 狀態 {got_state} ≠ 期待 {want_state}")
        if got_date != want_date:
            problems.append(f"{local:%m-%d %H:%M} ET 交易日 {got_date} ≠ 期待 {want_date}")
        if session.session_date != local.date():
            problems.append(f"{local:%m-%d %H:%M} ET session_date {session.session_date} 不等於 ET 曆日")
    if problems:
        return False, f"{'; '.join(problems)} ｜ 實測 {' | '.join(lines)}"
    return True, " | ".join(lines[:3]) + (" …" if len(lines) > 3 else "")


def _raw_daily_stamps(symbol: str = "SPY") -> tuple[list[datetime] | None, str | None, str]:
    """從 chart API 取原始 timestamp 與 meta.exchangeTimezoneName（只讀）。

    刻意不用 ``_yf_ticker_history``：那條路徑把索引正規化成 UTC 午夜
    （00:00 ET），看不到 vendor 真正的日線戳記位置。
    """
    import requests

    from fa.config import REQUEST_TIMEOUT
    from fa.data.qdii_market import CHART_URL, _BROWSER_HEADERS

    url = CHART_URL.format(symbol=requests.utils.quote(symbol))
    try:
        resp = requests.get(url, headers=_BROWSER_HEADERS,
                            params={"range": "5d", "interval": "1d"},
                            timeout=REQUEST_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - 網路層一律降級
        return None, None, f"下載失敗：{exc}"
    if resp.status_code != 200:
        return None, None, f"HTTP {resp.status_code}"
    try:
        payload = resp.json()
    except ValueError:
        return None, None, "回傳不是 JSON"
    results = ((payload.get("chart") or {}).get("result") or [])
    if not results:
        return None, None, "chart.result 為空"
    result = results[0]
    meta = result.get("meta") or {}
    stamps = [datetime.fromtimestamp(int(t), UTC)
              for t in (result.get("timestamp") or []) if t is not None]
    if not stamps:
        return None, None, "timestamp 為空"
    return stamps, meta.get("exchangeTimezoneName"), ""


def check_yahoo(now: datetime | None, *, fixtures: bool) -> tuple[bool, str]:
    """日線戳記必須落在美東 09:25–09:35；否則 bar_trading_date 需要重寫。"""
    tz_name: str | None = None
    if fixtures:
        stamps = [stamp for stamp, _ in YAHOO_CASES]
    else:
        stamps, tz_name, error = _raw_daily_stamps("SPY")
        if stamps is None:
            return False, f"抓不到 SPY 日線（{error}），無法判定戳記位置"
    problems: list[str] = []
    lines: list[str] = []
    if tz_name is not None:
        lines.append(f"exchangeTimezoneName={tz_name}")
        from fa.data.qdii_market import is_us_session_zone
        if not is_us_session_zone(tz_name):
            problems.append(
                f"meta.exchangeTimezoneName={tz_name!r} 不被 is_us_session_zone 認作美股時區")
    for stamp in stamps:
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        wall = stamp.astimezone(NY)
        got = bar_trading_date(stamp, tz_name or "America/New_York")
        lines.append(f"{stamp.isoformat()} → ET {wall:%H:%M} → {got}")
        if not (time(9, 25) <= wall.time() <= time(9, 35)):
            problems.append(
                f"{stamp.isoformat()} 的 ET 壁鐘是 {wall:%H:%M}，不是開盤鐘（09:25–09:35）")
        if got != wall.date():
            problems.append(f"{stamp.isoformat()} 的 bar_trading_date {got} ≠ ET 曆日 {wall.date()}")
    return not problems, " | ".join(lines[:4]) + (" …" if len(lines) > 4 else "")


QDII_CASES = (
    utc(2026, 12, 7, 2, 0),    # 北京 12-07 10:00，ET 12-06 21:00
    utc(2026, 12, 7, 12, 0),   # 北京 20:00
    utc(2026, 12, 7, 20, 0),   # 北京 12-08 04:00
    utc(2026, 12, 7, 21, 29),  # 北京 12-08 05:29（收盤後 一分鐘前）
    utc(2026, 12, 7, 21, 30),  # 北京 12-08 05:30（已定稿）
)


def check_qdii(now: datetime | None, *, fixtures: bool) -> tuple[bool, str]:
    """北京 10:00–次日 05:00 的估算窗口：未定稿就必須 awaiting-close。"""
    cases = QDII_CASES if fixtures else (now,)
    problems: list[str] = []
    lines: list[str] = []
    awaiting_seen = False
    for instant in cases:
        day = trade_date_for(instant)
        final_at = us_bar_final_at(day)
        is_final = us_bar_is_final(day, now=instant)
        should_final = final_at <= instant
        if is_final != should_final:
            problems.append(
                f"{instant.isoformat()} 的 us_bar_is_final({day})={is_final}，"
                f"但 final_at={final_at.isoformat()} 應為 {should_final}")
        if not is_final:
            awaiting_seen = True
        previous = _previous_trading_day(day)
        if not us_bar_is_final(previous, now=instant):
            problems.append(
                f"{instant.isoformat()} 時「最近已收盤交易日」{previous} 竟未定稿")
        window = instant.astimezone(BEIJING)
        lines.append(f"{window:%m-%d %H:%M} 北京 → target {day} final_at {final_at:%H:%M}Z")
    if fixtures and not awaiting_seen:
        problems.append("fixture 沒有涵蓋任何「未定稿 → awaiting-close」的窗口，測試無效")
    return not problems, " | ".join(lines[:3]) + (" …" if len(lines) > 3 else "")


def check_monitor(now: datetime | None, *, fixtures: bool) -> tuple[bool, str]:
    """OVERNIGHT 必須落在 provider 未宣告的缺口，且真的不去請求。"""
    provider = get_intraday_provider()
    capability = provider.capability
    name = getattr(provider, "name", "yahoo")
    gap = unsupported_sessions(name, KIND_INTRADAY, capability=capability)
    declared = frozenset(getattr(capability, "session_states", ()) or ())
    problems: list[str] = []
    if "OVERNIGHT" not in INTRADAY_QUOTE_SESSIONS:
        problems.append("INTRADAY_QUOTE_SESSIONS 沒有 OVERNIGHT（session 清單被改壞）")
    if "OVERNIGHT" not in gap:
        problems.append(
            f"provider {name} 的 session_states 已含 OVERNIGHT，缺口表不再列出它 → "
            "監控會以為隔夜報價可用")
    if "OVERNIGHT" in declared:
        problems.append(f"capability.session_states 意外包含 OVERNIGHT（宣告 {sorted(declared)}）")
    if _declares_session_quotes("OVERNIGHT", capability, provider):
        problems.append("_declares_session_quotes(OVERNIGHT) 為 True → 會去請求 provider")
    if not _declares_session_quotes("REGULAR_SESSION", capability, provider):
        problems.append("_declares_session_quotes(REGULAR_SESSION) 為 False → 一般時段反而被閘掉")
    detail = f"provider={name} 宣告 {sorted(declared)} 缺口 {sorted(gap)}"
    return not problems, detail


def check_anchor(now: datetime | None, *, fixtures: bool) -> tuple[bool, str]:
    """16:00 ET（半日 13:00 ET）+ 可用延遲 = bar_final_at；交割價錨點不得漂移。"""
    problems: list[str] = []
    lines: list[str] = []
    if REGULAR_CLOSE != time(16, 0):
        problems.append(f"REGULAR_CLOSE={REGULAR_CLOSE}，不再是 16:00")
    if EARLY_CLOSE_AT != time(13, 0):
        problems.append(f"EARLY_CLOSE_AT={EARLY_CLOSE_AT}，不再是 13:00")
    normal_day = date(2026, 12, 7)
    half_day = date(2026, 11, 27)
    if not us_early_closes.get(half_day):
        problems.append(f"半日表沒有 {half_day}（早收日遺失）")
    lag = timedelta(minutes=PRICE_AVAILABILITY_LAG_MINUTES)
    for day, close_wall, label in (
        (normal_day, time(16, 0), "正常日"),
        (half_day, time(13, 0), "半日"),
    ):
        final_at = us_bar_final_at(day)
        wanted = datetime.combine(day, close_wall, tzinfo=NY) + lag
        lines.append(f"{label} {day} → {final_at.astimezone(UTC):%H:%M}Z（期待 {wanted.astimezone(UTC):%H:%M}Z）")
        if final_at.astimezone(UTC) != wanted.astimezone(UTC):
            problems.append(
                f"{day}（{label}）us_bar_final_at={final_at.isoformat()}，"
                f"期待收盤 + 延遲 = {wanted.isoformat()}")
    if us_bar_is_final(normal_day, now=utc(2026, 12, 7, 21, 29, 59)):
        problems.append("21:29:59Z 就被判為定稿（延遲被吃掉）")
    if not us_bar_is_final(normal_day, now=utc(2026, 12, 7, 21, 30, 0)):
        problems.append("21:30:00Z 仍未定稿（延遲被放大）")
    return not problems, " | ".join(lines)


MISMATCH_RE = re.compile(r"mismatches:\s*0\s*/")


def check_legacy(now: datetime | None, *, fixtures: bool) -> tuple[bool, str]:
    """兩支既有探針仍是 0 mismatches（用 subprocess，避免互相污染 stdout）。"""
    problems: list[str] = []
    lines: list[str] = []
    for script in ("scripts/probe_us_235_sessions.py", "scripts/probe_qdii_235_close.py"):
        proc = subprocess.run(
            [sys.executable, str(ROOT / script)],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        output = f"{proc.stdout}\n{proc.stderr}"
        lines.append(f"{script} rc={proc.returncode}")
        if proc.returncode != 0:
            problems.append(f"{script} exit {proc.returncode}")
        elif not MISMATCH_RE.search(output):
            problems.append(f"{script} 沒有印出「mismatches: 0 / N」")
    return not problems, " | ".join(lines)


CHECK_FUNCS = {
    "session": check_session,
    "yahoo": check_yahoo,
    "qdii": check_qdii,
    "monitor": check_monitor,
    "anchor": check_anchor,
    "legacy": check_legacy,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="23/5 上線後校準探針（只讀）")
    parser.add_argument("--self-test", action="store_true", help="離線：只用內建 fixture")
    parser.add_argument("--inject-failure", nargs="?", const="all", default="",
                        metavar="KEY[,KEY]",
                        help="配合 --self-test：刻意讓指定判定項 FAIL（all = 全部），"
                             "用來證明探針會抓到回歸")
    args = parser.parse_args(argv)
    if args.inject_failure and not args.self_test:
        parser.error("--inject-failure 只能跟 --self-test 一起用")
    if args.inject_failure:
        wanted = {args.inject_failure} if args.inject_failure == "all" else {
            part.strip() for part in args.inject_failure.split(",") if part.strip()}
        unknown = wanted - {check.key for check in CHECKS} - {"all"}
        if unknown:
            parser.error(f"不認識的判定項：{', '.join(sorted(unknown))}")
        INJECTED.update({check.key for check in CHECKS} if "all" in wanted else wanted)

    fixtures = args.self_test
    now = datetime.now(UTC)
    mode = "self-test（離線）" if fixtures else "live（只讀）"
    print(f"23/5 校準探針 — {mode} — now={now.isoformat()}")
    print(f"overnight 生效於 {OVERNIGHT_EFFECTIVE_FROM.isoformat()}；"
          f"窗口 {OVERNIGHT_START:%H:%M}–{OVERNIGHT_END:%H:%M} ET\n")

    failures = 0
    for index, check in enumerate(CHECKS, start=1):
        ok, detail = CHECK_FUNCS[check.key](now, fixtures=fixtures)
        if check.key in INJECTED and ok:
            ok, detail = False, f"{detail} ｜ （--inject-failure 注入，強制此項 FAIL）"
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        print(f"[{status}] {index}. {check.title}")
        if detail:
            print(f"       {detail}")
        if not ok:
            print(f"       → 要改：{check.fix}（手冊：docs/development/23_5_go_live_checklist.md）")
    total = len(CHECKS)
    print(f"\nmismatches: {failures} / {total}")
    print("注意：這是觀測，不是自動修復。FAIL 只代表「假設需要重新確認」。")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
