<div align="right">
  <strong>English</strong> · <a href="CODE_GUIDE.md">繁體中文</a>
</div>

# fund_analyzer Code Guide

> This document is for whoever is picking up this repo for the first time, or is about to add a feature. Its goal is to explain **how the blocks relate, how data flows, the reasoning behind each decision point, and which technologies and libraries are used** — not to walk through the code line by line.
>
> Maintenance conventions (see `CONTRIBUTING.md`): user-facing strings and documentation are in Traditional Chinese; code comments may be in English; new files must carry the AGPL header.

---

## 1. What This Project Is and the Four Iron Rules

**In one sentence**: a desktop tool for "fund analysis + QDII NAV estimation + strategy backtesting + after-market information". The front end is a single-window **Tkinter** app, the data layer is a **single SQLite file**, and all core computation is pure Python (pandas / numpy). Reading history needs no network connection at all.

**The four iron rules (memorise these before reading the code — they explain why many places look like they take a detour)**:

| Rule | Meaning | How it shows up in the code |
|---|---|---|
| 1. The GUI does no finance | The window only collects input and displays results | Everything in `fa/gui/` calls the core through `fa/application/`; any summing inside the GUI is presentation only |
| 2. Backtests never use the wall clock | Backtest results must be replayable | `fa/backtesting/engine.py` does not import `datetime.now()`; all time is determined by `session_dates` and the lag parameters |
| 3. Never renormalise uncovered weights | When coverage is insufficient, the uncovered part is a **gap**, not weight that can be redistributed | `coverage_ratio` and `uncovered` in `fa/analysis/valuation/portfolio_valuation.py` are always reported separately |
| 4. History is immutable | Prices/NAVs already persisted can only be corrected by a new revision, never overwritten in place | `market_prices`/`fx_rates` go through revision tables; the display path (reads) never writes; research databases are always read-only |

---

## 2. Entry Points and the Startup Chain

```
Windows shortcut / command line
        │
        ├─ fund_analyzer.py            # CLI shim with no GUI
        │     from fa import main      # lazy export from fa/__init__.py
        │     → fa/cli.py:main()
        │
        └─ fund_analyzer_gui.py        # GUI entry point (.pyw runs under pythonw)
              → fa/gui/launcher.py:main()
                   ├─ faulthandler redirected to gui_debug.log / fatal.log
                   ├─ fa.utils.logger.setup_logging()
                   ├─ tk.Tk()
                   ├─ fa.gui.app.FundAnalyzerGUI(root)   # main window
                   └─ root.mainloop()
```

- **Why `fa/__init__.py` is lazy**: it uses the PEP 562 module `__getattr__` with an `_EXPORTS` mapping table. `from fa import main` loads only `fa.cli` and does not pull in `akshare`/`yfinance`/`requests` — both GUI startup and CLI cold start rely on this design to stay in the second range.
- **Division of labour in the GUI**:
  - `fa/gui/app.py`: the main window `FundAnalyzerGUI`, responsible for menus, the status bar, task dispatch, and "writing results back".
  - `fa/gui/navigation.py`: `AREA_TITLES` (four tabs: analysis / estimation / backtest / reports) and `WindowRegistry` (management of open windows).
  - `fa/gui/worker.py`: `WorkerBridge` hands long-running work to a `ThreadPoolExecutor`, `ProgressReporter` posts progress back to the main thread; results are handled centrally by `_on_worker_result` in `app.py`.
  - Each `*_window.py`: does only UI and calls into the application layer.
- **CLI**: `fa/cli.py` builds subcommands with `argparse` and emits text/CSV; it imports nothing from `fa.gui` (the headless contract).

---

## 3. Layered Architecture and Dependency Direction

```
┌──────────────────────────────────────────────────────────────────────┐
│ Interface layer  fa/gui/ (Tkinter windows)   fa/cli.py (argparse)    │
└──────────────────────────────┬───────────────────────────────────────┘
                               │
┌──────────────────────────────▼───────────────────────────────────────┐
│ Application layer  fa/application/                                   │
│   estimation / backtesting / reporting / strategies /                │
│   data_backfill / evaluation / experiments / validation /            │
│   research_reports / freshness_report / portfolio …                  │
└──────────┬───────────────────────┬───────────────────────┬───────────┘
           │                       │                       │
┌─────────▼──────────┐  ┌─────────▼──────────┐  ┌─────────▼──────────┐
│    fa/analysis/    │  │   fa/backtesting   │  │   fa/reporting/    │
│ Analysis / metrics │  │  Backtest engine   │  │  Reports / charts  │
└─────────┬──────────┘  └─────────┬──────────┘  └─────────┬──────────┘
           │                       │                       │
┌──────────▼───────────────────────▼───────────────────────▼───────────┐
│ Data layer  fa/data/ (providers → *_provider → pipeline → DB)        │
│             fa/models/ (data-contract dataclasses)                   │
└──────────────────────────────┬───────────────────────────────────────┘
                               │
┌──────────────────────────────▼───────────────────────────────────────┐
│ Storage layer  SQLite (fa/data/database/) + output/ files (HTML/CSV) │
└──────────────────────────────────────────────────────────────────────┘
```

**There is only one dependency direction**: upper layers may call lower layers; lower layers **must not** call back into the GUI/application. Core computation (`fa/analysis`, `fa/backtesting`) depends only on `fa/models`, the read interfaces in `fa/data`, and pandas/numpy, so that it can be reused by tests and the CLI.

**Small pieces shared across layers**:
- `fa/errors.py`: the `FundAnalyzerError` family, the root of every business error.
- `fa/config/`: configuration (`DEFAULT_CONFIG`, `merge_config`, `user_config`).
- `fa/utils/`: logging, caching, date/trading-calendar, network timeout helpers.
- `fa/pipeline.py`: a file-path-only "one-click analysis" orchestrator (it depends neither on the GUI nor on the DB; optional).

---

## 4. Directory and Package Responsibilities

### 4.1 Repository root

| Path | Responsibility |
|---|---|
| `fund_analyzer.py` | CLI entry-point shim (13 lines) |
| `fund_analyzer_gui.py` | GUI entry-point shim (redirects pythonw's stderr to a log) |
| `fa/` | All business code (see below) |
| `tests/` | pytest tests (204 files, ~2,979 tests) |
| `docs/` | Documentation (`architecture/`, `development/`, `operations/`…) |
| `output/` | Artifacts of each analysis/report (`<fund code>/…`, `research/`, `validation/`) |
| `data/` | Main SQLite database, cache, backups |
| `config/` | Holds **backtest example configs only** (`config/backtests/*.json`); the real defaults live in `fa/config/` |
| `scripts/` | One-off maintenance/probe scripts |
| `README.md` / `README_DETAILED.md` | Short overview and full reference (more about "how to use" than this document) |
| `CONTRIBUTING.md` | Development conventions (comment language, AGPL header, how to run tests) |

### 4.2 `fa/` subpackages

| Package | Count | Responsibility |
|---|---|---|
| `fa/analysis/` | 28 | Single-fund analysis: `technical.py` (SMA/BOLL/RSI/MACD), `risk.py` (Sharpe/Sortino/Calmar/IR/TE/MDD/AUM), `benchmark.py` (excess return), `returns/` (asset return calculators: equity/fund/fixed_income/commodity…), `valuation/` (`portfolio_valuation.py` for portfolio weighting and Shapley attribution), `nav_estimator.py` (the QDII T+1 estimation main flow), `event_review.py`/`event_attribution.py` (event review and attribution), `news_report.py` (sector news report), etc. |
| `fa/application/` | 15 | Application services: `estimation` (estimation orchestration), `backtesting` (backtest orchestration), `reporting` (report assembly), `strategies` (strategy specs), `data_backfill` (data backfill), `evaluation` (strategy evaluation/benchmarks), `experiments` (research experiment registry), `validation` (walk-forward statistical validation), `research_reports` (research report HTML), `freshness_report` (data freshness report) |
| `fa/backtesting/` | 11 | `engine.py` (event-driven backtest core), `models.py` (Bar/Trade/OrderSpec and other models), `costs.py` (cost model), `runner.py` (batch execution), `data_access.py` (read layer dedicated to backtesting), `strategy*.py` (strategy implementations), `metrics.py`, etc. |
| `fa/data/` | 50 | Fetching and persistence: `providers.py` (provider registry/chain/health), `nav.py`/`holdings.py`/`aum.py`/`benchmark.py` (akshare), `market.py` (yfinance, isolated in a subprocess), `fx_provider.py`/`price_provider.py`/`qdii_market.py`/`alpaca_provider.py` (HTTP), `deepseek.py` (LLM calls for news), `price_pipeline.py`/`fx_pipeline.py` (fetch → normalise → persist), `market_refresh.py` (after-market monitoring orchestration), `price_canonical.py` (price normalisation/revision decisions), `freshness.py` (freshness state machine), `refresh_gate.py` (ask before fetching), `estimation_storage.py` (persisting estimation results), `database/` (`schema.py`/`connection.py`/`repository.py`/`guard.py`, plus access to the 33 tables) |
| `fa/gui/` | 23 | Tkinter interface (see §2) |
| `fa/market/` | 5 | Market profiles for after-market monitoring (trading sessions, pre-/post-market and overnight windows for US/HK/JP) |
| `fa/models/` | 7 | Data contracts: `market_data.py` (Bar/Quote, UTC by contract), `fund.py`, `holding.py` and other dataclasses |
| `fa/reporting/` | 15 | HTML/charts: `*.html` report generators, `research_*.py` (research reports, SVG, charts), `backtest_report.py`, `estimation_report.py`, `evaluation_report.py`, `run_comparison.py` |
| `fa/utils/` | 16 | `logger.py`, `cache.py`, `net.py`, `calendars/` (per-exchange trading calendars), `formatting`, `date_utils`, etc. |
| `fa/viz/` | 5 | plotly charts for fund analysis (trend/holdings/technical/risk_metrics/excess_return + the master report) |
| `fa/config/` | 2 | `__init__.py` (`DEFAULT_CONFIG`, constants, `merge_config`), `user_config.py` (the user JSON in `%APPDATA%\FundAnalyzer`) |

---

## 5. End-to-End Main Paths (Sequences)

### 5.1 Single-fund analysis (`fa/pipeline.py`)

```
analyze_fund(fund_code, base_output="output", cfg=None, show=False, use_cache=True)
  ├─ merge_config(cfg)                       # defaults + user overrides
  ├─ mkdir output/<code>/                    # not cleared (otherwise the holdings cache would be deleted)
  ├─ summary = {fund_code, output_dir, generated_at, success, error}
  ├─ fetch_aum(code)                         # akshare, total AUM
  ├─ fetch_nav(code, cfg)                    # akshare, daily NAV → CSV/SQLite
  ├─ fetch_holdings(code, cfg)               # top-ten holdings → holdings snapshot
  ├─ compute_technical(nav_df, cfg)          # technical indicators
  ├─ compute_risk_metrics(nav_df, cfg)       # risk metrics
  ├─ plot_* / generate_master_report         # charts + HTML
  └─ summary.json → _prune_stale_outputs()   # clean up stale files at the end
```

- If `end_date` is later than the last data date, it records `end_date_clamped`/`data_last_date` and truncates (without raising).
- When NAV cannot be fetched it does **not** raise; it writes `success=False` + `error` into `summary.json` and returns, which makes batches over many funds easy.
- `_open_repository()` returns `None` when `store_db=False` or the connection fails, degrading the whole flow to "write files only, no DB".

### 5.2 QDII NAV estimation (`fa/analysis/nav_estimator.py`)

```
estimate_qdii_nav(code, save_dir, cfg, as_of, target_nav_date, use_cache, write, repository, strict_pit)
  ├─ 1. fetch the official T-day NAV (base) and the latest holdings
  ├─ 2. _market_data(...) → T+1 close/after-hours prices for overseas assets
  │       ├─ _db_prices(...)            # prefer the PIT database (daily inventory)
  │       └─ providers (yfinance / akshare / qdii_market / alpaca)
  ├─ 3. build_assets(...)               # holdings → asset list (with weights, currencies)
  ├─ 4. _resolve_fx(...)                # FX (local → fund currency); mark uncovered when missing
  ├─ 5. for each asset: calculate_asset() → individual return
  ├─ 6. value_portfolio()               # weight-weighted → portfolio return R, coverage_ratio, uncovered
  ├─ 7. estimated_nav = base_nav * (1 + R)   # no renormalisation; low coverage is marked partial
  ├─ 8. assess_qdii_quality()           # MAE/RMSE/bias; refuses to claim accuracy below 20 samples
  ├─ 9. write=True: (a) write output files (b) if a repository is given → persist
  └─ 10. return dict (estimation, quality, runtime, trace)
```

- **The T+1 gap** is the reason this module exists: the T-day NAV of an A-share fund reflects the T-day (Asian) close, but the T-day close of US/European assets has not happened yet, so "T-day after-hours/overnight" data must be extrapolated.
- **Attribution** uses Shapley: it separates the "local market contribution" from the "FX contribution"; `portfolio_valuation.renormalised_error()` verifies that the identity is not broken by weight renormalisation.
- **If coverage is short, say so**: `coverage_ratio` and `uncovered` are always reported together; the official NAV is used only for **ex-post** comparison and never overwrites the estimate.
- **Persistence**: `persist_estimate()` in `fa/data/estimation_storage.py` writes `estimation_runs`/`estimation_inputs`/`estimation_results` (append-only), and `write_inputs_snapshot()` stores the input snapshot of that run so results are reproducible.

### 5.3 Strategy backtesting (`fa/backtesting/`)

```
application/backtesting.py (orchestration)
  → backtesting/runner.py: builds an engine per run
  → backtesting/engine.py:
       for session in session_dates:
           decide(session)      # decide using close + decision_lag data
           execute(this_session) # the next session fills at close (T+1)
           mark_to_market(...)  # one equity point per session
  → persistence: strategy_backtest_runs / metrics / trades / equity / rebalances / orders
  → report: fa/reporting/backtest_report.py
```

- **PIT (point-in-time)**: a decision may only see data that was "available at the time"; `data_access.py` is the only read entry point, and a test greps to confirm that the engine never touches the DB directly.
- **The cost model** lives in `costs.py`: commission, slippage, and taxes are recorded separately; `Trade.price_local` is still the market price and slippage is a cost field, which avoids charging twice.
- **Data gaps**: when the fill price or FX is missing, the order is skipped and an anomaly recorded — **neighbouring prices are not used to fill in**.
- **adj_close** is treated as total return (dividends are not paid again); only with raw close are dividends paid on ex-date, quantities adjusted on splits, and one `raw-price-fallback` recorded for that ticker (so the report can explain the data downgrade).
- **Fingerprint deduplication**: a `run` computed from the same strategy/parameters/data slice has a fingerprint, so a rerun maps to the same record.

### 5.4 Sector news (`fa/analysis/news_report.py` + `fa/application/reporting.py`)

```
news_report (application)
  ├─ 1. build the query (sector keywords)
  ├─ 2. fa/data/deepseek.py calls the LLM (bring your own API key; offline mode without one)
  ├─ 3. anti-hallucination post-processing (enforced in code, not by prompting):
  │       ├─ URL allow-list: only URLs actually returned by the provider
  │       ├─ citations must resolve; unresolvable citations are dropped entirely
  │       └─ claims without evidence are marked no_evidence
  ├─ 4. produce output/<code>/<code>_news_report.html
  └─ 5. persist news_searches / news_reports (rerunnable, traceable)
```

### 5.5 Event review (`fa/analysis/event_review.py` + `event_attribution.py`)

- **Trigger**: the single-day `z = (r - mean) / std` is computed against the "rolling volatility of the past 30 trading days" and triggered at `z ≥ 2.2`; rolling rather than full-period so that it adapts to different volatility regimes.
- **Look-ahead prevention**: when computing the rolling σ the current day is **deliberately excluded** (the previous 30 bars); otherwise a big drop today would push its own z value down.
- **Three-day catch-up**: when no single day triggers but the "three-day cumulative" deviates a lot (and `total != 0`), one more event is added, specifically to catch slow bleeds.
- **severity**: `|cum| * log(1+days) * max(0.5, σ_seg/σ_global)`, used only for **ranking and quotas**, not statistical significance.
- **Attribution**: events are attributed to sector/style/individual stock and explained by the LLM; it likewise has a parsing state machine and retry rules.

### 5.6 After-market monitoring (`fa/data/market_refresh.py` + `fa/market/`)

- Goal: fetch US/HK/JP quotes after the close and estimate the QDII NAV for the day.
- The 8 market profiles in `fa/market/` define trading sessions, pre-/post-market windows, and the overnight window.
- **Overnight window**: the Nasdaq overnight session (21:00–04:00 US Eastern) is controlled by `US_OVERNIGHT_FROM` (default `2026-12-06T21:00:00`); before that moment the old logic applies.
- **If the calendar is uncertain, say it is uncertain**: when the US calendar for 2028+ is not included, the state is marked `blocked`/`UNKNOWN` instead of guessing.
- Snapshots are written to a **separate** `data/cache/monitor_snapshots.db` and never pollute the main database.

### 5.7 Data freshness and the refresh gate (`fa/data/freshness.py` + `refresh_gate.py`)

- **7 states**: whether data is usable, whether it is stale, whether it needs a refill, whether it is blocked…, mapped to a 40-row policy table.
- **The order of `decide()` is the contract**: first ask whether to fetch (gate) → fetch → validate → persist. Read the docstring and tests in `refresh_gate.py` before changing the order.
- Caching has two layers: CSV mtime (`utils/cache.py`, `CACHE_TTL_DAYS=7`) and SQLite PIT revisions.

---

## 6. Database Layer (`fa/data/database/`)

- **Single file**: the default is `data/database/fund_analyzer.db` (production database); `output/fund_analyzer.db` is the test/working database; `data/cache/monitor_snapshots.db` holds monitoring snapshots.
- **schema version = 14**: `schema.py:17 SCHEMA_VERSION = 14`. The version is recorded in the `schema_version` table (`MAX(version)`), **not** in SQLite's `PRAGMA user_version`.
- **Migrations are append-only**: `MIGRATION_001`…`MIGRATION_014` are registered in `MIGRATIONS` in order; to change a table, add `MIGRATION_015`, never edit the old ones. The `_COLUMNS` list of an old migration (`MIGRATION_COLUMNS`) guarantees that "one schema version has a fixed column set".
- **Connections**: `connection.py::connect(read_only=...)` creates a connection; `initialise()` applies migrations and **takes a backup first, automatically**.
- **Production-database guard**: `guard.py::ProductionDatabaseError` — any call that writes to the production database must pass `allow_production=True` explicitly, so that tests or research flows cannot write to it by accident (an accidental write happened on 2026-11-29, which is why this gate was added).
- **The 33 tables** fall roughly into five groups:
  1. Market data: `funds`, `assets`, `holdings_snapshots`, `holdings`, `market_prices`, `fx_rates`, `benchmark` and related.
  2. Estimation: `estimation_runs`, `estimation_inputs`, `estimation_results`, `official_nav`.
  3. Revisions: `price_revisions`, `fx_revisions`, `holdings_snapshot_revisions` (append-only correction trails).
  4. Strategy/research: `strategy_definitions`, `strategy_versions`, `strategy_backtest_runs`, `strategy_metrics`, `strategy_trades`, `strategy_equity`, `strategy_rebalances`, `strategy_orders`, `strategy_quality`, `research_experiment*`, `validation_studies`/`folds`/`trials`.
  5. Operations: `asset_symbol_mappings`, `refresh_items`, `provider_health`, `news_searches`, `news_reports`.
- **`repository.py` (3,500+ lines)** is the only SQL entry point: `save_prices`/`save_fx`/`save_estimation`/`save_official_nav`/`load_*`. For a new table, always add a migration first, then a repository method; never assemble SQL in the business layer.

---

## 7. Third-Party Technologies and Libraries

| Library | Where it is used | Notes |
|---|---|---|
| **akshare** (`>=1.18.88,<1.19.0`) | Fund NAV, top-ten holdings, AUM, some benchmarks | Minor versions change the API, so the **upper bound is pinned**; failures go through error classification rather than retries |
| **yfinance** (`0.2.40–1.0`) | US/HK/JP quotes, overseas ETFs | Actually runs in a **subprocess**, `fa/data/yf_helper.py`, so yfinance's curl_cffi/logging cannot pollute the main process |
| **requests** | FX, price providers, QDII markets, Alpaca, DeepSeek | Socket timeouts are configured centrally in `fa/utils/net.py`; there is **no** generic retry framework (deliberately: failure classification matters more than blind retries) |
| **pandas / numpy** | All computation | Prices use `float`/`np.float64`; do not mix in Decimal |
| **plotly** (`5.18–7`) | Interactive charts in `fa/viz/` | Reports embed inline HTML; no server is started |
| **sqlite3** (stdlib) | All persistence | Single writer; reads default to `read_only=True` |
| **tkinter** (stdlib) | GUI | PySide6 is not used; `gui/formatting.py` hard-codes colour codes to keep the formatting path free of Tkinter dependencies |
| **opencc** (optional) | Traditional/Simplified conversion | Imported only when explicitly needed |
| **DeepSeek API** (HTTP) | Sector news, event attribution explanations | The key is user-supplied; there is an offline mode without one |
| **pytest / pytest-cov** | Tests | `pytest.ini` collects `tests/` only; GUI tests need `--serial-modules` |

---

## 8. File Responsibility Cheat Sheet (the usual questions)

| Looking for… | See this |
|---|---|
| All default parameters and constants | `fa/config/__init__.py` (`DEFAULT_CONFIG`, `STALE_SESSIONS_*`, `PRICE_*`, `FX_*`, `US_OVERNIGHT_FROM`) |
| Your own settings/API key | `fa/config/user_config.py` + `%APPDATA%\FundAnalyzer` |
| The "one-click analysis" flow | `fa/pipeline.py::analyze_fund` |
| QDII estimation main logic | `fa/analysis/nav_estimator.py::estimate_qdii_nav` |
| How asset returns are computed | `fa/analysis/returns/`; for portfolio weighting see `fa/analysis/valuation/portfolio_valuation.py` |
| The backtest event loop | `fa/backtesting/engine.py` (the module docstring is the contract) |
| Data a backtest may read | `fa/backtesting/data_access.py` |
| Costs/slippage | `fa/backtesting/costs.py` |
| Price persistence and revisions | `fa/data/price_pipeline.py` + `price_canonical.py` |
| FX persistence | `fa/data/fx_pipeline.py` + `fx_quote.py` |
| After-market monitoring | `fa/data/market_refresh.py` + `fa/market/` |
| Data freshness / whether to fetch | `fa/data/freshness.py` + `fa/data/refresh_gate.py` |
| All SQL | `fa/data/database/repository.py` |
| Table structure / adding a column | `fa/data/database/schema.py` (add a migration) |
| Report HTML | `fa/reporting/*_report.py`; for research reports see `research_*.py` |
| GUI task dispatch | `fa/gui/worker.py` + `fa/gui/app.py` |
| Trading calendars | `fa/utils/calendars/` (one per exchange) |

---

## 9. Adding a Feature: What to Touch

| Requirement | Approach |
|---|---|
| Add a technical indicator | `fa/analysis/technical.py` (computation) → `fa/viz/` (chart) → `fa/reporting/` (report text) → test `tests/test_technical*` |
| Add a risk metric | `fa/analysis/risk.py` → report → test |
| Add a return calculator for an asset class | `fa/analysis/returns/` (implement the existing calculator interface) → register in `get_calculator` → test |
| Add a data source | new provider in `fa/data/` → register in `providers.py::providers_for` → `provider_health` records it → if persistence is needed, go through pipeline + repository |
| Add a table/column | add `MIGRATION_015` in `schema.py` (append to `MIGRATIONS`) → add methods in `repository.py` → test `test_migration_015` |
| Add a strategy | `fa/backtesting/strategy*.py` or `StrategySpec` in `application/strategies.py` → register in the runner → backtest report |
| Add research-grade validation | `fa/application/validation.py` (walk-forward / bootstrap / permutation all live here) |
| Add a GUI tab/window | `fa/gui/navigation.py::AREA_TITLES` + a new `*_window.py` + dispatch in `app.py`; long-running work must go through `worker.py` |
| Add a CLI subcommand | `fa/cli.py`; keep it headless (no `fa.gui` imports) |

---

## 10. Common Commands and Tests

```bash
# run all tests (about 2,979; ~23 minutes serially)
python -m pytest

# parallel (much faster; GUI modules must run serially)
python -m pytest -n 8 --serial-modules ...

# run a single area
python -m pytest tests/test_price_pit.py tests/test_qdii.py

# coverage
python -m pytest --cov=fa --cov-report=term-missing
```

- Test data lives in the `tests/` fixtures and under `_tmp`; **never** point it at the production database.
- Any change involving the DB schema must add the matching `test_migration_00X`.
- To confirm architectural constraints such as "the engine does not touch the DB", look at the `grep` assertions in the corresponding tests (for example `test_backtest_engine.py` checks that `engine.py` contains no DB call other than `load_prices`).

---

## 11. Known Limitations (do not read these as bugs)

1. **QDII coverage is inherently limited**: about 46% of funds can only reach partial; uncovered weights are never filled in.
2. **Backtest samples are small**: the current walk-forward OOS slice has only 19 points, all `insufficient_sample` — the engine is correct, the data history is simply too short.
3. **Calendars for 2028+ are not included**: the US calendar only goes to 2027; after that, after-market monitoring marks UNKNOWN.
4. **Intraday overnight quotes need Alpaca**: opt-in, bring your own key; without a key only post-close estimation is done.
5. **Writes to the production database are guarded**: research/test flows are read-only by default, deliberately.
6. **The schema docs have historical leftovers**: `docs/development/data_freshness.md` once said schema 12 (outdated; the correct value is 14).
