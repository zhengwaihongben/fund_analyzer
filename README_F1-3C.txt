F1-3C review package

Source commit : 8d1832b (implementation) / 84e549e (evidence counts)
Archive       : fund_analyzer_F1-3C_review.zip, built with `git archive` from the
                packaging commit that follows 84e549e.
Contents      : the full source tree plus CHANGES_F1-3C.diff (net diff 838a5b6..8d1832b)
                and README_F1-3C.txt (this file).

What changed since the rejected package
 1. tests/test_f1_momentum_observations.py - F1-B19b now causes the insufficiency
    with real data (RolledBackAccess deletes the pre-start rows once), and the
    new test pins one anomaly per (ticker, kind, date).
 2. docs/development/v24_evidence/F1-3.md - consolidated F1-3A/B/C evidence.
 3. SHA256SUMS_F1-3B.txt is tracked; .gitignore no longer hides delivery files.
 4. fa/application/backtesting.py - docstring states the shared decision_instant
    predicate and collect_observations for the warm-up count.
 5. docs/development/v24_evidence/F1-3C.md - section 6 now separates
    no_historical_records from calendar-fallback correctly.
 6. fa/backtesting/engine.py - _momentum_price() is documented as a test double;
    excluded-row anomalies are de-duplicated per (ticker, kind, date).

Verification (Python 3.10.9, Windows)
  tests.test_f1_momentum_observations : Ran 13 tests ... OK
  seven-module focused regression     : Ran 147 tests ... OK
  unittest discover                   : Ran 1218 tests in 85.140s ... OK
  compileall                          : exit 0
  git diff --check                    : exit 0

The SHA-256 of this archive is recorded in SHA256SUMS_F1-3C.txt in the repository
(a ZIP cannot contain a digest of itself), together with the source commit.
