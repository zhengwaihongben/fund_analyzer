F1-3C review package
====================
This archive is a plain ``git archive`` of the packaging commit on branch
``main``.  It contains the implementation and evidence of Stage F1-3C:

  fa/backtesting/momentum_observations.py   new shared observation predicate
  fa/backtesting/engine.py                  evaluation + anomaly de-duplication
  fa/backtesting/data_access.py             warm-up count uses the predicate
  fa/application/backtesting.py             accurate preflight docstring
  tests/test_f1_momentum_observations.py    12 tests (B19b real data, B20..B30)
  docs/development/v24_evidence/F1-3.md     consolidated Stage F1-3 evidence
  docs/development/v24_evidence/F1-3B.md    accepted batch record
  docs/development/v24_evidence/F1-3C.md    batch record

Companion files in the archive root:

  CHANGES_F1-3C.diff  - the net diff of the whole F1-3C rework
                        (git diff 838a5b6..packaging commit)
  README_F1-3C.txt    - this file

Verification in the tree at that commit (Python 3.10.9):

  python -m unittest tests.test_f1_momentum_observations      -> 12 tests OK
  focused regression (7 modules)                              -> 126 tests OK
  python -m unittest discover -s tests -t .                   -> 1217 tests OK (92.7 s)
  python -m compileall -q fa tests scripts fund_analyzer.py \
      fund_analyzer_gui.py                                    -> exit 0
  git diff --check (new files staged with git add -N)         -> exit 0

A ZIP cannot contain its own SHA-256; the digest is recorded in
``SHA256SUMS_F1-3C.txt`` in the source repository at the commit that
follows this packaging commit.
