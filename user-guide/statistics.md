# Statistics

MySQL has no SQL for percentiles, the median, correlation or regression (`PERCENTILE_CONT`, `MEDIAN`, `CORR` and
`REGR_*` are missing). The statistics helper `com.percona.mle.stats.Stats` computes them in Java, the same from the
three languages: `Java.type('com.percona.mle.stats.Stats')` in JavaScript, `java.type(...)` in Python (after
`import java`), `Stats` in Java. Its formulas follow numpy, pandas and scipy, and the tests compare with their
results. What SQL does well (sums, averages, moving averages, ranks, top N per group) stays in SQL. The library is in
the JVM worker (`LANGUAGE JAVA`, `JAVASCRIPT`, `PYTHON`); `LANGUAGE CPYTHON` routines use numpy instead (and scipy
once the DBA installs it: `mle_package install cpython scipy`), and `LANGUAGE JS` routines (the V8 worker) have
neither.

## Columns

A column is a `double[]` in Java; JavaScript and Python pass a numpy array, a `Float64Array`, an array or a list. A
missing value (SQL `NULL`, `None`, `null`, `NaN`) is left out, as pandas does; a pair with a missing value on either
side is left out of correlations and regressions.

| Method | Result |
|---|---|
| `describe(x)` | a `Summary`: `count()`, `missing()`, `mean()`, `std()` (sample), `min()`, `q1()`, `median()`, `q3()`, `max()`, `iqr()`, `skewness()`, `kurtosis()` (as pandas' `describe()`, `skew()`, `kurt()`) |
| `quantile(x, q)`, `quantiles(x, [q, ...])`, `median(x)`, `iqr(x)` | by linear interpolation, numpy's and pandas' default |
| `mode(x)` | the most frequent value; a tie goes to the smallest; NaN for no values |
| `histogram(x, bins)`, `histogramEdges(x, edges)` | a `Histogram` (`edges()`, `counts()`), as numpy's: the last bin includes its right edge; with no values the edges are 0 to 1, an infinite value is an error (give the edges) |
| `zscore(x)` | (x − mean) / std, with the population std as `scipy.stats.zscore` |
| `outliers(x, 'iqr', k)`, `outliers(x, 'zscore', k)` | the positions of values beyond q1 − k·IQR or q3 + k·IQR (k 1.5 is usual), or with abs(z) above k |
| `rank(x)` | ranks from 1, ties get their average rank |
| `correlation(x, y, 'pearson' or 'spearman')`, `covariance(x, y)` | for the pairs without a missing value |
| `correlationMatrix([x, y, ...], method)` | every pair of columns |
| `linregress(x, y)` | a `Regression`: `slope()`, `intercept()`, `r()`, `r2()`, `pValue()` (two-sided, slope = 0), `stderr()`, `interceptStderr()`, `n()`, `predict(x)` (a number or a column), as `scipy.stats.linregress` |

Results print as JSON: `String(s)` in JavaScript, `str(s)` in Python.

A regression needs at least 2 pairs and x values that are not all equal; otherwise it is an error (SQL's `REGR_*`
give `NULL` for equal x). When all y values are equal, `r()` is 0 (as scipy) and `r2()` is 1 (as `REGR_R2`: the line
fits exactly).

## From SQL, per group

`Stats.load(sql, params...)` runs a query and keeps its columns in Java as a `Frame`: numbers as numbers, anything else
as text. A `Frame` has the methods above by column name (`t.describe('price')`, `t.correlation('price', 'qty',
'pearson')`, `t.linregress('qty', 'price')`, `t.outliers('price', 'iqr', 1.5)`) and:

| Method | Result |
|---|---|
| `t.groupBy(column)` | the rows by the column's values: `NULL` (a group) first, then ascending; text compares exactly, not by the column's collation |
| `.median(c)`, `.quantile(c, q)`, `.mean(c)`, `.count()`, `.describe(c)`, `.correlation(a, b, method)` | a `Frame`: the key, then the statistic |
| `t.correlationMatrix(method, a, b, ...)` | a `Frame`: one row per column |
| `t.select(positions)` | the rows at these positions (e.g. the outliers) |
| `t.column(c)`, `t.text(c)`, `t.rows()`, `t.size()`, `t.columns()` | the data back: a column, rows for `executeMany` |

Like `Vectors.load`, `Stats.load` runs SQL, so it works in procedures, not in stored functions.

Every number in a `Frame` is a `double`: an integer beyond 2^53 (a 64-bit id) or a `DECIMAL` of more than 15 digits
is rounded, so two such values can fall into one group. Select such a column as text (`CAST(id AS CHAR)`) to keep it
exact. In JSON and `text(c)`, a whole number below 10^15 prints without a fraction (`7`), any other number as Java's
`Double.toString` (`30.5`, `1.0E15`).

```sql
CREATE TABLE sales (id INT PRIMARY KEY, region VARCHAR(8), price DOUBLE, qty INT);
INSERT INTO sales VALUES (1, 'n', 10, 1), (2, 's', 12.5, 2), (3, 'n', 11, 3), (4, 'e', 30, 4), (5, 's', 9, 5),
  (6, 'n', NULL, 6), (7, 'e', 31, 7), (8, 's', 14, 8), (9, 'n', 13.5, 9), (10, NULL, 7, 10);
CREATE PROCEDURE price_medians(OUT r TEXT) READS SQL DATA LANGUAGE PYTHON AS $$
    import java
    Stats = java.type('com.percona.mle.stats.Stats')
    r = str(Stats.load('SELECT region, price FROM sales').groupBy('region').median('price'))
$$;
CALL price_medians(@r);
SELECT @r;
```

```text
+------------------------------------------------------------------------------------------------------------------------------+
| @r                                                                                                                           |
+------------------------------------------------------------------------------------------------------------------------------+
| [{"region": null, "price": 7}, {"region": "e", "price": 30.5}, {"region": "n", "price": 11}, {"region": "s", "price": 12.5}] |
+------------------------------------------------------------------------------------------------------------------------------+
```

The same on columns passed in, here from JavaScript:

```sql
CREATE FUNCTION quick_stats() RETURNS TEXT LANGUAGE JAVASCRIPT AS $$
  const S = Java.type('com.percona.mle.stats.Stats')
  const x = [4, 1, null, 3, 2, 50]
  const lr = S.linregress([1, 2, 3, 4], [2, 4.1, 5.9, 8.2])
  return `median ${S.median(x)}, iqr ${S.iqr(x)}, slope ${lr.slope().toFixed(2)} ` +
         `(p ${lr.pValue().toPrecision(2)}), outliers [${Array.from(S.outliers(x, 'iqr', 1.5))}]`
$$;
SELECT quick_stats() AS r;
```

```text
+------------------------------------------------------+
| r                                                    |
+------------------------------------------------------+
| median 3, iqr 2, slope 2.04 (p 0.0010), outliers [5] |
+------------------------------------------------------+
```

## More on a column: rolling windows, tests, spread

| Method | Result |
|---|---|
| `mad(x)` | the median absolute deviation, median(abs(x − median)): a spread that outliers barely move (×1.4826 for normal data's std) |
| `rolling(x, window, stat[, minPeriods])` | a statistic over a trailing window of rows, as pandas' `rolling(window)`: `mean`, `sum`, `var`, `std`, `min`, `max`, `median`, `quantile:0.9`, `mad`; NaN until a window has `minPeriods` values (default: the window) |
| `ttest1(x, mu)`, `ttestPaired(a, b)`, `ttest(a, b)`, `welch(a, b)` | a `TTest`: `statistic()`, `df()`, `p()` (two-sided), `pLess()`, `pGreater()`, `difference()`, as scipy's `ttest_1samp`, `ttest_rel`, `ttest_ind` (Student's, and Welch's without equal variances) |
| `linregress(x, y)` | also the sums of SQL's `REGR_*`: `n()`, `meanX()`, `meanY()`, `sxx()`, `syy()`, `sxy()` |

A rolling mean, sum, std, min or max SQL computes too, with a window function; a rolling median, quantile or median
absolute deviation it cannot. A `Frame` has `f.rolling(column, window, stat)` and `f.mad(column)`, and
`f.with(name, values)` adds a computed column (a rolling median, z-scores, a model's predictions) next to the data.

## Models: multiple regression and principal components

| Method | Result |
|---|---|
| `f.ols(y, x1, x2, ...)`, `Stats.ols(y, [x1, x2, ...])` | a `LinearModel`, as statsmodels' `OLS` with a constant: `names()` (`const` first), `coefficients()`, `coefficient(name)`, `stderr()`, `t()`, `p()`, `r2()`, `adjustedR2()`, `f()` and `fP()` (all slopes 0), `aic()`, `bic()`, `n()`, `predict(frame)` or `predict([x1, x2, ...])` |
| `f.pca(k, c1, c2, ...)`, `Stats.pca([c1, c2, ...], k)` | a `Pca`, as scikit-learn's `PCA`: `components()`, `explainedVariance()`, `explainedVarianceRatio()`, `mean()`, `transform(frame)` or `transform([c1, c2, ...])` (the component scores) |

Rows with a missing value in a column the model uses are left out. PCA centres the columns but does not scale them:
when their units differ, scale them first (`zscore`). Both use several threads on large inputs (a blocked QR for
`ols`); the result does not depend on how many.

```sql
CREATE TABLE homes (id INT PRIMARY KEY, area DOUBLE, rooms INT, age INT, price DOUBLE);
INSERT INTO homes VALUES (1, 50, 2, 30, 150), (2, 70, 3, 20, 210), (3, 90, 3, 5, 300), (4, 60, 2, 40, 160),
  (5, 120, 5, 10, 390), (6, 80, 3, 25, 230), (7, 100, 4, 15, 320), (8, 65, 2, NULL, 190),
  (9, 110, 4, 8, 360), (10, 75, 3, 35, 205);
CREATE PROCEDURE price_model(OUT r TEXT) READS SQL DATA LANGUAGE PYTHON AS $$
    import java
    Stats = java.type('com.percona.mle.stats.Stats')
    m = Stats.load('SELECT area, rooms, age, price FROM homes').ols('price', 'area', 'rooms', 'age')
    r = 'r2 %.4f, %s' % (m.r2(), ', '.join('%s %.2f (p %.3f)' % (n, c, p)
                                          for n, c, p in zip(m.names(), m.coefficients(), m.p())))
$$;
CALL price_model(@r);
SELECT @r;
```

```text
+---------------------------------------------------------------------------------------------------+
| @r                                                                                                |
+---------------------------------------------------------------------------------------------------+
| r2 0.9948, const 32.72 (p 0.233), area 3.08 (p 0.002), rooms -0.23 (p 0.983), age -1.53 (p 0.010) |
+---------------------------------------------------------------------------------------------------+
```

Area and age matter; with them in the model, the number of rooms adds nothing (p 0.98). The home without an age is left
out (`m.n()` is 9).

## Time series

A `Frame` knows its `DATE`, `DATETIME` and `TIMESTAMP` columns (they stay text, as MySQL prints them).

| Method | Result |
|---|---|
| `f.bucket(column, width[, origin])` | the times put into buckets (SQL's `date_bin`, `time_bucket`): `width` as MySQL's `INTERVAL`, `'5 MINUTE'`, `'1 HOUR'`, `'1 WEEK'`, `'1 MONTH'`; then `groupBy(column)` for statistics per bucket |
| `f.bucket(column, width)` for numbers | `floor(x / width) * width` |
| `f.gapFill(time, step, method[, partition])` | a row for every step from the first time to the last (BigQuery's `GAP_FILL`): `'null'` leaves new rows' values missing, `'locf'` carries the last value forward, `'linear'` interpolates by time; per value of a partition column (one series per sensor) |
| `f.seconds(column)` | the times as seconds since 1970 (for a regression on time) |
| `Stats.timeSeries(start, stop, step)` | the times from start to stop (PostgreSQL's `generate_series`) |
| `.sum(c)`, `.min(c)`, `.max(c)`, `.std(c)`, `.mad(c)`, `.first(c)`, `.last(c)` per group | aggregates per bucket (first and last in row order: select the rows `ORDER BY` time) |

Fixed widths start from Monday 3 January 2000, so weeks start on Monday and a width that divides a day starts at
midnight; `MONTH`, `QUARTER` and `YEAR` follow the calendar. A gap fill keeps a row that falls on a step as it is;
rows between steps are not returned but count for `locf` and `linear`; rows with a `NULL` time are left out. With a
partition column, the series come `NULL` first, then in ascending order, as `groupBy`'s groups. Two rows at one time
(in one partition) are an error: aggregate them first, with `bucket` and `groupBy`.

```sql
CREATE TABLE readings (ts DATETIME, v DOUBLE);
INSERT INTO readings VALUES ('2026-11-27 10:00:00', 1), ('2026-11-27 10:01:00', 2), ('2026-11-27 10:04:00', 5),
  ('2026-11-27 10:05:30', 8), ('2026-11-27 10:07:00', NULL), ('2026-11-27 10:08:00', 10);
CREATE PROCEDURE series(OUT r TEXT) READS SQL DATA LANGUAGE JAVASCRIPT AS $$
  const S = Java.type('com.percona.mle.stats.Stats')
  const f = S.load('SELECT ts, v FROM readings')
  r = `medians per 5 minutes: ${f.bucket('ts', '5 MINUTE').groupBy('ts').median('v')}\n` +
      `every 2 minutes: ${f.gapFill('ts', '2 MINUTE', 'linear')}`
$$;
CALL series(@r);
SELECT @r\G
```

```text
*************************** 1. row ***************************
@r: medians per 5 minutes: [{"ts": "2026-11-27 10:00:00", "v": 2}, {"ts": "2026-11-27 10:05:00", "v": 9}]
every 2 minutes: [{"ts": "2026-11-27 10:00:00", "v": 1}, {"ts": "2026-11-27 10:02:00", "v": 3}, {"ts": "2026-11-27 10:04:00", "v": 5}, {"ts": "2026-11-27 10:06:00", "v": 8.4}, {"ts": "2026-11-27 10:08:00", "v": 10}]
```

At 10:02 there was no row: 3, between 2 (10:01) and 5 (10:04). At 10:06: 8.4, between 8 (10:05:30) and 10 (10:08); the
row at 10:07 has no value, so it does not count.

## The whole library

Every class and method, with what each returns: [The helper library](helper-library.md).
