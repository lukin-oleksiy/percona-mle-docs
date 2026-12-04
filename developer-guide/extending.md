<!-- check-page: skip: a description of the code -->
# Extending MLE

Recipes for the common changes. Each ends with tests and docs: an MTR test (or a case in an existing one), the user
guide page that describes the behaviour, and a run of `check_docs.py` when users see the change.

## A system variable

1. `component_mle/settings.cc`: a `reg("name", flags, comment, check, update, &arg, &var)` call in
   `register_settings`, the argument `arg` with default and limits (`def_val`, `min_val`, `max_val`). Names are
   `mle.<name>`; `PLUGIN_VAR_READONLY | PLUGIN_VAR_NOPERSIST` for paths and anything that must not change at run
   time.
2. **If it shapes workers** (memory, JVM options, the pools, prewarm): add it to `Settings` (`engine.h`), pass it in
   `start_locked` (`engine.cc`, and into the worker class in `host/defaults.cc` if the worker reads it: a JVM option,
   or an argument of the CPython or V8 worker), and make its update function restart the engine
   (`restart_engine`), refused while workers are in use. A setting of one worker kind is named after it
   (`mle.cpython_*`, `mle.v8_*`).
3. **If the worker needs it per call** (like `mle.console`, which only the server reads), keep it on the server side
   when you can: a value read per call costs nothing in the worker.
4. Tests: `basics.test` lists the variables; a test of its effect. Docs: [Reference](../user-guide/reference.md) and
   the page that explains it.

## A UDF

1. `component_mle/udfs.cc`: a class `<name>_impl` with a constructor (argument checks, result type, nullability) and
   `calculate`, defined with `DECLARE_STRING_UDF_AUTO(name)` or `DECLARE_INT_UDF_AUTO(name)` and listed with
   `DECLARE_UDF_INFO_AUTO(name)` in `g_udfs` (the `mysqlpp` wrappers register and unregister them).
2. Throw `std::invalid_argument` for errors the caller should see (`ER_UDF_ERROR` with the message); privilege checks
   with `has_global_privilege`.
3. Session state comes from `Session::current(create)`.
4. Tests: `session_state.test` or a new one; docs: [Reference](../user-guide/reference.md).

## A method of the SQL API

The JavaScript API follows Oracle's MLE documentation; every worker gives guest code the same API, so a method goes
into each of them.

1. **The JVM worker:** implement it in `com.percona.mle.sql` (`Session`, `SqlResult`, `PreparedStatement`, ...):
   this is what Java routines call directly. Expose it to JavaScript and Python in `GuestSql`: add the name to the
   class's `NAMES` and a `case` in `call` (arguments as polyglot `Value`s; convert results with `lang.list`,
   `lang.value`). Python gets the snake_case name automatically (`PySql.member`).
2. **The CPython worker:** `worker/cpython/python/mle_cpython/sql.py` (the same names as the JVM worker's Python
   API).
3. **The V8 worker:** `worker/v8/sql.js` (it must behave as `JsSql.java`).
4. If it needs the server, add an `SqlAction` (or reuse one): the specification first (`docs/protocol.md` §10; a new
   action needs at least a minor version), then `protocol.h`, the codec, `SqlRunner::handle`, the JVM worker's
   `SqlBridge` and `worker/common/` for the native workers.
5. Tests: `sql_js_api.test`, `sql_py.test`, `sql_java.test` (their `v8_` and `cpython_` variants run the same test
   on the V8 and CPython workers), a case in `mle_worker_conformance-t` for behaviour every worker shares. Docs:
   [SQL from routines](../user-guide/sql.md).

## A data type

1. `component_mle/routine.cc`, `describe()`: the SQL type's wire tag and `ParamType` (name, length, precision, scale).
2. The server side's reading and binding: `Routine::read_args`, `Routine::store_results`, and `read_row` /
   `bind_value` (`sql_results.cc`, `sql_statements.cc`) for SQL from routines.
3. The codec, if a new tag is needed: the specification first (`docs/protocol.md` §7.2, §7.3; a new SQL type needs
   at least a minor version), then `protocol.h`, `codec.cc`, `mle_codec-t`, `Wire.java`, `Values.read`,
   `worker/common/`.
4. The JVM worker: `Values.writeAs` (the result in the declared type), and each language's mapping: `JsOracle`
   (`converter`, `hostForm`, `toJava`), `Polyglot` (`converter`, `hostForm`, `toJava`), `JavaRoutines.javaType`, and
   the SQL API mappers (`JsSql.value`, `PySql`, `JavaSql`). The CPython worker: `codec.cc` and `sql.py`; the V8
   worker: `values.cc` (by `JsOracle`'s rules).
5. Tests: `execute.test` (every type in and out), the SQL API tests, `mle_worker_conformance-t` (values round trip
   in every worker kind), `mle_cpython_codec-t`, `mle_v8_values-t`. Docs: the type tables of the language pages.

## A language

GraalVM languages (Ruby, R, WebAssembly) fit the JVM worker's polyglot `Context`; another runtime is a new worker
kind, as the CPython and V8 workers are.

1. **The server:** the language name in `CREATE ... LANGUAGE x` must reach the component: a bit of `Language` and
   `language_bit` (`component_mle/component.h`), `mle.languages` (`settings.cc`), the capability query, a dynamic privilege
   `CREATE_<X>_ROUTINE` (`kPrivileges`, `privileges.cc`), the display name for errors (`display_language`). Its
   identifier in the protocol goes into the specification's Appendix B.1.
2. **In the JVM worker:** the language's jars (`worker/graalvm/pom.xml`), `Polyglot.prepare` (wrapping a body with the
   parameters, fresh globals per call), argument and result conversion (`hostForm`, `toJava`), the SQL API's
   globals for it (like `JsSql`/`PySql`), libraries in `LibraryFileSystem`, and `READY`'s language list.
3. **A new worker kind:** an executable that implements `docs/protocol.md` (C++ can build on `worker/common/`) and
   installs the seccomp filter before any guest code; a `WorkerKind` (`engine.h`) and its worker class
   (`host/defaults.cc`), its `mle.<kind>_*` variables, an install component and package, and its cases in
   `mle_worker_conformance-t`.
4. **The sandbox:** the language's resources must be readable under Landlock (the class's paths in
   `host/defaults.cc`), and anything it starts (threads, processes) must stay within the rules of
   [Processes and the sandbox](processes.md).
5. **Tests and docs:** a language page in the user guide, and the matrix on [Languages together](../user-guide/polyglot.md).

## A message of the protocol

See [The wire protocol](protocol.md#changing-the-protocol).

## Conventions

- **Comments say why,** with the measurement or the case behind a decision; code that follows a design note cites it
  (`exp note 39`, `15 §1`). Keep the reasons in this guide when they matter to a change.
- **Errors:** routine errors as the routine's (6113 or the SQL error), MLE's own as 6000/6111 (see
  [The server side](server-side.md#errors)).
- **The worker is untrusted:** validate everything the host decodes; bound what a worker can make mysqld allocate.
- **Spec first:** a protocol change, or a weakness found in it while coding, goes into `docs/protocol.md` first,
  then into the host and every worker.
- **C++20,** headers `.h`; includes of the project's headers are paths from the repository's root
  (`"component_mle/session.h"`, `"shared/protocol.h"`), libmle_host's API is `"mle/worker.h"`; Java 25.
- **Behaviour the user sees** goes into the user guide in the same change, with a runnable example.
