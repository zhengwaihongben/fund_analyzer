# G4 — 策略驗證（Walk-Forward、顯著性、穩健性）

狀態：**已接受（2026-11-28）**（2026-11-27 實作完成，2026-11-28 驗收）。
規格來源：G 階段計畫 `fund_analyzer_G_stage_development_plan.md` §7，並依 G3 的實驗框架與 G2 的版本機制實作。

## 1. 範圍

本批新增「策略驗證」子系統，回答兩個問題：

1. 一組參數在**未參與挑選**的資料上是否仍然有效（walk-forward OOS）。
2. 這樣的結果是否可能只是抽樣雜訊（bootstrap、置換檢定、多重比較）。

範圍內：

- Walk-forward fold 規劃（滾動／錨定兩種切法、暖機規則）
- 訓練窗內以 G3 的參數空間展開逐組回測、只用訓練窗結果挑參數
- 測試窗（OOS）單次回測、與訓練窗結果並列
- 顯著性：bootstrap 信賴區間、符號翻轉置換 p 值、Benjamini–Hochberg 多重比較
- 穩健性：讀取既有 G3 實驗結果計算敏感度（不重跑）
- Migration 011 三張表、GUI 驗證視窗與入口

範圍外（本批不做，列為後續）：

- Deflated Sharpe Ratio、White's Reality Check
- 平行執行、G5 視覺化
- 自動挑選最佳 fold、對 OOS 結果再挑參數（明令禁止）
- 交易成本加倍等壓力測試（v1 僅列為限制）

## 2. 不變量

- 引擎、成本、匯率、成交、指標語意完全未改；每個變體仍走 `run_strategy()`。
- `data_fingerprint`、`run_id`、`FINGERPRINT_SCHEMA_VERSION`（4）不變。
- Migration 001–010 未動；011 只新增三張表與兩個索引，不回填任何既有列。
- 不刪除任何 `BacktestRun`。
- 挑參數只讀訓練窗；OOS 只用測試窗；暖機不得借用測試窗資料。
- 失敗的 fold 記為 `failed`，不得以 0 報酬或全現金視為有效 OOS。
- 方法、種子、重抽次數一律寫進證據。

## 3. Migration 011（schema 11）

```sql
CREATE TABLE validation_studies (
    study_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    base_strategy_id TEXT NOT NULL,
    base_version_id TEXT NOT NULL,
    base_spec_json TEXT NOT NULL,
    config_json TEXT NOT NULL,
    parameter_space_json TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    benchmark TEXT,
    selection_metric TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE validation_folds (
    study_id TEXT NOT NULL,
    fold_no INTEGER NOT NULL,
    train_start TEXT NOT NULL,
    train_end TEXT NOT NULL,
    test_start TEXT NOT NULL,
    test_end TEXT NOT NULL,
    status TEXT NOT NULL,
    selected_params_json TEXT,
    selected_trial_no INTEGER,
    is_run_id TEXT,
    oos_run_id TEXT,
    is_metrics_json TEXT NOT NULL DEFAULT '{}',
    oos_metrics_json TEXT NOT NULL DEFAULT '{}',
    coverage_json TEXT NOT NULL DEFAULT '{}',
    significance_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    PRIMARY KEY (study_id, fold_no)
);
CREATE TABLE validation_trials (
    study_id TEXT NOT NULL,
    fold_no INTEGER NOT NULL,
    trial_no INTEGER NOT NULL,
    params_json TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    status TEXT NOT NULL,
    run_id TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    PRIMARY KEY (study_id, fold_no, trial_no)
);
CREATE INDEX idx_validation_studies_created
    ON validation_studies (created_at DESC);
CREATE INDEX idx_validation_folds_status
    ON validation_folds (study_id, status);
```

`validation_folds`／`validation_trials` 不設 `strategy_backtest_runs` 外鍵：沿用專案既有「run 不可被 cascade 刪除」的設計，關聯以 run id 記錄。

## 4. 服務 API（`fa/application/validation.py`）

資料類別：`WalkForwardConfig`、`FoldPlan`、`ValidationStudy`、`TrialResult`、
`FoldResult`、`SignificanceResult`、`Report`、`ValidationSummary`。

函式：

| 函式 | 說明 |
| --- | --- |
| `create_validation_study(definition, *, repository_path=None)` | 建立 `draft`，快照 base spec |
| `update_validation_study(study_id, *, …, repository_path=None)` | 僅草稿可改 |
| `plan_validation_study(study_id, *, repository_path=None)` | 純函式，回傳 folds |
| `preflight_validation_study(study_id, *, repository_path=None, progress=None)` | 寫入 folds、設定 `ready`／`failed` |
| `run_validation_study(study_id, *, repository_path=None, cancel=None, progress=None, force=False)` | 逐 fold：訓練窗變體 → 挑選 → OOS |
| `cancel_validation_study(study_id, *, repository_path=None)` | 只有 `ready`／`running` 可取消 |
| `fold_results`／`trial_results`／`validation_summary`／`significance_report` | 讀取 |
| `sensitivity_report(experiment_id, *, metric=None, repository_path=None)` | 讀 G3 實驗結果，不重跑 |

`repository_path` 一律必須明確給定（空白視為未給定時落回 `DEFAULT_DATABASE`，
與 G3 一致）；本批 GUI 由 `app.py` 傳入實際路徑。

狀態機：

- study：`draft → ready → running → completed`
  （亦可能 `completed_with_warnings`、`failed`、`cancelled`）
- fold：`pending → running → completed`／`failed`／`cancelled`
- trial：`completed`／`reused`／`failed`

## 5. Fold 規則

- 交易日曆沿用 `strategy_grid(spec)`（G3 的 `_grid` 提升為公開函式，行為不變）。
- 第一個 fold：`train_start = max(study.start, 資料起點)`、訓練長度
  `train_sessions`、`test_start` 為訓練結束後的第一個交易日、測試長度
  `test_sessions`。
- 後續 fold 依 `step_sessions` 前移；`anchored=True` 時 `train_start` 固定，
  只延長訓練窗。
- 條件：`train_sessions ≥ min_train_sessions`、`test_sessions ≥ min_test_sessions`、
  `step_sessions ≥ test_sessions`（測試窗不重疊）、`train_end < test_start`。
- 尾端不足一個測試窗的資料忽略。
- 每個 fold 對每個標的做 `plan_warmup(spec, instrument, anchor=train_start)`；
  若暖機起點是 `None`（歷史不足）或不早於 `train_start`，該 fold 直接記為
  `failed`，錯誤訊息寫入 `validation_folds.error`（不拋例外）。
- **只要有任何 fold 在 preflight 失敗，整份研究就是 `failed`，不會是
  `ready`**；`run_validation_study()` 只接受 `ready`，因此失敗的 fold 不會
  被執行階段重跑或覆蓋。
- fold 的日期與覆蓋狀態寫入 `validation_folds.coverage_json`：訓練窗與測試窗
  各一段 `inspect_data_coverage`（`tradable_start`／`tradable_end`／
  `complete`／`messages`），再加上每個標的的暖機起點；資料不足的窗口標為
  `complete=false` 並產生警告。

## 6. 挑選與 OOS

- 訓練窗內以 `expand_parameter_space(base_spec, space, start=train_start,
  end=train_end, benchmark=…)` 展開（G3 的內部展開提升為公開純函式，
  行為不變：軸序固定、以 canonical spec 去重、空集合報錯）。
- 每個變體呼叫 `run_strategy(spec, repository_path, force=force,
  strategy_version_id=None)`。
- 只用**訓練窗**指標挑選：`max_drawdown` 為負值，越接近 0 越好；
  僅 `total_costs_base` 是越低越好；同分取較小 `trial_no`。
- 以 `replace(selected.spec, start=test_start, end=test_end)` 建 OOS spec，
  再跑一次回測。OOS 結果不得回頭改變挑選。
- OOS 若拋錯：保留 IS 的 run／指標，fold 記 `failed`，`oos_run_id=None`、
  `significance.note = "oos_failed"`。
- 重用既有 run 允許，但 `status="reused"` 會寫進 trials，報告中不得把
  「重用」說成「新跑」。
- 執行階段只處理 `pending` 的 fold：preflight 已判定 `failed` 的 fold
  不會被重跑，也不會被覆蓋；其錯誤原因原樣保留。
- 覆蓋率：`coverage_ratio = OOS 權益曲線點數 / strategy_grid(oos_spec)`
  的交易日數（0–1），與 preflight 的 `train_window`／`test_window`
  （`tradable_start`／`tradable_end`／`complete`／`messages`）一併寫入
  `coverage_json`；`validation_summary().coverage_min` 取各 fold 的最小值。

## 7. 統計（v1）

OOS 日報酬由 `EquityPoint.total_base` 相鄰比值取得（只取測試窗）。

| 項目 | 方法 |
| --- | --- |
| 平均日報酬 95% CI | iid bootstrap，10,000 次，種子 `20260101`，取 2.5%／97.5% 百分位 |
| p 值 | 符號翻轉置換檢定（H0：平均日報酬 = 0），10,000 次，種子 `20260101+1` |
| 多重比較 | Benjamini–Hochberg，q = 0.05，逐 fold 的 p 值；`trials` = 全部訓練變體數 |

規則：

- OOS 觀測數 < 30 → `note="insufficient_sample"`，不宣稱顯著。
- fold 數 < 2 → 不做 BH，只給單一 p 值。
- p < 0.05 不代表策略有效，報告只寫「在此樣本下平均日報酬異於 0」。
- 所有數字寫入 `validation_folds.significance_json` 與證據文件。
- `significance_json` 除 p 值外也持久化 `method`（`bootstrap+sign-flip`）與
  `seed`；`significance_report()` 原樣傳回，不以 dataclass 預設值代替。

## 8. 穩健性（讀取 G3，不重跑）

`sensitivity_report(experiment_id)` 讀 `experiments.experiment_results()`：

- 指標最小值／最大值／標準差
- 前 25% 變體比例（`top_quartile_fraction`）
- 鄰居一致性：最佳變體在每個軸上的 ±1 格鄰居，其指標是否在最佳值的
  20% 內（`neighbour_consistency`）
- 警告：變體數 < 2 直接報錯；極端值（> 3σ）列警告

不重跑任何回測，也不寫入資料庫。

## 9. GUI

`fa/gui/validation_window.py`：

- 上方研究清單（名稱／基準版本／狀態／fold 數／完成／失敗）
- 右側「驗證設定」草稿編輯器（名稱、期間、基準、挑選指標、訓練／測試／
  步進天數、錨定、G3 參數軸文字）
- 「預覽 folds」只算不寫入
- 「預檢」寫入 folds 並顯示每 fold 的覆蓋與錯誤；有錯誤時「執行」停用
- 「執行」逐 fold 回報進度、可取消；已完成 fold 不會被取消清掉
- 結果分頁：Fold 結果（IS/OOS Sharpe 與差距）、摘要、顯著性、靈敏度
- 關閉視窗會取消未完成的 fold，已完成結果保留

分層：GUI 只 import `fa.application.validation`、`fa.application.experiments`
（唯讀）、`fa.gui.worker`、`fa.gui.formatting`；不得 import `fa.data`、
`Repository`、`sqlite3` 或引擎。

入口：

- 主視窗「報告與歷史」→「開啟策略驗證」
- 策略視窗版本列「建立驗證…」
- 回測視窗「建立驗證…」

## 10. 測試

| 檔案 | 數量 | 內容 |
| --- | --- | --- |
| `tests/test_migration_011.py` | 10 | v10→11、欄位、索引、回滾、既有列不變 |
| `tests/test_validation_plan.py` | 18 | 設定驗證、fold 切法、暖機拒絕、預檢凍結 |
| `tests/test_validation_run.py` | 11 | 執行、挑選、OOS、取消、失敗、刪除保護 |
| `tests/test_validation_stats.py` | 14 | bootstrap 決定性、置換 p、BH、樣本不足、靈敏度 |
| `tests/test_gui_validation_window.py` | 12 | 清單／編輯器／預覽／預檢／執行／取消／關閉／分層 |
| `tests/test_strategies.py`（新增 2） | 28 全檔 | 版本被 run 使用時不可刪、訊息列出各類引用 |

偏差（與計畫書不同，已記錄）：

1. 計畫書列 `tests/test_validation_sensitivity.py`；實作為
   `tests/test_validation_stats.py::SensitivityTests`，避免為單一類別另開檔案。
2. 新增 `update_validation_study()`（草稿編輯）與 `ValidationStudy.selection_metric`
   屬性；前者是 GUI「儲存草稿」所需，後者避免 GUI 直接解讀 config。
3. 修訂（2026-11-27 審查後）：暖機 `warmup_start=None` 記為 fold `failed`
   而不是拋 `TypeError`；preflight 任一 fold 失敗即整份 `failed`；執行階段
   跳過非 `pending` 的 fold；`coverage_min` 改由執行後量到的
   `coverage_ratio` 取最小值（不再固定 1.0）；preflight 同時檢查訓練窗與
   測試窗；`significance_report()` 傳回持久化的 `method`／`seed`。
3. `oos_metrics` 比 `BacktestMetrics` 多一個 `total_return`（指標類別本身沒有
   這個欄位，總報酬由權益曲線首尾計算）。

## 11. 驗收（G4-A01…A16）

| 編號 | 驗收 | 證據 |
| --- | --- | --- |
| A01 | Migration 011 只新增、可回滾、既有資料不變 | `tests/test_migration_011.py` |
| A02 | 建草稿含 base spec 快照 | `test_validation_plan.py::CreateTests` |
| A03 | fold 切法、無重疊、錨定與滾動 | `test_validation_plan.py::PlanTests` |
| A04 | 暖機不借用測試窗 | `test_validation_plan.py::test_a_warmup_that_reaches_into_the_test_window_fails_the_fold`（以及 `test_missing_warmup_history_fails_the_fold`） |
| A05 | 只用訓練窗挑參數 | `test_validation_run.py::test_selection_uses_training_metrics_only` |
| A06 | OOS 只用測試窗 | `test_validation_run.py::test_the_test_window_is_the_configured_length` |
| A07 | 重用／新跑的誠實記錄 | `test_validation_run.py::test_summary_reports_oos_statistics_and_trials` |
| A08 | 資料覆蓋與品質進 fold | `coverage_json`／`quality.grade` |
| A09 | 失敗／取消保留 IS 與已完成 fold | `test_validation_run.py::FailureTests`／`CancellationTests` |
| A10 | 統計可重現、樣本不足有標記 | `test_validation_stats.py` |
| A11 | 靈敏度唯讀且正確 | `test_validation_stats.py::SensitivityTests` |
| A12 | 指標／run id／fingerprint 不變 | 全套測試 + 本文件 §2 |
| A13 | GUI 可用、無 traceback、關閉會取消 | `test_gui_validation_window.py` |
| A14 | 全套測試、compileall、diff-check、DB 雜湊 | 見證據文件 |
| A15 | 統計誠實（trials、樣本量、未做的方法） | 見證據文件 §5 |
| A16 | 交付 ZIP 可逐檔比對 | 見交付紀錄 |

## 12. 已知限制

1. 統計以日報酬 iid 為前提，未處理序列相關；bootstrap 只做平均報酬的 CI。
2. `trials` 用訓練變體總數做 BH 校正；未使用 Deflated Sharpe 等更嚴格方法。
3. 相鄰 fold 的測試窗若共用同一段行情，顯著性會偏樂觀（step ≥ test 只保證
   不重疊，不保證獨立）。
4. 靈敏度只看 G3 的離散格點，沒有連續曲面或成本壓力測試。
5. 沒有平行執行；fold 多、變體多時執行時間線性成長。
6. OOS 失敗只保留 IS 指標，不重試。
7. 驗證結果未進入 GUI 總覽以外的報告/匯出（G5 之前不新增報告格式）。
