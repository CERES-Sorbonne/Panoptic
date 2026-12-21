# 02: Storage

Status 2026-11-06: proposal. The storage block of the Rust backend (README): the database files,
what each holds, and who reads and writes them. `data.db` has its own note,
[datadb/layout.md](datadb/layout.md); this note covers the other files and the rules
shared by all of them. Sources: today's formats (`panoptic_back/panoptic/core/databases/media`,
`project`, `panoptic`).

## 1. Files

| file | where | holds | written by | read by |
|---|---|---|---|---|
| `data.db` | project folder | the annotated data: images, files, instances, subimages, values, history (datadb/) | backend, plugins | engine, backend, plugins, scripts |
| `media.db` | project folder | derived data: thumbnails, vectors, atlas descriptions, maps (§2) | backend tasks, plugins | web server, engine (maps), plugins |
| `project.db` | project folder | the project's UI and settings: tabs, user defaults, plugin data, config, scan history (§3) | backend, plugins (their own data) | backend, plugins |
| `panoptic.db` | `~/.panoptic` | the install: users, known projects, installed plugins (§4) | backend | backend |
| `atlas/*.png` | project folder | atlas sheets, plain image files | backend tasks | web server |

All files are SQLite in WAL mode with `synchronous=NORMAL`. Ids come from `AUTOINCREMENT` in
the table that owns them (today's `id_registry` in `project.db` is gone): every id is then
allocated in the same file and transaction as its row, by whichever writer inserts it.

Only `data.db` has a sequence and a history (datadb layout §7). The other files hold
derived data or UI state: they are not undoable, and their changes reach the clients through
events of the web server (note 08 §4), not through a change feed.

## 2. media.db

Everything in it can be rebuilt from the image files and the plugins, so losing it costs time,
not data. It is keyed by `data.db` ids: an image id or a subimage id. An id is never handed out twice; only after an erase, which
removes its media, can a create that names it take it again (datadb layout §7 rule 4).

```sql
CREATE TABLE image_types (               -- thumbnail sizes
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,                    -- purpose: 'small', 'large', 'preview'
  format TEXT NOT NULL,                  -- 'jpeg' | 'webp' | 'png'
  width INTEGER, height INTEGER,         -- max size in px. NULL: no constraint
  auto_gen INTEGER NOT NULL              -- 1: generated at import; 0: on explicit request
) STRICT;

CREATE TABLE thumbnails (
  type_id  INTEGER NOT NULL,             -- → image_types.id
  image_id INTEGER NOT NULL,             -- → data.db images.id
  data BLOB NOT NULL,                    -- the encoded image
  PRIMARY KEY (type_id, image_id)
) STRICT;                                -- rowid table: rows are KBs, too large for WITHOUT ROWID

CREATE TABLE vector_types (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,                  -- the plugin that computes them
  params TEXT NOT NULL                   -- JSON: model and its parameters
) STRICT;

CREATE TABLE vectors (
  type_id  INTEGER NOT NULL,             -- → vector_types.id
  image_id INTEGER NOT NULL,             -- → data.db images.id
  data BLOB NOT NULL,                    -- float32 little-endian, the type's dimension
  PRIMARY KEY (type_id, image_id)
) STRICT;

CREATE TABLE subimage_vectors (
  type_id INTEGER NOT NULL,              -- → vector_types.id
  subimage_id INTEGER NOT NULL,              -- → data.db subimages.id
  data BLOB NOT NULL,
  PRIMARY KEY (type_id, subimage_id)
) STRICT;

CREATE TABLE atlases (                   -- thumbnail sheets for the map view
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sheet_count INTEGER NOT NULL,          -- files atlas/<id>_<n>.png
  width INTEGER NOT NULL, height INTEGER NOT NULL,
  cell_width INTEGER NOT NULL, cell_height INTEGER NOT NULL
) STRICT;

CREATE TABLE atlas_cells (
  atlas_id INTEGER NOT NULL, image_id INTEGER NOT NULL,
  sheet INTEGER NOT NULL, cell INTEGER NOT NULL,
  PRIMARY KEY (atlas_id, image_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE maps (                      -- 2D projections (UMAP, t-SNE…) shown by MapView
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,                  -- the plugin that computed it
  name TEXT NOT NULL, key TEXT NOT NULL,
  count INTEGER NOT NULL
) STRICT;

CREATE TABLE map_points (
  map_id INTEGER NOT NULL, image_id INTEGER NOT NULL,
  x REAL NOT NULL, y REAL NOT NULL,
  PRIMARY KEY (map_id, image_id)
) STRICT, WITHOUT ROWID;
```

- **Keys.** Image ids, not hex hashes: the same id space as `data.db`, integers in the key, and
  the engine joins map points to rows with no lookup. The API serves a thumbnail by
  (type, image id) (note 08 §2). Hashes are built from `images.hash` when a plugin needs one.
- **Atlas and maps as rows.** Today `image_atlas.sha1_mapping` and `maps.data` are JSON blobs.
  As rows, the map frame of note 07 §8 is one range read of `map_points`, and an outside reader
  needs no decoder (datadb layout §1, goal 4).
- **Cleanup.** An erase deletes the media rows of the erased contents and their subimages after the
  data commit (datadb/README.md). A later pass deletes rows whose image or subimage is gone.
- **Missing thumbnails.** Tasks that need the bytes skip missing files (datadb/README.md). Today's
  `project_flags.thumbnails_dirty` stays the marker that a backfill is due (§3).

## 3. project.db

UI state and settings of one project. Small tables, read and written whole, so values that only
the front interprets stay JSON.

```sql
CREATE TABLE project_config (key TEXT PRIMARY KEY, value TEXT) STRICT;   -- JSON: id, name, description
CREATE TABLE project_flags  (key TEXT PRIMARY KEY, value TEXT) STRICT;   -- JSON: thumbnails_dirty, ...

CREATE TABLE tabs (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  state TEXT NOT NULL,                   -- JSON TabState: views and collections (note 06 §3)
  selection TEXT                         -- JSON
) STRICT;

CREATE TABLE user_defaults (
  user_id TEXT NOT NULL, key TEXT NOT NULL,
  data TEXT,                             -- JSON
  PRIMARY KEY (user_id, key)
) STRICT;

CREATE TABLE plugin_data (               -- a plugin's own state in this project
  plugin TEXT NOT NULL,                  -- the plugin's name (panoptic.db plugins)
  key TEXT NOT NULL,
  data TEXT,                             -- JSON
  PRIMARY KEY (plugin, key)
) STRICT;

-- Scan history (datadb/README.md). Ids of data.db rows are plain integers: no foreign key across files.
CREATE TABLE scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,            -- data.db file_sources.id
  folder_id INTEGER,                     -- data.db folders.id, the scope. NULL: the whole source
  mode INTEGER NOT NULL,                 -- 0 rescan folders, 1 rescan files, 2 failed read
  started_at INTEGER NOT NULL,           -- unix ms
  finished_at INTEGER,                   -- unix ms. NULL: running or interrupted
  new_count INTEGER, missing_count INTEGER, changed_count INTEGER, back_count INTEGER
) STRICT;

CREATE TABLE pending_changes (           -- changed paths waiting for a choice
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL,              -- scans.id
  path_id INTEGER NOT NULL,              -- data.db file_paths.id, already pointing to the new file
  old_file_id INTEGER NOT NULL,          -- data.db files.id, the file before the change
  decision INTEGER                       -- NULL open, 0 values follow, 1 new picture
) STRICT;
CREATE INDEX pending_changes_path ON pending_changes(path_id);

CREATE TABLE path_scans (
  path_id INTEGER PRIMARY KEY,           -- data.db file_paths.id
  added_scan_id INTEGER,                 -- scans.id, the scan that found it as new
  status_scan_id INTEGER                 -- scans.id, the scan or failed read that set its status
) STRICT;
CREATE INDEX path_scans_added ON path_scans(added_scan_id);

CREATE TABLE folder_scans (
  folder_id INTEGER PRIMARY KEY,         -- data.db folders.id
  status_scan_id INTEGER                 -- scans.id
) STRICT;
```

- The engine reads a collection's state from `tabs.state` when the collection opens (note 06
  §2). The front stays the owner of that JSON and writes it through the API.
- `plugin_data` is keyed by plugin name, not by a numeric id, so it survives a reinstall.
- Selection is per user session (note 07 §7.2); `tabs.selection` only restores it.
- `data.db` holds the current facts about files (`file_paths.status`, `size`, `mtime`,
  `folders.status`); the scan history above is app state. It takes no `data.db` sequence and
  the engine does not read it. Each write is one plain transaction.
- Compaction of `data.db` keeps the old files of the pending changes, decided or not: the Project reads
  them here and passes them to it (datadb layout §7 rule 11).

## 4. panoptic.db

The install-wide database in `~/.panoptic`, outside any project.

```sql
CREATE TABLE panoptic_config (key TEXT PRIMARY KEY, value TEXT) STRICT;  -- JSON
CREATE TABLE users (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  description TEXT, password_hash TEXT
) STRICT;
CREATE TABLE user_data (                 -- per user, shared by every project (file explorer history…)
  user_id TEXT NOT NULL, key TEXT NOT NULL, data TEXT,
  PRIMARY KEY (user_id, key)
) STRICT;
CREATE TABLE projects (
  id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL,
  excluded_plugins TEXT                  -- JSON list of plugin names
) STRICT;
CREATE TABLE plugins (
  name TEXT PRIMARY KEY,
  install_path TEXT NOT NULL,            -- the plugin's folder and venv (note 09 §2)
  source_type TEXT NOT NULL, source_path TEXT NOT NULL,
  version TEXT,                          -- the installed version the description belongs to
  description TEXT                       -- JSON: functions, params, hooks (note 00 §8.3)
) STRICT;
```

Today's `legacy_migrations` table (0.x projects) is left out: migration is out of scope for now.

## 5. Access

- **Backend.** One write connection per file, used by one writer task, so the backend's own
  writes to a file never contend with each other. A pool of read connections per file: the
  engine loads columns on several at once (note 05 §5.2), and the web server reads thumbnails
  and settings on others. Reads and writes run on blocking threads, never on the async runtime.
- **Plugins** open `data.db`, `media.db` and `project.db` themselves, through the Python plugin
  API, while the backend runs one of their functions (note 09). They write `data.db` as one
  commit per call (datadb layout §7, rule 10), `media.db` rows they compute (vectors, maps), and their own
  `plugin_data`. `panoptic.db` is not theirs.
- **Locks.** SQLite has one writer per file. Every connection sets a `busy_timeout`, and
  every writer keeps its transactions short (datadb layout §7, rule 6). A plugin writing vectors for
  100k images writes in batches.
- **Scripts** read any file with plain SQL. They should not write: a write to `data.db` that
  breaks datadb layout §7 can be lost on the next undo.

## 6. Open questions

- Thumbnails in `media.db` or as files: a 1M-image project holds GBs of small blobs. SQLite
  serves them fast, but a backup copies one huge file. Files would make it a folder of 1M
  entries.
- Bulk vector reads are bound by disk locality. Import writes thumbnails and vectors together,
  so vector pages are spread through the whole file. Measured on telegram (`media.db` 102 GB,
  1.44M × 512 float32 = 3 GB of vectors):

  | Read of all vectors of one type | Cold | Warm |
  |---|---|---|
  | `IN (...)` batches of 50k, one decoded row object each | ~75 s | ~14 s |
  | One `SELECT image_id, data WHERE type_id=?` + one join + `frombuffer` | 34 s | 10.7 s |

  Possible fix: one contiguous matrix per vector type next to `media.db`, read with mmap.
  The matrix is `vectors_<type>.f32` (row-major float32) plus a sorted id array (key → row).
  Expected cost is about 3 s cold (sequential SSD read) and under 1 s warm. A sparse read
  (2K of 1M) costs no more than SQLite: one page per row at a fixed offset, and a binary
  search in the mmapped sorted ids (never a full id → row map built per call). Cost: the
  matrix must be built (one full scan) and kept in sync on vector writes and erases (append
  on import, rebuild or tombstone on delete). Small reads can keep going to SQLite below a
  threshold.

  Simpler fix, preferred: a separate `vectors.db` with `page_size=65536` and one table per
  vector type (`vectors_<type_id>`). Measured on a copy of type 1 (1.44M × 512, written
  sorted by key):

  | | File | Full read | 2K random |
  |---|---|---|---|
  | Separate file, 4 KB pages | 6.0 GB | 2.8 s warm | 28 ms |
  | Separate file, 64 KB pages | 3.1 GB | 0.9–1.0 s | 13–39 ms |

  The cold read was not truly cold: the page cache could not be purged right after the copy.
  A truly cold read should cost about one sequential read of 3 GB.
  - **Page size.** A 512-float row is about 2.1 KB, so a 4 KB page holds one row and half the
    file is empty. Today's `media.db` has the same waste.
  - **One table per type.** A rowid table stores rows in insertion order, so types computed
    at the same time interleave on disk, and reading one type also reads the pages of the
    others. A table per type keeps each type contiguous whatever the write order, and a
    type is dropped in one step. `WITHOUT ROWID` with key `(type_id, image_id)` would also
    group rows by type, but rows must stay under 1/20 of a page (3.2 KB with 64 KB pages).
    A 1024-float vector is 4 KB and does not fit. `VACUUM` does not help: it rewrites in
    rowid order.
  - Small reads stay as cheap as today. A contiguous matrix in mmap (above) is only worth it
    if 1 s is still too slow.
- `tabs.state` stays JSON owned by the front. Should the engine's part (collection state) get
  typed columns, so the backend can validate it?
