# 資料新鮮度（Phase H1／H2）

本批（H1＝`fa/data/freshness.py`、H2＝`fa/data/refresh_coordinator.py`）只新增
**純函式／純邏輯**模組：不開資料庫、不讀寫檔案、不連網。把新鮮度接進 price／FX
pipeline（H3）與把刷新結果落庫（H4）是後續批次，不在本批範圍。

## 1. 為什麼不是一個 TTL

一個統一的 `ttl_seconds` 會同時錯在兩個方向：美股日線在週末永遠「過期」（其實今天
本來就不該有資料），而基金淨值在 T+1 早上就該被視為落後（其實 T+1 晚上才公告）。
所以新鮮度由四件事共同決定：

1. **市場日曆**：今天是不是交易日、上一個應有資料的交易日是哪天；
2. **交易所收盤時間**（含早收）換算成 UTC；
3. **provider 延遲**（`ProviderCapability.delay_minutes`）；
4. **政策**：grace 窗口、可容忍的落後交易日數、是否在落後時主動刷新、嚴格度。

## 2. 七個狀態（小寫是 API 值）

| API 值 | 文件用語 | 意義 | usable |
| --- | --- | --- | --- |
| `fresh` | FRESH | 已覆蓋「上一個應有資料的交易日」 | 是 |
| `delayed` | DELAYED | 超過預期時間，但仍在 grace 內 | 是 |
| `stale` | STALE | 超過 grace 且未覆蓋上一個應有資料的交易日 | 否 |
| `missing` | MISSING | 完全沒有資料 | 否 |
| `unavailable` | UNAVAILABLE | 有舊資料但 provider 不可用 | 否 |
| `blocked` | BLOCKED | 無法判斷（未知市場／日曆未驗證） | 否 |
| `not_expected` | NOT_EXPECTED | 市場休市，本來就不該有新資料 | 是 |

`FreshnessState` 是 `str` Enum，`to_dict()` 輸出小寫字串，與 JSON／SQLite 的值
一致；文件與 UI 可以用大寫，但**不得**把大寫寫回資料。

## 3. 預期可得時間（H-B：不含 grace）

`expected_available_at(market, trading_date, data_type)`：

```
expected = 交易日收盤（或早收時間）於交易所時區
           → 轉 UTC
           → + provider delay_minutes
```

實測參考值（`daily_price`、Yahoo 15 分鐘延遲）：

| 市場 | 交易日 | expected（UTC） |
| --- | --- | --- |
| US | 2026-11-25（正常收盤） | 21:15 |
| US | 2026-11-27（13:00 早收） | 18:15 |
| HK | 2026-11-25 | 08:15 |
| JP | 2026-11-25 | 06:45 |
| SIX | 2026-11-25 | 16:35 |

非交易日（週六、Thanksgiving）與未知市場回 `None`。grace **只**在 `assess`
形成 DELAYED 窗口，不會被加進 `expected_available_at`。

## 4. 判定順序（H-D）

`assess` 的順序是契約的一部分，先命中的先回傳：

1. `now` 不是 tz-aware → `ValueError`；未知 `data_type` → `ValueError`；
2. 未知市場 → `blocked` / `unknown-market:<MKT>`；
3. 日曆是 fallback → `blocked` / `calendar-unverified:<MKT>`（**不**降級成 stale）；
4. 市場當地「今天」不是交易日 → `not_expected` / `not_expected:no-session`；
5. 三個 latest 全 `None` → `missing` / `missing:no-data`（先於 provider 狀態）；
6. `provider_available is False` → `unavailable` / `provider-unavailable`；
7. 已覆蓋上一個應有資料的交易日 → `fresh` / `fresh:up-to-date`（staleness 0）；
8. `now <= expected + grace` → `delayed` / `delayed:within-grace`；
9. 其他 → `stale` / `stale:missed-update`，`staleness_trading_days` 由日曆
   `sessions_stale` 計算（只數嚴格在後的交易日）；**只有 `latest_fetched_at`、
   沒有市場時間戳**時無法判斷差幾個交易日，因此 `staleness_trading_days` 為
   `None`（`stale` 仍表示未覆蓋上一個應有資料的交易日，但不宣稱落後天數）。

## 5. 政策表（H-C：40 組一次寫滿）

`POLICIES` 是 `(data_type, market)` → `FreshnessPolicy` 的完整表：5 種
`data_type` × 8 個市場（US／HK／JP／LSE／SIX／XETRA／EPA／AMS），未知市場只由
`market="*"` 的 fallback 列承接（`policy_for` 會回 `market == "*"`）。

| data_type | 規則 | grace（分） | 最大落後交易日 | 落後刷新 |
| --- | --- | --- | --- | --- |
| `daily_price` | every_session | 90 | 1 | 是 |
| `fx_rate` | every_session | 15 | 1 | 是 |
| `official_nav` | next_trading_day | 240 | 3 | 是 |
| `holdings` | low_frequency | 1440 | 30 | 否 |
| `market_calendar` | event_driven | 1440 | 365 | 否 |

嚴格度：`official_nav`／`holdings` = strict，`daily_price`／`fx_rate` = normal，
`market_calendar` = lenient。政策版本 `POLICY_VERSION = "1.0"`，會寫進每一個
assessment 與 plan，讓報表能說明「這筆判定用哪一版政策」。

## 6. 刷新協調（H2）

`plan_refresh(needs, *, now, in_flight, max_per_cycle)`：

* 合併鍵是 `(data_type, market)`，一次 provider 呼叫處理多個資產；
* `asset_ids` 排序，`assessments` 同序，`reason_codes` 去重排序；
* `priority` 取合併群組的最小值（0 最高），items 依
  `(priority, data_type, market)` 排序；
* `fresh`／`not_expected`／`blocked` 直接 drop；`delayed`／`stale` 只有在政策
  `refresh_on_stale` 為真時才抓；`missing` **一定**抓；
* `in_flight` 的群組整組 drop；超過 `max_per_cycle` 的群組記 `budget`；
* `policy_version` 只有一個值時照寫，混合時寫 `"mixed"`。

`execute_refresh(plan, fetch, ...)`：

* 成功 → `ok`；`RefreshRateLimited` → `rate_limited` 且**不重試**；
* 其他例外重試到 `max_attempts`，退避 `(0.5, 1.0)` 秒；
* 逾時 → `timeout`；**每次 fetch 前後都用量測時鐘檢查**，所以「呼叫成功但
  超過 `timeout_seconds`」也回 `timeout`（`attempts` 保留實際次數）；
  `fetch` 的例外訊息記進 `error`；
* **評估結果原樣帶回**：刷新失敗不會讓資料看起來更可靠，也不會把 STALE 改寫成
  FRESH。

## 7. 與既有品質詞彙的關係

`freshness` 與 `fa/market/quotes.py` 的 quote `quality_status`
（`ok`／`stale`／`missing`／`delayed`…）是**兩套獨立詞彙**：前者描述「該不該刷新
資料」，後者描述「這筆報價的品質」。C3 檢查因此禁止 `freshness.py` 引用
`QUALITY_STATUSES` 或 `fa.market.quotes`；兩者若需要對照，應在呼叫端做映射。

## 8. 測試

| 檔案 | 覆蓋 |
| --- | --- |
| `tests/test_freshness.py` | 七狀態與 `is_usable`、40 組政策、policy 驗證、預期時間參考值（含早收／休市／未知市場）、DELAYED／STALE／MISSING／UNAVAILABLE／BLOCKED、`to_dict` 11 鍵、frozen、詞彙隔離 |
| `tests/test_refresh_coordinator.py` | 合併與排序、priority、三種 drop、`not-required`、missing 必抓、in-flight／budget、policy_version、成功不重寫 assessment、重試與退避、rate_limited 不重試、timeout、counts／序列化、純度掃描 |

## 9. H3：估算流程中的刷新（已實作）

H1／H2 只提供「判斷」與「執行」的零件，H3 把它們接進 `estimate_qdii_nav`。

### 9.1 六個 gate 動作

| 動作 | 觸發條件 | 會下載 |
| --- | --- | --- |
| `refresh` | `stale`／`missing`；或 `blocked` 且 reason 為 `calendar-unverified:` 且允許 fallback | 是 |
| `skip-fresh` | `fresh` | 否 |
| `skip-delayed` | `delayed`（仍在 grace 內） | 否 |
| `skip-not-expected` | `not_expected`（休市、未到公布窗口） | 否 |
| `skip-provider-unavailable` | `unavailable`（供應商自己說沒資料） | 否 |
| `skip-blocked` | 其他 `blocked`（如 `unknown-market:EBS`、拒絕 fallback） | 否 |

`decide()` 的順序是「狀態 → reason → fallback 政策」，`group()` 只收
`wants_refresh` 的觸發，鍵為 `(data_type, market, target_session)`，因此同一個
估值對同一個市場最多下載一次。

### 9.2 估值的五步流程

1. 讀取：`_market_data` 先用 `_db_prices` 讀 PIT 視圖；
2. 判斷：`assess()` + `expected_session_for()` + `decide()` 產生觸發；
3. 刷新：`market_refresh.refresh_market_data(triggers, ...)`，價格先於匯率；
4. 重讀：**只有**重新讀取的 PIT 視圖會被用來估值，供應商回傳值不直接使用；
5. 扣留：重讀後尾日仍未到 `target_session` 的持倉標成 `stale-refresh-failed`
   並自估值中移除。

### 9.3 逐持倉的可見性

`record["price_status"]` 每檔持倉一筆，四個鍵：

| 鍵 | 值 |
| --- | --- |
| `status` | `refreshed`／`fresh`／`delayed`／`not-expected`／`blocked`／`provider-unavailable`／`database`／`untimed`／`stale-refresh-failed` |
| `market` | 持倉市場 |
| `reason` | fresh 的 `reason_code`，或刷新失敗原因（`provider-error: …`、`tail-before-target-session` 等） |
| `source` | `refreshed`（重讀後可用）或 `database-stale`（被扣留） |

`record["refresh"]` 則記錄整次決策：`enabled`、`now`、`trigger_actions`、
`triggers`、`outcome`（downloads／attempted／refreshed／failed／groups）與
`fx`（needed／attempted／ok／error）。任何刷新失敗都**不會**新增 blocking 理由，
只會走 `provider-degraded` 既有詞彙（H-H）。

### 9.4 `refresh_data` 三態

* `None`（預設）：只有在「即時估值」時刷新（`as_of is None` 且給了 repository）；
* `True`：明確要求刷新（測試與手動修復用）；
* `False`：完全關閉，資料庫有什麼就用什麼（回測與重放必須維持此行為）。

關閉時不會產生任何網路請求、也不會新增 revision；既有測試與品質分級不變。

### 9.5 已知限制

* 刷新視窗只看最近 10 個日曆日（`REFRESH_LOOKBACK_DAYS`），更早的缺口仍由
  歷史回補流程處理；
* 沒有發布時間的舊資料（`untimed`）不會被刷新，也不會被當成新鮮；
* `EBS`（SIX 虛擬交易所）目前無市場日曆，`NOVN`／`ROP SW` 會得到
  `unknown-market:EBS → skip-blocked`，屬已知限制；
* 判斷依賴主機時鐘（`datetime.now`），把系統時間調到過去會讓「尚未到公布時間」
  的資料被視為新鮮；
* H3 只做「即時刷新的決策與扣留」，不負責補歷史缺口，也不改動 `price_pipeline`
  與 `fx_pipeline` 的內部決策。

## 9. 後續接入點（不在本批）

* **H3**：`price_pipeline`／`fx_pipeline` 在抓取前用 `assess` 決定是否要抓，並把
  `FreshnessAssessment` 附在結果上；`nav_estimator` 讀 freshness 決定是否降級
  quality。
* **H4**：把 `RefreshRun` 落庫（新表，需 schema 13），讓 GUI 能顯示「上次刷新
  何時、為什麼」。
