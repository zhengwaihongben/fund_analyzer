# Monitor-M2：行情資料層（provider registry／ticker mapping／intraday repository／health）

- 日期：2026-11-30
- 範圍：進度建議書 §18（行 1372–1387）；前置修正 M2-01（MONM1-F3）與 M2-02（MONM1-F4）
- 不在本批：M3（FX 與持倉貢獻）、M4（GUI 重整）、多市場盤前盤後、bid/ask、新第三方依賴

## 1. Provider capability registry（M2-03）

`fa/data/providers.py` 的 `ProviderCapability` 除原有布林能力外，新增：

| 欄位 | 意義 | yahoo price | yahoo fx | yahoo intraday |
| --- | --- | --- | --- | --- |
| `session_states` | 支援的 session 值 | ∅ | ∅ | PRE_MARKET / REGULAR_SESSION / EARLY_CLOSE / POST_MARKET |
| `min_interval` | 最小時間粒度 | `1d` | `1d` | `1m` |
| `history_days` | 可回溯天數 | 3650 | 3650 | 5 |
| `has_timestamp` | 是否帶交易所時間戳 | True | True | True |
| `has_bid_ask` | 是否提供買賣價 | False | False | False |
| `rate_limit_per_minute` | 宣告的呼叫上限 | 60 | 60 | 60 |

`capabilities(provider, kind)` 回宣告或 `None`；`require_capability` 找不到時拋
`UnsupportedProvider`（訊息列出可用 provider）；`providers_for(kind, market=…)` 依市場過濾；
`source_priority` 目前只有 yahoo，但回序列以便未來加第二家（裁決 D-B 精神）。

## 2. Ticker mapping（M2-05）

`fa/data/ticker_mapping.py` 只做字串決策、不連網。解析順序：

1. `qdii_market.SYMBOL_OVERRIDES` → `source="override"`
2. `fa.utils.tickers.to_yf_ticker`（港股四位補零 `.HK`、美股 `.`→`-`）→ `source="legacy"`
3. 代碼本身已帶交易所後綴（`.HK` / `.SW` / `.L`）且 provider 有宣告該市場 → `source="suffix"`
4. 其餘 `mapped=False`：A 股等 → `reason="unsupported-market"`，其他 → `"no-provider-mapping"`

`resolve_tickers` 保留輸入順序與未映射項。Monitor 把未映射代碼放進
`payload["mapping"]["unmapped"]` 並從覆蓋計算剔除，GUI 詳情列同時顯示
「未映射代碼」與「未覆盖权重」（裁決 M2-D：不得靜默掉權重）。

## 3. Extended-hours provider interface（M2-04）

`fa/data/intraday_provider.py`：

- `IntradayRequest(tickers, session_state, as_of, period="5d")`
- `IntradayFetch(provider, bars, ok, unavailable, unavailable_reason, error, fetched_at, attempts, error_kind)`
- `IntradayProvider` Protocol：`name`、`capability`、`supports_session`、`fetch`
- `YahooIntradayProvider`：轉呼叫 `extended_hours_provider.fetch_intraday_bars`

`unavailable` 語義（不支援時**不發網路請求**）：

| 情境 | ok | unavailable | unavailable_reason | attempts |
| --- | --- | --- | --- | --- |
| provider 不支援該 session | False | True | `session-not-supported:<state>` | 0 |
| ticker 清單為空 | False | True | `no-tickers` | 0 |
| 被 rate limit 擋下 | False | True | `rate-limited` | 0 |
| 暫時性失敗且重試耗盡 | False | False | — | max_attempts |
| 成功 | True | False | — | 實際次數 |

## 4. Retry 與 rate limit（M2-07）

- `RetryPolicy(max_attempts=3, backoff_seconds=(0.5, 1.0))`；只重試暫時性失敗（網路、空回應、
  5xx 類），參數／解析錯誤與 `ValueError` 不重試；總等待 ≤ 1.5 秒；重試耗盡時
  `error_kind="retry-exhausted"`，不靜默。
- `RateLimiter(rate_per_minute, *, clock)`：60 秒滑動視窗、時鐘可注入，測試不 sleep。
- 被限流是 `unavailable` + `unavailable_reason="rate-limited"`，**不得**偽裝成沒有資料或
  `last_known`（裁決 M2-C）。

## 5. Intraday repository（M2-06／M2-09）

獨立 sqlite：`data/cache/intraday_quotes.db`（`database_path()`，可由參數覆寫），
`PRAGMA user_version = 1`，表 `intraday_quotes`（主鍵 `ticker, provider, quote_type,
market_timestamp`）。`data/cache/` 在 `.gitignore`。

- `save_quotes(path, quotes, fetched_at=…)` → `SaveResult(inserted, updated, skipped)`；
  同一 bar 重存 `inserted=0`（冪等）。
- `load_quotes(path, session_date=…, tickers=…)` → `MarketQuote` 序列。
- 快取損毀（非法 sqlite／user_version 不符）→ 重建並記 warning，不讓盤後視窗崩掉
  （裁決 M2-A）。
- 這個檔不是研究資料庫 schema 的一部分：`SCHEMA_VERSION` 不變、不進 migration、
  `upgrade_database.py` 不碰它。

**與日線分離的證明**：`fa/data/intraday_repository.py` 原始碼不含 `market_prices`、
`price_pipeline`、`fa.data.market`；`tests/test_intraday_repository.py`
`test_saving_intraday_quotes_does_not_touch_market_prices` 在 `%TEMP%` 建庫、寫 1 筆日線、
再存 3 筆 intraday，斷言 `market_prices` 逐列不變。

## 6. Monitor 改走資料層（M2-08）

`fa/analysis/market_monitor.py` 不再 import `fetch_intraday_bars` 或 `to_yf_ticker`：

- ticker 由 `resolve_tickers` 決策，payload 增 `mapping`（`mapped`／`unmapped`／`fallbacks`）；
- 報價由 `get_intraday_provider().fetch(IntradayRequest(...))` 取得；`provider` 段增
  `unavailable`、`unavailable_reason`、`attempts`、`capability`（`min_interval`、
  `rate_limit_per_minute`、`session_states`、`history_days`、`delay_minutes`）；
- 納指期貨（`NQ=F`，僅參考、不計入淨值）改走
  `extended_hours_provider.fetch_daily_close_history(("NQ=F",))` 的兩日收盤比率，
  不再讀 DataFrame 的 `Close` 欄位（裁決 M2-F）。此條與「改用 fetch_daily_closes」
  的原文有實作衝突：單一 close 無法算兩日比率，故以同一日線來源的 history 版本落地，
  回傳鍵語義不變。
- legacy 鍵 `estimate_return`／`covered_weighted_return`／`coverage_ratio`／`holdings`
  語義完全不變（裁決 M2-E）。

> **M3 更新（分母已改）**：上表 legacy 鍵的**鍵名**仍然保留，但 `coverage_ratio`
> 的**分母在 Monitor-M3 改成基金總權重**（即 1.0），不再用已揭露的前十大權重；
> 舊的「已揭露口徑覆蓋率」改名為 `coverage_of_known`（= `covered_weight /
> disclosed_weight`），`total_weight` 仍是已揭露權重之和，另新增
> `disclosed_weight`／`undisclosed_weight`。詳見
> [monitor_m3_fx_contribution.md](monitor_m3_fx_contribution.md)。

## 7. Provider health（M2-10）

`fa/data/provider_health.py` 接受 `intraday`：capability 來自 registry；證據只認
`data_update_runs.kind`，主庫沒有盤中報價（§6）故 `stored_last_date=None` → `unknown`，
不得回 `ok`。CLI：`python scripts/provider_health.py --kind intraday --database …`，
缺庫 exit 3。

## 8. GUI（M2-01）

`fa/gui/post_market.py` 詳情列只保留一項「已覆盖部分对净值贡献」，同列另顯示
「未覆盖权重: xx.x%（未估算）」與未映射代碼；不再印第二個同值貢獻百分比。

## 9. 測試與驗收

- 新測試：`test_extended_hours_provider.py`、`test_intraday_provider.py`、
  `test_ticker_mapping.py`、`test_intraday_repository.py`、`test_provider_retry.py`；
  擴充：`test_provider_registry.py`、`test_market_monitor.py`、`test_gui_post_market_m1.py`。
- 一鍵：`specs/mon_m2_check.ps1` 28/28 PASS、尾行 `M2: ALL CHECKS PASSED`。
- 正式庫不得寫入：驗收腳本結尾比對 SHA-256，仍為 `C5F4CB9B…19E22`（schema 11）。
