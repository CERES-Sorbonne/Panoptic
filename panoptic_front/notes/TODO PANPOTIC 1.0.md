
# TESTS

## HOME
creer projet
install main plugin
install plugin
file explorer


## Project
importer source filesystem
importer source iiif
delete source






supprimer instance par defaut:

changer image en file
faire une table qui lie potentiellement plusieurs path a un file.
avoir une table sha1 to id pour pouvoir utiliser des images_id integers.

adapter les routes pour query les images par image_id


la vue instance doit pouvoir montrer rien

pouvoir creer des instance la ui ?
pouvoir supprimer des instances ?
pouvoir fusionner des images ??





**Fixed:**

- **#15 (ids can brick a table):** ids are now capped at 2**62, for both reservations and explicit ids in a Create. `/allocate` takes at most 1M ids per call. The SDK no longer builds a list of every reserved id just to keep the first one. I added a test.
- **#16 (Windows names):** on Windows, folder and file names containing `\` or `:` are refused. They stay allowed on macOS and Linux.
- **#17 (durability):** added `checkpoint_fullfsync = ON` and a 64 MiB `journal_size_limit`.
- **#8 (lock errors become 500s):** partly fixed. The busy timeout is now 30 s instead of 5 s, and "database is locked" returns a 503 with Retry-After on the routes that use `_write_errors`. There is still no writer queue, and the front doesn't retry automatically.
- **#6 (delta sync misses deletes):**
    - The backend now tracks how far dead cells have been erased, from project open and from each cleanup.
    - A `/delta` call older than that answers `{reset: true}`, and the front reloads.
    - `since=0` is never treated as out of date, because a client at 0 holds no rows yet.
    - The connection id is now per tab (sessionStorage), so tabs no longer share one floor.
- **#10 (compaction splits a write unit):**
    - Compaction now reads the open units inside its own write transaction.
    - While a unit's first commit is being written, it already counts as open.
    - Threads that share a unit write that first commit one at a time, so they can't each start a group.
    - I also found a related gap: the CSV import's group was never registered as open, so a compaction could split it. That's fixed too.
    - Added a test.
- **Report rows:** I rewrote the status table in [opti/datadb-review.md](vscode-webview://0hcv80j2566k0v6aniaqgm0kh2s3qbebclujnailkphoog59sphi/opti/datadb-review.md) to match the current code, including #13, #14 and #7, which describe code that no longer exists.

Two existing tests expected the old 5 s timeout, so I updated them to 30 s.

**Where I need you:**

1. **#4 (one conflicting undo blocks the whole stack):** should undo skip the blocked commit with a warning and undo the next one, or should the 409 name the blocked commit so the UI can offer to drop it? I lean towards the second, because skipping silently changes what Ctrl+Z means.
2. **#12 (compaction frees ids):** when a create is undone and then compacted, the id can be created again. Do we keep a marker in commit 0 so decision E holds, or change decision E to allow it? The marker means one extra log row per freed id, and it touches compaction.
3. **#9 (/history cost):** either store stats per commit when it is written (a schema change, so it needs an upgrade step), or have `/history` return only the stack lengths and the last N entries (a smaller change to the API and the front). Which do you want?
4. **#8 (remaining part):** do you want a real single writer queue, or is the 503 plus a retry in the front enough?