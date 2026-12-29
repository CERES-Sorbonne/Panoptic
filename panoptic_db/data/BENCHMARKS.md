# data.db benchmarks

All of this was measured on older formats, which still had the columns `files.status`,
`files.size`, `files.mtime` and `folders.status`, removed on 2026-12-28, and `contents.size`, now a property value.

"Text format" is an earlier format with text keys and JSON values. The machine is given only
where it is known. Unless a section says otherwise, the data is the synthetic 1M-instance
project of `bench/collection`.

## Column scan

SQL scan of one property, `sqlite3` CLI, warm cache, median of 5, 8 KB pages.

| Column | Rows | Text format | Integer keys, native values |
|---|---:|---:|---:|
| text | 920k | 96 ms | 68 ms |
| number | 950k | 80 ms | 54 ms |
| date | 950k | 91 ms | 56 ms |
| checkbox | 900k | 86 ms | 52 ms |
| tags | 2.49M | 186 ms | 151 ms |
| value tables and indexes, on disk | | 356 MB | 181 MB |
| tag tables and indexes, on disk | | 142 MB | 97 MB |

Scalar scans are 30–40% faster and the value tables are half the size.

## Cold and warm load

Seven columns loaded one by one, text format, median of 5: 1.60 s cold, 782 ms warm. A cold load
costs about twice a warm one.

## Members of one tag

Python `sqlite3`, 1M contents.

| Read | Time |
|---|---:|
| the 10k members of a tag | 1.3 ms |
| a column, for members that are 1% of the rows | 5.5 ms |
| the same, 30% | 101 ms |
| the same, 90% | 295 ms |
| the whole column | 183 ms |

Reading a column for the members only pays below about half the rows.

## Tags

- Deleting a list of 2000 tags used by 4M cells takes about 0.01 s when the cells stay in place.
  Writing 4M cells back takes about 8 s in Rust. Hiding the cells is what makes it fast.
- With 1M tags, in one list or in 1,000, finding the parent links that close a loop takes under
  1 ms a commit. Reading the whole list again takes 2.3 s.

## History format

Synthetic history at 1M contents: 9.0M log rows in 161k commits. Rust with `rusqlite`, warm
cache, median of 5, sizes after `VACUUM`.

| Log format | Size | 1M import | 2.5M tag import | Undo of a 1M import | One property (2M rows) | One tag |
|---|---:|---:|---:|---:|---:|---:|
| text key, JSON | 949 MB | 5.3 s | 18.0 s | 1.05 s | 646 ms | 49 ms |
| integer key, rowid, JSON | 620 MB | 1.6 s | 5.0 s | 0.87 s | 588 ms | 43 ms |
| integer key, no rowid, native value, tag index `IN (4,5,7)` | 385 MB | 1.5 s | 4.9 s | 0.55 s | 119 ms | 67 ms |
| the same, tag index `k3 > 0` | 385 MB | 0.72 s | 3.0 s | 0.57 s | 121 ms | 69 ms |

- The last format is 2.5× smaller than the first and imports 7× faster.
- From Python `sqlite3`, a 1M-row import takes 3.4 s with the first and 0.82 s with the last.
- Of the 385 MB, the table takes 204 MB, the commit index 139 MB and the tag index 42 MB.
- A commit of 1–5 rows costs 80–105 µs in every format. That is transaction overhead.
- Listing the 1M rows of one commit takes 300 ms without a rowid and 92 ms with one.
- On a real project of 150k files in the text format, the log and its indexes took 244 MB of 457 MB.

## Large operations

Python through `Writer` and `compact`. 1M contents, files and instances, seven values each:
1.36 GB, 12.5M log rows. Apple M4 Pro, 64 GB, SQLite 3.50.4, median of 3. Script:
`bench/collection/py/datadb_bench.py --n=1000000 --only=subcontents,history,contention`.

Delete of 1M subcontents in one commit, on a file of 1.52 GB:

| Step | Time | Peak WAL | Log rows added | File after |
|---|---:|---:|---:|---:|
| delete | 9.8 s | 149 MB | 1,000,000 | 1.56 GB |
| switch off | 8.0 s | 39 MB | 0 | 1.56 GB |
| switch on | 5.5 s | 38 MB | 0 | 1.56 GB |

Creating subcontents is linear: 1000 take 0.02 s, 4000 0.06 s, 16,000 0.25 s, 64,000 1.04 s.

Compaction at 90% of the commits: a 1M import, then 10k small commits.

| | Log rows | File | Commits |
|---|---:|---:|---:|
| before | 11,535,455 | 1.363 GB | 10,005 |
| after compaction (15.4 s) | 11,502,609 | 1.363 GB | 3,458 |
| after `VACUUM` (2.5 s) | 11,502,609 | 1.217 GB | 3,458 |

Compaction removes 0.3% of the log rows here, because an import already has one row per object.

One-cell writes from the interface while a plugin writes 1M values from another process:

| Plugin write | Its time | One-cell writes | p50 | p95 | Max |
|---|---:|---:|---:|---:|---:|
| one commit | 5.9 s | 2 | 4.9 s | 5.8 s | 5.8 s |
| 20 commits of 50k, one group | 7.1 s | 5 | 1.1 s | 3.1 s | 3.1 s |

A one-cell write waits for the plugin's transaction. Batches shorten the wait and cost 20% more.

## Options rejected on a number

| Option | Measured |
|---|---|
| one value table per type | size, loads, writes, undo and queries within ±5% |
| typed columns in one table | 2% larger, no gain |
| log without a tag index | 11% smaller, tag writes 1.6× faster, but restoring a tag scans the tag log (50 ms at 3M rows) |
| log tag index on `(table_id, k3)`, all rows | larger, undo takes twice the time |
| log tag index `table_id = 4 OR 5 OR 7` | undo of a 1M import takes 4.6 s instead of 0.57 s |
| log key starting with the commit | listing a commit 3× faster, undo 2× slower, same size |
| one column for `value` and `changes` in the log | 2% smaller, no faster |
| log without a commit index | 36% smaller, but finding a commit's rows takes 150 ms instead of 3 µs at 9M rows |
