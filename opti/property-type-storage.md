# Property values by type: one table per type, or not

Status 2026-12-15: measured decision. Nothing in the repo was changed. Vocabulary and
schema are layout 6 (01 §3): values in `*_values (property_id, row_id, value ANY, sequence)`
and multi-tag rows in `*_tag_values (property_id, row_id, tag_id, sequence, weight)`, both
`STRICT, WITHOUT ROWID`, property first in the key.

The question was whether `data.db` should store each property type in its own table with the
best column type for it (number, checkbox, date, color, text, url, tag, multi-tag tables,
`STRICT` typed columns, `WITHOUT ROWID`), or whether that would be mostly useless.

---

## 0. Answer

**Don't split the value tables by type.** Separate typed tables measure the same as today on
every operation, within ±5%: size −1%, column loads −2% to −8%, writes, undo, redo and SQL
queries at parity (§3). The reason is in SQLite's record format. Every value carries its own
serial type in the record header, so an INTEGER in an `ANY` column takes exactly the same bytes as
in an `INTEGER` column. The declared type changes nothing on disk or in the scan. What the
split costs is real: 30 value tables instead of 6, routing by dtype in the writer, resolver,
compaction, reader and plugin API, 11 delta-sync queries instead of 3, a move between tables for
every dtype change, and a migration for every new dtype (§4).

Most of the cost is in the **multi-tag rows**, not in the scalar types. At 1M instances, the
17.3M tag rows of 4 tag properties are 64% of the value bytes. Importing the values-only tag
properties takes 48.6 s against 7.1 s for the 16 scalar properties. A logged 10M-tag-row import
takes 85 s, and undoing it takes 47 s. Two cheap fixes inside the current layout are worth doing
(§5.1). One structural option, packed tag cells, gives the only large gains measured (2.8×
smaller file, 6× faster tag loads, 23–44× faster tag import and undo). But it changes undo
semantics, so it is an open design question, not a recommendation (§5.2).

| variant | verdict | why |
|---|---|---|
| **per-type tables** (`v_number REAL`, `v_date INTEGER`, `v_text TEXT`…, `t_multi`, `t_weighted`) | **no** | parity everywhere, 5× the tables and routing |
| typed columns in one table (`i INTEGER, r REAL, t TEXT`) | no | +2% size, NULL columns to manage, no gain |
| per-property tables (`p<id>`) | no | −20% size and −15–20% scalar scan, from dropping `property_id` from the key and not from typing. Paid for with DDL per property, catch-up cost linear in property count (100 µs at 20 properties), and a planner trap |
| per-property columnar chunks (blobs) | no, as in 01 §6 | 30× faster numeric loads, but writes 9× slower (p95 7.7 ms), opaque to SQL, delta sync decodes 4096 cells per touched chunk |
| packed tag cells (one row per cell, tag ids in a blob) | **open question** (§5.2) | big wins on size, tag load, import and undo. Costs per-cell undo granularity, SQL tag queries and the tag-cascade shape |
| current layout + page cache + tag index on `(property_id, tag_id)` | **yes**, small (§5.1) | tag import 2.2× faster with a 256 MB cache; per-property tag `GROUP BY` 36× faster |

---

## 1. Setup

Prototype: a Rust bench (`rusqlite` 0.37 bundled, SQLite 3.50, the connection settings of 01 §3:
`page_size` 8192, WAL, `synchronous=NORMAL`, 1 GB mmap, default 2 MB page cache) plus a Python
`sqlite3` loader with the shape of `reader.load_column`. M4 Pro, warm OS cache, median of 3–5
runs. Every layout is checked against the others: the 20 columns built from each layout have
equal checksums, and every SQL query returns the same count as the engine computing it on the
loaded columns (no disagreement at 200k or 1M).

**Data**: N = 200k and 1M instances, 20 instance properties, generated deterministically from
(property, instance), so every layout holds identical cells:

| id | type | fill | values |
|---|---|---:|---|
| 1001 / 1002 / 1003 / 1004 | number | 100 / 100 / 30 / 60% | int 0..10000 / real / real / rating 1..5 |
| 1005 / 1006 | checkbox | 90 / 20% | |
| 1007 / 1008 | date | 100 / 50% | unix ms, 2000–2025 |
| 1009 | color | 40% | 0..11 |
| 1010 | text | 80% | 50 distinct labels |
| 1011 / 1012 / 1013 | text / url / path | 100 / 70 / 100% | unique, ~27 / ~60 / ~50 chars |
| 1014 | text | 10% | 200–400 chars |
| 1015 / 1016 | tag | 90 / 50% | lists of 200 / 20 tags |
| 1017 | multi_tags | 80% | 1–5 of 500 tags |
| 1018 | multi_tags | 100% | 1–19 (avg 10) of 10,000 tags, skewed |
| 1019 | weighted_multi_tags | 60% | 1–15 (avg 8) of 1000 tags |
| 1020 | multi_tags (a set) | 10% | 1 of 50 |

At 1M: 10.9M scalar rows and 17.3M tag rows.

**Layouts**, all with the same `commits`, `entity_log`, `tombstones` and `sequence` tables of
01 §3. Every variant keeps a `sequence` index per value table, and tag tables keep their `tag_id`
index:

- **generic**: today's `instance_values` / `instance_tag_values`.
- **pertype**: `v_number (value REAL)`, `v_checkbox`, `v_date`, `v_color`, `v_tag` (`INTEGER`),
  `v_text`, `v_url`, `v_path` (`TEXT`), each `(property_id, instance_id, value, sequence)`,
  `STRICT, WITHOUT ROWID`. Then `t_multi` (no weight column) and `t_weighted` (`weight REAL NOT NULL`).
- **typedcols**: one value table with `i INTEGER, r REAL, t TEXT` (two of them NULL per row).
- **perprop**: one table per property. Scalars are a rowid table `(instance_id INTEGER PRIMARY KEY,
  value <type>, sequence)`, tags are `(instance_id, tag_id, sequence[, weight])` `WITHOUT ROWID`.
- **chunks**: `col_chunks (property_id, chunk, sequence, data BLOB)`, 4096 slots per chunk: a
  validity bitmap, then `f64` / `i64` / `u8` / `i32` / `u32` arrays, offsets + UTF-8 for
  text, offsets + `u32` ids (+ `f32` weights) for tags.
- **tagblob**: generic scalars. Tag cells are `instance_tag_cells (property_id, instance_id,
  tags BLOB, sequence)`, with `u32` ids (+ `f32` weights) per cell, logged as one entity per cell
  (`entity_log.value` = the blob).

**Operations**: import (one transaction per property, values only); column load (the SQLite scan
alone, then the build into the engine layout of note 05 §3.6: `f64`, a byte, dictionary codes,
CSR); SQL filter / sort / group against the same queries in the engine; logged import of a new
1M-cell number, unique text and avg-10 multi-tag property (one commit), then its undo and redo
through a resolver (newest active log row per key, as in 01 §7); 2000 small UI commits (3 scalar
cells and 1 tag cell each, 10% deletes); delta sync (`changes since S`); dtype conversion
(label text → tag, number → text) with its op-2 log rows; a purge of the values of 10% of the
instances; a tag delete. Engine column loads count only the one property.

---

## 2. Results at 1M (200k scales linearly; the raw tables of both are in the scratchpad)

### Size (MB)

| | generic | pertype | typedcols | perprop | chunks | tagblob |
|---|---:|---:|---:|---:|---:|---:|
| value tables + indexes, after import | 1503 | 1488 | 1528 | 1197 | 347 | 714 |
| of which tag tables + their 2 indexes | 967 | 952 | 967 | 776 | – | ~180 |
| after 3 logged imports: values | 2137 | 2110 | 2167 | 1692 | 428 | 887 |
| after 3 logged imports: `entity_log` + indexes | 757 | 757 | 757 | 757 | 757 | 194 |
| whole file then | 3291 | 3264 | 3321 | 2847 | 1184 | 1172 |

On a `WITHOUT ROWID` tag table, the `sequence` index holds the same columns as the table, so it
has the same size as the table (316 MB here, in every row layout).

### Import, values only (ms)

| | generic | pertype | typedcols | perprop | chunks | tagblob |
|---|---:|---:|---:|---:|---:|---:|
| 16 scalar properties (10.9M rows) | 7102 | 6924 | 7408 | 5067 | 785 | 7278 |
| 4 tag properties (17.3M tag rows) | 48603 | 47712 | 49089 | 45340 | 520 | 2101 |
| of which 1018 (10M rows) | 29263 | 29335 | 30213 | 28023 | 245 | 901 |

### Column load (ms, warm)

SQLite part alone (the scan), then the full build into the engine column:

| | generic | pertype | typedcols | perprop | chunks | tagblob |
|---|---:|---:|---:|---:|---:|---:|
| number real, scan | 30.4 | 30.5 | 31.5 | 24.6 | 0.2 | 29.9 |
| number real, build | 37.3 | 36.3 | 38.4 | 31.5 | 1.0 | 35.8 |
| checkbox, build | 31.4 | 31.2 | 31.0 | 23.8 | 1.2 | 31.0 |
| date, build | 38.2 | 35.0 | 36.7 | 28.5 | 1.0 | 35.3 |
| text label, build | 45.2 | 43.6 | 44.4 | 41.5 | 13.1 | 44.3 |
| text unique, scan / build | 36 / 234 | 35 / 214 | 35 / 227 | 28 / 216 | 0.6 / 182 | 34 / 221 |
| path, build | 245 | 239 | 243 | 238 | 204 | 240 |
| tag, build | 33.2 | 33.1 | 31.9 | 25.7 | 2.1 | 31.8 |
| multi avg 3 (2.4M rows), build | 95.9 | 90.9 | 91.2 | 78.8 | 6.8 | 39.4 |
| multi avg 10 (10M rows), scan / build | 301 / 372 | 296 / 363 | 294 / 378 | 247 / 315 | 1 / 15 | 43 / 60 |
| weighted avg 8 (4.8M rows), build | 255 | 248 | 255 | 227 | 15 | 43 |
| **all 20 columns** | **1737** | **1663** | **1710** | **1526** | **625** | **1110** |
| Python, number (`reader.load_column` shape) | 272 | 245 | 246 | 240 | 1 (numpy) | 264 |
| Python, multi avg 10 | 2065 | 2044 | 2059 | 2028 | 5 (numpy) | 689 |

Unique text is interning, not storage: 36 ms of SQLite, then ~200 ms building the dictionary in
every layout. The Python gap between generic and pertype on numbers is the `typeof()` filter of
`_VALID_SQL`. Without it, generic loads in 260 ms instead of 277 ms.

### Filter / sort / group (ms)

SQL in `data.db`, against the engine on columns already loaded (what the front and the Rust engine
do):

| | generic | pertype | perprop | tagblob | engine, in memory |
|---|---:|---:|---:|---:|---:|
| number range count | 27 | 27 | 24 | 28 | 0.14 |
| label = x | 23 | 24 | 23 | 24 | 0.11 |
| text LIKE '%7.jpg' | 45 | 45 | 41 | 46 | 2.4 |
| number > x AND label = y | 110 | 29 | 27 | 111 | 2.7 |
| has tag (1018) | 1.3 | 1.3 | 1.1 | blob scan 64 | 2.9 |
| has any of 3 tags | 279 | 276 | 14 | blob scan 69 | 8.1 |
| full sort, number | 410 | 416 | 409 | 403 | 18 |
| full sort, text | 405 | 408 | 402 | 402 | 120 |
| top 100 | 25 | 25 | 19 | 25 | 2.0 |
| group by label | 239 | 245 | 239 | 240 | 1.2 |
| group dates by month | 307 | 328 | 325 | 309 | 1.1 |
| group by tag (1018) | 7611 | 7619 | 160 | blob scan 72 | 12.5 |

The three rows where layouts differ come from the planner or an index, not from the layout. Each
is reproduced in the generic layout:

- AND: the same join with the label range first (`CROSS JOIN`) takes 28 ms.
- Any of 3 tags: without `ANALYZE`, SQLite 3.50 scans the property's primary key range instead
  of the `tag_id` index, which also covers `property_id`. With `INDEXED BY`, it takes 3.5 ms.
- Group by tag: an index on `(property_id, tag_id)` instead of `(tag_id)` gives 208 ms (§5.1).

In-memory engine queries are 10–600× faster than SQL in every layout. SQL speed does not matter
for the front.

### Writes, undo, redo, delta sync (logged, ms unless noted)

| | generic | pertype | typedcols | perprop | chunks | tagblob |
|---|---:|---:|---:|---:|---:|---:|
| import 1M numbers + log, one commit | 1410 | 1396 | 1451 | 1228 | 804 | 1457 |
| its undo / redo | 1351 / 1054 | 1345 / 1039 | 1386 / 1078 | 1251 / 1970 | 431 / 466 | 1379 / 1093 |
| import 1M unique texts + log | 1669 | 1705 | 1728 | 1522 | 1021 | 1730 |
| import 10M multi-tag rows + log | 85197 | 81652 | 82523 | 72762 | 34264 | 1948 |
| its undo / redo | 46843 / 44868 | 46712 / 43448 | 47464 / 44227 | 40203 / 33975 | 4799 / 4988 | 1496 / 1267 |
| log keys of that import | 10.0M | 10.0M | 10.0M | 10.0M | 10.0M | 1.0M |
| small UI commit, median / p95 (µs) | 119 / 173 | 124 / 183 | 122 / 179 | 137 / 206 | 1072 / 7685 | 72 / 95 |
| changes since, after 2000 commits | 8.7 | 5.6 | 8.9 | 4.6 | 320 (13.7M cells decoded) | 6.7 |
| changes since, nothing new (µs) | 2.6 | 9.6 | 2.7 | 99 | 1.6 | 2.6 |
| changes since, one commit (µs) | 3.2 | 10.1 | 3.3 | 100 | 537 | 3.0 |
| queries per catch-up | 3 | 11 | 3 | 24 (one per table) | 2 | 3 |
| label text → tag (800k cells): values / log | 864 / 652 | 774 / 670 | 886 / 662 | 372 / 670 | 52 / 665 | 865 / 663 |
| number → text (1M cells): values / log | 1208 / 930 | 1093 / 937 | 1229 / 937 | 550 / 947 | 153 / 937 | 1218 / 946 |
| purge the values of 10% of the instances | 7843 | 7813 | 8278 | 6042 | 1680 | 2164 |

Tag delete (one tag of 1018, held by 114k cells, 1M): generic 730 ms (owned rows, one log row
and one tombstone for the tag). Tagblob 471 ms: a 96 ms scan of the property's cells, then
114k cell rewrites with one log row each, since the tag is inside a value and no longer owns rows.

### Tag rows: index and page cache (1M, property 1018 alone, 10M rows, values only)

| tag index | 2 MB cache (today) | 256 MB cache | size of the index | group by tag | any of 3 | has tag |
|---|---:|---:|---:|---:|---:|---:|
| `(tag_id)` (today) | 27.2 s | 12.2 s | 156 MB | 7550 ms | 274 ms | 1.4 ms |
| none | 6.7 s | 6.5 s | – | 7549 ms | 272 ms | 160 ms |
| `(property_id, tag_id)` | 27.2 s | 12.7 s | 156 MB | 208 ms | 270 ms | 1.2 ms |

Three quarters of a tag import goes into the `tag_id` index, whose inserts land at random pages
while the 2 MB cache holds almost none of them. Table 182 MB, `sequence` index 171 MB.

---

## 3. Why per-type tables give nothing

- **Same bytes.** A SQLite record stores a serial type per value: 0 / 1 / 8 / 9 for NULL,
  integers and the constants 0 and 1, 1–6 for integer widths, 7 for REAL, then TEXT and BLOB
  lengths. An `ANY` column keeps a value's own type, so a date is the same 6-byte integer
  whatever the column declares. `REAL` affinity stores whole floats as integers. That changes
  nothing for numbers here: an integer number is already stored as INTEGER in `ANY`. The key
  `(property_id, row_id)` and `sequence` are the same in every table. Measured: −1% size
  (pertype), +2% (typedcols: two NULL header bytes per row).
- **Same scan.** A column is one contiguous key range in either layout (01 §2). Splitting tables
  only changes which B-tree holds the range, and the range is the same length: scans are within
  ±5% (30.4 against 30.5 ms for 1M numbers). The per-cell type `match` on `ValueRef` in Rust costs
  nothing next to stepping SQLite. The 6–7 ms between scan and build is the slot write.
- **The real costs are elsewhere.** Strings cost interning (~200 ms per 1M distinct values in
  every layout). Tags cost one row per tag (§5). Neither depends on separating types.
- **What `STRICT` typed columns would add.** SQLite would refuse a wrongly typed write from an
  outside writer, and readers could drop the lenient type checks. Today writer rule 9 (01 §7)
  checks every value, and the reader's check is free in Rust (a `match`) and 6% in Python (the
  `typeof()` filter, which can move into the decode if ever needed). Not worth 24 more tables.

## 4. What per-type tables would cost (Python today, Rust later)

Measured on the code in `layout3/`:

- **Tables and table ids.** 8 scalar dtypes + 2 tag kinds × 3 levels (instance, file,
  subimage) = 30 value tables instead of 6, each with its `sequence` index. Either each gets a
  table id (`entity_log`, `tombstones`, `OWNS`, `ROW_OWNER`, `TABLE_LEVEL`, all file-format
  constants in `table_ids.py`), or the log keeps logical ids 1/2/6 and every reader of the log
  routes by the property's current dtype.
- **Routing.** Today one function, `table_ids.value_table_id(mode, dtype, level)`, picks the table.
  It splits only value against tag-row tables. The ~19 SQL sites that use `TABLES[...].table`
  (writer 19, resolver 10, reader 9, replay 2, migration 1) keep working through it. The 7
  loops over every value table would go from 2 tables per level to 10: `_rows_gone`,
  `_rows_back` and `_properties_changed` in the resolver, compaction, the reader's
  `changes_since`, purge (exclusion-design §4.2 step 4), `migrate_check`. So would the `OWNS`
  cascade: 6 entries for a property, 6 for a tag (its tag rows and its `tag` cells, by
  `value = ?`).
- **dtype changes.** Today a dtype change inside one table is an in-place `UPDATE`, logged op 2
  per cell, and resolves like any edit. Only `tag` ↔ `multi_tags` crosses tables, and the
  resolver handles it with the "kind changed → re-resolve every row of the property" cascade
  (`_properties_changed`, `kind_matches`). Per type, *every* conversion crosses tables, so that
  cascade applies to every dtype pair, on every undo and redo of the conversion. Time is not the
  issue (label → tag: 774 against 864 ms, and the identical log part, 0.65 s, dominates). The
  cost is that every conversion becomes the rare, most complex resolver path.
- **New dtypes.** Generic: a codec entry and a `_VALID_SQL` line, no DDL, no `user_version`
  bump. Per type: new tables at three levels, a new layout version, an upgrade step, and the
  plugin API and migrator (`migration/writers/data_db.py`) taught where to write.
- **Delta sync.** 11 queries per catch-up instead of 3. 10 µs against 3 µs per poll: harmless
  but strictly worse.
- **Migration of existing files.** A full copy of every value (about the import time, 7 s for
  the scalars at 1M), plus a log rewrite if the table ids change.
- **Rust backend.** The engine wants a typed slice per column (05 §3.6). It gets one from either
  layout, because the decode is a `match` per cell. Per-type tables give the Rust store nothing
  it can measure.

## 5. Where the cost really is: multi-tag rows

At 1M, 4 tag properties are 17.3M rows. Each row costs the table (22 B), the `sequence` index
(same size) and the `tag_id` index (16 B per row), plus one `entity_log` row and its
`entity_log_commit` and `entity_log_tag` entries when logged. The avg-10 property alone takes 29 s
to import without log and 85 s with it, and 47 s to undo. Per logged tag row that is 5.8 µs at 2M
rows (200k instances) and 8.5 µs at 10M. The values-only import also grows faster than the row
count: 4.5 s for 2M rows, 29.3 s for 10M. The history bench of 01 §5 measured 1.2 µs per row
(2.5M tag rows in 3.0 s). It should be re-measured at 10M tag rows, with the indexes and cache
of 01 §3, before its numbers serve as targets.

### 5.1 Inside the current layout (recommended, small)

1. **A larger page cache for imports and for the backend.** `PRAGMA cache_size = -262144` (256 MB)
   on the writing connection makes a 10M-tag-row import 2.2× faster (27.2 → 12.2 s). Review R17
   already notes the 2 MB default. It costs memory only while pages are dirty or hot, and the
   page cache, unlike mmap, is what absorbs random index inserts.
2. **Tag index on `(property_id, tag_id)` instead of `(tag_id)`.** Same size, same import cost,
   same "has tag" lookup. A per-property `GROUP BY tag_id` (tag counts, set members) drops from
   7.6 s to 0.2 s. A tag delete or undelete must then name the properties: a tag's list gives its
   properties (`tag_list_id`), so `property_id IN (…) AND tag_id = ?` replaces `tag_id = ?`. The
   same applies to `entity_log_tag` if tag undelete ever needs it. To do with the layout 7 change
   of exclusion-design §3.2, so as not to add a separate version bump.

Optionally, run `ANALYZE` once per project (or ship a `sqlite_stat1`) so that SQLite picks the
tag index for `tag_id IN (…)`, which takes 3.5 ms instead of 279 ms. That matters only for
plugin or script SQL, since the engine never asks SQLite to filter.

### 5.2 Packed tag cells (open question, not decided)

One row per (property, entity) whose value holds the tag ids (and weights) of the cell. Measured
at 1M against today's rows:

| | today | packed cells |
|---|---:|---:|
| value bytes (whole value storage) | 1503 MB | 714 MB |
| `entity_log` after the three logged imports (1M + 1M + 10M tag rows) | 757 MB, 12.0M rows | 194 MB, 3.0M rows |
| import of the 4 tag properties | 48.6 s | 2.1 s |
| logged 10M-tag import / undo / redo | 85 / 47 / 45 s | 1.9 / 1.5 / 1.3 s |
| column load, avg 10 tags (Rust / Python) | 372 / 2065 ms | 60 / 689 ms |
| all 20 columns, Rust | 1737 ms | 1110 ms |
| small UI commit, median | 119 µs | 72 µs |
| tag delete, 114k cells | 730 ms | 471 ms |
| "has tag" in SQL | 1.3 ms (index) | needs a scan and a decode (64 ms in Rust), no plain SQL |

What it breaks or changes, and why it is not recommended without a design pass:

- **Undo granularity.** The log entity becomes the cell, and the logged value becomes the whole
  cell. Out-of-order undo per author (`data-db-versioning-rewrite`) then misbehaves. If A adds
  tag X to a cell and B later adds tag Y to the same cell, undoing A resolves the cell to B's
  logged value, which still holds X: A's undo does nothing. Logging deltas (tags added and
  removed) would fix that, but the resolver would then fold ops in order instead of taking "the
  newest active row wins", which breaks the one-resolver rule of 01 §7. Keeping per-tag log rows
  with packed storage keeps the semantics but also keeps most of the import and undo cost (the
  log was ~2/3 of the 85 s).
- **Tags no longer own rows.** A tag delete must rewrite every cell holding the tag (measured:
  cheaper than today, 471 against 730 ms), unless reads drop dead tag ids lazily. Lazy drops make
  delete and undelete O(1), and review R2 (tag cascade O(tags × cells)) goes away. The price is
  that outside readers see dead ids until compaction rewrites the cells.
- **SQL readability.** `u32` blobs need a decoding function. A JSON array (`[12,45]`, readable
  with `json_each`) is the readable variant: larger and slower to decode. Not measured.
- **Sets.** `reader.set_members` (`tag_id IN …` over the set property) becomes a scan of the
  set property's cells. Sets are small (10% fill here), but they are also the one tag property
  the backend queries in SQL.

If tag-heavy projects (plugin auto-tagging, 10+ tags per image) become the main use, this is
the one layout change worth its own note. It should be settled before the Rust store copies the
row-per-tag shape (datadb-review "Notes for the Rust port").

## 6. The other variants, briefly

- **Per-property tables.** The 20% size gain and 15–20% scan gain come from removing
  `property_id` from every key (2–3 bytes per row) and from rowid scalar tables. Typing plays no
  part. Paid with:
  - `CREATE TABLE` / `DROP TABLE` per property, inside undo, redo and compaction.
  - A catch-up cost linear in the number of properties: 100 µs at 20 properties, 24 queries,
    about 1 ms per poll at 200 properties.
  - Table names that outside readers and plugins must derive from ids.
  - A trap found while benchmarking: the per-property tag table's `tag_id` index covers
    `(tag_id, instance_id)`, so SQLite scans it for a full read and returns rows in tag order.
    The CSR build then silently made wrong cells until `ORDER BY instance_id, tag_id` was added.

  At 1M, the gain is 6 ms per scalar column load. Not worth it.
- **Columnar chunks.** The ceiling: 1 ms numeric loads, 625 ms for all 20 columns (dominated by
  text interning), 4.3× smaller value storage. 01 §6 rejected the column cache for the same
  opacity reasons. As primary storage it is also slow to write: a one-cell edit rewrites a 32 KB
  chunk, at 1.07 ms median and 7.7 ms p95 against 0.12 / 0.17 ms. Delta sync of one commit takes
  0.54 ms against 3 µs, and 2000 commits mean 13.7M cells decoded. Not for `data.db`.
- **Typed columns.** Strictly worse than generic: +2% size, the `NULL` columns to keep in step,
  no speed-up.

---

## Appendix: reproduce

Scratchpad
`/private/tmp/claude-501/-Users-david-Panoptic/c224eda8-1cef-4203-b1be-906564d20c89/scratchpad/proptypes/`
(it can be wiped: copy it to keep it):

- `bench/` — the Rust bench (`src/data.rs` data, `src/layout.rs` the six layouts, `src/chunk.rs`,
  `src/col.rs` engine columns, `src/main.rs` phases). `cargo build --release --offline`, then
  `target/release/ptbench <layout> <N> <db> [build,load,queries,importlog,small,convert,purge]`.
  `target2/` holds the build with the two later phases: `ptbench tagexp <N> <dir>` and
  `ptbench <generic|tagblob> <N> <db> tagdel`.
- `pyload.py` — the Python loads. `run.sh N` runs everything for one size into `results/N.tsv`.
- `mk_report.py 200000 1000000` — every table of both sizes, with the cross-layout checksum check.
- `results/` — raw `200000.tsv`, `1000000.tsv`, `tagexp.tsv`, `tagdel.tsv`.

Full run: about 4 min at 200k and 27 min at 1M for the six layouts, about 8 GB of scratch disk at
1M (deleted after each layout).
