# G1 — 資料管理與覆蓋

本批（G1）把「資料夠不夠、缺在哪裡、怎麼補」變成可查、可計畫、可記錄的功能，
並保持回測引擎、`StrategySpec`、fingerprint 與 `run_id` 完全不變。

狀態：**implemented（2026-11-27）**，等待審查。G1-A13（production 補齊）需使用者另行同意。

---

## 1. 範圍

| 項目 | 內容 |
| --- | --- |
| 覆蓋清單 | 價格（per ticker/market/currency）、匯率（per currency）；必要時含基準指數 |
| 缺口偵測 | 開頭、結尾、中間缺漏、`available_at` 未標示、過期（stale）、重複列 |
| 增量更新 | `missing` / `incremental` / `backfill` 三種模式，只補缺口 |
| 更新紀錄 | Migration 008 的 `data_update_runs`，每次更新一列 |
| GUI | 「資料管理」視窗，四個唯讀頁籤：資料覆蓋、缺口、更新、更新紀錄 |
| 失敗分類 | `no_data` / `network` / `invalid` / `pit_not_visible` / `db_missing` / `unknown` |

不在本批：`fa/backtesting/**`、`StrategySpec`、引擎、指標、fingerprint、`run_id`、
Migration 001–007、新資料源、HTTP/重試邏輯、開啟視窗自動下載、刪除 73 筆 legacy 列、
QDII 歷史、walk-forward、新策略模型。

---

## 2. 原則

1. 覆蓋查詢唯讀：只開 `Repository` 讀取，不寫入、不建表。
2. 分母用各自的日曆：價格用該 market 的 `calendar_for(market)`；匯率用週一至週五
   （與 `previous_fx_session` 一致）；**不使用 union calendar**。
3. `rows` ≠ `pit_visible`：沒有 `available_at` 的列算「有下載」但不算 PIT 可見。
4. 更新只補缺口；不重抓已有資料，也不改動已有的 run。
5. 每次更新都寫一列紀錄；部分失敗**不得**回報成功。
6. GUI 不直接碰 `Repository`/`sqlite3`，所有查詢與寫入都經 application service。

---

## 3. 資料模型（`fa/data/coverage.py`，純函式）

```python
CoverageWindow(start, end, as_of)
RawSeries(key, market, currency, rows, pit_visible, unknown_rows, duplicate_rows, last_available_at)
CoverageRow(scope, key, market, currency, rows, first_date, last_date,
            expected_sessions, covered_sessions, coverage, pit_visible_rows,
            unknown_rows, last_available_at, status,
            missing_dates=(), duplicate_rows=0, stale_sessions=0)   # 三個追加欄位
GapRow(scope, key, kind, start, end, missing_sessions, sample_dates, severity, message)
CoverageReport(window, generated_at, price, fx, summary)
```

函式：`sessions_between(calendar, start, end)`（含頭尾）、`weekday_sessions(start, end)`、
`classify_status(coverage)`、`build_coverage_rows(...)`、`detect_gaps(rows, ...)`、
`issue_kind(reason)`。

狀態門檻：`coverage ≥ 0.95` → `good`；`≥ 0.80` → `warning`；`> 0` → `poor`；
`0` → `invalid`；沒有分母 → `missing`。

### 缺口種類

`no_rows`、`missing_start`、`missing_end`、`missing_sessions`、
`unknown_availability`、`stale`、`duplicate`。

嚴重度：`no_rows`/`missing_*`/`missing_sessions` 為 `error`；`stale`/`unknown_availability`
為 `warning`；`duplicate` 為 `info`。

---

## 4. 服務（`fa/application/data_management.py`）

```python
UpdateRequest(tickers, currencies, benchmarks, start, end, mode, dry_run=False)
UpdateSegment(scope, keys, start, end)
UpdatePlan(request, segments, skipped, messages, is_empty)
UpdateResult(plan, update_id, prices, fx, ok, inserted, updated, revisions,
             errors, messages, log_error)

coverage_report(*, repository_path, start=None, end=None, as_of=None, tickers=None, currencies=None)
detect_gaps(report, *, threshold=0.95)
plan_update(request, *, repository_path)
run_update(plan, *, repository_path, price_updater=update_prices, fx_updater=update_fx, now=None)
list_update_runs(*, repository_path, limit=50)
```

`repository_path` 必須明確指定；空白或 `None` 直接 `ValueError`，**不得**落回
production DB。更新失敗（任何 `skipped` 或例外）→ `ok=False` 且 `errors` 記錄原因；
紀錄寫入失敗只回報 `log_error`，不回滾已下載的資料。

### 更新模式

| 模式 | 行為 |
| --- | --- |
| `missing` | 補首日之前、末日之後與中間缺口 |
| `incremental` | 只抓 `last_date + 1 … end` |
| `backfill` | 只抓指定視窗內缺少的日期 |

空計畫 → `資料已完整，無需更新`。

---

## 5. Migration 008（schema 8，append-only）

```sql
CREATE TABLE IF NOT EXISTS data_update_runs (
    update_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
    requested_at TEXT NOT NULL, finished_at TEXT,
    tickers_json TEXT NOT NULL DEFAULT '[]',
    currencies_json TEXT NOT NULL DEFAULT '[]',
    benchmarks_json TEXT NOT NULL DEFAULT '[]',
    window_start TEXT, window_end TEXT,
    inserted INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    revisions INTEGER NOT NULL DEFAULT 0,
    skipped_json TEXT NOT NULL DEFAULT '{}',
    errors_json TEXT NOT NULL DEFAULT '[]',
    messages_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_data_update_runs_requested
    ON data_update_runs (requested_at DESC);
```

Repository 追加：`save_data_update_run(record)`、`list_data_update_runs(limit=50)`、
`count_data_update_runs()`，以及唯讀的 `coverage_price_rows()` / `coverage_fx_rows()`
供 coverage service 使用（皆為新增方法，不動既有查詢）。

---

## 6. GUI（`fa/gui/data_management_window.py`）

- 入口：主視窗「報告與歷史」頁籤的「開啟資料管理視窗」。
- 四個頁籤：資料覆蓋、缺口、更新、更新紀錄。
- 覆蓋與缺口查詢走背景 worker；預覽只呼叫 `plan_update`（唯讀）。
- 「執行更新」需先確認；確認文字明示會寫入目前指定的資料庫。
- 進度訊息：準備 → 下載價格 → 下載匯率 → 寫入紀錄。
- 關閉視窗最多等 2 秒（`WorkerBridge.close`）。
- 視窗只 import `fa.application.data_management`，不 import `Repository`/`sqlite3`。

---

## 7. 與規格的差異（誠實記錄）

1. **純函式測試檔名**：規格寫 `tests/test_data_coverage.py`，但該檔名已屬於
   執行前覆蓋檢查（F4/修改 2）。G1 的純函式測試放在 `tests/test_coverage.py`，
   服務測試在 `tests/test_data_management.py`。
2. **`CoverageRow` 追加三個欄位**（`missing_dates`、`duplicate_rows`、`stale_sessions`）：
   讓 `detect_gaps` 不必第二次查資料庫；所有欄位都有預設值，規格介面不變。
3. **Repository 追加兩個唯讀查詢**（`coverage_price_rows`、`coverage_fx_rows`）：
   避免把 SQL 寫進 application 層；不動任何既有方法。
4. **FX 分母 766 vs 驗收條件的 735**：§5.2 規定匯率分母是週一至週五，因此 A04 以
   766 個週間日結案；735 是**美國交易日**口徑的說明數字。若要改成美股日曆，需先改規格與
   `fx_pipeline.previous_fx_session` 的語意。
5. **唯讀連線**：`coverage_report` 與 `plan_update` 以 `mode=ro` URI 開啟資料庫，
   不執行 migration、不寫 WAL；只有 `run_update` 會開可寫連線。
6. **基準代碼正規化**：`plan_update` 會把 `NDX`／`^NDX` 正規化為 `.NDX`，`run_update`
   的紀錄寫入正規化後的 `benchmarks_json`。
   如需改成美股日曆，必須先改規格，不能只改程式。

---

## 8. 測試

| 檔案 | 數量 | 內容 |
| --- | --- | --- |
| `tests/test_coverage.py` | 17 | 日曆分母、狀態門檻、缺口種類、視窗驗證 |
| `tests/test_data_management.py` | 24 | 覆蓋報告、缺口、三種模式、紀錄、部分失敗、dry run |
| `tests/test_migration_008.py` | 11 | 7→8、欄位、索引、idempotent、rollback、記錄讀寫 |
| `tests/test_gui_data_management.py` | 13 | 四頁籤、無自動下載、確認後才寫、失敗訊息、關閉上限 |
| migration 004–007 | 51 | `max(registered) == 8` 與各自版本範圍 |

驗收 G1-A01…A12 對照見 `docs/development/g_evidence/G1_data_management.md`。
