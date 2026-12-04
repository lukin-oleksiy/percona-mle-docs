<!-- check-page: skip: a description of the code -->
# The server side

## The language router (server branch)

`component_lang_router` lives in the server tree (`components/lang_router/`), built when `js_lang` is enabled or with
`-DWITH_LANG_ROUTER=ON`. It is what MLE needs from the server.

- **The services it routes:** `external_program_execution` (init, parse, execute, deinit of a routine),
  `external_program_capability_query`, `external_library` and `external_library_ext` (`CREATE LIBRARY`). The server
  has one default implementation of each; the router registers itself as that default in its `init` (a component's
  `PROVIDES` list would be registered too late), and keeps the previous implementations as backends.
- **Choosing a backend:** for a new routine the router reads its language and asks each language component
  (`supports_language`); `lang_router.language_map` settles a language two components claim (`JS` by `js_lang` or by
  MLE's V8 worker, e.g. `JS=js_lang`). The handle remembers its backend: later calls go straight to it. Libraries are
  routed by their language the same way.
- **After `init`,** a routine's calls go to its backend through the handle, without a lookup by language.
- **External functions' context:** the branch also keeps an external function's runtime context (`sp_rcontext`)
  across the calls of one statement, instead of building it for every row: about a fifth of the per-call cost.
- **Tests:** the `component_lang_router` suite and `main.sp*`.

## The statement service (server branch)

- **`use_cursor`:** a statement attribute (default true) of the `mysql_stmt_*` services. A prepared SELECT opens a
  server-side cursor, which materialises the whole result into a temporary table and hands rows back from it; with
  `use_cursor = false` execution collects the result like a regular statement, within `buffer_capacity`. MLE turns
  the cursor off: for a 16 MB result it was 13 of 30 ms (exp note 44).
- **Tests:** `test_services.test_execute_prepared_statement` (debug builds: the test component's `no_cursor` debug
  keyword).

## component_mle

### Registration

`component.cc` registers, in `init`: the system variables (`settings.cc`), the status variables (`status.cc`), a THD
slot for the session state, the dynamic privileges `CREATE_JAVASCRIPT_ROUTINE`, `CREATE_PYTHON_ROUTINE`,
`CREATE_JAVA_ROUTINE`, `CREATE_CPYTHON_ROUTINE` and `CREATE_JS_ROUTINE` (js_lang's too: registering it again succeeds,
and MLE never unregisters it), the UDFs (`udfs.cc`), and it starts the engine. If anything fails, everything registered
is undone and `INSTALL` fails. It also provides event-tracking services: authentication events (`DROP USER`,
`RENAME USER`: the account's kept workers are destroyed and the workers sessions hold for it retired), the end of statements
that may create an account or change libraries, connection events (`COM_CHANGE_USER`: the session's workers are
released) and global variables (rights can depend on them). `deinit` refuses while sessions have MLE state or routines
are cached (error 6003, "Cannot uninstall due to connected sessions").

### Services

| Service | Implementation |
|---|---|
| capability query | the languages in `mle.languages` whose worker kind is installed (`JAVASCRIPT`, `PYTHON`, `JAVA`: the JVM worker; `CPYTHON`; `JS`: the V8 worker) |
| `init` | `Routine::create`: the routine's description into a `PrepareMsg` |
| `parse` | `Session::parse`: privilege check (`check_create_privilege`), `PREPARE` (syntax errors fail `CREATE`), CREATE-time checks as warnings |
| `execute` | `Session::execute`; a routine whose language `mle.languages` no longer lists is refused |
| `deinit` | `Session::forget`, `DROP` in the worker |
| `external_library*` | `Libraries::parse_ext`: privilege check, `PARSE_LIBRARY` (syntax only; the server stores the body) |

### Sessions (`session.cc`)

A `Session` per THD (in the THD slot), created at a session's first MLE routine:
- **workers** by principal and worker kind (`Slot`; the principal is a pair of accounts, `docs/protocol.md` §1), and
  workers retired during nested calls, kept until the outermost request ends;
- **console:** the session's stdout and stderr, the last call's output, the last error's stack trace and traceback;
- **options:** the session's fixed options (§9.8: the time zone and the `mle_set_session_state` settings when its
  first worker takes them), sent to each worker with `OPTIONS`;
- **`mle.console`:** output and tracebacks as warnings (at most 100 lines per stream and call).

`Hooks` (a `mle::CallHooks`) is what the host library calls back during a call: SQL (`SqlRunner`), library requests
(the import rule; bodies through the `mysql_library` service), liveness and kill checks. `KillGuard` connects the
THD's kill handler to the workers of the call; it is installed only once a request waits long enough for the host to
sleep (`install_kill_handler`), since a short call doesn't need it.

### SQL from routines (`sql.h`; `sql.cc`, `sql_statements.cc`, `sql_results.cc`)

`SqlRunner` runs a call's statements through the server's component services (`mysql_stmt_factory`,
`mysql_stmt_execute`, `mysql_stmt_execute_direct`, `mysql_stmt_bind`, `mysql_stmt_result`, `mysql_stmt_metadata`,
`mysql_stmt_resultset_metadata`, `mysql_stmt_get_*`, `mysql_stmt_diagnostics`, `mysql_stmt_attributes`) in the caller's
THD. Results are read row by row into wire values (`read_row`); parameters bound by type (`bind_value`). A result set of
more than 4096 columns is refused (§12). Prepared statements a call has finished with are kept for the same text
(`mle.sql_statement_cache`), and what a call's open results hold in the server is bounded (`SqlBudget`,
`mle.sql_call_results_max`, §10.7). An error stays in the caller's diagnostics area while the routine decides: if it
lets the error escape, the client gets it unchanged; if it goes on, the area is cleared at its next request. A routine's
own `SqlError` is raised with a generated `SIGNAL`.

### Settings, status, UDFs

- `settings.cc`: every `mle.*` variable (`reg(...)`: name, flags, comment, check and update functions, and the argument
  with default and limits). Variables that shape workers restart the engine in their update function, refused while
  workers are in use.
- `status.cc`: `mle_*` status variables, from atomic counters and the engine.
- `udfs.cc`: `mle_session_state`, `mle_session_reset`, `mle_set_session_state`, `mle_eval`, `mle_packages`,
  `mle_packages_refresh` (and `mle_debug_worker_pid([kind])` in debug builds), with the `mysqlpp` UDF wrappers.

### Errors

| Code | Name | Use |
|---|---|---|
| 6000 | `ER_LANGUAGE_COMPONENT` | `MLE> ...` (the engine, a lost worker), `MLE-Type> ...` (conversions), warnings |
| 6111 | `ER_LANGUAGE_COMPONENT_INTERNAL` | MLE's own failures; details only in the error log |
| 6112 | `ER_LANGUAGE_COMPONENT_CONCURRENCY_LIMIT` | `mle.max_workers` |
| 6113 | `ER_LANGUAGE_COMPONENT_RUNTIME` | `<Language>> message (where)`: the routine's own errors |
| others | `..._TIMEZONE`, `..._KEYWORD`, `..._UNSUPPORTED_LANGUAGE`, `..._SET_SYSTEM_VARIABLE`, `..._CANNOT_UNINSTALL` | |

The rule: a routine's own error (its code, its SQL) is reported as the routine's (6113 or the SQL error itself); what
MLE itself failed at is 6000 or 6111, never mixed with routine errors, so that applications can tell them apart.
