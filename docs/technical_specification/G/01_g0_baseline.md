# G0 文件凍結與基線

**狀態：已建立（2026-11-27）**
**對應計畫：** `fund_analyzer_G_stage_development_plan.md` §9 G0
**證據：** `docs/development/g_evidence/G0_baseline.md`

## 1. 目標與非目標

目標：在開始任何新功能之前，把**環境、測試與資料**的現況固定成可對照的基線，
並把文件整理到「任何人只讀文件就知道系統現況」。

非目標（本批不做）：

* 不修復任何資料缺口、不下載任何資料、不改動 `fa/` 內的回測或資料程式。
* 不改動資料庫 schema、`data_fingerprint`、`run_id` 或既有 run。
* 不新增 GUI 功能。

## 2. 交付項目

### G0-1 環境與測試基線

以 `requirements.txt` 的 Python 3.10.9 環境記錄版本；`compileall` 與
`python -m unittest discover -s tests -t .` 必須全綠，測試數量寫入證據文件。
之後每一批都要在同一環境跑同一條指令，數量與結果寫進該批證據。

### G0-2 文件整理與凍結

* 讀者導向的目錄：`docs/guides/`（使用說明、疑難排解、**文件索引**）。
* 規格：`docs/technical_specification/{V2,G}/`。
* 開發紀錄與證據：`docs/development/`、`docs/development/v24_evidence/`、
  `docs/development/g_evidence/`、`docs/development/review_records/`。
* 所有 Markdown 相對連結必須指向存在的檔案（以腳本檢查，連結數寫入證據）。
* 文件只描述**實際存在**的功能；未實作的計畫項目一律標「未開始」。

### G0-3 資料基線

以唯讀連線（`mode=ro`）輸出並記錄：

* 資料庫大小、`PRAGMA integrity_check`、`schema_version`、表清單。
* 每個價格代碼的列數、起訖日期、`available_at` 與 `availability_source` 完整度。
* 每個匯率幣別的列數與起訖日期。
* 研究資料（run / equity / trades / quality / strategy_definitions）的列數。
* 對現有 run 的品質評分做一次統計（哪幾筆不合格、缺口型態）。

### G0-4 缺口偵測實驗

用**實驗**回答「缺口到底是哪一種」：

* 價格：以交易日曆為分母，比較 Yahoo 日線與資料庫 → 判斷是交易日中間斷點、
  起點不足、還是最後一日未更新。
* 匯率：以美股交易日為分母，比較 Yahoo 匯率與資料庫 → 判斷是「資料源沒有」還是「沒下載」。
* 結論寫進證據，作為 G1「缺口偵測」的輸入（G1 規格依此決定偵測粒度）。

實驗腳本保留在 `scripts/audit_data_coverage.py` 與 `scripts/audit_price_completeness.py`
（唯讀；後者會連網抓取對照資料，不寫資料庫）。

## 3. 驗收標準

| 編號 | 項目 | 通過條件 |
|---|---|---|
| G0-A01 | 測試基線 | `compileall` 0；unittest 全綠，數量與時間寫入證據 |
| G0-A02 | 文件結構 | `docs/guides/document_index.md` 存在且連結 0 破損 |
| G0-A03 | 引用同步 | `README.md`、`BACKTEST_GUIDE.md`、打包腳本不再引用舊路徑 |
| G0-A04 | 資料基線 | 證據含 §2 G0-3 的全部欄位，且與 `scripts/audit_data_coverage.py` 輸出一致 |
| G0-A05 | 缺口實驗 | 價格涵蓋資料庫全部代碼（目前 11 個）的比較表；匯率涵蓋資料庫全部幣別（目前 3 個：USD / GBP / CHF）；兩者都要得出缺口型態結論 |
| G0-A06 | 不動程式 | `git diff` 不含 `fa/`、`tests/`、schema 變更 |

## 4. 已知限制（不阻擋 G0 通過，但必須記錄）

* 部分空快取目錄（`_tmp/`、`_pytmp/`、`.pytest_cache/`、`pytest-cache-files-*`）帶有
  繼承的 `Everyone (DENY)` ACL，一般權限刪不掉；提供
  `docs/guides/g0_cleanup_elevated.cmd` 讓使用者以管理員執行。
* 根目錄三個 log 檔被其他行程持有，需在 GUI 完全關閉後刪除。
* 價格只可追溯到 2024-11-18（LLY/JNJ/MRK/.NDX 到 2023-11-27）。
* 舊快速刷新路徑留下的 73 列 `unknown` 價格仍是資料品質負債，交由 G1 決定處理方式。
