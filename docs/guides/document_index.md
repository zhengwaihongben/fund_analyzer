# 文件索引

本目錄是所有文件的入口：使用指南、技術規格、批次實作紀錄、驗收證據與審查紀錄。

所有連結皆為相對於本檔（`docs/guides/document_index.md`）的路徑。

若只想先看一份文件：操作看 [usage.md](usage.md)，簡短總覽看
[README.md](../../README.md)，完整參考看
[README_DETAILED.md](../../README_DETAILED.md)，回測看
[BACKTEST_GUIDE.md](../../BACKTEST_GUIDE.md)，
專案現況與交接看
[fund_analyzer_project_overview.md](../development/fund_analyzer_project_overview.md)。

---

## 使用與操作（`guides/`）

| 文件 | 內容 |
|---|---|
| [usage.md](usage.md) | 操作入口：GUI 快速開始、CLI 摘要、研究包／多組比較／實證迴圈 |
| [qdii_usage.md](qdii_usage.md) | QDII-D1～D5：持倉修訂、strict PIT、資料品質、品質政策、準確度評估、資產類別 |
| [monitor_usage.md](monitor_usage.md) | Monitor-M1／M2／M3／M5：盤後監控、盤中報價、匯率貢獻、快照與事後評估 |
| [troubleshooting.md](troubleshooting.md) | 常見錯誤、資料來源限制、環境問題、日誌檔位置 |

## 變更紀錄

| 文件 | 內容 |
|---|---|
| [../CHANGELOG.md](../CHANGELOG.md) | 使用者可見的功能變更，依日期分節：新增欄位、CLI 參數、行為改變與已知限制 |

## 專案入口（根目錄）

| 文件 | 內容 |
|---|---|
| [../../README.md](../../README.md) / [../../README.zh-TW.md](../../README.zh-TW.md) | 五個模組的簡短概覽（英文／繁體中文） |
| [../../README_DETAILED.md](../../README_DETAILED.md) / [../../README_DETAILED.zh-TW.md](../../README_DETAILED.zh-TW.md) | 完整參考：架構、各模組、設定與實作（英文／繁體中文） |
| [../../BACKTEST_GUIDE.md](../../BACKTEST_GUIDE.md) | 回測引擎、參數、資料覆蓋、補齊流程與已知限制 |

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

## G 階段（研究基礎設施與策略驗證）

規格在 `../technical_specification/G/`，批次證據在 `../development/g_evidence/`。
逐批對照（規格路徑相對 `docs/technical_specification/`；證據路徑相對 `docs/development/`）：

| 批次 | 規格 | 證據 | 審查／交付 |
| --- | --- | --- | --- |
| G0 | `G/01_g0_baseline.md` | `g_evidence/G0_baseline.md` | `review_records/SHA256SUMS_G0` |
| G1 | `G/02_g1_data_management.md` | `g_evidence/G1_data_management.md` | review_artifacts／交付訊息 |
| G2 | `G/03_g2_versioning.md` | `g_evidence/G2_versions.md` | 同上 |
| G3 | `G/04_g3_experiments.md` | `g_evidence/G3_experiments.md` | 同上 |
| G4 | `G/05_g4_validation.md` | `g_evidence/G4_validation.md` | 同上 |
| G5 | `G/06_g5_visualization.md` | `g_evidence/G5_visualization.md` | 同上 |
| G6 | `G/07_g6_research_delivery.md` | `g_evidence/G6_delivery.md` | `review_records/SHA256SUMS_G6` |

批次狀態表見 [`G/README.md`](../technical_specification/G/README.md)；
G 階段交付 manifest 見
[`release_manifest_gstage.md`](../development/release_manifest_gstage.md)。

另有兩份跨批次證據放在同一目錄：
[`g_evidence/P2_data_coverage.md`](../development/g_evidence/P2_data_coverage.md)（P2 資料覆蓋）
與 [`g_evidence/P6_empirical_loop.md`](../development/g_evidence/P6_empirical_loop.md)（P6 實證迴圈）。

## 批次實作紀錄（`../development/`）

### 專案現況、釋出與待辦

| 文件 | 內容 |
|---|---|
| [fund_analyzer_project_overview.md](../development/fund_analyzer_project_overview.md) | 專案整體現況、模組地圖與交接說明 |
| [backlog.md](../development/backlog.md) | 尚未排入批次的待辦與已知限制 |
| [release_manifest_v2.4.0.md](../development/release_manifest_v2.4.0.md) | V2.4.0 釋出清單、測試環境與 digest |
| [release_manifest_gstage.md](../development/release_manifest_gstage.md) | G 階段釋出清單 |
| [v24_acceptance_matrix.md](../development/v24_acceptance_matrix.md) | V2.4 驗收矩陣（各階段逐項狀態） |

### 資料層、新鮮度與資料庫安全

| 文件 | 內容 |
|---|---|
| [data_freshness.md](../development/data_freshness.md) | Phase H：新鮮度狀態與政策、refresh gate/store、provider chain、摘要、CLI 與 GUI 報告 |
| [database_safety.md](../development/database_safety.md) | 正式庫探測、寫入保護、read-only 規則與 schema-12 升級 |
| [incident_20261129_production_db_write.md](../development/incident_20261129_production_db_write.md) | 事故記錄：探測流程誤寫正式資料庫的經過、清理與防護 |
| [stageA_legacy_backfill.md](../development/stageA_legacy_backfill.md) | 舊資料回填與相容處理 |

### 回測

| 文件 | 內容 |
|---|---|
| [backtest_auto_backfill.md](../development/backtest_auto_backfill.md) | 回測前硬性擋下、補齊資料與回測後依缺口補齊 |
| [backtest_data_coverage_fixes.md](../development/backtest_data_coverage_fixes.md) | 基準訊息三態、資料覆蓋檢查與異常摘要 |
| [stageE_bt_matrix.md](../development/stageE_bt_matrix.md) | BT-01…BT-14 回測驗收矩陣 |
| [stageE_coverage.md](../development/stageE_coverage.md)、[stageE_real_smoke.md](../development/stageE_real_smoke.md)、[stageE_synthetic_acceptance.md](../development/stageE_synthetic_acceptance.md)、[stageE_retention_audit.md](../development/stageE_retention_audit.md)、[stageE_working_db_audit.md](../development/stageE_working_db_audit.md) | Stage E 的覆蓋率、真實 smoke、合成驗收、留存與工作庫審計 |

### QDII 估算

| 文件 | 內容 |
|---|---|
| [qdii_d1_holdings.md](../development/qdii_d1_holdings.md) | QDII-D1：持倉來源、同季修訂、revision 與 PIT 語意 |
| [qdii_d2_data_quality.md](../development/qdii_d2_data_quality.md) | QDII-D2：資料品質檢查（provenance、freshness、conflicts）與 reason code |
| [qdii_d3_quality_policy.md](../development/qdii_d3_quality_policy.md) | QDII-D3：估算品質政策、等級與阻擋原因 |
| [qdii_d4_evaluation.md](../development/qdii_d4_evaluation.md) | QDII-D4：對已公布淨值的準確度評估（v1.0） |
| [qdii_d5_asset_classes.md](../development/qdii_d5_asset_classes.md) | QDII-D5：資產類別政策——哪些可估值、哪些保留權重不估值 |

### 盤後監控（Monitor）

| 文件 | 內容 |
|---|---|
| [monitor_m2_market_data.md](../development/monitor_m2_market_data.md) | Monitor-M2：行情資料層（provider registry、ticker mapping、intraday repository、health） |
| [monitor_m3_fx_contribution.md](../development/monitor_m3_fx_contribution.md) | Monitor-M3：匯率貢獻拆解與覆蓋口徑 |
| [monitor_m4_gui.md](../development/monitor_m4_gui.md) | Monitor-M4：盤後監控 GUI 補完 |
| [monitor_m5_snapshot_evaluation.md](../development/monitor_m5_snapshot_evaluation.md) | Monitor-M5：快照存放、快取庫與事後評估口徑 |
| [monitor_m6_multi_market.md](../development/monitor_m6_multi_market.md) | Monitor-M6：多市場擴展（P2／P3）、市場設定檔與逐市場匯率 |

### 驗收、測試與審計

| 文件 | 內容 |
|---|---|
| [qdii_monitor_e2e_acceptance.md](../development/qdii_monitor_e2e_acceptance.md) | QDII／Monitor §20 端到端驗收追蹤矩陣（Q1–Q14、M1–M20） |
| [gui_coverage.md](../development/gui_coverage.md) | Stage E：GUI 模組覆蓋率（第二層，逐模組子行程量測） |
| [test_runner.md](../development/test_runner.md) | 平行測試執行器（一進程一模組）、parity 規則與 GUI 序列化限制 |
| [V2.3_codebase_audit.md](../development/V2.3_codebase_audit.md) | V2.3 開工前的程式與資料審計 |
| [V2.3_historical_data_audit.md](../development/V2.3_historical_data_audit.md) | 歷史資料覆蓋率審計 |
| [V2.3.1_stage1_review_round2.md](../development/V2.3.1_stage1_review_round2.md)、[V2.3.1_stage1_review_excerpts.md](../development/V2.3.1_stage1_review_excerpts.md) | V2.3.1 Stage 1 的審查紀錄 |
| [V2.3.1_stage2_audit.md](../development/V2.3.1_stage2_audit.md) | 匯率階段前的資料審計 |

### 歷史基線（唯讀，勿刪）

| 路徑 | 內容 |
|---|---|
| [stage2.5_acceptance/](../development/stage2.5_acceptance/) | Stage 2.5 驗收時保存的 QDII 估算 JSON |
| [v2.2.3_baseline/](../development/v2.2.3_baseline/) | V2.2.3 基線：CLI 輸出、測試結果、資料庫備份與當次的 `000369` 產出快照 |

## 驗收證據

| 路徑 | 內容 |
|---|---|
| [v24_evidence/](../development/v24_evidence/) | V2.4 驗收證據，一批次一 markdown：`A-*`、`B-*`、`C-*`、`D-*`、`E-*`（含桌面驅動截圖與 driver JSON）與 Stage F 的 `F1-1`…`F1-5`、`F2`…`F7`；截圖在同名子目錄（`E-01`…`E-10`、`F1-4`、`F4`…`F7`） |
| [g_evidence/](../development/g_evidence/) | G0–G6、P2、P6 的批次證據；G1、G2、G3、G4、G5、G6 的截圖與 `G6/sample_bundle/` 範例研究包 |

## 審查紀錄（`../development/review_records/`）

各批次交付包的 `SHA256SUMS_*.txt`、`README_F*.txt` 與 `CHANGES_F1-3C.diff`。
**勿刪除**：這些是歷史紀錄，說明哪個 ZIP digest 被交付／接受。

## 其他

* `architecture/` 目前只有佔位檔（`.gitkeep`）。架構說明暫以
  [11_v24_gui_integration.md](../technical_specification/V2/11_v24_gui_integration.md)
  與 [fund_analyzer_project_overview.md](../development/fund_analyzer_project_overview.md)
  為準。
* [g0_cleanup_elevated.cmd](g0_cleanup_elevated.cmd) 是 G0 時期清不掉
  `_tmp/` 時用的提權清理腳本，屬一次性工具；內容含本機絕對路徑，換機器要改。
* 根目錄的 `*.log`（`fund_analyzer.log`、`crash.log`、`fatal.log`、
  `launch_stdout.log` 等）是執行期產物，已在 `.gitignore` 內，不屬文件。
