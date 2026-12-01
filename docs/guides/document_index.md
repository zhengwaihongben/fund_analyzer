# 文件索引

本目錄是所有文件的入口：使用指南、技術規格、開發紀錄與驗收證據。
專案總覽見根目錄的 [README](../../README.md)，回測操作見
[BACKTEST_GUIDE.md](../../BACKTEST_GUIDE.md)。

所有連結皆為相對於本檔（`docs/guides/document_index.md`）的路徑。

## 使用與操作（`guides/`）

| 文件 | 內容 |
|---|---|
| [usage.md](usage.md) | 操作入口：GUI 快速開始、CLI 摘要、研究包／多組比較／實證迴圈 |
| [qdii_usage.md](qdii_usage.md) | QDII-D1～D5：持倉修訂、strict PIT、資料品質、品質政策、準確度評估、資產類別 |
| [monitor_usage.md](monitor_usage.md) | Monitor-M1／M2／M3／M5：盤後監控、盤中報價、匯率貢獻、快照與事後評估 |
| [troubleshooting.md](troubleshooting.md) | 常見錯誤、資料來源限制、環境問題 |
| [../../README.md](../../README.md) | 專案總覽、安裝、架構摘要、測試現況 |
| [../../BACKTEST_GUIDE.md](../../BACKTEST_GUIDE.md) | 回測引擎、資料覆蓋、補齊流程與已知限制 |

## 技術規格（`../technical_specification/V2/`）

| 文件 | 內容 |
|---|---|
| [00_overview.md](../technical_specification/V2/00_overview.md) | V2 資產模型與整體目標 |
| [01_asset_data_models.md](../technical_specification/V2/01_asset_data_models.md) | 資產、持倉、行情資料模型 |
| [02_return_calculation.md](../technical_specification/V2/02_return_calculation.md) | 各資產類別報酬公式（股、ETF、債、現金、外匯） |
| [03_market_calendar_and_alignment.md](../technical_specification/V2/03_market_calendar_and_alignment.md) | 交易日曆與跨市場對齊規則 |
| [04_database_schema.md](../technical_specification/V2/04_database_schema.md) | SQLite 結構、遷移規則、各版本欄位 |
| [05_module_interfaces.md](../technical_specification/V2/05_module_interfaces.md) | 模組邊界與公開介面 |
| [06_testing_and_acceptance.md](../technical_specification/V2/06_testing_and_acceptance.md) | 測試標準與驗收門檻 |
| [07_development_roadmap.md](../technical_specification/V2/07_development_roadmap.md) | V2.3–V2.4 的批次與階段規劃 |
| [08_v231_data_foundation.md](../technical_specification/V2/08_v231_data_foundation.md) | V2.3.1 時間模型與資料基礎（Stage 1–5） |
| [09_v231_stage2_fx_pipeline.md](../technical_specification/V2/09_v231_stage2_fx_pipeline.md) | 匯率管線與 PIT 匯率 |
| [10_v232_backtest_engine.md](../technical_specification/V2/10_v232_backtest_engine.md) | 回測引擎、成本、指標、指紋與持久化 |
| [11_v24_gui_integration.md](../technical_specification/V2/11_v24_gui_integration.md) | V2.4 GUI 整合、worker 邊界與驗收矩陣 |
| [12_f1_momentum_engine_guard.md](../technical_specification/V2/12_f1_momentum_engine_guard.md) | F1 動能暖機期與引擎前置檢查 |

## 開發紀錄（`../development/`）

| 文件 | 內容 |
|---|---|
| [fund_analyzer_project_overview.md](../development/fund_analyzer_project_overview.md) | 專案整體現況與模組地圖 |
| [backlog.md](../development/backlog.md) | 尚未排入批次的待辦與已知限制 |
| [release_manifest_v2.4.0.md](../development/release_manifest_v2.4.0.md) | V2.4.0 釋出清單與 digest |
| [V2.3_codebase_audit.md](../development/V2.3_codebase_audit.md) | V2.3 開工前的程式與資料審計 |
| [V2.3_historical_data_audit.md](../development/V2.3_historical_data_audit.md) | 歷史資料覆蓋率審計 |
| [V2.3.1_stage1_review_round2.md](../development/V2.3.1_stage1_review_round2.md)、[V2.3.1_stage1_review_excerpts.md](../development/V2.3.1_stage1_review_excerpts.md) | V2.3.1 Stage 1 的審查紀錄 |
| [V2.3.1_stage2_audit.md](../development/V2.3.1_stage2_audit.md) | 匯率階段前的資料審計 |
| [stageA_legacy_backfill.md](../development/stageA_legacy_backfill.md) | 舊資料回填與相容處理 |
| [stageE_coverage.md](../development/stageE_coverage.md)、[stageE_bt_matrix.md](../development/stageE_bt_matrix.md)、[stageE_real_smoke.md](../development/stageE_real_smoke.md)、[stageE_retention_audit.md](../development/stageE_retention_audit.md)、[stageE_synthetic_acceptance.md](../development/stageE_synthetic_acceptance.md)、[stageE_working_db_audit.md](../development/stageE_working_db_audit.md) | Stage E 的覆蓋率、驗收矩陣、真實 smoke、留存與資料庫審計 |
| [backtest_auto_backfill.md](../development/backtest_auto_backfill.md) | 回測前硬性擋下、補齊資料與回測後依缺口補齊 |
| [backtest_data_coverage_fixes.md](../development/backtest_data_coverage_fixes.md) | 基準訊息三態、資料覆蓋檢查與異常摘要 |
| [data_freshness.md](../development/data_freshness.md) | Phase H：新鮮度狀態與政策、refresh gate/store、provider chain、摘要、CLI 與 GUI 報告 |
| [review_records/](../development/review_records/) | 各批次交付包的 SHA-256、README 與 F1-3C 的完整 diff |
| [v24_acceptance_matrix.md](../development/v24_acceptance_matrix.md) | V2.4 驗收矩陣（各階段逐項狀態） |

## 驗收證據（`../development/v24_evidence/`）

每個批次一個 markdown，圖檔在同名子目錄：

* V2.4 階段：`A-*`、`B-*`、`C-*`、`D-*`、`E-*`（含桌面驅動截圖與 driver JSON）。
* Stage F 批次：`F1-1`…`F1-5`、`F2`、`F3`、`F4`、`F5`、`F6`、`F7`
  （各自的設計、測試清單、驗證行、限制與交付紀錄）。
* 截圖子目錄：`E-01`…`E-10`、`F1-4`、`F4`、`F5`、`F6`、`F7`。

## G 階段文件（`../technical_specification/G/`、`../development/g_evidence/`）

G 階段（研究基礎設施與策略驗證）的文件與證據隨批次增加，規格在
`../technical_specification/G/`，批次證據在 `../development/g_evidence/`。
逐批對照（規格路徑相對 `docs/technical_specification/`；證據路徑相對 `docs/development/`）：

| 批次 | 規格 | 證據 | 審查/交付 |
| --- | --- | --- | --- |
| G0 | `G/01_g0_baseline.md` | `g_evidence/G0_baseline.md` | `review_records/SHA256SUMS_G0` |
| G1 | `G/02_g1_data_management.md` | `g_evidence/G1_data_management.md` | `review_artifacts`/交付訊息 |
| G2 | `G/03_g2_versioning.md` | `g_evidence/G2_versions.md` | 同上 |
| G3 | `G/04_g3_experiments.md` | `g_evidence/G3_experiments.md` | 同上 |
| G4 | `G/05_g4_validation.md` | `g_evidence/G4_validation.md` | 同上 |
| G5 | `G/06_g5_visualization.md` | `g_evidence/G5_visualization.md` | 同上 |
| G6 | `G/07_g6_research_delivery.md` | `g_evidence/G6_delivery.md` | `review_records/SHA256SUMS_G6` |

批次狀態表見 [`G/README.md`](../technical_specification/G/README.md)；
G 階段計畫原文見 `fund_analyzer_G_stage_development_plan.md`；
G 階段交付 manifest 見 [`release_manifest_gstage.md`](../development/release_manifest_gstage.md)。

## 其他

* `architecture/` 目前只有佔位檔，架構說明暫以
  [11_v24_gui_integration.md](../technical_specification/V2/11_v24_gui_integration.md)
  與 [fund_analyzer_project_overview.md](../development/fund_analyzer_project_overview.md)
  為準。
* [review_records/](../development/review_records/) 保存各批次交付包的
  `SHA256SUMS_*.txt`、`README_F*.txt` 與 `CHANGES_F1-3C.diff`；這些是歷史
  紀錄（哪個 ZIP digest 被交付／接受），請勿刪除。
