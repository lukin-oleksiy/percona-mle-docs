# Vectors

Percona Server's `VECTOR` type holds embeddings; `DISTANCE` and an HNSW index find the nearest ones. Routines take
over where SQL stops: re-ranking with business data, scores and statistics, "related items" for a whole table, your
own similarity. The [tutorial](../tutorial/index.md#5-vectors-with-python-and-numpy) walks through a complete
example; this page is the reference.

## VECTOR values in each language

| | JavaScript | Python | Java |
|---|---|---|---|
| a `VECTOR` argument | `Float32Array` | numpy `float32` array, read-only | `float[]` |
| a `VECTOR` column of a row | `Float32Array` | numpy `float32` array | `float[]` |
| a `VECTOR` result | `Float32Array`, an array of numbers | numpy array, a list of numbers | `float[]` |
| many rows at once | `fetchColumns()` | `fetch_columns()`: an n × d `float32` matrix | `Vectors.load(sql)` |

A Python `VECTOR` argument is a read-only array that MLE reuses between calls; it is valid during the call. To keep
it or change it, copy it (`v.copy()`).

```sql
CREATE TABLE docs (id BIGINT UNSIGNED PRIMARY KEY, title VARCHAR(40), emb VECTOR(3) NOT NULL);
INSERT INTO docs VALUES
  (1, 'apples',  STRING_TO_VECTOR('[0.9, 0.1, 0.0]')),
  (2, 'pears',   STRING_TO_VECTOR('[0.8, 0.3, 0.1]')),
  (3, 'engines', STRING_TO_VECTOR('[0.0, 0.2, 0.9]')),
  (4, 'trucks',  STRING_TO_VECTOR('[0.1, 0.1, 0.8]'));
CREATE FUNCTION normalized(v VECTOR(3)) RETURNS VECTOR(3) DETERMINISTIC LANGUAGE PYTHON AS $$
    import numpy as np
    return v / np.linalg.norm(v)
$$;
SELECT title, VECTOR_TO_STRING(normalized(emb)) AS unit FROM docs WHERE id = 3;
```

```text
+---------+---------------------------------------+
| title   | unit                                  |
+---------+---------------------------------------+
| engines | [0.00000e+00,2.16930e-01,9.76187e-01] |
+---------+---------------------------------------+
```

## numpy over many rows

`fetch_columns()` turns a query's rows into numpy arrays in one step: a `VECTOR` column becomes one matrix.

```sql
CREATE PROCEDURE centroid_of(IN pattern VARCHAR(20), OUT c TEXT) READS SQL DATA LANGUAGE PYTHON AS $$
    import numpy as np
    cols = session.run_sql('SELECT emb FROM docs WHERE title LIKE ?', [pattern]).fetch_columns()
    m = cols['emb']
    c = '%s rows, centroid %s' % (m.shape[0], [round(float(x), 3) for x in m.mean(axis=0)])
$$;
CALL centroid_of('%s', @c);
SELECT @c;
```

```text
+--------------------------------------+
| @c                                   |
+--------------------------------------+
| 4 rows, centroid [0.45, 0.175, 0.45] |
+--------------------------------------+
```

numpy is also available from JavaScript and Java routines (see [Languages together](polyglot.md#numpy-from-javascript-and-java)).

## The vector helper

`com.percona.mle.api.Vectors` computes similarities and nearest neighbours in Java, with SIMD instructions and, for
large work, several threads (JVM build). It is the same in the three languages: `Java.type('com.percona.mle.api.Vectors')` in
JavaScript, `java.type(...)` in Python (after `import java`), `Vectors` in Java.

| Method | Result |
|---|---|
| `dot(a, b)`, `cosine(a, b)`, `distance(a, b)` | a number (`distance` is Euclidean) |
| `normalize(v)` | a unit vector |
| `load(sql, params...)` | a `VectorSet` of `id, vector` rows, kept in Java |
| `set.nearest(query, k, metric)` | the k nearest rows: `Matches` (`size()`, `id(i)`, `score(i)`) |
| `set.nearestTo(id, k, metric)` | the k nearest to a row of the set, without the row itself |
| `set.related(k, metric)` | for every row, its k nearest (an array of `Matches`) |
| `nearest(query, rows, k, metric)`, `related(rows, k, metric)` | the same for vectors passed in directly |

The metric is `'cosine'`, `'dot'` or `'euclidean'` (in Java also `Vectors.Metric.COSINE`, ...). Scores: similarity
for `cosine` and `dot` (higher is nearer), distance for `euclidean` (lower is nearer).

```sql
CREATE PROCEDURE nearest_titles(IN q VECTOR(3), IN k INT, OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const Vectors = Java.type('com.percona.mle.api.Vectors')
  const m = Vectors.load('SELECT id, emb FROM docs').nearest(q, k, 'cosine')
  const ids = []
  for (let i = 0; i < m.size(); i++) ids.push(`${m.id(i)} (${m.score(i).toFixed(3)})`)
  r = ids.join(', ')
$$;
CALL nearest_titles(STRING_TO_VECTOR('[1, 0.2, 0]'), 2, @r);
SELECT @r;
```

```text
+----------------------+
| @r                   |
+----------------------+
| 1 (0.996), 2 (0.980) |
+----------------------+
```

## More jobs on vectors

What people most often do with numpy on embeddings, in Java (SIMD, threads) and the same in the three languages. On a
`VectorSet` (rows kept in Java) and, for rows passed in, as `Vectors` methods with the rows first.

| Method | Result |
|---|---|
| `set.mmr(query, k, lambda[, fetchK])` | a diverse top k (maximal marginal relevance, for RAG): the `fetchK` (default 4k) nearest by cosine, then k of them picked for relevance and against repeating each other; `lambda` 1 is plain relevance, 0 maximal diversity, 0.5–0.8 is usual |
| `set.within(query, threshold, metric)` | every row at least `threshold` similar (cosine, dot) or at most `threshold` away (euclidean), best first |
| `set.pairs(threshold, metric[, maxPairs])` | `Pairs` of similar rows, best first (`first(i)`, `second(i)`, `firstId(i)`, `secondId(i)`, `score(i)`): near duplicates, paraphrases; at most 100,000 by default |
| `set.groups(threshold, metric[, minSize])` | `Groups` of rows linked by close pairs (`members(g)`, `ids(g)`); single linkage, so keep the threshold high |
| `set.dedup(threshold, metric)` | the ids to keep: the first row of each group and every row without a near duplicate |
| `set.mean()`, `set.meanOf(ids[, weights])` | a centroid; a profile from the items a user liked |
| `set.kmeans(k, metric[, maxIterations, seed])` | `Clusters` (`cluster(i)`, `sizes()`, `members(c)`, `ids(c)`, `centroid(c)`, `score(i)`, `assign(v)`, `inertia()`): `euclidean`, or `cosine` for spherical k-means; the same seed gives the same clusters |
| `set.classify(query, k, metric)` | the label most common among the k nearest (labels: a third column, `SELECT id, vector, label`) |
| `set.truncate(dims)` | a set of the first `dims` dimensions, normalized again (Matryoshka embeddings) |
| `pairwise(a, b, metric)`, `similarity(a, b, metric)` | row i with row i; every row with every row (at most 25 million scores) |
| `mean(rows[, weights])`, `sum(rows)`, `add`, `subtract`, `scale`, `norm`, `manhattan`, `truncate(v, dims)`, `normalizeAll(rows)` | vector arithmetic |
| `Matches.of(ids, scores[, distance])` | a ranked list from anywhere, for example a full-text search |
| `Matches.fuse(k, [m1, m2, ...])`, `Matches.blend([m1, m2], [w1, w2])` | hybrid search: reciprocal rank fusion (k = 60 is usual), or a weighted sum of scores scaled to [0, 1] |

```sql
CREATE PROCEDURE hybrid(IN words TEXT, IN q VECTOR(384), OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const V = Java.type('com.percona.mle.api.Vectors')
  const M = Java.type('com.percona.mle.api.Matches')
  const text = session.runSql('SELECT id, MATCH(body) AGAINST (?) AS s FROM docs WHERE MATCH(body) AGAINST (?) ' +
                              'ORDER BY s DESC LIMIT 20', [words, words]).fetchAll()
  const byText = M.of(text.map(x => x.id), text.map(x => x.s))
  const byVector = V.load('SELECT id, emb FROM docs').mmr(q, 20, 0.7)
  r = String(M.fuse(60, [byText, byVector]))
$$;
```

## Filtered search, groups, quantized sets

On a set loaded once, a routine can search several ways without loading it again:

| Method | Result |
|---|---|
| `set.filter(ids)`, `set.filter(mask)`, `set.exclude(ids)`, `set.withLabel(l1, l2, ...)` | a view of some of the vectors (nothing is copied): every search of the view looks at those only. Filtered search: the ids of a category, of a SQL query's or a full-text search's rows; `exclude` what a user has already seen |
| `set.nearestGroups(query, groups, perGroup, metric)` | the best `perGroup` vectors of each of the best `groups` labels (a document, a seller): one chunk per document is the chunk-to-document roll-up of RAG search |
| `Matches.fuse(k, lists, weights)` | reciprocal rank fusion with a weight per list |
| `Matches.blend(lists, weights, normalizer)` | a weighted sum of scores normalized by `'minmax'` (the default), `'zscore'`, `'l2'` or `'dbsf'` (mean ± 3 std to [0, 1]) |
| `set.quantize('int8' or 'binary')` | a `QuantizedSet` that keeps the floats: the scan reads the codes, the candidates are rescored with the floats (exact scores) |
| `Vectors.loadQuantized(type, sql, params...)` | a `QuantizedSet` without the floats: 4 (`int8`) or 32 (`binary`) times less memory; approximate scores |
| `qset.nearest(query, k, metric[, oversample])` | the k nearest: `int8` by cosine, dot or euclidean; `binary` by cosine (and dot with the floats), or `'hamming'` |
| `set.pca(k)`, `set.project(pca)` | principal components; the set in their coordinates (a 2-D map, a smaller set) |

```sql
CREATE PROCEDURE nearest_but(IN q VECTOR(3), OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const Vectors = Java.type('com.percona.mle.api.Vectors')
  const m = Vectors.load('SELECT id, emb FROM docs').exclude([2]).nearest(q, 2, 'cosine')
  const ids = []
  for (let i = 0; i < m.size(); i++) ids.push(`${m.id(i)} (${m.score(i).toFixed(3)})`)
  r = ids.join(', ')
$$;
CALL nearest_but(STRING_TO_VECTOR('[1, 0.2, 0]'), @r);
SELECT @r;
```

```text
+----------------------+
| @r                   |
+----------------------+
| 1 (0.996), 4 (0.145) |
+----------------------+
```

A quantized set trades accuracy for memory and speed. Measured on 100,000 `VECTOR(768)` (a laptop, 4 threads; the
recall is of the 10 nearest by cosine, against the float search, on synthetic data of 1,000 tight clusters):

| | Memory per vector | 10 nearest, one query | Recall@10 |
|---|---:|---:|---:|
| `VectorSet` (float) | 3,072 bytes | 5.4 ms | 1 |
| `int8`, rescored with the floats (`set.quantize`) | 776 bytes more | 1.5 ms | 1.00 |
| `int8`, codes only (`loadQuantized`) | 776 bytes | 1.5 ms | 0.995 |
| `binary`, rescored with the floats | 100 bytes more | 0.34 ms | 0.78 |
| `binary`, codes only | 100 bytes | 0.43 ms | 0.43 |

`int8` is the safe choice: a quarter of the memory, scores within about 1 %. `binary` is for sets too large to keep
otherwise: its signs cannot tell near-identical vectors apart, so keep the floats for rescoring when you can and raise
`oversample` (8 or more) when recall matters. How much it loses depends on the embeddings: compare
`qset.nearest(...)` with `set.nearest(...)` on a sample of your own queries before you rely on it.

## Keeping a set between calls

A routine that searches a table loads its vectors on every call: 100,000 `VECTOR(768)` are 307 MB read through SQL
before the first distance. A routine that a session calls again and again (an application with a connection pool,
an agent asking several questions, a page that runs a search, MMR and grouping on the same items) can keep the set in
its worker instead, under a name, and find it there on the next call. Nothing is kept unless a routine asks for it.

| Method | Result |
|---|---|
| `Vectors.cached(name, sql, params...)` | the set kept under `name`, or the query's vectors loaded (as `load`) and kept |
| `Vectors.cachedQuantized(name, type, sql, params...)` | the same for a quantized set (`loadQuantized`) |
| `Vectors.keep(name, set)` | keeps a set made any way (a view, a quantized set, a projection), replacing what `name` held |
| `Vectors.kept(name)` | the set kept under `name`, or null |
| `Vectors.refresh(name)` | runs the set's query again and keeps the new set; null when `name` is not kept |
| `Vectors.drop(name)`, `Vectors.dropAll()` | forget one set, or all |
| `Vectors.expireAfter(name, idleMs)` | forget the set when no call has used it for this long (0: keep it for the session) |
| `Vectors.cacheInfo()` | the kept sets (`CacheEntry`: schema, name, kind, rows, bytes, uses, idle time, expiry, query, state) |

```sql
CREATE PROCEDURE near_kept(IN q VECTOR(3), OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const Vectors = Java.type('com.percona.mle.api.Vectors')
  const m = Vectors.cached('docs', 'SELECT id, emb FROM docs').nearest(q, 1, 'cosine')
  const e = Array.from(Vectors.cacheInfo()).find(x => x.name() === 'docs')
  r = `nearest ${m.id(0)}, calls that found the set kept: ${e.uses()}`
$$;
CALL near_kept(STRING_TO_VECTOR('[1, 0.2, 0]'), @r);
CALL near_kept(STRING_TO_VECTOR('[0, 0.2, 0.9]'), @r);
SELECT @r;
```

```text
+---------------------------------------------+
| @r                                          |
+---------------------------------------------+
| nearest 3, calls that found the set kept: 1 |
+---------------------------------------------+
```

What to know before you rely on it:

- **A snapshot.** A kept set holds the rows as its query saw them: rows written after the load are not in it until
  `refresh` (or `drop`). That includes what the load's transaction saw: rows of the session's own transaction, even
  if it is rolled back later. Privileges are checked when the query runs: a `REVOKE`, or `SET ROLE NONE` after a
  set was loaded under a role, does not empty the cache; dropping, refreshing or ending the session does.
- **Names.** A name belongs to the calling routine's schema: routines of one schema (one application) share sets,
  and a routine in another schema using the same name gets its own set. Names keep applications apart, not
  accounts: `cacheInfo` lists every set of the worker, whatever its schema. One name, one query: the same name with
  another query, other parameters (compared by value, taken when the call is made: an array changed afterwards
  does not change the kept query) or another kind is an error. `cached` loads again whenever the set is not kept,
  so a routine works the same when the cache forgot it.
- **Threads.** A routine's own threads (parallel streams, an executor) may use kept sets. Loading runs SQL, and SQL
  runs only on the routine's thread: call `cached` there first. A thread that asks for a set nobody has loaded
  gets an error; one that asks while the routine's thread loads it waits for that load.
- **Whose cache.** Each principal has its own worker, and each worker its own cache: a definer-rights routine and an
  invoker-rights routine of the same definer, called by another account, keep separate sets, even in one session.
  `drop` and `dropAll` reach only the cache of the worker the calling routine runs in. To manage the cache of a
  definer-rights routine, ship a small routine of the same definer and schema:

  ```sql
  CREATE PROCEDURE drop_kept(IN name VARCHAR(64)) SQL SECURITY DEFINER LANGUAGE JAVASCRIPT AS $$
    Java.type('com.percona.mle.api.Vectors').drop(name)
  $$;
  CALL drop_kept('docs');
  ```
- **How long.** The cache ends with the session (and so with `COM_CHANGE_USER`, and `SELECT mle_session_reset()`
  empties every cache of the session); `mysql_reset_connection()` (connection pools between borrowers) does not
  empty it: the next borrower of the connection, the same account, finds the sets. A set no call has used for
  `mle.vector_cache_idle_ms` (default 30 minutes) is forgotten; `expireAfter` sets a set's own time.
- **How much.** `mle.vector_cache_max` limits the bytes each worker keeps (default: a quarter of `mle.heap_max`,
  128 MB with the default heap; 0: no cache; a value above the heap counts as the heap). When a new set would pass
  it, the least recently used sets go first; a set larger than the limit is returned and not kept (`cacheInfo` says
  so). Indexes a set builds when first used (cosine norms, a lookup by id) count from then on, and if they take the
  cache over the limit, the least recently used sets go when the next call starts. A float set of 100,000 `VECTOR(768)`
  (307 MB) needs `mle.heap_max` of 2 GB (a 512 MB cache), or keep it quantized: `int8` takes a quarter of that,
  `binary` a thirtieth. The limit is per worker, and memory adds up: an application with 50 pooled connections
  that each keep a 100 MB set holds 5 GB once every connection has run the routine, and nothing caps the server's
  total. Keep large tables quantized, and let idle sets expire.
- **Memory back.** After `drop`, `dropAll`, expiry or eviction free 64 MB (or empty a cache of at least 8 MB), the
  worker gives the memory back to the system when it is next idle for a moment (a full GC, never during a call; a
  session that calls back to back gets it at its first pause).
- **When the heap runs short.** Kept sets give way to calls: before the Java heap would run out, the JVM drops them
  (`cacheInfo` then shows "forgotten: the Java heap ran short"), the call goes on, and the next `cached` loads the
  set again. A set nobody has used for a while can also go earlier than `mle.vector_cache_idle_ms` when the heap is
  fairly full (the JVM drops idle sets first, after about a second per free MB). A call that exhausts the heap
  even so fails, and its worker is retired with its cache.

## Which tool for which job

| Job | Best done by |
|---|---|
| the nearest rows to one query, in a large table | SQL: `ORDER BY DISTANCE(...) LIMIT k` with an HNSW index |
| re-ranking a few candidates with other columns (price, stock, dates) | a Python routine with `fetch_columns` and numpy |
| related items for every row of a table | the vector helper's `related` (all rows against all) |
| diverse results, near duplicates, clusters, hybrid ranking | the vector helper (above) |
| your own similarity or statistics over vectors | numpy (Python, or from JavaScript and Java) |
| a vector function used in a query, row by row | a function in any language (`Vectors.cosine` is fast in all three) |

## Settings

- `mle.vector_threads`: threads the helper library (vectors and statistics) may use for one call (default 4, at most
  the number of CPUs; 1: no threads). Results do not depend on it.
- `mle.vector_cache_max`, `mle.vector_cache_idle_ms`: the sets a worker keeps between calls (above).
- `mle.pool_prewarm`: what workers in the pool load before a session needs them; `vectors` (the default) makes the
  vector helper's first use fast, `numpy` imports numpy in advance.
