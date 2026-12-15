# Subimages, sets, weighted tags: layout 5

Status 2026-12-10: plan, decided with the user. The spec part (notes 01, 02, 03, 04, 05, 09)
is edited first; the Python steps then run one agent each, in order, checked in between.

## 1. What changes

The `box` design of note 01 (layout 4) is replaced. Layout 5 = layout 4 (`instance_images`)
plus:

1. **No `box` property.** `dtype = 'box'`, property mode `'box'`, the `boxes`, `box_values`
   and `box_tag_values` tables, the box info columns (`label`, `confidence`, `color`) and the
   region key are removed.
2. **Subimages.** A subimage is a rectangle of an image with an id of its own:
   `subimages(id, image_id, x0, y0, x1, y1, sequence)`.
   - Each subimage is its own entity. Two identical rectangles are two subimages; nothing is
     unique on coordinates.
   - Coordinates stay integers in 1/10000 of the EXIF-rotated frame (as in layout 4).
   - **Not editable for now.** A writer refuses to update a subimage; a new rectangle is a new
     subimage. The log row already carries the coordinates in `changes`, so a later "adjust
     coordinates" is an `op` 2 on the same id with no format change: the values stay (they
     are keyed by id), the subimage's vectors are deleted.
   - **Subimages take the image properties.** A property of mode `'image'` applies to images
     and to subimages: one definition (name, type, tag list), two value tables:
     `image_values` / `image_tag_values` for images, `subimage_values` /
     `subimage_tag_values` for subimages. The engine holds one column per (property, level).
     There is no `'subimage'` mode.
   - Owned by the parent image (purge, undo of a purge). Owns its value rows.
   - Vectors in `media.db` keyed by subimage id (`subimage_vectors`, note 02 already).
   - Table ids: 6 `subimage_values`, 7 `subimage_tag_values`, 8 `subimages` with key
     (`image_id`, `id`), so an image's subimages are one range of `entity_log` and of the
     tombstones. The numbers were never shipped with their box meaning, so they are reused.
3. **`weighted_multi_tags`.** A new dtype: a cell is a list of (tag id, weight), the weight a
   REAL in 0..1 (a detector's confidence, a classifier's score).
   - Stored in the three tag tables, which get a `weight REAL` column: NULL for `multi_tags`
     (and sets), set for `weighted_multi_tags`. One row per (cell, tag), as today.
   - Logged in `entity_log.value` for table ids 4, 5, 7 (NULL for `multi_tags`). `op` 1 adds
     the row with its weight, `op` 2 changes the weight, `op` 3 removes it.
   - Type changes: `multi_tags` → `weighted_multi_tags` sets weight 1.0 on every row;
     back drops the weights. Both in the commit that changes the dtype.
   - Engine: CSR (offsets, tag ids) plus a parallel `f32` weight array.
4. **Sets.** A fixed classification per entity kind: instance sets, image sets, subimage sets.
   An entity is in zero to all sets of its kind.
   - Each kind has one system property of dtype `multi_tags` (`system_key` `instance_sets`,
     mode `instance`; `image_sets` and `subimage_sets`, mode `image`) with its own tag list.
     A set is a tag of that list. Membership rows are ordinary tag rows (`weight` NULL).
   - Created with the file, under commit 0. A writer refuses to delete them, or to change their
     dtype, mode or tag list. Sets themselves (the tags) are created, renamed and
     deleted like tags, undoably. Deleting a set removes its memberships (owned rows).
   - `image_sets` takes values on images only, `subimage_sets` on subimages only (a system
     key restricts the kind; width, height, format and EXIF are images only too).
   - **Indexed.** "Members of set S" is one covering range of the existing
     `*_tag_values_tag(tag_id)` index (`tag_id = S AND property_id = P`). Scratch check
     (Python `sqlite3`, 1M images, 2026-12-10): 10k members in 1.3 ms. A column load
     restricted to a set (`JOIN` on the members) took 5.5 ms at 1% of the rows, 101 ms at
     30% and 295 ms at 90%, against 183 ms for the full column. Loading only a set's cells
     pays below about half the rows. Tabs over sets are later work (note 05 §10).
   - **One parent at most** (added 2026-12-10 from the user's set note): sets form a tree. A
     writer refuses a second parent, a parent from another list, and a cycle. A set includes
     its sub-sets' members wherever it is selected. A tab's scope is the union of chosen sets
     (note 06 §3), never an intersection; that part is engine / front work, not in this plan.
5. **Layout version 5.** `PRAGMA user_version = 5`.

### Deliberately left out

- No front work: the HTTP / socket contract stays as it is. The adapter hides subimages,
  set properties and `weighted_multi_tags` properties from the front's routes (they would
  show as unusable columns), and keeps one image per instance at the API (the first of
  `instance_images`). Plugins see everything through the plugin API.
- Bulk delete of a set's subimages writes one tombstone and one log row per subimage (a
  1M-subimage detector run = 1M rows). Accepted for now; noted as an open question in 01 §8.

## 2. Spec edits (done by the main session, before step 1)

Done 2026-12-10. The drawDB files in `sql/` are still behind (01 says so).

- **01**: §1 version 5; §2 lists `subimages`; §3 DDL (drop box tables, add `subimages`,
  `subimage_values`, `subimage_tag_values`, `weight` on the tag tables, properties' dtype /
  mode comments, set system properties created with the file); §3 notes (coordinates,
  subimages, weights, sets replace box sets and region key); history table, table ids,
  ownership, finding owned rows; §4 encoding rows; §7 rule wording; §8 new open question.
- **02**: `subimage_vectors` stays; keys sentence unchanged.
- **03**: §1 subimage level, §6 properties (no `box` property; subimages and sets).
- **04**: nothing beyond wording (subimages already belong to the image).
- **05**: levels, identity, value domain (`weighted_multi_tags`, no `box`), system and
  derived columns, loads, changes; §10 tabs over sets.
- **09**: plugin reads and writes for subimages, weights and sets; no namespace, no boxes.

## 3. Python steps

The Python backend is on layout 3 (`panoptic_back/notes/layout3_plan.md`), one image per
instance. It goes to layout 5 in full, `instance_images` included. One real file is on
layout 3 (`~/panoptic-guide-demo/projects/mountains/data.db`): layout 3 files are upgraded
in place, v2 files migrate straight to 5.

Rules for every step: those of `layout3_plan.md` ("Rules for every step"), with "01" read as
the edited note 01 and this note. The store code stays in `core/databases/layout3/` (no
rename: a module rename is churn with no gain; `LAYOUT_VERSION` says the truth). The SDK
copies (`panoptic_plugin_sdk/panoptic_plugin/db/layout3/`) are re-synced from the backend at
the end of every step that changes a copied module, keeping their own import lines. Each step
appends its result to §4.

0. **Baseline.** No code change. Run `test/layout3`, the full backend suite and the SDK tests;
   record counts and failures here. List every use of `instances.image_id` / `file_id`,
   `boxes`, `box_values`, `box_tag_values`, `region`, `MODE_BOX` in backend and SDK.
1. **Schema, codecs, table ids.** Layout 5 DDL as in 01 §3, `LAYOUT_VERSION = 5`, the three
   set properties and tag lists created with the file under commit 0 (with their `entity_log`
   rows, so they resolve). Table ids 6, 7, 8 renamed and table 8's key (`image_id`, `id`).
   Codec: `weighted_multi_tags` (list of (tag id, weight), weight checked 0..1, finite), the
   coordinate check (no region key). Unit tests.
2. **Writer, resolver, replay, compaction.** Instances with an ordered image list (logged
   field `images`, rewrite of the instance's `instance_images` rows, stamped on `instances`);
   subimages (create, delete, refused update, owner image, purge and undo of a purge by the
   (8, image_id) range); tag rows with weights (`op` 1 / 2 / 3, `value` = weight); type
   changes `multi_tags` ↔ `weighted_multi_tags`; set properties and set tag lists protected;
   kind restriction of `image_sets` / `subimage_sets` and image-only system keys.
   Compaction folds weights and subimages. Tests ported from the box tests, plus new ones.
3. **Reader and adapter.** Instance → images (CSR in position order); the API's single
   image per instance is the first one; subimage rows and subimage columns; weighted columns;
   set members by the tag index. The front routes hide subimages, set properties and
   weighted properties (§1, left out). Tests.
4. **Migration and upgrade.** v2 → 5 (each instance gets one `instance_images` row; the log's
   instance `changes` carry `images`). Layout 3 → 5 in place: one transaction; refuse if a
   box table has rows; drop the box tables; create `instance_images` from `instances.image_id`
   / `file_id` and rebuild `instances` without those columns; rewrite instance log rows'
   `changes` to the `images` form; add `weight`; create subimage tables and the set
   properties; `user_version = 5`; keep a backup as the v2 migration does. Run on the v2
   fixtures and on a scratch copy of the mountains project.
5. **App and plugin API.** Project, importer (one image per new instance), routes, exporter,
   watcher, plugin interface: `create_subimages`, `delete_subimages`, values / tags /
   weighted tags on subimage ids for image-mode properties, set create / list / add /
   remove / members, reads of subimages. SDK re-sync and its tests. Full suite and contract
   tests against the step 0 baseline.
6. **Set tree, then end to end.** First the set tree rule (§1 item 4): the writer refuses a
   second parent, a parent from another list and a cycle on set tags (undo / redo included);
   `set_members` (reader and plugin API) includes sub-sets' members, with an option for direct
   members only. Tests. Then the end to end below. Backend on a scratch copy of the upgraded mountains project and of a
   migrated v2 project: open, edit, tag, undo / redo, import, delete a property; plugin
   path: create subimages, set weighted tags on them, put them in a set, undo the call,
   purge an image with subimages and undo the purge. Update `python-layout3-port` facts in
   this note's §4.

## 4. Step results

(appended by each step)

### Step 0: Baseline (2026-12-10)

No code changed. pytest 9.2 from the scratchpad, run with `panoptic_back/.venv/bin/python`.

**Tests**
- `test/layout3`: 604 tests, 602 passed, 2 failed, 0 errors, 0 skipped. Both failures are in
  `test_layout3_schema.py`: `test_ddl_matches_the_spec_block` and
  `test_created_schema_equals_the_spec_schema`. They compare the code's DDL with note 01's
  §3 block, which is now layout 5 (box tables, `instances.image_id`/`file_id` indexes).
  Expected; step 1 fixes them.
- Full backend (`test` + `panoptic/migration/tests`, no pytest.ini at the root,
  `test/pytest.ini` is empty): 1772 tests, 1760 passed, 12 failed, 0 errors, 0 skipped, 494 s.
  These are the 2 schema failures above plus 10 in `test/contract/test_contract.py`:
  `test_01_socket_connect` (socket.io namespace failed to connect), then 02, 03, 05, 08, 10
  and 13 time out waiting for socket events, `test_06_reads_after_import` and
  `test_11_csv_export_import` have golden mismatches (06_init_state.json, 11_export_csv.json;
  goldens are modified in the worktree), and `test_12_tasks_folders` fails with
  KeyError 'folder_by_path'. The contract failures come before any layout 5 work: they are
  the baseline for step 5. Most follow from the socket connect failure.
- SDK (`panoptic_plugin_sdk/tests`): 22 tests, 21 passed, 1 failed:
  `test_layout3.py::test_runtime_units_through_the_backend` (ModuleNotFoundError
  `websockets`: an environment gap, not a code bug).

**Uses to change** (B = `panoptic_back/panoptic/`, S = `panoptic_plugin_sdk/panoptic_plugin/`;
`*` = the SDK copy in `S/db/layout3/` has the same lines). Uses of `image_id` as the key of
`image_values`/`image_tag_values`/`files` stay and are not listed.
- `layout3/schema.py`* :73-78 `instances.image_id`/`file_id` and their indexes → `instance_images`;
  :81-99 `boxes` table → `subimages`; :157-158 dtype/mode comments ('box') → drop;
  :218 comment; :238-245 `box_values` → `subimage_values`; :269-277 `box_tag_values` →
  `subimage_tag_values`; tag tables get `weight`; `LAYOUT_VERSION` → 5.
- `layout3/table_ids.py`* :14-16 BOX_VALUES/BOX_TAG_VALUES/BOXES → SUBIMAGE_* (6, 7, 8);
  :60 `_BOX_FIELDS` → subimage fields (no region/label/confidence/color); :69-72 TableInfo
  rows (table 8 key (`image_id`, `id`); instance fields `key`, `images`); :96-97 value/tag
  sets; :116, :122-124, :129-138, :142 ownership (subimage owned by image; no box-set owner);
  :152-163 MODE_BOX, `_VALUE_TABLE`/`_TAG_TABLE` by mode, the 'box' dtype guard → mode
  'image' maps to two tables by level.
- `layout3/codec.py`* :28-33 BOX dtype → drop, add `weighted_multi_tags`; :58 doc;
  :211-270 `check_box` keeps as the coordinate check, `region_key` removed.
- `layout3/writer.py`* :7-37 docs; :60-61 imports; :72-76 ROW_TABLE_IDS/table list; :85 MODES
  (no box); :97-99 field types (INSTANCES `images` list, SUBIMAGES coords only); :109-139
  required/immutable/references/mode maps; :929-1043 box set key, `_box_key`,
  `_region`, region diff → subimage key by image, no update; :1022-1023, :1079-1086,
  :1133-1134 box set checks → subimage/weight/set checks; :1226-1228 log key (8, image_id, id);
  :855-886 `_add_file_instances`, image use checks read `instances.image_id`/`file_id` →
  `instance_images`.
- `layout3/resolver.py`* :22-23, :44-76 table order, MODE_BOX maps, owners; :95-96
  HEX_FIELDS region → drop; :269-300 `_box_alive` → subimage alive (image only);
  :307-313 instance `image_id` nulling → per-image rows; :336-353 `_box_owner_dead`;
  :458-510 purge of an image's boxes → subimages (8, image_id) range; :582-596 box set
  delete → drop; :622-628 `_boxes_changed`; :710-723 conflict checks on
  `instances.image_id`; :735-743 maps.
- `layout3/reader.py`* :42 `_INSTANCE_COLUMNS` (`image_id`, `file_id`); :226-229 instance →
  image query; :322-329 `instances(file_ids=)` filter → join via `instance_images`/files.
- `layout3/adapter.py`* :57 `file_id` computed key; :411-442 instance rows `image_id`,
  `COUNT(DISTINCT image_id) FROM instances`; :550-557, :612-619 base lines, sha1/file_id
  system values; :811 `JOIN files f ON f.id = i.file_id`; :921-951 change rows; :980-986.
  All → first image of `instance_images` (API keeps one image per instance).
- `layout3/adapter_writes.py`* :270-282 instance fields `image_id`/`file_id` → `images`.
- `layout3/replay.py` :22, :56-98 BOXES states, `codec.BOX`, instance `image_id` → subimages,
  `images`.
- `layout3/compaction.py` :36-45 table list; :274-327 `box()`, BOXES alive by box set and image
  → subimages by image.
- `layout3/migrate_build.py` :66 `'boxes': None`; :586-596 instance changes `image_id`/
  `file_id` → `images` + `instance_images` rows. `migrate_check.py` :86, :124 instance
  `image_id` checks. `migrate_source.py` :313-324 v2 file values (stay).
- B `core/exporter.py` :77-246, `core/importer/importer.py` :194-574,
  `core/file_source/base.py` :252-276, `core/plugin/plugin_interface.py` :226-227,
  `routes/project_routes.py` :129-142, :636-683, `models/stream_models.py` :25, :67,
  `data/models.py` :86 (`Instance.file_id`): API-level single `file_id`/`sha1` per instance.
  Stays (adapter gives the first image); importer/file_source write one image per instance.
- S `db/reader.py` :199-247, `models.py` :188, `project.py` :180, `testing.py` :99-104:
  instance `file_id` at the plugin API; stays, plus new subimage/set/weight reads (step 5).
- `B/migration/` (old v1/v2 migrator: `writers/data_db.py` :114, `postcheck.py` :218-231,
  `readers/prehistoric.py`): writes v2 `instances.file_id`, not layout 3; unchanged.
- No `MODE_BOX`/`BOXES`/region use outside `layout3/`.

**SDK deltas** (`panoptic_plugin_sdk/tools/sync_layout3.py` does the copy). Copied: adapter,
adapter_writes, codec, errors, reader, resolver, schema, table_ids, writer (not compaction,
replay, migrate_*). Each copy differs from its backend module only by: the 2-line "Copied
from ... Do not edit" header, and imports rewritten to relative (`from . import codec`,
`from .x import`) with outside-layout3 names (`orjson`, `data.models` structs,
`SYSTEM_PROPERTY_MAP`, `stream_models`) imported from `._compat`. `_compat.py` is SDK-only
(SDK models re-exported, a copy of the system property list, json-based orjson shim, stub
stream models). `__init__.py` differs only by the backend's docstring. No logic deltas: a
re-sync with the tool loses nothing. `_compat.py` must gain any new outside name (and the
system property list the set keys, if they go there).

### Step 1: Schema, codecs, table ids (2026-12-10)

**Tests** (pytest from the scratchpad, `panoptic_back/.venv/bin/python`)
- `test_layout3_schema.py` + `test_layout3_codec.py`: 262 tests, all pass (the 2 baseline
  failures are fixed; new tests for ownership/levels, set properties, weighted codec, rects).
- `test/layout3` in full: 636 tests, 299 passed, 101 failed, 236 errors. All 337 are one of two
  expected causes, none is in schema / codec / table-id code:
  - **294, step 2** (instance image list): `KeyError: 'file_id'` / `no such column: r.images`.
    `instances` has no `image_id` / `file_id` in layout 5, and the writer / resolver /
    reader / adapter still write and read them. Any test that creates an instance fails in
    setup. Per file: writer 66, undo 51, migrate 40, structure 39 (incl. the box tests, to be
    ported to subimages), compaction 26, adapter 25, reader 17, adapter_writes 14,
    adapter_structure 8, migrate_project 8.
  - **43, step 4** (migration): v2 → 5 keeps the v2 property ids, which now clash with the
    set properties 1-3 that the new file already holds (`UNIQUE constraint failed: entity_log`,
    or `property 1: dtype multi_tags cannot change to id`). adapter_fixtures 32,
    migrate_project 11.
- SDK (`panoptic_plugin_sdk/tests`, re-synced): 22 tests, 2 passed, 20 errors. All errors are in
  setup with `no such column: r.images` (step 2) or come from it, in test_db (11) and test_layout3 (9).
  The full backend suite was not run (not required this step).

**Files changed**
- `layout3/schema.py`: DDL = 01 §3 block (layout 5), `LAYOUT_VERSION = 5`, docstrings.
  `create_set_properties` runs in `_create`, in the creating transaction after the baseline
  commit row. It takes one sequence (`UPDATE sequence … RETURNING`, so a new file is at
  sequence 1), creates tag lists 1-3 and properties 1-3 ("Instance sets", "Image sets",
  "Subimage sets"; dtype `multi_tags`, access `write`, group NULL), and logs them as op 1 under
  commit 0 with `changes` = every field but id/sequence, in `TABLES[...].fields` order. They
  are written directly, not through `Writer`: the writer needs an opened file and makes its own
  commit, and `writer` imports `schema` (a cycle).
- `layout3/table_ids.py`: 6/7/8 = `SUBIMAGE_VALUES` / `SUBIMAGE_TAG_VALUES` / `SUBIMAGES`.
  Table 8 has keys (`image_id`, `id`) and fields (x0, y0, x1, y1). Instance fields are
  (`key`, `images`). `LogKind.TAG_ROW`, with `PRESENCE` kept as an Enum alias, so existing
  callers still work. `TableInfo.weighted` is true for 4, 5, 7. OWNS: images own subimages,
  subimages own 6/7, there is no box-set owner. `MODES` = {image, instance}; `MODE_BOX` is
  gone. New row levels `LEVEL_INSTANCE/IMAGE/SUBIMAGE`, with `MODE_LEVELS`, `LEVEL_ROW_TABLE`,
  `TABLE_LEVEL`, `ROW_OWNER_TABLE`. `DTYPE_MULTI_TAGS`, `DTYPE_WEIGHTED_MULTI_TAGS`,
  `TAG_ROW_DTYPES`. `SYSTEM_KEY_INSTANCE_SETS/IMAGE_SETS/SUBIMAGE_SETS` and `SET_SYSTEM_KEYS`
  (key → (mode, level)). `value_table_id(mode, dtype, level=None)`.
- `layout3/codec.py`: `BOX`, `region_key` and `hashlib` are gone. `check_box` is now
  `check_rect`, and coordinate errors carry `dtype = codec.RECT` ('rect'). New
  `WEIGHTED_MULTI_TAGS` (in `ROW_DTYPES`), `encode_weight`, `encode_weighted_tags` (list of
  (tag id, weight) pairs, weight a finite real in 0..1 and not a bool, no duplicate tag,
  `None` = no value), `check_weighted_tags`, and lenient `decode_weight` /
  `decode_weighted_tags`.
- Renames only, so the package imports (`# step 2:` / `# step 3:` TODOs at the spots to
  redesign):
  - `writer.py`: subimage `Row` / `Delete` and `weighted_multi_tags` values raise
    `NotImplementedError("step 2: …")`. The box-set key, region and confidence code is
    removed. The mode maps have no box entry. Instance fields are still the layout 3 ones
    (TODO).
  - `resolver.py`: subimage tables are mode `image`. `MODE_TABLES` is keyed by level, and
    `_rows_gone` / `_rows_back` take a level. A subimage is alive with its image (k1). A purge
    deletes `subimages` rows; an undone purge re-reads the `(8, image_id)` log range. Tag
    tables accept both tag-row dtypes. `HEX_FIELDS` is empty. `_instance_adjust` has a TODO.
  - `compaction.py`, `replay.py`: subimage alive = image alive (keyed by image id).
  - `adapter.py`: the box filter is dropped (TODO step 3: hide sets / weighted).
  - `migrate_build.py`: `'subimages'` in `SEQUENCE_TABLES`.
- Tests: `test_layout3_schema.py` (layout 5 tables/indexes, user_version 5, sequences +1, set
  property tests: created with the file, logged under commit 0 with the right `changes`,
  resolve by `fold` to the stored rows, three distinct lists, created once by concurrent
  creators, version 3 refused). `test_layout3_codec.py` (box/region tests replaced by rect
  and weighted tests). `test_layout3_writer.py::test_reserve_ids_…` (sqlite_sequence now
  holds properties and tag_lists). `test_layout3_structure.py` / `compaction.py`: symbol
  renames only.
- SDK: `panoptic_plugin/db/layout3/*` re-synced with `tools/sync_layout3.py` (`--check`
  clean). There are no new outside imports, so `_compat.py` is unchanged.

**Deviations from 01**
- None in the DDL. Set property and tag list names and `access = 'write'` are not in 01: they
  were picked here.
- A new file is at sequence 1, not 0: the set rows take a sequence under rule 1. Every test that
  counted sequences from 0 on a new file shifts by one.

**Open points for step 2 (and later)**
- Instances: `images` field ↔ `instance_images` rows (writer `_FIELD_TYPES`, `_REFERENCES`,
  resolver upsert / `_instance_adjust` / structure checks, `_add_file_instances`, image-use
  checks). This one change unblocks the 294 failing tests.
- Subimages in the writer: the key is `(image_id, id)` (`_log_row`, `_create`'s has-log check
  on k2, `stored()` lookup), `image_id` is required and immutable but is a key, not a field,
  updates are refused, the image must be alive (reference). `_check_row` already calls
  `check_rect`.
- Weighted tag rows: op 1/2/3 with `value` = weight, `fold` of `TAG_ROW` (it still returns
  `True` and ignores the value), `to_stored` / `value_columns` (`weight` column), and the
  type change multi_tags ↔ weighted_multi_tags (writer `_update` only allows tag ↔ multi_tags).
- Sets: protect the three set properties and lists. Restrict `image_sets` to image cells and
  `subimage_sets` to subimage cells. Image-only system keys (width/height/format/EXIF).
  Find properties by `system_key`, not by id.
- `_rows_gone(LEVEL_IMAGE, …)` / `LEVEL_SUBIMAGE` select properties by mode `image` for both
  levels. Check this against the set restriction (`image_sets` never has subimage rows).
- Step 4: the v2 migration keeps v2 property / tag-list ids, which clash with the set ids 1-3.
  Either remap the v2 ids (it is a migration, so ids may move if the front state is rebuilt),
  or create the set properties after the v2 rows (ids above the v2 maximum, `schema._create`
  without sets plus an explicit call). The second keeps v2 ids and looks simpler.

### Step 2: Writer, resolver, replay, compaction (2026-12-10)

**Tests** (pytest from the scratchpad, `panoptic_back/.venv/bin/python`)
- `test/layout3`: 651 tests, 524 passed, 55 failed, 72 errors. Writer, undo, structure,
  compaction, schema, codec and the new `test_layout3_layout5.py` all pass (step 1 had 299
  passed). The 127 left are all reader / adapter or migration code:
  - **36, step 3** (reader / adapter read `instances.image_id`): `reader.py` :228, :333, :361
    and `adapter.py` :441 (`no such column: image_id`), plus test code that inserts instances
    with `image_id` by plain SQL (`test_layout3_adapter.py` :89, :103, :271, :352;
    `test_layout3_reader.py` :107, :202, :246) and `test_layout3_reader.py::test_schema_reads`
    (counts the 3 set properties). Per file: adapter 18, reader 8, adapter_writes 6,
    adapter_structure 4.
  - **91, step 4** (migration): `migrate_check.py` :86 reads `instances.image_id` (migrate 40,
    migrate_project 8); `test_legacy_chain` (11) hits the v2 / set id clash in
    `migrate_build.py` :341 (`UNIQUE constraint failed: entity_log`); adapter_fixtures (32) now
    stop on the set protection ("the dtype, tag_list_id … of the set property cannot change"):
    the v2 properties 1-3 land on the set property ids.
- SDK (`panoptic_plugin_sdk/tests`, re-synced, `--check` clean): 22 tests, 10 passed, 12 failed.
  11 are the SDK copy of `reader.py` (:228, :335, `no such column: image_id`, step 3); 1 is
  `test_runtime_units_through_the_backend` (`websockets` missing, environment, as in step 0).
  `test_new_project_is_layout3_with_system_properties` now expects `user_version` 5.
- New tests: `test_layout3_layout5.py` (14: list rewrite + undo / redo, delete and undo of an
  instance with its list, list checks and image once per instance, placeholders in a list, a
  redo breaking the list references, *delete files* with multi-file instances, weighted op 1 / 2
  / 3 + undo at the three levels, weight checks, multi_tags ↔ weighted both ways + undo, an
  out-of-order type change, set protections, set memberships and levels, image system keys
  image-only, compaction of weights / subimages / lists). `test_layout3_structure.py`: box tests
  ported to subimages (create / log / refused update, values and delete with undo, levels incl.
  `tag` cells and tag ↔ multi_tags at the subimage level, dead owners, purge + undo of a purge
  with subimages and their values, a purge refused while any list holds the image, a subimage of
  an undone commit under a purged image), instance checks, and the randomized history with lists,
  reorders, subimages and their values / tags. `test_layout3_compaction.py`: subimage dead owners
  at H (purged image, deleted property). `test_layout3_writer.py`: the random history also writes
  weights and toggles multi_tags ↔ weighted (checked against `replay` and through compaction).

**Files changed**
- `layout3/writer.py`: instance field `images` (type `pairs`: `[image_id, file_id|None]`,
  placeholders mapped, an image once, `None` = `[]`); every image of an alive instance must be
  alive, a file hint is checked only for a pair new to the list. `_add_file_instances` deletes an
  instance only when every entry's file is among the deleted files; `_image_used_after` /
  `_orphans` read `instance_images`. Subimages: `Row(SUBIMAGES, id, {image_id, x0..y1})` creates
  (image alive, `check_rect`), log key `(image_id, id)` with only the coordinates in `changes`,
  `Delete` logs op 3 under the same key, any `Row` on an existing subimage raises
  `WriteError("… not editable …")`. `Value(..., level=None)`: `LEVEL_SUBIMAGE` for subimage cells.
  Weighted cells (`_weighted_cells`: op 1 with weight, op 2 on a weight change, op 3), a weight on
  a `multi_tags` cell refused. dtype changes: tag ↔ multi_tags (all levels) and multi_tags ↔
  weighted (op 2 per row, 1.0 / NULL); others refused. Sets: delete of a set property or its tag
  list refused, dtype / mode / tag_list_id / system_key of a set property fixed, a set system key
  refused on any other property; `_check_level`. The layout 3 `_VALUE_TABLE` / `_TAG_TABLE` /
  `_ROW_TABLE` maps are gone (`table_ids.value_table_id`, `LEVEL_ROW_TABLE`).
- `layout3/resolver.py`: tag row state `(weight,)`, stored column `weight`, normalized by the
  property's dtype; instance stored form `(key, images JSON)` (`instance_lists`, `images_json`,
  `read_stored`), `_write` rewrites `instance_images` (positions 0..n-1) with the upsert and
  drops them with the instance (owned, no tombstone); an image removed for good drops out of a
  list; structure check on `instance_images`; `tag` cells of an image property in both value
  tables. The `(8, image_id)` range on an undone purge brings subimages and their values back.
- `layout3/replay.py`: weights (normalized), instance lists, `result_rows` via `read_stored`.
- `layout3/compaction.py`: tag rows fold their weight in `value`; instance rows fold `images`;
  subimage owners at H as before (8 before 6 / 7, none under an image purged at H).
- `layout3/adapter_writes.py`: one line, the API's single image as a one-pair `images` list
  (needed for the adapter to write at all; the rest of the adapter is step 3).
- `layout3/table_ids.py`: a comment.
- Tests: `layout3_harness.py` (instances with `images`), `test_layout3_structure.py`,
  `test_layout3_compaction.py`, `test_layout3_writer.py`, new `test_layout3_layout5.py`; SDK
  `tests/test_layout3.py` (user_version 5). SDK copies re-synced; no new outside import, so
  `_compat.py` is unchanged.

**Deviations from 01 (and choices 01 leaves open)**
- A tag row's stored weight follows the property's current dtype: NULL for `multi_tags`; a
  weighted row with no logged weight gets 1.0. 01 only says the type change writes op 2 rows; an
  out-of-order flip of that commit (or rows written while it was undone) would otherwise leave
  weights on a `multi_tags` property or NULL on a weighted one. Compaction folds the raw logged
  weight, so a fold changes no resolution.
- tag ↔ weighted_multi_tags is refused (go through multi_tags).
- Any `Row` on an existing subimage is refused, even with the same coordinates.
- "Image system properties take image cells only" is implemented as: an `image` property with a
  non-NULL `system_key` other than `subimage_sets` takes image cells only. The writer has no list
  of image system keys (width, height, format, EXIF, sha1, folder all match).
- A set system key is refused on any property written through the writer (create or update), so
  `system_key` finds one property per set kind.
- A file hint in an instance list is checked (alive file) only when the pair is new: renaming an
  instance whose hint names a deleted file must not be refused (01: a hint may be dead).
- No re-pointing operation: the writer has no content-change ("values follow") write yet; the
  caller writes the new list (step 5, note 04).

**Open points for step 3 / 4**
- Step 3: `reader.py` :228 (instance → image), :333 (`instances(file_ids=)`), :361 (changes
  since: instance rows) and `adapter.py` :441 → `instance_images` (first image at the API);
  re-read an instance's list when its `instances` row is newer (01 §7 readers rule 3); weighted
  columns read `weight`; subimage rows / columns; hide set and weighted properties at the front
  routes. Fix the test code that inserts `instances(image_id, …)` by SQL and
  `test_schema_reads` (set properties). The SDK reader copy follows by re-sync.
- Step 4: `migrate_check.py` :86 and `migrate_build.py` (instance `changes` with `images`,
  `instance_images` rows) and the v2 / set id clash (now also refused by the set protection when
  v2 property 1-3 rows are re-applied through the writer).
- `Value.level` is the writer's way to address subimage cells; the plugin API (step 5) should
  use it rather than a new write kind.

### Step 3: Reader and adapter (2026-12-10)

**Tests** (pytest from the scratchpad, `panoptic_back/.venv/bin/python`)
- `test/layout3`: 658 tests, 567 passed, 19 failed, 72 errors. Reader, adapter, adapter_writes and
  adapter_structure all pass (step 2 left 36 failing there). The 91 left are all step 4 (migration):
  - 48: `migrate_check.py` :86 reads `instances.image_id` (migrate 40, migrate_project 8);
  - 11: `test_legacy_chain` (migrate_project), the v2 / set id clash in `migrate_build.py`
    (`UNIQUE constraint failed: entity_log`);
  - 32: adapter_fixtures, v2 properties 1-3 land on the set property ids and stop on the set
    protection ("the dtype, tag_list_id … of the set property cannot change").
- New `test_layout3_reader_layout5.py` (7): instance list read (CSR, position order) and its
  re-read after a reorder / delete / undo; the API image is position 0 (`get_instances`,
  `file_id` filter, empty list → no sha1 / file); subimage rows, image → subimages, image vs
  subimage columns of one property, subimage values / tag cells / rows / tombstones in deltas;
  weighted load (pairs; a bad weight is skipped and counted), weighted delta rows and cells with
  weights, `multi_tags` rows with `weight` None; set members of the three kinds + the query
  plan; front adapter hides vs `show_hidden=True` (init state, properties, tags, values, column
  route, `instance_values`, delta, history counts); front writes refused on hidden properties /
  tags / a new weighted property, accepted on the plugin path.
- Fixed tests: `test_layout3_reader.py` (instance rows by SQL → `instance_images` rows, the CSR
  return, `images` in instance rows, `test_schema_reads` and the small-table count with the 3 set
  properties / lists), `test_layout3_adapter.py` (SQL instance inserts → `instance_images`).
- **Set members query plan**: `SELECT <row> FROM <x>_tag_values WHERE tag_id = ? AND
  property_id = ?` gives `SEARCH … USING COVERING INDEX <x>_tag_values_tag (tag_id=? AND
  property_id=?)` on all three tables: the index on `tag_id` of a WITHOUT ROWID table carries
  the primary key, so the property is part of the seek, not a filter.
- SDK: re-synced (`--check` clean), no new outside import (`_compat.py` unchanged). 22 tests, 21
  passed; 1 failed, `test_runtime_units_through_the_backend` (`websockets` missing, environment).
- The full backend suite was not run (step 5 switches the app).

**Files changed**
- `layout3/reader.py`: `Column.level`; `load_column(..., level=None)` (None = the mode's first
  level, `LEVEL_SUBIMAGE` = subimage cells of an 'image' property); `weighted_multi_tags` cells
  are lists of `(tag id, weight)`, bad weights skipped (counted with `count_skipped`).
  `instance_images(ids)` returns `InstanceImages` (CSR: `instance_ids`, `offsets`, `image_ids`,
  `file_ids`, `lists()`), one scan of `instance_images` in key order. `instances()` rows carry
  `images` ([(image_id, file_id)] by position), no `image_id` / `file_id`; `file_ids=` matches
  any entry's hint. New `subimages(ids, image_ids)`, `image_subimages(image_ids)`,
  `set_properties()` (by `system_key`), `set_members(system_key, set_id)`. `changes_since`: values
  of table 6, tag rows of table 7, tag rows as `(pid, row, tag, weight, seq)`, tag cells with
  weights for weighted properties, `instances` with their whole list, `instance_lists` (id → list,
  None for an instance tombstoned in the window and not alive again), `subimages`.
- `layout3/adapter.py`: `front_hidden(properties)` (the one filter: set properties, weighted
  properties, the tag lists only they use) applied in `_Schema(reader, show_hidden)`;
  `Adapter(conn, show_hidden=False)`, `_property()` for single-property reads. Instance image and
  file = position 0 (`_first_image`) in `get_instances`, base lines, system values, `_expanded`,
  delta instances, `count_instance_images`, `count_instances_per_folder`. Delta: subimage tables
  ignored, hidden values / properties / tags left out, a property turned weighted (once shown)
  sent as a delete, dead tags of hidden lists left out. History counts leave out weighted
  properties' rows for the front. Weighted values on the plugin path as `[[tag, weight], …]`.
- `layout3/adapter_writes.py`: `HiddenPropertyError`; `ApiWriter(conn, show_hidden=False)`; the
  translation keeps the full schema and refuses, for the front, properties / values / tags / tag
  creations / deletes naming a hidden property or a tag of a hidden list, and a new or changed
  property with dtype `weighted_multi_tags`. Instance writes were already the `images` form
  (step 2).
- Tests above; SDK copies re-synced.

**Deviations from 01 (and choices)**
- None from 01. Choices: the CSR leaves out instances with an empty list (the instance rows say
  they exist); `set_members` takes the set kind's system key, not a property id; a weighted row
  with a bad stored weight drops that entry only, not the whole cell.
- `count_instance_images` and `count_instances_per_folder` count position 0 only (the API image /
  file), consistent with D2; images at other positions are not counted.

**Open points for steps 4-5**
- Step 4: `migrate_check.py` :86 and `migrate_build.py` (instance `images`, `instance_images`
  rows), the v2 / set id clash (91 tests above).
- Step 5: `Adapter` / `ApiWriter` / `_Translation` serve both the routes and plugins
  (`plugin_interface.py` :109 and its `ApiWriter`, SDK `db/reader.py` :123, `project.py` :353 /
  :410, `testing.py` :302). They all still use the default `show_hidden=False`; the plugin ones
  must pass `show_hidden=True`. v2 structs have no weight field: plugin weighted reads come as
  values `[[tag, weight], …]` in `get_*_values` for now; the new plugin API should use
  `Reader.load_column` / `set_members` / `subimages` directly.
- A property turned back from weighted to `multi_tags` reappears in a front delta as an upsert,
  but its tags (unchanged rows, not in the window) are not re-sent: the front needs a reload
  then. Same for a front that has never seen a hidden list's tags. Rare; the route could ask for
  a reload when a property's visibility flips.
- The front's single image per instance hides images at positions ≥ 1 entirely (values,
  counts). Fine while only plugins write multi-image lists.

### Step 4: Migration and upgrade (2026-12-10)

**Tests** (pytest from the scratchpad, `panoptic_back/.venv/bin/python`)
- `test/layout3 test/test_conversion.py test/test_legacy_migration.py`: 699 tests, all pass
  (0 failures, 0 errors; step 3 left 91 failing here). This includes migrate (41), migrate_project,
  adapter_fixtures (32), the legacy chain (11 vendored fixtures) and the new upgrade tests.
  `test/test_layout3_app.py`: 13 pass. The full backend suite was not run (step 5).
- New `test/layout3/test_layout3_upgrade.py` (12). Its layout 3 files are made by `downgrade`: a
  layout 5 file written through the writer with history (file hints, a hint change, an undone
  commit, values, tags, a deleted property), turned back into the layout 3 form. The tests cover:
  - the downgraded file is detected as layout 3 and needs migration;
  - the upgrade gives back the same log (changes compared as JSON) and result tables, set rows
    left out. A hand-made `{"file_id": null}`-only row gets its image from the rows before it;
  - the schema equals a new file's, both as `sqlite_master` names and as `schema_signature`;
  - set properties get ids above every property / tag list id (the deleted property's too), are
    logged as op 1 under commit 0, and take one new sequence (the file's last);
  - after the upgrade: flips of the rewritten partial row and of a commit undone before the
    upgrade, undo / redo, a new instance write, replay equal each time;
  - refusal with a row in `boxes`, `box_values` or `box_tag_values`, or with box history. The
    file is byte-identical and no backup or report is left;
  - `migrate_project` on a layout 3 folder: backup (layout 3, journal mode DELETE), report JSON,
    `detect` = current afterwards, a second run refused;
  - a check failure injected into the transaction rolls it back;
  - `check_project` lists a layout 3 folder as openable ("migrated when opened").
- New `test_layout3_migrate.py::test_set_properties_come_after_the_v2_ids` (5 fixtures).
- SDK: `schema.py` changed, so re-synced (`--check` clean). 22 tests, 21 pass; 1 fails,
  `test_runtime_units_through_the_backend` (`websockets` missing, environment, as before).

**Mountains** (whole project folder copied into the scratchpad; the original was not touched):
`migrate_project` → upgrade, 0.11 s, data.db 4.50 MB → 4.59 MB.
- Before: 32 commits, 36 334 log rows, 2 915 instances, 2 913 images, 18 properties, 5 tag lists,
  1 598 tags. The box tables, box log rows and tombstones were all empty.
- After: 2 915 `instance_images` rows (each instance had an image), 2 915 instance log rows
  rewritten (all op 1; no partial rows in this file), 36 340 log rows (+6 set rows). Set
  properties 19 / 20 / 21 (`instance_sets`, `image_sets`, `subimage_sets`) with tag lists 18 / 19 / 20.
- Checks passed. The schema equals a new file's (50 objects), and replay equals the result tables
  (16 tables, 39 249 rows). Afterwards, through `Writer`: all 31 commits undone per author
  (None, 'default') and redone, replay equal after each pass, end state equal to the start.

**Files changed**
- New `layout3/upgrade.py`: `upgrade_project(folder)` (backup + report as the v2 migration, then
  `upgrade_file`), `upgrade_file(path)`, `schema_signature` / `fresh_signature`, `ddl_for(table)`.
  The whole upgrade is one `BEGIN IMMEDIATE` transaction on data.db, with both checks inside it
  before COMMIT. The steps are in the module docstring.
- `layout3/schema.py`: `open_data_db(..., sets=True)` / `_create(conn, sets)`. `sets=False` makes a
  new file without the set properties (copied module, SDK re-synced).
- `layout3/migrate_build.py`: instance `changes` carry `images` = `[[image_id, file_id|null]]` (no
  key when the instance has no image); `create_set_properties` runs after `_sequences()`, in the
  build transaction, with its own sequence.
- `layout3/migrate.py`: the new file is opened with `sets=False`. `migrate_project` hands a layout 3
  file to `upgrade_project`. New `backup_paths` and `write_report` (shared with upgrade).
  Docstrings updated.
- `layout3/migrate_check.py`: the instance image comes from `instance_images` position 0; the set
  properties are left out of the property comparison.
- `layout3/migrate_source.py`: `detect` gives `KIND_LAYOUT3` for `user_version` = `LAYOUT_VERSION`
  (5) and the new `KIND_LAYOUT3_V3` for 3. That kind is in `MIGRATABLE`, so `needs_migration`,
  `check_project` and `Project._open_data_db` pick it up with no change of their own.
  `read_source` refuses it.
- `core/project/conversion.py`: docstring only.
- Tests: `l3_fixture_builder.py` (file made with `sets=False`, set properties after the v2
  schema rows, instances with `instance_images`), `test_layout3_migrate.py` (user_version 5, new
  set id test), new `test_layout3_upgrade.py`.

**Deviations and choices**
- Refusal is stricter than the plan. Besides box result rows, it also refuses `entity_log` rows of
  table ids 6 / 7 / 8, which had the box meaning in layout 3 and would be read as subimages, and
  a property with dtype or mode 'box' (in the table or the log). Tombstones of 6 / 7 / 8 are dropped.
- Partial instance updates: a layout 3 row that logged only `image_id` or only `file_id` gets the
  other field from the fold of that instance's earlier rows of commits active at upgrade time. That
  is the state layout 3 applied the row on, so the current resolution is exact (checked by the
  replay). Redoing or flipping such a row later, with earlier rows flipped differently, writes the
  completed pair rather than layout 3's per-field merge, the same kind of history approximation the
  v2 migration makes. The layout 5 writer never logs partial rows; mountains has none.
- `instance_images` rows are rebuilt from the `instances` columns, not resolved from the log. The
  replay check proves they agree.
- The instances rebuild renames the old table, creates the new one from `schema.DDL` verbatim,
  copies, then drops the old one. The AUTOINCREMENT counter is saved and restored, because the
  drop removes its `sqlite_sequence` row.
- The upgrade works in place (no temp file and swap like the v2 migration). A single transaction
  is already atomic. The backup is taken first and removed again if the upgrade fails.
- Nothing assumes set ids 1-3: the code finds the sets by `system_key`. Only
  `test_layout3_schema.py` uses ids 1-3, for a newly created file, where they are right.
- Vendored migrator untouched.

**Open points for step 5**
- `project.py` logs "migrated to layout 3" for both kinds, and the front's migration info carries
  `source_kind` `layout3_v3` for an upgrade. Wording only.
- The full suite and the contract tests were not run in this step (baseline comparison is step 5).
- A layout 3 file with boxes cannot be opened: the user has to delete the boxes with the old
  version first. No such file is known.

### Step 5: App and plugin API (2026-12-10)

**Tests** (pytest from the scratchpad, `panoptic_back/.venv/bin/python`)
- Full backend suite (`test` + `panoptic/migration/tests`): 1846 tests, 1835 passed, 11 failed, 0 errors,
  493 s (baseline: 1772 / 12 failed). All 11 are in `test/contract/test_contract.py`, and every non-contract
  test passes (the 2 baseline schema failures were already fixed in step 1). That run came before the
  `04_property_arrays` / `06` golden edits. The contract file rerun after all golden edits gives 10 failed and
  4 passed, exactly the baseline set: 01 socket connect (the venv has no `websocket-client`), 02/03/05/10/13 timeouts, 06
  (`sequence` placeholder diff, there before), 11 `11_export_csv.json` diff, 12 KeyError 'folder_by_path':
  the baseline set. 08 changes between timing out and passing from run to run (it passes when the socket
  event comes in time); its golden diff (ids) is fixed. **No new failure caused by layout 5** once the
  goldens are updated.
- Golden changes (ids only, all for the same reason): a new layout 5 file creates the 3 set properties
  (ids 1-3, hidden from the front) and their tag lists before the system properties. So every front-visible
  property id and tag list id goes up by 3, and the empty project's `sequence` goes up by 1 (step 1: the set
  rows take sequence 1). The set properties themselves are in no payload. Edited:
  `04_init_state_empty.json` (property ids +3, `sequence` 1 → 2), `04_property_arrays.json` (row ids +3),
  `06_init_state.json` (property ids +3; its `<seq:+0>` diff is the baseline one and was left alone),
  `08_upsert_properties_tags.json` (new property ids 11-14 → 14-17, tag `list_id` 13/14 → 16/17). Tag ids do
  not move. Later goldens (11, 12, 13 …) are not reached in this environment; any property ids they contain
  are expected to move by +3 the same way (step 6 / an environment with `websocket-client` should re-check).
- `test/layout3/test_layout3_reader_layout5.py`: new `test_a_property_shown_again_brings_its_tags`.
- `test/test_plugin_api.py`: new `test_subimages_weighted_tags_and_sets` and
  `test_create_subimages_is_one_undoable_commit`.
- SDK (`panoptic_plugin_sdk/tests`, re-synced, `--check` clean): 23 tests, 22 pass. The 1 failure is
  `test_runtime_units_through_the_backend` (`websockets` missing, environment, as before). New
  `test_subimages_weighted_tags_and_sets_in_one_unit`.

**Files changed**
- `core/project/project.py`: logs "upgraded from layout 3" (source kind `layout3_v3`) or "migrated to
  layout 5"; docstrings. The migration-info shape is unchanged (`source_kind` is still the report's string).
- `layout3/adapter.py`: front delta. A tag-list property in the window that has ever been
  `weighted_multi_tags` (`_was_weighted`) sends every tag of its list, so a property turned back to
  `multi_tags` comes back with its tags and the front does not need a reload. Its cells come anyway: the
  type change writes op 2 on every row.
- `layout3/adapter_writes.py`: `LIST_DTYPES` (tag, multi_tags, weighted_multi_tags). A new weighted property
  gets a tag list, and tags can be created in it from the plugin path (`ensure_tags`, SDK `add_tag`).
  Before this, they were refused with "has no tags".
- New `layout3/plugin_api.py` (copied to the SDK): the shared logic of the new API (coordinates, cell
  writes by level, set membership, reads).
- `core/plugin/plugin_interface.py`: `Adapter` / `ApiWriter` built with `show_hidden=True`; new methods
  below. `ensure_tags` accepts weighted properties.
- SDK: `db/reader.py` (`show_hidden=True`, new reads), `project.py` (`show_hidden=True` on the translation
  adapter, apply and allocate; new writes; `WriteUnit` holds raw writer rows, cells keyed by
  (property, level, row), and the sets created in the unit), `testing.py` (`show_hidden=True`),
  `tools/sync_layout3.py` (`plugin_api` added to `MODULES`). `_compat.py` is unchanged (no new outside
  import).
- Importer, file sources, tasks, routes, exporter, watcher, conversion: no change was needed. They go
  through the adapter, which already writes the `images` form and serves the first image, and the suite
  passes.

**Plugin API added** (same names in `PluginProjectInterface` and SDK `ProjectData`; rows are named by id;
`level` is 'instance' | 'image' | 'subimage', and None means the property's first level; a set `kind` is
'instance' | 'image' | 'subimage')
- `subimages(image_ids=None, ids=None) -> list[dict]` (`{id, image_id, x0, y0, x1, y1}`)
- `create_subimages([(image_id, x0, y0, x1, y1)]) -> list[int]`
- `delete_subimages(ids)`
- `cell_values(property_id, level=None, ids=None) -> {row_id: value}` (weighted: `[(tag_id, weight)]`,
  read with `Reader.load_column`)
- `set_values(property_id, {row: value}, level=None)`. With `level`, keys are row ids. Without it, keys are
  the legacy ones (sha1 / instance id). The SDK keeps its `group_id` argument.
- `set_tags(property_id, {row_id: [tag_ids]}, level=None)`
- `set_weighted_tags(property_id, {row_id: [(tag_id, weight)]}, level=None)`
- `sets(kind) -> {name: id}`, `ensure_set(kind, name) -> int`, `add_to_set(kind, set_id, row_ids)`,
  `remove_from_set(kind, set_id, row_ids)`, `set_members(kind, set_id) -> list[int]`
- **Coordinate convention**: fractions 0..1 of the EXIF-rotated frame, in and out. Written once through
  `codec.coord_from_fraction` (round half away from zero to 1/10000) and `check_rect`. A read returns
  `stored / 10000`. Ints are taken as fractions too (only 0 and 1 are valid): there are no pixel or
  1/10000 inputs, so there is no ambiguity.
- Backend: each call is one commit (`Writer.commit` with source = plugin name). It joins the action
  call's group (D4) like the other writes and is undone as one. SDK: the calls join the open write unit
  (one commit), or else each is a unit of its own. New ids (subimages, set tags) are reserved in data.db
  first, so they are returned at once.

**Deviations and choices**
- 09 §5.2 also allows pixel coordinates. Only fractions are accepted, as the brief asks for one
  convention. Pixels need the image size, which a plugin can convert itself.
- 09 names the read only loosely. `cell_values` is a new name because the SDK's `values()` already exists
  with legacy semantics (instance-keyed). `sets(kind)` was added as a listing.
- The front delta re-sends a once-weighted property's tags on any later change of that property (not only
  on the flip back). The log has no per-row sequence, so the flip's time is not known. These are harmless
  upserts.
- `add_to_set` / `remove_from_set` write the whole set cell of each row (read, then union / difference).
  In the backend this read is outside the commit transaction (the plugin lock serializes this plugin's own
  calls only). In an SDK unit, cells pending in the unit are read first.

**Open points for step 6**
- Check the later contract goldens (11-13) in an environment where the socket tests run (install
  `websocket-client`): property ids +3 is expected there too.
- E2E per §3 step 6: the plugin path on real copies (create subimages, weighted tags, a set, undo the
  call, purge an image with subimages and undo the purge).
- The backend plugin interface has no `on_purge` hook and no subimage vectors API yet (09 §4, §5.2 media).

### Step 6: Set tree, then end to end (2026-12-10)

**Part A, code**
- **Set tree rule** (`layout3/resolver.py`, `_check_set_tree`, called from `_check_structure`). A tag of
  one of the three set lists (found by the set properties' `system_key`) must have at most one parent,
  that parent must be a set of the same list, and the set must never end up under itself. The resolver
  checks every tag it creates or changes in a pass. Commits, undo, redo and `set_commit_active` all run
  that pass, so all four refuse the same way a broken folder tree is refused: `ConflictError` (a
  `WriteError`) and a rollback. Messages: `set N: a set has one parent at most, not [..]`,
  `set N: its parent P is not a set of the same list`, `set N: it would be inside itself (parent P)`.
  A dead parent ends the chain (it is not checked). Normal tag lists keep several parents.
- **set_members with sub-sets.** `Reader.set_members(system_key, set_id, direct=False)` returns the
  members of the set and of every set below it, distinct and ascending: one `IN (json_each)` read on
  the `*_tag_values_tag` index. `direct=True` returns the set's own members only. New
  `Reader.set_descendants(list_id, set_id)`. Plugin API: `plugin_api.read_members`, and
  `set_members(kind, set_id, direct=False)` in `PluginProjectInterface` and in the SDK `ProjectData`.
- **Sub-set creation**: `ensure_set(kind, name, parent=None)` (backend and SDK) and
  `plugin_api.set_tag_row(..., parent)`. A set that is found again keeps its parent. There is no
  plugin call to move a set (see open points).
- **add_to_set / remove_from_set without read-modify-write.** New writer change
  `writer.TagRow(property_id, row_id, tag_id, add=True, level=None)`, for `multi_tags` properties only.
  The writer decides inside its transaction: op 1 if the row is absent and `add`, op 3 if it is present
  and `not add`, nothing otherwise. If the same commit also writes the whole cell, the `TagRow` edits
  that cell, and a later whole-cell write replaces earlier `TagRow`s. `plugin_api.membership_changes`
  now returns one `TagRow` per row and reads no cells (the `pending` argument is gone). SDK
  `WriteUnit` keeps `tag_rows` next to `cells`: a `TagRow` on a cell already written in the unit
  updates that cell, and they are flushed with the unit (decided in the flush transaction).
  `pending_cells` is now unused and was left in place. In a plugin unit, the decision is taken at
  flush, not at apply. If another commit adds the same row between the two, the op 1 is a no-op when
  resolved.
- SDK re-synced (`tools/sync_layout3.py`, `--check` clean).
- Tests: `test/layout3/test_layout3_layout5.py` adds `test_a_set_has_one_parent_of_its_own_list_and_no_cycle`
  (second parent on update and create, parent from another set list or a normal list, a cycle, self
  parent; sequence unchanged; a normal list keeps two parents),
  `test_an_undo_or_redo_that_would_make_a_set_cycle_is_refused` (two authors: one undo and one redo
  that would close a cycle are both refused, the commit stays as it was),
  `test_set_members_include_sub_sets` and `test_tag_row_edits_are_decided_in_the_transaction` (skips,
  op 1 / op 3 rows, a TagRow after a whole-cell write, refusal on a non-multi_tags property, undo).
  `test/test_plugin_api.py` adds `test_sub_sets_members_and_tree_refusals`. SDK
  `tests/test_layout3.py` adds `test_sub_sets_and_row_edits_in_a_unit`.

**Part B, contract** (`websocket-client` 1.9.2 and `websockets` 17.4 installed into the scratch
`pytestlib` only)
- The socket tests now run. Before re-recording: 4 failed / 10 passed (06, 08, 11, 13: golden diffs).
  Baseline (step 0): 10 failed / 4 passed, all failures environment-related (no socket client) or caused by later goldens never being reached.
- Re-recorded with `--record` after a backup of `golden/` (scratch `golden_before/`). 36 files
  changed. Each diff was checked line by line (scratch `gdiff.py` / `gdiff2.py`): the only changes are
  front property ids and tag list ids (`id`, `property_id`, `tag_list_id` / `list_id`) going up by 3,
  plus lists and id-keyed dicts that re-sort because of it (06 `db_state_slim` / `db_state_stream`,
  `instances_values`, 08 `db_state_stream_with_values`, 13 `init_state_reloaded`). Tag ids, commit ids,
  instance ids and values did not change. `11_export_csv.json` and `06_init_state.json` were not
  changed by the recording.
- After that: **14 / 14 pass**, twice in a row. Baseline failures 01, 02, 03, 05, 10 and 12 (socket
  connect, timeouts, `KeyError 'folder_by_path'`) were all caused by the missing socket client. The
  06 `<seq:+0>` baseline diff no longer shows.

**Part C, end to end** (scratch copies in `scratchpad/e2e/projects`; a backend started by the contract
harness's `ServerProcess` on a free port (50650) with a scratch `PANOPTIC_DB` / HOME, stopped by its PID's
process group; scripts `scratchpad/e2e/e2e_http.py` and `e2e_plugin.py`, results in `http.json` and
`plugin.json`)
- Projects: `mountains` (layout 3, real), `types` (a real v2 project copied from `~/Desktop/types`,
  130 instances), and `v2full` (the fixture `test/data/layout3/v2/full`).
- **Open over HTTP** (`POST /import_project`) → 200, `loaded: true`, status ok. Each one wrote
  `data.db.backup-*` and `data.db.migration-*.json` and is now at `user_version` 5. mountains: 2915
  instances / 2915 `instance_images` / 2913 images / 1598 tags. types: 130 / 130 / 130. v2full: 8 / 8 / 7.
  **passed** (all 3)
- **Init state** → 200. It has no set property, no weighted property, no subimage key and no set tag,
  both after opening and at the end. **passed**
- **Edit + tag** (`/commit/upsert`: a new text property and a multi_tags property with a tag; an
  instance value and an image tag) → 200 / 200, both cells in data.db. **passed**
- **Undo / redo** (`/undo`, `/redo`) → 200 / 200. Cells gone after undo (None, 0) and back after redo
  ('hello e2e', 1). **passed**
- **CSV import** (`/export`, then `/import/upload` + `/import/parse` + `/import/confirm` on the path
  key) → 200 / 200 / 200 / 200. The new property 'E2E imported' exists with 1 value. **passed**
- **Delete a property** (`/commit/delete` `empty_properties`) → 200. Property gone. `/undo` brings it
  back with its value. **passed**
- **Plugin path** (in-process `PluginProjectInterface` on the same copies after closing them):
  3 subimages created on 2 images; a `weighted_multi_tags` property with 3 subimage cells; set
  'e2e detector' with sub-set 'e2e run 1'. Members: parent [1, 2, 3] (with its sub-set), direct [3],
  sub-set [1, 2], as expected. A parent from the image set list is refused (`not a set of the same
  list`). Undoing the last call (the add to the sub-set) gives parent [3] and sub-set []. Redo brings
  [1, 2] back. In-process `init_state`: the detections property, its tags, the sets and subimages are
  not visible. **passed** (all 3)
- **Purge + undo**: the files of an image with 2 subimages were deleted (`Project.delete_files`; its
  instances go and the image is purged as an orphan in the same commit). Image gone, 0 subimages, 0
  subimage tag rows (5 before: 3 weighted + 2 memberships), sub-set empty. Undo: image back, 2
  subimages, 5 rows, weighted cells equal ([(cat, 0.9), (dog, 0.2)], [(dog, 0.7)]), sub-set [1, 2]
  again. **passed** (all 3)

**Full suite** (`test` + `panoptic/migration/tests`, JUnit `scratchpad/junit6.xml`): **1851 tests, 0
failed, 0 errors, 0 skipped**, 19 s (step 5: 1846 / 11 failed, all contract; baseline: 1772 / 12 failed).
SDK tests: **24 / 24 pass** (`test_runtime_units_through_the_backend` now runs with `websockets`).

**Files changed in this step**
- `panoptic_back/panoptic/core/databases/layout3/resolver.py` (set tree check), `writer.py` (`TagRow`,
  `_tag_row_edits`), `reader.py` (`set_members(direct=)`, `set_descendants`), `plugin_api.py`
  (`membership_changes` → `TagRow`, `read_members`, `set_tag_row(parent)`).
- `panoptic_back/panoptic/core/plugin/plugin_interface.py` (`set_members(direct=)`, `ensure_set(parent=)`).
- SDK: `panoptic_plugin/db/layout3/*` (re-synced), `project.py` (`ensure_set(parent=)`, add / remove
  through `TagRow`, `WriteUnit.tag_rows`), `db/reader.py` (`set_members(direct=)`).
- Tests: `test/layout3/test_layout3_layout5.py`, `test/test_plugin_api.py`, SDK `tests/test_layout3.py`.
- Contract goldens: 36 files re-recorded in `test/contract/golden/` (ids +3 only, see above).

**Deviations and choices**
- The tree rule is in the resolver, not in the writer's checks before resolving. Only the resolver
  sees the result of an undo or redo. A commit is refused with `ConflictError`, not a plain
  `WriteError`, the same way a broken folder tree is refused.
- A dead parent is not checked (list or chain): a deleted set's id may stay in `parents`, as for tags.
- `TagRow` only works on `multi_tags` properties (that is all sets need). A tag-row add/remove for
  `weighted_multi_tags` or `tag` would be a new change.
- `ensure_set` got a `parent` argument (09 lists set create but no parent). There is no plugin call to
  move a set to another parent yet.

**Remaining open points (overall)**
- Plugin API: no `move_set` / rename / delete of a set (only `ensure_set`); no `on_purge` hook and no
  subimage vectors API in the backend plugin interface (09 §4, §5.2 media).
- The front still shows no subimages, sets or weighted properties (by design, §1 "left out"). Engine
  and front work for tabs over sets (union of chosen sets, note 05 §10, 06 §3) is next.
- `bench/collection` has no set-members / scoped-load check yet (01 §3 notes, sets, asks for it).
- Bulk delete of a detector run's subimages writes one row per subimage (01 §8, accepted for now).
- drawDB files in `sql/` are still behind 01.
- 36 contract goldens were re-recorded (only the id shift); a reviewer may want to look at
  `git diff test/contract/golden`.
- `WriteUnit.pending_cells` in the SDK is now unused.
- Nothing from steps 1 to 6 is committed (memory `python-layout3-port`: layout 3 port uncommitted since
  2026-12-09; layout 5 steps 1 to 6 are on top, also uncommitted).

### Step 7: Reserved system ids (2026-12-11)

**Fixed id table** (`layout3/table_ids.py`: `RESERVED_MAX_ID = 1000`, `SYSTEM_TAG_LISTS`,
`SYSTEM_PROPERTY_ROWS`, `SYSTEM_PROPERTY_IDS`, `SET_PROPERTY_IDS`, `SET_TAG_LIST_IDS`,
`is_reserved`; a comment says never renumber or reuse). Sets 1-9, other system properties from 10,
in the order of `data/system_properties.py` (which now points to the table). All have group NULL.

| id | system_key | dtype | mode | name | access | tag list |
|---|---|---|---|---|---|---|
| 1 | instance_sets | multi_tags | instance | Instance sets | write | 1 Instance sets |
| 2 | image_sets | multi_tags | image | Image sets | write | 2 Image sets |
| 3 | subimage_sets | multi_tags | image | Subimage sets | write | 3 Subimage sets |
| 10 | id | id | instance | id | read | |
| 11 | sha1 | sha1 | instance | sha1 | read | |
| 12 | file_id | number | instance | file_id | read | |
| 13 | folder | folder | instance | folder | read | |
| 14 | name | text | instance | name | read | |
| 15 | path | path | instance | path | read | |
| 16 | format | text | image | format | read | |
| 17 | width | number | image | width | read | |
| 18 | height | number | image | height | read | |
| 19 | created_at | date | instance | created_at | read | |

The dtype / mode / name / access values are what a new project got before (the `system` commit of
`Project._ensure_system_properties`, translated by the adapter: image mode for width / height /
format, instance mode for the rest). The front still sees its v2 modes (adapter, unchanged).

**Files changed**
- `layout3/table_ids.py`: the table above.
- `layout3/schema.py`: new `create_system_rows(conn)` (inserts the missing system tag lists and
  properties at their fixed ids under commit 0 with their `entity_log` rows, one sequence; raises
  `sqlite_sequence` of `properties` / `tag_lists` to 1000, inserting the row if missing; a reserved
  id held by another row raises `LayoutError` "… migration to layout 5 not available yet"), and
  `ensure_system_rows(conn)` (open time: one read, and a `BEGIN IMMEDIATE` + `create_system_rows`
  only when something is missing). `_create` calls `create_system_rows`. `create_set_properties`
  (AUTOINCREMENT ids) is kept only for the deferred migration / upgrade code (docstring says so).
- `layout3/writer.py`: `_check_not_reserved` (one check, message "`properties N: ids 1-1000 are system
  rows, created with the file; no commit can create, change or delete them`") on a create, an
  update with a real diff, and a delete of an alive row of `properties` / `tag_lists`. It replaces
  `_check_not_protected` and the `_SET_FIXED` check. The "set system key refused on another property"
  rule is widened to every system key of the table. `_sequence_of` / `take_ids` never go below
  1000 for those two tables (even with the counter row missing or lower). Docstring.
- `layout3/resolver.py`: the set tree check takes the set lists from `SET_TAG_LIST_IDS` instead of a
  query by `system_key`.
- `core/project/project.py`: `_open_data_db` refuses a file that needs migration (below) and calls
  `ensure_system_rows`; `_ensure_system_properties` only writes the default local file source now
  (unused imports removed).
- `core/project/conversion.py`: `MIGRATION_DEFERRED = "migration to layout 5 not available yet"`,
  `assert_migration_available(folder)` (raises `MigrationError`); `check_project` lists a v2 / v1 /
  old / layout 3 data.db as `incompatible` with that reason; `convert_project` raises it.
- `core/panoptic/legacy_migration.py`: the legacy import refuses before `migrate_project`.
- `core/databases/data/system_properties.py`: a comment pointing to the fixed ids.
- Migration / upgrade modules (`migrate*.py`, `upgrade.py`): untouched.
- SDK: `panoptic_plugin/db/layout3/*` re-synced (`--check` clean, no new outside import, `_compat.py`
  unchanged); `testing.create_project` no longer writes system properties (they come with the file).
- Tests: `layout3_harness.make_api` (no system commit), `test_layout3_schema.py` (set rows at 1-3,
  counts from the table; new `test_system_rows_at_their_fixed_ids`,
  `test_ensure_system_rows_adds_a_missing_row_under_commit_0`,
  `test_a_reserved_id_held_by_another_row_is_refused`), `test_layout3_layout5.py` (protections now
  "system rows", a set property rename is refused, no-op re-send accepted, width at its fixed id),
  `test_layout3_reader.py`, `test_layout3_writer.py` (reserve ids start at 1001, also with the
  counter row deleted or lowered), `test_conversion.py` (new
  `test_old_layout_is_refused_until_the_migration_is_redone`: status, `convert_project`,
  `Project._open_data_db`, file byte-identical, no backup).

**Tests**
- Full backend suite (`test` + `panoptic/migration/tests`, JUnit `scratchpad/junit7.xml`): **1855 tests,
  0 failed, 0 errors, 148 skipped**, 18 s (step 6: 1851, 0 skipped).
- Skipped, reason "migration to layout 5 deferred (step 7)":
  - module level: `test/layout3/test_layout3_adapter_fixtures.py` (32), `test_layout3_migrate.py` (45),
    `test_layout3_migrate_project.py` (54), `test_layout3_upgrade.py` (12);
  - test level: `test/test_conversion.py::test_old_layout_is_migrated_when_opened`,
    `::test_conversion_keeps_current_state`, `::test_first_edit_after_conversion_keeps_rows`;
    `test/test_legacy_migration.py::test_migrate_fixture_end_to_end`;
    `test/test_layout3_app.py::test_open_migrates_a_v2_project`.
- Contract: 14 / 14 pass, three runs in a row after re-recording.
- SDK: **24 / 24 pass**.

**Golden diff** (backup `scratchpad/golden_before7/`; 40 files re-recorded; checked with
`scratchpad/gdiff8.py` (line pairing with numbers masked, every changed number checked against the
expected map) and a JSON normalize-and-compare for the re-sorted files)
- Property ids: system 4-13 → 10-19 (+6), user 14… → 1001… (+987). The front's tag list id is the
  owning property id (v2 contract), so `tag_list_id` / `list_id` move the same way. Every changed number
  follows this map.
- Re-sorts: `06_db_state_slim`, `06_db_state_stream`, `08_db_state_stream_with_values` (property lists
  re-ordered by the new ids; equal after mapping and sorting), `06_instances_values` (id-keyed dicts).
- One other change: the `commit_id` column of the system properties in `04_property_arrays`,
  `06_db_state_arrays`, `08_property_arrays` goes 1 → 0 (they are now created under commit 0, not by
  the `system` commit). The empty project's `sequence` is still 2 (system rows 1, file source commit 2).
- Tag ids, instance ids, commit ids and values did not change.

**Front check** (read only, `panoptic_front/src`): nothing assumes small or contiguous property ids
or allocates property ids. Properties live in id-keyed objects (`data.properties[id]`), system
properties are found by `systemKey` (`_systemKeyIndex`). The front uses negative ids for its own
computed properties (`PropertyID` enum -1…-6) and tests only the sign (`p.id >= 0`, `prop.id > 0`
in `StampForm`, `PropertyOptions`, `DataImport`, `PropertyInputTable`, `paintTag`, `ImageProperties`);
all still hold. The only allocation route it calls is `/allocate/tags`. `PropertyGroup.vue` can send
a group change for a dragged property; system properties are forced into the METADATA group and the
routes refuse a system property update anyway (403 read-only).

**montagnes-new** (`~/panoptic-guide-demo/projects/montagnes-new`, layout 5; `mountains` untouched)
- Made over HTTP by `scratchpad/e2e7/build.py`: backend from the contract harness (`ServerProcess`,
  free port 52603, scratch `HOME` / `PANOPTIC_DB` in `scratchpad/e2e7/server`, so `~/.panoptic` was
  not touched), stopped by its process group. `/create_project`, `/folders` with
  `/Users/david/tmp/geopose3k/geoPose3K_final_publish` (ImportSourceTask 2915 / 2915, 17.5 s), then the
  CSV (`/import/upload` + `/import/parse` + `/import/confirm`, absolute path key; 0 missing rows).
- SQL check (read only): `user_version` 5; properties 1-3 (sets), 10-19 (system, as the table),
  1001 country (tag, list 1001), 1002 mountain (tag, list 1002), 1003 mountain_elevation_m, 1004
  camera_elevation_m, 1005 mountain_distance_km (numbers), 1006 source (tag, list 1003); tag lists 1-3,
  1001-1003; `sqlite_sequence` properties 1006, tag_lists 1003. Commit 0 log: 13 property rows + 3
  tag list rows. 2913 images, 2915 instances, 2915 `instance_images`, 2915 files, 3112 folders,
  1578 tags (country 7, mountain 1569, source 2), 25 743 image values (format / width / height 2913
  each, country 2913, mountain 2755, mountain_elevation 2755, camera_elevation 2913, distance 2755,
  source 2913), 0 subimages, 55 commits (baseline, `system` = file source, imports), sequence 156.
  The CSV has 6 data columns (3 tags, 3 numbers), all imported. The `geoPose3K` folder has 3111
  entries; 2915 image files.
- To open it: in the app on this branch, open / import the folder
  `~/panoptic-guide-demo/projects/montagnes-new` (it is registered only in the scratch home).

**E2E** (on the scratch copy `scratchpad/e2e7/projects/montagnes-copy`, a second scratch home;
script `scratchpad/e2e7/flows.py` reuses step 6's `e2e_http.run_project` and `e2e_plugin.run`;
report `scratchpad/e2e7/flows.json`)
- Open over HTTP: 200, loaded, no migration files, 16 front properties, no set / weighted /
  subimage key visible, start and end. **passed**
- Edit + tag (new text + multi_tags property, cells) 200 / 200; undo → (None, 0); redo → ('hello e2e', 1).
  **passed**
- CSV import of one value on the path key: property created, 1 value. **passed**
- Delete a user property + undo: gone, back with its value. **passed**
- Front refusals: delete width (17) → 403 "is a system property"; delete image_sets (2) → 400 "not
  writable from this API"; rename width → 403 "read-only"; rows unchanged. Writer refusals: delete
  property 1, delete 17, delete tag list 3, rename 14, create at id 500, all refused with the
  system-rows message. **passed**
- Plugin path: 3 subimages, weighted cells on 3, set + sub-set, members [1, 2, 3] / direct [3] /
  sub-set [1, 2]; parent from another list refused; undo of the last add → [3] / [], redo → [1, 2];
  nothing visible to the front. **passed**
- Purge + undo: image gone with 2 subimages and 5 tag rows, sub-set empty; undo brings back image,
  subimages, the 5 rows, weighted cells ([(cat, 0.9), (dog, 0.2)], [(dog, 0.7)]) and the sub-set
  members. **passed**
- Cleanup through the writer (one `Delete` commit per property id > 1000): 10 user properties
  deleted, 0 user value rows left; properties left = exactly 1-3 and 10-19; set memberships
  (subimage_sets, 3 rows), set tags (2) and system values (format / width / height 2913 each)
  identical before and after. **passed**

**Deviations and choices**
- A no-op write of a system row (same fields) is accepted and logs nothing: only a real change is
  refused. The adapter can re-send a system property with its v2 mode
  (`test_system_property_keeps_its_layout3_mode`).
- A set property rename is now refused (step 2 allowed it): the decision refuses any change.
- `ensure_system_rows` runs at project open only (not in every `open_data_db`). It checks the table
  rows and both counters with one read. A layout 5 file made before step 7 (user rows on ids ≤ 1000)
  is refused at open with `LayoutError`, with the same "not available yet" wording.
- The guard sits in the callers (`Project._open_data_db`, `conversion`, `legacy_migration`), not in
  `migrate_project`, so the migration modules stay untouched as asked.
- The writer cleanup deletes properties only. A raw `Delete(PROPERTIES)` leaves the property's tag
  list (1001-1005 stayed); the adapter's delete removes both. That is the writer's existing behaviour.

**Open points**
- Migration (v2 → 5, layout 3 → 5) must be redone with property / tag list ids remapped above 1000
  and system properties mapped to their fixed ids, then unskip the 148 tests. Tab states in
  `project.db` (filters, sorts, groups by property id) must be remapped with it.
- Front-visible system ids changed (4-13 → 10-19). A front that cached ids across this change
  (none persist outside `project.db`) needs a reload.
- `Reader.set_properties` / `set_members` still find set properties by `system_key`. That is correct;
  it could use `SET_PROPERTY_IDS`.
- `montagnes-new/data.db-wal` remains next to the file (the server stopped with SIGTERM). The next
  open checkpoints it.

## 5. Step 7: reserved system ids (added 2026-12-11)

Decided with the user: ids 1–1000 of `properties` and `tag_lists` are reserved for system rows
(01 §3 notes, reserved system ids), in the same tables (no separate table: only the code
writes `data.db`). Set properties and their tag lists get ids 1, 2, 3; the other system
properties get fixed ids from one code constant; user rows start at 1001. The writer refuses
any commit that creates, changes or deletes a reserved row. **Migration is out of scope for
now**: v2 and layout 3 files are refused at open with a clear message until the migration is
redone. Tests run on a new project, `montagnes-new`, built from the mountains images and CSV.

## 6. Files and instances apart (added 2026-12-14)

Decided with the user. Analysis of the problems: `opti/instances-vs-images.md`.

**Goal.** Files (content) and instances (samples) are separate things in the backend, the API
and the front. Importing images no longer creates instances.

**Decisions**
- Names of 01 version 5: `images` → `files` (with `kind`), `files` → `file_paths`,
  `instance_images` → `instance_files`, `image_values` / `image_tag_values` → `file_values` /
  `file_tag_values`, `subimages.image_id` → `file_id`. The `files` table is the sha1 → integer id
  table: the API and the front address a file by `file_id`, not by its sha1 string.
- A path gives exactly one file (`file_paths.file_id`). A file can have several paths.
- A scan writes `files` and `file_paths` only, no instance. Instances come from a CSV import, a
  plugin, or an explicit action.
- Cover file of an instance: the first one (`instance_files` position 0). A file property read on
  an instance reads its cover file.
- Deletes (D24: deleting a file's instances, purge, rescan): **out of scope**, a separate project.
  The current rules stay as they are.
- CSV keys, the first column chooses:

  | Key | Target | Properties written | Creation |
  |---|---|---|---|
  | `id` | an instance | instance, and file through the cover file | yes, with the CSV id, plus `path` or `file_id` |
  | `path` | a file (one path = one file) | file only | no |
  | `file_id` | a file | file only | no |

  Instance ids stay integers (no `instances.key` for now). Known limit: an id once used is never
  created again, so after an undo the re-import of a created row is refused (`deleted`).

**Steps** (one agent each, in order, checked in between; results appended below)
1. **Storage rename.** Schema, table ids, codecs, writer, resolver, reader, adapter, compaction,
   upgrade of existing layout 5 files (rename in place, `user_version` stays 5 or goes to 6:
   to decide in the step, say which), SDK re-sync. No behaviour change; the HTTP contract unchanged.
2. **API by file id.** New routes: file list (`file_id`, hash, paths, size), file column values,
   file values write, file delta in the stream, counts per level. `/instances/*` routes stay for
   the current front. Exporter: a `file_id` column and a file-level export. Importer: the
   `file_id` key; key `id` accepts `file_id` as well as `path` to attach a created instance.
3. **No default instance.** The scan stops creating instances (`file_source/base.py` write_batch).
   Contract goldens re-recorded. Existing projects keep their instances.
4. **Plugins and tasks on files.** Plugin API and SDK: list files, values by `file_id`, file ids in
   the action context; atlas, vectors, clustering read files, not `get_instances()`.
5. **Front.** A file row space next to the instances: data model, column store (no copy of file
   values into instance slots), collection engine, grid, property inputs, import UI. Largest step
   (8–12 days in the analysis); can be split.

### Results

#### Step 1: Storage rename (2026-12-14)

**Done.** data.db uses the names in 01 §3. The HTTP and socket contract is unchanged.

- **Schema** (`layout3/schema.py`): `DDL` is now a word-for-word copy of the 01 §3 block. Tables are
  `files` (with `kind`, 1 = image), `file_paths`, `instance_files` (`file_id`, `path_id`),
  `file_values`, `file_tag_values`, `subimages.file_id`, `pending_changes.path_id` /
  `old_file_id`. Indexes follow 01. Property mode `'image'` → `'file'`. Set key `image_sets` →
  `file_sets` (01 renames it). The display names ("Image sets") are unchanged.
- **user_version goes to 6.** Code from before the rename refuses the new file. 01 §1 and the
  §3 pragma are updated. A version 5 file is renamed in place when `open_data_db` opens it,
  in one transaction (`upgrade_5_to_6`):
  - Tables and columns are renamed with `ALTER TABLE RENAME`.
  - Indexes are dropped and made again under their new names.
  - `images` is rebuilt as `files` with `kind = 1`. A STRICT NOT NULL column cannot be added
    without a default, and a fresh file has no default. Ids and the AUTOINCREMENT counter are
    kept.
  - Stored values: `properties.mode` and `system_key` are rewritten.
  - A read-only open of a version 5 file is refused (`LayoutVersionError`, found=5).
  - `migrate_source.detect` treats 5 as current. The layout 3 upgrade (`upgrade.py`) builds
    layout 5 with a frozen `LAYOUT5_DDL`, then runs the same rename.
- **Log fields: rewritten during the upgrade, no read alias.** Instance `images` → `files`.
  Path `image_id` → `file_id`. File purge rows get `kind` first (`kind`, `hash`, `size`, as in
  01). Property rows get the new mode and system key. Table ids are unchanged.
- **Python names:**
  - Constants: `IMAGES`→`FILES` (14), `FILES`→`FILE_PATHS` (11), `IMAGE_VALUES`/`IMAGE_TAG_VALUES`→`FILE_*`,
    `MODE_IMAGE`/`LEVEL_IMAGE`→`MODE_FILE`/`LEVEL_FILE` ('file'), `SYSTEM_KEY_FILE_SETS`, new
    `KIND_IMAGE`.
  - Writer `Row` fields and reader dict keys follow the columns.
  - Renamed: `Reader.instance_files` / `InstanceFiles` (`file_ids`, `path_ids`),
    `Reader.file_ids(hexes)`, `Reader.instances(path_ids=)`, `Writer.remove_files(path_ids=)`.
- **Where the old meanings stay:**
  - The adapter maps back to the old API. API `image_id`/`sha1` is the storage file, and API
    `file_id` / `File` / `get_instances(file_id=)` / allocation table `files` is
    `file_paths` (`ALLOCATABLE['files'] = 'file_paths'`).
  - The plugin API accepts `'image'` as an alias of level/set kind `'file'`. `read_subimages`
    still returns `image_id`, and plugin_interface keeps `subimages(image_ids=)`. Both wait for
    step 4.
- **Files:**
  - Layout3 code: `schema.py`, `table_ids.py`, `writer.py`, `resolver.py`, `replay.py`,
    `reader.py`, `compaction.py`, `plugin_api.py`, `adapter.py`, `adapter_writes.py`,
    `upgrade.py`, `migrate.py`, `migrate_build.py`, `migrate_check.py`, `migrate_source.py`.
  - Tests: layout3 tests and harness, `test_layout3_app.py` (one SQL line).
  - New fixture `test/data/layout3/v5/data.db`, made with the code from before the rename
    (script next to it), plus 2 new schema tests.
  - SDK: re-synced, and `tools/sync_layout3.py --check` is clean. The re-sync also carries the
    uncommitted backend changes that were already in writer / adapter_writes. SDK tests
    updated.
- **Tests:**
  - `test/layout3`: 542 passed, 143 skipped (the migration and upgrade tests, deferred since
    step 7).
  - Import/export, layout3 app, plugin API, plugin interface, conversion and related files:
    103 passed.
  - Full suite: 927 tests, 10 failures, all contract socket/golden tests. The 2 schema-spec
    tests now pass.
  - SDK: 23 passed. 1 fails because `websockets` is missing from the venv, not because of this
    step.
- **Open points:**
  - The layout 3 upgrade and v2 migration code was edited for the new names but none of its
    tests run, because those tests are skipped.
  - Some method names keep their old wording (`add_images`, `purge_images`, `image_hashes`,
    `Changes.images` / `.files`) and some comments still say image. Rename them when steps 2
    and 4 touch them.
  - The set display names are unchanged.

#### Step 2: API by file id (2026-12-14)

**Done.** New routes are additive only. Existing routes, their shapes and the goldens are
unchanged. In the new routes `file_id` is the storage file (`files.id`, one per hash). In the
old routes it is still a path (`file_paths.id`). A "file property" is a property with storage
mode `'file'`, which is API mode `'sha1'`. Every file is listed, including files with no
instance or no path.

- **Routes** (`routes/project_routes.py`, reads in the new `layout3/file_reads.py`):

  | route | shape |
  |---|---|
  | `GET /files/base` | NDJSON lines `{ids, hashes, sizes, kinds, path_ids, paths}`, batches of 10 000, `total` on the first line. `hashes` are hex sha1. `path_ids[i]` / `paths[i]` are lists (full paths, present paths first). One empty line when the project has no file. |
  | `GET /files/column/{prop_id}` | NDJSON `StreamResult` lines `{file_columns: [{property_id, ids, values}], state: {counter_file_value, max_file_value}}`. `ids` are file ids, `values` JSON strings (as `/instances/column`). System columns: `sha1` and the path ones (`path`, `name`, `folder`, `created_at`, from the first path) are computed; `width` / `height` / `format` are plain file values. 404 unknown property, 400 instance property (including system `id` / `file_id`). |
  | `POST /files/values` | `{ids, prop_ids}` → `{file_id: {prop_id: value}}`. Instance and unknown properties are skipped. |
  | `POST /commit/file_values` | `{values: [{property_id, file_id, value}]}` → `{ok, written}`. One commit through `apply_upsert_commit('ui', …)` (file ids are mapped to sha1 `Sha1Value`s), so it is undoable by `/undo` like the other value writes. `null` clears a cell; a tag value is a list of tag ids. 400 for an unknown file or an instance property, 403 read-only, 404 unknown property. |
  | `GET /delta?files=true` | The same delta, plus `file_delta` (`stream_models.FileDelta`): `{ids, hashes, sizes, kinds, path_ids, paths}` for files created or changed since (a file whose `files` row or any path changed comes whole), `empty_files` (purged), `empty_paths` (deleted paths), `values` (`[{property_id, ids, values}]` by file id), `empty_values` (`[{property_id, file_id}]`). Without `files` the answer is byte-identical to before. |
  | `GET /counts` | `{instances, files, paths, files_with_instance}` |

  `StreamResult` gains `file_columns` and `file_delta`; both are omitted when empty.
- **Exporter** (`core/exporter.py`, `POST /export` request gains `level`, `file_ids`,
  `file_id_column`):
  - `file_id_column=True` (instance level) adds a `file_id` column after the key: the
    instance's cover file.
  - `level='file'` writes one row per file (all files, or `file_ids`), key `file_id`,
    file properties only. Instance properties are left out silently. `export_images` copies
    each file's first present path. The output re-imports with key `file_id`.
- **Importer** (`core/importer/importer.py`):
  - New key `file_id`. It targets files and never creates anything. An instance property is
    refused at `parse_headers`, as with key `path`. A new property is forced to file mode.
  - Key `file_id` uses the key-`id` machinery: the diff plan (`_plan_id_import`), empty-cell
    clears (unless `ignore_empty`), conflicts and the `preview`. Its `preview.updated`
    counts files.
  - Key `path` keeps its old behaviour (first non-empty value per file, no diff, no clears).
  - New missing reason `file_not_found`. A non-integer key gives `invalid_id`.
  - Key `id`: a `file_id` column (no type bracket) can attach a created instance, as a
    `path` column can. If a row has both, `file_id` wins. The instance gets the file and its
    first path (present first; the path is None when the file has none).
- **Front:**
  - `DataImport.vue`: accepts the new key. The `ignore_empty` switch is shown for keys `id`
    and `file_id`. `preview.updated` reads "file(s) updated" for `file_id`. The instance /
    image mode switch of new columns is shown only for key `id`. There is a help line for
    the new key.
  - Locales en/fr: `help.11`, `preview_updated_files`, `reason.file_not_found`, and the
    `ignore_empty_tooltip` text.
  - `data/api/projectApi.ts`: typed `apiStreamFileBase`, `apiStreamFileColumn`,
    `apiGetFileValues`, `apiSetFileValues`, `apiGetDeltaWithFiles`, `apiGetLevelCounts`.
    No UI uses them yet.
  - `vue-tsc`: only the known baseline error (`test/group/sim/ops.ts`).
- **Choices:**
  - The new code lives in `layout3/file_reads.py`, not in `adapter.py`, so the SDK copy
    (`sync_layout3.py --check`) stays clean and the SDK is untouched.
  - The file delta is opt-in (`files=true`) so the existing delta and the contract goldens
    don't change.
  - Its values come from the adapter's sha1-keyed `image_values`, mapped to file ids in the
    same snapshot. The route computes `get_delta` a second time for this, which costs one
    more pass over the changes, only with `files=true`.
  - File writes go through the existing sha1 upsert path, so the undo, conflict and
    read-only rules are the same as `/commit/upsert`.
  - Route names use `/files/...` (01 v5 vocabulary), not the `/images/...` of
    `instances-vs-images.md` §6.
  - Old names (`add_images`, `purge_images`, `image_hashes`) are not renamed. They live in
    SDK-synced modules (reader / writer), so renaming them would force an SDK re-sync.
    Step 4 touches them.
- **Files:**
  - New: `panoptic/core/databases/layout3/file_reads.py`, `test/test_files_api.py`.
  - Changed: `routes/project_routes.py`, `models/stream_models.py`, `core/exporter.py`,
    `core/importer/importer.py`, `panoptic_front/src/components/import/DataImport.vue`,
    `panoptic_front/src/locales/{en,fr}.json`, `panoptic_front/src/data/api/projectApi.ts`.
- **Tests** (`test/test_files_api.py`, 8): file list with a file that has no instance; file
  column, system columns and instance property refused; file write with tags, undo, null
  clear and refusals; delta (plain unchanged, values, clears, deleted folder); counts; export
  at file level and with the `file_id` column; import key `file_id` (diff, clears, reasons,
  instance property refused); key `id` creating an instance from `file_id`.
- **Counts:**
  - Full suite: 935 tests (927 + 8 new), 10 failures, 148 skipped. The 10 failures are the
    same contract socket/golden tests as the baseline.
  - `sync_layout3.py --check` is clean.
- **Open points:**
  - The file delta reports a file that lost a path only through `empty_paths`: the file's
    row is not re-sent unless one of its own rows changed.
  - Values of a file purged in the window are not listed; the file is in `empty_files`.
  - `/delta?files=true` reads `get_delta` twice. Fold it into the adapter when step 4/5
    re-syncs the SDK anyway.
  - The tag counts and `/folders/counts` are still per instance. `/counts` gives only
    totals.
  - The export route has no UI for `level` / `file_id_column` yet (step 5).
  - Key `path` has no diff, clears or preview. Moving it onto the plan machinery is
    straightforward if wanted.
  - Reasons are not yet split for a `file_id` cell that is not a number (`file_not_found`
    on key-`id` creation, `invalid_id` on key `file_id`).

#### Step 3: No default instance (2026-12-14)

**Done.** A scan writes `files` and `file_paths` only. Existing projects keep their
instances: nothing changes at open. Deletes (D24) are unchanged.

- **Scan** (`core/file_source/base.py` `write_batch`): no instance allocation, no
  `Instance` row. It was the only place in the backend that made one instance per new file.
  The import task, rescan / resync, reimport folder and the IIIF reader all go through it.
  Conversion / migration copies existing instances, and the CSV importer creates them only
  on purpose. Neither changed.
- **Callers changed:**
  - `GenerateAtlasTask` used to read the sha1s from `get_instances()`. It now reads every file
    hash through `file_reads.file_rows`, so files with no instance get an atlas cell.
  - `GenerateThumbnailsTask` already walked the local paths by sha1. No change.
  - Image serving (`/image/{small,medium,large,raw,by_size}/{sha1}`, `resolve_image_ref`)
    works by sha1 and path and never used instances. Contract 07 runs after 05 has created
    instances. The case with no instance is covered by the atlas: 05 builds it before any
    instance exists, and 07 checks that every sha1 is mapped.
  - Importer (`core/importer/importer.py` `_take_import`): a key-`id` CSV with only `id` +
    `path` (or `file_id`) columns and no property column used to fail with "Call
    parse_headers and verify_mapping first". It is now accepted when it creates rows. This is
    the explicit way to create instances for scanned files.
- **Tests:**
  - New helper `test/instance_helpers.py` `add_instance_per_path(project)`: one instance per
    path, as the scan did before. It is used by the fixtures of `test_import_export.py` and
    `test_files_api.py`, and by `test_layout3_app.py` (`_instances`, and the resync test, which
    still checks that D24 drops the instance of a file gone from disk).
  - New `test_import_folder_creates_no_instance`.
- **Contract** (`test/contract/test_contract.py` test 05):
  - After the scan it checks that `/instances/base` is empty and records
    `05_counts_after_scan` (27 files, 30 paths, 0 instances).
  - It builds the path map (`file_by_path`, the old routes' `file_id` = path id) from
    `/files/base`.
  - It then creates one instance per path with a CSV import (key `id`, ids 1..30 in sorted
    path order). Tests 06–13 are unchanged.
- **Contract environment:** the socket failures came from `websocket-client` missing in the
  scratch pytest target. The client uses `transports=['websocket']`, and without that package
  python-socketio cannot connect, so the namespace connect fails. Fix: `uv pip install
  --target /private/tmp/claude-501/scratch-pytest websocket-client`. No repo dependency
  change. With it, the suite runs.
  - Before step 3, the contract run had 2 failures that were already there: `11_import_upload`
    (the `ignored: {}` field added earlier) and `13_init_state_reloaded`. The 13 failure did
    not come back after the re-record and the 13 golden is unchanged.
- **Golden diffs** (re-recorded from a run where all 14 contract tests run, then a clean
  re-run of 14 passed):
  - New `05_counts_after_scan.json`.
  - `08_commits`, `08_commits_after_toggle`, `08_history*`, `08_undo`, `08_redo`: commit ids
    +1. The instance-creating CSV import is one more commit (source `import`). In
    `08_commits` the order of the `import` / `sync_status` rows changes, and
    `08_history_all` lists the extra import commit.
  - `08_tags_arrays`, `08_property_arrays`, `11_import_tags`: the commit id stored on
    tags / properties is +1, for the same reason.
  - `11_import_confirm`, `11_import_tasks`: `ImportCsvTask#2` (the 05 import is #1).
  - `11_import_upload` (`ignored: {}`) and `11_import_parse` (missing reason
    `path_not_found`, no `new_instances_count`): importer changes from before this step,
    never recorded because the run used to stop at the socket. They are not caused by
    step 3.
  - Everything else (06 instances / folders / counts, 07, 12, 13) is byte-identical,
    because 05 rebuilds the same 30 instances.
- **Counts:**
  - Full suite (`test panoptic/core/task/tests`): 949 tests, 0 failures, 148 skipped. That
    is 948 collected with the contract tests now running, plus 1 new test. The 10 contract
    failures are gone.
- **Open points:**
  - Plugins (step 4): PanopticML vectors / clustering and any `on_import_complete` callback
    that lists `get_instances()` find nothing in a new project. They must read files. The
    plugin SDK reader (`panoptic_plugin_sdk/.../reader.py`) is the same.
  - `/folders/counts`, tag counts and `delete_empty_clones` are still per instance.
  - Front (step 5): a new project shows the folders, an empty grid and zero counts after
    the import (the front reads `/instances/base`). Images appear only after a CSV import
    with key `id`, or once a plugin creates instances. Until step 5 there is no UI action
    to "create one instance per file". A stopgap button could call the importer, or a small
    route doing what `add_instance_per_path` does.
  - No front file changed, so no vue-tsc run was needed.

#### Step 4: Plugins and tasks on files (2026-12-14)

**Done** for the plugin API, the SDK and the backend. No plugin lives in this repo, so the
external plugins are not edited: their call sites are listed below.

- **Shared code** (`layout3/plugin_api.py`, copied to the SDK): `read_files(reader, ids,
  folder_id)`, `folder_subtree`, `cover_files(reader, instance_ids)`, `max_file_id`,
  `files_after`. `read_subimages` returns `file_id`, plus `image_id` with the same value as an
  alias.
- **Plugin API** (same names in the backend `PluginProjectInterface` and the SDK
  `ProjectData`):
  - `list_files(ids=None, folder_id=None)` returns `[{file_id, sha1, kind, size, path_ids,
    paths}]` by id. `sha1` is hex, `paths` are full paths, present paths first. With
    `folder_id`, it lists the files with a path in that folder or below. Files with no
    instance are listed.
  - `file_sha1s(file_ids=None)` and `file_ids_of(sha1s)`.
  - `files_of(ctx)` returns `ctx.file_ids`, else the cover files of `ctx.instance_ids`
    (distinct, in selection order), else every file. The SDK also has `sha1s_of(ctx)` built
    on it.
  - `file_values(property_id, file_ids=None)` is the same as `cell_values(pid, 'file', ids)`.
  - Backend `set_file_values(pid, {file_id: v})` and `set_file_values_many(...)`: file ids
    are mapped to sha1, then written by `set_sha1_values_many`. The write is one commit that
    joins the action call's unit. Tag labels are accepted. An unknown file id raises
    KeyError. An instance property raises ValueError.
  - SDK `set_file_values(pid, {file_id: v})` writes in the current write unit and follows the
    same rules, except that tag cells take tag ids only, as in the SDK's `set_values`.
  - `subimages(file_ids=None, ids=None, *, image_ids=None)`: the old `image_ids=` keyword
    still works.
  - The docstrings say `'file'` for levels and set kinds. `'image'` is still accepted.
  - Backend `sha1s_of(ctx)` with no selection now gives every file's sha1, not only those
    of files with an instance. With `ctx.file_ids` set, it gives those files' sha1s.
- **Action context:** `ActionContext` (backend `models/action_models.py` and SDK
  `models.py`) gains `file_ids` and `sha1s`.
  - `POST /action_execute` accepts `context.file_ids`.
  - When the front sends `file_ids`, they are used. Otherwise `_fill_context_files` fills
    them from the cover files of `instance_ids`, and fills `sha1s` in the same order.
  - With no selection, both stay None.
  - The SDK runtime reads `file_ids` and `sha1s` from the request.
- **New-files hook:**
  - Backend: `iface.on_new_files(cb)`. `ImportSourceTask.start` records
    `Project.max_file_id()` before the import. After `on_import_complete`, it calls
    `_trigger_new_files`, which passes the ids of the files above that id in ascending order.
    There is no call when the import made no new file (for example, a rescan).
  - `unload_plugin` drops the plugin's callbacks.
  - SDK: a `Plugin.on_new_files(file_ids)` hook, run by the runtime on notification
    `event.new_files {file_ids}`. Nothing in this repo sends that notification yet: only
    the in-process interface fires the hook.
- **Renames:**
  - `Writer.add_images` → `add_files` and `Writer.purge_images` → `purge_files`.
  - `Reader.image_hashes` → `file_hashes`, and the private attribute `_image_hashes` →
    `_file_hashes`.
  - No aliases are kept. Every caller in the backend and the tests was updated.
  - The SDK is re-synced and `sync_layout3.py --check` is clean.
  - Not renamed: `RemoveResult.orphan_images`, the `remove(images=)` keyword, the adapter's
    `image_values`, and the SDK test helper `testing.add_images`. The helper gains
    `instances=False` to build a project with files only, as a scan does now.
- **Backend tasks:** the only one that listed images through `get_instances()` was the atlas,
  and step 3 already moved it to files. There is no vector, similarity, clustering or
  detector code in the backend. The remaining `get_instances()` callers (exporter, instance
  routes, `delete_empty_clones`) are meant to work on instances.
- **External plugins** (not edited). Each needs the change shown:
  - `~/PanopticML/panopticml/panoptic_ml.py`:
    - `_get_instances` (`:694-697`) and its callers `compute_vectors` `:263`, `:339`,
      `:370`, `:423`, `:475`, `:546`, `:594`, `:608`, `:622`. These only need sha1s:
      use `project.sha1s_of(ctx)` / `files_of(ctx)`, or `list_files(ids=...)`.
      `ComputeVectorsTask(…, instances)` must take sha1s or files.
    - `_on_import` `:283` → `_instances_under_folder` (`:294-323`, `get_instances()` `:305`,
      `get_instances(file_id=…)` `:323`): use `list_files(folder_id=root_folder_id)`, or
      `on_new_files`.
  - `~/PanopticFaces/faces_plugin/plugin.py` and its copy `~/panoptic_faces/faces_plugin/plugin.py`:
    - `:192` and `:272` (`{i.sha1 for i in get_instances()}`): use `file_sha1s().values()`.
    - `:307-308` (instances of the context, else all): use `sha1s_of(context)` /
      `files_of(context)`.
  - `~/faces/faces_plugin/plugin.py` (newer version):
    - `:184` (`get_instances()` sha1s): use `file_sha1s().values()`.
    - `:265` (`get_instances_under_folder(root_folder_id)`): use
      `list_files(folder_id=root_folder_id)`.
    - The `sha1s_of(context)` calls (`:116`, `:133`, `:190`, `:211`, `:242`) already work
      with no instance.
  - `~/deepfaune-panoptic-plugin/deepfaune_plugin/plugin.py`:
    - `:181-182` and `:207-208` (instances of the context, else all): use `files_of` /
      `sha1s_of`.
    - `:226` (`get_instances()` sha1s): use `file_sha1s().values()`.
  - None of these plugins call `subimages`, so the `image_id` alias is not needed by them.
- **Tests:**
  - New `test/test_plugin_files.py` (5 tests):
    - File listing on an imported folder with no instance (by ids, by folder, sha1 maps,
      `sha1s_of` / `files_of` with no selection).
    - File values: a write with tag labels in one commit, a clear, undo, and refusals.
    - Action context through `/action_execute` (cover files, sent `file_ids`, sha1s, undo
      of the call's unit, no selection).
    - New-files hook: called after `on_import_complete`, not on rescan, dropped on unload.
    - Subimages `file_id` / `image_id`.
  - New SDK `tests/test_files.py` (4 tests): listing, file values in a unit plus undo,
    subimages, and through `MockBackend` the action context with `file_ids` / `sha1s` and
    the `event.new_files` hook.
- **Counts:**
  - Full suite (`test panoptic/core/task/tests`): 954 tests (949 + 5), 0 failures,
    148 skipped.
  - SDK: 28 passed, including the 2 runtime tests that need `websockets`, now installed in
    the scratch target.
  - `sync_layout3.py --check` is clean.
- **Open points:**
  - The socket backend does not yet send `event.new_files` or `file_ids` to out-of-process
    plugins. The SDK side is ready for it.
  - The front sends only `instance_ids`: file selection is for step 5.
  - The `remove(images=)`, `orphan_images` and adapter `image_values` names are left as
    they are.

#### Step 5: Front file rows (2026-12-14)

**Done, first version.** A new project (files, no instance) shows its images. A collection is
either over instances or over files. The grid and tree views, filters, sorts, groups, property
columns, editing, selection and counts work on file rows. Instances can be created from
selected files. The instance level is unchanged.

- **Design: a real row kind per collection (option A of `instances-vs-images.md` §3.10), not
  phantom rows.**
  - Why not phantom rows: they mix file and instance ids in one slot space (ids collide, both
    start at 1). Counts would be wrong by construction, and every write would need a guard.
  - Why A was cheap enough: the engine already reads everything through one store object. The
    store and the managers did not need a rewrite, only a parameter:
    - `columnStore.ts` is now a factory `createRowStore(rowKind)` with two pinia stores:
      `useColumnStore` (instances, as before) and `useFileColumnStore` (files). The file store
      has the same shape: `instanceIds()` = file ids, `sha1s()` = hashes. It is filled from
      `/files/base` and `/files/column`, so file values are stored once per file row, with no
      copy into instance slots.
    - An instance property (mode `id`) is a loaded column of nulls on file rows.
    - `rowStore(kind)` returns the store for a kind.
    - `instanceStore.ts` follows the same pattern: `useInstanceStore` / `useFileEntryStore`.
      File entries carry `rowKind: 'file'` and are fetched from `/files/values`.
  - `CollectionState.rowKind?: 'instance' | 'file'` is optional (missing = instance), so
    `TAB_MODEL_VERSION` is not bumped.
  - `CollectionManager` passes the kind to Filter, Sort and Group managers (`rowKind`,
    `get col()`). `GroupResult` holds it, so the navigator, ClusterManager, ClusterOverlay and
    groupOps read `result.col`. Free functions in Filter and Sort take `col` as a parameter.
    `GroupTree` gains `col`.
  - `setRowKind(kind)` clears the selection and cluster piles (they belong to one store),
    switches the change listener (`onChange` for instance ids, new `onFileChange` for file
    ids), and recomputes.
  - A collection that never chose a kind opens on files when the project has files and no
    instance.
  - Components read their store through `data/composables/useRows.ts`
    (`useRowColumnStore` / `useRowEntryStore`). It uses an inject that `ViewPanel`,
    `FilterPanel` and `TopBarPanel` provide from their collection. Without a provider, a
    component gets the instance stores, as before. The views are keyed by row kind, so they
    remount on a switch.
- **Edits and live update:**
  - `dataStore.setPropertyValue` / `setTagPropertyValue` on file entries go to the new
    `setFileValues(propId, fileIds, values)` → `POST /commit/file_values`. Writes are
    optimistic in the file entries. The file rows and the instances of those hashes are
    updated after confirmation.
  - The stamp (StampDropdown) on file rows writes file properties by file id and skips
    instance properties.
  - Saving clusters from a file-row group (GroupLine) uses a sha1 property.
  - The socket delta now asks `/delta?files=true` with the loaded columns of both stores.
    `applyFileDelta` adds new files as rows, writes values and clears to the file store and
    file entries (`applyRowValues`, `importFileRowValues`), and emits `onFileChange`.
- **Create instances:**
  - Backend: new `POST /instances/create {file_ids}` → `{ids}`. It makes one instance per file
    (duplicates once, input order), cover = that file, with the file's first path (present
    first, None without a path). It is one undoable `ui` commit, and 400 for an unknown file.
  - Front: `apiCreateInstancesFromFiles`, `dataStore.createInstancesFromFiles`, and a
    "Create N instances" button in the top bar when the active collection is on files and has
    a selection (WithToolTip, NumText). New instances arrive through the normal delta.
- **Counts:**
  - `dataStore.levelCounts` comes from `/counts`. It is loaded at init and refreshed when a
    delta brings new files or created / deleted instances.
  - The level dropdown (ImageInstanceDropdown) has three choices: Instances (count), Instances
    stacked by image (the old sha1 mode), and Files (count). Below them is the line "N of M
    files have an instance". Numbers use `.num` / NumText.
- **What a file view hides or refuses:**
  - Instance-property columns are left out of the visible properties.
  - Map, reco and group views show a notice ("This view works on instances…").
  - The image modal does not open on file rows: it reads instances only.
- **Files changed:**
  - Front stores and api: `data/stores/{columnStore,instanceStore,dataStore,socketStore}.ts`,
    `data/api/projectApi.ts`, `data/models/{tab,plugin}.ts`, new
    `data/composables/useRows.ts`.
  - Engine: `core/{CollectionManager,FilterManager,SortManager,GroupManager}.ts`,
    `core/group/{GroupResult,GroupNavigator,ClusterManager,ClusterOverlay,groupOps,types}.ts`.
  - Components:
    - `layoutpanels/{ViewPanel,FilterPanel,TopBarPanel,ImageInstanceDropdown}.vue`.
    - Scrollers: `tree/{TreeScroller,GroupLine,PileLine,ImageLine,Image}.vue`,
      `grid/{GridScroller,GridScrollerLine,RowLine}.vue`,
      `image/{ImageScroller,ImageCell}.vue`.
    - `images/CenteredImage.vue`, `property_inputs/TagInput.vue`, `data/InstanceData.vue`,
      `inputs/StampDropdown.vue`, `selection/SelectionStamp.vue`,
      `tags/TagPropInputDropdown.vue`, `dropdowns/ColumnStatusDropdown.vue`.
  - Locales en/fr: `main.rows.*`.
  - Tests:
    - `test/group/harness/stubs/columnStore.ts`: two row stubs, `fileRows`, `rowStore`.
    - `harness/world.ts`: `i2gProblems` reads the manager's store.
    - New `specs/r1_fileRows.ts` (4 tests), plus `suite.ts` and the README map.
  - Backend: `routes/project_routes.py` (`/instances/create`), and in `test/test_files_api.py`
    the new `test_create_instances_from_files`.
- **Checks:**
  - `vue-tsc --noEmit`: only the baseline error (`test/group/sim/ops.ts`).
  - `npm test`: 295 pass (291 + 4 R1). `npm run test:sim`: 59 999 operations, every
    invariant held.
  - Backend full suite (`test panoptic/core/task/tests`, JUnit): 955 tests (954 + 1), 0
    failures, 148 skipped.
  - Real browser check: a scratch backend on 8021 and Vite on 5181, Playwright chromium
    headless shell. The project in `/private/tmp/claude-501/step5/proj` has the 10 test
    images imported by scan (0 instances).
    - The tab opens on Files and shows the 10 images.
    - A file text property is edited by typing in the grid cell. It goes through
      `/commit/file_values` and the backend column holds it. The file row store gets it, and
      grouping by it moves the file to its own group live.
    - Select 3 files → "Create 3 instances" → counts `{instances: 3, files: 10,
      files_with_instance: 3}`. The new instance on file 1 reads `hello file` through its
      cover file. The Instances view shows them.
    - Undo removes them (counts back to 0).
    - No page error in the final run.
  - Screenshots in `/private/tmp/claude-501/step5/`:
    - `02-files-tree.png` (Files view, new project).
    - `03a-grid.png`, `03-files-grid-edit.png` (grid and edit).
    - `04-files-grouped.png` (grouped by the edited file property).
    - `05-selection-create.png` (selection and create button).
    - `07-level-dropdown.png` (instance view, level menu with counts).
- **What remains:**
  - Image modal on file rows. It reads instances: similar images, an "Instances of this file"
    tab, file properties.
  - Map, reco, group/cluster views and plugin clustering on file rows.
    `convertClusterGroupResult` / `convertSearchGroupResult` and actionStore still build
    instance ids. Plugin text-search filters already send `file_ids` on file rows.
  - Action buttons (`ActionButton2`, `ActionSelectButton`) still send `instanceIds` from the
    selection. On file rows they should send `fileIds`.
  - Graph view on file rows runs (it counts slots) but was not checked by hand.
    `LineChart`, `MapView`, `paintTag`, `RecommendView`, `RecoPanel`, `GroupView`,
    `TagImagesPreview`, `Similarity`, `Instances.vue` and `ExportModal2` still use the
    instance stores.
  - Folder counts (`/folders/counts`) and tag counts are per instance. A file view shows
    instance counts in the folder tree.
  - Instance-only filters, sorts and groups persisted in a collection stay in its state. On
    file rows they read an empty column; `verifyState` does not drop or mark them yet.
  - File deletes and path deletes in the file delta (`empty_files`, `empty_paths`) are not
    applied (D24 out of scope). A reload picks them up.
  - Export UI for `level` / `file_id_column` (from step 2) is not done.
  - DataLoad / base progress shows only the instance store loading.
  - Moving from instances to files with a selection does not convert it (03 §7 up/down
    rules). The selection is cleared.

## 7. One engine for every level (added 2026-12-14)

Decided with the user. The front engine (filters, sorts, groups, clusters, counts, selection,
scrollers) is written once, on slots `0..n-1` and columns. A view's level chooses a
`RowSource` that loads the slots: `instance`, `file` or `subimage`.

**Decisions**
- Front: an instance always shows one image, its cover file (position 0). No multi-image UI.
- File level: instance properties are ignored (not offered in columns, filters, sorts, groups;
  saved ones in a file collection are skipped, not read as empty).
- Subimage level: parent = file; media = the file's sha1 plus the rectangle; its file-property
  values are its own (`subimage_values`), not inherited.
- Instance level: a file property is read through the cover index (`fileColumn[cover[slot]]`), a
  view, not a copy. Editing it writes the cover file (shared by the instances of that file).
- Each source keeps its own id space; slots are local to a source.
- Switching level converts the selection through the parent index when it can.

```ts
interface RowSource {
  kind: 'instance' | 'file' | 'subimage'
  load(): Promise<{ ids: Int32Array }>
  column(prop: Property): Column | null        // null: the property does not apply
  media(slot): { sha1: string, crop?: Rect }
  parent?: { source: RowSource, index: Int32Array }
  write(slots, prop, value): Promise<void>
  onDelta(cb): Unsubscribe
}
```

**Steps** (one agent each, in order; results appended below)
1. **Front `RowSource`.** Extract it from the current `createRowStore(kind)` factory. Instance
   level reads file properties through the cover index (no copy). File level drops instance
   properties. Engine and components take the source of their collection. No backend change.
2. **Backend `/rows/{level}`.** `/rows/{level}/base` (ids + parent index), `/rows/{level}/column/{prop}`,
   `/commit/rows/{level}/values`, delta per level. Old `/instances/*` and `/files/*` stay as
   aliases. Front sources switch to them.
3. **Subimage level.** One more source; grid shows crops; subimage values editable.
4. **Views on the source.** Image modal, map, reco, group views, actions (send the ids of the
   level), clustering, folder and tag counts per level, export per level.

### Results

#### Step 1: Front RowSource (2026-12-14)

**Done.** Instance rows read file properties through the cover index, a view with no copy.
File rows skip instance properties. A level switch carries the selection over.

- **`RowSource`** (`data/stores/columnStore.ts`): `{ kind, rows, parent, applies(prop) }`.
  - `rows` is the row store: slots, typed columns and selection.
  - `parent` exists on the instance source only: the file source and `index()`, the cover
    index.
  - `applies` is false for an instance property on file rows.
  - `rowSource(kind)` returns one of two fixed objects. `CollectionManager.source` is the one
    place a collection resolves it (`col` = `source.rows`). Components use `useRowSource()`
    (`useRows.ts`); `useRowColumnStore` now goes through it.
  - Writes stay in `dataStore` (`setFileValues`). The interface's `load`, `media` and
    `onDelta` are left for step 2.
- **Pure helpers** (`data/lib/rowIndex.ts`, run headless):
  - `propertyApplies` and `readsThroughCover`.
  - `buildCoverIndex`, `buildChains` / `chainSlots`.
  - `selectionUp` / `selectionDown` / `moveSelection`.
  - `isSkippedFilter`.
- **Cover index.** The instance store's `fileIds` are path ids (the `/instances/base`
  `file_id`), not storage file ids. So the cover is found **by hash**: one file per hash, and
  an instance's hash is its cover's.
  - `coverIndex()` is an `Int32Array` (instance slot → file slot, -1 without a file row). It
    is rebuilt only when either side's slot count changes.
  - A mode `sha1` property has no column in the instance store:
    - `readSlot` / `isFetched` read the file store through the cover.
    - `writeSlot`, `clearCell` and `updateFromLoadResult` skip it.
    - `requireFullColumn` waits for the file base, then loads the column in the file store.
  - New `rawColumn(id) → { buf, index }`. The Filter, Sort and Group fast paths, MapView
    times and TagModal read `buf[index ? index[s] : s]`. `getRawBuffer` returns undefined for
    a view.
  - Memory: one `Int32Array` of n slots replaces one column per file property (e.g. a
    Float64Array or a string array of n). No per-row objects.
  - Speed: the numeric filter gathers into a Float64Array(n) first, then runs the same loops.
  - `getInstancesByFileId` now walks a chain index, no longer a full scan per call.
- **Writes.**
  - `setPropertyValue` / `setTagPropertyValue` on instance rows for a file property go to
    `setFileValues(cover file ids)` → `/commit/file_values`. Tags are merged with the file
    entry's value.
  - `setFileValues` marks the file entries and every instance entry of those hashes pending
    (rollback on error). On confirmation it writes the file rows once.
  - `applyValuesToColumnStore` writes a by-hash value (imageValues) to the file rows and the
    file and instance entries, not to instance slots. Other callers (bulk, merge tags) are
    covered too.
  - `triggerRefs` adds the instances covered by every dirty file to the instance dirty set, so
    file deltas and tag scrubs recompute instance views.
- **File level.**
  - `FilterManager` drops skipped filters before AND/OR. A group of skipped filters only counts
    as absent. `getRequiredColumns` skips them.
  - `SortManager.sortBy` and `GroupManager.groupBy` are getters filtered by `propertyApplies`.
    The saved state is untouched, so the filters, sorts and groups come back on instance rows.
  - Pickers:
    - `PropertySelection` (filter, sort, group, stamp, cluster assign) hides instance
      properties via `useRowSource()`.
    - The property side panel (column picker, `PropertyGroup.vue`) hides them via
      `tab.collection.source`.
- **Selection.** `CollectionManager.setRowKind` calls `convertSelection(from, to)` instead of
  clearing.
  - Instances → the distinct cover files.
  - Files → all their instances (hash chain).
  - The source selection is cleared ('global' namespace).
- **Removed duplication:**
  - The instance-side copy of file values: the per-sha1 loops in `applyValuesToColumnStore`,
    and the manual file-row write loop in `setFileValues`.
  - The O(n) scan in `getInstancesByFileId`.
  - The `propertyHasRows` special case (now `propertyApplies`).
- **Also fixed:** after a files → instances switch the grid registered a `null` id for one
  frame (422 on `/instances/values`). `instanceStore.register` now drops null ids. The cause
  (a view remounted before the new result) is still there.
- **Checks:**
  - `vue-tsc --noEmit`: baseline error only.
  - `npm test`: 300 pass (295 + 5 new in `specs/r2_rowSource.ts`: cover index, view reads in
    group and sort, file-level skipping, selection up/down). The stub columnStore gained
    `setCover`, `rawColumn`, `coverIndex`, `slotsOfFile`, `rowSource`, `convertSelection`.
  - `npm run test:sim`: 59 998 operations, all invariants held.
  - Browser:
    - Setup: scratch backend on 8031 and Vite on 5191, a copy of the step 5 project in
      `/private/tmp/claude-501/step7-1/proj`. Instances 10–13 were created (10 and 13 on
      file 1), file property `fileNote`, file 2 = "from file two".
    - The instance view reads "from file two" on instance 11 through the cover (no own
      column).
    - An edit from instance 10 hits `/commit/file_values`. Instances 10 and 13, file row 1
      and the backend column all read "edited on instance".
    - Selecting instances {10, 12} then switching to Files gives files {1, 3}. Switching back
      gives instances {10, 12, 13}.
    - No page error.
    - Screenshots `01`–`05` in `/private/tmp/claude-501/step7-1/`. Scratch processes stopped
      by PID.
- **Not done / open:**
  - No 1M-row bench was run. The existing harness has no real-store bench; the cost is argued
    above.
  - Graph view, map and reco still read the instance store directly. They get view reads
    through `readSlot` / `rawColumn` where they use those.
  - `ColumnStatusDropdown` progress for a view shows the instance-side status only.

#### Step 2: Backend /rows/{level} (2026-12-14)

**Done.** One set of routes serves the three levels. The front instance and file sources
load from them. The instance source's cover index is now the parent index (storage file ids),
not the hash. Old `/instances/*` and `/files/*` routes are untouched and their goldens are
unchanged.

- **Routes** (`routes/project_routes.py`; reads in `layout3/file_reads.py`, so the SDK-synced
  adapter and reader are untouched). `level` is `instance`, `file` or `subimage`, 404
  otherwise.

  | route | shape |
  |---|---|
  | `GET /rows/{level}/base` | NDJSON, batches of 10 000, `total` and `level` on the first line, one line of empty arrays for an empty level. `ids` plus: **instance** `parents` (cover storage file id), `hashes` (cover hash), `path_ids` (cover path id, as `/instances/base` `file_ids`), `paths` (that full path). **file** `hashes`, `sizes`, `kinds`, `path_ids`, `paths` (lists, as `/files/base`), no parents. **subimage** `parents` (file id), `hashes` (the file's hash), `x0`, `y0`, `x1`, `y1` (fractions 0..1). |
  | `GET /rows/{level}/column/{prop_id}` | NDJSON lines `{property_id, ids, values, total}`; values JSON strings, keyed by row id. 404 unknown property, 400 when it has no cells at the level. Applies: instance = storage mode instance (with the computed system ones: id, sha1, path…); file = file properties plus `sha1` and the path system ones (as `/files/column`); subimage = user file properties, read from `subimage_values` / `subimage_tag_values`. |
  | `POST /commit/rows/{level}/values` | `{values: [{property_id, id, value}]}` → `{ok, written}`. One `ui` commit built with `plugin_api.value_changes` (new `Project.commit_changes`), undoable by `/undo`. `null` clears; a tag value is a list of tag ids. 400 unknown row, a property with no cells at the level or a system property; 403 read-only; 404 unknown property. |
  | `GET /delta?levels=instance,file,subimage` | Adds `level_deltas: {level: {<base fields>, removed, values, empty_values}}`. Rows: created or changed since (instances by their sequence, files by `files` or a path, subimages by their row), whole in the base shape. `removed`: row tombstones not alive now. Cells: every value / tag-row / tombstone in the window is re-read now, so tag cells come whole; `values` `[{property_id, ids, values}]`, `empty_values` `[{property_id, id}]`. Hidden properties are left out. Built from one `Reader.changes_since`. 400 for an unknown level. Without `levels` the answer is byte-identical (checked in the test). |
  | `GET /counts` | gains `subimages`. |

- **Front:**
  - `projectApi.ts`: `RowLevel`, `RowBaseBatch`, `RowColumnBatch`, `LevelDelta`,
    `apiStreamRowsBase`, `apiStreamRowsColumn`, `apiSetRowValues`; `apiGetDelta` takes
    `levels`; `LevelCounts.subimages`.
  - `columnStore.ts`:
    - `init` streams `/rows/{kind}/base`. Instance rows keep the cover **path id** in
      `fileIds()`, because paths, folders and the old delta's `fileValues` still use it. They
      also get a new `parents()` array (cover storage file id).
    - `coverIndex()` is built from `parents` through the file store's `slotMap`. A row whose
      parent is not known yet falls back to its hash.
    - `slotsOfFile` walks parent chains, plus that same hash fallback.
    - `addInstances` takes optional parents. New `setParents(ids, parents)`.
    - Columns load from `/rows/{kind}/column` (one `_loadLevelColumn` replaces the instance
      stream loop and `_loadFileColumn`).
  - `RowSource` gains `load()` (row ids once the base is in), `media(slot)` (`{sha1}`, `crop`
    for step 3) and `onDelta(cb)`. `emitRowDelta(kind, ids)` is fired by `dataStore.applyDelta`
    with the rows and cells each level delta touched.
  - `socketStore` asks `/delta?levels=instance,file` (no more `files=true`).
    - `dataStore` maps the file level delta onto the existing `applyFileDelta`
      (`fileDeltaOf`).
    - It takes the instance level delta's `parents` for new or changed instances
      (`applyInstanceLevelDelta`). Instance rows and values still come from the main delta.
  - `setFileValues` writes through `/commit/rows/file/values`.
- **Tests** (`test/test_rows_api.py`, 6; subimages made through
  `make_plugin_interface().create_subimages`):
  - base per level (parents are storage ids, path ids as `/instances/base`, rectangles, empty
    level line);
  - columns per level and refusals, system columns, old routes still answering;
  - writes on the three levels with tags, one commit, undo / redo, null clear, refusals;
  - delta per level (plain delta unchanged, values, new subimage rows, clears, removed
    subimages and instances, bad level);
  - counts.

  `test_files_api.test_counts` and the contract golden `05_counts_after_scan.json` gain
  `subimages: 0`.
- **Checks:**
  - Backend full suite (`test panoptic/core/task/tests`, JUnit): 961 tests (955 + 6), 0 failures, 148 skipped.
  - `vue-tsc --noEmit`: baseline error only.
  - `npm test`: 300 pass.
  - `npm run test:sim`: 59 999 operations, every invariant held.
  - Browser setup: scratch backend on 8041, Vite on 5201, Playwright chromium headless shell.
    The project is a copy of the step 7-1 project in `/private/tmp/claude-501/step7-2/proj`,
    plus 2 subimages written straight to data.db.
  - Browser results:
    - The page loads `/rows/instance/base`, `/rows/file/base` and `/rows/file/column/*`, and
      no old base or column route.
    - `parents` = [1, 2, 3, 1] and cover = [0, 1, 2, 0].
    - An outside write to `/commit/rows/file/values` reaches instance 11 through the
      `levels` delta.
    - `/instances/create` on file 6 adds instance 15, whose parent 6 comes from the
      instance level delta. Its cover reads "file six".
    - An edit on instance 10 posts `/commit/rows/file/values`. Instances 10 and 13 read it.
    - No page error.
    - Screenshots `01-open.png`, `02-after-delta.png`, `03-after-ui-edit.png` are in
      `/private/tmp/claude-501/step7-2/`. Processes were stopped by PID.
- **Open points:**
  - The instance level delta re-sends the values the main delta already carries. The front
    reads only its `parents`. Dropping the old instance part is step 4 work.
  - In the browser project, path ids equal file ids, so the browser check cannot tell them
    apart. The backend test does (`parents` against the hashes).
  - The subimage level has no front source yet (step 3). `emitRowDelta` skips it.
  - `level_delta` re-reads each touched property with one `load_column` per property. That is
    fine for UI-sized deltas, but a bulk plugin write over many properties costs one range
    read each.
  - `/files/*`, `/instances/base` and `/instances/column` are no longer called by the front
    stores, but stay for the goldens and other callers.

#### Step 3: Subimage level (2026-12-14)

**Done.** A third source, `subimage`, on the same row store factory. Grid and tree draw the
crop of the file's thumbnail. Its file properties are its own values and are editable. The
level menu offers Subimages when the project has some. The selection converts between all
three levels. Front only; no backend change.

- **Source** (`data/stores/columnStore.ts`, `useSubimageColumnStore`):
  - `createRowStore('subimage')` streams `/rows/subimage/base`. `parents` and `fileIds` are the
    file id. A new `crops` Float32Array (4 per slot) holds x0, y0, x1, y1 as fractions;
    `cropOf(slot)` and `setCrops(ids, …)` read and write it. `addInstances` takes optional crops.
  - `coverIndex()` / `slotsOfFile()` are the same code as on instance rows, so the subimage
    parent index is `parents` → file slot, with the same hash fallback.
  - Columns load from `/rows/subimage/column/{prop}` and are its own values, never read through
    the parent. `updateFromLoadResult` is skipped (the old delta has instance ids only).
  - `rowSource('subimage')`: `parent` = file source + parent index; `media(slot)` = `{sha1, crop}`;
    `onDelta` listeners per level.
- **What applies** (`data/lib/rowIndex.ts`): `propertyApplies(kind, mode, systemKey?)`. Subimage
  rows take user file properties only (no instance property, no system one), as the backend's
  `property_applies`. Sort, group, filter skipping and the pickers pass `systemKey`. The store
  learns it from `registerProperty(…, systemKey)`.
- **Selection**: `selectionPath(from, to)` gives the moves, each between a child level and the
  file level. Subimage → files, file → its subimages, instance ↔ subimage through the files (the
  intermediate file selection is left empty). `convertSelection` runs them with the child's
  parent index.
- **Entries** (`instanceStore.ts`, `useSubimageEntryStore`): there is no values route at the
  subimage level, so entries read the column store (`requireFullColumn` and `readSlot`).
  Subimages are few, made by plugins. Entries carry `rowKind: 'subimage'` and `crop`.
- **Delta and writes** (`dataStore.ts`, `socketStore.ts`):
  - `/delta?levels=instance,file,subimage`. `applySubimageLevelDelta` adds rows (with parents
    and crops), updates the rectangles of known rows, marks removed rows deleted, writes values
    and clears. New `onSubimageChange` emitter and dirty set; tag scrubs and renames cover the
    subimage rows.
  - `setSubimageValues` → `/commit/rows/subimage/values` (pending, then confirmed, rollback on
    error). `setPropertyValue`, `setTagPropertyValue` and the stamp dropdown route subimage
    rows to it.
- **Crops** (`components/images/CenteredImage.vue`, used by the grid, tree, image scroller and
  cluster lines):
  - With `entry.crop`, a box of the crop's aspect (from the loaded image's natural size) clips
    the whole image, scaled by 1/(x1-x0) and shifted by -x0, -y0.
  - Fractions are of the EXIF-rotated frame, the frame the thumbnails are stored in, so no
    rotation is applied.
  - The size asked is the size the crop needs (cell / crop fraction, capped at 4096). A small
    crop therefore gets a larger thumbnail, or the original (by_size serves it past the largest
    stored size).
- **UI**:
  - `ImageInstanceDropdown`: Subimages (count, `.num`) with a `bi-crop` icon, shown when
    `counts.subimages > 0` or the collection is on subimages.
  - `CollectionManager.changeEmitter` per level.
  - `CollectionState.rowKind` accepts `'subimage'`.
  - ViewPanel: the property columns are filtered by `source.applies`. Map, reco and group views
    say "instances only" on any non-instance level.
  - The image modal stays instance-only.
  - Saving clusters on subimage rows makes a file property.
  - A similarity filter on subimage rows sends their files.
  - en + fr `main.rows.subimages`.
- **Tests**: `test/group/specs/r3_subimageRows.ts` (4): what applies, `media` and the parent
  index, own-value group and sort, selection subimage ↔ file and instance ↔ subimage. The stub
  gained a subimage row store (`subimageRows`, `setCrops`, `cropOf`), `media`, and the generic
  `convertSelection`.
- **Checks:**
  - `vue-tsc --noEmit`: baseline error only.
  - `npm test`: 304 pass.
  - `npm run test:sim`: 60 000 operations, every invariant held.
  - The backend suite was not run (backend untouched).
  - Browser setup: scratch backend on 8051, Vite on 5211, chromium headless shell. The project
    is a copy of step 7-2 in `/private/tmp/claude-501/step7-3/proj`, with 4 more subimages made
    by `make_plugin_interface('test').create_subimages` (`mk_sub.py`), 6 in all.
  - Browser results:
    - The menu shows Subimages 6.
    - The Subimages grid shows 6 crops. Small crops load size 512, the others 256.
    - Only file properties are offered; metadata is hidden.
    - An edit on subimage 2 posts `/commit/rows/subimage/values` `{1008, id 2}`. It comes back
      through `levels=…,subimage`, and the column reads "edited on subimage". The file column
      is unchanged.
    - Subimages {4, 5} → Files gives {1, 2} → Subimages gives {1…5} → Instances gives
      {10, 11, 13} (parents 1, 2, 1).
    - No page error.
    - Screenshots `02-level-menu.png`, `03-subimages.png`, `04-subimage-edit.png` and
      `05`–`07` are in `/private/tmp/claude-501/step7-3/`. Processes were stopped by PID.
- **Open points:**
  - A subimage created or removed while the page is open is only covered by code (the level
    delta path), not checked in the browser.
  - Entry values load whole subimage columns. That is fine for plugin-sized sets. A
    `/rows/{level}/values` route would be needed for very many subimages.
  - The image modal, map, reco, group views, actions and per-level counts are step 4.
  - The crop box uses the natural size of the loaded thumbnail, so it is hidden for one frame
    until the image loads.

#### Step 4: Views on the source (2026-12-14)

**Done.** Every view reads the rows of its collection's level. The image modal opens on file
and subimage rows. Actions and clustering send the ids of the level. Folder and tag counts
follow the level. Export offers instance or file rows. File and path deletes in the delta are
applied live. Subimage entries load by visible ids.

- **Backend** (`layout3/file_reads.py`, not SDK-synced; `routes/project_routes.py`):

  | route | change |
  |---|---|
  | `POST /rows/{level}/values` `{ids, prop_ids}` | new. `{row_id: {prop_id: value}}`. Properties without cells at the level are skipped. Rows without a value are left out. |
  | `POST /rows/{level}/rows` `{ids}` | new. Those rows in the `/rows/{level}/base` shape: a file's paths, a subimage's file and rectangle. Unknown ids are left out. |
  | `GET /folders/counts?level=` | `file`: distinct files per folder, parents included (recursive CTE). `subimage`: subimages of those files. Default `instance` is unchanged; 400 for an unknown level. |
  | `GET /tags/counts?level=` | `file` / `subimage`: `[{tag_id, count}]`, user file tag properties, cells of that level. The default shape is unchanged. |
  | `POST /action_execute` | `context.subimage_ids`. Without `file_ids`, the backend fills them with the subimages' parent files (`file_reads.subimage_files`), then `sha1s`. |

  - `ActionContext.subimage_ids` is in `models/action_models.py`, and in the SDK
    (`panoptic_plugin/models.py`, `runtime.py` reads it from the RPC context). The SDK suite
    passes (28 tests). `tools/sync_layout3.py` was not run: no synced module changed.
  - Export: no change. `level='file'` and `file_id_column` existed already. Subimage export is
    not done: it needs crops, which is not simple.
  - Goldens are unchanged.

- **Actions and clustering:**
  - `core/group/convertGroupResult.ts` gains `levelContext(kind, ids, base)`:
    - instance rows send `instanceIds`, file rows `fileIds`, subimage rows `subimageIds`;
    - `rowKind` is front only (the backend ignores it);
    - `contextIds(ctx)` reads the ids back.
  - `convertClusterGroupResult` maps the result through the context's level store.
    `convertSearchGroupResult` and `sortGroupByScore` take the level.
  - A sha1 result maps to the rows of that hash. A subimage cluster by sha1 therefore puts all
    the subimages of one file in the same group, because a subimage has its file's hash.
  - Callers:
    - `ClusterManager.cluster` (the group and execute hooks of group lines, cluster lines and
      map groups);
    - `ActionButton2` / `ActionButton` (the entry's `rowKind`, else the injected level);
    - `RecommendView`.
  - `FilterManager`'s text or similarity search now sends `subimageIds` on subimage rows.

- **Views** (`useRowColumnStore` / `useRowEntryStore` instead of the instance stores):
  - `GraphView`, `LineChart`, `GroupView`, `RecommendView`, `RecoPanel`, `ClusterScroller`,
    `ClusterLine`, `MapView` (and `MapRenderer` hover via `useMapRenderer`).
  - ViewPanel no longer refuses a level (`instanceOnlyView` is kept as the hook and is always
    false; its text is now `main.rows.level_view_unavailable`). Map, reco and group views are
    keyed by level.
  - Map:
    - Points are per sha1, so file rows map one to one.
    - Subimages sit at their file's point. A notice says so (`main.rows.map_parent_file`).
    - On non-instance levels the point aspect is read from the file rows' width and height.
    - The tag brush (`paintTag(…, rows)`) writes the rows' own values through
      `setFileValues` / `setSubimageValues`. Instance properties are skipped.
  - Reco and group views:
    - Descriptors carry `rowKind`, so `setPropertyValue` routes the writes.
    - Reco accept and remove on file and subimage rows write the rows' own values
      (`writeValues`).

- **Image modal** (`ImageModal.vue`):
  - The target carries its level: `ImageIterator.rowKind` (new `IteratorHost.rowKind`), or
    `{slot, rowKind}` from `ImageScroller`. The modal provides `rowKindKey` and keys its content
    by level. Grid, tree and scroller open it on every level.
  - File row:
    - title `File {id}` with its size;
    - file properties (`ImageProperties` filters by `source.applies`, and hides the instance
      section);
    - a panel (`modals/image/LevelInfo.vue`, via `/rows/file/rows`) with its paths and the
      instances using it (instance thumbnails in a new `data/LevelScope.vue`). A click opens
      that instance.
  - Subimage row:
    - title `Subimage {id} | Subimage of file {parent}`;
    - the crop in the main view;
    - its own values;
    - the parent picture with the rectangle drawn on it, and a "File {id}" link that opens the
      parent file.
  - The similar and instances panels are instance-level only.
  - The history thumbnails each use their own level.

- **Counts:**
  - `dataStore.countsLevel` / `setCountsLevel`. FilterPanel (pane 0) follows its collection's
    level and refetches.
  - A full refresh zeroes the folders and tags missing from the answer.
  - Level-delta tag cells refetch the tag counts at that level.

- **Export** (`ExportModal2.vue`, `apiExportProperties`):
  - Rows: Instances / Files (defaults to the tab's level).
  - The file level hides the key choice (a hint explains: `file_id`), offers file properties
    only, and sends `file_ids` from the selection or filter.
  - The instance level has an "Add the file id column" switch.
  - When the export level differs from the tab's level, "Selected" and "Filtered" are hidden.
  - On a subimage tab a hint says subimages cannot be exported yet.
  - Also fixed: the request sent `exportImages` (camelCase), which the backend ignored. It now
    sends `export_images`.

- **Delta** (`dataStore.applyFileDelta`):
  - Removed files (`levels=file` `removed`, or the old `emptyFiles`) are marked deleted in the
    file rows and entries.
  - A known file sent again (its paths changed) is marked dirty.
  - Any file or path change refetches the folder counts.
  - Subimage removals also refetch the folder and tag counts when counts are at the subimage
    level.

- **Subimage entries** (`instanceStore`): `fetchValues` posts `/rows/subimage/values` for the
  registered ids, and no longer loads whole columns.

- **Locales** en + fr:
  - `main.rows.*`: map_parent_file, level_view_unavailable, file_tab, instances_of_file,
    no_instance_of_file, file_paths, parent_file, open_parent_file, subimage_title,
    subimage_of, file_title, export_subimages_unavailable;
  - `modals.export.*`: level_label, level_instance, level_file, file_id_column (+ tooltip),
    file_level_key.

  Numbers use `.num` / NumText; the tooltip uses WithToolTip.

- **Tests:**
  - Backend, `test/test_rows_api.py` +4:
    - `test_row_values_by_ids`;
    - `test_folder_and_tag_counts_per_level` (the default shapes are unchanged);
    - `test_action_context_subimages`;
    - `test_rows_by_ids`.
  - Front: `test/group/specs/r4_levelActions.ts` (2: `levelContext` / `contextIds`, sha1
    clusters mapped on file and subimage rows), plus the README map.

- **Checks:**
  - `vue-tsc --noEmit`: baseline error only.
  - `npm test`: 306 pass (304 + 2).
  - `npm run test:sim`: 59 999 operations, every invariant held.
  - Backend full suite (JUnit `/private/tmp/claude-501/step7-4-junit.xml`): 965 tests
    (961 + 4), 0 failures, 148 skipped.
  - Browser setup:
    - scratch backend on 8061, Vite on 5221, chromium headless shell;
    - project: a copy of step 7-3 (6 subimages on files 1, 2, 3) in
      `/private/tmp/claude-501/step7-4/proj`;
    - a 10-point test map made with `mk_map.py`.
  - Browser results:
    - Folder counts per level:
      - instance: images 5 / 7-10 3;
      - file: images 10, 2-3 2, 4-6 3, 7-10 4;
      - subimage: images 6, 7-10 3, which matches SQL.
    - Modal on subimage 2: crop, own value "edited on subimage", parent panel. The parent link
      opens file 2 (`/rows/file/rows`).
    - Modal on file 1: path, instances 10 and 13.
    - Map on files: 10 points. On subimages: 3 points, the 3 parent files.
    - Export at file level: posts `level: file`, and `exports/step74files/data.csv` is keyed by
      `file_id`.
    - An outside `DELETE /folder` (2-3) removes files 5 and 10 from the live file rows. The
      folder counts update without a reload.
    - No page error.
  - Screenshots in `/private/tmp/claude-501/step7-4/`:
    - `03-modal-subimage.png`, `04-modal-file-from-parent-link.png`, `05-modal-file.png`;
    - `06-map-file-level.png`, `07-map-subimage-level.png`;
    - `08-export-file-level.png`, `09-export-instance-level.png`;
    - `10-after-folder-delete-file-level.png`;
    - `11`/`12`/`13-folder-counts-{instance,file,subimage}.png`.

    Processes were stopped by PID.

- **Open points:**
  - Map atlas thumbnails of subimages show the whole file, not the crop.
  - Subimage export is not done.
  - The similarity panel of the modal is instance only.
  - A sha1 result from a plugin cannot tell two subimages of one file apart; a plugin would
    have to return `ids` for that.
  - Instance-level tag counts keep their mixed meaning (instance cells + file cells).
  - The DataLoad progress and `ColumnStatusDropdown` still show the instance store only.
  - The PanelBox close button of the level panel does nothing.
  - The `levels=instance` delta still re-sends values the main delta carries (from step 2).

**§7 status:** steps 1–4 done. Left: subimage export, subimage crops in map atlases, a
level-aware similarity panel, the duplicate instance values in the `levels` delta, and
progress UI per level.
