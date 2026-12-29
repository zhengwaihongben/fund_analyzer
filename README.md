<div align="right">
  <strong>English</strong> · <a href="README.zh-TW.md">繁體中文</a> · <a href="README_DETAILED.md">Full reference</a>
</div>

# Fund Analyzer — a short overview

A local desktop tool for Chinese public funds (公募基金). It reads data from
public sources into one SQLite database, then answers questions about a fund,
estimates a QDII fund's missing NAV, monitors overseas holdings around the clock,
and backtests a rule-based strategy on point-in-time data. Optionally, it can
also collect recent sector news and explain recent NAV moves with AI.

Everything runs on your machine; there is no server and no account. It talks to
public market-data and news sources, and — only when you press the news or event
review button after entering your own key — to the AI provider you configured.
DeepSeek is the default; GLM, Kimi, Qwen, OpenAI and Gemini are also supported.

## What it does

### 1. Fund analysis
- NAV history with interactive charts, zoom and a benchmark comparison.
- Latest disclosed quarter: top-10 holdings, weights and the undisclosed share.
- Technical indicators (SMA / BOLL / RSI / MACD, plus NAV-based proxies).
- Risk metrics: annualised return and volatility, Sharpe, Sortino, Calmar,
  information ratio, tracking error, max drawdown, AUM.
- One combined HTML report per fund.
- Optional `--start-date` / `--end-date` tracking window (a later end date is
  clamped to the last available day), and a `batch-nav` subcommand that downloads
  NAV only — no charts or reports — for several funds at once.

### 2. QDII NAV estimation
QDII funds publish their NAV with a one-day lag. The estimator fills that gap
from the portfolio that is already public, the overseas closes and the FX move.
- Every estimate reports **coverage**: a 46 %-covered estimate is labelled
  `partial`, never `estimated`, and the uncovered weight is printed.
- Per-holding contributions and a local / FX attribution, so you can see what
  actually moved the number.
- A data-quality grade and a long list of reason codes (stale price, missing FX,
  unsupported asset class, look-ahead risk, …).
- The official NAV is never overwritten; each run stores a replayable input
  snapshot so it can be re-scored later.
- **No estimate before the close** — if the target overseas trading day has not
  passed its 16:00 ET close, the estimate returns `awaiting-close` and says so
  (「延後估算（目標交易日尚未收盤）」) instead of printing a number; overnight
  and post-market prices are never treated as that close.
- **Accuracy evaluation** scores stored estimates against the published NAV
  (MAE / RMSE / bias / MAPE / P50–P95, coverage buckets, grouping) and refuses to
  claim predictive power on fewer than 20 samples.
- **Asset-class policy** decides which return model applies to each holding
  (equity, equity ETF, ETF, bond ETF, cash, money market, bond, other fund,
  derivative) and reports the reason when none does; unsupported classes stay
  visible as uncovered weight.

### 3. QDII post-market monitor
While overseas markets are open, the monitor watches the fund's disclosed
holdings and shows what the fund is doing before the Chinese NAV is published.
- Pre- and post-market quotes across **US / HK / JP** markets.
- Coverage ratio, weighted contribution and per-holding status, so a low-coverage
  number is never presented as a whole-fund estimate.
- Freshness judged per session state (including `OVERNIGHT` and the maintenance
  `PAUSE`), FX contribution, and per-market thresholds.
- **Nasdaq 23/5** — since 2026-12-06 21:00 ET the US leg has five sessions:
  overnight 21:00–04:00, pre-market, regular, post-market, and the 20:00–21:00
  maintenance pause. A fill in 21:00–24:00 ET belongs to the **next** trading
  day, yet the NAV anchor stays the 16:00 ET closing price — overnight trades
  never move it.
- **Overnight quotes are honestly missing** — the default quote source has no
  21:00–04:00 bars, so the monitor says 「行情來源不提供隔夜資料」 instead of
  inventing a price. An optional free Alpaca key (BOATS feed, about 15 minutes
  delayed) can fill the gap; set it in 設定 or via `FA_ALPACA_KEY_ID` /
  `FA_ALPACA_SECRET`.
- **Recorded, never scored** — overnight and maintenance-pause snapshots are
  still stored for audit but excluded from scoring by an explicit eligibility
  list. The monitor window now has 17 columns (settlement price and basis
  added; both `--` until the close is final).
- Snapshots are stored in a separate cache database and can later be scored
  against the published NAV, so you can check whether the monitor was right.
- Eight market profiles are defined; a venue whose holiday calendar cannot be
  verified is reported as `blocked` / `UNKNOWN` instead of guessing.

### 4. Strategy backtesting
- A `StrategySpec` (JSON or the GUI form): universe, weighting, rebalance rules,
  costs, benchmark, capital.
- Decisions only see prices and FX that were **already published** at that
  instant; revisions are versioned and never silently overwrite history.
- Stored runs, performance analysis, rolling windows, run comparison and
  Markdown reports.
- Saved strategy versions, parameter experiments, walk-forward validation,
  research reports and verifiable research bundles.
- Data coverage and gap repair: 資料管理 shows coverage and gaps and updates
  prices/FX; 「補齊資料並重新檢查」 (before a run) or 「補齊本次缺口」 (after a
  run, only assets below 95 % coverage) never starts a backtest by itself.

### 5. LLM sector news (optional, needs your own AI provider key)
Press `收集板塊新聞` and the fund's disclosed holdings are mapped to sectors,
then each sector is searched on three tracks — policy / regulation (official
sites only), technology / product, and one company anchor — plus a separate
market-wide macro block. Items are tagged 政策 / 技術 / 供應鏈 / 公司動態 and a
short Traditional-Chinese summary with source links is written next to the fund
report, together with a 本期主題分布 chart and a 引用與數字檢查 card.
- **Sector mapping first, model only as a fallback**: `yfinance` / AKShare
  classification is used when available, and the report prints a **coverage
  ratio** (e.g. 72.8 %) plus the tickers that could not be mapped, instead of
  hiding them.
- **News, not numbers**: the model is told never to invent a figure; anything not
  in the supplied search results is reported as 資料未提供. Undated items are
  pushed to the end and at most two are kept. Company items are capped at two per
  sector so the summary does not turn into a price recap.
- **Enforced, not just requested**: any Markdown link whose URL was not actually
  retrieved is stripped from the summary before it is saved (and the citation
  list is rebuilt from the cleaned text), and figures that do not appear in any
  retrieved snippet are surfaced in the 引用與數字檢查 card for manual review.
- **Auditable prompts**: the generated HTML shows the exact prompt sent for every
  model call, collapsed by default.
- **Opt-in and isolated**: it only runs when you press the button, a failure never
  touches the fund report, and the output is embedded into the 綜合報告 once
  `output/<code>/<code>_news_report.html` exists.
- **Any supported provider** — DeepSeek is the default; GLM, Kimi, Qwen, OpenAI
  and Gemini are selectable in 設定. Keys are stored per provider outside the
  repository.
- Cost is roughly 5–9k tokens on `deepseek-flash` (a few US cents) per report, and
  identical sector queries are cached for the chosen window.

**Event review (大事回顧)** is the other optional AI feature, also on the main
button row. It scans the stored daily NAV for sharp moves: returns are z-scored
against a trailing 30-session volatility (`|z| ≥ 2.2`), a three-day cumulative
test catches slow slides, and consecutive moves in the same direction are merged
into one episode while an opposite move starts a new one. Only events that ended
within the last 365 days are searched with month-anchored queries and attributed
from dated news inside the event window; every bullet must cite a retrieved
article, and an event whose news window holds nothing usable is shown as
`no_evidence` (新聞視窗內未找到明確報導) instead of a guess. Output:
`output/<code>/<code>_event_review.html` and the matching JSON; search and
attribution results are cached, so re-running only pays for new events.

## The interface

A Tkinter desktop window with four areas — 基金分析, QDII 估算, 策略回測,
報告與歷史 — plus child windows for the strategy manager, run comparison, the
post-market monitor, a read-only evaluation view and the five-tab 資料管理 window
(coverage, gaps, update, history and 新鮮度). The same work is available
from the CLI when you prefer scripts.

The button row holds `收集板塊新聞` (build a sector news report) and `大事回顧`
(scan the NAV history for sharp moves and explain them) next to `設定` (enter or
clear the API key for the selected AI provider, configure the optional Alpaca
overnight quotes, and change other settings). The news and event buttons need
nothing from the analysis. Nothing in the analysis flow depends on these buttons.

## Data freshness

Every price, FX rate and NAV has a publication instant, so the tool can say
whether what it holds is fresh, delayed, stale or simply not expected yet.
- Seven states (`fresh` / `delayed` / `stale` / `missing` / `unavailable` /
  `blocked` / `not_expected`) decided from the expected publication time, with a
  policy table for five data types across eight markets.
- Before an estimate, the refresh gate decides what to download, downloads each
  market once, re-reads and withholds a holding whose refresh failed instead of
  valuing it on stale data; data is only ever appended.
- The append-only refresh store records every item, the provider used and any
  fallback (schema 14, which also adds the sector-mapping and news tables).
- `python fund_analyzer.py <fund> --freshness-report` prints a read-only report;
  the 資料管理 window's fifth tab shows the same rows plus provider health.

## Quick start

```bash
pip install -r requirements.txt
python fund_analyzer_gui.py          # GUI (or launch.vbs on Windows)
python fund_analyzer.py 000369       # analysis from the CLI
```

Requirements: Python 3.10, Tkinter, and the packages in `requirements.txt`. To
use the optional news or event review you also need an AI provider key (DeepSeek
by default) — press `設定` in the GUI and choose a provider, or run
`python scripts/set_api_key.py --set` for the DeepSeek key. Keys are stored per
provider in `%APPDATA%\FundAnalyzer\config.json` (macOS/Linux:
`~/.config/fund_analyzer/config.json`) and never in the repository.

## Data and safety

- One local SQLite database (schema 14) holds prices, FX, holdings, estimates,
  refresh history, backtest runs, sector mappings and news reports; charts and
  Markdown reports are written under `output/`.
- The production database is guarded: opening it for writing needs an explicit
  `allow_production=True` (scripts need `--allow-production`), so a read-only
  view cannot change your data.
- Nothing is renormalised away: uncovered weights, missing prices and unsupported
  assets are reported, never replaced by zero.
- The monitor's snapshots live in a separate cache file, not in the main
  database.
- AI provider keys are stored outside the repository, in your user config
  directory, and are never written into a log, an error message or a report;
  clearing a key (`清除金鑰` in 設定, or `scripts/set_api_key.py --clear` for the
  DeepSeek key) disables the matching AI features and nothing else.

## Limits worth knowing

- Holdings are latest-quarter only, by design; older quarters are not
  re-downloaded.
- Adjusted close is used as the price proxy; fees and taxes are not modelled.
- Some venues have no verifiable holiday calendar in this project, so the
  monitor marks them `blocked` rather than pretending to be exact.
- Estimated and official NAV are kept strictly apart, and pre/post-market prices
  are never treated as a closing price.
- Overnight trading is signal-layer only: a 23/5 overnight fill belongs to the
  next trading day and never changes that day's official close.
- Sector mapping can fail for thinly covered listings (for example some Korean or
  Swiss lines), which lowers the coverage ratio; the unmapped tickers are always
  listed rather than estimated.
- The news report is a summary of search results, not a verified fact base, and it
  needs network access plus a paid API key — treat it as a starting point for
  reading, and check the linked sources.

## Documentation

| Document | Purpose |
| :--- | :--- |
| [`README_DETAILED.md`](README_DETAILED.md) | Full reference: architecture, every module, configuration and implementation |
| [`README_DETAILED.md#sector-news-report`](README_DETAILED.md#sector-news-report) | Sector news report: pipeline, output, limits |
| [`README_DETAILED.md#ai-provider-llm-and-api-keys`](README_DETAILED.md#ai-provider-llm-and-api-keys) | AI providers, where keys are stored, and how to set or clear them |
| [`docs/guides/usage.md`](docs/guides/usage.md) | GUI walkthrough and CLI reference |
| [`docs/guides/qdii_usage.md`](docs/guides/qdii_usage.md) | QDII estimation, data quality, evaluation, asset classes |
| [`docs/guides/monitor_usage.md`](docs/guides/monitor_usage.md) | Post-market monitor usage |
| [`README_DETAILED.md#nasdaq-235-overnight-trading`](README_DETAILED.md#nasdaq-235-overnight-trading) | Nasdaq 23/5 overnight sessions, QDII `awaiting-close`, monitor gap |
| [`README_DETAILED.md#data-freshness`](README_DETAILED.md#data-freshness) | Data freshness: states, refresh gate/store, provider chain, reports |
| [`docs/development/23_5_go_live_checklist.md`](docs/development/23_5_go_live_checklist.md) | Post-go-live calibration probes and how to read them |
| [`docs/development/data_freshness.md`](docs/development/data_freshness.md) | Data freshness implementation notes |
| [`BACKTEST_GUIDE.md`](BACKTEST_GUIDE.md) | Backtest manual: parameters, data needs, common errors |

## Disclaimer

For research and personal analysis only. Nothing here is investment advice, and
estimates are estimates — the published NAV remains the only official number.
