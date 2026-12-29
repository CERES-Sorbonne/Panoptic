# project.db TODO

The only place for what is open in `project.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md), and its `[D]` marks are removed there.

Scope: `panoptic_db/project/` only. The core here is new and independent: it imports only `panoptic_db/sqlite.py`. The
application still runs the old code, in `panoptic_back/panoptic/core/databases/project/`.

## To decide

The code follows the proposed answers.

- **D1. What is kept of a scan?** The old file has three more tables, which the application never writes: the files whose
  content changed (`pending_changes`), and the scan that found each file and folder (`path_scans`, `folder_scans`).
  *Proposed:* only the result of each scan. `data.db` says that a file never changes and that an image edited in place is not
  detected, so there is nothing to put in `pending_changes`; the two others go with a status of the files that no longer exists.
  *Other:* keep which scan found each file, to show "new since the last scan".
- **D2. Flags.** `tag_cells_checked` is left out: it marks a repair of an old `data.db`, which the new one does not have.
  `thumbnails_dirty` is now `thumbnails_missing`. *Other:* keep them as they were.

## Bugs of the old code

Reproduced on a new file, 2026-12-29. Each has a test here.

1. A tab can be taken over by another user.
2. A flag accepts any value: `'maybe'` is on.
3. Finishing a scan that does not exist is accepted, and so is any number as scan mode or decision.

## When the contract is approved

- Delete `README.md` of this folder: the contract replaces it.

## Outside the core, when the backend uses it

- Convert the old files (versions 1 to 3). The project id must be kept: `media.db` and `vectors.db` files prepared for another
  project name it.
- Move the access of the IIIF sources and the result of the last import here: they are in the `metadata` and `sync_status` of the source, in `data.db`.
- A new project has no name until the application gives it one.
- A copy of a project folder has the same project id as the original.
