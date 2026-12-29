<div align="right">
  <a href="README.md">English</a> · <strong>繁體中文</strong> · <a href="README_DETAILED.zh-TW.md">完整參考</a>
</div>

# 基金分析器 — 簡短概覽

一套給中國公募基金用的本機桌面工具。它把公開來源的資料讀進同一個 SQLite
資料庫，接著回答關於某檔基金的問題、估算 QDII 基金缺漏的 NAV、在延長交易
時段盯住海外持股，並用 point-in-time 資料回測規則型策略。另外，只要你提供
自己的 AI 供應商 key，它也能收集近期板塊新聞，並用 AI 解釋近期的 NAV 波動。

一切都在你的機器上執行；沒有伺服器，也沒有帳號。它會連上公開的市場資料與
新聞來源，且僅限於你輸入自己的 key 後按下新聞或事件回顧按鈕的那一刻，才連到
你設定的 AI 供應商。預設是 DeepSeek；也支援 GLM、Kimi、Qwen、OpenAI 與 Gemini。

## 功能

### 1. 基金分析
- NAV 歷史，附互動式圖表、縮放與基準比較。
- 最新揭露季度：前十大持股、權重與未揭露比重。
- 技術指標（SMA / BOLL / RSI / MACD，外加以 NAV 為基礎的替代指標）。
- 風險指標：年化報酬與波動度、Sharpe、Sortino、Calmar、資訊比率、追蹤
  誤差、最大回撤、AUM。
- 每檔基金一份合併的 HTML 報告。
- 選用的 `--start-date` / `--end-date` 追蹤區間（結束日晚於最後可得日會被
  夾到該日），以及一次只下載 NAV、不產生圖表或報告的 `batch-nav` 子指令，
  可同時處理多檔基金。

### 2. QDII NAV 估算
QDII 基金的 NAV 晚一天公布。估算器用已經公開的投資組合、海外收盤價與匯率
變動來補上這個缺口。
- 每個估算都會回報 **coverage**：覆蓋率 46 % 的估算會標成 `partial`，絕不會
  標成 `estimated`，並印出未覆蓋的權重。
- 逐檔持股貢獻，以及本地 / 匯率歸因，讓你看得出究竟是什麼推動了這個數字。
- 資料品質等級與一長串原因代碼（價格過期、缺匯率、不支援的資產類別、
  look-ahead 風險……）。
- 官方 NAV 永遠不會被覆寫；每次執行都會存下一份可重放的輸入快照，之後能
  重新評分。
- **收盤未定稿就不估** —— 目標海外交易日還沒走完 16:00 ET 收盤時，估算會回
  `awaiting-close` 並明說「延後估算（目標交易日尚未收盤）」，而不是印出一個
  數字；隔夜與盤後價格永遠不會被當成那個收盤價。
- **準確度評估**會用已公布的 NAV 對儲存的估算打分（MAE / RMSE / bias /
  MAPE / P50–P95、覆蓋率分桶、分組），並且在樣本少於 20 筆時拒絕宣稱有
  預測力。
- **資產類別政策**決定每一筆持股適用哪個報酬模型（equity、equity ETF、
  ETF、bond ETF、cash、money market、bond、other fund、derivative），沒有
  任何模型適用時會回報原因；不支援的類別保持可見，計入未覆蓋權重。

### 3. QDII 盤後監控
海外市場開盤時，監控器會盯住基金已揭露的持股，在中國 NAV 公布之前顯示這檔
基金正在做什麼。
- 涵蓋 **US / HK / JP** 市場的盤前與盤後報價。
- 覆蓋率、加權貢獻與逐檔持股狀態，讓低覆蓋率的數字永遠不會被當成整檔基金
  的估算來呈現。
- 依 session 狀態判斷的資料新鮮度（含隔夜 `OVERNIGHT` 與維護空窗 `PAUSE`）、
  匯率貢獻，以及各市場的資料新鮮度門檻。
- **Nasdaq 23/5** —— 自 2026-12-06 21:00 ET 起，美股盤別有五段：隔夜
  21:00–04:00、盤前、常規、盤後，以及 20:00–21:00 維護空窗。21:00–24:00 ET
  的成交歸屬**下一個交易日**，但 NAV 錨點仍是 16:00 ET 收盤價——隔夜成交
  永遠不會動到它。
- **隔夜報價誠實地缺** —— 預設行情來源沒有 21:00–04:00 的 bar，所以監控會
  顯示「行情來源不提供隔夜資料」，而不是造一個價格。選用的免費 Alpaca key
  （BOATS feed，延遲約 15 分鐘）可以補上這個缺口；key 可在「設定」輸入，或
  用 `FA_ALPACA_KEY_ID` / `FA_ALPACA_SECRET`。
- **照樣記錄，但不計分** —— 隔夜與維護空窗的快照仍會存下來供稽核，但由一份
  明確的資格清單排除在評分之外。監控視窗現在是 17 欄（新增成交價與成交
  基準；收盤定稿前顯示 `--`）。
- 快照存放在另一個快取資料庫，之後可以用已公布的 NAV 來評分，讓你檢查
  監控器當時判斷得對不對。
- 定義了八種市場設定檔；無法驗證假期曆的交易所會標成 `blocked` /
  `UNKNOWN`，而不是靠猜。

### 4. 策略回測
- 一份 `StrategySpec`（JSON 或 GUI 表單）：universe、weighting、再平衡
  規則、成本、benchmark、capital。
- 決策只能看到在那個時點**已經公布**的價格與匯率；修訂會版本化，絕不會
  悄悄覆寫歷史。
- 儲存的執行紀錄、績效分析、滾動視窗、執行比較與 Markdown 報告。
- 已儲存的策略版本、參數實驗、walk-forward 驗證、研究報告與可驗證研究包。
- 資料覆蓋與缺口補齊：資料管理 會顯示覆蓋與缺口並更新價格／匯率；
  「補齊資料並重新檢查」（執行前）或「補齊本次缺口」（執行後，只處理覆蓋率
  低於 95 % 的資產）不會自行啟動回測。

### 5. LLM 板塊新聞（選用，需要你自己的 AI 供應商 key）
按下 `收集板塊新聞`，基金已揭露的持股會對應到板塊，接著每個板塊會沿三條
軌道搜尋——政策 / 法規（僅官方網站）、技術 / 產品，以及一個公司錨點——外加
一個獨立的市場總體區塊。項目會標上 政策 / 技術 / 供應鏈 / 公司動態，並在
基金報告旁寫出一段附來源連結的繁體中文摘要，同時附上 本期主題分布 圖表與
引用與數字檢查 卡片。
- **先做板塊對應，模型只當後備**：有 `yfinance` / AKShare 分類時就用，報告
  會印出 **覆蓋率**（例如 72.8 %）以及無法對應的 tickers，而不是把它們藏
  起來。
- **講新聞，不講數字**：模型被要求絕不編造數字；不在所提供的搜尋結果裡的
  內容一律回報為 資料未提供。沒有日期的項目會被推到最後，而且最多保留兩
  則。每個板塊的公司類項目上限為兩則，以免摘要變成價格回顧。
- **強制執行，不只是要求**：任何 URL 實際上沒被抓取到的 Markdown 連結，
  都會在存檔前從摘要中剝除（引用清單也會從清理後文字重建），而沒有出現在
  任何抓取片段裡的數字，會在 引用與數字檢查 卡片中浮現，供人工複核。
- **可稽核的 prompt**：產生的 HTML 會顯示每次模型呼叫實際送出的 prompt，
  預設收合。
- **選用且隔離**：只有你按下按鈕時才會執行，失敗也不會動到基金報告，而
  一旦 `output/<code>/<code>_news_report.html` 存在，輸出就會嵌入
  綜合報告。
- **任何支援的供應商** —— 預設 DeepSeek；GLM、Kimi、Qwen、OpenAI 與 Gemini
  可在「設定」選擇。key 依供應商存放，位於 repository 之外。
- 成本大約是每份報告 5–9k tokens（`deepseek-flash`，幾美分），相同的板塊
  查詢會在所選區間內快取。

**事件回顧（大事回顧）** 是另一個選用的 AI 功能，也放在主按鈕列上。它掃描已
儲存的每日 NAV 歷史找出劇烈變動：報酬對過去 30 個交易日的波動度做 z 分數
（`|z| ≥ 2.2`），三日累積檢定會抓到緩慢滑落，同方向的連續變動合併成一個事件，
反向則開啟新事件。只有最近 365 天內結束的事件會用月份錨定查詢搜尋，並依事件
時間窗內有日期的報導歸因；每條項目都必須引用一篇實際抓到的文章，若事件的新聞
時間窗內沒有可用內容，會顯示 `no_evidence`（新聞視窗內未找到明確報導），而不是
猜測。輸出 `output/<code>/<code>_event_review.html` 與對應 JSON；搜尋與歸因結果
會快取，重跑只為新事件付費。

## 介面

一個 Tkinter 桌面視窗，分成四個區域——基金分析、QDII 估算、策略回測、報告
與歷史——外加策略管理、執行比較、盤後監控、唯讀評估檢視，以及五分頁的
資料管理 視窗（coverage、gaps、update、history 與 新鮮度）等子視窗。同樣的
工作也能從 CLI 完成，如果你偏好寫腳本。

按鈕列上有 `收集板塊新聞`（產生板塊新聞報告）與 `大事回顧`（掃描 NAV 歷史
找出劇烈變動並解釋），旁邊是 `設定`（輸入或清除所選 AI 供應商的 API key、
設定選用的 Alpaca 隔夜報價，以及其他設定）。新聞與事件按鈕不需要分析結果。
分析流程中沒有任何部分依賴這些按鈕。

## 資料新鮮度

每個價格、匯率與 NAV 都有公布時點，因此工具能說明它手上的資料是新鮮、延遲、
過期，還是本來就還沒預期要有。
- 七種狀態（`fresh` / `delayed` / `stale` / `missing` / `unavailable` /
  `blocked` / `not_expected`），由預期公布時間決定，並附上一張涵蓋八個市場、
  五種資料類型的政策表。
- 估算之前，refresh gate 會決定要下載什麼、每個市場只下載一次、重新讀取，
  並對更新失敗的持股暫緩評價，而不是用過期資料估它；資料只會往後附加。
- 只附加的 refresh store 會記錄每一筆項目、使用的 provider 與任何 fallback
  （schema 14，同時加入板塊對應與新聞資料表）。
- `python fund_analyzer.py <fund> --freshness-report` 會印出唯讀報告；資料
  管理 視窗的第五個分頁會顯示同樣的資料列，外加 provider 健康狀態。

## 快速開始

```bash
pip install -r requirements.txt
python fund_analyzer_gui.py          # GUI（或 Windows 上的 launch.vbs）
python fund_analyzer.py 000369       # 從 CLI 執行分析
```

需求：Python 3.10、Tkinter，以及 `requirements.txt` 裡的套件。若要使用選用
的新聞或事件回顧，還需要一組 AI 供應商 key（預設 DeepSeek）——在 GUI 按
`設定` 並選擇供應商，或執行 `python scripts/set_api_key.py --set` 設定
DeepSeek 的 key。key 依供應商存放在 `%APPDATA%\FundAnalyzer\config.json`
（macOS/Linux：`~/.config/fund_analyzer/config.json`），永遠不會進到
repository。

## 資料與安全

- 一個本機 SQLite 資料庫（schema 14）存放價格、匯率、持股、估算、refresh
  歷史、回測執行紀錄、板塊對應與新聞報告；圖表與 Markdown 報告寫在
  `output/` 底下。
- 正式資料庫有防護：要以寫入方式開啟需要明確的 `allow_production=True`
  （腳本需要 `--allow-production`），所以唯讀檢視無法改動你的資料。
- 什麼都不會被重新歸一化掉：未覆蓋的權重、缺漏的價格與不支援的資產都會被
  回報，絕不以零取代。
- 監控器的快照存在獨立的快取檔，不在主資料庫裡。
- AI 供應商 key 存在 repository 之外，在你的使用者設定目錄，永遠不會寫進
  log、錯誤訊息或報告；清除它（在「設定」按 `清除金鑰`，或以
  `scripts/set_api_key.py --clear` 清除 DeepSeek key）只會停用對應的 AI 功能，
  其他都不受影響。

## 值得知道的限制

- 持股依設計只取最新季度；更早的季度不會重新下載。
- 以 adjusted close 作為價格代理；費用與稅金未納入模型。
- 有些交易所在本專案中沒有可驗證的假期曆，所以監控器會把它們標成
  `blocked`，而不是假裝精確。
- 估算 NAV 與官方 NAV 嚴格分開，盤前/盤後價格永遠不會被當成收盤價。
- 隔夜交易只屬信號層：23/5 的隔夜成交歸屬下一個交易日，永遠不會改變當日的
  官方收盤價。
- 覆蓋稀疏的標的可能無法完成板塊對應（例如某些韓國或瑞士個股），這會拉低
  覆蓋率；未對應的 tickers 一律列出，而不是用估算的。
- 新聞報告是搜尋結果的摘要，不是經查證的事實庫，而且需要網路存取與付費
  API key——請把它當成閱讀的起點，並自行查核所連結的來源。

## 文件

| 文件 | 用途 |
| :--- | :--- |
| [`README_DETAILED.zh-TW.md`](README_DETAILED.zh-TW.md) | 完整參考：架構、每個模組、設定與實作 |
| [`README_DETAILED.zh-TW.md#板塊新聞報告`](README_DETAILED.zh-TW.md#板塊新聞報告) | 板塊新聞報告：流程、輸出、限制 |
| [`README_DETAILED.zh-TW.md#ai-供應商llm與-api-key`](README_DETAILED.zh-TW.md#ai-供應商llm與-api-key) | AI 供應商、key 存放位置與設定／清除方式 |
| [`docs/guides/usage.md`](docs/guides/usage.md) | GUI 操作說明與 CLI 參考 |
| [`docs/guides/qdii_usage.md`](docs/guides/qdii_usage.md) | QDII 估算、資料品質、評估、資產類別 |
| [`docs/guides/monitor_usage.md`](docs/guides/monitor_usage.md) | 盤後監控使用方式 |
| [`README_DETAILED.zh-TW.md#nasdaq-235-隔夜交易`](README_DETAILED.zh-TW.md#nasdaq-235-隔夜交易) | Nasdaq 23/5 隔夜時段、QDII `awaiting-close`、監控缺口 |
| [`README_DETAILED.zh-TW.md#資料新鮮度`](README_DETAILED.zh-TW.md#資料新鮮度) | 資料新鮮度：狀態、refresh gate/store、provider 鏈、報告 |
| [`docs/development/23_5_go_live_checklist.md`](docs/development/23_5_go_live_checklist.md) | 上線後校準探針與判讀方式 |
| [`docs/development/data_freshness.md`](docs/development/data_freshness.md) | 資料新鮮度實作說明 |
| [`BACKTEST_GUIDE.md`](BACKTEST_GUIDE.md) | 回測手冊：參數、資料需求、常見錯誤 |

## 免責聲明

僅供研究與個人分析使用。這裡的任何內容都不是投資建議，估算就是估算——已
公布的 NAV 仍是唯一的官方數字。
