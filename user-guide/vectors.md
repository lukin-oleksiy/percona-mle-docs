# Vectors

Percona Server's `VECTOR` type holds embeddings; `DISTANCE` and an HNSW index find the nearest ones. Routines take
over where SQL stops: re-ranking with business data, scores and statistics, "related items" for a whole table, your
own similarity. The [tutorial](../tutorial/index.md#5-vectors-with-python-and-numpy) walks through a complete
example; this page is the reference.

Why in the server: work that needs several dependent queries (candidates from the HNSW index, then their data, then
a re-rank) costs an application one network round trip per query; a routine runs them next to the data and answers
in one.

```mermaid
sequenceDiagram
  participant A as Application
  participant S as mysqld
  participant W as Routine (worker)
  rect rgba(107, 114, 128, 0.1)
  Note over A,S: from the application: a round trip per query
  A->>S: query 1: candidates
  S->>A: rows
  A->>S: query 2: their data
  S->>A: rows
  A->>S: query 3: write back
  S->>A: OK
  end
  rect rgba(34, 197, 94, 0.12)
  Note over A,W: in a routine: one round trip
  A->>S: CALL recommend(...)
  S->>W: CALL
  W->>S: queries 1, 2, 3 (no network)
  S->>W: rows
  W->>S: RESULT
  S->>A: OK
  end
```

With 1 ms between application and server, three dependent queries took 6.5 ms from a Java application and 3.7 ms as
a `LANGUAGE JAVA` routine (the `chatty` case of the project's end-to-end benchmark, 29 Nov 2026).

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

`com.percona.mle.vectors.Vectors` computes similarities and nearest neighbours in Java, with SIMD instructions and, for
large work, several threads. It is the same in the three languages: `Java.type('com.percona.mle.vectors.Vectors')` in
JavaScript, `java.type(...)` in Python (after `import java`), `Vectors` in Java. It is part of the JVM worker:
`LANGUAGE CPYTHON` and `LANGUAGE JS` routines do not have it.

| Method | Result |
|---|---|
| `dot(a, b)`, `cosine(a, b)`, `distance(a, b)` | a number (`distance` is Euclidean) |
| `normalize(v)` | a unit vector |
| `load(sql, params...)` | a `VectorSet` of `id, vector` rows (optionally a third column, a label; or `vector` alone, the ids then the row positions), kept in Java; rows with a `NULL` vector are skipped |
| `set.nearest(query, k, metric)` | the k nearest rows: `Matches` (`size()`, `id(i)`, `score(i)`) |
| `set.nearestTo(id, k, metric)` | the k nearest to a row of the set, without the row itself |
| `set.related(k, metric)` | for every row, its k nearest (an array of `Matches`) |
| `nearest(query, rows, k, metric)`, `related(rows, k, metric)` | the same for vectors passed in directly |

The metric is `'cosine'`, `'dot'` or `'euclidean'` (in Java also `Vectors.Metric.COSINE`, ...). Scores: similarity
for `cosine` and `dot` (higher is nearer), distance for `euclidean` (lower is nearer). Dot products, lengths and
Euclidean distances are summed in `float`, as numpy does on `float32` arrays (`manhattan`, `mean` and `sum` in
`double`). A zero vector has cosine similarity 0 with everything; a NaN score is never a match.

```sql
CREATE PROCEDURE nearest_titles(IN q VECTOR(3), IN k INT, OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const Vectors = Java.type('com.percona.mle.vectors.Vectors')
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
| `set.kmeans(k, metric[, maxIterations, seed])` | `Clusters` (`cluster(i)`, `sizes()`, `members(c)`, `ids(c)`, `centroid(c)`, `score(i)`, `assign(v)`, `inertia()`): `euclidean`, or `cosine` for spherical k-means; the same seed gives the same clusters; k at most the number of rows, a NaN or infinite value is an error |
| `set.classify(query, k, metric)` | the label most common among the k nearest (labels: a third column, `SELECT id, vector, label`) |
| `set.truncate(dims)` | a set of the first `dims` dimensions, normalized again (Matryoshka embeddings) |
| `pairwise(a, b, metric)`, `similarity(a, b, metric)` | row i with row i; every row with every row (at most 25 million scores) |
| `mean(rows[, weights])`, `sum(rows)`, `add`, `subtract`, `scale`, `norm`, `manhattan`, `truncate(v, dims)`, `normalizeAll(rows)` | vector arithmetic |
| `Matches.of(ids, scores[, distance])` | a ranked list from anywhere, for example a full-text search: the ids in rank order, best first (`of` does not sort them) |
| `Matches.fuse(k, [m1, m2, ...])`, `Matches.blend([m1, m2], [w1, w2])` | hybrid search: reciprocal rank fusion (k = 60 is usual), or a weighted sum of scores scaled to [0, 1] |

```sql
CREATE PROCEDURE hybrid(IN words TEXT, IN q VECTOR(384), OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const V = Java.type('com.percona.mle.vectors.Vectors')
  const M = Java.type('com.percona.mle.vectors.Matches')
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
| `Matches.blend(lists, weights, normalizer)` | a weighted sum of scores normalized by `'minmax'` (the default), `'zscore'`, `'l2'` or `'dbsf'` (mean ± 3 std to [0, 1]); a score that is not finite is left out, as a missing id |
| `set.quantize('int8' or 'binary')` | a `QuantizedSet` that keeps the floats: the scan reads the codes, the candidates are rescored with the floats (exact scores) |
| `Vectors.loadQuantized(type, sql, params...)` | a `QuantizedSet` without the floats: 4 (`int8`) or 32 (`binary`) times less memory; approximate scores |
| `qset.nearest(query, k, metric[, oversample])` | the k nearest: `int8` by cosine, dot or euclidean; `binary` by cosine (and dot with the floats), or `'hamming'` |
| `set.pca(k)`, `set.project(pca)` | principal components; the set in their coordinates (a 2-D map, a smaller set) |

```sql
CREATE PROCEDURE nearest_but(IN q VECTOR(3), OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const Vectors = Java.type('com.percona.mle.vectors.Vectors')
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
`qset.nearest(...)` with `set.nearest(...)` on a sample of your own queries before you rely on it. `int8` scores
can differ in the last bit between a worker's first calls and later ones, once the code is compiled (the sum's
order is not fixed), and so can the order of near-ties; the number of threads never changes a result.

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
- `mle.pool_prewarm`: what workers in the pool load before a session needs them; `vectors` (the default) makes the
  vector helper's first use fast, `numpy` imports numpy in advance.
