# Concepts

MLE runs stored functions and procedures written in JavaScript, Python and Java in Percona Server. This page
explains the parts and the rules that hold in all three languages; the language pages build on it.

## Routines

A routine is created like an SQL stored routine, with a language and a body in place of SQL statements:

```sql
CREATE FUNCTION add_vat(price DECIMAL(10,2), rate DECIMAL(4,2)) RETURNS DECIMAL(10,2) DETERMINISTIC
LANGUAGE PYTHON AS $$
    return price * (1 + rate / 100)
$$;
SELECT add_vat(100, 20) AS gross;
```

```text
+--------+
| gross  |
+--------+
| 120.00 |
+--------+
```

- **The parts:** name, parameters, `RETURNS` (functions), the usual characteristics (`DETERMINISTIC`,
  `SQL SECURITY`, `COMMENT`, ...), `LANGUAGE JAVASCRIPT`, `PYTHON` or `JAVA` (or `CPYTHON` and `JS`, which run
  Python and JavaScript in workers of their own: see [Three kinds of worker](#three-kinds-of-worker)), optionally
  `USING` libraries, and the body between `$$` and `$$`.
- **Clients:** the `mysql` client of MySQL 8.4 or later, or of Percona Server 8.4 or later; the 8.0 client is not
  supported (it does not know `$$` and splits the body at its first `;`). Drivers send the statement whole.
- **Parameters** are variables of the body, of the language's types (each language page has the table: a
  `DECIMAL` is a `Decimal` in Python, a string in JavaScript, a `BigDecimal` in Java). The result is converted back
  to the declared SQL type.
- **`CREATE` checks the body:** a syntax error refuses the routine and names the line (Java is compiled; Python also
  warns about names that are never defined). See [Debugging routines](../debugging/index.md).
- **Routines are ordinary routines for the server:** `SHOW CREATE FUNCTION`, `information_schema.ROUTINES`
  (`EXTERNAL_LANGUAGE`), `DROP`, privileges, replication of `CREATE` and of the data they change.

```sql
SELECT ROUTINE_NAME, ROUTINE_TYPE, EXTERNAL_LANGUAGE FROM information_schema.ROUTINES
 WHERE ROUTINE_SCHEMA = 'app';
```

```text
+--------------+--------------+-------------------+
| ROUTINE_NAME | ROUTINE_TYPE | EXTERNAL_LANGUAGE |
+--------------+--------------+-------------------+
| add_vat      | FUNCTION     | PYTHON            |
+--------------+--------------+-------------------+
```

## Functions and procedures

| | Function | Procedure |
|---|---|---|
| Called | in expressions: `SELECT f(x)`, `WHERE`, generated values, triggers | `CALL p(...)` |
| Returns | one value | `OUT` and `INOUT` parameters; result sets to the client |
| SQL statements | no (the server refuses them in functions and triggers) | yes: queries, changes, transactions |

Each language gives the body an object `session` for SQL (see the language pages). In a function it exists, but
running a statement fails:

```sql
CREATE FUNCTION count_tables() RETURNS INT LANGUAGE JAVASCRIPT AS $$
  return session.runSql('SELECT COUNT(*) FROM information_schema.TABLES').fetchOne()[0]
$$;
SELECT count_tables();
```

```text
ERROR 6113 (HY000): JavaScript> SQL statements are not allowed in stored functions and triggers: use a stored procedure (count_tables, line 2)
```

The same code in a procedure works:

```sql
CREATE PROCEDURE count_tables_p(OUT n INT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  n = session.runSql('SELECT COUNT(*) FROM information_schema.TABLES').fetchOne()[0]
$$;
CALL count_tables_p(@n);
SELECT @n > 0 AS has_tables;
```

```text
+------------+
| has_tables |
+------------+
|          1 |
+------------+
```

## Libraries

A library is code that routines share: functions, classes, constants. It is created once and named in the `USING`
clause of the routines that need it:

```sql
CREATE LIBRARY prices LANGUAGE JAVASCRIPT AS $$
  export function withVat(price, rate) { return Math.round(price * (100 + rate)) / 100 }
$$;
CREATE FUNCTION gross_js(price DOUBLE) RETURNS DOUBLE LANGUAGE JAVASCRIPT USING (prices)
AS $$ return prices.withVat(price, 20) $$;
SELECT gross_js(100) AS gross;
```

```text
+-------+
| gross |
+-------+
|   120 |
+-------+
```

Libraries can be written in JavaScript, Python or Java, and a routine can use a library of any of the three
languages, as well as the other languages' packages, numpy and Java classes: see
[Languages together](polyglot.md). `LANGUAGE CPYTHON` and `JS` routines use libraries of their own language only.
The [Libraries](libraries.md) page has the rules.

Third-party packages (npm, PyPI, Maven) are installed by the DBA with `mle_package`, not by routines: see the
[tutorial](../tutorial/index.md#7-third-party-packages-the-dba).

## Where the code runs

Routines don't run inside mysqld. They run in **workers**: separate processes, sandboxed by the operating system,
that MLE starts and stops.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  C([Client]) -->|"CALL p()"| R
  subgraph S["mysqld"]
    R["language router"] --> M["component_mle<br/>sessions, SQL from routines"]
  end
  L["mle_launcher<br/>starts and sandboxes them"]
  subgraph W["workers: one per session,<br/>account and kind"]
    direction TB
    J["JVM worker<br/>JAVASCRIPT, PYTHON, JAVA"]
    P["CPython worker<br/>CPYTHON"]
    V["V8 worker<br/>JS"]
    J ~~~ P ~~~ V
  end
  S -->|"asks for workers"| L
  L -.->|"starts"| W
  S <==>|"shared memory"| W
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef client fill:#f3f4f6,stroke:#6b7280,color:#000
  class C client
  class R,M host
  class L infra
  class J,P,V worker
  style S fill:#3b82f61a,stroke:#1d4ed8
  style W fill:#22c55e1f,stroke:#15803d
```

- **A worker per session, account and worker kind.** A session gets a worker when it first calls a routine, for the
  account the routine runs as: its definer, or the caller with `SQL SECURITY INVOKER`. Routines of different accounts
  never share a worker, so one account's code can't see another's data. An `SQL SECURITY INVOKER` routine that
  another account defined runs with the caller's privileges but in a worker of its own, apart from the caller's own
  routines.
- **SQL goes back to the server,** in the caller's session: the same transaction, the same locks, the same
  privileges as an SQL routine of the same account.
- **The sandbox:** a routine can't read or write files, open network connections, start programs or see other
  processes. It gets the memory the DBA allows (`mle.memory_max`, `mle.cpython_memory_max`, `mle.v8_memory_max`);
  `KILL` stops it.
- **A worker that fails** (out of memory, a crash in a native library) ends with an error for that call; mysqld and
  other sessions go on.

## What lives how long

A worker outlives the call that started it: it waits in a pool before its first session, and after the session it
may wait, reset, for the same account's next one.

```mermaid
stateDiagram-v2
  direction LR
  state "In the pool" as Pool
  state "Held by a session" as Held
  state "Kept in the worker cache" as Cache
  [*] --> Pool: started, pre-warmed<br/>(mle.pool_prewarm)
  [*] --> Held: pool empty,<br/>the session waits
  Pool --> Held: a session's first call<br/>of this kind
  Held --> Cache: the session ends<br/>(RESET: its routines go)
  Cache --> Held: a later session<br/>of the same account
  Cache --> [*]: timeout, cache full,<br/>account dropped
  Held --> [*]: died, killed,<br/>out of memory
```

While a session holds a JVM worker with Python and leaves it idle, the worker gives memory back
(`mle.idle_trim_ms`); a setting that restarts the engine ends the pools and the cache.

| What | Lives for |
|---|---|
| Variables of the body, and what it stores in global variables | one call |
| The last call's output and traceback (`mle_session_state('last_output')`, `'traceback'`) | until the next call |
| Output (`print`, `console.log`): `mle_session_state('stdout')`, `'stderr'` | the session |
| Loaded routines | the session (compiled Java routines: the worker, up to 64) |
| Libraries' module state, Python modules, Java static fields | the worker: it can be kept after the session and serve later sessions of the **same account** |

Every call starts with fresh global variables:

```sql
CREATE FUNCTION calls_so_far() RETURNS INT LANGUAGE JAVASCRIPT AS $$
  globalThis.count = (globalThis.count ?? 0) + 1
  return globalThis.count
$$;
SELECT calls_so_far() AS first, calls_so_far() AS second;
```

```text
+-------+--------+
| first | second |
+-------+--------+
|     1 |      1 |
+-------+--------+
```

A library's module is loaded once per worker, so a value it keeps survives calls:

```sql
CREATE LIBRARY counter LANGUAGE JAVASCRIPT AS $$
  let n = 0
  export function next() { return ++n }
$$;
CREATE FUNCTION next_number() RETURNS INT LANGUAGE JAVASCRIPT USING (counter) AS $$ return counter.next() $$;
SELECT next_number() AS a, next_number() AS b, next_number() AS c;
```

```text
+------+------+------+
| a    | b    | c    |
+------+------+------+
|    1 |    2 |    3 |
+------+------+------+
```

Use this for caches (a parsed model, a compiled regular expression), not for data: a worker can be replaced at any
time (a memory limit, `mle_session_reset()`, a restart), and the next one starts from zero. Data belongs in tables.

## Privileges

| To | Needs |
|---|---|
| create a routine or a library in a language | `CREATE ROUTINE` on the schema and `CREATE_JAVASCRIPT_ROUTINE`, `CREATE_PYTHON_ROUTINE`, `CREATE_JAVA_ROUTINE`, `CREATE_CPYTHON_ROUTINE` or `CREATE_JS_ROUTINE` (the last shared with js_lang) |
| call a routine | `EXECUTE`, as for SQL routines |
| change what MLE may use (memory, languages, packages) | the DBA: system variables and `mle_package` |

The language privileges are separate because code in these languages can do much more than SQL can (compute,
parse, call libraries), within the sandbox.

## Three kinds of worker

A routine's `LANGUAGE` picks the kind of worker that runs it; the DBA installs the kinds a server needs (see
[Install](../install/index.md)):

- **The JVM worker** (GraalVM) runs `LANGUAGE JAVASCRIPT`, `PYTHON` and `JAVA` in one process, where each language
  can call the others' code (see [Languages together](polyglot.md)), with the helper library.
- **The CPython worker** runs `LANGUAGE CPYTHON` on the distribution's Python with numpy: a few tens of MB per
  worker instead of hundreds, and a much faster start, but no other languages.
- **The V8 worker** runs `LANGUAGE JS` on the distribution's libnode, small and fast to start likewise; `JS` is the
  language name js_lang uses, and `lang_router.language_map` says which component runs it.

Which to choose:

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  Q1{"Java, another<br/>language's code,<br/>or the helper<br/>library?"}
  Q1 -->|yes| JVM["JVM worker<br/>LANGUAGE JAVASCRIPT,<br/>PYTHON, JAVA<br/>hundreds of MB"]
  Q1 -->|no| Q2{"Which<br/>language?"}
  Q2 -->|Python| CPY["CPython worker<br/>LANGUAGE CPYTHON<br/>tens of MB"]
  Q2 -->|JavaScript| V8["V8 worker<br/>LANGUAGE JS<br/>tens of MB"]
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef client fill:#f3f4f6,stroke:#6b7280,color:#000
  classDef question fill:#ffffff,stroke:#6b7280,color:#000
  class Q1,Q2 question
  class JVM,CPY,V8 worker
```

A session that uses two kinds holds a worker of each. The status variable `mle_languages_supported` lists the
languages the server runs.
