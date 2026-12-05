# Alpaca 隔夜報價（P6，opt-in）

日期：2026-12-05　範圍：`fa/data/alpaca_provider.py`、`fa/config/user_config.py`、
`fa/data/providers.py`、`fa/data/intraday_provider.py`

## 為什麼要有這個 provider

23/5 之後，美股隔夜時段是 21:00–04:00 ET（見 `23_5_session.md`）。實測
yfinance 的 `interval=1m&includePrePost=true` 每天只吐 04:00–19:59 ET，20:00
之後一行都沒有；Yahoo 的 `overnightMarketPrice` 只在 `quote` 端點、需要
cookie + crumb、且沒有歷史 bar（見 `23_5_monitor.md`）。所以在「不打真網路就
宣稱有能力」的前提下，唯一能誠實回答隔夜是否有成交的來源是 Alpaca 的 Blue
Ocean ATS（BOATS）成交資料。

**預設仍然是 yahoo。** 這個 provider 只有在你主動設定 APCA key 之後才會被
provider registry 登記成「可宣告 OVERNIGHT」；沒 key 時 `capabilities("alpaca",
KIND_INTRADAY)` 回 `None`，`session_is_supported("alpaca", "OVERNIGHT")` 為
False，監控與 GUI 走既有的誠實降級路徑，行為與沒有這個模組時完全相同。

## 怎麼啟用

1. 到 Alpaca 申請帳號與 **data** 用的 key（Basic 方案即可；BOATS 歷史 bar 有
   約 15 分鐘延遲）。
2. 三選一放憑證（後兩者優先序：環境變數 > 使用者設定檔）：
   - 環境變數：`FA_ALPACA_KEY_ID`、`FA_ALPACA_SECRET`
   - GUI：主視窗「設定」→「Alpaca 隔夜報價」區塊，填 Key ID／Secret 後按
     「儲存」；同一個區塊有「測試連線」（背景執行緒打一次最近的 BOATS bars，
     不會卡住視窗）與「清除」。介面只顯示遮罩值，Secret 不會明文回填。
   - 使用者設定檔（原子寫入、0600）：

     ```python
     from fa.config.user_config import set_alpaca_credentials
     set_alpaca_credentials("PK...", "your-secret")
     ```

     寫入 `%APPDATA%\FundAnalyzer\config.json` 的 `alpaca` 段（可用
     `FA_CONFIG_DIR` 覆寫位置）；`clear_alpaca_credentials()` 只刪這一段，不動
     DeepSeek 與 trend-label 的設定。
3. 驗證：

   ```powershell
   python scripts/probe_alpaca_235.py --tickers AAPL,NVDA,SPY
   ```

   exit code：`0` = 有憑證且拿到隔夜 bar；`1` = 有憑證但沒資料或出錯；`2` =
   沒憑證（合法狀態）。探針只讀，不寫 DB、不寫輸出目錄。

## 用到的端點與參數

```
GET {FA_ALPACA_DATA_URL}/v2/stocks/{symbol}/bars
    timeframe=1Min
    start=<UTC ISO8601>
    end=<UTC ISO8601>
    feed=boats            # 寫死；overnight 是 latest 端點的參數，對 /bars 會 400/422
    adjustment=raw
    sort=asc
    limit=<1..10000>
    page_token=<翻頁用>
```

`FA_ALPACA_DATA_URL` 預設 `https://data.alpaca.markets`、`FA_ALPACA_TIMEOUT`
預設 30 秒、`FA_ALPACA_MAX_LIMIT` 預設 10000（皆見 `fa/config/__init__.py`）。

## 錯誤 → 可讀原因

| 狀態 | `unavailable_reason` | 意義／下一步 |
| --- | --- | --- |
| 沒憑證 | `not-configured` | opt-in 未啟用，不連網；設定 key 或忽略此 provider |
| 401 | `auth-failed:401` | key 錯／過期。401 的 body 是 HTML，**不能**當 JSON 解析 |
| 403 / 422 | `not-subscribed` | 方案不含該 feed 或市場；確認有 BOATS data 權限 |
| 429 | `rate-limited:429` | 觸及 200 次/分鐘上限；退避後重試 |
| 連線/逾時 | `transport-error` | 網路或供應商異常；不改資料、不重試無限次 |
| 200 但空 | `no-bars` | 該窗口真的沒有成交。**這就是答案，不要合成** |

**永不合成。** 沒有 bar 不會退化成前值、不會插值、不會補 0；缺 `Close` 的 bar
直接丟掉。呼叫端看到 `unavailable_reason` 才可能誠實降級——這與
`market_monitor` 既有的 `session_quotes_gap` 路徑一致。

## 資料語意（會影響解讀）

- `t` 是 bar 的**開始**；`IntradayBar.end = start + 1min`，`session_state` 由
  `resolve_session(end)` 決定（與 `extended_hours_provider` 一致）。04:00 整的
  那一根算 PRE_MARKET，不是 OVERNIGHT。
- `t` 可能帶 **9 位奈秒**；`parse_bar_time()` 截斷到 6 位（不四捨五入，否則會
  把 bar 推到下一秒）。
- 只有 Blue Ocean ATS 的成交量，**不含** consolidated tape；免費方案延遲約 15
  分鐘，不能當即時報價。
- 不是每檔都有隔夜成交（`overnight_tradable` 不保證）→ 空的 `no-bars` 是常態
  而非錯誤。
- capability 宣告 `PRE_MARKET / REGULAR / EARLY_CLOSE / POST_MARKET /
  OVERNIGHT`，**不宣告 PAUSE**：20:00–21:00 是交易所維護空窗，沒有來源能給
  報價，那不是能力缺口而是事實。

## 測試

`tests/test_alpaca_provider.py`（全離線，`FakeSession` 取代 `requests.Session`）
釘住四條契約：沒憑證不連網、`/bars` 永遠 `feed=boats` 且永不帶隔夜 feed
值、401/403/422/429 各自給原因不拋例外、空 bars 不合成。另加
奈秒截斷、翻頁、`04:00` 邊界與 `get_intraday_provider("alpaca")` 仍不改預設。

```powershell
python -m pytest tests/test_alpaca_provider.py tests/test_providers.py tests/test_intraday_provider.py -q
```

## 刻意沒做的事（留給後續）

- **沒有接進 `market_monitor`**：P6 只提供能力，讓誰吃、怎麼標記仍是
  `fa/analysis/market_monitor.py` 的決定（另一張卡），本卡禁止改它。
- **GUI 只有設定區塊，沒有行情畫面**：`fa/gui/settings_dialog.py` 的
  「Alpaca 隔夜報價」區塊可以輸入／保存／清除憑證與測試連線；行情仍由
  provider 層提供，GUI 不另外顯示 Alpaca 專屬圖表。
- **沒有 rate limiter**：請求量小（一個監控輪 ≤ 數檔），先以 200 次/分鐘的
  capability 宣告為準，超量由 429 明確擋下。
- **沒有把 Alpaca 放進 `provider_health` 的健康矩陣**：等真的有 lane 消費它再
  談。
