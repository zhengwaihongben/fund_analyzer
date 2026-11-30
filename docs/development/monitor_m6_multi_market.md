# Monitor-M6：多市場擴展（P2／P3）實作說明

本文件對應建議書 §18 的 `Monitor-M6：多市場擴展（P2／P3）`（原文
`qdii_data_quality_and_extended_hours_monitor_upgrade.md:1441-1450`）與
§11／§12.3／§12.4／§13.3／§14.4／§19 的細部要求。M6 不是把美股時間表換一個
時區，而是每個市場各自定義交易日曆、時區、session、provider 支援能力與 FX 對齊。

## 1. 市場 profile（`fa/market/profiles.py`）

| 市場 | 交易所時區 | 交易時段（當地時間） | 幣別 | 狀態 | 依據 |
|---|---|---|---|---|---|
| US | America/New_York | 09:30–16:00（早收 13:00） | USD | live | M1 既有行為，1:1 保留 |
| HK | Asia/Hong_Kong | 09:30–12:00、13:00–16:00 | HKD | live | HKEX 午休為兩個 window |
| JP | Asia/Tokyo | 09:00–11:30、12:30–15:30 | JPY | preview | TSE 2024-11 起 15:30 收盤；provider 未宣告 JP |
| LSE | Europe/London | 08:00–16:30 | GBP | blocked | 無經核實的英國假期表 |
| SIX | Europe/Zurich | 09:00–17:20 | CHF | blocked | 無經核實的瑞士假期表 |
| XETRA | Europe/Berlin | 09:00–17:30 | EUR | blocked | 無經核實的德國假期表 |
| EPA | Europe/Paris | 09:00–17:30 | EUR | blocked | 無經核實的法國假期表 |
| AMS | Europe/Amsterdam | 09:00–17:30 | EUR | blocked | 無經核實的荷蘭假期表 |

`status` 的語意是硬約束：

* `live`：日曆已核實，且 provider 至少宣告日線能力；
* `preview`：日曆已核實，但 provider 沒宣告此市場，只能顯示「未支援」，不得當成即時；
* `blocked`：沒有核實日曆，session 一律回 `UNKNOWN`，不得假裝開市或收市。

## 2. Session 解析（`fa/market/multi_market.py`）

`resolve_market_session(instant, market)` 只使用交易所 wall clock；美股直接 delegate
給 M1 的 `resolve_session`，所以早收、假日、`SessionState` 七態完全凍結不變。其他
市場：

* 午休是獨立 phase `LUNCH_BREAK`（`session_state` 映射為 `CLOSED`），不是把
  09:30–16:00 當成一個連續 session；
* 未核實日曆的市場回 `UNKNOWN`、`calendar_verified=False`；
* `windows_utc` 提供當天所有交易 window 的 UTC 邊界；
* 同一 UTC 瞬間不論用哪個時區表達，解析結果相同（機器時區不參與）。

## 3. 報價新鮮度與參考價（§12.3／§12.4）

* `MARKET_FRESHNESS_THRESHOLDS`：美股維持 M1 的 120 秒；HK／JP 因 provider 宣告
  15 分鐘延遲，regular session 為 960 秒；不會拿美股 120 秒去判港股。
* `classify_quote_for_market` 是唯一入口，`missing`／`invalid`／`last_known` 語意
  沿用 M1。
* `reference_price_for`：盤前／盤中／午休用前一個交易日收盤；早收／盤後用當日收盤；
  收市／假日用最後一個完整收盤並標 `is_last_known=True`；日曆未核實回 `None`
  （不捏造收盤價）。

## 4. Provider 能力（§13.3）

`fa/data/providers.py::market_support` 只回報「provider 宣告了什麼」，`usable` 另外
要求日曆已核實。目前 yahoo：價格市場 `US/HK/SW/LSE`，盤中只有 `US` 且支援 extended
hours。因此港股盤中在 M6 是 `provider-unsupported:intraday:HK`，不是拿舊價假裝即時。

## 5. FX 對齊（§14.4）

每個市場用自己的最近一次正式收盤作為 FX 參考時間
（`market_reference_instant`），monitor payload 新增
`fx_reference_by_market` 與 `fx_reference_skew_seconds`；相差 ≥6 小時會加警告，
避免把不同市場的報價說成同一瞬間。

## 6. Monitor payload 與 GUI 顯示

`build_market_monitor` 新增：

* `markets`：每個市場的 `session_state`／`phase`／`exchange_timezone`／
  `session_date`／`calendar_verified`／`quote_count`／`quote_time_range`／
  `stale_count`／`missing_count`／`provider_support`／`intraday_support`／
  `reference_date`；
* 每列 `market_session_phase`、`market_timezone`、`market_session_date`、
  `market_calendar_verified`、`quote_session`（該市場自己的 session state）、
  `fx_reference_time`；
* `snapshot.market_time_ranges`：各市場自己的報價時間範圍；
* 移除舊的 `cross-market-timing` 訊息，改成 `市場時段（market-session）` 訊息，
  並列出未核實日曆／preview 市場。

GUI holdings 表沿用 M4 的 Market／Session／報價時間／年齡／狀態欄位；M6 只保證
每一列填的是該市場的 session 與時間，不新增欄位。詳細 pane 顯示 `markets` 的
資料時間範圍。

## 7. §19 鐵律

盤前／盤後價只進入 monitor 的 `post_price` 與即時比較，永不寫入
`official_nav`／`market_prices` 的正式收盤價；正式淨值仍用 valuation date 與市場
收盤慣例。M6 沒有修改任何寫入正式庫的路徑。

## 8. 已知限制

* 港股／日本盤中：provider 未宣告，僅日線收盤，bucket 為 missing 並帶原因；
* 日本 `.T` ticker 尚未在 `ticker_mapping` 映射（M6 不擴大 mapping 範圍）；
* 歐洲市場沒有核實假期表，一律 `blocked`／`UNKNOWN`；
* 假日表只到 2026 年，超出年份由 `CalendarCoverage` 標記未支援。

## 9. 測試

```
python -m unittest tests.test_multi_market
python -m unittest tests.test_market_session tests.test_market_quotes tests.test_market_monitor
```
