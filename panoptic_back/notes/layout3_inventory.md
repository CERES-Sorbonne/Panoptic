# Layout 3 inventory (step 1)

Status 2026-12-09: inventory of the v2 data layer and of everything that depends on it, made
for [layout3_plan.md](layout3_plan.md) at `034bb19e` (branch `rust`). Paths are relative to
`panoptic_back/panoptic/`. "v2" is today's `data.db` (generic `entity_log`, `_version` = 2),
"L3" is [opti/01-sqlite-layout.md](../../opti/01-sqlite-layout.md).

Sections: 1 the wire shapes the step 5 adapter must reproduce, 2 behaviours of v2 the spec
does not describe (and v2 read bugs), 3 the inventory grouped by step, 4 tests that use the old
layer. Section 2 is the one to read before steps 3–6.

## 1. What the front receives (the adapter's contract, D2)

The front (`panoptic_front/src/data/api/projectApi.ts`, `stores/socketStore.ts`,
`columnStore.ts`, `dataStore.ts`, `instanceStore.ts`) calls `/init_state`, `/delta`,
`/instances/base`, `/instances/column/{id}`, `/instances/values`, `/commit/upsert`,
`/commit/delete`, `/undo`, `/redo`, `/history`, `/commits`, `/set_commit_active`, `/compact`,
`/tags/merge`, `/tags/counts`, `/folders/counts`, `/folders`, `/file_sources`,
`/allocate/tags`, `/allocate/property_groups`, `/delete_empty_clones`, the image routes.
`/db_state_stream`, `/db_state_slim`, `/db_state`, `/tags` and `/property` have no caller in the
front any more; the contract suite (`test/contract`) still calls `/db_state_slim`, `/tags` and
`/property`. All the shapes below are captured per fixture in
`test/data/layout3/v2/<name>/expected.json`.

Every route function is in `routes/project_routes.py`. `_db_to_dict` drops `commit_id` and
`operation`; `_json(...)` of an `array_like` struct emits a **positional array**.

| route | shape |
|---|---|
| `GET /init_state` | `{file_sources: [{id, dtype, name, root_url, metadata, sync_status}], folders: [{id, source_id, path, name, parent}], properties: [P], property_groups: [{id, name}], tags: [T], sequence}`. `sequence` = `get_next_sequence() - 1` = the last sequence stamped. |
| `P` (property dict) | `{id, dtype, mode, name, access, tag_list_id, system_key, property_group_id}`. `mode` is `'sha1'`, `'id'` or `'file'` (not L3's `image`/`instance`); system dtypes `id`, `sha1`, `folder`. `tag_list_id` = the property's own id for every user property (all dtypes, set by the route), NULL for system ones. |
| `T` (tag dict) | `{id, list_id, parents: [int], value, color}`; `list_id` = the tag property's id. |
| `GET /property`, `GET /tags` | positional arrays: `[id, dtype, mode, name, access, tag_list_id, system_key, property_group_id, commit_id, operation]` and `[id, list_id, parents, value, color, commit_id, operation]`; `commit_id` = last commit that touched the row, `operation` = 1. |
| `GET /delta?since=S[&full_prop_ids&point_prop_ids&instance_ids]` | one `StreamResult` (`models/stream_models.py`): `{state: LoadState(all finished, max_sequence), chunk?: StreamChunk, instance_values?: [{property_id, ids, values}], image_values?: [{property_id, sha1s, values}], file_values?: [{property_id, file_ids, values}]}`. `values` are JSON **strings** (the front `JSON.parse`s each). `chunk` (omitted when empty): `instances: [FullInstance]`, `properties: [P]`, `tags: [T]`, `property_groups`, `empty_properties: [id]`, `empty_tags: [id]`, `empty_property_groups: [id]`, `empty_instance_values: [{property_id, instance_id}]`, `empty_image_values: [{property_id, sha1}]`, `empty_file_values: [{property_id, file_id}]`. `empty_instances` is never sent: a structural delete answers `reload: true` and the front reloads. `max_sequence` = max `sequence` over all tables with rows > S (or S). |
| `FullInstance` | `{id, sha1, name (basename of file.name), ahash: '', width, height (file's, 0 when unknown), url (file.name), folder_id, file_id, extension, properties: {}}`. In the delta, **every** instance with `sequence > S` is sent. |
| delta value rules | (a) tombstoned value rows (`operation = -1`) become `empty_*_values`, and are sent even when the prop filters exclude the column; (b) a `tag` / `multi_tags` cell touched since S is re-sent **whole** as an upsert of its current alive tag list, or `null` when empty (an upsert, not an `empty_*` entry); (c) values of a property that is not alive are dropped; (d) a tag undo / redo bumps the `sequence` of every junction row of that tag so its cells are re-sent. |
| `GET /instances/base` | NDJSON lines `{ids, sha1s, file_ids, total (first line only)}`, all instances. |
| `GET /instances/column/{id}` | NDJSON `StreamResult` lines with `instance_values: [{property_id, ids, values}]` and `state: {counter_instance_value, max_instance_value}`. Image-mode and file-mode values are expanded to every instance of the image / file. System columns from `instances` / `files` (`path` built as `folder.path + '/' + name`, IIIF: `name` alone). `created_at` values are `orjson` of a naive datetime: `"2024-05-03T14:00:07.250000"` (not the D10 format). Tag columns: list of tag ids per instance. |
| `POST /instances/values {ids, prop_ids}` | `{"<instance_id>": {"<prop_id>": value}}` (decoded values, not strings). Only alive rows, tags filtered to alive tags. |
| `POST /commit/upsert` | request `{properties: [{id<0 new, name, type|dtype, mode, property_group_id}], tags: [{id<0 new, property_id (= list), parents, value, color}], instance_values: [{property_id, instance_id, value}], image_values: [{property_id, sha1, value}], file_values: [{property_id, file_id, value}], property_groups: [{id, name}]}`, temp ids map inside the request (a tag's parents may be temp ids). Response `{properties: [{id, dtype, mode, name}], tags: [{id, list_id, value, parents, color}], property_groups: [{id, name}]}`. New property default mode `'sha1'`, default dtype `'text'`. Read-only guard (403) on any touched property with `system_key` or `access = 'read'`. |
| `POST /commit/delete` | `{empty_properties, empty_tags, empty_property_groups, empty_instances, empty_*_values}` → `{ok, reload}`. `empty_*_values` are only guard-checked and otherwise **ignored** (the front clears a cell by upserting `null`). `empty_instances` is a hard delete and `reload: true`. System properties refused (403). |
| `POST /undo`, `/redo` | `{id, group_id, source, timestamp, active, author}` or 400 `Nothing to undo/redo`. |
| `GET /history?user_id&scope=own|all` | `{undo: [E], redo: [E]}` ascending, `E = {id, timestamp, author, source, own, tags, values}`; `tags` = number of `entity_log` rows of junction entities (mono `tag` cells count here), `values` = rows of value entities, both per commit. |
| `GET /commits?limit` | newest first `[{id, group_id, source, timestamp, active, author}]`, commit 0 never listed. |
| timestamps | `commits.timestamp` is `datetime.now()` (local, naive), stored `"YYYY-MM-DD HH:MM:SS.ffffff"`, sent by msgspec as `"YYYY-MM-DDTHH:MM:SS.ffffff"` (no zone). D11: L3 stores UTC ms, the adapter must format it back as local naive ISO with 6 fraction digits. |
| `GET /tags/counts` | `[{tag_id, instance_count, sha1_count}]` from the junction tables (`operation = 1`, alive tag or not). |
| `GET /folders/counts` | `{folder_id: instances under it, parents included}`. |
| socket `db_update` | carries `get_next_sequence()` (v2: next sequence, one more than the last stamped); the front only uses it as a signal and calls `/delta` with its own `lastSequence`. |

## 2. v2 behaviours to know before steps 3–6

Found while reading the code and building the fixtures. Each line says what L3 or the plan
assumes and where v2 differs.

1. **One local file source for every imported root.** `ensure_local_file_source` /
   `get_or_create_local_file_source` keep a single `dtype='local'` source with
   `root_url = NULL`; each imported folder is a root folder (`parent` NULL) with an absolute
   `path` and `name` = basename (`file_source/base.py:import_folder_tree`,
   `task/import_source_task.py` scopes resync by `folder.path == reader.root`). Real projects
   have it (`~/Desktop/montagnes`: 2 roots in 1 source). L3 wants one root folder per source
   (`folders_root`), `name = ''` for it, `root_url NOT NULL`, paths relative. **Not decided by
   the plan**: migration (step 6) and the local reader (step 7) need a rule, e.g. one local
   source per imported root with `root_url` = the root's absolute path. The default local
   source is also "permanent" in v2 (never deleted, only emptied), while L3 file sources are
   permanent deletes.
2. **IIIF layout.** IIIF folders have `path` = the IIIF node id (a URL) and files have `name` =
   the full image URL; `_file_paths` and `resolve_image_ref` use `name` alone for IIIF. L3's
   "path = root_url + names" does not fit; needs a rule (step 6/7).
3. **`file_sources.sync_status`** (JSON, written after each import) has no L3 column
   (`dtype, name, root_url, excludes, metadata`). Proposal: keep it inside `metadata`
   (`init_state` re-exposes it as `sync_status`).
4. **`tag_lists` is never written.** The table exists but stays empty (only `conversion.py`
   copies old rows; the legacy migrator leaves it empty on purpose). The convention is
   `tags.list_id = properties.tag_list_id = property id`, for **every** user property, tag or
   not. L3 has `tag_lists` rows (entity 23). Migration must create one tag list per tag
   property with `id = property id` so the API's `list_id` stays the property id; for new tag
   properties the store must then create the list with the property's id, which is an explicit
   id and conflicts with rule 4 unless it comes from a reserved range. Non-tag properties should
   get `tag_list_id = NULL` in L3 while the API keeps sending their own id (adapter).
5. **Ids are allocated in `project.db`** (`Project.allocate_*`, `/allocate/tags`,
   `/allocate/property_groups`, `PluginProjectInterface` via `pdb.allocate_*`, importer,
   `write_batch`), for file sources, folders, files, instances, properties, groups and tags.
   L3 rule 4: ids from `AUTOINCREMENT`, reservations through `sqlite_sequence`. With D3
   (`project.db` unchanged) both counters exist: step 3 must make the allocation routes reserve
   in `data.db` (and set `sqlite_sequence` at migration from the max ids and the project.db
   counters, whichever is larger), or ids collide.
6. **No commit row 0.** v2 genesis rows live under `commit_id = 0` with no `commits` row
   (`_enabled_ops` matches `commit_id = 0` unconditionally). The compacted, converted and
   legacy-migrated projects have genesis rows; fresh ones have none. L3 inserts row 0 always.
7. **`group_id` is not used by undo.** v2 sets `group_id = commit id` unless a caller passes
   one (only plugins can, nobody does in the app); `undo` / `redo` flip one commit. Plugin
   actions, CSV imports (new instances unlogged, one commit for the properties, one per batch of `_COMMIT_VALUES` = 25,000 cells) and file
   imports (structural, not committed) are not grouped. D4/D5 change behaviour here.
8. **Undo picks any source.** `undo(author)` takes the newest active commit with
   `author IS ?`; with `user_id = None` it can undo plugin, import and system commits (all have
   `author` NULL). The front always sends a user id.
9. **`set_commit_active`** (commit timeline toggle, `/set_commit_active`) flips any commit
   except 0, in any order, and puts a disabled commit back on its author's redo stack
   (`redoable = 1`). Not in L3 §7 but compatible with rule 7; keep it.
10. **Mono `tag` cells are junction rows.** A `tag` property is stored like `multi_tags`
    (`*_tag_values` rows); at most one alive per cell is kept by `_mono_tag_arity` (newest
    enabled commit wins, then highest tag id). The API sends and accepts a list (`[id]`). L3
    stores the tag id as a plain value: the adapter wraps / unwraps, and a write of several
    tags to a `tag` cell must pick one (to keep v2's result: the highest tag id).
11. **A value can be an alive row holding `null`.** Writing `value: null` creates
    `OP_CREATE {'value': None}`: the row is alive with a NULL value, `/instances/values` and the
    column route return `null`, the delta sends it as an upsert `"null"`. L3 `value NOT NULL`:
    null must mean delete (tombstone, `empty_*_values` in the delta). Front effect is the same
    (empty cell), wire differs.
12. **No type check.** Values are JSON of whatever the client sent: `'12'` or `'not a
    number'` in a number property, `'yes'` in a checkbox, `'not a date'` in a date
    (all in the `full` fixture). Migration (rule 9) needs a rule per case: convert when exact
    (`'12'` → 12, `True` → 1), else drop and report.
13. **Date strings are not all `.sssZ`.** The importer stores the CSV text as is
    (`'2024-09-01T00:00:00Z'`), legacy data has date-only strings (`'2024-09-01'`), the front
    sends `toISOString()` (`.sssZ`). D10's "today's values round trip unchanged" holds only for
    the `.sssZ` ones; the others come back reformatted (or are invalid).
14. **`created_at` is the file mtime**, local naive time (`local_reader.py`:
    `datetime.fromtimestamp(st_mtime)`), NULL for IIIF. L3 has `files.mtime` (file) and
    `files.created_at` (scan time), both unix ms NOT NULL, and `files.size` NOT NULL, unknown in
    v2. Migration: `mtime` ← v2 `created_at` (local → ms how?), `created_at` ← same or the
    commit time of the import, `size` ← stat or 0; the system column `created_at` keeps today's
    naive string format at the API.
15. **width / height / format on `files`.** Read through `SYSTEM_PROPERTIES` (`format`,
    `width`, `height` declared mode `'sha1'` but read per file). L3: image system values in
    `image_values` under the `system_key` properties. Copies of one image may disagree in v2
    (per file); migration takes the first file's.
16. **Clone instances can carry `file_id = 0` and `sha1 = ''`** (importer: `orig_file_id or 0`,
    `orig_sha1 or ''`). Map to NULL in L3.
17. **File-mode tag properties store lists in `file_values`** as scalars (`_dtype_map` gives no
    junction type for file values). `/instances/column` shows nothing for them (it reads the
    junction tables), `/instances/values` shows the list. D7 turns them into instance
    `multi_tags` rows. System `name`, `path`, `created_at` are `mode = 'file'` too: D7 only
    applies to user properties.
18. **Sequence counter semantics.** v2 `sequence.id` is the *next* sequence (starts at 1,
    `_exec_get_sequence` returns the old value); L3 holds the last one handed out. Rows of a
    no-op commit get no sequence (same in L3).
19. **Structural deletes cascade further than L3.** `delete_files` deletes the files'
    instances and their values; `delete_folders` / `delete_file_sources` delete the subtree;
    orphan sha1s lose their image values and media (`delete_media_for_sha1s`); log rows of the
    deleted values are purged without touching the commits (an emptied commit stays in the
    history). L3: files and folders are undoable deletes, instances permanent with
    `undoable = 0` on touched commits, images only by purge (out of scope, D6). Open: does a
    file delete (import resync, `/folder` delete) still delete its instances, and when is
    media for orphan images removed?
20. **Tag delete cascades and a tag undo re-ships cells.** Deleting a property or a tag logs
    the cascade (every value / junction / child-tag row) in the same commit; L3 logs the owner
    only. Deleting a property also deletes the tags of its list. Undoing a tag creation leaves
    its junction rows alive; readers filter them by alive tags (the "dangling tag", in the
    `full` fixture).
21. **Compaction** (`DataWriter.compact`) is one transaction: no freeze / pending, no horizon
    lowering for groups or open plugin commits, deletes commits ≤ H and GCs dead entities and
    their result rows.

**v2 read bugs** (the adapter should not copy them; step 6 compares against
`/instances/values`, which is correct, see `column_cells` vs `instance_values` in the fixtures):

- `/instances/column/{id}` (scalar branch) and `iter_*_values` (`/db_state_stream`) read value
  tables with raw SQL and no `operation` filter: **tombstoned values are served** as values
  (the `full` fixture: `color_sha1` on instance 7, `checkbox_id` on instance 7, both from undone
  commits).
- `/instances/column/{id}` (tag branch) filters `operation = 1` but not alive tags: a dangling
  tag id is served (`multi_tags_id` on instance 7 shows tag 31).
- `/instances/column/{id}` shows nothing for file-mode tag properties (item 17).
- `get_delta`'s referential filter lists `'sha1_values'`, a key `data` never has (harmless).

## 3. Inventory by step

Each entry: location, what it does, what changes for L3.

### Step 2 (schema, codecs)

- `core/databases/data/create.py`: `datastore_desc` (version 2, `_version` table, migration
  1→2 adds `commits.redoable`), `tables_config` from `EntitySchema.create_table_sql`,
  `ENTITY_LOG_SCHEMA` (text `entity_type` / JSON `entity_key`, `changes` JSON, `sequence`
  column), `sequence_table` (starts at 1), `LOGGED_ENTITY_META`, `GENESIS_COMMIT_ID`. Replaced by
  `layout3/schema.py`: DDL of 01 §3, `user_version = 3` instead of `_version`, table ids.
- `core/databases/sqlite_db.py`: `SQLiteWriter.start` (WAL, `synchronous=NORMAL`,
  `foreign_keys=1`, `_version` table, recursive migrations, create missing tables). L3:
  `foreign_keys` off, `busy_timeout`, `mmap_size`, `page_size` before the first table, refuse
  other `user_version`, SQLite ≥ 3.37 check. `media.db` / `project.db` keep using it (D3).
- `core/databases/sqlite_reader.py`: `SQLiteReader` (`query_only`, `PARSE_DECLTYPES`). Reused or
  mirrored for L3 connections.
- `core/databases/sqlite_types.py`: datetime adapter (`isoformat(' ')`) / `timestamp`
  converter. L3 stores ms: no TIMESTAMP columns in `data.db`.
- `core/databases/entity_schema.py`: `OP_CREATE = 1, OP_UPDATE = 0, OP_DELETE = -1` (L3 `op`
  is 1 / 2 / 3 in `entity_log` and there is no `operation` column), `EntitySchema` (struct →
  DDL, `operation` index, JSON / ARRAY codecs, `get` with `state` filter on `operation`,
  `get_since`, `upsert` = `INSERT OR REPLACE`). Still used by `media.db` and `project.db`
  (D3), so it stays; the L3 store does not use it for `data.db`.
- `core/databases/data/models.py`: structs `Commit` (datetime timestamp, `redoable`),
  `ChangeOp`, `FileSource` (`sync_status`), `Folder` (`path`), `File` (`sha1`, `width`,
  `height`, `format`, `created_at`), `Instance` (`sha1`), `Property` / `PropertyGroup` / `Tag`
  / values with `commit_id` + `operation`, `TagList`, `Sha1Value`, `FileValue`,
  `InstanceTagValue`, `Sha1TagValue`, `PropertyValueWrite`, `DeleteCommit`, `UpsertCommit`,
  `DataCommit`. L3 codecs work on native values; these structs survive only as the API /
  plugin shapes (D2, D4).
- Value codec facts for step 2: v2 `value` columns are declared `JSON` (NUMERIC affinity), the
  writer stores `json.dumps(v)`; `/instances/column` passes the raw column through. Checkbox is
  JSON `true`/`false`; color an int; tag lists JSON arrays (only in `file_values`).

### Step 3 (writer core: commits, entity_log, resolver, undo/redo, ids)

- `core/databases/data/resolver.py`: `EntitySpec`, `ENTITY_SPECS`, `encode_key` (JSON pk),
  `diff_changes` (partial diffs, OR-set `{add, remove}` for `tag.parents`), `resolve`
  (LWW scalars, causal existence: update on a dead entity ignored). L3: integer keys
  `(table_id, k1, k2, k3)`, values native in `value`, `changes` only for multi-field entities;
  `tags.parents` as a JSON array column (logged with every column, so no OR-set unless kept
  inside `changes`; decide).
- `data_writer.py: apply_commit / _build_ops / _entity_op / _current_cells /
  _scalar_value_op / _tag_junction_ops / _cascade_delete_ops / _dtype_map`: builds `ChangeOp`s,
  skips no-op writes (no commit row, no sequence), expands tag writes into junction ops,
  logs cascades. L3: same no-op rule; `tag` cells become values; cascades not logged (owned
  rows, dead owners).
- `data_writer.py: _discard_redo`: clears `redoable` of the author's undone commits on a new
  commit. Same in L3 (rule 7).
- `data_writer.py: _append_ops / _enabled_ops / _enabled_ops_many / _touched_by_commit /
  _materialize_many / _write_results / _result_change / _same_state`: replay into result
  tables with `operation = -1` tombstone rows, sequence only on real change. L3: result rows
  deleted + `tombstones` row; same "sequence only on change" rule.
- `data_writer.py: _mono_tag_cells / _mono_tag_arity`: mono-tag arity election (v2 item 10).
  Gone in L3 (a `tag` cell is one value entity).
- `data_writer.py: undo / redo / set_commit_active / _set_commit_active_tx`: per-author
  newest active / oldest redoable; tag toggles bump junction `sequence`. L3: skip
  `undoable = 0`, undo the whole `group_id`.
- `data_writer.py: _exec_get_sequence`: `UPDATE sequence SET id = id + 1 RETURNING id`, returns
  `id - 1`. L3 returns `id`.
- `data_writer.py: apply_commit` commit id `COALESCE(MAX(id), 0) + 1`, timestamp
  `datetime.datetime.now()` (local naive). L3: AUTOINCREMENT id, UTC ms.
- Id allocation (v2 item 5): `core/project/project.py: allocate_*`,
  `routes/project_routes.py: allocate_tags, allocate_property_groups, _to_ids`,
  `plugin_interface.py: add_property, add_property_group, __tag_ids` (`pdb.allocate_*`),
  `importer.py: _allocate`, `file_source/base.py: write_batch, import_folder_tree`,
  `iiif_reader.py: ensure_source`. All go through `databases/project/project_db.py`. L3 rule 4.

### Step 4 (structure, deletes, compaction)

- `data_writer.py: add_structural, get_or_create_local_file_source`: structural upserts with a
  sequence, not logged. L3 (D5): logged entities 10–13 in commits; imports one commit group.
- `data_writer.py: delete_instances / delete_files / delete_folders / delete_file_sources /
  _delete_* / _descendant_folders / _gc_orphans / _delete_instance_values /
  _delete_file_values / _purge_value_rows / _purge_entity_log / _sha1_has_instance /
  _file_has_instance`: hard deletes with orphan GC (v2 item 19). L3: permanent deletes for
  instances and file sources (`undoable = 0`), undoable for files and folders, owned-row rule,
  tombstones. Return value `{'orphan_sha1s', 'orphan_file_ids'}` drives media GC in
  `Project._structural_delete`.
- `data_writer.py: apply_upsert_commit / apply_delete_commit`: compat shims mixing structural
  writes and a logged commit. Used by the routes, importer, file sources, plugins.
- `data_writer.py: compact / _snapshot_changes / _delete_result_row` and
  `project.py: compact`, route `/compact`: v2 item 21. L3 rule 11 (baseline table, freeze,
  fold in batches, resume at open).
- `File.width/height/format` writes: `file_source/base.py: write_batch` from
  `file_source/processing.py: process_bytes` (`PIL`), `local_reader.py` adds `created_at`. L3:
  image system values in `image_values` + `images.size`, `files.size/mtime/created_at`.
- Folder `path` writes: `file_source/base.py: import_folder_tree` (path is the key it dedups on),
  `local_reader.py: scan` (absolute paths), `iiif_reader.py: _collect` (node ids). L3: `name` +
  `parent` only (v2 items 1, 2).
- Observed state (D6): nothing in v2 detects missing files, so `status = 0` everywhere.

### Step 5 (reader, API adapter)

`core/databases/data/data_reader.py`, every method the app uses, with its L3 source:

- `get_max_commit_id`, `get_commits_since`, `get_commits(offset, limit, group_id)` (hides id 0),
  `get_commit_by_id`, `get_undo_redo(author, all_authors)`, `get_commit_stats` (tags / values
  counts by `entity_type`): from `commits` / `entity_log` (stats by `table_id`, but mono `tag`
  writes counted as `tags` like v2 → classify by property dtype).
- `get_next_sequence` (v2: next value; used by `/init_state`, `/db_state_*`, watcher, server
  commit callback): L3 `sequence.id + 1` for the same meaning, or change callers.
- `get_file_sources`, `get_folders`, `get_files`, `get_instances`, `get_properties`,
  `get_property_groups`, `get_tags` (all `**filters`, alive only): rebuild v2 structs (hex
  sha1, folder `path`, file width/height/format from image system values, mode names,
  `list_id` = property id).
- `get_instance_values`, `get_sha1_values`, `get_file_values`, `get_instance_tag_values`,
  `get_sha1_tag_values` (`**filters`; `operation` filter used by `merge_tags_route`): from
  `instance_values` / `image_values` / tag tables, keyed back to sha1.
- `count_instance_values`, `count_sha1_values`, `count_file_values`, `iter_instance_values`,
  `iter_sha1_values`, `iter_file_values` (`/db_state_stream`), `count_column_values`,
  `iter_column_values`, `iter_instance_base` (`/instances/base`).
- `get_values_for_instances`, `get_full_column` (+ `_tag_values_for_instances`,
  `_sha1_tag_values_for_instances`, `_full_tag_column_*`, `_system_values_for_instances`,
  `_system_full_column`, `_file_system_values`, `_file_paths`, `_alive_tag_ids`,
  `_is_tag_property`): `/instances/values`, exporter. L3: one range per property, instance →
  image map, system values from `instances` / `files` / `image_values`.
- `get_file_path_for_sha1`, `get_local_paths`, `resolve_image_ref`: sha1 → first file → path
  (local) or URL (IIIF). L3: hash → image → files → folder chain + `root_url`.
- `get_delta` (+ `_iv_since_filtered`, `_query_iv_since`, `_values_since_prop_filter`,
  `_values_since_op`): section 1 delta rules. L3: one snapshot, tombstones first.
- `get_tag_counts`, `count_instances_per_tag`, `count_sha1s_per_tag`,
  `count_instances_per_folder`.
- `routes/project_routes.py`: `_structural_chunks`, `stream_db_state_slim`, `stream_db_state`,
  `get_delta`, `get_init_state`, `get_db_state`, `get_properties`, `get_tags`,
  `get_tag_counts`, `get_folders`, `get_file_sources`, `get_folder_counts`, `get_instances`,
  `get_instance_values_batch`, `get_property_column` (raw SQL on `instance_values`,
  `sha1_values` joined on `instances.sha1`, `file_values` joined on `file_id`, junction tables
  with `operation = ?`; system columns from `INSTANCES_SCHEMA` / `_file_system_values`),
  `stream_instances_base`, `_commit_info`, `get_history`, `get_commits_route`. Image routes
  (`/image/by_size|small|large|raw|medium/{sha1}`) take a hex sha1 → `resolve_image_ref`;
  `media.db` stays keyed by sha1 (D3).
- `models/stream_models.py`: `FullInstance` (`sha1`, `width`, `height` from the file),
  `StreamChunk`, `InstanceValuesColumn`, `ImageValuesColumn` (`sha1s`), `FileValuesColumn`,
  `LoadState`. Unchanged at the wire (D2).
- `core/watcher/db_watcher.py: DbWatcher.run/_check`: polls `get_next_sequence` every 100 ms.
  L3: poll `sequence.id` (note 00 says 1 s; keep 100 ms until step 7 decides).
- `core/server/panoptic_server.py: _make_commit_callback` (reads `get_next_sequence` after each
  commit), `_checkpoint_all_projects` (opens a `DataWriter` for `wal_checkpoint`).
- `core/project/project.py: get_image_stats, get_vector_stats`:
  `SELECT COUNT(DISTINCT sha1) FROM instances` by raw SQL.

### Step 6 (migration)

- `core/project/conversion.py`: `check_project` / `_check_data_db` (classifies `outdated` by
  per-entity `_log` tables, missing `entity_log`, column layout; `incompatible` when
  `_version` is newer), `convert_project` (backup with the SQLite backup API, rebuild through
  `DataWriter.apply_commit` + `compact`, atomic swap, `data.db.backup-<ts>`), `_read_old`,
  `_build`, `ProjectCompatibility`. L3: a v3 file is `user_version = 3`; v2 (`_version` 2 with
  `entity_log`, or 1 with `entity_log` and no `redoable`, like `~/v15`) becomes `outdated` →
  v2→3 migration; per-entity-log files go through today's conversion first, then v2→3.
  Callers: `core/panoptic/panoptic.py: get_projects_state, load_project, convert_project`,
  `routes/panoptic_routes.py` (`/convert_project`, registration check).
- `migration/writers/data_db.py`, `genesis.py`, `postcheck.py` (vendored legacy migrator,
  upstream in `~/migration-panpoic`): write a v2 `data.db` from 0.x projects (genesis rows
  under commit 0, empty `commits`, `tag_lists` empty, one local source id 1, format aliases).
  D12 chains v2→3 after it; the migrator itself stays v2 (fix upstream first if it must change).
  `core/panoptic/legacy_migration.py` drives it.
- Migration inputs per v2 item: 1–4 (structure, sync_status, tag lists), 6 (genesis), 11–17
  (values, dates, types, files), D7 (file-mode → instance-mode, the copied values need log
  rows), D8 (`key = str(id)`), D9 (`0x01` + digest, `size` from disk or 0).

### Step 7 (switch the app)

- `core/project/project.py`: imports v2 structs; `start` (opens `DataWriter` to seed the schema),
  `_ensure_system_properties` (writes system properties with `mode` `'id'`/`'sha1'`/`'file'`
  and fixes stale modes), `ensure_local_file_source`, `_data_reader` / `_data_writer`, every
  `get_*`, `apply_commit` / `apply_upsert_commit` / `apply_delete_commit`, `delete_*`,
  `_structural_delete` (media GC by orphan sha1), `set_commit_active`, `undo`, `redo`,
  `compact`, `get_file_path_for_sha1`, `get_local_paths`, `resolve_image_ref`,
  `get_local_original_path`, `resync_file_source` (root folders by `f.path`),
  `make_plugin_interface` (passes `data_db_path`).
- `routes/project_routes.py` writes: `upsert_commit_route` (builds `UpsertCommit` with
  `Sha1Value` / `FileValue`, `commit_id=0, operation=OP_*`), `delete_commit_route`
  (`DataCommit` deletes, `delete_instances`), `undo_route`, `redo_route`,
  `set_commit_active_route`, `compact_route`, `merge_tags_route` (reads tag rows by
  `operation`, writes `Sha1Value` / `InstanceValue` lists, then `DeleteCommit(tags=...)`),
  `delete_empty_clones_route` (sha1 groups, `get_sha1_values`), `delete_folder`,
  `delete_file_source`, `reimport_folder` (`folder.path`), `_readonly_guard`, `_system_guard`.
  File-mode property creation must be refused (D7).
- `core/importer/importer.py`: `parse_headers` (default mode `'sha1'`), `verify_mapping` (raw
  `INSTANCES/FILES/FOLDERS_SCHEMA.select` with `sha1`, folder `path`; clones), `CsvImport._run`
  / `_build_commit` (new instances through `UpsertCommit.instances`, properties commit, values
  per batch as `Sha1Value` / `InstanceValue`, `random` tag colors), `import_tags`. L3: one
  commit group per import (D5), instances logged.
- `core/exporter.py: _write_csv, _build_key_column, _copy_images`: `INSTANCES/FILES/FOLDERS_SCHEMA`
  raw reads, `get_full_column`, `get_values_for_instances`, folder `path`.
- `core/file_source/base.py: update_file_source, update_sync_status, import_folder_tree,
  write_batch`; `local_reader.py`; `iiif_reader.py: ensure_source, save_config,
  on_import_complete`; `iiif_config.py`; `task/import_source_task.py: start` (resync by root
  `path`, `delete_folders` / `delete_files`). v2 items 1–3, 14, 15, 19.
- `core/task/generate_atlas_task.py` (sha1s of instances), `generate_thumbnails_task.py`
  (`get_local_paths`): unchanged if the API layer keeps hex sha1s.
- `core/plugin/plugin_interface.py`: `get_*` (v2 structs), `instances_of`, `sha1s_of`,
  `get_instances_under_folder`, `add_property` (default mode `'sha1'`, id from project.db),
  `add_property_group`, `ensure_property`, `adopt_property`, `ensure_tags`, `__tag_ids`,
  `set_sha1_values(_many)`, `set_instance_values(_many)`, `__set_values`, `apply_commit`,
  `apply_upsert_commit`, `apply_delete_commit` (each its own commit; D4: one `group_id` per
  action call). `panoptic/plugin.py` exports `Sha1Value`, `FileValue`, `InstanceValue`,
  `DataCommit`, `UpsertCommit`, `DeleteCommit`, `Commit`, `Instance`, `File`, `Folder`,
  `FileSource`, `Property`, `PropertyGroup`, `Tag`: keep the names (D4).
- `core/server/panoptic_server.py`, `core/watcher/db_watcher.py` (step 5 list).
- `core/panoptic/panoptic.py` and `routes/panoptic_routes.py`: conversion flow (step 6 list).
- Outside `panoptic_back`: `panoptic_plugin_sdk/panoptic_plugin/db` reads `data.db` v2 directly
  for out-of-process plugins (the Rust-port protocol). Not covered by the plan (D4 is about
  in-process plugins); it breaks on L3.

### Step 8 (cleanup)

- Delete `core/databases/data/` (create, models, resolver, data_writer, data_reader;
  `system_properties.py` moves or is rewritten), the old part of `conversion.py`, the
  `DataReader` / `DataWriter` imports listed above.

## 4. Tests on the old layer

Old-layer references per test file (`grep` of the v2 names): `test_data_db.py` 85,
`test_undo_redo.py` 52, `test_plugin_api.py` 41, `test_conversion.py` 10,
`test_readonly_properties.py` 6, `test_legacy_migration.py` 6, `test_import_export.py` 5,
`test_plugin_interface.py` 2, `test_project_db.py` 1. `test/contract` talks HTTP only: it
is the end-to-end check of D2 (needs `websocket-client` on the path, see the plan's step 1
result).
