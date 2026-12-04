<!-- check-page: skip: a description of the code -->
# A call, end to end

What happens for `CREATE FUNCTION f(...) LANGUAGE PYTHON AS $$ ... $$` and then `SELECT f(1)`: through the server, the
router, `component_mle`, the host library, the mailbox and the worker, with SQL coming back, and how errors and `KILL`
travel. Function names refer to `component_mle/`, `host/` and the JVM worker's Java classes; the CPython and V8
workers do the same in their own code ([The workers](worker.md)). `REVIEWING.md` in the code repository follows the
same path with every function name.

```text
 SELECT f(1)
   │ stored program runtime (sp_head, Item_func_sp)
   ▼
 component_lang_router ── init/parse/execute by the routine's language ──▶ component_mle
   │                                                                       │ Routine::create, Session::parse
   │                                                                       │ Session::execute
   ▼                                                                       ▼
                                                     Worker::call (host/worker.cc)
                                                       │ PREPARE (once per worker and routine)
                                                       │ CALL ──────────────▶ Dispatcher.call (worker)
                                                       │                        │ Polyglot / JavaRoutines
                                                       │ ◀──── SQL ─────────────┤ session.run_sql(...)
                                                       │ SqlRunner (sql*.cc)    │
                                                       │ ───── SQL_RESULT ────▶ │
                                                       │ ◀──── RESULT ──────────┘
                                                     Session::report, Routine::store_results
```

## CREATE: the router and the services

- The server calls the **external program services** (`external_program_execution`,
  `external_program_capability_query`, `external_library`, `external_library_ext`) for routines whose language isn't
  SQL. `component_lang_router` registers itself as their default implementation (by hand, in `init`: a component's
  `PROVIDES` would register too late).
- For a new routine the router asks each language component's capability query (`supports_language`), picks one
  (`lang_router.language_map` decides when two claim a language), and remembers the routine handle's backend:
  `parse`, `execute` and `deinit` then go straight to it.
- In `component_mle`, **`init` → `Routine::create`** reads the routine's description through the stored-program
  services: the language, function or procedure, the parameters (names checked against reserved words), the result
  type, the body, the schema and the `USING` libraries. Each SQL type maps to a wire tag (`describe()`,
  `routine.cc`). The result is a `PrepareMsg`.
- **`parse` → `Session::parse`** checks the language's privilege (`CREATE_<LANG>_ROUTINE`) and prepares the routine in
  the session's worker of the language's kind, so syntax errors fail `CREATE`. At `CREATE` the server doesn't tell
  the definer yet, so the code is checked in the worker of the account in force. With `check` set (CREATE only),
  the worker also reports names that are never defined (Python); the server turns those lines into warnings.

## The call

1. **`Session::execute`** reads the arguments (`Routine::read_args`, the `mysql_stored_program_runtime_argument_*`
   services; `OUT` parameters go as `NULL`).
2. **`worker_for`** (through `Session::prepared_worker`) finds the session's worker for the routine's principal and
   the language's worker kind (the principal: the definer, which owns the code, and the account whose rights it runs
   with, the definer or, for `SQL SECURITY INVOKER`, the invoker): an existing one, one kept from an earlier session
   of the same principal (`engine_reuse_worker`), or a new one from the launcher's pool (`engine_new_worker`). A
   worker gets the session's fixed options (time zone, settings) with `OPTIONS` before its first request.
3. **`prepare_in`** sends `PREPARE` once per worker and routine id. The JVM worker compiles the body: a JavaScript
   wrapper function (`JsOracle`), a Python function built from the body's AST (`_load_body`), or a Java class compiled
   with `javac` in memory (`JavaRoutines`, cached per worker by content).
4. **`Worker::call`** → `Worker::request` (`host/worker.cc`) encodes `CALL` (routine id, library epoch, arguments;
   `host/codec.cc`), posts it in the mailbox and waits (`Worker::wait_post`, `Worker::receive`): it spins, then
   sleeps on a futex, and at each bounded sleep checks the worker's liveness and the session's `KILL` state.
5. **The worker** (the JVM worker's `Dispatcher`; the CPython worker's `_mlewire` request loop and `worker.py`; the V8
   worker's `Worker::handle`) decodes the arguments, converts them to the language's values, calls the routine,
   converts the result and `OUT` values to the declared SQL types (JVM worker: `Values.writeAs`), and answers
   `RESULT` with what the call printed and, on failure, the error and its stack frames.
6. **The result:** the host decodes `RESULT`, checking every length; `Routine::store_results` stores the return
   value and `OUT` values (the `return_value_*` and `runtime_argument_*` services), the console output is kept for
   `mle_session_state` (`Session::keep_console`) and may become warnings (`mle.console`), and a failure becomes the
   MySQL error (`Session::report`).

The same call as a sequence, in the JVM worker, with one statement from the routine (next section) and no failure:

```mermaid
sequenceDiagram
  participant C as Client
  participant S as mysqld<br/>(stored programs, router)
  participant M as component_mle<br/>Session / SqlRunner
  participant H as host library<br/>mle::Worker
  participant W as JVM worker<br/>Mailbox → Dispatcher → Polyglot
  C->>S: SELECT f(1)
  S->>M: execute → Session::execute
  M->>H: prepared_worker (worker_for, prepare_in)
  H->>W: OPTIONS, PREPARE (if needed)
  M->>H: Worker::call
  H->>W: CALL (posted in the mailbox)
  Note over W: the routine runs
  W->>H: SQL (session.run_sql)
  H->>M: Worker::serve_sql → CallHooks → SqlRunner
  M->>S: statement services (the caller's session)
  S-->>M: buffered result
  H->>W: SQL_RESULT (rows in batches)
  W->>H: RESULT
  H-->>M: Worker::call returns
  M->>S: Routine::store_results, console
  S-->>C: the value of f(1)
```

## SQL from a routine

While the host waits for a `RESULT`, the worker may send `SQL` instead (the routine called `session.run_sql`); the
host serves it inside the same call (`Worker::serve_sql` → `CallHooks` → `SqlRunner`):

- **`SqlRunner`** (`sql.h`, `sql*.cc`) runs it through the server's statement services in the caller's session
  (`mysql_stmt_execute_direct` for text without parameters; prepare, bind and execute otherwise, without a cursor:
  the statement service's `use_cursor` attribute, exp note 44). Either way the server buffers the whole result, up
  to `mle.sql_result_max`; a cursor would copy it into a temporary table first. A server without the attribute
  keeps the cursor (rows up to `mle.sql_row_max`). Statement handles use utf8mb4;
  `passResultToClient` sends a result set to the client through the session's protocol. A result set of more than
  4096 columns is answered with an error.
- **Rows go back in batches** (up to `mle.sql_chunk_rows` rows, 1000 by default, and about 768 KB; the protocol's
  §10.3), so a large result doesn't need to fit in the mailbox. The runner collects a buffered result's row handles
  first, so the first batch carries the total row count (and the warnings, final once the statement ran); the
  worker sizes its arrays with it (exp note 44). The worker fetches the later batches as the routine reads them; a
  direct statement's unread rows are drained into the worker before the routine's next statement (in every worker
  kind), so the server holds at most one buffered result.
- **Functions and triggers:** the server refuses statements there; its check for direct statements misses a function
  called by a trigger, so the runner asks the prepared path once per call (`refused_here`) and rewords the refusal
  for routine authors (`explain_refusal`).
- **Nesting:** an SQL statement may call another routine (of any language). The host then sends `CALL` (or
  `PREPARE`) at depth + 1 to that routine's worker (the same one for the same principal and kind, or another
  worker of the session), and the worker handles it recursively while the outer call waits (depth at most 31).
- **Libraries:** a routine that imports a database library sends `LIBRARY` (schema, name, the hash it knows); the
  host checks that the routine may import it (its own schema, or its `USING` list), reads the body with the
  `mysql_library` service and answers with the body, "unchanged", or a refusal.

## Errors

`Session::report` maps a failed call:

| Worker status | Client sees |
|---|---|
| an SQL error the routine didn't catch, still in the diagnostics area | that error, unchanged (`propagates`) |
| an `SqlError` the routine threw | the same error, raised with a generated `SIGNAL` (`raise`); in a function, where `SIGNAL` is refused, a routine error |
| a guest exception, or the runtime's heap or stack exhausted | 6113 `<Language>> message (routine, line N, in function)`; the frames are kept for `mle_session_state('traceback')` |
| a value that doesn't fit its SQL type | 6000 `MLE-Type> ...` |
| interrupted | the server's KILL error (`ER_QUERY_INTERRUPTED`, or the server's own report) |
| the worker died, was killed or missed a deadline | 6000 `MLE> <why>`; the worker is dropped |
| a protocol violation | 6111 (internal error), the details in the error log; the worker is dropped |

## KILL

- The host's wait loop polls the session's kill state at every bounded sleep. Once a request waits long or runs
  SQL, `KillGuard` installs a THD kill handler (`Session::install_kill_handler`), so that `KILL` (or
  `MAX_EXECUTION_TIME`) interrupts at once. Either way the host sends `INTERRUPT` (with the call's sequence number)
  on the control socket of every worker that has a top-level request of the session in progress
  (`Worker::interrupt`).
- The worker's control thread interrupts the running code. The JVM worker's `Control`: `Context.interrupt` for
  JavaScript and Python, `Thread.interrupt` for Java, escalating to the other if needed; the CPython worker raises
  `KeyboardInterrupt` in the serving thread; the V8 worker calls `TerminateExecution`. An `INTERRUPT` that arrives
  before its request starts is kept for it (`docs/protocol.md` §11.1), and one that races with the start is not
  lost: the serving thread stores the running request before the last one begun, the control thread reads them in
  the other order.
- If the worker hasn't answered after `mle.interrupt_grace_ms` (at least 100 ms), it is killed and the call fails.
- A killed call reports the kill even if the routine happened to finish.
