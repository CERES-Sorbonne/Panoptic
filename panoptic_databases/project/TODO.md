# project.db TODO

The only place for what is open in `project.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md).

Scope: `panoptic_databases/project/` only. The core here is new and independent: it imports only `panoptic_databases/sqlite.py`. The
application still runs the old code, in `panoptic_back/panoptic/core/databases/project/`.

Nothing is open in the core. What is left is for the backend.

## Bugs of the old code

Reproduced on a new file, 2026-12-29. The first has a test here; the others cannot happen any more.

1. A tab can be taken over by another user.
2. A flag accepts any value: `'maybe'` is on.
3. Finishing a scan that does not exist is accepted, and so is any number as scan mode or decision.

## Measured

The selection of a tab, 2026-12-30, M2: 1M ids are written in 147 ms and read in 51 ms, 5M in 741 and 288 ms. The old code writes
it again at each change of the state of the tab.

## Outside the core, when the backend uses it

- The owners of settings today: a user id, `plugin.<name>`, and `system` for the application. Two flags become settings of
  `system`: `thumbnails_dirty` (contents lack small images) and `erase_pending` (an erase is not finished in `media.db` and
  `vectors.db`). `tag_cells_checked` goes: it marks a repair of an old `data.db`.
- **Scans.** Only a scan of what was already imported is recorded: in a first import everything is new, and `data.db` has it.
  The number of new files goes into the result. Give as missing only files in the folders that were read.
  A source that cannot be reached is a failed scan: no file is flagged.
  Never run two scans of one source at once. A deleted file is not missing: leave it out. `sync_status` goes.
- When a source is erased from `data.db`, call `remove_source`. When files are, call `remove_files`.
- Never send the secrets to the interface, only that there are some, nor write them to a log. When a source moves to another
  server than the `host` of its access, ask before sending the credentials there.
- To share a project without its secrets, remove `auth` and `headers` in the copy.
- Move the access of the IIIF sources here: it is in the `metadata` of the source, in the old `data.db`, whose history keeps
  every old password.
- The interface sends the state and the selection of a tab together: send the selection only when it changes.
- Convert the old files (versions 1 to 3), and keep the project id.
- An old project without a name needs one when it is converted. A copy of a project folder has the same id as the original.
