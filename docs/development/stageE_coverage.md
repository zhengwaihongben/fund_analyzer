# Stage E — core module coverage (stdlib tracer)

Measured by `scripts/coverage_core.py` with `sys.settrace` while running the
whole `unittest` suite in-process, because the project does not depend on the
`coverage` package. **Line coverage only, not branch coverage.**

- Generated: 2026-11-29T06:40:05+00:00
- Python: 3.10.9
- Tests run: 1705, failures: 0, errors: 0
- GUI tests excluded from the measurement: test_gui (Tk teardown aborts the interpreter under `sys.settrace`); the second tier `scripts/gui_coverage.py` measures `fa/gui/*` in one process per GUI test module.
- Threshold: 90%

| Module | Executable lines | Executed | Coverage |
| --- | --- | --- | --- |
| `fa/analysis/returns/base.py` | 160 | 157 | 98.1% |
| `fa/analysis/returns/equity.py` | 14 | 14 | 100.0% |
| `fa/analysis/returns/etf.py` | 22 | 22 | 100.0% |
| `fa/analysis/returns/bond_etf.py` | 14 | 14 | 100.0% |
| `fa/analysis/returns/cash.py` | 39 | 39 | 100.0% |
| `fa/analysis/returns/fx.py` | 12 | 12 | 100.0% |
| `fa/analysis/valuation/portfolio_valuation.py` | 43 | 43 | 100.0% |
| `fa/analysis/nav_estimator.py` | 291 | 290 | 99.7% |
| `fa/analysis/valuation_dates.py` | 35 | 35 | 100.0% |
| `fa/utils/data_quality.py` | 78 | 78 | 100.0% |

- **Total (documented target set): 704/708 = 99.4%**

Every core module meets the 90% threshold.

## Missing executable lines

Line numbers reported by the tracer as executable but never executed.
Use them to aim the new tests; the gate is per module, not aggregate.

| Module | Missing | Line numbers |
| --- | --- | --- |
| `fa/analysis/returns/base.py` | 3 | 45, 227, 237 |
| `fa/analysis/nav_estimator.py` | 1 | 362 |
| `fa/backtesting/engine.py` | 59 | 96, 127, 129, 131, 133, 204, 206, 209, 211, 213, 239, 243, 248, 252, 254, 278, 284, 334, 461, 493, 502, 535, 545, 555, 566, 567, 587, 746, 751, 752, 791, 792, 796, 837, 839, 845, 848, 858, 861, 924, 926, 933, 936, 967, 968, 969, 972, 973, 974, 976, 980, 981, 985, 987, 990, 994, 1047, 1050, 1054 |
| `fa/backtesting/metrics.py` | 5 | 30, 31, 40, 60, 67 |
| `fa/backtesting/runner.py` | 8 | 184, 185, 247, 416, 418, 501, 535, 543 |
| `fa/backtesting/benchmark.py` | 10 | 74, 155, 157, 166, 201, 204, 205, 225, 228, 229 |
| `fa/backtesting/data_access.py` | 10 | 110, 131, 142, 145, 154, 157, 160, 166, 270, 337 |
| `fa/backtesting/models.py` | 45 | 44, 204, 221, 274, 304, 306, 317, 318, 319, 327, 347, 349, 392, 474, 483, 489, 522, 538, 596, 610, 617, 649, 661, 676, 698, 702, 707, 712, 726, 800, 814, 816, 820, 839, 862, 899, 983, 986, 991, 995, 1001, 1005, 1008, 1011, 1017 |
| `fa/data/price_pipeline.py` | 26 | 111, 112, 122, 123, 156, 183, 256, 295, 318, 327, 328, 360, 362, 388, 400, 401, 415, 416, 436, 438, 454, 455, 457, 458, 472, 473 |
| `fa/data/fx_pipeline.py` | 19 | 162, 183, 271, 396, 405, 406, 407, 409, 410, 451, 452, 475, 476, 478, 479, 501, 502, 538, 539 |

## Additional modules (information only, not part of the documented gate)

| Module | Executable lines | Executed | Coverage |
| --- | --- | --- | --- |
| `fa/backtesting/costs.py` | 49 | 49 | 100.0% |
| `fa/backtesting/engine.py` | 616 | 557 | 90.4% |
| `fa/backtesting/metrics.py` | 111 | 106 | 95.5% |
| `fa/backtesting/runner.py` | 180 | 172 | 95.6% |
| `fa/backtesting/benchmark.py` | 111 | 101 | 91.0% |
| `fa/backtesting/data_access.py` | 119 | 109 | 91.6% |
| `fa/backtesting/models.py` | 600 | 555 | 92.5% |
| `fa/data/price_pipeline.py` | 239 | 213 | 89.1% |
| `fa/data/fx_pipeline.py` | 246 | 227 | 92.3% |

- Extra set: 2089/2271 = 92.0%
