F1-3C review package
====================
This archive is a plain `git archive` of commit 38e6fb7

  F1-3C rework: data-caused skip test, de-duplicated anomalies,
  F1-3B closers

It contains the implementation, the tests, the consolidated Stage F1-3
evidence (`docs/development/v24_evidence/F1-3.md`), the batch records
(`F1-3B.md`, `F1-3C.md`) and, in the archive root:

  CHANGES_38e6fb7.diff  - that commit's diff (git show --stat --patch)
  README_F1-3C.txt    - this file

Verification in the tree at that commit (Python 3.10.9):
  tests.test_f1_momentum_observations               -> 12 tests OK
  focused regression (7 modules)                    -> 126 tests OK
  unittest discover -s tests -t .                   -> 1217 tests OK (92.7 s)
  compileall -q fa tests scripts ...                -> exit 0
  git diff --check (new files via git add -N)       -> exit 0

The SHA-256 of this ZIP cannot live inside it; it is recorded in
SHA256SUMS_F1-3C.txt at the following commit.
