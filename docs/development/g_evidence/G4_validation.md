# G4 — 策略驗證：實作證據

日期：2026-11-27
對應規格：`docs/technical_specification/G/05_g4_validation.md`
生產資料庫：`data/database/fund_analyzer.db`（schema 7，SHA-256
`155861949793ac4c8b19865e1a2ceda9b0a6dcb7bfdca542999a066ba45a01d5`，本批未寫入）

## 1. 環境

- Python 3.10.9（`C:\Users\user\AppData\Local\Programs\Python\Python310`）
- SQLite 3.39.4、pandas 2.2.3、numpy 2.1.3
- 回測引擎版本 `2.3.2`、`FINGERPRINT_SCHEMA_VERSION = 4`（皆未改動）

## 2. Migration 011

`SCHEMA_VERSION = 11`，`MIGRATION_011` 只新增：

- `validation_studies`（研究定義、config 快照、參數空間、狀態、摘要）
- `validation_folds`（每個 fold 的訓練／測試窗、挑選結果、IS/OOS run id 與指標、
  覆蓋、顯著性、錯誤）
- `validation_trials`（每個 fold 的每個訓練變體：參數、spec、run id、指標）
- `idx_validation_studies_created`、`idx_validation_folds_status`

沒有回填、沒有外鍵、不刪除任何既有資料；`tests/test_migration_011.py` 11 項全過，
包含注入錯誤後回滾到 v10 再重試成功。

## 3. Walk-forward 實跑（真實輸出）

設定：FIXED 權重（LLY 0.6 / 0700 0.4），參數軸
`drift_threshold: 0.0, 0.02`，train 60 / test 20 / step 20，
`min_train_sessions=60`、`min_test_sessions=20`。
資料集：測試用合成價格（`tests/fixtures/backtesting.py`）。

| Fold | 訓練窗 | 測試窗 | 選中參數 | IS Sharpe | OOS Sharpe | OOS−IS |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 2025-01-06 → 2025-03-28 | 2025-03-31 → 2025-04-28 | `drift_threshold=0.02` | 40.895 | 34.194 | −6.701 |
| 2 | 2025-02-03 → 2025-04-28 | 2025-04-29 → 2025-05-26 | `drift_threshold=0.02` | 53.535 | 29.882 | −23.653 |
| 3 | 2025-03-03 → 2025-05-26 | 2025-05-27 → 2025-06-23 | `drift_threshold=0.02` | 53.686 | 29.317 | −24.369 |
| 4 | 2025-03-31 → 2025-06-23 | 2025-06-24 → 2025-07-21 | `drift_threshold=0.0` | 46.216 | 27.520 | −18.695 |
| 5 | 2025-04-29 → 2025-07-21 | 2025-07-22 → 2025-08-18 | `drift_threshold=0.0` | 43.455 | 30.405 | −13.050 |

摘要：5 個 fold 全部 `completed`、0 失敗；OOS Sharpe 平均 30.264、中位數 29.882；
OOS−IS 平均 17.294；正報酬 OOS 比例 1.0；訓練變體合計 10；覆蓋率最低 1.0；
警告：`部分 fold 的測試樣本少於 30 個交易日`。

## 4. 統計

每個 fold 的 OOS 只有 19 個日報酬觀測（< 30），因此全部標記
`insufficient_sample`，不宣稱顯著：

| Fold | n | 平均日報酬 | p 值 | BH 校正後 | 備註 | 種子 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 19 | 0.4847% | — | — | `insufficient_sample` | 20260101 |
| 2 | 19 | 0.3956% | — | — | `insufficient_sample` | 20260101 |
| 3 | 19 | 0.3747% | — | — | `insufficient_sample` | 20260101 |
| 4 | 19 | 0.3432% | — | — | `insufficient_sample` | 20260101 |
| 5 | 19 | 0.3169% | — | — | `insufficient_sample` | 20260101 |

方法（寫入 `significance_json`）：iid bootstrap 10,000 次平均日報酬 95% 信賴區間；
符號翻轉置換 10,000 次雙尾 p 值；Benjamini–Hochberg q = 0.05 逐 fold 校正
（`trials` = 訓練變體總數 10）。樣本不足時不計算 p 值，也不進 BH。

單元測試另外驗證：同種子可重現、不同種子不同、p 值方向正確、
BH 單調且保留 `None`、`insufficient_sample` 門檻、`_significance` 的觀測數
（9 點曲線 → 8 個報酬）。

## 5. 穩健性（讀取 G3，未重跑）

`sensitivity_report(experiment_id)` 讀 `experiment_results()`，每組變體取
`selection_metric` 計算 min／max／std、前 25% 比例、±1 格鄰居一致性
（最佳值 20% 內），變體少於 2 直接報錯；測試以 patch 的實驗結果驗證
（例如 min 0.0、max 1.0、std 0.443、前 25% = 0.25、鄰居 ≥ 0.25）。
本批未對生產資料庫的既有實驗重跑，G3 的 3 組實驗結果仍可讀。

## 6. 驗證與不變量

- `python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py` → 0
- `python -m unittest discover -s tests -t .` → **`Ran 1847 tests in 325.485s OK`**
- `git diff --check` → 0
- 生產資料庫雜湊：`1558619497…45a01d5`，測試前後相同；
  `strategy_backtest_runs` 仍為 20 筆、`strategy_definitions` 仍為 0 筆，
  未建立 `validation_*` 資料列（測試全部使用暫存資料庫）
- 引擎、成本、匯率、成交、`data_fingerprint`、`run_id`、
  `FINGERPRINT_SCHEMA_VERSION`（4）未改；Migration 001–010 未改

## 7. 截圖

- `docs/development/g_evidence/G4/validation_setup.png`：5 個 fold 的預覽表
  （train/test 日期），尚未寫入資料庫
- `docs/development/g_evidence/G4/validation_folds.png`：執行後的 fold 結果
  （選中參數、IS/OOS Sharpe、差距、狀態）
- `docs/development/g_evidence/G4/validation_significance.png`：顯著性分頁
  （n、平均、p、BH、備註），本批 5 個 fold 皆 `insufficient_sample`

截圖由 `scripts/g4_gui_demo.py` 以真實視窗（`PrintWindow`）產生，
驅動流程為：新增草稿 → 預覽 → 預檢 → 執行（確認對話框以 patch 取代）。

## 8. 測試清單

| 檔案 | 數量 | 結果 |
| --- | --- | --- |
| `tests/test_migration_011.py` | 11 | OK |
| `tests/test_validation_plan.py` | 15 | OK |
| `tests/test_validation_run.py` | 9 | OK |
| `tests/test_validation_stats.py` | 14 | OK |
| `tests/test_gui_validation_window.py` | 12 | OK |
| `tests/test_strategies.py`（新增 2） | 28 | OK |

## 9. 已知限制

1. 統計以 iid 日報酬為前提；bootstrap 只給平均報酬的信賴區間，未處理序列相關。
2. 相鄰 fold 的測試窗不重疊，但可能共用同一段行情，顯著性偏樂觀。
3. 本批 5 個 fold 只有 19 個 OOS 觀測，全部 `insufficient_sample`，
   沒有任何 fold 達到顯著——這是事實，不是缺陷。
4. 靈敏度只讀 G3 的離散格點，未做成本或滑價壓力測試。
5. 沒有平行執行；fold × 變體數量線性成長。
6. OOS 失敗只保留 IS 指標，不重試，也不以 0 報酬代替。
7. 驗證結果尚未進入報告／匯出（留待 G5）。
8. 統計方法未包含 Deflated Sharpe、Reality Check，屬刻意延後。
