# G3 證據：研究與實驗框架（參數掃描）

* 批次：G3（規格：[`docs/technical_specification/G/04_g3_experiments.md`](../../technical_specification/G/04_g3_experiments.md)）
* 日期：2026-11-27
* 環境：Python 3.10.9、SQLite 3.39.4、Tk 8.6（Windows 11）、`unittest`

## 1 交付內容

| 層 | 檔案 | 變更 |
|---|---|---|
| 資料庫 | `fa/data/database/schema.py` | `SCHEMA_VERSION = 10`、`MIGRATION_010`（兩張表、兩個索引） |
| 資料庫 | `fa/data/database/repository.py` | 追加 10 個方法；`load_experiment`/`list_experiments` 附帶變體計數 |
| 服務 | `fa/application/experiments.py`（新） | 展開、去重、上限、預檢、執行、取消、結果 |
| 服務 | `fa/application/strategies.py` | `StrategyInUse.experiment_count`；刪除策略同時檢查實驗 |
| 介面 | `fa/gui/experiment_window.py`（新） | 實驗清單／草稿編輯／預覽／預檢／執行／取消／結果 |
| 介面 | `fa/gui/backtest_window.py` | 「建立實驗…」入口；未連結版本時拒絕 |

## 2 驗收對照（G3-A01…A14）

| 項目 | 結果 | 證據 |
|---|---|---|
| A01 Migration 010 只新增兩張表與兩個索引，既有資料不變 | 通過 | `tests/test_migration_010.py`：`test_existing_rows_are_untouched`（計數＋整庫 digest）、`test_only_the_two_documented_indexes_are_added` |
| A02 建立實驗快照基準 spec；未知版本報錯 | 通過 | `tests/test_experiments.py::CreateTests`（`base_spec_json`、`ExperimentError`） |
| A03 展開順序固定、`variant_no` 從 1 連號 | 通過 | `PlanTests::test_expansion_follows_the_documented_axis_order` |
| A04 重複組合去重並留警告 | 通過 | `PlanTests::test_duplicate_combinations_are_deduplicated`（「已去重」） |
| A05 超過 `max_runs` 不執行 | 通過 | `PlanTests::test_overflow_is_an_error`（訊息含 `max_runs`） |
| A06 軸與權重方式不相容時報錯 | 通過 | `PlanTests`（momentum 軸用於 fixed、weights 軸用於 momentum） |
| A07 預檢成功 → `ready`；資料不足 → `failed` | 通過 | `tests/test_experiment_runs.py::PreflightTests`（含 `preflight["errors"]`） |
| A08 預檢後不可改定義 | 通過 | `PreflightTests::test_update_after_preflight_is_refused`、`…delete…`（`ExperimentFrozen`） |
| A09 變體有 `run_id`；重用標 `reused` | 通過 | `ExecutionTests::test_every_variant_completes`；重用見 §5 |
| A10 `stop_on_error` 標記 `skipped` | 通過 | `ExecutionTests::test_stop_on_error_skips_the_rest` |
| A11 取消保留已完成變體 | 通過 | `ExecutionTests::test_cancel_marks_pending_variants` |
| A12 結果排序與下限方向 | 通過 | `ResultTests::test_results_can_be_sorted_either_way`（`max_drawdown` 越低越好、缺值最後） |
| A13 刪除保護與 `experiment_count` | 通過 | `StrategyGuardTests`、`tests/test_strategies.py` 兩項 |
| A14 GUI 不下載、不碰資料庫、關閉會取消 | 通過 | `tests/test_gui_experiment_window.py::WindowTests::test_the_window_never_imports_the_data_layer`、`test_close_calls_the_callback_once` |

## 3 測試

| 檔案 | 數量 | 執行 |
|---|---|---|
| `tests/test_migration_010.py` | 10 | `OK` |
| `tests/test_experiments.py` | 18 | `OK` |
| `tests/test_experiment_runs.py` | 15 | `OK` |
| `tests/test_gui_experiment_window.py` | 11 | `OK` |
| 全套 | 1778 | `Ran 1778 tests in 232.759s OK` |

`python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py` 回傳 0；
`git diff --check` 無輸出。

## 4 資料庫

* 遷移前後 production DB 的 SHA-256 不變：
  `155861949793ac4c8b19865e1a2ceda9b0a6dcb7bfdca542999a066ba45a01d5`
  （測試全部使用 `TemporaryDirectory` 內的資料庫；`Repository` 路徑由測試注入）。
* 既有 20 筆回測、G1 的更新紀錄、G2 的 22 個策略版本在遷移後保持可讀。
* 實驗資料表在 production 上仍是 0 列（G3 的驗證都在臨時資料庫）。

## 5 重用語意

同一個 spec 與同一份資料第二次執行會回傳 `created=False`，變體標記 `reused`
並沿用原本的 `run_id`。這代表「沒有重複計算」，不是「失敗」；結果表可據此
區分新算與重用。示範腳本每次建立新的策略版本，因此三個變體都是新計算。

## 6 介面

| 檔案 | 說明 |
|---|---|
| `docs/development/g_evidence/G3/experiment_setup.png` | 草稿 + 預覽：3 組組合，`drift_threshold: 0.0, 0.02, 0.05` |
| `docs/development/g_evidence/G3/experiment_results.png` | 執行完成：3/3 完成、Sharpe 35.516 / 35.456 / 35.456、CAGR +500.94% / +494.76% |

兩張圖都用 `PrintWindow` 擷取真實視窗（`scripts/g3_gui_demo.py`，臨時資料庫）。

## 7 已知限制

1. 變體不掛 `strategy_version_id`：變體 spec 與任何保存版本都不同，硬掛會污染
   來源追溯。
2. 執行是序列的；SQLite 單寫入者，平行只會放大鎖等待。
3. 參數軸只支援離散值；連續掃描屬 G4。
4. `momentum_window` 下限 20，與引擎一致。
5. 預檢的資料覆蓋是非 PIT 的快速檢查；真正的 PIT 判定仍由引擎執行時決定。
6. 實驗與策略版本無外鍵；版本被刪除後，實驗執行會因為 `base_version_id`
   失效而失敗（不會自動刪除實驗）。
7. 實驗的結束狀態若為 `completed_with_warnings`，代表有變體的回測產生了
   異常（例如 `cash-limited` 或 `stale-valuation`），不必然是失敗。
8. 關閉 GUI 只送出取消訊號並等待最多 2 秒；極慢的單一變體會在下一次
   邊界檢查時才停止。

## 8 重現方式

```bash
python -m unittest tests.test_migration_010 tests.test_experiments \
    tests.test_experiment_runs tests.test_gui_experiment_window
python -m unittest discover -s tests -t .
python scripts/g3_gui_demo.py
```
