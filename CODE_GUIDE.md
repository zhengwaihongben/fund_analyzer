<div align="right">
  <a href="CODE_GUIDE.en.md">English</a> · <strong>繁體中文</strong>
</div>

# fund_analyzer 代碼說明

> 本文件給「第一次接手這個 repo 或要新增功能的人」看。目標是把 **板塊之間的關係、資料怎麼流、每個決策點背後的邏輯、用到哪些技術與庫** 講清楚，而不是逐行解釋程式碼。
>
> 維護約定（見 `CONTRIBUTING.md`）：面向使用者的字串與文件用繁體中文；程式註解可以用英文；新檔案要有 AGPL 標頭。

---

## 1. 項目定位與四條鐵律

**一句話**：這是一個「基金分析 + QDII 淨值估算 + 策略回測 + 盤後資訊」的桌面工具。前端是 **Tkinter** 單一視窗，資料層是 **單一 SQLite 檔案**，核心計算全部是純 Python（pandas / numpy），完全不需要網路連線也能讀歷史。

**四條鐵律（讀程式前先記住，它們解釋了為什麼很多地方「看起來繞遠路」）**：

| 鐵律 | 意思 | 在程式裡的體現 |
|---|---|---|
| 1. GUI 不算財務 | 窗口只負責收集輸入、顯示結果 | `fa/gui/` 全部透過 `fa/application/` 呼叫核心；GUI 裡出現的加總只是排版 |
| 2. 回測不用 wall clock | 回測結果必須可重放 | `fa/backtesting/engine.py` 不 import `datetime.now()`，時間全部由 `session_dates` 與 lag 參數決定 |
| 3. 不把未覆蓋權重歸一化 | coverage 不足時，未覆蓋部分是**缺口**，不是可重分配的權重 | `fa/analysis/valuation/portfolio_valuation.py` 的 `coverage_ratio` 與 `uncovered` 永遠分開回報 |
| 4. 歷史不可變 | 已落庫的價格/淨值只能新版本修正，不能就地覆寫 | `market_prices`/`fx_rates` 走 revision 表；展示路徑（讀取）不寫庫；研究庫一律唯讀 |

---

## 2. 入口與啟動鏈

```
Windows 快捷方式 / 命令列
        │
        ├─ fund_analyzer.py            # 無 GUI 的 CLI shim
        │     from fa import main      # fa/__init__.py 的惰性匯出
        │     → fa/cli.py:main()
        │
        └─ fund_analyzer_gui.py        # GUI 入口（.pyw 由 pythonw 跑）
              → fa/gui/launcher.py:main()
                   ├─ faulthandler 導向 gui_debug.log / fatal.log
                   ├─ fa.utils.logger.setup_logging()
                   ├─ tk.Tk()
                   ├─ fa.gui.app.FundAnalyzerGUI(root)   # 主窗口
                   └─ root.mainloop()
```

- **`fa/__init__.py` 為什麼是惰性的**：它用 PEP 562 的模組 `__getattr__` 做 `_EXPORTS` 對照表。`from fa import main` 只會載入 `fa.cli`，不會把 `akshare`/`yfinance`/`requests` 全部拉進來——GUI 啟動與 CLI 冷啟動都靠這個設計維持秒級。
- **GUI 的分工**：
  - `fa/gui/app.py`：主窗口 `FundAnalyzerGUI`，負責選單、狀態列、任務分發與「結果回填」。
  - `fa/gui/navigation.py`：`AREA_TITLES`（四個頁簽：analysis / estimation / backtest / reports）與 `WindowRegistry`（已開視窗的管理）。
  - `fa/gui/worker.py`：`WorkerBridge` 把耗時工作丟到 `ThreadPoolExecutor`，`ProgressReporter` 把進度回拋到主執行緒；結果由 `app.py` 的 `_on_worker_result` 統一處理。
  - 各 `*_window.py`：只做 UI 與呼叫 application 層。
- **CLI**：`fa/cli.py` 用 `argparse` 組子命令，輸出文字/CSV，不 import 任何 `fa.gui`（headless 契約）。

---

## 3. 分層架構與依賴方向

```
┌──────────────────────────────────────────────────────────────┐
│ 介面層  fa/gui/（Tkinter 窗口）      fa/cli.py（argparse）     │
└───────────────┬──────────────────────────┬───────────────────┘
                │                          │
┌───────────────▼──────────────────────────▼───────────────────┐
│ 應用層  fa/application/                                        │
│   estimation / backtesting / reporting / strategies /          │
│   data_backfill / evaluation / experiments / validation /      │
│   research_reports / freshness_report / portfolio …            │
└───────┬───────────────┬───────────────┬──────────────────────┘
        │               │               │
┌───────▼──────┐ ┌──────▼───────┐ ┌─────▼─────────┐
│ fa/analysis/ │ │fa/backtesting│ │ fa/reporting/  │
│ 計算與估算    │ │ 回測引擎      │ │ 報告/圖表      │
└───────┬──────┘ └──────┬───────┘ └─────┬─────────┘
        │               │               │
┌───────▼───────────────▼───────────────▼──────────────────────┐
│ 資料層  fa/data/（providers → *_provider → pipeline → DB）      │
│          fa/models/（資料契約 dataclass）                        │
└──────────────────────────┬───────────────────────────────────┘
                           │
┌──────────────────────────▼───────────────────────────────────┐
│ 儲存層  SQLite（fa/data/database/）  +  output/ 檔案（HTML/CSV）│
└──────────────────────────────────────────────────────────────┘
```

**依賴方向只有一個**：上層可以往下層呼叫，下層**不可以**反過來呼叫 GUI/application。核心計算（`fa/analysis`、`fa/backtesting`）只依賴 `fa/models`、`fa/data` 的讀取介面與 pandas/numpy，這樣才能被測試與 CLI 重用。

**跨層共用的小東西**：
- `fa/errors.py`：`FundAnalyzerError` 家族，所有業務錯誤的根。
- `fa/config/`：設定（`DEFAULT_CONFIG`、`merge_config`、`user_config`）。
- `fa/utils/`：日誌、快取、日期/交易日曆、net 超時等工具。
- `fa/pipeline.py`：純檔案路徑的「一鍵分析」編排器（不依賴 GUI，也不依賴 DB，可選）。

---

## 4. 目錄與套件職責

### 4.1 根目錄

| 路徑 | 職責 |
|---|---|
| `fund_analyzer.py` | CLI 入口 shim（13 行） |
| `fund_analyzer_gui.py` | GUI 入口 shim（把 pythonw 的 stderr 導到 log） |
| `fa/` | 所有業務程式碼（見下） |
| `tests/` | pytest 測試（204 個檔、約 2,979 個 test） |
| `docs/` | 說明文件（`architecture/`、`development/`、`operations/`…） |
| `output/` | 每次分析/報告的產物（`<基金代碼>/…`、`research/`、`validation/`） |
| `data/` | SQLite 主庫、快取、備份 |
| `config/` | 只放**回測範例設定**（`config/backtests/*.json`），真正的預設在 `fa/config/` |
| `scripts/` | 一次性維運/探針腳本 |
| `README.md` / `README_DETAILED.md` | 簡短概覽與完整功能參考（比本文件更偏「怎麼用」） |
| `CONTRIBUTING.md` | 開發約定（註解語言、AGPL 標頭、測試方式） |

### 4.2 `fa/` 子套件

| 套件 | 個數 | 職責 |
|---|---|---|
| `fa/analysis/` | 28 | 單基金分析：`technical.py`（SMA/BOLL/RSI/MACD）、`risk.py`（Sharpe/Sortino/Calmar/IR/TE/MDD/AUM）、`benchmark.py`（超額報酬）、`returns/`（資產報酬計算器：equity/fund/fixed_income/commodity…）、`valuation/`（`portfolio_valuation.py` 組合加權與 Shapley 歸因）、`nav_estimator.py`（QDII T+1 估算主流程）、`event_review.py`/`event_attribution.py`（大事回顧與歸因）、`news_report.py`（板塊新聞報告）等 |
| `fa/application/` | 15 | 應用服務：`estimation`（估算編排）、`backtesting`（回測編排）、`reporting`（報告組裝）、`strategies`（策略規格）、`data_backfill`（資料補齊）、`evaluation`（策略評估/基準）、`experiments`（研究實驗註冊）、`validation`（walk-forward 統計驗證）、`research_reports`（研究報告 HTML）、`freshness_report`（資料新鮮度報告） |
| `fa/backtesting/` | 11 | `engine.py`（事件驅動回測核心）、`models.py`（Bar/Trade/OrderSpec 等模型）、`costs.py`（成本模型）、`runner.py`（批次執行）、`data_access.py`（回測專用讀取層）、`strategy*.py`（策略實作）、`metrics.py` 等 |
| `fa/data/` | 50 | 取數與落地：`providers.py`（提供者註冊/鏈/健康）、`nav.py`/`holdings.py`/`aum.py`/`benchmark.py`（akshare）、`market.py`（yfinance，子進程隔離）、`fx_provider.py`/`price_provider.py`/`qdii_market.py`/`alpaca_provider.py`（HTTP）、`deepseek.py`（新聞用的 LLM 呼叫）、`price_pipeline.py`/`fx_pipeline.py`（抓取→正規化→落庫）、`market_refresh.py`（盤後監控編排）、`price_canonical.py`（價格正規化/修訂判斷）、`freshness.py`（新鮮度狀態機）、`refresh_gate.py`（先問後抓）、`estimation_storage.py`（估算結果落盤）、`database/`（`schema.py`/`connection.py`/`repository.py`/`guard.py`，以及 33 張表的存取） |
| `fa/gui/` | 23 | Tkinter 介面（見 §2） |
| `fa/market/` | 5 | 盤後監控的市場 profile（US/HK/JP 的交易時段、盤前盤後、隔夜窗口） |
| `fa/models/` | 7 | 資料契約：`market_data.py`（Bar/Quote，UTC by contract）、`fund.py`、`holding.py` 等 dataclass |
| `fa/reporting/` | 15 | HTML/圖表：`*.html` 報告產生器、`research_*.py`（研究報告、SVG、圖表）、`backtest_report.py`、`estimation_report.py`、`evaluation_report.py`、`run_comparison.py` |
| `fa/utils/` | 16 | `logger.py`、`cache.py`、`net.py`、`calendars/`（各交易所交易日曆）、`formatting`、`date_utils` 等 |
| `fa/viz/` | 5 | 基金分析用的 plotly 圖（trend/holdings/technical/risk_metrics/excess_return + 總報告） |
| `fa/config/` | 2 | `__init__.py`（`DEFAULT_CONFIG`、常數、`merge_config`）、`user_config.py`（`%APPDATA%\FundAnalyzer` 的使用者 JSON） |

---

## 5. 端到端主鏈路（時序）

### 5.1 單基金分析（`fa/pipeline.py`）

```
analyze_fund(fund_code, base_output="output", cfg=None, show=False, use_cache=True)
  ├─ merge_config(cfg)                       # 預設設定 + 使用者覆寫
  ├─ mkdir output/<code>/                    # 不清空（否則會刪掉持倉快取）
  ├─ summary = {fund_code, output_dir, generated_at, success, error}
  ├─ fetch_aum(code)                         # akshare，總規模
  ├─ fetch_nav(code, cfg)                    # akshare，日線 NAV → 落 CSV/SQLite
  ├─ fetch_holdings(code, cfg)               # 十大重倉 → 持倉快照
  ├─ compute_technical(nav_df, cfg)          # 技術指標
  ├─ compute_risk_metrics(nav_df, cfg)       # 風險指標
  ├─ plot_* / generate_master_report         # 圖 + HTML
  └─ summary.json → _prune_stale_outputs()   # 收尾清理過期檔
```

- `end_date` 若晚於資料末日，會記 `end_date_clamped`/`data_last_date` 並截斷（不報錯）。
- 拿不到 NAV 時**不拋例外**，把 `success=False` + `error` 寫進 `summary.json` 再返回，方便批次跑多檔。
- `_open_repository()` 在 `store_db=False` 或連線失敗時回 `None`，整條流程降級成「只寫檔案、不寫 DB」。

### 5.2 QDII 淨值估算（`fa/analysis/nav_estimator.py`）

```
estimate_qdii_nav(code, save_dir, cfg, as_of, target_nav_date, use_cache, write, repository, strict_pit)
  ├─ 1. 取得 T 日官方 NAV（base）與最新持倉（holdings）
  ├─ 2. _market_data(...) → 海外資產的 T+1 收盤/盤後價格
  │       ├─ _db_prices(...)            # 優先 PIT 庫（每日庫存）
  │       └─ providers（yfinance / akshare / qdii_market / alpaca）
  ├─ 3. build_assets(...)               # 持倉 → 資產列表（含權重、幣別）
  ├─ 4. _resolve_fx(...)                # 匯率（本地 → 基金幣別），缺則標 uncovered
  ├─ 5. 對每個資產：calculate_asset() → 個別報酬率
  ├─ 6. value_portfolio()               # 權重加權 → 組合報酬 R、coverage_ratio、uncovered
  ├─ 7. estimated_nav = base_nav * (1 + R)   # 不重正規化，coverage 低就標 partial
  ├─ 8. assess_qdii_quality()            # MAE/RMSE/bias；<20 樣本拒絕宣稱精度
  ├─ 9. write=True：(a) 寫 output 檔案 (b) 若給 repository → 落庫
  └─ 10. 回傳 dict（estimation、quality、runtime、trace）
```

- **T+1 缺口**是這個模組存在的理由：A 股基金 T 日 NAV 反映的是 T 日（亞洲）收盤，但美股/歐洲資產的 T 日收盤還沒發生，必須用「T 日盤後/隔夜」資料外推。
- **歸因**用 Shapley：把「本地市場貢獻」與「匯率貢獻」拆開；`portfolio_valuation.renormalised_error()` 用來驗證恆等式沒被權重歸一化破壞。
- **覆蓋不足就說不夠**：`coverage_ratio` 與 `uncovered` 一定同時回報；官方 NAV 只用來做**事後**對照，永遠不覆寫估算值。
- **落盤**：`fa/data/estimation_storage.py` 的 `persist_estimate()` 負責寫 `estimation_runs`/`estimation_inputs`/`estimation_results`（append-only），`write_inputs_snapshot()` 存當次輸入快照，讓結果可重現。

### 5.3 策略回測（`fa/backtesting/`）

```
application/backtesting.py（編排）
  → backtesting/runner.py：對每個 run 建 engine
  → backtesting/engine.py：
       for session in session_dates:
           decide(session)      # 用 close + decision_lag 的資料決策
           execute(this_session) # 下一 session 以 close 成交（T+1）
           mark_to_market(...)  # 每 session 一個 equity point
  → 落庫：strategy_backtest_runs / metrics / trades / equity / rebalances / orders
  → 報告：fa/reporting/backtest_report.py
```

- **PIT（point-in-time）**：決策只能看到「當時可得」的資料；`data_access.py` 是唯一讀取入口，測試會 grep 確認 engine 沒有直接碰 DB。
- **成本模型**在 `costs.py`：佣金、滑價、稅費分開記；`Trade.price_local` 仍是市價，滑價是成本欄位，避免重複收。
- **資料缺口**：缺成交價或 FX 時跳過該訂單並記 anomaly，**不用鄰近價格補**。
- **adj_close** 視為總報酬（不再另付股息）；只有 raw close 才按 ex-date 付 dividend、按 split 調數量，並在該 ticker 記一次 `raw-price-fallback`（讓報告能說明資料降級）。
- **指紋去重**：同一組策略/參數/資料切片算出的 `run` 有指紋，重跑會對到同一筆記錄。

### 5.4 板塊新聞（`fa/analysis/news_report.py` + `fa/application/reporting.py`）

```
news_report（application）
  ├─ 1. 組查詢（板塊關鍵詞）
  ├─ 2. fa/data/deepseek.py 呼叫 LLM（自帶 API key；無 key 則用離線模式）
  ├─ 3. 反幻覺後處理（在程式碼層強制，不靠提示詞）：
  │       ├─ URL 白名單：只允許 provider 真正回傳過的網址
  │       ├─ 引用必須可解析；解析不到的引用整條剔除
  │       └─ 無證據的主張標 no_evidence
  ├─ 4. 產生 output/<code>/<code>_news_report.html
  └─ 5. 落庫 news_searches / news_reports（可重跑、可追溯）
```

### 5.5 大事回顧（`fa/analysis/event_review.py` + `event_attribution.py`）

- **觸發**：單日 `z = (r - mean) / std` 對「過去 30 個交易日的滾動波動」計算，`z ≥ 2.2` 觸發；用滾動而不是全期，是為了自適應不同波動環境。
- **防 look-ahead**：計算滾動 σ 時**刻意排除當日**（用前 30 根），否則當日大跌會自己壓低 z 值。
- **三日補漏**：單日沒觸發但「三日累積」偏離很大（且 `total != 0`）時也補一條，專門抓陰跌。
- **severity**：`|cum| * log(1+days) * max(0.5, σ_seg/σ_global)`，只用來**排序與配額**，不是統計顯著性。
- **歸因**：把事件歸到板塊/風格/個股，用 LLM 產生說明；同樣有解析狀態機與重試規則。

### 5.6 盤後監控（`fa/data/market_refresh.py` + `fa/market/`）

- 目標：收盤後抓美股/港股/日股行情，估算 QDII 當日淨值。
- `fa/market/` 的 8 個 market profile 定義交易時段、盤前盤後窗口、隔夜（overnight）窗口。
- **隔夜窗口**：Nasdaq 隔夜時段（美東 21:00–04:00）由 `US_OVERNIGHT_FROM`（預設 `2026-12-06T21:00:00`）控制；早於該時刻走舊邏輯。
- **行事曆不確定就說不確定**：2028+ 的美股行事曆沒收錄時，狀態標 `blocked`/`UNKNOWN`，不猜。
- 快照寫到**獨立的** `data/cache/monitor_snapshots.db`，不污染主庫。

### 5.7 資料新鮮度與 refresh gate（`fa/data/freshness.py` + `refresh_gate.py`）

- **7 種狀態**：資料是否可用、是否過期、是否需補、是否 blocked…，對應 40 條政策表。
- **`decide()` 的順序就是契約**：先問要不要抓（gate）→ 再抓 → 再驗 → 再落庫。改順序前先看 `refresh_gate.py` 的 docstring 與測試。
- 快取分兩層：CSV 的 mtime（`utils/cache.py`，`CACHE_TTL_DAYS=7`）與 SQLite 的 PIT 版次。

---

## 6. 資料庫層（`fa/data/database/`）

- **單一檔案**：預設 `data/database/fund_analyzer.db`（正式庫）；`output/fund_analyzer.db` 是測試/工作庫；`data/cache/monitor_snapshots.db` 是監控快照。
- **schema 版本 = 14**：`schema.py:17 SCHEMA_VERSION = 14`。版本記錄在 `schema_version` 表（`MAX(version)`），**不是** SQLite 的 `PRAGMA user_version`。
- **migration 只追加**：`MIGRATION_001`…`MIGRATION_014` 依序註冊在 `MIGRATIONS`；要改表就新增 `MIGRATION_015`，不要改舊的。舊 migration 的 `_COLUMNS` 清單（`MIGRATION_COLUMNS`）用來保證「同一個 schema 版本，欄位集合固定」。
- **連線**：`connection.py::connect(read_only=...)` 建立連線；`initialise()` 套 migration 並**先自動備份**。
- **正式庫防護**：`guard.py::ProductionDatabaseError`——任何寫入正式庫的呼叫都必須顯式傳 `allow_production=True`，避免測試或研究流程誤寫（2026-11-29 曾發生一次誤寫事故，因此加了這道閘）。
- **33 張表**大致分五群：
  1. 行情：`funds`、`assets`、`holdings_snapshots`、`holdings`、`market_prices`、`fx_rates`、`benchmark` 相關。
  2. 估算：`estimation_runs`、`estimation_inputs`、`estimation_results`、`official_nav`。
  3. 修訂：`price_revisions`、`fx_revisions`、`holdings_snapshot_revisions`（append-only 修正軌）。
  4. 策略/研究：`strategy_definitions`、`strategy_versions`、`strategy_backtest_runs`、`strategy_metrics`、`strategy_trades`、`strategy_equity`、`strategy_rebalances`、`strategy_orders`、`strategy_quality`、`research_experiment*`、`validation_studies`/`folds`/`trials`。
  5. 運維：`asset_symbol_mappings`、`refresh_items`、`provider_health`、`news_searches`、`news_reports`。
- **`repository.py`（3,500+ 行）** 是唯一的 SQL 入口：`save_prices`/`save_fx`/`save_estimation`/`save_official_nav`/`load_*`。新表一律先加 migration，再加 repository 方法，不要在業務層拼 SQL。

---

## 7. 第三方技術與庫

| 庫 | 用在哪 | 備註 |
|---|---|---|
| **akshare**（`>=1.18.88,<1.19.0`） | 基金 NAV、十大重倉、AUM、部分基準 | 小版本會改 API，**上限鎖死**；抓不到時走錯誤分類而不是重試 |
| **yfinance**（`0.2.40–1.0`） | 美股/港股/日股行情、海外 ETF | 實際在**子進程** `fa/data/yf_helper.py` 跑，避免 yfinance 的 curl_cffi/日誌污染主進程 |
| **requests** | FX、價格 provider、QDII 市場、Alpaca、DeepSeek | 統一由 `fa/utils/net.py` 設 socket 超時；**沒有**通用 retry 框架（刻意的：故障分類比盲目重試重要） |
| **pandas / numpy** | 所有計算 | 價格用 `float`/`np.float64`，不要引入 Decimal 混用 |
| **plotly**（`5.18–7`） | `fa/viz/` 的互動圖 | 報告用 inline HTML，不開伺服器 |
| **sqlite3**（標準庫） | 全部持久化 | 單一寫者；讀取預設走 `read_only=True` |
| **tkinter**（標準庫） | GUI | 不用 PySide6；`gui/formatting.py` 有寫死色碼以維持 zero-Tkinter 依賴的格式化路徑 |
| **opencc**（可選） | 繁簡轉換 | 只在明確需要時 import |
| **DeepSeek API**（HTTP） | 板塊新聞、事件歸因說明 | key 由使用者自帶；無 key 有離線模式 |
| **pytest / pytest-cov** | 測試 | `pytest.ini` 只收 `tests/`；GUI 測試需 `--serial-modules` |

---

## 8. 檔案職責速查（常被問到的）

| 想找… | 看這個 |
|---|---|
| 全部預設參數與常數 | `fa/config/__init__.py`（`DEFAULT_CONFIG`、`STALE_SESSIONS_*`、`PRICE_*`、`FX_*`、`US_OVERNIGHT_FROM`） |
| 使用者自己的設定/API key | `fa/config/user_config.py` + `%APPDATA%\FundAnalyzer` |
| 「一鍵分析」流程 | `fa/pipeline.py::analyze_fund` |
| QDII 估算主邏輯 | `fa/analysis/nav_estimator.py::estimate_qdii_nav` |
| 資產報酬怎麼算 | `fa/analysis/returns/`；組合加權看 `fa/analysis/valuation/portfolio_valuation.py` |
| 回測事件迴圈 | `fa/backtesting/engine.py`（模組 docstring 就是契約） |
| 回測可讀取的資料 | `fa/backtesting/data_access.py` |
| 成本/滑價 | `fa/backtesting/costs.py` |
| 價格落地與修訂 | `fa/data/price_pipeline.py` + `price_canonical.py` |
| 匯率落地 | `fa/data/fx_pipeline.py` + `fx_quote.py` |
| 盤後監控 | `fa/data/market_refresh.py` + `fa/market/` |
| 資料新鮮度/要不要抓 | `fa/data/freshness.py` + `fa/data/refresh_gate.py` |
| 所有 SQL | `fa/data/database/repository.py` |
| 表結構/加欄位 | `fa/data/database/schema.py`（加 migration） |
| 報告 HTML | `fa/reporting/*_report.py`；研究報告看 `research_*.py` |
| GUI 任務分發 | `fa/gui/worker.py` + `fa/gui/app.py` |
| 交易日曆 | `fa/utils/calendars/`（各交易所一份） |

---

## 9. 要加新功能，該動哪裡？

| 需求 | 做法 |
|---|---|
| 新增一個技術指標 | `fa/analysis/technical.py`（計算）→ `fa/viz/`（圖）→ `fa/reporting/`（報告文字）→ 測試 `tests/test_technical*` |
| 新增一個風險指標 | `fa/analysis/risk.py` → 報告 → 測試 |
| 新增一種資產類別的報酬算法 | `fa/analysis/returns/`（繼承現有計算器介面）→ `get_calculator` 註冊 → 測試 |
| 新增資料來源 | `fa/data/` 新增 provider → `providers.py::providers_for` 註冊 → `provider_health` 記錄 → 若需落地，走 pipeline + repository |
| 新增資料表/欄位 | `schema.py` 加 `MIGRATION_015`（追加到 `MIGRATIONS`）→ `repository.py` 加方法 → 測試 `test_migration_015` |
| 新增策略 | `fa/backtesting/strategy*.py` 或 `application/strategies.py` 的 `StrategySpec` → runner 註冊 → 回測報告 |
| 新增研究型驗證 | `fa/application/validation.py`（walk-forward / bootstrap / permutation 都在這） |
| 新增 GUI 頁簽/視窗 | `fa/gui/navigation.py::AREA_TITLES` + 新 `*_window.py` + `app.py` 分發；耗時工作一定走 `worker.py` |
| 新增 CLI 子命令 | `fa/cli.py`；保持 headless（不 import `fa.gui`） |

---

## 10. 常用命令與測試

```bash
# 跑全部測試（約 2,979 個，序列 ~23 分鐘）
python -m pytest

# 並行（快很多；GUI 模組要序列）
python -m pytest -n 8 --serial-modules ...

# 只跑某塊
python -m pytest tests/test_price_pit.py tests/test_qdii.py

# 覆蓋率
python -m pytest --cov=fa --cov-report=term-missing
```

- 測試的資料都在 `tests/` 的 fixture 與 `_tmp` 下，**不要**指到正式庫。
- 任何涉及 DB schema 的改動，`test_migration_00X` 必須一起加。
- 想確認「引擎沒碰 DB」這類架構約束，看對應測試裡的 `grep` 斷言（例如 `test_backtest_engine.py` 檢查 `engine.py` 不含 `load_prices` 以外的 DB 呼叫）。

---

## 11. 已知限制（讀代碼時不要當成 bug）

1. **QDII 覆蓋率天生有限**：約 46% 的基金只能到 partial；未覆蓋權重不回填。
2. **回測統計樣本少**：目前 walk-forward 切出的 OOS 只有 19 筆，全部 `insufficient_sample`——引擎正確，是資料長度不夠。
3. **2028+ 行事曆未收錄**：美股行事曆只到 2027，之後盤後監控會標 UNKNOWN。
4. **隔夜盤中報價需要 Alpaca**：opt-in、需自備 key；沒有 key 時只做收盤後估算。
5. **正式庫寫入有 guard**：研究/測試流程預設只能唯讀，這是刻意設計。
6. **schema 文件有歷史殘留**：`docs/development/data_freshness.md` 曾寫 schema 12（已過時，正確是 14）。
