<div align="right">
  <a href="README_DETAILED.md">English</a> · <strong>繁體中文</strong> · <a href="README.zh-TW.md">簡短概覽</a>
</div>

# 基金分析器

一套給中國公募基金用的本機桌面工具：把公開資料讀進同一個 SQLite 資料庫，
提供 NAV 分析、QDII 估算、盤後監控、point-in-time 策略回測，以及選用的
AI 輔助板塊新聞。

這是完整參考文件——涵蓋架構、每個模組、設定與限制。五個模組的簡短概覽請看
[`README.zh-TW.md`](README.zh-TW.md)。

## 簡介

Fund Analyzer 起初只是一個針對透過支付寶買入的基金、用來檢視 NAV 與持股的小工具，
後來成長為一個小型的量化工作台。現在涵蓋五件事：

1. **基金分析** —— NAV 走勢、最新季度持股、技術與風險指標、相對基準的績效、互動式
   HTML 圖表。
2. **QDII NAV 估算** —— 用當時已公開的投資組合、海外收盤價與匯率變動，補上投資海外
   基金 T+1 的揭露空窗，並提供覆蓋率、逐檔持股歸因與資料品質。
3. **QDII 盤後監控** —— 在中國 NAV 尚未公布時，把海外盤前／盤後報價與 Nasdaq 23/5
   時段換算成已覆蓋持股的貢獻，並儲存快照供日後評分。
4. **Point-in-time 策略回測** —— 以規則驅動、跑在已儲存價格上的投資組合回測，含交易
   成本、基準曲線、持久化執行紀錄，以及能精確辨識「相同輸入」的內容指紋。
5. **選用 LLM 板塊新聞** —— 先做板塊對應、附來源連結的新聞，數字只取自已抓取內容並
   做引用檢查；另有針對劇烈 NAV 變動的事件回顧（兩者都用你自己的 AI 供應商 key）。

分析結果是互動式 HTML 圖表；已儲存的估算／回測則是 Markdown 報告（由報告中心開啟，
或匯出到 `output/reports/`）。每一次估算與回測只儲存一次，之後可瀏覽、轉成 Markdown、
匯出，完全不需要重跑。

最初的動機很具體：透過支付寶買的基金能看到的資訊很少，而 QDII 基金（投資海外市場）
公布 NAV 又晚一天。估算器與回測器存在的目的，都是要只用當時**實際可得**的資料做
決策。

## 版本說明

- **v2.4.0（2026-11-21）** —— 原生 Tkinter GUI、綜合報告、歷史與評估檢視，以及
  回復出廠設定；該次驗收時為 1,959 項測試。
- **Stage F / G（2026-11-27 至 2026-11-29）** —— 回測強化（動能暖機、調倉／訂單
  事件、資料品質、參數說明、績效分析、策略管理、執行比較）、資料管理與缺口補齊、
  策略版本、參數實驗、walk-forward 驗證、研究報告與可驗證研究包。
- **QDII-D1–D5 / Monitor-M1–M6（2026-11-30）** —— QDII PIT 持股、報酬模型、估值、
  品質檢查、準確度評估與資產類別政策；盤後監控的覆蓋率、快照與評估。
- **Phase H（2026-12-02）** —— 資料新鮮度狀態、refresh gate/store、供應商鏈與
  唯讀新鮮度報告（schema 13）。
- **Nasdaq 23/5（2026-12-04/05）** —— 估算器與監控的美股五盤別、17 欄監控、
  隔夜快照只記錄不計分、選用的 Alpaca 隔夜報價；2026-12-06 21:00 ET 上線。
- **AI 供應商（2026-12-08）** —— 在預設的 DeepSeek 之外，選用 GLM、Kimi、Qwen、
  OpenAI、Gemini；每個供應商的金鑰存在使用者設定。
- **Schema 14** —— 在新鮮度資料表之上加入板塊對應與新聞搜尋／報告資料表；生產
  資料庫已在這個版本。

## 主要功能

### 基金分析

- **NAV 走勢** —— 完整的歷史單位淨值，可互動縮放。
- **最新季度持股** —— 最新揭露季度的圓餅圖：前 10 大權重加上一個 `其他（未披露）`
  切片；不保留歷史季度序列。
- **技術指標** —— SMA / BOLL / RSI / MACD，加上以 NAV 為基礎的 KDJ、波動度與方向
  強度**代理指標**，全部畫在同一張圖。
- **風險指標** —— 年化報酬與波動度、Sharpe、Sortino、Calmar、Information Ratio、
  tracking error、最大回撤、AUM。
- **累積超額報酬** —— 基金對比所選基準，對齊共同交易日。
- **多市場基準** —— 美／中／港指數，自動偵測市場。
- **快速、低依賴的抓取** —— NAV 取自 `pingzhongdata` blob（一次請求），AKShare 僅作
  fallback；持股先取基金首頁，再退到 archive API（含重試／退避），再退到 SQLite，
  最後退到磁碟上的過期快照。
- **統一記錄** —— 主控台 + 輪替檔案、由佇列餵資料的 GUI 記錄面板、Python 例外寫入
  `crash.log`、原生中止寫入 `fatal.log`。

### QDII NAV 估算
- 從 point-in-time 投資組合對缺漏的最新 NAV 做**單日估算**。
- **覆蓋率與未覆蓋權重一律回報** —— 覆蓋 46 % 的估算會標為 `partial`，絕不標為
  `estimated`。
- **Shapley 本地／匯率歸因**、逐檔持股報酬與狀態、資料品質評級、模型版本與 `run_id`。
- **絕不覆寫官方 NAV** —— 估算是一筆獨立紀錄，附可重播的輸入快照，之後再對照已公布
  NAV 打分（MAE / RMSE / bias）。
- **準確度評估** —— `python -m fa.cli --qdii-evaluation` 把已儲存的估算對照官方 NAV
  打分：樣本數、MAE / RMSE / bias / 最大誤差 / MAPE / P50–P95、覆蓋率分桶、依基金／
  季度／盤別／時段分組，以及一份 Markdown 報告加一份樣本 CSV。要宣稱具預測力至少需要
  20 個樣本；低於此數時報告會直接說明，而不宣稱準確。
- **資產類別政策** —— 每一檔持股都會被分類（股票、ETF、債券 ETF、現金、貨幣市場、
  個別債券、其他基金、衍生品），並由政策決定套用哪個報酬計算器，以及在不適用時回報
  哪個原因碼。遞延的權重會保持可見，絕不會被重新分配。

### QDII 盤後監控

- **盤後監控** —— 最新前 10 大持股在美／港／日市場的盤前／盤後價格，附明確的覆蓋率、
  各持股貢獻，以及之後可對照已公布 NAV 打分的快照儲存。
- **Nasdaq 23/5 時段** —— 美股盤別改用五段日曆（隔夜 21:00–04:00、盤前、常規、
  盤後，以及 20:00–21:00 維護空窗）。行情來源不支援的時段會回報成明確的能力
  缺口（`OVERNIGHT`），而不是空報價；隔夜成交也永遠不會改變 NAV 所依據的
  16:00 ET 收盤價。

### 策略回測

- **`StrategySpec`** —— 標的池、等權／固定／動能加權、調倉頻率與錨點、偏離閾值、
  初始資金、基準、成本模型。
- **Point-in-time 資料存取** —— 決策只看得到決策時點之前已公布的價格／匯率；修訂過的
  價格會依日期逐日重建。
- **執行模型** —— 於收盤 + 30 分鐘決策，於下一個盤別收盤成交，先賣後買，現金永不
  為負。
- **交易成本** —— 手續費（含最低收費）、不利滑價、非人民幣部位的匯率價差；一律在
  最後才四捨五入到 2 位小數（金額）／6 位小數（數量）。
- **基準曲線**與**指標** —— CAGR、波動度、Sharpe、Sortino、Calmar、周轉率、勝率、
  曝險、成本拖累、最大回撤。
- **持久化執行紀錄** —— run id、資料指紋、成交、權益曲線、異常與指標都存進 SQLite；
  相同輸入會重用已儲存的執行（`created=False`），`force` 則建立新的。

- **F1 —— 動能暖機與防護。** 動能視窗是在該市場自己的日曆內讀取；若在首個決策盤別
  沒有任何標的有足夠的 PIT 歷史，執行會直接被拒絕（`動能歷史不足，回測未執行`）；
  若歷史之後才用盡，引擎會維持最後的權重，而不是憑空生成訊號。執行前的「資料預檢」
  會逐檔回報所需的與可見的觀測筆數。
- **F2 —— 調倉與訂單事件。** 每個被評估的調倉日與每筆嘗試的訂單都會連同原因持久化
  （`executed`、`skipped_below_drift`、`skipped_missing_fx`、`reduced_by_cash` …），
  所以一條平掉的曲線不需要重跑就能解釋。
- **F3 —— 資料品質摘要。** 每次執行的評級（`good` / `warning` / `poor` /
  `invalid`）、分數、逐資產的價格／匯率／動能覆蓋率、被排除的資產、過期估值與因資料
  而略過的訂單數，都出現在報告與 GUI 中。
- **F4 —— 參數說明與執行前檢查。** 標籤會帶上引擎的單位並即時換算（比例 ↔ %、
  比例 ↔ bps），錨點會依調倉頻率驗證，警告需要確認，另有一個唯讀的「執行前檢查」
  分頁，在任何東西執行前列出錯誤、事實與警告。
- **F5 —— 績效分析。** 摘要、基準比較（beta、相關性、tracking error、information
  ratio、上漲／下跌捕獲）、曝險、前五大回撤事件與 20/60 盤別滾動視窗，全部由已儲存的
  執行推導而來。
- **F6 —— 策略管理。** 把目前的表單存成具名策略、載回（保留預設或明確的成本模型）、
  複製、刪除，並逐欄比較兩份定義。刪除策略絕不會刪除執行紀錄。
- **F7 —— 回測比較。** 並排比較兩筆已儲存的執行：含 `right − left` 差值的指標、
  正規化到 100 的權益、品質、基準貨幣或基準不同時的警告，以及一份 Markdown 匯出。
- **資料補齊。** 「補齊資料並重新檢查」（執行前）下載整個 spec 的視窗；「補齊本次缺口」
  （執行後）只規劃在該次執行中覆蓋率低於 95 % 的資產，所以好的資料集不會被重新下載。
  兩個按鈕都絕不會自動執行回測。

### LLM 板塊新聞（含大事回顧）

- **板塊新聞報告（選用）** —— 把最新揭露持股對應到板塊，並**每個板塊搜尋三條主軸**：
  政策／法規（限於該持股市場的官方網站）、技術／產品，以及單一公司錨點。抓回的項目
  依來源網域與標題關鍵字分類為 政策 / 技術 / 供應鏈 / 公司動態，公司類項目每個板塊
  最多兩則，以免報告退化成股價雜訊，另外有獨立的宏觀區塊涵蓋全市場政策。結果寫入
  `output/<code>/<code>_news_report.html`（檔案存在時會嵌入 綜合報告），並含一個
  本期主題分布 區塊與一張 引用與數字檢查 卡片。
- **反幻覺寫在程式碼裡，不只在提示詞裡** —— 每個 URL 都必須來自抓回的項目：不在
  允許清單內的 Markdown 連結會在存檔前從模型輸出中剝除，引用清單則由清理後的文字
  重建。未出現在任何抓回片段裡的數字會被列出來待人工檢視，而不是直接採信。需要你
  自己的 AI 供應商金鑰（預設 DeepSeek）；只有在你按下 `收集板塊新聞` 時才會執行。
- **事件回顧（大事回顧，選用）** —— 掃描已儲存的每日 NAV 找出劇烈變動，把同方向的
  連續變動合併成一個事件；只有最近 365 天內結束的事件，才會以事件時間窗內有日期的
  新聞歸因，且每條項目都必須引用抓回的來源，否則該事件顯示為 `no_evidence`。
  輸出 `output/<code>/<code>_event_review.json` 與 `.html`。

## 系統架構

```
                 Fund Analyzer (Tkinter GUI / CLI)
                              |
                 Application services  fa/application/
     estimation.py  backtesting.py  reporting.py  strategies.py
     data_backfill.py (pre-run and gap-driven backfill)
                              |
   +--------------+-----------+-----------+--------------+
   |              |                       |              |
fa/analysis/  fa/backtesting/        fa/reporting/   fa/pipeline.py
valuation,    models, data_access,   backtest +      fund analysis
returns,      engine, costs,         estimation      (NAV → charts)
risk,         benchmark, metrics,    renderers,
estimators    runner, warmup,        performance,
              momentum_observations, run_comparison
              quality
   |              |                       |
   +--------------+-----------+-----------+
                              |
                  Data layer  fa/data/
      providers (prices, FX, holdings, NAV, AUM, benchmark)
      pipelines (price, FX), asset classifier, storage
                              |
                    SQLite repository  fa/data/database/
        prices, revisions, FX, holdings, NAV, estimates, backtests
                              |
                    output files + Markdown reports
```

全程遵守的設計規則：

- **GUI 不做任何金融運算。** 它只格式化應用服務產生的數值並顯示。
- **回測裡沒有牆上時鐘。** 決策／執行時點來自 spec、日曆與設定好的延遲。
- **沒有任何東西會被正規化掉。** 未覆蓋的權重、缺漏的價格與不支援的資產都會被回報，
  絕不以 0 取代。
- **歷史不可變。** 估算與回測執行只寫一次然後唯讀；顯示路徑絕不寫入資料庫。

## 基金分析

### 實作

`fa/cli.py` 解析基金代碼與選項後，由 `fa/pipeline.py::analyze_fund` 串起整次執行：
透過 `fa/data/` 抓取 NAV、持股、基準與匯率；`fa/analysis/risk.py` 計算風險指標；
`fa/analysis/technical.py` 計算技術指標；選用的 QDII 估算交給
`fa/application/estimation.py`；圖表由 `fa/viz/charts.py` 產生、綜合 HTML 報告由
`fa/viz/master.py` 寫出；需要資料庫的歷史、渲染與 Markdown 匯出則由
`fa/reporting/` 負責。每檔基金的產物都落在 `output/<code>/`；GUI 按鈕在 worker
執行緒呼叫同一條 pipeline，因此 GUI 與 CLI 產生相同檔案。資料庫只是持久層：無法
開啟時分析仍可只靠快取檔案完成。`batch-nav` 透過 `fa/data/nav_batch.py` 共用 NAV
抓取路徑，不產生圖表或報告。

### 指標

| 指標 | 公式 | 解讀 |
| :--- | :--- | :--- |
| **年化報酬 (Annualised Return)** | `(∏(1 + r_t))^(252/N) − 1`（幾何） | 複合年成長 |
| **年化波動度 (Annualised Volatility)** | `std(r_t) × √252` | 總風險 |
| **Sharpe Ratio** | `(Ann. Return − Risk-free) / Ann. Volatility` | 每單位總風險的超額報酬 |
| **Sortino Ratio** | `(Ann. Return − Risk-free) / Downside Deviation` | 每單位下行風險的超額報酬 |
| **下行偏差 (Downside Deviation)** | 對**全部**觀測值計算 `√(mean(min(r_t − 252⁻¹·Rf, 0)²)) × √252` | 只計入不足的部分；非不足日貢獻 0 |
| **Calmar Ratio** | `Ann. Return / |Max Drawdown|` | 每單位最大損失的報酬 |
| **最大回撤 (Max Drawdown)** | NAV 由峰到谷的最大跌幅 | 歷史最差虧損 |
| **Tracking Error** | 在**共同**日期上 `std(fund_r − bench_r) × √252` | 主動報酬的波動度 |
| **Information Ratio** | `mean(active) × 252 / Tracking Error` | 每單位 tracking error 的主動報酬 |
| **累積超額報酬 (Cumulative Excess Return)** | 共同日期上 `FundCum / BenchCum − 1` | 隨時間的相對績效 |

注意：

- 風險指標只使用官方 NAV；可用日報酬少於 30 筆時會略過。
- 基準是**先**在共同日期合併價格**再**取報酬來對齊，所以任一邊的假日都不會移動基準
  日期。
- 人民幣基金對比美元指數時**不**做匯率調整；發生時日誌會寫明。
- Sharpe 與 Sortino 的分子用幾何年化報酬（與 Calmar 用的是同一個數），分母則是日
  報酬的離散程度；教科書版 Sharpe 會把日超額報酬的算術平均年化。這點是刻意寫明的，
  而不是默默混用。

### 技術指標

所有指標都只來自 NAV 序列（基金一天只有一個價格）：

| 指標 | 參數 | 備註 |
| :--- | :--- | :--- |
| SMA | 5 / 10 / 60 / 120 / 250 | 視窗未滿前留空 |
| BOLL | 20, 2σ | 同樣的暖機規則 |
| RSI | 14（Wilder） | 第一筆值預設為 50 |
| MACD | 12 / 26 / 9 | 柱狀 = `(DIF − DEA) × 2`（A 股慣例） |
| KDJ | 9, 3, 3 | **NAV 代理**：NAV 同時是 high/low/close —— 它衡量的是在最近 9 日區間中的位置，不是股票式 KDJ |
| NAV_VOL | `|ΔNAV|` 的 `EWMA(14)` | 波動度的**代理**，不是 ATR |
| NAV_DI_Plus / NAV_DI_Minus / NAV_DX | 對 `ΔNAV` 做 Wilder 平滑 | 方向強度的**代理**，不是 +DI/−DI/ADX |

圖表與欄位名稱都會標示代理指標，所以代理指標絕不會被誤認為教科書指標。

## QDII NAV 估算

在 **T** 日北京時間 15:00 前買入的 QDII 基金，是以 **T−1** 的海外收盤結算；官方 NAV
在 T+1 出現。所以在 T 日，最新可見的 NAV 是 **T−2**，估算器補的就是這一天的空窗：

```
Estimated_NAV(T−1) = Official_NAV(T−2) × (1 + R)
R = Σ wᵢ · [ (Pᵢ,T−1 / Pᵢ,T−2) × (FXᵢ,T−1 / FXᵢ,T−2) − 1 ]
```

`wᵢ` 是 T−1 當時已公開的那個季度的揭露權重，`Pᵢ` 是持股以其本幣計價的調整後收盤，
`FXᵢ` 是 `<CUR>CNY=X` 匯率。權重**絕不重新正規化**：投資組合中未知的部分會被排除，
並回報為未覆蓋權重。

交易日期在 **Asia/Shanghai** 解析（15:00 前 = 當日，之後 = 下一個中國交易日），
目標／基礎日期則依中國交易日曆（週末與 2023–2026 法定假日），絕不用
`today − 1 day`。

主要輸出欄位（`<code>_qdii_estimate.json`）：

| 欄位 | 意義 |
| :--- | :--- |
| `status` | `estimated`（100 % 覆蓋）、`partial`（常態情況）、`awaiting-close`（目標交易日尚未收盤）、`insufficient-data`、`up-to-date`、`invalid-target`、`no-nav`、`error` |
| `target_nav_date` / `base_nav_date` | 被估算的 NAV 日期，以及它所依據的最後一筆已公布 NAV |
| `estimated_nav` / `estimated_return` | 估算 NAV 及其變動 |
| `coverage_ratio` / `uncovered_weight` | 涵蓋整個基金的比例，以及未知的其餘部分 |
| `local_contribution` / `fx_contribution` | Shapley 拆分：`C_local = w·r_local(1+r_fx/2)`、`C_fx = w·r_fx(1+r_local/2)`；兩者相加等於 `estimated_return` |
| `run_id` | 這次執行的身分（JSON、歷史 CSV 列與輸入快照共用） |
| `look_ahead_status` | `verified-safe`、`estimated-disclosure`、`unsafe`、`unknown` |
| `holdings_quarter` / `holdings_date` / `disclosure_date` | 使用的季度、其結束日，以及申報日（季末 + 21 天，標示為估算） |
| `holdings_source` / `holdings_scope` | `eastmoney-page` / `database` / `cache` / `cache-stale`；`top10` 或 `full_portfolio` |
| `data_quality` / `quality_score` / `quality` | 評級、0–100 分數與完整品質報告 |
| `holdings[]` | 逐檔持股：權重、貨幣、本地／匯率／人民幣報酬、貢獻、價格／匯率日期、狀態 |
| `warnings[]` | 缺漏價格、過期、未覆蓋權重等 |

完整的欄位清單、狀態與持久化配置位於
[`docs/technical_specification/V2/`](docs/technical_specification/V2/)。

實作遵守的規則：

- **收盤未定稿就不估。** QDII 估算只採用官方收盤價。目標交易日還沒走完 16:00 ET
  Closing Cross（加上公布延遲）時，估算器回 `status="awaiting-close"` 並附帶
  `bar_final_at`：不給估算 NAV、也不寫估算紀錄（`estimation_runs` /
  `estimation_results` 都沒有）。CLI 與 GUI 都顯示「延後估算（目標交易日尚未
  收盤）」而不是估算數字；盤後與隔夜成交永遠不會被當成收盤價代入。
- **沒有前視（no look-ahead）。** 只有目標日期當天或之前揭露的季度可用
  （`fa/data/qdii_holdings.py::select_point_in_time`）；若沒有符合的季度，估算會被
  拒絕，而不是用未來資訊計算。歷史季度來自 SQLite（由先前的執行存下），不是來自
  自動 archive 下載。
- **不捏造資料。** 沒有可用價格或匯率的持股會同時從報酬與覆蓋率中排除
  （`missing-price`、`missing-target-price`、`missing-base-price`、`stale-price`、
  `stale-base-price`、`missing-fx`、`stale-fx`、`stale-base-fx`、
  `missing-currency`）；它絕不會是 0 % 報酬。
- **區間的兩端都必須是新鮮的**，價格與匯率皆然，這樣幾週前的基礎報價才不會被拿來跟
  兩天前的 NAV 相比。
- **未知貨幣不等於人民幣。** 只有 `CNY`/`RMB` 會跳過匯率段；`FxSeries` 必須宣告
  `base_currency="CNY"` —— 外幣或未標示的序列會被拒絕。
- **資產類型來自來源**，不是來自代碼形狀；無法辨識的代碼會維持 `unknown` 並保留其
  權重。
- **覆蓋率絕不被隱藏** —— 覆蓋 46 % 的估算就是 `partial`，未覆蓋比例會印出來。
- **官方序列絕不被覆寫。** 估算有自己的 JSON 加上 `<code>_qdii_estimates.csv` 中每次
  執行一列，所以之後可以對照已公布的 NAV。
- **輸入可重現。** 完整的輸入快照（價格、匯率、日期、投資組合選擇）依 `run_id`
  儲存，所以舊的估算可以重播。

對已儲存的估算打分：

```bash
python fund_analyzer.py 000369 --qdii-backtest
```

它會回報 `MAE`、`RMSE`、平均誤差、最大絕對誤差與平均覆蓋率；沒有已公布 NAV 的目標
日期會算成 `pending`，不算錯誤。

**投資組合的來源**（依設計只用最新季度）：新鮮的 `<code>_qdii_holdings.csv` → 基金
首頁（最新前 10 大，一次請求）→ SQLite → 磁碟上最後一份快照（標記為
`cache-stale`）。每個抓到的季度都會寫入 CSV 快取與 SQLite；較舊的季度絕不會從
archive 端點重新下載，因為該端點在許多網路上不可達。

**基金分類：** `--fund-type auto` 優先讀取正式類型，退而用名稱，否則維持
`standard`；`qdii` 強制啟用估算，`standard` 停用估算。

**已知限制：** 假日表涵蓋美股至 2027 年、中／港／日到 2026 年（其他年份會警告並退回
只看週末）；以調整後收盤作為價格代理（未模型化費用）；投資組合中的債券、貨幣市場
工具、其他基金、衍生品與未知資產類別會被遞延，並保持可見、計入未覆蓋權重；揭露的
申報日是估算值。支援的報酬模型為股票、股票 ETF、ETF、債券 ETF 與現金。

### 實作

`fa/analysis/nav_estimator.py::estimate_qdii_nav` 是純估算器：接收投資組合、價格／
匯率與日期，回傳估算值、逐檔持股貢獻、覆蓋率、歸因、警告與 `run_id`。資料組裝在
估算器之外：`fa/data/qdii_holdings.py` 抓取並快取最新季度；`fa/data/qdii_pit.py`
解析 point-in-time 投資組合與揭露日；`fa/market/` 與 `fa/data/qdii_market.py`
提供目標收盤價與匯率；`fa/analysis/returns/` 與 `fa/analysis/valuation/` 實作各
資產類別的報酬模型；`fa/models/asset_policy.py` 擁有支援／遞延政策；
`fa/analysis/valuation_dates.py` 由市場日曆解析目標日與基準日。
`fa/application/estimation.py` 是唯一碰 repository 的應用層：`run_estimate` 執行
並持久化（Live），`load_estimate` 讀回已儲存執行（Stored），歷史查詢不呼叫估算器。
`fa/data/estimation_storage.py` 把執行、可重播輸入快照與結果存入 SQLite；
`fa/analysis/nav_evaluation.py` 對照官方 NAV 評分。GUI 的 QDII 估算視窗與 CLI
共用這個應用服務。

## 盤後估算

`fetch_post_market_estimate()` 把盤前／盤後價格與最新揭露持股結合：

| 欄位 | 意義 |
| :--- | :--- |
| `coverage_ratio` | 取得盤前／盤後價格的權重合計（%） |
| `covered_weighted_return` | 已覆蓋持股對 NAV 的加權貢獻（%） |
| `estimate_return` | 已覆蓋持股的平均變動（貢獻 / 覆蓋率） |
| `total_weight` | 持股檔中的權重合計 |
| `holdings[]` | 逐檔持股：權重、正常收盤、盤前／盤後價格、變動 %、狀態 |
| `snapshot_id` | 已儲存快照的決定性 id（`mon-<fund>-<instant>-<state>`） |
| `snapshot_saved` | 快照是否已寫入快取儲存 |

視窗會顯示覆蓋率與貢獻，所以一個覆蓋 40 % 的數字絕不會被當成整檔基金的估算來呈現。
監控器透過 `fa.data.holdings_service.load_holdings_view()` 載入最新持股檢視（先讀
清理後的持股 CSV，再讀唯讀資料庫），因此不再依賴重新讀取剛產生的分析輸出；沒有
持股快照的基金會得到空檢視。

快照寫入 `data/cache/monitor_snapshots.db`（git 忽略、有自己的 `user_version`、
絕不是生產資料庫）。抓取失敗會存成無效，且絕不會覆寫有效的快照。
`python -m fa.analysis.monitor_evaluation` 會把已儲存的快照對照已公布 NAV 打分
（`--fund-code`、`--store`、`--db`、`--save-dir`、`--min-samples`、`--json`、
`--markdown`）。詳見
[`docs/guides/monitor_usage.md`](docs/guides/monitor_usage.md) 與
[`docs/development/monitor_m5_snapshot_evaluation.md`](docs/development/monitor_m5_snapshot_evaluation.md)。

自 Nasdaq 23/5 之後，視窗共有 **17 欄**：在原有欄位之外新增成交價
（`成交價`）與它所對照的成交基準（`成交基準`）兩欄。在該盤收盤定稿之前兩欄都留空
（`--`），所以進行中的交易日不會看起來像已定稿。詳見
[Nasdaq 23/5 隔夜交易](#nasdaq-235-隔夜交易)。

### 實作

`fa/analysis/post_market.py::fetch_post_market_estimate` 是抓取／持久化包裝；
`fa/analysis/market_monitor.py::build_market_monitor` 由最新持股檢視
（`fa/data/holdings_service.py::load_holdings_view`，先 CSV、後唯讀資料庫）、
延長／盤中行情供應商（`fa/data/extended_hours_provider.py`、
`fa/data/intraday_provider.py`、`fa/data/alpaca_provider.py`）、匯率
（`fa/data/fx_provider.py`、`fa/data/fx_quote.py`）與市場設定檔（`fa/market/`）
組出快照。報價快取在 `fa/data/intraday_repository.py` 與 `quote_repository.py`；
`fa/analysis/quote_basis.py` 決定價格基準與盤別資格，`fa/analysis/portfolio_return.py`
計算貢獻與歸因，`fa/analysis/monitor_run.py` 把執行事實記在 payload（不另開
資料表）。快照寫入 `data/cache/monitor_snapshots.db`，與生產資料庫分開；
`fa/analysis/monitor_snapshot.py` 管理該儲存，`fa/analysis/monitor_evaluation.py`
之後對照官方 NAV 評分。GUI 監控視窗輪詢這條路徑；23/5 規則詳見下一節。

## Nasdaq 23/5 隔夜交易

Nasdaq 自 **2026-12-06 21:00 ET**（北京時間 2026-12-07 10:00）起把美股交易
時段拉成 23 小時、每週五天。美股日曆因此多出第五個時段與一個明確的維護空窗；
除此之外，「價格是什麼」完全沒有改變。

| 時段（ET） | 狀態 | 備註 |
| :--- | :--- | :--- |
| 21:00–04:00 | `OVERNIGHT` | 開的是下一個交易日；週五夜回到 `CLOSED` |
| 04:00–09:30 | `PRE_MARKET` | 不變 |
| 09:30–16:00 | `REGULAR_SESSION` | 不變；13:00 ET 早收照舊 |
| 16:00–20:00 | `POST_MARKET` | 不變 |
| 20:00–21:00 | `PAUSE` | 交易所維護空窗，僅週一至週四 |

- **淨值錨點不動。** 官方 NAV 仍然建立在 16:00 ET Closing Cross 的官方收盤價
  （Official Closing Price）上。盤後與隔夜成交屬於信號層的觀測值：它們不會
  成為當日收盤價，也永遠不會被拿來替代它。
- **交易日歸屬只有一套口徑。** `trade_date_for()` 是唯一真相來源：21:00–24:00
  ET 的成交歸屬**下一個交易日**，00:00–04:00 的尾巴歸當天，`session_date`
  維持原意（session 開始的那個 ET 日曆日）。bar 日期、快取、快照與新鮮度
  閘門全部讀同一個函式。
- **QDII 估算等收盤。** 目標交易日還沒走完 16:00 ET 收盤時，估算器回
  `awaiting-close`、不產生任何數字；只有收盤定稿之後才會產出估算。
- **監控明說缺口。** Yahoo 的日內端點沒有 21:00–04:00 的 bar，所以隔夜段會
  明確顯示「行情來源不提供隔夜資料」（`session_quotes_gap`、
  `session-not-supported:OVERNIGHT`），而不是造假一個價格。設定一組免費的
  **Alpaca** 資料 key（Blue Ocean ATS／BOATS feed，延遲約 15 分鐘）之後才會
  取得隔夜報價：在「設定」→「Alpaca 隔夜報價」輸入，或設環境變數
  `FA_ALPACA_KEY_ID` / `FA_ALPACA_SECRET`（環境變數優先於使用者設定檔）。
  沒有 key 時行為完全不變。
- **照樣記錄，但永不評分。** 隔夜與暫停時段的快照仍會寫入（稽核、圖表、事後
  研究都要用），但一份明確的資格清單
  （`NON_SCORING_SESSION_STATES = {OVERNIGHT, PAUSE}`）把它們擋在 `sample_n`、
  MAE／ME、各時段統計與任何預測力宣稱之外。
- **17 欄。** 盤後監控視窗新增成交價（`settlement`）與成交基準（`basis`）兩欄；
  在該盤收盤定稿之前，兩欄都顯示 `--`。
- **上線後是校準，不是修復。** 四支唯讀探針：`scripts/probe_235_live_check.py`
  （`--self-test` 離線自檢，再跑活體六項 PASS/FAIL 判定表）、
  `scripts/probe_us_235_sessions.py`（session 模型）、
  `scripts/probe_qdii_235_close.py`（bar 定稿與 `end` 剪裁）、
  `scripts/probe_alpaca_235.py`（exit `0` = 有 bar、`1` = 有 key 但沒資料、
  `2` = 沒 key）。判定表、三個執行時機（外加每週一次的複跑）與每一項的回滾
  等級寫在
  [`docs/development/23_5_go_live_checklist.md`](docs/development/23_5_go_live_checklist.md)。
- **一個開關。** 生效時點之前一律回到舊的四段行為（PIT 重放因此可重現）；
  `FA_US_OVERNIGHT_FROM` 可移動生效時點，`FA_US_OVERNIGHT_ENABLED=0` 可整體
  關閉 23/5。

## 策略回測

在已儲存的 SQLite 價格上做 point-in-time 投資組合回測。它由 `StrategySpec`（JSON 檔
或 GUI 表單）驅動，並把執行、指標、成交與權益曲線記錄在 `strategy_backtest_*`。

| 概念 | 行為 |
| :--- | :--- |
| 標的池 | 明確的 `(ticker, market, currency)` 列；人民幣為基準貨幣 |
| 加權 | `equal`、`fixed`（權重必須加總為 1）或 `momentum`（正動能正規化；沒有正動能 ⇒ 現金） |
| 調倉 | `daily` / `weekly` / `monthly` / `quarterly` 加上錨點，偏離低於閾值時略過 |
| 資料 | 只用 PIT：`prices_as_of()` / `fx_as_of()`；沒有 `load_prices()` 捷徑，不碰網路 |
| 執行 | 收盤 + 30 分鐘決策，於下一個盤別收盤成交，先賣後買 |
| 成本 | 手續費（bps，每筆最低）、滑價（記為成本，不併入價格）、非人民幣部位的匯率價差 |
| 基準 | 選用的基準標的，以人民幣正規化，缺漏盤別時沿用前值 |
| 持久化 | `run_id = sha256(spec, runtime, model version, data fingerprint)`；相同輸入重用已儲存的執行，`force` 則建立新的 |
| 輸出 | 摘要、指標、成本來源、權益曲線 + 圖、成交、異常 |

```bash
# submit a specification (see config/backtests/stagee_demo.json)
python scripts/backtest_report.py run --spec config/backtests/stagee_demo.json
# list stored runs, then render one report from the database
python scripts/backtest_report.py list
python scripts/backtest_report.py show <run_id>
```

報告寫到 `output/reports/<run_id>.md`，內容只包含從資料庫讀回的值，所以報告可追溯到
它的執行。GUI 回測視窗顯示相同資料，外加一張投資組合對比基準的 Tk 折線圖。

GUI 中的同一流程：

| 步驟 | 位置 | 發生什麼 |
| :--- | :--- | :--- |
| 1. 定義 | 策略回測 表單 | 每個欄位都標明單位（`動能窗口（交易日）`、`偏離閾值（0–1）`、`傭金率（比例）`…）；即時換算 顯示 `0.02 = 2.00%`、`0.0005 = 5.0 bps = 0.05%`、固定權重合計與錨點意義 |
| 2. 預檢 | 資料預檢 | 逐標的：在策略錨點所需的／可見的動能觀測數 |
| 3. 檢查 | 執行前檢查 | 錯誤會阻擋；警告（期間過短、偏離 0、資金過小）需確認；資料覆蓋（非 PIT）區塊顯示同時有價格**與**匯率的視窗 |
| 4. 執行 | 執行回測 | 期間沒有共同價格／匯率視窗時以對話框拒絕；否則在 worker 執行緒上執行 |
| 5. 解釋 | 結果分頁 | 績效分析 / 滾動績效 / 調倉事件 / 訂單明細 / 資料品質 / 異常 |
| 6. 修補 | 資料品質 → 補齊本次缺口 | 只規劃該次執行中覆蓋率低於 95 % 的資產、下載它們，並請求重跑，而不是默默重跑 |

回測用的資料不會在執行時下載。唯一支援的取得方式是
`scripts/ingest_market_data.py`，它透過價格與匯率管線寫入：

```bash
# default universe + .NDX, two years into the working database
python scripts/ingest_market_data.py --years 2
# a strategy's own universe, three years, plus the benchmark and one currency
python scripts/ingest_market_data.py --years 3 --tickers LLY,UNH,AZN,TMO \
    --currencies USD,GBP --benchmarks .NDX
# write somewhere else (recommended for a trial run)
python scripts/ingest_market_data.py --years 2 --database _scratch/ingest.db
```

| 旗標 | 預設 | 意義 |
| :--- | :--- | :--- |
| `--tickers` | 十檔大型股 | 逗號分隔的代碼，兩種寫法皆可（`ROP SW` 或 `ROP.SW`） |
| `--currencies` | `USD,HKD,CHF,GBP` | 以人民幣為對價儲存的外幣 |
| `--benchmarks` | `.NDX` | 一併儲存的指數；`.NDX` 以鍵 `.NDX`、市場 US、貨幣 USD 寫入 |
| `--years` | `2` | 請求的日曆年數（必須 ≥ 1） |
| `--end` | 今天 | 請求的最後盤別 |
| `--database` | `data/database/fund_analyzer.db` | 目標 SQLite 檔 |

**價格與匯率是兩個獨立的視窗。** 一個代碼可以有多年價格卻完全沒有匯率；此時回測器
會對每個非人民幣部位記錄 `missing-fx`，並且永不交易。只灌價格不會讓回測變得可交易
—— 也要灌貨幣，當策略要對比指數時還要加上基準。五年視窗需要 `--years 5`
（`FA_PRICE_DEFAULT_YEARS` / `FA_FX_DEFAULT_YEARS` 的預設值 2 只適用於應用程式內的
首次下載）。

驗收與維護輔助工具：

| 腳本 | 用途 |
| :--- | :--- |
| `scripts/accept_backtest_synthetic.py` | 在丟棄式資料庫上手動核對的情境 |
| `scripts/smoke_backtest_real.py` | 以 PIT 價格成交的短程真實資料執行 |
| `scripts/audit_working_db.py` | 工作資料庫的唯讀稽核 |
| `scripts/audit_backtest_retention.py` | 完整性稽核（無清理政策） |
| `scripts/ingest_market_data.py` | 透過管線灌入多年的價格／匯率／基準 |
| `scripts/coverage_core.py` | 核心模組的標準庫語句覆蓋率 |

完整的回測規格（基準規則、指紋內容、指標定義、驗收證據）位於
[`docs/technical_specification/V2/10_v232_backtest_engine.md`](docs/technical_specification/V2/10_v232_backtest_engine.md)。

### 實作

引擎是 headless 的：`fa/backtesting/models.py` 定義 `StrategySpec` 與結果；
`data_access.py` 在 repository 上提供 PIT 價格／匯率；`engine.py` 執行加權、調倉與
成交；`costs.py` 實作手續費、滑價與匯率價差；`warmup.py` 與
`momentum_observations.py` 處理動能歷史；`quality.py`、`metrics.py` 與
`benchmark.py` 評分與計算績效；`runner.py` 串接並持久化不可變的執行資料。
`fa/application/backtesting.py` 是 GUI、CLI（`scripts/backtest_report.py`）與腳本
共用的唯一門面（`run_strategy`、`load_run`、`inspect_data_coverage`、
`describe_strategy`）。策略的儲存與版本由 `fa/application/strategies.py` 管理；參數
掃描由 `experiments.py` 管理；walk-forward 驗證由 `validation.py` 管理；報告與圖表
由 `fa/reporting/` 與 `fa/application/research_reports.py` 產生（實驗／驗證／貨幣
比較／多執行報告與可驗證研究包）；資料缺口由 `fa/application/data_management.py`
與 `data_backfill.py` 管理（寫入都經價格／匯率管線）。讀取路徑與 GUI 永不重算財務。

## 板塊新聞報告

一個選用、由按鈕觸發的報告，回答「這檔基金持有的板塊最近發生了什麼事？」。它不屬於
分析管線：只有在 GUI 按下 `收集板塊新聞` 或直接呼叫時才會執行，失敗也絕不影響基金
報告。

```python
from fa.analysis.news_report import build_news_report
result = build_news_report("017436", "output/017436")   # -> dict, also writes files
```

1. **板塊對應** —— 每一檔揭露持股先經由 `yfinance`（美股）或 AKShare 產業分類
   （陸股：cninfo 的 `stock_industry_change_cninfo` / `stock_profile_cninfo` 端點，
   退而用 Eastmoney 端點；港股不變）對應到產業；只有無法解析的持股才由模型分類。
   對應結果快取在 `asset_sectors`，報告會顯示**覆蓋率**，所以只對應到一部分的投資
   組合是可見的，而不是被默默平均掉。若完全無法解析，報告不會中止：持股會被收進
   一個**未分類**桶、各自當作錨點，JSON 設 `sector_resolution_degraded: true`，GUI
   狀態列說明產業分類未解析，HTML 標頭顯示一個警告標籤。
2. **搜尋** —— 最多 `FA_NEWS_MAX_SECTORS` 個板塊（預設 5，依持股權重加權），每個
   板塊在最近 `FA_NEWS_WINDOW_DAYS` 天內以 1–2 個查詢搜尋。查詢與結果集存於
   `news_searches`，同一視窗內從快取重用。
3. **摘要** —— 模型以繁體中文為每個板塊寫一節，另加一段整體摘要，並附指向來源頁面的
   行內 Markdown 連結。它被要求絕不捏造數字；不在所提供結果中的內容一律回報為
   資料未提供。每個項目保留其發布日期，無日期項目會被推到最後（最多保留 2 則），
   URL 會被正規化。
4. **輸出** —— `output/<code>/<code>_news_report.html`（自包含、無 CDN、無
   JavaScript）與 `<code>_news_report.json`。HTML 也會顯示每次模型呼叫所送出的確切
   提示詞，預設收合，所以報告可稽核。HTML 存在時，`generate_master_report()` 會把它
   嵌入 綜合報告；沒有 key 或任何 API 錯誤時，按鈕會回報原因，且不影響基金報告的
   其餘部分。

一次執行在預設的 `deepseek-flash` 上約花 5–9k tokens（數美分）；每個提示詞都關閉思考
（`thinking: {"type": "disabled"}`），因為這個任務是抽取，不是推理。

### 實作

`fa/analysis/news_report.py::build_news_report` 串起報告流程：持股 → 板塊
（`fa/data/sectors.py`，快取於 `asset_sectors`）→ 各板塊搜尋 → 各板塊摘要 →
宏觀搜尋 → 最終摘要，並把執行存下／快取在 `news_searches` 與 `news_reports`
（schema 14）。LLM 層是 `fa/llm/`：`base.py`（介面與型別）、`presets.py`
（供應商與模型清單）、`registry.py`（目前供應商／設定）、`search.py`（搜尋與網頁
抓取）、`deepseek_provider.py` 與 `openai_compat.py`（供應商客戶端；其餘五家共用
相容路徑）。供應商選擇、金鑰與 fallback 在 `fa/config/user_config.py`；GUI 用
`fa/viz/news.py` 轉成 HTML。驗證在程式碼端：連結允許清單過濾、引用重建與引用與
數字檢查卡片；相同查詢以包含供應商 id 與查詢版本的決定性 key 快取。GUI 按鈕以
背景工作執行；失敗不會動到基金報告。

## 大事回顧

第二個選用、由按鈕觸發的報告（`大事回顧`），回答「NAV 什麼時候大幅變動，當時新聞
在說什麼？」。它讀取已寫到 `output/<code>/<code>_daily_nav.csv` 的日 NAV 歷史，
絕不碰觸分析管線。

```python
from fa.analysis.event_attribution import build_event_review
result = build_event_review("017436", "output/017436")   # -> dict, also writes files
```

1. **偵測** —— 日報酬對照滾動 30 盤別波動度做 z 分數（`|z| ≥ 2.2`），另有三天累積
   檢定（`|Σr| ≥ 2.2σ`）以捕捉緩慢滑落、4 盤別合併間隔，以及 `1.5%` 的最小累積
   幅度。**同向**的連續變動會合併成一個事件；**反向**的劇烈變動即使緊接在後，也是
   獨立事件。事件以 `|cum| × log(1 + days)` 排序，每年上限 20 個、總計上限 30 個。
2. **歸因** —— 只有結束於最近 365 天內的事件會被歸因；較舊的只列為數字並標
   `attribution_status: "historical"`。每個近期事件會以事件月份為錨（絕不用
   「latest」）下 3 個查詢，結果會篩到事件視窗（`start − 2 days … end + 3 days`）、
   丟棄聚合網站頁面，且模型每一條都必須引用所提供文章。任何無法以引用支撐的內容都會
   被丟棄；若沒有任何合格內容，事件會標為 `no_evidence` 並附上文字
   新聞視窗內未找到明確報導 —— 絕不產生臆測性解釋。
3. **輸出** —— `output/<code>/<code>_event_review.json` 與自包含的
   `_event_review.html`（Plotly 來自 CDN、NAV 折線圖含事件陰影帶、依嚴重度排序的
   事件表，以及可展開的引用／查詢）。搜尋結果與歸因快取在 `news_searches`，所以
   重跑只會為新事件付費。

### 實作

`fa/analysis/event_review.py` 是純偵測模組：`load_nav_series` 讀出已儲存的每日 NAV，
`detect_episodes` 回傳合併後的事件（方向、累積報酬、嚴重度與觸發條件）。
`fa/analysis/event_attribution.py` 組出回顧：取 NAV 歷史，選出最近 365 天內結束的
事件，透過 `fa/llm/` 發出月份錨定搜尋，把抓回的項目過濾到事件時間窗
（`start−2 … end+3` 天），剔除聚合站，並要求每條項目引用來源（否則
`no_evidence`）。`fa/viz/event_review.py` 產生獨立 HTML（Plotly 由 CDN 載入）與
JSON；搜尋／歸因結果快取在 `news_searches`。`event_review.py` 與
`event_attribution.py` 的門檻常數刻意重複，必須保持同步。

## GUI 概覽

`python fund_analyzer_gui.py`（Windows 上或 `launch.vbs`）會開啟一個含四個區域的視窗：

| 區域 | 功能 |
| :--- | :--- |
| **基金分析** (Fund analysis) | 基金代碼、基準、無風險利率、起始日、結束日、輸出目錄；執行分析並列出產生的檔案。按鈕：開始分析, 收集板塊新聞, 大事回顧, 盘后监控(实时预估), QDII 淨值估算, 打开综合报告, 打開輸出目錄, 設定. |
| **QDII 估算** (QDII estimation) | 即時估算（走應用服務、持久化後再讀回）、依 `run_id` 查已儲存的估算，以及可依基金篩選的歷史清單。 |
| **策略回測** (Strategy backtest) | 開啟回測視窗：一個 `StrategySpec` 形狀的表單（含單位與即時換算）、唯讀的執行時面板、資料預檢、執行前檢查 與 參數說明 分頁，以及摘要、指標、績效與滾動視窗、成本來源、權益曲線／圖、成交、調倉／訂單事件、資料品質、異常與失敗原因等結果分頁。 |
| **報告與歷史** (Reports & history) | 開啟歷史視窗：估算與回測清單、篩選、唯讀預覽與 Markdown 匯出，以及 回測比較（恰好選兩筆執行）並可匯出比較的 Markdown。 |

值得知道的行為：

- 分析視窗與 QDII 視窗都能在工作進行中關閉；關閉路徑最多等待 2 秒，之後丟棄任何
  遲到的訊息，而不是去動已銷毀的 widget。
- 子視窗都有註冊；關閉主視窗會一併關閉它們並停止輪詢計時器。
- 分頁上的分析按鈕是**交棒**入口（顯示剛才分析產生的估算）；估算分頁的
  「開啟即時估算」才是真正執行估算器的即時入口。

### 實作

- `fa/gui/app.py` 建立四個主區域（基金分析、QDII 估算、策略回測、報告與歷史）；
  `fa/gui/worker.py` 在 Tk 主執行緒之外執行長任務並透過佇列回報，搭配共用 worker
  bridge 與視窗註冊表。`fa/gui/navigation.py` 負責延遲載入的子視窗
  （`data_management_window`、`strategy_window`、`run_comparison_window`、
  `post_market`、`evaluation_window`、`experiment_window`、`validation_window`、
  `bundle_verify_window`、`multi_run_comparison_window`、`research_canvas`）。
- 回測視窗分頁：摘要, 指標, 績效分析, 滾動績效, 執行設定（唯讀）, 成本來源,
  權益曲線, 資產走勢, 交易明細, 異常, 調倉事件, 訂單明細, 資料品質, 資料預檢,
  執行前檢查, 參數說明, 失敗原因.
- `fa/gui/formatting.py` 讓數字／日期保持一致，且缺值時絕不印出 `0`；子視窗向主視窗
  註冊，關閉主視窗時會一併關閉並停止輪詢計時器。啟動只建好分析分頁，較重的 import
  等到需要它們的視窗出現才載入。

## 資料新鮮度

### Phase H 能力

- **七種狀態、一張政策表** —— `fresh` / `delayed` / `stale` / `missing` /
  `unavailable` / `blocked` / `not_expected`，判定依據是公布時點
  （`expected_available_at`），而不是只看牆上時鐘；這張 40 條的政策表涵蓋八個市場的
  五種資料類型。
- **要刷新，不要猜** —— 估算路徑讀取已儲存資料，向閘門詢問該刷新什麼，每個
  `(data_type, market, session)` 只下載一次，再重新讀取；刷新失敗的標的會被扣住，
  而不是用過期資料估價。資料一律只透過價格／匯率管線追加。
- **23/5 交易日** —— 美股序列的 bar 交易日由 `trade_date_for()` 決定，因此
  21:00–24:00 ET 的成交歸屬**下一個交易日**。在該日還沒走完 16:00 ET 收盤之前，
  閘門會說它「還沒公布」，而不是把正在跑的 session 當成新鮮資料；休市且資料
  落後一個 session 時回報 `stale:missed-update`，不再是 `not_expected`。
- **Append-only 刷新儲存** —— `refresh_items`、`provider_health` 與
  `freshness_policy_versions`（schema 13）記錄抓了什麼、來自哪個供應商、是否用了
  fallback；update／delete 由 trigger 擋下。
- **供應商契約與 fallback** —— `provider_protocol` / `provider_adapters` /
  `provider_chain` 定義 15 個欄位的回應、驗證新鮮度、basis 與可用性、退到次一個相容
  供應商，並把結果投影回舊有的 fetcher；`refresh_summary` 把結果收斂成一次執行。
- **唯讀報告** —— `--freshness-report [--freshness-output DIR]` 輸出資產、市場、刷新
  歷史與供應商健康度；GUI 的 資料管理 視窗有第五個分頁 新鮮度，含相同列數加上一個
  健康度面板。兩條路徑都不寫入。

### 實作

- `fa/data/freshness.py` 定義七種狀態、政策表與預期公布時點；
  `fa/data/refresh_coordinator.py`、`refresh_gate.py` 與 `market_refresh.py`
  決定並執行刷新；`fa/data/provider_protocol.py`、`provider_adapters.py` 與
  `provider_chain.py` 把供應商接到 15 欄契約並記錄 fallback；
  `fa/data/refresh_store.py` 以 append-only 方式寫入 `refresh_items`、
  `provider_health` 與 `freshness_policy_versions`。
- `fa/application/freshness_report.py::build_freshness_report` 組出唯讀報告；
  `fa/cli.py` 提供 `--freshness-report [--freshness-output DIR]`；
  `fa/gui/data_management_window.py` 顯示第五個「新鮮度」分頁與供應商健康度
  面板。兩條路徑都不寫入資料庫。

## 安裝

### 需求

- Python 3.10 或更新版本
- 網路連線（NAV 與持股取自 Eastmoney／天天基金网，價格、匯率與盤前盤後報價取自
  Yahoo Finance）
- `requirements.txt` 中的套件：`akshare`、`pandas`、`numpy`、`plotly`、
  `requests`、`yfinance`。AKShare 鎖在 `1.18.x` 線（`>=1.18.88,<1.19.0`），因為
  它的 archive 介面在各 minor 版本之間行為有變；1.18.88（Python 3.10）與 1.18.97
  （conda）已驗證過。
- Windows / macOS / Linux
- 選用：`pywebview`，用於內嵌的綜合報告（否則使用預設瀏覽器）

### 安裝步驟

```bash
git clone https://github.com/YOUR_USERNAME/fund-analyzer.git
cd fund-analyzer
```

**Windows** —— 連點 `install.bat`（會建立專案內的 `.venv`），或在終端機執行
`install.bat`。**macOS / Linux** —— `chmod +x install.sh && ./install.sh`。

等效的手動步驟：

```bash
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### 啟動器

`launch.vbs` 會在不開主控台視窗的情況下啟動 GUI。直譯器的解析順序如下（沒有寫死
任何機器特定的路徑）：

1. `python_path.txt`（第一個非空行 = `python.exe` 的完整路徑）
2. `.venv\Scripts\python.exe`
3. `venv\Scripts\python.exe`
4. `%USERPROFILE%\anaconda3\envs\quant-finance\python.exe`（legacy fallback）

每次啟動都會把時間戳、所選直譯器與行程輸出附加寫入 `launch_stdout.log`。

## 使用方式

用 `python fund_analyzer_gui.py`（或 `launch.vbs`）啟動 GUI；CLI 為
`python fund_analyzer.py <fund_code> [options]`。四個區域的逐步導覽、完整 CLI 選項表、
估算打分流程，以及唯讀的 `--freshness-report [--freshness-output DIR]` 報告，都在
[`docs/guides/usage.md`](docs/guides/usage.md)。

```bash
python fund_analyzer.py 017436 --start-date 2023-01-01 --end-date 2024-06-30 --show
python fund_analyzer.py batch-nav --codes 000369,004877,012553 --workspace-out D:\tmp\nav
```

`--end-date` 與 `--start-date` 對稱：省略時會追到最後一個可得交易日，若給的日期較晚
也會被夾到該日。注意此時寫出的 `output/<code>/<code>_daily_nav.csv` 只包含被截斷的
視窗；刪掉它或省略 `--end-date` 重跑即可還原完整序列。`batch-nav` 只下載 NAV
（不產生圖表或報告）、一律下載全量，並把每個 CSV 鏡射到 trend-labeling 工作區。

## 資料基礎設施

### 日曆與市場

美、中、港、日市場的規則驅動日曆：週末加上人工維護的假日表（美股 2023–2027；中、港、日 2023–2026）、具 DST
意識的盤別收盤，以及一個 `FallbackCalendar`（只看週末），每次使用時都會被標記。
其他交易所在本專案中沒有可靠的假日來源，所以會退化成 fallback，而不是假裝精確。

監控另有八個市場 profile（US、HK、JP、LSE、SIX、XETRA、EPA、AMS），各自有日曆、
時區、盤別與貨幣。報酬計算器涵蓋股票、股票 ETF、ETF、債券 ETF、現金與匯率，由
資產類別政策（`fa/models/asset_policy.py`）選擇。

### 價格與匯率

- **Point-in-time**：每一列價格／匯率都帶有 `available_at`、`availability_source`
  （`observed` / `vendor_timestamp` / `inferred` / `unknown`）以及產生它的帳本 id。
  `prices_as_of(ticker, as_of)` 與 `fx_as_of(currency, as_of)` 會同時套用
  `available_at <= as_of` **與** `replaced_at > as_of`，並以真正的 datetime 比較
  （不是 Julian day，其解析度約 47 µs）。
- **修訂**：重新下載若改變了已儲存的數字，會寫入一列 `price_revisions`；新值只從
  修訂時點起可見，所以舊的回測不會無聲地改變。
- **管線**：`price_pipeline.update_prices()` 與 `fx_pipeline.update_fx()` 下載一個
  視窗、填入可用性中介資料（盤別收盤 + 30 分鐘，匯率：下一個倫敦午夜 + 30 分鐘）、
  保留重疊、記錄修訂，並拒絕交易所／貨幣不符的情況。
- **顯示讀取與決策讀取**：`load_prices()` / `load_fx()` 供顯示用；回測與估算器只用
  PIT 查詢。

### SQLite

持久化儲存是 `data/database/fund_analyzer.db`（git 忽略；可用 `cfg["db_path"]`
覆寫）。Schema 版本 14、增量式 migration、WAL 模式。以寫入模式開啟它需要明確的
`allow_production=True`（見上面的防護）。

| 資料表群組 | 內容 |
| :--- | :--- |
| `funds`、`assets` | 基金中介資料與資產宇宙 |
| `holdings_snapshots`、`holdings` | 每個抓到的季度，含持股／揭露日期 |
| `holdings_snapshot_revisions`、`holdings_revision_assets` | 同季度修訂（v12）：每季度的頭仍留在 `holdings_snapshots`，歷史存於此 |
| `asset_symbol_mappings` | 每個資產的供應商代碼（v12） |
| `market_prices`、`price_revisions`、`fx_rates`、`fx_revisions`、`official_nav` | 價格、修訂帳本、匯率與官方 NAV 序列 |
| `estimation_runs`、`estimation_inputs`、`estimation_results` | 每次估算一組不可變的列 |
| `strategy_backtest_runs`、`_metrics`、`_trades`、`_equity` | 每次回測一組不可變的列 |
| `strategy_backtest_rebalances`、`_orders` | 每次調倉為何執行（或被略過）以及每筆嘗試的訂單做了什麼 |
| `strategy_backtest_quality` | 一次執行的資料品質報告 |
| `strategy_definitions` | 已儲存的 `StrategySpec` 定義（刪除其中一個絕不會刪除執行） |
| `backtest_results` | 估算對照官方 NAV 的打分 |
| `data_update_runs`、`strategy_versions` | 資料更新執行與已儲存的策略版本 |
| `research_experiments`、`research_experiment_runs`、`validation_studies`、`validation_folds`、`validation_trials` | 參數實驗與 walk-forward 驗證歷史 |
| `refresh_items`、`provider_health`、`freshness_policy_versions` | append-only 刷新儲存、供應商健康度與政策版本（schema 13） |
| `asset_sectors`、`news_searches`、`news_reports` | 板塊對應與快取的新聞搜尋／報告（schema 14） |

若資料庫無法開啟，分析仍可只靠檔案執行；資料庫是持久化層，不是依賴。

## 報告與歷史

- **回測報告** —— 一個 Markdown 渲染器，CLI（`scripts/backtest_report.py`）與 GUI
  歷史視窗共用；區段：身分／設定、績效、基準、曝險與回撤、滾動視窗、買賣分邊成本、
  權益曲線、成交、調倉、訂單、資料品質、異常、來源。
- **回測比較** —— 在歷史視窗（`回測比較`）恰好選兩筆執行，看身分、摘要、13 個指標
  含 `right − left` 差值、正規化到 100 的權益、品質與警告；同一視圖可匯出為
  `output/reports/<left>_vs_<right>.md`。比較絕不重跑回測，也絕不寫入資料庫。
- **估算報告** —— 官方 vs 估算 NAV、覆蓋率、資產貢獻、歸因、品質區塊（季度、範圍、
  揭露日期、價格類型、警告、來源）、前視狀態與來源。
- **歷史視窗** —— 估算與回測清單、篩選、唯讀預覽與匯出。每次查詢與匯出都讀取已儲存
  的執行；不會重算任何東西，且有測試斷言瀏覽之後列數與 JSON 檔不變。
- **匯出** —— `output/reports/<run_id>.md`、`<run_id>_estimate.md` 與
  `<left>_vs_<right>.md`（全在 `output/reports/` 下，不在基金資料夾）。

## 設定

### 環境變數

| 變數 | 預設 | 用途 |
| :--- | :--- | :--- |
| `FA_CACHE_TTL_DAYS` | `7` | 持股快取壽命（`<= 0` = 永不過期） |
| `FA_REQUEST_TIMEOUT` | `30` | 第三方 HTTP 的 socket 預設逾時 |
| `FA_LOG_FILE` | `fund_analyzer.log` | 日誌檔路徑 |
| `FA_STALE_SESSIONS_WARN` | `0` | 過期盤別數超過此值會被標記 |
| `FA_STALE_SESSIONS_EXCLUDE` | `3` | 過期盤別數達此值（含）以上會被排除 |
| `FA_STALE_SESSIONS_MAX` | `10` | 超過此值報價視為缺漏 |
| `FA_CASH_ASSUMPTION_RATE` | `0.0` | 現金持股未宣告利率時使用的利率 |
| `FA_FX_PIPELINE` | `1` | 估算時使用持久化的 PIT 匯率管線 |
| `FA_FX_TIMEZONE` | `Europe/London` | Yahoo 匯率 bar 所屬的日曆日 |
| `FA_FX_AVAILABILITY_LAG_MINUTES` | `30` | bar 在下一個倫敦午夜後幾分鐘公布 |
| `FA_PRICE_AVAILABILITY_LAG_MINUTES` | `30` | bar 在盤別收盤後幾分鐘公布 |
| `FA_PRICE_OVERLAP_SESSIONS` | `5` | 在最後一筆已儲存價格之前重新下載的交易日數 |
| `FA_PRICE_OVERLAP_CALENDAR_DAYS` | `12` | 該重疊的日曆天下限 |
| `FA_PRICE_DEFAULT_YEARS` | `2` | 首次下載的預設歷史長度 |
| `FA_US_OVERNIGHT_ENABLED` | `1` | 設 `0` 可關閉 23/5 session 模型（回到四段日曆） |
| `FA_US_OVERNIGHT_FROM` | `2026-12-06 21:00 ET` | 23/5 規則開始生效的即時 |
| `FA_ALPACA_KEY_ID` / `FA_ALPACA_SECRET` | 未設 | 選用的 Alpaca 資料 key，用於隔夜（BOATS）報價；優先於「設定」中儲存的值 |
| `FA_BACKTEST_COMMISSION_BPS` | `5` | 手續費，以名目金額的 bps 計 |
| `FA_BACKTEST_MIN_COMMISSION` | `0.0` | 每筆訂單的最低手續費（人民幣） |
| `FA_BACKTEST_SLIPPAGE_BPS` | `10` | 不利滑價，以 bps 計（記為成本） |
| `FA_BACKTEST_FX_SPREAD_BPS` | `20` | 非人民幣部位的匯率價差，以 bps 計 |
| `FA_BACKTEST_RISK_FREE_RATE` | `0.02` | Sharpe/Sortino 使用的無風險利率 |
| `FA_BACKTEST_DECISION_LAG_MINUTES` | `30` | 收盤後幾分鐘該收盤價變為可見 |
| `FA_BACKTEST_EXECUTION_LAG_SESSIONS` | `1` | 決策與成交之間的盤別數 |
| `FA_BACKTEST_FRACTIONAL_SHARES` | `1` | 允許 6 位小數的零碎數量 |
| `FA_BACKTEST_AUTO_BACKFILL` | `0` | 期間沒有資料時，不經確認對話框直接啟動執行前補齊（回測本身絕不會自己跑起來） |

內嵌在 `StrategySpec` 中的 `CostModel` 優先於 `FA_BACKTEST_*` 的成本預設值；實際
使用的執行時數值會顯示在回測視窗中，且屬於執行身分的一部分。

### AI 供應商（LLM）與 API Key

板塊新聞與大事回顧都需要一個 LLM。供應商由你選，金鑰只存在本機使用者設定檔，
不進版控；預設是 DeepSeek。

| 供應商 | id | 預設模型 | 端點 |
| :--- | :--- | :--- | :--- |
| DeepSeek | `deepseek` | `deepseek-flash` | `https://api.deepseek.com` |
| 智譜 GLM | `glm` | `glm-4.5` | `https://open.bigmodel.cn/api/paas/v4` |
| 月之暗面 Kimi | `kimi` | `kimi-k2` | `https://api.moonshot.ai/v1` |
| 阿里雲通義千問 | `qwen` | `qwen-plus` | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| OpenAI | `openai` | `gpt-4.1` | `https://api.openai.com/v1` |
| Google Gemini | `gemini` | `gemini-2.5-pro` | `https://generativelanguage.googleapis.com/v1beta/openai/` |

| 供應商 | 搜尋能力 | 備註 |
| :--- | :--- | :--- |
| `deepseek` | 原生搜尋 API＋抓正文 | 預設供應商；另接受舊的環境變數名 |
| `glm` | `/web_search` | 金鑰形如 `id.secret`，不檢查 `sk-` 前綴 |
| `kimi` | `/tools/search` | |
| `qwen` | 沒有可用的搜尋來源 | 新聞檢索自動回退 DeepSeek |
| `openai` | Responses `web_search` | 組織需完成驗證，未開通時回退 |
| `gemini` | Google grounding | 金鑰形如 `AIza...`，不檢查 `sk-` 前綴 |

設定檔記住選定的供應商與每家的金鑰：

```json
{"llm": {"provider": "deepseek",
         "providers": {"deepseek": {"api_key": "...", "base_url": "...",
                                    "model": "deepseek-flash"}}}}
```

`base_url` 與 `model` 可省略（用上表的預設端點與預設模型）。舊檔只有
`{"deepseek": {"api_key": "..."}}` 時會讀成 `provider = deepseek`，升級後不必手改。

| 位置 | 路徑／名稱 |
| :--- | :--- |
| 設定檔 | `%APPDATA%\FundAnalyzer\config.json`（Windows）、`~/.config/fund_analyzer/config.json`（macOS/Linux） |
| 覆寫目錄 | `FA_CONFIG_DIR` |
| 環境變數（優先於設定檔） | `FA_<ID>_API_KEY`：`FA_DEEPSEEK_API_KEY`、`FA_GLM_API_KEY`、`FA_KIMI_API_KEY`、`FA_QWEN_API_KEY`、`FA_OPENAI_API_KEY`、`FA_GEMINI_API_KEY`；DeepSeek 另接受 `DEEPSEEK_API_KEY` |

GUI：`設定` → **AI 模型**

1. 供應商下拉選一家；切換只把未存的輸入暫存在記憶體，按 `儲存` 才寫檔。
2. 貼上 API Key。留白 = 不修改已儲存的金鑰。
3. 模型可留空（＝該家預設模型）；進階列的 Base URL 留空 = 用預設端點。
4. 按 `儲存` 立即生效，不必重啟：下一次新聞檢索與事件歸因就改用該供應商。
5. `測試連線` 會打一次該家的模型清單，錯的金鑰當場失敗；`清除此供應商金鑰` 只刪
   這一家的金鑰。

回退規則（都會寫一行日誌，不會靜默）：

- **沒有可用的搜尋** —— `qwen` 在相容模式下沒有搜尋端點，搜尋步驟改用 DeepSeek，
  摘要仍用 `qwen`。
- **缺金鑰** —— 該供應商在設定檔與環境變數都沒有金鑰時，搜尋回退 DeepSeek；連
  DeepSeek 也沒有金鑰時，報告停在該步，訊息指向 `設定` → AI 模型。
- **OpenAI 未開通** —— 組織未完成驗證時回應 403，視為「此能力不可用」並回退
  DeepSeek。

快取跟著供應商走：`news_searches.cache_key` 含供應商 id，換供應商會重新搜尋，不會
沿用前一家的結果。

設定檔以原子方式寫入（`mkstemp` + `os.replace`，平台支援時權限 `0600`）；金鑰
不會寫進日誌、錯誤訊息或報告。

**命令列（僅 DeepSeek）** —— 輔助腳本仍只處理 DeepSeek：

- `python scripts/set_api_key.py --set`（或 `--show` / `--test` / `--clear`）寫的是
  `llm.providers.deepseek.api_key`，並同步舊的 `deepseek.api_key` 欄位。`--test`
  會真的發出一次 `GET /v1/models` 呼叫。
- 單次執行或 CI 可匯出 `FA_DEEPSEEK_API_KEY`。

新聞報告的其他變數（DeepSeek 專屬的三個只作用在 DeepSeek 路徑）：

| 變數 | 預設 | 用途 |
| :--- | :--- | :--- |
| `FA_NEWS_MODEL` | `deepseek-flash` | DeepSeek 摘要使用的模型 id（其他供應商用設定檔的模型或預設） |
| `FA_NEWS_WINDOW_DAYS` | `7` | 新聞回看視窗 |
| `FA_NEWS_MAX_SECTORS` | `5` | 每份報告涵蓋的板塊數，依持股權重 |
| `FA_NEWS_THINKING` | 關 | `on` 重新啟用模型思考 |
| `FA_NEWS_DEBUG_PROMPTS` | 關 | `1` 另寫 `<code>_news_report.prompts.json` |
| `FA_DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek 端點覆寫 |
| `FA_DEEPSEEK_TIMEOUT` | `60` | DeepSeek 每次請求逾時秒數（5–300） |

### 日誌檔

| 檔案 | 寫入者 | 內容 |
| :--- | :--- | :--- |
| `fund_analyzer.log` | 兩個入口 | Python 日誌（INFO/DEBUG），2 MB × 3 輪替 |
| `launch_stdout.log` | `launch.vbs` | 啟動標頭 + 行程輸出 |
| `gui_debug.log` | `pythonw.exe` 下的 GUI | stdout/stderr fallback |
| `crash.log` | GUI | 未捕捉例外／Tk callback 錯誤的 Python traceback |
| `fatal.log` | GUI | 原生函式庫中止行程時的 `faulthandler` dump |

## 輸出與資料政策

結果寫在 `output/<fund_code>/` 下：

```
017436_daily_nav.csv               raw NAV (also the NAV cache)
017436_trend.html                  NAV trend
017436_holdings_raw.csv            holdings cache
017436_holdings_clean.csv          latest quarter only
017436_holdings_pie.html           donut (top 10 + 其他（未披露）)
017436_daily_nav_sma_boll.csv      NAV + all indicators
017436_nav_sma_boll.html           interactive indicator chart
017436_risk_metrics.html           risk metrics
017436_excess_return.html          cumulative excess return
017436_summary.json                success flag, metrics, file list
017436_master_report.html          combined report (GUI)
017436_qdii_holdings.csv           QDII portfolio (weights + dates)
017436_qdii_estimate.json          latest estimate with its inputs
017436_qdii_estimate_inputs.json   per-run input snapshots (keyed by run_id)
017436_qdii_estimates.csv          one row per estimate, later scored
```

規則：

- 輸出目錄**絕不會在開始時被清空**；舊執行產生的衍生報告只在成功執行之後才被清掉。
- `summary.json` 在成功之後才寫，所以 `"success": true` 是有意義的。
- 持股只有最新季度；未揭露的其餘部分絕不會被正規化掉。
- `data/` 在 git 中是個空骨架（`cache/`、`database/`、
  `exports/{backtests,estimations,holdings}/`）；實際的 DB、快取與輸出都被忽略。

兩個腳本守住這條界線：

```bash
python scripts/clean_runtime_files.py            # list what would be removed
python scripts/clean_runtime_files.py --apply    # remove caches and scratch dirs
python scripts/package_project.py --mode review  # → dist/fund_analyzer_review.zip
```

## 測試與程式碼品質

測試套件使用標準庫（`unittest`），也能在 `pytest` 下執行：

```bash
python -m unittest discover -s tests -t .
python -m pytest -q          # pytest.ini limits collection to tests/
```

- **Python 3.10** —— 206 個模組、約 3,700 個測試、`OK`（0 失敗、0 錯誤、1 略過）。
  序列執行 `python -m unittest discover -s tests -t .` 約需 1,400 秒；
  `python scripts/run_tests_parallel.py --jobs 8` 每個子行程跑一個模組，約需
  500–650 秒，結果完全相同。
- **里程碑與發布執行必須把 GUI 模組序列化。** 執行
  `python scripts/run_tests_parallel.py --jobs 8 --serial-modules '<comma-separated
  list of every tests.test_gui_* module>'`；glob 會被拒絕，所以請明確列出那 27 個
  模組名稱。少了它，Tk teardown 的競態會產生假失敗
  （`application has been destroyed`、`Tcl_AsyncDelete`）。細節與產生清單的
  PowerShell 片段在
  [`docs/development/test_runner.md`](docs/development/test_runner.md)。
- 已文件化核心模組的覆蓋率：**99.4 %（704/708）**，以
  `python scripts/coverage_core.py`（標準庫 tracer，不依賴 `coverage`）於 Stage E
  期間 **2026-11-21** 量測；這個數字早於 Stage F、G、QDII 與 monitor 模組
  （此後未重新量測）。逐模組表與剩下四行防禦性程式碼在
  [`docs/development/stageE_coverage.md`](docs/development/stageE_coverage.md)。
- `python -m compileall -q fa fund_analyzer.py fund_analyzer_gui.py` 可通過。
- 測試套件需要專案依賴：import `akshare` 的模組沒有它就無法 import，而乾淨的直譯器
  會回報 import 錯誤，而不是測試失敗。

涵蓋範圍：設定與工具；NAV／持股／基準抓取；指標與風險指標；日曆與價格對齊；SQLite
migration 與 PIT／修訂查詢；報酬計算器與投資組合估值；QDII 估算端到端及其匯率接線；
QDII 資料品質檢查、品質政策、準確度評估與資產類別政策；盤後監控（盤別、報價、匯率
貢獻、快照、歷史評估、八個市場 profile）；回測模型、PIT 存取、成本、引擎、指標、基準、
runner、動能暖機／觀測與品質；估算、回測、報告、策略與補齊的應用服務；報告渲染器、
績效分析與回測比較；以及 GUI worker、格式化、導覽、生命週期、啟動防護、回測表單、
績效／品質／事件分頁、策略管理員、比較視窗、盤後監控視窗、評估視窗、資料新鮮度
（狀態機、閘門、儲存、供應商鏈、摘要、CLI 報告、第五個 GUI 分頁）與檢視模式測試。

已驗證的第二環境：Python 3.11.16（conda）+ pytest 9.2.0 —— 同樣的測試皆通過，除了
`test_gui.py::…test_analysis_result_is_marshalled_to_main_thread`，在該組建上 Tk 無法
在 pytest 內被建立兩次
（`_tkinter.TclError: invalid command name "tcl_findLibrary"`）；它在 3.10 的
`unittest` 下會通過，且 GUI 程式碼不受影響。在受限的沙箱下，conda 直譯器可能需要
暫存檔的寫入權限（`PermissionError`）；一般使用者安裝不受影響。

## 疑難排解

常見失敗 —— Eastmoney `SSLEOFError` / TLS handshake、受 `FA_REQUEST_TIMEOUT` 限制的
卡住、`ModuleNotFoundError`、一開就關的 GUI、打不開的綜合報告 —— 以及如何閱讀
`crash.log` / `fatal.log`，都涵蓋在
[`docs/guides/troubleshooting.md`](docs/guides/troubleshooting.md)。

## 基準參照

| 指數 | 代碼 | 市場 |
| :--- | :--- | :--- |
| 納斯達克100 | `.NDX` | US |
| 標普500 | `.INX` | US |
| 道瓊斯工業 | `.DJI` | US |
| 滬深300 | `sh000300` | CN |
| 中證500 | `sh000905` | CN |
| 創業板指 | `sz399006` | CN |
| 上證指數 | `sh000001` | CN |
| 恒生指數 | `HSI` | HK |
| 恒生中國企業 | `HSCEI` | HK |

`--benchmark-market auto` 會從代碼形狀偵測市場：

```
.NDX        →  starts with .        →  us
sh000300    →  starts with sh/sz/bj →  cn
HSI         →  neither              →  hk
```

```bash
python fund_analyzer.py 017436 --benchmark .NDX --benchmark-market auto --show
python fund_analyzer.py 000051 --benchmark sh000300 --benchmark-market auto --show
python fund_analyzer.py 005827 --benchmark HSI --benchmark-market auto --show
python fund_analyzer.py 017436 --benchmark "" --show
```

兩條不同的路徑共用同一份代碼：

- **基金分析** 即時抓取指數報價，而且**不**把它寫入資料庫。
- **回測** 只從 `market_prices` 讀取 PIT 列。基準必須先灌入
  （`python scripts/ingest_market_data.py --benchmarks .NDX
  --currencies USD --years 3`）；否則執行會記錄
  `benchmark-unavailable: .NDX: 資料庫沒有任何價格紀錄`，超額報酬指標會留空，報告
  會寫
  `No benchmark comparison: the requested index has no usable stored data (…)`
  而不是假裝沒有要求基準。`.NDX` 還需要美元匯率歷史才能換成人民幣，而別名 `NDX`、
  `^NDX`、`NDX.US`、`NASDAQ100` 與 `NASDAQ-100` 都會存成 `.NDX`。

## 專案結構

```
fund_analyzer/
├── fund_analyzer.py            CLI entry point (thin shim)
├── fund_analyzer_gui.py        GUI entry point (owns the pythonw stderr guard)
├── yf_helper.py                yfinance helper, run in a child process
├── README.md                   Short five-module overview (English)
├── README.zh-TW.md             Short overview (Traditional Chinese, this document)
├── README_DETAILED.md          Full reference (English)
├── README_DETAILED.zh-TW.md    Full reference (Traditional Chinese)
├── BACKTEST_GUIDE.md           Backtest manual: parameters, data needs, common errors
├── fa/
│   ├── application/            estimation · backtesting · reporting ·
│   │                           strategies (F6) · data_backfill (pre-run and
│   │                           gap-driven backfill) · evaluation (QDII-D4) ·
│   │                           data_management · experiments · research_reports ·
│   │                           strategy_runs · validation · currency_comparison ·
│   │                           freshness_report (H6) · database_admin
│   ├── analysis/               technical · risk · valuation_dates ·
│   │                           price_alignment · nav_estimator ·
│   │                           estimation_backtest · post_market ·
│   │                           market_monitor · monitor_snapshot ·
│   │                           monitor_evaluation · nav_evaluation ·
│   │                           news_report · event_review · event_attribution ·
│   │                           returns/ · valuation/
│   ├── backtesting/            models · data_access · engine · costs ·
│   │                           benchmark · metrics · runner · warmup (F1) ·
│   │                           momentum_observations (F1) · quality (F3)
│   ├── data/                   nav · holdings · holdings_service · qdii_holdings ·
│   │                           qdii_pit · qdii_market · aum · benchmark ·
│   │                           asset_classifier · fund_info · fx · fx_quote ·
│   │                           fx_provider · fx_pipeline · price_provider ·
│   │                           price_pipeline · price_canonical · providers ·
│   │                           extended_hours_provider · intraday_provider ·
│   │                           intraday_repository · quote_repository ·
│   │                           quality_checks · quality_policy · ticker_mapping ·
│   │                           provider_health · coverage · revision_reasons ·
│   │                           freshness (H1) · refresh_coordinator (H2) ·
│   │                           refresh_gate (H3) · market_refresh (H3) ·
│   │                           provider_protocol (H5) · provider_adapters (H5) ·
│   │                           provider_chain (H5) · refresh_summary (H5) ·
│   │                           refresh_store (H4) ·
│   │                           estimation_storage · sectors · deepseek ·
│   │                           alpaca_provider · market ·
│   │                           database/{connection,schema,repository,guard,holdings_history}
│   ├── llm/                    base · presets · registry · search ·
│   │                           deepseek_provider · openai_compat
│   ├── market/                 profiles · multi_market · quotes · session
│   ├── gui/                    app · navigation · worker · formatting · theme ·
│   │                           qdii_estimate · backtest_window ·
│   │                           history_window · strategy_window (F6) ·
│   │                           run_comparison_window (F7) ·
│   │                           post_market · evaluation_window ·
│   │                           data_management_window · experiment_window ·
│   │                           validation_window · bundle_verify_window ·
│   │                           multi_run_comparison_window · research_canvas ·
│   │                           crash · launcher
│   ├── models/                 asset · asset_policy · holding · market_data ·
│   │                           return_result · estimation
│   ├── reporting/              backtest_report · estimation_report ·
│   │                           evaluation_report · performance (F5) ·
│   │                           run_comparison (F7) · research_report ·
│   │                           research_bundle · research_charts · research_svg ·
│   │                           multi_comparison · currency_conversion ·
│   │                           data_reference · chart_geometry · experiment_csv
│   ├── utils/                  logging_setup · net · cache · dates · tickers ·
│   │                           calendar · calendars/{base,china,us,hong_kong,japan} ·
│   │                           coverage · data_quality · zh (簡→繁顯示轉換)
│   ├── viz/                    charts · master · news · event_review
│   ├── cli.py  config/ (__init__, user_config)  errors.py  pipeline.py
├── config/backtests/           example StrategySpec files
├── scripts/                    analysis/acceptance/maintenance/packaging helpers
│                               (ingest_market_data · backtest_report ·
│                               coverage_core · run_tests_parallel ·
│                               upgrade_production_to_schema12 · build_*_package)
├── tests/                     206 modules (test_*.py), stdlib unittest
├── docs/
│   ├── guides/                       start here: usage · QDII · monitor ·
│   │                                 troubleshooting · document_index
│   ├── technical_specification/V2/   design documents and specifications
│   ├── technical_specification/G/    G-stage specs (G0–G6)
│   └── development/                  roadmap, acceptance matrix, per-batch
│                                     evidence (v24_evidence/, g_evidence/),
│                                     QDII and monitor batch notes, review
│                                     records, release manifest, backlog
├── data/                       empty skeleton (cache, database, exports)
├── install.bat / install.sh · launch.vbs · requirements.txt · pytest.ini
```

`fund_analyzer.py` / `fund_analyzer_gui.py` 只是讓歷史入口點繼續存在；所有邏輯都在
`fa/`，一個模組一個職責。`fa/gui/` 絕不會被 CLI import：`fa/cli.py` 與
`fa/pipeline.py` 保持 headless，`fa/gui/__init__.py` 惰性暴露 `main()`。每個子套件都
有 `__init__.py`；`yf_helper.py` 必須留在 `fund_analyzer.py` 旁邊，因為所有 yfinance
呼叫都在子行程中執行，這樣 yfinance 內部的原生崩潰才不會把主程式拖垮。

執行時產生的檔案（git 忽略）：上述輸出、實際的資料庫、五個日誌檔，以及
`python_path.txt`（`launch.vbs` 的選用直譯器覆寫）。

## 開發文件

| 文件 | 用途 |
| :--- | :--- |
| [`README.md`](README.md) / [`README.zh-TW.md`](README.zh-TW.md) | 五個模組的簡短概覽（英文／繁體中文） |
| [`README_DETAILED.md`](README_DETAILED.md) / [`README_DETAILED.zh-TW.md`](README_DETAILED.zh-TW.md) | 本完整參考（英文／繁體中文） |
| [`BACKTEST_GUIDE.md`](BACKTEST_GUIDE.md) | 回測手冊：參數意義、資料需求、常見錯誤 |
| [`docs/development/fund_analyzer_project_overview.md`](docs/development/fund_analyzer_project_overview.md) | 專案概覽、計畫與目前狀態（交接文件） |
| [`docs/development/v24_acceptance_matrix.md`](docs/development/v24_acceptance_matrix.md) | Stage 0/A/B/C/D/E 驗收矩陣，含逐項證據 |
| [`docs/development/v24_evidence/`](docs/development/v24_evidence/) | 每個批次的驗收證據：V2.4 Stage A–E（`A-*.md`…`E-*.md`、截圖）與 Stage F（`F1-1.md`…`F7.md`、`F4/`–`F7/` 截圖、匯出的報告） |
| [`docs/development/backtest_auto_backfill.md`](docs/development/backtest_auto_backfill.md) | 執行前與缺口驅動的補齊：規則、訊息、複製資料庫證據、限制 |
| [`docs/development/backtest_data_coverage_fixes.md`](docs/development/backtest_data_coverage_fixes.md) | 基準訊息、執行前覆蓋率檢查與異常摘要的修正 |
| [`docs/development/stageE_coverage.md`](docs/development/stageE_coverage.md) | 逐模組覆蓋率與缺漏行號（Stage E，2026-11-21） |
| [`docs/development/stageE_bt_matrix.md`](docs/development/stageE_bt_matrix.md) | BT-01…BT-14 回測證據矩陣 |
| [`docs/development/release_manifest_v2.4.0.md`](docs/development/release_manifest_v2.4.0.md) | Tag/commit、測試環境、覆蓋率、產物驗證 |
| [`docs/development/backlog.md`](docs/development/backlog.md) | 給下一位開發者的非阻擋事項 |
| [`docs/development/qdii_d1_holdings.md`](docs/development/qdii_d1_holdings.md) | QDII-D1：同季度持股修訂、揭露日期、範圍、資產對應 |
| [`docs/development/qdii_d2_data_quality.md`](docs/development/qdii_d2_data_quality.md) | QDII-D2：資料品質檢查及其原因碼 |
| [`docs/development/qdii_d3_quality_policy.md`](docs/development/qdii_d3_quality_policy.md) | QDII-D3：品質政策、評級與阻擋原因 |
| [`docs/development/qdii_d4_evaluation.md`](docs/development/qdii_d4_evaluation.md) | QDII-D4：對照已公布 NAV 的準確度評估 |
| [`docs/development/qdii_d5_asset_classes.md`](docs/development/qdii_d5_asset_classes.md) | QDII-D5：資產類別政策與報酬計算器選擇 |
| [`docs/development/monitor_m2_market_data.md`](docs/development/monitor_m2_market_data.md) | Monitor-M2：市場資料、報價與供應商健康度 |
| [`docs/development/monitor_m3_fx_contribution.md`](docs/development/monitor_m3_fx_contribution.md) | Monitor-M3：匯率貢獻與覆蓋率 |
| [`docs/development/monitor_m4_gui.md`](docs/development/monitor_m4_gui.md) | Monitor-M4：盤後監控視窗 |
| [`docs/development/monitor_m5_snapshot_evaluation.md`](docs/development/monitor_m5_snapshot_evaluation.md) | Monitor-M5：快照儲存與歷史評估 |
| [`docs/development/monitor_m6_multi_market.md`](docs/development/monitor_m6_multi_market.md) | Monitor-M6：八個市場 profile、供應商閘門、逐市場匯率 |
| [`docs/development/23_5_session.md`](docs/development/23_5_session.md) | 23/5：`OVERNIGHT`／`PAUSE` 狀態、交易日口徑、2027 行事曆 |
| [`docs/development/23_5_qdii.md`](docs/development/23_5_qdii.md) | 23/5：QDII `awaiting-close`、bar 定稿、`end` 剪裁、untimed 列 |
| [`docs/development/23_5_gate.md`](docs/development/23_5_gate.md) | 23/5：刷新閘門、新鮮度與休市落後資料 |
| [`docs/development/23_5_monitor.md`](docs/development/23_5_monitor.md) | 23/5：隔夜報價能力缺口、Alpaca 接線、快照評分規則 |
| [`docs/development/23_5_alpaca.md`](docs/development/23_5_alpaca.md) | 23/5：opt-in Alpaca BOATS provider、端點與憑證優先序 |
| [`docs/development/23_5_go_live_checklist.md`](docs/development/23_5_go_live_checklist.md) | 上線後校準：何時跑探針、判定表、回滾等級 |
| [`docs/development/23_5_readonly.md`](docs/development/23_5_readonly.md) | 已存估算的唯讀契約（`mode=ro`、不隱式 migration） |
| [`docs/development/qdii_monitor_e2e_acceptance.md`](docs/development/qdii_monitor_e2e_acceptance.md) | QDII 與 monitor 情境的端到端驗收矩陣 |
| [`docs/development/database_safety.md`](docs/development/database_safety.md) | 生產資料庫防護、唯讀規則與 schema-12 升級 |
| [`docs/development/test_runner.md`](docs/development/test_runner.md) | 平行測試 runner、一致性規則與 GUI 序列化要求 |
| [`docs/development/data_freshness.md`](docs/development/data_freshness.md) | Phase H：新鮮度狀態與政策、刷新閘門／儲存、供應商鏈、CLI 與 GUI 報告 |
| [`docs/development/incident_20261129_production_db_write.md`](docs/development/incident_20261129_production_db_write.md) | 事故紀錄：一次對生產資料庫的意外寫入 |
| [`docs/guides/usage.md`](docs/guides/usage.md) | 入口：GUI 逐步導覽與完整 CLI 參考 |
| [`docs/guides/qdii_usage.md`](docs/guides/qdii_usage.md) | QDII 使用：持股修訂、資料品質、品質政策、準確度評估、資產類別 |
| [`docs/guides/monitor_usage.md`](docs/guides/monitor_usage.md) | 盤後監控使用：盤別、報價、匯率貢獻、快照 |
| [`docs/guides/troubleshooting.md`](docs/guides/troubleshooting.md) | 失敗徵兆、日誌檔與修正方式 |
| [`docs/technical_specification/V2/`](docs/technical_specification/V2/) | 規格：roadmap、資料庫 schema、測試、匯率管線、回測引擎、GUI 整合 |
| [`docs/guides/document_index.md`](docs/guides/document_index.md) | `docs/` 下每份文件與證據檔的索引 |

完整的回測設計（指紋內容、執行規則、指標定義）在 `10_v232_backtest_engine.md`；
GUI 契約是 `11_v24_gui_integration.md`；資料庫規則在 `04_database_schema.md`。

## 免責聲明

本工具僅供**教育與研究用途**。資料取自公開來源（經由 AKShare 的 Eastmoney、
Sina、Yahoo Finance），可能延遲或不準確。本文件任何內容都不構成投資建議。

## 致謝

- 資料：[AKShare](https://github.com/akfamily/akshare) / 天天基金网 / [yfinance](https://github.com/ranaroussi/yfinance)
- 圖表：[Plotly](https://plotly.com/python/)
- GUI：Tkinter / pywebview
- 大部分實作是在 AI 協助下撰寫（DeepSeek 模型）

## 授權

本專案採用雙重授權：

- **開源 —— [GNU AGPL-3.0-or-later](./LICENSE)。** 你可以使用、修改與散布，前提是
  衍生作品以相同授權釋出，且若你把修改版作為網路服務運行，必須向使用者提供其原始碼。
  這阻擋了閉源再散布，並包含明示的專利授權。
- **商業授權。** 若需閉源使用、嵌入專有產品，或任何與 AGPL 不相容的條款，可向著作權
  人取得另外的商業授權。

商標與品牌**不**在任一授權的涵蓋範圍內；請見 [`TRADEMARK.md`](TRADEMARK.md)。
外部貢獻需同意 [`CLA.md`](CLA.md)；請見 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

2026-12-04 之前發布的版本係以 MIT 授權散布，並仍依該條款提供。

本工具不構成投資建議；請見 [免責聲明](#免責聲明)。
