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
- 重放（帶 `as_of`）時，`now` 由呼叫端透傳成 `as_of`，因此寫進
  `record.refresh.now` 的是 `as_of` 而不是 wall clock。這是可觀察差異：
  同一 fixture 在改動前後各重放一次，JSON 全欄比對只差這一個欄位
  （status / 目標日 / 估算淨值 / 覆蓋率 / warnings 全部相同），屬預期且更正確。

## 已知邊界（不在本卡片）

- **bar finality 的落庫端**：`fa/data/price_pipeline.py` 的 `available_at` 仍是
  「收盤 + provider lag」，尚未檢查當日 bar 是否已定稿（P1）。
- **隔夜盤中報價能力**：`fa/data/providers.py` 的 yahoo capability 只宣告 4 個
  session state，隔夜段的 intraday fetch 仍不會發（P3）。
- **QDII 日期歸屬**：`fa/analysis/valuation_dates.py` 與 `fa/data/qdii_market.py`
  的 UTC normalize 由 P1 處理；本卡片不動估值語意。
- `fx_provider.py` 另有同名 `bar_trading_date`，語意是 FX 的倫敦日界，刻意分開。

### 時區別名

`fa/data/freshness.py::_is_us_venue` 只認 `profile.exchange_timezone`
（`fa/market/profiles.py` 固定給 `America/New_York`／`US/Eastern`），**不維護
第二份別名表**。vendor 回報的時區字串（`EST`、`EDT`、`America/Detroit`）由 P1 的
`fa/data/price_provider.py::_US_SESSION_ALIASES` 統一映射到 `America/New_York`。

不 import 那張表是刻意的：`fa/data/price_provider.py` 會拉進 `requests`，而
`fa/data/freshness.py` 的模組契約是 pure、無網路依賴。兩者處理的輸入本來就不同
（freshness 只讀 profile 的固定時區，price_provider 才看 vendor 字串），因此共用
同一份判斷沒有意義。若未來有 venue profile 以別名宣告美股時區，`_is_us_venue`
需與該表對齊——這是已知差異。

## 假日當晚的隔夜段（暫定語意）

歐美假日當晚不存在 RTH session，23/5 是否照開 21:00-04:00 的隔夜段只有媒體
報導（REPORTED），沒有官方口徑（CONFIRMED）。目前行為：

- `resolve_session()` 在非交易日只承認「週日 21:00 ET 服務週一」那一種；其他
  假日的當晚落在 `HOLIDAY`，於是 `assess()` 回 `NOT_EXPECTED`
  （`not_expected:no-session`）——但**只有在那之前的資料已經覆蓋到最後一場
  已到期 session 時**才如此；資料若落後，現在回 `stale:missed-update`
  （見下一節）。
- 現有資料源（Yahoo 日線、AKShare）本來就拿不到假日夜盤的列印，所以這個保守
  判定目前不會漏資料。

**重評條件**：2026-12-06 23/5 生效後，若交易所或資料商給出官方假日隔夜口徑
（開或不開、trade date 歸屬），需重新評估 `_overnight_live` 的假日分支與
`assess()` 的 `NOT_EXPECTED` 條件。

## 休市時段的落後資料（P5）

`assess()` 過去在任何「非交易日、且當下沒有 session 在跑」的時刻一律回
`NOT_EXPECTED`（`not_expected:no-session`）。那等於告訴呼叫端「這筆還沒到期，
不用抓」；但市場前一場已經收盤、資料早就該有了——休市（週末、假日）不是
「歷史資料不必補」。後果是價格永遠落後一個 session，直到下一次開市才被發現。

現在的分流（`fa/data/freshness.py::assess`，新增 `market_closed` 標記）：

| 情形 | 之前 | 現在 |
| --- | --- | --- |
| 休市 + 最新已到期的那場已覆蓋 | `not_expected` | `not_expected`（不變） |
| 休市 + 落後一個已收盤 session（已過 expected+grace） | `not_expected` | `stale:missed-update`（含 `staleness_trading_days`） |
| 休市 + 只有 `fetched_at`、沒有 bar 戳記 | `not_expected` | `stale:missed-update`（`staleness=None`） |
| 休市 + 還在 grace 內 | `not_expected` | `not_expected`（不變） |
| 休市 + 完全沒有任何觀測 | `not_expected` | `not_expected`（不變；避免把整批從未抓過的標的變成待刷新） |

- 「落後」由等價於正常路徑的 `_bar_covers_session()` 判定，bar 的 trade date
  走 23/5 的 `trade_date_for`；非美市場完全沒動。
- 交易日內的行為不變：`market_closed` 只在「市場時區的今天不是交易日」且
  「當下不是 OVERNIGHT」時成立。23/5 閘門前（2026-12-06 21:00 ET 之前）連
  OVERNIGHT 都不存在，因此閘門前行為逐位元不變。
- 對照（實測，`tests/test_freshness.py`）：2026-11-28（六）12:00Z 且 bar 停在
  11-25（三）→ 之前 `not_expected:no-session`、現在 `stale:missed-update`
  且 `staleness_trading_days=1`。

## 測試

`tests/test_freshness.py::OvernightSessionFreshnessTests`、
`tests/test_refresh_gate.py::OvernightExpectedSessionTests` 釘住：

- 北京 2026-12-08 09:00（ET 12-07 20:00 PAUSE）與 10:00（ET 12-07 21:00
  OVERNIGHT）兩個 instant 的狀態判定；
- 這兩刻查 12-08 的 `expected_available_at` 回 `None`，查 12-07 仍回 21:15Z；
- 隔夜 bar（trade date D+1）不得讓 D 變成 FRESH；
- 週日 21:00 ET 不算 `NOT_EXPECTED`；
- 閘門前（2026-12-04 21:00 ET）狀態與時間照舊。
