# 23/5 隔夜交易：session 模型決策紀錄

Nasdaq 自 **2026-12-06 21:00 ET** 起把美股交易時段拉成「23/5」：21:00–04:00
隔夜、04:00–09:30 盤前、09:30–16:00 正常盤、16:00–20:00 盤後、20:00–21:00
交易所維護空窗。本檔記錄 `fa/market/session.py` 的設計決定，供 review 與後續
改動參考；原始規則事實見 `docs/CHANGELOG.md` 2026-12-05 小節。

## 狀態機

`SessionState` 在原有成員之後追加兩個（順序不動，避免影響既有比對）：

| 狀態 | 判定 | 備註 |
| --- | --- | --- |
| `OVERNIGHT` | 21:00–24:00（開下一交易日）／00:00–04:00（尾巴） | 21:00 那一場用 ET 日期標記，`trade_date` 才是成交歸屬日 |
| `PAUSE` | 週一至週四 20:00–20:59 | 只有「今晚 21:00 真的會開盤」才算 |
| `CLOSED` | 其餘 | 週五 20:00 之後、週六、長假前一晚 |

## D1：PAUSE 只存在週一至週四 20:00–20:59（刻意決定）

原本的壁鐘判斷會在**週五 20:00–20:59**（本週最後一場已收，下次開盤是週日
21:00）與**長假前一晚 20:00–20:59**（隔天不是交易日，當晚 21:00 不會開）也標成
`PAUSE`，於是 `fa/market/quotes.py` 的 `LAST_KNOWN_STATES` 與 GUI 的「維護空窗
（20:00–21:00 無交易，下一場 21:00 開）」文案會指向一個不會發生的 21:00 開盤。

現行規則：`PAUSE` 的必要條件是「今晚 21:00 會開隔夜 session」，也就是
`calendar.is_trading_day(隔天)`。週五晚上與長假前一晚因此回到 `CLOSED`。
`resolve_session()` 與 `trade_date_for()` 兩邊共用同一個狀態機，不會出現
「狀態說 PAUSE、交易日卻指下週一」的矛盾。

## D2：trade date 只有一套口徑

`trade_date_for(instant)` **直接回** `resolve_session(instant).trade_date`，
不再另寫一份壁鐘判斷。`market_session.trade_date` 的定義：

- `OVERNIGHT`（21:00–24:00）→ 開盤那天 +1（＝下一個交易日）
- `OVERNIGHT`（00:00–04:00 尾巴）→ 當天
- `PAUSE` → 下一個交易日（星期六日、假日自動跳過）
- 其餘 → `session_date`（ET 日曆日），與 23/5 之前逐位元相同

這樣 `bar_trading_date`、盤中快取、監控快照全部吃同一口徑，`PAUSE`/週五夜/
週日夜/假日前一晚不會各說各話（`tests/test_market_session_235.py` 有 30 分鐘
步長的全掃描斷言）。

成本：`trade_date_for()` 現在要跑一次 `resolve_session()`（ZoneInfo 有快取，
日曆查詢是 dict）。熱路徑（逐根 bar）若真的量測到瓶頸，請在呼叫端做「同一
交易日內快取」，不要在此函式另開第二套判斷。

## D3：閘門是 per-instant，不是 feature flag

`OVERNIGHT_EFFECTIVE_FROM`（預設 2026-12-06 21:00 ET，可用
`FA_US_OVERNIGHT_FROM` 覆寫）之前的任何 instant 仍走 M1 邏輯，PIT 回測與歷史
監控因此可重現。`FA_US_OVERNIGHT_ENABLED=0` 可整體關閉 23/5；關閉時
2026-12-06 21:00 ET 起回 `CLOSED`、`trade_date_for()` 回當日、refresh 回 300 秒。

測試要 patch **`fa.market.session.US_OVERNIGHT_ENABLED`**（模組內已綁定的名字），
patch `fa.config.US_OVERNIGHT_ENABLED` 無效。

## payload 形狀變更

`MarketSession.to_dict()` 新增 `trade_date` 欄位（`session_date` 之後），所以：

- 之後新寫入的 `provider_snapshots.payload_digest` 會與舊版不同——這是預期，
  digest 只要對同一次寫入可重算即可（`fa/analysis/monitor_snapshot.py` 的
  `digest_of()` 忽略 `created_at`/`payload_digest`，其餘欄位全收）。
- 既有列不重算，因此舊 digest 仍然有效；**沒有**任何去重邏輯要求跨版本
  digest 相等（若未來新增，必須把 payload 版本號納入 digest 或先 strip 新鍵）。

## 2027 行事曆（已落地）

`fa/utils/calendars/us.py` 的假日表與本檔上方的 `us_early_closes` 已補到 2027。
`_local_calendar_source()` 由表本身推導年份區間，所以 `calendar_source` 自動變成
`USCalendar(2023-2027)` / `us_early_closes(2023-2027)`，不需要另外改字串。

2027 假日的推導依據（NYSE/Nasdaq 規則；2027 年結束前若交易所另行公告調整，
以交易所為準）：

| 假日 | 2027 日期 | 規則 |
| --- | --- | --- |
| New Year's Day | 01-01（週五） | 固定 1 月 1 日 |
| Martin Luther King Jr. Day | 01-18 | 1 月第 3 個週一 |
| Presidents' Day | 02-15 | 2 月第 3 個週一 |
| Good Friday | 03-26 | Easter 2027-03-28 前的週五 |
| Memorial Day | 05-31 | 5 月最後一個週一 |
| Juneteenth | 06-18（週五） | 06-19 為週六 → 提前至週五 |
| Independence Day | 07-05（週一） | 07-04 為週日 → 順延至週一 |
| Labor Day | 09-06 | 9 月第 1 個週一 |
| Thanksgiving | 11-25 | 11 月第 4 個週四 |
| Christmas | 12-24（週五） | 12-25 為週六 → 提前至週五 |

早收日（13:00 ET）兩筆：

- `2027-11-26`：day-after-Thanksgiving（感恩節後週五）。
- `2027-07-02`：Independence Day 前一個交易日。2027 的 07-04 是週日、07-05 是
  補假休市，依 NYSE 在 2021 年（同樣 07-04 週日、07-05 休市）的處理，週五
  07-02 提前收盤。
- **2027 沒有聖誕夜早收**：12-24 本身就是聖誕補假日（週五），當天休市，不需要
  早收。

DST 邊界：2027-03-14 是 3 月第 2 個週日，當天 21:00 ET 由 EST（−5）轉為 EDT
（−4），對應 `2027-03-15T01:00:00Z`。此時 `resolve_session()` 回 `OVERNIGHT`，
`trade_date_for()` 與 `MarketSession.trade_date` 都是 `2027-03-15`（週一，交易日），
refresh 走 `DEFAULT_REFRESH_SECONDS`。11-07 是 11 月第 1 個週日，轉回 EST。

2028 及以後仍未收錄，`resolve_session()` 回 `UNKNOWN`（
`calendar_source` 帶 `unsupported-year:<year>`）；要把排程或回測延伸到 2028，
必須先補假日表與 `us_early_closes`，並同步更新
`tests/test_market_session.py::EarlyCloseTableTests` 的年份與筆數斷言。
