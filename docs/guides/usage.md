# Usage

How to run Fund Analyzer from the GUI or the command line. Installation and the
analysis reference live in the [README](../../README.md); backtest commands are in
the README section [Strategy backtesting](../../README.md#strategy-backtesting).


## GUI (recommended)

```bash
python fund_analyzer_gui.py
```

1. Enter a **fund code** (6 digits, e.g. `017436`).
2. Optionally set **benchmark**, **risk-free rate**, **start date**
   (`YYYY-MM-DD`) and output directory.
3. Leave **「忽略緩存（強制刷新）」** checked to bypass the holdings cache, or
   uncheck it to reuse a cache younger than 7 days.
4. Click **「開始分析」** (AUM is fetched automatically).
5. From there: **「打开综合报告」** for the combined HTML report,
   **「盘后监控」** for the session-aware post-market monitor,
   **「QDII 淨值估算」** for the handover estimate, or double-click any result file.

The other tabs are described in [GUI overview](#gui-overview).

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

## Command line

```bash
python fund_analyzer.py <fund_code> [options]
```

| Option | Default | Description |
| :--- | :--- | :--- |
| `--output DIR` | `output` | Output root directory |
| `--benchmark CODE` | `.NDX` | Benchmark index; `""` skips IR and the excess-return chart |
| `--benchmark-market` | `auto` | `auto` / `us` / `cn` / `hk` |
| `--risk-free RATE` | `0.02` | Annual risk-free rate |
| `--start-date DATE` | — | Tracking start date (`YYYY-MM-DD`) |
| `--fund-type TYPE` | `auto` | `auto`, `standard` or `qdii` (force the estimate) |
| `--qdii-as-of TIME` | now | Base time for the QDII estimate (`YYYY-MM-DD[THH:MM]`) |
| `--qdii-strict-pit` | off | Only use holdings whose disclosure date is verified (`verified-safe`) |
| `--qdii-backtest` | — | Score stored estimates against published NAV (MAE / RMSE) |
| `--no-cache` | — | Ignore the holdings cache |
| `--show` | — | Open all HTML reports in the browser |
| `-v, --verbose` | — | DEBUG logging |

```bash
python fund_analyzer.py 017436 --risk-free 0.02 --benchmark .NDX --show
python fund_analyzer.py 017436 --start-date 2023-01-01 --show
python fund_analyzer.py 000369 --fund-type qdii
python fund_analyzer.py 000369 --qdii-backtest
```

Strategy backtests, stored-report rendering and data maintenance have their own
scripts — see [Strategy backtesting](#strategy-backtesting).

Read-only tools open the database with SQLite `mode=ro` and never checkpoint it.
A copy that keeps a non-empty `-wal` but drops `-shm` is refused rather than
opened in `immutable=1` mode (which would hide committed rows); copy `.db`,
`-wal` and `-shm` together, or close every writer and retry — see
[the troubleshooting note](troubleshooting.md#a-read-only-copy-fails-with-an-uncheckpointed-wal).

## Multi-run comparison and experiment CSVs (P4)

- **GUI** — 報告與歷史 → 回測歷史：選 2 筆按「比較選取回測」開啟既有比較視窗；
  選 3–6 筆按同一按鈕開啟「多組回測比較」，可切換排名指標並匯出 Markdown。
  排名只用已保存的全期指標；權益曲線取其共同交易日、起點正規化為 100，僅供
  視覺比較。
- **CLI**

  ```bash
  python scripts/compare_runs.py --runs RUN_A,RUN_B --rank-by sharpe
  python scripts/compare_runs.py --runs RUN_A,RUN_B,RUN_C --json
  python scripts/compare_runs.py --runs RUN_A,RUN_B --md output/reports/multi.md
  ```

  沒有 `--md`／`--json` 時把 Markdown 印到 stdout；結束碼 0 成功、1 找不到
  資料庫或回測、2 參數錯誤。
- **實驗 CSV** — 研究實驗視窗 → 選一個實驗 → 「匯出 CSV」，輸出
  `output/research/csv/<experiment_id>_results.csv`（UTF-8 BOM、CRLF；包含
  失敗與 reused 的變體，欄位是固定頭尾加上排序後的參數與指標聯集）。


## Research bundle verification (P3)

Exported research bundles (`experiment_<id>` / `validation_<id>` directories or
`.zip` files) can be verified from the command line or the GUI:

```bash
python scripts/verify_research_bundle.py output/research/bundles/experiment_<id>.zip
python scripts/verify_research_bundle.py <bundle> --database data/database/fund_analyzer.db
python scripts/verify_research_bundle.py <bundle> --json --strict
```

- Exit codes: `0` verified (warnings are printed, not fatal), `1` a file hash or
  `data_snapshot` mismatch, `2` bad arguments or an I/O error.
- With `--database` the verifier rebuilds the price/FX slices for the window the
  manifest records and compares every row count and SHA-256; without it only the
  file hashes and provenance are checked.
- `--strict` turns provenance warnings (unavailable `git_commit`, missing
  `environment`/`data_snapshot`) into failures. Leave it off for bundles written
  before P3.
- GUI: **報告與歷史** tab → **驗證研究包**, pick a directory or zip, then **驗證**.

Since P3 the manifest also records `environment` (Python/Tk/fa versions, package
versions, git commit plus the reason it is unavailable) and `data_snapshot`
(schema version, window, per-table and per-series row counts, first/last dates
and SHA-256, plus the rebuild SQL). It never embeds price or FX rows.

## QDII holdings revisions, strict PIT and coverage (QDII-D1)

QDII holdings now live in an append-only revision ledger. Every import keeps the
disclosure type (`observed` / `estimated` / `unknown`), its source and evidence,
the raw payload hash, and a `revision_no`; re-importing identical content is a
no-op, while a changed weight appends a new revision. Use the importer rather
than editing the database by hand:

```bash
python scripts/import_qdii_holdings.py --database data/database/fund_analyzer.db \
  --fund 017436 --csv holdings.csv --quarter 2026Q3 \
  --holding-date 2026-09-30 --disclosure-date 2026-10-21 \
  --disclosure-type observed --disclosure-source eastmoney \
  --disclosure-evidence "sha256:<原文摘要>" --scope top10 --apply
```

It defaults to a dry run; `--apply` writes. It refuses (exit 2) an `observed`
disclosure without source/evidence, a weight sum above 100 %, duplicate asset
ids, or a database that still uses schema v11 (run
`python scripts/upgrade_database.py --database PATH --yes` first). Audit the
ledger with `python scripts/audit_qdii_holdings.py --database PATH [--json]`;
`--strict` exits 1 when any quarter still relies on an estimated or unknown
disclosure date.

Estimates default to the lenient point-in-time rule; `--qdii-strict-pit` (or the
GUI checkbox「嚴格 PIT（僅用已驗證披露日）」) drops estimated quarters and may fall
back to the last verified one. Run records store `strict_pit` and
`holdings_pit_status`. Quality lines report the scope (`top10` / 部分揭露 /
`unknown_scope`), the disclosed weight, and four coverage layers (holdings,
price, FX, valuation); a valuation coverage below 10 % only lowers the quality
grade (reason code `low-valuation-coverage`) and never renormalises the missing
weight. Full design and schema: [qdii_d1_holdings.md](../development/qdii_d1_holdings.md).

## Empirical loop and cross-currency comparison (P6)

- **Production research loop** — `scripts/p6_empirical_loop.py` rehearses the
  whole research loop on a throwaway copy, verifies the copy, then (only with
  `--i-have-authorisation`) writes the same loop to the production database:

  ```bash
  python scripts/p6_empirical_loop.py backup --db data/database/fund_analyzer.db
  python scripts/p6_empirical_loop.py rehearse --db data/database/fund_analyzer.db --workdir %TEMP%\p6_loop
  python scripts/p6_empirical_loop.py verify-copy --copy %TEMP%\p6_loop\loop.db
  python scripts/p6_empirical_loop.py apply --db data/database/fund_analyzer.db --backup data/database/backups/p6_<UTC>/fund_analyzer.db --i-have-authorisation
  python scripts/p6_empirical_loop.py verify --db data/database/fund_analyzer.db
  ```

  The backup directory keeps the database plus its `-wal`/`-shm` bytes and
  SHA-256 in `backup_manifest.json`. `apply` refuses a backup that does not
  match the current database, runs a pre-flight verification after the write,
  and restores the backup automatically when a stage fails. The three research
  bundles land in `output/research/bundles/`.

- **跨幣種比較** — `scripts/compare_runs_in_base.py` converts both runs to one
  base currency (default CNY) before comparing. When both runs already use the
  base currency it loads no FX at all and the report is identical to
  `scripts/compare_runs.py`.

  ```bash
  python scripts/compare_runs_in_base.py --left RUN_A --right RUN_B --database data/database/fund_analyzer.db
  python scripts/compare_runs_in_base.py --left RUN_A --right RUN_B --database data/database/fund_analyzer.db --base-currency USD --json
  ```

  The rate is CNY per unit (the `fx_rates` convention). A missing rate falls
  back to the closest earlier FX date for at most five FX sessions; a larger
  gap, or more than 2 % / 10 sessions without a rate, is refused with a message
  that points at **資料管理 → 更新 → 缺失補齊**. The backtest engine still
  produces CNY-based runs only; conversion applies to comparison and reports.

## 資料品質稽核 (QDII-D2)

資料品質工具只讀不寫；正式庫仍在 schema 11，任何寫入或升級請先複製資料庫
（見 [database_safety.md](../development/database_safety.md)）。

- **總覽報告** — metadata、表計數、覆蓋率、缺口、新鮮度、修訂原因、估計輸入、
  provider 健康狀態；`--check-conflicts` 才會連網比對 vendor 價格：

  ```bash
  python scripts/audit_qdii_data_quality.py --database data/database/fund_analyzer.db
  python scripts/audit_qdii_data_quality.py --database COPY.db --json --markdown output/audit.md
  ```

- **缺口檢查（CI 用）** — 每個價格/FX series 的缺漏交易日；`GAPS: OK` 代表沒有
  error 級問題，`--fail-on-warning` 會讓 warning 也回傳 1：

  ```bash
  python scripts/check_price_fx_gaps.py --database COPY.db --start 2025-01-01 --end 2026-11-28 --scope both
  ```

- **新鮮度** — 以「該市場自己的交易日」計算，`as_of` 當天不算；落後超過 2 個
  已完整交易日才算 stale；日曆未收錄的年份一律 `unknown`（`stale-unknown`），
  不會被當成 fresh。

- **修訂原因** — 新的修订列只接受 `pipeline-refresh`、`restatement`、
  `backfill`、`manual-fix`；舊列的描述文字保留不重寫，稽核會分開列出。

- **provider 健康** — `python scripts/provider_health.py --kind price|fx --json`
  從資料庫證據回答（最後成功、最後資料日、落後交易日、錯誤類型）；`--probe`
  才會實際抓一小段資料。

- **匯率方向** — 匯率一律是 CNY per unit；`validate_fx_direction` 會把顛倒的
  報價標成 `reciprocal`（整條拒絕）或 `out-of-band`（保留 bars + warning），
  不會靜默寫入。設計文件：[qdii_d2_data_quality.md](../development/qdii_d2_data_quality.md)。

## 估算品質政策 (QDII-D3)

估算結果現在附帶可機器判讀的品質資訊；四級（`high`／`medium`／`low`／
`unusable`）都會顯示完整摘要，差別只在強調程度與是否顯示點估計。

- **要不要相信數字** — `unusable` 代表資料不足以產生可信的點估計：估算淨值與
  漲跌顯示 `—`，明細仍會列出六個維度（持倉、價格、匯率、對應、時點、估值範圍）
  與對應的阻斷原因；`low` 會把標題標成「（偏低）」並把資產明細轉灰。GUI 的
  「資料品質」欄位同時顯示等級與分數。

- **Top 10 揭露** — 若持倉只取得前十大（`holdings_scope=top10`），品質等級
  **最高只到 `medium`**：未揭露的權重按未覆蓋處理，不是 0% 報酬。GUI 與
  Markdown 報告都會標示「Top 10 揭露」，請不要把前十大當成完整組合。

- **舊紀錄** — 既有紀錄的 `partial`／`ok` 不會被改寫，畫面照原樣顯示；沒有品質
  明細快照的紀錄（例如只從資料庫摘要回讀）會明確標示「明細不可得」，不會假造
  維度。設計文件：[qdii_d3_quality_policy.md](../development/qdii_d3_quality_policy.md)。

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

## QDII 估算準確度評估 (D4)

一鍵評估已保存的 QDII 估算與官方 NAV 的差距（唯讀，不產生新估算、不寫資料庫）：

```
python -m fa.cli 000369 --qdii-evaluate
python -m fa.cli 000369 --qdii-evaluate --qdii-evaluation-all-runs
python -m fa.cli 000369 --qdii-evaluate --qdii-evaluation-output output\reports
```

- `--qdii-evaluate`：只讀評估，預設每個（基金, 目標日）只留最新一筆估算；
  `--qdii-evaluation-all-runs` 關閉去重，逐筆列出。
- `--qdii-evaluation-output DIR`：另寫 Markdown／CSV／JSON 三份產物；
  只給旗標不給目錄時結果印在 stdout。
- 官方 NAV 只按 `official_nav.nav_date` 精確配對；缺官方 NAV 的估算列為
  `pending`（原因碼 `official-nav-missing`），不插補、不推估。
- 誤差語義：`error = estimated_nav - official_nav`（NAV 絕對值），
  `relative_error` 才除上官方 NAV；MAE 一律是 NAV 絕對誤差，MAPE 才是百分比。
  引用 MAE 時必須同時給樣本數（n）。

設計與判讀規則：[qdii_d4_evaluation.md](../development/qdii_d4_evaluation.md)。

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

## 資產類別政策（QDII-D5）

估算只對「已建模」的資產類別估值：`equity`、`equity_etf`、`etf`、`bond_etf`、`cash`。
其餘類別（`money_market`、`bond`、`fund`、`derivative`、`other`、`unknown`）
**保留權重但不估值**，品質報告以 `mapping-asset-type-deferred`（已識別但未建模）
與 `mapping-asset-type-unknown`（類別未確認）分開列出，不再混進 `mapping-unresolved`。
政策表在 `fa/models/asset_policy.py`，細節見 `docs/development/qdii_d5_asset_classes.md`。

- 現金利率來源若是未知字串，會標成 `unverified` 並保留原利率；未提供利率時用
  `CASH_ASSUMPTION_RATE`（0.0）並在 warning 標明假設值。
- 「貨幣市場 ETF」依 ETF 處理，不歸類為 `money_market`。
