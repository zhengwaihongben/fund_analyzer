F1-3C review package
====================
This archive is a plain `git archive` of commit 72b3896

  "F1-3 evidence: name the archive commit via the package README"
  (cumulative F1-3C rework: data-caused skip test, anomaly de-duplication,
   F1-3B closers, consolidated F1-3 evidence)

Contents of note:

  fa/backtesting/momentum_observations.py       new shared observation predicate
  fa/backtesting/engine.py                      evaluation, anomaly de-duplication
  fa/backtesting/data_access.py                 warm-up count uses the predicate
  fa/application/backtesting.py                 accurate preflight docstring
  tests/test_f1_momentum_observations.py        12 tests (B19b real data, B20..B30)
  docs/development/v24_evidence/F1-3.md         consolidated Stage F1-3 evidence
  docs/development/v24_evidence/F1-3B.md        accepted batch record
  docs/development/v24_evidence/F1-3C.md        batch record
  CHANGES_72b3896.diff  - that commit's diff (git show --stat --patch)
  README_F1-3C.txt    - this file

Verification in the tree at that commit (Python 3.10.9):
  tests.test_f1_momentum_observations               -> 12 tests OK
  focused regression (7 modules)                    -> 126 tests OK
  unittest discover -s tests -t .                   -> 1217 tests OK (92.7 s)
  compileall -q fa tests scripts ...                -> exit 0
  git diff --check (new files via git add -N)       -> exit 0

The ZIP cannot contain its own digest; SHA-256 is in SHA256SUMS_F1-3C.txt
at the next commit.
