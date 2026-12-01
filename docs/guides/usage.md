# Usage

How to run Fund Analyzer from the GUI or the command line. Installation and the
analysis reference live in the [README](../../README.md); backtest commands are in
the README section [Strategy backtesting](../../README.md#strategy-backtesting).

本檔是操作入口：GUI 快速開始、CLI 摘要與其他功能（研究包、多組比較、實證迴圈）。
專題說明已拆成獨立 guide：

- **QDII 估算與資料品質（D1–D5）** — 持倉修訂／strict PIT／四層 coverage、資料品質稽核、
  估算品質政策、估算準確度評估、資產類別政策：[qdii_usage.md](qdii_usage.md)
- **盤後監控（M1／M2／M3／M5）** — session 判讀、盤中報價資料層、匯率貢獻口徑、
  快照與事後評估：[monitor_usage.md](monitor_usage.md)
- **疑難排解** — 常見錯誤與環境問題：[troubleshooting.md](troubleshooting.md)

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

The other tabs are described in [GUI overview](../../README.md#gui-overview).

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
scripts — see [Strategy backtesting](../../README.md#strategy-backtesting).

Read-only tools open the database with SQLite `mode=ro` and never checkpoint it.
A copy that keeps a non-empty `-wal` but drops `-shm` is refused rather than
opened in `immutable=1` mode (which would hide committed rows); copy `.db`,
`-wal` and `-shm` together, or close every writer and retry — see
[the troubleshooting note](troubleshooting.md#a-read-only-copy-fails-with-an-uncheckpointed-wal).

## 其他功能

### Multi-run comparison and experiment CSVs (P4)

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

### Research bundle verification (P3)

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

### Empirical loop and cross-currency comparison (P6)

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

## Data freshness (Phase H1/H2)

`fa/data/freshness.py` answers one question per observation: *should this data
have been refreshed yet?* It returns one of seven states and a machine readable
`reason_code`; the upper-case glossary below is only documentation, the API uses
lower case strings (`freshness.state == "stale"`).

| API state | 文件用語 | 意義 |
| --- | --- | --- |
| `fresh` | FRESH | 已取得最新一次應有的資料 |
| `delayed` | DELAYED | 超過預期時間但仍在 grace 內 |
| `stale` | STALE | 超過 grace，缺少至少一個交易日的資料 |
| `missing` | MISSING | 完全沒有資料 |
| `unavailable` | UNAVAILABLE | 有舊資料，但 provider 目前不可用 |
| `blocked` | BLOCKED | 無法判斷（未知市場或日曆未驗證），不降級成 stale |
| `not_expected` | NOT_EXPECTED | 市場休市，今天本來就不該有新資料 |

```python
from fa.data.freshness import assess, expected_available_at

expected_available_at("US", date(2026, 11, 25), "daily_price")  # 21:15Z
got = assess("AAPL", "daily_price", "US", now=now,
             latest_market_timestamp=last_bar, latest_available_at=last_seen)
got.state, got.reason_code
```

`expected_available_at` never adds the policy grace period: it is the moment
the provider *can first* publish the data. The grace window only decides
whether an observation is reported as `delayed` instead of `stale`.

`fa/data/refresh_coordinator.py` turns those assessments into one deduplicated
plan per cycle and executes it through an injected fetcher. Grouping is by
`(data_type, market)`, priority `0` runs first, and a successful fetch never
rewrites the assessment — a refreshed STALE row still reports
`stale:missed-update`, because refreshing is not evidence that the data was
correct.

```python
from fa.data.refresh_coordinator import plan_refresh, execute_refresh

plan = plan_refresh(needs, now=now, in_flight=inflight, max_per_cycle=20)
run = execute_refresh(plan, fetch=lambda asset, kind, market: ..., now=now)
run.counts()  # {"ok": .., "failed": .., "timeout": .., "rate_limited": ..}
```

Both modules are pure: they do not open the database, the filesystem or the
network. Persisting a run is a later batch (H4); wiring `assess` into the price
and FX pipelines is H3.

## 資料新鮮度報告（H3–H6）

H3 wires the decisions into `estimate_qdii_nav(refresh_data=...)`; H6 exposes the
result as a read-only report. Both paths never write the production database
unless a refresh actually happens, and the report path is read-only by
construction (`mode=ro` + `PRAGMA query_only=1`).

```bash
python fund_analyzer.py 017436 --freshness-report
python fund_analyzer.py 017436 --freshness-report --freshness-output output/017436
```

The CLI prints a Markdown report (`# 資料新鮮度報告`) with per-asset states,
market aggregates, refresh history, provider health and the recommended reading
of the seven states. `--freshness-output DIR` also writes
`freshness_report.md` and `freshness_report.json`.

In the GUI, open **資料管理** and switch to the fifth tab **新鮮度**; it shows the
same rows plus a provider-health panel, and the **刷新資料** button reuses the
existing update plan (no separate download path).

When the database is still `schema 12` the report only covers price/FX
freshness and adds a note saying so; the `refresh_items` / `provider_health`
tables arrive with the (separate) schema 13 upgrade.
