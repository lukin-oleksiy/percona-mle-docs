# Configuration and sizing

MLE's settings are system variables named `mle.*`; [Reference](reference.md) lists them all. This page explains
the ones a DBA sets, and how to size a server for MLE.

```sql
SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_variables
 WHERE VARIABLE_NAME IN ('mle.languages', 'mle.memory_max', 'mle.pool_size', 'mle.max_workers')
 ORDER BY VARIABLE_NAME;
```

```text
+-----------------+-----------------------------------+
| VARIABLE_NAME   | VARIABLE_VALUE                    |
+-----------------+-----------------------------------+
| mle.languages   | JAVASCRIPT,PYTHON,JAVA,JS,CPYTHON |
| mle.max_workers | 64                                |
| mle.memory_max  | 2147483648                        |
| mle.pool_size   | 2                                 |
+-----------------+-----------------------------------+
```

## How memory is used

Each worker is a process of its own: one per session, account and worker kind that calls routines, plus the idle
workers MLE keeps ready. A worker's memory depends on its kind and on what its routines load:

| | one worker alone | each of eight at once | a new connection's first call: new worker / from the pool |
|---|---:|---:|---:|
| JVM worker, Java | 247 MiB | 140 MiB | 0.65 s / 54 ms |
| JVM worker, JavaScript (GraalJS) | 309 MiB | 207 MiB | 0.74 s / 161 ms |
| JVM worker, Python (GraalPy) | 519 MiB | 442 MiB | 2.2 s / 1.8 s |
| JVM worker, Python with numpy | 587 MiB | 504 MiB | 4.4 s / 3.9 s |
| CPython worker | 16 MiB | 11 MiB | 60 ms / 16 ms |
| CPython worker with numpy | 31 MiB | 22 MiB | 237 ms / 192 ms |
| V8 worker (`LANGUAGE JS`) | 38 MiB | 10 MiB | 30 ms / 8 ms |

(Proportional set size, PSS: workers of one kind share their code. Measured with the repository's `perf/bench.py` on
an 8-core x86-64 laptop with Linux, 29 Nov 2026. `mle.pool_prewarm` sets GraalJS, GraalPy or numpy up in pool
workers, so that a session's first call does not wait for it: GraalJS then answers in about 20 ms. Routines that
hold large data need more.)

Peak memory is roughly:

> (sessions calling routines at the same time × accounts per session × worker kinds they use) × memory per worker
> \+ each kind's pool size (`mle.pool_size`, `mle.cpython_pool_size`, `mle.v8_pool_size`) × an idle worker of that
> kind + `mle.worker_cache_size` × an idle worker

## Limits

| Variable | Default | What it limits |
|---|---|---|
| `mle.memory_max` | 2 GB | each JVM worker's memory (JVM, JavaScript, Python, numpy): a cgroup limit |
| `mle.heap_max` | 512 MB | each JVM worker's Java heap |
| `mle.cpython_memory_max` | 1 GB | each CPython worker's memory: a cgroup limit |
| `mle.v8_memory_max`, `mle.v8_heap_max` | 1 GB, 512 MB | each V8 worker's memory (a cgroup limit) and its JavaScript heap |
| `mle.malloc_mmap_threshold` | 4 MB | allocations of at least this size in a JVM or CPython worker (numpy arrays) are returned to the system as soon as they are freed; 0: glibc's adaptive default |
| `mle.numpy_huge_pages` | `AUTO` | whether numpy asks for transparent huge pages for its large arrays, which makes numpy work about a third faster. `AUTO` turns them on when the host's THP defrag (`/sys/kernel/mm/transparent_hugepage/defrag`) is `defer` or `never`, and off for `madvise` (the usual default), `always` or `defer+madvise`: with those, a page fault may wait for the kernel to compact memory, and on a host with fragmented memory that stalled the workers, raised the memory pressure and multiplied the slowest calls' times. When `AUTO` turns them off, the error log says so (a warning, with the reason); that it turned them on is an information message (`log_error_verbosity = 3`). For numpy-heavy work, set the host's defrag to `defer` (`echo defer > /sys/kernel/mm/transparent_hugepage/defrag`); `ON` and `OFF` override |
| `mle.max_workers` | 64 | workers held by sessions at a time, of all kinds; beyond it calls fail (error 6112) |
| `mle.languages` | `JAVASCRIPT,PYTHON,JAVA,JS,CPYTHON` | the languages routines may use; a list in `my.cnf` with a name MLE does not know enables none (the error log says so) |

- In the JVM worker (GraalPy), numpy's memory is freed by Java's garbage collector; when a call's memory grows, the
  worker makes it run a short (young) collection (`mle_worker_memory_young_gcs`), and a full one only near the limit
  (`mle_worker_memory_full_gcs`).
  Above 90 % of `mle.memory_max` the kernel slows a JVM worker's allocations down (cgroup `memory.high`) until the
  collector catches up, instead of killing the worker: on a host whose CPUs are all busy, a call that allocates
  large temporary arrays very fast can take several times longer, but it is not killed for it. Leave headroom, or
  reuse arrays (`out=` arguments). The CPython worker frees numpy memory at once.
- `mle.memory_max` and the other `*memory_max` limits need a delegated cgroup (systemd `Delegate=yes` for mysqld's
  service, or a privileged container): without one, MLE logs a warning, JVM and V8 workers have only their heap
  limits, and CPython workers none. `SHOW STATUS LIKE 'mle_cgroup'` says which is in effect.
- A routine that runs out of memory fails its call: error 6113 (`JavaScript> Java heap space`, say) when the Java
  heap is full, error 6000 (`MLE> the worker died: ...`) when the worker goes over `mle.memory_max`. The session's
  next call gets a new worker if it needs one.

## Start-up: the pool and the worker cache

| Variable | Default | What |
|---|---|---|
| `mle.pool_size`, `mle.cpython_pool_size`, `mle.v8_pool_size` | 2 each | JVM, CPython and V8 workers started in advance, ready for new sessions |
| `mle.pool_prewarm` | `vectors` | what workers prepare before a session needs them: `none`, or a list of `js`, `python`, `numpy`, `vectors` |
| `mle.worker_cache_size` | 4 | idle workers kept after a session ends, for the same account's next session: one total across accounts and kinds (when it is full, the oldest ends) |
| `mle.worker_cache_timeout` | 60 | seconds a kept worker waits |

- **The pool** hides the worker's start (for a JVM worker 0.65–0.75 s before its first Java or JavaScript call, about
  2 s before its first Python call): a session's first call takes a waiting worker.
- **`pool_prewarm`:** `js` sets JavaScript up (about 20 MB more per worker), `python` starts Python (a session's
  first Python call is then fast, at about 355 MB more per idle JVM worker), `numpy` also imports numpy, `vectors`
  prepares the vector helper. `numpy` applies only to a worker kind that can import numpy (a JVM worker with the
  GraalPy venv or `<mle.package_dir>/python/site-packages`, a CPython worker with its own site-packages or
  `<mle.package_dir>/cpython/site-packages`); a kind that cannot pre-warms Python without it, and the error log says
  so. A CPython worker with `numpy` imports numpy before it is ready.
- **The worker cache** keeps a worker for its account: the next session of the account gets code that is already
  compiled and fast. A worker is never given to another account.

The cache's size and timeout can be changed at any time. The pool sizes and `mle.pool_prewarm` restart MLE's engine
when changed, which ends the workers in the worker cache; that is refused while a session holds a worker (as root):

<!-- as: root -->
```sql
SET GLOBAL mle.pool_size = 4;
SELECT @@global.mle.pool_size;
SET GLOBAL mle.pool_size = DEFAULT;
```

```text
+------------------------+
| @@global.mle.pool_size |
+------------------------+
|                      4 |
+------------------------+
```

## Which worker runs a routine

A routine's `LANGUAGE` picks its worker; a session holds one worker of each kind it uses, per account:

- `JAVASCRIPT`, `PYTHON`, `JAVA`: the JVM worker (GraalVM): the three languages calling each other, the helper
  library ([statistics](statistics.md), [vectors](vectors.md)).
- `CPYTHON`: the CPython worker (the distribution's Python with numpy): about a tenth of the memory, a much faster
  start.
- `JS`: the V8 worker, when js_lang is not installed, or `lang_router.language_map` sends `JS` to MLE (with both
  installed and no map entry, the router takes one of them and the error log warns of it).

`mle.languages` lists the languages this server runs.

See [Install](../install/index.md) for the packages.

## Other settings

| Variable | Default | What |
|---|---|---|
| `mle.console` | `OFF` | per session: `WARNINGS` adds what routines print to the statement's warnings (see [Debugging routines](../debugging/index.md)) |
| `mle.vector_threads` | 4 | threads the vector helper may use in one call (restarts the engine) |
| `mle.idle_trim_ms` | 5000 | milliseconds a JVM worker with Python set up waits idle in its session before it gives memory back (60–80 MB); 0: never (restarts the engine) |
| `mle.interrupt_grace_ms` | 1000 | how long a killed routine has to stop before its worker is killed; at least 100 (a smaller value becomes 100, with a warning) |
| `mle.sql_result_max`, `mle.sql_statements_max` | 64 MB, 1024 | SQL from routines (see [SQL from routines](sql.md#limits)) |
| `mle.package_dir` | `<mle.dir>/packages` | where `mle_package` installs third-party packages (read-only) |
