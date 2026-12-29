# Usage

How to run Fund Analyzer from the GUI or the command line. Installation and the
analysis reference live in the [full reference](../../README_DETAILED.md); backtest
commands are in the README section
[Strategy backtesting](../../README_DETAILED.md#strategy-backtesting).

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

The other tabs are described in [GUI overview](../../README_DETAILED.md#gui-overview).

### 結束日期

「分析參數」區的「起始日期」右側是「結束日期」，留空表示追蹤到資料最後一天。
格式以 `YYYY-MM-DD` 為主，也接受 `YYYY/MM/DD`、`YYYY.MM.DD`、`YYYYMMDD`；格式
無法辨識、或結束日期早於起始日期時，分析會被擋下並提示。結束日期晚於資料最後
一天時會自動截到該日，日誌寫「結束日期 X 晚於資料最後一天 Y，已截到 Y」。

**已知限制**：帶結束日期分析時，`output/<code>/<code>_daily_nav.csv` 寫的是
**截斷後**的區間。之後「大事回顧」、QDII 估算、技術圖若直接讀這份 CSV，看到的
就是截斷資料；要恢復全量，請清掉該檔，或跑一次不帶結束日期的分析（會重抓並
覆寫）。

### 輸出目錄

「輸出根目錄」留空時等同 `output`。輸入滿 6 位基金代碼後，欄位會自動填成
`output/<代碼>`（實際寫入仍是 `output/<代碼>/`，不會再多一層）；手動編輯過該欄位
之後，換代碼或清空代碼都不會再覆蓋你填的路徑。

### 趨勢標注

目前 GUI 未提供按鈕入口；以下說明 `fa/gui/trend_label.py` 既有的標注流程，需自行
呼叫並傳入 workspace 與 python 路徑。它把分析用的淨值
交給 `trends_recogniser` 專案的人手標注器：

1. 全量重抓淨值（不受分析頁日期區間限制），複製到
   `<workspace>/data/non_labelled/<code>_daily_nav.csv`；
2. 若 `<workspace>/data/candidates/<code>.csv` 不存在，執行
   `scripts/make_candidates.py --funds <code>`（逾時 300 秒）；
3. 執行 `tools/labeler.py --fund <code>`，**同步等待**你關閉標注器；
4. 執行 `scripts/validate_labels.py` 驗證 `data/labelled/<code>.csv`，視窗顯示
   段數／error／warning 摘要；成功後可「開啟已標注資料夾」。

資料契約：`data/non_labelled/` 是本程式唯一會寫入的新資料；`data/candidates/`
由候選產生器寫入（8 欄）；`data/labelled/` 是 7 欄
（`fund,start_date,end_date,label,scale,source,note`、UTF-8 BOM）的人手標注，
**只讀，本程式絕不寫入或刪除**。

路徑與解譯器由 `trend_label_workspace`、`trend_label_python` 決定，優先序是
「GUI 設定對話框（`設定` → 趨勢標注）> 環境變數 `FA_TREND_LABEL_WORKSPACE`、
`FA_TREND_LABEL_PYTHON` > 內建預設值（預設見
[README 的環境變數表](../../README_DETAILED.md#environment-variables)）」。設定對話框的
兩個欄位留空即回復預設值，填了會存在使用者設定檔，下一輪標注立刻生效。路徑
不存在時視窗會顯示可讀提示，不會崩潰。標注用 Python 需要 numpy／scipy／
matplotlib。

### AI 模型（LLM 供應商）

板塊新聞與大事回顧用的 LLM 在 `設定` → **AI 模型** 切換：供應商下拉
（DeepSeek / 智譜 GLM / Kimi / Qwen / OpenAI / Gemini）、API Key（留白＝不修改已
儲存的金鑰）、模型（留空＝該家預設）、進階 Base URL（留空＝預設端點），右側是
`儲存`、`測試連線`、`清除此供應商金鑰`。`儲存` 後立即生效，不必重啟；新聞檢索與
事件歸因都改用該供應商。

- 金鑰存在使用者設定檔（Windows `%APPDATA%\FundAnalyzer\config.json`，其他平台
  `~/.config/fund_analyzer/config.json`，可用 `FA_CONFIG_DIR` 換位置），也可用
  `FA_<ID>_API_KEY`（例如 `FA_GLM_API_KEY`、`FA_OPENAI_API_KEY`）覆寫；環境變數
  優先。
- 沒有搜尋能力的供應商（Qwen）或該家缺金鑰時，搜尋自動回退 DeepSeek；OpenAI
  組織未完成驗證（403）也一樣。回退只影響搜尋，摘要仍用所選的供應商。
- 換供應商會讓新聞快取失效（`news_searches.cache_key` 含供應商 id），因此會重新
  搜尋一次。
- 命令列 `python scripts/set_api_key.py --set` 只設定 DeepSeek。

六家的預設模型、端點與完整回退規則見
[README 的 AI 供應商一節](../../README_DETAILED.md#ai-provider-llm-and-api-keys)。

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
| `--end-date DATE` | — | Tracking end date (`YYYY-MM-DD`); blank = last available day. A later date is clamped to the last day |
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
python fund_analyzer.py 017436 --start-date 2023-01-01 --end-date 2024-06-30 --show
python fund_analyzer.py 000369 --fund-type qdii
python fund_analyzer.py 000369 --qdii-backtest
```

### 批量抓取淨值（`batch-nav`）

只下載淨值 CSV，不產生圖表或報告：

```bash
python fund_analyzer.py batch-nav --codes 000369,004877,012553
python fund_analyzer.py batch-nav --codes 000369,004877 --out output --workspace-out D:\tmp\nav
python fund_analyzer.py batch-nav --codes 000369 --force
```

| Option | Default | Description |
| :--- | :--- | :--- |
| `--codes CODES` | required | Comma-separated fund codes; blanks and duplicates are dropped |
| `--out DIR` | `output` | Analysis output root; each fund goes to `<out>/<code>/` |
| `--workspace-out DIR` | `<trend_label_workspace>/data/non_labelled` | Where each CSV is mirrored for trend labelling |
| `--force` | — | Overwrite even when the destination already has at least as many rows |

- 每一檔先寫 `<out>/<code>/<code>_daily_nav.csv`，再複製到 `--workspace-out`。
- 一律**全量**抓取（不帶 start／end date），因此不會有 `--end-date` 的截斷問題。
- 單檔失敗不中斷整批；結尾印出「成功／失敗／跳過」三行。目的檔已存在且資料行
  （不含表頭）不少於新抓的結果時跳過，`--force` 強制覆寫。
- 有任一檔失敗時結束碼為 1；`--codes` 沒有可用代碼時結束碼為 2。

Strategy backtests, stored-report rendering and data maintenance have their own
scripts — see [Strategy backtesting](../../README_DETAILED.md#strategy-backtesting).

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
