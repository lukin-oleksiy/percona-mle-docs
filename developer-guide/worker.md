<!-- check-page: skip: a description of the code -->
# The workers

Three kinds of worker implement the same protocol (`docs/protocol.md`) and give guest code the same SQL API:

| Worker | Executable | `worker_class` | Languages | Code |
|---|---|---|---|---|
| JVM worker | `mle_worker` | `jvm` | `js`, `python`, `java` (`LANGUAGE JAVASCRIPT`, `PYTHON`, `JAVA`) | `worker/graalvm/` |
| CPython worker | `mle_cpython_worker` | `cpython` | `python` (`LANGUAGE CPYTHON`) | `worker/cpython/` |
| V8 worker | `mle_v8_worker` | `v8` | `js` (`LANGUAGE JS`) | `worker/v8/` |

Most of this page is the JVM worker: a JVM started by `mle_worker` after its lockdown. Its Java code is in
`worker/graalvm/src/main/java/com/percona/mle/`: `worker` (the implementation); `api`, `sql`, `vectors` and `stats` (what
routines see); `internal` (the engine behind `vectors` and `stats`, which guests cannot look up). The
[CPython](#the-cpython-worker) and [V8](#the-v8-worker) workers follow.

## Start

`Main.run` (called through JNI by the bootstrap) maps the mailbox, starts the `Control` thread, prepares what the
worker class asks for (the JVM property `-Dmle.prewarm`: `java` and `context`, the polyglot engine and context,
always; from `mle.pool_prewarm` `js`, `python`, `numpy` before `READY`; `vectors` after `READY`, while the worker waits in the
pool), sends `READY` (worker class `jvm`, the languages it can run), and enters the dispatcher's loop. JavaScript and
GraalPy not prepared in advance are set up on their first use. JVM workers start from the JDK's AOT cache (classes
and profiles recorded by `Train` at build time).

## Requests

**`Dispatcher`** handles the host's requests on the worker's main thread, one at a time: `PREPARE`, `CALL`, `DROP`,
`RESET`, `OPTIONS`, `PARSE_LIBRARY`.
- While a call runs, the routine's SQL and library imports are requests to the host (`SQL`, `LIBRARY`); the host may
  answer with a nested `CALL` or `PREPARE` (a routine called from that SQL), which the dispatcher handles recursively
  at depth + 1.
- Errors become `RESULT` statuses: a guest exception (with its frames, innermost first, and source lines), an
  interrupt, exhaustion (`OutOfMemoryError`, `StackOverflowError`, GraalPy's `MemoryError`), an internal error. A
  worker whose state may be damaged sets the `TAINTED` flag in its `RESULT`s, and the host retires it after the
  top-level request.
- After `RESET`, the worker collects garbage only once no request has come for 200 ms, so a session taking a reused
  worker doesn't wait for it. A worker with GraalPy set up that is idle in its session for `mle.idle_trim_ms` gives
  memory back the same way (a full GC and `malloc_trim`).

| Class | Role |
|---|---|
| `Main` | the JNI entry: wiring, prewarm, `READY`, the loop |
| `Dispatcher` | requests, nesting, results, errors |
| `Mailbox`, `MessageReader`, `MessageWriter`, `Wire`, `Native` | the mailbox through the FFM API (futexes, atomics), messages in place, constants, libc calls |
| `Control` | the control socket: `INTERRUPT` (delivered to the running request only, once; one for a request not begun yet waits for it), EOF (the worker ends) |
| `Console` | a call's stdout and stderr, for `RESULT` |
| `Options` | integer and decimal types, the time zone |

## Languages

- **`Polyglot`** owns the one polyglot `Context` of the worker (GraalJS and GraalPy; the engine and context are made
  at start, each language set up in it at its first use unless pre-warmed) and prepares and calls their routines.
  - The `Context` is built with host access to Java objects but not to the worker's classes, class loading,
    reflection, threads, processes or JMX (`lookupAllowed`); a read-only virtual file system serves libraries
    (`LibraryFileSystem`) and packages.
  - **JavaScript** routines get a wrapper function (`JsOracle`): parameters as variables, strict mode, a fresh
    `globalThis` per call, `await` support, `OUT` parameters returned as an array; arguments are converted inside the
    wrapper, so a call is one host-to-guest call.
  - **Python** routines: the body is parsed (`ast`), dedented, and wrapped as a function (with an inner function for
    `OUT` parameters); each call runs the compiled code over a copy of the routine's base globals. A `SyntaxError` of
    the compiled tree is re-raised with its location (GraalPy can't pass it to Java otherwise). At `CREATE`,
    `_check_names` reports names that are never bound.
  - **numpy across languages** (`importPython`, `Mle.importPython`): modules come through a wrapper whose functions
    convert JavaScript and Java arrays (bulk copies in `bulkArray` for numbers); an import hook registers numpy's
    scalar types as numbers for the other languages and makes `numpy.array`/`asarray`/`asanyarray` accept foreign
    arrays. (GraalPy alone gives Python foreign arrays as `polyglot.ForeignList`, which numpy's C code can't read.)
  - Python can't start threads (`threading` is patched to refuse).
- **`JavaRoutines`** compiles Java routines with `javac` in memory: a body becomes a static method of a class (with
  imports of `java.math`, `java.time`, `java.util` and MLE's API; `OUT` parameters as one-element arrays), or the
  source's public class is used. Each routine gets a class loader of its own whose parent is one loader per worker
  (`API_LOADER`): the JDK, MLE's API and the DBA's jars (`<mle.package_dir>/java`), so that the jars' classes are
  loaded once and their static state is one for every routine and Java library. Java libraries are compiled with
  the routine; for JavaScript and Python each gets a loader of its own under the same parent. Prepared routines are
  cached per worker by content (schema, source, libraries), so a later session of the account reuses loaded
  classes.
- **`FrameLimit`** (a Truffle instrument on JavaScript's root nodes) refuses JavaScript calls deeper than 1000
  frames, MySQL's limit for JavaScript routines; Python has its own recursion limit.

## The SQL API

- **`com.percona.mle.sql`** is the SQL object model, implemented once in Java: `Session`, `SqlExecute`,
  `PreparedStatement`, `SqlResult` (rows fetched in chunks), `Row`, `Column`, `Warning`, `SqlOptions`, `Schema`,
  `Table`, `Routine`, `Argument`, `Functions` (`mysql.rand`, `uuid`, ...). It talks to the host through `SqlBridge`
  (`SQL` requests).
- **`GuestSql`** exposes it to JavaScript and Python as polyglot proxies; **`JsSql`** and **`PySql`** add each
  language's globals (`session`, `mysql`, `SqlError`), names (snake_case in Python) and value mappings;
  **`JavaSql`** maps values for Java routines (`Mle.session()`).
- `fetch_columns` (Python) reads the remaining rows column by column into numpy arrays filled with one memory copy:
  with the row count known, the arrays are allocated first and each later chunk is copied from the mailbox
  straight into them while it is decoded (`RowSink`), with no `float[]` per `VECTOR`. JavaScript rows get each
  `VECTOR` as a heap `ByteBuffer` that the `Float32Array` shares (one copy).

## Values

- **`Values`** decodes wire values into a neutral Java form (`read`), encodes parameters (`writeParam`) and converts
  a routine's result to the declared SQL type (`writeAs`: ranges, rounding, `SET`/`ENUM` text, dates in the
  session's time zone). Conversion failures are errors of the language `MLE-Type`.
- Per language: `JsOracle.hostForm`/`toJava` (JavaScript routines' arguments and results), `Polyglot.hostForm`/
  `toJava` (Python), and the SQL API mappers for rows.
- `VECTOR` arguments for Python are numpy arrays reused per parameter (read-only, valid during the call).

## Libraries

`LibraryFileSystem` resolves `/schema/name` imports (JavaScript `import`, Python `import_library`, Java
`Mle.importLibrary`, and `USING`) by asking the host (`LIBRARY`, with the hash of the body it has). Bodies are cached
per worker; confirmations per routine and epoch (a new `PREPARE` starts a new epoch), because whether a routine may
import a library depends on the routine (its schema and `USING`). A changed library is used from the next statement.

## Watchers

- **`MemoryWatch`:** native memory (numpy) is freed only when Java's garbage collector collects the Python object
  that refers to it; numpy's `malloc` doesn't make the JVM collect. While a call runs, the watcher samples the
  resident size every 10 ms; when it has grown by a twentieth of the limit since the last time, it causes a
  *young* GC: it allocates short-lived garbage until a weak reference to a fresh object is cleared (~1 ms pause,
  frees the arrays that died young). It does not call `System.gc()` on the way: a forced full GC took 125-190 ms
  and made every ~25th call of a 16 MB `fetch_columns` stream that slow (exp note 45). Only as a last resort, when
  the worker is still above 85 % of the limit after a young GC and has grown by a twentieth of it since the last
  full GC, it forces one (old objects keep their native memory until a full GC; exp note 46). Counted in
  `mle_worker_memory_young_gcs` and `mle_worker_memory_full_gcs` (the `System.gc()` calls between requests: in
  `mle_worker_idle_gcs`; protocol §3.1). JVM workers run with `-XX:MetaspaceSize=64m` (`host/defaults.cc`): the
  class metadata a GraalPy worker loads would otherwise pass the JVM's first threshold for it, and the JVM would run
  a full GC inside a call that frees nothing.
  Freed arrays reach the system at once because workers run with a fixed glibc mmap threshold
  (`mle.malloc_mmap_threshold`, `GLIBC_TUNABLES`): glibc's adaptive threshold rises to 32 MiB after frees, and then
  freed 16 MB arrays stayed in malloc's heap until the worker was killed. Since every large array then gets fresh
  pages, numpy's transparent huge pages (`NUMPY_MADVISE_HUGEPAGE`) depend on the host: with THP defrag `madvise`
  each page fault in a huge-page region may wait for the kernel to compact memory, which on a host with fragmented
  memory stalled the workers on every array, raised memory pressure to 30-70 % with RAM free (systemd-oomd then
  kills), and doubled to quadrupled P4's p99 at 8 clients. Where the kernel does not stall for them (defrag `defer`
  or `never`) they are worth having: a fault per 2 MB instead of per 4 KB made numpy work about a third faster
  (e2e bulk Python p50 21 instead of 31-34 ms). `mle.numpy_huge_pages = AUTO` (the default) decides by the host's
  settings when the engine starts (`numpy_huge_pages_safe()`, host/defaults.cc; exp note 77). The JVM worker passes the variable on to GraalPy's
  context, which sees no process environment.
- **`ThreadWatch`:** a routine must not leave threads behind (they would outlive the call, escape `KILL` and serve
  the account's next session). At `RESET`, and at most every 5 seconds after a request, the worker looks for threads
  that aren't the runtime's (by name and by stack: code of a routine, a library or a DBA jar; any live virtual thread;
  a thread started but not yet run); with one, the worker is tainted and not reused.
- **`memory.high`:** the launcher throttles a JVM worker at 90 % of `mle.memory_max` instead of letting the kernel
  kill it at 100 %, so that its garbage collections, which free GraalPy's numpy memory, catch up.
- **`VectorWarmup`** compiles the vector helper's kernels while a pool worker waits.

## What routines see (`com.percona.mle.api`, `.vectors`, `.stats`)

- `com.percona.mle.api`: `Mle` (`session()`, `importPython`, `importJs`, `importLibrary`, `context()`),
  `MleSqlException`, `MleJson`, `MleSql` (a low-level SQL client).
- `com.percona.mle.vectors`: `Vectors`, `VectorSet`, `QuantizedSet`, `Matches` and the other results (the vector
  helper).
- `com.percona.mle.stats`: `Stats` and the statistics classes, `Frame`.
- `com.percona.mle.internal` (not for routines): `VectorEngine` (the kernels and their threads) and `GuestVectors`
  (guest arrays to Java). The packages split the source tree for its maintainers, not to restrict routines: members
  one package needs of another are public and check their arguments (the engine builds its results with the
  `Matches` constructor; `Vectors.pca` calls `Pca.ofRows`). `Polyglot.lookupAllowed` refuses the package to
  JavaScript and Python. Java routines cannot compile against it (`JavaRoutines` hides it, and
  `com.percona.mle.worker`, from javac: an error at `CREATE`) nor load it (`ApiLoader`).

These are the JVM worker's only.

## The CPython worker

`mle_cpython_worker` embeds the distribution's CPython (3.12 or later) and runs `LANGUAGE CPYTHON`.

- **Start** (`main.cc`): not dumpable, the seccomp filter, the mailbox and the control thread, then CPython with an
  isolated configuration: the standard library it was built for, its own package (`--code`, `mle_cpython`) and the
  `--site` directories (numpy, the DBA's packages in `<mle.package_dir>/cpython/site-packages`); no `site` module,
  no bytecode writing. `mle_cpython.worker.start()` returns the `Dispatcher`, whose `serve()` posts `READY` (worker
  class `cpython`, language `python`); a start that fails posts a failed `READY` with the reason.
- **Requests:** `worker.py`'s `Dispatcher.serve` calls `_mlewire.serve` (`module.cc`), the request loop in C++;
  top-level calls of simple routines (no `OUT` parameters, no `USING`) run there without Python's dispatcher, the
  others go to `Dispatcher.handle`. `codec.cc` converts values, rows and columns (into numpy arrays for
  `fetch_columns`).
- **The SQL API** is `sql.py` (with `sql_batch.py`), with the same names as the JVM worker's Python API; a partly
  read result is drained before the routine's next statement, as in the other workers. Libraries: `libraries.py`.
- **Interrupts** (`mailbox.cc`): waits release the GIL; an `INTERRUPT` raises `KeyboardInterrupt` in the serving
  thread at its next bytecode.
- **Limits:** guest code can't start threads (`_ban_threads`); memory is the cgroup's (`mle.cpython_memory_max`), and
  CPython frees numpy memory by reference counting at once (no `memory.high`). numpy's huge pages and malloc's mmap
  threshold follow `mle.numpy_huge_pages` and `mle.malloc_mmap_threshold`, as in the JVM worker. A host message
  larger than a quarter of that memory is failed where it belongs instead of held (`--message-mb`, §5.3).
- **Not here:** Java and JavaScript routines, calls to other languages, the `com.percona.mle.vectors` and `.stats` helpers.

## The V8 worker

`mle_v8_worker` runs `LANGUAGE JS` on the distribution's libnode: V8 as a bare isolate, without a Node.js
environment (V8 itself is not built here).

- **Start** (`main.cc`): not dumpable, the seccomp filter, the mailbox and the control thread, then one isolate and
  context on the main thread, `READY` (worker class `v8`, language `js`) and the request loop (`worker.cc`).
- **Requests** (`Worker::handle`, `Worker::call`): routines in Oracle's form, errors and the console, SQL with the
  statement states of §10.1. `values.cc` converts MySQL values to and from JavaScript by the JVM worker's rules
  (`JsOracle.java`); `modules.cc` loads ES modules: database libraries and the DBA's npm packages
  (`<mle.package_dir>/js`). The SQL API is `sql.js`, with `api.js`, both embedded in the executable; it must behave
  as `JsSql.java` (the conformance suite and the `v8_*` MTR tests check it).
- **Interrupts:** `TerminateExecution`, cancelled when the request ends.
- **Limits:** the V8 heap is `mle.v8_heap_max`; running out of it ends the request as `EXHAUSTED` and retires the
  worker. The cgroup (`mle.v8_memory_max`) limits memory outside the heap.

## Shared by the native workers

`worker/common/`: `mailbox.hpp/.cc` (the start-up checks of §2, turns and waiting, chunks both ways with the size
limits, the dialogue's grammar, `READY`, `TAINTED`, the statistics, the control socket and the interrupt
bookkeeping of §11.1), `wire.hpp` (bounds-checked reading and writing; every protocol failure ends the process),
`statements.hpp` (the statement states of §10.1), `result.hpp/.cc` (`RESULT` bodies). What an engine does around a
sleep and on an interrupt are its hooks. The JVM worker has the same in Java (`Mailbox`, `MessageReader`,
`Statements`).

An `INTERRUPT` that races with the start of its request is not lost: the serving thread stores the running
request's `call_seq` before the last one begun, and the control thread reads the last before the running one, as the
JVM worker's `Control` does. A failure that would post a failed `READY` once `READY` has been posted only ends the
process, with the reason on stderr (the host reports the death, §11.4).
