# 盤後監控使用指南（Monitor-M1／M2／M3／M5）

本檔說明盤後監控（「盘后监控」視窗）的 session 判讀、盤中報價資料層、匯率貢獻口徑與
快照／事後評估。GUI 快速開始、CLI 摘要與其他功能見 [usage.md](usage.md)；盤後 GUI 的
欄位、狀態列與關窗生命週期細節見
[monitor_m4_gui.md](../development/monitor_m4_gui.md)。

本檔章節：

1. [Post-market monitor (Monitor-M1)](#post-market-monitor-monitor-m1)
2. [盤中報價資料層（Monitor-M2）](#盤中報價資料層monitor-m2)
3. [匯率貢獻拆解與覆蓋口徑（Monitor-M3）](#匯率貢獻拆解與覆蓋口徑monitor-m3)
4. [快照與事後評估（Monitor-M5）](#快照與事後評估monitor-m5)

## Post-market monitor (Monitor-M1)

The 「盘后监控」 window resolves the US session from `America/New_York`
(`PRE_MARKET` / `REGULAR_SESSION` / `POST_MARKET` / `CLOSED` / `HOLIDAY` /
`EARLY_CLOSE` / `UNKNOWN`) and shows each holding's quote time, age, session and
quality. It refreshes every 60 s while a session is live and backs off to 300 s
when the market is closed, a holiday, or the calendar year is unknown.

On a half day (`us_early_closes`, 2023–2026) the 09:30–13:00 morning is a
`REGULAR_SESSION`; `EARLY_CLOSE` then covers **13:00–16:00** (still 60 s refresh,
300 s freshness threshold) and 16:00–20:00 is `POST_MARKET`. The status bar says
「早收後（13:00 收市）」, and the reference price is that day's 13:00 regular
close — the same rule as a 16:00 close on a normal day.

The headline is the **covered average** (`estimate_return`, mirrored as
`covered_average_return`): the mean pre/post-market move of the holdings that
actually have a quote. The UI labels it 「已覆蓋持倉平均，非基金預估漲幅」 — it is
*not* the fund's forecast return. `known_nav_contribution` is that average
weighted by the covered weight, and `uncovered_weight` is the share of the
portfolio without a usable quote.

On CLOSED/HOLIDAY/UNKNOWN days the window only shows last-known data and says so
(「最後已知資料，非即時」); an unknown calendar year (e.g. 2027) never displays a
flat 0%. A provider failure shows `provider error: <type>`, the last successful
update time, and keeps the previous snapshot instead of inventing numbers.

## 盤中報價資料層（Monitor-M2）

- **provider 能力** — `fa.data.providers` 宣告 `session_states`、`min_interval`、
  `history_days`、`has_bid_ask`、`rate_limit_per_minute`；盤中能力目前只有
  `yahoo`/`intraday`（`1m`、近 5 個交易日、含盤前盤後）。

  ```bash
  python scripts/provider_health.py --kind intraday --database COPY.db --json
  ```

  `status` 只認資料庫證據：主庫沒有盤中報價，因此 `intraday` 正常情況下是
  `unknown`（不是故障）；`--probe` 才會實際抓一小段。

- **ticker 對映** — `fa.data.ticker_mapping.resolve_ticker` 依「override → 舊規則
  （港股補零、`.`→`-`）→ 交易所後綴 → 未映射」決定，未映射代碼（例如 A 股）
  會列在監控 payload 的 `mapping.unmapped`，權重計入「未覆盖权重」，不會被靜默忽略。

- **盤中報價快取** — 存 `data/cache/intraday_quotes.db`（獨立 sqlite，
  `PRAGMA user_version=1`），不寫 `market_prices` 或任何日線表；`data/cache/`
  已被 `.gitignore`。損毀時自動重建，不影響研究資料庫。

- **納指期貨（`NQ=F`）** — 以日線 `fetch_daily_close_history` 的兩日收盤比率計算，
  僅供參考、不計入淨值（與 `docs/development/monitor_m2_market_data.md` 一致）。

- **unavailable 與重試** — provider 不支援該 session、被限流或沒有 ticker 時回
  `unavailable=True` 加固定 `unavailable_reason`（`session-not-supported:<state>`、
  `rate-limited`、`no-tickers`），不發網路請求；暫時性失敗重試最多 3 次、總等待
  不超過 1.5 秒，耗盡時 `error_kind=retry-exhausted`，不會偽裝成 `last_known`。
  設計文件：[monitor_m2_market_data.md](../development/monitor_m2_market_data.md)。

## 匯率貢獻拆解與覆蓋口徑（Monitor-M3）

The monitor now decomposes every covered holding into three parts that multiply
back to the renminbi move — `(1 + 本地) × (1 + 匯率) − 1` — so the row shows
本地涨跌、汇率涨跌、人民币涨跌 and 净值贡献 side by side. The fund-level
`local_contribution` / `fx_contribution` / `interaction_contribution` are the
weighted sums over the covered bucket only, and they add up to
`known_nav_contribution` exactly (the cross term is really accumulated, not
dropped).

**分母已改（M3）**：`coverage_ratio` 的**分母是基金總權重**（即 1.0），不再是
已揭露的前十大權重；`uncovered_weight` = 1 − `coverage_ratio`。因此同一份持倉的
`coverage_ratio` 會比 M2 小（例如 000369 的 10 檔只佔 46.09%，舊版顯示 100%，
M3 顯示 46.09%）。兩個舊語義改用新鍵承載：

- `total_weight` 仍是**已揭露權重之和**（000369 → 0.4609），不是 1.0；
- `disclosed_weight` 與 `total_weight` 同義，`undisclosed_weight` = 1 −
  `disclosed_weight`（000369 → 0.5391，落在「未揭露」桶）；
- `coverage_of_known` = `covered_weight / disclosed_weight`，回答「已揭露的部分
  裡有多少拿到了報價」；舊版的 `coverage_ratio` 就是這個數。

`covered_average_return`（= 舊鍵 `estimate_return`）依舊是**已覆蓋持倉的平均**，
不是基金漲跌；`known_nav_contribution` 是該權重加權後的淨值貢獻，兩者只差一個
除數。權重分成五桶且互斥：`covered` / `stale` / `missing` / `unsupported` /
`undisclosed`，總和為 1.0，payload 的 `weights` 與 `covered_weight`、
`stale_weight`、`missing_weight`、`unsupported_weight`、`undisclosed_weight`
同時提供；`contribution_version` 為 `M3`。

匯率缺失**不當 0%**：若某幣別沒有可用匯率（只有日線參考點、或完全沒資料），
該列的 `fx_change`／`cny_change`／`nav_contribution` 一律是 `None`，整列歸入
`missing`（原因為 `missing-fx`、`missing-reference-fx` 等），不進入已覆蓋桶；
`stale-fx` 同理歸入 `stale`。設計文件：
[monitor_m3_fx_contribution.md](../development/monitor_m3_fx_contribution.md)。

## 快照與事後評估（Monitor-M5）

盤後監控每次抓取都會凍結一份快照，存進獨立快取庫
`data/cache/monitor_snapshots.db`（`PRAGMA user_version=1`，已列入
`.gitignore`）。快照庫與研究資料庫完全分離，不寫 `market_prices`、不寫
`official_nav`，也不需要 migration；損毀或版本不符時整庫改名為
`*.corrupt-<UTC>` 後重建，GUI/CLI 不會因此失敗。

- 快照 ID：`mon-<基金>-<YYYYMMDDTHHMMSSZ>-<session_state>`，同一基金同一
  觀測時刻只會有一列（重存是更新，不是新增）。
- 「無效快照」（provider 失敗、覆蓋率 0 且沒有淨值貢獻）照樣寫入但標記
  `is_valid=0`；若同一 ID 已有有效快照，寫入會被拒絕（`would-clobber-valid`），
  避免壞資料覆蓋好資料。
- 持倉記錄保存 36 個欄位（`HOLDING_FIELDS`），匯率時間來源固定為
  `payload.fx_provider.fetched_at`，`holdings_snapshot_id` 由
  `repository.snapshot_id_for(fund, quarter)` 推導，查不到時為 `None` 並標
  `unknown`（不猜、不插補）。

事後評估（唯讀，只讀官方 NAV 與快照庫）：

```bash
python -m fa.analysis.monitor_evaluation --fund-code 000369
python -m fa.analysis.monitor_evaluation --fund-code 000369 --json
python -m fa.analysis.monitor_evaluation --fund-code 000369 \
    --store data/cache/monitor_snapshots.db --db data/database/fund_analyzer.db
python -m fa.analysis.monitor_evaluation --fund-code 000369 --min-samples 1
```

- 誤差語義：`error = known_nav_contribution − actual_move × 100`（百分點）；
  `actual_move` 由官方 NAV 配對 `base = 最後一個 < session_date 的淨值日`、
  `next = 第一個 >= session_date 的淨值日` 算出。
- 官方 NAV 未公佈 → `missing-next`（`nav-not-published`），沒有前一筆淨值 →
  `missing-base`，一律留 `None`，**不以 0 或前一日淨值代替**。
- 缺價（ticker 收盤價）→ `missing-prices` 並列出 `missing_tickers`，不重新
  歸一化權重。
- 報表永遠列出 `sample_n`／`missing_n` 與四個覆蓋率分桶；有效樣本低於
  `min_samples`（預設 20）時 `predictive_claim_allowed=false`，並附上固定
  聲明「不得宣稱」模型具備預測能力。`--min-samples` 只改門檻，不會隱藏小樣本
  分組。
- 產品庫一律以 `connect(path, read_only=True, allow_old_schema=True)` 開啟；
  目前只有基金 `000369` 有官方 NAV，其他基金會得到 `snapshot_n=0` 與清楚的
  警告，而不是假數字。

設計文件：[monitor_m5_snapshot_evaluation.md](../development/monitor_m5_snapshot_evaluation.md)。
