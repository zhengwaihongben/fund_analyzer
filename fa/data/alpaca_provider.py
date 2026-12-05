# -*- coding: utf-8 -*-
"""Alpaca（Blue Ocean ATS）隔夜 1 分鐘 bar —— opt-in provider（P6）。

為什麼需要它：yfinance 的 ``1m`` 只到 19:59 ET，20:00–04:00 ET 完全沒有資料
（見 ``docs/development/23_5_monitor.md``）。Alpaca 的 ``feed=boats`` 是 Blue
Ocean ATS 的成交，涵蓋 21:00–04:00 ET，所以隔夜時段只有它能誠實作答。

三條硬規則（來自 2026-12-05 的實測與官方文件）：

* **``feed=boats`` 寫死**。隔夜 feed 只存在於 latest 端點，對 ``/bars`` 會報錯；
  不顯式指定 ``boats`` 時預設是 ``sip``，免費方案會 422/403。
* **絕不合成價格**。沒有 bar 就是沒有 bar：不回前值、不插值、不補 0。呼叫端
  拿到 ``unavailable_reason`` 才可能誠實降級。
* **沒有憑證就完全安靜**。``not-configured`` 不連網、不拋例外、不改變任何
  預設 provider（yahoo 仍是預設）。

免費（Basic）方案的邊界：BOATS 歷史 bar 有 15 分鐘延遲、沒有 consolidated
tape、每股的 ``overnight_tradable`` 不保證。這些都寫在
``docs/development/23_5_alpaca.md``，不要把它當成即時報價。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import requests

from fa.config import ALPACA_DATA_URL, ALPACA_MAX_LIMIT, ALPACA_TIMEOUT_SECONDS
from fa.config.user_config import resolve_alpaca_credentials
from fa.data.providers import KIND_INTRADAY, ProviderCapability
from fa.market.quotes import IntradayBar
from fa.market.session import resolve_session
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

PROVIDER_NAME = "alpaca"
#: Blue Ocean ATS 的歷史 bar feed。**不要**改成 ``overnight``（那是 latest 端點
#: 的參數，對 /bars 會 400/422）。
FEED = "boats"
TIMEFRAME = "1Min"
ADJUSTMENT = "raw"
SORT = "asc"
DEFAULT_LIMIT = 1000
#: 防止供應商一直吐 next_page_token 造成無限迴圈。
MAX_PAGES = 50

# 錯誤原因（呼叫端與測試都靠這幾個字串判斷，不要隨意改字）。
UNAVAILABLE_NOT_CONFIGURED = "not-configured"
UNAVAILABLE_AUTH_FAILED = "auth-failed:401"
UNAVAILABLE_NOT_SUBSCRIBED = "not-subscribed"
UNAVAILABLE_RATE_LIMITED = "rate-limited:429"
UNAVAILABLE_TRANSPORT = "transport-error"
UNAVAILABLE_NO_BARS = "no-bars"

_NANOS_OR_MORE = re.compile(r"\.(\d{7,})")


@dataclass(frozen=True)
class AlpacaCredentials:
    """一組 Alpaca key。欄位名與 header 對齊，避免呼叫端記錯。"""

    key_id: str
    secret: str

    def headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.key_id,
            "APCA-API-SECRET-KEY": self.secret,
            "Accept": "application/json",
        }


@dataclass(frozen=True)
class AlpacaFetch:
    """一次抓取的結果：資料、明確的不可用原因，或硬錯誤。"""

    bars: tuple[IntradayBar, ...] = ()
    ok: bool = False
    unavailable_reason: str = ""
    error: str = ""
    status_code: int | None = None
    pages: int = 0
    requested: int = 0

    @property
    def not_configured(self) -> bool:
        return self.unavailable_reason == UNAVAILABLE_NOT_CONFIGURED

    def to_dict(self) -> dict:
        return {
            "provider": PROVIDER_NAME,
            "bars": len(self.bars),
            "ok": self.ok,
            "unavailable_reason": self.unavailable_reason,
            "error": self.error,
            "status_code": self.status_code,
            "pages": self.pages,
            "requested": self.requested,
        }


def alpaca_capability() -> ProviderCapability:
    """provider registry 用的 capability（由 providers.py 在已設定時登記）。

    宣告 OVERNIGHT 是這個 provider 存在的理由；PAUSE 刻意不宣告（交易所沒在
    交易，任何來源都給不出報價，那不是能力缺口）。
    """
    return ProviderCapability(
        provider=PROVIDER_NAME,
        kind=KIND_INTRADAY,
        markets=frozenset({"US"}),
        asset_types=frozenset({"equity", "equity_etf"}),
        intraday=True,
        tz_metadata=True,
        delay_minutes=15,
        auth_required=True,
        session_states=frozenset({
            "PRE_MARKET", "REGULAR_SESSION", "EARLY_CLOSE", "POST_MARKET",
            "OVERNIGHT",
        }),
        min_interval="1m",
        history_days=3650,
        has_timestamp=True,
        has_bid_ask=False,
        rate_limit_per_minute=200,
        notes="opt-in：Alpaca Basic 的 BOATS 成交，隔夜 21:00–04:00 ET 有 1 分鐘 "
              "bar但延遲約 15 分鐘、無 consolidated tape；需 APCA key",
    )


def _truncate_fraction(text: str) -> str:
    """把多於 6 位的小數截斷。

    Alpaca 的 ``t`` 可能帶 9 位奈秒（``...:00.123456789Z``），
    ``datetime.fromisoformat`` 在 3.10 會直接爆，在 3.11 之後行為也不一致。
    截斷（不是四捨五入）是唯一不會把 bar 推到下一秒的做法。
    """
    match = _NANOS_OR_MORE.search(text)
    if match is None:
        return text
    fraction = match.group(1)[:6]
    return text[: match.start()] + "." + fraction + text[match.end():]


def parse_bar_time(text: str) -> datetime:
    """把 Alpaca 的 RFC-3339 時間字串解析成 aware UTC。"""
    cleaned = _truncate_fraction(str(text or "").strip())
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    moment = datetime.fromisoformat(cleaned)
    if moment.tzinfo is None:
        raise ValueError(f"Alpaca bar 時間沒有時區：{text!r}")
    return moment.astimezone(timezone.utc)


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _bar_from_payload(ticker: str, payload: dict) -> IntradayBar | None:
    """一個 Alpaca bar → :class:`IntradayBar`；缺 Close 就丟掉（不補值）。"""
    if not isinstance(payload, dict):
        return None
    close = _finite(payload.get("c"))
    if close is None:
        return None
    start = parse_bar_time(payload.get("t"))
    end = start + timedelta(minutes=1)
    return IntradayBar(
        ticker=ticker,
        provider_symbol=ticker,
        start=start,
        end=end,
        open=_finite(payload.get("o")) if _finite(payload.get("o")) is not None else close,
        high=_finite(payload.get("h")) if _finite(payload.get("h")) is not None else close,
        low=_finite(payload.get("l")) if _finite(payload.get("l")) is not None else close,
        close=close,
        volume=_finite(payload.get("v")),
        session_state=resolve_session(end).session_state.value,
        quote_type="minute_bar",
        provider=PROVIDER_NAME,
    )


def _status_reason(status_code: int) -> str:
    if status_code == 401:
        return UNAVAILABLE_AUTH_FAILED
    if status_code in (403, 422):
        return UNAVAILABLE_NOT_SUBSCRIBED
    if status_code == 429:
        return UNAVAILABLE_RATE_LIMITED
    return f"http-error:{status_code}"


def _body_hint(response) -> str:
    """從回應取一小段可讀訊息；401 是 nginx 的 HTML，不能當 JSON 解析。"""
    try:
        text = response.text or ""
    except Exception:  # noqa: BLE001 - 取不到 body 不該蓋掉狀態碼
        return ""
    text = " ".join(text.split())
    return text[:160]


def fetch_bars(
    tickers,
    start: datetime,
    end: datetime,
    *,
    credentials: AlpacaCredentials | None = None,
    session=None,
    limit: int = DEFAULT_LIMIT,
    timeout: float = ALPACA_TIMEOUT_SECONDS,
) -> AlpacaFetch:
    """抓 ``tickers`` 在 ``[start, end]``（兩端都含）的 BOATS 1 分鐘 bar。

    ``session`` 可注入（測試用假的 ``requests.Session``）；沒給就自己建一個。
    任何非 200 都回帶原因的 :class:`AlpacaFetch`，不拋例外。
    """
    wanted = [str(t).strip().upper() for t in (tickers or ()) if str(t).strip()]
    if not wanted:
        return AlpacaFetch(ok=False, unavailable_reason=UNAVAILABLE_NO_BARS,
                           error="未提供任何 ticker", requested=0)
    if credentials is None:
        return AlpacaFetch(ok=False,
                           unavailable_reason=UNAVAILABLE_NOT_CONFIGURED,
                           error="未設定 Alpaca 憑證（FA_ALPACA_KEY_ID / FA_ALPACA_SECRET）",
                           requested=len(wanted))
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        raise ValueError("start/end 必須是 datetime")
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start/end 需要帶時區（UTC）")

    client = session if session is not None else requests.Session()
    page_token = ""
    pages = 0
    bars: list[IntradayBar] = []
    while True:
        pages += 1
        params = {
            "timeframe": TIMEFRAME,
            "start": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "end": end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            # 寫死的 feed：/bars 只認 boats（overnight 是 latest 端點的參數）。
            "feed": FEED,
            "adjustment": ADJUSTMENT,
            "sort": SORT,
            "limit": int(min(max(int(limit), 1), ALPACA_MAX_LIMIT)),
        }
        if page_token:
            params["page_token"] = page_token
        url = f"{ALPACA_DATA_URL.rstrip('/')}/v2/stocks/{wanted[0]}/bars"
        try:
            response = client.get(url, params=params,
                                  headers=credentials.headers(),
                                  timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 網路錯誤要變成可讀原因
            return AlpacaFetch(ok=False, unavailable_reason=UNAVAILABLE_TRANSPORT,
                               error=f"{type(exc).__name__}: {exc}",
                               pages=pages, requested=len(wanted))

        status = int(getattr(response, "status_code", 0) or 0)
        if status != 200:
            return AlpacaFetch(
                ok=False,
                unavailable_reason=_status_reason(status),
                error=_body_hint(response) or f"HTTP {status}",
                status_code=status,
                pages=pages,
                requested=len(wanted),
            )
        try:
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 - 200 但 body 不是 JSON
            return AlpacaFetch(ok=False, unavailable_reason=UNAVAILABLE_TRANSPORT,
                               error=f"JSON 解析失敗：{type(exc).__name__}",
                               status_code=status, pages=pages, requested=len(wanted))

        chunk = (payload or {}).get("bars") or {}
        for ticker, rows in chunk.items():
            for row in rows or ():
                bar = _bar_from_payload(str(ticker), row)
                if bar is not None:
                    bars.append(bar)
        page_token = str((payload or {}).get("next_page_token") or "")
        if not page_token:
            break
        if pages >= MAX_PAGES:
            log.warning("Alpaca 翻頁超過 %d 頁，停止（可能有更多資料）", MAX_PAGES)
            break

    if not bars:
        # 誠實回答「這個窗口沒有成交」，不合成任何值。
        return AlpacaFetch(ok=False, unavailable_reason=UNAVAILABLE_NO_BARS,
                           error="Alpaca 在該窗口沒有回傳任何 BOATS bar",
                           status_code=200, pages=pages, requested=len(wanted))
    return AlpacaFetch(bars=tuple(bars), ok=True, status_code=200,
                       pages=pages, requested=len(wanted))


def _period_days(period: str) -> int:
    text = str(period or "5d").strip().lower()
    if text.endswith("d") and text[:-1].isdigit():
        return max(1, int(text[:-1]))
    return 5


@dataclass
class AlpacaIntradayProvider:
    """``IntradayProvider`` 介面的 Alpaca 實作（opt-in，非預設）。"""

    name = PROVIDER_NAME

    def __init__(self, *, credentials: AlpacaCredentials | None = None,
                 session=None, capability: ProviderCapability | None = None,
                 clock=None) -> None:
        self.capability = capability or alpaca_capability()
        self._credentials = credentials
        self._session = session
        self._clock = clock

    # -- credentials ------------------------------------------------------
    def credentials(self) -> AlpacaCredentials | None:
        if self._credentials is not None:
            return self._credentials
        key_id, secret, _source = resolve_alpaca_credentials()
        if not key_id or not secret:
            return None
        return AlpacaCredentials(key_id=key_id, secret=secret)

    def is_configured(self) -> bool:
        return self.credentials() is not None

    def supports_session(self, session_state: str) -> bool:
        return str(session_state) in self.capability.session_states

    # -- fetch ------------------------------------------------------------
    def _unavailable(self, reason: str, *, as_of, error: str = "") -> object:
        # 延遲 import 只為了型別；模組頂層已 import IntradayFetch 會造成
        # intraday_provider ↔ alpaca_provider 循環（intraday_provider 需要
        # register_alpaca 的工廠）。
        from fa.data.intraday_provider import IntradayFetch

        return IntradayFetch(provider=self.name, bars=(), ok=False,
                             unavailable=True, unavailable_reason=reason,
                             error=error, fetched_at=as_of, attempts=0,
                             error_kind=reason.split(":", 1)[0])

    def fetch(self, request):
        from fa.data.intraday_provider import IntradayFetch, IntradayRequest

        if not isinstance(request, IntradayRequest):
            raise TypeError("AlpacaIntradayProvider.fetch 需要 IntradayRequest")
        as_of = request.as_of
        if as_of.tzinfo is None:
            raise ValueError("as_of 需要帶時區（UTC）")

        credentials = self.credentials()
        if credentials is None:
            return self._unavailable(UNAVAILABLE_NOT_CONFIGURED, as_of=as_of,
                                     error="未設定 Alpaca 憑證（opt-in，需 FA_ALPACA_KEY_ID / "
                                           "FA_ALPACA_SECRET 或使用者設定檔的 alpaca 段）")
        if not self.supports_session(request.session_state):
            return self._unavailable(
                f"session-not-supported:{request.session_state}", as_of=as_of)

        days = _period_days(request.period)
        window_start = as_of - timedelta(days=days)
        result = fetch_bars(request.tickers, window_start, as_of,
                            credentials=credentials, session=self._session)
        if result.ok:
            return IntradayFetch(provider=self.name, bars=result.bars, ok=True,
                                 unavailable=False, fetched_at=as_of, attempts=1)
        # 所有失敗都走 unavailable 路徑，且把 fetch_bars 的原因原樣帶出來：
        # 401/403/422/429 是「這個 provider 現在答不出來」，不是靜默失敗。
        reason = result.unavailable_reason or UNAVAILABLE_TRANSPORT
        return self._unavailable(reason, as_of=as_of, error=result.error)


__all__ = [
    "ADJUSTMENT",
    "AlpacaCredentials",
    "AlpacaFetch",
    "AlpacaIntradayProvider",
    "DEFAULT_LIMIT",
    "FEED",
    "MAX_PAGES",
    "PROVIDER_NAME",
    "TIMEFRAME",
    "UNAVAILABLE_AUTH_FAILED",
    "UNAVAILABLE_NO_BARS",
    "UNAVAILABLE_NOT_CONFIGURED",
    "UNAVAILABLE_NOT_SUBSCRIBED",
    "UNAVAILABLE_RATE_LIMITED",
    "UNAVAILABLE_TRANSPORT",
    "alpaca_capability",
    "fetch_bars",
    "parse_bar_time",
]
