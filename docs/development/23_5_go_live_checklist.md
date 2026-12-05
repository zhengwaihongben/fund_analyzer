# 23/5 上線後 go-live 校準手冊

> **這是觀測，不是自動修復。**
> 探針只回答「我們對 23/5 的假設還成不成立」。它不會改任何檔案、不會修資料、
> 不會自動回滾。任何 FAIL 都要人判斷：這是預期內的變化、還是我們的程式壞了。

生效時刻：**2026-12-06 21:00 ET = 2026-12-07 10:00 北京時間**（第一個 23 小時
session 掛 12-07 這個交易日）。

---

## 1. 什麼時候跑

| 時機 | 為什麼 |
|---|---|
| **2026-12-07 北京 10:00 之後**（生效後第一次） | 確認 `OVERNIGHT` 真的被打開、gate 日期沒設錯 |
| **當晚 北京 23:00 前後**（= ET 10:00，盤中） | 確認盤中報價/監控沒有把隔夜段當成故障 |
| **2026-12-08 北京 05:30 之後**（= ET 12-07 16:30，收盤 + 延遲） | 確認 QDII `awaiting-close` 在收盤後轉為可估算 |
| 之後每週一次、以及每次升 yfinance/akshare 之後 | 抓 vendor 端的靜默變更 |

三支探針都只讀，跑一次的成本是「一次 HTTP + 幾秒計算」。

## 2. 怎麼跑

```powershell
# 一律用 conda 這顆 python（系統 python 3.10 缺 Tcl，GUI 相關會假失敗）
$py = "$env:USERPROFILE\anaconda3\envs\quant-finance\python.exe"
cd C:\Users\user\Desktop\Finance\codes\alipay_funds\fund_analyzer

& $py scripts/probe_235_live_check.py --self-test   # 離線自檢：必須 mismatches 0 / 6, exit 0
& $py scripts/probe_235_live_check.py               # 活體：印 6 項 PASS/FAIL 判定表
& $py scripts/probe_us_235_sessions.py              # 既有：session 模型
& $py scripts/probe_qdii_235_close.py               # 既有：QDII bar 定稿
```

`--self-test` 離線（不連網、不讀寫 DB），用內建 fixture 斷言判定表——**它綠不代表
真實世界沒變**，只代表程式與規格沒漂移。真實世界要看活體。

活體模式跑完請順手存證（本手冊第 4 節的驗收就是靠這三行）：

```powershell
git status --porcelain
(Get-Item data/database/fund_analyzer.db).LastWriteTimeUtc
```

## 3. 判定表與 FAIL 處置

判定表固定 6 項，編號對應探針輸出。

### (1) 當下 session 與 trade date 符合 23/5 規則

- 期待：21:00–04:00 ET 為 `OVERNIGHT`、20:00–21:00 為 `PAUSE`（僅週一至週四、
  且隔天是交易日）、週五夜與假日前夜 `CLOSED`；21:00 之後交易日滾到下一交易日。
- FAIL 時要改：`fa/market/session.py`（`resolve_session` / `trade_date_for` /
  `OVERNIGHT_EFFECTIVE_FROM` / `us_early_closes`）。
- 最小修法：先確認是哪一半錯了——狀態錯改 `resolve_session` 的壁鐘階梯，交易日
  錯改 `trade_date_for` 的閘門。**不要**在消費端補特例。
- **回滾判斷**：若 Nasdaq 公告延後生效（例如再次延到 2027），把
  `OVERNIGHT_EFFECTIVE_FROM` 改回公告日期即可回滾全部行為（單一開關），不必動
  其他程式；若只是某一時段邊界錯（例如 03:55），先記錄、當天修常數，**不必**
  回滾整包。

### (2) Yahoo 日線戳記仍在開盤鐘

- 探針抓 SPY 最近 5 天日線的 **原始 `timestamp`**（不是 `yf.Ticker.history()`
  的正規化索引，那條路徑會被壓成 UTC 午夜，看不出真戳記），印出 `timestamp`
  與 `bar_trading_date()` 結果。
- 期待：每個戳記的 ET 壁鐘落在 09:25–09:35（EST 14:30Z / EDT 13:30Z）。
- FAIL 時要改：`fa/data/price_provider.py`（`bar_trading_date`）。
- 最小修法：若戳記變成收盤時刻（約 21:00–22:00Z），`bar_trading_date` 應**回退
  成 UTC 日曆日**，改由消費端（`fa/data/qdii_market.py` 的 `is_us_session_zone` /
  `trade_date_for`）決定交易日；同時檢查 `fa/data/price_provider.py:81` 的白名單
  是否还認得 `meta.exchangeTimezoneName`。
- **回滾判斷**：這是**立即回滾級**。戳記位置一變，`bar_trading_date` 會把整根
  bar 歸到錯日期，QDII 估值與 PIT 一起歪。當天先停用 QDII 估算，修好再開。

### (3) QDII 估算在未定稿窗口回 awaiting-close

- 期待：北京 10:00–次日 05:00 之間，目標交易日的 `bar_final_at` 還沒到 → 必須
  回 `awaiting-close`、不給估算值、不寫 `estimation_runs`；收盤 + 30 分後才轉為
  可估算。
- FAIL 時要改：`fa/data/qdii_market.py`（`us_bar_final_at` / `us_bar_is_final`）
  或 `fa/analysis/nav_estimator.py`（閘門位置）。
- 最小修法：先看 `final_at` 對不對（第 5 項會單獨驗），再確認閘門在
  `_market_data(...)` 之後、任何 `write` 之前。
- **回滾判斷**：若真的在收盤前就給了估算值，屬**立即回滾級**（決策 A 被破），
  當天停用 QDII 估算，回報後再修。

### (4) 盤後監控在 OVERNIGHT 段標 session_quotes_gap 且不請求 provider

- 期待：`providers.unsupported_sessions("yahoo", KIND_INTRADAY)` 含 `OVERNIGHT`、
  `capability.session_states` 不含 `OVERNIGHT`、`_declares_session_quotes("OVERNIGHT")`
  為 False（所以監控記 `session_quotes_gap`、不去打 provider、不把空結果當失敗）。
- FAIL 時要改：`fa/data/providers.py`（yahoo 的 `session_states`）／
  `fa/analysis/market_monitor.py`（`_declares_session_quotes`）。
- 最小修法：若哪天 Yahoo 真的支援隔夜（capability 宣告了 `OVERNIGHT`），把
  `session_states` 加上去即可，監控會自動開始請求；**不要**在監控裡寫死白名單。
- **回滾判斷**：屬**可等**級。隔夜價是信號層，不進淨值也不進評分，標錯只影響
  顯示，隔天修即可。

### (5) 16:00 ET 收盤仍是 bar_final_at 的唯一基準（半日 13:00）

- 期待：正常日 `us_bar_final_at` = 16:00 ET + `FA_PRICE_AVAILABILITY_LAG_MINUTES`
  （目前 30 分 → 21:30Z）；半日 = 13:00 ET + 30 分（18:30Z）；21:29:59Z 未定稿、
  21:30:00Z 定稿。
- FAIL 時要改：`fa/market/session.py`（`REGULAR_CLOSE` / `us_early_closes`）／
  `fa/data/qdii_market.py`（`us_bar_final_at`）。
- 最小修法：這是 `bar_final_at` 的唯一基準，四份硬編碼（session 常數、早收表、
  qdii_market、freshness）必須一起看；只改一處會讓閘門與新鮮度打架。
- **回滾判斷**：屬**立即回滾級**（會讓閘門提早/延後開）。若早收表壞掉，先把半日
  當一般日處理（寧可晚一小時給值，不要給錯值）。

### (6) 既有兩支探針仍 0 mismatches

- `scripts/probe_us_235_sessions.py`、`scripts/probe_qdii_235_close.py` 都必須
  `mismatches: 0 / N` 且 exit 0。
- FAIL 時要改：看它點名的那一項（session → `fa/market/session.py`；bar 定稿 →
  `fa/data/qdii_market.py`）。
- **回滾判斷**：若第 1、5 項 PASS 但這項 FAIL，代表「有人動了規則但沒同步探針」
  或「探針過期」，屬**可等**級；但必須在下次改動前修掉，否則後續驗證失去意義。

## 4. 收工驗收（每次活體跑完都要留下）

1. `mismatches: 0 / 6` 且 exit 0。
2. `git status --porcelain` 與跑之前一字不差（探針不寫檔）。
3. `data/database/fund_analyzer.db` 的 `LastWriteTimeUtc` 沒變（探針不寫 DB）。
4. 若有 FAIL：把**完整輸出**貼進當天的工作紀錄，並在
   `docs/development/23_5_qdii.md` 補一條「觀察到什麼、怎麼處置」。

## 5. 常見誤判（先排除再報 FAIL）

- **`--self-test` 紅**：代表程式與規格漂移，不是市場變了；先看是不是有人動了
  `fa/market/session.py` 或 `fa/data/qdii_market.py`。
- **活體第 2 項在假日/週末紅**：Yahoo 假日不給 bar 是正常的；探針只看「有回來的
  那幾根戳記」，若連一根都沒有才是 FAIL。
- **活體第 3 項在北京白天綠、但盤中紅**：正常——北京白天 ET 是前一晚，目標日
  早已定稿；真正要盯的是北京 04:00–05:00 與 21:00–23:00 這兩個交界。
- **Tk / `init.tcl` 相關錯誤**：與本手冊無關（系統 python 缺 Tcl），換 conda python。
