# 01: data.db layout

Status 2026-11-16: specification, reviewed. 2026-12-10: layout 5, subimages, sets and weighted tags replace boxes. 2026-12-11: images become files, files become paths. This note defines the `data.db` file. §3 is the
full schema and the one source of truth for tables and columns, §4 the encoding of each property
type, §7 the rules every reader and writer follows. Notes [03-elements.md](03-elements.md)
(files, paths, instances) and [04-moves-and-deletions.md](04-moves-and-deletions.md) (rescans,
missing paths) describe the model and the behaviour, and refer here for tables and columns. The
other database files are in [02-storage.md](02-storage.md). §8 lists the open questions, each
with its context, the options and a proposed answer. Until a question is closed, the schema
follows the proposed answer only where §8 says so.

In this note, **must** marks a requirement on the system. A sentence without it is a
description or a reason.

Builds on [06-collection-manager.md](06-collection-manager.md) §5.1. Numbers come from the
`bench/collection` load bench (`results/load/report-1000000.md`), from a copy of its 1M
`data.db` rebuilt in the value layout below (timed with the `sqlite3` CLI, warm cache, median
of 5), and from the real project `~/panoptic-projects/express` (150k files, 457 MB `data.db`).

Diagrams of §3 for [drawDB](https://github.com/drawdb-io/drawdb) are in [sql/](sql/):
`data-db-drawdb.json` (laid out, *Import diagram*) and `data-db-drawdb.sql` (plain SQL with
foreign keys, *Import from SQL*). They are drawings only and leave out `STRICT`,
`WITHOUT ROWID` and indexes. The SQL file also leaves out the foreign key
`folders.status_scan_id → scans.id`, a cycle its import cannot take; the JSON has it. They are
behind §3: they draw an older subimage design (with namespaces), one image per instance instead
of an ordered list, the old names `images` / `files`, and no sets nor weights. §3 wins where they differ.

Out of scope: migrating existing projects to this layout.

## 1. Scope and requirements

`data.db` holds the annotated data of a project: files, paths, instances, subimages, their
property values, and the history of every change. It is a store, not a query engine. The
layout must serve four operations, and is chosen for them, not for ad-hoc queries:

1. **Load a property column.** On open, and when a column is first needed, the engine reads
   every value of one property and builds its typed column (note 05 §3.6). This is the hot read
   path. A column load must be one range read of one B-tree, with no decode per cell.
2. **Write values.** User edits, imports, scans and plugin results, from one cell to a whole
   column in one transaction. Each transaction takes one `sequence`. Writes the user may undo
   are commits and also write `entity_log` rows (§7).
3. **Read changes since a `sequence`.** The engine, once behind (after its own write, a plugin's
   or a script's), reads the values, deletes and schema changes newer than its sequence, without
   reloading whole columns. The cost must scale with the number of changes, not with the size
   of the tables. The engine is the only reader of changes: plugins read the data as it is when
   they run (note 09).
4. **Stay readable from outside.** Plugins read and write `data.db` directly through the Python
   plugin API (note 09). Scripts read it with plain SQL. Every value must be in a typed column
   of a table documented here: no opaque blobs, no state that only the app can decode, no
   derived copy that a direct write would leave stale. The few JSON columns
   (`tags.parents`, `file_sources.excludes` and `metadata`, `entity_log.changes`) must stay
   readable with SQLite's `json_each` / `json_extract`.

Platform requirements:

- **SQLite 3.37 or later**, for `STRICT` tables (`RETURNING`, used in §7, needs 3.35). The
  backend and the plugin API must check `sqlite_version()` when they open `data.db` and refuse
  an older library with a clear error.
- **Layout version.** `PRAGMA user_version` holds the layout version, 6 for the layout of this
  note. Version 3 had one image per instance (`instances.image_id`, `instances.file_id`);
  version 4 has an ordered list (`instance_images`). Version 5 replaces version 4's boxes and
  box sets with subimages, and adds sets and `weighted_multi_tags`. Version 6 is version 5 with
  images renamed to files (with `kind`) and files to paths (§3 notes, files): `file_paths`,
  `instance_files`, `file_values`, `file_tag_values`, property mode `file`, set key
  `file_sets`, and the same names in the log fields. The backend renames a version 5 file in
  place when it opens it (not on a read-only connection); version 5 code refuses a version 6
  file. The backend and the plugin API must refuse a `data.db` with another version. A
  `data.db` with version 0 and no tables is new and gets created.

## 2. Performance points

What each operation of §1 costs, and how the layout handles it. Numbers are at 1M instances
from `bench/collection`.

### Column load

The cost is the bytes read from disk plus the work per row. A cold open (file not in the OS
cache) costs about twice a warm one: 1.60 s against 782 ms for the 7 bench columns
(`results/cache/report-1000000.md`).

- **Read only the property's rows, in one pass.** The key starts with `property_id`, so one
  column is one contiguous range of one B-tree. Value tables are `WITHOUT ROWID`: the row is
  stored in the key's B-tree, so a load is one sequential read, with no second lookup per row
  into a rowid table.
- **No decode per cell.** Values are stored as native SQLite types that map straight to the
  engine's column (§4): numbers as INTEGER / REAL, dates as unix ms INTEGER, checkboxes as
  0 / 1, text as raw UTF-8. No JSON text to unquote, no ISO date to parse (a parsed date
  column loads in 129 ms against 85 ms for a number column).
- **Small rows.** The disk read scales with table size, so every row byte counts on a cold
  open. Files are referred to by an integer `file_id` into `files`, not by the
  40-character hex sha1 string of today's format. That also removes today's sha1 interning,
  which is most of the identity load (276 ms).
- **Live rows only.** Deleted values are removed from the value tables (their record goes to
  `tombstones`), so a load reads no dead rows and filters nothing. Measured by
  `bench/collection` (`results/tomb/report-1000000.md`): with half the cells deleted, a column
  loads in 18 ms from a table with a separate tombstone table, against 47 ms with tombstones
  kept inline.

### Writes

The cost is one B-tree update per table and per index, plus the `entity_log` entry.

- **Few indexes.** Each value table has its key and a `sequence` index. Tag tables also have
  a `tag_id` index, used only to delete a tag. No index on a column that every row shares
  (like an `operation` flag), and no index that repeats a primary key.
- **Batches in one transaction.** WAL with `synchronous=NORMAL`: a commit appends to the WAL
  without an fsync per write.
- **History is the largest cost.** `entity_log` and its indexes are 244 MB of the 457 MB of
  express in the old format. The layout of §3 (integer keys, `WITHOUT ROWID`, native values)
  is 2.5× smaller than text keys and writes a 1M-row import 7× faster (§5, history).

### Changes since a sequence

- Every value table and every large structural table (`files`, `file_paths`, `instances`,
  `folders`, `subimages`) has an index on `sequence`, so "what changed since S" is a range
  read. The other tables are small and read whole. `instance_files` is the exception: it is
  part of its instance, so the instance's sequence covers it, and a reader re-reads the lists
  of the changed instances by primary key (§3 notes, instances).
- Deletes are read from `tombstones` (indexed by `sequence`), since a deleted row is gone from
  its table. A reader that syncs after every commit spends 12.7 ms in total over 2000 commits
  with the tombstone table, 49 ms with inline tombstones, and 7.4 s when it reloads the column
  after each delete (`results/tomb/report-1000000.md`).
- The engine is the only reader of changes, and it loads in full when the project opens. So
  tombstones are only needed while the backend runs: they are deleted at project open, and,
  while the backend runs, below the store's sequence (note 00 §5.2).

### Outside access

Not a speed cost, but it limits the options above. Tables are `STRICT` with typed columns, and
every speed-up must keep the data readable with plain SQL and writable by the plugin API.
Derived copies that a direct write would leave stale are out, which is why the column cache in
§6 is rejected.

## 3. Schema

### File settings

Set once, when the backend creates `data.db`, before the first table:

```sql
PRAGMA page_size = 8192;      -- only takes effect before the first table (or with VACUUM)
PRAGMA journal_mode = WAL;    -- stored in data.db: every later connection is in WAL mode
PRAGMA user_version = 6;      -- the layout version (§1)
```

Set by every connection, the backend's and the plugin API's, since SQLite does not store them:

```sql
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;   -- ms; a writer waits for the lock instead of failing (§7 rule 6)
PRAGMA mmap_size = 1073741824;
PRAGMA temp_store = MEMORY;
```

`foreign_keys` stays off: the schema declares no foreign keys. The `→ table.id` comments name
the references, and the writers keep them true by the rules of §7 (owned rows, deletes).

### Tables

```sql
-- Identity: file (content), path (location), instance (sample). Note 03.
-- AUTOINCREMENT on every table whose ids other rows or the engine refer to: an id is never
-- reused, so it can be the engine slot (note 05 §2) and an undo can re-insert a row with its
-- old id.

CREATE TABLE files (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,              -- 1 image. Other content types are appended later
  hash BLOB NOT NULL UNIQUE,          -- first byte names the hash algorithm, then the digest
  size INTEGER NOT NULL,              -- bytes
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX files_seq ON files(sequence);

CREATE TABLE file_paths (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL,         -- → folders.id
  file_id  INTEGER NOT NULL,         -- → files.id
  name  TEXT NOT NULL,
  size  INTEGER NOT NULL,             -- size and mtime as of the last hash
  mtime INTEGER NOT NULL,             -- unix ms
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  status INTEGER NOT NULL,            -- 0 present, 1 missing. The path is also missing when
                                      -- any parent folder is
  status_scan_id INTEGER,             -- → scans.id, the scan or failed read that set the status
  added_scan_id  INTEGER,             -- → scans.id, the scan that found it as new
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX file_paths_location ON file_paths(folder_id, name);   -- the rescan join
CREATE INDEX file_paths_file ON file_paths(file_id);
CREATE INDEX file_paths_added   ON file_paths(added_scan_id);              -- the report's new list
CREATE  INDEX file_paths_missing ON file_paths(folder_id) WHERE status = 1; -- the report's missing list
CREATE INDEX file_paths_seq     ON file_paths(sequence);

CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,           -- the user's id, one key space per project
  sequence INTEGER NOT NULL           -- also stamped when its file list changes
) STRICT;
CREATE INDEX instances_seq ON instances(sequence);

-- The files of an instance, in the order the UI shows them. Owned by the instance: written
-- whole with it and synced through its `sequence` (§3 notes), so no sequence of its own.
-- No rows: the instance was never resolved to a picture.
CREATE TABLE instance_files (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap: the official order
  file_id    INTEGER NOT NULL,       -- → files.id, the truth
  path_id     INTEGER,                -- → file_paths.id, a location hint for this file. NULL: no path
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_files_file ON instance_files(file_id, instance_id);
                                      -- re-pointing on a content change; a file once per instance
CREATE INDEX instance_files_path ON instance_files(path_id) WHERE path_id IS NOT NULL;
                                      -- re-pointing when a path goes

-- Subimages: rectangles of an image file, each an entity with its own id (§3 notes). They take the
-- file properties: their values are in subimage_values / subimage_tag_values. Written through
-- commits, logged, undoable. A project with no subimage has empty subimage tables.
CREATE TABLE subimages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  file_id INTEGER NOT NULL,          -- → files.id, the parent file (kind image). Never changes
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, -- 0..10000, 1/10000 of the EXIF-rotated frame (§3 notes)
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX subimages_file ON subimages(file_id);         -- a file's subimages: overlays, purge
CREATE INDEX subimages_seq   ON subimages(sequence);

-- Locations. A folder stores a name and a parent, not a path: a move or relink is one row.
CREATE TABLE file_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT NOT NULL, name TEXT,
  root_url TEXT NOT NULL,             -- folder paths are relative to it: a relink is one write
  excludes TEXT,                      -- JSON list of relative paths removed from the project
  metadata TEXT,                      -- JSON, read once at open
  sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE folders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- → file_sources.id
  parent INTEGER,                     -- → folders.id. NULL: the source's root folder
  name TEXT NOT NULL,                 -- '' for the root. Path = root_url + names down from the root
  status INTEGER NOT NULL,            -- 0 present, 1 missing. Its subfolders and paths are missing too
  status_scan_id INTEGER,             -- → scans.id
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX folders_location ON folders(parent, name);
CREATE UNIQUE INDEX folders_root ON folders(source_id) WHERE parent IS NULL;  -- one root per source
CREATE INDEX folders_seq ON folders(sequence);

-- Scan results (note 04). Observed state: sequenced, not in entity_log, never tombstoned.
-- Small: a reader re-reads both whole when one has a row newer than its sequence.
CREATE TABLE scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- → file_sources.id
  folder_id INTEGER,                  -- → folders.id, the scope. NULL: the whole source
  mode INTEGER NOT NULL,              -- 0 rescan folders, 1 rescan files, 2 failed read
  started_at INTEGER NOT NULL,        -- unix ms
  finished_at INTEGER,                -- unix ms. NULL: running or interrupted
  new_count INTEGER, missing_count INTEGER, changed_count INTEGER, back_count INTEGER,
  sequence INTEGER NOT NULL
) STRICT;

-- Changed paths (same location, new hash) waiting for a choice. Rebuilt for its scope by each
-- rescan of files (mode 1), which writes a `scans` row in the same transaction. No AUTOINCREMENT:
-- nothing refers to a pending change by id across rebuilds.
CREATE TABLE pending_changes (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL,           -- → scans.id
  path_id INTEGER NOT NULL,           -- → file_paths.id, already pointing to the new file
  old_file_id INTEGER NOT NULL,      -- → files.id, the file before the change
  decision INTEGER,                   -- NULL open, 0 values follow, 1 new picture
  sequence INTEGER NOT NULL
) STRICT;

-- Schema: small tables, results of entity_log like the values. No `operation` column
-- (deletions go to `tombstones`) and no `commit_id` (the last commit of a row is in entity_log).
CREATE TABLE property_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT,                         -- the property type (§4)
  mode TEXT,                          -- 'file' (files and subimages) or 'instance'
  name TEXT, access TEXT,
  tag_list_id INTEGER,                -- → tag_lists.id, for tag, multi_tags, weighted_multi_tags
  system_key TEXT,                    -- set for a system property (width, height, EXIF, sets…)
  property_group_id INTEGER,          -- → property_groups.id
  sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE tag_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id INTEGER,                    -- → tag_lists.id
  parents TEXT,                       -- JSON array of tag ids
  value TEXT, color INTEGER, sequence INTEGER NOT NULL,
  born INTEGER NOT NULL DEFAULT 0     -- sequence it was created or last came back at (a
                                      -- rename keeps it): its cells are re-sent from there
) STRICT;
-- Dead tags whose hidden rows `vacuum` removed: their rows come back from the log when they do.
CREATE TABLE vacuumed_tags (tag_id INTEGER PRIMARY KEY) STRICT;
-- What the resolver leaves out after an undo or redo (§3 notes, replay order): a folder, file
-- or instance image alive by its own log that hangs on a folder, source or image not shown,
-- and a tag parent link cut by the cycle rule. One row per link, so that the row is resolved
-- again when its owner changes. Not logged: the log and the rules give it back.
CREATE TABLE hidden_links (
  owner_table INTEGER NOT NULL,       -- 12 folder, 13 source, 14 image, 22 tag (the cut parent)
  owner_id    INTEGER NOT NULL,
  table_id    INTEGER NOT NULL,       -- 10 instance, 11 file, 12 folder, 22 tag
  id          INTEGER NOT NULL,
  PRIMARY KEY (owner_table, owner_id, table_id, id)
) STRICT, WITHOUT ROWID;
CREATE INDEX hidden_links_row ON hidden_links(table_id, id);

-- History (§7, and §6 for the entity_log options) and the sequence counter.
-- Row 0 is the baseline (§7 rule 11): inserted when data.db is created, with source
-- 'baseline', active 1, redoable 0, undoable 0, author NULL. The three set properties and
-- their tag lists (§3 notes, sets) are created in the same transaction, logged under commit 0.
CREATE TABLE commits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id INTEGER,                   -- commits undone and redone as one
  source TEXT NOT NULL,               -- who wrote it: ui, import, scan, review, relink, plugin:<name>, or baseline
  timestamp INTEGER NOT NULL,         -- unix ms, UTC
  active INTEGER NOT NULL,            -- 0 once undone
  redoable INTEGER NOT NULL,          -- 1 while an undone commit can be redone; a new commit clears it
  undoable INTEGER NOT NULL,          -- 1; 0 for the baseline and while compaction folds it (§7
                                      -- rule 11); 2 for an open plugin commit (§7 rule 10)
  author TEXT                         -- the user
) STRICT;
CREATE INDEX commits_undo ON commits(author, id) WHERE active = 1 AND undoable = 1;  -- undo's pick
CREATE INDEX commits_redo ON commits(author, id) WHERE active = 0 AND redoable = 1;  -- redo, redo clear

-- One row per entity a commit touched. The entity is (table_id, k1, k2, k3): the table ids
-- and key order of the tombstones (§3, table ids). WITHOUT ROWID: the key is stored once.
CREATE TABLE entity_log (
  table_id  INTEGER NOT NULL,         -- §3, table ids
  k1        INTEGER NOT NULL,
  k2        INTEGER NOT NULL DEFAULT 0,   -- 0: not part of this key (ids start at 1)
  k3        INTEGER NOT NULL DEFAULT 0,   -- tag_id for the tag tables (4, 5, 7), else 0
  commit_id INTEGER NOT NULL,         -- → commits.id
  op        INTEGER NOT NULL,         -- 1 create, 2 update, 3 delete
  value     ANY,                      -- value tables (1, 2, 6): the value as in *_values.
                                      -- tag tables (4, 5, 7): the weight, NULL for multi_tags.
                                      -- NULL for a delete and for every other table
  changes   TEXT,                     -- other entities: JSON object of the fields set.
                                      -- NULL for values, tags and deletes
  PRIMARY KEY (table_id, k1, k2, k3, commit_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX entity_log_commit ON entity_log(commit_id);              -- a commit's rows: undo
CREATE INDEX entity_log_tag    ON entity_log(k3) WHERE k3 > 0;        -- a tag's rows: tag undelete
CREATE INDEX entity_log_hash   ON entity_log(json_extract(changes, '$.hash'))
  WHERE table_id = 14;                                                 -- a purged file by hash: revive

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out (§7)
INSERT INTO sequence (id) VALUES (0);

CREATE TABLE baseline (               -- one row: how far commit 0 reaches (§7 rule 11)
  horizon INTEGER NOT NULL,           -- the last commit folded into commit 0
  pending INTEGER                     -- the horizon of a compaction under way, else NULL
) STRICT;
INSERT INTO baseline (horizon, pending) VALUES (0, NULL);

-- User values, live rows only, on files, instances and subimages (no user path values,
-- note 03 §6). Property first in the key: one column = one contiguous range of one B-tree.
-- A 'file' property has its file cells in file_* and its subimage cells in subimage_*.
CREATE TABLE file_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  file_id    INTEGER NOT NULL,       -- → files.id
  value       ANY NOT NULL,           -- native INTEGER | REAL | TEXT (§4)
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, file_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX file_values_seq ON file_values(sequence);

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence);

CREATE TABLE subimage_values (
  property_id INTEGER NOT NULL,       -- → properties.id, a 'file' property
  subimage_id INTEGER NOT NULL,       -- → subimages.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, subimage_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX subimage_values_seq ON subimage_values(sequence);

-- multi_tags, weighted_multi_tags and sets: one row per (entity, tag), property first. A `tag`
-- cell holds one tag: it is a plain value (the tag id) in the value tables above (§4).
-- The `tag_id` index serves tag deletes and set members (§3 notes, sets).
CREATE TABLE file_tag_values (
  property_id INTEGER NOT NULL,
  file_id    INTEGER NOT NULL,       -- → files.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0..1 for weighted_multi_tags, NULL for multi_tags
  PRIMARY KEY (property_id, file_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX file_tag_values_tag ON file_tag_values(tag_id);
CREATE INDEX file_tag_values_seq ON file_tag_values(sequence);

CREATE TABLE instance_tag_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  sequence    INTEGER NOT NULL,
  weight      REAL,
  PRIMARY KEY (property_id, instance_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_tag_values_tag ON instance_tag_values(tag_id);
CREATE INDEX instance_tag_values_seq ON instance_tag_values(sequence);

CREATE TABLE subimage_tag_values (
  property_id INTEGER NOT NULL,
  subimage_id INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  sequence    INTEGER NOT NULL,
  weight      REAL,
  PRIMARY KEY (property_id, subimage_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX subimage_tag_values_tag ON subimage_tag_values(tag_id);
CREATE INDEX subimage_tag_values_seq ON subimage_tag_values(sequence);

-- Deletions, for delta sync only. `table_id` names the source table and k1..k3 hold its key
-- (ids and key order in §3, table ids). A key can appear more than once (deleted, set again,
-- deleted again), so no primary key. Deleted at project open and below the store's
-- sequence (§2).
CREATE TABLE tombstones (
  table_id INTEGER NOT NULL, k1 INTEGER NOT NULL,
  k2 INTEGER NOT NULL DEFAULT 0, k3 INTEGER NOT NULL DEFAULT 0,   -- 0: not part of the key
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX tombstones_seq ON tombstones(sequence);
```

### Notes on the schema

- **Files.** A file is one content, identified by its hash: the entity that carries values,
  subimages and vectors. `kind` names the content type: 1 image, the only one for now; a later
  type (video, audio, document) is appended, never renumbered. Width, height, format and EXIF
  are system values of image files in `file_values` (with a
  `system_key` property), not columns of `files` or `file_paths`. `hash` is binary: scripts read
  it with `hex(hash)`.
- **Paths.** A file can sit at several paths (copies), one `file_paths` row each. A missing path keeps its row: it holds the link to the file, the last path for
  *Relink…*, and the id that selections and instance hints use. A path is missing when its own
  `status` is 1 or when any parent folder's is. A missing folder is one row write, not one per
  path.
- **Folders.** Each source has exactly one root folder (`parent` NULL, `name` `''`), enforced by
  `folders_root`. `folders_location` cannot enforce it, since SQLite treats NULL parents as
  distinct.
- **Names.** In a `local` source, the name of a folder below the root and of a file is one
  step of a disk path: the writer refuses `''`, `.`, `..`, and a name holding `/` or NUL (a
  backslash is a legal file name character on macOS and Linux). An IIIF source names its files
  by URL, so its names are not checked.
- **Instances.** An instance holds an ordered list of files, one `instance_files` row each.
  `position` is the official order, the one the UI shows the files in: readers must sort by
  it, and writers must keep it, from 0 with no gap. The engine loads the instance → files map
  in one scan of `instance_files` in key order, which yields each instance's files already
  in order (a CSR, note 05). A file appears at most once in one instance
  (`instance_files_file`), and in any number of instances.
  - `path_id` is a hint per file, the path the file was resolved from, and is not followed
    to find the file. A file whose path is gone stays in the list.
  - **The list is part of the instance.** It is one logged field of the instance entity
    (`files`, §3, history), written whole: a write that adds, removes, reorders or re-points
    any file of an instance deletes the instance's `instance_files` rows and inserts the new
    list, in the same transaction, and stamps the `instances` row with its sequence. A reader
    that sees an `instances` row newer than its sequence re-reads that instance's whole list,
    one range of the primary key. Lists are short, so rewriting one costs little, and no
    position needs a tombstone of its own.
  - **Re-pointing** (a content change accepted with *values follow*, note 04): the row of the
    old file takes the new file at the same position. If the instance already holds the new
    file, the old row is removed and the positions after it move up by one.
- **Coordinates.** Subimages store coordinates as integers in
  1/10000 units of the frame shown on screen (after EXIF rotation): 0 is the left or top edge,
  10000 the right or bottom edge. Scripts read `x0 / 10000.0`. A writer that starts from
  pixels or floats rounds once, to the nearest integer; after that, every value is exact on
  every platform and language, with no rounding rule to share. A coordinate outside 0..10000,
  or a rectangle with `x0 > x1` or `y0 > y1`, is refused. The precision is 1 pixel on a
  10,000 px image.
- **Subimages.** A subimage is a rectangle of an image file that is an entity of its own: it has an
  id, values, tags, sets and vectors. A detector's faces or objects, an annotation import's
  regions and a hand-drawn crop are all subimages.
  - **Identity is the id.** Nothing is unique on coordinates: two runs that find the same
    rectangle write two subimages, each with its own values and vectors. The runs are told
    apart by their sets (below) or by the properties they write.
  - **Not editable for now.** A subimage's `file_id` and coordinates are set at creation and a
    writer refuses to change them: a new rectangle is a new subimage. Later, adjusting a
    rectangle (a more precise box) is an update of the same row, `op` 2 with the new
    coordinates in `changes`, with no format change: its values stay, since they are keyed by
    id, and its vectors are deleted, since they describe the old pixels.
  - **Properties.** Subimages take the file properties: every property of mode `file`
    applies to files and to subimages, with one definition (name, type, tag list, group). Its
    file cells are in `file_values` / `file_tag_values`, its subimage cells in
    `subimage_values` / `subimage_tag_values`. The two are separate cells: a value set on a
    subimage is not a value of its file, and the reverse. File system properties (width,
    height, format, EXIF) take file cells only.
  - **Detections** are written as values: a detector creates subimages and sets a
    `weighted_multi_tags` property on them (class and confidence, below), and puts them in a set
    of its run.
  - Subimages hang off the file, not the path or the instance: copies of a photo share them,
    and a move does not touch them. Subimage ids are their own id space. Instances point to
    files only; an instance reaches subimages through its files.
  - No thumbnails are stored for subimages. The front crops the file's thumbnail, and a large
    preview crops the original on demand. Vectors live in `media.db`, keyed by subimage id
    (note 02 §2).
  - File-side totals over subimages (count, union of their tags per property) are derived
    columns in the engine, never copied into file values: a tag set on the file and a tag
    reached through one of its faces stay distinct.
  - Creating or deleting a subimage is a commit, logged in `entity_log` (table id 8, keyed by
    `file_id` then `id`), and so are subimage values (6, 7). A detector run and a delete can
    be undone.
  - On a content change, subimages stay on the old file (note 04 §5.3). Purging a file
    deletes its subimages (§3, deletes).
- **Weighted tags.** `weighted_multi_tags` is `multi_tags` with a weight per tag: a cell is a
  list of (tag, weight), the weight a REAL in 0..1 (a confidence, a score). It is stored in the
  tag tables, one row per (cell, tag) with `weight` set; `multi_tags` rows have `weight` NULL.
  A writer refuses a weight outside 0..1, a NaN, or a missing weight on a weighted property,
  and a weight on a `multi_tags` property. The weight is logged in `entity_log.value`: `op` 1
  adds the row with its weight, `op` 2 changes the weight, `op` 3 removes the row. Changing a
  property from `multi_tags` to `weighted_multi_tags` sets weight 1.0 on each of its rows, and
  the reverse drops the weights, in the commit that changes the dtype.
- **Sets.** A set is a fixed classification of entities, one family per kind: instance sets,
  file sets, subimage sets. An entity is in zero to all sets of its kind. Sets split a corpus
  into parts to work on (a tab opens on some sets only, note 06 §3), keep a saved selection as
  a collection to study, and act as namespaces for the tools that create subimages (one set
  per run). A user `multi_tags` property could hold the same rows, but sets exist in every
  project, cannot be deleted by mistake, need no choice of a "main" property for scoped loads,
  are indexed, and form a tree.
  - Each family is one system property of dtype `multi_tags` with its own tag list: a set is a
    tag of that list, and membership is a tag row (`weight` NULL). `system_key` is
    `instance_sets` (mode `instance`), `file_sets` (mode `file`, file cells only) or
    `subimage_sets` (mode `file`, subimage cells only).
  - The three properties and their tag lists are created with `data.db`, under commit 0, with
    their `entity_log` rows, at fixed reserved ids (§3 notes, reserved system ids): properties
    and tag lists 1 (instance sets), 2 (file sets), 3 (subimage sets). A writer refuses to
    delete or change them. The sets themselves are tags: created, renamed and deleted like any
    tag, undoably. Deleting a set removes its memberships (tags own their rows, §3, table ids).
  - **One parent at most.** Sets form a tree: a set's `parents` holds zero or one set of the
    same list. A writer refuses a second parent, a parent from another list, and a cycle; a
    cycle an undo or redo closes follows the cycle rule (§3 notes, replay order). A
    set includes the members of its sub-sets wherever a set is selected (tab scope, members
    read), as a parent tag includes its children in a filter.
  - **Members of a set** are one covering range of the tag table's `tag_id` index:
    `WHERE tag_id = ? AND property_id = ?`. A scratch check (Python `sqlite3`, 1M files,
    2026-12-10) read 10k members in 1.3 ms. Loading a column for the members only (a join from
    the index into the value table) took 5.5 ms at 1% of the rows, 101 ms at 30% and 295 ms at
    90%, against 183 ms for the whole column: it pays below about half the rows. This check
    must be added to `bench/collection` before note 05 relies on it (note 05 §10, views over a
    set).
- **History.** `entity_log` is the one record of which commit changed what: one row per entity
  a commit touched, with `op` and the changed fields. Result tables (every table with a
  `sequence` column except the observed state below) are its replay over active commits and
  carry no `commit_id`. A commit's changes are `WHERE commit_id = ?` (index
  `entity_log_commit`, which also covers the keys alone). An entity's commits are a range of
  the primary key, and its last one is the first active row in descending order. The logged
  entities, keyed with the table ids and key order of the tombstones:

  | entity | `table_id` | `k1`, `k2`, `k3` | logged in |
  |---|---:|---|---|
  | value | 1, 2, 6 | `property_id`, row id | `value`, native, as stored in the value table |
  | subimage | 8 | `file_id`, `id` | `changes`: the coordinates `x0`, `y0`, `x1`, `y1` |
  | tag row (`multi_tags`, `weighted_multi_tags`, sets) | 4, 5, 7 | `property_id`, row id, `tag_id` | `value`: the weight, NULL for `multi_tags`. `op` 1 adds the row, 2 changes the weight, 3 removes it |
  | instance | 10 | `id` | `changes`: `key`, and `files`, the whole list in order as `[file_id, path_id]` pairs (`path_id` `null` when none) |
  | path | 11 | `id` | `changes`: `folder_id`, `file_id`, `name` |
  | folder | 12 | `id` | `changes`: `source_id`, `parent`, `name` |
  | file source | 13 | `id` | `changes`: `dtype`, `name`, `root_url`, `excludes`, `metadata` |
  | file (purges only) | 14 | `id` | `changes`: `kind`, `hash` (hex), `size`. `op` 3 for a purge, `op` 1 when a scan brings a purged picture back |
  | property, property group, tag, tag list | 20–23 | `id` | `changes`: every column but `sequence` |

  Unused key parts are 0, never NULL. A value row stores its value natively in `value`, not
  as JSON: values are 99% of the log, so this keeps the table small and makes an owner range
  read as fast as a column load (§5). `changes` is a JSON object only for the few multi-field
  entities. Compaction folds old commits into commit 0, the baseline (§7 rule 11).
- **Files are logged only when purged.** `files` rows are content: created by scans, never
  changed, deleted only by a purge. Their creation is not logged, so undoing a scan leaves its
  new file rows, which are orphans until purged. A purge is logged (table id 14, `op` 3) with
  the file's `kind`, `hash` and `size`, so its undo can re-insert the row. A file with log rows is
  dead when its last active row is `op` 3. Observed state is not logged (below).
- **Ids.** Id 0 is never used, so the engine can use 0 for "none" at every level (note 05 §2).
  The one exception is `commits` row 0, the baseline, inserted once with `data.db`.
  Every id comes from the table's `AUTOINCREMENT` counter, except the reserved system ids below.
  A writer never picks an id: every create names its id, reserved in advance (§7 rule 4; the
  allocation routes of note 08 §2) or chosen by the caller (a CSV row's id).
- **Reserved system ids.** Ids 1–1000 of `properties` and of `tag_lists` are reserved for
  system rows: the set properties and their tag lists, and the system properties (width,
  height, format…). Their ids are fixed by one constant table in the code, part of the format:
  never renumbered or reused. `data.db` is created with `sqlite_sequence` at 1000 for both
  tables, so user rows get ids from 1001. System rows are written when `data.db` is created, under
  commit 0; a later version that adds a system row inserts it at project open, also under
  commit 0. A writer refuses to create, change or delete a row with a reserved id through a
  commit, so "delete every user property" (a project cleanup) is `id > 1000` and cannot reach
  a system row. Only the code writes `data.db` (§7); plain SQL is for reading.
- **Observed and decided state.** `file_paths.status`, `file_paths.size`, `file_paths.mtime`,
  `folders.status`, the `*_scan_id` columns, `scans` and `pending_changes` are written by scans
  and failed reads. They take a `sequence` like any write, so the engine sees them, but they
  have no `entity_log` entry and an undo never restores them (note 04 §6.3). Everything else is
  written through commits.
- **Deletes.** A deleted row takes the rows it owns with it (§3, table ids). Every delete is
  undoable: values, properties, property groups, tags, tag lists, subimages,
  instances, paths (*Remove missing*, note 04 §6.2), folders, file sources and files (purge,
  note 04 §6.6). No writer erases data: rows and their history leave `data.db` only through
  compaction (§7 rule 11).
  - **A delete is a commit.** It logs the deleted row only, not the rows it owns. Undo
    re-inserts the row with its old id and re-resolves the rows it owns from `entity_log`,
    whose rows from the commits that wrote them are still active: an undone instance delete
    brings back its values, an undone purge the file's values and subimages. Deleting a
    property logs one property row, whatever its number of values. One user action is one
    commit, so one undo step: a request that deletes instances and properties together
    (`/commit/delete`, a `DeleteCommit`) writes them in one commit (`Writer.remove` takes
    the action's other writes).
  - **Folders and file sources are deleted per row.** A folder delete logs and tombstones each
    of its subfolders and paths (§8, deleting a folder); a file source delete does the same for
    its folders, in the same commit. *Delete folder / files* also deletes, in the same commit,
    the instances whose every file entry has its `path_id` among those paths, and purges the
    files left with no path and no instance, so one undo brings everything back. An instance
    with a file entry elsewhere stays whole: it keeps its files, and the entries of the
    deleted paths keep a hint to a deleted path.
  - **Purges.** A purge is refused while a path alive after the commit points to the file, or
    an instance alive after the commit holds it in its list. Its log row carries the file's `kind`, `hash` and `size` (§3, history). The file's
    thumbnails and vectors in `media.db` stay until *erase deleted* erases the purged file
    (§7 rule 11), so an undone purge, or a scan of the same picture, finds them. A scan that finds a purged picture again (same hash) brings
    the purged file back under its old id, with an `op` 1 row carrying its `hash` and `size`,
    so its values and subimages come back too.
  - **References.** A path must point to an alive file, and every file in an instance's
    list must be alive: a commit whose result breaks this is refused; an undo or redo leaves
    the path or the list entry out instead (replay order, below). A
    `path_id` in an instance's list is a hint and may point to a deleted path, or to one that
    compaction removed.
    A property's `property_group_id` and a tag's `parents` may also name a deleted row: the
    row keeps the id, readers hide it (the group reads as NULL, a dead parent is left out),
    and the undo of the delete brings the link back. The delta re-sends the rows that name a
    group or tag that came back. A write may keep such a reference, never set a new one.
    Undoing the commit that created a row (an import's instances) is an undo like any other.
  - **Dead owners.** While a row is deleted, or not created because the commit that created
    it is undone, re-resolution skips the rows it owns. Undoing an older commit that set a
    value of a deleted property writes nothing. The value comes back with the property, if
    its deletion is undone. A subimage's owner is its file (`file_id`). A subimage value has
    two owners, its property and its subimage, and is skipped while either is dead. A `tag` cell whose resolved tag is dead
    is empty: it does not fall back to an older tag.
  - **Replay order.** An undo or redo is never refused for what other commits built on the
    commits it flips. The result is what the enabled commits give in commit id order, and
    what hangs on something not shown is left out until it shows again:
    - a folder shows when its chain of parents reaches the root of its source through alive
      folders of that source, and the source is alive. Undoing a folder's creation, or its
      source's, hides the folders and paths others added under it; redoing it brings them back
      with every change made to them meanwhile;
    - a path shows when its folder shows and its file is alive;
    - an instance's list leaves out the files that are not alive (a purge redone), and takes
      them back when they are;
    - **folder cycles.** Folder moves undone and redone in another order can leave a cycle. No
      folder of a cycle reaches its root: all of them are hidden, with their subtrees, until a
      flip opens the cycle;
    - **tag cycles.** Tags have no root, so a cycle is cut, by lowest id: the links of a tag
      list are taken by child id, then parent id, and a link is kept unless the links kept
      before it already lead from its parent up to its child. A tree loses nothing; a cycle
      loses the link that closes it. The tag keeps the link in the log; `tags.parents` holds
      the kept ones, and the cut link comes back when the cycle opens. A link's fate depends
      only on its cycle group (the tags on a cycle with it), so a pass works out only the
      groups above the tags it touched and those holding a cut, in one walk up their parents:
      about 3 µs a tag of those groups, 0.2 ms when there is no cycle (measured 2026-12-16,
      lists of 10k and 100k tags; a 100k-tag cycle closes in 0.3 s).

    Each link left out is a `hidden_links` row (owner: the folder, source or file it hangs
    on, or the cut tag parent), so the resolver finds what to bring back when the owner
    returns; it is never logged. A hidden row is not alive for a writer: a write cannot
    change it or add under it. A commit is held to the plain rules: one that would hide a row
    that shows, or cut a tag link, is refused (`ConflictError`). A unique key taken
    meanwhile (an instance key, a folder or path name in its parent, a source's root) still
    refuses the undo or redo: an object that comes back would need to keep its identity
    (decision B, later). Compaction keeps hidden rows as they are: they are alive by their
    own log. A row hidden on an owner that a compaction drops (its creation undone below the
    horizon) or `erase_deleted` erases stays hidden for good, unless a new row takes that id:
    ids come from `reserve_ids`, which never hands one out twice.
  - **Purged files and subimages.** While a file is purged, its subimages and their values
    are skipped (dead owner), including subimages of a commit that is undone at purge time and
    redone later. An undone purge finds the file's subimages as one range of the primary key,
    `table_id = 8 AND k1 = ?` (the file id), then their values as below.
  - **Finding the owned rows in `entity_log`** (undo of a delete):
    - a property is `k1`: one range of the primary key, `table_id = ? AND k1 = ?`, per value
      table;
    - a file, instance or subimage is `k2`: one short range, `table_id = ? AND k1 = ? AND
      k2 = ?`, per property of its mode;
    - a tag in `multi_tags` cells is `k3` (only needed for a vacuumed tag: §3, hidden rows):
      the partial index `entity_log_tag`. The query must
      repeat its condition, `WHERE k3 = ? AND k3 > 0`, or SQLite scans the whole table. The
      condition is `k3 > 0` and not `table_id IN (4, 5, 7)`: they select the same rows, but
      the `IN` form slows every insert, value rows included, by about 0.8 µs (§5);
    - a tag in `tag` cells is a value: one range `table_id = ? AND k1 = ?` per `tag` property
      of its tag list, keeping the rows whose `value` is the tag. It is bounded by those
      properties' sizes, not indexed, and tag deletes are rare;
    - the tags of a tag list are found by reading the `table_id` 22 range and filtering on
      `changes`: the table is small;
    - the subimages of a file are one range, `table_id = 8 AND k1 = ?`. It also holds the
      subimages created by commits that are undone now, which re-resolve to nothing. Their
      values are, per subimage id, one short range `table_id IN (6, 7) AND k1 = ? AND k2 = ?`
      per `file` property, as for any owner;
    - the members of a set are tag rows: a set is found like a tag in `multi_tags` cells.

### Table ids

`table_id` names a table in `tombstones` and in `entity_log`, which store its key in k1..k3 in
the order below, with 0 for an unused part. The values are fixed constants, defined once in
the backend and in the plugin API. They are part of the file format: never renumber or reuse
one, only append. Gaps group the tables by kind. 0 and 3 are unused, so a missing value can't
pass for a real table.

| `table_id` | source table | k1 | k2 | k3 |
|---:|---|---|---|---|
| 1 | `instance_values` | `property_id` | `instance_id` | |
| 2 | `file_values` | `property_id` | `file_id` | |
| 4 | `instance_tag_values` | `property_id` | `instance_id` | `tag_id` |
| 5 | `file_tag_values` | `property_id` | `file_id` | `tag_id` |
| 6 | `subimage_values` | `property_id` | `subimage_id` | |
| 7 | `subimage_tag_values` | `property_id` | `subimage_id` | `tag_id` |
| 8 | `subimages` | `file_id` | `id` | |
| 10 | `instances` | `id` | | |
| 11 | `file_paths` | `id` | | |
| 12 | `folders` | `id` | | |
| 13 | `file_sources` | `id` | | |
| 14 | `files` | `id` | | |
| 20 | `properties` | `id` | | |
| 21 | `property_groups` | `id` | | |
| 22 | `tags` | `id` | | |
| 23 | `tag_lists` | `id` | | |

Not listed: `scans` and `pending_changes` (observed state, re-read whole), `instance_files`
(part of its instance: logged in the instance's row, synced through `instances.sequence`, gone
with the instance's tombstone), `commits`, `entity_log` and `sequence` (not delta-synced). `files` (14) appears in `entity_log` only
for purges (§3, history). 15 is retired: never reuse it. 6, 7 and 8 named box tables in the
layout 4 draft, which no project holds: layout 5 gives them to subimages.

**One rule for owned rows: a row's tombstone stands for every row it owns.** The writer deletes
the owned rows in the same transaction, with no tombstone and no `entity_log` row of their own.
A reader that sees the tombstone drops the owned rows and cells it holds. Ownership is
transitive: a row owned by an owned row goes too.

| owner | owns |
|---|---|
| `files` | its `file_values` and `file_tag_values` rows, its subimages |
| `instances` | its `instance_values` and `instance_tag_values` rows, its `instance_files` rows |
| `subimages` | its `subimage_values` and `subimage_tag_values` rows |
| `properties` | its value and tag rows, in the file, instance and subimage tables |
| `tags` | its rows in the three tag tables, and the `tag` cells holding it (value tables, in the `tag` properties of its tag list): **hidden, not deleted** (below) |
| `tag_lists` | its tags |

**Hidden rows: a dead tag keeps its rows.** When a tag dies (deleted, its list deleted, its
creation undone), its tag rows and the `tag` cells holding it stay in the result tables, and
when it comes back nothing is written either: deleting or undoing a tag list of 2000 tags over
4M cells takes ~0.01 s instead of seconds (writing 4M rows back costs ~8 s even in Rust, since
SQLite has to update the indexes). The resolver keeps hidden rows resolved like any other
(an undo touching one rewrites it), so they are always what the log says.

- **Readers hide them** with one condition, `table_ids.hidden_cells`: a tag row whose
  `tag_id` is not in `tags`, or a `tag` cell holding an integer ≥ 1 that is not in `tags` (a
  value that is no tag id at all stays visible, as invalid). Every read of cells uses it:
  column loads, sets, the delta, plugin reads and the writer's reads of current cells (a
  hidden row is no value: clearing a cell does not log the removal of a dead tag). The
  `+tag_id` form keeps SQLite on the primary key. It costs nothing measurable (`tags` is small).
- **The delta.** A front drops a dead tag's cells (its tombstone). `tags.born` is the sequence
  a tag was created or last came back at (a rename keeps it): `changes_since` also returns the
  cells of the tags born in the window. A `tag` cell that holds a dead tag reads as NULL (emptied).
- **Vacuum.** Hidden rows take disk space until `vacuum` (layout3/vacuum.py) removes the rows of
  every dead tag, with no sequence and no tombstone, and puts each such tag in
  `vacuumed_tags`. If a vacuumed tag comes back, the resolver rebuilds its rows from the log,
  as above. Compaction ends with a vacuum, and a fold that erases the log rows of a hidden
  cell deletes the row and marks its tag the same way (§7 rule 11).
- `replay(conn, hidden=True)` and `result_rows(conn, hidden=True)` compare hidden rows too.

A purge of 100k files with 20 properties writes 100k tombstones, not 2M; a purged file's
subimages and their values need none. Deleting a property of 1M values writes one. Deleting
1M subimages writes 1M (§8, deleting a run). The undo cost of a delete is in `entity_log` (§5, history).
Folders and file sources own nothing: their deletes are per row (§3, deletes).

Reading the deletes of one column since a reader's sequence:

```sql
SELECT k2 AS instance_id FROM tombstones
WHERE sequence > ? AND table_id = 1 AND k1 = ?;   -- k1 = property_id
```

A column load is then `SELECT instance_id, value FROM instance_values WHERE property_id = ?`:
a range scan with no filter. The reader must build the column straight from the row values,
without an intermediate value per cell: the bench measured a generic JSON value per cell at 2×
the cost (note 05 §5.2).

`WITHOUT ROWID` works best when rows are small. Long texts (descriptions) spill to overflow
pages either way, and `page_size=8192` keeps that rare.

## 4. Encoding per property type

The disk side is chosen so that each value decodes straight into the engine's column layout
(note 05 §3.6, the layout `bench/collection` measured). A writer must store exactly the SQLite
type of this table: `value` is `ANY`, so SQLite itself does not check it (note 05 §3.2 says
what a reader does with a wrong type).

| type | on disk (`value`) | engine column | notes |
|---|---|---|---|
| `number` | INTEGER or REAL, native | `f64` | already native today (NUMERIC affinity) |
| `checkbox` | INTEGER 0 / 1 | one byte | SQLite stores 0 and 1 in the row header, with no payload bytes |
| `date` | **INTEGER, unix ms** of the wall-clock time read as UTC (note below) | `f64` ms, exact below 2^53 | removes the per-cell ISO parse |
| `color` | INTEGER | `f64` | |
| `text`, `url`, `path`, `image_link` | TEXT, raw UTF-8 | `u32` codes into a string dictionary | no JSON unquoting. Interning stays (150–200 ms at 1M distinct, `bench/collection` README, Load) |
| `tag` | INTEGER tag id in `file_values` / `instance_values` / `subimage_values` | CSR, one tag per row | one cell is one entity, so it resolves like any value. The tag must be in the property's tag list. Deleting a tag finds its `tag` cells with `WHERE value = ?` inside each `tag` property's range. Changing a property between `tag` and `multi_tags` moves its rows between tables |
| `multi_tags` | `file_tag_values` / `instance_tag_values` / `subimage_tag_values` rows, `weight` NULL | CSR | property-first key, one row and one entity per (cell, tag). Sets are `multi_tags` (§3 notes) |
| `weighted_multi_tags` | the same rows, `weight` REAL 0..1 | CSR, plus one `f32` weight per entry | as `multi_tags`. Changing to or from `multi_tags` keeps the rows and sets or drops the weights |
| file id (system) | `file_id` INTEGER in `file_paths` / `instance_files` / `subimages` / value tables | `u32` file id, used as the slot | the id comes from SQLite, so there is nothing to intern. Hex hashes only for the API, built on demand |
| instance files (system) | `instance_files` rows, in `position` order | CSR instance → file ids, in order | one scan of the table in key order; the first file is the one shown when the UI shows one |
| `folder`, `id`, `size`, `mtime`, `created_at`, `status` | INTEGER in `file_paths` / `instances` / `files` | integer columns | |
| instance path hints | `path_id` INTEGER in `instance_files` | `u32` per entry, beside the file ids | 0 for NULL |
| path `name`, instance `key` | TEXT in `file_paths` / `instances` | string dictionary | |
| `width`, `height` | INTEGER in `file_values` | `f64` | system values of image files, as `number` |
| subimage (system) | `subimages` rows: `file_id` and four INTEGER coordinates | per subimage: `u32` file id and four `u16`; CSR file → subimage ids | one scan of `subimages`. A `file` property's subimage column is read from `subimage_values` / `subimage_tag_values` like its file column |

**Date values are pure data.** The data is expected to be normalized to one time zone before
import. A `date` stores the wall-clock time as written, encoded as the unix ms of that time read
as UTC: "2024-05-03 14:00" is the unix ms of 2024-05-03T14:00Z. No time zone is applied
anywhere, not in the engine and not in the front, so a date shows, sorts, filters and groups
into day / month / year buckets exactly the same in every front configuration. EXIF dates
(local time with no zone) import as written. `commits.timestamp` is different: it records when
a write happened, so it is a true instant in UTC ms.

## 5. Measured on the 1M bench db

Same synthetic data as `results/load/1000000/data.db`, rebuilt with the value tables above
(`page_size=8192`). The rebuild predates the file naming: it used a `sha1s` dictionary and
`sha1_*` value tables, with the same shape as `files` and `file_*`. The timings are for the
scan query alone, through the `sqlite3` CLI (`count`, `max(id)`, `max(value)` over the range),
so read the ratio rather than the absolute time. The Rust decode savings come on top of these.

| | rows | current | proposed |
|---|---:|---:|---:|
| text column (p1) | 920k | 96 ms | 68 ms |
| number column (p3) | 950k | 80 ms | 54 ms |
| date column (p5) | 950k | 91 ms | 56 ms |
| checkbox column (p6) | 900k | 86 ms | 52 ms |
| tags column (p7, the only tag property) | 2.49M | 186 ms | 151 ms |
| value tables + indexes on disk | | 356 MB | 181 MB |
| tag tables + indexes on disk | | 142 MB | 97 MB |

- Scalar scans are 30–40% faster and the tables are half the size.
- The bench has one tag property, so the current full-table scan reads only that property's
  rows anyway. With *k* tag properties, the current load reads *k* times more rows than it
  keeps. The proposed layout always reads just its own range.
- Expected end to end in the engine at 1M: date ≈ number (−45 ms from no parse), `base` down
  by the sha1 interning that integer file ids remove (≈150–200 ms of 276 ms). These are
  estimates from the load bench's breakdown. They must be re-measured once
  `bench/collection/load` reads this layout, before note 05 §5.4 uses them as targets.

The bench below was a scratch run on 2026-11-16. It must be added to
`bench/collection` before implementation starts, so its numbers can be reproduced.

### History

A synthetic history at 1M files: 9.0M log rows in 161k commits. It has four 1M-row value
imports, a 2.5M-row tag import, 1500 plugin commits of 667 rows, a 1M re-import, and 150k UI
commits of 1–5 rows on a skewed hot set, 5% of them undone. Rust with `rusqlite`, the settings
of §3, warm cache, median of 5, sizes from `dbstat` after `VACUUM`. *Undo* finds the commit's
keys through `entity_log_commit`, then resolves each entity.

| layout | size | 1M import | 2.5M tag import | undo of a 1M import | one property's rows (2M) | one tag's rows (top) |
|---|---:|---:|---:|---:|---:|---:|
| text key `[12,4051]`, JSON `changes`, `json_extract` tag index | 949 MB | 5.3 s | 18.0 s | 1.05 s | 646 ms | 49 ms |
| integer key, rowid table, JSON `changes` | 620 MB | 1.6 s | 5.0 s | 0.87 s | 588 ms | 43 ms |
| + `WITHOUT ROWID` + native `value` (tag index `IN (4,5,7)`) | 385 MB | 1.5 s | 4.9 s | 0.55 s | 119 ms | 67 ms |
| **§3: the same, tag index `k3 > 0`** | **385 MB** | **0.72 s** | **3.0 s** | **0.57 s** | **121 ms** | **69 ms** |

- From Python `sqlite3` (the plugin API), a 1M-row import takes 3.4 s with text keys and
  0.82 s with §3.
- The tag index condition alone halves import time. `table_id IN (4, 5, 7)` costs about
  0.8 µs on every insert, value rows included, while `k3 > 0` selects the same rows for
  nothing. Checked with the `sqlite3` CLI, 1M value rows: 0.57 s with `IN`, 0.35 s with
  `k3 > 0` and with no tag index at all. The cause was not looked into.
- Of the 385 MB, the table is 204 MB, `entity_log_commit` 139 MB (it holds the full key, as
  a secondary index of a `WITHOUT ROWID` table does) and `entity_log_tag` 42 MB.
- Small commits of 1–5 rows cost 80–105 µs in every layout: transaction overhead, not
  layout.
- Listing every row of one huge commit is slower without a rowid: 300 ms for 1M rows,
  against 92 ms. The undo path does not pay it, since it needs only the keys, which
  `entity_log_commit` covers.

## 6. Rejected options

- **Column snapshot cache.** The idea was to store each built column as a blob and read it on
  open instead of the value rows. Measured by `bench/collection/cache.sh` on cold files at 1M:
  a whole project open goes from 2.03 s to 636 ms. It is not used, for two reasons. The db gets
  opaque blobs that outside scripts and SQLite browsers cannot read. Any write, including an
  outside one, must also invalidate the cache, which needs triggers and version checks.
  Columns are always loaded from the value tables.

- **Other `entity_log` layouts.** Measured with the history bench (§5):
  - No tag index: 11% smaller and tag writes 1.6× faster, but a tag undelete scans every tag
    log row (50 ms at 3M, growing with the log). The index stays.
  - Tag index on `(table_id, k3)` for all rows: larger, and SQLite picks it for entity
    lookups, which doubles the undo time.
  - Tag index `WHERE table_id = 4 OR table_id = 5 OR table_id = 7`: inserts as fast as
    `k3 > 0`, but undoing a 1M import took 4.6 s instead of 0.57 s.
  - Primary key starting with `commit_id`, plus an entity index: listing a commit is 3×
    faster, but owner ranges and undo are 2× slower, for the same size.
  - `table_id` packed into `k1` (`k1 * 32 + table_id`): 5% smaller, 0–10% faster, but the key
    is no longer readable.
  - One `data ANY` column for both `value` and `changes`: 2% smaller, no faster, and the
    column then means two things.
  - No `entity_log_commit`: saves 36% of the log, but every undo starts with a full scan
    (150 ms at 9M rows, against 3 µs). A per-commit list of keys would replace it, but that is a
    derived copy (§1, requirement 4).

## 7. Reading and writing

Two writers exist: the backend, and plugins through the Python plugin API (note 09). Scripts
must only read: a script write that breaks these rules can be lost on the next undo. Both
writers follow the same rules, so the engine can catch up from any write by reading the changes
since its sequence.

### Writers

1. **One transaction, one sequence.** A write must open `BEGIN IMMEDIATE` (WAL lets readers go
   on), take `UPDATE sequence SET id = id + 1 RETURNING id`, and stamp every row it inserts or
   updates with that value. `sequence.id` is then the last sequence handed out. SQLite has one
   writer at a time, so sequences are in commit order. `instance_files` has no `sequence`: a
   write to an instance's list stamps the `instances` row instead (§3 notes, instances).
2. **Decisions are commits.** Every write that the user may undo (values, tags, properties,
   subimages, sets, imports, the decided part of a scan, report options, plugin results) must insert
   one `commits` row and one `entity_log` row per entity it changed, with the logged columns
   of §3. A value written without its log row is lost the next time an undo or redo
   re-resolves that entity. A large write of a backend task (an import) may split into
   several commits of one `group_id`, undone as one. A plugin call is always one commit
   (rule 10).
3. **Every delete gets a tombstone** in the same transaction, except the rows its owner's
   tombstone stands for (§3, table ids).
4. **Ids are given, never picked by the writer.** A commit creates a row with `Create(table,
   id, fields)` and changes one with `Update`; an undo re-inserts a row with its old id. A
   create is refused when the id was ever used (an alive row, or log rows: deleted, or its
   creation undone); only *erase deleted* (rule 11) frees an id. A create with an id above the
   table's `sqlite_sequence` value moves it there. An update is refused when the row is not
   alive. Ids come from a reservation: one write transaction without a sequence (no reader
   sees it) that reads the table's row in `sqlite_sequence` (inserting it with the table's
   largest id, or 0, when it is missing), adds *n*, and hands out the *n* ids above the old
   value. A reserved id that is never used is a hole, like a deleted id. Callers that name new
   rows by placeholder (negative) ids, such as the front's upsert body, have them resolved to
   reserved ids before the writer (`placeholders.resolve`); the writer refuses a placeholder.
5. **Observed state** (§3 notes) is written without a commit, still with a sequence.
6. **Short transactions.** A writer holds the write lock only while it writes, never while it
   computes. Every connection sets `busy_timeout` (§3, file settings), longer than the largest
   plugin transaction (rule 10).
7. **Undo and redo** (and applying a plugin commit, rule 10) belong to the backend: they flip `commits.active`, re-resolve the touched
   entities from `entity_log`, and write the result rows and tombstones under a new sequence.
   A new commit clears `redoable` on the undone ones of its author. A commit with
   `undoable = 0` (the baseline, and the commits a compaction is folding, rule 11) is never
   flipped, nor is an open plugin commit (`undoable = 2`, rule 10). The undo and redo picks
   and the redo clear read the partial indexes `commits_undo` and `commits_redo`. Re-resolution skips the rows of a dead owner (§3, deletes).
   A flip follows replay order (§3 notes): what hangs on what it removes is hidden, not
   refused; only a unique key taken meanwhile refuses it (`ConflictError`, nothing written).
8. **Deletes are commits** (§3, deletes), including instance, file source and file deletes.
   No writer drops `entity_log` rows or erases data outside compaction (rule 11: history
   only, and never-created entities) and *erase deleted* (the explicit permanent erase), and
   no delete sets `undoable = 0`.
9. **Typed values.** A writer must check each value against its property (§4, note 05 §3.2)
   before it writes, so a TEXT never lands in a number column.
10. **A plugin call is one commit, applied by the backend.** The plugin writes the log, the
    backend resolves it:
    - When the call starts, the backend inserts its `commits` row with `active = 0`,
      `redoable = 0` and `undoable = 2`, the mark of an open plugin commit: nothing flips it,
      the commit timeline does not list it, and compaction stays below it. The backend passes
      its id in the call.
    - The plugin API buffers the call's writes. Ids for new rows (properties, tags, subimages)
      come from a range reserved by rule 4. When the function returns, the API inserts all
      the `entity_log` rows under the call's commit id, in one transaction. It writes no value
      table and no tombstone, and takes no sequence (no row it writes carries one), so readers
      see nothing yet. Every row a plugin creates is a logged entity (§3), so the resolver can
      create it.
    - The backend then applies the commit like a redo: `active = 1`, `undoable = 1` and
      re-resolution of its entities, in one transaction with one sequence. The result shows
      all at once.
    - The commit id is taken at the start, so a user edit made during the call is newer and
      wins over the plugin's value for the same cell. Dead owners (a property deleted during
      the call) and `tag` cells are handled by the one resolver, in the backend.
    - A call that fails or is cancelled deletes its commit and any log rows it flushed. Only a
      commit marked open can be deleted this way. At project open, the backend deletes the
      open commits a crash left behind.
    - At 1M rows each of the two transactions holds the lock for under a second (§5: 0.82 s
      for a full import from Python, of which the log is most; 0.57 s for re-resolving 1M
      entities). A UI write waits at most that, and the front's optimistic overlay (note 08
      §2) hides the wait. To confirm by measurement: the latency of a one-cell UI write while
      a plugin flushes and the backend applies 1M rows.
11. **Compaction folds the history up to a horizon into the baseline.** `commits` row 0 is
    the baseline: always active, never undone, hidden from `/commits` and `/history`. Folding
    up to a horizon H forgets the history at or below H and keeps only its result: the state
    at H becomes commit 0, and the commits at or below H are removed from `data.db`, with
    their `entity_log` rows. The commits above H are not touched and keep out-of-order undo
    and redo per author (rule 7). History is kept by not folding. A delete folded at H can no
    longer be undone, but **compaction erases no deleted object**: it stays in `data.db` as
    deleted, with what it owns. Erasing is an explicit call, *erase deleted* (below).
    - **Horizon.** `/compact` takes H from the commit timeline. The backend lowers H below
      the first commit of any `group_id` that also has commits above H (no partial undo, §3),
      below every open plugin commit (rule 10), and below the first commit of every write
      unit still running (an import, a plugin action call). A write that would join a group
      whose commits are frozen (`undoable = 0`) is refused, and its unit starts a new group.
    - **Freeze**, one transaction: `undoable = 0` and `redoable = 0` on the commits in
      (`baseline.horizon`, H], and `baseline.pending = H`. This only holds the state at H
      still while the fold runs in batches: rule 7 never flips these commits, and the end
      step removes them.
    - **Fold**, in short transactions of a batch of entities. Each entity with log rows in
      (`baseline.horizon`, H] is resolved from its rows at or below H: the baseline row and
      the active commits. Its rows at or below H are replaced by at most one row under
      commit 0:
      - alive at H: an `op` 1 row, `value` natively for a value or a weight, `changes` with
        every logged column for the other entities;
      - **deleted** at H (alive once, then deleted; tables 8, 10-13, 20-23): an `op` 3 row
        with `changes` holding its last state, the *marker*. Its id stays taken (a create on
        an id with log rows is refused) and a CSV import reports it as deleted. What it owns
        folds like any row, and the resolver hides it while its owner is dead;
      - a value cleared, or a tag removed from a cell: no row;
      - **never created** at H (its creating commit undone): no row.
      Rows above H are not touched.
    - **Owners never created at H** can never come back. The entities they own join the
      fold even when they have no row in the window (an earlier compaction may have folded
      them into commit 0), and are erased with every row they have, above H too, with the
      commits this leaves empty. A tag list brings its tags, a tag its tag rows and the `tag`
      cells holding it, an instance, a property or a subimage its values. Without this, these
      rows would resolve onto a new row that later takes the same id. The rows an owner owns
      are folded before the owner, so the owner keeps its log rows until they are folded, and
      a resume after a crash finds them again.
    - **Files.** A file alive at H keeps no log row at or below H (its `files` row is its
      state). A file purged at H keeps one commit-0 `op` 3 row with its hash and size, and its
      `media.db` rows: a scan that finds the same picture brings it back under its old id,
      with its values and subimages.
    - **Unused files.** After the end, the files nothing uses or remembers are erased with a
      tombstone and their media: no path, no instance, no pending change, no log row of their
      own or of a subimage, no value, and no path or instance log row naming them. File rows
      are not logged, so an undone import leaves them, and nothing else removes them.
    - A fold does not change how any entity resolves, so undo, redo, UI writes and plugin
      flushes run between batches. It writes no value table and no tombstone, and takes no
      sequence.
    - **End**, one transaction: delete the `commits` rows in (`baseline.horizon`, H], then
      `baseline.horizon = H` and `pending = NULL`. The clients get `data.changed` with
      `history` set (note 08 §4).
    - After a crash, the backend resumes the fold from `baseline.pending` at project open.
      Folding an entity twice changes nothing.
    - The log cannot shrink below one row per live entity: a folded 1M import is still 1M
      rows. Compaction saves on entities edited several times and on dead ones. To measure on
      the history bench (§5): the log size after compacting at 90% of the commits.
    - **Erase deleted** (`compaction.erase_deleted`, `Project.erase_deleted`): deletes
      permanently the objects kept as markers (all, or the ones named), with what they own,
      their log rows in every commit, and the media of their files. It is no commit and cannot
      be undone; readers see no change, since the objects were already dead. A `tag` cell that
      held an erased tag is cleared in every log row holding it. The erased ids are free again:
      a create with one starts empty.

### Readers

1. **One snapshot per catch-up.** The engine must read `sequence.id` and the changes in one
   read transaction. The version it builds then reflects `data.db` exactly at that sequence
   (note 05 §2). Reading them in separate transactions could stamp a version with a sequence
   whose rows it did not read.
2. **Deletes before sets.** Within one window, a reader applies the tombstones first, then the
   rows. A cell deleted then set again is back in the value table, and the set must win. The
   same holds for rows: a deleted row that an undo re-inserts with its old id is alive again
   (ids are never reused, so it is the same row).
3. **Small tables whole.** `scans`, `pending_changes` and the schema tables are re-read whole
   when one of their rows is newer than the reader's sequence. The same holds per instance for
   its file list: an `instances` row newer than the reader's sequence means its whole
   `instance_files` list is re-read, in `position` order, and replaces the old one.
4. **Tombstone cleanup** belongs to the Project: at project open, and below the store's
   sequence while the backend runs (note 00 §5.2).

After a write, the engine catches up: at once for the backend's own writes, a plugin commit
included, since the backend applies it (rule 10, note 05 §6.1), and through the one-second poll
of `sequence.id` for anything else. A plugin's flush writes only `entity_log`, so it gives a
catch-up nothing to read. The Project's change follower decides when (note 00 §5.2).

## 8. Open questions

Each question gives the context, the options and a proposed answer. A question is closed by
editing the spec above and removing it here.

### Smaller points

- **Deleting a run.** A detector run is a set of subimages, not an owner: deleting it deletes
  each subimage, one tombstone and one log row each (1M rows for a 1M-subimage run, about the
  cost of writing it). Making a set an owner of its subimages would write one row instead, but
  a subimage can be in several sets, so "owned" would mean "in this set and no other", which
  the resolver cannot read from one key. Proposed: keep per-row deletes, and measure the
  delete and its undo at 1M on the history bench (§5).

### Decided or tracked elsewhere

- The periodic poll is decided by note 00 §5.2 (one second, for scripts and plugins outside a
  call). Whether it should use `PRAGMA data_version` is note 00 §10.
- Instance key type (text, or text plus an integer column): note 03 §11.
- How many `scans` rows to keep, and `file_sources.excludes` as JSON or as a table: note 04 §8.
