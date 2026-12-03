<!-- check-page: skip: installs MLE on a server; the Docker image has it installed -->
# Install: workers and packages

Percona MLE runs routines in sandboxed worker processes outside the server. There are three kinds of worker, one
package each (the JVM worker's Python and JDK in packages of their own); they can be installed together, and a
routine's `LANGUAGE` chooses the worker.

| | JVM worker | CPython worker | V8 worker |
|---|---|---|---|
| `LANGUAGE` | `JAVASCRIPT`, `PYTHON`, `JAVA` | `CPYTHON` | `JS` |
| Runtime | GraalVM: GraalJS, GraalPy (with numpy), Java | the distribution's CPython (3.12 or later) with numpy | the distribution's libnode (V8) |
| Languages together | routines and libraries of the three languages call each other; the helper library | Python only | JavaScript only |
| Third-party packages | PyPI, Maven, npm (installed by the DBA) | PyPI (installed by the DBA) | npm (installed by the DBA) |
| Memory per worker (PSS, each of eight at once) | 140 MiB (Java) to 504 MiB (Python with numpy) | 11 MiB, 22 MiB with numpy | 10 MiB |
| A new connection's first call, new worker / from the pool | 0.65 s / 54 ms (Java) to 4.4 s / 3.9 s (Python with numpy) | 60 ms / 16 ms; 237 ms / 192 ms with numpy | 30 ms / 8 ms |
| Installed size | about 0.7 GB: the trimmed JDK 157 MB, GraalPy with its standard library and numpy 337 MB, the AOT cache 146 MB, the worker and its jars 69 MB | about 60 MB with numpy, and the distribution's Python | about 11 MB, and the distribution's libnode |

(Measured on 29 Nov 2026; see [Configuration and sizing](../user-guide/configuration.md#how-memory-is-used).)

The CPython worker suits Python-only use with little memory, such as vector processing with numpy next to Percona
Server's `VECTOR` columns; the V8 worker likewise for JavaScript. Choose the JVM worker when routines need Java,
libraries shared across languages, or the helper library.

## Packages

Packages are built from the [percona-mle](https://github.com/lukin-oleksiy/percona-mle) sources (`cpack -G DEB` or
`cpack -G RPM` in the build directory; see its README). One package per part:

| Package | Contents | Needs |
|---|---|---|
| `percona-mle-common` | `component_mle`, the launcher and the JVM worker's bootstrap | the server |
| `percona-mle` | the JVM worker: worker, runtime jars, JavaScript and Java | common, jdk |
| `percona-mle-jdk` | a trimmed GraalVM runtime | |
| `percona-mle-python-runtime` | GraalPy's standard library and the numpy environment | common |
| `percona-mle-python` | GraalPy for the JVM worker | percona-mle, python-runtime |
| `percona-mle-cpython` | the CPython worker, its Python code and numpy | common, the distribution's libpython3.x |
| `percona-mle-v8` | the V8 worker | common, libnode (DEB: `libnode127`; RPM: `nodejs-libs` and `nodejs-full-i18n`) |
| `percona-mle-tools` | `mle_package`, the DBA's tool for third-party packages (a Python 3 script) | common, python3 (recommends nodejs, npm, maven: suggests in an RPM built with CMake 3.31, whose CPack cannot write Recommends; DEB: python3.X-venv) |
| `percona-mle-apparmor` | the AppArmor profiles for MLE's processes (DEB only; recommended by `percona-mle-common`, so `apt` installs it with it) | common, apparmor |
| `percona-mle-selinux` | the SELinux policy for MLE's processes (RPM only; installed with `percona-mle-common` where SELinux policy is installed) | selinux-policy-targeted |

On Debian or Ubuntu, for example:

```sh
apt install percona-mle percona-mle-python        # the JVM worker with Python (pulls common, jdk, python-runtime)
apt install percona-mle-cpython percona-mle-v8    # the CPython and V8 workers (pull common)
```

On Red Hat Enterprise Linux and compatible systems (Oracle Linux, Rocky Linux, AlmaLinux):

```sh
dnf install percona-mle percona-mle-python         # also pulls percona-mle-selinux
dnf install percona-mle-cpython percona-mle-v8
```

The `percona-mle` package makes the JDK's AOT cache that JVM workers start from: once after installing, and again
whenever the JDK, the jars or the Python packages are installed, upgraded or removed.

## Choosing the workers

Every installed worker kind runs its languages at once; nothing selects one build. `mle.languages` (default
`JAVASCRIPT,PYTHON,JAVA,JS,CPYTHON`) turns languages off, and `mle_languages_supported` shows the languages that are
both enabled and installed. `CREATE FUNCTION ... LANGUAGE JAVA`, say, without the JVM worker installed is refused as
an unsupported language.

Each kind has its own pool (`mle.pool_size`, `mle.cpython_pool_size`, `mle.v8_pool_size`, 2 each), whatever
`mle.languages` enables: for a kind you do not use, set its pool size to 0 to save its memory.

`LANGUAGE JS` is also the name js_lang uses: `lang_router.language_map` says which component runs it.

## Enabling MLE in the server

```sql
INSTALL COMPONENT 'file://component_lang_router';
INSTALL COMPONENT 'file://component_mle';
GRANT CREATE_PYTHON_ROUTINE ON *.* TO 'app'@'%';   -- and CREATE_JAVASCRIPT_ROUTINE, CREATE_JAVA_ROUTINE,
                                                   -- CREATE_CPYTHON_ROUTINE, CREATE_JS_ROUTINE as needed
```

`CREATE_JS_ROUTINE` is js_lang's privilege too.

## Preparing pool workers: `mle.pool_prewarm`

Workers wait in a pool for new sessions. `mle.pool_prewarm` says what workers prepare before a session needs them
(pool workers, and workers started for a session that found the pool empty): `none`, or a comma-separated list of:

- `js`: set JavaScript up in advance (about 20 MB and 150 ms per worker). Otherwise the first JavaScript call does
  it, about 155 ms slower.
- `python`: start Python in advance. Otherwise a worker starts Python on its first Python routine, which keeps idle
  workers small but makes that first call slower (about two seconds). It costs about 355 MB per JVM worker.
- `numpy`: start Python and import numpy too. It applies only to a worker kind that can import numpy (the GraalPy
  venv or `<mle.package_dir>/python/site-packages` for JVM workers; the CPython worker's own site-packages or
  `<mle.package_dir>/cpython/site-packages` for CPython workers): a kind that cannot pre-warms Python without numpy,
  and the error log says so. A CPython worker with `numpy` imports numpy before it is ready (its first
  `import numpy` otherwise adds about 190 ms).
- `vectors` (the default): compile the vector helper's kernels (`com.percona.mle.vectors.Vectors`), so a session's first
  vector call runs at full speed (otherwise up to about half a second slower). It costs about 2 CPU-seconds per new
  pool worker, spent while the worker waits, and no memory to speak of. The CPython and V8 workers have no vector
  helper and ignore it.

For example, `SET GLOBAL mle.pool_prewarm = 'numpy,vectors'`. Like `mle.memory_max`, it can be changed only while no
session holds a worker; the change restarts the engine, which ends the workers in the worker cache.

## Requirements

- Linux on x86-64, kernel 6.12 or later (Landlock ABI 6: the sandbox needs it).
- cgroup v2; for memory and process limits per worker, a cgroup delegated to mysqld (systemd: `Delegate=yes`).
  Without it MLE runs, with the workers' own heap limits and the system's limits.
- Percona Server with the language router (`component_lang_router`), of the server line the packages were built
  for.
- For the CPython worker, the distribution's Python 3.12 or later (`libpython3.x`); for the V8 worker, its libnode.

## Debian and Ubuntu: AppArmor

Percona Server's package comes with an AppArmor profile for `mysqld` (`/etc/apparmor.d/usr.sbin.mysqld`), installed
in complain mode: it reports what it would refuse and refuses nothing. `percona-mle-apparmor` adds what MLE needs:

| File | What |
|---|---|
| `/etc/apparmor.d/percona-mle` | the profile `percona-mle` of `mle_launcher`, and `percona-mle-worker`, which workers run in stacked on it: MLE's own files, the packages, the workers' cgroups (the workers only read them); none of mysqld's data, keys or configuration, no network |
| `/etc/apparmor.d/abstractions/percona-mle-mysqld` | the rules `mysqld` needs: starting `mle_launcher` in that profile, talking to it, stopping workers |

The package adds one line to `/etc/apparmor.d/local/usr.sbin.mysqld`, the server profile's file of local additions,
and takes it out when it is removed:

```text
include <abstractions/percona-mle-mysqld>  # added by percona-mle-apparmor
```

MLE's profile is installed in complain mode too, as the server's is. To enforce both:

```sh
aa-enforce /etc/apparmor.d/usr.sbin.mysqld /etc/apparmor.d/percona-mle
systemctl restart mysql
```

When they are enforced:

- **Other directories.** The profiles know the packages' paths: `mle.dir` (`/usr/lib/mysql/plugin/mle`, with the
  default `mle.package_dir`, `<mle.dir>/packages`, below it) and `/var/lib/mysql-mle-packages` for packages (to use
  it, set `loose-mle.package_dir = /var/lib/mysql-mle-packages` in `my.cnf` and give `mle_package` the same
  directory with `--dir` or `MLE_PACKAGE_DIR`). A different `mle.dir`, `mle.java_home` or `mle.package_dir` goes
  into both `/etc/apparmor.d/local/percona-mle` and `/etc/apparmor.d/local/percona-mle-worker` (a worker needs a
  rule in both profiles of its stack), and the directories `mysqld` reads into
  `/etc/apparmor.d/local/usr.sbin.mysqld`:

    ```text
    /srv/mle-packages/ r,
    /srv/mle-packages/** mr,
    ```

- **The error log.** The launcher and the workers write to mysqld's error log, and AppArmor then checks mysqld's
  own writes to it against MLE's profiles too. The profiles allow `/var/log/mysql/`; for an error log somewhere else
  add `/path/to/error.log w,` to `/etc/apparmor.d/local/percona-mle` and `/etc/apparmor.d/local/percona-mle-worker`
  (without it MLE's own messages are lost).
- **A profile of `mysqld` that doesn't include `local/usr.sbin.mysqld`** needs the `include` line above itself;
  without it `INSTALL COMPONENT 'file://component_mle'` fails with `cannot start mle_launcher: ... Permission denied`.

Reload a changed profile with `apparmor_parser -r /etc/apparmor.d/percona-mle` (or `usr.sbin.mysqld`). The worker
sandbox (Landlock and seccomp) applies inside the profiles as everywhere else. Workers run in the launcher's profile
stacked with `percona-mle-worker`: they start with `no_new_privs`, and AppArmor then allows only a stack that keeps
the launcher's profile.

## Red Hat Enterprise Linux and compatible systems

**Landlock.** The sandbox needs the Landlock security module, which these kernels include but do not enable by
default. Enable it on the kernel command line and reboot:

```sh
grubby --update-kernel=ALL --args="lsm=landlock,lockdown,yama,integrity,selinux,bpf"
reboot
cat /sys/kernel/security/lsm        # must list landlock
```

Without Landlock, `INSTALL COMPONENT 'file://component_mle'` fails with a message saying so.

**SELinux.** MLE works with SELinux enforcing. The `percona-mle-selinux` package (installed automatically where
SELinux policy is installed) runs the MLE processes in SELinux domains of their own:

| Process | Domain | Allowed |
|---|---|---|
| `mysqld` | `mysqld_t` (unchanged) | starting `mle_launcher`; using the workers' sockets and shared memory; stopping workers |
| `mle_launcher` | `mle_launcher_t` | starting workers; creating their cgroups and shared memory |
| `mle_worker`, `mle_cpython_worker`, `mle_v8_worker` | `mle_worker_t` | running code generated at run time (the JIT compilers); reading MLE's files and packages |

`mysqld` itself gets no new rights to run generated code or to change cgroups. The worker sandbox (Landlock and
seccomp) applies inside `mle_worker_t` as everywhere else.

Third-party packages: the policy labels only `/var/lib/mysql-mle-packages` for packages, not the default
`mle.package_dir` (`<mle.dir>/packages`). `percona-mle-selinux` makes that directory (owned by `mysql`); use it with
`loose-mle.package_dir = /var/lib/mysql-mle-packages` in `my.cnf`, and give `mle_package` the same directory with
`--dir` or `MLE_PACKAGE_DIR`. For another directory, label it the same way:

```sh
semanage fcontext -a -t mle_packages_t "/srv/mle-packages(/.*)?"
restorecon -R /srv/mle-packages
```

**cgroups.** For memory and process limits per worker, delegate a cgroup to mysqld in its systemd unit
(`systemctl edit mysqld`):

```ini
[Service]
Delegate=yes
DelegateSubgroup=mysqld
```
