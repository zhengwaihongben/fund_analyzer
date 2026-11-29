# G3：研究與實驗框架（參數掃描）

狀態：**已接受（2026-11-27）**。

本文件是 G3 批次的實作規格。它定義「以策略版本為基準，沿離散軸展開多個
變體，逐一以既有回測流程執行並比較」的能力。G3 只負責**管理與編排**：變體
本身仍是既有的 `run_strategy`，計算語意、`data_fingerprint`、`run_id`、
`schema` 的前九個遷移都不改變。

## 1 範圍

### 1.1 納入

* 實驗定義（`research_experiments`）：名稱、目的、基準策略版本、評估期間、
  基準指數、選擇指標、`max_runs`、失敗政策。
* 參數軸（discrete）：`momentum_window`、`rebalance_frequency`、
   `rebalance_anchor`、`drift_threshold`、`target_weights`。
* 組合展開、去重、上限檢查（純函式，不寫資料庫）。
* 預檢（preflight）：把展開結果落成 `pending` 變體，檢查資料覆蓋、
  動能歷史與基準可用性。
* 執行：依序跑 `pending` 變體，逐一寫回 `run_id`、狀態與錯誤。
* 取消、失敗政策（`stop_on_error` / `continue_on_error`）。
* 結果檢視與排序（只用 `run.metrics` 與 `run.quality`，不重算）。
* GUI：實驗清單、草稿編輯、預覽、預檢、執行、取消、結果表。

### 1.2 排除

* 不改 `fa/backtesting/engine.py`、`costs.py`、`metrics.py`、`runner.py` 的
  計算語意；不改 `data_fingerprint`、`run_id`、`FINGERPRINT_SCHEMA_VERSION`。
* 不改 Migration 001–009（只新增 Migration 010）。
* 不做 walk-forward（G4）、不做統計顯著性檢定（G4）、不做視覺化（G5）。
* 不支援連續參數的網格或隨機搜尋；不支援自訂目標函式。
* 不支援平行執行；同一時間只跑一個變體（避免 SQLite 寫入競爭）。

## 2 Migration 010（schema 10）

```sql
CREATE TABLE research_experiments (
    experiment_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    objective TEXT NOT NULL DEFAULT '',
    base_strategy_id TEXT NOT NULL,
    base_version_id TEXT NOT NULL,
    base_spec_json TEXT NOT NULL,
    parameter_space_json TEXT NOT NULL,
    evaluation_start TEXT NOT NULL,
    evaluation_end TEXT NOT NULL,
    benchmark TEXT,
    selection_metric TEXT NOT NULL,
    max_runs INTEGER NOT NULL,
    policy TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    preflight_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE research_experiment_runs (
    experiment_id TEXT NOT NULL,
    variant_no INTEGER NOT NULL,
    params_json TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    status TEXT NOT NULL,
    run_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (experiment_id, variant_no)
);

CREATE INDEX idx_experiments_created
    ON research_experiments (created_at DESC);
CREATE INDEX idx_experiment_runs_status
    ON research_experiment_runs (experiment_id, status);
```

* 加法遷移：只建立新表與索引，不 backfill、不改既有資料列。
* `base_spec_json` 是建立當下的基準 spec 快照；之後基準版本被還原或新增版本，
  都不影響已建立的實驗。
* `preflight_json` 保存 `{"total", "errors", "warnings"}`，供 GUI 顯示。

## 3 服務 API（`fa/application/experiments.py`）

```python
ParameterAxis(name, values)
ExperimentDefinition(name, objective, base_version_id, evaluation_start,
                     evaluation_end, parameter_space, benchmark=None,
                     selection_metric="sharpe", max_runs=50,
                     policy="continue_on_error")
VariantPlan(variant_no, params, spec, spec_json)
ExperimentPlan(variants, total, warnings, errors)      # .ok
Experiment(experiment_id, name, objective, base_strategy_id,
           base_version_id, evaluation_start, evaluation_end,
           parameter_space, benchmark, selection_metric, max_runs,
           policy, status, created_at, started_at, finished_at,
           total_variants, completed_variants, failed_variants,
           preflight)                                   # .frozen
ExperimentRun(experiment_id, variant_no, params, status, run_id,
              error, created_at, started_at, finished_at)
ExperimentResult(variant_no, params, status, run_id, metrics,
                 quality_grade, anomaly_count, error)

create_experiment(definition, *, repository_path=None) -> Experiment
update_experiment(experiment_id, *, name=None, objective=None,
                  parameter_space=None, evaluation_start=None,
                  evaluation_end=None, benchmark=None,
                  selection_metric=None, max_runs=None, policy=None,
                  repository_path=None) -> Experiment
plan_experiment(experiment_id, *, repository_path=None) -> ExperimentPlan
preflight_experiment(experiment_id, *, repository_path=None) -> Experiment
run_experiment(experiment_id, *, repository_path=None, cancel=None,
               progress=None, force=False) -> Experiment
cancel_experiment(experiment_id, *, repository_path=None) -> Experiment
get_experiment / list_experiments / list_experiment_runs
experiment_results(experiment_id, *, sort_by=None, descending=True)
delete_experiment / count_experiments_for_strategy
count_experiments_for_version
```

* `repository_path` 沒給就落回 `DEFAULT_DATABASE`；G3 不開唯讀連線，因為
  預檢與執行都要寫入。
* 例外：`ExperimentError`（參數錯誤）、`ExperimentNotFound`（找不到）、
  `ExperimentFrozen`（已預檢或已執行，不可再改定義）。

## 4 展開規則

1. 軸的展開順序固定：`momentum_window` → `rebalance_frequency` →
   `rebalance_anchor` → `drift_threshold` → `target_weights`；`itertools.product`
   產生組合後依 `variant_no` 從 1 編號。
2. 每個組合都以 `dataclasses.replace` 從基準 spec 產生新 spec：
   * `drift_threshold`：直接覆寫。
   * `momentum_window`：覆寫，且必須 ≥ 20（`MIN_MOMENTUM_WINDOW`）；
     權重方式必須是 `momentum`，否則報錯。
   * `rebalance_frequency` / `rebalance_anchor`：重建 `RebalanceRule`；
     `daily` 的 anchor 必須是 `None`，`weekly` 0–4，其餘 1–31。
   * `target_weights`：只允許 `weighting="fixed"`；權重必須覆蓋整個 universe、
     非負、合計 1 ± 1e-6。
3. 去重：以 `spec_to_json` 的 canonical JSON 為鍵；重複的組合只保留第一個，
   並在 `warnings` 加「N 組參數產生相同 spec，已去重」。
4. 上限：`max_runs` 介於 1–200（預設 50）；展開數超過上限時**不執行**，
   `errors` 帶「參數組合共 N 組，超過 max_runs=…，未執行」。
5. 空 `parameter_space` 或空軸值一律報錯，不做「全空＝單一組合」的猜測。

## 5 預檢

`preflight_experiment` 會：

1. 重新展開（保證與原始定義一致），以 `replace_experiment_plan` 在**同一個
   交易**內刪除舊變體、寫入 `pending` 變體、把實驗狀態改為 `ready`。
2. 對每個變體檢查：
   * `inspect_data_coverage`：`tradable_start is None` → 錯誤；
     `complete=False` → 警告（列出缺資料標的）。
   * 動能策略：`preflight_momentum` 全部未就緒 → 錯誤。
   * 基準指數：`repository.price_date_range(benchmark)` 沒有任何資料 → 警告。
   * 日曆 fallback → 警告。
3. 有錯誤時狀態改為 `failed`，`preflight_json` 仍保存完整清單。
4. 預檢後，實驗定義凍結（`ExperimentFrozen`），只能執行、取消或刪除。

## 6 執行

* 只有 `ready` 可以執行；`run_experiment` 會把狀態改為 `running`、
  記錄 `started_at`，依 `variant_no` 順序執行。
* 每個變體呼叫
  `run_strategy(spec, repository_path, force=force, strategy_version_id=None)`：
  **變體不掛策略版本**，因為變體的 spec 已不同於任何保存的版本；
  `spec_id` 沿用基準 spec 的 `spec_id`。
* `created=True` → 變體 `completed`；`created=False`（重用既有 run）→ `reused`。
  兩者都算成功，但 `reused` 會在結果表標示，避免誤以為是新計算。
* 例外：變體 `failed`，錯誤字串為 `"{ExceptionType}: {message}"`。
* 失敗政策：
  * `stop_on_error`：第一個失敗後，其餘 `pending` 標為 `skipped`。
  * `continue_on_error`：繼續執行；最終狀態 `completed_with_warnings`。
* 取消：`cancel_experiment()` 只接受 `ready`／`running`，其餘狀態丟
  `ExperimentFrozen`；實驗內部的 `cancel`（`threading.Event`）在變體邊界檢查；已完成的保留，
  其餘 `cancelled`，實驗狀態 `cancelled`。
* 結束狀態：全成功 `completed`；有失敗但政策允許 `completed_with_warnings`；
  全部失敗 `failed`；使用者取消 `cancelled`。
* `progress(done, total)` 在每個變體開始前呼叫一次。

## 7 結果

`experiment_results` 只讀已存在的 run：

* `metrics` 直接取自 `run.metrics.as_dict()`，不重算。
* `quality_grade` 取自 `run.quality.grade`（沒有品質紀錄時 `None`）。
* `anomaly_count = len(run.anomalies)`。
* 排序：預設依 `selection_metric` 由好到壞；`max_drawdown` 以負值儲存，
  因此「越接近 0 越好」等同「越大越好」，不列入 `LOWER_IS_BETTER`；只有
  `total_costs_base` 屬「越低越好」；缺值一律排在最後。
* `descending=False` 會把已排序區塊反轉（缺值仍在最後）。

## 8 圖形介面（`fa/gui/experiment_window.py`）

四個區塊：

1. 實驗清單（名稱／狀態／組合／完成／失敗／建立時間）。
2. 草稿編輯：名稱、目的、期間、基準、選擇指標、`max_runs`、政策、參數軸文字。
   參數軸格式：每行 `軸名: 值1, 值2`；`target_weights` 以 `;` 分隔向量、
   以 `,` 分隔 `TICKER=WEIGHT`。
3. 動作：新增草稿、儲存草稿、預覽組合、預檢、執行、取消執行、刪除草稿。
4. 結果表：組合／狀態／Sharpe／CAGR／MaxDD／品質／`run_id`／錯誤。

* 預覽與預檢都走 `WorkerBridge`（模組層級工作函式、只傳純資料）。
* 執行前一定 `askyesno` 確認；取消只設 `Event`，不強殺執行緒。
* 關閉視窗會先設取消事件、關閉 worker（上限 2 秒）再 destroy。
* GUI 只 import `fa.application.experiments`；不得直接碰 `Repository` 或
  `fa.data`。

`fa/gui/backtest_window.py` 新增「建立實驗…」按鈕：只有載入了策略版本
（`_strategy_version_id` 非空）才能開；表單修改後版本連結會被清掉，
此時按鈕會提示先儲存為新版本。

## 9 資料庫存取

`fa/data/database/repository.py` 追加 10 個方法（不改既有方法）：

`create_experiment`、`update_experiment_definition`、`load_experiment`、
`list_experiments`、`replace_experiment_plan`、`update_experiment_status`、
`list_experiment_runs`、`update_experiment_run`、
`count_experiments_for_strategy`、`count_experiments_for_version`、
`delete_draft_experiment`（同時支援沒有任何組合列的 `failed` 實驗）。

* `load_experiment`/`list_experiments` 會附帶 `total_variants`、
  `completed_variants`、`failed_variants` 三個子查詢欄位。
* `replace_experiment_plan` 是單一交易：刪除舊變體 → 插入新變體 → 狀態改
  `ready`。
* 狀態更新使用 `COALESCE`，避免把既有時間戳覆蓋成 `NULL`。

## 10 策略刪除保護

`StrategyInUse` 增加 `experiment_count`；`delete_strategy` 會同時檢查
`count_runs_for_strategy` 與 `count_experiments_for_strategy`，任一非零就拒絕，
訊息為「此策略有 N 筆回測、M 個實驗」。G3 不提供強制刪除。

## 11 測試

| 檔案 | 數量 | 內容 |
|---|---|---|
| `tests/test_migration_010.py` | 10 | 加法遷移、欄位、索引、回滾、全新 DB |
| `tests/test_experiments.py` | 18 | 建立／更新／展開／去重／上限／軸相容性 |
| `tests/test_experiment_runs.py` | 15 | 預檢、執行、重用、失敗政策、取消、排序 |
| `tests/test_gui_experiment_window.py` | 11 | 列與結果列、草稿流程、預檢→執行、取消、關閉、分層 |

## 12 驗收（G3-A01…A14）

1. Migration 010 只新增兩張表與兩個索引，既有資料列不變。
2. 建立實驗會快照基準 spec；未知版本 → `ExperimentError`。
3. 展開順序固定，`variant_no` 從 1 連號。
4. 重複組合被去重並留下警告。
5. 超過 `max_runs` 不執行，錯誤訊息含上限。
6. 軸與權重方式不相容時報錯（momentum 軸用於 fixed、weights 軸用於 momentum）。
7. 預檢成功 → `ready` 且變體 `pending`；資料不足 → `failed`。
8. 預檢後不可再改定義（`ExperimentFrozen`）。
9. 執行後變體有 `run_id`，重用既有 run 標 `reused`。
10. `stop_on_error` 會把剩餘變體標 `skipped`。
11. 取消保留已完成變體。
12. 結果排序依 `selection_metric`，缺值最後。
13. 有實驗引用時 `delete_strategy` 拒絕，`StrategyInUse.experiment_count` 正確。
14. GUI 不會自動下載、不會直接碰資料庫；關閉視窗會取消執行。

## 13 已知限制

1. 變體不掛 `strategy_version_id`：變體 spec 與任何保存版本都不同，掛上會
   造成錯誤的來源追溯。
2. 同一實驗內變體重用既有 run 時，`reused` 代表「完全相同 spec 與資料」的
   第二次執行，不會重複計算，也不會改寫原 run。
3. 沒有平行執行：SQLite 單寫入者，平行會放大鎖等待。
4. 參數軸只支援離散值；連續掃描、隨機搜尋、貝氏優化都不在 G3。
5. `momentum_window` 下限固定 20；若要更低，需先改引擎的最小窗口規則。
6. 預檢的資料覆蓋是非 PIT 的快速檢查（沿用 `inspect_data_coverage`），
   真正的 PIT 判定仍由引擎執行時決定。
7. 實驗與策略版本之間沒有外鍵；刪除策略版本時不會級聯刪除實驗，只會因
   `base_version_id` 失效而讓後續執行報錯。
