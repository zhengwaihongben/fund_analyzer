# 12 — Stage F1-3: Momentum Engine Guard & Signal-State Separation

Status: **specification** (2026-11-23). No code in this batch until the batch is
started; F1-1 and F1-2 are delivered and committed (`22e2f09`, `9b1f500`).

## 0. Goal and boundaries

### 0.1 The defect being fixed

`fa/backtesting/engine.py::_momentum_weights()` returns an all-zero weight
dictionary in two situations that mean different things:

1. no instrument has enough PIT-visible observations to compute a signal;
2. every instrument has enough history, but no momentum is positive.

Case 1 is missing data: the strategy never produced a signal. Case 2 is a valid
signal that points at cash. Today both end as a silently created all-cash
backtest, which looks like a finished run.

### 0.2 Required outcomes

1. At the **first** momentum decision, if no instrument has enough PIT-visible
   history, abort the backtest.
2. If at least one instrument is ready and every valid momentum is ≤ 0, allow an
   all-zero target — cash is a legitimate result.
3. If only some instruments lack history, exclude those and keep calculating with
   the rest.
4. At a **later** decision, if every instrument temporarily lacks enough history,
   do not liquidate: keep positions, skip the rebalance, record an anomaly.
5. Momentum uses only PIT-visible observations from the instrument's own market
   sessions.
6. Warm-up data feeds momentum only — never trades, equity points or metrics.
7. EQUAL/FIXED behaviour, run identity and outputs stay unchanged.

### 0.3 Out of scope

Cost model, new weighting formulas, rebalance frequency/anchor/drift, moving the
official backtest start date, relaxing `available_at`, imputation/interpolation/
forward-fill, execution price, FX, costs, corporate actions, walk-forward and any
other strategy research feature.

## 1. Current code and the defect

### 1.1 Files this batch touches

| File | Current role | F1-3 work |
| --- | --- | --- |
| `fa/backtesting/engine.py` | momentum calculation and main loop | core change |
| `fa/backtesting/data_access.py` | PIT price reads | shared valid-session observation |
| `fa/backtesting/warmup.py` | warm-up plan and states | shared observation definition where needed |
| `fa/application/backtesting.py` | momentum preflight | align with the engine's real decision instants |
| `fa/backtesting/runner.py` | execution, fingerprint, persistence | refusals happen before a run is created |
| `tests/` | backtest and F1-2 tests | F1-3 regression tests |

### 1.2 What `_momentum_weights()` does today

1. reads `self.data.prices(instrument, as_of, end=session)`;
2. if `len(points) < window + 1`, records `momentum-excluded` and skips;
3. otherwise computes momentum;
4. clamps non-positive momentum to zero;
5. if the weight sum is ≤ 0, returns all-zero weights.

Steps 2 and 5 keep no state that distinguishes "no data" from "no positive
signal".

### 1.3 What the preflight does *not* do

`preflight_momentum()` is an application-level, read-only check;
`run_strategy()` does not call it, and `run_backtest()` only refuses on calendar
coverage. **The final guard must live in the engine's execution path.** Preflight
is a pre-check for users, never the only protection.

## 2. Signal-state model

### 2.1 Per instrument, per decision

| State | Definition | Participates in weights |
| --- | --- | --- |
| `insufficient_history` | fewer than `window + 1` PIT-visible valid-session observations | no |
| `ready_positive` | enough history, momentum > 0 | yes |
| `ready_non_positive` | enough history, momentum ≤ 0 | yes, with weight 0 |

An internal immutable dataclass carries this explicitly rather than inferring it
from anomaly strings — for example `MomentumInstrumentSignal(ticker, state,
visible_sessions, required_sessions, momentum, raw_weight, message)`. It is not
part of the public API.

### 2.2 Per decision (aggregate)

| Aggregate state | Condition | Engine behaviour |
| --- | --- | --- |
| `all_insufficient` | every instrument is `insufficient_history` | first decision: abort; later decisions: skip the rebalance |
| `partially_ready` | at least one ready, others insufficient | exclude the rest, keep going |
| `ready_positive` | at least one momentum > 0 | normal normalised weights |
| `ready_cash` | at least one ready, all momentum ≤ 0 | all-zero weights, cash |

`ready_cash` is a valid strategy signal. `all_insufficient` is "no signal" and
must never be interpreted as a cash strategy.

## 3. First-decision guard

### 3.1 Abort condition

At the first real momentum decision:

```
if ready_instruments == 0:
    abort_backtest
```

This covers `no_historical_records`, `no_pit_visible_records`,
`insufficient_history`, and (defensively) an uncovered calendar that the runner
should already have refused.

### 3.2 How to refuse

Add a distinguishable exception, e.g.

```python
class MomentumHistoryUnavailableError(BacktestDataMissingError):
    """No instrument has enough PIT-visible history for the first signal."""
```

The message must contain the decision date, the momentum window, the required
observation count, and per-instrument visible counts and reasons — built from the
real data, never a hard-coded example:

```
Momentum 回測無法開始：第一個決策時點沒有任何標的具備足夠的 PIT 歷史。
Decision date: <date>
Momentum window: <window>
Required observations: <n>
<ticker> (<market>): <visible> / <n> — <state>
…
回測已中止，沒有建立回測結果。
```

### 3.3 Database behaviour on abort

No `backtest_runs` row, no trades, no equity curve, no metrics, no price/FX
writes, and no "successful all-cash run". The refusal must happen before
persistence.

## 4. Later decisions

### 4.1 Some instruments lack history

A ready, C ready-but-non-positive, B insufficient → target {A: 1.0, B: 0.0,
C: 0.0}; B records `momentum-excluded` and does not block A.

### 4.2 All history sufficient, all momentum ≤ 0

Example A −5 %, B −2 %, C 0 % → target `{A: 0.0, B: 0.0, C: 0.0}`; normal
rebalance and drift rules apply. This is a valid cash signal and must not abort.

### 4.3 Every instrument insufficient at a later decision

Keep positions and cash, create no rebalance target, create no pending order,
sell nothing because of missing data, record an anomaly, and resume on the next
valid decision:

```
momentum-decision-skipped: <date>
all instruments have insufficient PIT-visible history;
existing positions are retained.
```

### 4.4 First decision versus later decisions

Track the distinction explicitly, e.g. `self._has_valid_momentum_decision`.
Initialise `False`; set `True` only after at least one instrument was ready and
the signal evaluation completed. `ready_cash` counts as a completed evaluation;
`all_insufficient` does not. Never infer strategy start from "a trade happened"
or "the portfolio holds shares".

## 5. Valid-session observations

### 5.1 Problem

`DataAccess.inspect_price_history()` counts PIT-visible points by date but does
not verify that each `price_date` is a trading session on the instrument's own
market calendar. A stray holiday or non-session row could inflate the count and
make a short history look ready.

### 5.2 Required definition

An observation counts only when:

1. `price_date` ≤ the decision date;
2. `available_at` ≤ the decision instant;
3. `price_date` is a session on **that instrument's** market calendar;
4. the value is usable for momentum;
5. each `price_date` is counted once.

Never use another market's calendar for an instrument.

### 5.3 Non-session prices

PIT-visible rows whose date is not a session for the instrument:

- never count toward `window + 1`;
- never act as momentum start or end point;
- never fill a shortfall;
- record a distinguishable anomaly, e.g.
  `momentum-non-session-price-excluded: LLY 2024-01-01 is not a US trading session.`

Exclude and continue rather than abort. This rule affects momentum observation
selection only; execution and valuation keep their existing behaviour.

### 5.4 Duplicate dates

When a date has several versions, keep the repository's PIT revision choice, then
de-duplicate by session date. Different revisions of one date are one
observation.

### 5.5 Shared logic

Preflight and engine must use the same valid-session definition — never preflight
21 sessions while the engine sees 19, and never `ready` in preflight with
`insufficient` in the engine. Put session filtering and counting in one shared
helper.

## 6. Decision instants and multiple markets

### 6.1 Today

`_Engine._decision_instant(session)` takes the latest close among the markets open
that day, plus the decision lag, so a mixed-market strategy's decision instant is
not necessarily the close of each instrument's own market.

### 6.2 Required

The guard uses the engine's real `as_of`, never an assumed per-market close.
Preflight must align with that instant, or explicitly distinguish:

- the instrument's first session;
- the strategy grid's first decision day;
- the `as_of` actually used on that day.

If the per-instrument plan and the union-grid first decision disagree, F1-3 must
either fix the preflight or clearly limit what it may claim. **The engine is the
final authority; preflight never replaces per-decision PIT validation.**

### 6.3 PIT is never relaxed

Keep `price_date <= decision date` and `available_at <= decision instant`. Never
set `available_at = price_date`, never treat pre-warm-up data as published at the
time, never backfill decisions from the latest version, and never substitute
`load_prices()` for `prices_as_of()`.

## 7. Warm-up isolation

### 7.1 Purpose

Warm-up supplies only the observations the first official decision needs, e.g.
start `2024-01-03`, warm-up `2023-12-04`: 2023-12-04 … 2024-01-02 feeds the
2024-01-03 momentum.

### 7.2 Invariants

Warm-up data never creates trades, never creates `EquityPoint`s, never changes the
initial capital, never enters performance statistics, never enters the benchmark
date range, and never changes the first equity-curve date.

### 7.3 Acceptance

For the same `StrategySpec`: the first equity point stays inside the official
period, the first trade keeps the execution lag, warm-up prices influence momentum
only, and the backtest dates never move earlier.

## 8. Engine implementation

### 8.1 Separate evaluation from aggregation

Split `_momentum_weights()` into per-instrument signal evaluation and
aggregation. Shape (not literal):

```python
signals = self._evaluate_momentum_signals(session)
ready = [s for s in signals if s.is_ready]
if not ready:
    if not self._has_valid_momentum_decision:
        raise MomentumHistoryUnavailableError(...)
    self._anomaly(...)
    return None
self._has_valid_momentum_decision = True
return self._aggregate_momentum_weights(signals)
```

### 8.2 `_target_weights()` return semantics

Keep `dict[str, float] | None`:

- a dict is a valid target, including an all-zero dict;
- `None` means "create no rebalance target this time".

`ready_cash` → all-zero dict; later `all_insufficient` → `None`; first
`all_insufficient` → raise. Never convert `None` into all-zero weights.

### 8.3 Pending orders

A skipped later decision creates no pending order, does not overwrite an
unexecuted pending order unless the existing flow already executes it, and does
not change its execution timing. Tests must cover "pending order + insufficient
signal".

### 8.4 Anomalies

Keep `_anomaly()` deduplication, but make messages distinguishable: individual
instrument short history, all-instruments skip, excluded non-session price, and
valid-but-non-positive signal. Do not collapse everything into
`momentum-excluded`.

## 9. Preflight and application service

### 9.1 Role

`preflight_momentum()` stays a read-only pre-check; F1-3 must not make it the
engine's only guard.

### 9.2 States

Keep the F1-2 states — `no_historical_records`, `no_pit_visible_records`,
`insufficient_history`, `calendar-fallback`, `ready` — but `ready` must rest on
the same valid-session definition as the engine.

### 9.3 Mixed markets

Add a mixed-market test showing preflight does not judge PIT visibility using the
wrong close time. If the preflight cannot reproduce the engine's first decision
instant in this batch, it must say plainly that it is a preliminary estimate, must
not report a misleading `strategy_ready=True`, and the engine still performs the
final check.

## 10. Runner and persistence

### 10.1 Order

1. validate the spec; 2. build warm-up plans; 3. validate calendar coverage;
4. create `DataAccess`; 5. run the engine; 6. persist only after success.
A first-decision abort happens at step 5 and never reaches persistence.

### 10.2 Run identity

Do not modify F1-2's `momentum_warmup` fingerprint block; do not change
EQUAL/FIXED fingerprints; add no randomness or current time; identical spec,
identical PIT data and identical warm-up plan keep the existing idempotency.

### 10.3 Failed results

A first-decision abort creates no successful `BacktestRun`, no trades, no equity
curve, no metrics, and is never dressed up as a normal all-cash run. If the runner
already has a failure-state mechanism, do not extend it without a separate spec.

## 11. Tests

New file `tests/test_f1_momentum_engine_guard.py` (F1-B01…F1-B44).

### A. First-decision guard

| ID | Test | Expected |
| --- | --- | --- |
| F1-B01 | single instrument with no history | abort, no run |
| F1-B02 | several instruments, none with history | abort, no run |
| F1-B03 | history exists but nothing PIT-visible | abort, no run |
| F1-B04 | all instruments have fewer than `window + 1` visible points | abort, no run |
| F1-B05 | one ready, others insufficient | no abort |
| F1-B06 | one ready but momentum ≤ 0 | allow the cash signal |
| F1-B07 | first decision day is a holiday; signal only on the next session | judged at the real first instant |

### B. Signal states

| ID | Test | Expected |
| --- | --- | --- |
| F1-B08 | all instruments insufficient | `all_insufficient` |
| F1-B09 | all sufficient, all momentum negative | `ready_cash` |
| F1-B10 | all momentum zero | `ready_cash` |
| F1-B11 | some positive, some not | positives normalised |
| F1-B12 | some insufficient, others positive | exclude, continue |
| F1-B13 | insufficient and non-positive together | the two states are not conflated |

### C. Later decisions

| ID | Test | Expected |
| --- | --- | --- |
| F1-B14 | first ready, later all insufficient | rebalance skipped |
| F1-B15 | same, with existing positions | positions retained |
| F1-B16 | shortage then recovery | normal calculation resumes |
| F1-B17 | later decision, all non-positive | all-cash target allowed |
| F1-B18 | later decision, only some insufficient | the rest still calculate |
| F1-B19 | shortage with a pending order | order not wrongly cancelled or overwritten |

### D. PIT and valid sessions

| ID | Test | Expected |
| --- | --- | --- |
| F1-B20 | `available_at` after the decision instant | not counted |
| F1-B21 | `price_date` after the decision date | not counted |
| F1-B22 | non-session price | excluded from the window |
| F1-B23 | several revisions of one date | counted once, PIT choice |
| F1-B24 | exactly `window + 1` valid observations | ready |
| F1-B25 | one observation short | `insufficient_history` |
| F1-B26 | preflight and engine observation counts | identical |

### E. Multiple markets

| ID | Test | Expected |
| --- | --- | --- |
| F1-B27 | US + HK with different closes | engine's real decision instant used |
| F1-B28 | one market closed, another open | no price demanded of the closed market |
| F1-B29 | preflight vs the engine's first real instant | PIT judgement agrees |
| F1-B30 | different markets' sessions | each uses its own calendar |

### F. Warm-up isolation and regression

| ID | Test | Expected |
| --- | --- | --- |
| F1-B31 | warm-up price earlier than `spec.start` | never in the equity curve |
| F1-B32 | same | never creates a trade |
| F1-B33 | first official equity point | not earlier than `spec.start` |
| F1-B34 | first momentum decision | may use warm-up prices |
| F1-B35 | EQUAL strategy | output unchanged |
| F1-B36 | FIXED strategy | output unchanged |
| F1-B37 | EQUAL/FIXED fingerprints | match the F1-2 baseline |
| F1-B38 | normal momentum strategy | formula and normalisation unchanged |

### G. Runner and persistence

| ID | Test | Expected |
| --- | --- | --- |
| F1-B39 | first decision `all_insufficient` | no `backtest_runs` row |
| F1-B40 | first decision `ready_cash` | a valid run is stored |
| F1-B41 | first decision `partially_ready` | a valid run is stored |
| F1-B42 | engine exception reaching the runner | never converted into success |
| F1-B43 | rerun of a valid momentum spec | existing idempotency preserved |
| F1-B44 | calendar fallback | still refused by the F1-2 runner guard |

## 12. Acceptance

### Functional

- A first momentum decision with no ready instrument aborts the backtest.
- An all-cash backtest is no longer produced silently from missing history.
- Sufficient history with all momentum ≤ 0 still produces a valid all-cash run.
- Partly insufficient history does not block the ready instruments.
- A later all-insufficient decision keeps positions and skips the rebalance.
- The strategy resumes once history returns.
- Non-session prices never enter the momentum window.
- Preflight and engine share one valid-session and PIT definition.
- Warm-up never enters performance statistics.

### Regression

EQUAL unchanged; FIXED unchanged; costs unchanged; execution lag unchanged;
corporate actions unchanged; fingerprint/`run_id` semantics unchanged.

### Quality

All new F1-3 tests pass; the full unittest suite passes;
`python -m compileall -q fa tests` passes; `git diff --check` passes; production
database untouched; every new or changed error message and anomaly is covered by a
test; `docs/development/v24_evidence/F1-3.md` updated.

## 13. Batches

- **F1-3A — Signal-state separation**: split per-instrument evaluation, define the
  states, distinguish `all_insufficient` from `ready_cash`. No GUI work.
- **F1-3B — Engine guard**: first-decision abort, later-decision skip, positions
  and pending orders protected, engine tests.
- **F1-3C — Valid-session observations**: market-session filtering, PIT revision
  de-duplication, one shared counting helper, non-session and duplicate-revision
  tests.
- **F1-3D — Preflight/multi-market alignment**: check the union grid's first
  decision day and `_decision_instant()`, fix or explicitly limit the preflight,
  US/HK mixed tests.
- **F1-3E — Regression and acceptance**: F1-B01…B44, full suite, EQUAL/FIXED
  fingerprints, `docs/development/v24_evidence/F1-3.md`, review ZIP and SHA-256.

Start with F1-3A → F1-3B before touching preflight and data access, so strategy
semantics and observation definitions are validated separately.

## 14. Deliverables

At least:

```
docs/development/v24_evidence/F1-3.md
tests/test_f1_momentum_engine_guard.py
```

Add a shared observation helper only if it avoids duplication. `F1-3.md` records:
files and locations changed; the original defect and the fix; the four signal
states; first-decision versus later-decision handling; non-session price handling;
preflight/engine decision-instant alignment; new test IDs and results; the full
suite result; whether the production database was written; commit hash, ZIP entry
count, ZIP integrity and SHA-256.

## 15. Definition of done

F1-3 is done when the engine can tell whether it truly has enough PIT history to
compute a signal, and only valid signals decide weights:

- no signal must not masquerade as a cash strategy;
- a valid cash signal is allowed;
- a later temporary shortage must not liquidate positions;
- every signal comes from the instrument's own calendar and PIT-visible
  sessions.

Only then may F1-4 start.

## 16. Two cautions recorded from the F1-2 review

1. **Mixed-market decision instants.** `plan_warmup()` anchors on each
   instrument's own first session, while `_decision_instant()` takes the latest
   close among open markets. They usually agree in a single-market strategy and
   may diverge in a US/HK mix — F1-3D must decide the definition rather than only
   add tests.
2. **`None` is not an all-zero dict.** `_target_weights()` already returns `None`;
   keep the distinction — `None` = no target this time, all-zero dict = a valid
   instruction to hold cash. Conflating them is how a data shortage would sell
   the portfolio.

Documentation fix carried over from the F1-2 review: `F1-2.md` §3 now states
21 US sessions (not 24), and the non-session-price test lives in F1-3 (F1-B22).
