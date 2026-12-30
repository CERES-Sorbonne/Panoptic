# project.db contract

What `project.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

## 1. What it stores

The identity of a project, and small values kept for the application. The core does not look inside these values.

| Object | What it is |
|---|---|
| project | its id, name and description. The id is random, made with the file. The name is never blank; the description can be an empty text |
| setting | a JSON value, by owner and key. The owner is a text given by the caller |
| tab | a user (a text given by the caller), a state, and an optional selection: two JSON values |
| source access | how to reach a source: a host, and three optional JSON objects: authentication, headers, and settings, which are not secret |
| scan | one scan of a source: its start, its end and a result (a JSON object) or an error |
| missing file | a file of a source that is missing now |

A source and a file are only numbers given by the caller.

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted.
   Invalid:
   - an id of a source, a scan or a file that is not a whole number from 1, or is too large for SQLite (2^63); an owner,
     key, tab, user, host or error that is not a text, or is an empty one. A read refuses a bad id, owner, tab or user too;
   - a project name without at least one visible character; a description that is not a text, `None` included;
   - a value that JSON cannot hold or would change, such as a tuple; a text with characters that cannot be stored;
   - a result, or a part of an access, that is not a JSON object;
   - a selection for a tab that does not exist, an end for a scan that does not exist or is finished;
   - in one scan, a file that is both missing and found.
3. **The id of a project never changes.**
4. **Setting some values of an owner leaves the others.** `None` removes the setting.
5. **A tab belongs to one user, for good.** A write for another user is refused.
6. **Writing the state of a tab leaves its selection**, which can be large.
7. **An access is written whole:** what is not given is emptied.
8. **The passwords and tokens of a source are stored here, in clear**, in the authentication and the headers of its access.
   Who has the file has them. They are never in an error message.
   Once removed or replaced, they are gone from the file, at the latest when the last connection closed is one that
   can write. The host and the settings are not protected like this: they are not the place for a password.
9. **A scan is finished once**, with a result or an error. One without an end is running, or was interrupted. Its id is never given
   twice.
10. **A missing file stays flagged until a scan finds it again.** A scan that did not look at it says nothing of it.
    Once found, nothing is kept of it.
11. **A failed or interrupted scan changes no flag.**
12. **Nothing is removed unless it is asked.** Deleting a tab deletes its selection. Removing a source removes its access, its
    scans and its missing files. Removing what is not there is accepted.
13. **Only this code writes the file**, and it reads no other file.
14. **One connection is used by one thread at a time.** Any number of connections can read while one writes.

## 3. Operations

| Operation | Does |
|---|---|
| `create(path, name, description)` | makes the file of a new project. Refused if it is already one. Opening never makes a file |
| `set_project(name, description)` | sets the name and the description of the project |
| `set_settings(owner, values)` | sets or removes some values of an owner (rule 4) |
| `put_tab(tab, user, state)` | writes a tab, new or not |
| `set_selection(tab, selection)` | sets the selection of a tab, or removes it (`None`) |
| `delete_tab(tab)` | deletes a tab |
| `set_source_access(source, access)` | sets how to reach a source |
| `start_scan(source)` | a new scan, started now; returns its id |
| `finish_scan(scan, missing, found, result)` | ends a scan, now: flags the missing files, removes the flag of those found |
| `fail_scan(scan, error)` | ends a scan, now, with an error |
| `remove_files(files)` | removes the missing flag of files, in any source. Reads all the flags: give all the files at once |
| `remove_source(source)` | removes the access, the scans and the missing files of a source |

Reads: the project, the settings of an owner, one tab, the tabs of a user in the order they were made, the selection of a tab,
the access of a source, the scans of a source, the last one first, the missing files of a source.

## 4. Not in the core

What owners, keys, states and results mean, default values, scanning, who may read what, and hiding the secrets. A file of
another format is refused: converting an old one is a separate step.
