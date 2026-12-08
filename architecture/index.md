# How MLE uses GraalVM's polyglot runtime

MLE runs JavaScript, Python and Java stored programs on GraalVM. GraalVM is a JVM that can also host other
languages, here JavaScript (GraalJS) and Python (GraalPy), so that code in one language can call code in another
directly, inside one process. This page explains how MLE is built on that, and what users get from it.

## One worker, three languages

Routines don't run inside mysqld. Each runs in a **worker**: a separate process with its own sandbox
(Landlock, seccomp, cgroup memory and process limits). Workers are reused by later sessions of the same account. MLE
has three kinds of worker: the JVM worker, which runs `LANGUAGE JAVASCRIPT`, `PYTHON` and `JAVA` together, and the
CPython and V8 workers, which run one language each (`LANGUAGE CPYTHON`, `LANGUAGE JS`). This page is about the JVM
worker. It is a single JVM:

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  subgraph MY["mysqld + component_mle"]
    direction TB
    DDL["CREATE FUNCTION ...<br/>LANGUAGE JAVASCRIPT,<br/>PYTHON or JAVA"]
    SQL["SQL from routines"]
  end
  subgraph WK["worker process: one JVM, sandboxed"]
    direction TB
    subgraph CTX["polyglot Context"]
      direction LR
      JS["JavaScript<br/>GraalJS"]
      PY["Python<br/>GraalPy, numpy"]
    end
    JR["Java routines<br/>compiled by javac"]
    CORE["shared Java core<br/>SQL API · value codec · vector helper<br/>libraries · sandbox rules"]
    RT["JIT: C2 for Java, Graal for JS and Python<br/>one heap · one set of limits"]
    JS & PY & JR --> CORE
    CORE ~~~ RT
  end
  MY <==>|"shared memory<br/>calls, SQL, results"| WK
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef lang fill:#ffffff,stroke:#15803d,color:#000
  classDef fixed fill:#f3f4f6,stroke:#6b7280,color:#000
  class DDL,SQL host
  class JS,PY,JR lang
  class CORE worker
  class RT fixed
  style MY fill:#3b82f61a,stroke:#1d4ed8
  style WK fill:#22c55e1f,stroke:#15803d
  style CTX fill:#22c55e33,stroke:#15803d,stroke-dasharray:4 3
```

- **Java routines** are ordinary Java classes, compiled with `javac` inside the worker and run by the JVM.
- **JavaScript and Python routines** run in one *polyglot context* per worker. The context is made when the worker
  starts, before it is ready; JavaScript and Python are set up in it at their first use, or in advance with
  `mle.pool_prewarm`. Java routines can use it too.
- **Machine code for every language:** JavaScript and Python routines are compiled by the Graal compiler (through
  Truffle) once they are warm, not only interpreted; Java code (routines, libraries, MLE's own worker code) by the
  JVM's C2 compiler. Under concurrent load Graal kept compiling the workers' Java code, using more CPU than the
  routines; with C2 for Java, a bulk read at 8 clients is 17 % faster with half the server CPU (exp note 49).

## What MLE builds on the polyglot runtime

**One SQL API, three languages.**
- `session.runSql(...)`, prepared statements, transactions and result sets are implemented once, in Java.
- JavaScript and Python see that implementation through thin *polyglot proxies*: `row.name`, `row['name']` and `row[0]` in
  JavaScript and Python, with snake_case method names (`run_sql`, `fetch_all`) in Python.
  Java routines use the same classes directly (`Mle.session()`).
- **Same behaviour everywhere:** limits, errors and transactions work the same in every language. A fix applies to
  all three. Reading a result row costs about the same in each language (a fraction of a microsecond).

**One conversion of values.** Arguments and results are decoded once, in Java, and handed to each language in its
own form (the type tables of [JavaScript](../user-guide/javascript.md), [Python](../user-guide/python.md) and
[Java](../user-guide/java.md) list every type):

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  ARGS["SQL arguments<br/>VECTOR · DECIMAL · JSON"]
  CODEC["value codec, in Java<br/>decodes once"]
  JS["<b>JavaScript</b><br/>Float32Array · string · parsed object"]
  PY["<b>Python</b><br/>numpy float32 array · Decimal · dict, list"]
  JV["<b>Java</b><br/>float[] · BigDecimal · String"]
  ARGS --> CODEC
  CODEC --> JS & PY & JV
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef lang fill:#ffffff,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef fixed fill:#f3f4f6,stroke:#6b7280,color:#000
  class ARGS host
  class CODEC worker
  class JS,PY,JV lang
```

**One vector helper.**
- `com.percona.mle.vectors.Vectors` (dot products, cosine similarity, distances, the k nearest rows) is written once
  in Java, with SIMD instructions and threads.
- JavaScript and Python call it like a library of their own (`Java.type(...)`, `java.type(...)`), at the same speed
  as Java.
- JavaScript gets fast vector maths without numpy, and Python can use threads for its heaviest work.

**Libraries across languages.**
- `CREATE LIBRARY` stores a module in any of the three languages, and a routine in another language can import it
  (`USING`).
- The DBA's third-party packages work the same way:
  - Python modules such as numpy are reachable from JavaScript (`importPython('numpy')`) and Java
    (`Mle.importPython("numpy")`);
  - npm packages from Python (`import_js(...)`) and Java (`Mle.importJs(...)`);
  - Java jars from JavaScript and Python (`Java.type('...')`, `java.type('...')`).

Every language reaches every kind of code through the polyglot runtime, as in-process calls
([Languages together](../user-guide/polyglot.md) gives the call for each pair):

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  subgraph WK["one JVM worker: one process, one heap"]
    direction LR
    subgraph R["routines"]
      direction TB
      JS["JavaScript"]
      PY["Python"]
      JV["Java"]
      JS ~~~ PY ~~~ JV
    end
    HUB(("polyglot<br/>interop<br/>about 0.1 µs<br/>a call"))
    subgraph C["code they can use"]
      direction TB
      LIB["CREATE LIBRARY modules<br/>in any of the three languages"]
      NPM["npm packages"]
      PYM["Python modules<br/>numpy, PyPI"]
      JAR["Java classes<br/>the DBA's jars, the helper library"]
      LIB ~~~ NPM ~~~ PYM ~~~ JAR
    end
    R <==> HUB <==> C
  end
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef lang fill:#ffffff,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef fixed fill:#f3f4f6,stroke:#6b7280,color:#000
  class JS,PY,JV lang
  class HUB worker
  class LIB,NPM,PYM,JAR fixed
  style WK fill:#22c55e1f,stroke:#15803d
  style R fill:#22c55e33,stroke:#15803d
  style C fill:#6b72801a,stroke:#6b7280
```

```sql
CREATE LIBRARY geo LANGUAGE JAVA AS $$
package geo;
public final class Shapes {
  private Shapes() {}
  public static double diagonal(double w, double h) { return Math.sqrt(w * w + h * h); }
}
$$;
CREATE FUNCTION js_geo(w DOUBLE, h DOUBLE) RETURNS DOUBLE LANGUAGE JAVASCRIPT USING (geo)
  AS $$ return geo.Shapes.diagonal(w, h) $$;
CREATE FUNCTION js_numpy() RETURNS DOUBLE LANGUAGE JAVASCRIPT AS $$
  const np = importPython('numpy')
  return np.linalg.norm([3, 4])
$$;
SELECT js_geo(3, 4) AS java_from_javascript, js_numpy() AS numpy_from_javascript;
```

```text
+----------------------+-----------------------+
| java_from_javascript | numpy_from_javascript |
+----------------------+-----------------------+
|                    5 |                     5 |
+----------------------+-----------------------+
```

MLE converts values at these boundaries where the runtime alone would not: JavaScript and Java arrays become numpy
arrays when numpy functions get them (one memory copy for numbers), and numpy's numbers are plain numbers in
JavaScript and Java ([Languages together](../user-guide/polyglot.md) has the details).

**Sandboxing.** MLE uses the polyglot runtime's own access controls on top of the worker process's sandbox:
- JavaScript and Python can use Java objects, but not reflection, class loading, threads, processes or JVM
  management;
- they can't look up the worker's own classes;
- libraries come from a read-only virtual file system;
- they can't open network sockets or start processes.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  subgraph OS["process sandbox: Landlock, seccomp, cgroup limits"]
    direction LR
    subgraph PG["polyglot access controls"]
      G["JavaScript and Python code"]
    end
    N1["no reflection, class loading,<br/>threads, processes or JVM management;<br/>no lookup of the worker's classes"]
    N2["libraries from a read-only<br/>virtual file system;<br/>no sockets"]
    PG ~~~ N1 ~~~ N2
  end
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef lang fill:#ffffff,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef fixed fill:#f3f4f6,stroke:#6b7280,color:#000
  class G lang
  class N1,N2 fixed
  style OS fill:#fef3c7,stroke:#b45309,color:#000
  style PG fill:#bbf7d0,stroke:#15803d,color:#000
```

A `KILL` interrupts the running code of any language. The process sandbox (Landlock, cgroups) remains the outer
boundary.

## What users get

- **Each language gets the others' strengths.** Python's numpy from JavaScript and Java; Java's speed (JIT, SIMD,
  threads) and its libraries from Python and JavaScript; npm packages from Python and Java.
- **Calls between languages are cheap.** They are in-process function calls: about a tenth of a microsecond, with
  no serialization and no second process.
- **One behaviour.** SQL, types, limits and errors are the same in every language, because one implementation
  serves all three.
- **Write once.** A library or helper written in one language serves routines in all three.
- **Less memory and fewer moving parts.** One process per worker with one heap, one compiler and one set of limits
  (`mle.memory_max`), instead of a runtime per language.

## Costs and limits

- **Values that cross languages are shared or converted.** Objects are shared (each language uses the other's object
  with its own syntax); arrays given to numpy are copied. APIs such as `Vectors.load(sql)` keep big
  data on one side (Java) and pass only results.
- **New workers start cold.** Code is compiled while it runs, so the first calls in a new worker are slower.
  Workers are therefore prepared while they wait in the pool (the vector helper by default, Python on request:
  `mle.pool_prewarm`), and kept and reused by the same account's later sessions.
- **The CPython and V8 workers** start faster and use less memory than the JVM worker, but each runs one language:
  no calls to other languages, no Java libraries and no vector helper. A session that uses several kinds holds a
  worker of each.
