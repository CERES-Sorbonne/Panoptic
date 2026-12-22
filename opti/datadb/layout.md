# data.db layout

The format of `data.db`, layout version 8: the tables (§3), the encoding of each property type
(§4) and the rules every reader and writer follows (§7). The terms, and what each delete and
erase does, are in [README.md](README.md). The other database files of a project are in
[02-storage.md](../02-storage.md).

**Must** marks a requirement on the system. A sentence without it is a description or a reason.

Numbers come from the `bench/collection` load bench (`results/load/report-1000000.md`), from a
copy of its 1M `data.db` rebuilt in this layout (timed with the `sqlite3` CLI, warm cache,
median of 5), and from a real project of 150k files (457 MB `data.db`).

## 1. Scope and requirements

`data.db` holds the annotated data of a project: contents, files, instances, subcontents, their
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
   (`tags.parents`, `file_sources.metadata`, `entity_log.changes`) must stay
   readable with SQLite's `json_each` / `json_extract`.

Platform requirements:

- **SQLite 3.37 or later**, for `STRICT` tables (`RETURNING`, used in §7, needs 3.35). The
  backend and the plugin API must check `sqlite_version()` when they open `data.db` and refuse
  an older library with a clear error.
- **Layout version.** `PRAGMA user_version` holds the layout version, 8. The backend migrates the
  v2 data DB of an older Panoptic (`migrate.py`), keeping every instance and id. Otherwise the
  backend and the plugin API must refuse a `data.db` with another version. Objects added to
  layout 8 after its first files (`schema.ADDED_TO_LAYOUT_8`) are added at open, never on a
  read-only connection. A `data.db` with version 0 and no tables is new and gets created.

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
  open. Contents are referred to by an integer `content_id`, not by a 40-character hex hash, so
  a load interns no hash (interning was most of the identity load of the text format, 276 ms).
- **Live rows by `deleted = 0`.** A delete marks the row dead (`deleted = 1`, §3 notes, dead
  rows) and keeps it in its table. Every reader filters `deleted = 0` itself (no views).
  The value and tag tables index their live keys with partial indexes, so a column load skips
  dead cells, and dead cells are erased at project open and below the fronts' sequence while the
  backend runs (§7 readers rule 4), so value tables hold few of them. Dead entity rows stay for
  good: they keep their ids taken.

### Writes

The cost is one B-tree update per table and per index, plus the `entity_log` entry.

- **Few indexes.** Each value table has its key and a `sequence` index (two partial halves:
  live and dead cells). Tag tables also have
  a `tag_id` index, used only to delete a tag. No index on a column that every row shares
  (like an `operation` flag), and no index that repeats a primary key.
- **Batches in one transaction.** WAL with `synchronous=NORMAL`: a commit appends to the WAL
  without an fsync per write.
- **History is the largest cost.** `entity_log` and its indexes were 244 MB of the 457 MB of
  the 150k-file project in the former text format. The layout of §3 (integer keys, `WITHOUT ROWID`, native values)
  is 2.5× smaller than text keys and writes a 1M-row import 7× faster (§5, history).

### Changes since a sequence

- Every value table, every large structural table (`contents`, `files`, `instances`,
  `folders`) and `tags` (a project may hold many) has an index on `sequence`, so "what changed
  since S" is a range read. The other tables are small and read whole. `instance_files` is the exception: it is
  part of its instance, so the instance's sequence covers it, and a reader re-reads the lists
  of the changed instances by primary key (§3 notes, instances).
- Deletes are dead rows with their `sequence`: "what changed since S" reads each base table
  with `sequence > S`, live and dead rows alike. The value and tag tables split their
  `sequence` index in two partial ones, `<t>_seq` on live cells and `<t>_dead` on dead ones, so
  the live part of a delta skips the cells a large clear just killed and the delete part reads
  only those. The entity tables keep one `sequence` index: their deaths are few. Over the bench
  (`bench/collection/py/datadb_bench.py`) a reader that syncs after each of 2000 one-cell
  commits spends about the same time as with a separate delete table.
- The engine is the only reader of changes, and it loads in full when the project opens. So
  dead cells are only needed while the backend runs: they are erased at project open, and,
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
PRAGMA user_version = 8;      -- the layout version (§1)
```

Set by every connection, the backend's and the plugin API's, since SQLite does not store them:

```sql
PRAGMA busy_timeout = 30000;  -- ms, set first; a writer waits for the lock instead of failing
                              -- (§7 rule 6): an undo of a large import holds it for seconds
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
PRAGMA checkpoint_fullfsync = ON;        -- macOS: a checkpoint survives a power cut
PRAGMA journal_size_limit = 67108864;    -- the -wal file shrinks back to 64 MiB after a peak
PRAGMA mmap_size = 1073741824;
PRAGMA cache_size = -65536;   -- 64 MiB: large writes re-read evicted index pages
```

The first five are what the backend sets on every connection of every project file (media.db,
vectors.db, project.db too); the last two are data.db's own.

`foreign_keys` stays off: the schema declares no foreign keys. The `→ table.id` comments name
the references, and the writers keep them true by the rules of §7 (owned rows, deletes).

### Tables

```sql
-- Identity: content (a picture, by hash), file (a content at a place on disk), instance (a
-- sample). README.md, terms.
-- AUTOINCREMENT on every table whose ids other rows or the engine refer to: a reservation
-- never hands an id out twice (an erased id is free only for a create that names it, §7
-- rule 4), so it can be the engine slot (note 05 §2) and an undo can re-insert a row with its
-- old id.

CREATE TABLE contents (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,              -- 1 image. Other content types are appended later
  hash BLOB UNIQUE,                   -- first byte names the hash algorithm, then the digest.
                                      -- NULL for a subcontent (it has a content_zones row).
                                      -- Held by its row, alive or dead; NULL: see files.name
                                      -- (the picture then gets a new id). No row before the
                                      -- commit that creates the content (§7 rule 4)
  size INTEGER NOT NULL,              -- bytes; 0 for a subcontent
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE INDEX contents_seq ON contents(sequence);
CREATE INDEX contents_dead ON contents(deleted) WHERE deleted = 1;   -- live counts (reader.live_count)
-- The register of subcontents: a content that is a zone of another content (a face, an object,
-- a crop), §3 notes. Its identity, as a hash is a content's: written once by the commit that
-- creates the subcontent, never changed, kept while the subcontent is deleted or its creation
-- undone, removed only by an erase. Not logged and not a result table: whether the subcontent
-- is alive is its `contents` row. No sequence: a reader reads it with its `contents` row.
CREATE TABLE content_zones (
  content_id INTEGER PRIMARY KEY,     -- → contents.id, the subcontent
  parent_id  INTEGER NOT NULL,        -- → contents.id, a content or another subcontent
  label      TEXT,                    -- what the zone is: 'face', 'object', 'text'…; NULL: none
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, -- bounding box, 0..10000 of the root content's
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL, -- EXIF-rotated frame (§3 notes, coordinates)
  polygon    TEXT                     -- JSON [x, y, x, y, …] in the same units, inside the box;
                                      -- NULL: the zone is the box
) STRICT;
CREATE INDEX content_zones_parent ON content_zones(parent_id);   -- a content's subcontents

CREATE TABLE files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL,         -- → folders.id
  content_id INTEGER NOT NULL,        -- → contents.id
  name  TEXT,                        -- NULL only in a dead row backfilled from a migrated history
                                      -- whose key a later row took (ensure_dead_rows)
  size  INTEGER NOT NULL,             -- size and mtime as of the last hash
  mtime INTEGER NOT NULL,             -- unix ms
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  status INTEGER NOT NULL,            -- 0 present, 1 missing. The file is also missing when
                                      -- any parent folder is
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX files_location ON files(folder_id, name);   -- the rescan join; dead rows hold their key
CREATE INDEX files_content ON files(content_id) WHERE deleted = 0;
CREATE INDEX files_missing ON files(folder_id) WHERE status = 1 AND deleted = 0; -- the report's missing list
CREATE INDEX files_seq     ON files(sequence);
CREATE INDEX files_dead ON files(deleted) WHERE deleted = 1;

CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT,                           -- the user's id, one key space per project (instances_key);
                                      -- NULL: see files.name
  sequence INTEGER NOT NULL,          -- also stamped when its content list changes
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX instances_key ON instances(key);
CREATE INDEX instances_seq ON instances(sequence);
CREATE INDEX instances_dead ON instances(deleted) WHERE deleted = 1;

-- The contents of an instance, in the order the UI shows them. Owned by the instance: written
-- whole with it and synced through its `sequence` (§3 notes), so no sequence of its own.
-- No rows: the instance holds no content.
CREATE TABLE instance_files (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap: the official order
  content_id  INTEGER NOT NULL,       -- → contents.id, the truth
  file_id     INTEGER,                -- → files.id, a location hint for this content. NULL: no file
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_files_content ON instance_files(content_id, instance_id);
                                      -- a content's instances; a content once per instance
CREATE INDEX instance_files_file ON instance_files(file_id) WHERE file_id IS NOT NULL;
                                      -- the instances that hint at a file

-- Locations. A folder stores a name and a parent, not a path: a move or relink is one row.
CREATE TABLE file_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT NOT NULL, name TEXT,
  root_url TEXT NOT NULL,             -- folder paths are relative to it: a relink is one write
  metadata TEXT,                      -- JSON, read once at open
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE folders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER,                  -- → file_sources.id. NULL: see files.name (a root)
  parent INTEGER,                     -- → folders.id. NULL: the source's root folder
  name TEXT,                          -- '' for the root, NULL: see files.name. Path = root_url + names
                                      -- down from the root
  status INTEGER NOT NULL,            -- 0 present, 1 missing. Its subfolders and files are missing too
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX folders_location ON folders(parent, name);
CREATE UNIQUE INDEX folders_root ON folders(source_id) WHERE parent IS NULL;  -- one root per source
CREATE INDEX folders_seq ON folders(sequence);

-- Schema: small tables, results of entity_log like the values. No `operation` column
-- (a deletion is a dead row) and no `commit_id` (the last commit of a row is in entity_log).
CREATE TABLE property_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT,                         -- the property type (§4)
  mode TEXT,                          -- 'file' (contents and subcontents) or 'instance'
  name TEXT, access TEXT,
  tag_list_id INTEGER,                -- → tag_lists.id, for tag, multi_tags, weighted_multi_tags
  system_key TEXT,                    -- set for a system property (width, height, EXIF…)
  property_group_id INTEGER,          -- → property_groups.id
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE tag_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id INTEGER,                    -- → tag_lists.id
  parents TEXT,                       -- JSON array of tag ids
  value TEXT, color INTEGER, sequence INTEGER NOT NULL,
  born INTEGER NOT NULL DEFAULT 0,    -- sequence it was created or last came back at (a
                                      -- rename keeps it): its cells are re-sent from there
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE INDEX tags_list ON tags(list_id) WHERE deleted = 0;   -- a list's tags: list delete, tag tree
CREATE INDEX tags_seq ON tags(sequence);   -- the delta's dead tags: a project may hold many tags
CREATE INDEX tags_dead ON tags(deleted) WHERE deleted = 1;
-- Dead tags whose hidden rows `vacuum` removed: their rows come back from the log when they do.
CREATE TABLE vacuumed_tags (tag_id INTEGER PRIMARY KEY) STRICT;
-- What the resolver leaves out after an undo or redo (§3 notes, replay order): a folder, file
-- or instance content alive by its own log that hangs on a folder, source or content not shown,
-- and a tag parent link cut by the cycle rule. One row per link, so that the row is resolved
-- again when its owner changes. Not logged: the log and the rules give it back.
CREATE TABLE hidden_links (
  owner_table INTEGER NOT NULL,       -- 12 folder, 13 source, 14 content, 22 tag (the cut parent)
  owner_id    INTEGER NOT NULL,
  table_id    INTEGER NOT NULL,       -- 10 instance, 11 file, 12 folder, 22 tag
  id          INTEGER NOT NULL,
  PRIMARY KEY (owner_table, owner_id, table_id, id)
) STRICT, WITHOUT ROWID;
CREATE INDEX hidden_links_row ON hidden_links(table_id, id);

-- History (§7, and §6 for the entity_log options) and the sequence counter.
-- Row 0 is the baseline (§7 rule 11): inserted when data.db is created, with source
-- 'baseline', active 1, redoable 0, undoable 0, author NULL.
CREATE TABLE commits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id INTEGER,                   -- commits undone and redone as one
  source TEXT NOT NULL,               -- who wrote it: ui, import, scan, review, relink, plugin:<name>, or baseline
  timestamp INTEGER NOT NULL,         -- unix ms, UTC
  active INTEGER NOT NULL,            -- 0 once undone
  redoable INTEGER NOT NULL,          -- 1 while an undone commit can be redone; a new commit clears it
  undoable INTEGER NOT NULL,          -- 1; 0 for the baseline and while compaction folds it (§7
                                      -- rule 11)
  author TEXT                         -- the user
) STRICT;
CREATE INDEX commits_undo ON commits(author, id) WHERE active = 1 AND undoable = 1;  -- undo's pick
CREATE INDEX commits_redo ON commits(author, id) WHERE active = 0 AND redoable = 1;  -- redo, redo clear

-- One row per entity a commit touched. The entity is (table_id, k1, k2, k3): the table ids
-- and key order of the readers' delete tuples (§3, table ids). WITHOUT ROWID: the key is stored once.
CREATE TABLE entity_log (
  table_id  INTEGER NOT NULL,         -- §3, table ids
  k1        INTEGER NOT NULL,
  k2        INTEGER NOT NULL DEFAULT 0,   -- 0: not part of this key (ids start at 1)
  k3        INTEGER NOT NULL DEFAULT 0,   -- tag_id for the tag tables (4, 5), else 0
  commit_id INTEGER NOT NULL,         -- → commits.id
  op        INTEGER NOT NULL,         -- 1 create, 2 update, 3 delete
  value     ANY,                      -- value tables (1, 2): the value as in *_values.
                                      -- tag tables (4, 5): the weight, NULL for multi_tags.
                                      -- NULL for a delete and for every other table
  changes   TEXT,                     -- other entities: JSON object of the fields set.
                                      -- NULL for values, tags and deletes
  PRIMARY KEY (table_id, k1, k2, k3, commit_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX entity_log_commit ON entity_log(commit_id);              -- a commit's rows: undo
CREATE INDEX entity_log_tag    ON entity_log(k3) WHERE k3 > 0;        -- a tag's rows: tag undelete
CREATE INDEX entity_log_update ON entity_log(table_id, k1) WHERE op = 2; -- updates: keys a renamed row holds

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out (§7)
INSERT INTO sequence (id) VALUES (0);
CREATE TRIGGER sequence_one_row BEFORE INSERT ON sequence WHEN (SELECT count(*) FROM sequence) > 0
BEGIN SELECT RAISE(ABORT, 'sequence holds one row'); END;

CREATE TABLE baseline (               -- one row: how far commit 0 reaches (§7 rule 11)
  horizon INTEGER NOT NULL,           -- the last commit folded into commit 0
  pending INTEGER                     -- the horizon of a compaction under way, else NULL
) STRICT;
INSERT INTO baseline (horizon, pending) VALUES (0, NULL);
CREATE TRIGGER baseline_one_row BEFORE INSERT ON baseline WHEN (SELECT count(*) FROM baseline) > 0
BEGIN SELECT RAISE(ABORT, 'baseline holds one row'); END;

CREATE TABLE erasure (               -- one row: what erases did (layout §7)
  horizon INTEGER NOT NULL,          -- a client whose last sequence is below it must reload
  count   INTEGER NOT NULL           -- moves on every erase that removes or rewrites log or commit rows
) STRICT;
INSERT INTO erasure (horizon, count) VALUES (0, 0);
CREATE TRIGGER erasure_one_row BEFORE INSERT ON erasure WHEN (SELECT count(*) FROM erasure) > 0
BEGIN SELECT RAISE(ABORT, 'erasure holds one row'); END;

-- User values on contents (subcontents included) and instances; files take no user values.
-- Property first in the key: one column = one contiguous range of one B-tree.
CREATE TABLE content_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  content_id  INTEGER NOT NULL,       -- → contents.id
  value       ANY NOT NULL,           -- native INTEGER | REAL | TEXT (§4)
  sequence    INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, content_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_values_seq ON content_values(sequence) WHERE deleted = 0;
CREATE INDEX content_values_dead ON content_values(sequence) WHERE deleted = 1;

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence) WHERE deleted = 0;
CREATE INDEX instance_values_dead ON instance_values(sequence) WHERE deleted = 1;

-- multi_tags and weighted_multi_tags: one row per (entity, tag), property first. A `tag`
-- cell holds one tag: it is a plain value (the tag id) in the value tables above (§4).
-- The `tag_id` index serves tag deletes and tag members (§3 notes, members of a tag).
CREATE TABLE content_tag_values (
  property_id INTEGER NOT NULL,
  content_id  INTEGER NOT NULL,       -- → contents.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0..1 for weighted_multi_tags, NULL for multi_tags
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, content_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_tag_values_tag ON content_tag_values(tag_id) WHERE deleted = 0;
CREATE INDEX content_tag_values_seq ON content_tag_values(sequence) WHERE deleted = 0;
CREATE INDEX content_tag_values_dead ON content_tag_values(sequence) WHERE deleted = 1;

CREATE TABLE instance_tag_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  sequence    INTEGER NOT NULL,
  weight      REAL,
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, instance_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_tag_values_tag ON instance_tag_values(tag_id) WHERE deleted = 0;
CREATE INDEX instance_tag_values_seq ON instance_tag_values(sequence) WHERE deleted = 0;
CREATE INDEX instance_tag_values_dead ON instance_tag_values(sequence) WHERE deleted = 1;

```

### Notes on the schema

- **Contents.** A content is one picture, identified by its hash, or a zone of one, a
  subcontent (below): the entity that carries values and vectors. `kind` names the content type: 1 image, the only one for now; a later
  type (video, audio, document) is appended, never renumbered. Width, height, format and EXIF
  are system values of image contents in `content_values` (with a
  `system_key` property), not columns of `contents` or `files`. `hash` is binary: scripts read
  it with `hex(hash)`.
- **Files.** A content can sit at several places (copies), one `files` row each. A scan adds the
  files it finds at new places and marks missing the ones it does not find; it never deletes a
  file and never infers a move or a rename: a file at a new place is a new file. A missing file
  keeps its row: it holds the link to the content and the id that selections and instance hints
  use. A file is missing when its own `status` is 1 or when any parent folder's is, so a missing
  folder is one row write, not one per file. A deleted file stays deleted: a scan that finds
  its place again skips it and reports it; only undo or redo brings it back.
- **Folders.** Each source has exactly one root folder (`parent` NULL, `name` `''`), enforced by
  `folders_root`. `folders_location` cannot enforce it, since SQLite treats NULL parents as
  distinct.
- **Names.** In a `local` source, the name of a folder below the root and of a file is one
  step of a disk path: the writer refuses `''`, `.`, `..`, and a name holding `/` or NUL (a
  backslash is a legal file name character on macOS and Linux). An IIIF source names its files
  by URL, so its names are not checked.
- **Instances.** An instance is a sample, known by its id: two instances of one content are two
  samples, not duplicates. It holds an ordered list of contents, one `instance_files` row each;
  the list may be empty. `position` is the official order, the one the UI shows the contents in:
  readers must sort by it, and writers must keep it, from 0 with no gap. The engine loads the
  instance → contents map in one scan of `instance_files` in key order, which yields each
  instance's contents already in order (a CSR, note 05). A content appears at most once in one
  instance (`instance_files_content`), and in any number of instances.
  - `file_id` is a hint per entry, the file the content was taken from, and is not followed to
    find the content. The hint stays when its file is deleted.
  - **The list is part of the instance.** It is one logged field of the instance entity
    (`contents`, §3, history), written whole: a write that adds, removes or reorders any content
    of an instance deletes the instance's `instance_files` rows and inserts the new list, in the
    same transaction, and stamps the `instances` row with its sequence. A reader that sees an
    `instances` row newer than its sequence re-reads that instance's whole list, one range of
    the primary key. Lists are short, so rewriting one costs little, and no position needs a
    dead row of its own. A list write sets the list, it does not add to it: an undo restores
    the list of the commit it undoes only when no later commit set the list again, else the
    later list stays (a content deleted, then the list set by another author, then the delete
    undone: the content is back, not in that list).
- **Coordinates.** Zones (`content_zones`) store coordinates as integers in
  1/10000 units of the frame shown on screen (after EXIF rotation): 0 is the left or top edge,
  10000 the right or bottom edge. Scripts read `x0 / 10000.0`. A writer that starts from
  pixels or floats rounds once, to the nearest integer; after that, every value is exact on
  every platform and language, with no rounding rule to share. A coordinate outside 0..10000,
  or a rectangle with `x0 > x1` or `y0 > y1`, is refused. The precision is 1 pixel on a
  10,000 px image.
- **Subcontents.** A subcontent is a zone of a content that is an entity of its own: a
  `contents` row like any content, with an id, values, tags and vectors, plus a
  `content_zones` row naming its parent and its zone. A detector's faces or objects, an
  annotation import's regions and a hand-drawn crop are all subcontents. A content with no
  `content_zones` row is a **root** content (a picture, known by its hash).
  - **One table of contents.** Subcontents take the `file` properties like any content: their
    cells are in `content_values` / `content_tag_values`, one definition per property (name,
    type, tag list, group). A value set on a subcontent is not a value of its parent, and the
    reverse. Content ids are one id space: a subcontent's id comes from `reserve_ids` on
    `contents` (a root content's from the register, by hash), so the engine, `vectors.db`
    and the plugin API name both the same way. File system properties (width, height, format,
    EXIF) take cells on root contents only.
  - **Parent.** A subcontent hangs off one parent: a root content or another subcontent (a face
    in a person, the text of a sign). Its root is the root content up its chain of parents. The
    zone is always in the root's frame, whatever the depth, so a crop needs only the root's
    picture. Instances point to root contents only; files too. Copies of a photo share its
    subcontents. When a file's content changes on disk, the subcontents stay on the old content.
  - **Label.** `label` says what kind of zone it is (`face`, `object`, `text`, `crop`…), free
    text chosen by the tool that writes it, NULL when it says nothing. Readers filter and group on
    it (a view of faces only).
  - **Zone.** `x0, y0, x1, y1` is the bounding box, always set: crops, overlays, sorts. `polygon`,
    when set, is the exact outline (a mask contour, a rotated box) as a JSON array of
    alternating x, y integers in the same units, at least 3 points, each inside the box. NULL
    means the zone is the box.
  - **Identity is the register.** `content_zones` is to a subcontent what `contents.hash` is
    to a root content: written once, by the commit that creates it, and never changed (not editable
    for now: a new zone is a new subcontent, and a later move of a zone would be a format
    change). Nothing is unique on a zone: two runs that find the same face write two
    subcontents. It stays while the subcontent is deleted or its creation undone, so an undo
    brings the subcontent back with its zone; an erase removes it with the subcontent. It is not logged: the
    log row of a subcontent (table 14) holds `kind`, `hash` null and `size` 0, like any
    content.
  - **Alive.** A subcontent is alive when its own log says so and its parent is alive. When a
    content dies, its subcontents die with it (a cascade, down the whole tree), each as a dead
    row; their values go as owned rows. When it comes back, each subcontent whose own log
    says alive comes back too, with its values. A delete of a subcontent deletes its own
    subcontents the same way.
  - **Detections** are written as values: a detector creates subcontents with a label and sets
    a `weighted_multi_tags` property on them (class and confidence, below).
  - No thumbnails are stored for subcontents. The front crops the root's thumbnail, and a large
    preview crops the original on demand. Vectors live in `vectors.db`, keyed by content id
    (note 02 §2).
  - Totals of a content over its subcontents (count, union of their tags per property) are
    derived columns in the engine, never copied into the content's values: a tag set on the
    content and a tag reached through one of its faces stay distinct.
  - Creating or deleting a subcontent is a commit, logged like any content (table 14), and so
    are its values (2, 5). A detector run and a delete can be undone.
- **Weighted tags.** `weighted_multi_tags` is `multi_tags` with a weight per tag: a cell is a
  list of (tag, weight), the weight a REAL in 0..1 (a confidence, a score). It is stored in the
  tag tables, one row per (cell, tag) with `weight` set; `multi_tags` rows have `weight` NULL.
  A writer refuses a weight outside 0..1, a NaN, or a missing weight on a weighted property,
  and a weight on a `multi_tags` property. The weight is logged in `entity_log.value`: `op` 1
  adds the row with its weight, `op` 2 changes the weight, `op` 3 removes the row. A property's
  dtype never changes (§7 rule 2).
- **Members of a tag.** The rows holding tag T in property P are one covering range of the
  tag table's `tag_id` index: `WHERE tag_id = ? AND property_id = ?` (the index holds the primary
  key). Python `sqlite3` reads 10k members of a 1M-content table in 1.3 ms.
  Loading a column for the members only (a join from the index into the value table) took 5.5 ms
  at 1% of the rows, 101 ms at 30% and 295 ms at 90%, against 183 ms for the whole column: it
  pays below about half the rows. The engine has no sets: splitting a corpus, saving a
  selection or naming a tool's run is app-layer work done with ordinary tag properties.
- **History.** `entity_log` is the one record of which commit changed what: one row per entity
  a commit touched, with `op` and the changed fields. Result tables (every table with a
  `sequence` column except the observed state below) are its replay over active commits and
  carry no `commit_id`. A commit's changes are `WHERE commit_id = ?` (index
  `entity_log_commit`, which also covers the keys alone). An entity's commits are a range of
  the primary key, and its last one is the first active row in descending order. The logged
  entities, keyed with the table ids and key order of §3, table ids:

  | entity | `table_id` | `k1`, `k2`, `k3` | logged in |
  |---|---:|---|---|
  | value | 1, 2 | `property_id`, row id | `value`, native, as stored in the value table |
  | tag row (`multi_tags`, `weighted_multi_tags`) | 4, 5 | `property_id`, row id, `tag_id` | `value`: the weight, NULL for `multi_tags`. `op` 1 adds the row, 2 changes the weight, 3 removes it |
  | instance | 10 | `id` | `changes`: `key`, and `contents`, the whole list in order as `[content_id, file_id]` pairs (`file_id` `null` when none) |
  | file | 11 | `id` | `changes`: `folder_id`, `content_id`, `name` |
  | folder | 12 | `id` | `changes`: `source_id`, `parent`, `name` |
  | file source | 13 | `id` | `changes`: `dtype`, `name`, `root_url`, `metadata` |
  | content | 14 | `id` | `changes`: `kind`, `hash` (hex; `null` for a subcontent), `size`. `op` 1 creates it (once per content, ever), `op` 3 deletes it. A subcontent's zone is in the register `content_zones`, not in the log |
  | property, property group, tag, tag list | 20–23 | `id` | `changes`: every column but `sequence` |

  Unused key parts are 0, never NULL. A value row stores its value natively in `value`, not
  as JSON: values are 99% of the log, so this keeps the table small and makes an owner range
  read as fast as a column load (§5). `changes` is a JSON object only for the few multi-field
  entities. Compaction folds old commits into commit 0, the baseline (§7 rule 11).
- **Contents are logged like any object, created once.** A `contents` row is a content,
  known by its hash. `Writer.register_contents(hashes)` only reads: the id of the row that
  holds the hash (alive or dead), else a new id, taken like a reserved id; it writes no row. The
  commit that carries the hash creates the content, `Create(CONTENTS, id, {kind, size, hash})`,
  logged as `op` 1 with `kind`, `hash` and `size`: the id must be new (no row, no log row) and
  no row may hold the hash. Two callers that registered one new hash get two ids; the first
  commit wins, the other gets `ContentHashTaken` and resolves its payload again (the hash then
  names the winner; its own id stays a hole). Files and instances **reference** an alive content
  by id: there is no assertion, and at most one `op` 1 per content, ever (a second import of an
  alive picture logs only its files and instances). Callers name contents by hash in a payload:
  `placeholders.resolve` drops the `Create(CONTENTS)` of an alive one, keeps the create (with
  the hash) of a new one, and refuses a payload that names a dead one (`DeadContentError`): only
  undo or redo brings a dead content back. A content is alive when its last active row is an
  `op` 1, so undoing the import that created it deletes it, and the files and instance entries
  later imports hung on it are hidden with it (replay order) until a redo. Observed state is not
  logged (below).
  A subcontent is created with `Create(CONTENTS, id, {parent_id, label, x0, y0, x1, y1,
  polygon})`, its id reserved (`reserve_ids('contents')`, or a placeholder): the commit writes
  its `content_zones` row and logs `op` 1 with `kind` (its parent's), `hash` `null` and `size`
  0. The id must be new; a second create of it is refused like any other.
- **Ids.** Id 0 is never used, so the engine can use 0 for "none" at every level (note 05 §2).
  The one exception is `commits` row 0, the baseline, inserted once with `data.db`.
  Every id comes from the table's `AUTOINCREMENT` counter, except the reserved system ids below.
  A writer never picks an id: every create names its id, reserved in advance (§7 rule 4; the
  allocation routes of note 08 §2) or chosen by the caller (a CSV row's id).
- **Reserved system ids.** Ids 1–1000 of `properties` and of `tag_lists` are reserved for
  system rows: the system properties (width, height, format…). Ids 1–3 are retired, never
  reused. Their ids are fixed by one constant table in the code, part of the format:
  never renumbered or reused. `data.db` is created with `sqlite_sequence` at 1000 for both
  tables, so user rows get ids from 1001. System rows are written when `data.db` is created, under
  commit 0; a later version that adds a system row inserts it at project open, also under
  commit 0. A writer refuses to create, change or delete a row with a reserved id through a
  commit, so "delete every user property" (a project cleanup) is `id > 1000` and cannot reach
  a system row. Only the code writes `data.db` (§7); plain SQL is for reading.
- **Observed and decided state.** `files.status`, `files.size`, `files.mtime`
  and `folders.status` are written by scans and failed reads. They are the current facts about
  files; the scan history (`scans`, `pending_changes`, which scan found a file or set a
  status) is app state in `project.db` (note 02 §3). They take a `sequence` like any write, so
  the engine sees them, but they have no `entity_log` entry and an undo never restores them.
  Everything else is written through commits.
- **Deletes and erases.** A **delete** is an `op` 3 in a commit: undoable, and the object keeps
  its row (dead), its id, its keys and its history. Removing anything from the project, by any
  action, is a delete. An **erase** removes the row, its log rows and the rows that hang on it
  for good, outside commits, and leaves no record: an erased object is forgotten
  (below, dead rows). Only compaction, *erase deleted* and *erase commit* erase (§7 rule 11).
  A deleted row takes the rows it owns with it (§3, table ids). Every delete is undoable:
  values, properties, property groups, tags, tag lists, subcontents, instances, files, folders,
  file sources and contents.
  - **A delete is a commit.** It logs the deleted row only, not the rows it owns. Undo
    re-inserts the row with its old id and re-resolves the rows it owns from `entity_log`,
    whose rows from the commits that wrote them are still active: an undone instance delete
    brings back its values, an undone content delete the content's values and subcontents.
    Deleting a property logs one property row, whatever its number of values. One user action
    is one commit, so one undo step: a request that deletes instances and properties together
    (`/commit/delete`, a `DeleteCommit`) writes them in one commit (`Writer.remove` takes the
    action's other writes).
  - **Files, folders and file sources are deleted per row.** A folder delete logs and marks
    dead each of its subfolders and files; a file source delete does the same for its folders,
    in the same commit. A file delete says the content, or that copy of it, is not wanted: the
    same commit deletes the contents left with no alive file (content deletes, below), so one
    undo brings everything back. A file pointed to another content leaves its old content
    the same way. A scan never deletes a missing file; a user who deletes one deletes it like
    any file, with the same rules. While its content stays, an instance keeps its entry and the
    entry's hint to the deleted file.
  - **Instance deletes** never touch contents: a content lives without instances.
  - **Content deletes.** A delete is never refused: what uses a deleted content follows it in
    the same commit, so one undo brings everything back. Its files are deleted. Each instance
    that holds it gets its list without it (an update of `contents`, positions closed up), and
    an instance left with an empty list is deleted. A value written in the same commit on a
    row the commit deletes is dropped, not refused. An undo or redo that removes a content
    (an import undone) does not delete instances: it leaves the content out of their lists
    (replay order, below), and an instance may stay alive with an empty list until the
    content comes back. The content's thumbnails
    in `media.db` and vectors in `vectors.db` stay until it is erased, so an undone delete finds them. A scan
    that finds a deleted content again (same hash, any place) leaves it out and reports it:
    only undo or redo brings it back. Once erased, its hash is free, and a scan creates the
    picture under a new id.
  - **References.** A file must point to an alive content, and every content in an instance's
    list must be alive: a commit whose result breaks this is refused; an undo or redo leaves
    the file or the list entry out instead (replay order, below). A `file_id` in an instance's
    list is a hint and may name a deleted file.
    A property's `property_group_id` and a tag's `parents` may also name a deleted row: the
    row keeps the id, readers hide it (the group reads as NULL, a dead parent is left out),
    and the undo of the delete brings the link back. The delta re-sends the rows that name a
    group or tag that came back. A write may keep such a reference, never set a new one.
    Undoing the commit that created a row (an import's instances) is an undo like any other.
  - **Dead owners.** While a row is deleted, or not created because the commit that created
    it is undone, re-resolution skips the rows it owns. Undoing an older commit that set a
    value of a deleted property writes nothing. The value comes back with the property, if
    its deletion is undone. A subcontent's owner is its parent (`content_zones.parent_id`). A
    value has two owners, its property and its content or instance, and is skipped while either
    is dead. A `tag` cell whose resolved tag is dead
    is empty: it does not fall back to an older tag.
  - **Replay order.** An undo or redo is never refused for what other commits built on the
    commits it flips. The result is what the enabled commits give in commit id order, and
    what hangs on something not shown is left out until it shows again:
    - a folder shows when its chain of parents reaches the root of its source through alive
      folders of that source, and the source is alive. Undoing a folder's creation, or its
      source's, hides the folders and files others added under it; redoing it brings them back
      with every change made to them meanwhile;
    - a file shows when its folder shows and its content is alive;
    - an instance's list leaves out the contents that are not alive (a content delete redone),
      and takes them back when they are;
    - **folder cycles.** Folder moves undone and redone in another order can leave a cycle. No
      folder of a cycle reaches its root: all of them are hidden, with their subtrees, until a
      flip opens the cycle;
    - **tag cycles.** Tags have no root, so a cycle is cut, by lowest id: the links of a tag
      list are taken by child id, then parent id, and a link is kept unless the links kept
      before it already lead from its parent up to its child. A tree loses nothing; a cycle
      loses the link that closes it. A write that closes a cycle is not refused: the log keeps
      the intent (writes and flips alike), `tags.parents` holds the kept links, and the cut link
      comes back when the cycle opens. `tags.parents` never holds a cycle. Each cut link is a
      `hidden_links` row (owner: the parent), a cache the log gives back, not a decision. A
      link's fate depends only on its cycle group (the tags on a cycle with it), so a pass
      works out only the groups above the tags it touched and those holding a cut, in one walk
      up their parents, never a whole list. A touched tag's stored `parents` are its logged
      ones, so its old cut rows are ignored for that pass. A tag or list that dies takes its
      cut rows with it. Under 1 ms a commit, cycles included, at 1M tags (one list or 1,000);
      replaying the whole list instead costs about 2 µs a tag (2.3 s at 1M), and replaying
      only lists flagged as holding a cut keeps that cost on a list for as long as its cut
      lives. Writes that move no tag pay nothing. The UI keeps a user from dragging a tag under its own
      descendant; that is a hint, not an engine rule. Only a tag naming itself is refused.

    Each link left out is a `hidden_links` row (owner: the folder, source or content it hangs
    on, or the cut tag parent), so the resolver finds what to bring back when the owner
    returns; it is never logged. A hidden row is not alive for a writer: a write cannot
    change it or add under it. A commit is held to the plain rules: one that would hide a row
    that shows, or cut a tag link, is refused (`ConflictError`). A unique key taken
    meanwhile (an instance key, a folder or file name in its parent, a source's root) refuses
    the undo or redo (below, dead rows: only undo and redo revive). Compaction keeps hidden rows as they are: they are alive by their
    own log. A row hidden on an owner that a compaction drops (its creation undone below the
    horizon) or `erase_deleted` erases stays hidden for good: the owner's row is gone and the
    AUTOINCREMENT counter never hands its id out again, so no new row can take it.
  - **Deleted contents and subcontents.** While a content is deleted, its subcontents and
    their values are skipped (dead owner), including subcontents of a commit that is undone at
    delete time and redone later. An undone content delete finds the content's subcontents in
    the register (`content_zones_parent`, down the tree), resolves each from its own log, then
    their values as below.
  - **Finding the owned rows in `entity_log`** (undo of a delete):
    - a property is `k1`: one range of the primary key, `table_id = ? AND k1 = ?`, per value
      table;
    - a content or instance is `k2`: one short range, `table_id = ? AND k1 = ? AND
      k2 = ?`, per property of its mode;
    - a tag in `multi_tags` cells is `k3` (only needed for a vacuumed tag: §3, hidden rows):
      the partial index `entity_log_tag`. The query must
      repeat its condition, `WHERE k3 = ? AND k3 > 0`, or SQLite scans the whole table. The
      condition is `k3 > 0` and not `table_id IN (4, 5)`: they select the same rows, but
      the `IN` form slows every insert, value rows included, by about 0.8 µs (§5);
    - a tag in `tag` cells is a value: one range `table_id = ? AND k1 = ?` per `tag` property
      of its tag list, keeping the rows whose `value` is the tag. It is bounded by those
      properties' sizes, not indexed, and tag deletes are rare;
    - the tags of a tag list are found by reading the `table_id` 22 range and filtering on
      `changes`: the table is small;
    - the subcontents of a content are its `content_zones` rows (index
      `content_zones_parent`), alive, deleted or never created: each re-resolves from its own
      log (one range `table_id = 14 AND k1 = ?`), and its values as for any content;

- **Dead rows.** No row is removed from an entity table, except by an erase. Each of the 13 result tables has
  `deleted` (0 alive, 1 dead). There are no views: every reader filters `deleted = 0` itself,
  with its alias, and a query that reasons about every row ever used says `-- any row`.
  - **A death is an update.** A delete, an undone create and a row that replay order hides set
    `deleted = 1` and stamp `sequence`. The other columns keep their last alive values,
    unique keys included: the unique indexes are full, so a dead row's key is never taken again
    (delete persists everything; only an erase, which removes the row, frees it). A birth or a
    revival is an upsert on the id that sets `deleted = 0`; a revived file or folder gets the
    "unknown" observed values, a revived tag a new `born`.
  - **Ids stay taken.** Every id that has a log row has a base row, alive or dead, so the
    primary key alone refuses its reuse (§7 rule 4); an erased id has neither: the AUTOINCREMENT counter keeps
    it from being handed out again, and a create that names it takes it (§7 rule 4). A create whose commit hides it from the
    start (its folder, parent or list dead) writes its dead row. A migration backfills a dead row for each logged id without one
    (`ensure_dead_rows`), from its last alive state, with `sequence` 0.
  - **Owned cells.** A cell that dies on its own (a clear, a tag removed from a list) is a dead
    row. A cell whose owner dies is removed: the owner's dead row stands for it (§3, table ids).
    Dead cells are erased at project open and below the fronts' sequence (§7 readers rule 4);
    dead entity rows never are.
  - **Erase forgets.** Every erase returns the ids of the contents it erased (`Compacted`,
    `Erased`): data.db touches no other file, and the project drops their images and vectors
    (`Project._drop_contents`; project.db's `erase_pending` flag covers a stop in between).
    The row is removed with its log rows, the rows that hang on it (values,
    tag cells, a content's `content_zones` row, an instance's `instance_files`, its own
    `hidden_links`). Its keys (file and folder location, instance key, hash) are free: the same picture
    found again gets a new id. Its id is not handed out again only because the AUTOINCREMENT
    counter (`sqlite_sequence`) never goes back; nothing lowers it (the erase raises it to the
    id if it lay below). A compaction fold of an entity never created at H (its creation undone)
    is an erase too. NULL keys remain only in dead rows backfilled from a migrated history whose
    key a later row already took (`ensure_dead_rows`, the resolver's `_dead_rows`).
  - **Erase cascades by reference** (every erase path: the fold of a never-created entity,
    `erase_deleted`, `erase_commit`). What refers to an erased object goes with it or forgets
    it, so no undo, redo or flip brings back the object or any reference to
    it. Erased with it: a source's folders, a folder's subfolders (transitively) and files, a
    content's files (any state), a tag list's tags. A holder of a location reference
    (`folders.parent`, `files.folder_id`, `files.content_id`) is erased when its row (alive or
    dead) names the erased object or it has no row; else it was moved away and its log forgets
    the object (an update loses the field, a create or marker takes the next value the log
    gives it). Stripped, holder kept: soft references (`property_group_id` and `tag_list_id`
    become NULL, `tags.parents` lose the tag) and an instance's list (the erased contents leave
    its `instance_files` and every logged list, an erased file's hint becomes None). An
    instance whose current list is left empty is erased; a past list left empty stays empty.
    The `hidden_links` the erased row owns go (`compaction._add_gone`, `_strip_references`).
  - **Only undo and redo revive.** A new commit never turns a dead row alive: the writer
    refuses a create on any used id, and the strict resolver checks it (`_refuse_revive`). An
    undo or redo that would give a row back a unique key another row holds (alive or dead: one
    commit renamed A away from k and created B at k, then is undone) is refused before anything
    is written, with a `ConflictError` naming the key and the holder.

### Table ids

`table_id` names a table in `entity_log`, and a dead row in the delta, which store its key in k1..k3 in
the order below, with 0 for an unused part. The values are fixed constants, defined once in
the backend and in the plugin API. They are part of the file format: never renumber or reuse
one, only append. Gaps group the tables by kind. 0 and 3 are unused, so a missing value can't
pass for a real table.

| `table_id` | source table | k1 | k2 | k3 |
|---:|---|---|---|---|
| 1 | `instance_values` | `property_id` | `instance_id` | |
| 2 | `content_values` | `property_id` | `content_id` | |
| 4 | `instance_tag_values` | `property_id` | `instance_id` | `tag_id` |
| 5 | `content_tag_values` | `property_id` | `content_id` | `tag_id` |
| 10 | `instances` | `id` | | |
| 11 | `files` | `id` | | |
| 12 | `folders` | `id` | | |
| 13 | `file_sources` | `id` | | |
| 14 | `contents` | `id` | | |
| 20 | `properties` | `id` | | |
| 21 | `property_groups` | `id` | | |
| 22 | `tags` | `id` | | |
| 23 | `tag_lists` | `id` | | |

Not listed: `instance_files`
(part of its instance: logged in the instance's row, synced through `instances.sequence`, gone
with the instance's death), `commits`, `entity_log` and `sequence` (not delta-synced). `contents` (14) is logged like any
object (§3, history). 6, 7, 8 and 15 are retired (tables of older layouts): never reuse them. `content_zones` has no table id: it is a register, never logged
nor in the delta (§3 notes, subcontents).

**One rule for owned rows: a row's dead row stands for every row it owns.** The writer removes
the owned cells in the same transaction, with no dead row and no `entity_log` row of their own.
A reader that sees the owner die drops the owned rows and cells it holds. Ownership is
transitive: a row owned by an owned row goes too.

A reader that did not look in between sees an owner that died and came back as alive only (§7
readers rule 2). What it must learn then is which owned cells are now empty, and dead cells say it:
a cell already dead when its owner dies keeps its dead row, and when an undo or redo brings an
owner back, each of its cells the log leaves empty gets one. They go with the other dead cells (§7
readers rule 4).

| owner | owns |
|---|---|
| `contents` | its `content_values` and `content_tag_values` rows; its subcontents die with it (each a dead row of its own: §3 notes, subcontents) |
| `instances` | its `instance_values` and `instance_tag_values` rows, its `instance_files` rows |
| `properties` | its value and tag rows, in the content and instance tables |
| `tags` | its rows in the two tag tables, and the `tag` cells holding it (value tables, in the `tag` properties of its tag list): **hidden, not deleted** (below) |
| `tag_lists` | its tags |

**Hidden rows: a dead tag keeps its rows.** When a tag dies (deleted, its list deleted, its
creation undone), its tag rows and the `tag` cells holding it stay in the result tables, and
when it comes back nothing is written either: deleting or undoing a tag list of 2000 tags over
4M cells takes ~0.01 s instead of seconds (writing 4M rows back costs ~8 s even in Rust, since
SQLite has to update the indexes). The resolver keeps hidden rows resolved like any other
(an undo touching one rewrites it), so they are always what the log says.

- **Readers hide them** with one condition, `table_ids.hidden_cells`: a tag row whose
  tag is dead in `tags`, or a `tag` cell holding an integer ≥ 1 that is the id of a dead tag (a
  value that is no tag id at all stays visible, as invalid). Every read of cells uses it:
  column loads, tag members, the delta, plugin reads and the writer's reads of current cells (a
  hidden row is no value: clearing a cell does not log the removal of a dead tag). The
  `+tag_id` form keeps SQLite on the primary key. It costs nothing measurable (`tags` is small).
- **The delta.** A front drops a dead tag's cells (the tag's dead row). `tags.born` is the sequence
  a tag was created or last came back at (a rename keeps it): `changes_since` also returns the
  cells of the tags born in the window. A `tag` cell that holds a dead tag reads as NULL (emptied).
- **Vacuum.** Hidden rows take disk space until `vacuum` (datadb/vacuum.py) removes the rows of
  every dead tag, with no sequence, and puts each such tag in
  `vacuumed_tags`. If a vacuumed tag comes back, the resolver rebuilds its rows from the log,
  as above. Compaction ends with a vacuum, and a fold that erases the log rows of a hidden
  cell deletes the row and marks its tag the same way (§7 rule 11).
- `replay(conn, hidden=True)` and `result_rows(conn, hidden=True)` compare hidden rows too.

A delete of 100k contents with 20 properties marks 100k rows dead, not 2M: their values are
removed. A deleted content's subcontents are marked dead each, since they are contents. Deleting
a property of 1M values marks one row. Deleting 1M subcontents marks 1M. The undo cost of a
delete is in `entity_log` (§5, history).
Folders and file sources own nothing: their deletes are per row (§3, deletes).

Reading the deletes of one column since a reader's sequence:

```sql
SELECT instance_id FROM instance_values
WHERE sequence > ? AND deleted = 1 AND property_id = ?;   -- index instance_values_dead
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
| `number` | INTEGER or REAL, native | `f64` | |
| `checkbox` | INTEGER 0 / 1 | one byte | SQLite stores 0 and 1 in the row header, with no payload bytes |
| `date` | **INTEGER, unix ms** of the wall-clock time read as UTC (note below) | `f64` ms, exact below 2^53 | removes the per-cell ISO parse |
| `color` | INTEGER | `f64` | |
| `text`, `url`, `path`, `image_link` | TEXT, raw UTF-8 | `u32` codes into a string dictionary | no JSON unquoting. Interning stays (150–200 ms at 1M distinct, `bench/collection` README, Load) |
| `tag` | INTEGER tag id in `content_values` / `instance_values` | CSR, one tag per row | one cell is one entity, so it resolves like any value. The tag must be in the property's tag list. Deleting a tag finds its `tag` cells with `WHERE value = ?` inside each `tag` property's range |
| `multi_tags` | `content_tag_values` / `instance_tag_values` rows, `weight` NULL | CSR | property-first key, one row and one entity per (cell, tag) |
| `weighted_multi_tags` | the same rows, `weight` REAL 0..1 | CSR, plus one `f32` weight per entry | as `multi_tags` |
| content id (system) | `content_id` INTEGER in `files` / `instance_files` / `content_zones` / value tables | `u32` content id, used as the slot | the id comes from SQLite, so there is nothing to intern. Hex hashes only for the API, built on demand |
| instance contents (system) | `instance_files` rows, in `position` order | CSR instance → content ids, in order | one scan of the table in key order; the first content is the one shown when the UI shows one |
| `folder`, `id`, `size`, `mtime`, `created_at`, `status` | INTEGER in `files` / `instances` / `contents` | integer columns | |
| instance file hints | `file_id` INTEGER in `instance_files` | `u32` per entry, beside the file ids | 0 for NULL |
| file `name`, instance `key` | TEXT in `files` / `instances` | string dictionary | |
| `width`, `height` | INTEGER in `content_values` | `f64` | system values of image contents, as `number` |
| zone (system) | `content_zones` rows of the alive subcontents: `parent_id`, `label`, four INTEGER coordinates, `polygon` | per subcontent: `u32` parent id, label code, four `u16`; CSR content → subcontent ids | one join of `content_zones` with `contents`. A subcontent's cells are in the content columns, like a root content's |

**Date values are pure data.** The data is expected to be normalized to one time zone before
import. A `date` stores the wall-clock time as written, encoded as the unix ms of that time read
as UTC: "2024-05-03 14:00" is the unix ms of 2024-05-03T14:00Z. No time zone is applied
anywhere, not in the engine and not in the front, so a date shows, sorts, filters and groups
into day / month / year buckets exactly the same in every front configuration. EXIF dates
(local time with no zone) import as written. `commits.timestamp` is different: it records when
a write happened, so it is a true instant in UTC ms.

## 5. Measured on the 1M bench db

Same synthetic data as `results/load/1000000/data.db`, rebuilt with the value tables above
(`page_size=8192`). The timings are for the
scan query alone, through the `sqlite3` CLI (`count`, `max(id)`, `max(value)` over the range),
so read the ratio rather than the absolute time. The Rust decode savings come on top of these.

| | rows | text format | this layout |
|---|---:|---:|---:|
| text column (p1) | 920k | 96 ms | 68 ms |
| number column (p3) | 950k | 80 ms | 54 ms |
| date column (p5) | 950k | 91 ms | 56 ms |
| checkbox column (p6) | 900k | 86 ms | 52 ms |
| tags column (p7, the only tag property) | 2.49M | 186 ms | 151 ms |
| value tables + indexes on disk | | 356 MB | 181 MB |
| tag tables + indexes on disk | | 142 MB | 97 MB |

- Scalar scans are 30–40% faster and the tables are half the size.
- The bench has one tag property, so the text format's full-table scan reads only that
  property's rows anyway. With *k* tag properties, it reads *k* times more rows than it keeps.
  This layout always reads just its own range.
- Estimated end to end in the engine at 1M, from the load bench's breakdown: date ≈ number
  (−45 ms from no parse), `base` down by the hash interning that integer content ids remove
  (≈150–200 ms of 276 ms).

### History

A synthetic history at 1M contents: 9.0M log rows in 161k commits. It has four 1M-row value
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

### Large operations

Python `sqlite3` through the engine (`Writer`, `compaction.compact`) on the bench's 1M db
(1M contents, files and instances, seven values each: 1.36 GB, 12.5M log rows). Apple M4 Pro,
64 GB, SQLite 3.50.4. Median of 3 runs. To reproduce:

    panoptic_back/.venv/bin/python bench/collection/py/datadb_bench.py --n=1000000 \
        --only=subcontents,history,contention --work=<dir>

**Delete of a 1M-subcontent detector run** (B13): one subcontent per content, then one commit
deleting all of them (one dead row each), then undo and redo of that commit.

| step | time | peak WAL | `entity_log` rows added | data.db after (before: 1.52 GB) |
|---|---:|---:|---:|---:|
| delete, one commit | 9.8 s | 149 MB | 1,000,000 | 1.56 GB |
| undo | 8.0 s | 39 MB | 0 | 1.56 GB |
| redo | 5.5 s | 38 MB | 0 | 1.56 GB |

- Each delete adds 1M log rows and about 46 MB to the file; undo and redo add no log row.
- Creating subcontents in one commit is linear in their number: 1000 take 0.02 s, 4000
  0.06 s, 16,000 0.25 s, 64,000 1.04 s (a fresh file, one root per subcontent). The bench
  creates the 1M run as a group of 1000-row commits (82 s for 1M).

**Compaction at 90% of the commits** (B14): the 1M import (20 commits of one group), then
10k UI commits (value edits of 1–5 cells on a hot set of 2% of the instances, tag changes,
instance deletes, 5% undone); compaction up to the commit at 90% of the commits.

| | `entity_log` rows | data.db | commits |
|---|---:|---:|---:|
| before | 11,535,455 | 1.363 GB | 10,005 |
| after compaction (15.4 s) | 11,502,609 | 1.363 GB (0.6 MB free pages) | 3,458 |
| after compaction and `VACUUM` (2.5 s, on a copy) | 11,502,609 | 1.217 GB | 3,458 |

- The log loses 0.3% of its rows and the file does not shrink. A folded entity keeps one log
  row, and an import already has one row per entity, so a history made of one large import
  and small edits keeps almost all its rows. Of the folded commits, 2,458 stay in `commits`
  as frozen (`undoable = 0`) because they still hold such rows.
- `VACUUM` gives back 11% (146 MB), from denser pages, not from free pages.

**One-cell UI write during a 1M-row plugin commit** (B15): a plugin process commits 1M values
of a new number property through `Writer.commit` on its own connection; the UI side writes one
cell every 10 ms through `Writer.commit` on another connection. The plugin API does the first
row today (rule 10: one commit, one transaction); the second is a `CommitGroup` of 50k-row
commits.

| plugin write | plugin commit time | UI writes during it | p50 | p95 | max | waited the whole commit |
|---|---:|---:|---:|---:|---:|---:|
| one commit (today) | 5.9 s | 2 | 4.9 s | 5.8 s | 5.8 s | 1 of 2 |
| 20 commits of 50k, one group | 7.1 s | 5 | 1.1 s | 3.1 s | 3.1 s | 0 |

- With one commit, a UI write waits for the whole plugin transaction: 5–6 s, not the 1.4 s
  rule 10 assumes. The transaction holds the lock while the writer builds and resolves the
  1M changes in Python.
- In batches, a UI write still waits 1–3 s: the plugin starts its next batch at once and
  usually takes the lock before the waiting writer's busy handler retries, so one UI write
  spans several batches. The whole plugin write takes 20% longer.

## 6. Rejected options

- **Column snapshot cache.** The idea was to store each built column as a blob and read it on
  open instead of the value rows. Measured by `bench/collection/cache.sh` on cold files at 1M:
  a whole project open goes from 2.03 s to 636 ms. It is not used, for two reasons. The db gets
  opaque blobs that outside scripts and SQLite browsers cannot read. Any write, including an
  outside one, must also invalidate the cache, which needs triggers and version checks.
  Columns are always loaded from the value tables.

- **One value table per property type** (`v_number REAL`, `v_date INTEGER`, `v_text TEXT`…).
  Measured at 1M: size, column loads, writes, undo, redo and SQL queries all within ±5% of this
  layout. SQLite stores each value's serial type in the record header, so an INTEGER takes the
  same bytes in an `ANY` column as in an `INTEGER` one. The split would cost 30 value tables
  instead of 6, routing by dtype in the writer, resolver, compaction, reader and plugin API,
  and a migration for every new dtype. Typed columns in one table (`i`, `r`, `t`) are 2% larger
  for no gain. One table per property drops `property_id` from the key (−20% size) but needs DDL
  per property and a catch-up cost linear in the number of properties.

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
   subcontents, imports, the decided part of a scan, report options, plugin results) must insert
   one `commits` row and one `entity_log` row per entity it writes, with the logged columns
   of §3. The log holds the intent, not a diff against the stored state: a value set, a tag
   added or removed, a field an update gives is logged even when the stored state already
   says so, so it outlives the undo of an older commit that said the same (two users add
   one tag: one undo leaves it). Fields set at creation (a property's mode, dtype, tag list
   and system key, a tag's list, a folder's source) never change: an update may re-send one
   unchanged (not logged), a change is refused. A property of another dtype is a new property
   (a copy), not an update. A commit is a set of
   writes in no order; a row both written and deleted in one is refused. A value written without its log row is lost the next time an undo or redo
   re-resolves that entity. A large write of a backend task (an import) may split into
   several commits of one `group_id`, undone as one. A plugin call is always one commit
   (rule 10).
3. **Every delete leaves a dead row** (`deleted = 1`, the commit's sequence), except the cells
   its owner's dead row stands for, which are removed (§3, table ids).
4. **Ids are given, never picked by the writer.** A commit creates a row with `Create(table,
   id, fields)` and changes one with `Update`; an undo re-inserts a row with its old id. A
   create is refused when the id is in use: its base row exists, alive or dead (deleted,
   creation undone), or it has log rows. An erased id has neither, so it is not in use: a
   create that names it (the CSV importer, a plugin) takes it, by design. Only the counter,
   which never goes back, keeps a reservation from handing it out again. A create with an id above the
   table's `sqlite_sequence` value moves it there. An update is refused when the row is not
   alive. Ids come from a reservation: one write transaction without a sequence (no reader
   sees it) that reads the table's row in `sqlite_sequence` (inserting it with the table's
   largest id, or 0, when it is missing), adds *n*, and hands out the *n* ids above the old
   value. A reserved id that is never used is a hole, like a deleted id. Callers that name new
   rows by placeholder (negative) ids, such as the front's upsert body, have them resolved to
   reserved ids before the writer (`placeholders.resolve`); the writer refuses a placeholder.
   Root content ids come from `register_contents(hashes)`, in the same kind of transaction: the
   id of the row holding the hash, else a new id, with no row written. The commit carrying the
   hash creates the content (§3 notes); a lost race on a new hash is `ContentHashTaken`. An id
   or unique key held by any row, alive or dead, is never created again; only an erase (which
   removes the row) frees a key, and an id for an explicit create; no erase lowers a counter. At most one `op` 1 per entity.
5. **Observed state** (§3 notes: status, size, mtime) is written without a commit, still with
   a sequence. Scan bookkeeping goes to `project.db`, outside `data.db` sequences.
6. **Short transactions.** A writer holds the write lock only while it writes, never while it
   computes. Every connection sets `busy_timeout` (§3, file settings), longer than the largest
   plugin transaction (rule 10).
7. **Undo and redo** belong to the backend: they flip `commits.active`, re-resolve the touched
   entities from `entity_log`, and write the result rows, dead ones included, under a new sequence.
   A new commit clears `redoable` on the undone ones of its author. A commit with
   `undoable = 0` (the baseline, and the commits a compaction is folding, rule 11) is never
   flipped. The undo and redo picks
   and the redo clear read the partial indexes `commits_undo` and `commits_redo`. Re-resolution skips the rows of a dead owner (§3, deletes).
   A flip follows replay order (§3 notes): what hangs on what it removes is hidden, not
   refused; only a unique key refuses it (`ConflictError` naming the key and the row holding
   it, nothing written). A dead row keeps its key, so the writer keeps a key held while a flip
   could give it back: a rename's old keys stay held while any commit that set them is not
   compacted, active or not, for every author (no per-author freeing: `set_commit_active` can
   re-enable any commit). The renamed rows are found through the update rows of the log
   (partial index `entity_log_update`), so a create pays nothing when nothing was ever
   renamed. Only flips revive dead rows.
8. **Deletes are commits** (§3, deletes), including instance, file source and file deletes.
   No writer drops `entity_log` rows or erases data outside compaction (rule 11: history
   only, and never-created entities) and *erase deleted* (the explicit permanent erase), and
   no delete sets `undoable = 0`.
9. **Typed values.** A writer must check each value against its property (§4, note 05 §3.2)
   before it writes, so a TEXT never lands in a number column.
10. **A plugin call is one commit.** The plugin API buffers the call's writes; ids for new
    rows (properties, tags, subcontents) come from a range reserved by rule 4. When the function
    returns, it writes them with the backend's own writer (`Writer.commit`, synced into the
    SDK) as one ordinary commit, `source = 'plugin:<name>'`, the call's user as `author`, in
    one transaction with one sequence, then sends `db.changed` so the backend catches up. A
    call that fails or is cancelled writes nothing. In-process plugins go through the same
    `Writer.commit`.
    - The commit id is taken at the end of the call, so the plugin's value wins over a user
      edit made to the same cell during the call (the newer commit wins).
    - At 1M values the transaction holds the lock for 5–6 s through `Writer.commit` from
      Python, and a UI write waits for all of it (§5, large operations). The front's
      optimistic overlay (note 08 §2) hides the wait.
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
      and below the first commit of every write
      unit still running (an import, a plugin action call). A write that would join a group
      whose commits were compacted finds no such commit and is refused; its unit starts a new
      group.
    - **One write transaction** (`BEGIN IMMEDIATE`) holds the whole
      compaction: horizon, fold, the erases and cascade of the fold, and the end. A crash or an
      error rolls it all back: no half-done state, nothing to resume. Readers keep reading
      (WAL); writers wait for it (bench B12 measures how long). `baseline.pending` stays NULL;
      a file left with one by the old batched compaction is folded up to it at project open.
    - **Fold**, every entity, in batches of keys inside that transaction. Each entity with log rows in
      (`baseline.horizon`, H] is resolved from its rows at or below H: the baseline row and
      the active commits. Its rows at or below H are replaced by at most one row under
      commit 0:
      - alive at H: an `op` 1 row, `value` natively for a value or a weight, `changes` with
        every logged column for the other entities;
      - **deleted** at H (alive once, then deleted; tables 10–14, 20–23): an `op` 3 row
        with `changes` holding its last state, the *marker*. Its id stays taken (a create on
        an id with log rows is refused) and a CSV import reports it as deleted. What it owns
        folds like any row, and the resolver hides it while its owner is dead;
      - a value cleared, or a tag removed from a cell: no row;
      - **never created** at H (its creating commit undone): no row, and its dead row is
        removed as by an erase (with what hangs on it; a content's id reported).
      Rows above H are not touched.
    - **Owners never created at H** can never come back. The entities they own join the
      fold even when they have no row in the window (an earlier compaction may have folded
      them into commit 0), and are erased with every row they have, above H too, with the
      commits this leaves empty. A tag list brings its tags, a tag its tag rows and the `tag`
      cells holding it, an instance, a property or a content its values. Without this, these
      rows would resolve onto a new row that later takes the same id. The rows an owner owns
      are folded before the owner, so the owner keeps its log rows until they are folded.
    - **Contents** fold like any object: alive at H, one `op` 1 row; deleted at H, a marker
      with its hash and size, and its images and vectors stay (a scan of the same picture leaves
      it out). One whose creation was undone is never created at H: erased (its row
      removed), what it owns erased with it; the same picture scanned later gets a new id.
    - **Unused contents.** After the end, the alive contents nothing uses or remembers are
      erased: their row and log rows go, and the hash is free. Unused means no file, no
      instance, no log row above commit 0, no subcontent, no value, and no file or instance log
      row naming it. Subcontents are never swept as unused (a zone is kept for itself); they are
      erased with their root content, `content_zones` row included. The caller names the
      contents it still needs, and they stay: the Project passes the old contents of the
      pending changes of `project.db`. A file whose content changed on disk leaves its old
      content alive with no file; nothing else removes it.
    - A fold does not change how any entity resolves. It writes no value table and no dead
      row. It takes no sequence, unless its erases remove or rewrite a row readers see (an
      alive holder erased by reference): see *Erase and delta clients* below.
    - **End**, in the same transaction: delete the `commits` rows in (`baseline.horizon`, H], then
      `baseline.horizon = H` and `pending = NULL`. The clients get `data.changed` with
      `history` set (note 08 §4).
    - Folding an entity twice changes nothing.
    - **Erase and delta clients.** An erase removes rows outright, so `changes_since` cannot
      report them. Every erase path (fold, *erase deleted*, *erase commit*, the unused sweep)
      sets `erasure.horizon = MAX(horizon, S)` in its transaction, where S is:
      - for a row that was already dead, the sequence of its dead row. A client at S or above has
        seen the delete; one below it can no longer learn it. The erase takes no sequence;
      - for a row alive at the erase (an instance left with no content, an alive file of an
        erased folder, a reference cleared in an alive row, an unused content), a sequence the
        erase takes.

      A client whose last sequence is below the horizon must reload (`Reader.stale`): `/delta?since<S`
      answers `reset`. The horizon is in the file, so an erase run by any process resets the
      fronts. Erases are rare and explicit, and a reload is cheap enough. A kept dead row would
      hold the keys an erase frees.
    - **Erase count.** Every fold, *erase deleted*, *erase commit* and unused sweep that removes
      or rewrites `entity_log` or `commits` rows adds 1 to `erasure.count` in its transaction.
      It takes no sequence for it. A call that erases nothing leaves it. A follower that sees
      the count move knows the history was rewritten. A new or migrated file starts at
      `(0, 0)`; a file without the table gets it, with its row, at the first open that
      writes, and reads as `(0, 0)` until then.
    - The log cannot shrink below one row per live entity: a folded 1M import is still 1M
      rows. Compaction saves on entities edited several times and on dead ones.
    - **Erase deleted** (`compaction.erase_deleted`, `Project.erase_deleted`): deletes
      permanently the objects kept as markers (all, or the ones named), with what they own,
      their log rows in every commit. It is no commit and cannot
      be undone; readers see no change, since the objects were already dead (but for an
      instance left with no content, erased by reference). What refers to them is erased with
      them or forgets them (§3 notes, dead rows: erase cascades by reference); a file hidden in an
      erased folder goes with it, whatever folder its row shows. A `tag` cell that
      held an erased tag is cleared, in its row and in every log row holding it: the id of a tag
      with no row would read as a value. The erased rows are removed
      (§3 notes, dead rows: erase forgets): their keys are free, the counters keep their ids
      from being handed out again, and the same picture found later gets a new id.
    - **Erase commit** (`compaction.erase_commit`, `Project.erase_commit`): removes one commit
      (not its group) as if it had never been written: its log rows and its `commits` row. An
      object only this commit created is erased, with what it owns and what refers to it; the
      rows the commit touched are resolved again. Commit 0 and frozen commits are refused. It
      never revives: the objects the commit deleted that are dead now are erased with it.

### Readers

1. **One snapshot per catch-up.** The engine must read `sequence.id` and the changes in one
   read transaction. The version it builds then reflects `data.db` exactly at that sequence
   (note 05 §2). Reading them in separate transactions could stamp a version with a sequence
   whose rows it did not read.
2. **Deletes before sets.** Within one window, a reader applies the dead rows first, then the
   live ones (`reader.dead_rows`, `sequence > S AND deleted = 1` per base table). A row that
   died and came back in the window reads only as alive. The
   same holds for rows: a deleted row that an undo re-inserts with its old id is alive again
   (a delete keeps the row and its id, so it is the same row; only after an erase can a create
   take the id for another row).
3. **Small tables whole.** `file_sources` and the schema tables are re-read whole
   when one of their rows is newer than the reader's sequence. The same holds per instance for
   its content list: an `instances` row newer than the reader's sequence means its whole
   `instance_files` list is re-read, in `position` order, and replaces the old one.
4. **Dead-cell erase** (`erase_dead_cells`) belongs to the Project: the dead value and tag
   cells are erased at project open, and below the lowest sequence every connected front has
   caught up to while the backend runs (`DeltaFloor`). In the same transaction it sets
   `erasure.horizon` to at least the highest sequence of the cells it removed (no count: dead
   cells are not log rows). A reader below the horizon reloads (`/delta` answers `reset`).
   Dead entity rows are never erased this way.

The backend follows changes with one `DataFollower` per open project. It reads
`(sequence.id, erasure.horizon, erasure.count)` in one snapshot after every backend write, and
on a one-second poll for writes from other processes (plugins, tools). It announces a
sequence only when it is above the last one it announced. A sequence that goes down, or a
file replaced by another (another inode), is a reset: every client reloads. A horizon that moves
alone is not announced: `/delta` answers `reset` to the clients below it (rule 4), the others have
nothing to do. A count that moved means the history was rewritten.

