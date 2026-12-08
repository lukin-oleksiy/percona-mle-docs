<!-- check-page: skip: a description of the code -->
# Processes and the sandbox

## The engine

`component_mle`'s engine (`engine.cc`) owns the launcher and the workers:

- **Start:** `INSTALL COMPONENT` starts it (`engine_start`): it finds the worker kinds installed in `mle.dir` (the
  JVM worker, `cpython/`, `v8/`; one that is installed but cannot run, such as a wrong `mle.java_home`, fails the
  start), finds the cgroup base (`AUTO`: the parent of mysqld's own cgroup; the launcher checks that it is
  delegated), describes one worker class per kind (`host/defaults.cc`: executable, arguments and JVM options, the
  prewarm list, limits, the paths the sandbox opens) and starts the launcher. If the engine can't start, `INSTALL`
  fails.
- **Restart:** variables that shape workers restart the engine: the JVM worker's `mle.memory_max`, `heap_max`,
  `pool_size`, `pool_prewarm`, `vector_threads`, `idle_trim_ms`; `malloc_mmap_threshold` and `numpy_huge_pages`,
  which reach the JVM and CPython workers through their environment (the CPython worker class is built from the JVM
  one and keeps its environment; the V8 class clears it); and the native workers'
  `mle.cpython_memory_max`, `cpython_pool_size`, `v8_memory_max`, `v8_heap_max`, `v8_pool_size`. That is refused
  while sessions hold workers. A new launcher replaces the old one: workers of the old engine are not kept for reuse.
- **A dead launcher** is restarted on the next request, at most once a second.
- **`mle_packages_refresh()`** starts a new launcher too, so new workers see the package directory.
- **numpy in `mle.pool_prewarm`** is dropped, with a warning in the error log, for a worker kind that cannot import
  numpy (no venv or site-packages with it): otherwise every pool start of that kind would fail.

## The launcher

mysqld starts `mle_launcher` with `posix_spawn` and talks to it over a `SOCK_SEQPACKET` socket (the configuration is
the first datagram). The launcher is single-threaded: a poll loop over that socket and every worker's pidfd.

The processes, and what mysqld holds for each worker it was handed:

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart TB
  LH["mysqld<br/>component_mle + libmle_host"] <-->|"SOCK_SEQPACKET socket<br/>(the launcher's fd 3)"| L[mle_launcher]
  L -->|"clone3 into a cgroup leaf, exec"| WK
  L -.->|"hands over (SCM_RIGHTS)"| HELD
  subgraph HELD [per worker, held by mysqld]
    MB[("mailbox: memfd, mapped by both<br/>(the worker's fd 3)")]
    CS["control socket<br/>(the worker's fd 4)"]
    PF[pidfd]
  end
  WK["workers<br/>JVM, CPython, V8"]
  LH --- HELD
  MB --- WK
  CS -->|INTERRUPT, EOF| WK
  PF -.->|kill, liveness| WK
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef client fill:#f3f4f6,stroke:#6b7280,color:#000
  class LH host
  class L,MB,CS,PF infra
  class WK worker
  style HELD fill:#3b82f61a,stroke:#1d4ed8,stroke-dasharray:4 3
```

- **Spawning a worker** (`spawn`):
  1. a sealed memfd for the mailbox, with its header written;
  2. a `SOCK_SEQPACKET` control socket pair and an error pipe;
  3. a cgroup leaf (`memory.max`, `memory.swap.max = 0`, `memory.oom.group = 1`, `pids.max`; for JVM workers also
     `memory.high` at 90 % of `memory.max`, so that the kernel throttles a worker whose garbage collector has numpy
     memory to free instead of killing it);
  4. `clone3(CLONE_PIDFD | CLONE_INTO_CGROUP)`, or `clone(CLONE_PIDFD)` where container runtimes refuse `clone3`
     (the child then joins the cgroup itself);
  5. in the child: parent-death signal, signals reset, descriptors 0–2 to `/dev/null` (stderr stays mysqld's with
     `MLE_WORKER_STDERR=1`), 3 = mailbox, 4 = control, 5 = the pipe that reports a failed spawn (close-on-exec), a
     file-descriptor limit, no core dumps, `oom_score_adj = 1000`, Landlock, then `execve` of the class's executable
     (`mle_worker`, `mle_cpython_worker` or `mle_v8_worker`);
  6. the launcher waits on the error pipe until `exec` succeeded.
- **The pools:** the launcher keeps workers started for each class (`mle.pool_size`, `mle.cpython_pool_size`,
  `mle.v8_pool_size`), refilling one per loop turn; a class whose pool workers keep dying (three times in a row)
  stops being refilled.
- **Handing out** (`acquire`): the mailbox, the control socket and the pidfd go to mysqld with `SCM_RIGHTS`; the
  launcher closes its copies of the mailbox and the control socket (so that mysqld closing its end is the worker's
  EOF) and keeps its pidfd only to reap the worker (exit status, OOM kills) later.
- **mysqld gone:** on EOF the launcher kills every worker.

## The worker's lockdown

| Layer | Where | What |
|---|---|---|
| Landlock (ABI 6+) | `launcher/child.cc` | read and execute: system libraries and the class's files; read: a short list; nothing writable; mysqld's plugin and data directories hidden; TCP bind/connect handled (none allowed); abstract Unix sockets and signals scoped to the worker |
| seccomp | `worker/common/seccomp.cc` | the same filter in every worker kind, installed before any guest code. A deny list: other architectures; new processes (`fork`, `vfork`, `exec`; `clone` only for threads, `clone3` refused); sockets except `AF_UNIX` socket pairs; `ptrace` and other processes' memory; signals to other processes; namespaces, mounts, keys, BPF, io_uring, userfaultfd, perf events, modules; `prctl` can't undo the dumpable and parent-death settings |
| cgroup | `launcher/cgroup.cc` | memory (no swap; the whole worker is killed on OOM; JVM workers throttled at 90 %), number of tasks |
| `PR_SET_DUMPABLE 0` | each worker's `main.cc` | no core dumps or `/proc` access to the worker's memory by others |
| SELinux (RHEL) | `packaging/selinux/percona_mle.te` | `mysqld_t` → `mle_launcher_t` → `mle_worker_t` (`execmem` for the JIT compilers only there) |
| AppArmor (Debian, Ubuntu) | `packaging/apparmor/` | the launcher in the profile `percona-mle`; workers stacked as `percona-mle//&percona-mle-worker` (they start with `no_new_privs`, so only a stack that keeps the launcher's profile is allowed) |
| polyglot access (JVM worker) | `Polyglot` | JavaScript and Python: host access to Java objects but no class loading, reflection, threads, processes, JMX or the worker's classes; libraries from a read-only virtual file system |

The JVM worker's bootstrap installs seccomp and then starts the JVM in the same process through JNI (`dlopen` of
`libjvm`), on a thread with a known stack. The CPython and V8 workers install the same filter before they start
their runtime. Nothing is executed after the lockdown.

## Workers and sessions

- **A session's workers:** one `Slot` per principal and worker kind, holding the worker (the host's `mle::Worker` knows
  which routines are prepared in it). The principal (`docs/protocol.md` §1) is a pair of accounts: the routine's
  definer, which owns the code, and the account of the security context in force (the definer, or the invoker for
  `SQL SECURITY INVOKER`). It is kept per routine, kind and context account, and forgotten when an account is dropped,
  renamed or created.
- **Getting a worker** (`Session::worker_for`): reuse the session's, else the principal's newest kept worker of that
  kind (`engine_reuse_worker`), else a new one from the pool (`engine_new_worker`). `mle.max_workers` bounds workers
  held by sessions (error 6112 beyond it).
- **Releasing:** when the session ends (or `COM_CHANGE_USER`), its workers are released: the engine sends `RESET`
  (routines dropped, the heap trimmed when idle) and keeps the worker for the same principal and kind, up to
  `mle.worker_cache_size`, for `mle.worker_cache_timeout` seconds. A worker is not kept if it is tainted (a thread
  left behind, out of memory), of an old engine, or an account of its principal was dropped, renamed or possibly
  created since (`DROP USER`, `RENAME USER`, `CREATE USER`; `accounts.cc`). `mle_session_reset()` releases without
  keeping.
- **A dead worker** is dropped; a nested call's worker is kept until the outermost request ends.

## The threat model

- **Routine code is untrusted.** It may be written by any account with a language privilege, and it may load native
  code (numpy, PyPI packages). It must not read or change other accounts' data, mysqld's memory or files, or the
  host, and its failures must stay in its worker.
- **The worker is untrusted by mysqld.** The host copies every message out of shared memory before validating and
  decoding it; sizes, counts and values are checked; a violation ends the worker. A worker can make mysqld allocate
  at most `kMaxWorkerMessage` (64 MiB) per message, and the SQL it runs holds results within a per-call budget
  (`mle.sql_call_results_max`, §10.7).
- **What a routine can reach:** SQL as its principal's account (through mysqld, with that account's privileges), the
  data passed to it, and the state of its own worker (which belongs to one principal). Not reachable: files, the
  network, other processes, other principals' workers.
- **Not covered:** CPU time (a routine can use its share until `KILL` or `MAX_EXECUTION_TIME`); side channels
  between workers on the same host.
