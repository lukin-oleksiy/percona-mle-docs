# The helper library

`com.percona.mle.api` is a library of statistics and vector functions written in Java and shipped with the JVM
worker. Java, JavaScript (`LANGUAGE JAVASCRIPT`) and Python (`LANGUAGE PYTHON`) routines call the same code at the
same speed, so the same job gives the same result in each language. It covers what MySQL's SQL has no function for
and what people most often do after a `SELECT` with numpy, pandas and scipy: medians and percentiles, correlation,
regression, tests, rolling windows, time buckets and gap filling; nearest neighbours, diverse results, near
duplicates, clusters, hybrid ranking, quantized vector sets.

[Statistics](statistics.md) and [Vectors](vectors.md) show the library at work; this page is its reference.

## Using it

| Language | The classes | A column (numbers) | A vector |
|---|---|---|---|
| Java | `Stats`, `Vectors`, ... (imported) | `double[]` | `float[]` |
| JavaScript | `Java.type('com.percona.mle.api.Stats')` | an array, `Float64Array`, `Float32Array` | `Float32Array`, an array |
| Python | `java.type('com.percona.mle.api.Stats')` after `import java` | a numpy array, a list | a numpy array, a list |

- **The CPython and V8 workers do not have the library.** `LANGUAGE CPYTHON` routines have numpy, and the scipy,
  pandas or statsmodels packages a DBA installs (see [Packages](packages.md)); `LANGUAGE JS` routines (the V8 worker)
  have neither.
- **Missing values.** SQL `NULL`, JavaScript `null`, Python `None` and `NaN` are missing: left out, as pandas does.
  Functions of two columns leave out a pair with a missing value; models leave out a row with a missing value in any
  column they use.
- **Results.** Numbers, arrays, or result objects (`Matches`, `Summary`, `LinearModel`, ...). Every result object
  prints as JSON: `String(x)` in JavaScript, `str(x)` in Python, `x.toString()` in Java.
- **From SQL.** `Stats.load(sql)` and `Vectors.load(sql)` run a query and keep its columns or vectors in Java, so a
  routine works on many rows without copying them into the language. They run SQL, so they work in stored
  procedures, not in stored functions; the rows count towards `mle.sql_result_max`.
- **Between calls.** Nothing is kept from one call to the next unless a routine asks for it: `Vectors.cached`,
  `keep` and the rest keep vector sets in the worker for the session (see [Vectors](vectors.md#keeping-a-set-between-calls)).
- **Memory.** Loaded data lives in the worker's Java heap (`mle.heap_max`, 512 MB by default): about 8 bytes per
  number, 3 KB per `VECTOR(768)` (4× less with an `int8` quantized set, 32× less with a `binary` one).

## Threads

Work that scans many rows runs on several threads: up to `mle.vector_threads` per call (default 4, never more than
the CPUs; 1: no threads). The large jobs split: vector searches and every scan of a `VectorSet` or `QuantizedSet`,
`related`, `pairs`, `similarity`, `kmeans`, `pca` of vectors (a covariance kernel on SIMD tiles), `ols` (a blocked QR),
`pca` of columns, `rolling`. Work is cut into blocks of a fixed size, not one block per thread, and the blocks'
results are combined in order: **a result does not depend on the number of threads**. Small inputs stay on the
routine's thread (handing work over costs about 50 µs). `KILL` stops a call within milliseconds, threads too.

What 4 threads give against 1 (a laptop with 8 cores; 1,000,000 rows, or 100,000 `VECTOR(768)`):

| Job | 1 thread | 4 threads |
|---|---:|---:|
| `rolling(x, 1000, 'quantile:0.9')`, 1,000,000 values | 151 ms | 39 ms |
| `rolling(x, 100, 'median')` | 25 ms | 7.3 ms |
| `ols` of y on 5 columns, 1,000,000 rows | 66 ms | 23 ms |
| `gapFill` per minute, 8 series, 933,000 rows out | 379 ms | 161 ms |
| `bucket` by 5 minutes and the median per bucket | 475 ms | 244 ms |
| `quantize('int8')` of 100,000 vectors | 343 ms | 90 ms |
| `pca(10)` of 100,000 vectors | 850 ms | 526 ms |
| 20 searches of an `int8` set | 77 ms | 31 ms |
| 20 searches of a float set | 125 ms | 108 ms |

A search of a float set is bound by memory bandwidth, not by the CPU: more threads help little, a smaller set
(`int8`, `binary`, `truncate`) helps more. A rolling mean (8 ms) and a t-test (3 ms) are single passes.

<!-- reference: begin (helper_reference.py writes this part; edit the Javadoc instead) -->

### Vectors

Vector similarity for routines: dot products, cosine similarity, Euclidean distance and the k most similar rows, with SIMD and, for large work, threads (at most mle.vector_threads). The helper is part of the worker, so it stays compiled across the account's sessions.

| Method | |
|---|---|
| `Vectors.dot(a, b)` | The dot product of a and b (same dimension) |
| `Vectors.cosine(a, b)` | The cosine similarity of a and b; 0 if either is a zero vector |
| `Vectors.distance(a, b)` | The Euclidean distance between a and b |
| `Vectors.normalize(v)` | Scales v to length 1 in place (a zero vector stays zero); returns v |
| `Vectors.vector(v)` | A JavaScript or Python vector (Float32Array, numpy array, list) as float[] |
| `Vectors.matrix(rows)` | JavaScript or Python rows (a 2-D numpy array, a list of vectors) as float[][] |
| `Vectors.nearest(query, rows, k, metric)` | The k rows most similar to query |
| `Vectors.related(rows, k, metric)` | For each row, the k other rows most similar to it ("related items") |
| `Vectors.add(a, b)` | a + b (a new vector) |
| `Vectors.subtract(a, b)` | a - b (a new vector) |
| `Vectors.scale(v, factor)` | v * factor (a new vector) |
| `Vectors.norm(v)` | The Euclidean length of v |
| `Vectors.manhattan(a, b)` | The Manhattan (L1) distance between a and b |
| `Vectors.truncate(v, dims)` | The first dims dimensions of v, scaled to length 1 (a new vector) |
| `Vectors.normalizeAll(rows)` | Scales every row to length 1 in place (zero rows stay zero); returns rows |
| `Vectors.mean(rows[, weights])` | The mean of the rows (a centroid; mean pooling of token embeddings) |
| `Vectors.sum(rows)` | The sum of the rows |
| `Vectors.pairwise(a, b, metric)` | Row i of a with row i of b, for every i |
| `Vectors.similarity(a, b, metric)` | Every row of a with every row of b |
| `Vectors.mmr(query, rows, k, lambda)` | Maximal marginal relevance over candidate rows (e.g. the top 20 of a search), cosine |
| `Vectors.within(query, rows, threshold, metric)` | Rows at least threshold similar to query (cosine, dot) or at most threshold away (euclidean), best first |
| `Vectors.pairs(rows, threshold, metric, maxPairs)` | The (at most maxPairs best) pairs of rows at least threshold similar / at most threshold apart |
| `Vectors.groups(rows, threshold, metric, minSize)` | Groups of rows linked by close pairs (connected components), of at least minSize rows |
| `Vectors.dedup(rows, threshold, metric)` | The positions of the rows to keep without near duplicates (the first of each group) |
| `Vectors.kmeans(rows, k, metric, maxIterations, seed)` | k-means of the rows |
| `Vectors.pca(rows, k)` | The principal components of rows of vectors (`Pca`) |
| `Vectors.load(sql, params)` | Runs a query and keeps its vectors in Java |
| `Vectors.loadQuantized(type, sql, params)` | Runs a query as `load` and keeps its vectors quantized ('int8' or 'binary', `QuantizedSet`), each encoded as it arrives |
| `Vectors.cached(name, sql, params)` | The set kept under name, or the query's vectors loaded (as `load`) and kept under name |
| `Vectors.cachedQuantized(name, type, sql, params)` | `cached` for a quantized set (`loadQuantized`: 'int8' or 'binary', without the floats) |
| `Vectors.keep(name, set)` | Keeps a set made any way (a view, a quantized set, a projection) under name, replacing what the name held; false when it was not kept (the cache off, or the set larger than the limit) |
| `Vectors.kept(name)` | The set kept under name (a VectorSet or a QuantizedSet), or null |
| `Vectors.refresh(name)` | Runs the query of the set kept under name again and keeps the new set (its idle time stays) |
| `Vectors.drop(name)` | Forgets the set kept under name; false if there was none |
| `Vectors.dropAll()` | Forgets every kept set of this worker (every schema) |
| `Vectors.expireAfter(name, idleMs)` | The idle time after which the set kept under name is forgotten (0: never); false if it is not kept |
| `Vectors.cacheInfo()` | The kept sets, least recently used first, then the last set that was not kept, with why |
| `Vectors.cacheMax()` | The cache's limit in bytes (mle.vector_cache_max; 0: off) |
| `Vectors.cacheBytes()` | The bytes kept now |
| `Vectors.threads()` | The threads this worker's helper uses at most (mle.vector_threads, at most the CPUs) |

### VectorSet

Vectors read with `Vectors.load` and their ids (and labels), kept in Java (JavaScript and Python routines search them without copying the rows). Lives as long as the routine keeps it; nothing is kept between calls. Cosine norms are computed once per set.

| Method | |
|---|---|
| `size()` | The number of vectors |
| `dimensions()` | The vectors' dimension (0 for an empty set) |
| `skipped()` | Rows skipped because their vector was NULL |
| `id(i)` | The id of the i-th vector |
| `vector(i)` | The i-th vector (a copy) |
| `label(i)` | The label of the i-th vector (the third column of the load query; null without one) |
| `indexOf(id)` | The position of the vector with this id, or -1 |
| `nearest(query, k, metric)` | The k vectors most similar to query |
| `nearestTo(id, k, metric)` | The k vectors most similar to the one with this id, itself left out |
| `related(k, metric)` | For each vector, the k other vectors most similar to it ("related items"), in set order |
| `filter(ids)` | The vectors whose ids are in ids, in set order (ids not in the set are ignored) |
| `exclude(ids)` | The vectors whose ids are not in ids (already shown, already bought) |
| `withLabel(labels)` | The vectors with one of these labels (the load query's third column) |
| `nearestGroups(query, groups, perGroup, metric)` | The best perGroup vectors of each of the best groups, by label (the load query's third column: a document, a category, a seller; vectors without a label are left out) |
| `mmr(query, k, lambda, fetchK)` | Maximal marginal relevance, cosine |
| `mmr(query, k, lambda)` | `mmr` with fetchK = 4 k |
| `within(query, threshold, metric)` | Every vector at least threshold similar to query (cosine, dot), or at most threshold away (euclidean), best first |
| `pairs(threshold, metric, maxPairs)` | The pairs of vectors at least threshold similar (at most threshold apart), best first, at most maxPairs of them (the best) |
| `pairs(threshold, metric)` | `pairs` with at most 100,000 pairs |
| `groups(threshold, metric, minSize)` | Groups of vectors linked by pairs at least threshold similar (connected components; single linkage), of at least minSize vectors, largest first |
| `groups(threshold, metric)` | `groups` with groups of at least 2 (near duplicates) |
| `dedup(threshold, metric)` | The ids to keep when near duplicates go |
| `mean()` | The mean of all vectors (a centroid) |
| `meanOf(ids[, weights])` | The mean of the vectors with these ids (a user profile from the items they liked) |
| `kmeans(k, metric, maxIterations, seed)` | k-means into k clusters ('euclidean', or 'cosine' for spherical k-means), at most maxIterations updates, seeded with java.util.Random(seed) |
| `kmeans(k, metric)` | `kmeans` with at most 100 updates and seed 42 |
| `classify(query, k, metric)` | The label most common among the k vectors nearest to query (labels: the third column of the load query); a tie goes to the label of the nearer vector |
| `truncate(dims)` | A set of the first dims dimensions of each vector, each scaled back to length 1 (Matryoshka embeddings: shorter vectors, faster search); same ids and labels |
| `quantize(type)` | The set quantized (`QuantizedSet`) |
| `pca(k)` | The principal components of the set's vectors (`Pca`) |
| `project(pca)` | The set in the coordinates of a PCA's components (k dimensions each), same ids and labels |
| `base()` | The set whose vectors this one shares |
| `baseBytes()` | The bytes of the root set |
| `ownBytes()` | A view's own arrays (references, ids, its indexes); 0 for a set that is its own root |
| `rows()` |  |

### QuantizedSet

Vectors kept quantized: 'int8' (one byte per dimension and a scale per vector: 4 times smaller than floats, a scan about 2.5 times faster) or 'binary' (one bit per dimension, its sign: 32 times smaller, a scan about 10 times faster). A search scans the codes for k x oversample candidates and rescores them: with the float vectors when the set keeps them (`VectorSet.quantize`: exact scores, the codes only make the scan faster), else from the codes (`Vectors.loadQuantized`: the floats are never kept, so a set of millions of vectors fits in a worker; scores are approximate).

| Method | |
|---|---|
| `size()` | The number of vectors |
| `dimensions()` | The dimensions of each vector |
| `type()` | 'int8' or 'binary' |
| `rescoring()` | Whether the float vectors are kept to rescore with (exact scores) |
| `bytes()` | The bytes of the codes (without the float vectors a rescoring set keeps too) |
| `skipped()` | Rows the load query returned with a NULL vector |
| `id(i)` | The id of the vector at position i |
| `label(i)` | The label of the vector at position i (the load query's third column), or null |
| `indexOf(id)` | The position of the vector with this id, or -1 |
| `base()` | The VectorSet whose floats this set rescores with, or null |
| `baseBytes()` |  |
| `ownBytes()` | The codes, scales, norms, ids and labels (not the floats a rescoring set shares with its VectorSet) |
| `rows()` |  |
| `nearest(query, k, metric[, oversample])` | The k vectors nearest to query |

### Matches

The best rows for one query (`Vectors`, `VectorSet`), best first: the rows' positions, their scores and, for a `VectorSet`, their ids. Scores: the cosine similarity or the dot product (highest first), or the Euclidean distance (lowest first, `distance`). Fewer than k when there are fewer rows. From JavaScript and Python: `m.size()`, `m.id(i)`, `m.score(i)`, or `String(m)` / `str(m)` for JSON.

| Method | |
|---|---|
| `distance()` | Whether the scores are distances (lower is better), not similarities |
| `Matches.of(ids, scores[, distance])` | A ranked list, best first, from ids and their scores (similarities: higher is better); index(i) is i |
| `Matches.fuse(lists)` | Reciprocal rank fusion with k = 60 |
| `Matches.fuse(k, lists[, weights])` | Reciprocal rank fusion (Cormack et al. 2009) |
| `Matches.blend(lists, weights[, normalizer])` | Weighted sum of normalized scores, by id |
| `size()` | How many rows matched (at most k) |
| `index(i)` | The i-th best row's position in the rows (or in the VectorSet) |
| `score(i)` | The i-th best row's score |
| `id(i)` | The i-th best row's id (VectorSet), else its position |
| `indexes()` | All positions, best first (a copy) |
| `scores()` | All scores, best first (a copy) |
| `ids()` | All ids, best first (a copy; positions when there are no ids) |

### Pairs

Pairs of similar rows (`VectorSet.pairs`, `Vectors.pairs`), best first: the two rows' positions (first < second), their ids and the pair's score (a similarity, or a distance when `distance`). Ties: the lower first row, then the lower second row. JSON with `String(p)` / `str(p)`.

| Method | |
|---|---|
| `size()` | How many pairs |
| `first(i)` | The i-th pair's first row (position) |
| `second(i)` | The i-th pair's second row (position, greater than the first) |
| `firstId(i)` | The id of the i-th pair's first row (its position when there are no ids) |
| `secondId(i)` | The id of the i-th pair's second row |
| `score(i)` | The i-th pair's score |
| `distance()` | Whether the scores are distances (lower is better) |

### Groups

Groups of similar rows (`VectorSet.groups`, `Vectors.groups`): the connected components of the "at least this similar" graph (single linkage: a chain of close pairs joins its ends, so at low thresholds groups can grow large). Largest first, then by first member; members in row order. JSON with `String(g)` / `str(g)`.

| Method | |
|---|---|
| `size()` | How many groups |
| `members(g)` | The g-th group's rows (positions, ascending; a copy) |
| `ids(g)` | The g-th group's ids (positions when there are no ids) |

### Clusters

The result of k-means (`VectorSet.kmeans`, `Vectors.kmeans`): k centroids, each row's cluster and its score to its centroid (the Euclidean distance, or the cosine similarity for spherical k-means with 'cosine'). Outliers: the rows farthest from their centroid. New vectors: `assign`. JSON summary with `String(c)` / `str(c)`.

| Method | |
|---|---|
| `k()` | The number of clusters |
| `centroid(c)` | The c-th centroid (a copy; unit length for 'cosine') |
| `centroids()` | All centroids (copies) |
| `cluster(i)` | The cluster of row i |
| `assignments()` | Every row's cluster (a copy) |
| `score(i)` | Row i's score to its centroid |
| `scores()` | Every row's score to its centroid (a copy) |
| `sizes()` | How many rows each cluster has |
| `members(c)` | The rows of cluster c (positions, ascending; a copy) |
| `ids(c)` | The ids of cluster c's rows (positions when there are no ids) |
| `id(i)` | The id of row i (its position when there are no ids) |
| `iterations()` | Lloyd iterations run (stops early when no row changes cluster) |
| `inertia()` | The sum over rows of the squared distance to the centroid ('cosine': of 1 - similarity) |
| `assign(v)` | The cluster nearest to v |

### Pca

Principal component analysis (`Stats.pca`, `Frame.pca`, `Vectors.pca`, `VectorSet.pca`), as scikit-learn's PCA: the data centred (not scaled), the k directions of the largest variance (components, unit length, each with its largest coordinate positive, as scikit-learn's sign rule), the variance along each (n - 1) and its share of the total. JSON with `String(p)` / `str(p)`.

| Method | |
|---|---|
| `components()` | The components, k x p |
| `explainedVariance()` | The variance along each component (n - 1), largest first |
| `explainedVarianceRatio()` | Each component's share of the total variance |
| `mean()` | The mean that was subtracted (one per column or dimension) |
| `names()` | The columns' names (a Frame's PCA), else null |
| `n()` | The rows (vectors) used |
| `transform(cols)` | Columns of numbers (p columns, the model's order) as k columns of component scores; a row with a missing value gives NaN |
| `project(rows)` | Vectors as k-dimensional vectors of component scores (a 2-D map, a smaller set to search) |

### Stats

Statistics MySQL has no SQL for: percentiles, median, mode, median absolute deviation, a column's summary, histograms, correlation (Pearson, Spearman) and covariance, simple and multiple linear regression with p-values, t-tests, principal components, z-scores, outliers, ranks, rolling windows (median, quantiles), time series; on columns passed in, or on a `Frame` loaded from SQL (columns kept in Java, statistics per group and per time bucket). One Java implementation, the same from Java, JavaScript (`Java.type('com.percona.mle.api.Stats')`) and Python (`java.type(...)`).

| Method | |
|---|---|
| `Stats.load(sql, params)` | Runs a query and keeps its columns in Java |
| `Stats.timeSeries(start, stop, step)` | The times from start to stop (inclusive) every step (PostgreSQL's generate_series) |
| `Stats.describe(x)` | count, missing, mean, std, min, quartiles, max, skewness, kurtosis |
| `Stats.quantile(x, q)` | Quantile q (0 to 1) by linear interpolation (numpy's and pandas' default); NaN for no values |
| `Stats.quantiles(x, qs)` | Several quantiles with one sort |
| `Stats.median(x)` | The median (quantile 0.5); NaN for no values |
| `Stats.mode(x)` | The most frequent value; a tie goes to the smallest (scipy.stats.mode) |
| `Stats.iqr(x)` | The interquartile range q3 - q1 |
| `Stats.histogram(x, bins)` | Equal-width bins between the smallest and the largest value |
| `Stats.histogramEdges(x, edges)` | Bins between the given edges (increasing) |
| `Stats.zscore(x)` | (x - mean) / std with the population std (n, as scipy.stats.zscore); missing stays missing |
| `Stats.outliers(x, method, k)` | The positions of outliers |
| `Stats.rank(x)` | Ranks from 1; ties get their average rank (scipy.stats.rankdata); missing stays missing |
| `Stats.mad(x)` | The median absolute deviation |
| `Stats.rolling(x, window, stat[, minPeriods])` | A statistic over a trailing window of rows, as pandas' `rolling(window).<stat>()` |
| `Stats.ttest1(x, mu)` | One-sample t-test of "the mean is mu" (scipy.stats.ttest_1samp) |
| `Stats.ttestPaired(a, b)` | Paired t-test of "the mean difference a - b is 0" (scipy.stats.ttest_rel; Oracle's STATS_T_TEST_PAIRED) |
| `Stats.ttest(a, b)` | Student's t-test of two independent samples, equal variances assumed (scipy.stats.ttest_ind's default; Oracle's STATS_T_TEST_INDEP) |
| `Stats.welch(a, b)` | Welch's t-test (scipy.stats.ttest_ind with equal_var=False; Oracle's STATS_T_TEST_INDEPU) |
| `Stats.correlation(x, y, method)` | 'pearson' or 'spearman' (Pearson's of the ranks); NaN when a column has no spread |
| `Stats.covariance(x, y)` | The sample covariance (n - 1) |
| `Stats.correlationMatrix(columns, method)` | Every pair of columns' correlation (each pair with its own complete values, as pandas' corr()) |
| `Stats.linregress(x, y)` | The least-squares line of y on x |
| `Stats.ols(y, x)` | Multiple linear regression by ordinary least squares, y on the x columns with a constant (statsmodels' OLS) |
| `Stats.pca(columns, k)` | Principal component analysis of columns (scikit-learn's PCA; centred, not scaled: scale the columns first with `zscore` when their units differ) |

### Frame

Columns from SQL kept in Java (`Stats.load`), for statistics per column and per group: numbers as double (NULL: NaN, missing), anything else as text (NULL: null). Results that are tables (per group, a correlation matrix, a selection of rows) are Frames too; `String(t)` / `str(t)` gives JSON rows, `rows` rows for executeMany.

| Method | |
|---|---|
| `size()` | The number of rows |
| `columns()` | The column names |
| `numeric(name)` | Whether the column holds numbers |
| `column(name)` | A column of numbers (a copy; missing values NaN) |
| `text(name)` | A column as text (numbers formatted; missing: null) |
| `with(name, values)` | This frame with a column of numbers added at the end, or replacing the column of that name |
| `rolling(column, window, stat[, minPeriods])` | A rolling statistic of a column (`Stats.rolling`) |
| `ols(y, x)` | Multiple linear regression of column y on the x columns, with a constant (`LinearModel`) |
| `pca(k, columns)` | Principal components of the named columns (`Pca`); `pca.transform(frame)` scores rows |
| `mad(column)` | The median absolute deviation of a column (`Stats.mad`) |
| `select(rows)` | The rows at these positions, in this order |
| `rows()` | The rows as values (Double or String; missing: null), e.g |
| `describe(column)` | A column's summary (Stats.describe) |
| `quantile(column, q)` | A column's quantile q (Stats.quantile) |
| `median(column)` | A column's median |
| `histogram(column, bins)` | A column's histogram (Stats.histogram) |
| `outliers(column, method, k)` | The positions of a column's outliers (Stats.outliers); select() gives their rows |
| `zscore(column)` | A column's z-scores (Stats.zscore) |
| `correlation(x, y, method)` | Two columns' correlation, 'pearson' or 'spearman' |
| `covariance(x, y)` | Two columns' sample covariance |
| `linregress(x, y)` | The least-squares line of column y on column x (Stats.linregress) |
| `correlationMatrix(method, columns)` | The correlation of every pair of these columns |
| `bucket(column, width[, origin])` | This frame with the times of a DATE, DATETIME or TIMESTAMP column replaced by the start of their bucket (SQL's date_bin, time_bucket, DATE_BUCKET) |
| `gapFill(time, step, method[, partition])` | A time series with no gaps (BigQuery's GAP_FILL) |
| `seconds(column)` | The times of a DATE, DATETIME or TIMESTAMP column as seconds since 1970-01-01 00:00:00 on the same clock (missing: NaN), for regressions and differences in time |
| `groupBy(key)` | Rows grouped by the values of a column (NULL is a group), groups in ascending order |

### Grouped

A `Frame`'s rows grouped by a column (`Frame.groupBy`): statistics per group that SQL's GROUP BY cannot compute in MySQL (median, quantiles, median absolute deviation, a summary, correlation; with sum, min, max, std, first and last for buckets of a time series). Each result is a Frame: the key, then the statistic(s); groups in ascending order of the key, NULL first. Column names stay distinct: a statistic of the key column itself is named after the statistic too (`groupBy("price").median("price")`: price, price_median), and any other statistic named like the key gets a trailing underscore (a key called count: count, count_).

| Method | |
|---|---|
| `size()` | The number of groups |
| `count()` | Rows per group |
| `mean(column)` | The mean per group |
| `median(column)` | The median per group |
| `quantile(column, q)` | Quantile q per group |
| `sum(column)` | The sum per group of the values present (0 for none, as pandas) |
| `min(column)` | The smallest value per group |
| `max(column)` | The largest value per group |
| `std(column)` | The sample standard deviation (n - 1) per group |
| `mad(column)` | The median absolute deviation per group (`Stats.mad`) |
| `first(column)` | The first value present per group, in row order (pandas' first()); for time series after a sort by time |
| `last(column)` | The last value present per group, in row order (pandas' last()) |
| `describe(column)` | A Summary per group, as columns count, missing, mean, std, min, q1, median, q3, max, skewness, kurtosis |
| `correlation(x, y, method)` | Two columns' correlation per group |

### Summary

A column's summary (`Stats.describe`), as pandas' describe() plus what is missing, skewness and kurtosis: count (values that are not missing), missing (NULL / NaN), mean, std (sample, n - 1), min, q1, median, q3, max (quartiles by linear interpolation), skewness and kurtosis (excess; bias-corrected, as pandas' skew() and kurt()). NaN where a value needs more values than there are. JSON with `String(s)` / `str(s)`.

| Method | |
|---|---|
| `count()` | The values present |
| `missing()` | The missing values (NULL, NaN) |
| `mean()` | The mean |
| `std()` | The sample standard deviation (n - 1) |
| `min()` | The smallest value |
| `q1()` | The first quartile (linear interpolation) |
| `median()` | The median |
| `q3()` | The third quartile |
| `max()` | The largest value |
| `iqr()` | q3 - q1 |
| `skewness()` | The skewness, bias-corrected as pandas' skew() |
| `kurtosis()` | The excess kurtosis, bias-corrected as pandas' kurt() |

### Histogram

A histogram (`Stats.histogram`): bins+1 edges and the count of each bin, as numpy's histogram: bins are [edge i, edge i+1), the last one closed; missing values and values outside the edges are not counted. JSON with `String(h)` / `str(h)`.

| Method | |
|---|---|
| `bins()` | The number of bins |
| `edges()` | The edges (bins + 1; a copy) |
| `counts()` | The counts (a copy) |
| `count(i)` | Bin i's count |

### Regression

A least-squares line y = intercept + slope x (`Stats.linregress`), as scipy.stats.linregress: r, r², the two-sided p-value of slope = 0 (Student's t, n - 2 degrees of freedom), the standard errors of the slope and the intercept; n: the pairs used (both values present). The sums SQL's REGR_* functions give (Oracle, PostgreSQL): `n` (REGR_COUNT), `meanX` and `meanY` (REGR_AVGX, REGR_AVGY), `sxx`, `syy` and `sxy` (REGR_SXX, REGR_SYY, REGR_SXY); `slope`, `intercept` and `r2` are REGR_SLOPE, REGR_INTERCEPT and REGR_R2. JSON with `String(r)` / `str(r)`.

| Method | |
|---|---|
| `slope()` | The slope (REGR_SLOPE) |
| `intercept()` | The intercept (REGR_INTERCEPT) |
| `r()` | Pearson's correlation of x and y |
| `r2()` | The share of y's variance the line explains |
| `pValue()` | The two-sided p-value of "the slope is 0" |
| `stderr()` | The slope's standard error |
| `interceptStderr()` | The intercept's standard error |
| `n()` | The pairs used (REGR_COUNT) |
| `meanX()` | The mean of x over the pairs used (REGR_AVGX) |
| `meanY()` | The mean of y over the pairs used (REGR_AVGY) |
| `sxx()` | The sum of (x - meanX)² (REGR_SXX) |
| `syy()` | The sum of (y - meanY)² (REGR_SYY) |
| `sxy()` | The sum of (x - meanX)(y - meanY) (REGR_SXY) |
| `predict(x)` | intercept + slope x |

### LinearModel

A linear model y = b0 + b1 x1 + ... + bk xk fitted by ordinary least squares (`Stats.ols`, `Frame.ols`), as statsmodels' OLS with a constant: coefficients (the constant first, named "const"), their standard errors, t statistics and two-sided p-values, R², adjusted R², the F statistic of "all slopes are 0" and its p-value, the log-likelihood, AIC and BIC. A row with a missing value in y or in any x is left out (statsmodels' missing='drop'). JSON with `String(m)` / `str(m)`.

| Method | |
|---|---|
| `names()` | "const", then the x columns' names |
| `coefficients()` | The coefficients |
| `coefficient(name)` | The coefficient of a column by name ("const": the constant) |
| `stderr()` | The coefficients' standard errors |
| `t()` | The coefficients' t statistics |
| `p()` | The two-sided p-values of "the coefficient is 0" (Student's t, n - k - 1 degrees of freedom) |
| `n()` | The rows used |
| `dfModel()` | k |
| `dfResidual()` | n - k - 1 |
| `r2()` | The share of y's variance the model explains |
| `adjustedR2()` | R² adjusted for the number of columns |
| `ssr()` | The sum of squared residuals |
| `residualStd()` | The residuals' standard deviation, sqrt(ssr / (n - k - 1)) |
| `f()` | The F statistic of "every coefficient but the constant is 0" |
| `fP()` | The p-value of the F statistic |
| `logLikelihood()` | The log-likelihood (normal errors) |
| `aic()` | Akaike's information criterion |
| `bic()` | Bayes' information criterion |
| `predict(x)` | The model's values for x columns in the model's order (k columns of one length); a missing x |

### TTest

A t-test (`Stats.ttest1`, `Stats.ttestPaired`, `Stats.ttest`, `Stats.welch`), as scipy.stats' ttest_1samp, ttest_rel and ttest_ind: the statistic t, its degrees of freedom (not a whole number for Welch's test), and the p-values of the three alternatives: two-sided (`p`), "less" and "greater". JSON with `String(t)` / `str(t)`.

| Method | |
|---|---|
| `statistic()` | The t statistic |
| `df()` | The degrees of freedom |
| `p()` | The two-sided p-value |
| `pLess()` | The p-value of "the first mean is less" (the alternative 'less') |
| `pGreater()` | The p-value of "the first mean is greater" (the alternative 'greater') |
| `difference()` | The difference the test is about |
| `n1()` | The values used of the first (or only) column |
| `n2()` | The values used of the second column (paired and one-sample tests: the same as n1) |

### CacheEntry

One set of the worker's vector cache (`Vectors.cacheInfo`): its schema and name, kind ('vectors', 'int8', 'binary'), rows and dimensions, the bytes it holds, when it was loaded, the calls that found it, its idle time and when it expires, its query (null: kept by keep()), and its state: 'kept', or why the last set that was not kept was not ('not kept: ... is more than mle.vector_cache_max'). JSON with `String(e)` / `str(e)`.

| Method | |
|---|---|
| `schema()` | The schema the name belongs to (the calling routine's) |
| `name()` |  |
| `kind()` | 'vectors' (a VectorSet), 'int8' or 'binary' (a QuantizedSet) |
| `rows()` |  |
| `dimensions()` |  |
| `bytes()` | The bytes the set holds (with the vectors it shares with other kept sets) |
| `loadedAt()` | When it was loaded or kept (milliseconds since 1970) |
| `uses()` | The calls that found it kept |
| `idleMs()` | Its idle time in milliseconds (0: never expires) |
| `expiresInMs()` | Milliseconds until it expires unless used (-1: never) |
| `sql()` | The load query (null: kept by keep()) |
| `state()` | 'kept', or why it was not kept |

<!-- reference: end -->
