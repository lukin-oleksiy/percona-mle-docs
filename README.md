# Percona MLE documentation

Documentation of [Percona MLE](https://github.com/lukin-oleksiy/percona-mle): stored functions and procedures in
JavaScript, Python (with numpy) and Java for Percona Server, run in sandboxed worker processes: GraalVM for all
three languages together, or CPython and V8 for Python or JavaScript alone.

| | |
|---|---|
| [Tutorial](tutorial/index.md) | an hour, hands-on, on the Docker image: three languages and three kinds of worker, SQL from routines, vectors with numpy, libraries across languages, packages, safety, monitoring |
| [User guide](user-guide/concepts.md) | writing routines (each language, SQL, libraries, vectors, statistics, debugging) and running MLE (install, configuration, packages, security, operations, reference, limitations) |
| [Polyglot architecture](architecture/index.md) | how the JVM worker runs JavaScript, Python and Java in one GraalVM process, what users get from it, its costs and limits |
| [Developer guide](developer-guide/index.md) | the code, the build and tests, a call end to end, processes and the sandbox, the protocol, the workers, the server side |

The pages are tested: `check_docs.py` runs every command on every page against the Docker image (with `percona-mle`
checked out next to this repository) and compares every output. A page that can't run there says why at its top.

Markdown, laid out for mkdocs (`mkdocs.yml`). An MVP, not for production yet; GPLv2 like the code.
