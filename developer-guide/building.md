<!-- check-page: skip: build commands for a development host -->
# Building

MLE is a separate product that builds against a configured and built Percona Server tree. The server needs only its
language router (`component_lang_router`).

## Prerequisites

- **A Percona Server tree, configured and built,** with the language router (`-DWITH_LANG_ROUTER=ON`, or `js_lang`
  enabled) and its unit-test libraries (GoogleTest).
- **GraalVM Community JDK 25** (`MLE_JAVA_HOME`, default `$JAVA_HOME`): it compiles the JVM worker and runs it. The
  GraalVM version is `graalvm.version` in `worker/graalvm/pom.xml` and `worker/graalvm/python/pom.xml`; the README names the
  matching JDK.
- **Maven**, and network access to Maven Central and GraalPy's wheel index (the JVM worker's dependencies, numpy).
- **For the CPython worker:** Python 3.12 or later with its development files (`python3-dev`, `python3-devel`), and
  network access to PyPI (its numpy).
- **For the V8 worker:** libnode with V8's headers (`libnode-dev`, `nodejs-devel`).
- **For the API documentation** (optional): doxygen, and graphviz for diagrams.
- **Linux** with Landlock ABI 6 or newer (kernel 6.12+) and cgroup v2, to run the tests.

## Configure and build

```sh
cmake -G Ninja -S percona-mle -B BUILD-mle \
      -DMYSQL_SOURCE_DIR=<server source> -DMYSQL_BUILD_DIR=<server build> [-DMLE_BUILD_JDK=ON]
ninja -C BUILD-mle
```

- **The build type follows the server build's:** a debug server gives a debug MLE (assertions, `mle_debug_worker_pid()`).
- **For development** the build links `component_mle.so` and `mle/` into the server build's
  `plugin_output_directory`, so the server's MTR finds them (`-DMLE_LINK_INTO_SERVER_BUILD=OFF` to skip).

| Option | Default | What |
|---|---|---|
| `MYSQL_SOURCE_DIR`, `MYSQL_BUILD_DIR` | | the server tree to build against (required) |
| `MLE_JAVA_HOME` | `$JAVA_HOME` | the GraalVM JDK |
| `MLE_CPYTHON` | `ON` when Python 3.12+ with its headers is found | the CPython worker (`LANGUAGE CPYTHON`) |
| `MLE_CPYTHON_NUMPY` | `numpy==2.4.4` | the numpy the CPython worker's site-packages get (a pip requirement) |
| `MLE_V8` | `ON` when V8's headers and libnode are found | the V8 worker (`LANGUAGE JS`) |
| `MLE_REQUIRE_ALL_WORKERS` | `OFF` | fail the configure step when the CPython or the V8 worker cannot be built (release builds), instead of leaving its package out |
| `MLE_BUILD_JDK` | `OFF` | a trimmed GraalVM runtime (`jlink`) for the `percona-mle-jdk` package |
| `MLE_SELINUX` | `ON` with `selinux-policy-devel` | the SELinux policy module (RPM) |
| `MLE_APPARMOR` | `ON` where `/etc/apparmor.d` exists | the AppArmor profiles (DEB) |
| `MLE_LINK_INTO_SERVER_BUILD` | `ON` | link the built component into the server build |
| `MLE_DEBUG_BUILD_DIR` | | a release build packages the debug variants from this debug build (the server's debug layout) |
| `MLE_WITH_UNIT_TESTS` | `ON` | the GoogleTest binaries |
| `MLE_TEST_PYTHON_VENV` | the built one | a GraalPy venv with numpy for the tests |
| `MLE_VERSION`, `MLE_PACKAGE_RELEASE` | | package versions |

## What the build does

1. **C++:** `component_mle.so`, `libmle_host` (static), `mle_launcher`, `mle_worker` (the JVM worker's bootstrap),
   `mle_cpython_worker` and `mle_v8_worker` (when enabled), the unit tests, `mle_harness`.
2. **The JVM worker's jar:** Maven builds `mle-worker.jar` with its dependencies (GraalJS, GraalPy, the Truffle runtime;
   the GraalVM version is in `worker/graalvm/pom.xml`).
3. **Language resources:** `Setup` extracts GraalPy's and GraalJS's resources into the build tree.
4. **The numpy venv:** the GraalPy Maven plugin builds a virtual environment with numpy (`worker/graalvm/python/pom.xml`).
5. **The AOT cache:** a training run (`Train`) records the classes and profiles workers use at start, and the JDK
   builds an AOT cache from it: workers load the JDK's and their own classes from it instead of from the jars, and a new worker starts 20–45 % sooner (Java 0.48 → 0.38 s; with JavaScript 1.4 → 0.8 s; with Python 4.0 → 2.7 s; `mle_harness startup` with and without `--no-aot`, 29 Nov 2026). The cache works only with the JDK that made it: give the harness `--java-home <mle dir>/jdk`, not another JDK, or it runs without the cache. It belongs to one JDK and one set of
   jars and JVM options, so it is not installed: `mle_aot_cache` rebuilds it on the target (the packages run it).
   The JVM options it is built with must match `host/defaults.cc` (`-XX:+UseSerialGC -XX:-UseJVMCICompiler`).
6. **The CPython worker** (`MLE_CPYTHON=ON`): the executable, its Python code (`worker/cpython/python`) and numpy
   from PyPI (`MLE_CPYTHON_NUMPY`) in its `site-packages`. In a build tree the Python code is linked, not copied: an
   edit needs no build, the next worker reads it.
7. **The V8 worker** (`MLE_V8=ON`): the executable, with `api.js` and `sql.js` embedded, linked to the
   distribution's libnode.

The installed layout under `<plugin_dir>/mle/` (`mle.dir`): `mle_launcher`, `mle_worker`, `mle-worker.jar` and `deps/`
(its jars), `resources/` (the languages' resources, GraalPy's standard library), `python-venv/` (numpy), `mle.aot`
(the AOT cache), `mle_aot_cache`, `mle_package`, `cpython/` (`mle_cpython_worker`, its Python code and
`site-packages`), `v8/` (`mle_v8_worker`), `jdk/` (the trimmed JDK, if packaged), `packages/` (the DBA's packages,
unless `mle.package_dir` is elsewhere). The build tree has the same layout, as links, in its own
`plugin_output_directory/mle`.

## Packages

`cpack -G DEB` or `cpack -G RPM` in the build directory; the server must be built with `INSTALL_LAYOUT=DEB` or `RPM`.
One package per install component (`cmake --install BUILD-mle --component <c>`):

| Package | Contents |
|---|---|
| `percona-mle-common` | `component_mle`, `mle_launcher`, `mle_worker` |
| `percona-mle-apparmor` | the AppArmor profiles (DEB) |
| `percona-mle` | the JVM worker: the worker jar, runtime jars, JavaScript and Java |
| `percona-mle-jdk` | the trimmed GraalVM runtime (`MLE_BUILD_JDK=ON`) |
| `percona-mle-python-runtime` | GraalPy's standard library and the numpy venv |
| `percona-mle-python` | GraalPy for the JVM worker |
| `percona-mle-cpython` | the CPython worker, its Python code and numpy |
| `percona-mle-v8` | the V8 worker (needs the distribution's libnode) |
| `percona-mle-tools` | `mle_package` (requires python3; recommends nodejs, npm, maven, and on DEB python3.X-venv: suggests in an RPM built with CMake 3.31, whose CPack cannot write Recommends) |
| `percona-mle-selinux` | the SELinux policy module (RPM) |

Package scripts (`packaging/`) run `mle_aot_cache` when the JDK, jars or Python change (Debian triggers, RPM file
triggers); the AppArmor package's `postinst` includes MLE's rules for mysqld from `local/usr.sbin.mysqld`.

## Docker images

```sh
cd percona-mle
docker/build-image.sh --tools <server release build> <MLE release build>
```

It installs the server and MLE components into an image (`percona-mle:dev`), with `docker/my.cnf`
(`mle.console = WARNINGS`, the package volume) and `mle-entrypoint.sh` (initialises the data directory, installs the
components, creates the `app` account); `--tools` also builds `percona-mle-tools:dev` with `mle_package`.
`docker/compose.yaml` runs both. The image includes the CPython and V8 workers when the build has them.

For the demos, `docker/demo/demo.sh` builds the image, starts a container for them, checks that every demo works and
shows one; `docker/demo/HOWTO.md` explains each step.

## API documentation

```sh
ninja -C BUILD-mle mle_docs
```

Not built by default. It writes `BUILD-mle/docs/cpp/html/index.html` (Doxygen over the C++ code and the CPython
worker's Python, with `REVIEWING.md` as the main page and the specification) and `BUILD-mle/docs/java/index.html`
(Javadoc of the JVM worker, package-private and private members included); each directory has a `warnings.log` of
comment errors. Without doxygen only the Javadoc is built.
