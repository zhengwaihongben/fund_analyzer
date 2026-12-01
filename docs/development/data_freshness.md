# 資料新鮮度（Phase H1–H5，已實作）

本文件記錄「新鮮度」從判斷到落庫的完整實作：H1＝`fa/data/freshness.py`（純判定）、
H2＝`fa/data/refresh_coordinator.py`（純協調）、H3＝`fa/data/refresh_gate.py` 與
`fa/data/market_refresh.py`（接進 `estimate_qdii_nav`）、H4＝`fa/data/refresh_store.py`
（schema 13 的持久化）、H5＝provider 契約與 fallback 鏈（以 §11 為準）。

**正式庫仍是 schema 12**：schema 13 的 migration 與程式已交付，但升級正式庫是獨立
批次（備份 → 預演 → 還原），不隨程式上線；本文件的執行範例都在 `%TEMP%` 複本上跑。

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

### 9.6 群組層 `reason` 取主因

一組刷新可能多檔失敗且原因各異。`market_refresh._skip_reason()` 取的是**主因**，
不是字母序第一個：`SKIP_REASON_PRIORITY` 由重到輕排列
`provider-error`、`provider-contract`、`database-error`、`invalid-series`、
`market-mismatch`、`currency-mismatch`、`stale-session`、`no-usable-bars`、
`no-bars`、`base-currency`、`unsupported-currency`；同級（或都不在表上）才依
代碼與原文排序。代碼定義為 `reason` 第一個冒號前的部分（例如
`provider-error: no network` 的代碼是 `provider-error`），未知代碼排在已知之後。

## 10. H4：refresh store（schema 13，已實作）

H4 把「這次刷新做了什麼、為什麼做、失敗在哪裡」寫進資料庫。**正式庫仍是 schema
12**：本批只交付程式與 migration，升級正式庫是另一個批次（備份 → 預演 → 還原），
不隨程式上線。

### 10.1 三張表（migration 013）

| 表 | 一列代表什麼 | 主鍵 |
|----|--------------|------|
| `refresh_items` | 一次刷新中、某一檔資產的結果（狀態、嘗試次數、前後 revision） | `(update_id, seq)` |
| `provider_health` | 每個 provider × kind 的最新健康狀態 | `(provider, kind)` |
| `freshness_policy_versions` | 政策快照（內容雜湊＋完整 JSON），可回答「當時用哪版政策」 | `(policy_id, version, market)` |

刷新表頭沿用既有的 `data_update_runs`（`kind = 'refresh'`），只補兩個 nullable
欄位 `trigger_source`／`policy_version`；`refresh_items.update_id` 是它的外鍵
（`ON DELETE CASCADE`）。既有價格批次因此完全不受影響。

### 10.2 append-only 與 purge

`refresh_items` 只能新增：`refresh_store.ensure_append_only_triggers()` 會安裝
`trg_refresh_items_no_update`／`trg_refresh_items_no_delete`，任何 UPDATE／DELETE
都會被 SQLite 以 `refresh_items is append-only` 拒絕。trigger **不放在
migration SQL 裡**，因為 runner 以 `;` 切語句會切壞 `BEGIN … END`。

唯一例外是 `purge_refresh_history(conn, now=…, retention_days=180)`：它先移除
兩個 trigger、只刪 `kind = 'refresh'` 且 `requested_at` 早於保留期的表頭與其
items（價格批次不動），再重建 trigger，全程在同一個交易裡。刪除以
`PURGE_BATCH_SIZE = 500` 列為一批（先 items、後表頭），避免一次無界 `DELETE`
長時間持有寫鎖；批次數只影響語句數，不改變交易邊界。

`ensure_append_only_triggers()` 以 `executescript` 安裝 trigger，而
`executescript` 會先提交呼叫端**尚未提交**的交易——呼叫端若自己在批次寫入，
必須先 `commit()` 再呼叫，或接受這個語義（`tests/test_refresh_store.py::PurgeBatchingTests`
有測試釘住）。

**與 spec 的差異（H4-10）**：實作依 spec §3 的函式簽名，沒有
`schema_version < 13` 的相容旗標；`specs/DATA_FRESHNESS_h4_schema_spec.md` H4-10
提到的旗標描述從缺，實際行為以本文件與程式為準。

### 10.3 API（`fa/data/refresh_store.py`）

* `record_refresh_run(conn, fund_code=…, trigger_source=…, policy_version=…,
  requested_at=…, status=…, requested_count=…)` → `update_id`
* `record_refresh_items(conn, run_id=…, items=[…])` → 寫入列數（`seq` 自動接續）
* `upsert_provider_health(conn, provider=…, kind=…, health_state=…,
  consecutive_failures=…, last_success_at=…, last_failure_at=…,
  last_error_code=…, last_error=…)`
* `record_policy_version(conn, policy_id=…, version=…, data_type=…, market=…,
  configuration=…)` → `content_hash`（同一份 JSON 重放不會產生新列）
* `load_refresh_history(conn, limit=…)` → 新到舊的 `RefreshRunRecord`（舊庫沒有
  這三張表時回空 tuple，不拋）
* `purge_refresh_history(conn, now=…, retention_days=180)` → 刪除列數

store 只做「寫入與查詢」，不碰行情表、不建立 `Repository`、不決定要不要刷新；
決策仍由 `refresh_gate` 與 `refresh_coordinator` 負責。

### 10.4 與前面章節的關係

* H3 的 `record["refresh"]` 是「這次估算的記憶體證據」；H4 是它的持久化形狀，
  兩者欄位語義一致（`trigger_source` 對應觸發來源、`items` 對應逐筆結果）。
* 失敗原因字串沿用既有詞彙（`provider-error:`、`provider-unavailable`、
  `not_expected:no-session` 等），不新增 blocking code（H-H）。
* `policy_version` 指向 `freshness_policy_versions.version`，用來回答「這筆判定
  是用哪一版政策算的」。

### 10.5 測試

`tests/test_migration_013.py`（migration 形狀、舊庫升級保留資料、冪等）與
`tests/test_refresh_store.py`（append-only、upsert、政策雜湊、歷史查詢、purge、
舊庫相容）皆為純 unittest，全部在 `%TEMP%` 的複本上跑，開發過程不開啟正式庫。

## 11. H5：provider 契約、fallback 鏈與刷新摘要（已實作）

H1–H4 讓「要不要刷新」與「刷新結果要存哪裡」變成可證明的東西，但資料從哪裡來
仍然只有一條隱含的路徑：`price_pipeline`/`fx_pipeline` 內部直接呼叫 Yahoo。
H5 把「來源」變成可替換的契約，並在失敗時明確說失敗，而不是回一筆空資料。

### 11.1 契約（`fa/data/provider_protocol.py`）

* `ProviderSpec` 描述來源**能做什麼**：`price_basis`（`close`／
  `adjusted_close`／`close+adj_close`／`rate`）、`currency`、`timezone`、
  `adjustment`、`trading_calendar`、`precision`、`field_semantics`。
* `ProviderExpectation` 描述呼叫端**需要什麼**；空欄位是 wildcard。
  `check_compatibility()` 在呼叫前比對兩者，違反項依 `VIOLATION_CODES` 順序回報
  （`kind-mismatch`、`price-basis-mismatch`、`currency-mismatch`、
  `timezone-mismatch`、`adjustment-mismatch`、`trading-calendar-mismatch`、
  `precision-insufficient`、`field-semantics-mismatch`）。
* `ProviderResponse` 是唯一的回傳形狀；`validate_response()` 在收到資料後檢查
  狀態、`market_timestamp`／`available_at`、價格有效性、頻率、basis，最後才判斷
  是否落後目標交易日（`stale-session`）。
* 兩個函式都是純函式：不寫資料庫、不建連線，因此 chain 的行為可以用假的
  provider 完整測試。

### 11.2 fallback 鏈（`fa/data/provider_chain.py`）

`ProviderChain` 依序嘗試 provider，只有**失敗**才換下一家：

| 情況 | 結果 |
| --- | --- |
| 第一個相容且回應可用 | `ok`，`fallback_used=False` |
| 不相容（規格不符） | `rejected`，**不呼叫**（不會浪費一次下載） |
| 例外／回應不合法 | `failed`，記 `code` 後換下一家 |
| 第二家以後成功 | `fallback-ok`，`fallback_reason = fallback:A->B` |
| 只有第一家可用且失敗 | `failed`／`rejected`，reasons 含 `no-fallback` |
| 全部失敗 | reasons 含 `all-failed` |

`stale` 是特例：資料可用但落後，**不觸發 fallback**（H5-E2）——換一家不會讓
昨天的收盤變成今天的。

### 11.3 投影回既有 pipeline

`as_price_provider()`／`as_fx_provider()` 把鏈接回
`price_pipeline.update_prices`／`fx_pipeline.update_fx` 的 provider 參數：

* 價格：若回應仍帶著 legacy `PriceFetch`（`raw["legacy_fetch"]`），直接沿用其
  bars，只覆寫 `provider`／`fallback_used`／`fallback_reason`；否則由 canonical
  bars 重建。
* 匯率：fallback 成功的 FX 一律拒絕（`fallback-not-persistable:<provider>`）。
  現行寫入端會用 primary provider 的名字標記 bars，換家會讓資料說謊（H5-D2）。
* 失敗鏈投影成 `PriceFetch(error=...)`／`FxFetch(error=...)`，pipeline 因而把
  該標的放進 `skipped`，不會寫入空資料。

### 11.4 健康狀態與刷新摘要

* `ProviderChain.record_health(conn)` 把上一次呼叫的每個嘗試寫進
  `provider_health`（schema 13，`(provider, kind)` 為主鍵）：成功 → `ok`／
  `consecutive_failures=0`；失敗 → `degraded` 且累計次數；`rejected` 不寫。
* `provider_health.persisted_health()` 是唯讀窺視：schema 12 的資料庫、缺表或
  缺列都回 `None`，不拋例外。
* `refresh_summary.build_summary()` 把 `FetchOutcome` 轉成
  `refresh_items` 的列（`ok`／`fallback-ok` → `ok`、`stale`／`rejected` →
  `skipped`、`failed` → `failed`），並算出 run 狀態：
  有成功也有失敗 → `partial`；只有失敗 → `failed`；否則 `completed`。
  `persist_summary()` 寫入 run 與 items 後回傳**資料庫實際的** `update_id`，
  `load_summary()` 可再讀回來。
* `build_summary()` 與 `load_summary()` 兩條路徑的 `errors` 都是 `list[str]`
  （保序去重），型別有回歸測試釘住（H7-F1）。

### 11.5 已知限制

* **預設鏈長度是 1**（H5-A2）：`default_price_chain()`／`default_fx_chain()`
  仍只有 Yahoo。fallback 機制已完成並有測試，但生產環境沒有第二個真實來源，
  所以真實的 `fallback-ok` 目前不可達。
* **FX 換家不可持久化**（H5-D2）：即使鏈成功換到第二家，投影層也會拒絕，
  寧可跳過這一輪匯率。
* **舊 `provider_health()` 的 FX `last_error` 缺陷**維持原狀（本批不修），
  新程式請改用 `persisted_health()` 或 `ProviderChain.load_health()`。
* **GUI 尚未揭露**：`provider_health`／refresh 歷史都還沒有畫面（留給 H6）。
* **schema 12 期間** `persisted_health()` 一律 `None`；正式庫仍是 12，升級是
  獨立批次。

### 11.6 測試

`tests/test_provider_protocol.py`（19）、`tests/test_provider_adapters.py`（9）、
`tests/test_provider_chain.py`（17）、`tests/test_refresh_summary.py`（10）、
`tests/test_provider_fallback_integration.py`（6）共 61 個 unittest；全部使用
假 provider 或 `%TEMP%` 複本，不連網、不碰正式庫。

## 12. H6：唯讀新鮮度報告與 GUI 第五頁（已實作）

### 12.1 入口

* CLI：`python fund_analyzer.py 017436 --freshness-report`
  （`--freshness-output DIR` 另寫 `freshness_report.md`／`freshness_report.json`）。
* GUI：資料管理視窗第五頁「新鮮度」（`TAB_TITLES`），第一次切到該頁時載入，
  另有「重新整理新鮮度」與「刷新資料」兩個按鈕。
* 程式入口：`fa.application.freshness_report`（`build_freshness_report`、
  `render_freshness_report`、`export_freshness_report`）；`fa.application.reporting`
  另有兩個薄封裝。

### 12.2 唯讀保證

`open_read_only()` 以 `file:…?mode=ro` 開啟並設 `PRAGMA query_only=1`，開檔後先
`SELECT 1 FROM sqlite_master` 讓壞檔立刻失敗；任何寫入嘗試會拋
`sqlite3.OperationalError`。read model 只做 SELECT，不 import Repository，也不
碰 `refresh_store` 的寫入函式（讀歷史時只呼叫 `load_refresh_history`）。

### 12.3 七個狀態的中文標籤

| API 值 | 中文 |
| --- | --- |
| `fresh` | 新鮮 |
| `delayed` | 延遲 |
| `stale` | 過期 |
| `missing` | 缺資料 |
| `unavailable` | 不可用 |
| `blocked` | 受阻 |
| `not_expected` | 非預期（今日無此資料） |

`fresh` 列的 `reason_code` 顯示為空字串；其餘列沿用 `freshness.assess()` 的
reason code（例如 `stale:missed-update`、`calendar-unverified:SIX`）。

### 12.4 15 個驗收場景（S1–S15）

| 編號 | 場景 | 期望 |
| --- | --- | --- |
| S1 | 沒有價格列 | `missing`／`missing:no-data` |
| S2 | 最新 bar 已覆蓋預期交易日 | `fresh`，reason 空 |
| S3 | 落後 3 個交易日 | `stale`，`staleness_trading_days >= 2` |
| S4 | provider 回空資料 | `no-bars`，不寫 revision |
| S5 | provider 只回舊 bar | `stale-session`，不寫入 |
| S6 | 主 provider 例外 | 鏈 `failed`，該檔扣留不估值 |
| S7 | 第二家成功 | `fallback-ok`，摘要記 `fallback:A->B` |
| S8 | 全部失敗 | `failed`，錯誤保留 `all-failed` |
| S9 | 匯率過期 | `stale`（FX 錨點 US） |
| S10 | 美股假日 | `not_expected` |
| S11 | 夏令時間切換 | 3/6 為 21:15Z、3/9 為 20:15Z |
| S12 | 同一輪第二次刷新 | in-flight guard 擋下，只剩一筆 run |
| S13 | 多執行緒同時讀 | 各連線結果逐位元相同 |
| S14 | 資料庫損毀／不存在 | CLI 回 exit 2（不拋 traceback） |
| S15 | 歷史重放 | 0 次下載、read model 與重放前完全相同 |

對應測試：`tests/test_freshness_report.py`（17 個 method）與
`tests/test_freshness_scenarios.py`（恰 15 個 method，時鐘由測試注入，零網路、
零 `sleep`、零 skip）。

### 12.5 已知限制

* `schema 12` 的正式庫沒有 `refresh_items`／`provider_health` 資料表，報告只會
  顯示價格與匯率的新鮮度，並在「備註」標明 `schema 12`。
* 市場彙總列以各市場最新一筆 `market_prices` 判斷，非逐檔統計。
* 真正的 fallback 仍受 H5-A2 限制（預設鏈長 1）；GUI 只顯示已落地的
  `failure_reason`。

## 13. 後續接入點（不在本批）

* **正式庫升級**：schema 13 的 migration 已交付，但正式庫仍是 12；升級要走
  「備份 → 預演 → 還原」的獨立批次，不隨程式上線。
* **GUI**：refresh 歷史已可從 `load_refresh_history()` 讀出，尚未接到介面。
* **排程刷新**：目前只有 `estimate_qdii_nav(refresh_data=…)` 這個同步入口，
  沒有常駐排程；`provider_health` 也還沒回饋到品質層。
* **已知缺口**：`EBS` 等未宣告市場（`unknown-market:`）、fallback 日曆市場
  （H-J 一次性刷新）、以及主機時鐘依賴（H-P）都維持現狀。
