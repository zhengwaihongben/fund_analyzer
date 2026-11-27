# G2 證據：策略版本與執行環境快照

## 1. 環境

- Python 3.10.9 / SQLite 3.39.4；`python -m unittest discover -s tests -t .`。
- 生產資料庫 `data/database/fund_analyzer.db` 本批未由測試寫入；哈希見 §6。

## 2. Migration 009 前後

- `SCHEMA_VERSION = 9`；`MIGRATIONS` 追加 `(9, MIGRATION_009)`；001–008 未動。
- 新增：`strategy_versions` 表（`version_id` PK、`strategy_id` FK→`strategy_definitions` ON DELETE CASCADE、`version_no` CHECK ≥1、`spec_json`、`note DEFAULT ''`、`created_at`、`UNIQUE(strategy_id, version_no)`）、`idx_strategy_versions_strategy`、`strategy_definitions.current_version_id TEXT`、`strategy_backtest_runs.strategy_version_id TEXT`。
- v1 backfill：既有 definition 各成為一版 `v1-<strategy_id>`，`current_version_id` 指向它；舊 run 的 `strategy_version_id` 保持 NULL（本專案 20 筆 run 皆 NULL）。
- 重跑冪等（`INSERT OR IGNORE` + `WHERE current_version_id IS NULL`）；fault injection（第 3 個 statement 爆炸）回滾到 v8、無新表、retry 成功到 v9。
- `FINGERPRINT_SCHEMA_VERSION` 保持 **4**。

## 3. Service 實跑

- create v1：definition + `strategy_versions` v1 同一 transaction；`current_version_id` 指向 v1。
- update spec 改變 → v2；v1 的 `spec_json` 與 note 完全不變。
- update 只改 name/description → 不新增版本；`updated_at` 更新、`current_version_id` 不變。
- restore → 新增 vN+1（預設 note `restored from v{n}`），舊版仍在。
- duplicate → 新 definition 的 v1 = 來源 current spec；不帶歷史；note `copied from {name} v{n}`。
- delete → 有 run 引用時 `StrategyInUse(strategy_id, run_count)`；無引用才刪 versions + definition。
- list_versions 依 `version_no` 遞增；`get_version` 未知 id → `StrategyNotFound`；`compare_versions` 重用 `compare_specs`。

## 4. Run 連結與 runtime snapshot

- `run_strategy(..., strategy_version_id=)` 與 `run_saved_version(version_id)` 都讓新 run 的 `strategy_version_id` 正確落庫；`load_backtest_run` 讀回。
- 重用（相同 spec/runtime/PIT）：`created=False`，既有 run 的 `strategy_version_id` 不被改寫。
- `strategy_version_id` 不進 `data_fingerprint`、不進 `run_id`：帶版本與不帶版本得到相同 `run_id`。
- `runtime_snapshot(run)` 只回傳 `spec_json["runtime"]` 的 `fractional_shares`、`decision_lag_minutes`、`execution_lag_sessions`、`risk_free_rate`、`costs` 五鍵；缺欄位回 `{}`。

## 5. 測試

| 檔案 | 數量 | 覆蓋 |
|---|---|---|
| `tests/test_migration_009.py` | 11 | v8→9、表/欄位/index、v1 backfill、pointer、舊 run NULL、unique、冪等、rollback、資料不動、fresh→9 |
| `tests/test_strategy_versions.py` | 16 | create/update/restore/duplicate/list/get/compare/delete/corrupt/note/name |
| `tests/test_strategy_runs.py` | 7 | 連結、重用不改連結、五鍵、舊 run NULL、身分不變 |
| `tests/test_gui_strategy_window.py` | 24 | 版本清單/載入/還原/執行/比較/刪除被拒 + F6 既有 |
| 既有 migration 004/005/006/007/008 | — | `max(registered)`/`SCHEMA_VERSION` 更新到 9；legacy 重繞同步移除 007–009 產物 |

全量測試見 §6。

## 6. 驗收

| ID | 項目 | 結果 |
|---|---|---|
| G2-A01 | Migration 009 | PASS（只新增表/欄位；既有 definition 各一 v1；舊 run NULL；001–008 未改）|
| G2-A02 | 建立 v1 | PASS |
| G2-A03 | 更新成新版本 | PASS（v1 不變）|
| G2-A04 | 只改名稱 | PASS（不新增版本）|
| G2-A05 | 版本查詢 | PASS（list 依序、get 回原 spec、未知 id LookupError）|
| G2-A06 | 還原 | PASS（新增 vN+1，current 指向新版）|
| G2-A07 | 複製 | PASS（v1 = current spec，不帶歷史）|
| G2-A08 | 刪除 | PASS（有 run → `StrategyInUse`；無 run → 全刪）|
| G2-A09 | run 連結 | PASS |
| G2-A10 | 重用 | PASS（連結不變、`created=False`）|
| G2-A11 | runtime snapshot | PASS（五鍵齊全、`runtime_snapshot()` 一致）|
| G2-A12 | 身分不變 | PASS（帶/不帶版本 `run_id`、`data_fingerprint` 相同；EQUAL/FIXED 回歸綠）|
| G2-A13 | GUI | PASS（版本歷史、載入/還原/比較/執行、刪除被拒）|
| G2-A14 | 交付 | 見 §7 |

- 全量：`Ran 1721 tests in 316.343s OK`。
- `compileall` 0、`git diff --check` 0。
- 生產資料庫哈希不變：`A50A9E6F…`（本批測試全部走臨時庫）。

## 7. Known limits

- 重用既有 run 時摘要顯示該 run 原來的版本 id（無法在純摘要列解出 `{name} v{n}`，需另查定義）。
- 版本 id：backfill 用決定性 `v1-<strategy_id>`，新版本用 uuid4；兩者格式不同但皆不驗證格式。
- `runtime_snapshot` 只讀不寫；`spec_json.runtime` 是唯一真相來源。
- 刪除由 application 檢查（run 無 FK），SQLite foreign_keys 設定差異不影響行為。
