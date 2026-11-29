<!-- check-page: skip: a description of the code -->
# The wire protocol

mysqld and a worker talk through a shared-memory mailbox and a control socket. The protocol is specified in the code
repository's `docs/protocol.md`, **specification 1.0**: the region, turns, messages, encoding, the dialogue, SQL from
guest code, interruption, limits, validation, versioning, sequence diagrams and test vectors. This page is a map of
it; where they differ, the specification is right. `include/mle/protocol.h` holds its constants and layouts for the
C++ side: the host library (`codec.cc`, `worker.cc`), the launcher and the native workers (through `worker/common/`)
include it; the JVM worker mirrors it in `Wire.java`, kept in sync by hand.

## Transport

- **The mailbox:** one memfd per worker, created and sealed by the launcher: a 4 KiB header (`RegionHeader`) and an
  arena (1 MiB by default; 64 KiB to 1 GiB, a multiple of 4096) that carries one message at a time.
  - Every field of the header has a 64-byte cache line of its own, written by one side only (§3): the launcher's
    constants (magic `MLE1`, version, sizes); the **host line** (the host→worker sequence word `to_w`, the header of
    the host's message and an inline body of up to 40 bytes); the **worker line** (`to_h`, the same for the
    worker); the two sides' sleep flags; and the worker's statistics (`WorkerStats`: heap used and maximum, for
    `mle_memory_used`; the collections the worker forced; its state). The statistics are for reporting only.
  - **The two sides strictly alternate** (§4). The sender writes the body (inline in its line, or into the arena),
    then the header, then stores its new count into its sequence word; the receiver spins for a while
    (`mle.spin_us`), then sleeps on the futex of that word. The sleep flags tell the sender whether a `FUTEX_WAKE` is
    needed, so a busy exchange makes no system calls; a small message (a call of two numbers, a scalar result)
    moves one cache line each way.
- **Chunks** (§5.2): a message larger than the arena goes in chunks: each has the `MORE` flag until the last, and
  the receiver answers each with `CONTINUE`. A host's message is at most 1 GiB; a worker's at most 64 MiB, and
  some (READY, LIBRARY, the RESULT of DROP, RESET and OPTIONS) one chunk of at most 64 KiB. The host treats more as
  a violation; the worker turns what guest code produces beyond the limit into an error itself.
- **The control socket** (`SOCK_SEQPACKET`, §6): only the host sends, and only `INTERRUPT` with the `call_seq` of
  the top-level request to stop. Its end of file is how a worker is told to stop: the host closed it, or mysqld is
  gone.

## Messages

Each message has a header in its sender's line: `op`, `status` (RESULT and READY), `flags` (`MORE`; `TAINTED`, only in
a RESULT: the worker asks to be retired), `depth` (0 for a top-level request, +1 for each request nested while the
worker waits for an SQL result; at most 31), `len` (this chunk), `total_len`, `call_seq` (the top-level request it
belongs to: 1, 2, 3, ... over the worker's life).

| Op | Direction | Body |
|---|---|---|
| `READY` | w→h | the protocol version, info (with an error status: why the worker failed to start), feature bits, the worker class (`jvm`, `cpython`, `v8`), its languages (`js`, `python`, `java`), the runtime |
| `PREPARE` | h→w | routine id, language, name, entry (empty: a body; `<eval>`: `mle_eval()`), source, parameters, return type, `USING` libraries, schema, `check`, the library epoch |
| `CALL` | h→w | routine id, the library epoch, arguments |
| `RESULT` | w→h | the return value, `OUT`/`INOUT` values, stdout, stderr, whether the console was cleared, findings (`check`), the error |
| `SQL` | w→h | an action (execute, prepare, execute prepared, fetch, next result, close, execute many), statement id, text, parameters, flags (pass the result to the client), the most rows per batch, row width (execute many: values per row) |
| `SQL_RESULT` | h→w | ERROR (errno, SQL state, message, the failing row of a batch, an error id), OK (affected rows, last insert id, warnings, more results, parameter count, time), ROWS (columns, the result set's total rows or "unknown", rows, more rows, more results, warnings, time), or END |
| `DROP` | h→w | forget a routine |
| `RESET` | h→w | forget all routines and the options; the worker is kept for its principal. What survives is the worker's choice (Appendix B.6: JavaScript's `globalThis`, imported Python modules, loaded libraries) |
| `OPTIONS` | h→w | the session's time zone and settings (`integer_type`, `decimal_type`); needed before PREPARE, CALL or PARSE_LIBRARY |
| `PARSE_LIBRARY` | h→w | a library's syntax check (`CREATE LIBRARY`) |
| `LIBRARY` | w→h | a library the routine imports: schema, name, the hash of the body the worker has |
| `LIBRARY_RESULT` | h→w | refused (with why), unchanged, or the body |
| `CONTINUE` | both | the next chunk, please |

`RESULT` statuses: `OK`, `GUEST_ERROR`, `INTERRUPTED`, `EXHAUSTED` (heap or stack, or a message the worker cannot
hold), `INTERNAL` (a worker bug). The host reports its own outcomes for what it observed (§11.3): died, killed (after
the interrupt grace), violation, timed out; after each the worker is retired.

An **error** carries the language (or a marker: `MLE-Type` for value conversions, `MLE-TimeZone` and `MLE-Option`
for OPTIONS), the message, the stack frames (function, file, line, column, end column, the source line), and an SQL
errno, state and error id when it is a MySQL error the routine handed back (§10.8).

## Values

Little-endian; fixed-width integers; a string is a `u32` length and UTF-8 bytes (the host converts character sets
to and from utf8mb4). A value is a tag and its payload (§7.2, §7.3):

| Tag | Payload | SQL types |
|---|---|---|
| `NULL` | | |
| `I64` | 8 bytes | integer types except `BIGINT UNSIGNED`, `YEAR`, `BOOL` |
| `U64` | 8 bytes | `BIGINT UNSIGNED`, `BIT` |
| `F64`, `F32` | IEEE 754 (finite) | `DOUBLE`, `FLOAT` |
| `DECIMAL` | text, `-?digits[.digits]` | `DECIMAL` |
| `STRING` | text | character types, `ENUM`, `SET` |
| `BYTES` | `u32` length, bytes | binary types, `BLOB`, `GEOMETRY` |
| `DATE`, `TIME`, `DATETIME` | year, month, day, hour, minute, second, microsecond, sign | `DATE`, `TIME`, `DATETIME` |
| `TIMESTAMP` | microseconds since 1970-01-01 UTC (an instant) | `TIMESTAMP` |
| `JSON` | text | `JSON` |
| `VECTOR` | `u32` dimensions, padding to 16 bytes from the start of the message body, `float32` values | `VECTOR` |

A parameter's type (`Type`) adds the declared type: unsigned, length, precision, scale, and the SQL type name;
the worker converts results to it (ranges, rounding, `SET` and `ENUM` text). `VECTOR` data is aligned so that the
worker can read it in place or copy it into a numpy array or a `float[]` with one memory copy.

## Limits

The specification's §12 lists all of them with who keeps each; the main ones:

| Limit | Value | Why |
|---|---|---|
| a worker's message | 64 MiB | bounds what a worker can make mysqld allocate |
| values in one list | 65 535 | MySQL's limit of statement placeholders |
| columns of a result set | 4096 | the host answers a statement with more with an ERROR |
| `VECTOR` dimensions | 16 383 | MySQL's |
| nesting depth | 0 to 31 | routine → SQL → routine ... |
| stack frames in an error | 1000 | |

## Changing the protocol

- Change the specification first (`docs/protocol.md`), then every implementation: `protocol.h`,
  `codec.h`/`codec.cc` and the host's `worker.cc` with their tests (`mle_codec-t`; a seed for `mle_codec_fuzz-t`;
  a script for `mle_worker_protocol-t` if the host must reject something new), `Wire.java` and the JVM worker's
  `MessageReader`/`MessageWriter` users, `worker/common/` and the CPython and V8 workers, and a case in
  `mle_worker_conformance-t`, which runs against every worker kind.
- Versioning (§14): a minor version may only add what an older peer never sees (new ops, actions, tags, flag bits,
  feature bits, settings), used only when the other side's version allows it; anything else needs a new major
  version. Bodies have no optional trailing fields.
- The host must validate everything it decodes (`codec.h` treats input as hostile): counts, sizes, tags, UTF-8.
