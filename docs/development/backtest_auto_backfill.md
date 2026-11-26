# 回測資料補齊：攔截、補齊服務與一鍵重新檢查

本批（代號：auto backfill）解決一個具體問題：GUI 在資料不足時仍然執行回測，產生
數百筆 `missing-price` / `missing-fx` 異常、水平資金曲線與 `invalid` 資料品質，
使用者卻只能靠逐筆閱讀異常才發現原因。

本次改動把「資料不足」變成**執行前就必須處理的狀態**，並提供一個受控的補齊動作；
回測引擎本身仍然完全離線，`run_strategy()` / `run_backtest()` 不會下載任何東西。

## 1. 根因

| 代號 | 根因 |
| --- | --- |
| R1 | `submit()` 只把資料覆蓋顯示在「執行前檢查」分頁，沒有阻擋執行。 |
| R2 | 沒有任何應用層服務可以把「這個策略需要哪些資料」變成一次下載。 |
| R3 | 使用者輸入 `NDX` / `^NDX` 時，`benchmark` 沒有統一成 `.NDX`。 |
| R4 | 補齊窗口若只取 `spec.start`，動能策略的 warm-up 期間仍會缺資料。 |
| R5 | 引擎必須保持離線（PIT 語意、可重現性），所以補齊只能發生在引擎之外。 |

## 2. 設計

### 2.1 執行前的硬性攔截（R1）

`fa/gui/backtest_window.py::submit()` 在表單檢查通過後讀取一次資料覆蓋：

1. `repository_path` 有值但覆蓋查詢失敗（`None`）→ 狀態 `無法檢查資料覆蓋，未執行`，
   不建立任何回測。
2. `tradable_start is None`（期間內沒有同時具備價格與匯率的交易日）→ 顯示
   `無法回測` 對話框，列出 `coverage.messages`，狀態 `資料不足，未執行`；
   若 `FA_BACKTEST_AUTO_BACKFILL` 開啟，會自動啟動補齊（同樣不執行回測）。
3. `complete=False`（部分標的缺資料）→ 使用者必須在 `部分標的缺資料` 對話框確認，
   取消即 `已取消：部分標的缺資料`。

`repository_path is None` 是測試或嵌入呼叫的情境，仍維持原本可執行，不會偷偷打開
production DB。

### 2.2 補齊服務（R2、R4）

新增 `fa/application/data_backfill.py`：

* `plan_backfill(spec)` → `BackfillPlan(tickers, benchmark, currencies, start, end)`；
  標的依 universe 順序去重、`benchmark` 經 `normalise_benchmark()`、幣別
  = universe 非 CNY 幣別 + benchmark 幣別；`start` 對動能策略取
  `min(spec.start, 各標的 warmup_start) − 7 天`，其餘取 `spec.start`。
* `run_backfill(plan, *, repository_path=None, price_updater=update_prices,
  fx_updater=update_fx, now=None)`：只開一次 `Repository`（`finally` 關閉），
  依序呼叫既有的 Price Pipeline（universe 標的 + benchmark）與 FX Pipeline；
  每一步各自 `try/except`，失敗寫成訊息而不是中斷；回傳
  `BackfillResult(plan, prices, benchmark, fx, messages)`。
* 這個服務是唯一會寫入市場資料的應用層入口；它不建立回測、不改 spec、不改 fingerprint。

### 2.3 一鍵補齊（R2）

`BacktestWindow` 在「執行前檢查」分頁新增按鈕 `補齊資料並重新檢查`：

* 先做 `check_form()` 與 `plan_backfill()`；空計畫顯示 `資料已完整，無需補齊`。
* 非 auto 模式會先確認，對話框明列標的、幣別與期間，並警告會寫入 production DB、
  可能產生 revision、已保存的回測紀錄不受影響但新回測會有新 fingerprint。
* 補齊在共用 worker 執行；成功後清空覆蓋快取、重新查詢並更新面板（附
  `資料補齊結果：…`），狀態 `已補齊，請重新按執行回測`；失敗則保留既有資料、
  顯示 `資料補齊失敗，未變更既有資料`。
* 30 秒節流，避免連點造成重複下載。

### 2.4 基準別名（R3）

`fa/application/backtesting.py` 新增 `BENCHMARK_ALIASES`
（`NDX` / `.NDX` / `^NDX` / `NDX.US` / `NASDAQ100` / `NASDAQ-100` → `.NDX`）、
`benchmark_currency()`（`.NDX` → `USD`）、`normalise_benchmark()`；
`BacktestForm.to_spec()` 會正規化，`run_strategy()` 再防禦性正規化一次。
`SYMBOL_OVERRIDES` 仍把 `.NDX` 對到 Yahoo 的 `^NDX`。

### 2.5 自動模式（R5 的邊界）

`fa/config.py::BACKTEST_AUTO_BACKFILL`（環境變數 `FA_BACKTEST_AUTO_BACKFILL`，
預設 `False`）只影響「被攔截時是否自動啟動補齊」；即使開啟，回測也不會自動重跑。

## 3. 檔案

| 檔案 | 變更 |
| --- | --- |
| `fa/application/data_backfill.py` | 新增：計畫、執行、結果與摘要文字；缺口判定 `gap_tickers()`、`RunBackfillPlan`、`plan_backfill_for_run()`；`run_backfill()` 的 `repository_path` 改為必填；部分失敗文字。 |
| `fa/application/backtesting.py` | 基準別名、幣別與正規化；`run_strategy()` 防禦性正規化。 |
| `fa/config.py` | `BACKTEST_AUTO_BACKFILL`。 |
| `fa/gui/backtest_window.py` | 硬性攔截、補齊按鈕與流程、覆蓋快取失效、`_backfill_job`；資料品質分頁的「補齊本次缺口」與 `_gap_line()`。 |
| `fa/gui/formatting.py` | `backfill_lines()`。 |
| `tests/test_data_backfill.py` | 服務測試：計畫、執行、缺口計畫、路徑守衛、部分失敗文字。 |
| `tests/test_gui_backtest_view.py` | `BackfillGateTests`、`GapBackfillTests`；測試 fixture 改為每個測試自己的臨時 DB。 |
| `scripts/check_backfill_live.py` | 複製 production DB 後實測補齊與回測的證據腳本。 |

## 4. 測試

| 測試 | 數量 | 內容 |
| --- | --- | --- |
| `tests.test_data_backfill` | 25 | 計畫（equal / momentum）、別名、去重、驗證、呼叫順序、repository 關閉、部分失敗、空計畫、摘要文字、缺口計畫（TMO 71.88%、無缺口、缺基準、動能 warm-up、universe 順序、無 quality）、`repository_path` 守衛、部分失敗不誤稱「未變更」、單一 skipped 不得誤報完成、部分失敗原因取自 `errors` 而非成功訊息。 |
| `BackfillGateTests` | 7 | 空 DB 攔截且不建立回測、部分標的取消、補齊成功後重查、失敗保留快取、30 秒節流、auto 模式、`^NDX → .NDX`。 |
| `GapBackfillTests` | 7 | invalid → 按鈕可用且顯示「缺口：TMO」；warning 無缺口 → 停用；確認後只提交 TMO 計畫；失敗訊息與按鈕恢復；未指定 DB 時不呼叫 service；補齊期間「執行回測」維持停用；worker 忙碌時 submit 被拒且顯示狀態。 |
| 全量 | 1611 | `Ran 1611 tests in 265.781s OK`。 |

改動後的完整驗證：見 §6。

## 5. 複製 DB 的實測（2024-06-15 策略）

策略：`LLY, UNH, AZN(LSE/GBP)`、equal、weekly anchor 2、3,000 CNY、
2024-06-15 → 2026-11-24、benchmark `.NDX`。

`scripts/check_backfill_live.py` 把 production DB 複製成
`data/database/fund_analyzer_backfill_test.db` 後：

| 項目 | 補齊前 | 補齊後 |
| --- | --- | --- |
| 可交易窗口 | 2026-11-03 → 2026-11-17 | 2024-06-15 → 2026-11-24 |
| `market_prices` | 6,612 | 6,847（新增 235、更新 1,008、revision 308） |
| `fx_rates` | 812 | 1,433（新增 621、更新 16） |
| 回測異常 | `missing-price` 46、`missing-fx` 99、`benchmark-unavailable` 1 | `missing-price` 0、`missing-fx` 0、`benchmark-unavailable` 0 |
| 其他異常 | `cash-limited` 1、`stale-valuation` 9 | `cash-limited` 2、`stale-valuation` 17 |
| 資料品質 | `invalid` | `warning` |

補齊後的回測在複製 DB 上執行，`equity_curve` 637 點、123 筆交易、CAGR 4.02%、
MaxDD −33.60%。`missing-fx` / `missing-price` 全數消失，是本次問題的直接反證。

`stale-valuation` 仍存在 17 筆：那些日期是各市場休市不同步造成的估值落後
（US 有價格、HK/GB 沒有），不是資料缺口；`quality` 因此降為 `warning` 而非 `good`。

> 註：production DB 在本次驗證期間已由使用者自行補齊過一次
> （`market_prices` 6,612 / `fx_rates` 812），因此「補齊前」的窗口是 2026-11-03 起，
> 而不是原始回報的 2024-11-18。所有寫入都發生在複製檔，production DB 未被本腳本修改。

## 6. 驗證

* 目標套件：`tests.test_data_backfill` → `Ran 25 tests in 0.006s OK`；
  `tests.test_gui_backtest_view` → `Ran 61 tests in 32.082s OK`。
* 全量：`Ran 1611 tests in 265.781s OK`。
* `python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py` → 0。
* `git diff --check` → 0。
* production DB 在測試期間沒有被寫入：`strategy_backtest_runs` 維持 20 筆
  （最新仍是 14:49 的 `020c8450…`）。套件跑完時資料庫有 1 筆新 `estimation_runs`
  （40 → 41，時間 22:51:27），那是使用者當時正在跑的 GUI 估算，不是測試；
  `data/database/fund_analyzer.db` 之後的內容雜湊因此與上一批的基線不同，
  這是預期的人工使用，不是測試副作用。
* 複製 DB 實測：見 §5；證據腳本可重跑，會先刪除舊複製檔。

## 7. 回測後補齊（依 run 的 quality 找缺口）

第一版只有「執行前補齊整個 spec」一顆按鈕：使用者跑完 `TMO` 缺 28% 價格的回測後，
唯一補救是重抓整個 universe（LLY/JNJ/MRK/.NDX），既浪費頻寬又會讓 fingerprint 不必要地改變。
第二版把「這場回測真正的缺口」變成計畫，只抓缺的那幾檔。

### 判定規則

`plan_backfill_for_run(run)` 讀 `run.quality.assets`，以下任一成立即列入缺口（門檻 0.95）：

* `excluded_reason == "no_pit_price"`；
* `price_coverage < 0.95`；
* `fx_coverage is not None and fx_coverage < 0.95`；
* `momentum_coverage is not None and momentum_coverage < 0.95`。

`grade == "warning"` 但每個覆蓋都 ≥ 0.95（只有 stale 估值）時，按鈕維持停用，
因為補齊無法把它推到 `good`。`tickers` 依 `spec.universe` 順序排列，
`currencies` 只收這些標的與基準的幣別（排除 CNY），動能策略的 `start`
會往前推到 `warmup_start`，最後再減 7 天邊界緩衝。
基準只在 `benchmark-unavailable` 異常存在時才加入計畫。

### 流程與訊息

* 資料品質分頁底部有「補齊本次缺口」；`_fill_quality()` 顯示
  「缺口：TMO（價格覆蓋 71.88% < 95%）」或停用的原因。
* 確認框列出下載標的、幣別、期間與原因，並說明會寫入目前指定的資料庫、
  新回測會有新 fingerprint。
* 成功：狀態「已補齊，請重新按執行回測」，品質摘要附加補齊結果；**不會自動重跑**，
  也不會改寫這場回測的 quality。
* 失敗：狀態「資料補齊失敗：…；請檢查資料庫狀態」，按鈕恢復可用。
* 未指定 `repository_path` 時直接拒絕（「未指定資料庫，無法補齊」），
  不會落回 production DB（P1-A）。

### 限制

* 資料源可能只能回到 2024-11-18（TMO 501 根）；按鈕只能重新請求，不能變出更早的歷史，
  因此補齊後仍應看實際覆蓋率。
* stale 估值來自各市場休市不同步，補齊不會消除它，`grade` 可能仍是 `warning`。
* 補齊會產生 revision 與新 fingerprint；既有 run 仍可讀，但不會被新回測重用。
* 與執行前的「補齊資料並重新檢查」共用 `_backfill_job`/`run_backfill`，差別只在計畫來源。

### 測試

`RunBackfillPlanTests`（7）：只規劃缺的 TMO 且 `start = spec.start - 7d`、
warning 無缺口時給 `NO_GAP_TEXT`、缺基準時加入 `.NDX`、動能缺口從 warm-up 起算、
universe 順序、計畫不含 runtime、沒有 quality 時不可補。
`RepositoryGuardTests`（2）：`repository_path` 必填；部分失敗不可聲稱「未變更」。
`GapBackfillTests`（7）：按鈕啟停、缺口文字、確認後只提交 TMO 計畫、
失敗訊息、未指定 DB 不呼叫 service、補齊期間「執行回測」停用、
worker 忙碌時 submit 被拒。

## 8. 已知限制

1. 補齊會下載價格、FX，以及（缺基準時）基準指數；不含 GBp 正規化（另行處理）。
2. 補齊會更新既有價格，產生 revision 與新的 fingerprint；舊回測紀錄仍可讀，
   但同資料的新回測不會重用舊 run id。
3. 覆蓋查詢仍在 Tk 主執行緒同步執行（既有行為）；本批只加了 mtime 快取。
4. 30 秒節流是 UI 層的粗略保護，不是全域鎖。
5. `stale-valuation` 不會被補齊消除，因為它是各市場交易日不同步，不是缺資料。
6. 自動補齊（`FA_BACKTEST_AUTO_BACKFILL`）仍會顯示 `無法回測` 對話框說明原因，
   只是不需要再按一次按鈕。
7. 「補齊本次缺口」只依 `run.quality` 判定，品質紀錄缺失或全部覆蓋 ≥ 95% 時停用；
   它不會修改 spec、不會移動 `start`、也不會自動重跑。
8. 缺口補齊後，該場回測的 quality 仍是舊值；要看到新覆蓋率必須重新執行回測。

## 9. 審查修正（2026-11-26，P1／P2-1／P2-2／P3）

| 項目 | 問題 | 修正 |
| --- | --- | --- |
| P1 | 單一標的下載失敗（`skipped` 非空）仍回報成功 | `run_backfill()` 對每個 updater 呼叫 `note_skipped()`；只要有任何 `skipped` 就 `ok=False`，並把該行同時寫進 `messages` 與 `errors`。新增 `test_one_skipped_ticker_among_successes_is_not_complete`。 |
| P2-1 | `summary_text()` 取 `messages[0]` 當失敗原因，但第一行是成功訊息 | `BackfillResult` 新增 `errors: tuple[str, ...]`；`summary_text()` 改用 `errors[0]`，沒有錯誤時才用「未知原因」。新增 `test_partial_failure_reason_is_an_error_not_a_success_line`。 |
| P2-2 | 補齊進行中按「執行回測」會讓 `WorkerBridge` 丟 `RuntimeError` | `submit()` 開頭檢查 `self.worker.is_running`，改顯示「背景工作進行中，請稍候再執行回測」；`start_backfill()`／`start_gap_backfill()` 停用 `run_button`，兩個結果處理常式恢復。新增兩個 GUI 測試。 |
| P3 | 成功訊息漏列基準下載；確認框一律寫 production DB；限制條目說只下載價格與 FX | 成功訊息在 `benchmark` 存在時加「基準新增 N 筆」；確認框改「會寫入目前指定的資料庫」；§8 第 1 條改為價格、FX、缺基準時的基準指數。 |

驗證：`tests.test_data_backfill` 25 OK、`tests.test_gui_backtest_view` 61 OK、
全量 `Ran 1611 tests in 265.781s OK`；`compileall` 0、`git diff --check` 0；
production DB 內容雜湊 `A50A9E6F261DE367832C5249A14BD016B4007F49544660F1F8532D75C37E7D0B`（測試前後一致）。