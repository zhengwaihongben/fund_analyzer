<div align="right">
  <strong>English</strong> · <a href="README_DETAILED.zh-TW.md">繁體中文</a> · <a href="README.md">Short overview</a>
</div>

# Fund Analyzer

A local desktop tool for Chinese public funds (公募基金). It reads public data
into one SQLite database and turns it into NAV analysis, QDII estimation,
post-market monitoring, point-in-time strategy backtests, and optional
AI-assisted sector news.

This is the full reference — architecture, every module, configuration and
limits. For the short five-module overview, see [`README.md`](README.md).

## Introduction

Fund Analyzer started as a NAV-and-holdings viewer for funds bought through
Alipay, and grew into a small quant workbench. It now covers five things:

1. **Fund analysis** — NAV trends, latest-quarter holdings, technical and
   risk indicators, benchmark-relative performance, interactive HTML charts.
2. **QDII NAV estimation** — fills the T+1 disclosure gap of funds that invest
   overseas, using the portfolio that was already public, the overseas closes
   and the FX move, with coverage, per-holding attribution and data quality.
3. **QDII post-market monitor** — overseas pre/post-market quotes and the
   Nasdaq 23/5 sessions turned into covered-holding contributions while the
   Chinese NAV is still unpublished, with snapshots stored for later scoring.
4. **Point-in-time strategy backtesting** — a rule-based portfolio backtest over
   stored prices, with transaction costs, a benchmark curve, persisted runs and
   a content fingerprint that identifies "same inputs" exactly.
5. **Optional LLM sector news** — sector-mapped, source-linked news with
   retrieval-only numbers and citation checks, plus event review for sharp NAV
   moves (both use your own AI provider key).

Results are interactive HTML charts for the analysis, and Markdown reports for
stored estimates/backtests (opened by the report centre or exported to
`output/reports/`). Every estimate and backtest is stored once and can be
browsed, rendered to Markdown and exported without re-running anything.

The original motivation was concrete: funds bought through Alipay show very
little, and QDII funds (which invest in overseas markets) publish their NAV with
a one-day lag. The estimator and the backtester both exist to make decisions
with the data that was *actually available* at the time.

## Version notes

- **v2.4.0 (2026-11-21)** — native Tkinter GUI, unified report, history and
  evaluation views, and factory reset; 1,959 tests at that acceptance.
- **Stage F / G (2026-11-27 to 2026-11-29)** — backtest hardening (warm-up,
  rebalance/order events, data quality, parameter help, performance analysis,
  strategy management, run comparison), data management and gap-driven
  backfill, saved strategy versions, parameter experiments, walk-forward
  validation, research reports and verifiable research bundles.
- **QDII-D1–D5 / Monitor-M1–M6 (2026-11-30)** — QDII PIT holdings, return
  models, valuation, quality checks, accuracy evaluation and asset-class
  policy; post-market monitor coverage, snapshots and evaluation.
- **Phase H (2026-12-02)** — data freshness states, refresh gate/store,
  provider chain and read-only freshness reports (schema 13).
- **Nasdaq 23/5 (2026-12-04/05)** — five US sessions in the estimator and
  monitor, 17-column monitor, overnight snapshots recorded but never scored,
  optional Alpaca overnight quotes; live from 2026-12-06 21:00 ET.
- **AI providers (2026-12-08)** — optional GLM, Kimi, Qwen, OpenAI and Gemini
  providers next to the DeepSeek default, with per-provider keys in the user
  config.
- **Schema 14** — adds sector mappings and the news search/report tables on
  top of the freshness tables; the production database is at this version.

## Key features

### Fund analysis

- **NAV trend** — full historical unit NAV with interactive zoom.
- **Latest-quarter holdings** — donut chart of the latest disclosed quarter: top
  10 weights plus one `其他（未披露）` slice; no historical quarter series is kept.
- **Technical indicators** — SMA / BOLL / RSI / MACD, plus NAV-based KDJ,
  volatility and directional-strength **proxies** in one chart.
- **Risk metrics** — annualised return & volatility, Sharpe, Sortino, Calmar,
  Information Ratio, tracking error, max drawdown, AUM.
- **Cumulative excess return** — fund versus a chosen benchmark, aligned on
  common trading days.
- **Multi-market benchmarks** — US / CN / HK indices with auto-detection.
- **Fast, dependency-light fetching** — NAV from the `pingzhongdata` blob (one
  request), AKShare only as fallback; holdings from the fund home page first,
  then archive API with retry/backoff, then SQLite, then a stale disk snapshot.
- **Unified logging** — console + rotating file, a GUI log pane fed by a queue,
  `crash.log` for Python exceptions and `fatal.log` for native aborts.

### QDII NAV estimation
- **One-day estimate** of the missing latest NAV from a point-in-time portfolio.
- **Coverage and uncovered weight are always reported** — a 46 %-covered
  estimate is labelled `partial`, never `estimated`.
- **Shapley local/FX attribution**, per-holding returns and status, data-quality
  grade, model version and `run_id`.
- **Never overwrites the official NAV** — the estimate is a separate record with
  a replayable input snapshot, later scored against the published NAV (MAE /
  RMSE / bias).
- **Accuracy evaluation** — `python -m fa.cli --qdii-evaluation` scores stored
  estimates against the official NAV: sample count, MAE / RMSE / bias / max
  error / MAPE / P50–P95, coverage buckets, grouping by fund, quarter, session
  and time bucket, and a Markdown report plus a sample CSV. A predictive claim
  needs at least 20 samples; below that the report says so instead of claiming
  accuracy.
- **Asset-class policy** — every holding is classified (equity, ETF, bond ETF,
  cash, money market, individual bond, other fund, derivative) and the policy
  decides which return calculator applies and which reason code is reported
  when none does. Deferred weights stay visible and are never redistributed.

### QDII post-market monitor

- **Post-market monitor** — pre/post-market prices of the latest top-10
  holdings across US / HK / JP markets, with an explicit coverage ratio, each
  holding's contribution, and a snapshot store that can be scored against the
  published NAV later.
- **Nasdaq 23/5 sessions** — the US leg follows the five-session calendar
  (overnight 21:00–04:00, pre-market, regular, post-market and the 20:00–21:00
  maintenance pause). A session the quote source cannot serve is reported as a
  named capability gap (`OVERNIGHT`) instead of an empty quote, and overnight
  trades never change the 16:00 ET closing price the NAV is built on.

### Strategy backtesting

- **`StrategySpec`** — universe, equal / fixed / momentum weighting, rebalance
  frequency and anchor, drift threshold, initial capital, benchmark, cost model.
- **Point-in-time data access** — decisions only see prices/FX published by the
  decision instant; revised prices are reconstructed per date.
- **Execution model** — decide at the session close + 30 min, fill at the next
  session's close, sell before buy, cash never goes negative.
- **Transaction costs** — commission (with a minimum), adverse slippage, FX
  spread on non-CNY legs; rounded once at 2 dp (money) / 6 dp (quantity).
- **Benchmark curve** and **metrics** — CAGR, volatility, Sharpe, Sortino,
  Calmar, turnover, hit rate, exposure, cost drag, max drawdown.
- **Persisted runs** — run id, data fingerprint, trades, equity curve, anomalies
  and metrics in SQLite; identical inputs reuse the stored run (`created=False`),
  `force` creates a new one.

- **F1 — momentum warm-up and guard.** A momentum window is read inside that
  market's own calendar; the run is refused at the first decision session when no
  instrument has enough PIT history (`動能歷史不足，回測未執行`), and when history
  runs out later the engine holds the last weights instead of inventing signals.
  A pre-run 「資料預檢」 reports, per instrument, the required and visible
  observation counts.
- **F2 — rebalance and order events.** Every evaluated rebalance day and every
  attempted order is persisted with its reason (`executed`, `skipped_below_drift`,
  `skipped_missing_fx`, `reduced_by_cash`, …), so a flat curve can be explained
  without re-running anything.
- **F3 — data-quality summary.** Per-run grade (`good` / `warning` / `poor` /
  `invalid`), score, per-asset price/FX/momentum coverage, excluded assets, stale
  valuations and data-skipped order counts, in the report and the GUI.
- **F4 — parameter help and pre-run check.** Labels carry the engine's units with
  live conversions (ratio ↔ %, ratio ↔ bps), the anchor is validated per
  rebalance frequency, warnings require confirmation, and a read-only
  「執行前檢查」 tab lists errors, facts and warnings before anything runs.
- **F5 — performance analysis.** Summary, benchmark comparison (beta,
  correlation, tracking error, information ratio, up/down capture), exposure,
  top-five drawdown episodes and 20/60-session rolling windows, all derived from
  the stored run.
- **F6 — strategy management.** Save the current form as a named strategy, load
  it back (default or explicit cost model preserved), duplicate, delete, and
  compare two definitions field by field. Deleting a strategy never deletes runs.
- **F7 — run comparison.** Compare two stored runs side by side: metrics with
  `right − left` differences, equity normalised to 100, quality, warnings for a
  different base currency or benchmark, and a Markdown export.
- **Data backfill.** 「補齊資料並重新檢查」 (before a run) downloads the whole
  spec's window; 「補齊本次缺口」 (after a run) plans only the assets whose
  coverage in that run is below 95 %, so a good dataset is not re-downloaded.
  Neither button ever runs the backtest automatically.

### LLM sector news (with event review)

- **Sector news report (optional)** — maps the latest disclosed holdings to
  sectors and searches **three tracks per sector**: policy / regulation (limited
  to official sites for the holdings' market), technology / product, and a single
  company anchor. Retrieved items are classified into 政策 / 技術 / 供應鏈 /
  公司動態 by source domain and title keywords, company items are capped at two
  per sector so the report cannot collapse into price chatter, and a separate
  macro block covers market-wide policy. The result is written to
  `output/<code>/<code>_news_report.html` (embedded into the 綜合報告 when the
  file exists) with a 本期主題分布 block and a 引用與數字檢查 card.
- **Anti-hallucination is enforced in code, not just in the prompt** — every URL
  must come from the retrieved items: Markdown links outside that allow-list are
  stripped from the model output before saving, and the citation list is rebuilt
  from the cleaned text. Numbers that do not appear in any retrieved snippet are
  listed for review instead of being trusted. Needs your own AI provider key
  (DeepSeek by default); it only runs when you press `收集板塊新聞`.
- **Event review (大事回顧, optional)** — scans the stored daily NAV for sharp
  moves, merges consecutive same-direction moves into one episode, and attributes
  only events that ended within the last 365 days from dated news inside the
  event window; every bullet must cite a retrieved source, otherwise the event
  is shown as `no_evidence`. Output: `output/<code>/<code>_event_review.json`
  and `.html`.

## System architecture

```
                 Fund Analyzer (Tkinter GUI / CLI)
                              |
                 Application services  fa/application/
     estimation.py  backtesting.py  reporting.py  strategies.py
     data_backfill.py (pre-run and gap-driven backfill)
                              |
   +--------------+-----------+-----------+--------------+
   |              |                       |              |
fa/analysis/  fa/backtesting/        fa/reporting/   fa/pipeline.py
valuation,    models, data_access,   backtest +      fund analysis
returns,      engine, costs,         estimation      (NAV → charts)
risk,         benchmark, metrics,    renderers,
estimators    runner, warmup,        performance,
              momentum_observations, run_comparison
              quality
   |              |                       |
   +--------------+-----------+-----------+
                              |
                  Data layer  fa/data/
      providers (prices, FX, holdings, NAV, AUM, benchmark)
      pipelines (price, FX), asset classifier, storage
                              |
                    SQLite repository  fa/data/database/
        prices, revisions, FX, holdings, NAV, estimates, backtests
                              |
                    output files + Markdown reports
```

Design rules kept throughout:

- **The GUI never computes finance.** It formats values produced by the
  application service and shows them.
- **No wall clock in a backtest.** Decision/execution instants come from the
  spec, the calendars and the configured lags.
- **Nothing is renormalised away.** Uncovered weights, missing prices and
  unsupported assets are reported, never replaced by 0.
- **History is immutable.** Estimates and backtest runs are written once and
  read back; a display path never writes to the database.

## Fund analysis

### Implementation

`fa/cli.py` resolves the fund code and options, then `fa/pipeline.py::analyze_fund`
orchestrates the run: NAV, holdings, benchmark and FX fetching through `fa/data/`;
risk metrics through `fa/analysis/risk.py`; technical indicators through
`fa/analysis/technical.py`; the optional QDII estimate through
`fa/application/estimation.py`; charts through `fa/viz/charts.py` and the combined
HTML report through `fa/viz/master.py`; database-backed histories, rendering and
Markdown exports through `fa/reporting/`. Every fund's deliverables land in
`output/<code>/`; the GUI button calls the same pipeline on a worker thread, so
GUI and CLI produce the same files. The database is a durability layer only —
when it cannot be opened, analysis still runs from cached files. `batch-nav`
shares the NAV path through `fa/data/nav_batch.py` and writes no charts or
reports.

### Metrics

| Metric | Formula | Interpretation |
| :--- | :--- | :--- |
| **Annualised Return** | `(∏(1 + r_t))^(252/N) − 1` (geometric) | Compound annual growth |
| **Annualised Volatility** | `std(r_t) × √252` | Total risk |
| **Sharpe Ratio** | `(Ann. Return − Risk-free) / Ann. Volatility` | Excess return per unit of total risk |
| **Sortino Ratio** | `(Ann. Return − Risk-free) / Downside Deviation` | Excess return per unit of downside risk |
| **Downside Deviation** | `√(mean(min(r_t − 252⁻¹·Rf, 0)²)) × √252` over **all** observations | Only shortfalls count; non-shortfall days contribute 0 |
| **Calmar Ratio** | `Ann. Return / |Max Drawdown|` | Return per unit of maximum loss |
| **Max Drawdown** | Largest peak-to-trough decline of NAV | Worst historical loss |
| **Tracking Error** | `std(fund_r − bench_r) × √252` on **common** dates | Volatility of active return |
| **Information Ratio** | `mean(active) × 252 / Tracking Error` | Active return per unit of tracking error |
| **Cumulative Excess Return** | `FundCum / BenchCum − 1` on common dates | Relative performance over time |

Notes:

- Risk metrics use official NAV only; they are skipped when fewer than 30 daily
  returns are available.
- The benchmark is aligned by merging prices on common dates **before** taking
  returns, so a holiday on either side cannot shift the base date.
- A CNY fund compared with a USD index is **not** currency-adjusted; the log says
  so when it happens.
- Sharpe and Sortino use the geometric annualised return as numerator (the same
  number Calmar uses) while the denominator is daily-return dispersion; a
  textbook Sharpe would annualise the arithmetic mean of daily excess returns.
  This is documented rather than silently mixed.

### Technical indicators

All indicators come from the NAV series alone (a fund has one price per day):

| Indicator | Parameters | Notes |
| :--- | :--- | :--- |
| SMA | 5 / 10 / 60 / 120 / 250 | Blank until the window is full |
| BOLL | 20, 2σ | Same warm-up rule |
| RSI | 14 (Wilder) | First value defaults to 50 |
| MACD | 12 / 26 / 9 | Histogram = `(DIF − DEA) × 2` (A-share convention) |
| KDJ | 9, 3, 3 | **NAV proxy**: NAV is high/low/close at once — it measures position within the recent 9-day range, not a stock-style KDJ |
| NAV_VOL | `EWMA(14)` of `|ΔNAV|` | **Proxy** for volatility, not ATR |
| NAV_DI_Plus / NAV_DI_Minus / NAV_DX | Wilder smoothing of `ΔNAV` | **Proxy** for directional strength, not +DI/−DI/ADX |

Charts and column names label the proxies, so a proxy is never mistaken for the
textbook indicator.

## QDII NAV estimation

A QDII fund bought before 15:00 Beijing time on day **T** is settled at the
overseas close of **T−1**; the official NAV appears on T+1. So on day T the latest
visible NAV is **T−2**, and the estimator fills that one-day gap:

```
Estimated_NAV(T−1) = Official_NAV(T−2) × (1 + R)
R = Σ wᵢ · [ (Pᵢ,T−1 / Pᵢ,T−2) × (FXᵢ,T−1 / FXᵢ,T−2) − 1 ]
```

`wᵢ` are the disclosed weights of the quarter that was already public on T−1,
`Pᵢ` the adjusted closes in the holding's own currency, `FXᵢ` the `<CUR>CNY=X`
rate. Weights are **never renormalised**: the unknown part of the portfolio is
excluded and reported as uncovered weight.

Trade dates are resolved in **Asia/Shanghai** (before 15:00 = today, after =
next China trading day), and target/base dates follow the China trading calendar
(weekends and the 2023–2026 statutory holidays), never `today − 1 day`.

Key output fields (`<code>_qdii_estimate.json`):

| Field | Meaning |
| :--- | :--- |
| `status` | `estimated` (100 % coverage), `partial` (normal case), `awaiting-close` (the target trading day has not closed yet), `insufficient-data`, `up-to-date`, `invalid-target`, `no-nav`, `error` |
| `target_nav_date` / `base_nav_date` | The NAV date being estimated and the last published NAV it builds on |
| `estimated_nav` / `estimated_return` | Estimated NAV and its change |
| `coverage_ratio` / `uncovered_weight` | Covered share of the whole fund and the unknown remainder |
| `local_contribution` / `fx_contribution` | Shapley split: `C_local = w·r_local(1+r_fx/2)`, `C_fx = w·r_fx(1+r_local/2)`; they sum to `estimated_return` |
| `run_id` | Identity of this run (JSON, history CSV row and input snapshot share it) |
| `look_ahead_status` | `verified-safe`, `estimated-disclosure`, `unsafe`, `unknown` |
| `holdings_quarter` / `holdings_date` / `disclosure_date` | The quarter used, its end, and the filing date (quarter end + 21 days, marked as estimated) |
| `holdings_source` / `holdings_scope` | `eastmoney-page` / `database` / `cache` / `cache-stale`; `top10` or `full_portfolio` |
| `data_quality` / `quality_score` / `quality` | Grade, 0–100 score and the full quality report |
| `holdings[]` | Per holding: weight, currency, local/FX/CNY return, contribution, price/FX dates, status |
| `warnings[]` | Missing prices, staleness, uncovered weight, etc. |

The complete field list, statuses and persistence layout are in
[`docs/technical_specification/V2/`](docs/technical_specification/V2/).

Rules the implementation follows:

- **No estimate before the close is final.** A QDII estimate is built on the
  official close only. When the target trading day has not passed its 16:00 ET
  Closing Cross (plus the publication lag), the estimator returns
  `status="awaiting-close"` with `bar_final_at`: no estimated NAV and no row
  in `estimation_runs` / `estimation_results`. The CLI and the GUI both print
  the deferred wording (「延後估算（目標交易日尚未收盤）」) instead of a number;
  post-market and overnight prints are never substituted for a close.
- **No look-ahead.** Only quarters disclosed on or before the target date are
  usable (`fa/data/qdii_holdings.py::select_point_in_time`); if none qualifies the
  estimate is refused rather than computed from future information. Historical
  quarters come from SQLite (saved by earlier runs), not from automatic archive
  downloads.
- **No fabricated data.** A holding without a usable price or FX rate is excluded
  from both the return and the coverage (`missing-price`, `missing-target-price`,
  `missing-base-price`, `stale-price`, `stale-base-price`, `missing-fx`,
  `stale-fx`, `stale-base-fx`, `missing-currency`); it is never a 0 % return.
- **Both interval endpoints must be fresh**, for prices and for FX, so a base
  quote from weeks ago cannot be compared with a NAV from two days ago.
- **Unknown currency is not CNY.** Only `CNY`/`RMB` skip the FX leg; a `FxSeries`
  must declare `base_currency="CNY"` — a foreign or unlabelled series is rejected.
- **Asset types come from the source**, not from the ticker shape; an unrecognised
  symbol stays `unknown` and keeps its weight.
- **Coverage is never hidden** — an estimate covering 46 % is `partial`, and the
  uncovered share is printed.
- **The official series is never overwritten.** The estimate is its own JSON plus
  one row per run in `<code>_qdii_estimates.csv`, so the published NAV can be
  compared later.
- **Inputs are reproducible.** The full input snapshot (prices, FX, dates,
  portfolio selection) is stored per `run_id`, so an old estimate can be replayed.

Scoring stored estimates:

```bash
python fund_analyzer.py 000369 --qdii-backtest
```

It reports `MAE`, `RMSE`, mean error, max absolute error and mean coverage; a
target date without published NAV is counted as `pending`, not as an error.

**Where the portfolio comes from** (latest quarter only, by design): fresh
`<code>_qdii_holdings.csv` → fund home page (latest top-10, one request) →
SQLite → last snapshot on disk (flagged `cache-stale`). Every fetched quarter is
written to the CSV cache and SQLite; older quarters are never re-downloaded from
the archive endpoint, which is unreachable from many networks.

**Fund classification:** `--fund-type auto` reads the formal type where available,
falls back to the name, otherwise stays `standard`; `qdii` forces the estimate,
`standard` disables it.

**Known limits:** holiday tables cover the US through 2027 and CN/HK/JP through
2026 (other years warn and fall back to weekends); adjusted close is used as the
price proxy (fees are not modelled); bonds, money-market instruments, other
funds, derivatives and unknown asset classes are deferred and stay visible as
uncovered weight; the disclosed filing date is an estimate. Supported return
models are equity, equity ETF, ETF, bond ETF and cash.

### Implementation

`fa/analysis/nav_estimator.py::estimate_qdii_nav` is the pure estimator: it takes
the portfolio, prices/FX and dates, and returns the estimate plus per-holding
contributions, coverage, attribution, warnings and the `run_id`. Data assembly
lives outside it: `fa/data/qdii_holdings.py` fetches and caches the latest
quarter; `fa/data/qdii_pit.py` resolves the point-in-time portfolio and disclosure
date; `fa/market/` and `fa/data/qdii_market.py` supply target-close prices and FX;
`fa/analysis/returns/` and `fa/analysis/valuation/` implement the asset-class
return models; `fa/models/asset_policy.py` owns the supported/deferred policy;
`fa/analysis/valuation_dates.py` resolves target and base dates from the market
calendars. `fa/application/estimation.py` is the only application layer that
touches the repository: `run_estimate` executes and persists (Live),
`load_estimate` reads a stored run (Stored), and history queries never call the
estimator. `fa/data/estimation_storage.py` stores runs, replayable input
snapshots and results in SQLite; `fa/analysis/nav_evaluation.py` scores them
against official NAV. The GUI (QDII 估算 window) and CLI share this application
service.

## Post-market estimate

`fetch_post_market_estimate()` combines pre/post-market prices with the latest
disclosed holdings:

| Field | Meaning |
| :--- | :--- |
| `coverage_ratio` | Sum of weights (%) for which pre/post prices were obtained |
| `covered_weighted_return` | Weighted contribution of the covered holdings to NAV (%) |
| `estimate_return` | Average change of the covered holdings (contribution / coverage) |
| `total_weight` | Sum of the weights in the holdings file |
| `holdings[]` | Per holding: weight, regular close, pre/post price, change %, status |
| `snapshot_id` | Deterministic id of the stored snapshot (`mon-<fund>-<instant>-<state>`) |
| `snapshot_saved` | Whether the snapshot was written to the cache store |

The window shows coverage and contribution, so a 40 %-coverage number is never
presented as a whole-fund estimate. The monitor loads the latest holdings view
through `fa.data.holdings_service.load_holdings_view()` (the cleaned holdings CSV
first, then the read-only database), so it no longer depends on re-reading a
fresh analysis output; a fund with no stored holdings yields an empty view.

Snapshots are written to `data/cache/monitor_snapshots.db` (git-ignored, its own
`user_version`, never the production database). A failed fetch is stored as
invalid and can never overwrite a valid snapshot. `python -m
fa.analysis.monitor_evaluation` scores the stored snapshots against the
published NAV (`--fund-code`, `--store`, `--db`, `--save-dir`, `--min-samples`,
`--json`, `--markdown`). See
[`docs/guides/monitor_usage.md`](docs/guides/monitor_usage.md) and
[`docs/development/monitor_m5_snapshot_evaluation.md`](docs/development/monitor_m5_snapshot_evaluation.md).

Since the Nasdaq 23/5 change the window has **17 columns**: settlement price
(`成交價`) and the basis it is measured against (`成交基準`) were added to the
previous field set. Both stay empty (`--`) until the session's close is final,
so an in-progress day never looks settled. See
[Nasdaq 23/5 overnight trading](#nasdaq-235-overnight-trading).

### Implementation

`fa/analysis/post_market.py::fetch_post_market_estimate` is the fetch/persist
wrapper; `fa/analysis/market_monitor.py::build_market_monitor` builds the
snapshot from the latest holdings view (`fa/data/holdings_service.py::
load_holdings_view` — CSV first, then read-only database), the extended-hours and
intraday providers (`fa/data/extended_hours_provider.py`,
`fa/data/intraday_provider.py`, `fa/data/alpaca_provider.py`), FX providers
(`fa/data/fx_provider.py`, `fa/data/fx_quote.py`) and the market profiles
(`fa/market/`). Quotes are cached in `fa/data/intraday_repository.py` and
`quote_repository.py`; `fa/analysis/quote_basis.py` decides the price basis and
session eligibility, `fa/analysis/portfolio_return.py` computes contributions
and attribution, and `fa/analysis/monitor_run.py` records the execution facts
(kept in the payload, not a new table). Snapshots are written to
`data/cache/monitor_snapshots.db` so they stay separate from the production
database; `fa/analysis/monitor_snapshot.py` owns that store and
`fa/analysis/monitor_evaluation.py` later scores snapshots against official NAV.
The GUI monitor window polls this path; the 23/5 rules are detailed in the next
section.

## Nasdaq 23/5 overnight trading

Nasdaq opens a 23-hour, five-day week on **2026-12-06 21:00 ET** (2026-12-07
10:00 Beijing time). The US calendar gains a fifth session and an explicit
maintenance window; everything else about what a price *is* stays the same.

| Session (ET) | State | Notes |
| :--- | :--- | :--- |
| 21:00–04:00 | `OVERNIGHT` | Opens the next trading day; Friday night goes back to `CLOSED` |
| 04:00–09:30 | `PRE_MARKET` | Unchanged |
| 09:30–16:00 | `REGULAR_SESSION` | Unchanged; the 13:00 ET early close is kept |
| 16:00–20:00 | `POST_MARKET` | Unchanged |
| 20:00–21:00 | `PAUSE` | Exchange maintenance window, Monday–Thursday only |

- **The NAV anchor does not move.** The official NAV is still built on the
  16:00 ET Closing Cross Official Closing Price. Overnight and post-market
  prints are signal-layer observations: they never become the day's close and
  are never substituted for it.
- **Trade-date attribution has one source.** `trade_date_for()` is the only
  authority: a fill in 21:00–24:00 ET belongs to the **next** trading day, the
  00:00–04:00 tail belongs to that calendar day, and `session_date` keeps its
  old meaning (the ET calendar day the session started). Bar dates, caches,
  snapshots and the freshness gate all read the same function.
- **A QDII estimate waits for the close.** When the target trading day has not
  passed its 16:00 ET close, the estimator returns `awaiting-close` and
  produces no number; the estimate appears only after the close is final.
- **The monitor admits the gap.** The Yahoo intraday endpoint has no
  21:00–04:00 bars, so the overnight segment reports
  「行情來源不提供隔夜資料」 (`session_quotes_gap`,
  `session-not-supported:OVERNIGHT`) instead of a fabricated price. An optional
  free **Alpaca** data key (Blue Ocean ATS / BOATS feed, about 15 minutes
  delayed) supplies overnight quotes once configured: enter it in 設定 →
  Alpaca 隔夜報價, or set `FA_ALPACA_KEY_ID` / `FA_ALPACA_SECRET` (environment
  variables win over the saved user config). Without a key nothing changes.
- **Recorded, never scored.** Overnight and pause snapshots are still stored
  (audit, charts, later research), but an explicit eligibility list
  (`NON_SCORING_SESSION_STATES = {OVERNIGHT, PAUSE}`) keeps them out of
  `sample_n`, MAE/ME, the per-session statistics and any predictive claim.
- **17 columns.** The monitor window gained a settlement price (`成交價`) and
  its basis (`成交基準`); both show `--` until the session's close is final.
- **After go-live, calibrate — do not repair.** Four read-only probes:
  `scripts/probe_235_live_check.py` (`--self-test` is the offline check, the
  live run prints the six-item PASS/FAIL table), `scripts/probe_us_235_sessions.py`
  (session model), `scripts/probe_qdii_235_close.py` (bar finality and `end`
  trimming) and `scripts/probe_alpaca_235.py` (exit `0` = bars, `1` = key but
  no data, `2` = no key). The pass/fail table, the three moments to run them
  (plus a weekly re-run) and the rollback level of each item are in
  [`docs/development/23_5_go_live_checklist.md`](docs/development/23_5_go_live_checklist.md).
- **One switch.** Before the effective instant every rule falls back to the
  old four-session behaviour (PIT replays stay reproducible);
  `FA_US_OVERNIGHT_FROM` moves the instant and `FA_US_OVERNIGHT_ENABLED=0`
  disables 23/5 entirely.

## Strategy backtesting

A point-in-time portfolio backtest over the stored SQLite prices. It is driven by
a `StrategySpec` (a JSON file or the GUI form) and records the run, metrics,
trades and equity curve in `strategy_backtest_*`.

| Concept | Behaviour |
| :--- | :--- |
| Universe | Explicit `(ticker, market, currency)` rows; CNY is the base currency |
| Weighting | `equal`, `fixed` (weights must sum to 1) or `momentum` (positive momentum normalised; no positive momentum ⇒ cash) |
| Rebalance | `daily` / `weekly` / `monthly` / `quarterly` plus an anchor, skipped when drift is below the threshold |
| Data | PIT only: `prices_as_of()` / `fx_as_of()`; no `load_prices()` shortcut, no network |
| Execution | Decision at session close + 30 min, fill at the next session's close, sells before buys |
| Costs | Commission (bps, minimum per order), slippage (recorded as a cost, not folded into the price), FX spread on non-CNY legs |
| Benchmark | Optional benchmark instrument, normalised in CNY, carried forward on missing sessions |
| Persistence | `run_id = sha256(spec, runtime, model version, data fingerprint)`; identical inputs reuse the stored run, `force` creates a new one |
| Outputs | Summary, metrics, cost source, equity curve + chart, trades, anomalies |

```bash
# submit a specification (see config/backtests/stagee_demo.json)
python scripts/backtest_report.py run --spec config/backtests/stagee_demo.json
# list stored runs, then render one report from the database
python scripts/backtest_report.py list
python scripts/backtest_report.py show <run_id>
```

Reports go to `output/reports/<run_id>.md` and contain only values read back
from the database, so a report is traceable to its run. The GUI backtest window
shows the same data plus a Tk line chart of the portfolio versus the benchmark.

The same flow in the GUI:

| Step | Where | What happens |
| :--- | :--- | :--- |
| 1. Define | 策略回測 form | Units are shown on every field (`動能窗口（交易日）`, `偏離閾值（0–1）`, `傭金率（比例）`…); 即時換算 shows `0.02 = 2.00%`, `0.0005 = 5.0 bps = 0.05%`, the fixed-weight total and the anchor meaning |
| 2. Pre-flight | 資料預檢 | Per instrument: required/visible momentum observations at the strategy anchor |
| 3. Check | 執行前檢查 | Errors block; warnings (short period, drift 0, tiny capital) need confirmation; the 資料覆蓋（非 PIT） block shows the window with both prices **and** FX |
| 4. Run | 執行回測 | Refused with a dialog when the period has no common price/FX window; otherwise runs on the worker thread |
| 5. Explain | result tabs | 績效分析 / 滾動績效 / 調倉事件 / 訂單明細 / 資料品質 / 異常 |
| 6. Repair | 資料品質 → 補齊本次缺口 | Plans only the assets below 95 % coverage in that run, downloads them, and asks for a re-run instead of re-running silently |

Data for a backtest is not downloaded while it runs. The only supported way to
obtain it is `scripts/ingest_market_data.py`, which writes through the price and
FX pipelines:

```bash
# default universe + .NDX, two years into the working database
python scripts/ingest_market_data.py --years 2
# a strategy's own universe, three years, plus the benchmark and one currency
python scripts/ingest_market_data.py --years 3 --tickers LLY,UNH,AZN,TMO \
    --currencies USD,GBP --benchmarks .NDX
# write somewhere else (recommended for a trial run)
python scripts/ingest_market_data.py --years 2 --database _scratch/ingest.db
```

| Flag | Default | Meaning |
| :--- | :--- | :--- |
| `--tickers` | ten large caps | Comma-separated tickers in either spelling (`ROP SW` or `ROP.SW`) |
| `--currencies` | `USD,HKD,CHF,GBP` | Foreign currencies stored against CNY |
| `--benchmarks` | `.NDX` | Indices stored alongside; `.NDX` is written under the key `.NDX` with market US and currency USD |
| `--years` | `2` | Calendar years requested (must be ≥ 1) |
| `--end` | today | Last session to request |
| `--database` | `data/database/fund_analyzer.db` | Target SQLite file |

**Prices and FX are two independent windows.** A ticker can have years of prices
and no FX at all; the backtester then records `missing-fx` for every non-CNY leg
and never trades. Ingesting prices alone does not make a backtest tradable —
ingest the currencies too, and add the benchmark when the strategy compares
against an index. `--years 5` is needed for a five-year window (the
`FA_PRICE_DEFAULT_YEARS` / `FA_FX_DEFAULT_YEARS` defaults of 2 only apply to a
first download inside the application).

Acceptance and maintenance helpers:

| Script | Purpose |
| :--- | :--- |
| `scripts/accept_backtest_synthetic.py` | Hand-checked scenarios on a throwaway database |
| `scripts/smoke_backtest_real.py` | Short real-data run with PIT-priced fills |
| `scripts/audit_working_db.py` | Read-only audit of the working database |
| `scripts/audit_backtest_retention.py` | Integrity audit (no pruning policy) |
| `scripts/ingest_market_data.py` | Multi-year price / FX / benchmark ingest through the pipelines |
| `scripts/coverage_core.py` | Stdlib statement coverage of the core modules |

The full backtest specification (benchmark rules, fingerprint content, metric
definitions, acceptance evidence) is in
[`docs/technical_specification/V2/10_v232_backtest_engine.md`](docs/technical_specification/V2/10_v232_backtest_engine.md).

### Implementation

The engine is headless: `fa/backtesting/models.py` defines `StrategySpec` and
results; `data_access.py` exposes PIT prices/FX over the repository; `engine.py`
runs weighting, rebalance and execution; `costs.py` implements commission,
slippage and FX spread; `warmup.py` and `momentum_observations.py` handle momentum
history; `quality.py`, `metrics.py` and `benchmark.py` grade and score the run;
`runner.py` orchestrates and persists immutable run rows.
`fa/application/backtesting.py` is the single facade the GUI, CLI
(`scripts/backtest_report.py`) and scripts call (`run_strategy`, `load_run`,
`inspect_data_coverage`, `describe_strategy`). Strategies are stored and
versioned through `fa/application/strategies.py`; parameter sweeps through
`experiments.py`; walk-forward validation through `validation.py`; reports and
charts through `fa/reporting/` and `fa/application/research_reports.py`
(experiment/validation/currency/multi-run reports and verifiable research
bundles); data gaps are managed by `fa/application/data_management.py` and
`data_backfill.py` (all writes go through the price/FX pipelines). Read paths and
the GUI never recompute finance.

## Sector news report

An optional, button-triggered report that answers "what happened lately in the
sectors this fund holds?". It is not part of the analysis pipeline: pressing the
button in the GUI (`收集板塊新聞`) or calling it directly is the only way it runs,
and a failure never affects the fund report.

```python
from fa.analysis.news_report import build_news_report
result = build_news_report("017436", "output/017436")   # -> dict, also writes files
```

1. **Sector mapping** — each disclosed holding is mapped to an industry through
   `yfinance` (US) or AKShare industry classification (CN: the cninfo
   `stock_industry_change_cninfo` / `stock_profile_cninfo` endpoints, falling back
   to the Eastmoney endpoint; HK unchanged) first; only holdings that cannot be
   resolved are classified by the model. The mapping is cached in `asset_sectors`,
   and the report shows a **coverage ratio** so a partially mapped portfolio is
   visible rather than silently averaged. If nothing resolves, the report does not
   abort: the holdings are collected into a **未分類** bucket as their own anchors,
   the JSON sets `sector_resolution_degraded: true`, the GUI status line says the
   industry classification was not resolved, and the HTML header shows a warning
   chip.
2. **Search** — up to `FA_NEWS_MAX_SECTORS` sectors (default 5, weighted by
   holding weight) are searched with 1–2 queries per sector over the last
   `FA_NEWS_WINDOW_DAYS` days. Queries and result sets are stored in
   `news_searches` and reused from cache within the same window.
3. **Summary** — the model writes one section per sector plus an overall summary
   in Traditional Chinese, with inline Markdown links to the source pages. It is
   instructed never to invent numbers; anything not in the supplied results is
   reported as 資料未提供. Each item keeps its publication date, undated items
   are pushed to the end (at most 2 are kept), and URLs are normalised.
4. **Output** — `output/<code>/<code>_news_report.html` (self-contained, no CDN,
   no JavaScript) and `<code>_news_report.json`. The HTML also shows the exact
   prompt that was sent for every model call, collapsed by default, so the report
   is auditable. When the HTML exists, `generate_master_report()` embeds it in the
   綜合報告; without a key or on any API error the button reports the reason and
   leaves the rest of the fund report untouched.

A run costs roughly 5–9k tokens on the default `deepseek-flash` (a few US cents); every
prompt has thinking switched off (`thinking: {"type": "disabled"}`) because the
task is extraction, not reasoning.

### Implementation

`fa/analysis/news_report.py::build_news_report` orchestrates the report:
holdings → sectors (`fa/data/sectors.py`, cached in `asset_sectors`) → per-sector
search → per-sector summary → macro search → final summary, with runs stored and
cached in `news_searches`/`news_reports` (schema 14). The LLM layer is
`fa/llm/`: `base.py` (client interface and types), `presets.py` (supported
providers/models), `registry.py` (active provider/config), `search.py` (search
and page fetching), `deepseek_provider.py` and `openai_compat.py` (provider
clients; the five non-DeepSeek providers share the compatible path). Provider
selection, keys and fallback live in `fa/config/user_config.py`; the GUI uses
`fa/viz/news.py` to render the HTML. Validation is code-side: link allow-list
filtering, citation rebuild and the 引用與數字檢查 card; identical queries are
cached by a deterministic key that includes the provider id and query version.
The GUI button runs this as a background job; failures leave the fund report
untouched.

## Event review (大事回顧)

A second optional, button-triggered report (`大事回顧`) that answers "when did the
NAV move sharply, and what was happening in the news at that time?". It reads the
daily NAV history already written to `output/<code>/<code>_daily_nav.csv` and never
touches the analysis pipeline.

```python
from fa.analysis.event_attribution import build_event_review
result = build_event_review("017436", "output/017436")   # -> dict, also writes files
```

1. **Detection** — daily returns are z-scored against a trailing 30-session
   volatility (`|z| ≥ 2.2`), with a three-day cumulative test (`|Σr| ≥ 2.2σ`) to
   catch slow slides, a 4-session gap for merging, and a `1.5%` minimum
   cumulative move. Consecutive moves in the **same** direction are merged into
   one episode; a sharp move in the **opposite** direction is a separate event
   even when it follows immediately. Episodes are ranked by `|cum| × log(1 +
   days)` and capped at 20 per year and 30 in total.
2. **Attribution** — only events that ended within the last 365 days are
   attributed; older ones are listed as numbers with `attribution_status:
   "historical"`. Each recent event gets 3 queries anchored on the event month
   (never "latest"), the results are filtered to the event window
   (`start − 2 days … end + 3 days`), aggregator pages are dropped, and the model
   must cite the supplied articles for every bullet. Anything it cannot back with
   a citation is discarded; when nothing qualifies the event is marked
   `no_evidence` with the text 新聞視窗內未找到明確報導 — no speculative
   explanations are ever produced.
3. **Output** — `output/<code>/<code>_event_review.json` and a self-contained
   `_event_review.html` (Plotly from CDN, NAV line chart with shaded event bands,
   a severity-sorted event table, and expandable citations/queries). Search
   results and attributions are cached in `news_searches`, so re-running only pays
   for new events.

### Implementation

`fa/analysis/event_review.py` contains the pure detection module:
`load_nav_series` reads the stored daily NAV, and `detect_episodes` returns the
merged episodes with direction, cumulative return, severity and triggers.
`fa/analysis/event_attribution.py` builds the review: it takes the NAV history,
selects events ending within the last 365 days, issues the month-anchored
searches through `fa/llm/`, filters retrieved items to the event window
(`start−2 … end+3` days), drops aggregators, and requires a cited source for every
bullet (otherwise `no_evidence`). `fa/viz/event_review.py` renders the standalone
HTML (Plotly from CDN) and the JSON counterpart; search/attribution results are
cached in `news_searches`. The threshold constants in `event_review.py` and
`event_attribution.py` are intentionally duplicated and must stay in sync.

## GUI overview

`python fund_analyzer_gui.py` (or `launch.vbs` on Windows) opens one window with
four areas:

| Area | What it does |
| :--- | :--- |
| **基金分析** (Fund analysis) | Fund code, benchmark, risk-free rate, start date, end date, output directory; runs the analysis and lists the produced files. Buttons: 開始分析, 收集板塊新聞, 大事回顧, 盘后监控(实时预估), QDII 淨值估算, 打开综合报告, 打開輸出目錄, 設定. |
| **QDII 估算** (QDII estimation) | Live estimation (through the application service, read-back persisted), stored estimation by `run_id`, and the history list with a fund filter. |
| **策略回測** (Strategy backtest) | Opens the backtest window: a `StrategySpec`-shaped form with units and live conversions, a read-only runtime panel, 資料預檢, 執行前檢查 and 參數說明 tabs, and result tabs for summary, metrics, performance and rolling windows, cost source, equity curve/chart, trades, rebalance/order events, data quality, anomalies and failure reasons. |
| **報告與歷史** (Reports & history) | Opens the history window: estimation and backtest lists, filters, a read-only preview and Markdown export, and 回測比較 (select exactly two runs) with a Markdown export of the comparison. |

Behaviour worth knowing:

- Both the analysis and the QDII window can be closed while work is running; the
  close path waits at most 2 s and drops any later message instead of touching a
  destroyed widget.
- Child windows are registered; closing the main window closes them and stops
  the polling timers.
- The analysis button on the tab is the *handover* entry (shows the estimate that
  the analysis just produced); the estimation tab's 「開啟即時估算」 is the live
  entry that actually runs the estimator.

### Implementation

- `fa/gui/app.py` builds the four main areas (基金分析, QDII 估算, 策略回測,
  報告與歷史); `fa/gui/worker.py` runs long tasks off the Tk main thread and
  reports back through a queue, with a shared worker bridge and window registry.
  `fa/gui/navigation.py` handles lazily imported child windows
  (`data_management_window`, `strategy_window`, `run_comparison_window`,
  `post_market`, `evaluation_window`, `experiment_window`, `validation_window`,
  `bundle_verify_window`, `multi_run_comparison_window`, `research_canvas`).
- Backtest window tabs: 摘要, 指標, 績效分析, 滾動績效, 執行設定（唯讀）,
  成本來源, 權益曲線, 資產走勢, 交易明細, 異常, 調倉事件, 訂單明細, 資料品質,
  資料預檢, 執行前檢查, 參數說明, 失敗原因.
- `fa/gui/formatting.py` keeps numbers/dates consistent and never prints `0` for a
  missing value; child windows register with the main window so closing it closes
  them and stops polling timers. Startup builds only the analysis tab, and heavier
  imports load with the window that needs them.

## Data freshness

### Phase H capabilities

- **Seven states, one policy table** — `fresh` / `delayed` / `stale` / `missing` /
  `unavailable` / `blocked` / `not_expected`, decided from the publication
  instant (`expected_available_at`) rather than from the wall clock alone; the
  40-entry policy table covers five data types across eight markets.
- **Refresh, don't guess** — the estimation path reads stored data, asks the gate
  what to refresh, downloads once per `(data_type, market, session)`, re-reads
  and withholds a ticker whose refresh failed instead of valuing it on stale
  data. Data is only ever appended through the price/FX pipelines.
- **23/5 trade dates** — for US series the trading day of a bar comes from
  `trade_date_for()`, so a 21:00–24:00 ET print belongs to the **next** trading
  day. While that day has not passed its 16:00 ET close the gate reports it as
  not yet published instead of treating the running session as fresh data, and
  a closed market whose data is one session behind now reports
  `stale:missed-update` rather than `not_expected`.
- **Append-only refresh store** — `refresh_items`, `provider_health` and
  `freshness_policy_versions` (schema 13; schema 14 adds the sector and news tables) record what was fetched, from which
  provider, and whether a fallback was used; update/delete are blocked by
  triggers.
- **Provider contract and fallback** — `provider_protocol` / `provider_adapters`
  / `provider_chain` define the 15-field response, validate freshness, basis and
  availability, fall back to the next compatible provider, and project the result
  back to the legacy fetchers; `refresh_summary` turns outcomes into one run.
- **Read-only report** — `--freshness-report [--freshness-output DIR]` renders
  assets, markets, refresh history and provider health; the GUI's 資料管理 window
  has a fifth tab 新鮮度 with the same rows plus a health panel. Neither path
  writes.

### Implementation

- `fa/data/freshness.py` defines the seven states, the policy table and expected
  publication instants; `fa/data/refresh_coordinator.py`, `refresh_gate.py` and
  `market_refresh.py` decide and run refreshes; `fa/data/provider_protocol.py`,
  `provider_adapters.py` and `provider_chain.py` adapt providers to the 15-field
  contract and record fallbacks; `fa/data/refresh_store.py` appends to
  `refresh_items`, `provider_health` and `freshness_policy_versions`.
- `fa/application/freshness_report.py::build_freshness_report` assembles the
  read-only report; `fa/cli.py` exposes `--freshness-report [--freshness-output
  DIR]`; `fa/gui/data_management_window.py` renders the fifth 新鮮度 tab and the
  provider-health panel. Neither path writes to the database.

## Installation

### Requirements

- Python 3.10 or newer
- Internet connection (Eastmoney / 天天基金网 for NAV and holdings, Yahoo Finance
  for prices, FX and pre/post-market quotes)
- Packages from `requirements.txt`: `akshare`, `pandas`, `numpy`, `plotly`,
  `requests`, `yfinance`. AKShare is pinned to the `1.18.x` line
  (`>=1.18.88,<1.19.0`) because its archive interface changed behaviour between
  minor releases; 1.18.88 (Python 3.10) and 1.18.97 (conda) were verified.
- Windows / macOS / Linux
- Optional: `pywebview` for the embedded combined report (otherwise the default
  browser is used)

### Install

```bash
git clone https://github.com/YOUR_USERNAME/fund-analyzer.git
cd fund-analyzer
```

**Windows** — double-click `install.bat` (creates a project-local `.venv`), or
`install.bat` in a terminal. **macOS / Linux** — `chmod +x install.sh && ./install.sh`.

Manual equivalent:

```bash
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### Launcher

`launch.vbs` starts the GUI without a console window. The interpreter is resolved
in this order (no machine-specific path is hardcoded):

1. `python_path.txt` (first non-empty line = full path to `python.exe`)
2. `.venv\Scripts\python.exe`
3. `venv\Scripts\python.exe`
4. `%USERPROFILE%\anaconda3\envs\quant-finance\python.exe` (legacy fallback)

Each launch appends its timestamp, the chosen interpreter and the process output
to `launch_stdout.log`.

## Usage

Start the GUI with `python fund_analyzer_gui.py` (or `launch.vbs`); the CLI is
`python fund_analyzer.py <fund_code> [options]`. A walkthrough of the four areas,
the full CLI option table, the estimation-scoring flow and the read-only
`--freshness-report [--freshness-output DIR]` report are in
[`docs/guides/usage.md`](docs/guides/usage.md).

```bash
python fund_analyzer.py 017436 --start-date 2023-01-01 --end-date 2024-06-30 --show
python fund_analyzer.py batch-nav --codes 000369,004877,012553 --workspace-out D:\tmp\nav
```

`--end-date` mirrors `--start-date`: leave it out to track to the last available
day, and a later date is clamped to that day. Note that the written
`output/<code>/<code>_daily_nav.csv` then holds only the truncated window; delete
it or rerun without `--end-date` to restore the full series. `batch-nav` downloads
NAV only (no charts or reports), always in full, and mirrors each CSV into the
trend-labeling workspace.

## Data infrastructure

### Calendars and markets

Rule-based calendars for US, CN, HK and JP markets: weekends plus a
hand-maintained holiday tables (US 2023–2027; CN, HK and JP 2023–2026), DST-aware session closes, and a
`FallbackCalendar` (weekends only) that is flagged whenever it is used. Other
venues have no reliable holiday source in this project, so they degrade to the
fallback rather than pretending to be exact.

The monitor adds eight market profiles (US, HK, JP, LSE, SIX, XETRA, EPA, AMS),
each with its own calendar, timezone, session and currency. The return
calculators cover equity, equity ETF, ETF, bond ETF, cash and FX, selected by
the asset-class policy (`fa/models/asset_policy.py`).

### Prices and FX

- **Point-in-time**: every price/FX row carries `available_at`,
  `availability_source` (`observed` / `vendor_timestamp` / `inferred` / `unknown`)
  and the ledger id that produced it. `prices_as_of(ticker, as_of)` and
  `fx_as_of(currency, as_of)` apply `available_at <= as_of` **and**
  `replaced_at > as_of`, comparing real datetimes (not Julian days, whose
  resolution is ~47 µs).
- **Revisions**: a re-download that changes a stored number writes a
  `price_revisions` row; the new value becomes visible only from the revision
  instant, so an old backtest cannot silently change.
- **Pipelines**: `price_pipeline.update_prices()` and `fx_pipeline.update_fx()`
  download a window, fill availability metadata (session close + 30 min,
  FX: next London midnight + 30 min), keep an overlap, record revisions and
  refuse venue/currency mismatches.
- **Display vs decision reads**: `load_prices()` / `load_fx()` are for display;
  backtests and the estimator use the PIT queries only.

### SQLite

The durable store is `data/database/fund_analyzer.db` (git-ignored; override with
`cfg["db_path"]`). Schema version 14, additive migrations, WAL mode. Opening it
for writing requires an explicit `allow_production=True` (see the guard above).

| Table group | Contents |
| :--- | :--- |
| `funds`, `assets` | Fund metadata and the asset universe |
| `holdings_snapshots`, `holdings` | Every fetched quarter with holding/disclosure dates |
| `holdings_snapshot_revisions`, `holdings_revision_assets` | Same-quarter revisions (v12): the per-quarter head stays in `holdings_snapshots`, history lives here |
| `asset_symbol_mappings` | Provider symbol per asset (v12) |
| `market_prices`, `price_revisions`, `fx_rates`, `fx_revisions`, `official_nav` | Prices, revision ledgers, FX and the official NAV series |
| `estimation_runs`, `estimation_inputs`, `estimation_results` | One immutable row set per estimate |
| `strategy_backtest_runs`, `_metrics`, `_trades`, `_equity` | One immutable row set per backtest |
| `strategy_backtest_rebalances`, `_orders` | Why each rebalance ran (or was skipped) and what each attempted order did |
| `strategy_backtest_quality` | The data-quality report of a run |
| `strategy_definitions` | Saved `StrategySpec` definitions (deleting one never deletes runs) |
| `backtest_results` | Estimation-vs-official-NAV scoring |
| `data_update_runs`, `strategy_versions` | Data-update runs and saved strategy versions |
| `research_experiments`, `research_experiment_runs`, `validation_studies`, `validation_folds`, `validation_trials` | Experiments and walk-forward validation history |
| `refresh_items`, `provider_health`, `freshness_policy_versions` | Append-only refresh store, provider health and policy versions (schema 13) |
| `asset_sectors`, `news_searches`, `news_reports` | Sector mappings and cached news searches/reports (schema 14) |

If the database cannot be opened the analysis still runs from files only; the
database is a durability layer, not a dependency.

## Reports and history

- **Backtest reports** — a Markdown renderer shared by the CLI (`scripts/backtest_report.py`)
  and the GUI history window; sections: identity/config, performance, benchmark,
  exposure and drawdowns, rolling windows, costs by side, equity curve, trades,
  rebalances, orders, data quality, anomalies, provenance.
- **Run comparison** — select exactly two runs in the history window
  (`回測比較`) to see identity, summary, the 13 metrics with `right − left`
  differences, equity normalised to 100, quality and warnings; the same view
  exports as `output/reports/<left>_vs_<right>.md`. A comparison never re-runs a
  backtest and never writes to the database.
- **Estimation reports** — official vs estimated NAV, coverage, asset
  contributions, attribution, quality block (quarter, scope, disclosure date,
  price type, warnings, source), look-ahead status and provenance.
- **History window** — estimation and backtest lists, filtering, a read-only
  preview and export. Every query and export reads the stored run; nothing is
  recomputed, and a test asserts that row counts and the JSON files are unchanged
  after browsing.
- **Exports** — `output/reports/<run_id>.md`, `<run_id>_estimate.md` and
  `<left>_vs_<right>.md` (all under `output/reports/`, not the fund folder).

## Configuration

### Environment variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `FA_CACHE_TTL_DAYS` | `7` | Holdings cache lifetime (`<= 0` = never expire) |
| `FA_REQUEST_TIMEOUT` | `30` | Socket default timeout for third-party HTTP |
| `FA_LOG_FILE` | `fund_analyzer.log` | Log file path |
| `FA_STALE_SESSIONS_WARN` | `0` | Stale sessions above this are flagged |
| `FA_STALE_SESSIONS_EXCLUDE` | `3` | Stale sessions at/above this are excluded |
| `FA_STALE_SESSIONS_MAX` | `10` | Beyond this a quote counts as missing |
| `FA_CASH_ASSUMPTION_RATE` | `0.0` | Rate used when a cash holding declares none |
| `FA_FX_PIPELINE` | `1` | Use the persisted PIT FX pipeline for estimates |
| `FA_FX_TIMEZONE` | `Europe/London` | Calendar day a Yahoo FX bar belongs to |
| `FA_FX_AVAILABILITY_LAG_MINUTES` | `30` | Minutes after the next London midnight a bar is published |
| `FA_PRICE_AVAILABILITY_LAG_MINUTES` | `30` | Minutes after a session close its bar is published |
| `FA_PRICE_OVERLAP_SESSIONS` | `5` | Trading days re-downloaded before the last stored price |
| `FA_PRICE_OVERLAP_CALENDAR_DAYS` | `12` | Calendar-day floor for that overlap |
| `FA_PRICE_DEFAULT_YEARS` | `2` | Default history length for a first download |
| `FA_US_OVERNIGHT_ENABLED` | `1` | `0` disables the 23/5 session model (back to the four-session calendar) |
| `FA_US_OVERNIGHT_FROM` | `2026-12-06 21:00 ET` | Instant from which the 23/5 rules apply |
| `FA_ALPACA_KEY_ID` / `FA_ALPACA_SECRET` | unset | Optional Alpaca data key for overnight (BOATS) quotes; wins over the value saved in 設定 |
| `FA_BACKTEST_COMMISSION_BPS` | `5` | Commission in bps of gross notional |
| `FA_BACKTEST_MIN_COMMISSION` | `0.0` | Minimum commission per order (CNY) |
| `FA_BACKTEST_SLIPPAGE_BPS` | `10` | Adverse slippage in bps (recorded as a cost) |
| `FA_BACKTEST_FX_SPREAD_BPS` | `20` | FX spread in bps on non-CNY legs |
| `FA_BACKTEST_RISK_FREE_RATE` | `0.02` | Risk-free rate for Sharpe/Sortino |
| `FA_BACKTEST_DECISION_LAG_MINUTES` | `30` | Minutes after the close at which that close is visible |
| `FA_BACKTEST_EXECUTION_LAG_SESSIONS` | `1` | Sessions between decision and fill |
| `FA_BACKTEST_FRACTIONAL_SHARES` | `1` | Allow 6-dp fractional quantities |
| `FA_BACKTEST_AUTO_BACKFILL` | `0` | Start the pre-run backfill without the confirmation dialog when a period has no data (the backtest never runs by itself) |

A `CostModel` embedded in a `StrategySpec` wins over the `FA_BACKTEST_*` cost
defaults; the runtime values actually used are shown in the backtest window and
are part of the run identity.

### AI provider (LLM) and API keys

The sector-news report and the event review both need an LLM. You choose the
provider; the key is user-supplied and kept in the per-user setting file, never
in the repository. DeepSeek is the default.

| Provider | id | Default model | Endpoint |
| :--- | :--- | :--- | :--- |
| DeepSeek | `deepseek` | `deepseek-flash` | `https://api.deepseek.com` |
| 智譜 GLM | `glm` | `glm-4.5` | `https://open.bigmodel.cn/api/paas/v4` |
| 月之暗面 Kimi | `kimi` | `kimi-k2` | `https://api.moonshot.ai/v1` |
| 阿里雲通義千問 | `qwen` | `qwen-plus` | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| OpenAI | `openai` | `gpt-4.1` | `https://api.openai.com/v1` |
| Google Gemini | `gemini` | `gemini-2.5-pro` | `https://generativelanguage.googleapis.com/v1beta/openai/` |

| Provider | Web search | Notes |
| :--- | :--- | :--- |
| `deepseek` | native search API + page fetch | default provider; also accepts the legacy env names |
| `glm` | `/web_search` | key is `id.secret`, no `sk-` prefix is enforced |
| `kimi` | `/tools/search` | |
| `qwen` | none usable | news search falls back to DeepSeek |
| `openai` | Responses `web_search` | the organisation must be verified, otherwise it falls back |
| `gemini` | Google grounding | key is `AIza...`, no `sk-` prefix is enforced |

The setting file holds the chosen provider plus one entry per provider:

```json
{"llm": {"provider": "deepseek",
         "providers": {"deepseek": {"api_key": "...", "base_url": "...",
                                    "model": "deepseek-flash"}}}}
```

`base_url` and `model` may be omitted (the preset above applies). A file that
still only holds the old `{"deepseek": {"api_key": "..."}}` is read as
`provider = deepseek`, so no manual edit is needed after upgrading.

| Where | Path / name |
| :--- | :--- |
| Setting file | `%APPDATA%\FundAnalyzer\config.json` (Windows), `~/.config/fund_analyzer/config.json` (macOS/Linux) |
| Override directory | `FA_CONFIG_DIR` |
| Environment (wins over the file) | `FA_<ID>_API_KEY`: `FA_DEEPSEEK_API_KEY`, `FA_GLM_API_KEY`, `FA_KIMI_API_KEY`, `FA_QWEN_API_KEY`, `FA_OPENAI_API_KEY`, `FA_GEMINI_API_KEY`; DeepSeek also accepts `DEEPSEEK_API_KEY` |

GUI: `設定` → **AI 模型**

1. Pick a provider in the dropdown. Switching only stages the inputs in memory.
2. Paste the API key. Leaving it blank keeps the stored key.
3. The model may stay blank (= the preset default); **Base URL** on the advanced
   row overrides the endpoint (blank = the preset).
4. `儲存` applies immediately, with no restart: the next news search and the next
   event review use that provider.
5. `測試連線` calls the provider's model list, so a wrong key fails at once;
   `清除此供應商金鑰` deletes only that provider's key.

Fallbacks, always logged rather than silent:

- **No usable search** — `qwen` has no search endpoint in compatible mode, so the
  search step uses DeepSeek while the summary still uses `qwen`.
- **Missing key** — a provider with no key (neither the setting file nor the
  environment) falls back to DeepSeek for search; with no DeepSeek key either the
  report stops at that step and the message points at 設定 → AI 模型.
- **OpenAI not enabled** — an organisation that has not completed verification
  answers 403, which counts as an unavailable capability and falls back to
  DeepSeek.

Caching follows the provider: `news_searches.cache_key` includes the provider id,
so switching providers searches again instead of reusing the previous provider's
rows.

The setting file is written atomically (`mkstemp` + `os.replace`, mode `0600`
where the platform supports it) and no key is ever logged, rendered in an error
message or written into a report.

**CLI (DeepSeek only)** — the helper script still addresses DeepSeek alone:

- `python scripts/set_api_key.py --set` (or `--show` / `--test` / `--clear`)
  writes `llm.providers.deepseek.api_key` and mirrors the old `deepseek.api_key`
  field. `--test` performs a real `GET /v1/models` call.
- Exporting `FA_DEEPSEEK_API_KEY` covers a one-off run or CI.

Additional variables for the news report (the three DeepSeek ones apply to the
DeepSeek path only):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `FA_NEWS_MODEL` | `deepseek-flash` | Model id for DeepSeek summaries (other providers use their configured or preset model) |
| `FA_NEWS_WINDOW_DAYS` | `7` | News look-back window |
| `FA_NEWS_MAX_SECTORS` | `5` | Sectors covered per report, by holding weight |
| `FA_NEWS_THINKING` | off | `on` re-enables model thinking |
| `FA_NEWS_DEBUG_PROMPTS` | off | `1` also writes `<code>_news_report.prompts.json` |
| `FA_DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek endpoint override |
| `FA_DEEPSEEK_TIMEOUT` | `60` | DeepSeek per-request timeout in seconds (5–300) |

### Log files

| File | Written by | Content |
| :--- | :--- | :--- |
| `fund_analyzer.log` | both entry points | Python log (INFO/DEBUG), 2 MB × 3 rotation |
| `launch_stdout.log` | `launch.vbs` | Launch header + process output |
| `gui_debug.log` | GUI under `pythonw.exe` | stdout/stderr fallback |
| `crash.log` | GUI | Python traceback of uncaught exceptions / Tk callback errors |
| `fatal.log` | GUI | `faulthandler` dump when a native library aborts the process |

## Output and data policy

Results are written under `output/<fund_code>/`:

```
017436_daily_nav.csv               raw NAV (also the NAV cache)
017436_trend.html                  NAV trend
017436_holdings_raw.csv            holdings cache
017436_holdings_clean.csv          latest quarter only
017436_holdings_pie.html           donut (top 10 + 其他（未披露）)
017436_daily_nav_sma_boll.csv      NAV + all indicators
017436_nav_sma_boll.html           interactive indicator chart
017436_risk_metrics.html           risk metrics
017436_excess_return.html          cumulative excess return
017436_summary.json                success flag, metrics, file list
017436_master_report.html          combined report (GUI)
017436_qdii_holdings.csv           QDII portfolio (weights + dates)
017436_qdii_estimate.json          latest estimate with its inputs
017436_qdii_estimate_inputs.json   per-run input snapshots (keyed by run_id)
017436_qdii_estimates.csv          one row per estimate, later scored
```

Rules:

- The output directory is **never wiped at the start**; derived reports from an
  older run are pruned only after a successful run.
- `summary.json` is written after success, so `"success": true` is meaningful.
- Holdings are latest-quarter only; the undisclosed remainder is never
  renormalised away.
- `data/` is an empty skeleton in git (`cache/`, `database/`,
  `exports/{backtests,estimations,holdings}/`); the live DB, caches and outputs
  are ignored.

Two scripts keep the boundary:

```bash
python scripts/clean_runtime_files.py            # list what would be removed
python scripts/clean_runtime_files.py --apply    # remove caches and scratch dirs
python scripts/package_project.py --mode review  # → dist/fund_analyzer_review.zip
```

## Testing and code quality

The suite uses the standard library (`unittest`) and also runs under `pytest`:

```bash
python -m unittest discover -s tests -t .
python -m pytest -q          # pytest.ini limits collection to tests/
```

- **Python 3.10** — 206 modules, about 3,700 tests, `OK` (0 failures, 0 errors,
  1 skipped). Serial `python -m unittest discover -s tests -t .` takes about
  1,400 s; `python scripts/run_tests_parallel.py --jobs 8` runs one module per
  child process and takes about 500–650 s with identical results.
- **Milestone and release runs must serialise the GUI modules.** Run
  `python scripts/run_tests_parallel.py --jobs 8 --serial-modules '<comma-separated
  list of every tests.test_gui_* module>'`; a glob is rejected, so list the 27
  module names explicitly. Without it, Tk teardown races produce false failures
  (`application has been destroyed`, `Tcl_AsyncDelete`). Details and the
  PowerShell snippet that builds the list are in
  [`docs/development/test_runner.md`](docs/development/test_runner.md).
- Coverage of the documented core modules: **99.4 % (704/708)**, measured with
  `python scripts/coverage_core.py` (stdlib tracer, no `coverage` dependency)
  during Stage E on **2026-11-21**; the number predates the Stage F, G, QDII and
  monitor modules (it has not been re-measured since). The per-module
  table and the four remaining defensive lines are in
  [`docs/development/stageE_coverage.md`](docs/development/stageE_coverage.md).
- `python -m compileall -q fa fund_analyzer.py fund_analyzer_gui.py` passes.
- The suite requires the project dependencies: modules that import `akshare`
  cannot be imported without it, and a bare interpreter reports import errors
  rather than test failures.

Areas covered: configuration and utilities; NAV/holdings/benchmark fetching;
indicators and risk metrics; calendars and price alignment; SQLite migrations and
the PIT/revision queries; return calculators and portfolio valuation; QDII
estimation end to end and its FX wiring; the QDII data-quality checks, quality
policy, accuracy evaluation and asset-class policy; the post-market monitor
(sessions, quotes, FX contribution, snapshots, historical evaluation, eight
market profiles); the backtest models, PIT access, costs,
engine, metrics, benchmark, runner, momentum warm-up/observations and quality; the
application services for estimation, backtesting, reporting, strategies and
backfill; the report renderers, performance analysis and run comparison; and the
GUI worker, formatting, navigation, lifecycle, startup guard, backtest form,
performance/quality/event tabs, strategy manager, comparison window, post-market
monitor window, evaluation window, data freshness (state machine, gate, store,
provider chain, summaries, CLI report, fifth GUI tab) and view-mode tests.

Verified second environment: Python 3.11.16 (conda) + pytest 9.2.0 — the same
tests pass except `test_gui.py::…test_analysis_result_is_marshalled_to_main_thread`,
where Tk cannot be created twice inside pytest on that build
(`_tkinter.TclError: invalid command name "tcl_findLibrary"`); it passes under
`unittest` on 3.10 and the GUI code is unaffected. Under a restricted sandbox the
conda interpreter may need write access for temporary files (`PermissionError`);
a normal user installation is not affected.

## Troubleshooting

Common failures — Eastmoney `SSLEOFError` / TLS handshake, a hang bounded by
`FA_REQUEST_TIMEOUT`, `ModuleNotFoundError`, a GUI that closes immediately, a
combined report that will not open — and how to read `crash.log` / `fatal.log`
are covered in [`docs/guides/troubleshooting.md`](docs/guides/troubleshooting.md).

## Benchmark reference

| Index | Code | Market |
| :--- | :--- | :--- |
| 納斯達克100 | `.NDX` | US |
| 標普500 | `.INX` | US |
| 道瓊斯工業 | `.DJI` | US |
| 滬深300 | `sh000300` | CN |
| 中證500 | `sh000905` | CN |
| 創業板指 | `sz399006` | CN |
| 上證指數 | `sh000001` | CN |
| 恒生指數 | `HSI` | HK |
| 恒生中國企業 | `HSCEI` | HK |

`--benchmark-market auto` detects the market from the code shape:

```
.NDX        →  starts with .        →  us
sh000300    →  starts with sh/sz/bj →  cn
HSI         →  neither              →  hk
```

```bash
python fund_analyzer.py 017436 --benchmark .NDX --benchmark-market auto --show
python fund_analyzer.py 000051 --benchmark sh000300 --benchmark-market auto --show
python fund_analyzer.py 005827 --benchmark HSI --benchmark-market auto --show
python fund_analyzer.py 017436 --benchmark "" --show
```

Two different paths use the same code:

- **Fund analysis** fetches the index quote live and does **not** write it to the
  database.
- **Backtesting** only reads PIT rows from `market_prices`. A benchmark has to be
  ingested first (`python scripts/ingest_market_data.py --benchmarks .NDX
  --currencies USD --years 3`); otherwise the run records
  `benchmark-unavailable: .NDX: 資料庫沒有任何價格紀錄`, the excess-return metrics
  stay empty, and the report says
  `No benchmark comparison: the requested index has no usable stored data (…)`
  instead of pretending no benchmark was asked for. `.NDX` also needs USD FX
  history to be converted into CNY, and the aliases `NDX`, `^NDX`, `NDX.US`,
  `NASDAQ100` and `NASDAQ-100` are stored as `.NDX`.

## Project structure

```
fund_analyzer/
├── fund_analyzer.py            CLI entry point (thin shim)
├── fund_analyzer_gui.py        GUI entry point (owns the pythonw stderr guard)
├── yf_helper.py                yfinance helper, run in a child process
├── README.md                   Short five-module overview (English)
├── README.zh-TW.md             Short overview (Traditional Chinese)
├── README_DETAILED.md          Full reference (English, this document)
├── README_DETAILED.zh-TW.md    Full reference (Traditional Chinese)
├── BACKTEST_GUIDE.md           Backtest manual: parameters, data needs, common errors
├── fa/
│   ├── application/            estimation · backtesting · reporting ·
│   │                           strategies (F6) · data_backfill (pre-run and
│   │                           gap-driven backfill) · evaluation (QDII-D4) ·
│   │                           data_management · experiments · research_reports ·
│   │                           strategy_runs · validation · currency_comparison ·
│   │                           freshness_report (H6) · database_admin
│   ├── analysis/               technical · risk · valuation_dates ·
│   │                           price_alignment · nav_estimator ·
│   │                           estimation_backtest · post_market ·
│   │                           market_monitor · monitor_snapshot ·
│   │                           monitor_evaluation · nav_evaluation ·
│   │                           news_report · event_review · event_attribution ·
│   │                           returns/ · valuation/
│   ├── backtesting/            models · data_access · engine · costs ·
│   │                           benchmark · metrics · runner · warmup (F1) ·
│   │                           momentum_observations (F1) · quality (F3)
│   ├── data/                   nav · holdings · holdings_service · qdii_holdings ·
│   │                           qdii_pit · qdii_market · aum · benchmark ·
│   │                           asset_classifier · fund_info · fx · fx_quote ·
│   │                           fx_provider · fx_pipeline · price_provider ·
│   │                           price_pipeline · price_canonical · providers ·
│   │                           extended_hours_provider · intraday_provider ·
│   │                           intraday_repository · quote_repository ·
│   │                           quality_checks · quality_policy · ticker_mapping ·
│   │                           provider_health · coverage · revision_reasons ·
│   │                           freshness (H1) · refresh_coordinator (H2) ·
│   │                           refresh_gate (H3) · market_refresh (H3) ·
│   │                           provider_protocol (H5) · provider_adapters (H5) ·
│   │                           provider_chain (H5) · refresh_summary (H5) ·
│   │                           refresh_store (H4) ·
│   │                           estimation_storage · sectors · deepseek ·
│   │                           alpaca_provider · market ·
│   │                           database/{connection,schema,repository,guard,holdings_history}
│   ├── llm/                    base · presets · registry · search ·
│   │                           deepseek_provider · openai_compat
│   ├── market/                 profiles · multi_market · quotes · session
│   ├── gui/                    app · navigation · worker · formatting · theme ·
│   │                           qdii_estimate · backtest_window ·
│   │                           history_window · strategy_window (F6) ·
│   │                           run_comparison_window (F7) ·
│   │                           post_market · evaluation_window ·
│   │                           data_management_window · experiment_window ·
│   │                           validation_window · bundle_verify_window ·
│   │                           multi_run_comparison_window · research_canvas ·
│   │                           crash · launcher
│   ├── models/                 asset · asset_policy · holding · market_data ·
│   │                           return_result · estimation
│   ├── reporting/              backtest_report · estimation_report ·
│   │                           evaluation_report · performance (F5) ·
│   │                           run_comparison (F7) · research_report ·
│   │                           research_bundle · research_charts · research_svg ·
│   │                           multi_comparison · currency_conversion ·
│   │                           data_reference · chart_geometry · experiment_csv
│   ├── utils/                  logging_setup · net · cache · dates · tickers ·
│   │                           calendar · calendars/{base,china,us,hong_kong,japan} ·
│   │                           coverage · data_quality · zh (簡→繁顯示轉換)
│   ├── viz/                    charts · master · news · event_review
│   ├── cli.py  config/ (__init__, user_config)  errors.py  pipeline.py
├── config/backtests/           example StrategySpec files
├── scripts/                    analysis/acceptance/maintenance/packaging helpers
│                               (ingest_market_data · backtest_report ·
│                               coverage_core · run_tests_parallel ·
│                               upgrade_production_to_schema12 · build_*_package)
├── tests/                     206 modules (test_*.py), stdlib unittest
├── docs/
│   ├── guides/                       start here: usage · QDII · monitor ·
│   │                                 troubleshooting · document_index
│   ├── technical_specification/V2/   design documents and specifications
│   ├── technical_specification/G/    G-stage specs (G0–G6)
│   └── development/                  roadmap, acceptance matrix, per-batch
│                                     evidence (v24_evidence/, g_evidence/),
│                                     QDII and monitor batch notes, review
│                                     records, release manifest, backlog
├── data/                       empty skeleton (cache, database, exports)
├── install.bat / install.sh · launch.vbs · requirements.txt · pytest.ini
```

`fund_analyzer.py` / `fund_analyzer_gui.py` only keep the historic entry points
alive; all logic lives in `fa/`, one module per responsibility. `fa/gui/` is never
imported by the CLI: `fa/cli.py` and `fa/pipeline.py` stay headless, and
`fa/gui/__init__.py` exposes `main()` lazily. Every subpackage has an `__init__.py`;
`yf_helper.py` must stay next to `fund_analyzer.py`, because all yfinance calls run
in a child process so a native crash inside yfinance cannot take the main program
down.

Files created at runtime (git-ignored): the outputs above, the live database, the
five log files, and `python_path.txt` (optional interpreter override for
`launch.vbs`).

## Development documentation

| Document | Purpose |
| :--- | :--- |
| [`README.md`](README.md) / [`README.zh-TW.md`](README.zh-TW.md) | Short five-module overview (English / Traditional Chinese) |
| [`README_DETAILED.md`](README_DETAILED.md) / [`README_DETAILED.zh-TW.md`](README_DETAILED.zh-TW.md) | This full reference (English / Traditional Chinese) |
| [`BACKTEST_GUIDE.md`](BACKTEST_GUIDE.md) | Backtest manual: parameter meanings, data needs, common errors |
| [`docs/development/fund_analyzer_project_overview.md`](docs/development/fund_analyzer_project_overview.md) | Project overview, plan and current status (hand-off document) |
| [`docs/development/v24_acceptance_matrix.md`](docs/development/v24_acceptance_matrix.md) | Stage 0/A/B/C/D/E acceptance matrix with per-item evidence |
| [`docs/development/v24_evidence/`](docs/development/v24_evidence/) | Acceptance evidence for every batch: V2.4 Stage A–E (`A-*.md`…`E-*.md`, screenshots) and Stage F (`F1-1.md`…`F7.md`, `F4/`–`F7/` screenshots, exported reports) |
| [`docs/development/backtest_auto_backfill.md`](docs/development/backtest_auto_backfill.md) | Pre-run and gap-driven backfill: rules, messages, copy-database evidence, limits |
| [`docs/development/backtest_data_coverage_fixes.md`](docs/development/backtest_data_coverage_fixes.md) | Benchmark message, pre-run coverage check and anomaly summary fixes |
| [`docs/development/stageE_coverage.md`](docs/development/stageE_coverage.md) | Per-module coverage with missing line numbers (Stage E, 2026-11-21) |
| [`docs/development/stageE_bt_matrix.md`](docs/development/stageE_bt_matrix.md) | BT-01…BT-14 backtest evidence matrix |
| [`docs/development/release_manifest_v2.4.0.md`](docs/development/release_manifest_v2.4.0.md) | Tag/commit, test environment, coverage, artefact verification |
| [`docs/development/backlog.md`](docs/development/backlog.md) | Non-blocking notes for the next developer |
| [`docs/development/qdii_d1_holdings.md`](docs/development/qdii_d1_holdings.md) | QDII-D1: same-quarter holdings revisions, disclosure dates, scope, asset mappings |
| [`docs/development/qdii_d2_data_quality.md`](docs/development/qdii_d2_data_quality.md) | QDII-D2: data-quality checks and their reason codes |
| [`docs/development/qdii_d3_quality_policy.md`](docs/development/qdii_d3_quality_policy.md) | QDII-D3: quality policy, grades and blocking reasons |
| [`docs/development/qdii_d4_evaluation.md`](docs/development/qdii_d4_evaluation.md) | QDII-D4: accuracy evaluation against the published NAV |
| [`docs/development/qdii_d5_asset_classes.md`](docs/development/qdii_d5_asset_classes.md) | QDII-D5: asset-class policy and return-calculator selection |
| [`docs/development/monitor_m2_market_data.md`](docs/development/monitor_m2_market_data.md) | Monitor-M2: market data, quotes and provider health |
| [`docs/development/monitor_m3_fx_contribution.md`](docs/development/monitor_m3_fx_contribution.md) | Monitor-M3: FX contribution and coverage |
| [`docs/development/monitor_m4_gui.md`](docs/development/monitor_m4_gui.md) | Monitor-M4: the post-market monitor window |
| [`docs/development/monitor_m5_snapshot_evaluation.md`](docs/development/monitor_m5_snapshot_evaluation.md) | Monitor-M5: snapshot store and historical evaluation |
| [`docs/development/monitor_m6_multi_market.md`](docs/development/monitor_m6_multi_market.md) | Monitor-M6: eight market profiles, provider gating, per-market FX |
| [`docs/development/23_5_session.md`](docs/development/23_5_session.md) | 23/5: `OVERNIGHT`/`PAUSE` states, the trade-date rule, 2027 calendar |
| [`docs/development/23_5_qdii.md`](docs/development/23_5_qdii.md) | 23/5: QDII `awaiting-close`, bar finality, `end` trimming, untimed rows |
| [`docs/development/23_5_gate.md`](docs/development/23_5_gate.md) | 23/5: refresh gate, freshness and closed-market stale data |
| [`docs/development/23_5_monitor.md`](docs/development/23_5_monitor.md) | 23/5: overnight quote capability gap, Alpaca hand-off, snapshot scoring rules |
| [`docs/development/23_5_alpaca.md`](docs/development/23_5_alpaca.md) | 23/5: opt-in Alpaca BOATS provider, endpoints, credential precedence |
| [`docs/development/23_5_go_live_checklist.md`](docs/development/23_5_go_live_checklist.md) | Go-live calibration: when to run the probes, pass/fail table, rollback level |
| [`docs/development/23_5_readonly.md`](docs/development/23_5_readonly.md) | Read-only contract for stored estimates (`mode=ro`, no implicit migration) |
| [`docs/development/qdii_monitor_e2e_acceptance.md`](docs/development/qdii_monitor_e2e_acceptance.md) | End-to-end acceptance matrix for the QDII and monitor scenarios |
| [`docs/development/database_safety.md`](docs/development/database_safety.md) | Production-database guard, read-only rules and the schema-12 upgrade |
| [`docs/development/test_runner.md`](docs/development/test_runner.md) | Parallel test runner, parity rules and the GUI serialisation requirement |
| [`docs/development/data_freshness.md`](docs/development/data_freshness.md) | Phase H: freshness states and policy, refresh gate/store, provider chain, CLI and GUI report |
| [`docs/development/incident_20261129_production_db_write.md`](docs/development/incident_20261129_production_db_write.md) | Incident record: an accidental write to the production database |
| [`docs/guides/usage.md`](docs/guides/usage.md) | Entry point: GUI walkthrough and full CLI reference |
| [`docs/guides/qdii_usage.md`](docs/guides/qdii_usage.md) | QDII usage: holdings revisions, data quality, quality policy, accuracy evaluation, asset classes |
| [`docs/guides/monitor_usage.md`](docs/guides/monitor_usage.md) | Post-market monitor usage: sessions, quotes, FX contribution, snapshots |
| [`docs/guides/troubleshooting.md`](docs/guides/troubleshooting.md) | Failure symptoms, log files and fixes |
| [`docs/technical_specification/V2/`](docs/technical_specification/V2/) | Specifications: roadmap, database schema, testing, FX pipeline, backtest engine, GUI integration |
| [`docs/guides/document_index.md`](docs/guides/document_index.md) | Index of every document and evidence file under `docs/` |

The full backtest design (fingerprint content, execution rules, metric
definitions) is in `10_v232_backtest_engine.md`; the GUI contract is
`11_v24_gui_integration.md`; database rules are `04_database_schema.md`.

## Disclaimer

This tool is for **educational and research purposes only**. Data is fetched from
public sources (Eastmoney via AKShare, Sina, Yahoo Finance) and may be delayed or
inaccurate. Nothing here constitutes investment advice.

## Credits

- Data: [AKShare](https://github.com/akfamily/akshare) / 天天基金网 / [yfinance](https://github.com/ranaroussi/yfinance)
- Charts: [Plotly](https://plotly.com/python/)
- GUI: Tkinter / pywebview
- Much of the implementation was written with AI assistance (DeepSeek models)

## License

This project is dual-licensed:

- **Open source — [GNU AGPL-3.0-or-later](./LICENSE).** You may use, modify and
  distribute it, provided derivative works are released under the same licence
  and, if you run a modified version as a network service, its source is offered
  to users. This blocks closed-source redistribution and includes an express
  patent grant.
- **Commercial licence.** For closed-source use, embedding in a proprietary
  product, or any terms incompatible with the AGPL, a separate commercial
  licence is available from the copyright holder.

Trademarks and branding are **not** covered by either licence; see
[`TRADEMARK.md`](TRADEMARK.md). External contributions require agreement to
[`CLA.md`](CLA.md); see [`CONTRIBUTING.md`](CONTRIBUTING.md).

Releases published before 2026-12-04 were distributed under the MIT licence and
remain available under those terms.

This tool is not investment advice; see [Disclaimer](#disclaimer).
