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
| JVM worker, Java | 269 MB | 143 MB | 0.63 s / 53 ms |
| JVM worker, JavaScript (GraalJS) | 325 MB | 210 MB | 0.71 s / 150 ms |
| JVM worker, Python (GraalPy) | 576 MB | 425 MB | 2.1 s / 1.7 s |
| JVM worker, Python with numpy | 590 MB | 510 MB | 4.1 s / 3.8 s |
| CPython worker | 16 MB | 11 MB | 58 ms / 15 ms |
| CPython worker with numpy | 31 MB | 22 MB | 228 ms / 188 ms |
| V8 worker (`LANGUAGE JS`) | 38 MB | 10 MB | 30 ms / 9 ms |

(Proportional set size, PSS: workers of one kind share their code. Measured with the repository's `perf/bench.py` on
an 8-core x86-64 laptop with Linux, 27 Nov 2026. `mle.pool_prewarm` sets GraalJS, GraalPy or numpy up in pool
workers, so that a session's first call does not wait for it: GraalJS then answers in about 20 ms. Routines that
hold large data need more.)

Peak memory is roughly:

> (sessions calling routines at the same time × accounts per session) × memory per worker
> \+ `mle.pool_size` × an idle worker + `mle.worker_cache_size` × an idle worker

## Limits

| Variable | Default | What it limits |
|---|---|---|
| `mle.memory_max` | 2 GB | each worker's memory (JVM, JavaScript, Python, numpy): a cgroup limit |
| `mle.heap_max` | 512 MB | each worker's Java heap |
| `mle.malloc_mmap_threshold` | 4 MB | allocations of at least this size in a worker (numpy arrays) are returned to the system as soon as they are freed; 0: glibc's adaptive default |
| `mle.max_workers` | 64 | workers held by sessions at a time; beyond it calls fail (error 6112) |
| `mle.languages` | `JAVASCRIPT,PYTHON,JAVA` | the languages routines may use; a list in `my.cnf` with a name MLE does not know enables none (the error log says so) |

- numpy's memory is freed by Java's garbage collector; when a call's memory grows, the worker makes it run a short
  (young) collection (`mle_worker_memory_gcs`), and a full one only near the limit. Above 90 % of `mle.memory_max`
  the kernel slows a JVM worker's allocations down (cgroup `memory.high`) until the collector catches up, instead
  of killing the worker: on a host whose CPUs are all busy, a call that allocates large temporary arrays very fast
  can take several times longer, but it is not killed for it. Leave headroom, or reuse arrays (`out=` arguments).
- `mle.memory_max` needs a delegated cgroup (systemd `Delegate=yes` for mysqld's service, or a privileged container):
  without one, MLE logs a warning and workers have only the Java heap limit. `SHOW STATUS LIKE 'mle_cgroup'` says
  which is in effect.
- A routine that runs out of memory fails its call: error 6113 (`JavaScript> Java heap space`, say) when the Java
  heap is full, error 6000 (`MLE> the worker died: ...`) when the worker goes over `mle.memory_max`. The session's
  next call gets a new worker if it needs one.

## Start-up: the pool and the worker cache

| Variable | Default | What |
|---|---|---|
| `mle.pool_size` | 2 | workers started in advance, ready for new sessions |
| `mle.pool_prewarm` | `vectors` | what pool workers load while they wait: `none`, or a list of `python`, `numpy`, `vectors` |
| `mle.worker_cache_size` | 4 | idle workers kept after a session ends, for the same account's next session |
| `mle.worker_cache_timeout` | 60 | seconds a kept worker waits |

- **The pool** hides the worker's start (2.5 s on the JVM build): a session's first call takes a waiting worker.
- **`pool_prewarm`:** `python` starts Python in pool workers (a session's first Python call is then fast, at about
  200 MB more per idle worker), `numpy` also imports numpy, `vectors` prepares the vector helper.
- **The worker cache** keeps a worker for its account: the next session of the account gets code that is already
  compiled and fast. A worker is never given to another account.

These variables restart MLE's engine when changed; that is refused while sessions hold workers (as root):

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

A routine's `LANGUAGE` picks its worker; a session holds one worker of each kind it uses:

- `JAVASCRIPT`, `PYTHON`, `JAVA`: the JVM worker (GraalVM): the three languages calling each other, the helper
  library ([statistics](statistics.md), [vectors](vectors.md)).
- `CPYTHON`: the CPython worker (the distribution's Python with numpy): about a tenth of the memory, a much faster
  start.
- `JS`: the V8 worker, when `lang_router.language_map` sends `JS` to MLE.

`mle.languages` lists the languages this server runs.

See [Install](../install/index.md) for the packages.

## Other settings

| Variable | Default | What |
|---|---|---|
| `mle.console` | `OFF` | per session: `WARNINGS` adds what routines print to the statement's warnings (see [Debugging routines](../debugging/index.md)) |
| `mle.vector_threads` | 4 | threads the vector helper may use in one call |
| `mle.interrupt_grace_ms` | 1000 | how long a killed routine has to stop before its worker is killed |
| `mle.sql_result_max`, `mle.sql_statements_max` | 64 MB, 1024 | SQL from routines (see [SQL from routines](sql.md#limits)) |
| `mle.package_dir` | `<mle.dir>/packages` | where `mle_package` installs third-party packages (read-only) |
