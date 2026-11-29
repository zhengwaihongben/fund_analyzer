# Stage E — GUI module coverage (second tier)

Measured by `scripts/gui_coverage.py`, one child process per
`tests/test_gui*.py` module because Tk teardown aborts `sys.settrace` in a
single process. **Line coverage only, not branch coverage.**

- Generated: 2026-11-29T07:38:49+00:00
- Python: 3.10.9
- GUI test modules: 24
- Tests run: 380, failures/errors: 0
- Thresholds: aggregate 60%, per module 30%, minimum 328 tests

| Module | Executable lines | Executed | Coverage | Status |
| --- | --- | --- | --- | --- |
| `fa/gui/app.py` | 526 | 312 | 59.3% | ok |
| `fa/gui/backtest_window.py` | 1059 | 889 | 83.9% | ok |
| `fa/gui/bundle_verify_window.py` | 96 | 76 | 79.2% | ok |
| `fa/gui/crash.py` | 26 | 22 | 84.6% | ok |
| `fa/gui/data_management_window.py` | 300 | 253 | 84.3% | ok |
| `fa/gui/experiment_window.py` | 555 | 457 | 82.3% | ok |
| `fa/gui/formatting.py` | 269 | 252 | 93.7% | ok |
| `fa/gui/history_window.py` | 267 | 222 | 83.1% | ok |
| `fa/gui/launcher.py` | 44 | 32 | 72.7% | ok |
| `fa/gui/multi_run_comparison_window.py` | 131 | 124 | 94.7% | ok |
| `fa/gui/navigation.py` | 86 | 72 | 83.7% | ok |
| `fa/gui/post_market.py` | 151 | 132 | 87.4% | ok |
| `fa/gui/qdii_estimate.py` | 283 | 250 | 88.3% | ok |
| `fa/gui/research_canvas.py` | 184 | 174 | 94.6% | ok |
| `fa/gui/run_comparison_window.py` | 220 | 205 | 93.2% | ok |
| `fa/gui/strategy_window.py` | 379 | 275 | 72.6% | ok |
| `fa/gui/validation_window.py` | 445 | 367 | 82.5% | ok |
| `fa/gui/worker.py` | 127 | 109 | 85.8% | ok |

- **Total: 4223/5148 = 82.0%**

Every GUI module meets the per-module threshold and the aggregate gate.

## Relation to `scripts/coverage_core.py`

The core gate measures ten financial modules at 90 % in a single process and
excludes `tests/test_gui*`: Tk teardown under `sys.settrace` aborts the
interpreter (`Tcl_AsyncDelete`). This second tier covers `fa/gui/*.py` by
running each GUI test module in its own process, which costs a GUI suite run
and is therefore reserved for the release gate, not every batch delivery.
GUI code has no bearing on backtesting or analysis semantics, so thresholds
are lower: 60 % aggregate and 30 % per module.
