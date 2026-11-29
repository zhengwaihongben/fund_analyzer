# Test runner — one test module per child process

`scripts/run_tests_parallel.py` runs the whole `unittest` suite with **one test
module per child process**, so independent modules overlap on the CPU instead of
queueing behind each other in a single interpreter. It is standard library only
(`subprocess`, `concurrent.futures`, `threading`, `argparse`) and exists because
the in-process command below is far slower than the sum of its modules divided by
the core count: on 2026-11-30 the same tree went from 2,424 tests / 146 modules
to 2,526 tests / 151 modules (the t60 milestone baseline) and needed 1378 s in one
interpreter, 714 s at `--jobs 4` and 632 s at `--jobs 8` (12 cores, another lane
also running a test suite, so every number here is a pessimistic upper bound —
the suite needed 686 s in one process on an idle machine). The tree has since
grown to 159 modules / 2,654 tests (same day, QDII-D4 and the M5 lanes), so treat
the counts below as the baseline of a specific measurement, not a live constant.

The floor is not the core count but the heaviest single module:
`tests.test_research_bundle` alone needs ~295 s, `tests.test_verify_research_bundle`
~168 s and `tests.test_compare_runs_cli` ~111 s, so no schedule can finish the
suite in under ~300 s on this hardware (see [Limits](#limits)).

Measured speedup against the same 1378 s single-process run: **2.52× at
`--jobs 8`** (546.8 s with heavy-first dispatch) and **1.93× at `--jobs 4`**
(713.5 s). The 2× figure holds only at `--jobs 8`; at four workers the wall
clock is still dominated by the heaviest module, not by the worker count.

Nothing about the tests changes: the runner reuses
`unittest.TestLoader().loadTestsFromName("tests.<module>")`, which is exactly
what `discover` does per module (including a module's `load_tests` hook), and it
compares the four counters of every module. The only difference is which
process owns which module and that the wall clock is shorter.

## Usage

```console
cd fund_analyzer

# the official single-process reference (slow: 23 min on the load described above)
python -m unittest discover -s tests -t .

# everything, min(8, os.cpu_count()) modules at a time
python scripts/run_tests_parallel.py

# a fixed number of workers; --jobs 1 is the parity reference for the official run
python scripts/run_tests_parallel.py --jobs 4
python scripts/run_tests_parallel.py --jobs 1 > _j1.log 2>&1

# only some modules (comma separated globs over `test_*` or `tests.test_*`)
python scripts/run_tests_parallel.py --jobs 4 --modules 'test_gui*'
python scripts/run_tests_parallel.py --modules 'test_gui_startup,test_utils'

# one module, exactly as a child sees it (debugging a single module)
python scripts/run_tests_parallel.py --single-module tests.test_gui_startup
```

`--jobs` defaults to `min(8, os.cpu_count())`. Higher values are allowed but
oversubscribe the machine (every worker is a full interpreter, and the GUI
modules also start Tk child processes), so the practical ceiling is the core
count.

| Flag | Meaning |
| --- | --- |
| `--jobs N` | modules to run at once (default `min(8, cpu_count)`) |
| `--modules GLOB[,GLOB…]` | only modules whose `test_*` name or `tests.test_*` dotted name matches one of the globs |
| `--failfast` | stop *scheduling* new modules after the first failed one; modules already running finish, the rest are listed as 未執行 |
| `--serial-modules LIST` | comma separated modules that must run alone (see below); empty by default |
| `--timeout SECONDS` | per-module child timeout (default 900); a timeout is reported as FAILED, never silently green |
| `--single-module MODULE` | run exactly one dotted module through the normal child path |

## Output

Progress goes to **stdout**, one line per finished module, then the report:

```text
[  1/146] ok     tests.test_gui_backtest_view (64 tests, 109.5s)
[  2/146] ok     tests.test_compare_runs_cli (9 tests, 138.2s)
[  3/146] ok     tests.test_g5_readonly (11 tests, 116.1s)
[  4/146] ok     tests.test_validation_run (11 tests, 106.3s)
[  5/146] ok     tests.test_verify_research_bundle (7 tests, 249.0s)
...
module                          tests  fail   err  skip     secs  status
tests.test_analysis                11     0     0     0    39.02  ok
tests.test_gui_backtest_view       64     0     0     0   109.51  ok
...
----------------------------------------------------------------------------
TOTAL: 146 modules, 2426 tests, 0 failures, 0 errors, 1 skipped, 776.6s wall, 4 jobs
RESULT: 2426 tests, 0 failures, 0 errors, 1 skipped, 776.6s, 4 jobs
```

(verbatim head and tail of a real `--jobs 4` run; 2426 = the 2424 tests of the
measured snapshot plus the two tests this runner gained afterwards.)

A failing module adds a `失敗明細` block between the table and `TOTAL`, with the
dotted ids and the child's stderr tail:

```text
失敗明細:
  tests.test_reports_history: 1 failures, 0 errors
    tests.test_reports_history.HistoryComparisonTests
    stderr 尾 10 行:
      ...
      FileNotFoundError: [WinError 2] 系統找不到指定的檔案。: '...\fa_testrun_dak1ulgb\tmplo7ururg\gui.db-wal'
```

The last line is a stable, machine-readable contract:

```text
RESULT: <tests> tests, <failures> failures, <errors> errors, <skipped> skipped, <seconds>s, <jobs> jobs
```

```console
Select-String -Path _j4.log -Pattern '^RESULT: '
```

`TOTAL:` adds the module count and the wall time; the two lines report the same
four counters.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | every module green (no failure, no error, nothing skipped by `--failfast`) |
| `1` | at least one failure/error, a crashed child, a timed-out module, or modules left unscheduled by `--failfast` |
| `2` | the runner itself could not run: bad flag, unknown module/glob, unknown `--serial-modules` entry, unreadable `tests/` directory |

An empty selection is never green, and a module that produced no parseable
result is never green — a broken child must not be mistaken for a passing one.

## The child contract

`scripts/_parallel_child.py <dotted.module>` is the only thing the parent
starts. It

1. inserts the repository root at the front of `sys.path` (the parent runs it
   with `cwd` = repository root, like the official command),
2. loads `tests.<module>` with `unittest.TestLoader().loadTestsFromName`,
3. runs it with `unittest.TextTestRunner(stream=sys.stdout, verbosity=1)`, so
   the child's stdout is the ordinary unittest stream a person can read,
4. prints one final line and leaves through `os._exit()` **after flushing**:

```text
MODULE_RESULT: tests=12 failures=0 errors=0 skipped=2 seconds=3.42
```

Child exit codes: `0` green, `1` failures or errors, `2` the module could not be
loaded. The parent trusts the `MODULE_RESULT` line first and only falls back to
the `Ran N tests` + `OK`/`FAILED (…)` summary when the line is missing (for
example a hand-run `python -m unittest tests.x`); a structured line that appears
twice is resolved by taking the last one.

`os._exit` is deliberate: Tk teardown and lingering `after()` callbacks can
abort an interpreter *after* the counts were printed, which would turn a green
module into a crashed child. `scripts/_gui_coverage_child.py` leaves the same
way for the same reason.

The parent maps the child's outcome to a module result **fail-closed**:

| Child outcome | Module result |
| --- | --- |
| `MODULE_RESULT` with 0 failures/errors and exit `0` | ok |
| failures or errors > 0 | FAILED, with the dotted ids from `FAIL:`/`ERROR:` lines |
| exit code not in `{0, 1}` (crash, `SystemExit(2)`, access violation) | FAILED, keeps any counts the child printed, plus the last 10 stderr lines |
| exit code `1` with zero counters | FAILED (never green) |
| no result line and no unittest summary | FAILED with `errors=1` and the last 10 stderr lines |
| child cannot be started / exceeds `--timeout` | FAILED with the reason; the runner does not raise |

## Isolation

Every child gets a fresh `tempfile.mkdtemp(prefix="fa_testrun_")` directory with
`TEMP`, `TMP` and `TMPDIR` pointed at it; the directory is removed after the
child exits. Test modules write config snapshots, exports and GUI artifacts
through `tempfile`, and two processes sharing one temp root can pick the same
name in the same millisecond — the private temp root makes the parallel run byte
for byte as isolated as the serial one, and a crashed child leaves its debris in
one directory that is deleted anyway.

Nothing else about the environment changes: same `sys.executable`, same `cwd`
(repository root), same `sys.path` story (`tests` is imported as a package from
the root, as under `discover`), no `PYTHONPATH` rewriting, no `chdir`. The one
test module that inspects the production database
(`tests/test_production_db_guard.py`) re-hashes it before and after, so it also
verifies that the parallel run stays read-only.

## Order of dispatch

1. `--serial-modules` (empty by default), one at a time, with no pool alive;
2. the modules in `DEFAULT_HEAVY_MODULES`, as workers become free;
3. everything else, in discovery order.

The order is a scheduling hint only — every module still runs exactly once, in
its own process — so it cannot change the four counters; only *when* a module
starts changes. It matters because the wall clock is the start of the last
module plus its duration: alphabetical dispatch left
`tests.test_research_bundle` (~#120 of 146) and
`tests.test_verify_research_bundle` (last) for the end, so 295 s and 168 s were
appended to the tail after the workers had drained. Measured on the same
snapshot with the same 8 jobs: 631.6 s alphabetical vs 546.8 s heavy-first (that
second run also shared the box with a concurrent single-process run, so the real
gain is larger).

`DEFAULT_HEAVY_MODULES` is a measured list, not a guess: it names the eight
modules that dominate the wall clock (research bundle export and verify, the CLI
comparison, the two GUI load tests, the read-only guard, validation and reports
history). An entry that no longer exists is ignored, so a rename cannot break
the run — a stale list only makes it slower.

## Which modules must run serially

The default `--serial-modules` list is **empty**, and that is not laziness: each
module already runs in its own process, so an in-process singleton (a patched
`os.environ`, a warmed cache, a registry) cannot leak from one module into
another — that is exactly the leak that forces serial runs in a shared-process
runner such as `pytest-xdist --dist loadscope`-style setups. Measured parity
confirms it: on the same snapshot `--jobs 1` (2223.4 s) and `--jobs 4` (713.5 s)
both report `2424 tests, 0 failures, 0 errors, 1 skipped`, exactly the numbers of
the official single-process command (`Ran 2424 tests in 1378.174s`, `OK
(skipped=1)`).

A module belongs on the serial list only when it contends for something that is
**global to the machine rather than the process**:

1. it binds a fixed TCP port, a fixed named pipe or a fixed mutex (a second
   instance at the same time fails with "address already in use" rather than
   exercising the test);
2. it writes a **fixed path outside temp** (a checked-in file, an artifact under
   the repository, the production database) — two instances would race on the
   same bytes even though they are separate processes;
3. it measures wall-clock time against a hard budget, or asserts on free space /
   free memory / process counts, which a 4–8-way parallel load distorts;
4. it drives a machine-global GUI or OS resource (a single shared display
   server, a global clipboard, a system-wide tray icon) that cannot exist twice.

The GUI modules in this repository do **not** qualify: Tk is per-process on
Windows, they create their own hidden windows and destroy them, and
`tests/test_gui_startup.py` spawns its own short-lived children. They are slow,
not exclusive, and they are the main reason the parallel runner is worth it.

### Modules that measure wall-clock time

Six modules assert on a hard budget for a GUI close or refresh (criterion 3):
`tests/test_gui_backtest_view.py` (2.2 s), `tests/test_gui_data_management.py`
(2.5 s), `tests/test_gui_export_worker.py` (2.5 s),
`tests/test_gui_lifecycle.py` (2.6 s), `tests/test_gui_worker.py`
(`MAX_CLOSE_SECONDS + 0.5`) and `tests/test_reports_history.py` (2.5 s and
3.0 s). They were green in most runs measured for this document, but all three
Tk failures seen so far came from this group (see
[Limits](#limits)), so they are the first candidates for the serial list when a
machine is loaded or when a run turns one of them red:

```console
python scripts/run_tests_parallel.py --jobs 8 \
    --serial-modules 'test_reports_history,test_gui_backtest_view'
```

While measuring this runner, one `--jobs 8` run that shared the box with a second
full suite did turn `tests/test_reports_history` red — not on a budget, but on a
*product* race: `FileNotFoundError: …\gui.db-wal` from
`fa/data/database/connection.py:167`
(`wal_size = wal.stat().st_size if wal.exists() else 0`). The WAL file can be
removed between `exists()` and `stat()` when the last writer closes, so a
read-only open races with a close in another thread. That TOCTOU lives in `fa/`,
is independent of this runner and is only *exposed* by the extra load;
serialising the module narrows the window, fixing `connection.py` closes it.

Pin a module — and say which of the four reasons applies in the commit message —
with:

```console
python scripts/run_tests_parallel.py --jobs 4 --serial-modules test_some_global_resource
```

Serial modules run **first, one at a time, with no pool alive**; only after the
last one finishes does the parallel phase start. They still count as normal
modules in the report, `TOTAL` and `RESULT` lines.

## Limits

- **The heaviest module sets the floor.** The per-module times of the suite add
  up to 2412 s for 146 modules (2026-11-30), so a perfect 8-way split cannot beat
  ~302 s, and ~603 s at 4 jobs; the measured runs are 631.6 s at `--jobs 8`,
  713.5 s at `--jobs 4` and 546.8 s at `--jobs 8` with heavy-first dispatch.
- **A 250 s target is unreachable in the one-module-per-process design.** The
  floor is the slowest single module, not the average: `tests.test_research_bundle`
  alone needs ~295 s, so even infinitely many workers cannot finish the suite
  below that module's duration (~295 s here; the longest measured run of that
  module was 295 s and the second-longest `tests.test_verify_research_bundle` is
  ~168 s). Getting under 250 s would require splitting that module across
  processes, which contradicts the design goal that every test runs in exactly
  the process `discover` would have given it.
- The five largest modules are `tests.test_research_bundle` (295 s for 21 tests:
  it writes research bundles and re-hashes every file), then
  `tests.test_verify_research_bundle` (168 s), `tests.test_compare_runs_cli`
  (111 s), `tests.test_gui_backtest_view` (108 s) and `tests.test_g5_readonly`
  (103 s). Splitting those would move the floor; the runner deliberately keeps
  the module as the unit of work, so every test runs in exactly the process
  `discover` would have given it.
- These wall times were taken while another lane ran a full suite on the same 12
  cores: the serial run needed 1378 s where the same suite needed 686 s on an
  idle machine, so treat every number above as roughly twice an idle machine's.
- `--jobs` above the core count makes the machine thrash (each worker is a full
  interpreter, and the slow modules also start child processes of their own); it
  does not make the run faster.
- **Three pre-existing Tk teardown races can turn a `test_gui_*` module red, at
  any `--jobs`.** Observed while measuring this runner:
  `Tcl_AsyncDelete: async handler deleted by the wrong thread` killed
  `tests.test_gui_experiment_window` at `--jobs 8` (exit code 2147483651, 0 tests
  reported), `tests.test_gui_data_management` failed with `can't invoke "event"
  command: application has been destroyed` at `--jobs 8`, and
  `tests.test_gui_lifecycle.LegacyWorkerIsolationTests` raised the same
  `ttk::ThemeChanged` error at `--jobs 1` — so the load only shifts the odds, it
  is not the cause. All three are Tk destructors/theme events firing after a
  window was destroyed, i.e. races in the tests, not in the runner; a module that
  dies is reported FAILED or ERROR with its stderr tail, never green, and the
  other modules still run. Eight of the eleven full runs behind this document
  were green, including every frozen parity run quoted above; if a module keeps
  flaking, put it on `--serial-modules` (that narrows the window) or fix the
  test's teardown.
- **Milestone and release full runs must serialise every GUI module.** A full run
  for a milestone, a release or a review package always uses `--jobs 8` **plus**
  `--serial-modules` naming *every* GUI test module explicitly — the 27 modules
  `tests.test_gui` and `tests.test_gui_*` in the current tree, one comma-separated
  name per module:

  ```console
  python scripts/run_tests_parallel.py --jobs 8 \
      --serial-modules tests.test_gui,tests.test_gui_backtest_view,tests.test_gui_data_management,…
  ```

  A glob such as `--serial-modules 'tests.test_gui_*'` does **not** work: the
  runner resolves serial entries against the discovered module names and refuses
  an unknown one with exit `2` (`--serial-modules 'tests.test_gui_*' 不是已知的測試
  模組`). Build the list from the files, e.g.
  `Get-ChildItem tests -Filter 'test_gui*.py' | % { 'tests.' + $_.BaseName }`,
  or pass `--serial-modules` with the 27 names of the current tree. On the t60
  milestone run the non-serialised GUI suite produced the false red
  `1F1E` (`tests.test_gui_data_management` `application has been destroyed` and
  `tests.test_gui_experiment_window` `Tcl_AsyncDelete`); the same tree with the
  GUI modules serialised reported `0 failures, 0 errors`. The races are
  intermittent, so a green non-serial run does not prove the flag is unnecessary:
  measured on 2026-11-30, `--jobs 8 --modules 'test_gui_*'` (26 modules, 389
  tests) was green in 142.3 s without the flag and in 424.0 s with all GUI
  modules serial, i.e. the flag costs roughly 3× the GUI-subset wall time and is
  required because the failure mode is a flaky red, not a slow run.
- `FA_TESTRUNNER_CHILD` (used by `tests/test_run_tests_parallel.py` to point the
  runner at a fake child script) is a **test-only hook**: never set it in CI, in a
  release script or in a developer shell, or the runner will execute the fake
  child instead of the real one.
- The runner does not merge coverage. Use `scripts/coverage_core.py` and
  `scripts/gui_coverage.py` for coverage; those tools have their own
  per-module child strategy.

## Tests of the runner itself

`tests/test_run_tests_parallel.py` (51 tests, ~5 s) covers the result parsing,
the fail-closed crash/timeout paths, the exit-code mapping, the scheduler
(serial modules, heavy-first order, `--jobs` overlap, `--failfast`), the
private-temp setup by pointing the runner at fake child scripts in a temporary
directory, and that `--timeout` reaches the child through both CLI paths
(`--single-module` and `--modules`): a hanging fake child is killed after one
second and reported as FAILED with exit code 1. It never runs the real suite,
so it can be part of that suite without recursing.
