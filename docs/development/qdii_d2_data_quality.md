# QDII-D2 — data quality: provenance, freshness, conflicts

This batch turns the "did we store the right thing, and is it still current?"
questions into code and CLI reports.  It does **not** change the NAV formula,
the top-ten renormalisation rule or the database schema version: schema stays
12, the production database stays on version 11 until a dedicated upgrade.

## 1. Why D2-01…D2-03 come first

The QDII-D1 review found three provenance defects that would have made every
later quality check lie:

* **D2-01 mirror drift** — `save_snapshot` wrote the `holdings` mirror even
  when the imported revision was *older* than the current head, so old assets
  leaked into the table older readers still join.  The mirror is now rebuilt
  from the head revision only (`_sync_head_holdings`), and it is skipped
  entirely when the head does not move.
* **D2-02 BOM** — `fa/data/database/holdings_history.py` started with a UTF-8
  BOM (`EF BB BF`), which broke byte-level audits.  The file is now plain
  UTF-8; content is unchanged.
* **D2-03 hash/path confusion** — `holdings_snapshot_revisions.raw_payload_hash`
  held the canonical *content digest* while the path column held the caller's
  hash.  `HoldingSnapshot` now carries `raw_payload_hash` (sha256 hex of the
  raw payload file) and `raw_payload_path` separately.  A legacy row whose
  hash is not 64 lowercase hex characters is read back with
  `raw_payload_hash=""`, the value moved into `raw_payload_path`, and the
  snapshot gains a `legacy-raw-payload-path` warning.  No row is rewritten.

## 2. Provider registry (D2-04)

`fa/data/providers.py` is a stdlib-only registry: price, FX and intraday
capabilities per provider, with markets, asset types, feature booleans, delay
minutes and auth requirements.  `capabilities(provider, kind)` returns `None`
for unknown pairs; `require_capability` raises `UnsupportedProvider` naming the
providers that *are* available.  `source_priority(kind)` is a tuple, so a
future second provider can be appended without changing call sites.  Only
Yahoo is declared today (ruling D-B): daily bars, adjusted close, dividends,
splits, timezone metadata for prices; daily bars and FX pairs for FX.

## 3. Provider health (D2-05)

`fa/data/provider_health.py::provider_health(kind, *, database, probe=False)`
returns a fixed 13-key record: provider, kind, status (`ok`/`degraded`/`unknown`),
capability, delay_minutes, auth_required, checked_at, last_success_at,
last_error, error_kind, stored_last_date, lag_sessions, notes.

* Default mode only consults the database (read-only): last successful
  `data_update_runs.finished_at`, the latest stored date and the session lag.
* Failures can never be reported as `ok`; a database that does not exist is
  `unknown` with `error_kind=db-missing`.
* `--probe` performs a small download and maps failures onto the fixed
  `ERROR_KINDS` vocabulary (`timeout`, `network`, `http`, `invalid-json`,
  `no-data`, `db-missing`, `unknown`).

CLI: `python scripts/provider_health.py --kind price|fx [--database PATH]
[--probe] [--json]` → exit 0 ok, 1 degraded, 2 unknown, 3 database missing.

## 4. Freshness (D2-07)

`fa/data/quality_checks.py::series_freshness(series, *, scope, as_of,
calendar_for, max_lag_sessions=2)` measures staleness in **market sessions of
the series' own calendar** (FX uses the benchmark calendar).  `as_of` itself is
never counted — today's bar may simply not have been downloaded yet — so two
missing completed sessions stay `fresh` and the third becomes `stale`.
Calendar years without a verified table are `unknown` (`stale-unknown`), never
`fresh`: a fallback weekend-only calendar must not silently approve a bar.

## 5. FX direction (D2-08)

The convention is `FX_RATE_DIRECTION = "CNY_PER_UNIT"`.  `validate_fx_direction`
classifies one rate as `ok`, `reciprocal` (its inverse fits the sanity band —
a vendor quoting the opposite direction), `out-of-band` (implausible but not a
clean inversion) or `unknown-currency`.  Reciprocal series are rejected as a
whole (`fx-direction-reciprocal`); out-of-band values keep their bars and earn
an `fx-out-of-band:` warning.  `FxFetch.direction_status`/`direction_note` carry
the verdict and `update_fx` aggregates it into `FxUpdateOutcome.direction`.

## 6. Conflicts (D2-09)

`detect_price_conflicts` / `detect_fx_conflicts` compare stored and vendor
values on the intersection only, report the **signed** delta and apply relative
tolerances (`PRICE_REVISION_TOLERANCE = 1e-8`, `FX_REVISION_TOLERANCE = 1e-6`).
`python scripts/audit_price_conflicts.py --database PATH --ticker T
[--market M] --start YYYY-MM-DD --end YYYY-MM-DD [--json]` prints only the
disagreements; a missing database is exit 2, everything else exit 0.

## 7. Revision reasons (D2-10)

`fa/data/revision_reasons.py` fixes the vocabulary
(`pipeline-refresh`, `restatement`, `backfill`, `manual-fix`).  New revision
rows always carry a reason from that list; legacy free-text rows are kept as-is
and reported.  `Repository.price_revision_summary()` and
`fx_revision_summary()` return `{total, by_reason, by_ticker}` so an audit can
show *why* rows were revised.  An empty reason defaults to
`pipeline-refresh`; a reason outside the vocabulary raises `DatabaseError`
without writing anything.

## 8. Audit tools (D2-11, D2-12)

`scripts/audit_qdii_data_quality.py` is the wide report: metadata (bytes,
sha256, schema version, integrity, foreign keys, journal mode), table counts,
coverage, gaps, freshness, revision/orphan checks, raw payload provenance,
estimation inputs, offline provider health and — only with `--check-conflicts` —
vendor disagreements. The database is always opened with `mode=ro`; there is no
write mode.

Raw payload provenance (QD2-F1): every holdings revision is checked for a
64-char lowercase hex `raw_payload_hash` and an existing `raw_payload_path`
(resolved against the repo root). Problem codes are fixed —
`raw_hash_invalid`, `raw_missing`, and the informational `raw_absent` when both
fields are empty (legacy v12 backfill). The two hard codes make both
`audit_qdii_holdings.py` and `audit_qdii_data_quality.py` exit non-zero.
The markdown report always carries the `## Provenance`, `## Coverage`,
`## Provider health` and `## Conflicts` sections, and the revisions section
lists the fixed orphan codes `orphan-revision-no-assets` and
`head-revision-missing` instead of bare counts.

`scripts/check_price_fx_gaps.py` is the narrow gate for CI: per series it
reports missing sessions and prints `GAPS: OK` or `GAPS: N ISSUE(S)`.  Warnings
alone exit 0 unless `--fail-on-warning` is passed; an error-severity gap exits
1; bad parameters or a missing database exit 2.

## 9. Scope and limits

* No second data provider is added; the registry simply makes room for one.
* Freshness and gaps are computed for every stored series; the conflict audit
  is opt-in because it downloads data.
* Production database remains schema 11 — every write/audit here must use a
  copy (`docs/development/database_safety.md`).
* D3 (valuation), D4 (PIT backtest) and D5 (GUI) are out of scope for D2.
