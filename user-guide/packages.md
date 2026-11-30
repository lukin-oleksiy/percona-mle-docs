# Packages

Routines can't download or install anything. Third-party packages from npm, PyPI and Maven are installed by the DBA
with `mle_package`, into a directory that mysqld and its workers only read (`mle.package_dir`). Every routine can
then use them, in any language (see [Languages together](polyglot.md)).

<!-- check-page: skip: installs packages from the network with the tools image; the tutorial (step 7) runs this -->

## Installing

`mle_package` runs on the database host (package `percona-mle-tools`, a Python 3 script; npm, Maven and pip do the
installing) or in the tools Docker image, as an OS user who may write the package directory. It is not on `PATH`:
the packages install it as `<plugin_dir>/mle/mle_package` (`/usr/lib/mysql/plugin/mle/mle_package` from the DEB,
`/usr/lib64/mysql/plugin/mle/mle_package` from the RPM), and the tools image runs it as its entry point.

```sh
mle_package install js     lodash@4.17.21 date-fns
mle_package install python networkx
mle_package install java   org.apache.commons:commons-math3:3.6.1
mle_package list
mle_package remove python networkx
```

- **npm** packages go to `js/node_modules`; **PyPI** packages to `python/site-packages`, installed with GraalPy
  (GraalPy's binary wheels are used where they exist, e.g. for numpy-based packages); **Maven** artifacts and their
  dependencies to `java/` as jars.
- **PyPI packages for the CPython worker** (`LANGUAGE CPYTHON`) are installed apart, with
  `mle_package install cpython NAME...`, into `cpython/site-packages`, by pip of the CPython worker's own Python
  version (it needs that version's `venv` module, e.g. `python3.X-venv`). `install python` is for the JVM worker only.
- `install python` needs a GraalPy with pip of the workers' GraalVM version, which the packages do not bring: make a
  venv with one (`graalpy -m venv DIR`) and give `--graalpy DIR/bin/graalpy`. The tools Docker image has one.
- `packages.json` in the directory lists what is installed; `SELECT mle_packages()` shows it from SQL.
- The directory must not be writable by the group or others: workers run what is in it.

## Making new packages visible

Workers load the package directory when they start, and a running worker keeps what it had. `mle_package` writes
into the directory in place: a worker that starts while it runs can find a package half installed, so install while
routines that use packages are not running. After installing:

```sql
SELECT mle_packages_refresh();
```

- It needs `SYSTEM_VARIABLES_ADMIN`, and is refused while sessions hold workers (a session can release its own with
  `SELECT mle_session_reset();`).
- MLE then starts new workers (the pool too); they see the change.

## Using packages

| Package | JavaScript | Python | Java |
|---|---|---|---|
| npm | `require('lodash')`, `await import('date-fns')` | `import_js('lodash')` | `Mle.importJs("lodash")` |
| PyPI | `importPython('networkx')` | `import networkx` | `Mle.importPython("networkx")` |
| Maven jar | `Java.type('org.apache.commons.math3.util.FastMath')` | `java.type(...)` after `import java` | the class name |

The table is for the JVM worker. A `LANGUAGE JS` routine (the V8 worker) uses npm packages as the JavaScript column
says, but has no PyPI packages or jars. A `LANGUAGE CPYTHON` routine imports what `install cpython` put in
`cpython/site-packages` with `import`; it has no npm packages or jars.

The [tutorial](../tutorial/index.md#7-third-party-packages-the-dba) installs `networkx` and uses it from a Python
function; [Java libraries](../java-libraries/index.md) is the DBA's guide to jars (choosing a library, the rules a
library must follow in a worker).

## What to check before installing

- **Code you install runs in every worker** of every account that uses it, inside the sandbox: it can't reach files
  or the network, but it can read whatever data the routines that call it pass to it.
- **Native code:** Python packages with C extensions need a build for GraalPy: `mle_package` uses GraalPy's binary
  wheels where they exist. pip takes binary wheels only: a package without one is refused, unless `--allow-source`
  lets pip build it from source (its setup code then runs as this OS user, and it needs a compiler on the host). For
  the CPython worker, pip takes the packages' ordinary wheels, under the same rule. npm packages' install scripts
  do not run unless `--allow-scripts` is given.
- **Threads:** a Java library that keeps threads running after a call (thread pools, timers) makes MLE retire the
  worker after each session. See [Java libraries](../java-libraries/index.md#rules-for-libraries-in-mle-workers).
- **The worker kind:** jars and `install python` packages need the JVM worker; npm packages serve the JVM and V8
  workers; the CPython worker uses only `cpython/site-packages`.
