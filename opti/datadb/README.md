# data.db

`data.db` is the SQLite file that holds a project's annotated data: contents, files, folders,
file sources, instances, subcontents, properties, tags, their values, and the history of every
change. This folder is its whole documentation:

- **README.md** (this note): the terms, the rules, what each action does to the data, and what is not measured yet.
- **[layout.md](layout.md)**: the format. Tables and indexes (§3), the encoding of each
  property type (§4), measurements (§5), rejected options (§6) and the rules every reader and
  writer follows (§7). Code comments cite it as `layout §N`.

The engine is the package `panoptic_datadb/` (its own `pyproject.toml`, standard library only):
the SQLite file rules (`sqlite_file`), the format (`schema`, `table_ids`, `codec`), the writer, the
resolver, the readers, the plugin API and the API adapters (`adapter`, `adapter_writes`). The
backend and the plugin SDK both depend on it and import it; each binds the adapters to its own
API structs (`panoptic.core.databases.datadb.api`, `panoptic_plugin.db.api`). Compaction, erase,
vacuum, file reads, replay, integrity checks and migration are backend-only, in
`panoptic_back/panoptic/core/databases/datadb/`. The other files of a
project (`project.db`, `media.db`) are in [02-storage.md](../02-storage.md).

## 1. Terms

| Term | Meaning | Code |
|---|---|---|
| **content** | A picture, known by its hash: one per hash. Carries values, tags and vectors. | table `contents` (14), `content_id`. The HTTP and plugin APIs call it *file* (property mode `'file'`, the file level, the API's `file_id`). |
| **subcontent** | A zone of a content (a face, an object, a crop) that is a content of its own, with its own values. Its zone is in `content_zones`. | `contents` row + `content_zones` row |
| **file** | A content at a place on disk: a folder and a name. Several files can hold one content (copies). | table `files` (11), `file_id` |
| **folder**, **file source** | Where files are. A source has a root URL and one root folder; a folder has a parent and a name. | `folders` (12), `file_sources` (13) |
| **instance** | A sample, known by its id. Holds an ordered list of contents, each with the file it was taken from as a hint. Two instances of one content are two samples, never duplicates. | `instances` (10), `instance_files` |
| **commit** | One user action: a set of writes, undoable as one. Writes are logged in `entity_log`. | `commits`, `Writer.commit` |
| **sequence** | The counter every write takes. Readers catch up with "what changed since sequence S". | `sequence` |
| **dead row** | A row with `deleted = 1`. It keeps its id and its keys. Every reader filters `deleted = 0`. | `deleted`, `reader.dead_rows` |
| **delete** | Removing anything from the project, by any action (the UI's *delete*, *remove* and *exclude* are all this). An `op` 3 in a commit: undoable; the object becomes a dead row and keeps its id, its keys and its history. | `Delete`, `Writer.remove` |
| **erase** | Forgetting for good, outside commits, with no record kept: the row, its log rows and the rows that hang on it go. Not undoable. The erase returns the ids of the contents it erased; the project then drops their images and vectors from `media.db` and `vectors.db`. | `erase_deleted`, `erase_commit`, compaction |
| **missing** | An observation, not a delete: a scan did not find the file or folder. | `files.status`, `folders.status` = 1 |
| **compaction** | Folds the history up to a commit into commit 0, the baseline. Those commits can no longer be undone. | `compact`, `baseline` |

Only *delete* and *erase* name a removal: no *purge*, no *tombstone*, no *exclusion rule*.

## 2. Rules

1. **An id or a key is never created twice while a row holds it.** A row holds its id and its
   unique keys (instance key, file and folder location, content hash) alive or dead. A create
   on a held id or key is refused. Only undo and redo bring a dead row back.
2. **Erasing frees.** An erased row is gone, so its keys are free: the same picture found again
   gets a new id. Its id is never handed out again by a reservation (the AUTOINCREMENT counter
   never goes back), but a create that names it explicitly (a CSV row, a plugin) takes it.
3. **Every delete is a commit, undoable.** Deleting is all the app does by default.
   Compaction keeps deleted objects as deleted; only an explicit erase removes them.
4. **A content lives without instances, an instance does not live without contents.** Deleting
   an instance never touches its contents. A deleted content leaves every instance list, and an
   instance left empty is deleted in the same commit.
5. **A file delete says the content, or that copy of it, is not wanted.** A content left with
   no alive file is deleted in the same commit (erased, when the files are erased), even when an
   instance holds it (rule 4). An instance whose content has another file keeps it, with its hint
   to the deleted file. A missing file is not a deleted file: it stays, marked missing.
6. **Scans infer nothing, and no rules exist.** A scan adds the files it finds at new places,
   marks missing the ones it does not find, and never deletes, moves or renames anything. A
   deleted file stays deleted: the scan skips its place and reports it. A deleted content found
   again (same hash) is skipped and reported too. There are no exclusion rules: excluding is
   deleting.
7. **A scan creates no instance.** Instances come from explicit actions: *create instances
   from files*, a CSV import, a plugin.
8. **The CSV importer addresses instances by id.** A row with a new instance id and a file
   creates that instance; a row with an existing id writes to it. Rows keyed by path or file id
   write content values and create no instance.
9. **Erases leave no record.** Nothing remembers that an object existed once it is erased.

## 3. What each action does

| Action | Data | Undo |
|---|---|---|
| Edit a value, add or remove a tag | a commit: the cell changes; a cleared cell becomes a dead row | yes |
| Delete an instance | a commit: the instance becomes a dead row; its values and list go with it (owned rows); its contents stay | yes |
| Delete files, a folder, a file source | a commit: each file, folder and source becomes a dead row. Contents left with no alive file are deleted in the same commit, as below. | yes, in one step |
| Delete a content | a commit, never refused: its files are deleted, it leaves every instance list, and an instance left empty is deleted. Its thumbnails and vectors stay. | yes, in one step |
| Delete a property, tag, tag list, property group | a commit: one dead row; the values it owns go with it, or stay hidden (tags) | yes |
| Delete subcontents (a detector rerun) | a commit: one dead row per subcontent | yes |
| Undo or redo | flips a commit; the touched rows are resolved again from the log. Refused only when a unique key it gives back is held by another row. | redo / undo |
| Rescan | new files are created; files not found are marked missing (no commit, no undo); nothing is deleted | missing status is not undoable |
| Compaction up to commit H | commits ≤ H are folded into commit 0. Deleted objects stay deleted, as markers. Objects whose creation was undone are erased. Alive contents that nothing uses are erased. | no |
| *Erase deleted* | erases the deleted objects (all, or the ones named), with what they own and what refers to them; the project drops the images and vectors of the erased contents | no |
| *Erase commit* | removes one commit as if it had never been written; what only it created is erased | no |
| Dead-cell erase | removes dead value and tag cells every connected front has seen, and all of them at project open. Changes nothing a reader sees. | n/a |
| `vacuum` | removes the hidden rows of dead tags; the log rebuilds them if the tag comes back | n/a |

Every erase stores in `erasure.horizon` the sequence a front must have reached to follow it by
delta: its own when it changes what readers see, else the one of the last delete it removed. The
fronts behind it get `reset` from their next `/delta`, and they reload; the others notice nothing.
`erasure.count` moves on every erase that rewrites the history.

## 4. Large-operation measures

The 1M-subcontent delete and its undo, the log size after compacting at 90% of the commits,
and the latency of a UI write during a 1M-row plugin commit are measured in layout §5
(*Large operations*), with the problems they show.
