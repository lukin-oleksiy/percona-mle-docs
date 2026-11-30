# Limitations

What MLE doesn't do (yet), and the edges to know about. MLE is an MVP.

## Platform

- **Linux only, x86-64.** Workers are sandboxed with Landlock (kernel 6.12 or newer) and seccomp; on RHEL-like
  systems Landlock must be enabled on the kernel command line.
- **A per-worker memory limit needs a delegated cgroup** (systemd `Delegate=yes`, or a privileged container).
  Without it, JVM and V8 workers have only their heap limits, and CPython workers none.
- **The CPython worker** runs `LANGUAGE CPYTHON` routines only: they cannot call JavaScript or Java, use libraries
  of other languages or the GraalVM-only helpers (the Java helper library runs in the JVM worker). The V8 worker
  (`LANGUAGE JS`) likewise runs JavaScript alone, without the helper library.

## Routines

- **Functions can't run SQL** (the server refuses statements in functions and triggers): use a procedure.
- **No state between calls in globals:** every call starts with fresh global variables. Libraries, Python modules and
  Java static fields keep state per worker (for caches); data belongs in tables.
- **Threads:** Python routines can't start threads. Java threads must end with the call: a thread left running
  retires the worker, and `KILL` doesn't stop a routine's own threads (only the call).
- **Values from other languages** are valid during the call that got them.
- **numpy from JavaScript and Java:** module functions take JavaScript and Java arrays, but the methods of a numpy
  array take numpy arrays or Python lists (`a.dot(np.array(b))`).
- **JavaScript is not Node.js:** no `fs`, `process`, `http` or timers (`setTimeout`).
- **Python C extensions** in `LANGUAGE PYTHON` need a GraalPy build (GraalPy's binary wheels, or a build from
  source); `LANGUAGE CPYTHON` uses ordinary CPython wheels.
- **`mle_eval`** can't run SQL and keeps nothing between calls.
- **JavaScript `await`:** a routine with `await` at the top level of its body (not in a nested function, a string
  or a comment) is compiled as an asynchronous function. In `LANGUAGE JAVASCRIPT` such a routine can't be called
  from the SQL of another routine of the same worker (its promise cannot settle); in `LANGUAGE JS` (V8) it can.
- **JavaScript built-ins are shared by a worker's calls:** every call has fresh global variables, but a change to a
  built-in object (`Array.prototype`, `JSON`) stays for the account's worker.
- **JavaScript `Date` local time** (`getHours()`, `toString()`) is in the server's system time zone, while
  `DATETIME` and `TIMESTAMP` values are converted in the session's: use the UTC methods.
- **Java source is recognised by its text:** whether a routine is a method body or a class, and the class's name,
  are found by patterns, which a comment or a string that looks like a class declaration can mislead.
- **Java libraries are compiled on their own:** a Java library can't use another library.
- **A JavaScript library's name** can't contain `.` or `/`: a routine that imports such a library gets an error.
- **Two Python routines of one name** (in two schemas) used in one session: a traceback of one may show the other's
  source text at the right line number.

## Debugging

- **No step-by-step debugger** (breakpoints, variable inspection) yet: errors carry their location and traceback, and
  output can come back as warnings (see [Debugging routines](../debugging/index.md)).
- **Resetting a connection** (`mysql_reset_connection()`, as connection pools do) does not reset MLE's session
  state: printed output, the last traceback and the options of `mle_set_session_state()` stay. Call
  `mle_session_reset()` after it.
- **JavaScript has no CREATE-time check for misspelt names** (Python does; Java is compiled).

## Performance

- **A call costs about 1.2–1.3 µs** (a stored SQL function: about 1.1; js_lang inside mysqld about 1.2). It doesn't matter for a call that does real
  work; for a trivial function called on millions of rows, SQL is cheaper.
- **Warm-up:** a worker's first calls run before the JIT compiler has optimised them (seconds of CPU for heavy code).
  The pool and the per-account worker cache keep workers warm between sessions. A session's first call of a
  JavaScript or Python routine compiles it, even in a worker from the cache (for a 600-line routine about 100 ms in
  GraalPy, 11 ms in CPython, 5 ms in GraalJS); Java routines stay compiled in a kept worker (up to 64).
- **A new JVM worker answers its first call in 0.65–0.75 s** (Java, JavaScript; about 2 s for Python); the pool
  (`mle.pool_size`) hides it for new sessions.
- **Memory:** a JVM worker that uses Python and numpy needs about 0.5–0.7 GB; the CPython worker about 30 MB (see
  [Configuration and sizing](configuration.md)).
- **numpy memory in GraalPy** is freed by Java's garbage collector, which the worker runs itself as a call's memory
  grows: a collection of young objects each time it has grown by a twentieth of `mle.memory_max`, and a full one only
  as a last resort, above 85 % of it; above 90 % the kernel slows the worker down until the collector catches up. On a host whose
  CPUs are all busy, a loop that allocates large temporary arrays very fast runs several times slower there instead
  of being killed: leave headroom, or reuse arrays (`out=` arguments). The CPython worker frees numpy memory at once.
- **Python is single-threaded in a worker** (GraalPy's lock): calls between Python and the other languages are cheap,
  but don't run Python in parallel inside one call.

## Character sets

- **utf8mb4 only.** Create and call routines from connections whose character set is utf8mb4 (the default of
  MySQL's clients). Other client character sets are not supported yet: a routine created from a
  `latin1` connection stores the non-ASCII text of its SQL statements wrongly, whoever calls it later. Tables and
  columns can use any character set: the server converts on the way in and out.
- **Characters outside the Basic Multilingual Plane** (emoji, for example) in a routine's text give the server's
  warning 1300 at `CREATE` and at the first call, and `information_schema.ROUTINES` shows them as `?` (the server
  keeps that copy in utf8mb3; a stored SQL routine does the same). The routine itself runs with the right text. An
  error message loses such characters too; `mle_session_state('traceback')` keeps them.

## Data

- **The largest result** of a statement a routine runs is `mle.sql_result_max` (64 MB); read larger results in
  parts (ranges of a key) or raise the setting.
- **A routine's result** (with what it printed) and each statement it sends are limited to 64 MB.
- **A result set of more than 4096 columns** is an SQL error for the routine ("a result set of N columns: MLE passes
  at most 4096 to routines").
- **Python `VECTOR` arguments** are read-only numpy arrays, valid during the call (`copy()` to keep or change one).
- **A column named like a method of a row** (`getField`, `toArray`; in Python a list method such as `count`) is
  not an attribute of the row: read it with `row.getField('count')`.
- **The statistics helper computes in `double`:** `BIGINT` and `DECIMAL` values above 2<sup>53</sup> lose their
  last digits there, also as group keys. The vector helper computes distances in `float`.
- **The system time zone** needs a name (`TZ=Europe/Kyiv`, or `/etc/localtime` as a link into the zone database)
  for daylight saving time; without one MLE uses the current offset. `default_time_zone` avoids the question.
- **Zone data:** MLE converts `TIMESTAMP` values with the system's zone files (`/usr/share/zoneinfo`, from which
  `mysql_tzinfo_to_sql` also loads the server's time zone tables): load the tables again after a `tzdata` update.
  The languages' own clocks (`java.time` in Java routines, the local time of a JavaScript `Date`) use the zone data
  their runtime carries, which may be older than the system's: for a zone whose rules changed recently, convert with
  the values MLE passes rather than with the runtime's zone.
