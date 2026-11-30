<!-- check-page: skip: test commands for a development host -->
# Testing

Four kinds of tests, from fast to slow: unit tests (no mysqld), the MTR suite (mysqld with MLE), the docs checker
(the Docker image), benchmarks. Run the first two for every change (`ci.sh` runs both); the docs checker when
behaviour users see changes; benchmarks when a change touches a call path.

## ci.sh

```sh
./ci.sh BUILD-mle [--parallel N] [--skip-build] [--skip-unit] [--skip-mtr] [MTR_TEST ...]
```

What a change must pass: it builds the tree, runs every unit-test binary and the MTR suite, and lists what failed
(logs in `BUILD-mle/ci-logs/`). It runs the tests in a delegated cgroup v2
(`systemd-run --user --scope -p Delegate=yes`), which the workers' memory and process limits need, and turns skips into failures: no cgroup, no
Landlock, or a worker kind that is not built (CPython, V8) fails the run instead of passing it quietly
(`MLE_TEST_REQUIRE_CGROUP`, `MLE_TEST_REQUIRE_LANDLOCK`, `MLE_TEST_REQUIRE_WORKERS`).

## Unit tests (GoogleTest)

One binary by hand:

```sh
systemd-run --user --scope -q -p Delegate=yes BUILD-mle/runtime_output_directory/mle_codec-t
```

`systemd-run ... Delegate=yes` gives the test a cgroup it may manage, as mysqld has in production; without it the
cgroup tests skip. The benchmarks among the tests are disabled; `--gtest_also_run_disabled_tests` runs them.

Fourteen binaries with all workers built:

| Binary | Tests |
|---|---|
| `mle_codec-t` | the codec: every message and value, limits |
| `mle_codec_fuzz-t` | the decoders on corrupted and random input (seeds from real messages) |
| `mle_launcher-t` | the launcher and the host library with `mle_test_worker` (a C++ worker, no GraalVM): spawn, pools, cgroups, Landlock |
| `mle_worker_protocol-t` | the host against a misbehaving scripted worker (`mle_test_worker`, `proto_scripts.cc`): bad messages, timeouts, death |
| `mle_worker_conformance-t` | one set of cases against every worker kind and language, through the real launcher from the build's layout |
| `mle_java_worker-t` | Java routines in a real worker under the full lockdown |
| `mle_polyglot_worker-t` | JavaScript, Python and Java in one worker: SQL, numpy, KILL |
| `mle_worker_failures-t` | escapes and failures: files, network, processes, memory, crashes |
| `mle_body_forms-t` | `CREATE ... AS $$ body $$` forms in each language |
| `mle_accounts-t` | the component's rule for accounts that change (§1) |
| `mle_time_zone-t` | the time zones of `TIMESTAMP` values (Appendix A) |
| `mle_tzif-t` | the zone files' reader against glibc: every zone of the system, POSIX rules, local times in gaps and overlaps, zone names, damaged files |
| `mle_cpython_codec-t` | the CPython worker's codec: values, rows, columns into numpy (built with the CPython worker) |
| `mle_v8_values-t` | the V8 worker's values: MySQL values and JavaScript (built with the V8 worker) |

## The MTR suite

```sh
BUILD-mle/mtr --parallel=4 [--force]          # the whole suite (about ten minutes)
BUILD-mle/mtr debugging polyglot_numpy        # tests by name, without the suite prefix
BUILD-mle/mtr --record new_test               # write r/new_test.result; review it before committing
```

`BUILD-mle/mtr` is generated (`cmake/mtr.sh.in`): it runs the server build's `mysql-test-run.pl` with the suite
directory and the component's plugin directory. Run it under `systemd-run --user --scope -q -p Delegate=yes` for
the memory-limit tests, which skip without a delegated cgroup (`include/have_mle_cgroup.inc`). Tests start with
`--source ../include/have_mle_component.inc`, which skips them unless they run through that wrapper (the server's
own MTR run doesn't set it up); `include/have_mle_cpython.inc` and `include/have_mle_v8.inc` skip tests of a worker
kind that is not built.

Most `v8_*` and `cpython_*` tests run a JVM worker's test on another worker: `include/js_on_v8.inc` runs a
`LANGUAGE JAVASCRIPT` test as `LANGUAGE JS`, `include/py_on_cpython.inc` a `LANGUAGE PYTHON` test as
`LANGUAGE CPYTHON`, each against the original's result with the same changes, so that a difference is a difference
between the engines.

| Test | Covers |
|---|---|
| `basics` | INSTALL, the engine, variables, the three languages at CREATE, UNINSTALL refused with sessions |
| `execute` | arguments and results of every SQL type, OUT/INOUT, errors, a worker per account |
| `debugging` | error locations, tracebacks, `last_output`, `mle.console`, `mle_eval`, CREATE-time checks |
| `failures` | KILL, `MAX_EXECUTION_TIME`, lost workers and launcher, heap exhaustion |
| `install_errors` | INSTALL fails clearly when the engine can't start |
| `session_state` | `mle_session_state`, `mle_session_reset`, `mle_set_session_state` |
| `sql_core`, `sql_js`, `sql_js_api`, `sql_py`, `sql_java` | SQL from routines in each language |
| `sql_scenarios` | triggers, nesting across languages, recursion limits, transactions |
| `sql_rpl` | replication of routines' statements |
| `libraries`, `libraries_multi` | `CREATE LIBRARY` in three languages, `USING`, across languages, `Mle.importLibrary` |
| `polyglot_reach`, `polyglot_numpy`, `true_mle` | languages calling each other: jars, numpy, npm, libraries |
| `python_semantics`, `numpy_memory` | Python: fresh globals, no threads, numpy memory; numpy's huge pages `OFF`, `ON` and `AUTO` |
| `idle_trim` | `mle.idle_trim_ms`: an idle worker with Python gives memory back, counted in `mle_worker_idle_gcs` |
| `cpython_python`, `cpython_*` | the CPython worker's own test; most others are JVM tests run on CPython |
| `v8_js`, `v8_*` | the V8 worker's own test; most others are JVM tests run on V8 |
| `test_worker_violations` | a scripted worker that breaks the protocol, against the component (debug builds: `mle.debug_test_worker`) |
| `seccomp_process`, `accounts_change`, `review_isolation` | the sandbox; accounts dropped, renamed or created; principals kept apart |
| `java_threads` | parallel work in Java routines, threads left behind |
| `vectors` | the vector helper |
| `packages` | `mle_package` packages from every language |
| `worker_reuse` | the per-account worker cache |
| `oracle_examples` | the JavaScript examples of MySQL's manual, with the manual's results |
| `router`, `js_compare` | MLE beside `js_lang` behind the router |
| `review_*`, `*_mvp`, `*_fixes` | regressions found by reviews |

**Writing a test:**
- Python bodies need their indentation, which `mysqltest` strips from SQL: create Python routines through a file
  run by the `mysql` client (`--write_file`, then `--exec $MYSQL test < file`), as the existing tests do.
- Workers belong to connections: run routines in a `--connect`ed connection, `--disconnect` it, and
  `--source include/wait_until_count_sessions.inc` before `UNINSTALL COMPONENT` (it is refused while sessions
  exist).
- Results must not depend on timing: mask pids, durations and death reasons (`--replace_regex`).
- Wait for background work with `--source ../include/wait_workers_quiet.inc` rather than `--sleep`: it waits until
  the server's JVM workers use less than a tenth of a CPU for three half-second samples in a row (what they do
  between requests, such as the vector warm-up and the JIT after it), and fails the test after 120 s.
  `../include/wait_for_pool.inc` waits until the pools are full again.

**Server tests** for the router live in the server branch: `main.sp*` and the `component_lang_router` suite.

## The harness

```sh
BUILD-mle/runtime_output_directory/mle_harness --dir <mle dir> --java-home <jdk> [--no-aot] [--cgroup] startup|calls|memory|all
```

Benchmarks of the host library and JVM workers without mysqld: worker start (with and without the AOT cache), the
per-call cost of the mailbox, memory per worker. `--cgroup` puts workers into cgroup leaves (run it under
`systemd-run --user --scope -p Delegate=yes`).

## The docs checker

`check_docs.py` in the docs repository runs every command on every page of the documentation against the Docker
image and compares the outputs shown on the page. After a change users can see, rebuild the images and run it; with
`--record` it writes the actual outputs into the pages (review the diff).

## The performance regression test

`perf/regression.py` compares two builds of MLE, the code before a change and after it, on one server and one set
of data:

```sh
perf/regression.py --server <release server build> --base <MLE build before> --new <MLE build after>
```

- **Cases** (`perf/setup.sql`, the table `perf.cases`): a function per row in each language (also another account's
  INVOKER routine and a routine that uses a library), arguments and results of every type, errors caught by a
  handler, SQL from routines (reading rows, many small statements, prepared statements, `executeMany`, a routine
  whose SQL calls routines), vectors with numpy and Java, and a new connection's first call (with the account's kept
  worker, and with a worker from the pool).
- **Method:** a round is one server run per build, in alternating order (base, new; new, base; ...), so whatever
  else the machine does hits both builds. Each case runs warm-up calls, then timed calls; the report compares the
  best and the median call of each round.
- **Verdict:** a case is `SLOWER` when the new build is over the threshold (5 % by default, `--threshold`; wider for the
  connection, scan and error cases) in both measures and in all rounds but one; the test then exits with status 1.
  `check` means one measure only was over: usually noise; run the case again with `--only`.
- Release builds, a quiet machine, the CPU governor `performance`. Run it with the same build as base and new to see
  the noise of a machine.

Run it before merging a change to the call path, the codec, the SQL bridge or the worker. A new hot path gets a
case in `perf/setup.sql`. Its cases cover the JVM worker only: the CPython and V8 workers are measured with
`perf/bench.py`, or with a focused A/B of the case.

## Benchmarks

- **Method:** release builds, the CPU governor set to `performance`, a quiet machine (load below 2), at least two
  runs; compare against the previous runs' spread, not a single number.
- **Steady-state per-call cost:** a function called for 1M rows, minus a plain scan of the same rows.
- **Worker start:** a new connection's first call, with a worker from the pool and without.
- **Memory:** a worker's PSS with several sessions holding workers at once.
- `perf/bench.py` measures these for every runtime of one build (SQL stored functions, js_lang, the V8 worker,
  GraalJS, GraalPy, CPython, Java), and `perf/e2e/e2e.py` an application against the same logic in a stored
  procedure; `perf/README.md` describes their cases and `perf/results/` holds published runs.
- Both take `--server-arg=--loose-mle.<name>=<value>` (repeatable, written with `=`) to start every server with a
  setting, for comparing it; the JSON records it (`server_args`).
- numpy timings depend on the host's THP defrag under the default `mle.numpy_huge_pages = AUTO` (it turns numpy's
  huge pages off for `madvise`): set defrag to `defer` for numpy work, and compare only runs with the same
  setting. The JSON records it (`thp`).
