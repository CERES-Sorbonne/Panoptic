# Python backend on data.db layout 3

Status 2026-12-09: steps 1–9 done. Goal: the Python backend reads and writes `data.db` in the layout
of [opti/01-sqlite-layout.md](../../opti/01-sqlite-layout.md) (layout version 3), and every
existing project is migrated to it, history included.

The spec is the source of truth for tables, columns, encodings and rules (§3, §4, §7). This
note records the decisions the spec leaves to the Python port, the steps, and what each step
did. Each step is done by one agent, in order. An agent writes its detailed sub-plan under its
step before coding, and its result (what changed, deviations, open points) after.

## Decisions

- **D1. Exact layout.** `data.db` is created with the DDL of 01 §3 as written (STRICT,
  WITHOUT ROWID, indexes, file and connection settings, `user_version = 3`), including the
  tables the app does not use yet (`boxes`, `box_values`, `box_tag_values`, `scans`,
  `pending_changes`). The store supports writing and resolving boxes; no UI work for them.
- **D2. The HTTP / WebSocket contract and the front do not change.** At the API, images stay
  hex sha1 strings, dates ISO strings, `tag` cells lists of tag ids, deletes rows with
  `operation = -1` where the front expects them today. The translation sits in an adapter
  between the routes and the store (01 §4: hex hashes only for the API, built on demand).
- **D3. `media.db` and `project.db` do not change** (still keyed by sha1).
- **D4. Plugins run in-process.** The buffered-log protocol of 01 §7 rule 10 is not needed.
  A plugin action call still makes one undoable unit: all its writes share one `group_id`.
  The public names of `panoptic.plugin` keep working where plugins use them.
- **D5. Structural rows are logged, as the spec says.** Instances, files, folders and file
  sources are written through commits (table ids 10–13); images are not logged. An import is
  one commit group, so it can be undone.
- **D6. Observed state without note 04.** `files.status` and `folders.status` are 0 unless
  today's code already detects missing files. `scans` and `pending_changes` stay empty. The
  rescan behaviour of note 04 is not part of this work.
- **D7. No user file properties** (note 03 §6). Migration turns each file-mode property into
  an instance-mode property and copies each file value to every instance whose `file_id` is
  that file. Creating a file-mode property is refused from then on.
- **D8. Instance key** is TEXT. Migrated and new instances get `str(id)` unless an import
  gives a key (the type question stays open in note 03 §11).
- **D9. Image hash** is `0x01` (sha1) followed by the 20-byte digest. `images.size` comes from
  the file on disk when it can be read, else 0.
- **D10. Dates** are stored as unix ms (01 §4). The API keeps ISO strings: a write parses the
  string to ms, a read formats ms back as `YYYY-MM-DDTHH:MM:SS.sssZ`. Accepted on write:
  `…sssZ`, `…Z` without ms, a naive date-time (read as UTC) and a bare date (midnight UTC);
  anything else is refused (rule 9). Only `…sssZ` round trips byte for byte; the others come
  back normalized. System date columns (`created_at`) keep their current API format.
- **D11. `commits.timestamp`** is UTC unix ms. The API keeps the format the front reads today.
- **D12. Full migration.** Values, schema, structure and history: commit ids kept, `entity_log`
  rewritten to integer keys and native values, the v2 genesis commit becomes commit 0, the
  `baseline` row set accordingly. It hooks into the existing project check
  (`core/project/conversion.py`: outdated → convert, with a `data.db.backup-<ts>`), after the
  legacy migrator for older formats. Checked by replay: after migration, the result tables
  equal the resolution of the log, and every value read through the API equals what the v2
  reader returned.
- **D13. Built beside the old code.** The new store lives in
  `panoptic/core/databases/layout3/`. The app switches to it in step 7; the old data layer is
  deleted in step 8. Until step 7 the old suite keeps passing.
- **D14. Ids come from `data.db`** (01 §7 rule 4), not from `project.db`. The `/allocate/*`
  routes reserve ranges in `data.db` by rule 4. The `project.db` counters for data entities
  stop being used (the one change to `project.db` behaviour; its schema stays).
- **D15. One tag list per tag property**, as today's semantics. Migration creates it with
  id = property id (setting `sqlite_sequence`); a new `tag` / `multi_tags` property creates
  its list in the same commit. The adapter shows tags as the front sees them today.
- **D16. Values layout 3 cannot hold.** An alive v2 row holding `null` is no value: it is not
  migrated, and a `null` write is a delete. A write of several tags to a `tag` cell keeps the
  highest tag id (today's winner rule). Mistyped and invalid values: see the open question
  below.
- **D17. Commits.** Migration inserts the `commits` row 0 (baseline). Undo and redo honour
  `group_id` (01 §7 rule 2). Commits with no author keep their own per-author stack
  (`author IS NULL`), as today.
- **D18. Files.** `size` and `mtime` come from the file on disk when readable, else 0 and the
  v2 `created_at`. v2 `created_at` (local naive) is converted to UTC ms. `sync_status` moves
  into `file_sources.metadata`.
- **D19. `panoptic_plugin_sdk` is in scope.** It reads `data.db` directly for out-of-process
  plugins, so it moves to layout 3 too (step 7b). Its writes follow note 09 §5.3 if it writes
  `data.db`; that step checks.
- **D20. Migration check against `instance_values`** in each fixture's `expected.json`
  (`multi_tags` order-insensitive), not `column_cells`, which has known v2 read bugs that the
  adapter must not copy.

- **D21. One file source per root** (answer to Q2, 2026-12-09). Migration splits today's local
  source into one `file_sources` row per imported root: `root_url` = the root's absolute path,
  one root folder (`name` `''`), folders by name below it. Each new folder import creates a
  source. IIIF: one source per manifest, `root_url` = the manifest's base URL.
- **D22. Bad v2 values make the property text** (answer to Q3, 2026-12-09). Migration converts
  a value when nothing is lost (`'12'` → 12 in a number column, a bare date string → date). If
  a property still holds a value that cannot be converted, its dtype becomes `text` and every
  value of it is stored as text (numbers in their decimal form, dates as the v2 string),
  history included. The migration report lists each property changed this way.

- **D23. Everything in `data.db` becomes undoable — in a final step** (answer to Q1,
  2026-12-09). No permanent deletes: instances, file sources and image purges become undoable
  deletes; images are logged on purge only (the delete row carries hash and size); media of
  purged images is kept until a compaction folds the purge away. No erase other than
  compaction for now. The user asked to keep this change for the end (step 9), spec 01
  included. Until then steps 4–8 follow 01 as written (permanent deletes, rule 8); step 4
  keeps the permanent-delete code in one place so step 9 can replace it.
- **D24. *Delete folder / files* keeps today's behaviour:** one commit deletes the files and
  folders and the instances left with no file, with those instances' values. Image values stay.
  Instance deletes are permanent until step 9 makes them undoable.

## Rules for every step

- Read this note, 01 in full, and the notes the step names. Follow 01 exactly; where the code
  must deviate, write it under the step's result with the reason.
- Never `git commit` or push. Never `pkill -f`: stop scratch processes by PID.
- Tests: pytest is not in the uv venv. Install it into the scratchpad:
  `uv pip install --target <scratch>/pytestlib pytest --python .venv/bin/python`, then
  `PYTHONPATH=<scratch>/pytestlib .venv/bin/python -m pytest <paths> -p no:cacheprovider`.
  The full suite prints nothing: add `--junitxml=<scratch>/junit.xml` and read the XML.
- Real project files are read from copies in the scratchpad, never in place.
- End with: tests run and their result, files changed, deviations, open points for the next
  steps.

## Steps

1. **Baseline, inventory, fixtures.** No app code change. Record the current test results.
   List every place that reads or writes `data.db` or uses sha1 keys, file values, the
   `operation` column, `get_since` / `get_delta`, `DataCommit` / `UpsertCommit`, with what
   changes for layout 3. Freeze v2 fixture databases for the migration tests.
2. **Schema and codecs.** `layout3/schema.py` (DDL, settings, open / create / refuse by
   version, SQLite version check), table ids, value codec per dtype (01 §4), hash codec,
   type checks (01 §7 rule 9). Unit tests.
3. **Writer core.** Sequence, commits (baseline row 0, `undoable`, `redoable` per author,
   no-op commits not written), `entity_log` with integer keys, the resolver (values, `tag`
   cells as plain values, `multi_tags` rows, schema entities 20–23, dead owners), result rows
   and tombstones, undo / redo, id reservation. Tests ported from today's
   `test_data_db.py` / `test_undo_redo.py` semantics.
4. **Writer structure, deletes, compaction.** Logged structural entities (10–13), images,
   observed state, the owned-row rule, undoable and permanent deletes (`undoable = 0` on the
   commit and its group), boxes (8, 6, 7), compaction by 01 §7 rule 11 with the `baseline`
   table and resume at open.
5. **Reader and API adapter.** Column loads, instance → image map, schema reads, changes since
   a sequence in one snapshot (01 §7 readers), tombstone cleanup, and the adapter that gives
   the routes today's shapes (D2, D10, D11). One equivalent for every `DataReader` method the
   app uses.
6. **Migration.** v2 → 3 per D7, D8, D9, D12, in `conversion.py`, chained after the legacy
   migrator. Run on the step 1 fixtures and on scratch copies of the real projects.
7. **Switch the app.** Project, importer, file sources, tasks, plugin interface and
   `panoptic.plugin`, routes, watcher, exporter, system properties (width, height, format as
   image system values), the conversion flow. Full suite and contract tests green against the
   step 1 baseline.
   7b. **Plugin SDK.** `panoptic_plugin_sdk` on layout 3 (D19), its tests green.
8. **Cleanup and end to end.** Delete the old data layer, update the tests, run the full suite,
   then run the backend on a migrated copy of a real project and check the main flows in the
   front: open, edit a value, tag, undo / redo, import, delete a property, compaction.
9. **Everything undoable** (D23). Edit 01 (§3 deletes, owned rows, purge notes, §7 rule 8 and
   rule 11) and this backend: undoable deletes of instances, file sources and purges, images
   logged on purge, media of purged images held until compaction, the `undoable = 0` locking
   removed where it no longer applies. Tests and an end-to-end check again.

Order note: step 5 ran before step 4 while Q1 was open.

## Step results

(Each agent writes its sub-plan and result here, under its step number.)

### Step 1

**Sub-plan.**

1. Baseline: install pytest in the scratchpad, run `test`, `panoptic/core/task/tests` and
   `panoptic/migration/tests` in one run with `--junitxml`, record counts and failing test
   names. Note how `test/contract` runs (it is collected by `test`, starts its own backend).
2. Inventory in [layout3_inventory.md](layout3_inventory.md): grep `panoptic/` (not `.venv`,
   not `panoptic/migration` except its v2 `data.db` writer) for the data layer, sha1 keys,
   file values, `operation` / `OP_*`, `get_since` / `get_delta`, the commit structs,
   structural writes and deletes, commit timestamps, folder `path`, `File.width/height/format`,
   `_version`. For each: file:function, what it does, what layout 3 changes, grouped by the
   step (3–8) that handles it. Plus the exact wire shapes of the delta, stream and value
   routes the step 5 adapter must reproduce.
3. Fixtures: `test/data/layout3/make_v2_fixtures.py` builds projects in a scratch folder with
   today's code, driving the real entry points (route functions called directly for UI writes
   with `user_id`, `PluginProjectInterface` for plugin writes, `Importer` for the CSV import,
   `file_source.base` helpers for the structure, `Project.compact`), then copies `data.db` and
   `project.db` (after a WAL checkpoint) to `test/data/layout3/v2/<name>/`, and writes
   `<name>/expected.json`: the route outputs the front reads (`/init_state`, `/delta?since=0`,
   `/instances/base`, every `/instances/column/{id}`, `/instances/values` for all instances ×
   all properties, `/property`, `/tags`, `/commits`, `/history` per author and `scope=all`),
   plus the raw `commits` table. Fixtures: `full` (every dtype × image/instance mode, file-mode
   properties, tags with parents, groups, two authors + plugin + import commits, undone commits
   redoable and not, commit group, deleted property, deleted tag, dangling tag after an undone
   tag creation, null and mistyped values, nested folders, shared sha1, clone instances, IIIF
   source), `compacted` (history then `compact`, commits above the horizon, some undone),
   `import` (real folder import of `test/data/images` plus a duplicate, CSV import in instance
   and image mode), `empty` (new project), `converted` (old-layout SQL fixture run through
   `conversion.py`: genesis only, no commit rows).
4. List real `data.db` files under `~` (maxdepth 4, outside `Library`), and which are v2
   (`entity_log` table and `_version` = 2), read through copies in the scratchpad.

**Result.** No app code changed. New files: [layout3_inventory.md](layout3_inventory.md),
`test/data/layout3/make_v2_fixtures.py`, `test/data/layout3/v2/<name>/{data.db, project.db,
expected.json}` (1.6 MB in all).

*Baseline* (`034bb19e`, run 2026-12-09). The contract suite forces the websocket transport, so
`websocket-client` must be on the path too (it is not in the venv): install it next to pytest,
`uv pip install --target <scratch>/wslib websocket-client --python .venv/bin/python`, and run
`PYTHONPATH=<scratch>/pytestlib:<scratch>/wslib .venv/bin/python -m pytest test
panoptic/core/task/tests panoptic/migration/tests -p no:cacheprovider --junitxml=<scratch>/junit.xml`
(14 s). `test/contract` is collected by `test`; it starts its own backend in a subprocess on a
free port, with a temp home, and compares with `test/contract/golden/`.

- 469 test cases: **466 passed, 3 failed** (the JUnit header counts subtests: 1233 / 7).
- Failing before any change: `test/contract/test_contract.py::test_07_images` (golden
  `07_atlas.json` lacks the `version` field the atlas now returns);
  `panoptic/migration/tests/test_readers.py::ReadAllFixtures::test_checkbox_false_loss_is_visible_and_not_papered_over`
  and `panoptic/migration/tests/test_roundtrip.py::ValueTests::test_the_checkbox_shape_is_the_per_version_one_not_a_uniform_one`
  (5 subtests; legacy fixtures no longer hold `false` checkbox rows). Both are in the vendored
  migrator's tests.
- Without `websocket-client`, 11 of the 14 contract tests fail on socket timeouts (13 failures).
- `test_legacy_migration.py::test_panoptic_db_v1_upgrades_to_v2` no longer exists: it is now
  `..._v1_upgrades_to_latest` and passes.

*Inventory*: see [layout3_inventory.md](layout3_inventory.md). About 30 files of `panoptic/` (outside the vendored migrator) use
the data layer; the heavy ones are `routes/project_routes.py`, `core/project/project.py`,
`core/plugin/plugin_interface.py`, `core/importer/importer.py`, `core/file_source/*`,
`core/exporter.py`, `core/project/conversion.py`. Section 1 lists the wire shapes the adapter
must keep, section 2 the v2 behaviours the plan does not cover.

*Fixtures* (`test/data/layout3/v2/`, built by today's code through the app's entry points, each
with `expected.json` = the outputs of the routes the front reads plus the raw `commits` table,
row counts and log rows per commit):

| name | content |
|---|---|
| `full` | 39 property rows (10 system, 29 user incl. 1 deleted): every dtype in `sha1` and `id` mode, 4 file-mode (text, number, date, multi_tags), mistyped values, plugin read-only properties; tags with one and two parents; 2 groups (one renamed then deleted); 34 commits by alice, bob, a plugin (with a 2-commit group) and `system`; undone redoable (both authors), undone superseded (`redoable = 0`), undone then redone, out-of-order disable of a mono-tag write; deleted property, deleted tag, dangling tag (creation disabled, assignment active); null values and an emptied `multi_tags` cell; dates in `.sssZ`, `Z` without ms, date only, invalid; local source with 2 roots and nested folders, 2 files sharing a sha1, a file with no size, a clone instance (then hard-deleted), a hard-deleted file, a IIIF source |
| `compacted` | history, then `compact` at commit 11 (genesis rows under commit 0, dead entities GC'd, an undone commit below the horizon gone), commits above it: active, undone, superseded, an undone tag delete |
| `import` | real folder import of `test/data/images` plus a byte copy of one image; CSV import with 5 instance-mode and 2 image-mode columns, a duplicate row (clone instance), a UI edit on top. Folder paths are the scratch paths of the build |
| `empty` | new project: system properties and the local source only |
| `converted` | `test/data/old_layout_data_db.sql` through `convert_project`: genesis only, no commit rows, a file-mode value |

All five are `_version` 2 and pass `check_project`. They were frozen with the SQLite backup API
(`journal_mode = DELETE`, no `-wal`).

*Real `data.db` files* (`find ~ -maxdepth 4 -not -path ~/Library`, read from copies):

| path | format |
|---|---|
| `~/panoptic-guide-demo/projects/mountains` | **v2** (2915 instances, 19 commits, no genesis rows) |
| `~/Desktop/montagnes` | **v2** (2915 instances, 7 commits, compacted or converted: 10048 genesis rows; 2 root folders in 1 local source) |
| `~/Desktop/groups` | **v2** (60 instances, converted: genesis only, no commits) |
| `~/v15` | generic log, `_version` 1 (no `commits.redoable` yet; the writer migrates it on open); has a IIIF source |
| `~/tmp` | per-entity `_log` layout (old `_version` 2): `outdated`, goes through `conversion.py` |
| `~/Desktop/deletions`, `~/Desktop/nullable`, `~/Desktop/types` | per-entity `_log` layout (`_version` 5, 4, 4): `outdated` |

None has file-mode user properties or `tag_lists` rows. `~/panoptic-projects/express` (named in
01) is not on this machine.

*Deviations*: none in app code. The fixtures add `project.db` next to `data.db` (needed by
`check_project` and holding the id counters, small).

*Open points for the next steps* (details in the inventory, section 2):

1. **Local file sources vs `folders_root`** (inventory §2.1–2.2): v2 has one local source for
   every imported root, absolute folder paths, `root_url` NULL; IIIF folders are URLs and file
   names full URLs. L3 needs one root folder (`name = ''`) per source and relative names. A
   rule is needed before steps 4, 6 and 7 (proposal: one local source per imported root,
   `root_url` = its path).
2. **Ids** (§2.5): `project.db` allocates every id today, including through
   `/allocate/tags` and `/allocate/property_groups` (front). Rule 4 wants `AUTOINCREMENT` +
   reservations. Step 3 must move allocation to `data.db` and step 6 set `sqlite_sequence`.
3. **Tag lists** (§2.4): `tag_lists` is empty in v2 and the API's `list_id` is the property id;
   L3 needs rows. Creating a list with the property's id contradicts rule 4 unless reserved.
4. **D10 round trip** (§2.13): only `.sssZ` dates round trip; importer (`...Z` without ms),
   date-only and invalid strings exist. `created_at` (system) uses another format
   (`2024-05-03T14:00:07.250000`), which the adapter must keep.
5. **Null values and type errors** (§2.11–2.12): v2 has alive null rows and mistyped values;
   rule 9 and `value NOT NULL` need a migration rule (convert exact matches, drop the rest,
   report).
6. **Files: `size`, `mtime`, `created_at`** (§2.14): v2 `created_at` is the file mtime in local
   time; L3 has three NOT NULL ms columns. Width / height / format move to image values (§2.15).
7. **Deletes** (§2.19): v2 file and folder deletes take their instances and the orphan images'
   values and media with them; L3 makes files / folders undoable and instances permanent, with
   no purge (D6). Decide what an import resync and `DELETE /folder` do.
8. **Delta details** (inventory §1): tag cells are re-sent whole as upserts (`null` when
   empty), a tag delete / undo re-sends the cells holding it, values of dead properties are not
   sent, instance deletes are never in the delta (reload). The adapter must rebuild these from
   L3's owner tombstones.
9. **v2 read bugs** (§2, end): `/instances/column` serves tombstoned scalar values and dangling
   tag ids, and nothing for file-mode tag properties. Step 6 should compare migrated values with
   `instance_values` in `expected.json` (correct), `multi_tags` order-insensitively, and not
   with `column_cells`.
10. `panoptic_plugin_sdk` (out-of-process plugins) reads v2 `data.db` directly; outside this
    plan, it breaks on L3.

### Step 2

**Sub-plan.**

1. `panoptic/core/databases/layout3/` (new package, nothing else touched):
   - `schema.py`: `DDL` = the §3 SQL block verbatim (seed rows of `sequence` and `baseline`
     included), the commits row 0 insert, `FILE_PRAGMAS` / `CONNECTION_PRAGMAS`,
     `open_data_db(path, *, create=True, readonly=False, check_same_thread=False)`, errors
     `LayoutError` > `SQLiteVersionError`, `LayoutVersionError(found, path, has_tables)`,
     `write_transaction(conn)` → `(cursor, seq)`, `read_transaction(conn)` → `(cursor, seq)`
     (`BEGIN` + `SELECT id FROM sequence`, so the caller gets the snapshot's sequence too).
     Create order: `busy_timeout`, `page_size`, `journal_mode = WAL` (outside a transaction),
     then one `BEGIN IMMEDIATE` that re-checks "user_version 0 and no schema object", runs the
     DDL, inserts commits row 0 and sets `user_version = 3` last, so a crash or a concurrent
     creator leaves either an empty file or a complete one. URI open (`mode=rwc` / `rw` / `ro`),
     so `create=False` never makes a file.
   - `table_ids.py`: the constants, a `TableInfo` per id (table, key columns for k1..k3, log
     kind `value` / `changes` / `presence` / not logged, logged `changes` fields, delete kind
     undoable / permanent), the owner table as data, helpers `value_table_id(mode, dtype)`.
   - `codec.py`: `encode_value(dtype, v)` / `decode_value(dtype, stored)` per §4 (decode of a
     stored value of the wrong SQLite type gives `None`, "no value", per note 05 §3.2),
     `check_value` (rule 9, `ValueTypeError`, no coercion: `bool` is not a number, `'12'` is not
     a number, `1` is not a checkbox), D10 date parse / format, hash codec (D9), coordinate
     rounding / checks, region key.
2. Check that the front sends typed values (number inputs cast with `Number` / Vue's number
   v-model, checkboxes booleans, dates `toISOString()`), and that Python 3.13's sqlite3 legacy
   mode with `isolation_level=None` never opens or commits a transaction on its own.
3. Tests in `test/layout3/`: schema vs a reference db built from the SQL block of 01 (skipped if
   01 is absent) plus hard-coded checks (STRICT, WITHOUT ROWID, indexes, seed rows, commits row
   0, `sqlite_sequence`), settings, reopen, readonly, refusals (v2 fixture copy, unknown
   version, `create=False`, old SQLite via monkeypatch), transactions (sequence, rollback,
   snapshot stable while another connection commits, no implicit transactions), codec round
   trips and refusals per dtype, dates, hash, region, coordinates. Then the full old suite
   against the step 1 baseline.

**Result.** No existing code changed. New files:

- `panoptic/core/databases/layout3/__init__.py`, `schema.py`, `table_ids.py`, `codec.py`;
- `test/layout3/test_layout3_schema.py`, `test/layout3/test_layout3_codec.py` (230 cases).

`schema.py`: `DDL` is the §3 block byte for byte (a test compares it with 01 and builds a
reference db from 01's block to compare `sqlite_master`; both skip if `opti/` is absent, and
fail when §3 changes without `schema.py`). `open_data_db(path, *, create=True,
readonly=False, check_same_thread=False)`, `write_transaction`, `read_transaction` (both yield
`(cursor, seq)`), `ddl_statements`, `now_ms`, errors `LayoutError` > `SQLiteVersionError`,
`LayoutVersionError(path, found, has_tables)`. `table_ids.py`: constants, `TABLES` (`TableInfo`:
table, key columns, `LogKind` value / changes / presence / none, logged fields, `DeleteKind`),
`OWNS` (the owner table as data), `value_table_id(mode, dtype)`. `codec.py`: `encode_value` /
`decode_value` / `check_value`, `encode_tag_id`, `parse_date` / `format_date`,
`hash_from_hex` / `hex_from_hash`, `round_coord`, `coord_from_fraction`, `coord_from_pixels`,
`check_box`, `region_key`, `ValueTypeError(dtype, value, reason)`.

*Tests* (run 2026-12-09, same command as step 1): 699 cases = the 469 of the baseline + 230
new. **696 passed, 3 failed**: the three known failures of step 1 (`test_07_images` and the two
vendored migrator checkbox tests), nothing else. The new tests alone: 230 passed, 15 runs in a
row (the concurrent-create test included).

*Found on Python 3.13.12 / SQLite 3.50.4* (legacy transaction control, `isolation_level=None`):

- No implicit `BEGIN` before DML, no implicit `COMMIT` before DDL: checked by a test.
- **`executescript` commits an open transaction even with `isolation_level=None`.** The create
  therefore runs the DDL statement by statement (`ddl_statements`, split with
  `sqlite3.complete_statement`, since §3 comments contain `;`). Later steps must not use
  `executescript` inside a transaction either.
- `conn.commit()` does commit an explicit transaction. Code inside `write_transaction` must
  never call it; if it does, `write_transaction` fails at exit ("no transaction is active")
  rather than ending silently (tested).
- `PRAGMA journal_mode = WAL` answers "database is locked" at once, without the busy handler,
  while another connection opens the same new file. The file pragmas are retried for up to 5 s.
  The version state is read in one statement (`pragma_user_version` + `sqlite_master`), since
  two reads could see a concurrent creator's tables without its `user_version`. 6 threads × 200
  races: always one complete file, page size 8192, WAL, one commits row.

*The API sends typed values* (rule 9 can refuse strings): the front's number inputs emit
numbers (`Number(...)`, Vue's number cast on `type="number"`, `NaN` → `undefined`), checkboxes
booleans, dates `toISOString()`, colors integers. The importer parses numbers and colors
itself but passes date cells as raw CSV text: step 7 must count a `ValueTypeError` there as a
failed cell, like today's parse failures.

*Deviations and interpretations*

1. Create order: `busy_timeout` and the other connection pragmas, `page_size`, `WAL`, then one
   `BEGIN IMMEDIATE` with the DDL, commits row 0 and `user_version = 3` last. §3 lists
   `user_version` with the file pragmas; it is set last so that a crash leaves an empty file
   (re-created on next open), never tables without a version (which would read as a v2 file).
2. Commits row 0 `timestamp` = creation time in UTC ms (§3 does not say).
3. `changes` fields for 20–23 leave out `id` (it is `k1`), like 10–13 leave out theirs; §3 says
   "every column but `sequence`". Step 3 confirms.
4. Dates (D10): the date / time separator may be `T` or a space; the fraction must be exactly 3
   digits; `Z` is the only zone accepted; years 0001–9999. `toISOString()` of a year beyond
   9999 (`+275760-…`) is refused.
5. Hex sha1 must be 40 *lowercase* hex digits (media.db and the API use lowercase; an
   uppercase one would not find its media).
6. Numbers: any `numbers.Real` but `bool` (numpy scalars from plugins pass), stored as native
   `int` or `float`; NaN and infinities refused (SQLite stores NaN as NULL), integers outside
   int64 refused. Color and tag ids: integers only, tag ids ≥ 1.
7. Decoding a stored value of the wrong SQLite type returns `None` (note 05 §3.2: "no value",
   never fails a column); counting it as a load warning is left to step 5.
8. Box coordinates round half away from zero (Rust's `f64::round`), exact on the remainder so
   `0.49999999999999994` gives 0. A zero-area box is accepted (01 refuses only `x0 > x1`,
   `y0 > y1`).

*Open points for step 3 and later*

1. `files.created_at` is neither in the logged fields of entity 11 (§3 history table: `folder_id`,
   `image_id`, `name`) nor in the observed state list: an undone then redone file delete cannot
   restore it from `entity_log`. Step 4 decides (log it, or treat it as observed state).
2. `boxes.region` is a BLOB but box `changes` is JSON: it needs an encoding inside `changes`
   (hex, or leave it out and recompute from coordinates and image hash). Step 4.
3. `tags.parents` is a JSON array column, logged whole inside `changes`; the v2 OR-set diff does
   not carry over unless step 3 keeps it.
4. `''` is a valid text value and `false` a valid checkbox value (05 §3.2, distinct from no
   value). The front's `propertyDefault` is `''` for text and `false` for checkbox: step 5
   decides whether the adapter keeps writing them as values (today's behaviour) or as deletes.
5. A `tag` cell decodes to one int; the list shape and D16's "highest id wins" for a multi-id
   write are the adapter's (step 5). Whether the tag is in the property's tag list is a writer
   check against the db (step 3).
6. Only `commits` has a `sqlite_sequence` row after create (seq 0, from row 0); rule 4
   reservations must insert the missing rows as 01 says.
7. Plugins may hand `datetime` objects for dates; `encode_value` accepts strings only. Step 7
   checks the plugin API and converts there if needed.

### Step 3

**Sub-plan.**

1. Files, all in `layout3/` (old data layer and app untouched):
   - `writer.py`: payload types `Row(table_id, id, fields)`, `Delete(table_id, id)`,
     `Value(property_id, row_id, value)`; `Commit`; `WriteError`; `Writer(conn)` with
     `commit(source, author, changes, group_id=None)`, `undo(author)`, `redo(author)`,
     `set_commit_active(commit_id, active)`, `reserve_ids(table, n)`; `stacks(conn, author)`.
   - `resolver.py`: `fold` (an entity's state from its enabled log rows), `Resolver` (one
     re-resolution pass under one sequence: pending keys in a temp table, tables resolved owners
     first, result rows upserted / deleted, tombstones by the owned-row rule, cascades when an
     owner dies, comes back or changes kind). Rules per table in small tables of functions, so
     step 4 appends 6–8 and 10–14 to `RESOLVE_ORDER`, the owner rules and the cascades.
   - `replay.py`: a plain from-scratch resolution of the whole log and a dump of the result
     tables, for the tests (and step 6's migration check).
   - `table_ids.py`: op constants (1 create, 2 update, 3 delete); comment on `id` updated.
2. Log semantics (decisions, recorded in the result):
   - A value set is op 1 (it asserts the cell exists, so a newer set wins whatever older commit
     is undone), a value delete op 3; `multi_tags` rows op 1 / op 3; never op 2 for values.
   - Schema entities 20–23: op 1 holds the fields given (non-NULL ones), op 2 a partial diff
     (only the fields that differ from the alive row), op 3 nothing. op 1 resets the fields to
     its `changes`; op 2 on a dead entity is ignored (causal existence). `id` is not in
     `changes` (it is `k1`).
   - `tags.parents` is logged whole, as a JSON array, like every other field (01: "every column
     but `sequence`"); v2's OR-set is not kept.
3. Writer rules: new rows take ids from `sqlite_sequence` inside the commit (negative ids are
   placeholders, valid across the commit's rows and values); an explicit id for a new row must
   be reserved (≤ `sqlite_sequence.seq`, no log rows yet); a write to a dead entity is refused
   (undo brings it back); deleting a dead entity is a no-op; values are checked with
   `codec.encode_value` against the property's dtype, `tag` / `multi_tags` tags must be alive
   in the property's tag list; mode changes, dtype changes other than `tag` ↔ `multi_tags` and
   tag list changes are refused. `tag` ↔ `multi_tags` is implemented: the commit logs op 3 on
   each moved cell and op 1 on its new form (several tags → the highest id), and the resolver
   only resolves a value row when its table matches the property's kind.
4. No-op payload: the transaction is rolled back (no commit row, no sequence). Same for an undo
   / redo that flips nothing.
5. Tests in `test/layout3/test_layout3_writer.py` (+ `test_layout3_undo.py`): the ports of
   `test_data_db.py` / `test_undo_redo.py`, deletes and undeletes, tombstones, sequences,
   groups, ids, type checks, `tag` ↔ `multi_tags`, randomized sessions checked against
   `replay`. Then the full old suite against 696/699. Timing: 100k-value commit and undo.

**Result.** No existing code changed outside `layout3/`. New files:

- `panoptic/core/databases/layout3/writer.py`, `resolver.py`, `replay.py`; `table_ids.py` gains
  `OP_CREATE` / `OP_UPDATE` / `OP_DELETE` (and the `id` comment is settled).
- `test/layout3/layout3_harness.py` (shared `Db` harness), `test_layout3_writer.py`,
  `test_layout3_undo.py` (114 cases).

*API* (`writer.py`):

- `Writer(conn)` on a connection from `open_data_db`.
- `commit(source, author, changes, group_id=None) -> Commit | None`. `changes` is a list of
  `Row(table_id, id, fields)` (create / partial update of 20–23), `Delete(table_id, id)`
  (undoable delete of 20–23) and `Value(property_id, row_id, value)` (`row_id` = instance or
  image id by the property's mode; `None` deletes; `multi_tags` takes the cell's whole tag set).
  A new row takes a negative placeholder id; the other writes of the commit may use it
  (`tag_list_id`, `property_group_id`, `list_id`, `parents`, `Value.property_id`, tag ids in
  values) and `Commit.new_ids` maps `(table_id, placeholder) → id`. A new row may also use an id
  reserved with `reserve_ids`. `group_id` joins the group of an existing active commit (named by
  any member; an ungrouped head gets `group_id = its id`). Errors: `WriteError` (unknown or dead
  entity, bad field, bad id, refused change) and `codec.ValueTypeError` (rule 9), both before
  anything is written.
- `undo(author)`, `redo(author)`, `set_commit_active(commit_id, active) -> list[Commit]`: the
  commits flipped (the whole group), empty when nothing flips. `author` None is its own stack.
- `reserve_ids(table, n) -> range` (rule 4, for `/allocate/*`), `take_ids(cur, table, n)` (the
  same inside an open transaction), `stacks(conn, author) -> (undo ids, redo ids)`.
- `Writer.last_counts`: what the last resolution pass wrote (`upserts`, `deletes`,
  `tombstones`, `owned_deletes`).
- `resolver.Resolver(cur, seq)`: `add_commits`, `add_keys`, `run()`; `fold`; `replay.replay(conn,
  active=None)` and `replay.result_rows(conn)` (the full-log check, for step 6 too).

*Log semantics decided* (01 §3 "fields set"):

1. A value set is op 1 with the native value, a value delete op 3; `multi_tags` rows op 1 / op 3.
   Values never use op 2: a set asserts the cell, so u2's later set survives the undo of u1's
   older create (with op 2 the undo of the create would empty the cell by causal existence).
2. Schema entities: op 1 carries the non-NULL fields given and resets every other field to NULL;
   op 2 carries only the fields that differ from the alive row (partial diff: undoing a colour
   change keeps another author's later rename); op 3 carries nothing. `id` is not in `changes`
   for 20–23 (confirmed, step 2 open point 3).
3. **`tags.parents` is logged whole**, a JSON array, last writer wins like every other field.
   01 says "every column but `sequence`" with the column's value; one format for all fields
   keeps `changes` readable with `json_extract` and gives the plugin API (rule 10) one thing to
   write; the state stays a pure function of the enabled set, so out-of-order undo is well
   defined. What is lost from v2's OR-set: undoing an older parents change that a newer one
   shadows changes nothing (as for a name or a colour). v2's OR-set did not protect concurrent
   edits either, since it diffed against the db, not against what the client saw.
   `test_parents_are_an_or_set` is ported with the new expectation.

*Writer rules decided*:

- A no-op payload (and an undo / redo / flip that flips nothing) rolls its transaction back:
  no commit row, no sequence, no ids taken.
- A new row's id: a placeholder, mapped to ids taken from `sqlite_sequence` inside the commit
  (the counter AUTOINCREMENT uses), or an explicit id that must be reserved (≤ `seq`) and never
  logged. A write to a dead entity with history is refused (undo brings it back; v2 re-created
  it). Deleting a dead or unknown entity is a no-op.
- Rule 9: values through `codec.encode_value`; `tag` / `multi_tags` tags must be alive and in the
  property's tag list (after the commit's own schema writes); schema fields have type checks;
  references (`tag_list_id`, `property_group_id`, `list_id`) must name an alive row. Refused:
  mode changes, dtype changes other than `tag` ↔ `multi_tags`, changing a set `tag_list_id` or a
  tag's set `list_id`, values in the commit that changes the property's dtype, box values.
- `tag` ↔ `multi_tags` is implemented: the commit logs op 3 on each cell of the old form and
  op 1 on its new form (several tags → the highest id, D16), and the resolver keeps a value row
  only when its table matches the property's kind (dtype and mode). So out-of-order undo of a
  conversion drops the rows of the other kind and brings back the old ones, each with its own
  tombstone (the property has none).
- Resolution: owners first (23, 21, 20, 22, then 1, 2, 4, 5). A value / tag row needs its
  property alive and of its table's kind; a `tag` cell also its tag alive (else empty, no
  fallback); a `multi_tags` row its tag alive; a tag its list alive. A deleted row gets a
  tombstone unless an owner of the *stored* row is dead (a `tag` cell moving from alive tag A to
  dead tag B gets one: B's tombstone does not cover a row holding A). An owner that dies takes its
  rows in bulk, no tombstones; one that comes back (or changes kind) adds its owned keys from
  `entity_log`: a property's `table_id = ? AND k1 = ?` ranges, a tag's `k3 = ? AND k3 > 0` plus
  `table_id = ? AND k1 = ? AND value = ?` per `tag` property of its list, a list's tags by
  `json_extract(changes, '$.list_id')` on the 22 range. All queries checked with `EXPLAIN QUERY
  PLAN`; the fold and stored-row joins use `CROSS JOIN` so the pending keys drive (without it
  SQLite scanned the table's whole log range: a one-cell commit took 22 ms on a 300k-row log,
  < 1 ms after).

*Tests* (run 2026-12-09): `test/layout3/` 344 passed (230 of step 2 + 114 new). Full suite,
same command as step 1: **813 cases, 810 passed, 3 failed**, the three known failures of step 1
(`test_07_images`, the two vendored migrator checkbox tests). New tests cover: the ports of
`test_data_db.py` (logged entities) and `test_undo_redo.py` (all but compaction, the v1
`redoable` migration and the routes: step 4 / gone / step 5); log row formats; deletes and
undeletes of properties, tags (`multi_tags` and `tag` cells, instance and image), tag lists and
groups, with their tombstones; dead-owner cases; `tag` ↔ `multi_tags`; groups and `undoable = 0`;
one sequence per write and none for a no-op or a refused write; ids, reservations and the missing
`sqlite_sequence` row; type checks; 25 randomized histories (writes of every kind, groups, undo,
redo and timeline flips by three authors, result tables compared with `replay` after every step,
sequence checked per step) and 20 randomized stack sessions against a model. A scratch stress run
of 400 more randomized histories and 100 more stack sessions found nothing.

*Timing* (Python 3.13, SQLite 3.50.4, M4 Pro, scratch db, one `Writer`):

| write | rows | time |
|---|---:|---:|
| commit 100k number values, new cells | 100k | 440 ms |
| commit 100k number values, overwrite | 100k | 665 ms |
| undo of it | 100k | 330 ms |
| redo of it | 100k | 375 ms |
| commit 100k `multi_tags` cells of 2 tags | 200k | 1.03 s |
| undo of it (200k deletes + tombstones) | 200k | 525 ms |
| delete of the 100k-value property | 1 + 100k owned | 20 ms |
| undo of that delete | 100k | 285 ms |
| delete of a tag in 67k rows / its undo | 67k | 48 / 182 ms |
| one-cell commit | 1 | < 1 ms |

*Deviations from 01 and from v2, with reasons*

1. `tags.parents` last writer wins (v2: OR-set); see above.
2. `reserve_ids` takes a sequence like every write (rule 1 read literally); it stamps no row.
3. 01 §4 says a `tag` ↔ `multi_tags` change "moves its rows"; here the move is logged per cell
   (op 3 + op 1) so undo and replay give the same rows. The cost scales with the property's cells.
4. A property delete does not delete its tag list (v2 cascaded to its tags). Under 01 a property
   does not own its list; the adapter deletes both in one commit if it wants v2's behaviour (D15).
5. Writes to dead entities, mode changes, other dtype changes and tag list moves are refused
   (v2 accepted them silently).
6. `json_each` / `json_extract` are used (JSON is built into SQLite since 3.38; 01 already relies
   on `json_extract`, and the 3.37 minimum of 01 §1 is met by every common build with JSON1).

*Open points for step 4*

1. Extend `resolver.RESOLVE_ORDER`, `_ALIVE`, `_OWNER_DEAD`, `_CASCADES`, `PROPERTY_ROW_TABLES`
   and `replay` for 6–8 and 10–14: instances (an instance whose creation is undone must make its
   values resolve to nothing: add instance / image owners to the value rules), boxes (two owners),
   files, folders, sources. `_Batch` refuses box-mode values and `Row` for tables other than 20–23
   until then.
2. Compaction (rule 11) must fold with the same rules: `fold`, the kind rule (a value row whose
   table does not match its property's kind is dead), dead owners.
3. Permanent deletes stay out (Q1). `undoable = 0` is honoured: never flipped, a group with one
   such commit never flips.
4. Rule 10 (plugin commits): applying a plugin commit inserted with `active = 0, redoable = 0` is
   `set_commit_active(id, True)`; the plugin step needs a writer entry for the log-only flush.

*Points for step 5 (adapter)*: `undo` / `redo` return lists; `Commit.timestamp` is ms; the
front's negative ids map to placeholders; `/allocate/*` → `reserve_ids`; `tag` cells are one id
(the list shape and the highest-id rule for a multi-id write are the adapter's); a property
delete that should take its list sends both deletes.

### Step 4

Run after step 5. Extends step 3's writer, resolver and replay; the permanent deletes and the
compaction get their own modules.

**Sub-plan.**

1. Decisions (recorded in the result with reasons):
   - **`files.created_at` is logged** (a field of entity 11's `changes`, set once at creation):
     an undone then redone file delete restores it. `size`, `mtime`, `status`, the `*_scan_id`
     columns stay observed state: the resolver never writes them on an existing row, and a row
     it (re)inserts gets "unknown" (`size` 0, `mtime` 0, `status` 0, scan ids NULL) until the
     next scan or an observed write.
   - **Box `region` in `changes`** as 40 hex digits (JSON has no bytes); the resolver turns it
     into the 20-byte BLOB. The writer computes it from the image hash and the coordinates on
     every coordinate write; `region` given by a caller is refused.
   - **Naming under D21.** A root folder is `name = ''`, its path is the source's `root_url`.
     Local: `root_url` = the imported root's absolute path, folders by name below it. IIIF:
     `root_url` = the entry URL imported (the manifest or collection URL), the entry node is the
     root folder, each sub-node a folder named by its label (made unique among siblings with
     ` (2)`, ` (3)` …), and a file `name` is the full image URL, as in v2 (`files_location`
     holds, the reader already serves a URL name as the path).
   - **Structural references.** `files.folder_id`, `folders.parent` / `source_id` must name
     alive rows after every commit, undo and redo: a flip that would leave a file in a dead
     folder (or a folder under a dead parent or source), or break a unique index
     (`files_location`, `folders_location`, `folders_root`, `instances.key`), is refused with
     `ConflictError` and writes nothing. `instances.file_id` is a hint and may point at a dead
     file (undo brings it back); `instances.image_id` / `file_id` naming a permanently deleted
     row resolve to NULL. Moving a file or folder to another source is refused (a source's
     rows are then findable from its folders, for its permanent delete).
   - **Instance key** `str(id)` when the creating write gives none (D8), set by the writer.
   - **Plugin commits (rule 10):** nothing beyond `group_id` (D4). A small `CommitGroup`
     helper chains the commits of one plugin call or one import into one group.
2. Writer (`writer.py`): `Row` / `Delete` for 8 and 10–13, a new `Image(id, hash, size)` write
   (not logged: an existing hash maps the placeholder to its id), `Value` on box properties and
   on placeholder rows; per-table field checks and references; folder delete per row (subfolders
   and files, 01 §8); `Delete` of instances and sources refused in a commit (permanent).
   Observed fields (`size`, `mtime`, `status`, scan ids) may ride on a file / folder `Row`; they
   are written after resolution, without log. `observe(...)`, `start_scan` / `finish_scan`,
   `replace_pending_changes`: observed state with a sequence and no commit.
3. Resolver: order `23 21 20 22 13 12 11 10 8 1 2 6 4 5 7`; owners of values: instance (1, 4),
   image (2, 5), box (6, 7); a box needs its box set and its image; instance references
   adjusted; cascades for instances and boxes (per property of the mode, `k2 IN` the ids, 01
   §3) and box sets; upserts of 10–13 keep observed columns (`ON CONFLICT DO UPDATE`), deletes
   before upserts; the structural check at the end of a pass. `replay.py` extended to every
   logged table.
4. `permanent.py`, the one module step 9 swaps: `delete_instances`, `delete_file_sources`,
   `purge_images` (rule 8: rows and owned rows, one tombstone per deleted owner, log rows keyed
   by them dropped, `undoable = 0` on their commits and groups). `Writer.delete_instances`,
   `delete_file_sources`, `purge_images` wrap them, and `Writer.remove_files` is D24: one
   transaction, one sequence: the undoable commit deleting files and folders, then the
   permanent delete of the instances of those files; returns the commit, the instance ids and
   the image ids left with no instance.
5. `compaction.py` (rule 11): horizon lowered below crossing groups and the caller's open
   commits; freeze; fold per table in owner order, in short batches, from a temp key table;
   end; `resume(conn)` at open from `baseline.pending`. Same fold and dead-owner rules as the
   resolver, evaluated at H from the log.
6. Adapter (`adapter_writes.py`): structural payloads routed (D5, D8, D21): `add_structural`,
   the structural parts of `UpsertCommit` / `DeleteCommit`, `delete_instances` / `delete_files`
   / `delete_folders` / `delete_file_sources`, `empty_instances`; `allocate` for structural
   tables. A tombstone floor helper for several fronts (policy left to step 7).
7. Tests (`test/layout3/test_layout3_structure.py`, `test_layout3_compaction.py`, harness
   updates): every new entity through commit, undo, redo; owned rows; dead owners for boxes;
   folder delete and undo; permanent deletes and `undoable = 0` on groups; D24; compaction
   (group horizon, crash mid-fold then resume, idempotence, dead entities dropped, owner
   order); the randomized replay test extended to structure and boxes. Full suite vs 899/902.
   Timings: 100k files + instances import as one group, its undo, compaction of 100k commits.

**Result.** (run 2026-12-09) Changes stay inside `layout3/`, its tests and the harness. New files:

- `panoptic/core/databases/layout3/errors.py`: `WriteError` and `ConflictError(WriteError)`.
- `permanent.py`: the permanent deletes, the module step 9 swaps.
- `compaction.py`: rule 11.
- `test/layout3/test_layout3_structure.py` (37 cases), `test_layout3_compaction.py` (14),
  `test_layout3_adapter_structure.py` (7).

Changed:

- `writer.py`, `resolver.py`, `replay.py` and `adapter_writes.py`: extended, same step 3 API.
- `table_ids.py`: FILES fields gain `created_at`; new `OBSERVED_DEFAULTS`.
- `reader.py`: gains `TombstoneFloor`.
- Harness `add_structure`: now goes through the writer.
- Four step 2/3/5 test expectations updated: the schema fields, `Row(10, …)` is now valid, the
  harness creates instances 1..8 and images 1..8, and the structural upsert is no longer refused.

*API* (`writer.py`, in addition to step 3):

- `commit(...)` changes now also take:
  - `Row` for 13 file sources, 12 folders, 11 files, 10 instances and 8 boxes;
  - `Image(id<0, hash, size=0)`: not logged; a known hash maps the placeholder to the existing
    id;
  - `Delete` of 8, 11 and 12: a folder delete expands per row to its subfolders and files;
  - `Value` on box properties and on placeholder row ids.

  A file or folder `Row` may also carry observed fields (`size`, `mtime`, `status`, scan ids).
  They are written after resolution, without log. The writer refuses:
  - deletes of 10 and 13 in a commit (they are permanent);
  - a caller-given box `region`;
  - changing `folders.source_id`, `boxes.image_id` or a box's property;
  - a file moved to another source, or a folder whose parent is in another source;
  - a value whose owner row is not alive.

  It sets these defaults: instance `key = str(id)` (D8); `files.created_at = now`; the box region
  computed from the image hash and the coordinates on every write.
- `add_images([(hash, size)]) -> {hash: id}`.
- Observed state, each with a sequence and no commit:
  - `observe(files={id: {...}}, folders=…) -> seq | None`;
  - `start_scan(source_id, mode, folder_id=None, …) -> id`, `finish_scan(scan_id, …)`;
  - `replace_pending_changes(scan_id, scope_file_ids, changes)`;
  - `decide_pending_change(id, decision)`.
- Permanent deletes, each in its own transaction with one sequence:
  - `delete_instances(ids) -> alive ids`;
  - `delete_file_sources(ids) -> {'sources', 'folders', 'files'}`;
  - `purge_images(ids)`, which refuses an image a file or instance still uses.

  They follow rule 8: log rows keyed by the deleted rows are dropped, one tombstone per deleted
  owner, and `undoable = 0` on the affected commits and their groups.
- `remove_files(folder_ids=(), file_ids=(), source, author) -> RemoveResult(commit, files,
  folders, instances, orphan_images)`: D24. One write does both parts: an undoable commit
  deleting the files and folders, then the permanent delete of their instances. Image values
  stay.
- `CommitGroup(writer, source, author).commit(changes)` chains the commits of one call or one
  import into one group (D4, D5).
- `ConflictError` (a `WriteError`) is raised by a commit, undo or redo when the change would:
  - leave a file in a dead folder;
  - leave a folder under a dead parent or source, or in another source than its parent;
  - leave a file pointing at a missing image;
  - break `files_location`, `folders_location`, `folders_root` or `instances.key`.

  Nothing is written. The `IntegrityError` of a unique index is turned into a ConflictError the
  same way.

*Compaction* (`compaction.py`):

- `compact(conn, horizon, open_commits=(), batch_size=5000) -> H | None` runs these steps:
  1. `effective_horizon` lowers H below a group crossing it and below the caller's open commits.
  2. `freeze(conn, H)` writes `baseline.pending = H` and sets `undoable = 0` on commits ≤ H.
  3. `fold_batches(...)` folds in owner order (`FOLD_ORDER`), each entity's rows ≤ H becoming one
     commit-0 op 1 row with every logged field. An entity dead at H, or under an owner dead at
     H, loses all its rows ≤ H. Each batch is its own transaction.
  4. `end(conn)` deletes the commits ≤ H and writes `baseline = H, pending = NULL`. It refuses to
     end while log rows remain in range.
- `resume(conn)` finishes a pending compaction at open.
- `baseline(conn)` returns `(H, pending)`.
- Folding twice gives the same log.

*Adapter* (`adapter_writes.py`):

- `ApiWriter.add_structural(file_sources, folders, files, instances, keys=None,
  source='import', author=None, group_id=None)`.
- The structural parts of `UpsertCommit` / `DeleteCommit` are written in the same commit.
- Deletes, each returning `{'orphan_sha1s', 'orphan_file_ids': []}`:
  - `delete(empty_instances)` calls `delete_instances` and returns `reload: True`;
  - `delete_instances`;
  - `delete_files` / `delete_folders`, both D24;
  - `delete_file_sources`, permanent; it also deletes the instances of the source's files, in
    the same transaction (today's behaviour).
- `allocate` covers `file_sources`, `folders`, `files` and `instances`.
- D21 naming:
  - a root folder gets `name = ''`, and the source's `root_url` comes from the root folder's
    path;
  - a second root in one source is refused;
  - sibling names are made unique with ` (2)`, ` (3)` …;
  - a file adds an `Image` placeholder, converts `created_at` / `mtime` to ms, and writes width,
    height and format as image system values.
- `StructuralWriteError` remains only for instances in a `/commit/upsert` body, as before.
- `reader.TombstoneFloor`: `caught_up(client, seq)`, `forget(client)`, `floor()` and
  `drop(conn)`. The policy of when to call it is step 7's.

*Tests.*

- `test_layout3_structure.py` covers:
  - import, undo and redo of every structural entity, and updates undone one by one;
  - the reference checks and conflicts;
  - observed state kept across undo and redo, and the scans API;
  - images, and placeholder hashes mapping to existing ids;
  - CommitGroup;
  - the per-row folder delete and its undo;
  - boxes: region recomputed on move and resize, box values, a box delete, a box set delete
    writing one tombstone, dead owners;
  - permanent deletes (instances, sources, purge), with `undoable = 0` on whole groups;
  - D24;
  - a randomized structural session checked against `replay`, 20 seeds. It hits conflicts,
    refusals, undos, redos and flips.
- `test_layout3_compaction.py` covers:
  - the fold, with the state and the history above H kept;
  - the horizon lowered for a group and for open commits;
  - freeze;
  - a crash mid-fold, then resume giving the same log and commits as an uninterrupted
    compaction;
  - idempotence;
  - dead owners at H against a delete above H;
  - 8 random histories compacted at a random H, then the same undos, redos and flips on both
    copies, giving equal result tables.
- `test_layout3_adapter_structure.py` covers:
  - D21 naming, the second root refused, IIIF names and unique labels;
  - an upsert with structure;
  - the deletes keeping today's returns;
  - the instances refusal;
  - TombstoneFloor.
- `test/layout3/`: **491 passed**.
- Full suite (`test`, `panoptic/core/task/tests`, `panoptic/migration/tests`): **960 cases, 957
  passed**. The 3 failures are the known ones from the 899/902 baseline: `test_07_images` and
  the two vendored migrator checkbox tests. The extra cases are 902 + 58 new.

*Timings* (Python 3.13, M4 Pro, file DB, WAL):

| operation | time |
|---|---:|
| import 100k files + instances + images, one commit | 2.93 s |
| same, in commits of 25k chained in one group | 2.84 s |
| undo of the import group | 0.57 s |
| redo of the import group | 1.17–1.20 s |
| 100k values on the imported instances, one commit | 0.50 s |
| D24 `remove_files` of the root folder (100k files, instances, values) | 1.37 s |
| compaction at 90% of a 100k-commit history (309,448 log rows → 49,813; 10,001 commits left) | 0.52 s |

*Deviations from 01, with reasons:*

1. **`files.created_at` is logged.** An undone, then redone, file delete must restore it.
   `size`, `mtime`, `status` and the scan ids stay observed. A row the resolver re-inserts gets
   "unknown" for them (0 / NULL) until the next scan.
2. **The box `region` is in `changes` as 40 hex digits**, because JSON has no bytes. The
   resolver writes the BLOB.
3. **Sources and folders as owners.** A flip that would leave dangling structure, or break a
   unique index, is refused with `ConflictError` instead of resolving the children as dead
   owners. A cascade over the files' log would need JSON scans of `folder_id`, and silently
   hiding files under an undone folder is worse than refusing.
4. **`instances.file_id` may point at an undoably deleted file.** It is a hint, and undo brings
   the file back. 04 says "re-pointed or NULL": the caller can add `Row` updates in the same
   commit. A reference to a row deleted for good (file or image) resolves to NULL, in the
   resolver and in replay.
5. **Moving a file, or a folder, to another source is refused.** A source's rows must stay
   findable from its folders for its permanent delete.
6. **D24's commit stays undoable, but its undo restores only the files and folders.** The
   instances are gone for good. The import commits that created those instances get
   `undoable = 0` (rule 8).
7. **A commit holding only images or observed state writes no commit row** and returns None.
   The images and observed state get a sequence.
8. **Freeze, fold and end take no sequence.** They change no resolved state.
9. **Values need an alive owner row at write time.** The writer checks this; the resolver
   still skips dead owners on flips.
10. **`purge_images` refuses an image still used by a file or instance.** Delete those first.
11. **The `scans` / `pending_changes` rows of a deleted source are left.** They are empty under
    D6, and they are not logged.
12. **The adapter's `delete_file_sources` also deletes the instances of the source's files**,
    to keep today's behaviour.
13. **A second root in one source is refused** (D21).
14. **Rule 10 adds nothing beyond `group_id`** and the `CommitGroup` helper. Open plugin
    commits are the `open_commits` parameter of `compact`.

*Open points:*

- **Step 6 (migration).** Write the structure through the writer, or as commit-0 op 1 rows with
  the same `changes` shape: `created_at` in files, hex `region` in boxes, root folders named
  `''`, D21 sources. `replay` checks both. Box regions must be recomputed with
  `codec.region_key`.
- **Step 7 (wiring):**
  - route the UI deletes to `remove_files` / `delete_*`, and the media GC to `orphan_sha1s`;
  - `import_folder_tree`: one source per root, dedupe by (parent, name);
  - IIIF folders named by label, with suffixes;
  - call `compaction.resume` at open, and choose when to compact (horizon, open plugin
    commits);
  - the `TombstoneFloor` policy;
  - show `ConflictError` from undo and redo to the user;
  - one `CommitGroup` per plugin call;
  - pass the image size to `Image` / `add_images`;
  - decide whether the default local source can be deleted for good.
- **Step 9:** replace `permanent.py` with undoable deletes (D23). D24 then becomes one
  undoable unit, and the `undoable = 0` locking goes away.

### Step 5

Run before step 4 (Q1 still open): structural rows (10–14) have no writer yet, so the tests
insert them with plain SQL by the §3 DDL, and every structural write or permanent delete is
refused by the adapter with a clear error.

**Sub-plan.**

1. `layout3/reader.py`, layout level, native values, no v2 shapes:
   - `Reader(conn)`; `snapshot()` (re-entrant `read_transaction`: one snapshot, yields
     `sequence.id`), `sequence()`.
   - `load_column(pid) -> Column(property_id, dtype, mode, ids, values, skipped)`: one range
     read of the property's table (`*_values` or `*_tag_values` by dtype, the property's mode);
     scalar values native and type-checked per dtype in SQL (`typeof`), a stored value of the
     wrong type is skipped and counted (note 05 §3.2); `tag` → one tag id per row, `multi_tags`
     → a list of tag ids per row (rows come in key order, so grouping is one pass).
   - `instance_images()` (one scan of `instances`), `image_hashes(ids)`, `image_ids(hexes)`.
   - schema reads `properties()`, `property_groups()`, `tags()` (parents decoded),
     `tag_lists()`; structure `file_sources()` (JSON decoded), `folders()` with `path` computed
     from `root_url` + names down from the root (D21), `files()`, `instances()`.
   - `changes_since(S) -> Changes` in one snapshot (readers rule 1, `sequence.id` read in the
     same transaction): tombstones `> S` first, ordered by sequence (rule 2), then value and tag
     rows `> S`, the current full tag set of every `multi_tags` cell touched (rows or
     tombstones), structural rows `> S`, and the small tables (schema 20–23, `file_sources`,
     `scans`, `pending_changes`) whole when one of their rows or tombstones is newer (rule 3).
     `tags_of_lists(ids)` from `entity_log` (a dead list's tags leave no tombstone of their own).
   - `drop_tombstones(conn, below=None)` (rule 4): all at open, else `sequence < below`; one
     short write transaction, no sequence (not a data change).
2. `layout3/adapter.py`, today's API shapes (D2, D10, D11, D16) on top of the reader:
   - `Adapter(conn)` with one equivalent per `DataReader` method the app uses (inventory §3,
     step 5), returning the same v2 structs (`core/databases/data/models.py`: they are the API /
     plugin shapes, D4) so the routes keep their code: hex sha1, ISO dates (D10), `tag` cells
     as `[id]`, API modes `'id'` / `'sha1'` (system properties keep their v2 mode from
     `SYSTEM_PROPERTY_MAP`), `list_id` = the owning property's id, `tag_list_id` = the
     property's own id for user properties (as v2 shows it), files with width / height /
     format from image system values, `created_at` as today's naive local datetime.
   - Route payload builders where the route used raw SQL or the shape is subtle: `init_state`,
     `delta_result` (the `/delta` StreamResult, rules (a)–(d) of inventory §1 rebuilt from
     tombstones and owner tombstones, deletes before sets), `instances_base_lines`,
     `column_lines` (`/instances/column`, without v2's tombstone and dangling-tag bugs),
     `instance_values`, `history`, `commits`, `commit_info` (timestamps as naive local ISO
     with 6 decimals, D11).
   - `get_delta` also returns the v2 `raw` dict (structs with `operation = -1` for deletes) so
     the route's split keeps working unchanged.
3. `layout3/adapter_writes.py`, the write side: `ApiWriter(conn)` translating the route
   payloads (`/commit/upsert`, `/commit/delete`) and the v2 structs (`DataCommit`,
   `UpsertCommit`, `DeleteCommit`) into step 3 `Row` / `Value` / `Delete`: front negative ids →
   placeholders, sha1 → image id, a `tag` cell of several ids keeps the highest (new tags
   count as above every existing id, in payload order), a new tag property gets its tag list
   in the same commit, a property delete also deletes its tag list (v2 deleted the list's
   tags), `/allocate/*` → `reserve_ids`, undo / redo / timeline returning today's commit dict.
   File mode (D7), structural writes and instance deletes (step 4) refused with a clear error.
   `''` / `false`: decided after checking v2 storage and the front (recorded in the result).
4. Additive change to step 3's writer, documented in the result: system property dtypes
   (`id`, `sha1`, `folder`) are accepted on property rows (a value write to them is refused),
   so system properties can live in L3 `properties` with their `system_key`.
5. Tests in `test/layout3/`: reader on hand-built dbs (columns per dtype and mode, wrong-type
   cells, structure and paths, changes since, tombstone cleanup, the snapshot rule with a
   second connection committing in the middle of `changes_since`); adapter shapes against the
   step 1 fixtures (`full`, `compacted`, `import`, `empty`) rebuilt as layout 3 state by a
   test-only builder (writer for schema and values, SQL for structure; not a migration: no
   history); value equality with `instance_values` of `expected.json` where layout 3 keeps the
   value; write round trips through the adapter. Then the full suite against 810/813. Timing:
   1M-value column load through the reader vs `get_full_column` on an equivalent v2 db.

**Result.** (run 2026-12-09)

*API summary*

- `layout3/reader.py` (layout level, native values):
  - `Reader(conn)`: `snapshot()` (re-entrant, yields the sequence read in the same
    transaction), `sequence()`.
  - Schema: `properties()`, `property(pid)`, `property_groups()`, `tag_lists()`, `tags()`
    (parents decoded), `tags_of_lists(ids)`.
  - Columns: `load_column(pid, rows=None) -> Column(property_id, dtype, mode, ids, values,
    skipped)`. One range read; the stored type is checked in SQL; `tag` → one id per row,
    `multi_tags` → a list per row. Raises `ReaderError` for a dead property, a system dtype,
    or a dtype with no value table.
  - Structure: `instance_images(ids=None)` (in instance id order), `image_hashes(ids)`,
    `image_ids(hexes)`, `file_sources()`, `folders(sources)` with `path` = root_url + names
    (D21; None for a missing source or parent, or a cycle), `files()`, `instances()`.
  - `changes_since(S) -> Changes`, all in one snapshot:
    - tombstones `> S`, in sequence order;
    - value and tag rows `> S`;
    - `tag_cells`: the current tag set of every touched `multi_tags` / `tag` cell (a whole
      range read past 2000 cells);
    - images, instances, files and folders `> S`;
    - `small`: the small tables, whole, only when one of their rows or tombstones changed.
  - `drop_tombstones(conn, below=None)`: one short write, takes no sequence, refused inside a
    transaction.
- `layout3/adapter.py`: `Adapter(conn)`, one method for every `DataReader` method the app
  uses. Today's v2 structs and shapes:
  - hex sha1, dates `…sssZ`, a `tag` cell as `[id]`, API modes `'id'` / `'sha1'` (system
    properties show their v2 mode);
  - `list_id` = the owning property's id, `tag_list_id` = the property's own id (user
    properties);
  - files carry width / height / format from the image system values; `created_at` is a naive
    local datetime;
  - the `operation` filter: 0 / 1 keep every alive row, -1 keeps none.

  Route payload builders: `init_state`, `delta_result` (`/delta`, rules (a)–(d)), `get_delta`
  (the raw v2 dict, deletes as `operation = -1`), `instances_base_lines`, `column_lines`,
  `instance_values`, `commits`, `history`, `commit_info`; commit timestamps as naive local ISO
  with 6 decimals (D11). `FileModeError` for file mode (D7).
- `layout3/adapter_writes.py`: `ApiWriter(conn)`:
  - `upsert(payload)` and `delete(payload)` for `/commit/upsert` and `/commit/delete`; they
    return today's responses with the real ids;
  - `apply_commit` / `apply_upsert_commit` / `apply_delete_commit` for the v2 structs;
  - `allocate(table, n)` → `reserve_ids`;
  - `undo` / `redo` / `set_commit_active` → a v2 `Commit` or None.

  Translation rules:
  - negative ids → placeholders, valid across one commit;
  - sha1 → image id (unknown → refused);
  - a `tag` cell given several ids keeps the highest; new tags rank above existing ones, the
    last created highest;
  - a new tag property gets its own list in the same commit;
  - a property delete also deletes its list when no other alive property uses it;
  - system properties keep their layout 3 mode, whatever mode is sent.

  Refused before anything is written:
  - file mode and file values (D7);
  - values of the computed system properties;
  - a value sent in the wrong mode;
  - structural writes and `empty_instances` (`StructuralWriteError`, step 4).
- `''` and `false` are **stored as values**, and `None` deletes. Reasons:
  - 05 §3.2 says they are not "no value";
  - v2 stored them;
  - the front's own inputs already send null / undefined to clear a cell;
  - the migration keeps them.

*Additive changes to earlier steps*

- `writer.py`: adds `SYSTEM_DTYPES = {'id', 'sha1', 'folder'}`. It is accepted on property
  rows, and a value write to such a property is refused. This lets system properties live in
  `properties` with their `system_key`.
- `test/layout3/layout3_harness.py` gains `SHA`, `add_structure` (structure by SQL),
  `make_api` and `set_values`.

*Files*

- `panoptic/core/databases/layout3/reader.py`, `adapter.py`, `adapter_writes.py`.
- `test/layout3/test_layout3_reader.py` (18 tests), `test_layout3_adapter.py` (25),
  `test_layout3_adapter_writes.py` (14), `test_layout3_adapter_fixtures.py` (8 × 4 fixtures).
- `test/layout3/l3_fixture_builder.py` is test-only. It builds a layout 3 db holding the same
  *state* as a step 1 fixture: schema and values through the writer, structure by SQL. It is
  not a migration, and `converted` is left out (its hashes are not sha1s).

*Tests*

- `test/layout3/`: **433 passed** (344 before + 89 new).
- The full suite, same command as step 1: **902 cases, 899 passed, 3 failed**. The three
  failures are the known ones (`test_07_images` and the two vendored migrator checkbox tests).
  The case count is the JUnit `testcase` count; the suite's `tests="1666"` counts subtests.
- Covered:
  - the snapshot rule, with a second connection committing during `changes_since`;
  - delete-then-set, and tombstone cleanup;
  - the delta rules: scalar delete → `empty_*` unfiltered; deleted then set again → an
    upsert; tag cells sent whole, null when emptied; a dead property's values not sent;
    property delete → `empty_tags` of its list; undo re-sends the cells;
  - commit timestamps and history counts;
  - v2's column read bugs (undone values, dangling tags) not copied;
  - the write round trips listed above;
  - against `full`, `compacted`, `import` and `empty`: `/instances/values`, every
    `/instances/column`, `init_state`, the positional `/property` and `/tags` rows,
    `/instances/base`, folder counts and tag counts equal what v2 served. The only
    differences are the intended ones, listed in the test's docstring. Commits, history and
    `/delta` after deletes are compared on shape.

*Timing*: 1M instances, with one value or cell each. Both dbs were filled by SQL;
best of 3, M4 Pro. Script: `$SCRATCH/step5/timing.py`. Sizes: v2 438 MB, layout 3 276 MB.

| column | v2 `get_full_column` | `Reader.load_column` | `Adapter.get_full_column` |
|---|---:|---:|---:|
| number, instance mode | 0.66 s | 0.26 s | 0.26 s |
| date, image mode, expanded to instances | 1.17 s | 0.25 s | 0.59 s |
| `multi_tags`, instance mode (1.5M tag rows) | 1.07 s | 0.41 s | 0.44 s |

The adapter's date cost is the `…sssZ` formatting, done once per distinct date in a column.
With all 1M dates distinct, it is about +0.9 s.

*Deviations*

1. History: commits with `undoable = 0` are not shown (no undo can flip them).
2. A file's `created_at` of 0 (unknown) is served as None (v2 had NULL).
3. Width, height and format are stored image values. An unknown one is no value, where v2
   served None from the file.
4. File-mode tags count as instance tags in `/tag_counts`. A deleted tag is not counted (v2
   counted it).
5. IIIF file names that are URLs are used as-is for the path. The root folder name is
   `basename(root_url)` for local sources and the source name for the others.
6. `/delta` `max_sequence` is the snapshot's sequence: it moves past a window with nothing to
   send.
7. `get_file_values` returns `[]` and `/delta` never sends `file_values` (D7).
8. `tags.parents` is served as stored: a deleted parent stays listed, as in v2.
9. Column values are always JSON text (v2 sent numbers raw); the front parses both.
10. Bad sha1 text raises `codec.ValueTypeError`, a `ValueError` like `WriteError`.

*Open points*

- Step 4:
  - the structural writer (sources, folders, files, instances) and the permanent deletes (Q1),
    which `ApiWriter` refuses until then;
  - how a root folder and an IIIF folder are named (`''`, `root_url`), and what `files.name`
    holds for IIIF;
  - the tombstone cleanup policy with several fronts (`drop_tombstones(below=)` takes the
    lowest sequence every client has seen).
- Step 6 (migration):
  - v2 keeps a property's reference to a deleted group (fixture `full`, property 35); the
    writer refuses it, so the migration must drop it;
  - v2 alive null cells → no value (D16);
  - the D21 split of a local source with several roots;
  - `created_at` local → UTC ms;
  - mistyped values are left out.
- Step 7 (wiring):
  - `Project` and the routes call `Adapter` / `ApiWriter` instead of `DataReader` /
    `DataWriter`;
  - plugins get `ApiWriter.allocate`;
  - `core/databases/data/models.py` must survive step 8, since the adapter returns those
    structs;
  - the system properties are written with their v2 dtype and `system_key`.

### Step 6

**Sub-plan.**

1. Modules (in `layout3/`, plain SQL on the source, no import of `core/databases/data/*`):
   - `migrate_source.py`: detect the source (`layout3`, `v2`, `v1`, `old`, `empty`) and read
     it into one `Source` model: commits (timestamps → UTC ms), the v2 log rows (entity type,
     decoded key, commit, op 1 / 0 / -1, changes), the structural tables, the v2 result tables
     (for the check). v1 = v2 without `commits.redoable` (taken as 1, like v2's own 1→2
     migration). The old per-entity layout becomes the same model with genesis rows only
     (commit 0) built from its alive result rows, as `conversion.py` read them: so the three
     sources share one rewrite and the chain no longer needs the old `DataWriter`.
   - `migrate_build.py`: `Source` → layout 3, written into a fresh file made by
     `schema.open_data_db`: commits (ids kept, `undoable` 1, `group_id` only for real groups),
     baseline row 0, `baseline.horizon` = first remaining commit − 1; structure as commit-0
     op 1 rows (D21 sources, folders by name under a root named '', files with `created_at`,
     instances with `key = str(id)`) and images (D9, size from disk when readable, D18); the
     rewritten log per entity (values native, `{"value": null}` → op 3, op 0 → 2, -1 → 3,
     `tags.parents` folded to whole lists, mono `tag` junction rows → one value row per cell and
     commit by v2's winner rule, `multi_tags` rows → 4 / 5, file values copied to the file's
     instances (D7), one tag list per tag property with id = property id mirroring the
     property's creates and deletes (D15), D22 conversions, dead-group references → null);
     then one resolver pass over every key (`Resolver.add_commits` of all commits) under one
     sequence, and `sqlite_sequence` for every AUTOINCREMENT table (max of the ids in the new
     log and tables, the v2 tables and the `project.db` id registry, read only).
   - `migrate.py`: `needs_migration(folder)`, `migrate_project(folder) -> MigrationReport`,
     `migrate_file(src, dst)` (the core, for tests), the report (JSON next to the backup), the
     safety steps: backup `data.db.backup-<ts>` with the SQLite backup API, build as
     `data.db.migrating`, verify, checkpoint the old file's WAL away, `os.replace`. Not wired
     into `conversion.py` or the app (step 7).
   - Verification inside `migrate_file`: (a) `replay(conn) == result_rows(conn)`; (b) the
     state check: every alive v2 result-table value (instance, image, file → instances, tags,
     schema rows, structure counts) equals the layout 3 result tables after the same
     conversions; a mismatch fails the migration and leaves the old file.
2. History approximations (recorded in the result): parents and mono cells are computed per
   commit from the commits active at migration time plus the commit itself.
3. Tests `test/layout3/test_layout3_migrate*.py`: every fixture through `migrate_file` and
   `migrate_project` (backup, report, swap, crash safety by fault injection); adapter reads vs
   `expected.json` (D20) with the intended differences listed; undo / redo per author on `full`
   against frozen v2 outcomes (`full/undo_redo.json`, made once with the old layer by
   `test/data/layout3/make_undo_expectations.py`); v1 (derived from a fixture by dropping
   `redoable`); old layout (`test/data/old_layout_data_db.sql`); the legacy chain (vendored
   migrator on a legacy fixture, then `migrate_project`).
4. Real projects: fresh scratch copies (data.db + project.db; media.db is not read), timing,
   counts, verification, report highlights, sizes.

**Result.** (run 2026-12-09) No existing code changed outside `layout3/`; `conversion.py`, the
vendored migrator and the app are untouched (step 7 wires the hook in).

*API summary* (`panoptic/core/databases/layout3/migrate.py`)

- `needs_migration(folder) -> bool`: True for a v2, v1 or old per-entity-log `data.db`; False
  for no `data.db`, an empty one (new project) or a layout 3 one.
- `migrate_project(folder, *, stat_files=True) -> MigrationReport`: in place, safely (below).
  Raises `MigrationError` (or `SourceError`) with the old `data.db` untouched. The caller
  makes sure the project is not loaded.
- `migrate_file(src, dst, *, project_db=None, stat_files=True) -> MigrationReport`: the
  migration from one file into a new one, with its checks (tests and tools).
- `MigrationReport`: `source`, `source_kind`, `source_version`, `started_at`, `seconds`,
  `backup`, `counts_before` / `counts_after` (rows per table), `size_before` / `size_after`
  (bytes, WAL included), `changes` (every change the migration made, by kind, with the ids:
  properties made instance / text, values converted per property and source type, null cells,
  dead group references, split sources, renamed folders, dropped or merged files, rows
  dropped and why, …), `notes`, `verification` (resolver counts, replay, state check).
  Written as JSON next to the backup.

*Files*

- `layout3/migrate_source.py` (336 lines): `detect(path) -> (kind, version)`, `read_source`
  into one `Source` model for v2, v1 and old files (plain SQL, read-only, no import of the old
  data layer). v1 = v2 without `commits.redoable` (taken as 1). The old per-entity layout is
  read directly: its alive result rows become commit-0 rows as `conversion.py` read them, so
  the old `DataWriter` rebuild is no longer needed in the chain.
- `layout3/migrate_build.py` (946 lines): `Builder` (the rewrite, documented in its module
  docstring), `convert` / `text_form` (D22), `valid_sha1`, `MigrationReport`.
- `layout3/migrate_check.py`: `check_replay` (a), `check_state` (b, below).
- `layout3/migrate.py`: the entry points above; its docstring documents the end-to-end chain.
- `test/layout3/test_layout3_migrate.py` (40 tests), `test/layout3/test_layout3_migrate_project.py`
  (52 tests), `test/data/layout3/make_undo_expectations.py` and its frozen output
  `test/data/layout3/v2/full/undo_redo.json` (v2 undo / redo per author on `full`, made once
  with the old layer).

*Safety.* `migrate_project`: backup `data.db.backup-<ts>` with the SQLite backup API (WAL
content included, journal mode DELETE); build `data.db.migrating` from the backup; checks;
report `data.db.migration-<ts>.json`; the old file leaves WAL mode (`PRAGMA journal_mode =
DELETE`: folds its WAL in, removes `-wal` / `-shm`, content unchanged; it fails when another
connection has the file open, so a project still open elsewhere is refused); one `os.replace`.
Any failure removes the temp file, the backup and the report and re-raises; a killed process
leaves the old file (plus a stale `data.db.migrating`, removed by the next attempt).
project.db and media.db are not written (D3). D14: project.db's `id_registry` is read
(read-only) so that `sqlite_sequence` starts above every id it handed out; after the switch
(step 7) the app must allocate data ids from data.db only and stop using those counters.

*Verification* (built into `migrate_file`; a failure aborts the migration):

- (a) `replay(conn) == result_rows(conn)` per table.
- (b) `check_state`: the v2 **result tables** (what the v2 reader served) against the layout 3
  result tables after the migration's own decisions: groups, properties (dtype, mode, name,
  access, system key, group, tag list), tags (list, value, color, parents), instance → image
  hash, folder count, every value (instance, sha1 → image, file → instances, multi tag rows,
  mono cells, image system values), only alive tags. It reads the result tables, not the
  log, so it checks the log rewrite and the resolution from the other side. The tests also
  compare the adapter's API reads with `expected.json` (D20).
- (c) the tests replay v2's undo / redo per author (alice, bob, authorless) on migrated `full`
  and compare `/instances/values` after every step with the frozen v2 outcome.

*Tests.* `test/layout3`: 585 passed (493 before + 92). Full suite (`test`,
`panoptic/core/task/tests`, `panoptic/migration/tests`): 1054 test ids, 3 failures, the known
ones (`test_07_images`, the two vendored migrator checkbox tests). Covered: all five fixtures
through `migrate_file` (checks, report entries, adapter reads per D20, undo / redo per author);
`migrate_project` (backup equal to the original, report, swap, project.db byte-identical,
refusal of a layout 3 file); fault injection in the check and in `os.replace` (old file
byte-identical, nothing left), a stale `data.db.migrating`; a v2 file with a non-empty WAL
next to it (its content migrated, no `-wal` left); a file another connection holds (refused);
`needs_migration` cases; v1 (same result tables as its v2 origin); old layout (same result
tables as the migrated `converted` fixture, which conversion.py made from the same file); the
legacy chain on all 11 vendored migrator fixtures (P0 … v7c: run_pipeline, then
migrate_project, 0 differences); conversions and timestamps.

*Real projects* (fresh scratch copies of data.db + project.db; local sources stat'ed on disk;
each run: 0 state differences, replay equal; afterwards undo all + redo all per author ends on
the start state, replay equal after each pass):

| project | source | time | data.db before → after | log rows v2 → L3 | values L3 | highlights of the report |
|---|---|---|---|---|---|---|
| mountains | v2 | 0.47 s | 8.7 MB → 4.5 MB | 18 635 → 36 321 | 25 743 image values, 16 tag rows | 8 581 mono cells; 4 233 integral floats → int (props 12–14); 2 915 files stat'ed; 38 undo/redo flips ok |
| montagnes | v2 | 0.38 s | 5.3 MB → 4.0 MB | 10 059 → 28 142 | 17 168 / 21 | 1 source split in 2 (D21, root 3113 → source 72); 5 667 mono cells; 4 null cells → no value; 2 733 floats → int |
| groups | v2 (genesis only) | 0.01 s | 291 KB → 500 KB | 215 → 459 | 310 / 4 | 60 system-property values dropped (width/height/format come from the files); 27 mono cells |
| v15 | v1 | 0.01 s | 266 KB → 582 KB | 15 → 734 | 429 / 1 | dead group reference dropped (property 10); commit 7 (undone, v1 has no `redoable`) is redoable |
| tmp | old | <0.01 s | 270 KB → 475 KB | – → 2 | 0 | one sha1 value on a non-sha1 hash dropped |
| deletions | old | 0.01 s | 770 KB → 500 KB | – → 533 | 180 / 180 | tag list made for a non-tag property's list id (10) |
| nullable | old | 0.02 s | 557 KB → 754 KB | – → 2 124 | 1 267 | 1 null cell → no value |
| types | old | 0.01 s | 786 KB → 532 KB | – → 734 | 390 / 2 | tag lists for 5 non-tag list ids |

Sizes grow for small files (structure is now logged, D12) and shrink for the large ones (v2
kept JSON keys and changes per row). The first real runs found one bug: v2's result columns
are NUMERIC, so a logged `2549.0` was served as `2549`; `convert` now turns an integral float
into an int (reported under `values_converted`).

*Deviations and approximations*

- Tag lists are all created in the baseline and never deleted, even when their property's
  creation is in history: undoing that creation must not orphan the tags.
- A property's dtype and mode are pinned to the final ones for its whole history (layout 3
  cannot change them); a history value the final dtype refuses (D22 decided on current values
  only) becomes op 3 there, reported (`history_values_unconvertible_made_no_value`).
- History approximations: `tags.parents` (an OR-set of deltas in v2) and the mono cell
  election are folded per commit from the commits active at migration time plus the commit
  itself; redoing an undone commit gives that state, not v2's live merge.
- Cascade rows of v2 deletes (values of a deleted property or tag) are kept as logged rows;
  the history entry counts (`tags` / `values`) therefore differ from v2's (D5).
- Structure has no history (commit 0); files without a folder or with a non-sha1 hash are
  dropped, files at the same location are merged (instances remapped), all reported. The
  `converted` fixture's hashes ("A", "B") are not sha1s, so it loses its files and images.
- `/property` and `/tag` rows of a compacted v2 file named the commit id of a folded commit;
  in layout 3 that history is in the baseline (commit 0).
- Timestamps are UTC ms (v2: local µs); D17: a real `group_id` is undone in one step (v2 took
  one per commit).
- v1 files have no `redoable`: every undone commit is taken as redoable (v15: commit 7).

*Open points for step 7*

- Wire `needs_migration` / `migrate_project` where a project is checked before it loads
  (replacing `conversion.py`'s rebuild) and after `run_pipeline` in the legacy flow; show the
  report's path (and the backup) to the user; decide what to do on `MigrationError` (keep the
  project closed, show the error).
- Stop using project.db's id counters for data entities (D14).
- Memory: the builder holds one entity's log in memory at a time but the structure, the
  commits and the check's maps whole; fine for the real projects (≤ 36 k log rows, < 0.5 s),
  untested on millions of rows.
- `stat_files` stats every local file (2 915 files: part of the 0.4 s); on a slow or missing
  disk the sizes stay unknown (D18), which is allowed.

### Step 7

**Sub-plan** (progress checklist; `[x]` = done, so an interrupted run can resume).

Decisions taken before coding (each recorded again in the result):

- Connections: `Project._data_reader()` / `_data_writer()` stay context managers, now yielding an
  `Adapter` / `ApiWriter` on a fresh `open_data_db(path, create=False)` connection, closed on
  exit (same open-per-call pattern as v2; one Adapter per thread, as the adapter requires).
- Migration at open: `Project.start()` calls `needs_migration` / `migrate_project` before it
  opens data.db (so every entry point is covered: load, auto-restore, legacy flow, tests); the
  report is kept on the project. `check_project` classifies with `migrate_source.detect`:
  layout 3 / empty / migratable → `ok` (migratable with a `reason` saying it is migrated when
  opened), unknown → `incompatible`. `/convert_project` runs `migrate_project`. A
  `MigrationError` makes the load fail with the error text (HTTP 400, shown by the front's error
  notification); the old file stays (migrate_project's guarantee). Success: logged, and the
  report / backup paths go to the front as the project's `problem` text in the projects state
  (the home-page status line / tooltip; no new UI). Legacy flow: `migrate_project` right after
  `run_pipeline`, recorded as a step of the legacy report (shown in the migration modal).
- New project: `open_data_db` creates layout 3; system properties and the empty default local
  source are written in one `system` commit (keeps commit 1 = system, as v2).
- D14: `Project.allocate_*` for data entities reserve in data.db (`ApiWriter.allocate`); maps,
  vector types and image types stay in project.db.
- Groups: an import (folder / IIIF / CSV) and a plugin action call are one commit group each:
  a small group tracker passes `group_id` (the first commit's id) to every write of the unit;
  `Writer.remove_files` gains `group_id`.
- Undo / redo `ConflictError`: HTTP 409 with the error text (the front's axios interceptor
  shows it as an error notification, like every failed request).
- Tombstones: `drop_tombstones(conn)` at open (all); while running, a per-project
  `TombstoneFloor` fed by `/delta?since=` (the client's `since` is what it has seen), keyed by
  `connection_id`, dropped below the floor at most once a minute from the delta route; a
  client that disconnects is forgotten. Documented in the result.
- Compaction: `compaction.resume` at open; `/compact` → `compaction.compact` (no open plugin
  commits in process, D4).

Checklist:

1. [x] Project core: connections, reads, writes, allocation, system properties, default local
   source, migration + resume + tombstone drop at start, compaction, media GC by
   `orphan_sha1s`, image / vector stats.
2. [x] conversion.py (`check_project`, `convert_project`), panoptic.py (load, convert, state
   message), legacy_migration.py, panoptic_server.py (commit callback, checkpoint), watcher.
3. [x] Routes: db_state*, delta, init_state, instances/*, column, upsert, delete, undo / redo
   (409), history, commits, set_commit_active, compact, merge tags (one commit),
   delete_empty_clones, delete folder / source.
4. [x] File sources: D21 (one local source per root, reuse of an ancestor source, IIIF root),
   import_folder_tree by (parent, name), D18 size / mtime from disk, sync_status in metadata,
   D24 deletes, one group per import, width / height / format as image values.
5. [x] CSV importer (group, ids from data.db, rule 9 failures counted per cell), exporter.
6. [x] Plugin interface on Adapter / ApiWriter, one group per action call, datetime values.
7. [x] Tests: port app-level tests; full suite + contract vs baseline (1054 ids, 3 known
   failures); new tests.
8. [x] Smoke run on a scratch copy of a real project (port ≠ 8000, stop by PID).
9. [x] Result written here.

**Result** (2026-12-09). The app runs data.db layout 3 only. No app code path uses the old data
layer (`core/databases/data/data_reader.py`, `data_writer.py`, `create.py`); only its own tests
(`test_data_db.py`, the `Db` part of `test_undo_redo.py`) and the vendored migrator still do.
The v2 structs of `core/databases/data/models.py` stay as API / plugin shapes (D4).

*Tests* (`test panoptic/migration panoptic/core/task/tests`, JUnit read from XML): **1066 test
ids, 1063 passed, 3 failed**: the 3 known baseline failures only (`test_07_images`, the two
vendored-migrator checkbox tests). Step 6 had 1054 ids; the 12 new ones are
`test/test_layout3_app.py`. Websocket / HTTP contract suite: 14 tests, 13 pass, `test_07_images`
fails as in the baseline (its golden was not touched).

Tests ported (app-level only, old-layer tests left alone): `test_conversion.py` (new check /
convert behaviour, state read through the Adapter), `test_legacy_migration.py` (end to end now
checks the `data_layout3` step, the layout 3 file, backup + report, and reads through Project),
`test_plugin_api.py` (structure written through Project with ids from data.db, 40-hex sha1s,
images added before their values; a cleared value is gone instead of listed as `None`),
`test_plugin_interface.py` (a known 40-hex image), `test_undo_redo.py` route tests (an imported
instance 1, an instance-mode property; `scope=all` also lists the import commit),
`test/layout3/test_layout3_adapter_structure.py` (D24 delete results carry `commit_id`).

New tests (`test/test_layout3_app.py`): new project = layout 3 with one `system` commit; open
migrates a v2 fixture (backup, report, instance count, no second migration); a failed migration
does not open and leaves data.db byte-identical with no leftovers; one local source per root
(D21: default source takes the first root, another root gets a new source, a parent of a source
root gets its own source and leaves the owned subtree, a folder inside a source root reuses it);
an import is one group and files / images carry their size on disk (D18), width / height /
format read back on files; resync removes files gone from disk; IIIF repeated labels (`Vol`,
`Vol (2)`) and an idempotent re-scan; a plugin action call is one group (and writes outside a
call are not grouped); plugin `datetime` / `date` values stored as `…sssZ`; an undo conflict
raises `ConflictError` and the route answers 409; tombstones dropped only below every known
client; CSV import counts a bad date cell as failed and keeps the import one group.

*Contract goldens updated* (27 files, recorded with `--record`, each diff reviewed; `07_atlas`
left as is):

- `root_url` of the import's local source is now the imported folder (D21), was `null`:
  `06_file_sources`, `06_init_state`, `08_init_state_after_commits`, `13_init_state_reloaded`.
- Commits: an import is now a commit group of its own (D5: folder tree, files, sync status),
  so later commit ids shift by 3 and `scope=all` history lists the import commits:
  `08_commits*`, `08_history*`, `08_undo`, `08_redo`, `08_property_arrays` / `08_tags_arrays` /
  `11_import_tags` (their `commit_id` column).
- Sequences: layout 3 takes a sequence per write transaction, id reservations included
  (`/allocate`, the allocations of `/commit/upsert`), so relative sequences grow faster
  (`<seq:+N>` in the `08_delta_*`, `08_db_state_stream_with_values`, init states) and a new
  project starts at 1 (`04_init_state_empty`, was 2: one `system` write instead of two).
  Sequences are opaque to the front.
- v2 read bugs not copied (inventory §2): a cleared value was served as a value `"null"`; now
  it is a delete in the delta (`08_delta_after_deletes`) and absent from the stream
  (`08_db_state_stream_with_values`).
- `/instances/column` of an image-mode number property: values are JSON strings like every
  other column (v2 passed the raw SQLite number through), `max_instance_value` counts the
  expanded instance cells (3, v2 counted 2 image rows) (`08_column_score`). The front
  `JSON.parse`s both forms the same way.
- History tag counts (display only): deleting a tag no longer writes log rows for its cells,
  merge writes the new tag sets once (`08_history_final`: 1 → 0 and 2 → 1).
- CSV export key `path`: the full file path (folder path + name); v2 wrote the bare file name
  (`11_export_csv`). Image copy on export uses the same full path (it looked for the bare
  name on disk in v2, so it copied nothing for imported folders).

*Smoke run* (`<scratch>/step7/smoke/smoke.py`, fresh scratch copy of the real v2 project
`step6/real/mountains_ozkacm1j`, 2915 instances, 3112 folders, 1594 tags; backend on port
53087, stopped by its PID's process group, return code -15): `/import_project` loaded it and
migrated at open (0.48 s; backup + report next to data.db, the project's `problem` text names
both; backup row counts equal the original's); init_state, db_state_slim, instances/base, 12
columns, instances/values all 200; new properties + a text value + a tag value written,
`db_update` broadcast by the watcher, delta carries both values; undo / redo / "Nothing to redo"
(400) / history; import of a 2-image folder made a second local source with its root as
root_url, one commit group of 4 commits, sync_status file count 2; property delete, then undo
brings it back; `/compact` to the newest commit (history empty after); db_state_stream after
compaction; CSV export; close + reload: no second migration, `problem` empty. No error or
traceback in the server log.

*Files changed*: `core/project/project.py`, `core/project/conversion.py` (rewritten on
`layout3.migrate`), new `core/project/write_group.py`, `core/panoptic/panoptic.py`,
`core/panoptic/legacy_migration.py`, `core/server/panoptic_server.py`,
`core/watcher/db_watcher.py`, `routes/project_routes.py`, `core/file_source/base.py`,
`local_reader.py`, `processing.py`, `core/task/import_source_task.py`,
`core/importer/importer.py`, `core/exporter.py`, `core/plugin/plugin_interface.py`,
`core/plugin/action_registry.py`; layout 3: `writer.py` (`remove_files(group_id=)`),
`adapter_writes.py` (`commit_id` in delete results, `group_id` on `delete_files` /
`delete_folders`, `sizes=` on `apply_commit` / `apply_upsert_commit`, plugin dates),
`adapter.py` (empty `root_url` read as `None`; system properties left out of value listings,
delta and history counts). Tests and goldens as listed above.

*Decisions as implemented* (the list above, with what changed while coding):

- Write groups (`write_group.py`): `write_group()` opens a unit on the thread; `Project._write`
  and the plugin interface join it (`group.take(first commit)`; a unit whose first commit was
  undone meanwhile restarts with a new group, on the writer's `group_id …` refusal). The
  folder / IIIF import task runs its whole import in one unit (exit before
  `_trigger_import_complete`); the CSV import passes an explicit `WriteGroup` (its generator
  yields between commits); `ActionRegistry.call` wraps the action, and a task the plugin queues
  during the call joins the call's group (`joined()`); merge tags = two commits in one group
  (not one DataCommit: same undo unit with less risk).
- D21 local sources: `Project.local_source_for(root)`: a source whose root is the folder or an
  ancestor is reused (the folders in between are added), else the empty default source, else a
  new source (`name` = folder name, `root_url` = folder). A parent of an existing source root
  gets its own source; the owned subtree is skipped. IIIF: one source per entry URL
  (`root_url` = the URL the user gave, as before).
- `import_folder_tree` matches the scan tree by (parent, name) from the source's root folder:
  paths are computed in layout 3. Repeated sibling names take `name`, `name (2)` … in scan
  order (the writer's `unique_name`). Only the scan's first root node is placed (one root per
  source).
- D18: `process_bytes` returns `size` (bytes of the original); `write_batch` passes
  `sizes={file_id: bytes}`; the file row gets it as observed `size`, a new image row too.
  `mtime` = `created_at` = the file's mtime, as v2.
- Tombstones: all dropped at open; while running, `/delta?since=S` (the client applied up to
  S), `/init_state`, `/db_state_stream` and `/db_state_slim` (the sequence served) feed a
  per-project `TombstoneFloor` keyed by `connection_id` (the front sends it on every request);
  at most once a minute (`TOMBSTONE_DROP_INTERVAL`) the tombstones below every known client's
  floor are dropped; a connection that fully disconnects is forgotten. A client that comes
  back after its floor was dropped reloads (it reconnects through `load_project`).
- Value listings (`get_sha1_values`, the stream, the delta) leave out the image system values
  (width / height / format): v2 had them as file columns, never as value rows (D2); files keep
  showing them, `/instances/column/{width}` still serves them.
- Refused writes in routes: `ConflictError` → 409, other `WriteError` → 400, both with the
  writer's text (the front's interceptor shows any failed request as an error notification).
- The success channel of an open-time migration is the project's `problem` field of the
  projects state (home page tooltip of the project) plus the log; a failure is the load's
  HTTP 400 text ("cannot be opened: its data could not be migrated … not changed").

*Deviations*: none from 01 or the decisions; the notes above record choices the decisions left
open (merge tags as a group instead of one commit; system values out of the value listings;
CSV date cells checked per cell).

*User-visible behaviour changes*:

- Old projects open directly (migrated at open, a few seconds at most for the real projects
  tried); the home page shows the backup / report paths in the project's tooltip after that;
  the "convert" button no longer appears (status `outdated` is no longer returned).
- Each imported folder root is its own local source (the folder panel lists one "local
  source" per root); importing a folder inside an imported one adds to that source.
- Imports, CSV imports and plugin action calls are each one entry in the commit timeline
  (authorless, so not on a user's Ctrl+Z stack; `scope=all` history shows them).
- Undo / redo / commit toggles that would break the structure answer with an error
  notification (409) instead of applying.
- CSV import: a cell its property type refuses (e.g. a date not in ISO form) is counted as
  failed instead of being stored as raw text.
- CSV export key `path` gives full paths; export with images now copies the files.
- Deleting a folder / files is an undoable commit (their instances go for good, D24).

*Open points*:

- 7b: `panoptic_plugin_sdk` still targets the v2 shapes; plugins that open data.db directly
  (the deprecated `_media_db` / `_project_db` aliases are media / project only) are unaffected.
  Plugin writes made by tasks queued outside an action call are not grouped.
- 8: delete `core/databases/data/{data_reader,data_writer,create}.py`, `entity_schema` users,
  `test_data_db.py` and the `Db` part of `test_undo_redo.py`; `make_v2_fixtures.py` builds its
  fixtures through `Project`, which now writes layout 3, so it can no longer regenerate the
  frozen v2 fixtures (keep them frozen, or pin the generator to the old code before deleting
  it). No viewer exporter source exists in this branch (`panoptic/viewer/` holds only stale
  `__pycache__`), so nothing was ported there.
- 9: instance deletes, file-source deletes and image purges stay permanent (`permanent.py`);
  `/commit/delete` with `empty_instances` and `/file_source` still answer `reload`.
- Sequences now advance on id reservations too; harmless (an extra empty delta), but a
  reservation could skip taking a sequence if that ever matters.
- The tag CSV import allocates tag ids one by one (one data.db transaction each): slow for
  very large tag files.


### Step 7b

**Sub-plan** (progress checklist; `[x]` = done).

Findings before coding:

- `panoptic_plugin_sdk` is a standalone package (deps `websockets`, `pydantic`; its models are
  dataclasses "so the SDK does not depend on msgspec or on the `panoptic` package"), meant to
  run in each plugin's own venv (09 §2) against a backend speaking its WebSocket JSON-RPC
  protocol. No backend in this repo speaks that protocol (the Python backend runs plugins
  in process, D4); its only backend today is `panoptic_plugin.testing.MockBackend`.
- v2 everywhere in `panoptic_plugin/db`: `ddl.py` (v2 DDL), `schema.py` (v2 tables, JSON
  `entity_log` keys, `operation`, sha1 keys, ISO timestamps), `reader.py` (raw v2 SQL, file
  values, `operation` filters), `writer.py` (a port of the v2 `DataWriter`: result tables,
  sequence, JSON log, ids from project.db `id_registry`), `project.py` (direct writes when
  offline or `direct_data_writes`, `ids.allocate` from project.db), `testing.py`
  (`create_project` / `add_images` write v2 tables, `MockBackend` applies `commit` RPCs with
  the v2 writer). Tests: 11 in `tests/test_db.py`, green on v2 (backend venv +
  `PYTHONPATH=pytestlib:sdklib:.`, `websockets` installed to `<scratch>/step7b/sdklib`).

Decisions:

1. **Standalone, with a vendored copy of the layout 3 core.** The SDK cannot import
   `panoptic`. `panoptic_plugin/db/layout3/` holds byte copies of the backend's `errors`,
   `table_ids`, `codec`, `schema`, `resolver`, `permanent`, `writer`, `reader` (imports
   rewritten to relative ones) made by `tools/sync_layout3.py`; a test fails when a copy
   drifts from the backend. Reads, rule 9 checks, id reservation, the log format and the
   resolver are then the backend's own code, not a second implementation.
2. **Reads** keep the SDK's v2 shapes (hex sha1, modes `id` / `sha1`, ISO dates, `tag` cells as
   lists, tag `list_id` = owning property, files with width / height / format), mirroring the
   backend adapter. `snapshot()` gives one read transaction; multi-statement reads use it.
   v2 / other versions are refused with an error that says to open the project in Panoptic.
3. **Writes follow 09 §5.3 / 01 §7 rule 10.** A *write unit* (an action call, a hook, a task
   run, or one `commit()` outside any unit) is one commit with `source = 'plugin:<name>'` and
   the call's user as author. The commit is opened inactive (`active = 0`, `redoable = 0`);
   the SDK buffers the unit's writes (ids reserved in data.db by rule 4 when written, D14),
   flushes the `entity_log` rows in one transaction without sequence at the end, and the
   commit is applied like a redo. Connected, the backend opens and applies (commit id in the
   action context; `commit.open` / `commit.close` RPCs for units outside a call); offline the
   SDK does it with the vendored writer. The backend writer gets the missing entry points
   (step 3 open point 4): `open_plugin_commit`, `flush_plugin_commit`, `apply_plugin_commit`,
   `drop_plugin_commit`.
4. **Step 7 open point (tasks outside a call).** Backend: a plugin task queued outside an action
   call runs in its own write group (small change in `PluginProjectInterface.add_task`). SDK: a
   task run is one write unit.

Checklist:

1. [x] Backend writer: plugin commit entry points + tests; `add_task` group + test.
2. [x] Vendored layout 3 core + sync tool + drift test.
3. [x] SDK reads on layout 3 (v2 shapes), snapshot, v2 refusal.
4. [x] SDK writes: translation of `DataCommit`, write units, rule 10 flush / apply, ids from
   data.db; runtime / tasks / hooks as units; protocol additions; MockBackend.
5. [x] `testing.create_project` / `add_images` on layout 3; tests ported and new tests
   (refusal, units, ids, rule 10, snapshot, runtime, cross-implementation with the backend).
6. [x] SDK suite green; backend full suite at the step 7 baseline.
7. [x] Result written here.

**Result** (2026-12-09). `panoptic_plugin_sdk` reads and writes data.db layout 3 only; a v2
project is refused. Its data.db code is the backend's own (vendored copies), its writes follow
rule 10.

*Tests*: SDK suite (`tests`, backend venv) **22 passed** (11 ported in `test_db.py`, 11 new in
`test_layout3.py`). Backend full suite (`test panoptic/migration panoptic/core/task/tests`, JUnit
read from XML): **1070 test ids, 1067 passed, 3 failed**, the 3 known baseline failures only
(`test_07_images`, the two vendored-migrator checkbox tests); the 4 new ids are the plugin commit
writer tests (3) and the task-outside-a-call group test (1).

*What was done*:

- Backend writer (`layout3/writer.py`): `open_plugin_commit(source, author)` (inactive commit,
  `active = 0`, `redoable = 0`, no sequence), `flush_plugin_commit(id, changes)` (the `_Batch`
  log rows under that commit, one transaction, no sequence, no value table; rule 9 / reference
  checks as `commit`; one flush per commit; images / observed state refused),
  `apply_plugin_commit(id, group_id=None)` (like a redo: `active = 1`, `redoable = 1`, the
  author's redo branch cleared, group join, resolution, one sequence; a commit with no log
  row is dropped and None returned), `drop_plugin_commit(id)`; helper `_plain_transaction`.
  Tests in `test/layout3/test_layout3_writer.py` (3).
- Backend `adapter_writes.py`: the v2 `DataCommit` loop of `ApiWriter.apply_commit` moved to
  `_Translation.data_commit(data)` so several DataCommits can feed one translation (the SDK's
  write unit); a property created earlier in the same translation is updated, not re-created
  with default dtype / mode. Backend behaviour unchanged.
- Step 7 open point: `PluginProjectInterface.add_task` runs a task queued outside an action
  call in its own `write_group()` (inside a call it still joins the call's group). Test
  `test_plugin_task_outside_a_call_is_one_group` in `test/test_layout3_app.py`.
- Vendored core: `panoptic_plugin/db/layout3/` = copies of `errors`, `table_ids`, `codec`,
  `schema`, `resolver`, `permanent`, `writer`, `reader`, **`adapter`, `adapter_writes`**, made by
  `tools/sync_layout3.py` (imports rewritten to relative ones and to `_compat.py`, which gives
  the SDK models as the v2 structs, `SYSTEM_PROPERTY_MAP`, a json-based `orjson.dumps` and
  refusing stubs for the route stream models). `--check` is the drift test
  (`test_vendored_layout3_matches_the_backend`).
- Reads (`db/reader.py`): every data.db read goes through the vendored `Adapter` (v2 shapes);
  `snapshot()` shares one read transaction for a thread's reads; `get_file_values()` is
  always empty (D7); v2 `state=-1` (tombstones) returns `[]`. Connections (`db/connection.py`):
  `connect_data` opens with `open_data_db(create=False)`, read-only + `query_only`, 30 s busy
  timeout; a v2 file raises `ProjectVersionError` ("... made by an older Panoptic version
  (data.db v2). Open the project in Panoptic first ..."), also at `ProjectData()` creation.
  `pool.data_writer()` hands out the bare writer connection; `pool.write('data')` is refused.
- Writes (`project.py`): `ProjectData.write_unit(author, group_id)` (thread-local, nested
  blocks share the outer unit) and `WriteUnit`: placeholders get ids reserved in data.db at
  once (`ApiWriter.allocate`, rule 4, D14), each DataCommit is fed to one `_Translation`, the
  commit is opened at the unit's first write (`commit.open` RPC when connected, else
  `Writer.open_plugin_commit`), the log flushed by the SDK when the block ends, then applied
  (`commit.close` RPC, or `apply_plugin_commit` + `db.changed` with `direct_data_writes`, or
  locally offline); an exception drops the commit (`commit.close {drop: true}` /
  `drop_plugin_commit`). `property`, `find_property`, `get_tags(id=)` answer from the unit's
  buffer (09 §5.3). `commit()` outside a unit is a unit of its own. `allocate_ids` for
  properties / tags / property_groups reserves in data.db (no RPC); vector types and maps
  still use project.db / `ids.allocate`. Removed: the v2 `DataWriter` and resolver port
  (`db/writer.py`), the v2 data tables of `db/schema.py` and `db/ddl.py`.
- Runtime: a sync action call is one unit (author = `context.user_id`), each hook too;
  `TaskRunner.unit_scope` (set by the runtime to `project.write_unit`) makes each task run
  one unit.
- `testing.py`: `create_project` makes data.db with `open_data_db` plus the backend's
  `system` commit (system properties, empty default local source); `add_images` writes one
  `import` commit via `ApiWriter.add_structural`, ids reserved in data.db, one source per root
  folder (D21), sha1s must be 40-hex. `MockBackend` answers `commit.open` / `commit.close`
  (opens, applies or drops with the vendored writer) instead of `commit`.
- Tests: `tests/conftest.py` (40-hex sha1s), `ref_helper.py` on layout 3 (`Project`,
  `ApiWriter`, `Adapter`), `test_db.py` ported (file mode refused, no tombstones served,
  `pool.write('data')` refused), new `test_layout3.py`: v2 refusal, drift, new project shape,
  one unit = one commit with buffered reads and the inactive commit visible during the unit,
  flush takes no sequence / apply one, failed unit and rule 9 refusal write nothing, a unit
  is undone as one, ids from data.db (project.db registry untouched), snapshot isolation,
  runtime through MockBackend (action = one commit with the user as author, task run = one
  commit, failing action dropped), backend-made project read / written by the SDK and back.

*API changes for plugin authors*:

- Only layout 3 projects: `ProjectData` raises `ProjectVersionError` on an older project
  (open it in Panoptic first). New exports: `ProjectVersionError`, `WriteUnit`.
- Inside an action call, hook or task, `commit()` / `set_values()` / `add_property()` ...
  return `CommitResult(pending=True, commit=None)` with the real ids; the whole call becomes
  one commit when it returns, and nothing is written if it raises. A value refused by its
  property (rule 9) fails the call at its end. Plain `commit()` outside a unit behaves as before
  (applied commit or None). `ProjectData.write_unit()` opens a unit by hand.
- Inside a unit, reads other than `property` / `find_property` / `get_or_create_property` /
  `get_tags(id=...)` do not show the unit's writes (09 §5.3).
- File-mode properties are refused (`add_property(..., mode='file')` → ValueError); file
  values are never returned. `get_*(state=-1)` returns `[]`.
- Image sha1s are 40-hex (testing helpers included). `sequence()` keeps its v2 meaning (next
  sequence). Commits are listed with the backend adapter's shape (timestamps naive local).
- Protocol: `commit` RPC replaced by `commit.open {author} → {commit_id}` and `commit.close
  {commit_id, group_id} → {commit, sequence}` / `{commit_id, drop: true}`; data.db ids are
  no longer asked with `ids.allocate`.

*Deviations*:

- Decision 1: `adapter` and `adapter_writes` are vendored too (with `_compat.py`), instead of
  a second v2-shape translation in the SDK: less code, and reads / write translation are the
  backend's exactly.
- Decision 3 / rule 10 "the backend inserts the commit when the call starts": the commit is
  opened at the unit's **first write** (by the plugin, through `commit.open` when connected),
  not at call start, so a call that writes nothing costs nothing; a user edit made between
  the call's start and its first write loses to the plugin's value for the same cell. No commit
  id is passed in the action context.
- `commits.source` stays the plugin name, as the in-process backend writes it, not
  `plugin:<name>` (09 §5.3).
- Async actions (`async def`) are not units: each of their commits is a unit of its own (the
  thread-local unit cannot follow an event loop).
- Rule 9 errors surface when the unit ends, not at the `commit()` call (the writer checks at
  flush). Translation errors (unknown property, file mode, a tag of a non-tag property) still
  raise at the call.
- `drop_plugin_commit` / `apply_plugin_commit` recognise an open commit by `active = 0,
  redoable = 0`, which an undone commit whose redo branch was cleared also has: callers must
  only pass ids they opened.

*Open points*:

- 8: no backend speaks the WebSocket protocol; the Rust (or Python) backend must implement
  `commit.open` / `commit.close` (apply with `apply_plugin_commit`, drop on failure, and drop
  the open commits of a plugin that dies) and `ids.allocate` for vector types / maps only.
  `technical_docs/rust_port/PLUGIN_PROTOCOL.md` / `PORTING.md` still describe the `commit`
  RPC (not updated here).
- 8: compaction must lower its horizon below open plugin commits (rule 11); `compaction.py`
  does not look for them yet (none exist in process, D4).
- 8: commits of plugin units are not grouped with tasks the action queued (each task run is its
  own commit); a `group_id` could chain them as the in-process backend does.
- 9: async action units; opening the commit at call start if the late-open window matters;
  undo / redo of an open commit through `set_commit_active` is not refused by the writer.
- The vendored copies must be re-synced (`tools/sync_layout3.py`) after any change to the
  backend's layout 3 modules; the drift test fails until then.



### Step 8

**Sub-plan** (checklist; `[x]` = done).

1. [x] Delete the v2 data layer and its tests; grep and clean every leftover reference.
2. [x] Compaction stops below open plugin commits; `set_commit_active` refuses them; SDK re-sync
   and SDK tests.
3. [x] Full backend suite vs the 7b baseline; SDK suite.
4. [x] End to end in the real front (Playwright) on a fresh scratch copy of `mountains`.
5. [x] Result written here.

**Result** (2026-12-09).

*Deleted* (about 3,980 lines removed, 66 added in the files touched):

- `core/databases/data/create.py`, `data_reader.py`, `data_writer.py`, `resolver.py` and
  `core/databases/sqlite_reader.py` (only `DataReader` used it). Kept: `data/models.py` (API and
  plugin shapes, D4) and `data/system_properties.py` (adapter, routes, exporter).
- `core/databases/entity_schema.py` trimmed to what media.db, project.db and panoptic.db use
  (983 → 425 lines): the v2 log machinery is gone (`trackable` / `sequenced` tables, `_log`
  tables, `get_since`, `get_log`, `get_all_pk`, `get_latest_logs`, `append_log`, `re_compute`,
  `merge_logs`, `PropertyValueSchema`, the `+operation` index trick, and the unused
  `select` / `get_by_pk*` / `get_index` / `get_current` / `delete_by_pk` / `set_to_delete`).
  `OP_CREATE` / `OP_UPDATE` / `OP_DELETE` stay (v2 API shapes). The `s.trackable` loops in
  `media/create.py` / `project/create.py` and `KeyValueSchema.trackable` went with it.
- Tests: `test/test_data_db.py` (17 ids) and the `Db` part of `test/test_undo_redo.py` (54 ids:
  stack semantics, the random-session model, the v1 `redoable` migration); its 4 route tests stay.
  Those semantics are covered on layout 3 by `test/layout3/test_layout3_writer.py`,
  `test_layout3_undo.py` and the migration tests.
- `notes/undo_probe.py` (a probe script of the v2 writer).
- `test/data/layout3/make_v2_fixtures.py` and `make_undo_expectations.py`: **kept, marked
  historical** (first docstring line: "HISTORICAL, DOES NOT RUN"). Chosen over deleting because
  `test/data/layout3/` is not tracked by git yet, so a delete would have lost the only record of
  how the frozen fixtures were made. (They were first deleted by mistake, then restored byte for
  byte from the step 1 / step 6 transcripts: line counts and contents match, plus the new header.)
- Stale docstrings fixed: `layout3/adapter.py`, `migrate.py`, `migrate_source.py`,
  `data/system_properties.py`, `data/models.py`, `exporter.py` (its `Adapter as DataReader`
  alias), `file_source/base.py`, `test_layout3_writer.py`.
- Vendored migrator untouched: it imports nothing deleted (it has its own `genesis.py` and DDL
  copies). Only its advisory `schema/check.py` hashes `data/create.py` and `entity_schema.py`
  of an upstream checkout; with `~/panoptic` resolving to this repo (case-insensitive disk) its
  report will now say "gone upstream" / "changed upstream" (warnings only, never an error).

*Fixes from 7b*:

- `writer.OPEN_PLUGIN_COMMITS`: the open plugin commits that can be told apart without a marker:
  `active = 0, redoable = 0, undoable = 1` and no `entity_log` row. An undone commit always has
  log rows (no-op commits are not written; a permanent delete that drops them sets
  `undoable = 0`), so these are exactly the commits opened and not flushed yet.
- `compaction.effective_horizon` lowers H below those commits as well as below the caller's
  `open_commits`.
- `Writer.set_commit_active` raises `WriteError` (route: 400) for such a commit.
- A flushed but not yet applied plugin commit still looks like an undone commit whose redo was
  cleared; telling them apart needs a marker (a schema or 01 change): left for step 9.
- Tests: `test_open_plugin_commit_is_not_flipped_by_the_timeline` (writer) and
  `test_horizon_is_lowered_below_an_open_plugin_commit` (compaction). SDK re-synced
  (`tools/sync_layout3.py`; `--check` clean).

*Tests*: backend (`test panoptic/migration panoptic/core/task/tests`, JUnit read from XML):
**1001 ids, 3 failed**: the 3 known baseline failures only (`test_07_images`, the two vendored
migrator checkbox tests). 1070 − 71 deleted (17 `test_data_db.py` + 54 `Db` tests of
`test_undo_redo.py`) + 2 new = 1001. SDK suite: **22 passed**.

*End to end* (`<scratch>/step8/`): fresh copy of the v2 project `step6/real/mountains_ozkacm1j`
(2915 instances) in `step8/proj`; backend on 127.0.0.1:8011 with `PANOPTIC_CONFIG=step8/home/
config.toml` (its own `panoptic.db`, a `data_paths` entry for the scratch folder; the config file
wins over `~/.panoptic/panoptic_config.toml`, so the user's project list is not touched); front:
scratch Vite dev server on 5181 (`VITE_API_ROUTE`); Playwright-core 1.65 in `step8/pw` with the
cached chromium headless shell. Every step went through the UI:

- Open: home → *Importer* → folder picker → `proj` → the project migrated at open (backup +
  report next to data.db, `user_version` 3) and the grid shows 2915 images (`02_opened.png`).
- Edit a value: image modal → properties → `mountain_elevation_m` 2628 → 2700 (`05d`, `06`).
- Tag: new tag `e2e-tag` created and added to `theme` (`06_tag_added.png`).
- Undo / redo with Cmd+Z / Cmd+Shift+Z: undo, undo, redo, redo; the history dropdown and the
  modal follow each step (`07_history_after_undo.png`, `07b`, `08`); "all users" history
  (`09_history_all_users.png`).
- Import: *Ajouter une source* → *Dossier local* → `imgs` (3 PNG): 2918 images, a second local
  source with the folder as `root_url`, one commit group of 4 commits (`10d`, `11`).
- Delete a property (`camera_elevation_m`, confirm dialog) then Cmd+Z: gone, then back with its
  values (`13d_after_undo_delete.png`).
- Commit timeline (settings → *Données*): commit 20 off (value back to 2628) and on (2700),
  then *Compacter jusqu'ici* on commit 22: commits ≤ 22 gone, values unchanged, the undone
  property delete still on the redo stack (`14a_commit_timeline.png`, `14c_after_compact.png`).
- Reload after compaction: state as expected (`15_reload_after_compact_detail.png`).

Browser console: no error, warning, page error or failed request in any run. Server log: no
traceback from the project; one `legacy discovery failed` traceback at startup
(`PermissionError` on a folder in `~/Downloads`, sandbox; the legacy scan reads the user's old
project list and is handled) and one `GenerateAtlasTask: No small images` warning after the
3-image import (media.db was not part of the copy). Backend and Vite stopped by PID.

*Bugs found*: none in the front flows; no adapter change was needed.

*Deviations*: none from 01. The open-plugin-commit check is partial (unflushed commits only),
as recorded above.

*Open points for step 9*:

- A marker for open plugin commits (flushed but not applied), so compaction and
  `set_commit_active` can always tell them from undone commits off the redo stack; until then a
  compaction that runs between a plugin's flush and its apply can fold past it.
  `OPEN_PLUGIN_COMMITS` also counts an inactive commit with no log row that some older file might
  hold (none in the real projects checked: every migrated commit has rows); such a commit would
  hold compaction below it.
- Leftover descriptions of the v2 data layer outside code: design notes in `notes/` (`undo.md`,
  `versioning_architecture.md`, `sequence_sync.md`, `inventory/04 …` and others),
  `technical_docs/DATAFLOW.md`, `PluginSimpleGuide.md`, `scripts/gen_dataflow_svg.py`'s diagram
  label; `bench/collection/py/column_load.py` benchmarks the deleted `DataReader` and no longer
  runs (its results stay as recorded). Not rewritten here.
- The SDK's `panoptic_plugin/db/schema.py` keeps a `sequenced` flag no table sets (v2 leftover).
- From step 7 / 7b, still open: undoable instance / file-source deletes and purges (D23),
  `commit.open` / `commit.close` in a backend that speaks the plugin protocol, async action units.

### Step 9

**Sub-plan** (checklist; `[x]` = done).

1. [x] 01 edited (copy of the old text in `<scratch>/step9/01-before.md`): one kind of delete;
   images logged on purge (op 3, `changes` = hash, size); a source delete per row like a folder
   (sources leave the owner table); an image owns its values and boxes, which come back on an
   undone purge; media of a purged image held until compaction folds the purge; rule 8 becomes
   "deletes are commits, compaction is the only erase"; `undoable = 0` only for the baseline and
   commits being folded.
2. [x] Backend: `permanent.py` deleted; `Delete` of instances (10), file sources (13, expanded to
   their folders and files) and images (14, a purge) in a commit; `Writer.remove(...)` = D24 and
   the other structural deletes as one commit that also purges the images left with no file and
   no instance; resolver resolves images (14) from the log; structure check refuses a dead image
   still used, and a file or instance naming a dead image; compaction folds images and reports
   the hashes whose media can go (`on_purged`); Project deletes that media then, not at delete
   time.
3. [x] Routes / front: check whether `reload` answers can go (front handling of restored
   instances).
4. [x] Tests: step 4 / 7 "permanent" tests → undo / redo round trips; replay covers images; SDK
   re-sync, `--check`, SDK tests.
5. [x] Migration checked (no `undoable = 0` or permanent semantics used).
6. [x] Full backend suite vs 1001 / 3; SDK 22.
7. [x] End to end over HTTP on a scratch copy of `mountains`.
8. [x] Optional: `bench/collection/py/column_load.py`, SDK `sequenced` flag.
9. [x] Result written here; status line.

**Result** (2026-12-09).

*Spec 01* (old text in `<scratch>/step9/01-before.md`; targeted edits, the user's own edits kept):

- §3 file settings: "(owned rows, deletes)".
- §3 `commits.undoable` comment: 0 for the baseline and while compaction folds it.
- §3 history table: new row, image (14), `changes` = `hash` (hex), `size`; op 3 for a purge, op 1
  when a scan brings a purged picture back.
- §3 notes: "Not logged" became "Images are logged only when purged" (an image with log rows is
  dead when its last active row is op 3).
- §3 notes, Deletes: one kind of delete, every delete a commit, no erase outside compaction;
  folders and file sources deleted per row (*Delete folder / files* also deletes the instances
  of those files and purges the images left unused, one commit); purges (refused while used,
  hash and size logged, media held until compaction, a re-scan revives the old image id);
  references (a file or instance must point to an alive image, else refused; `file_id` is a
  hint and may point to a deleted or compacted-away file); dead owners; purged images and boxes
  (dead owner; an undone purge finds the boxes in the table 8 log range filtered on `changes`);
  "finding owned rows" no longer mentions permanent drops.
- §3 table ids: images in `entity_log` for purges; owner table: `images` without "(purge only)",
  `file_sources` row removed (sources own nothing); "Whether a delete can be undone is set per
  owner" replaced.
- §7 rule 7: `undoable = 0` only for the baseline and the commits being folded. Rule 8: "Deletes
  are commits", no writer drops log rows or sets `undoable = 0`. Rule 11: compaction is the only
  erase; owners folded first include 10 and 14; new "Images" bullet (alive at H: no row; purged
  at H: a commit-0 op 3 row when rows remain above H, else erased and its `media.db` rows
  deleted after the batch unless another image or log row holds the hash).

*Backend*:

- `layout3/permanent.py` deleted (and its SDK copy; `tools/sync_layout3.py` no longer lists it).
- `table_ids.py`: `LogKind.NONE` → `LogKind.PURGE` (images, fields `hash`, `size`);
  `DeleteKind` removed; `OWNS` without `file_sources`; `Owned.through` removed;
  `LOGGED_TABLE_IDS` = every table.
- `writer.py`: `Delete` of instances (10), file sources (13, expanded to their folders, then
  folders to subfolders and files) and images (14, a purge: op 3 with hex hash and size, refused
  while a file or instance alive after the commit uses it). An `Image` naming a purged image's
  hash revives the newest such image under its old id (op 1, hash, size); `add_images` (no
  commit) does not. `Writer.remove(instances, files, folders, sources, images, purge_orphans=True,
  source, author, group_id) -> RemoveResult` writes one commit, adds the instances of deleted
  files (D24) and purges the images left with no file and no instance. `delete_instances`,
  `delete_file_sources`, `purge_images`, `remove_files` are thin wrappers. `RemoveResult` gains
  `sources`; `orphan_images` = images purged.
- `resolver.py`: images (14) resolved after tags (`_resolve_images`): dead when the last active
  row is op 3; a born image is re-inserted from its log (unique `hash` → `ConflictError`), with
  its values and boxes re-added from the log; a died one deletes its values and boxes (owned, one
  tombstone). Structure check: an alive instance on a purged image, or a purged image still used,
  is a `ConflictError`. `_instance_adjust` NULLs `image_id` only when the image has no row and
  no log row; the `file_id` hint is no longer touched.
- `compaction.py`: images folded first among structure (`_fold_images`); `_AtH.image` = alive at
  H by the log; `compact` / `resume` / `fold_batches` take `on_purged(sha1s)`, called after each
  batch that erased images.
- `replay.py`: replays images from the log too and compares an `images` set.
- `adapter_writes.py`: deletes go through `Writer.remove`; `orphan_sha1s` = purged images' sha1s
  (from the purge rows); `delete` (`empty_instances`) passes the author; `apply_delete_commit`
  sends its structural parts as one `remove` commit.
- `adapter.py`: `get_delta` / `delta_result` carry `empty_instances` (table 10 tombstones in the
  window whose instance is not alive again).
- `project.py`: structural deletes take `source` / `author` and no longer delete media;
  `compact` deletes the media of erased images per batch; open-time `resume` hands erased sha1s
  to `media.db` once it is open.
- `project_routes.py`: `DELETE /folder` and `DELETE /file_source` take `user_id` (the commit is
  the user's, on their Ctrl+Z stack) and `/file_source` maps refusals to 409/400; answers still
  `reload: True` (below).
- `schema.py`: the `commits.undoable` comment, as 01.
- Migration: nothing to change. `migrate*.py` writes every commit `undoable = 1` and the
  structure as baseline rows; v2 deleted instances are simply absent (their values dropped), so
  no v2 delete needs to become a logged commit. Migration tests green.
- Optional: `bench/collection/py/column_load.py` runs on layout 3 (`Adapter` on
  `open_data_db`, `--create` makes an empty layout 3 file, its `sqlite` timing reads
  `image_values` for image properties); SDK `db/schema.py` `sequenced` flag removed.

*Tests*:

- Rewritten as round trips: `test_layout3_structure.py` (instance delete, source delete per row,
  purge with values and boxes, undone box under a purged image, re-scan revival, an undo
  breaking image references refused, D24 one commit: undo brings instances, values, images and
  image values back, redo, undo); random structural session uses undoable deletes;
  `test_layout3_adapter_structure.py` (`test_deletes_are_undoable_commits`,
  `test_the_delta_names_deleted_instances`); `test_layout3_schema.py` (PURGE, owners).
- New in `test_layout3_compaction.py`: a folded purge erased with its sha1 reported; a purge
  above H keeps the image values below it; a purge at H with a revival above keeps a commit-0
  purge row; random structural histories with every kind of delete compacted at a random H, then
  the same undos / redos on both copies (8 seeds; 200 extra seeds of both random tests run once
  in scratch, all green).
- Backend (`test panoptic/migration panoptic/core/task/tests`, JUnit read): **1015 ids, 3
  failed**, the 3 known ones only (`test_07_images`, the two vendored migrator checkbox tests).
  1001 + 14 new. Contract goldens unchanged.
- SDK: re-synced, `--check` clean, **22 passed**.

*End to end* (`<scratch>/step9/e2e/`, script `e2e.py`): fresh copy of
`step6/real/mountains_ozkacm1j`, backend on 127.0.0.1:8019 with `PANOPTIC_CONFIG` (own
`panoptic.db`, `data_paths` = the scratch folder); the project migrated at import/open. Over
HTTP, checked against the copy's data.db / media.db:

- an instance property with 40 values; `/commit/delete` of 3 instances → `reload: True`,
  instances and values gone, `/delta` names them in `empty_instances`, on the user's undo stack;
  undo → back with values; redo → gone; undo → back;
- `DELETE /folder` (an instance with an instance value and 9 image values) → gone, unused images
  purged; undo → instances, values, files, images and image values back;
- `DELETE /file_source` of the main source (all 2915 instances) → source, folders and instances
  gone; undo → all 2915 instances and 40 values back, source row equal;
- import of 3 PNG, wait for their media; `DELETE /folder` of that root → media still there;
  `/compact` to the last commit → media rows (images, vectors) of the 3 sha1s gone, no purge row
  left, nothing at or below the horizon undoable, instance count back to 2915.

Server log: only the known `legacy discovery failed` traceback (sandbox) and the `GenerateAtlasTask`
warning. Backend stopped by PID.

*User-visible changes*:

- Deleting instances, files, a folder or a file source is undoable (Ctrl+Z, history, commit
  timeline); one undo brings back the instances, their values, the images, image values and boxes.
  These deletes are now the user's commits (folder / source deletes were authorless).
- Thumbnails and vectors of deleted pictures stay on disk until a compaction past the delete
  (disk is freed then, not at delete time). Deleting an instance whose picture a file still uses
  no longer drops that picture's media.
- Re-importing a deleted picture brings back its old image and its image values.
- Compaction now really erases what the folded deletes removed.
- An undo / redo / toggle that would put a file or instance on a purged image answers 409.
- `/delta` carries `empty_instances`: after a redo of an instance delete the front marks those
  instances deleted without a reload.

*Deviations*:

1. **Routes still answer `reload: True`** for `/commit/delete` with instances, `DELETE /folder`
   and `DELETE /file_source`. The front cannot bring a deleted instance back without a reload:
   `columnStore.addInstances` skips ids already in `slotMap` (their `deletedMask` stays 1) and
   `instanceStore.markDeleted` overwrites `id` with `deletedID`. Front change needed: in
   `addInstances`, clear `deletedMask` for re-delivered ids (and keep `instanceData[id].id`);
   then the delete routes can drop `reload`. Until then an undo right after a delete works (the
   delete reloaded the page), a redo hides the instances through `empty_instances`, and a second
   undo in the same session leaves them hidden until a reload.
2. **File sources own nothing**: a source delete is per row like a folder delete (one tombstone
   per folder and file). 01 edited to match.
3. **`file_id` hints are no longer NULLed** for files removed for good: compaction writes no
   result rows, so it could not NULL them under a sequence. 01 edited to match.
4. **Revival of purged images on a re-scan** (op 1 on table 14), so image values survive a
   delete-then-reimport. 01 edited to match. `Writer.add_images` (no commit) inserts a new image
   instead; undoing the old purge then conflicts on `images.hash` (409).
5. `/commit/delete` with instances and other deletes writes two commits (the instance delete,
   then the schema deletes), as before; each is undoable.
6. Media deletion after compaction is best effort: a crash between a batch and its callback
   leaves unused media (01 says so).

*What remains*:

- **Real erase**: out of scope (user's decision). Today only compaction erases; a targeted erase
  (privacy: one picture, its history and media, now) needs its own design: drop the entity's log
  rows at every commit, not only below a horizon, and what to do with commits it empties.
- **Open plugin commit marker: done 2026-12-15, as `undoable = 2`** (not 0: a frozen
  compaction commit must stay apart; see opti/datadb-review.md #13). The proposal was: with step 9, `undoable = 0` means
  only "baseline" or "frozen by a running compaction" (always ≤ `baseline.pending`). Proposal:
  open a plugin commit with `undoable = 0` (and `active = 0`, `redoable = 0`), and set
  `undoable = 1` when it is applied. An open plugin commit is then `id > COALESCE(pending,
  horizon) AND active = 0 AND undoable = 0`, flushed or not; undo / redo / the timeline already
  never flip `undoable = 0`; `effective_horizon` lowers H below them; `drop_plugin_commit`
  matches them. No schema change; 01 §7 rule 10 and the `undoable` comment need a line. The
  alternative is an explicit `commits.open` column (a schema change, clearer to scripts).
- Front change of deviation 1, then drop `reload` from the three delete routes.
- 04 (`04-moves-and-deletions.md`, "`commits.undoable = 0`" and "every permanent delete") and 09 (`09-plugins.md` "A
  permanent delete …") still describe permanent deletes; not edited (step 9 edits 01 only).
- Leftover v2 descriptions in design notes, from step 8, unchanged.

