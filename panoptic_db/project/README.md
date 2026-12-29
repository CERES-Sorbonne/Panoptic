# project.db

`project.db` stores the settings and the interface state of one project. It says nothing about the
images themselves. None of its changes can be undone.

It holds:

- **config**: the project's id, name and description;
- **flags**: work that is still to do, or done once. One says that thumbnails are missing, one that
  an erase is not finished in `media.db` and `vectors.db`, one that a check of tag cells has run;
- **tabs**: the state and the selection of each tab, per user;
- **user defaults**: values stored by user and key. Plugin settings are here too, under the
  plugin's name;
- **scans**: tables for the scans of a source, the files whose content changed, and the scan that
  found each file and folder.

The scan tables exist, but the application does not write them yet. Today the result of a scan is
written in the source's `metadata`, in `data.db`. Compaction already reads the changed files, to
keep their old contents.

**To build: `source_access`**, how to reach the sources that need it, such as IIIF. It replaces the source's
`metadata` of `data.db`, whose history would keep every old password. One row per source:

```sql
CREATE TABLE source_access (
  source_id INTEGER PRIMARY KEY,   -- data.db file_sources.id
  host      TEXT NOT NULL,         -- the server these credentials were given for
  auth      TEXT,                  -- JSON: type, token, or username and password. NULL: none
  headers   TEXT,                  -- JSON: extra headers, which can hold a key too
  settings  TEXT                   -- JSON: what is not secret: delay between requests, SSL check, proxy...
) STRICT;
```

- The secrets are in clear: who gets the project folder gets the access. To share without it, empty `auth` and
  `headers` in the copy.
- When the source's `root_url` moves to another server than `host`, the application asks before it sends the
  credentials there.
- The interface never receives the secrets, only that there are some.
- The result of the last import goes in the scan tables.
- When a source is erased from `data.db`, the application removes its row.

The scan tables use the source, folder, file and content ids of `data.db`. A tab or a default is
stored as JSON.

The code is in `panoptic_back/panoptic/core/databases/project/`.
