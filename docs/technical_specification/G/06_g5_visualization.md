# G5 研究視覺化規格（已實作）

- 版本：G5（2026-11-28）
- 前置：G4 已 PASS（`Ran 1852 tests in 341.135s OK`，ZIP `18e0f90e…c0340b`）
- 狀態：**已接受（2026-11-28）**。本文件描述已實作的模組、契約與驗收條件。

## 1. 範圍與不變式

G5 只做「已保存資料的呈現」，不做任何回測或統計重算。

不變式（違反即視為缺陷）：

1. 不新增 Migration；schema 維持 11。
2. 不修改 `fa/backtesting/**`、既有 migration 本體、既有 run 資料。
3. 不重算任何指標：圖表與報告的每個數字都必須能追到 `BacktestRun.metrics`、`fold.is_metrics/oos_metrics`、`significance_json`、`validation_summary` 或 `experiment_results`。
4. 無新依賴；圖表只用 Tk Canvas。
5. 不做跨幣種比較（D-G11）；遇到不同 `base_currency` 直接報錯，不換算。
6. 缺值一律顯示 `—`，不補 0、不前向填補。
7. 報告與圖表不宣稱「最佳策略」、不給投資建議。

## 2. 模組邊界

| 模組 | 職責 | 禁止 |
|---|---|---|
| `fa/reporting/research_charts.py` | 純函式：把服務層資料轉成座標／曲線／表格序列 | 讀 DB、Tk、重算指標 |
| `fa/reporting/research_report.py` | 純函式：把同一批資料轉成 Markdown（十段） | 讀 DB、Tk、重算指標 |
| `fa/application/research_reports.py` | 讀 DB（單一 Repository，`finally` 關閉）、寫檔 | 寫 DB、重算指標 |
| `fa/gui/research_canvas.py` | 把序列畫到 Canvas | 讀 DB、商業邏輯 |
| `fa/gui/{experiment,validation,run_comparison}_window.py` | 分頁與按鈕、狀態列訊息 | 直接 import `Repository`/`sqlite3` |

## 3. 圖表契約（`research_charts`）

資料類別：

- `ScatterPoint(variant_no, x, y, status, quality, label)`
- `ScatterSeries(axis, metric, points, failed_count, missing_count)`
- `HeatmapCell(x, y, value, status, quality, variants, failed_count, missing_count)`：同一格混有失敗／缺值時，`value` 仍為已完成值的平均，但 `failed_count`／`missing_count` 必須大於 0，GUI 以紅點與「N 失敗／M 缺值」標示。
- `HeatmapGrid(x_axis, y_axis, metric, cells, x_values, y_values, x_labels, y_labels)`
- `FoldBar(fold_no, train_start, train_end, test_start, test_end, status, selected_params, is_value, oos_value, quality)`
- `TimelineSeries(folds, metric)`
- `ComparisonCurve(label, sessions, left, right, unit)`

函式：

- `experiment_scatter(results, *, axis, metric)`：`failed_count` = status `failed`；`missing_count` = status 屬 `completed/reused` 但該指標缺值。兩者都不從點集合移除。
- `experiment_heatmap(results, *, x_axis, y_axis, metric)`：只接受恰好兩個軸；同軸、未知軸、超過兩軸都 raise。同一格的數個變體取已完成值的平均，`variants` 保留全部變體編號。類別軸以 `x_labels`/`y_labels` 保留原文（例如 `daily`/`weekly`）。
- `fold_timeline(folds)`：依 `fold_no` 排序；`train_end >= test_start` raise 「fold N 的訓練窗重疊測試窗」。
- `fold_is_oos(folds, *, metric="sharpe")`：缺值保持 `None`（圖上以虛線短柱表示）。
- `comparison_curves(left_run, right_run)`：只取共同交易日；權益重設為 100；回撤 = `value/peak − 1`。不同幣種 → 「不支援跨幣種比較（D-G11）」；無共同交易日 → 「兩個 run 沒有共同交易日」；起始權益 ≤ 0 → 「起始權益不是正數，無法正規化」。不同 benchmark 只記 warning。
- `rolling_curve(run, *, window, metric)`：只支援 20/60；資料少於 `window+1` 回空曲線；無風險利率時用 0.02（讀 `spec_json["runtime"]["risk_free_rate"]`）。

## 4. 報告契約（`research_report`）

十段固定順序：Research Objective、Experiment/Validation Definition、Strategy Versions、Runtime Snapshots、Data Coverage、Parameter Space、Run Results、Sensitivity Analysis、Walk-Forward Results、Limitations and Warnings。

每段固定三小節：`原始結果`／`研究彙總`／`文字解讀`；該段沒有資料時寫「本實驗未提供此段資料。」。失敗與 reused 變體必須出現在表格；樣本不足的 fold 必須在文字解讀與限制段各出現一次；輸出固定以 `\n` 結尾、不得含 `\r\n`；相同輸入必須位元組相同。

## 5. 匯出契約（`application/research_reports`）

- `export_experiment_report(experiment_id, *, repository_path=None, target_dir=None) -> Path`
- `export_validation_report(study_id, *, repository_path=None, target_dir=None, include_sensitivity=True, sensitivity_experiment_id=None) -> Path`

## 5.1 唯讀契約（B1）

檢視與匯出只准讀，不准升級或寫入：

- 連線一律 `sqlite3.connect("file:…?mode=ro", uri=True)`（OS 層唯讀；路徑經 `urllib.parse.quote`，WAL 無法建立 `-shm` 時退回 `mode=ro&immutable=1`），並以 `PRAGMA query_only = ON` 作第二道防線（`fa/data/database/connection.py::connect(read_only=True)`），不呼叫 `initialise()`。
- schema 低於目前版本時拋 `DatabaseUpgradeRequired`（「此資料庫尚未升級…」），不自動遷移。
- `repository_path` 必須由呼叫端提供；`None` 直接報錯（`compare_backtest_runs` 的 `ValueError`、匯出的 `ResearchReportError`、GUI 的「需要明確的資料庫路徑」），不得 fallback 到正式資料庫。
- 比較視窗、曲線資料與報告匯出都在單一唯讀 `Repository` 上完成，`finally` 關閉。
- 敏感度只接受明確的 `sensitivity_experiment_id`；未提供時報告寫「未連結敏感度實驗。」，不以 `base_strategy_id` 猜測。

輸出路徑 `output/research/<experiment|study>_<id>.md`，UTF-8 + CRLF。開啟一個 Repository，`finally` 關閉；不寫任何 DB。

## 6. GUI 契約

- 實驗視窗：`結果`／`視覺化`／`敏感度` 三個分頁。視覺化顯示失敗／缺值計數；敏感度在只有單軸時顯示「需要兩個參數軸才能畫熱圖；目前只有單軸。」並清空熱圖，不丟例外。
- 驗證視窗：新增 `Walk-Forward` 分頁（fold 時間軸、IS/OOS 對照、每 fold 穩定性與品質；只讀 `fold_results`/`validation_summary`）。
- 比較視窗：新增 `曲線比較`（權益＝100、回撤、滾動 20/60）與 `風險成本`（八個固定列，缺值顯示 `—`，不重算）。
- 圖表一律在主執行緒繪製（無 worker）；匯出同步執行並在狀態列顯示路徑；例外只寫狀態列，不顯示 traceback。

## 7. 測試

| 檔案 | 數量 | 內容 |
|---|---|---|
| `tests/test_research_charts.py` | 23 | 散點失敗/缺值、熱圖軸限制與格聚合、時間軸重疊、IS/OOS 缺值、比較前置條件、滾動窗口、格式化 |
| `tests/test_research_report.py` | 14 | 十段與三段切分、缺段文字、失敗變體保留、顯著性方法/種子、insufficient_sample、位元組穩定 |
| `tests/test_gui_research_views.py` | 13 | 三個視窗分頁、canvas 項目數、單軸提示、walk_text、八列風險表、匯入邊界 |

## 8. 驗收（G5-A01…A14）

| 編號 | 條件 | 證據 |
|---|---|---|
| A01 | 無新 Migration、schema 11 | `test_migration_011`、DB 檢查 |
| A02 | Dashboard 計數與 `experiment_results` 一致 | `test_research_charts.ScatterTests` |
| A03 | 散點保留失敗與缺值並顯示計數 | `test_visualisation_draws_and_reports_counts` |
| A04 | 熱圖僅兩軸、缺格可見 | `HeatmapTests`、`test_two_axes_draw_scatter_and_heatmap` |
| A05 | fold 時間軸與 fold 日期一致且不重疊 | `FoldTimelineTests` |
| A06 | IS/OOS 分離並有摘要 | `ValidationReportTests.test_fold_table_separates_is_and_oos` |
| A07 | 每 fold 穩定性與品質 | `test_folds_draw_a_timeline_and_is_oos_bars` |
| A08 | 比較拒絕跨幣種、空交集報錯、benchmark 差異警示 | `ComparisonTests` |
| A09 | 權益/回撤/滾動只由已存權益推導、缺口不補 | `ComparisonTests`、`RollingTests` |
| A10 | 報告十段且含失敗與 reused | `ExperimentReportTests` |
| A11 | 報告三段切分、無投資建議 | `test_each_section_has_three_parts`、`test_no_advice_or_best_claim` |
| A12 | 圖表與報告只經唯讀連線讀取 | `tests/test_g5_readonly.py`：不寫入、不遷移、schema 不足直接拒絕 |
| A13 | GUI 不直接觸及 Repository/sqlite3 | `ImportGuardTests` |
| A14 | 全套測試、compileall、diff check、ZIP 與 SHA | 交付記錄 |

## 9. 已知限制

1. 只畫已保存資料；沒有保存的指標不會被重算或補值。
2. 熱圖以格內平均呈現，不呈現離散程度。
3. 滾動統計只用日報酬，不含交易成本明細。
4. 視覺化為 Canvas 靜態圖，沒有互動縮放。
5. 類別軸以文字標籤顯示，數值軸按數值排序。
6. p 值與 BH 校正沿用 G4 的保存值，G5 不重新檢定。
