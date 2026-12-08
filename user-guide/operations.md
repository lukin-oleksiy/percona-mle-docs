# Operations

Running MLE day to day: watching it, stopping runaway routines, reading its errors, and what to do when something
goes wrong.

## Watching MLE

Status variables (all named `mle_*`; [Reference](reference.md) lists them):

<!-- output: varies -->
```sql
SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_status
 WHERE VARIABLE_NAME IN ('mle_status', 'mle_workers', 'mle_pool_idle', 'mle_workers_cached',
                         'mle_workers_spawned', 'mle_worker_failures', 'mle_oom_errors', 'mle_cgroup')
 ORDER BY VARIABLE_NAME;
```

```text
+---------------------+----------------+
| VARIABLE_NAME       | VARIABLE_VALUE |
+---------------------+----------------+
| mle_cgroup          | OFF            |
| mle_oom_errors      | 0              |
| mle_pool_idle       | 2              |
| mle_status          | Active         |
| mle_worker_failures | 0              |
| mle_workers         | 0              |
| mle_workers_cached  | 0              |
| mle_workers_spawned | 2              |
+---------------------+----------------+
```

| Watch | Meaning |
|---|---|
| `mle_workers` against `mle.max_workers` | workers held by sessions now (one per session, account and worker kind); at the limit, new calls fail (error 6112) |
| `mle_pool_idle` | workers ready for new sessions, in all pools; 0 for long means sessions wait for new workers (up to seconds for a JVM worker) |
| `mle_workers_spawned` growing fast | workers are not reused: short sessions with the cache full or off, or workers retired (threads left, failures) |
| `mle_worker_failures` | workers lost: crashes in native code, memory limit, killed after `KILL`; the error log says why |
| `mle_oom_errors` | calls that ran out of memory (Java heap or the cgroup limit) |
| `mle_worker_memory_young_gcs` | short (young) collections JVM workers made during calls to stay within `mle.memory_max` (numpy-heavy loops in GraalPy); about a millisecond each |
| `mle_worker_memory_full_gcs` | full collections JVM workers forced during calls, only near `mle.memory_max`: each pauses its call for 0.1-0.3 s, so a growing count means routines that need a higher limit |
| `mle_worker_idle_gcs` | full collections workers forced between calls (after starting, after a session, idle trims of `mle.idle_trim_ms`): they delay no call |
| `mle_cgroup` | `ON` when workers have their own memory limit (`mle.memory_max`) |

The workers are processes of their own (`mle_worker`, `mle_cpython_worker`, `mle_v8_worker`, children of
`mle_launcher`), so the usual OS tools show their CPU and memory: `top`, `ps`, `systemd-cgtop` with cgroups.

## Stopping a routine

`KILL QUERY`, `KILL` and `MAX_EXECUTION_TIME` stop a routine in any language, as for SQL:

```sql
CREATE FUNCTION spin() RETURNS INT LANGUAGE PYTHON AS $$
    while True:
        pass
$$;
SELECT /*+ MAX_EXECUTION_TIME(500) */ spin();
```

```text
ERROR 3024 (HY000): Query execution was interrupted, maximum statement execution time exceeded
```

A routine stuck in native code that doesn't stop within `mle.interrupt_grace_ms` (1 s by default, at least 100 ms)
has its worker killed; the session's next call gets a new one.

```mermaid
sequenceDiagram
  participant K as Session 2
  participant A as Session 1
  box rgba(59, 130, 246, 0.1) mysqld
  participant S as mysqld
  end
  box rgba(34, 197, 94, 0.12) worker process
  participant W as Worker
  end
  A->>S: SELECT spin()
  S->>W: CALL spin
  K->>S: KILL QUERY 42
  S-->>W: INTERRUPT (control socket)
  alt the routine stops
    W->>S: RESULT INTERRUPTED
    S->>A: ERROR 1317 Query execution was interrupted
  else still running after mle.interrupt_grace_ms
    S-->>W: the process is killed
    S->>A: ERROR 6000 MLE> the MLE worker did not stop ... and was terminated
    Note over S,W: the session's next call gets a new worker
  end
```

## Errors

| Code | Text | Meaning |
|---|---|---|
| 6113 | `<Language>> <exception> (routine, line N, in function)` | the routine's code failed: an exception, a syntax error at `CREATE`; see [Debugging routines](../debugging/index.md) |
| 6000 | `MLE-Type> Cannot convert value ...` | a result or parameter doesn't fit its SQL type |
| 6000 | `MLE> the worker died: <reason>` | the worker was lost during the call (crash, memory limit, killed); the next call gets a new one |
| 6000 | `<Language>> <routine>, line N: ...` (a warning) | a finding of `CREATE`'s checks, or (with `mle.console = WARNINGS`) a line the routine printed |
| 6112 | `Concurrency limit (...) has been reached` | `mle.max_workers` workers are in use |
| 6111 | `Internal error` | an error of MLE itself; the error log has the details |
| the server's | | an SQL statement the routine ran failed, and the routine didn't catch it: the statement's own error |

## The error log

MLE writes to the server's error log when a worker is lost (with the reason: signal, memory limit, exit), when the
engine (re)starts, and when a setting can't take effect (no delegated cgroup, or `numpy` in `mle.pool_prewarm` for
a worker kind that cannot import numpy, say). The engine's starts are information messages: the log has them only
with `log_error_verbosity = 3`. When `mle.numpy_huge_pages = AUTO` turns numpy's huge pages off, the error log says
so (a warning, with the reason); that it turned them on is an information message (`log_error_verbosity = 3`).
Routine errors that reach the client are not logged.

## Troubleshooting

| Symptom | Check |
|---|---|
| The first call of a session takes seconds | `mle_pool_idle` is 0: raise the pool size of that kind (`mle.pool_size` for JVM workers); a new JVM worker takes 0.6–2 s to its first call |
| The first Python call of a session is slow | `mle.pool_prewarm` should include `python` (or `numpy`) |
| Calls fail with 6112 | `mle.max_workers`; sessions hold a worker per account and worker kind until they end or call `mle_session_reset()` |
| `MLE> the worker died` | the error log; for memory, `mle.memory_max` and the routine's data; for crashes, the native library the routine used |
| `mle.memory_max` has no effect | `mle_cgroup` is `OFF`: mysqld needs a delegated cgroup (systemd `Delegate=yes`) |
| New packages are not seen | `SELECT mle_packages_refresh()` after `mle_package install` |
| `SET GLOBAL mle.pool_size` is refused | a session holds a worker; the settings marked "restarts" in [Reference](reference.md) restart the engine |
| `UNINSTALL COMPONENT` is refused | sessions are still connected; disconnect them first |
