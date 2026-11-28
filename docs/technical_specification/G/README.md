# G 階段（研究基礎設施與策略驗證）說明書

本目錄保存 G 階段的技術規格。G 階段的目標是把 Fund Analyzer 從「能跑回測」
推進到「資料可信、實驗可重現、結果可驗證」，P0 的企業級功能開發告一段落。
計畫原文：`fund_analyzer_G_stage_development_plan.md`（G0–G5）；G6 由 2026-11-28 的審查追加，範圍見本目錄 `07_g6_research_delivery.md`。

## 批次與推進規則

| 批次 | 範圍 | 狀態 |
|---|---|---|
| G0 | 文件凍結與基線（本目錄 `01_g0_baseline.md`） | 已建立 |
| G1 | 資料管理（覆蓋率清冊、缺口偵測、補齊 SOP）（本目錄 `02_g1_data_management.md`） | 已接受（2026-11-27） |
| G2 | 策略版本與執行環境快照（本目錄 `03_g2_versioning.md`） | 已接受（2026-11-27） |
| G3 | 研究與實驗框架（參數掃描；本目錄 `04_g3_experiments.md`） | 已接受（2026-11-27） |
| G4 | 策略驗證（資料完整性、統計顯著性、穩健性；本目錄 `05_g4_validation.md`） | 已接受（2026-11-28） |
| G5 | 研究視覺化與研究報告（本目錄 `06_g5_visualization.md`） | 已接受（2026-11-28） |
| G6 | 研究交付與唯讀硬化（本目錄 `07_g6_research_delivery.md`） | 已接受（2026-11-28） |

**推進規則**（計畫 §2.3、§13）：

1. 一個批次一次交付：先寫本目錄的規格，再寫程式與測試，最後附證據
   （`docs/development/g_evidence/`）與可重現的交付包。
2. 批次的驗收項目全部通過後才開始下一批；未通過的項目要列出原因與改法。
3. 研究功能（G2–G5）不得反向影響核心回測：不得改動 `fa/backtesting/` 的
   計算語意、`data_fingerprint`、`run_id` 或既有 `run` 資料。
4. 任何統計結論都要有「資料從哪來、用哪些樣本、如何避免前視」的說明。

G6 的審查修正已於 2026-11-28 完成並驗證（P1：`--to` 只接受最新 schema；P3-1：manifest `schema_version` 型別錯誤改拋 `BundleIntegrityError`；P3-2：升級備份限制寫入規格；P3-3：A12 的 skip 來源說明），逐條證據見 `docs/development/g_evidence/G6_delivery.md` §9。

## 文件清單

| 文件 | 內容 |
|---|---|
| [01_g0_baseline.md](01_g0_baseline.md) | G0：環境、測試與資料基線，以及缺口偵測實驗 |
| [02_g1_data_management.md](02_g1_data_management.md) | G1：覆蓋率清冊、缺口偵測、補齊 SOP、更新紀錄 |
| [03_g2_versioning.md](03_g2_versioning.md) | G2：策略版本與執行環境快照 |
| [04_g3_experiments.md](04_g3_experiments.md) | G3：參數掃描實驗框架 |
| [05_g4_validation.md](05_g4_validation.md) | G4：walk-forward、顯著性、穩健性 |
| [06_g5_visualization.md](06_g5_visualization.md) | G5：研究視覺化與研究報告 |
| [07_g6_research_delivery.md](07_g6_research_delivery.md) | G6：研究交付與唯讀硬化（本批） |

批次證據：`docs/development/g_evidence/G*_*.md`。

## 與既有文件的關係

* 資料庫結構與遷移規則仍以 `docs/technical_specification/V2/04_database_schema.md` 為準；
  G 階段新增的遷移會同步更新該文件。
* 回測引擎的計算語意仍以 `V2/10_v232_backtest_engine.md` 為準，G 階段不改變它。
* 既有 Stage F 的證據（`docs/development/v24_evidence/`）保留不動。
