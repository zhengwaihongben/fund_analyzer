F1-3C review package

Source commit : 184f572 (all F1-3C changes since the rejected package)
Archive       : fund_analyzer_F1-3C_review.zip, built with `git archive` from the
                packaging commit that follows this README.

Contents      : the full source tree, CHANGES_F1-3C.diff (net diff 838a5b6..184f572)
                and README_F1-3C.txt (this file).  Earlier checksums
                (SHA256SUMS_F1-1/2/3A/3B/3_spec.txt) travel with the tree; only
                SHA256SUMS_F1-3C.txt itself is export-ignored, because an archive
                cannot contain its own digest.

Responses to the review of the rejected package
 1. F1-B19b no longer mocks the evaluation: RolledBackAccess deletes the stored
    rows before the second decision, so the engine itself reports
    all_insufficient; the due pending order still executes on its original session.
 2. Anomalies are de-duplicated per (ticker, kind, date) and that behaviour is
    pinned by test_excluded_rows_are_reported_once_per_date.
 3. F1-3B closers: docs/development/v24_evidence/F1-3.md (consolidated),
    SHA256SUMS_F1-3B.txt tracked, fa/application/backtesting.py docstring names
    decision_instant() and collect_observations(), F1-3B.md marked accepted.
 4. Delivery files: CHANGES_F1-3C.diff and README_F1-3C.txt are inside the ZIP;
    the archive digest is tracked in SHA256SUMS_F1-3C.txt in the repository.
 5. F1-3C.md section 6 corrected: an empty database yields
    no_historical_records with the quoted message; calendar-fallback is the
    preflight answer when the warm-up start falls in an uncovered year (2022).
 6. Non-blocking: _momentum_price() is documented as a test double; the calendar
    parameter is typed; duplicate-date and observation_summary() now have tests.

Verification (Python 3.10.9, Windows)
  tests.test_f1_momentum_observations : Ran 15 tests ... OK
  seven-module focused regression     : Ran 130 tests ... OK (32+18+19+15+30+13+3)
  unittest discover                   : Ran 1220 tests in 81.010s ... OK
  compileall                          : exit 0
  git diff --check                    : exit 0
