# Security

Code in JavaScript, Python and Java can do far more than SQL: compute, parse, load native libraries. MLE's model is
that such code never runs inside mysqld, runs only for the account it belongs to, and can reach only what the
account could reach with SQL.

## Who may do what

| Action | Needs |
|---|---|
| create a routine or library in a language | `CREATE ROUTINE` and `CREATE_JAVASCRIPT_ROUTINE`, `CREATE_PYTHON_ROUTINE`, `CREATE_JAVA_ROUTINE`, `CREATE_CPYTHON_ROUTINE` or `CREATE_JS_ROUTINE` |
| try code with `mle_eval(language, code)` | the language's privilege, as above |
| call a routine | `EXECUTE` |
| install third-party packages | the OS user who may write `mle.package_dir` (`mle_package`), then `SYSTEM_VARIABLES_ADMIN` for `mle_packages_refresh()` |
| change limits and languages | the `mle.*` system variables (`SYSTEM_VARIABLES_ADMIN`) |

The language privileges are checked by MLE when a routine is created. A routine created while `component_mle` was
not installed was not checked: MLE runs it once it is installed. Keep `CREATE ROUTINE` from accounts that should
not write routines in any language.

- Grant the language privileges like `CREATE ROUTINE` on a schema: to the accounts that write code, not to
  applications.
- `CREATE_JS_ROUTINE` is js_lang's privilege too: an account that has it may create `LANGUAGE JS` routines whichever
  component runs them.
- `mle.languages` turns languages off for the whole server.

## What a routine runs as

- **The routine's account:** its definer (`SQL SECURITY DEFINER`, the default) or the caller (`SQL SECURITY
  INVOKER`). SQL statements run with that account's privileges, in the caller's session and transaction, as for an
  SQL routine.
- **One worker per session, account and worker kind.** A session that calls routines of two definers has two
  workers. Code of one account never runs in a process with another account's code or data.
- **`SQL SECURITY INVOKER` routines of another definer get a worker of their own** (per caller and definer). They
  run with the caller's privileges, as in MySQL, but what their code changes inside the language (JavaScript's
  built-in objects, Python's `builtins`, Java static fields) stays away from the caller's own routines. A session
  that calls `INVOKER` routines of several definers holds a worker for each. Libraries are different: a routine
  that imports a library (`USING`, `import`) runs the library's code in its own worker, as its own code. Code
  that such a routine evaluates with `mle_eval()` runs in the routine's worker too. (An SQL-language `INVOKER`
  function of another definer that calls `mle_eval()` is not covered: it runs the snippet in the caller's
  worker, if the caller may create routines in that language.)
- **Source lines in tracebacks** (`mle_session_state('traceback')`, `mle.console = WARNINGS`) are shown to those
  who may see the routine's definition: its definer and accounts with `SHOW_ROUTINE`. Other callers get the
  frames (routine, line, function) without the source text.
- **Workers are reused only for the same account:** after a session, a worker may be kept for the account's next
  session (`mle.worker_cache_size`). Values a routine leaves in library state, Python modules or Java static fields
  can then be seen by that account's later calls. With `SQL SECURITY DEFINER`, the account is the definer, so
  different callers of the same routine can share a worker over time: don't keep one caller's data in such state.

## The sandbox

Each worker is a separate process, started by `mle_launcher` and locked down by the operating system before it runs
any code:

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart LR
  M["mysqld<br/>(another process)"] <-->|"shared memory,<br/>control socket"| WP
  subgraph MAC["AppArmor or SELinux"]
    subgraph CG["cgroup limits"]
      subgraph LL["Landlock"]
        subgraph SC["seccomp"]
          WP["worker process:<br/>routines of<br/>one account"]
        end
      end
    end
  end
  classDef host fill:#dbeafe,stroke:#1d4ed8,color:#000
  classDef worker fill:#dcfce7,stroke:#15803d,color:#000
  classDef infra fill:#fef3c7,stroke:#b45309,color:#000
  classDef client fill:#f3f4f6,stroke:#6b7280,color:#000
  class M host
  class WP worker
  style MAC fill:#fef3c7,stroke:#b45309,color:#000
  style CG fill:#fde68a,stroke:#b45309,color:#000
  style LL fill:#fcd34d,stroke:#b45309,color:#000
  style SC fill:#fbbf24,stroke:#b45309,color:#000
```

- **Files:** it can read only what it needs (MLE's files, the package directory, system libraries) and write
  nowhere. mysqld's data directory and plugin directory are hidden.
- **Network and processes:** no sockets, no new processes or programs, no access to other processes' memory, no
  signals to other processes (Landlock and a seccomp filter).
- **Memory:** a heap limit (`mle.heap_max` for JVM workers, `mle.v8_heap_max` for V8 workers) and, with a delegated
  cgroup, a limit on everything the worker uses (`mle.memory_max`, `mle.cpython_memory_max`, `mle.v8_memory_max`).
  Without a cgroup, the kernel kills a worker before mysqld when memory runs out.
- **Time:** `KILL QUERY`, `KILL` and `MAX_EXECUTION_TIME` stop a routine in any language; a worker that doesn't stop
  in time (`mle.interrupt_grace_ms`) is killed.
- **Threads:** Python routines can't start threads; Java threads must end with the call, or the worker is retired.
- **On RHEL and compatible systems** SELinux confines the launcher and the workers in domains of their own (see
  [Install](../install/index.md)).
- **On Debian and Ubuntu** the launcher has an AppArmor profile of its own (`percona-mle`), and the workers run in
  it stacked with `percona-mle-worker`, without mysqld's data, keys and configuration (see
  [Install](../install/index.md)); like the server's profile, they are installed in complain mode.

```sql
CREATE FUNCTION try_files() RETURNS TEXT LANGUAGE PYTHON AS $$
    import os
    out = []
    for path in ('/etc/passwd', '/var/lib/mysql'):
        try:
            os.listdir(path) if path.endswith('mysql') else open(path).read()
            out.append(path + ': readable')
        except OSError as e:
            out.append('%s: %s' % (path, e.strerror))
    return '; '.join(out)
$$;
SELECT try_files();
CREATE FUNCTION try_network() RETURNS TEXT LANGUAGE JAVA AS $$
  try (java.net.Socket s = new java.net.Socket("127.0.0.1", 3306)) {
    return "connected";
  } catch (Exception e) {
    return e.getClass().getSimpleName() + ": " + e.getMessage();
  }
$$;
SELECT try_network();
```

```text
+-------------------------------------------------------------------+
| try_files()                                                       |
+-------------------------------------------------------------------+
| /etc/passwd: Permission denied; /var/lib/mysql: Permission denied |
+-------------------------------------------------------------------+
+------------------------------------------+
| try_network()                            |
+------------------------------------------+
| SocketException: Operation not permitted |
+------------------------------------------+
```

## When a worker fails

A crash in native code (a C extension), running out of memory or a killed worker ends only that worker: the call
fails (error 6000, `MLE> the worker died: ...`), mysqld and other sessions go on, and the session's next call gets a
new worker. `mle_worker_failures` counts these.

## Third-party code

Packages the DBA installs run in every worker that imports them, inside the same sandbox: they can't reach files or
the network, but they see the data routines pass them. Install what you would install on an application server, from
sources you trust (see [Packages](packages.md)).
