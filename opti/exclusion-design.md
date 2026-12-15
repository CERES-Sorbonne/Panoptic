# Exclusion and permanent deletion of files, instances and file sources

Status 2026-12-15: design proposal, with prototypes and measurements. Nothing in the repo was
changed. Vocabulary is layout 6 (01): a **file** is content (one row per hash, `files`), a
**path** is a location (`file_paths`, a name in a folder), a **folder** belongs to a **file
source**, an **instance** is a sample created on purpose (CSV, plugin, action). A scan creates
files and paths, never instances.

Builds on [01-sqlite-layout.md](01-sqlite-layout.md) (§3 deletes, §7 rules 7, 8, 11),
[04-moves-and-deletions.md](04-moves-and-deletions.md) (scans, missing state, *Remove from
project*), [instances-vs-images.md](instances-vs-images.md) §4.4 and §4.7 (deletes no longer
take instances; instance identity at import is the key), and the weaknesses in
[datadb-review.md](datadb-review.md) (cited as R1, R3…).

Scripts and raw results: appendix A.

---

## 0. Summary

**The problem.** Every delete is an undoable commit today (D23). The rows stay in
`entity_log`, so they cost space, and nothing remembers that the user removed them: the next
scan of the source adds the same paths again, and a CSV import creates the instance again.
The scan itself also deletes the paths and folders it no longer finds (undoably), which would
become a data loss as soon as deletes are permanent.

**The proposal: two verbs.**

| verb | what the user means | data | undo | next scan / import |
|---|---|---|---|---|
| **Exclude** | "not in my project, keep it out" | removed from the result tables by an ordinary undoable commit. Kept in the log until compaction folds that commit | yes: undo, or *Restore* from the list of exclusions | skipped, because a **rule** stays |
| **Delete permanently** | "erase it" | erased from the result tables **and** from `entity_log`, media too | no | added again as new, unless the user also ticks *and exclude* |

1. **A rule is a logged row** of a new table `exclusions` (table id 16): undoable, delta-synced,
   listed in the UI. Four kinds: a *location* in a source (a path or a folder subtree; the
   empty location is the whole source), an *absolute location* (for a source that no longer
   exists), a *content* (a hash), an *instance key*. The rule is what makes an exclusion
   survive scans. It is not what hides the rows: the exclusion commit deletes them, with the
   undoable delete machinery that exists today.
2. **Locations carry no user values** (values are on files and instances). An exclusion of a
   folder or a source therefore deletes paths and folders, undoably purges the files left with
   no path and no instance (their values stay in the log, and a later scan of the same bytes
   brings them back under their old id), and leaves instances alone (instances-vs-images §4.4).
3. **Permanent deletion is a purge, not a commit.** It deletes the rows, the rows they own,
   every `entity_log` row keyed by them, and the commits left with no log row. It writes one
   tombstone per deleted owner, as a delete does. The prototype keeps the repo's invariant
   `replay == result_rows` after the purge, after 150 random undo / redo / timeline flips of
   the commits left, after a compaction, and after 50 more flips: 9 scenarios, 2 seeds each, none
   diverged.
4. **Earlier commits that name purged rows stay undoable.** They lose only those rows. Two
   additions keep them from getting stuck on a `ConflictError`: the purge also finds rows that
   are dead now but could come back by an undo (one JSON pass over the folder and path log:
   0.2–0.3 s at 1M paths). The resolver also gets a fallback: a path whose folder or file was
   deleted for good is dead, not a conflict. Without it, the undo of a "content changed" commit
   after its old content is purged fails 21 to 24 times in 150 flips. With it, 0.
5. **Costs at 1M files** (M4 Pro, appendix A): permanently deleting a folder of 1k paths
   takes 0.23 s, a folder of 100k paths (with 90k files, 360k values and 461k log rows) 1.5 s,
   the whole source (1M paths, 4.6M log rows) 13.5 s. Excluding a folder of 100k paths takes
   2.8 s, and undoing it 3.0 s, once R1 is fixed (the quadratic `_image_used_after`; without
   the fix the review extrapolates about 1.5 h). Checking rules during a scan adds 30–55 ns per
   walked item, whatever the number of rules.
6. **Prerequisites from the review:** R1 (linear removes), R3 (compaction loses the values of a
   file revived above H: exactly the "stop excluding, rescan, compact" sequence), R14 (`_revive`
   scans every purge row). For R14, the expression index helps only with `=` lookups: the
   `IN (…)` form the code uses still scans (measured, §9).
7. **Scans must stop deleting.** A path or folder not found is marked missing (`status = 1`,
   note 04). Today `ImportSourceTask` deletes it.

---

## 1. Today

- `Writer.remove` (folders, paths, sources, instances) and `purge_files` write one undoable
  commit. Undo brings everything back (D23, D24). Rows leave `data.db` only through compaction
  (01 §7 rule 11).
- `ImportSourceTask._import` builds `old_files_by_key` from the paths **alive** in the source
  and adds every scanned item whose `(folder_id, name)` is not among them. A deleted path is not
  alive, so it comes back as a new path. Its file comes back under its old id with its values,
  because `_revive` finds the purge row by hash.
- The same task deletes the folders and paths it did not find (`delete_folders`,
  `delete_files`, in the import group). Note 04 says a scan never deletes. It only marks rows
  missing.
- The CSV importer refuses to create an instance id that has log rows (`_MISSING_DELETED`): a
  deleted instance can't be re-imported under its id. Once that id loses its log rows (after
  compaction, or a purge), the same import creates it again with the old id (R12).
- `file_sources.excludes` (a JSON list, logged as a source field) exists in the schema. No code
  writes it; the reader only decodes it.

## 2. The two verbs, per target

| target (UI) | Exclude: the commit | the rule | Delete permanently: the purge |
|---|---|---|---|
| a **folder** (folder tree) | delete the folder, its subfolders and paths; undoably purge the files left with no path and no instance | location `(source, names of the folder)` | the subtree's folders and paths (alive, and those dead in the log), the files left with no path and no instance, their values, subimages, log rows, media |
| a **file source** | as a folder, from the root. The source row stays and is shown as *excluded* | location `(source, [])` | everything of the source, the source row, its `scans`, its location rules (turned into absolute rules if *and exclude* is ticked) |
| a **path** (a file in a folder view: this copy at this place) | delete the path; undoably purge its file if nothing else holds it | location `(source, names of the path)` | the path; its file if nothing else holds it |
| a **file** (files view: this picture, everywhere) | delete every path to it; remove it from instance lists (logged, op 2); undoably purge it | content `(hash)` | every path to it, the file, its values and subimages, media; instance lists lose it |
| an **instance** | delete the instance (its values follow, as owned rows) | instance key | the instance, its values, its log rows. Its files stay when a path or another instance holds them; otherwise they are purged too (as `delete_instances` does now) |

*Excluding* never removes an instance as a side effect of a location: that is the target of
instances-vs-images §4.4. It replaces D24's `_add_file_instances` for exclusions.

*Remove missing* (the rescan report, note 04 §5.2) has nothing to exclude, since the paths are
gone from the disk. It is a permanent delete of the missing paths, with the same confirmation
(how many files lose their last path, how many values go with them). See §12 Q3.

## 3. Exclusion rules

### 3.1 What a rule keys on

| kind | key | matches | file renamed / moved on disk | copy elsewhere | content edited | folder rows recreated (unplug, re-import) | source relinked | in-app folder relink |
|---|---|---|---|---|---|---|---|---|
| 1 location | `source_id` + names from the source root (`[]` = whole source) | that path, or that folder and everything under it | **comes back** | comes back | still excluded | still excluded | still excluded (relative) | the rule is rewritten in the relink commit |
| 2 absolute location | `dtype` + absolute location (local path, IIIF URL) | any source whose tree contains it | comes back | comes back | still excluded | still excluded | n/a | n/a |
| 3 content | `hash` | any path, in any source, whose bytes have this hash | **still excluded** | **excluded too** | comes back (new hash) | still excluded | still excluded | still excluded |
| 4 instance | `instances.key` | creating an instance with this key (CSV, plugin, action) | n/a | n/a | n/a | n/a | n/a | n/a |

Combinations a UI could offer, and when they go wrong:

- **Location only** (default for folders, sources, a path picked in a folder view): stable
  and cheap. It misses a folder renamed on disk: the folder comes back under its new name. A
  scan can see this happen: the new folder's files hash to the contents the rule's commit purged (their
  hashes are in its purge rows), and the report can propose "move the exclusion" (§12 Q5).
  It is never applied silently.
- **Content only** (default for a picture picked in a files view): follows renames, moves and
  copies. It also takes copies the user meant to keep, which is usually what "this picture"
  means. An edited file is new content. The scan must read and hash the file before it can skip it (§5).
- **Location OR content** ("exclude these and wherever they appear", an option when excluding
  a folder): one content rule per file, so 100k rules for a big folder. Checking them costs
  nothing (§3.5: 31 ns per item at 100k rules), and storing them takes about 100 bytes a rule.
- **Location AND content** (only these bytes at that place): no robustness gain over location
  alone, and every rescan pays a hash for each path. Not proposed.

A location is stored as the JSON array of names, not a `/`-joined string: folder and file names
are unchecked (R16) and IIIF labels may hold `/`. The scan compares tuples of names.

### 3.2 Schema (layout 7)

```sql
-- Exclusions: what a scan, an import or a plugin must not add. Logged (table id 16): created
-- and deleted by commits, undoable, folded by compaction like any entity. Small: re-read whole
-- by a reader when one row is newer than its sequence or a tombstone 16 is (01 §7 readers rule 3).
CREATE TABLE exclusions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,          -- 1 location in a source, 2 absolute location, 3 content, 4 instance key
  source_id INTEGER,              -- kind 1: → file_sources.id
  location TEXT,                  -- kind 1: JSON array of names from the source's root ('[]': the
                                  -- whole source); kind 2: the absolute location (local path, URL)
  dtype TEXT,                     -- kind 2: the source type the location belongs to
  hash BLOB,                      -- kind 3: as files.hash
  key TEXT,                       -- kind 4: as instances.key
  created_at INTEGER NOT NULL,    -- unix ms
  label TEXT,                     -- what the UI showed (a folder path, a file name, a key), for the list
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX exclusions_location ON exclusions(source_id, location) WHERE kind = 1;
CREATE UNIQUE INDEX exclusions_absolute ON exclusions(dtype, location) WHERE kind = 2;
CREATE UNIQUE INDEX exclusions_hash ON exclusions(hash) WHERE kind = 3;
CREATE UNIQUE INDEX exclusions_key ON exclusions(key) WHERE kind = 4;
CREATE INDEX exclusions_seq ON exclusions(sequence);
```

- Table id **16** (15 is retired), key `id`, `changes` = every column but `id` and
  `sequence`, `hash` in hex as for files. The tombstone of a deleted rule is a row
  `(16, id)`.
- A kind 1 rule references its source. Purging the source purges its kind 1 rules. With *and
  exclude* ticked, the purge turns them into kind 2 rules: `root_url` plus the names gives the
  absolute location.
- `file_sources.excludes` stays in the DDL (the table-13 log format names it) and stays NULL.
  No code writes it today (checked: NULL in the test projects, no writer anywhere).

**Why not the JSON list on the source.** Each new exclusion is an update of the field, and the
log stores the whole list again (op 2 logs the changed field). Measured with the real Writer
(`rules.py json_vs_table`):

| rules added one by one | JSON list in `file_sources.excludes` | one logged row per rule |
|---:|---|---|
| 500 | 3.14 MB of log, 0.84 s | 0.031 MB, 0.06 s |
| 2,000 | 50.05 MB of log, 40.9 s | 0.124 MB, 0.24 s |

It grows quadratically. It also can't hold content or instance rules, and it dies with its
source. This answers note 04 §8 ("a JSON list or a table") and 01 §8: a table.

### 3.3 The exclusion commit

One commit, `source = 'exclude'`, author the user. It contains the rule's `Row(16, -1, …)` and
the deletes of §2, built by today's `Writer.remove` with two changes: no D24 instance
cascade for locations, and R1 fixed. Everything it removes is in its own log rows: `Delete`
rows for the paths, folders and instances, purge rows (op 3, with the hash) for the files. That
list is what *Restore* and *Delete excluded data* use (§3.4).

Measured on the 1M-file project (`perf_purge.py excl_*`, with R1 patched in as a set of the
images that the alive rows use, computed once per commit):

| exclusion | commit | its undo |
|---|---|---|
| a folder of 1,000 paths (100 instances, 1,000 files) | 0.03 s | 0.03 s |
| a folder of 100,000 paths (10k instances, 100k files) | 2.77 s | 2.96 s |

These runs still include today's D24 instance deletes. Without them the commit is smaller.

### 3.4 Undo, Restore, Stop excluding

- **Undo** right after: the ordinary undo of the exclusion commit. The rule goes, and the rows
  come back with their values.
- ***Restore*** from the list of exclusions, at any later time: flip the exclusion commit off on the commit
  timeline (`set_commit_active(c, False)`, out of order). This works while the commit exists,
  that is, until compaction folds it or a purge empties it. A `ConflictError` (R4) is shown with
  its reason, and the user can still *Stop excluding*.
- ***Stop excluding***: a commit that deletes the rule only. The backend offers a scan of the
  location. The scan adds the paths again, and their files come back under their old id with
  their values while the purge rows are still in the log (`_revive`). After compaction, they
  come back as new files without their values.
- **Contract to state in the UI:** "Excluded items can be restored until the history is
  compacted. The exclusion itself is kept forever." Compaction folds an alive rule into
  commit 0 like any entity (an op 1 row), so the rule survives every compaction.

**Rejected: rules as owners.** In this model the rule kills its matches in the resolver, the
way a deleted property hides its values, and the hidden rows keep their log forever. It would
make *Restore* always possible and the exclusion one log row. But the resolver, `replay`,
compaction (`_AtH`) and the readers would all need a third state (hidden, but not dead), path
matching inside the resolver (folder chains), and a membership cache. Hidden data would never
be reclaimed unless the user purges it. Locations carry no values, and the files' values
already survive in the purge rows, so the gain is small for that cost.

**Rejected: an `excluded` flag on rows.** Every reader would have to filter it: the engine
columns, deltas, counts, plugin reads and exports.

### 3.5 Where rules are enforced

| writer of rows | check | cost |
|---|---|---|
| scan walk (`FileSourceReader.scan`, both readers) | prune a folder whose names, or a prefix of them, are a kind 1 rule of the source or match a kind 2 rule under the root; skip a path whose names are a rule | `rules.py scan`: 1M walked items in 31–54 ms, at 10, 1k and 100k rules (one set lookup per item, folders tested once) |
| scan, new paths | after hashing, before thumbnails: skip when the hash is a kind 3 rule | 16–23 ms per 1M lookups |
| CSV import (`Importer._map_ids`) | an instance to create whose key is a kind 4 rule: reason `excluded` (next to `deleted` / `key_taken`) | one indexed lookup |
| plugin API / instance actions | same, raises `ExcludedError` (a `WriteError`) | idem |
| `Writer` (the invariant) | refuses a commit that creates a path at an excluded location or to an excluded file, a folder at an excluded location, or an instance with an excluded key | per commit: the rules of the touched sources, read once |

The writer check guards against bugs and outside writers. The scan and the importer filter
first, so the writer check never fires in normal use.

**The known hole.** A redo or a timeline flip of an old commit can bring back a row that a
newer rule matches. For example: an import is undone, its folder is excluded, then the import
is redone. Here the excluded folder is dead (deleted by the exclusion commit), so the redo hits
today's "path in a dead folder" `ConflictError`. The resolver does not evaluate rules. See §12 Q4.

## 4. Permanent deletion (purge)

### 4.1 What goes

- **Result rows:** the file sources, folders (subtree), paths, files, instances and subimages
  named or reached; their values and tag rows; the `instance_files` rows of purged instances;
  the `pending_changes` of purged paths and files; the `scans` of purged sources; the kind 1
  rules of purged sources.
- **Log rows:** every `entity_log` row keyed by them: `(13|12|11|14|10, id)`, the value and
  tag rows `(1|2|4|5|6|7, property, row)` for every property of the row's level (a primary-key
  range each), the subimages `(8, file_id, *)`.
- **Commits** left with no log row. They must go: an inactive commit with `redoable = 0`,
  `undoable = 1` and no log row looks exactly like an open plugin commit
  (`OPEN_PLUGIN_COMMITS`) and would pin the compaction horizon forever (R13).
- **Media** of the purged files' hashes (thumbnails, vectors, atlas entries), after the data
  transaction commits, unless a `files` row or a log row still holds the same hash. This is the
  same rule compaction uses.

What is written: one tombstone per purged owner that was alive (source, folder, path, file,
instance), under one new sequence, as a delete does today (owned rows need none: 01 §3).
Instances that stay but held a purged file get their `instance_files` rewritten without it and
are stamped with the sequence. Their older log rows still name the file, and the resolver
already drops a file that is gone for good from a list (`drop_gone_images`).

A purge is not a commit. For the history, it can leave one `commits` row with
`source = 'purge'`, `active = 1`, `undoable = 0`, no log row, so the history shows *who erased
what, when*. Compaction removes it like any folded commit.

### 4.2 Algorithm (prototype `purge.py`)

One write transaction, set-based SQL over temp id tables:

1. Sources → their folders; folders → their subtree (recursive CTE over `folders.parent`);
   folders → their paths.
2. **Chase** (optional, on by default): folders whose logged `parent` or `source_id` is in the
   set, until nothing is added, then paths whose logged `folder_id` is. These rows are dead now,
   deleted by an older undoable commit, but an undo could bring them back under a parent that
   no longer exists. This is one scan of the table 12 and table 11 log ranges with
   `json_extract`.
3. Files left with no path and no instance after the purge (and, with the chase, the dead files
   named by chased paths) join the set. Paths to purged files join the set. Subimages of the
   files (alive, and in the `(8, file_id)` log range) join the set.
4. Collect the commits that lose rows. Delete the log rows (the property list comes from the
   `(20, *)` log range, so deleted properties count too). Delete the owned result rows, then
   tombstone and delete the owners.
5. Rewrite the lists of the instances that keep living. Delete the commits left empty.
6. Return the hex sha1s whose media can go.

### 4.3 Earlier commits that name purged rows

A commit is a set of entity changes, so dropping some of them leaves a smaller but still
meaningful commit. Undoing it after the purge flips what is left. Three cases need care, each
tested (`test_purge.py`, appendix A):

| case | without care | handled by |
|---|---|---|
| a row deleted earlier (undoable) under the purged folder: undoing that old delete brings back a path whose folder is gone | `ConflictError`, the author's undo stack is stuck (2 refusals in 150 flips, "no chase") | the chase (§4.2 step 2) |
| an instance whose log names a purged file | none: `drop_gone_images` already drops it | the existing resolver |
| a path whose history names a purged file: content changed in place (E6, `file_id` F → G), then F deleted permanently; undoing the E6 commit points the path back at F | `ConflictError` 21 to 24 times in 150 flips: the E6 commit is on top of the stack and every undo picks it (R4) | the **fallback**: a path whose folder or file is gone for good (no row and no log row) resolves dead, and a folder whose parent or source is gone for good also does. `replay` gets the same rule. With it: 0 refusals, `replay == result_rows` |

"Gone for good" is already the resolver's notion for files in instance lists
(`_Owners.image_gone`, replay's `known_images`). The fallback extends it to the structural
references of paths and folders. It is cheap: an indexed lookup per resolved path or folder. It
also covers rows that compaction erased. In the E6 case, undoing the content change now removes
the path. The next scan adds it again with its current bytes. This is the closest
undo there is to "go back to content that no longer exists".

After a purge, compaction is unchanged: in every scenario the run compacts to the newest commit
but three, checks `replay == result_rows`, and runs 50 more flips. All passed.

### 4.4 Cost

`perf_purge.py` on projects built through the real Writer (`build.py`): N files, one path each,
in folders of 1,000 under groups of 100 folders, three file properties on every file (number,
`tag`, `multi_tags`), N/10 instances with a value each, an older undoable folder delete, 20
edit commits and an instance re-pointing commit in the history. Timings are inside one
transaction.

| project | purge | paths | files | log rows deleted | time | of which chase |
|---|---|---:|---:|---:|---:|---:|
| 100k | one folder | 1,000 | 900 | 4,701 | 0.03 s | 0.02 s |
| 100k | every folder (= the source) | 100,000 | 90,100 | 471,484 | 1.24 s | 0.03 s |
| 100k | 10,000 instances | – | – | 19,834 | 0.06 s | 0.02 s |
| 1M | one folder | 1,000 | 900 | 4,616 | 0.23 s | 0.21 s |
| 1M | a group (100 folders) | 100,000 | 90,000 | 461,009 | 1.52 s | 0.22 s |
| 1M | the whole source | 1,000,000 | 900,100 | 4,612,415 | 13.47 s | 0.30 s |
| 1M | 10,000 instances | – | – | 20,034 | 0.26 s | 0.21 s |

Files held by an instance are kept: the target semantics, instances keep their files. The cost
is linear. The chase is a fixed 0.2–0.3 s at 1M paths, because it scans the table 11 log range
once. An index `entity_log(json_extract(changes, '$.folder_id')) WHERE table_id = 11` would
make it proportional to the purge. That is not needed at this size.

### 4.5 Lock time

13.5 s for a whole 1M source is longer than `busy_timeout` (R8). A purge does not need to be
atomic as a whole: each folder's purge leaves a consistent file, and nothing undoes a purge.
So a large purge runs as a **task** in batches (for example one leaf folder, or 50k paths, per
transaction), deepest folders first, then the source row. A marker (the source's `metadata`
gets `purging: true`, or a one-row table) lets project open finish a purge a crash
interrupted. The UI hides the source from the first batch on.

### 4.6 Space

SQLite does not shrink the file by itself. `data.db` is created with `auto_vacuum = NONE` (the
default, `FILE_PRAGMAS` sets none).

| project | after purging 100k paths | free pages | after `VACUUM` | `VACUUM` time |
|---|---|---:|---|---:|
| 100k files | 69.6 → 69.7 MB | 6,827 (56 MB) | 11.6 MB | 0.03 s |
| 1M files | 711.2 → 711.2 MB | 6,893 (56 MB) | 585.9 MB | 1.34 s |

Proposed: new files get `PRAGMA auto_vacuum = INCREMENTAL` (before the first table, with
`page_size`), and a large purge or compaction ends with `PRAGMA incremental_vacuum`. Existing
files switch with one `VACUUM`, offered in the project settings ("reclaim space") together
with compaction.

### 4.7 Ids are never used again

A purge removes an id's log rows, so the writer's test "an explicit id ≤ the counter with log
rows is refused" no longer protects it. That is R12, which compaction has already. Only one
writer accepts ids chosen by the caller: the CSV import of instances by `id`. Proposed:

- the importer identifies instances by `key` (instances-vs-images §4.7). A re-imported key gets
  a fresh id, never the old one;
- `Writer._create` refuses an explicit id at or below the table's counter unless the same
  call reserved it (`reserve_ids_through` returns the counter before the reservation, and the
  call passes it on). This needs no new table. A `retired_ids(table_id, lo, hi)` table of id
  runs would be the alternative if a caller must create old ids later. Purges of imported
  folders leave few runs, because their ids are contiguous.

### 4.8 Media, plugins

- Media: the purge returns the hashes. The backend deletes their `media.db` rows after the data
  transaction, as `Project.compact` does (`delete_media_for_sha1s`). A crash in between leaves
  only unused media.
- Plugins: after the purge, the backend calls `on_purge` (note 09 §4) with the purged file,
  subimage **and instance** ids. Instance ids are new: today the hook only names images. The
  plugin cleans its own stores. Plugin-held ids then point to nothing, and are never used again
  (§4.7).
- Note 09 says "a permanent delete of any row a call wrote makes the whole call impossible to
  undo". With §4.3 that is no longer true: the call stays undoable for what is left. Edit 09.

## 5. Scan changes

1. **Missing is a state.** A path or folder not found gets `status = 1` (observed state, no
   commit), as note 04 says. `ImportSourceTask` stops calling `delete_folders` /
   `delete_files`. With permanent deletes, an unplugged disk would otherwise erase a source.
2. **Rules prune the walk** (§3.5). The local walk does not descend into an excluded folder,
   which saves the disk reads. IIIF does not fetch an excluded collection or manifest.
3. **Content rules** are checked after hashing and before thumbnails. An excluded file is never
   stored, so the next scan sees its path as new and reads it again. An optional observed cache
   `exclusion_hits(source_id, location, size, mtime)` would skip it without a read while size
   and mtime match. It is not logged and can be rebuilt freely.
4. **The report** lists "N skipped by exclusions", per rule, so a user who wonders why a file
   is missing finds the rule.

## 6. Delta sync and history

- **Exclusion commit:** a commit like any other. Tombstones for the removed paths, folders and
  files, the rule as a new `exclusions` row. Undo and *Restore* are flips.
- **Purge:** tombstones under one sequence, then `data.changed` with `history` set (commits
  vanished or shrank), as compaction already does (note 08 §4). The front reloads after
  structural deletes today (`'reload': True`), so instances need nothing new.
- **Rules:** a small table, re-read whole when one row is newer than the reader or a tombstone
  16 is.
- R6 (tombstones dropped at open, a floor shared by the tabs of one browser) applies to purges
  as to any delete. A large purge makes a missed delete more likely, so R6's `reset` flag is
  worth doing first.
- `/history` and `/commits`: exclusion commits show as *Excluded folder X* and are filterable
  by `source = 'exclude'`. A purge shows as a row that can't be undone, *Deleted permanently:
  folder X (1,000 files, 3,000 values)*.

## 7. UI

- **Context menus** (folder tree, source list, grid selection in the files and instances
  views): *Exclude from project* (reversible, no confirmation) and *Delete permanently…*.
- ***Delete permanently* dialog:** what goes (paths, files that lose their last path, values,
  instances, media size), and a checkbox *Also exclude, so scans and imports don't add them
  back*. It is ticked by default when the location is still on disk.
- **Exclusions panel** (project settings, and a filter in the source panel): one row per rule,
  with its kind, label (thumbnail for content rules while media exists), source, date and
  author, and what its commit removed. Actions:
  - *Restore*, while the exclusion commit exists;
  - *Stop excluding*, then an offer to rescan that location;
  - *Delete the excluded data now*, which purges the ids that the exclusion commit removed and
    keeps the rule.
- **Excluded sources** stay in the source list, greyed, with *Restore* / *Stop excluding*.
- Buttons get their descriptions through `WithToolTip`, and counts use `.num` (project UI rules).

## 8. Plugins

- Reads: excluded and purged rows are gone from the result tables, so plugins see nothing new.
- Writes: creating an instance with an excluded key, or a path or folder at an excluded
  location, raises `ExcludedError`. The SDK gets `is_excluded(kind, …)` so a plugin can filter
  first. Values on an excluded (undoably purged) file are already refused ("not alive").
- `on_purge` gains instance ids (§4.8).
- The schema change goes to the SDK copy through `tools/sync_layout3.py`. An older SDK refuses a
  layout 7 file at open (layout version check), which is the safe outcome.

## 9. Findings of the review this design depends on

| R | why it matters here | status in the prototype |
|---|---|---|
| R1 quadratic remove | every exclusion of a folder or source is a remove | patched in scratch (`perf_purge.py`): a set of used images, built once per commit. 100k paths in 2.8 s |
| R3 compaction drops values of a file revived above H | "exclude, stop excluding, rescan" revives files. Compacting between the exclusion and the rescan loses their values for good | not fixed; must be fixed first (the review gives the fix) |
| R4 one conflicting undo blocks the stack | *Restore* is an out-of-order flip; purges create gone references | the §4.3 fallback removes the purge-made conflicts; *Restore* reports a conflict instead of retrying |
| R6 delta misses deletes | purges write many tombstones | unchanged |
| R10 compaction during an open group | the same holds for a purge: it must not delete commits of an import or plugin call still running (`_join_group` would fail) | purge refused while a task writes to the same source; open groups registered as R10 proposes |
| R12 ids used again | purges remove log rows | §4.7 |
| R13 open plugin commits told apart by "no log row" | a purge that leaves empty commits would fake them | the purge deletes emptied commits |
| R14 `_revive` scans every purge row | exclusion relies on revival | measured below |

R14, measured (`rules.py revive`, 10k new hashes looked up among P purge rows):

| P | today (`json_extract … IN (…)`, chunks of 500) | expression index, same `IN` query | expression index, one `=` query per hash | side table `purged_hashes(hash PRIMARY KEY)` |
|---:|---:|---:|---:|---:|
| 20,000 | 124 ms | 123 ms | – | 2.7 ms |
| 200,000 | 1,125 ms | 1,106 ms | 8.3 ms | 5.3 ms |

The planner reports a `SEARCH … USING COVERING INDEX` for the `IN` form, yet the time grows with
P. The time drops only with one `=` per hash. Proposed: the partial expression index
`ON entity_log(json_extract(changes, '$.hash')) WHERE table_id = 14` (95 ms to build at 200k),
queried with one `=` per hash. Unlike a side table, it is never out of date after an undo, a
redo or a compaction.

## 10. Migration (layout 6 → 7)

In place, one transaction, like `upgrade_5_to_6`:

1. `CREATE TABLE exclusions` and its indexes; table id 16 in `table_ids` and in the SDK.
2. The `_revive` expression index (§9). New files also get `auto_vacuum = INCREMENTAL` (§4.6).
3. `file_sources.excludes`: no project holds a value (no code ever wrote one). If one is found,
   each entry becomes a kind 1 rule under commit 0.
4. History: the undoable deletes already in the log stay undoable. They are ordinary commits.
   Nothing is purged by the upgrade. Projects whose scans deleted missing paths (the current
   `ImportSourceTask`) keep those commits. A one-time action, *Erase deleted rows from the
   history*, purges every row that is dead in the result tables and that no active commit
   created after its delete. It is optional and the same as compacting those entities.
5. v2 → layout migration: no concept to carry over. The new table starts empty.
6. Post-check, as `upgrade.upgrade_file` does and R18 asks: `schema_signature` and
   `check_replay`.

## 11. Implementation steps

1. R1, R3, R14 (§9), each with its test. The fallback of §4.3 in resolver and replay, with the
   E6 test.
2. Layout 7: `exclusions`, table id 16, writer fields, resolver, replay, compaction (a rule is
   an ordinary entity), reader (`exclusions()`), delta. Upgrade with post-check.
3. `Writer.exclude(target, rule)`: one commit, the rule plus today's remove without the D24
   cascade. Writer invariant checks (§3.5).
4. `purge.py` in the layout package: the prototype plus batching (§4.5), the purge record
   commit, media, `on_purge`, emptied commits, kind 1 → kind 2 rules.
5. Scan: missing as state, walk pruning, content check, report counts. Importer: key
   identity, reason `excluded`.
6. Routes, then front: menus, dialog, exclusions panel, history labels.
7. Notes: 01 (§3 deletes, §7 rule 8, §8 *Deleting a folder*), 04 (§5.4, §6.2, §8), 09
   (`on_purge`, "no partial undo").

## 12. Open questions

- **Q1. Exclude a file held by instances.** The proposal removes it from their lists (logged,
  undoable) and leaves instances with no file alive. Alternative: refuse, and ask to exclude
  the instances too. Proposed: remove, and show the count in the confirmation.
- **Q2. Excluding an instance**: also exclude its files' contents? Proposed: no by default (an
  instance is a sample; its picture may belong to the project for other reasons), as a checkbox.
- **Q3. *Remove missing***: a permanent delete (proposed: the paths are gone from the disk),
  or an undoable remove without a rule (today's behaviour)? If permanent, are files that lose
  their last path and have user values kept as orphans (note 04's trash), which needs a
  "no path, no instance" view, or purged after confirmation?
- **Q4. Redo bringing back an excluded match** (§3.5, the hole). Options: accept it, since the
  next scan or a "check exclusions" action removes the match with a new exclusion-style commit;
  let the resolver evaluate rules for born paths (rules as owners, partly; §3.4 rejected the
  full version); or refuse the flip, which wedges the stack (R4). Proposed: accept, and have the
  scan report matches it finds alive.
- **Q5. A folder renamed on disk**: propose moving the location rule when a new folder's
  contents match the hashes the rule's commit purged (a threshold, say 90%)? It is cheap,
  because the scan hashes new files anyway.
- **Q6. Name patterns** (`.DS_Store`, `@eaDir`, `*.tmp`) as a fifth kind, per source or global?
  They are cheap to check, the same set and glob test per item, and many scans want them. Out of
  scope for the first version.
- **Q7. Retention**: should compaction skip exclusion commits younger than N days, so
  *Restore* keeps working for a while whatever the compaction horizon? This would be a
  `effective_horizon` rule like the open groups.
- **Q8. History record of a purge**: a `commits` row (`source = 'purge'`, no log rows) or a
  separate audit table that compaction never touches?

---

## Appendix A. Experiments

Directory (scratchpad, can be wiped: copy it to keep it):
`/private/tmp/claude-501/-Users-david-Panoptic/c224eda8-1cef-4203-b1be-906564d20c89/scratchpad/exclusion/`

| script | what it does |
|---|---|
| `build.py OUT N` | builds a project through the real `Writer` (see §4.4 for the shape); writes `OUT.json` with the ids. 100k in 4.8 s, 1M in 49 s (711 MB) |
| `purge.py` | the purge prototype (§4.2), set-based SQL on the real schema |
| `test_purge.py [--tolerant] [seeds]` | 9 scenarios on a 5k project: purge, check `replay == result_rows`, 150 random flips (undo / redo of both stacks, timeline flips) checked after each, compaction, 50 more flips. `--tolerant` installs the §4.3 fallback (`tolerant.py`) in the resolver and in replay. `ONLY=<text>` runs the matching scenarios |
| `tolerant.py` | the fallback, as a monkeypatch of `resolver._ALIVE` and `replay.replay` |
| `perf_purge.py BASE [cases]` | purge and exclusion timings, `VACUUM` (§3.3, §4.4, §4.6). Patches R1 for the exclusion cases |
| `rules.py scan / json_vs_table / revive` | rule check cost, JSON list vs table, `_revive` lookups (§3.2, §3.5, §9) |

How to run (no pytest needed):

```
X=/private/tmp/claude-501/-Users-david-Panoptic/c224eda8-1cef-4203-b1be-906564d20c89/scratchpad/exclusion
PY=/Users/david/Panoptic/panoptic_back/.venv/bin/python
cd $X && $PY build.py base5k.db 5000 && $PY test_purge.py 2 && $PY test_purge.py --tolerant 2
$PY build.py base1m.db 1000000 && $PY perf_purge.py base1m.db leaf group source inst10k excl_leaf excl_group vacuum
$PY rules.py scan; $PY rules.py json_vs_table; $PY rules.py revive
```

Results files in the same directory: `tolerant_all.txt`, `tolerant_compact.txt`,
`perf_100k.txt`, `perf_1m.txt`, `rules_scan.txt`, `rules_json.txt`, `rules_revive.txt`.

Correctness runs (5k project, `test_purge.py`):

| scenario | log rows | default resolver: diverged / conflicts in 150 flips | with fallback, then compaction + 50 flips |
|---|---|---|---|
| content changed (E6), old content purged | 37,163 → 37,156 | 0 / 21–24 | 0 / 0, ok |
| dead folder purged without the chase | 37,163 → 37,161 | 0 / 2 | 0 / 0, ok |
| live leaf folder | → 30,527 | 0 / 0 | 0 / 0, ok |
| dead leaf folder (deleted earlier, undoable) | → 30,161 | 0 / 0 | 0 / 0, ok |
| group folder (live and dead subfolders) | → 3,728 | 0 / 0 | 0 / 0, ok |
| whole source | → 3,726 | 0 / 0 | 0 / 0, ok |
| 100 instances | → 36,929 | 0 / 0 | 0 / 0, ok |
| 100 files held by instances | → 36,438 | 0 / 0 | 0 / 0, ok |
| source and every instance | → 71 | 0 / 0 | 0 / 0, ok |

"Diverged" means `replay != result_rows` at some point. It never happened. A conflict is a
refused flip, and the file stays unchanged.
