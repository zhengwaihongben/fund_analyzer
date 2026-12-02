# -*- coding: utf-8 -*-
"""SQLite schema for the V2 data layer.

Migrations are **append-only**: every entry in :data:`MIGRATIONS` is a
``(version, sql)`` pair applied in order, and a shipped entry is never edited.
That is what lets an existing user database upgrade safely instead of being
rebuilt (see docs/technical_specification/V2/04_database_schema.md).

Some migrations cannot be expressed as plain SQL: SQLite has no
``ADD COLUMN IF NOT EXISTS``, so adding a column to an existing table needs an
introspection step first.  Those steps live in :data:`MIGRATION_COLUMNS` and
run inside the same transaction as the SQL body.
"""
from __future__ import annotations

#: Current schema version, i.e. the highest applied migration.
SCHEMA_VERSION = 14

MIGRATION_001 = """
CREATE TABLE IF NOT EXISTS funds (
    fund_code   TEXT PRIMARY KEY,
    name        TEXT,
    fund_type   TEXT,
    is_qdii     INTEGER,
    source      TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS assets (
    asset_id    TEXT PRIMARY KEY,
    ticker      TEXT,
    name        TEXT,
    asset_type  TEXT NOT NULL,
    market      TEXT,
    currency    TEXT,
    exchange    TEXT,
    created_at  TEXT
);

CREATE TABLE IF NOT EXISTS holdings_snapshots (
    snapshot_id              TEXT PRIMARY KEY,
    fund_code                TEXT NOT NULL REFERENCES funds(fund_code),
    quarter                  TEXT NOT NULL,
    holding_date             TEXT NOT NULL,
    disclosure_date          TEXT NOT NULL,
    disclosure_date_estimated INTEGER NOT NULL DEFAULT 0,
    source                   TEXT,
    created_at               TEXT NOT NULL,
    UNIQUE (fund_code, quarter)
);

CREATE TABLE IF NOT EXISTS holdings (
    snapshot_id TEXT NOT NULL REFERENCES holdings_snapshots(snapshot_id) ON DELETE CASCADE,
    asset_id    TEXT NOT NULL REFERENCES assets(asset_id),
    weight      REAL NOT NULL,
    PRIMARY KEY (snapshot_id, asset_id)
);

CREATE TABLE IF NOT EXISTS market_prices (
    ticker          TEXT NOT NULL,
    price_date      TEXT NOT NULL,
    price_type      TEXT NOT NULL DEFAULT 'adjusted_close',
    close           REAL NOT NULL,
    adj_close       REAL,
    price_timestamp TEXT,
    retrieved_at    TEXT,
    market          TEXT,
    currency        TEXT,
    source          TEXT,
    PRIMARY KEY (ticker, price_date, price_type)
);

CREATE TABLE IF NOT EXISTS fx_rates (
    currency     TEXT NOT NULL,
    rate_date    TEXT NOT NULL,
    rate         REAL NOT NULL,
    source       TEXT,
    retrieved_at TEXT,
    PRIMARY KEY (currency, rate_date)
);

CREATE TABLE IF NOT EXISTS official_nav (
    fund_code TEXT NOT NULL,
    nav_date  TEXT NOT NULL,
    nav       REAL NOT NULL,
    source    TEXT,
    PRIMARY KEY (fund_code, nav_date)
);

CREATE TABLE IF NOT EXISTS estimation_runs (
    run_id                TEXT PRIMARY KEY,
    fund_code             TEXT NOT NULL REFERENCES funds(fund_code),
    mode                  TEXT NOT NULL DEFAULT 'qdii',
    model_version         TEXT NOT NULL,
    trade_date            TEXT NOT NULL,
    target_nav_date       TEXT NOT NULL,
    base_nav_date         TEXT,
    as_of                 TEXT,
    created_at            TEXT NOT NULL,
    holdings_snapshot_id  TEXT REFERENCES holdings_snapshots(snapshot_id),
    look_ahead_safe       INTEGER NOT NULL DEFAULT 1,
    timezone              TEXT,
    cutoff                TEXT,
    holdings_source       TEXT,
    holdings_quarter      TEXT
);

CREATE TABLE IF NOT EXISTS estimation_inputs (
    run_id       TEXT PRIMARY KEY REFERENCES estimation_runs(run_id) ON DELETE CASCADE,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS estimation_results (
    run_id              TEXT PRIMARY KEY REFERENCES estimation_runs(run_id) ON DELETE CASCADE,
    status              TEXT NOT NULL,
    base_nav            REAL,
    estimated_nav       REAL,
    estimated_return    REAL,
    coverage_ratio      REAL,
    uncovered_weight    REAL,
    local_contribution  REAL,
    fx_contribution     REAL,
    data_quality        TEXT,
    quality_score       REAL,
    message             TEXT,
    warnings_json       TEXT
);

CREATE TABLE IF NOT EXISTS backtest_results (
    run_id      TEXT NOT NULL REFERENCES estimation_runs(run_id) ON DELETE CASCADE,
    group_key   TEXT NOT NULL DEFAULT 'all',
    n           INTEGER NOT NULL,
    mae         REAL,
    rmse        REAL,
    mean_error  REAL,
    max_abs_error REAL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (run_id, group_key)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_fund_date
    ON holdings_snapshots (fund_code, holding_date);
CREATE INDEX IF NOT EXISTS idx_prices_ticker_date
    ON market_prices (ticker, price_date);
CREATE INDEX IF NOT EXISTS idx_fx_currency_date
    ON fx_rates (currency, rate_date);
CREATE INDEX IF NOT EXISTS idx_nav_fund_date
    ON official_nav (fund_code, nav_date);
CREATE INDEX IF NOT EXISTS idx_runs_fund_target
    ON estimation_runs (fund_code, target_nav_date);
"""

#: v2 — the V2.3.1 time model.  Columns are added by introspection (SQLite has
#: no ``ADD COLUMN IF NOT EXISTS``) inside the migration transaction; the SQL
#: body below back-fills them and creates the revision ledger.
MIGRATION_002_COLUMNS: dict[str, dict[str, str]] = {
    "market_prices": {
        "market_timestamp": "TEXT",
        "available_at": "TEXT",
        "availability_source": "TEXT NOT NULL DEFAULT 'unknown'",
        "availability_note": "TEXT",
        "fetched_at": "TEXT",
        "first_fetched_at": "TEXT",
        "dividend": "REAL",
        "split": "REAL",
    },
    "fx_rates": {
        "base_currency": "TEXT NOT NULL DEFAULT 'CNY'",
        "market_timestamp": "TEXT",
        "available_at": "TEXT",
        "availability_source": "TEXT NOT NULL DEFAULT 'unknown'",
        "availability_note": "TEXT",
        "fetched_at": "TEXT",
    },
    "estimation_runs": {
        "look_ahead_status": "TEXT NOT NULL DEFAULT 'unknown'",
    },
}

MIGRATION_002 = """
-- Legacy timestamps keep their value under the new names.  Rows written before
-- V2.3.1 never had an available_at, so they stay 'unknown' (excluded from PIT
-- queries but kept for audit) instead of being upgraded to a verified state.
UPDATE market_prices
   SET market_timestamp = price_timestamp
 WHERE market_timestamp IS NULL AND price_timestamp IS NOT NULL;

UPDATE market_prices
   SET fetched_at = retrieved_at
 WHERE fetched_at IS NULL AND retrieved_at IS NOT NULL;

UPDATE market_prices
   SET first_fetched_at = fetched_at
 WHERE first_fetched_at IS NULL AND fetched_at IS NOT NULL;

UPDATE fx_rates
   SET fetched_at = retrieved_at
 WHERE fetched_at IS NULL AND retrieved_at IS NOT NULL;

-- The boolean already lost the four-state information: safe = 1 cannot be
-- restored to 'verified-safe', so it becomes 'unknown'.  Only safe = 0 carries
-- information and becomes 'unsafe'.
UPDATE estimation_runs
   SET look_ahead_status = CASE WHEN look_ahead_safe = 0 THEN 'unsafe' ELSE 'unknown' END;

CREATE TABLE IF NOT EXISTS price_revisions (
    revision_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker              TEXT NOT NULL,
    price_date          TEXT NOT NULL,
    price_type          TEXT,
    close               REAL,
    adj_close           REAL,
    market_timestamp    TEXT,
    available_at        TEXT,
    availability_source TEXT,
    availability_note   TEXT,
    fetched_at          TEXT,
    first_fetched_at    TEXT,
    market              TEXT,
    currency            TEXT,
    source              TEXT,
    dividend            REAL,
    split               REAL,
    replaced_at         TEXT NOT NULL,
    reason              TEXT
);

CREATE INDEX IF NOT EXISTS idx_revisions_ticker_date
    ON price_revisions (ticker, price_date);
CREATE INDEX IF NOT EXISTS idx_prices_available_at
    ON market_prices (ticker, available_at);
CREATE INDEX IF NOT EXISTS idx_fx_available_at
    ON fx_rates (currency, available_at);
"""

#: v3 — the V2.3.1 Stage 2 FX revision ledger.  Purely additive: one table,
#: two indexes, no back-fill (``fx_rates`` is empty in every database this
#: project has produced) and no change to any existing column or index.
#: ``price_revisions`` is not reused because it keys on
#: ``(ticker, price_date, price_type)`` — an FX row would need a synthetic
#: ``FX:USD/CNY`` ticker, which the project bans elsewhere.
MIGRATION_003 = """
CREATE TABLE IF NOT EXISTS fx_revisions (
    revision_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    currency            TEXT NOT NULL,
    rate_date           TEXT NOT NULL,
    rate                REAL NOT NULL,
    base_currency       TEXT NOT NULL DEFAULT 'CNY',
    market_timestamp    TEXT,
    available_at        TEXT,
    availability_source TEXT NOT NULL DEFAULT 'unknown',
    source              TEXT,
    fetched_at          TEXT,
    replaced_at         TEXT NOT NULL,
    reason              TEXT
);

CREATE INDEX IF NOT EXISTS idx_fx_revisions_currency_date
    ON fx_revisions (currency, rate_date);
CREATE INDEX IF NOT EXISTS idx_fx_revisions_replaced_at
    ON fx_revisions (replaced_at);
"""

#: v4 — the V2.3.2 Stage D strategy-backtest tables.  Purely additive: four
#: tables plus one index, no change to any existing table, so the frozen-baseline
#: test pattern of Migrations 002/003 applies unchanged.  ``backtest_results``
#: keeps its estimation-validation meaning and is not reused.
MIGRATION_004 = """
CREATE TABLE IF NOT EXISTS strategy_backtest_runs (
    run_id             TEXT PRIMARY KEY,
    spec_id            TEXT NOT NULL,
    model_version      TEXT NOT NULL,
    start_date         TEXT NOT NULL,
    end_date           TEXT NOT NULL,
    base_currency      TEXT NOT NULL DEFAULT 'CNY',
    universe_json      TEXT NOT NULL,
    spec_json          TEXT NOT NULL,
    costs_json         TEXT NOT NULL,
    data_fingerprint   TEXT NOT NULL,
    look_ahead_status  TEXT NOT NULL DEFAULT 'unknown',
    created_at         TEXT NOT NULL,
    anomalies_json     TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS strategy_backtest_metrics (
    run_id             TEXT PRIMARY KEY REFERENCES strategy_backtest_runs(run_id) ON DELETE CASCADE,
    sessions           INTEGER NOT NULL,
    cagr               REAL,
    annualised_vol     REAL,
    sharpe             REAL,
    sortino            REAL,
    max_drawdown       REAL,
    calmar             REAL,
    turnover           REAL,
    hit_rate           REAL,
    exposure           REAL,
    cost_drag          REAL,
    trades             INTEGER NOT NULL,
    total_costs_base   REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS strategy_backtest_trades (
    run_id             TEXT NOT NULL REFERENCES strategy_backtest_runs(run_id) ON DELETE CASCADE,
    seq                INTEGER NOT NULL,
    session            TEXT NOT NULL,
    ticker             TEXT NOT NULL,
    side               TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    quantity           REAL NOT NULL,
    price_local        REAL NOT NULL,
    price_source       TEXT NOT NULL,
    fx_rate            REAL,
    fx_source          TEXT,
    gross_base         REAL NOT NULL,
    commission_base    REAL NOT NULL,
    slippage_base      REAL NOT NULL,
    fx_spread_base     REAL NOT NULL,
    net_base           REAL NOT NULL,
    reason             TEXT,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS strategy_backtest_equity (
    run_id             TEXT NOT NULL REFERENCES strategy_backtest_runs(run_id) ON DELETE CASCADE,
    session            TEXT NOT NULL,
    cash_base          REAL NOT NULL,
    holdings_base      REAL NOT NULL,
    total_base         REAL NOT NULL,
    exposure           REAL NOT NULL,
    benchmark_base     REAL,
    drawdown           REAL,
    PRIMARY KEY (run_id, session)
);

CREATE INDEX IF NOT EXISTS idx_bt_trades_session
    ON strategy_backtest_trades (run_id, session);
"""

#: F2 rebalance/trade diagnostics: two additive tables, no column of any
#: existing table is touched and nothing is back-filled (spec §4, F2-A05).
MIGRATION_005 = """
CREATE TABLE IF NOT EXISTS strategy_backtest_rebalances (
    run_id              TEXT NOT NULL REFERENCES strategy_backtest_runs(run_id) ON DELETE CASCADE,
    seq                 INTEGER NOT NULL,
    session             TEXT NOT NULL,
    execution_session   TEXT,
    status              TEXT NOT NULL,
    decision_instant    TEXT,
    equity_base         REAL,
    cash_base           REAL,
    drift               REAL,
    target_weights_json TEXT NOT NULL DEFAULT '{}',
    orders_attempted    INTEGER NOT NULL DEFAULT 0,
    orders_executed     INTEGER NOT NULL DEFAULT 0,
    orders_skipped      INTEGER NOT NULL DEFAULT 0,
    note                TEXT,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS strategy_backtest_orders (
    run_id              TEXT NOT NULL REFERENCES strategy_backtest_runs(run_id) ON DELETE CASCADE,
    seq                 INTEGER NOT NULL,
    session             TEXT NOT NULL,
    ticker              TEXT NOT NULL,
    side                TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL,
    target_weight       REAL,
    target_value_base   REAL,
    delta_value_base    REAL,
    requested_quantity  REAL,
    executed_quantity   REAL NOT NULL DEFAULT 0,
    price_local         REAL,
    price_source        TEXT,
    fx_rate             REAL,
    fx_source           TEXT,
    gross_base          REAL NOT NULL DEFAULT 0,
    costs_base          REAL NOT NULL DEFAULT 0,
    note                TEXT,
    PRIMARY KEY (run_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_bt_rebalances_session
    ON strategy_backtest_rebalances (run_id, session);

CREATE INDEX IF NOT EXISTS idx_bt_orders_session
    ON strategy_backtest_orders (run_id, session);
"""

#: F3 data-quality summary: one additive table per run, keyed by ``run_id``.  A
#: run without a row is a pre-F3 run and reads back as ``quality=None``; nothing
#: is back-filled and no column of Migrations 001–005 changes (spec §4.1).
MIGRATION_006 = """
CREATE TABLE IF NOT EXISTS strategy_backtest_quality (
    run_id              TEXT PRIMARY KEY
                        REFERENCES strategy_backtest_runs(run_id) ON DELETE CASCADE,
    grade               TEXT NOT NULL,
    score               REAL NOT NULL,
    price_coverage      REAL NOT NULL,
    fx_coverage         REAL,
    momentum_coverage   REAL,
    report_json         TEXT NOT NULL,
    computed_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bt_quality_grade
    ON strategy_backtest_quality (grade);
"""

#: Strategy definitions (F6).  Only additive: no existing table changes.
MIGRATION_007 = """
CREATE TABLE IF NOT EXISTS strategy_definitions (
    strategy_id  TEXT PRIMARY KEY,
    name         TEXT NOT NULL COLLATE NOCASE UNIQUE,
    description  TEXT NOT NULL DEFAULT '',
    spec_json    TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_strategy_definitions_updated
    ON strategy_definitions (updated_at DESC);
"""

#: G1 data-management audit log.  One row per update attempt (including
#: ``dry_run`` and ``failed``): the coverage batch must be able to explain what
#: was downloaded, when, and which series were skipped.  Additive only — no
#: existing table or column changes, and nothing is back-filled.
MIGRATION_008 = """
CREATE TABLE IF NOT EXISTS data_update_runs (
    update_id        TEXT PRIMARY KEY,
    kind             TEXT NOT NULL,
    mode             TEXT NOT NULL,
    status           TEXT NOT NULL,
    requested_at     TEXT NOT NULL,
    finished_at      TEXT,
    tickers_json     TEXT NOT NULL DEFAULT '[]',
    currencies_json  TEXT NOT NULL DEFAULT '[]',
    benchmarks_json  TEXT NOT NULL DEFAULT '[]',
    window_start     TEXT,
    window_end       TEXT,
    inserted         INTEGER NOT NULL DEFAULT 0,
    updated          INTEGER NOT NULL DEFAULT 0,
    revisions        INTEGER NOT NULL DEFAULT 0,
    skipped_json     TEXT NOT NULL DEFAULT '{}',
    errors_json      TEXT NOT NULL DEFAULT '[]',
    messages_json    TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_data_update_runs_requested
    ON data_update_runs (requested_at DESC);
"""

#: G2 append-only strategy versioning.  Every existing definition becomes v1
#: (deterministic id ``v1-<strategy_id>``) and its ``current_version_id`` is set;
#: old backtest runs keep ``strategy_version_id`` NULL.  Additive only — 001–008
#: are untouched and nothing else is back-filled.
MIGRATION_009 = """
CREATE TABLE IF NOT EXISTS strategy_versions (
    version_id   TEXT PRIMARY KEY,
    strategy_id  TEXT NOT NULL
                 REFERENCES strategy_definitions(strategy_id) ON DELETE CASCADE,
    version_no   INTEGER NOT NULL CHECK (version_no >= 1),
    spec_json    TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    UNIQUE (strategy_id, version_no)
);

CREATE INDEX IF NOT EXISTS idx_strategy_versions_strategy
    ON strategy_versions (strategy_id, version_no DESC);

ALTER TABLE strategy_definitions
    ADD COLUMN current_version_id TEXT;

ALTER TABLE strategy_backtest_runs
    ADD COLUMN strategy_version_id TEXT;

INSERT OR IGNORE INTO strategy_versions
    (version_id, strategy_id, version_no, spec_json, note, created_at)
SELECT 'v1-' || strategy_id, strategy_id, 1, spec_json, '', created_at
FROM strategy_definitions;

UPDATE strategy_definitions
SET current_version_id = 'v1-' || strategy_id
WHERE current_version_id IS NULL;
"""

#: G3 research experiments.  An experiment is one frozen definition plus one
#: row per variant; runs stay in ``strategy_backtest_runs`` and are linked (and
#: may be reused across experiments), so no run column and no backfill.  The
#: base strategy version is referenced by id only — its content is snapshotted
#: into ``base_spec_json`` so later version edits cannot change an experiment.
MIGRATION_010 = """
CREATE TABLE IF NOT EXISTS research_experiments (
    experiment_id        TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    objective            TEXT NOT NULL DEFAULT '',
    base_strategy_id     TEXT NOT NULL,
    base_version_id      TEXT NOT NULL,
    base_spec_json       TEXT NOT NULL,
    parameter_space_json TEXT NOT NULL,
    evaluation_start     TEXT NOT NULL,
    evaluation_end       TEXT NOT NULL,
    benchmark            TEXT,
    selection_metric     TEXT NOT NULL,
    max_runs             INTEGER NOT NULL,
    policy               TEXT NOT NULL,
    status               TEXT NOT NULL,
    created_at           TEXT NOT NULL,
    started_at           TEXT,
    finished_at          TEXT,
    preflight_json       TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS research_experiment_runs (
    experiment_id TEXT NOT NULL,
    variant_no    INTEGER NOT NULL,
    params_json   TEXT NOT NULL,
    spec_json     TEXT NOT NULL,
    status        TEXT NOT NULL,
    run_id        TEXT,
    error         TEXT,
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT,
    PRIMARY KEY (experiment_id, variant_no)
);

CREATE INDEX IF NOT EXISTS idx_experiments_created
    ON research_experiments (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_experiment_runs_status
    ON research_experiment_runs (experiment_id, status);
"""

#: G4 walk-forward validation.  A study snapshots the base version, plan years
#: and the walk-forward config; folds hold the selected trial plus the IS/OOS
#: run ids, and trials hold every training-window variant.  Runs stay in
#: ``strategy_backtest_runs`` (and may be reused), so no FK and no backfill.
MIGRATION_011 = """
CREATE TABLE IF NOT EXISTS validation_studies (
    study_id            TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    base_strategy_id    TEXT NOT NULL,
    base_version_id     TEXT NOT NULL,
    base_spec_json      TEXT NOT NULL,
    config_json         TEXT NOT NULL,
    parameter_space_json TEXT NOT NULL,
    start_date          TEXT NOT NULL,
    end_date            TEXT NOT NULL,
    benchmark           TEXT,
    selection_metric    TEXT NOT NULL,
    status              TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    started_at          TEXT,
    finished_at         TEXT,
    summary_json        TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS validation_folds (
    study_id            TEXT NOT NULL,
    fold_no             INTEGER NOT NULL,
    train_start         TEXT NOT NULL,
    train_end           TEXT NOT NULL,
    test_start          TEXT NOT NULL,
    test_end            TEXT NOT NULL,
    status              TEXT NOT NULL,
    selected_params_json TEXT,
    selected_trial_no   INTEGER,
    is_run_id           TEXT,
    oos_run_id          TEXT,
    is_metrics_json     TEXT NOT NULL DEFAULT '{}',
    oos_metrics_json    TEXT NOT NULL DEFAULT '{}',
    coverage_json       TEXT NOT NULL DEFAULT '{}',
    significance_json   TEXT NOT NULL DEFAULT '{}',
    error               TEXT,
    created_at          TEXT NOT NULL,
    finished_at         TEXT,
    PRIMARY KEY (study_id, fold_no)
);

CREATE TABLE IF NOT EXISTS validation_trials (
    study_id            TEXT NOT NULL,
    fold_no             INTEGER NOT NULL,
    trial_no            INTEGER NOT NULL,
    params_json         TEXT NOT NULL,
    spec_json           TEXT NOT NULL,
    status              TEXT NOT NULL,
    run_id              TEXT,
    metrics_json        TEXT NOT NULL DEFAULT '{}',
    error               TEXT,
    created_at          TEXT NOT NULL,
    finished_at         TEXT,
    PRIMARY KEY (study_id, fold_no, trial_no)
);

CREATE INDEX IF NOT EXISTS idx_validation_studies_created
    ON validation_studies (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_validation_folds_status
    ON validation_folds (study_id, status);
"""

#: v12 — QDII-D1: same-quarter revisions, real disclosure dates, scope and
#: asset mapping.  ``holdings_snapshots`` stays the per-quarter head; history
#: lives in ``holdings_snapshot_revisions``.
#:
#: Pre-release amendment (ruling D-A): v12 is still unreleased — the production
#: database remains on schema 11 and no v12 database exists outside throwaway
#: test copies — so D2 may extend this DDL in place instead of adding a v13
#: migration.  Once a v12 database holds data that cannot be rebuilt, the DDL
#: must be frozen and any further change needs a new ``MIGRATION_013``.
MIGRATION_012_COLUMNS: dict[str, dict[str, str]] = {
    "holdings_snapshots": {
        "disclosure_date_type": "TEXT NOT NULL DEFAULT 'unknown'",
        "holdings_scope": "TEXT NOT NULL DEFAULT 'unknown_scope'",
        "current_revision_id": "TEXT",
    },
    "estimation_runs": {
        "holdings_revision_id": "TEXT",
        "holdings_pit_status": "TEXT NOT NULL DEFAULT 'unknown'",
        "strict_pit": "INTEGER NOT NULL DEFAULT 0",
    },
    "estimation_results": {
        "holdings_coverage": "REAL",
        "price_coverage": "REAL",
        "fx_coverage": "REAL",
    },
}

MIGRATION_012 = """
CREATE TABLE IF NOT EXISTS holdings_snapshot_revisions (
    revision_id            TEXT PRIMARY KEY,
    snapshot_id            TEXT NOT NULL REFERENCES holdings_snapshots(snapshot_id) ON DELETE CASCADE,
    fund_code              TEXT NOT NULL REFERENCES funds(fund_code),
    quarter                TEXT NOT NULL,
    revision_no            INTEGER NOT NULL,
    holding_date           TEXT NOT NULL,
    disclosure_date        TEXT,
    disclosure_date_type   TEXT NOT NULL DEFAULT 'unknown',
    disclosure_source      TEXT,
    disclosure_confidence  REAL,
    disclosure_evidence    TEXT,
    disclosure_checked_at  TEXT,
    source                 TEXT,
    source_url             TEXT,
    source_record_id       TEXT,
    fetched_at             TEXT,
    available_at           TEXT,
    raw_payload_hash       TEXT,
    raw_payload_path       TEXT,
    holdings_scope         TEXT NOT NULL DEFAULT 'unknown_scope',
    total_reported_weight  REAL,
    created_at             TEXT NOT NULL,
    UNIQUE (snapshot_id, revision_no)
);

CREATE TABLE IF NOT EXISTS holdings_revision_assets (
    revision_id            TEXT NOT NULL REFERENCES holdings_snapshot_revisions(revision_id) ON DELETE CASCADE,
    asset_id               TEXT NOT NULL,
    name                   TEXT,
    ticker                 TEXT,
    identifier             TEXT,
    weight                 REAL NOT NULL,
    asset_type             TEXT NOT NULL DEFAULT 'unknown',
    asset_type_source      TEXT,
    asset_type_confidence  REAL,
    market                 TEXT,
    currency               TEXT,
    PRIMARY KEY (revision_id, asset_id)
);

CREATE TABLE IF NOT EXISTS asset_symbol_mappings (
    asset_id        TEXT NOT NULL,
    provider        TEXT NOT NULL,
    provider_symbol TEXT NOT NULL,
    mapping_source  TEXT,
    mapping_version TEXT,
    mapping_status  TEXT NOT NULL DEFAULT 'mapped',
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (asset_id, provider)
);

CREATE INDEX IF NOT EXISTS idx_holdings_rev_fund_quarter
    ON holdings_snapshot_revisions (fund_code, quarter);
CREATE INDEX IF NOT EXISTS idx_holdings_rev_disclosure
    ON holdings_snapshot_revisions (fund_code, disclosure_date);
CREATE INDEX IF NOT EXISTS idx_holdings_rev_available
    ON holdings_snapshot_revisions (fund_code, available_at);
CREATE INDEX IF NOT EXISTS idx_asset_mappings_symbol
    ON asset_symbol_mappings (provider, provider_symbol);

-- Derived mirror: the type is the source of truth from v12 on.  Never infer
-- 'observed' from the old boolean (that would invent evidence we do not have).
UPDATE holdings_snapshots
   SET disclosure_date_type = CASE WHEN disclosure_date_estimated = 1
                                   THEN 'estimated' ELSE 'unknown' END
 WHERE disclosure_date_type = 'unknown';

-- Head rows keep the highest-level scope we can defend from the data alone:
-- never 'full_portfolio' (a top-ten page cannot prove completeness).
UPDATE holdings_snapshots
   SET holdings_scope = CASE
       WHEN (SELECT COUNT(*) FROM holdings h
              WHERE h.snapshot_id = holdings_snapshots.snapshot_id) <= 10
       THEN 'top10' ELSE 'partial' END
 WHERE holdings_scope = 'unknown_scope';

UPDATE estimation_runs
   SET holdings_pit_status = look_ahead_status
 WHERE holdings_pit_status = 'unknown';
"""

#: v13 — Phase H4: refresh run/item records, provider health and freshness
#: policy snapshots.  The refresh header itself stays in ``data_update_runs``
#: (kind='refresh'); only the two metadata columns are added.  Append-only
#: triggers are deliberately **not** part of this migration: the migration
#: runner splits on ``;`` and would cut a ``BEGIN … END`` trigger in half, so
#: ``fa/data/refresh_store.py`` owns them (see H4-B).
MIGRATION_013_COLUMNS: dict[str, dict[str, str]] = {
    "data_update_runs": {
        "trigger_source": "TEXT",
        "policy_version": "TEXT",
    },
}

MIGRATION_013 = """
CREATE TABLE IF NOT EXISTS refresh_items (
    update_id              TEXT NOT NULL REFERENCES data_update_runs(update_id)
                           ON DELETE CASCADE,
    seq                    INTEGER NOT NULL,
    asset_id               TEXT NOT NULL,
    data_type              TEXT NOT NULL,
    market                 TEXT,
    provider               TEXT,
    previous_revision_id   TEXT,
    new_revision_id        TEXT,
    status                 TEXT NOT NULL,
    failure_reason         TEXT,
    attempts               INTEGER NOT NULL DEFAULT 0,
    assessed_state         TEXT,
    requested_at           TEXT,
    completed_at           TEXT,
    PRIMARY KEY (update_id, seq)
);

CREATE TABLE IF NOT EXISTS provider_health (
    provider              TEXT NOT NULL,
    kind                  TEXT NOT NULL,
    health_state          TEXT NOT NULL,
    consecutive_failures  INTEGER NOT NULL DEFAULT 0,
    last_success_at       TEXT,
    last_failure_at       TEXT,
    last_error_code       TEXT,
    detail                TEXT,
    updated_at            TEXT NOT NULL,
    PRIMARY KEY (provider, kind)
);

CREATE TABLE IF NOT EXISTS freshness_policy_versions (
    policy_id      TEXT NOT NULL,
    version        TEXT NOT NULL,
    data_type      TEXT,
    market         TEXT,
    content_hash   TEXT NOT NULL,
    configuration  TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (policy_id, version, market)
);

CREATE INDEX IF NOT EXISTS idx_refresh_items_asset
    ON refresh_items (asset_id, data_type, requested_at);
CREATE INDEX IF NOT EXISTS idx_refresh_items_status
    ON refresh_items (status, requested_at);
CREATE INDEX IF NOT EXISTS idx_provider_health_state
    ON provider_health (health_state, updated_at);
CREATE INDEX IF NOT EXISTS idx_data_update_runs_kind
    ON data_update_runs (kind, requested_at DESC);
"""

#: v14 — Phase H5: sector news.  Three new tables only, no column additions,
#: so :data:`MIGRATION_COLUMNS` stays untouched.  ``asset_sectors`` mirrors the
#: ``asset_symbol_mappings`` shape (keyed by asset + provider) and deliberately
#: allows ``sector`` to be NULL: a failed lookup is stored as
#: ``sector_source='unresolved'`` so the next run can retry instead of guessing.
#: ``news_searches`` is the paid-call audit log — ``UNIQUE (cache_key)`` means the
#: same query + window + provider is only ever fetched once.  ``news_reports`` is
#: insert-only history: a report is never overwritten.
MIGRATION_014 = """
CREATE TABLE IF NOT EXISTS asset_sectors (
    asset_id           TEXT NOT NULL,
    provider           TEXT NOT NULL,
    sector             TEXT,
    industry           TEXT,
    sector_source      TEXT NOT NULL,
    sector_confidence  REAL,
    mapping_version    TEXT,
    updated_at         TEXT NOT NULL,
    PRIMARY KEY (asset_id, provider),
    FOREIGN KEY(asset_id) REFERENCES assets(asset_id)
);

CREATE TABLE IF NOT EXISTS news_searches (
    search_id      TEXT PRIMARY KEY,
    fund_code      TEXT NOT NULL,
    sector         TEXT,
    query          TEXT NOT NULL,
    cache_key      TEXT NOT NULL,
    window_start   TEXT,
    window_end     TEXT,
    provider       TEXT NOT NULL,
    status         TEXT NOT NULL,
    result_json    TEXT NOT NULL DEFAULT '[]',
    error          TEXT,
    requested_at   TEXT NOT NULL,
    finished_at    TEXT,
    UNIQUE (cache_key)
);

CREATE TABLE IF NOT EXISTS news_reports (
    run_id           TEXT PRIMARY KEY,
    fund_code        TEXT NOT NULL,
    holdings_date    TEXT,
    model            TEXT NOT NULL,
    prompt_version   TEXT NOT NULL,
    window_days      INTEGER NOT NULL,
    sectors_json     TEXT NOT NULL DEFAULT '[]',
    search_ids_json  TEXT NOT NULL DEFAULT '[]',
    citations_json   TEXT NOT NULL DEFAULT '[]',
    report_markdown  TEXT NOT NULL,
    status           TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
"""

#: Ordered migrations; append new versions, never edit old ones.
MIGRATIONS: list[tuple[int, str]] = [
    (1, MIGRATION_001),
    (2, MIGRATION_002),
    (3, MIGRATION_003),
    (4, MIGRATION_004),
    (5, MIGRATION_005),
    (6, MIGRATION_006),
    (7, MIGRATION_007),
    (8, MIGRATION_008),
    (9, MIGRATION_009),
    (10, MIGRATION_010),
    (11, MIGRATION_011),
    (12, MIGRATION_012),
    (13, MIGRATION_013),
    (14, MIGRATION_014),
]

#: Per-version column additions applied before the SQL body.
MIGRATION_COLUMNS: dict[int, dict[str, dict[str, str]]] = {
    2: MIGRATION_002_COLUMNS,
    12: MIGRATION_012_COLUMNS,
    13: MIGRATION_013_COLUMNS,
}

#: Repair list for a column added to an already-applied migration while V2.3.2
#: was still under review.  ``anomalies_json`` belongs to Migration 004; a
#: database created by the earlier build reports version 4 without it.
#: :func:`connection.initialise` applies exactly this list — never the whole of
#: :data:`MIGRATION_COLUMNS` for an applied version, because re-adding a
#: Migration 002 column would leave its backfill SQL unrun.
REVIEW_COLUMN_REPAIRS: dict[str, dict[str, str]] = {
    "strategy_backtest_runs": {"anomalies_json": "TEXT NOT NULL DEFAULT '[]'"},
}
