# QDII 估值與 Nasdaq 23/5：收盤價的定稿與交易日口徑

2026-12-06 21:00 ET 起，Nasdaq/NYSE Arca/Cboe 等場所進入 23 小時交易：隔夜
21:00-04:00、盤前 04:00-09:30、常規 09:30-16:00、盤後 16:00-20:00，20:00-21:00
為唯一維護空窗。**16:00 ET 的 Closing Cross 不變**，所以基金淨值的計算基礎
（每估值日一個收盤價）沒有改變；改變的是「現在是哪一段」與「這根 bar 算哪一天」。

## 決策 A：未定稿就不估

QDII 淨值估算只採用**已定稿的收盤價**。若估值目標日的美股 session 還沒走完
收盤競價，`estimate_qdii_nav` 回 `status="awaiting-close"`，附帶 `bar_final_at`，
不產生 `estimated_nav`，也不寫 `estimation_runs`／`estimation_results`。

理由：隔夜與盤後價格是信號層的數字，不是收盤價。用它們代入「T 日淨值」
會把盤中波動混進一個以收盤價定義的量，而且事後無法從 DB 分辨那一列是
用收盤價還是用 02:00 的報價算出來的。寧可明確說「還沒好」。

## bar 定稿規則（單一權威）

| 問題 | 權威 | 落點 |
| --- | --- | --- |
| 這根 bar 屬於哪個交易日 | `fa.market.session.trade_date_for(stamp)` | `fa/data/qdii_market._frame_from_chart` |
| 該交易日何時定稿 | `us_bar_final_at(day)` = 收盤（半日 13:00 ET）＋ `FA_PRICE_AVAILABILITY_LAG_MINUTES` | 同上 |
| 現在是否已定稿 | `us_bar_is_final(day, now=...)` | 抓取時過濾、估算前把關 |
| 該序列是不是美股 | `is_us_session_zone(exchange_timezone)` | 抓取時判定 |

刻意採用**逐筆判定**而不是全域開關：

- `stamp >= OVERNIGHT_EFFECTIVE_FROM`（2026-12-06 21:00 ET）才走
  `trade_date_for`；更早的 bar 沿用原本的 UTC 日曆日 → 2026-12-06 之前
  的估算結果逐位元不變，PIT 回測不受影響；
- 非美市場完全不套用美股規則；
- 沒有時區資訊又沒有交易所資訊時，退回 UTC 日曆日。

`_frame_from_chart` 另外負責：

1. **剪裁**：請求端會多要一天（避免晚戳記被切掉），但回傳前一律依 `end`
   丟掉 `price_date > end` 的點，呼叫端不可能把超出窗口的日期寫進 DB。
2. **丟棄未定稿 bar**：美股序列中，交易日尚未定稿的 bar 不進 DataFrame。
   它既不會被估值用到，也不會被 `save_prices` 存成一列假的收盤價。

## 舊的 untimed 列

H3 之前的 `market_prices` 列沒有 `available_at`／`fetched_at` 證據，
`_market_data` 以前直接跳過，於是那列髒資料永遠存活。現在：

- 活體估算（`as_of is None` 且有可寫入的 repository）把這類 ticker 併回
  `missing` 重新抓一次；
- 抓回來的序列由 `_stamp_fetched_at` 補上抓取時間（`fetched_at`），
  之後就受刷新閘門管；
- `report["untimed_refetched"]` 記錄實際重抓了哪些 ticker。

只動「這次真的要下載」的路徑：重放（`as_of` 給定）仍然零下載、零寫入。

## 與其他 lane 的邊界

本次只改 QDII 的 bar 口徑與估算閘門。以下仍走舊假設，屬其他卡：

- `fa/data/freshness.py`、`fa/data/refresh_gate.py`：日線可用時間仍是
  close + lag 的推導值（P2）；
- `fa/data/providers.py` 的 yahoo capability 只宣告 4 個 session state，
  隔夜盤中報價仍拿不到；`fa/analysis/market_monitor.py` 的隔夜報價能力（P3）；
- `fa/data/fx_provider.py` 另有一個同名的 `bar_trading_date`；
- `fa/data/price_pipeline.py` 的 `available_at` 仍是 close + lag。

尚未覆蓋的 finality 邊界（有意留給後續卡，不是遺漏）：

- **非美股持倉沒有 finality 閘門**：`us_bar_is_final` 只對美股序列生效。
  純港股／其他亞洲市場持倉若在該市場收盤前被估值，`returns/base.py` 的
  `point_on_or_before` 仍會取到當日未定稿 bar（`sessions_stale` 對同日回 0）。
  R1 那條路徑現在是靠美股 awaiting-close 閘門擋住的，非美股沒有對應保護。
- **美股休市日**：目標日是美股假日時本來就沒有 bar，
  `us_bar_final_at` 不會讓它變成 awaiting-close，會落回既有的 stale 對齊
  （取前一個交易日收盤）。這是既有行為，但 23/5 之後更容易被踩到。

## 驗證

- `scripts/probe_qdii_235_close.py`（離線、唯讀）：11 個檢查覆蓋收盤前/後、
  隔夜 21:00 ET 歸次日、19:30 ET 不漂到 D+1、未定稿 bar 被丟、`end` 剪裁、
  半日 13:00 ET、週五夜不滾到週一、非美不受影響、2026-12-06 前逐位元不變。
- `tests/test_qdii_estimator_stale_endpoints.py::UsCloseGateTests`：
  awaiting-close 且 `list_estimations` 為空；同一目標日在收盤後可以估。
- `tests/test_qdii.py`、`tests/test_qdii_estimator_stale_endpoints.py`、
  `tests/test_nav_estimator_v2.py` 共 78 passed。
- `tests/test_cli.py::QdiiSummaryTests::test_awaiting_close_prints_no_numbers`：
  CLI 在 awaiting-close 時不印任何 `%`／`None`／估算值。
- `tests/test_gui_formatting.py::StatusTests::test_awaiting_close_is_deferred_not_failed`
  與 `tests/test_gui_qdii_d1.py::AwaitingCloseHeadlineTests`：GUI 只顯示中文
  「待收盤定稿」／「延後估算」，英文 status 原值不外洩。

## 刻意修正，不是回歸：end 剪裁與 pre-gate finality 丟棄

`_frame_from_chart` 的兩個新行為對 **2026-12-06 21:00 ET 之前**同樣生效，
因為它們是資料衛生，不是 23/5 規則：

- **`end` 剪裁**：供應商會多送一天（`period2 = end + 1 day`）。base 版把多送
  的那一天一起寫進 `market_prices`，現在丟掉。實測 `end="2025-06-09"`：
  base 3 列、現版 2 列。**已產出的估值數字不變**（`point_on_or_before` 本來
  就只取 `<= target` 的點），改變的只有 DB 的 bar 列數。
- **finality 丟棄**：US bar 在 `us_bar_final_at(trade_date)` 之前不落庫。對
  pre-gate 的歷史日期那個時刻早已過去，沒有東西會被丟。

因此審查時看到 base/現版的 `market_prices` 列數不同屬預期；判準是
`price_date <= target` 且不存在 `price_date > target` 的列。

## 兩個殘留風險的處置

1. **awaiting-close 仍會寫 `market_prices`**：決策 A 的「零寫入」只約束
   `estimation_runs` / `estimation_results`。bar 是市場觀測值、不是估值，
   寫入不改變任何淨值，且讓下一次分析不必重抓，因此刻意保留。驗證方式：
   `repository.list_estimations(code) == []`，同時 `market_prices` 有當日 bar。
2. **`refresh_data=True` 會覆寫 `refresh` 欄位**：awaiting-close 的紀錄由
   `_empty_record` 產生，**不掛 `refresh` / `refresh_report`**，所以重放
   （同一 `as_of` 再跑一次）不會被前一次的刷新結果污染；狀態每次都由
   `us_bar_is_final(target_date, now=as_of)` 即時重算。

## t9 審查留下的三條 latent（只記錄，不修）

- **F-b `refresh_data=True` 與 `as_of` 併用**：仍會下載並寫入 `market_prices`
  （決策 A 只擋 `estimation_runs`/`estimation_results`）。目前沒有生產呼叫端
  同時指定兩者；若未來要支援「補算歷史＋強制刷新」，需先決定它是否違反 PIT。
- **F-c 假日的 `us_bar_final_at` 回 21:30Z**：假日沒有 bar，這個時間點只是沿用
  `REGULAR_CLOSE` 的推導值，無害；不要拿它當「假日有 bar」的證據。
- **F-d 批次入口對 awaiting-close 的措辭**：批次流程把它歸進「未完成／失敗」，
  語意偏「失敗」，實際是「延後」。本輪只修 CLI 與 GUI 的措辭，批次入口不在卡
  的 inScope。

## 時區別名大小寫（t13）

`_US_SESSION_ALIASES` 改成大小寫不敏感的映射（`_CaseInsensitiveAliases`，lookup
時做 `strip().lower()`），因此 `EST`/`est`/`America/New_York`/`america/new_york`
對 `bar_trading_date` 與 `fa.data.qdii_market.is_us_session_zone` **兩處**都是
同一個答案。之前兩邊各自大小寫敏感比對，vendor 回小寫時會出現「一邊說是美股、
一邊說不是」，然後 `bar_trading_date` 靜默落 UTC fallback。非美與未知時區的
行為沒有改變（未知仍 warning + UTC）。
