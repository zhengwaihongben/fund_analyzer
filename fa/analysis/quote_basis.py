"""報價基準（quote basis）：哪一根 bar 可以當「成交價」（P9）。

23/5 之後，同一個交易日會出現三種價格：

* 盤中（09:30-16:00 ET）的即時報價；
* 16:00 ET 的收盤競價價（Closing Cross，基金的 NAV 錨點）；
* 16:00-20:00 與 21:00-04:00 的延長／隔夜報價（屬於**下一個**交易日）。

把「現在的報價」直接當成「今天的成交價」在單一 session 的時代幾乎總是對的，
23/5 之後則在盤中、盤後、隔夜三個時段都會錯。本模組把這個判斷集中成一份
**表格 + 一個純函式**，供 `fa.analysis.market_monitor` 與 GUI 共用；它刻意
不自創 session 與交易日判斷，那是 :mod:`fa.market.session` 的職責。

設計原則
--------
1. **只回判決，不改資料**：`classify_bar_basis()` 只回答「這根 bar 是哪一種基準、
   能不能當成交價、定稿了沒」，不修改任何欄位。
2. **預設保守**：任何不確定的情況（缺日期、未來日期、未知 session）都回
   `UNAVAILABLE`，不得把不確定的 bar 當成交價。
3. **隔夜永不結算**：隔夜段的 bar 屬於下一個交易日，永遠不能當成當日成交價
   （`usable_for_settlement is False`），即使它已經「定稿」。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from fa.market.session import EXCHANGE_TIMEZONE, REGULAR_CLOSE, SessionState

#: 本 session 的即時報價，尚未定稿（16:00 收盤競價之前）。
QUOTE_BASIS_LIVE = "live"
#: 當日 16:00 收盤競價價，已定稿，可當成交價。
QUOTE_BASIS_SESSION_CLOSE = "session-close"
#: 前一交易日的收盤價，已定稿；可用於顯示，但不是當日成交價。
QUOTE_BASIS_PRIOR_SESSION = "prior-session"
#: 隔夜段的 bar：屬於下一個交易日，永不結算。
QUOTE_BASIS_OVERNIGHT = "overnight"
#: 無法判定（缺日期、未來日期、未知 session）。
QUOTE_BASIS_UNAVAILABLE = "unavailable"

#: ``quote_basis`` 的中文標籤（GUI 與訊息共用）。
BASIS_LABELS = {
    QUOTE_BASIS_LIVE: "盘中(未定稿)",
    QUOTE_BASIS_SESSION_CLOSE: "收盘竞价",
    QUOTE_BASIS_PRIOR_SESSION: "前收盘",
    QUOTE_BASIS_OVERNIGHT: "隔夜(下一交易日)",
    QUOTE_BASIS_UNAVAILABLE: "无",
}

#: 可當「當日成交價」的基準。
SETTLEMENT_BASES = frozenset({QUOTE_BASIS_SESSION_CLOSE})

#: 各 session 狀態的預設基準（無 bar 時使用）。表格化是為了讓「新增 session」
#: 變成改一列，而不是散在 if/elif 裡。
BASIS_BY_SESSION = {
    SessionState.REGULAR_SESSION.value: QUOTE_BASIS_LIVE,
    SessionState.EARLY_CLOSE.value: QUOTE_BASIS_LIVE,
    SessionState.PRE_MARKET.value: QUOTE_BASIS_LIVE,
    SessionState.POST_MARKET.value: QUOTE_BASIS_LIVE,
    SessionState.OVERNIGHT.value: QUOTE_BASIS_OVERNIGHT,
    SessionState.PAUSE.value: QUOTE_BASIS_PRIOR_SESSION,
    SessionState.CLOSED.value: QUOTE_BASIS_SESSION_CLOSE,
    SessionState.HOLIDAY.value: QUOTE_BASIS_PRIOR_SESSION,
    SessionState.UNKNOWN.value: QUOTE_BASIS_UNAVAILABLE,
}

#: 交易時段（bar 屬於當天就是「本日盤中」）。
_ACTIVE_INTRADAY_STATES = frozenset({
    SessionState.PRE_MARKET.value,
    SessionState.REGULAR_SESSION.value,
    SessionState.EARLY_CLOSE.value,
    SessionState.POST_MARKET.value,
})

_EXCHANGE_TZ = ZoneInfo(EXCHANGE_TIMEZONE)


@dataclass(frozen=True)
class QuoteBasis:
    """一根 bar 相對於某個交易日的基準判決。"""

    kind: str
    trade_date: date | None
    final: bool
    usable_for_settlement: bool
    reason: str = ""

    @property
    def label(self) -> str:
        return BASIS_LABELS.get(self.kind, self.kind)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "label": self.label,
            "trade_date": self.trade_date.isoformat() if self.trade_date else None,
            "final": bool(self.final),
            "usable_for_settlement": bool(self.usable_for_settlement),
            "reason": self.reason,
        }


def close_instant(trade_date: date, *, close_at: time | None = None) -> datetime:
    """該交易日的收盤競價時刻（美東時間，帶時區）。"""
    moment = close_at or REGULAR_CLOSE
    return datetime.combine(trade_date, moment, tzinfo=_EXCHANGE_TZ)


def is_final(trade_date: date | None, now: datetime, *,
             close_at: time | None = None) -> bool:
    """該交易日的日線是否已定稿（過了 16:00 ET 收盤競價）。

    「未定稿」不等於「不能看」——盤中報價當然可以顯示；它只是不能當成交價，
    也不能當成已收盤的日線。這個區分就是 23/5 之後最容易搞錯的地方。
    """
    if trade_date is None or now is None:
        return False
    return now.astimezone(_EXCHANGE_TZ) >= close_instant(trade_date, close_at=close_at)


def _unavailable(reason: str, trade_date: date | None = None) -> QuoteBasis:
    return QuoteBasis(
        kind=QUOTE_BASIS_UNAVAILABLE,
        trade_date=trade_date,
        final=False,
        usable_for_settlement=False,
        reason=reason,
    )


def classify_bar_basis(
    *,
    session_state: str,
    trade_date: date | None,
    bar_trade_date: date | None,
    now: datetime,
    close_at: time | None = None,
) -> QuoteBasis:
    """判定 ``bar_trade_date`` 那根 bar 在 ``session_state`` 下的基準。

    :param session_state: 當下 session 的狀態字串（``MarketSession.session_state``）。
    :param trade_date: 當下 session 所屬的交易日（``MarketSession.trade_date``）。
    :param bar_trade_date: 這根 bar 的交易日（``bar_trading_date()``）。
    :param now: 判定用的觀測時刻（帶時區）。
    """
    state = str(session_state or "").strip() or SessionState.UNKNOWN.value
    if state not in BASIS_BY_SESSION:
        # 新增 session 狀態卻忘了登記基準：明確失敗，不得默默當成 live。
        return _unavailable(f"unknown-session-state:{state}", trade_date)
    if bar_trade_date is None:
        return _unavailable("bar-has-no-trade-date", trade_date)
    if trade_date is None:
        return _unavailable("session-has-no-trade-date", None)
    if now is None:
        return _unavailable("no-observation-instant", trade_date)

    if state == SessionState.OVERNIGHT.value:
        if bar_trade_date > trade_date:
            # 21:00-24:00 的成交歸下一個交易日：它是「未來的交易日」的即時
            # 報價，既不是今天的收盤，也不是今天已定稿的資料。
            return QuoteBasis(
                kind=QUOTE_BASIS_OVERNIGHT,
                trade_date=trade_date,
                final=False,
                usable_for_settlement=False,
                reason="overnight-bar-belongs-to-next-trade-date",
            )
        if bar_trade_date == trade_date:
            return QuoteBasis(
                kind=QUOTE_BASIS_OVERNIGHT,
                trade_date=trade_date,
                final=False,
                usable_for_settlement=False,
                reason="overnight-bar-precedes-the-close",
            )
        return QuoteBasis(
            kind=QUOTE_BASIS_PRIOR_SESSION,
            trade_date=trade_date,
            final=True,
            usable_for_settlement=False,
            reason="overnight-quote-from-an-earlier-session",
        )

    if bar_trade_date > trade_date:
        return _unavailable("bar-dated-after-the-session", trade_date)

    if bar_trade_date < trade_date:
        return QuoteBasis(
            kind=QUOTE_BASIS_PRIOR_SESSION,
            trade_date=trade_date,
            final=True,
            usable_for_settlement=False,
            reason="quote-from-an-earlier-session",
        )

    # bar 屬於當天。
    final = is_final(trade_date, now, close_at=close_at)
    if state in _ACTIVE_INTRADAY_STATES:
        if final:
            return QuoteBasis(
                kind=QUOTE_BASIS_SESSION_CLOSE,
                trade_date=trade_date,
                final=True,
                usable_for_settlement=True,
                reason="after-the-closing-cross",
            )
        return QuoteBasis(
            kind=QUOTE_BASIS_LIVE,
            trade_date=trade_date,
            final=False,
            usable_for_settlement=False,
            reason="session-live-not-final",
        )

    # 收盤後/假日/空窗：當天的 bar 只有定稿後才算成交價。
    if final:
        return QuoteBasis(
            kind=QUOTE_BASIS_SESSION_CLOSE,
            trade_date=trade_date,
            final=True,
            usable_for_settlement=True,
            reason="closed-and-final",
        )
    return QuoteBasis(
        kind=QUOTE_BASIS_LIVE,
        trade_date=trade_date,
        final=False,
        usable_for_settlement=False,
        reason="not-final-before-the-closing-cross",
    )


def settlement_price(price: float | None, basis: QuoteBasis) -> float | None:
    """只有可結算的基準才回價格；其餘回 ``None``（不臆造成交價）。"""
    if price is None:
        return None
    if basis.usable_for_settlement and basis.kind in SETTLEMENT_BASES:
        return float(price)
    return None


__all__ = [
    "BASIS_BY_SESSION",
    "BASIS_LABELS",
    "QUOTE_BASIS_LIVE",
    "QUOTE_BASIS_OVERNIGHT",
    "QUOTE_BASIS_PRIOR_SESSION",
    "QUOTE_BASIS_SESSION_CLOSE",
    "QUOTE_BASIS_UNAVAILABLE",
    "SETTLEMENT_BASES",
    "QuoteBasis",
    "classify_bar_basis",
    "close_instant",
    "is_final",
    "settlement_price",
]
