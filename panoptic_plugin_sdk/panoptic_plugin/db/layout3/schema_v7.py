# Copied from panoptic_back/panoptic/core/databases/layout3/schema_v7.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""The layout 7 DDL, frozen: the upgrades to layout 7 build their tables and indexes from it,
whatever the current `schema.DDL` is."""

DDL_V7 = """\
-- Identity: content (a picture, by hash), file (a content at a place on disk), instance (sample).
-- Note 03.
-- AUTOINCREMENT on every table whose ids other rows or the engine refer to: an id is never
-- reused, so it can be the engine slot (note 05 §2) and an undo can re-insert a row with its
-- old id.

CREATE TABLE contents (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,              -- 1 image. Other content types are appended later
  hash BLOB UNIQUE,                   -- first byte names the hash algorithm, then the digest.
                                      -- NULL for a subcontent (it has a content_zones row)
  size INTEGER NOT NULL,              -- bytes; 0 for a subcontent
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX contents_seq ON contents(sequence);
-- The register of contents: a hash gets its id once and keeps it, whether its content is alive,
-- deleted or never created (`Writer.register_contents`, §7 rule 4). A content's `contents` row
-- and log rows are its existence, this row its identity: a scan of a deleted picture finds its
-- old id, and so its values. Only an erase (`erase_deleted`, the unused-content sweep) removes
-- an entry.
CREATE TABLE content_ids (
  hash BLOB PRIMARY KEY,              -- as contents.hash
  id   INTEGER NOT NULL UNIQUE        -- the contents id of this hash
) STRICT, WITHOUT ROWID;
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
  name  TEXT NOT NULL,
  size  INTEGER NOT NULL,             -- size and mtime as of the last hash
  mtime INTEGER NOT NULL,             -- unix ms
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  status INTEGER NOT NULL,            -- 0 present, 1 missing. The file is also missing when
                                      -- any parent folder is
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX files_location ON files(folder_id, name);   -- the rescan join
CREATE INDEX files_content ON files(content_id);
CREATE  INDEX files_missing ON files(folder_id) WHERE status = 1; -- the report's missing list
CREATE INDEX files_seq     ON files(sequence);

CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,           -- the user's id, one key space per project
  sequence INTEGER NOT NULL           -- also stamped when its content list changes
) STRICT;
CREATE INDEX instances_seq ON instances(sequence);

-- The contents of an instance, in the order the UI shows them. Owned by the instance: written
-- whole with it and synced through its `sequence` (§3 notes), so no sequence of its own.
-- No rows: the instance was never resolved to a picture.
CREATE TABLE instance_files (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap: the official order
  content_id  INTEGER NOT NULL,       -- → contents.id, the truth
  file_id     INTEGER,                -- → files.id, a location hint for this content. NULL: no file
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_files_content ON instance_files(content_id, instance_id);
                                      -- re-pointing on a content change; a content once per instance
CREATE INDEX instance_files_file ON instance_files(file_id) WHERE file_id IS NOT NULL;
                                      -- re-pointing when a file goes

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
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX folders_location ON folders(parent, name);
CREATE UNIQUE INDEX folders_root ON folders(source_id) WHERE parent IS NULL;  -- one root per source
CREATE INDEX folders_seq ON folders(sequence);

-- Schema: small tables, results of entity_log like the values. No `operation` column
-- (deletions go to `tombstones`) and no `commit_id` (the last commit of a row is in entity_log).
CREATE TABLE property_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT,                         -- the property type (§4)
  mode TEXT,                          -- 'file' (contents and subcontents) or 'instance'
  name TEXT, access TEXT,
  tag_list_id INTEGER,                -- → tag_lists.id, for tag, multi_tags, weighted_multi_tags
  system_key TEXT,                    -- set for a system property (width, height, EXIF…)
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
CREATE INDEX tags_list ON tags(list_id);   -- a list's tags: list delete, tag tree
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
-- and key order of the tombstones (§3, table ids). WITHOUT ROWID: the key is stored once.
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

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out (§7)
INSERT INTO sequence (id) VALUES (0);

CREATE TABLE baseline (               -- one row: how far commit 0 reaches (§7 rule 11)
  horizon INTEGER NOT NULL,           -- the last commit folded into commit 0
  pending INTEGER                     -- the horizon of a compaction under way, else NULL
) STRICT;
INSERT INTO baseline (horizon, pending) VALUES (0, NULL);

-- User values, live rows only, on contents (subcontents included) and instances (no user file
-- values, note 03 §6). Property first in the key: one column = one contiguous range of one B-tree.
CREATE TABLE content_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  content_id  INTEGER NOT NULL,       -- → contents.id
  value       ANY NOT NULL,           -- native INTEGER | REAL | TEXT (§4)
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, content_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_values_seq ON content_values(sequence);

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence);

-- multi_tags and weighted_multi_tags: one row per (entity, tag), property first. A `tag`
-- cell holds one tag: it is a plain value (the tag id) in the value tables above (§4).
-- The `tag_id` index serves tag deletes and tag members (§3 notes, members of a tag).
CREATE TABLE content_tag_values (
  property_id INTEGER NOT NULL,
  content_id  INTEGER NOT NULL,       -- → contents.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0..1 for weighted_multi_tags, NULL for multi_tags
  PRIMARY KEY (property_id, content_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_tag_values_tag ON content_tag_values(tag_id);
CREATE INDEX content_tag_values_seq ON content_tag_values(sequence);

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
"""
