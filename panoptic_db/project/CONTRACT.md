# project.db contract

**Draft, not approved.** `[D1]` marks a line that depends on a decision still open in [TODO.md](TODO.md). It is written
with the proposed answer. The marks go when David decides.

What `project.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

## 1. What it stores

The settings and the interface state of one project, and what is only true of one computer.
Never in it: anything that describes an image (`data.db`), and the users themselves (`panoptic.db`).

| Object | What it is |
|---|---|
| project | its id, name and description. The id is random, made with the file, and never changes |
| flag | work still to do, on or off: `thumbnails_missing` (contents lack images) and `erase_pending` (an erase is not finished in `media.db` and `vectors.db`) `[D2]` |
| tab | a tab of the interface: its user, its state and its selection. The core does not look inside |
| setting | a value stored by owner and key. An owner is a user, a plugin (`plugin.<name>`) or `system` |
| source access | how to reach a source that needs it: host, authentication, headers, and what is not secret |
| scan | one scan of a source: start, end, error, and the number of files found, imported, failed, missing and skipped, and of folders not read `[D1]` |

Sources are known only by their id in `data.db`. States, selections, settings and the parts of an access are JSON values.

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted: a
   value that JSON would change is refused. Deleting something that is already deleted is accepted.
3. **Only the flags named here exist.** Another name is refused.
4. **A tab belongs to one user, for good.** A write for another user is refused.
5. **Setting some values of an owner leaves the others.** An empty value removes the setting.
6. **The secrets of a source are in clear.** Who gets the file gets the access. They are never in an error message, and
   the application never sends them to the interface nor to a log.
7. **An access is given for one host**, and written whole: what is not given is emptied. When a source moves to another
   server, the application asks before it sends the credentials there.
8. **A scan is finished once.** One that has no end is running, or was interrupted.
9. **When a source is erased** from `data.db`, the application asks for its access and its scans to be removed.
10. **`project.db` reads no other file**, and only this code writes it.

## 3. Operations

| Operation | Does |
|---|---|
| `set_project(name, description)` | sets both |
| `set_flag(name, on)` | switches a flag |
| `put_tab(id, user, state, selection)` | writes a tab, new or not |
| `delete_tab(id)` | deletes a tab |
| `set_settings(owner, values)` | sets or removes some values of an owner |
| `set_source_access(source, access)` | sets how to reach a source |
| `start_scan(source)` | a new scan; returns its id |
| `finish_scan(id, error, numbers)` | writes the result of a scan |
| `remove_source(source)` | removes the access and the scans of a source |

Reads: the project, the flags that are on, one tab, the tabs of a user, the settings of an owner, the access of a source,
the scans of a source.

## 4. Not in the core

Scanning, the name given to a new project, the default settings, and hiding the secrets from the interface.
A file of an older format is refused: converting it is a separate step.
