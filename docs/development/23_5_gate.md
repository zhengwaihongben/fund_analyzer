# 23/5 刷新閘門與新鮮度（P2）

2026-12-06 21:00 ET 起 Nasdaq（及 Arca/EDGX/24X/MEMX）進入 23/5：隔夜段
21:00-04:00 ET 的成交歸**下一個交易日**，而該交易日的官方收盤仍是 16:00 ET
的 Closing Cross。這使「最新已公布的會話」不再等於「日期最大的交易日」。

本卡片只改資料新鮮度與刷新閘門，不改 session 模型（`fa/market/session.py`
是 P0 交付的權威實作，本卡片只 import）。

## 新判據

### 1. 一根日線 bar 屬於哪個交易日

`fa/data/freshness.py::bar_trade_date(moment, market)`：

- 美股（`America/New_York` / `US/Eastern`）走
  `fa.market.session.trade_date_for()`：閘門前 = ET 曆日（與舊行為逐位元相同），
  閘門後 21:00-24:00 ET 的列印歸下一交易日。
- 其他市場沒有隔夜段，維持交易所當地曆日。

`assess()` 的 `covered` 與 `staleness_trading_days` 都改吃這個口徑。原本用
「bar 的當地日期 >= 最新已公布會話」判定覆蓋，在 23/5 下會把一根 21:00 ET 的
隔夜列印（trade date = D+1）誤判成覆蓋 D 的收盤，於是 `skip-fresh` 跳過一次
真正需要的刷新。

### 2. 未收盤的交易日不算已公布

`expected_available_at(..., now=...)` 新增可選 `now`：

- `now` 為 `None`（預設）時行為與改動前完全一致——既有呼叫端不受影響。
- `now` 落在 `OVERNIGHT`（21:00-04:00 ET）或 `PAUSE`（20:00-21:00 ET），且
  查詢的 `trading_date` 正是 `trade_date_for(now)` 時回 `None`：那場 session
  還沒經過 16:00 ET Closing Cross，收盤資料此刻不可能已公布。
- `fa/data/refresh_gate.py::expected_session_for()` 把 `now` 傳下去，因此隔夜段
  的「最新已公布會話」停在 D（而不是正在跑的 D+1）。

`assess()` 同樣帶 `now`，決策 A（未定稿不可用）在資料層成立：隔夜段不會把
正在跑的交易日當成可用資料。

### 3. 週日 21:00 ET 開始的 session 不等於「休市」

`assess()` 原本只要 ET 當天不是交易日就回 `NOT_EXPECTED`。23/5 之後週日
21:00 ET 起有一個服務週一的 session，因此該分支改成「除非
`live_session_state(...)` 是 `OVERNIGHT`，才回 `NOT_EXPECTED`」。其餘假日、
週六、週五 20:00 之後仍照舊。

## 相容性

- 2026-12-06 21:00 ET 之前：`trade_date_for()` 等於 ET 曆日、
  `live_session_state()` 永不回 `OVERNIGHT`/`PAUSE`，四個測試檔既有斷言
  **零修改**即通過。
- 未傳 `now` 的 `expected_available_at()` 呼叫端行為不變。

## 已知邊界（不在本卡片）

- **bar finality 的落庫端**：`fa/data/price_pipeline.py` 的 `available_at` 仍是
  「收盤 + provider lag」，尚未檢查當日 bar 是否已定稿（P1）。
- **隔夜盤中報價能力**：`fa/data/providers.py` 的 yahoo capability 只宣告 4 個
  session state，隔夜段的 intraday fetch 仍不會發（P3）。
- **QDII 日期歸屬**：`fa/analysis/valuation_dates.py` 與 `fa/data/qdii_market.py`
  的 UTC normalize 由 P1 處理；本卡片不動估值語意。
- `fx_provider.py` 另有同名 `bar_trading_date`，語意是 FX 的倫敦日界，刻意分開。

## 測試

`tests/test_freshness.py::OvernightSessionFreshnessTests`、
`tests/test_refresh_gate.py::OvernightExpectedSessionTests` 釘住：

- 北京 2026-12-08 09:00（ET 12-07 20:00 PAUSE）與 10:00（ET 12-07 21:00
  OVERNIGHT）兩個 instant 的狀態判定；
- 這兩刻查 12-08 的 `expected_available_at` 回 `None`，查 12-07 仍回 21:15Z；
- 隔夜 bar（trade date D+1）不得讓 D 變成 FRESH；
- 週日 21:00 ET 不算 `NOT_EXPECTED`；
- 閘門前（2026-12-04 21:00 ET）狀態與時間照舊。
