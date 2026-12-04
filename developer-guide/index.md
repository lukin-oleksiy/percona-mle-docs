<!-- check-page: skip: a guide to the source code; its commands are for a development host -->
# Developer guide

For people who change MLE or review its code. It explains how the parts fit, why they are built as they are, and how
to build, test, debug and extend them. The [user guide](../user-guide/concepts.md) describes the behaviour; this guide
describes the implementation.

The code repository has a reviewers' guide of its own, `REVIEWING.md`: what to read first, one call through the code
with its function names, each area with its files, the parts of the specification it implements and its tests. The
host–worker protocol is specified in `docs/protocol.md` (specification 1.0); code comments cite it by section
(`§10.1`). `ninja -C <build> mle_docs` builds API documentation from the code's comments
([Building](building.md#api-documentation)).

| Page | |
|---|---|
| this page | the parts, the code map, the main design decisions |
| [Building](building.md) | prerequisites, CMake options, the worker builds, packages, Docker, API documentation |
| [Testing](testing.md) | `ci.sh`, unit tests, the MTR suite, the harness, the docs checker, benchmarks |
| [A call, end to end](call-path.md) | from `CREATE FUNCTION` and `SELECT f()` through the router, the component, the mailbox and the worker, and back; SQL from routines; errors; `KILL` |
| [Processes and the sandbox](processes.md) | the launcher, workers, cgroups, Landlock, seccomp, the pools and the per-account cache, the threat model |
| [The wire protocol](protocol.md) | the shared-memory mailbox, messages, values, limits |
| [The workers](worker.md) | the JVM worker (dispatcher, languages, SQL API, values, libraries, watchers), the CPython and V8 workers |
| [The server side](server-side.md) | the language router and `component_mle`: services, sessions, SQL execution, settings |
| [Extending MLE](extending.md) | adding a setting, a UDF, an SQL API method, a type, a language |
| [Diagnostics and profiling](diagnostics.md) | worker output, SQL traces, JFR, Truffle logs, perf, the benchmark method |

## The parts

```text
 mysqld                                                worker processes (one per session, principal and kind)
 ┌────────────────────────────────────────────┐        ┌───────────────────────────────────────────────┐
 │ stored programs (SQL layer)                │        │ JVM worker (mle_worker): seccomp, then a JVM  │
 │   │  external_program_* services            │mailbox │   through JNI: GraalJS, GraalPy (+ numpy),    │
 │   ▼                                         │(memfd, │   Java routines, SQL API, vector library      │
 │ component_lang_router  (server)            │ futex) ├───────────────────────────────────────────────┤
 │   │  routes by language                    │◀──────▶│ CPython worker (mle_cpython_worker):          │
 │   ▼                                         │control │   the distribution's CPython, numpy           │
 │ component_mle (percona-mle)                │socket  ├───────────────────────────────────────────────┤
 │   sessions · routines · SqlRunner · UDFs   │        │ V8 worker (mle_v8_worker): libnode's V8       │
 │   libmle_host: codec, worker & launcher    │        └───────────────────────────────────────────────┘
 │   clients                                  │                    ▲ clone3, cgroup leaf, Landlock
 │                                            │──── socket ───▶ mle_launcher (one per engine)
 └────────────────────────────────────────────┘
```

- **`component_lang_router`** (in the server; built with `js_lang` or `-DWITH_LANG_ROUTER=ON`) implements the
  server's external-program services and sends each routine to the component of its language. It lets MLE and
  `js_lang` (V8 inside mysqld) run side by side.
- **`component_mle`** (this repository's `component_mle/`) implements those services for `JAVASCRIPT`, `PYTHON` and
  `JAVA` (the JVM worker), `CPYTHON` (the CPython worker) and `JS` (the V8 worker): it keeps per-session state,
  prepares and calls routines in workers, runs their SQL, and provides the `mle.*` system variables, the `mle_*`
  status variables and UDFs.
- **The host library** (`host/`, its API in `include/mle/`) is the mysqld side of the protocol: the codec, the
  worker client (the call loop), the launcher client, the set-up of each worker class (`defaults.cc`). It has no
  MySQL dependencies; the unit tests and the harness use it without mysqld. It builds on `shared/`, the code every
  MLE process uses: the protocol's constants and layouts, the launcher's messages, the zone files' reader.
- **`mle_launcher`** (`launcher/`) starts and sandboxes workers on request. mysqld never forks.
- **The workers** (`worker/`), three kinds that speak the same protocol and give guest code the same SQL API:
  - the **JVM worker**: a small C++ bootstrap (`mle_worker`) that installs seccomp and starts a JVM through JNI, and
    the Java worker (`mle-worker.jar`): GraalJS, GraalPy, Java routines, the SQL API, the vector and statistics
    library;
  - the **CPython worker** (`mle_cpython_worker`): the distribution's CPython embedded in C++, with numpy;
  - the **V8 worker** (`mle_v8_worker`): the distribution's libnode (V8) as a bare isolate.

  The two native workers share C++ in `worker/common/` (the mailbox, the wire reader and writer, statements, RESULT
  bodies) and, like the JVM worker, install the seccomp filter in it.

## Code map

The repository's README has the full layout table; the main files:

| Directory | What |
|---|---|
| `component_mle/` | `component.cc` (registration, services), `session.cc` (per-session state, workers per principal and kind, prepare, call, report, KILL), `routine.cc` (a routine's description and arguments), `sql.cc`, `sql_statements.cc`, `sql_results.cc` (SqlRunner: SQL from routines), `engine.cc` (launcher, worker kinds, per-account cache), `privileges.cc` (`CREATE_<LANGUAGE>_ROUTINE`), `settings.cc`, `status.cc`, `udfs.cc`, `accounts.cc` (accounts that change), `time_zone.cc` |
| `include/mle/` | the host library's API: `codec.h`, `value.h`, `worker.h`, `launcher.h`, `defaults.h` |
| `host/` | `codec.cc`, `worker.cc` (the call loop, SQL serving, KILL, waiting), `launcher.cc`, `defaults.cc` (the worker classes: executables, JVM options, sandbox paths) |
| `shared/` | used by every process: `protocol.h` (the constants and layouts of the specification), `launcher_protocol.h/.cc` (the launcher's messages), `tzif.h/.cc` (a reader of the compiled zone files in `$TZDIR` or `/usr/share/zoneinfo`: the component converts `TIMESTAMP` values with it, the V8 worker JavaScript's local time; Appendix A) |
| `launcher/` | `main.cc` (the poll loop, spawn, pools), `child.cc` (between clone and exec: descriptors, rlimits, Landlock), `cgroup.cc` |
| `worker/graalvm/` | `main.cc` (the JVM worker's JNI start), the Maven build of its Java part (`pom.xml`, `python/pom.xml`) |
| `worker/graalvm/src/main/java/com/percona/mle/worker` | the JVM worker: `Main`, `Dispatcher`, `Polyglot`, `JsOracle`, `JavaRoutines`, `GuestSql`, `JsSql`, `PySql`, `JavaSql`, `Values`, `LibraryFileSystem`, `Mailbox`, `Control`, watchers |
| `.../api`, `.../sql`, `.../vectors`, `.../stats` | what routines see: `Mle`, `MleSqlException`, ...; the SQL object model (`Session`, `SqlResult`, `Row`, ...); the vector and statistics library (`Vectors`, `Stats`, ...) |
| `worker/graalvm/python/` | GraalPy's numpy virtual environment (GraalPy Maven plugin) |
| `worker/cpython/` | the CPython worker: `main.cc` (embedding), `module.cc` (`_mlewire`), `codec.cc`, `mailbox.cc`; its Python code in `python/mle_cpython/` (`worker.py`, `sql.py`, ...) |
| `worker/v8/` | the V8 worker: `worker.cc`, `values.cc`, `modules.cc`, and the JavaScript it embeds (`api.js`, `sql.js`) |
| `worker/common/` | C++ shared by the workers: the seccomp filter every worker kind installs (`seccomp.cc`); the rest by the CPython and V8 workers |
| `tools/` | `mle_package` (the DBA's package tool), `mle_aot_cache` (the JDK AOT cache at install) |
| `perf/harness/` | `mle_harness`: benchmarks of the host library and JVM workers without mysqld |
| `unittest/` | GoogleTest binaries (`mle_*-t`), in a directory per what they test (`shared/`, `host/`, `launcher/`, `component_mle/`, `worker/`); `support/`: their shared helpers, `mle_test_worker` (a scripted worker), `mle_proto_scripts` |
| `mysql-test/suite/component_mle/` | the MTR suite |
| `docs/` | `protocol.md` (the specification), `limits.md`, `prewarming.md`; the `mle_docs` target (Doxygen and Javadoc) |
| `cmake/`, `packaging/`, `docker/`, `perf/` | building against a server tree, packages (deb, rpm, AppArmor, SELinux), images, benchmarks |
| `ci.sh` | builds the tree and runs every test |

## Design decisions

The main decisions, with the reasons that still hold. Code comments refer to the design notes they come from (for
example `exp note 39`, `15 §1`, `D-8`); those notes are not published, so the reasons are summarised here.

| Decision | Why |
|---|---|
| **Out of process.** Routines never run in mysqld. | numpy and other native code can read process memory and crash the process; GraalVM's in-process sandbox can't contain native extensions. A process boundary also gives per-worker memory limits and makes a crash cost one worker. |
| **A worker per session, principal and worker kind.** | Code of one account must never see another account's data. The principal is a pair of accounts: the one that owns the code (the routine's definer) and the one whose rights it runs with (the definer, or the caller for `SQL SECURITY INVOKER`); `docs/protocol.md` §1. |
| **A launcher.** mysqld asks a small single-threaded process to spawn workers. | Forking a large multi-threaded mysqld is unsafe and slow; the launcher owns cgroups and the pools, and needs no privileges mysqld lacks. |
| **One specified protocol, several workers.** | `docs/protocol.md` (1.0) is the contract between the host and every worker; the host trusts nothing a worker sends. One conformance suite (`mle_worker_conformance-t`) runs the same cases against every worker kind. |
| **One JVM for three languages.** Java on HotSpot; GraalJS and GraalPy in one polyglot `Context`. | Calls between languages are in-process function calls; one SQL API, one value conversion, one memory limit. Java routines run on the real JDK (Vector API, threads, javac). |
| **Native workers for one language each:** CPython (`LANGUAGE CPYTHON`) and V8 (`LANGUAGE JS`). | Python and JavaScript in a few tens of MB per worker instead of hundreds, with a first call in tens of milliseconds; calls to other languages stay the JVM worker's. |
| **Fresh globals per call.** | Calls must not leak state through globals (MySQL's JavaScript semantics); state that should persist goes into libraries, per worker. |
| **SQL through the server's statement services**, in the caller's session. | The same transaction, locks and privileges as an SQL routine; replication works unchanged; no second connection. |
| **The worker is untrusted.** | Everything read from shared memory is copied before it is validated; a protocol violation ends the worker. |
| **Workers are reused only for the same principal**, after a reset. | JIT-compiled code stays warm for the account's next session without crossing the account boundary. |
| **Errors carry their location; the trace is kept per session.** | Users need to know where code failed without a second query. |
