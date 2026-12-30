# vectors.db TODO

The only place for what is open in `vectors.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md).

Scope: `panoptic_db/vectors/` only. The core here is new and independent: it imports only `panoptic_db/sqlite.py`, and not
numpy: vectors go in and out as bytes. The application still runs the old code, in
`panoptic_back/panoptic/core/databases/vectors/`.

Put aside, in [LATER.md](../LATER.md): maps and trees, and sharing with another project.

## Bugs of the old code

Reproduced on a new file, 2026-12-29. Those of the vectors have a test here.

1. Vectors of several sizes can be written for one type. Reading the whole type then fails.
2. A vector with a value that is not a number is accepted.
3. A vector can be written for a type that does not exist. It is not listed in `content_ids()`.
4. The id of a deleted type is given again to the next one, when it was the highest.
5. A tree stays when a vector of its type is removed, and is then shown for the new vector of that content. A tree computed
   while its vectors are replaced is stored, although it is out of date.
6. The points of erased contents stay on the maps.

## Outside the core, when the backend uses it

- A content deleted in `data.db` keeps its vectors: it can come back. When it is erased, call
  `remove_contents`.
- `clean` is a maintenance action: offer it after a type is deleted, check the free disk space before, and stop the tasks
  that write.
- After an erase, a task already running can still write vectors of the erased contents. As `data.db` accepts the id of an
  erased content for a new one, that new content would get the old vector. Remove the vectors before the id can be used again.
- A task that writes vectors must accept a refusal: the type may have been deleted meanwhile.
- Convert the old files (version 1). Their trees are dropped; for their maps, see `LATER.md`.
- The plugin SDK has its own SQL to write this file (`panoptic_plugin/db/writer.py`). It must use this code instead: its writes do
  not follow the rules here.
- PanopticML reads its vectors by `sha1`, a column that no longer exists.
