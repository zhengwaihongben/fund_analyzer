# G5 證據：研究視覺化與研究報告

- 批次：G5（研究視覺化）
- 規格：`docs/technical_specification/G/06_g5_visualization.md`
- 環境：Windows 11、Python 3.10.9、Tk 8.6；無新增相依套件（圖表只用 Tk Canvas）
- 資料來源：測試與截圖都使用暫存資料庫（`tests/fixtures/backtesting.build_store`）。
  **正式資料庫 `data/database/fund_analyzer.db` 曾被本批的一次誤開升級到 schema 11**
  （見 §7.1）；檢視路徑已在 B1 修正為真正的唯讀連線，之後不再寫入或遷移。
- 狀態：已接受（2026-11-28）（B1/P2 修正後）。

## 1. 本批新增與修改

| 檔案 | 內容 |
|---|---|
| `fa/reporting/research_charts.py` | 純圖表資料層：`experiment_scatter`、`experiment_heatmap`、`fold_timeline`、`fold_is_oos`、`comparison_curves`、`rolling_curve`、`format_value` |
| `fa/reporting/research_report.py` | 十段式 Markdown 報告（實驗與驗證各一）：`render_experiment_report`、`render_validation_report` |
| `fa/application/research_reports.py` | 匯出委派：`export_experiment_report`、`export_validation_report`，輸出 `output/research/*.md`（UTF-8 + CRLF） |
| `fa/gui/research_canvas.py` | Canvas 繪圖：散佈圖、熱圖、fold 時軸、IS/OOS 柱、曲線（左／右） |
| `fa/gui/experiment_window.py` | 新增「視覺化」「敏感度」分頁與「匯出研究報告」 |
| `fa/gui/validation_window.py` | 新增「Walk-Forward」分頁（時間軸、IS/OOS、逐 fold 穩定度）與匯出 |
| `fa/gui/run_comparison_window.py` | 新增「曲線比較」「風險成本」分頁 |
| `tests/test_research_charts.py` | 23 個測試 |
| `tests/test_research_report.py` | 14 個測試 |
| `tests/test_gui_research_views.py` | 13 個測試 |
| `scripts/g5_gui_demo.py` | 產生本文件的 5 張截圖 |
| `fa/data/database/connection.py` | `connect(..., read_only=True)`：`mode=ro` + `PRAGMA query_only`、不執行遷移、schema 不足時拋 `DatabaseUpgradeRequired` |
| `fa/data/database/repository.py` | `Repository(..., read_only=True)` |
| `fa/application/reporting.py`、`fa/application/backtesting.py` | 比較與 `load_run` 的唯讀路徑；缺路徑直接報錯 |
| `fa/application/experiments.py`、`validation.py`、`strategies.py` | 讀取函式接受 `read_only` 並往下傳遞 |
| `tests/test_g5_readonly.py` | 11 個唯讀契約測試（含 OS 層唯讀檔案） |

### 1.1 唯讀契約（B1 修正）

- 檢視路徑（比較視窗、曲線資料、研究報告匯出）一律用真正的唯讀 URI
  `sqlite3.connect("file:…?mode=ro", uri=True)`（路徑經 `urllib.parse.quote`；
  WAL 資料庫若無法建立 `-shm`，退回 `mode=ro&immutable=1`），不執行
  `initialise()`，不會新增表或欄位；`PRAGMA query_only` 只作第二道防線。
- schema 低於目前版本時直接拒絕（「此資料庫尚未升級」），不自動遷移。
- `repository_path` 必須由呼叫端明確提供；服務層與匯出收到 `None` 直接報錯，
  不再 fallback 到 `data/database/fund_analyzer.db`。GUI 的 HistoryWindow 由
  `history_window._resolve_path()` 明確指定「預設正式庫」後，再以唯讀方式傳給
  比較視窗（因此仍不會開啟可寫連線）。
- `tests/test_g5_readonly.py`（11 個測試）以 sha256 與列數證明讀取前後檔案不變、
  以 schema 7 的副本證明會被拒絕且檔案未動，並把副本的寫入權限拿掉（OS 層
  唯讀）後仍能讀取、寫入則被 SQLite 拒絕。

## 2. 圖表資料層的行為

- 缺值一律保留 `None`，不補 0；失敗與缺值變體仍會出現在序列中，並以
  `failed_count`／`missing_count` 回報。
- `experiment_heatmap` 只接受兩個參數軸；同軸、未知軸或超過兩軸都拋
  `ValueError`。類別軸（例如 `weekly`）保留文字標籤，數值軸保留數值。
- `fold_timeline` 若 `train_end >= test_start` 直接拋
  `fold N 的訓練窗重疊測試窗`，不畫出重疊的圖。
- `comparison_curves` 只取兩個 run 的共同交易日，權益以第一個共同日 = 100
  正規化；幣別不同時拋 `不支援跨幣種比較（D-G11）`，沒有共同交易日時拋
  `兩個 run 沒有共同交易日`。
- `rolling_curve` 只支援 20／60 個交易日；樣本不足 `window + 1` 時回傳空曲線
  （呼叫端顯示「資料不足」而不是畫出假的點）。

## 3. 報告的十段結構

報告標題依序為 Research Objective、Experiment Definition／Validation
Definition、Strategy Versions、Runtime Snapshots、Data Coverage、Parameter
Space、Run Results、Sensitivity Analysis、Walk-Forward Results、Limitations and
Warnings；每段固定拆成「原始結果／研究彙總／文字解讀」，缺資料時寫
「本實驗未提供此段資料。」。報告結尾固定附上

> 本報告只陳述已保存的數據，不構成投資建議，也不宣稱任何策略「最佳」。

`coverage_ratio` 在報告中的說明是「權益點數／交易日數，不是資料完整度」，
避免與 G1 的資料覆蓋率混淆。

## 4. 實際畫面（暫存資料庫）

| 截圖 | 內容 |
|---|---|
| `G5/g5_experiment_visualisation.png` | 實驗視覺化分頁：2 個變體，scatter 以 drift 門檻為 x 軸 |
| `G5/g5_sensitivity.png` | 敏感度分頁：scatter（39.25–39.28）+ 熱圖（2 格，類別軸 weekly） |
| `G5/g5_walk_forward.png` | Walk-Forward 分頁：4 個 fold 的時間軸、IS/OOS 柱狀、逐 fold 穩定度文字 |
| `G5/g5_curves.png` | 曲線比較分頁：權益（起始 = 100）、回撤、滾動 20 日 |
| `G5/g5_risk.png` | 風險成本分頁：8 個項目，數值只從已保存的 metrics/summary 讀取 |

產生方式：

```
python scripts/g5_gui_demo.py
```

腳本建立暫存資料庫、跑兩個 run、一個 G3 實驗（2 個變體）與一個 G4 研究
（4 個 fold），再以 `PrintWindow` 擷取真實視窗；輸出 `variants 2; folds 4;
saved 5 screenshots`。

## 5. 測試

| 模組 | 測試數 | 內容 |
|---|---|---|
| `tests/test_research_charts.py` | 23 | 散佈圖缺值／失敗計數、熱圖軸限制與缺格、時間軸排序與重疊拒絕、IS/OOS、共同交易日、幣別拒絕、滾動窗口 |
| `tests/test_research_report.py` | 14 | 十段標題、三段拆分、缺資料句、失敗變體保留、IS−OOS、方法與 seed、樣本不足說明、重複輸出位元一致、無投資建議 |
| `tests/test_gui_research_views.py` | 13 | 三個新分頁、Canvas 有內容、單軸提示、Walk-Forward 文字、風險成本 8 列、關閉清理、GUI 不直接匯入 `Repository`／`sqlite3` |

本批修正的實際缺陷（由測試抓出，非測試調整）：

1. `fa/gui/validation_window.py` 使用了未匯入的 `experiment_service`，開啟視窗
   即 `NameError`。
2. `fa/gui/experiment_window.py` 在單軸／空資料時呼叫
   `experiment_heatmap((), x_axis="x", y_axis="y")`，會拋
   `ValueError: 參數空間沒有軸 x`；改為清空畫布並顯示提示。
3. `pct(ratio, 1)` 以位置參數呼叫只接受關鍵字的 `digits`，改為
   `pct(ratio, digits=1)`。
4. 比較視窗的風險表原本只列有值的 7 項，現在固定 8 項，缺值顯示「—」。

## 6. 驗收項目

| 編號 | 項目 | 結果 | 證據 |
|---|---|---|---|
| G5-A01 | 本批不新增 Migration；正式庫目前為 11（一次誤開升級，見 §7.1） | 通過 | 本批 `git diff` 無 `fa/data/database/schema.py`；schema 11 來自 G1–G4 已註冊的遷移被套用 |
| G5-A02 | 實驗頁統計與服務一致 | 通過 | `g5_experiment_visualisation.png`；`test_gui_research_views` |
| G5-A03 | 散佈圖保留失敗／缺值並顯示數量 | 通過 | `test_research_charts.ScatterTests`；GUI 註記「失敗 0／缺值 0」 |
| G5-A04 | 熱圖僅兩軸、缺格可見；同格的失敗不被平均吃掉 | 通過 | `test_research_charts.HeatmapTests`（`failed_count`／`missing_count`）、`test_gui_research_views`（紅點與「N 失敗」）、`g5_sensitivity.png` |
| G5-A05 | fold 時軸與 fold 日期一致且不重疊 | 通過 | `test_research_charts.FoldTimelineTests`；`g5_walk_forward.png` |
| G5-A06 | IS 與 OOS 分開呈現並有彙總 | 通過 | `fold_is_oos`；Walk-Forward 的「IS−OOS」欄與文字 |
| G5-A07 | 逐 fold 穩定度與品質 | 通過 | `g5_walk_forward.png` 下方逐 fold 文字 |
| G5-A08 | 跨幣別拒絕、無共同交易日報錯、基準不同警告 | 通過 | `test_research_charts.ComparisonTests` |
| G5-A09 | 權益／回撤／滾動只由已保存權益計算，缺口不補 | 通過 | `comparison_curves`、`rolling_curve`；`test_research_charts.RollingTests` |
| G5-A10 | 報告十段、含失敗與 reused | 通過 | `test_research_report.ExperimentReportTests` |
| G5-A11 | 報告分原始／彙總／解讀且無投資建議 | 通過 | `test_research_report`；`NO_ADVICE` |
| G5-A12 | 圖表與報告在唯讀連線下讀取，不寫入、不遷移 | 通過（B1 修正後） | `tests/test_g5_readonly.py`（11 個）：schema 11 副本上 hash／計數／schema 不變；schema 7 副本被拒絕且檔案不變；缺路徑直接報錯；OS 層唯讀檔案仍可讀、寫入被拒 |
| G5-A13 | GUI 不直接使用 `Repository`／`sqlite3` | 通過 | `ImportGuardTests` |
| G5-A14 | 全套測試、`compileall`、`git diff --check`、ZIP 與 SHA-256 | 通過 | 見下方驗證紀錄 |

## 7. 驗證紀錄

```
python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py
python -m unittest discover -s tests -t .
git diff --check
```

- `compileall`：0
- 全套測試：`Ran 1913 tests in 285.678s` → `OK`，再一次 `Ran 1913 tests in 324.293s` → `OK`
  （Python 3.10.9；B1 的 `mode=ro` 與 B2 的時序修正後連跑兩次全綠）
- `git diff --check`：0
- 正式資料庫 SHA-256：`e713fb44ffad9d05b39a5401e97ba371c2f51d33ab5622c993c18283b4e94013`
  （**已變更**，見 7.1）
- 交付包：`dist/fund_analyzer_G5_review.zip`，SHA-256 見
  `docs/development/review_records/SHA256SUMS_G5.txt`

### 7.1 正式資料庫狀態變更（誠實記錄）

本批第一次執行截圖腳本時，`RunComparisonWindow` 以未指定 `repository_path`
的方式建立，`_ensure_runs()` 於是載入預設的正式資料庫
`data/database/fund_analyzer.db`；當時 `Repository` 開啟時會依既有規則執行
遷移，把正式資料庫從 schema 7 升到 schema 11（Migration 008–011）。

- 影響：新增 `data_update_runs`、`strategy_versions`、`research_experiments`、
  `research_experiment_runs`、`validation_studies`、`validation_folds`、
  `validation_trials` 等表與欄位；Migration 008–011 全部是新增，沒有刪表、
  沒有改寫既有列（`strategy_backtest_runs` 仍是 20 筆、`market_prices` 仍是
  6 612 筆、`official_nav`／`fx_rates` 不變）。
- 因此 G4 之前記錄的 SHA-256 `1558619497…45a01d5` 不再成立，現值為
  `e713fb44…94013`；G5-A01「本批不新增 migration」仍成立（本批沒有改
  `schema.py`，只是開啟資料庫時套用了 G1–G4 已註冊的遷移）。
- **B1 已修正根因**：`connect(..., read_only=True)` 使用
  `sqlite3.connect("file:…?mode=ro", uri=True)`，不執行 `initialise()`，
  schema 未達 11 時拋 `DatabaseUpgradeRequired`（「尚未升級」）而不是升級；
  `Repository(None, read_only=True)`、`compare_backtest_runs(..., repository_path=None)`
  與報告匯出（缺路徑）都直接報錯，不再 fallback 到正式庫。
- 正式資料庫保留 schema 11（回退需要舊備份
  `data/database/fund_analyzer.db.bak-20261126`，且會失去之後的價格與 run
  資料，未經指示不做）。
- 這是本批唯一的環境副作用，已在此揭露；往後批次驗收以 schema 11 與本
  雜湊值為基準，G4 文件另有指向本節的註記。

### 7.2 B1 的 `mode=ro` 與 B2 的時序失敗

- 第一次修正只把 `read_only` 實作成「可寫開啟後 `PRAGMA query_only`」，與本文件
  原本的 `mode=ro` 描述不符（審查發現）。現在 `connect(..., read_only=True)`
  真正以 `sqlite3.connect("file:…?mode=ro", uri=True)` 開啟（路徑以
  `urllib.parse.quote` 編碼；WAL 無法建立 `-shm` 時退回
  `mode=ro&immutable=1`），`query_only` 只留作第二道防線。
  `tests/test_g5_readonly.py::test_an_os_read_only_file_can_still_be_read`
  把副本的寫入權限移除後仍能讀取，且同一 URI 上的 `CREATE TABLE` 被 SQLite
  拒絕，證明是 OS 層唯讀而不是只靠 pragma。
- 全量測試曾在 `tests/test_gui_data_management.py::WindowTests::
  test_opening_the_window_never_downloads` 失敗一次（單獨跑會過）：測試只等到
  「覆蓋列 ≥ 2」就斷言 `bridge.is_running` 為 False，但列可能在 worker 清除
  running 旗標前就已填好。現在改為等待 `not bridge.is_running and not
  window._pending` 再斷言，並保留「按鈕停用」的檢查。
- 修正後連跑兩次全量：`Ran 1913 tests in 285.678s` → `OK`、
  `Ran 1913 tests in 324.293s` → `OK`。

## 8. 已知限制

1. 圖表只描述已保存的結果，不做統計推論；p 值與 BH 校正仍由 G4 的服務提供。
2. 熱圖儲存格取 completed 變體的平均值；同格若有失敗／缺值，以紅點與
   「N 失敗／M 缺值」標示，但不畫離散程度。
3. 滾動統計以權益曲線回推日報酬，未使用外部報酬序列。
4. 報告為 Markdown；HTML／圖表嵌入不在本批範圍。
5. 匯出報告不使用 worker，檔案很大時會短暫阻塞 UI（目前資料量下可接受）。
6. 跨幣別比較仍不支援（D-G11），與 G4 的限制一致。
