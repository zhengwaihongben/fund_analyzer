# Monitor-M4：盤後監控 GUI 補完（M4-01…M4-10）

本批把「盘后/盘前监控」窗口從「有數字但看不懂」補到可用：狀態列說得出 provider
的最後成功時間與錯誤類型、摘要區並列七個 M3 指標、表格補到 §15.3 的 15 欄並可排序、
手動／自動刷新與間隔可調、失敗時指數退避且不清空上一筆有效資料、關窗後不留任何
`after()` 回呼。

裁決以 `specs/MON_M4_rulings.md` 為準，落地校正以
`specs/MON_M4_alignment_notes.md` 為準（M3 已交付 13 欄，本批只加 `market`／`session`
兩欄；既有的 `local`／`fx`／`cny`／`contribution` 欄位 id 不改）。

## 1. 狀態列（M4-01）

`PostMarketWindow._session_line()` 逐段以 `｜` 串接：

```
Market：US｜Session：POST_MARKET｜美東：…｜snapshot：09:58–09:58｜fetched_at：…
｜provider：yfinance（ok）｜品質：fresh（即時）｜日曆：2023–2026
｜上次成功更新：2026-11-27 09:00:00 EST
```

- `上次成功更新` 取 `provider.last_success_at`，ISO 字串或 `datetime` 都吃，
  一律換算美東（`_parse_instant()` ＋ `_et_text()`）。
- `錯誤類型` 取 `provider.error_kind`（例如 `retry-exhausted`），只有非空才印；
  `rate-limited` **不算** error（見 §5）。
- `品質` 是 `_status_text()` 的中英對照輸出：`fresh（即時）`／`stale（過期）`／
  `last_known（最後已知）`／`missing（缺資料）`／`invalid（無效）`／
  `unsupported（不支援）`。休市（CLOSED／HOLIDAY／UNKNOWN）一律 downgrade 成
  `last_known`，不得當成 fresh（裁決 D3）。

## 2. 摘要區七指標（M4-02）

`lbl_summary`（多行、`justify="left"`）由 `_format_summary()` 產生：

| 指標 | 來源 | 缺值 |
| --- | --- | --- |
| 已知淨值貢獻 | `known_nav_contribution` | `—` |
| 已覆蓋平均 | `estimate_return`（附「非基金預估漲幅」） | `—` |
| 覆蓋率 | `coverage_ratio` | `—` |
| 過期權重 | `stale_weight` | `—` |
| 缺資料權重 | `missing_weight + unsupported_weight` | `—` |
| FX 貢獻 | `fx_contribution` | `—（無資料）`，**不得**寫 `0.00` |
| snapshot 時間範圍 | `snapshot.time_range` | `—` |

「缺資料權重」刻意把 `unsupported`（含未映射）加進來：M3 的 `missing` 桶只算
「有映射但沒報價」，未映射走 `unsupported`；兩者對使用者都是「沒資料」，分開看會
低估缺口（alignment notes §2.4）。

`lbl_alert` 只在有事時有字：

- `coverage_ratio < LOW_COVERAGE_THRESHOLD(0.6)` → 紅字
  `⚠ 覆蓋率過低：僅 25.0% 持倉有有效報價，其餘不計入`；
- 正常時 `text=""`（前景色 `#333333`）。

門檻 0.6 與 M3 的「覆盖过低（<0.10）」是兩個不同判準：前者是「這個平均不能當基金
漲跌看」，後者只是提示覆蓋極低，兩者可以同時出現。

## 3. 表格 15 欄與狀態語彙（M4-03／M4-04）

欄位順序（`tree["columns"]`）：

```
ticker name weight market currency session regular post local fx cny
contribution quote_time age status
```

- 缺值一律 `--`，**不得**出現 `0.00`／`0.00%`／`平盤`；`contribution`／`fx`／`cny`
  是帶正負號的百分比。
- `market`／`currency` 由 `build_market_monitor()` 補：`market` 優先取持倉列的
  交易所、其次 `resolve_ticker().market`（`HKEX` 正規化成 `HK`）；`currency` 依序為
  持倉列值 → `_MARKET_CURRENCY = {"US":"USD","HK":"HKD","SIX":"CHF","LSE":"GBP"}` →
  mapping 自帶值。未映射的持倉兩者都是 `None`（表格顯示 `--`），所以
  `asset_type` 未支援的列不會被硬塞一個市場。
- 每筆 holding 另有機器可讀的 `status_code`（`fresh`／`stale`／`missing`／
  `unsupported`）；`status`（中文）語義不變。
- 狀態欄印 `代碼（中文）`，由 `_status_text()` 映射。
- `weight`／`local`／`contribution`／`age` 四欄表頭掛 `command=self._sort_by(c)`：
  預設 desc，再點同欄切 asc，`None` 永遠排在有值之後（`_sort_key()` 回
  `(value is not None, value or 0.0)`）。表格由 `_render_rows()` 統一繪製，
  `_update_ui()` 與 `_sort_by()` 共用。

## 4. 刷新控制與退避（M4-05／M4-06）

控制列：`[手動刷新] [☑ 自動刷新] 間隔 [自動（依時段）▾]`，間隔選項
`30／60／120／300／900 秒`。

- `refresh_data(*, manual=False)` 仍受 `_fetching` 守門：手動刷新**不會**堆疊第二條
  抓取線程。
- `_base_interval_ms` 預設由 `session.refresh_interval_seconds` 決定
  （`_apply_interval()`）；選了固定間隔就以 `_manual_interval_ms` 為準，選回
  `自動（依時段）` 再回到 session 值。舊欄位 `_refresh_interval_ms` 保持同步。
- 退避公式：

```
delay = min(max(base, MIN_REFRESH_INTERVAL_MS=5s) * 2 ** min(failures, 10),
            MAX_REFRESH_BACKOFF_MS=900s)
```

`failures` 在 `_show_provider_failure()` 內 +1（上限 10），成功一次（`_update_ui()`
設定 `_last_payload` 之後）歸零。下一輪由 `_poll_result_queue()` 用
`_schedule_refresh(self._next_delay_ms())` 安排，成功與失敗不會同速重試。

## 5. `rate-limited` 與 provider error（M4-06／M4-07）

兩者刻意分開：

| 情況 | 判斷依據 | 顯示 |
| --- | --- | --- |
| 觸發速率限制 | `provider.unavailable_reason == "rate-limited"` | `lbl_alert` 橘字（`#e65100`）`⏳ 已達 provider 速率限制…`，狀態列**不得**出現 `provider error` |
| 真的失敗 | 抓取拋錯（`_show_provider_failure()`） | 狀態列紅字 `provider error: <type>｜錯誤類型：…｜資料時間：…｜上次成功更新：…｜保留上一筆資料（非即時）`；`lbl_alert` 紅字 `⚠ provider 失敗…` |

`資料時間` 取「最後一次成功 payload 的 `snapshot.fetched_at`」換算美東，不是現在時間
也不是本機時間。`_last_error` 記 `"<type>: <msg>"`，成功後回到 `None`。

## 6. 保留上一筆有效資料（M4-08）

`_update_ui()` 開頭看到 `status == "error"` 就轉 `_update_error_ui()` 並 return：

- 已經有成功 payload → 表格列數、`lbl_estimate`、`lbl_summary` **全部不動**，
  只更新 `lbl_alert`（含 `資料時間`）與 `lbl_time`；
- 首次載入就失敗 → 清空表格、大字 `無有效報價（非基金預估漲幅）`、摘要清空、
  `lbl_alert` 印第一條 message。

`_last_payload` 只在成功路徑更新，所以「保留」的那份永遠是有效資料。

## 7. 關窗生命週期（M4-09）

全檔只有 `_after()` 一處呼叫 `self.after(...)`，每個 id 都登記進 `_after_ids`：

- `close()` 先取消 `_poll_id`／`_refresh_id`，再取消 `_after_ids` 裡所有殘留 id，
  之後才 join 抓取線程、`destroy()`、觸發 `on_close` 回呼；
- 關閉後 `_after()` 回 `None`、`_schedule_refresh()` 不排程、`refresh_data()` 不啟
  線程、`_update_ui()` 直接 return，不再碰任何 widget；
- 可驗證的硬判準：`root.tk.call("after", "info")` 在 `close()` 後必須是空字串。

## 8. 驗收

```powershell
cd fund_analyzer
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ..\fund_analyzer_improvement\specs\mon_m4_check.ps1
python -m unittest tests.test_gui_post_market_m4 -q
```

一鍵腳本 `mon_m4_check.ps1` 共 31 個 check，尾行 `M4: ALL CHECKS PASSED (31 passed)`；
`tests/test_gui_post_market_m4.py` 覆蓋 M4-01…M4-09 的行為，Tk 不可用時
`skipUnless` 跳過。
