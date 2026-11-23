# 12 — Stage F1-3: Momentum Engine Guard & Signal-State Separation

Status: **specification, revision 2** (2026-11-23, after the m15015 review).
Amendments P1 (coverage/signal dimensions), P2 (definition of the first momentum
decision), P3 (F1-3A boundary) and clarifications 3.1–3.3 are applied below.
No code in this batch until the batch is started; F1-1 and F1-2 are delivered and
committed (`22e2f09`, `9b1f500`).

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

## 2. Signal-state model (two dimensions)

### 2.1 Per instrument, per decision — `signal_state` and `history_status`

Two separate fields, because "can a signal be computed" and "why not" are
different questions (F1-1 already established the four data-availability states;
F1-3 must not merge them back into one).

| `signal_state` | Definition | Participates in weights |
| --- | --- | --- |
| `insufficient_history` | fewer than `window + 1` PIT-visible valid-session observations | no |
| `ready_positive` | enough history, momentum > 0 | yes |
| `ready_non_positive` | enough history, momentum ≤ 0 | yes, with weight 0 |

`history_status` refines an instrument that cannot compute a signal:

| `history_status` | Meaning |
| --- | --- |
| `no_historical_records` | the database holds no rows for the instrument in the window at all |
| `no_pit_visible_records` | rows exist but none was public at the decision instant |
| `insufficient_history` | rows were visible, but fewer than `window + 1` valid sessions |
| `sufficient` | only for instruments with a `ready_*` signal state |

Internal immutable dataclass (not public API):

```python
@dataclass(frozen=True)
class MomentumInstrumentSignal:
    ticker: str
    market: str
    signal_state: str          # insufficient_history | ready_positive | ready_non_positive
    history_status: str        # no_historical_records | no_pit_visible_records |
                               # insufficient_history | sufficient
    visible_sessions: int
    required_sessions: int
    momentum: float | None
    raw_weight: float | None
    message: str
```

Invariants: `signal_state == "insufficient_history"` iff
`history_status != "sufficient"`; `momentum` is `None` only in that case;
`visible_sessions < required_sessions` in that case, and
`visible_sessions >= required_sessions` otherwise.

### 2.2 Per decision — `coverage_state` **and** `signal_state`

The single-enum aggregate in revision 1 was not mutually exclusive:
`partially_ready` can hold together with `ready_positive` or `ready_cash`. Split
it into two dimensions:

| `coverage_state` | Condition |
| --- | --- |
| `all_insufficient` | every instrument has `signal_state == insufficient_history` |
| `partially_ready` | at least one ready and at least one insufficient |
| `all_ready` | every instrument is ready |

| `signal_state` | Condition |
| --- | --- |
| `unavailable` | no instrument is ready (only with `coverage_state == all_insufficient`) |
| `ready_positive` | at least one ready instrument has momentum > 0 |
| `ready_cash` | at least one ready instrument, and every ready momentum ≤ 0 |

Legal combinations — and only these five:

| `coverage_state` | `signal_state` |
| --- | --- |
| `all_insufficient` | `unavailable` |
| `partially_ready` | `ready_positive` |
| `partially_ready` | `ready_cash` |
| `all_ready` | `ready_positive` |
| `all_ready` | `ready_cash` |

`all_insufficient + ready_*` and `partially_ready/all_ready + unavailable` are
invalid and must raise an internal assertion rather than being silently normalised.

Evaluation result (internal, immutable):

```python
@dataclass(frozen=True)
class MomentumEvaluation:
    signals: tuple[MomentumInstrumentSignal, ...]
    coverage_state: str       # all_insufficient | partially_ready | all_ready
    signal_state: str         # unavailable | ready_positive | ready_cash
    target_weights: dict[str, float] | None
```

`target_weights` is `None` when `signal_state == "unavailable"`; an all-zero dict
when `ready_cash`; normalised positive weights when `ready_positive`. F1-3A builds
this object; F1-3B decides what the engine does with it.

`ready_cash` is a valid strategy signal. `unavailable`/`all_insufficient` is "no
signal" and must never be interpreted as a cash strategy.

### 2.3 The first momentum decision — precise definition

The terms "first decision", "first real decision" and "first official decision"
in revision 1 were ambiguous. The definition is:

> The **first momentum decision** is the first eligible rebalance evaluation inside
> the official `StrategySpec` period, determined by the existing market-calendar,
> rebalance-frequency and anchor rules. Its PIT state is evaluated with the exact
> `as_of` returned by `_Engine._decision_instant(session)` for that session.

Consequences:

- `StrategySpec.start` is not automatically the first decision; the first trading
  session of the grid is not automatically the first decision either — only the
  first session the existing rebalance scheduler actually evaluates counts.
- A union-grid day that is not a rebalance day is never evaluated and never
  becomes the first decision.
- The decision instant is the engine's own (latest close among markets open that
  day + decision lag), not a per-instrument close and not the warm-up start.
- Warm-up sessions are never decisions: they only feed observations.

This definition governs F1-B07, F1-B27, F1-B29, F1-B47 and the initialisation of
`_has_valid_momentum_decision`.

## 3. First-decision guard

### 3.1 Abort condition

At the first momentum decision, if `coverage_state == "all_insufficient"`
(equivalently `signal_state == "unavailable"`):

```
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
observation count, and per-instrument visible counts **and history status** —
built from the real data, never a hard-coded example:

```
Momentum 回測無法開始：第一個決策時點沒有任何標的具備足夠的 PIT 歷史。
Decision date: <date>
Momentum window: <window>
Required observations: <n>
<ticker> (<market>): <visible> / <n> — <history_status>
…
回測已中止，沒有建立回測結果。
```

### 3.3 Database behaviour on abort

No `backtest_runs` row, no trades, no equity curve, no metrics, no price/FX
writes, and no "successful all-cash run". The refusal must happen before
persistence.

## 4. Later decisions

### 4.1 Some instruments lack history

A ready-positive, C ready-non-positive, B insufficient → target {A: 1.0, B: 0.0,
C: 0.0}; B records `momentum-excluded` (with its `history_status`) and does not
block A. Coverage is `partially_ready`, signal is `ready_positive`.

### 4.2 All history sufficient, all momentum ≤ 0

Example A −5 %, B −2 %, C 0 % → target `{A: 0.0, B: 0.0, C: 0.0}`; normal
rebalance and drift rules apply. Coverage is `all_ready`, signal is `ready_cash`.
This is a valid cash signal and must not abort. No anomaly — this is a normal
market outcome (see §8.4).

### 4.3 Every instrument insufficient at a later decision

Keep positions and cash, create no rebalance target, create no pending order,
sell nothing because of missing data, record an anomaly, and resume on the next
valid decision:

```
momentum-decision-skipped: <date>
all instruments have insufficient PIT-visible history;
existing positions are retained.
```

### 4.4 First decision versus later decisions, and state lifecycle

Track the distinction explicitly, e.g. `self._has_valid_momentum_decision`.

Lifecycle:

| Event | Value |
| --- | --- |
| `_Engine` construction | `False` |
| evaluation with `signal_state in ("ready_positive", "ready_cash")` | set `True` |
| evaluation with `signal_state == "unavailable"` | unchanged |
| end of `run_engine()` | discarded with the `_Engine` instance |

Rules:

- The flag is **per run**. Every `run_engine()` creates a new `_Engine`, so no
  reset code is needed and no state may leak between runs; it is never persisted
  and never derived from "a trade happened" or "the portfolio holds shares".
- It must never be set from a partial or failed evaluation.
- `ready_cash` counts as a completed evaluation (the strategy did produce a
  signal); `unavailable` does not.
- Because the flag lives in the engine, a reused `BacktestRun` (idempotent hit)
  never re-enters the guard.

## 5. Valid-session observations

### 5.1 Problem

`DataAccess.inspect_price_history()` counts PIT-visible points by date but does
not verify that each `price_date` is a trading session on the instrument's own
market calendar. A stray holiday or non-session row could inflate the count and
make a short history look ready.

### 5.2 Required definition

An observation counts only when **all** of the following hold:

1. `price_date` ≤ the decision date;
2. `available_at` ≤ the decision instant;
3. `price_date` is a session on **that instrument's** market calendar;
4. the value is usable under §5.3;
5. each `price_date` is counted once.

Never use another market's calendar for an instrument.

### 5.3 What "usable" means

Price selection follows the existing momentum convention (`_valuation_price`
semantics) and is fixed here so the implementation cannot choose silently:

1. Use `adj_close` when it is present and valid.
2. If `adj_close` is present but **invalid** (non-finite, ≤ 0), the observation is
   **excluded** and an anomaly `momentum-invalid-price-excluded: <ticker> <date>`
   is recorded. Do **not** silently fall back to `close` in that case — a broken
   adjusted series must not be replaced by a different price convention.
3. If `adj_close` is `None` (the vendor did not supply it), use `close`, which is
   the existing raw-price fallback; record it once as `raw-price-fallback` in the
   normal anomaly stream (the engine already has this concept).
4. A usable value must be finite and strictly positive. `NaN`, `±inf`, `0` and
   negative prices are never observations.
5. Never interpolate, forward-fill, backfill or otherwise fabricate a value.
6. This section changes observation **selection** only; it does not change the
   momentum formula, execution price or valuation.

### 5.4 Non-session prices

PIT-visible rows whose date is not a session for the instrument:

- never count toward `window + 1`;
- never act as momentum start or end point;
- never fill a shortfall;
- record a distinguishable anomaly, e.g.
  `momentum-non-session-price-excluded: LLY 2024-01-01 is not a US trading session.`

Exclude and continue rather than abort. This rule affects momentum observation
selection only; execution and valuation keep their existing behaviour.

### 5.5 Duplicate dates

When a date has several versions, keep the repository's PIT revision choice, then
de-duplicate by session date. Different revisions of one date are one
observation.

### 5.6 Shared logic

Preflight and engine must use the same valid-session and price-validity
definition — never preflight 21 sessions while the engine sees 19, and never
`ready` in preflight with `insufficient` in the engine. Put session filtering,
price selection and counting in one shared helper used by both sides.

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

Warm-up supplies only the observations the first momentum decision needs, e.g.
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

### 8.1 Split the work across F1-3A and F1-3B

The revision-1 sketch mixed both batches. The split is now binding.

**F1-3A — evaluation only, no behaviour change.** It may:

1. add per-instrument signal evaluation (`_evaluate_momentum_signals(session)`);
2. add the internal `MomentumInstrumentSignal` / `MomentumEvaluation` dataclasses;
3. distinguish the three `signal_state` values and the four `history_status` values;
4. compute `coverage_state`, `signal_state` and `target_weights`;
5. expose the evaluation to the engine's decision function without changing its
   outcome;
6. add tests F1-B08…F1-B13 and F1-B45.

F1-3A must **not** add `_has_valid_momentum_decision`, must not add
`MomentumHistoryUnavailableError`, must not change rebalance or pending-order
behaviour, must not touch `Preflight`, `DataAccess`, `runner.py` or the GUI. The
existing decision outcome must stay byte-identical, which is proven by the
existing engine/pit/runner suites still passing.

Illustrative shape (not literal):

```python
# F1-3A: pure evaluation, no engine-state mutation
evaluation = self._evaluate_momentum_signals(session)
```

**F1-3B — behaviour.** It turns an evaluation into engine action:

| Evaluation | Engine behaviour |
| --- | --- |
| `coverage_state == all_insufficient` at the first decision | raise `MomentumHistoryUnavailableError` |
| `coverage_state == all_insufficient` at a later decision | record `momentum-decision-skipped`, return `None` |
| `signal_state == ready_positive` | return the normalised weight dict |
| `signal_state == ready_cash` | return the all-zero weight dict |

```python
# F1-3B
if evaluation.coverage_state == ALL_INSUFFICIENT:
    if not self._has_valid_momentum_decision:
        raise MomentumHistoryUnavailableError(...)
    self._anomaly(...)
    return None
self._has_valid_momentum_decision = True
return evaluation.target_weights
```

No side effects in evaluation: anomaly recording, engine-state updates
(`_has_valid_momentum_decision`, caches) and order handling all belong to the
caller (F1-3B), so a retried or repeated evaluation cannot emit duplicate
anomalies or flip state.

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

### 8.4 Anomalies versus signal diagnostics

Anomalies describe **data problems**, not normal market outcomes:

| Event | Stream |
| --- | --- |
| instrument has `insufficient_history` (individually) | anomaly `momentum-excluded: … (<history_status>)` |
| all instruments insufficient at a later decision | anomaly `momentum-decision-skipped: …` |
| PIT-visible non-session price | anomaly `momentum-non-session-price-excluded: …` |
| invalid `adj_close` excluded under §5.3 | anomaly `momentum-invalid-price-excluded: …` |
| `ready_cash` (valid signal, all momentum ≤ 0) | **no anomaly**; optional diagnostic only, clearly separated from the anomaly list |

Keep `_anomaly()` deduplication, but do not collapse everything into
`momentum-excluded`, and never let a normal negative-momentum signal inflate the
anomaly count that the audit reads as data quality.

## 9. Preflight and application service

### 9.1 Role

`preflight_momentum()` stays a read-only pre-check; F1-3 must not make it the
engine's only guard.

### 9.2 States

Keep the F1-2 states — `no_historical_records`, `no_pit_visible_records`,
`insufficient_history`, `calendar-fallback`, `ready` — but `ready` must rest on
the same valid-session and price-validity definition as the engine (§5.2–5.6).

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

New file `tests/test_f1_momentum_engine_guard.py` (F1-B01…F1-B48).

### A. First-decision guard

| ID | Test | Expected |
| --- | --- | --- |
| F1-B01 | single instrument with no history | abort, no run |
| F1-B02 | several instruments, none with history | abort, no run |
| F1-B03 | history exists but nothing PIT-visible | abort, no run |
| F1-B04 | all instruments have fewer than `window + 1` visible points | abort, no run |
| F1-B05 | one ready, others insufficient | no abort |
| F1-B06 | one ready but momentum ≤ 0 | allow the cash signal |
| F1-B07 | first decision day is a holiday; signal only on the next session | judged at the real first decision (§2.3) |

### B. Signal states and dimensions

| ID | Test | Expected |
| --- | --- | --- |
| F1-B08 | all instruments insufficient | `coverage_state=all_insufficient`, `signal_state=unavailable` |
| F1-B09 | all sufficient, all momentum negative | `all_ready` + `ready_cash` |
| F1-B10 | all momentum zero | `all_ready` + `ready_cash` |
| F1-B11 | some positive, some non-positive, all ready | `all_ready` + `ready_positive`, positives normalised |
| F1-B12 | some insufficient, others positive | `partially_ready` + `ready_positive` |
| F1-B13 | some insufficient, the rest non-positive | `partially_ready` + `ready_cash` — the dimensions are not conflated |
| F1-B45 | invalid `adj_close` with a usable `close` | observation excluded, `momentum-invalid-price-excluded`, no silent fallback |
| F1-B46 | `adj_close` absent, `close` valid | raw fallback used and recorded once |
| F1-B47 | first grid day is not a rebalance day | no evaluation; the first real decision is the first rebalance session |
| F1-B48 | two `run_engine()` calls in one process | `_has_valid_momentum_decision` starts `False` again; no leakage |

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
- Non-session prices and invalid adjusted closes never enter the momentum window.
- `coverage_state` and `signal_state` are reported separately and their legal
  combinations are the five listed in §2.2.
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

- **F1-3A — Signal evaluation and dimensions** (only the list in §8.1):
  per-instrument evaluation, `signal_state` / `history_status`,
  `coverage_state` / `signal_state`, `MomentumEvaluation`, tests F1-B08…F1-B13,
  F1-B45 and the evaluation half of F1-B47. **No** guard, no exception, no
  rebalance/pending-order change, no preflight/DataAccess/GUI change.
- **F1-3B — Engine guard**: `_has_valid_momentum_decision`, the
  `MomentumHistoryUnavailableError` refusal, later-decision skip, positions and
  pending orders protected, F1-B01…F1-B07, F1-B14…F1-B19, F1-B40…F1-B44, F1-B48.
- **F1-3C — Valid-session observations**: market-session filtering, price
  validity (§5.3), PIT revision de-duplication, one shared counting helper,
  F1-B22, F1-B23, F1-B25, F1-B46.
- **F1-3D — Preflight/multi-market alignment**: union-grid first decision day,
  `_decision_instant()`, fix or explicitly limit the preflight, F1-B26…F1-B30.
- **F1-3E — Regression and acceptance**: remaining F1-B tests, full suite,
  EQUAL/FIXED fingerprints, `docs/development/v24_evidence/F1-3.md`, review ZIP
  and SHA-256.

Start with F1-3A → F1-3B before touching preflight and data access, so strategy
semantics and observation definitions are validated separately.

## 14. Deliverables

At least:

```
docs/development/v24_evidence/F1-3.md
tests/test_f1_momentum_engine_guard.py
```

Add a shared observation helper only if it avoids duplication. `F1-3.md` records:
files and locations changed; the original defect and the fix; the two dimensions
and their legal combinations; first-decision versus later-decision handling; the
`_has_valid_momentum_decision` lifecycle; non-session and invalid-price handling;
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

## 16. Cautions recorded from the F1-2 review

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

## 17. Revision record

- **Revision 2 (2026-11-23, m15015 review)**: P1 split the aggregate state into
  `coverage_state` + `signal_state` with five legal combinations; P2 defined the
  first momentum decision precisely; P3 made the F1-3A/F1-3B boundary binding
  (evaluation must be side-effect free); 3.1 separated anomalies from signal
  diagnostics (`ready_cash` is not an anomaly); 3.2 fixed the price-validity and
  `adj_close` rules; 3.3 kept `history_status` separate from `signal_state`; four
  tests added (F1-B45…F1-B48), so the suite is F1-B01…F1-B48.
