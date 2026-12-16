# data.db review (layout 6): adversarial pass, 2026-12-15

Scope: `panoptic_back/panoptic/core/databases/layout3/` (schema, writer, resolver, replay,
compaction, reader, adapter reads that hit the log, upgrade 5→6), on branch `rust`, with the
working tree as it is (uncommitted layout 5/6 work included). Every finding below has a script
that reproduces it. Nothing in the repo was changed.

Scripts live in the session scratchpad
`/private/tmp/claude-501/-Users-david-Panoptic/c224eda8-1cef-4203-b1be-906564d20c89/scratchpad/datadb_review/`
(written `$R/` below). The scratchpad can be wiped: copy it if you want to keep the scripts.

How to run (pytest lives outside the venv):

```
P=/private/tmp/claude-501/-Users-david-Panoptic/c224eda8-1cef-4203-b1be-906564d20c89/scratchpad
cd /Users/david/Panoptic/panoptic_back
PYTHONPATH=$P/pytestlib .venv/bin/python -m pytest $P/datadb_review/test_correctness.py -s -q -p no:cacheprovider -c /dev/null --rootdir $P/datadb_review
.venv/bin/python $P/datadb_review/perf_build.py $P/datadb_review/base_200k.db 200000 2000   # perf base dbs
.venv/bin/python $P/datadb_review/perf_probe.py $P/datadb_review/base_200k.db delete_list
```

Perf base dbs (`perf_build.py`): N instances, one tag list of T tags, a `tag` property, a
`multi_tags` property (3 tags per cell) and a number property set on every instance. That is 5N
result rows and 5N log rows, written as one import group. Sizes used: 20k/200, 200k/2000,
1M/2000. Machine: M4 Pro, SQLite 3.50.4, Python 3.13.

The baseline is green: `test/layout3` plus `test/test_undo_redo.py` gives 546 passed and 143 skipped.

**Status (end of 2026-12-15, see [datadb-deletions.md](datadb-deletions.md) §3.12).** The scripts
below use the removed `Row` API and no longer import. Each fix has a test in the repo
(`test_layout3_writer.py`, end of file, and `test_layout3_upgrade_5_to_6.py`).

| # | Status |
|---|---|
| 1, 2, 3 | **Fixed** (deletions §3, re-measured) |
| 5 | **Fixed**: `_flip` updates by `group_id`; a 33 000-commit group undoes and redoes |
| 9 | **Fixed** (indexes): `commits_undo`, `commits_redo`. `/history` cost not changed |
| 10 | **Fixed**: compaction stays below running write units (`open_group_ids`); joining a frozen commit is refused |
| 11 | **Fixed**: self, repeated, other-list parents refused by the writer; cycles refused by the resolver in every list, also through undo and redo |
| 12 | **Fixed** by decision E |
| 13 | **Fixed**: open plugin commits are marked `undoable = 2`; leaked ones are dropped at project open |
| 14 | **Fixed**: partial expression index `entity_log_hash`, used by `_revive` and compaction |
| 15 | **Fixed**: `reserve_ids_through` is gone; a lone surrogate is a `ValueTypeError` / `WriteError` |
| 16 | **Fixed** for `local` sources (IIIF names are URLs and stay free) |
| 18 | **Fixed**: round-trip test in the repo |
| 7 | **Probably fixed**: the per-subimage `k2` lookup is gone (`_add_owned`). Not re-measured |
| 4, 6, 8, 17 | **Open: need a decision** (deletions §4 and the list there) |

---

## Summary

| # | Severity | Weakness | Repro |
|---|---|---|---|
| 1 | **High** | Structural delete is O(n²) in Python: deleting a folder of 8k files takes 14 s, 100k files would take hours, and the write lock is held the whole time | `perf_remove.py` |
| 2 | **High** | Deleting or undeleting many tags at once is O(tags × cells): a 2000-tag list over 1M instances takes 36 s to delete and 66 s to undo | `perf_probe.py delete_list` |
| 3 | **High** | Compaction drops the values and subimages of an image purged at or below H and revived above H. Replay then differs from the result tables, and an undo+redo of the revival erases the values for good | `test_correctness.py::test_bug_compaction_loses_values_of_image_revived_above_h`, `fuzz_images.py` |
| 4 | **High (UX)** | If the newest commit on an author's stack conflicts, that author's whole undo stack is blocked: every undo raises, so older commits can never be undone | `test_correctness.py::test_bug_conflicting_undo_blocks_*` |
| 5 | Medium | A group of more than 32766 commits cannot be undone or redone (`too many SQL variables`). A plugin action call is one group | `test_correctness2.py::test_bug_group_over_32766_commits_cannot_be_undone` |
| 6 | Medium | Delta sync can silently miss deletes. Tombstones are dropped at open, and the floor is kept per `connection_id`, which every tab of a browser shares. Nothing tells a client that it is behind the floor | `test_correctness2.py::test_bug_delta_after_*`, `test_bug_shared_connection_id_*` |
| 7 | Medium | Compacting the values of deleted subimages is quadratic (`entity_log WHERE table_id=8 AND k2=?` has no index) | `perf_quadratic.py subimages` |
| 8 | Medium | `busy_timeout` is 5 s while many normal writes take longer, so a concurrent writer fails with `database is locked` (a 500, no retry) | `crash_probe.py contention` |
| 9 | Medium | Every commit, undo and redo scans the whole `commits` table, and `/history`, which the front calls after every edit, re-counts every log row on the stack | `perf_probe.py many_commits`, `perf_history.py` |
| 10 | Medium | Compacting during an open write group (an import, a plugin call) splits the group: half of it is folded, half stays undoable | `test_correctness2.py::test_bug_compaction_*group*` |
| 11 | Medium | Tag parents are not checked: a tag can be its own parent, parents can form a cycle, name an id that never existed or a tag of another list, or repeat | `test_correctness3.py::test_tag_parent_integrity` |
| 12 | Low | After compaction, an id can be used again for a new row (contrary to the AUTOINCREMENT promise) | `test_correctness.py::test_bug_id_reused_after_compaction` |
| 13 | Low (latent) | `drop_plugin_commit` and `apply_plugin_commit` accept any ordinary undone commit whose redo was cleared: they delete it from history or bring it back. A leaked open plugin commit also pins the compaction horizon forever | `test_correctness.py::test_bug_drop_plugin_commit_*` |
| 14 | Low | `_revive` scans every image purge row (`json_extract`) for each chunk of 500 new hashes | `perf_quadratic.py revive` |
| 15 | Low | Input edge cases raise non-`WriteError` exceptions (500 instead of 400): `reserve_ids_through(2**63-1)` bricks the table, a lone surrogate in text raises `UnicodeEncodeError` | `test_correctness2.py`, `test_correctness.py::test_text_values` |
| 16 | Low | Folder and file names are not checked (`..`, `/`, `''`, NUL) | `test_correctness3.py::test_folder_and_file_names` |
| 17 | Low | Durability settings: `synchronous=NORMAL` (accepted), `checkpoint_fullfsync` off on macOS, page cache 2 MB | pragma dump |
| 18 | Low | The in-place 5→6 rename has no repo test and no post-check. It works: my round-trip test passes | `test_upgrade_5_to_6.py` |

---

## 1. Structural delete is quadratic (High)

`_Batch._image_used_after(file_id)` ends with
`any(file_id in _images_of(t, state) for (t, _r), state in self.after.items())`. That scans every
entity the commit writes, once for each candidate image. `_orphans()` calls it for every image
of the deleted files and instances, and `_purge()` calls it again for each one. A folder
delete of n files (n files + n instances + n images) therefore runs n × 3n Python iterations
inside the write transaction.

Observed (`perf_remove.py`: one folder of n files, each with its instance and image):

```
files=  1000: import 0.03 s, delete folder  0.25 s, undo 0.02 s
files=  2000: import 0.07 s, delete folder  0.91 s, undo 0.04 s
files=  4000: import 0.12 s, delete folder  3.56 s, undo 0.08 s
files=  8000: import 0.25 s, delete folder 14.03 s, undo 0.16 s
```

Each doubling multiplies the time by 4. Extrapolated: 16k files ≈ 1 min, 100k ≈ 1.5 h. All
that time the write lock is held, so every other writer fails after 5 s (#8). The same path
runs for "delete folder", "delete file source", `delete_instances` and `purge_files`. A first
attempt to purge 80k images in `perf_quadratic.py` ran for more than 4 minutes before I killed it.

**Fix.** Compute the set of images that the alive `after` states use once per `_orphans()` /
`_purge()` call, and keep it up to date when `after` changes (only FILES entries are added
during `_purge`, and they use no image). Test membership in that set instead of scanning
`after`. The two SQL lookups per image are indexed and fine. For very large deletes, they could
be batched with `json_each`.

## 2. Tag-cascade quadratic (High)

`Resolver._tag_gone(tag)` deletes the `tag` cells that hold the tag with
`DELETE … WHERE property_id = ? AND value = ?`, which is a scan of the whole property range
(there is no index on `value`). It runs once per dead tag. `_tag_back(tag)` does the same in
the log: `_add_from_log("table_id = ? AND k1 = ? AND value = ?")`, one scan of the property's
log range per tag. Deleting a tag list, or many tags in one commit, therefore costs
tags × cells. So does undoing it.

Observed (`perf_probe.py`):

```
N=20k,  T=200 : delete tag list  0.14 s, undo  0.34 s
N=200k, T=2000: delete tag list  6.0 s,  undo 10.8 s
N=1M,   T=2000: delete tag list 36.3 s,  undo 65.6 s
N=1M:           delete 1 tag     0.11 s, undo  0.08 s
```

Deleting 100 tags at 200k takes 0.49 s, and undoing them 0.52 s. The same cost applies to plugins that create
and then clean up thousands of cluster tags.

**Fix.** Batch per property, not per tag. Put the dead (or reborn) tag ids in
`temp.resolve_ids` and run one `DELETE FROM {t} WHERE property_id = ? AND value IN (SELECT id
FROM temp.resolve_ids)` and one `_add_from_log("table_id = ? AND k1 = ? AND value IN (SELECT id
FROM temp.resolve_ids)")` per `tag` property of the list. That is one range scan per property.
`_tag_lists_changed` should call that batch once for the whole list.

## 3. Compaction loses the data of an image revived above H (High)

Sequence: an image has values (and possibly subimages) → it is purged by commit p ≤ H → the same
picture is imported again above H. `_revive` then brings the old id back with an op 1 row, and
the values come back. Then compaction runs to H.

`_fold_images` keeps a commit-0 purge row for the image, because rows exist above H. But
`_AtH.image()` says the image is dead at H, so `_AtH.alive()` drops every value, tag row and
subimage that the image owns, and their log rows ≤ H are deleted. The result tables still hold
them, because compaction never touches them.

Observed (`test_correctness.py::test_bug_compaction_loses_values_of_image_revived_above_h`):

```
values after revival, before compaction: (1709424000000, [7])
replay vs result after compaction: {'file_values': ([(1003, 10, 1709424000000)], []),
                                    'file_tag_values': ([(1006, 10, 7, None)], [])}
values after undo+redo of the revival: (None, [])
```

So `replay != result_rows` right after compaction, which breaks the invariant that the migration
check and the tests rely on. One undo plus redo of the revival then erases the values for good.

`fuzz_images.py` (random purge, revive, subimage and value histories, compacted at a random H,
then 30 more steps checked after each one against replay and against an uncompacted copy) hits
this in 3 of 400 seeds: 266, 292 and 364. There was no other class of divergence. The
divergences where the uncompacted copy revives the old id and the compacted copy gets a new
one are by design (D23) and are filtered out.

**Fix.** For the rows an image owns (values, tag rows, subimages and their values), the rule at
H must be "the image still has log rows after the fold" (alive at H, or purged at H with rows
above H, so a commit-0 purge row is kept), not "the image is alive at H". Fold those rows as
op 1 under commit 0. The resolver already hides them while the image is dead, and
`_rows_back` brings them back on revival. Add a `fuzz_images.py`-style case to
`test_layout3_compaction.py`. The existing `test_a_purge_at_h_with_a_revival_above…` sets no
value on the image, which is why it misses this.

## 4. One conflicting undo blocks the whole stack (High, UX)

`undo(author)` always picks the author's newest active commit. If flipping it breaks a unique
key or the structure check, the call raises `ConflictError` and nothing changes, so the next
undo picks the same commit and fails again. Every older commit of that author is unreachable
through undo. Only the commit timeline (`set_commit_active`) gets around it.

Observed:

```
alice: set num=42; create instance key 'x'; delete it.   bob: create instance key 'x'.
alice undo errors: ['the result would break a unique key: UNIQUE constraint failed: instances.key'] x 3
alice undo stack still: [2, 3, 4]  num(1) = 42
folder undo: ... UNIQUE constraint failed: folders.parent, folders.name   (delete 'sub', bob makes a new 'sub')
```

The same happens with `files.hash` after `Writer.add_files` (which is `revive=False`) re-adds a
purged picture under a new id: the purge can then never be undone
(`test_bug_add_files_after_purge_makes_purge_undo_impossible`). `add_files` is not used by the
app today. The same happens with any structural conflict, for example undoing an import after
a later scan added files into its folders.

**Fix (pick one).**
- Return the blocking commit and the reason, and let the UI offer to "drop this step". That
  sets `undoable = 0` (or `redoable = 0` on redo) on that commit, so the stack moves on.
- Resolve the cheap conflicts on revival. For example, an instance key that is taken gets a suffix,
  since `key` is a user label and not an identity.
- At the least, make `undo` skip a conflicting commit with a warning, instead of letting it
  wedge the stack.

## 5. Groups larger than 32766 commits (Medium)

`Writer._flip` builds `UPDATE commits … WHERE id IN (?, ?, …)` with one bound variable per
member. Every write of a plugin action call joins one group (`write_group`, D4). A plugin that
writes per item in a loop of more than 32k items makes a group that neither undo nor redo can
flip.

Observed: `undo of a 32800-commit group: OperationalError: too many SQL variables`.

**Fix.** Use `WHERE group_id = ?` (or `IN (SELECT value FROM json_each(?))`) in `_flip`.
`Resolver.add_commits` already uses executemany. Also consider coalescing the writes of an
action call into fewer commits.

## 6. Delta sync can miss deletes silently (Medium)

`changes_since(since)` does not know whether the tombstones above `since` still exist. Two cases
make it wrong without any signal:

- **Project open** runs `drop_tombstones(conn)`, which deletes all of them. A front that stayed
  open across a backend restart reconnects, asks `/delta?since=S`, and never learns about the
  deletes in between. Observed: `changes_since after the drop: tombstones [] instances [] sequence 4`.
- **Shared floor.** The front keeps `connection_id` in `localStorage`
  (`socketStore.ts:23`), so every tab of one browser sends the same id. `TombstoneFloor.caught_up`
  keeps the max per id, so the fastest tab moves the floor for all of them, and a background tab
  then misses deletes. Observed: `tab B delta tombstones: []`. `forget_client` on a socket
  disconnect has the same effect for a client that comes back with its old `since`.

**Fix.** Persist the drop horizon in data.db, for example a `tombstone_floor` column in
`baseline` or a one-row table, raised by `drop_tombstones`. Make `changes_since(since)` return
a `reset` flag (and the front do a full reload) when `since < floor`. Make the connection id
per tab (`sessionStorage`) or key the floor by tab.

## 7. Compaction of deleted subimages' values is quadratic (Medium)

`_AtH.subimage(id)` finds the image of a dead subimage with
`SELECT k1 FROM entity_log WHERE table_id = 8 AND k2 = ? LIMIT 1`. The only index whose prefix
is `table_id` is the primary key, so this is a scan of the whole table-8 log range, once per
subimage that has value rows to fold.

Observed (`perf_quadratic.py subimages`, half of the subimages deleted, a value on each):

```
subimages= 2000: compaction 0.04 s
subimages= 4000: compaction 0.11 s
subimages= 8000: compaction 0.34 s
subimages=16000: compaction 1.17 s
```

That is ×3 to ×3.4 per doubling. At 1M subimages (face or object detection on a large corpus),
one 5000-key fold batch would hold the write lock for minutes.

**Fix.** Add a partial index `CREATE INDEX entity_log_subimage ON entity_log(k2) WHERE
table_id = 8`. The query must repeat `table_id = 8`, as `_tag_back` does for `k3`. Or, before
folding table 8, read `k2 → k1` once from `compact_keys`/`entity_log` into a dict.

## 8. Lock contention (Medium)

Every write is `BEGIN IMMEDIATE` with `busy_timeout = 5000`. Writers come from request threads,
task threads and possibly plugin processes. Many normal operations hold the write lock longer
than 5 s. A second writer then gets `sqlite3.OperationalError: database is locked`, which the
routes do not map (500) and nothing retries.

Observed (`crash_probe.py contention`, delete of a 2000-tag list at 200k running in another process):

```
second writer: OperationalError: database is locked after 5.3s
a reader meanwhile: 2000 tags, 0 ms (WAL: not blocked)
child: long commit took 7.0s
```

Lock-holding times measured (linear unless noted):

| operation | 20k | 200k | 1M |
|---|---|---|---|
| undo whole import group | 0.19 s | 2.6 s | 16.5 s |
| redo whole import group | 0.44 s | 5.7 s | 37.5 s |
| tag → multi_tags on N cells (and undo) | 0.19 / 0.13 s | 2.7 / 1.7 s | n/a |
| delete property with 3N rows (and undo) | 0.03 / 0.20 s | 0.9 / 2.8 s | n/a |
| delete tag list (and undo), see #2 | 0.14 / 0.34 s | 6.0 / 10.8 s | 36 / 66 s |
| full compaction (many 5000-key transactions) | 0.8 s | 13.7 s | 89.5 s |

**Fix.** Funnel all in-process writes through one writer thread or queue, so they wait in line
instead of timing out. Give interactive writers a larger timeout. Map
`OperationalError('database is locked')` to 503 with retry. Fix #1 and #2 first. A bigger
`cache_size` only gave about 15 % on big writes (`perf_cache.py`: undo import at 200k 2.65 s →
2.16 s, redo 5.85 s → 5.19 s).

## 9. Per-commit O(commits) scans and /history cost (Medium)

The `commits` table has no index besides its id. Each commit runs
`UPDATE commits SET redoable = 0 WHERE active = 0 AND redoable = 1 AND author IS ?`, which is a
full scan. The undo and redo pick queries also scan, from the newest or the oldest end, as does
`stacks()`. Observed (`perf_probe.py many_commits`, 1-cell commits):

```
commits=   1000: 0.122 ms/commit, undo/redo 0.13 ms, redo-clear UPDATE alone 0.02 ms
commits=  50000: 0.516 ms/commit, undo/redo 0.43 ms, redo-clear UPDATE alone 0.65 ms
commits= 200000: 2.141 ms/commit, undo/redo 1.42 ms, redo-clear UPDATE alone 2.66 ms
```

`/history` (`get_undo_redo` + `get_commit_stats`) is called by the front after every upsert or
delete (`dataStore.ts:779`). It returns the whole stack, then groups every log row of every
commit on it. Observed (`perf_history.py`): 4 ms at 20k cells, 37 ms at 200k, 190 ms at 1M (5M
log rows), and it grows with history. Authorless commits (imports, plugins, scans) are all on the
`author IS NULL` stack.

**Fix.** Add partial indexes
`commits_undo ON commits(author, id) WHERE active = 1 AND undoable = 1` and
`commits_redo ON commits(author, id) WHERE active = 0 AND redoable = 1`. `IS ?` can use them.
Store per-commit stats when the commit is written (they never change), or paginate `/history`.
The front only needs the lengths and the last few entries.

## 10. Compaction during an open write group (Medium)

`effective_horizon` only knows about open *plugin* commits. A batched import or a plugin action
call (`write_group`) still running is invisible to it.

- If compaction ends between two batches, the next batch fails with
  `group_id 2: no such commit`. `Project` and the plugin interface catch that error
  (`is_group_error`) and start a new group, so the import becomes two undo units.
- If compaction lands between `freeze` and `end`, the next batch joins the frozen group
  (`_join_group` accepts it because it is still active). The group then straddles H: after
  compaction, undo flips only the upper half. Observed:
  `undo of the import flips [3] ; num(1)= 1 num(2)= None`, which is the partial undo that rule 11
  forbids.

**Fix.** Register open groups, for example keep their first commit id in the Project, and pass
them as `open_commits` to `compaction.compact`. Or refuse `/compact` while tasks or action calls
run. Also make `_join_group` refuse a member with `undoable = 0`.

## 11. Tag parent integrity (Medium)

`tags.parents` is only type-checked (`'ids'`). Observed: all of these are accepted, for a
non-set list:

```
self parent: True; cycle A2->A3->A2: (True, True); parent never existed (id 999999): True;
parent in another tag list: True; duplicate parents: True
```

Only set lists get `_check_set_tree`. A cycle can hang any recursive tree walk, in the front or
in plugins.

**Fix.** In the writer, require that parents are alive, in the same list, not the tag itself,
listed once, and do not form a cycle. Run the walk of `_check_set_tree` for every list, with
several parents allowed. Decide what a parent's deletion does to its children: today the dead
id stays in their `parents`.

## 12. Ids are used again after compaction (Low)

`_create` accepts an explicit id ≤ `sqlite_sequence` that has no log row. Compaction removes
the log rows of dead entities, so a deleted, compacted instance id can be created again for a
different instance. Observed: `new instance created under the old compacted id 9 -> True`.
References kept outside data.db (project.db views, saved selections, plugin state, engine slots)
would then point at the new entity. Before compaction, the same write is refused ("undo brings
it back"), so a CSV import that names a deleted id fails until compaction.

**Fix.** Keep a high-water mark per table of ids that were ever alive, or keep a commit-0 op 3
row for compacted deletes of reservable tables. Refuse an explicit id that has been used before.

## 13. Plugin commit API accepts ordinary commits (Low, latent: not wired into the app yet)

`drop_plugin_commit` and `apply_plugin_commit` recognize an open plugin commit by
`(active, redoable) == (0, 0)`. That is also the state of any undone commit whose redo a later
commit cleared. Observed:
`drop_plugin_commit(2) on an ordinary undone commit -> True; log rows 1 -> 0` (history
deleted), and `apply_plugin_commit` re-activates a superseded commit. Also, nothing cleans up
an open plugin commit leaked by a crash at project open, and `effective_horizon` stays below it
forever.

**Fix.** Give open plugin commits an explicit marker: a source prefix plus a `pending` column, or
`undoable = 2`. Drop the leaked ones at open.

## 14. `_revive` scans every purge row (Low)

For each chunk of 500 new hashes, `_revive` runs `json_extract(changes, '$.hash') IN (…)` over
the whole FILES log range. Observed (import of 10k new pictures in 4 commits): 0.16 s with 0
purge rows, 0.29 s with 20k, 0.70 s with 80k. Extrapolated, a 1M-picture import after 100k purges
would spend about a minute in it.

**Fix.** Add an expression index
`ON entity_log(json_extract(changes, '$.hash')) WHERE table_id = 14`, or a small
`purged_hashes(hash PRIMARY KEY, file_id)` side table that the writer and compaction maintain.

## 15. Non-`WriteError` failures (Low)

- `reserve_ids_through('instances', 2**63-1)` is accepted. Every later new instance then fails with
  `OverflowError: Python int too large to convert to SQLite INTEGER`. The counter cannot come
  back down through the API. Bound `last` (≤ 2^62, for example) and check its type.
- A text value with a lone surrogate (`'\ud800'`, which `json.loads` produces from `"\ud800"`)
  raises `UnicodeEncodeError` at bind time. The transaction rolls back correctly, but the route
  answers 500. `codec.encode_value` should refuse it with `ValueTypeError`
  (`value.encode('utf-8')` in a try).

## 16. Names are not checked (Low)

Folder names `..`, `../../etc`, `a/b`, `''` (for a non-root folder), a name with NUL and
`C:\evil`, and file names `../../../etc/passwd`, `''` and `a/b.jpg`, are all accepted.
"Path = root_url + names" then resolves outside the source, or to an ambiguous path. It is
not an escalation, since an API client can already add a source with any root. But a rename
or a plugin bug can corrupt the location model. Refuse `/`, `\`, NUL, `.`, `..` and the empty
name below the root.

## 17. Durability settings (Low)

Observed on a connection: `journal_mode=wal`, `synchronous=1` (NORMAL), `fullfsync=0`,
`checkpoint_fullfsync=0`, `wal_autocheckpoint=1000`, `journal_size_limit=-1`,
`cache_size=-2000`.

- WAL with NORMAL: a commit is atomic and the file stays consistent, but the last
  transactions can be lost on power loss. That is fine if it is a known choice: say it in 01 §1.
- On macOS, `fsync()` does not flush the drive cache. Without `checkpoint_fullfsync`, a power cut
  during or after a checkpoint can lose data already checkpointed, and the WAL ordering guarantee
  is weakened. Set `PRAGMA checkpoint_fullfsync = ON`: the cost is paid only at checkpoints.
- `journal_size_limit` is unset: after a big write, the `-wal` file keeps its peak size while
  connections stay open. Set it (to 64 MB, for example).

## 18. 5→6 in-place rename: untested and unchecked, but correct (Low)

Every `open_data_db` of a `user_version 5` file runs `upgrade_5_to_6`. The repo has no test for
it, and unlike `upgrade.upgrade_file` it runs no post-check (`schema_signature` compared
with a new file, `check_replay`). `test_upgrade_5_to_6.py` builds a layout 6 file with structure,
a purge, subimages with values, a set and undo/redo, turns it back into layout 5 by the reverse
renames, and opens it. Result tables, replay, schema signature, `sqlite_sequence` and
`integrity_check` are all equal or ok. A read-only open of a v5 file is refused with
`LayoutVersionError … its layout version is 5`, which is correct but could say "open it once
read-write". Suggestion: add that test to the repo and run the two checks inside the upgrade
transaction.

---

## Tested and found fine

- **SIGKILL in the middle of a multi-second undo** (`crash_probe.py kill_undo`, 200k, killed after
  1.2 s with an 8.5 MB WAL): `integrity_check` ok, replay equals the result tables, and the commit
  flags are unchanged. Nothing was half applied.
- **SIGKILL in the middle of a compaction** (`crash_probe.py kill_compact`, killed after 4 s with
  `baseline = (0, 58)` and 59 commits frozen): `resume` finishes it, `baseline = (58, None)`, and
  replay equals the result tables.
- **Compaction interleaved with writes, undo and redo between fold batches**
  (`test_correctness2.py::test_compaction_interleaved_with_writes`, 6 seeds, batch size 3): consistent
  after every batch, at the end, and after undoing everything.
- **The repo's randomized tests with 900 more seeds** (`fuzz_existing.py 1000 150`: 6 random-history
  tests × 150 new seeds, covering compaction, structure, writer, the undo model and full undo): 0
  failures.
- **Cross-author semantics**: LWW by commit id (an older commit's redo never overrides a newer
  one); an owner that dies and comes back across authors brings the other author's cell back only
  when both commits are active; deleting a tag list and undoing it restores every cell; undoing a
  `tag` → `multi_tags` conversion while another author used the new form, then redoing it, brings
  that author's rows back. Replay equals the result tables in each case.
- **Values**: empty, non-BMP and RTL text, NUL inside text, 1 MB text, int64 bounds, `1e308`, `5e-324`
  and `-0.0` all round-trip through undo and redo. `True`, `NaN` and `2**63` are refused with
  `ValueTypeError`. Weights outside 0..1, NaN, bool and str are refused. Tag names with JSON
  metacharacters are fine.
- **Readers during a long write** are not blocked (WAL).
- **`changes_since` after one write** takes 0.2 ms at 200k: its cost tracks the change, not the
  project. A full `changes_since(0)` takes 0.8 s at 200k.
- **Linear big operations** stay linear (table in #8): import, its undo and redo, dtype
  conversion, property delete and undo, and full compaction.
- **5→6 upgrade round trip** (#18).

## Notes for the Rust port

Findings #1, #2, #7, #9 and #14 come from algorithmic shapes in the Python writer, resolver and
compaction, not from Python overhead. The Rust engine would inherit them if it copies the
algorithms. #3, #4, #6 and #10 are design-level and should be settled in 01 before the port.
