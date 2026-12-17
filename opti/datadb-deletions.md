# data.db deletions: what is undoable, and how (2026-12-15)

Scope: every way a row or a log row leaves `data.db` (layout 6, `panoptic_back/panoptic/core/databases/layout3/`),
on branch `rust`, working tree included. Companion to [datadb-review.md](datadb-review.md).

## 1. The rule

**A delete as users do it by default is a status change (disable, exclude): an undoable
commit that keeps the object, its id and its history. A real deletion erases: it is not a
commit and cannot be undone.** Today every delete in the app is of the first kind.
Compaction folds history but keeps deleted objects (decided 2026-12-15, §3.9); the only erase of
a deleted object is the explicit `erase_deleted`. A *Delete permanently* UI action (a purge of a
live object) is designed, not built (§5, [exclusion-design.md](exclusion-design.md) §4).

Not undoable, by design:

- **Compaction** up to H: the commits at or below H leave the history and can no longer be
  undone. A deleted object stays, as a marker (its last state) with what it owns: its id stays
  taken and a CSV import reports it as deleted. Only entities never created at H (their
  creation undone) are dropped, with what they own.
- **`erase_deleted`**: erases the objects compaction kept as deleted, what they own, and the
  media of their images. Their ids are free again.
- **Observed state**: scan statuses, sizes, mtimes, `scans`, `pending_changes`. These are
  never logged (01 §3, note 04 §6.3).
- **Bookkeeping that changes nothing a reader sees**: tombstone cleanup (delta sync only),
  `vacuum` (the hidden rows of dead tags, rebuilt from the log if the tag comes back), and
  dropping a plugin commit that was never applied.
- **`media.db`**: vector types and maps a plugin or the UI deletes. Thumbnails and vectors of
  purged images stay until `erase_deleted` erases the purge.

## 2. Inventory

| What is deleted | Entry point | Log | Owned rows | Undo |
|---|---|---|---|---|
| a cell, a tag row | upsert with `null`, `TagRow(add=False)` | op 3 | none | yes |
| property | `/commit/delete`, `DeleteCommit`, plugin | op 3, one row | its values and tag rows, all levels; its tag list unless another property uses it (adapter) | yes |
| property group | same | op 3 | none: properties keep a dangling `property_group_id` (decision A) | yes |
| tag | same | op 3 | its tag rows and `tag` cells stay, **hidden** (01 §3) | yes |
| tag list | with its last property | op 3 | its tags, then their rows (hidden) | yes |
| subimage | plugin `delete_subimages` | op 3 per subimage | its values | yes |
| instance | `/commit/delete`, `DeleteCommit`, dedup route | op 3 per instance | its values, its file list; images left unused are purged in the same commit | yes |
| file (path) | `remove_files`, resync | op 3 per path | none; its instances go too when all their files go (D24) | yes |
| folder, file source | `/folder`, `/file_source`, resync | op 3 per row (expanded to subfolders and paths) | none (per-row deletes) | yes |
| image (purge) | with the last file/instance using it | op 3 with hash and size | its values and subimages | yes; a scan of the same picture also brings it back |
| cells of a dtype change (`tag` ↔ `multi_tags`) | property update | op 3 + op 1 per cell | none | yes |
| baseline rows at or below H | `/compact` | erased | everything a dead owner held | **no** |
| hidden rows of dead tags | `vacuum`, end of compaction | none (result tables only) | | n/a |
| tombstones | project open, client catch-up | none | | n/a |
| `pending_changes` of a rescan | `replace_pending_changes` | none (observed) | | no |

Two levels of delete in the writer:

- `Writer.commit` with `Delete(table, id)` is the **primitive**: one log row per row, with folder
  and file-source deletes expanded to their subfolders and paths.
- `Writer.remove` is the **user action**: it adds the instances of the deleted files (D24) and
  purges the images left unused, all in one commit. It also takes the action's other writes
  (`changes`), so one request is one undo step. Every structural delete of the app goes through
  it. Only tests use the primitive for structure.

## 3. Fixed today

1. **One action, several undo steps.** These paths wrote two commits:
   - `/commit/delete` with instances and properties, tags or groups;
   - `ApiWriter.delete` and `apply_delete_commit` with structural and schema parts. Inside a
     fresh write group, both commits got `group_id = None`.
   - The front's "delete group and its properties" (`PropertyGroup.vue`) sent two commits. The
     second failed for the default and metadata groups, which have negative ids.

   Now each is one commit through `Writer.remove(changes=…)`.
   Test: `test_one_delete_action_is_one_undo_step`.
2. **Compaction did not erase what a deleted owner held.** Compaction only folded entities with
   log rows in the window `(base, H]`. Values, tag rows and subimages folded into commit 0 by
   an earlier compaction stayed in the log after their instance, property, tag, tag list,
   image or subimage was deleted and compacted. That broke "compaction erases". It also
   corrupted data: an id with no log row left can be created again (review #12), and the new
   instance came up holding the old instance's values.

   Now the entities owned by an owner that is gone for good at H join the fold
   (`compaction._add_owned_keys`). Owned rows fold before their owners, so a resume after a
   crash finds them again. 01 §7 rule 11 is updated.

   Tests: `test_a_compacted_delete_erases_the_baseline_rows_its_owner_held[6 owners]` and
   `test_a_new_row_on_a_compacted_id_starts_empty`. The random compaction tests now also
   compact a second time and assert that no log row is left of a gone owner
   (`assert_no_orphan_log_rows`). With the fix disabled, that invariant fails in 21 of 40 and
   4 of 40 seeds.
3. **An image purged at or below H and revived above H lost its values and subimages** (review
   #3). Such an image is now *kept*: what it owns folds like an alive image's rows. Also, while
   a compaction is pending, a scan no longer revives an image the fold may be erasing; the
   picture gets a new image instead.

   Tests: `test_the_values_of_an_image_purged_at_h_and_revived_above_survive_compaction` and
   `test_a_scan_during_a_pending_compaction_does_not_revive_an_image_it_erases`. The review's
   `fuzz_images.py`: 600 seeds, 0 divergences (before: 3 in 400).
4. **Cleanups.** Removed the resolver's unused `_tags_gone`, left over from before hidden rows.
   Fixed the wrong comment on `Project.apply_delete_commit`, which said it does not purge.
5. **Rows of a gone owner above H.** An out-of-order undo/redo can leave rows of an owner that
   is gone for good *above* H (a value set, the owner deleted, the delete compacted, the set
   still above). They named a dead id and would revive with it. The fold now erases the rows of
   gone owners above H too (`compact_gone`, `_erase_gone`), and deletes the commits that this
   leaves with no log row. A commit that had rows is never an open plugin commit, so this is
   safe. Found by `fuzz_existing.py` (seeds 2004, 2005, 2017, 2021).
6. **Decision C: the unused-image sweep** (`compaction.erase_unused_files`, after `end`). It
   erases the images with no path, no instance, no pending change, no log row of their own
   (tables 14 and 8), no value of a file-mode property, and no path or instance log row naming
   them (an import undone above H still needs its images for a redo). Tests:
   `test_compaction_erases_the_files_an_undone_import_left_unless_they_hold_values` and
   `test_compaction_keeps_the_files_of_an_import_undone_above_h`.
7. **Decision A: dead schema references are hidden on read.**
   - `Reader.properties()`/`property()` read a dead group as `None`. `Reader.tags()` leaves dead
     parents out.
   - The delta re-sends the properties of a group back in the window and the tags whose
     parent is back, so an undo restores the link on the front.
   - A write keeps a hidden dead reference: `_Translation.property` and `_Translation.tag` add
     it back when the caller sent no group, or parents without it. The writer accepts an
     unchanged dead group (`_SOFT_REFERENCES`) and refuses a new one.
   - Before this, **any update of a property whose group was deleted was refused** (the
     reference check ran on the whole row). A rename after a group delete failed.

   Tests: `test_a_deleted_group_is_hidden_from_its_properties_and_back_on_undo` and
   `test_a_deleted_parent_tag_is_hidden_from_its_children_and_back_on_undo`.
8. **The front's display groups.** The front files an ungrouped property under display groups
   with negative ids (DEFAULT -1, METADATA -2, `computePropertyTree`) and sends that id back on
   a rename or a move to the default group. The writer refused it as an unknown placeholder.
   `/commit/upsert` now reads a negative group id that the request does not create as "no
   group". Test: `test_the_fronts_display_groups_read_as_no_group`.
9. **Compaction keeps deleted objects** (user decision). Before, compaction erased every
   object deleted at H, with what it owned (fix 2 above made that complete). Now a deleted
   object folds to a commit-0 op 3 row holding its last state (the marker), and what it owns
   folds like any row. Only owners never created at H are dropped with what they own (fix 2
   and fix 5 still apply to them). A purged image keeps its purge row and media, so a scan
   brings it back with its values at any time; the revive guard of fix 3 is gone. The old
   erase is `compaction.erase_deleted` / `Project.erase_deleted` (no route yet). Tests:
   `test_compaction_keeps_what_a_deleted_owner_holds`,
   `test_a_compacted_delete_keeps_what_its_owner_held_until_erase_deleted[6 owners]`,
   `test_a_compacted_delete_keeps_the_id_taken_until_erase_deleted`,
   `test_a_folded_purge_is_kept_until_erase_deleted_which_reports_its_media`,
   `test_a_scan_brings_back_an_image_whose_purge_was_compacted`; the random compaction tests
   end with an `erase_deleted` that must change no result and leave no marker.
10. **Create and Update are explicit; ids are always given.** The writer takes
    `Create(table, id, fields)` and `Update(table, id, fields)` (`Row` is gone) and never picks
    an id. A create is refused when the id was ever used: an alive row ("already exists"), or
    log rows, meaning deleted or its creation undone ("undo brings it back, a create cannot").
    A compacted delete keeps its marker, so its id stays taken until `erase_deleted`. A create
    with an id above the table's counter moves the counter, so `reserve_ids` never hands that
    id out. An update is refused when the row is not alive. Images are named by hash
    (`Image(hash, size)`, references by the hash bytes or the id; `Commit.image_ids` maps
    hash → id). Placeholder (negative) ids are resolved before the writer, at the API boundary,
    by `placeholders.resolve`: it reserves ids per table in payload order and rewrites every
    reference (tag parents and list, a property's list, a value's property, row and tags). A
    placeholder that reaches the writer is refused. `reserve_ids` no longer takes a sequence,
    because no reader sees a reservation: an upsert that creates rows is now one sequence instead
    of two, and the contract goldens' relative sequences moved (only `<seq:+N>` changed).
    The API translation (`adapter_writes`) decides as follows. A v2 row with `operation` 0 is an
    update. Any other row is created when its id is a placeholder or not alive, else updated.
    `operation` 1 cannot mean "create", because v2 reads return it on every alive row and
    callers send those rows back (`_ensure_system_properties`). The plugin SDK resolves the
    translation's own placeholders (the tag list of a new tag property) in `WriteUnit.close`.
    Tests: a create refused on a live id, on a deleted id and on an id whose creation was undone;
    an update refused on a never-created id and on a deleted one; a create above the counter
    moves it; a placeholder never reaches the writer.
11. **A CSV row naming a deleted instance is reported and skipped, never imported.**
    `verify_mapping` already did this (`_map_ids`: reason `deleted` when the id has log rows;
    the front shows "this instance was deleted"). The gap was the time between that check and
    the import: an instance deleted, or a new id used, in between made the writer refuse a
    commit and stopped the import halfway. `CsvImport._skip_stale_rows` re-checks the mapping
    when the import starts and skips those rows with the reason verify_mapping would now give
    (`deleted`, `key_taken`, `file_not_found`; an id created meanwhile is written to instead
    of created; a path deleted meanwhile is dropped from the new instance). The rows are in
    `CsvImport.skipped`, and the task says "N rows skipped: changed since the check".
    `reserve_instance_ids_through` (and `reserve_ids_through`) are gone: a `Create` moves the
    id counter itself. Test: `test_id_import_skips_rows_changed_since_the_check`, which fails
    with the writer's "is deleted" error when the re-check is off.

12. **Review findings closed (second pass, end of 2026-12-15).** Each has a test at the end
    of `test_layout3_writer.py`:
    - #5: a group of more commits than SQLite takes variables flips (`_flip` by `group_id`).
    - #10: `Project.compact` passes the write units still running (`write_group.open_group_ids`)
      as open commits, and the writer refuses to join a commit a compaction froze
      (`group_id …: the commit is compacted`, a group error: the unit starts a new group).
    - #11: tag parents are alive tags of the same list, named once, never the tag itself
      (writer), and never form a cycle in any list, also through undo or redo (resolver,
      `_check_tag_tree`).
    - #13: an open plugin commit is marked `undoable = 2`: drop, flush and apply only take
      marked commits, the timeline neither lists nor flips them, and project open drops the
      ones a crash left (`Writer.drop_open_plugin_commits`). Superseded 2026-12-17: open
      plugin commits are gone, a plugin call is a plain `Writer.commit` (01 §7 rule 10).
    - #15, #16: a lone surrogate is a refused value; a `local` source refuses `''`, `.`, `..`,
      `/` and NUL in folder and file names.
    - #9, #14: indexes `commits_undo`, `commits_redo`, `entity_log_hash`; an older layout 6 file
      gets them at open (`schema.add_missing_indexes`). #18: `test_layout3_upgrade_5_to_6.py`.
    - Docs: 04 §6.4 and 09 no longer say a purge or a delete cuts undo; the media of a purge
      stays until `erase_deleted` (01 §3, comments); 01 §8 "author's last commit" and
      "deleting a folder" are closed.

Measured at 200k instances (1.2M log rows): a full compaction takes 11.5 s (13.7 s in the
review). A second compaction that erases a 2000-tag list and 50k instances takes 11.3 s, and
the log drops from 1.2M to 300k rows.

Also verified: review findings #1 (quadratic folder delete) and #2 (quadratic tag-list delete)
are already fixed in the working tree. A folder of 16k files deletes in 0.56 s, and a list of
2000 tags over 200k instances in 0.6 ms (undo 13 ms).

Suite: the whole backend (`test panoptic/migration panoptic/core/task/tests`, with
`test/contract`): 1948 tests, 0 failures, 148 skipped (after §3.12). The plugin SDK (`panoptic_plugin_sdk/tests`,
copies synced with `tools/sync_layout3.py`, which now also copies `placeholders`): 28 passed.
Also ran the repo's six randomized tests with 100 extra seeds each, and 300 seeds of the image
fuzzer: 0 failures.

## 4. Decisions (2026-12-15)

- **A. A reference to a deleted schema row is hidden on read.** `properties.property_group_id`
  and `tags.parents` may name a dead row. The writer refuses a *new* dead group but keeps a
  stored one. Readers (`get_properties`, `get_tags`, the delta, plugin reads) drop dead ids, and
  the undo of the delete brings the link back with nothing rewritten. This is the same model as
  hidden tag cells and instance path hints. **Done** (§3.7). The writer refuses a newly added
  dead tag parent too, and keeps a stored one.
- **B. A unique key is the identity of an object** (§5). An object that comes back under a key
  it held before (the same picture, the same location, the same instance key) is *the same
  object*: it gets its old id back, as `_revive` already does for a file's hash. Then the undo
  of a delete can never collide with a second id holding the same key. Until this is done, a
  conflicting undo still raises `ConflictError` (review #4); this can be solved later.
- **C. Compaction erases an unreferenced image with no values**: no path, no instance, no log
  row and no value row (the rows an undone import leaves). An image that holds values is kept,
  so a re-import of the picture finds them. **Done** (§3.6).
- **D.** `on_folder_delete` (never fired): ignored for now.
- **E. Creation is explicit.** Ids are always given, `Create` and `Update` are distinct, and a
  create of any id ever used is refused, deleted ones included. Only `erase_deleted` frees an
  id; the erased id then starts fresh. Tags may share a name: avoiding duplicates is the UI's
  job. **Done** (§3.10).

## 5. Deletion, exclusion and the rest: what each delete means

Your rule: **a real deletion erases, is not a commit, and cannot be undone. What users do by
default is not a deletion but a status change (disabled, excluded): an undoable commit that
keeps the object, its id and its history.** This is the two-verb model of
[exclusion-design.md](exclusion-design.md), which already covers sources, folders, paths, files and
instances. Below, every place the code deletes today, sorted under the verb it really is.

| verb | meaning | data | undo | when the object shows up again |
|---|---|---|---|---|
| **Edit** | a value changes, possibly to empty | a commit | yes | n/a |
| **Disable / exclude** (the default) | "not in my project any more" | a commit: rows leave the result tables, the log keeps them | yes: undo, or *Restore* from the timeline | it is the same object: same id, values back (B). For structure, a rule keeps scans and imports from adding it back |
| **Delete permanently** | "erase it" | a purge, outside commits: rows, owned rows and log rows go, and media too | no | a new object with a new id |
| **Not a delete** | an observation, or an undo | missing status (observed), or flipping a commit | n/a | n/a |

| where the code deletes today | what it really is | verb | identity (B) |
|---|---|---|---|
| clear a cell, remove a tag from a cell, a dtype change rewriting cells | an edit | Edit (as today) | n/a |
| UI: delete property / property group / tag; *delete group and its properties*; a tag list with its last property | disable a schema row | Disable (today's undoable commit) | property: the plugin key (`ensure_property` should bring a deleted one back, not create a second). Group, tag: none (decided: names need not be unique), so they come back only by undo |
| tag merge (`/tags/merge`) | the merged tags are disabled, their cells rewritten to the kept tag | Disable, one group (as today) | none |
| plugin `delete_subimages` (a detector rerun) | replace a run's results | Disable (as today) | none proposed: a new run makes new subimages |
| UI: delete instances (`/commit/delete`) | remove samples from the project | **Exclude** (instance key rule, exclusion-design §2) | instance key |
| dedup route (empty duplicate instances) | a cleanup of rows that carry nothing | **Delete permanently** (proposed) | none |
| UI: delete folder, delete file source | "not in my project" | **Exclude** (location rule) | location: folder (parent, name), path (folder, name) |
| the purge of images left unused by the above | part of the exclusion | Disable (undoable purge, as today) | hash (`_revive`, exists) |
| resync: folders and paths not found on disk (`ImportSourceTask` deletes them) | an observation | **Not a delete**: missing status (note 04, exclusion-design §5.1) | location |
| undo of an import, of any creation | an undo | Not a delete | n/a (its file rows: C) |
| *Delete permanently…* (new UI action, exclusion-design §4) | erase | Delete permanently | none |
| compaction | erase history at or below H | Delete permanently, of what was already disabled | none |

Consequences for the code, in order:

1. Today every delete is a Disable. Nothing in the app erases except compaction, so nothing has
   to change for the rule to hold. What is missing is the two new behaviours: *Delete
   permanently* (purge, exclusion-design §4) and identity (B).
2. **The resync must stop deleting** (exclusion-design §5.1). It is the one place where the code
   deletes something that is not a user decision. Once permanent deletes exist, it would also be
   the most dangerous one: an unplugged disk would erase a source.
3. Identity (B) is per kind: `files.hash` (exists), instance key, path location, folder
   location, plugin property key. A write that creates a row whose key a disabled row holds
   brings that row back (op 1 under its old id) instead of taking a new id.

Open questions for you:

- Is *dedup of empty instances* a permanent delete (proposed) or an exclusion?
- ~~Should a tag or a property group have an identity?~~ **Decided (2026-12-15): no.** Tags with the
  same name in one list are allowed, also when an undo or redo brings one back next to another:
  avoiding duplicates is the UI's job. The backend enforces no name uniqueness (no index, no
  check). The CSV importer, which maps a cell's text to a tag, takes the highest id.
- Exclusion-design §12 Q1–Q8 are still open. Q3 (*Remove missing*) is the same question as
  item 2 above.

## 6. Probes

In the session scratchpad
`/private/tmp/claude-501/-Users-david-Panoptic/b75283a2-4004-43b2-b45b-5376fd71a02e/scratchpad/del/`
(may be wiped): `probe_refs.py` (A), `probe_units.py` (§3.1, C), `probe_compact_owned.py`
(§3.2), `perf_compact.py`, `mutant.py` (the invariant with the fix disabled).
