# 23/5 隔夜交易：盤後監控的報價能力（P3）

## 結論（2026-12-05 實測）

**現行盤中行情來源不提供 21:00–04:00 ET 的報價。**
Yahoo 的日內端點沒有隔夜 book：`includePrePost=true` 只開啟 04:00–20:00 ET。

## 實測證據

同一組 `query1.finance.yahoo.com/v8/finance/chart/<symbol>` 端點，2026-12-05 實測：

| # | 測試 | 結果 |
| --- | --- | --- |
| 1 | `interval=1m&includePrePost=true&period1=1796436000&period2=1796479200`（2026-12-04 21:00 ET → 12-05 04:00 ET，AAPL） | HTTP 200，但 `indicators.quote` 是空對象 `{}`，連 `timestamp` 都沒有 → **夜盤 0 根 bar** |
| 2 | `meta.currentTradingPeriod` / `meta.tradingPeriods` | 只有 `pre` / `regular` / `post` 三鍵，**沒有 `overnight`** |
| 3 | `range=5d`（SPY）時間戳間距 | 20:00 ET 與次日 04:00 ET 之間有 **8 小時空洞（28800 秒）**，即 20:00–04:00 完全沒有資料 |
| 4 | `interval=1m` 單次請求上限 | 8 天；超過回 422 `Only 8 days worth of 1m granularity data are allowed` |
| 5 | quote 層的隔夜資訊 | 只有 `overnightMarketPrice` / `marketState="OVERNIGHT"`（來源 Blue Ocean ATS），需 cookie + crumb，且**沒有歷史 K 線** |
| 6 | 本專案自行抽查（AAPL、NVDA，`range=5d&includePrePost=true`，換算 ET） | 每日首根 04:00、末根 19:59，落在 20:00–04:00 的 bar = **0**；樣本日 2026-11-30 ~ 12-04 |

第 5 點的意義：Yahoo 有「隔夜最新價」的**即時欄位**，但那是單點報價（且需登入態），
不是可回補的時序；本專案需要的是可對齊、可稽核的 bar，因此不採用。

## 實作上的處置

- `fa/data/providers.py`
  - 新增 `INTRADAY_UNSUPPORTED_SESSIONS = frozenset({"OVERNIGHT"})`：明確的
    named gap，而不是只把 OVERNIGHT 從 `session_states` 省略。
  - 新增 `unsupported_sessions(provider, kind)`；`session_states` 既有四項
    （PRE_MARKET / REGULAR_SESSION / EARLY_CLOSE / POST_MARKET）不變，
    **capability 不得宣告 OVERNIGHT**。
  - yahoo intraday capability 的 `notes` 明寫不支援隔夜段。
- `fa/analysis/market_monitor.py`
  - OVERNIGHT 時段不向 provider 發請求（`_declares_session_quotes`）。
  - payload 新增 `session_quotes_gap`（例：`["OVERNIGHT"]`）。
  - 降級狀態可辨識：`provider.unavailable = True`、
    `unavailable_reason = "session-not-supported:OVERNIGHT"`，messages 明寫
    「明確缺項：OVERNIGHT」；**不回空資料冒充正常**。
- `fa/gui/post_market.py`
  - OVERNIGHT 且 `session_quotes_supported is False` 時，狀態列追加
    「行情來源不提供隔夜資料（provider 未宣告 OVERNIGHT），本段不提供報價；
    NAV 錨點仍是 16:00 收盤競價」——說的是**來源沒資料**，不是「市場休市」。
- 決策 A 不變：隔夜價屬**信號層**，不進當日評分、不進 QDII 估算。
  本卡未修改 `fa/analysis/monitor_evaluation.py`（不在 inScope）。
- **休眠風險（未解，需產品決策）**：`fa/analysis/monitor_evaluation.py:555-591`
  的 `_OVERNIGHT_STATES` 分桶是上一輪留下的休眠路徑。目前 provider 不宣告
  OVERNIGHT，所以它永遠不會被觸發；但**一旦未來換成支援隔夜的來源，隔夜快照
  會自動落進這個桶**，等於在沒人決定的情況下改變「當日評分」的輸入集合。
  換來源之前必須先明確定義「隔夜是否進當日評分」。
- **不做 forward-fill、不做插值、不合成價格**：缺資料就缺資料。

## 20:00–21:00 的空窗是正常的

20:00–21:00 ET 是交易所的對帳／換日窗口，本來就沒有成交，也沒有官方價格。
它與隔夜缺資料是兩件不同的事：

- 20:00–21:00（PAUSE）：**市場真的沒有交易** → 不可補值，也不應期待任何 bar。
- 21:00–04:00（OVERNIGHT）：**市場有交易，但我們的來源看不到** → 這是 capability
  缺口，可透過換來源解決。

兩者都不做補值。

## 隔夜來源：Alpaca（P6 落地、P7 接線）

P6 已加入 opt-in 的 `fa/data/alpaca_provider.py`（純 `requests`、無新依賴），
P7 把它接進監控的 provider 選擇。

**更正先前的說法**：Alpaca 的**歷史 1 分鐘 bar 一律用 `feed=boats`**；
`overnight` 是 *latest* 端點專用的 feed 名稱，**不能**用在 `/bars`。若照舊文件
把它當成 `/bars` 參數，會得到 `422`。延遲約 15 分鐘，屬信號層。

沒有 APCA key 時：provider **不宣告** capability、不出現在可用清單、監控輸出
**逐欄不變**（仍是 `session-not-supported:OVERNIGHT` 的誠實降級）。

有了 key 之後（P7）：`select_session_provider(session_state, default=...)`
（`fa/data/intraday_provider.py`）先問預設 provider 是否宣告該 session，
不宣告才從 `fa/data/providers.available_intraday_providers()` +
`capabilities()` 推導出的候選中挑第一個宣告者——**沒有任何 provider 名稱寫死
在選擇邏輯裡**。只有換手時 payload 才多一個 `session_quotes_provider` 欄位
（`provider.provider` 與 `holdings[].provider` 也跟著實際來源），
未換手時欄位集合與事件前完全相同。換手只影響**報價來源**，NAV 錨點仍是
16:00 收盤競價，隔夜價不進當日評分、不進 QDII 估算（決策 A 不變）。

## P3 收尾（t12）：單一真相來源

初版有兩處各自判斷「provider 支援哪些 session」，導致旗標與事實不一致，現已收斂：

- **單一判斷來源**：新增 `fa/data/intraday_provider.py` 的
  `session_is_supported(provider, session_state)`。`YahooIntradayProvider.fetch`
  在回 `session-not-supported:<state>` 之前問的就是同一個問題；monitor 的
  `session_quotes_supported` 現在直接呼叫它（`_declares_session_quotes` 不再
  自己讀一份 `session_states`）。
- **閘門範圍**：`_GATED_SESSION_STATES = {"OVERNIGHT", "PAUSE"}`——只有 23/5
  才存在的兩個狀態受閘門管制；PRE/REGULAR/EARLY/POST/CLOSED/HOLIDAY 維持原本
  的無條件抓取，事件前行為不動。PAUSE 因此不再出現「旗標 True 但實際
  `session-not-supported:PAUSE`」。
- **缺項改為推導**：`fa/data/providers.py` 用
  `INTRADAY_QUOTE_SESSIONS`（PRE/REGULAR/EARLY/POST/OVERNIGHT）減去該 provider
  的 `session_states` 得到 `unsupported_sessions(...)`。PAUSE 刻意不在清單內
  （該時段本來就沒有交易，不該算 provider 缺項）。第二個 provider 宣告
  OVERNIGHT 後，缺項自然變空集合，不會再出現「宣告 OVERNIGHT；缺項 OVERNIGHT」。
- **`_unavailable()` 為何不帶 kind**：provider 這條 session 分支的
  `provider_status` 是 "unavailable"，它已被寫入 t7 驗證過的事件前 snapshot
  digest；帶上 kind 會改動歷史 payload。23/5 的 gated 分支由 monitor 自己建
  `IntradayFetch(error_kind="session-not-supported")`，可辨識性不受影響。

## 事件前 payload 不變的驗證方式

`session.resolved_at` 與 `provider.last_success_at` 是執行時鐘值，每次執行都不同，
所以整個 canonical JSON 的 sha256 無法跨執行比對。驗證改為：把這兩個欄位剔除後，
在 **base 52669f1 的 `git archive` 樹**與工作樹各建 5 個事件前 payload
（REGULAR / POST_MARKET / PRE_MARKET / CLOSED / HOLIDAY），逐案比對 sha256 ——
兩邊完全相同；未剔除欄位的原始 JSON diff 也只有 `resolved_at` 行。


2026-12-06 21:00 ET 之後第一次打開盤後監控時，重跑第 1、3 項查詢：

- 若 21:00–04:00 的 bar **出現**：把 `OVERNIGHT` 加入 capability 的
  `session_states`、從 `INTRADAY_UNSUPPORTED_SESSIONS` 移除，並補「隔夜 bar 的
  日期歸屬需等於 `fa.market.session.trade_date_for(stamp)`」測試。
- 若 **沒有出現**：維持現狀，本文件結論升級為「確定不支援」，記下重測日期。

## 已知限制

- 隔夜時段（冬令時北京 10:00–17:00）目前**沒有**盤中報價；覆蓋率 0、品質
  `last_known` 屬預期結果，不是 provider 故障。
- 日線 bar 的 finality（20:00 ET 前仍可能變動）屬 P1 範圍，不在本卡。
- 隔夜成交量與價差未取得，因此即使未來接通，也只作信號層使用。

## 測試環境的 Tk 競態（非回歸）

GUI 測試（`tests/test_gui_post_market_*.py` 等）在同一台機器上約每 2–3 次執行會有 1 條以
`TclError: Can't find a usable init.tcl`、`invalid command name "tcl_findLibrary"` 或
`couldn't read .../tcl8.6/auto.tcl` 失敗，而且**失敗的測試每次不同**；同檔單獨重跑多數會過，
把 `TCL_LIBRARY` / `TK_LIBRARY` 指向虛擬環境的 tcl 目錄也無改善。因此這是 Tk 直譯器初始化的
競態，不是 lib 路徑問題，也不是產品缺陷。

判讀規則：只有**非** `TclError` 的失敗才當回歸；驗證卡的 0-failed 清單若包含 GUI 測試，
需要接受這個環境級例外，並附上「單獨重跑通過」的紀錄。同樣的說明也寫在
`tests/test_gui_post_market_m4.py` 的模組 docstring 裡，靠近會踩到它的測試。
