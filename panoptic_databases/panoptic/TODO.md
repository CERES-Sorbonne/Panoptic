# panoptic.db TODO

The only place for what is open in `panoptic.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md).

Scope: `panoptic_databases/panoptic/` only. The core here is new and independent: it imports only
`panoptic_databases/sqlite.py`. The application still runs the old code, in `panoptic_back/panoptic/core/databases/panoptic/`.

Nothing is open in the core. What is left is for the backend.

## Bugs of the old code

Reproduced on a new file, 2026-12-30. Each one has a test here.

1. Giving a user the name of another one deletes the other one, and leaves their data behind.
2. Adding a user or a project with an id already there replaces it. So importing a copy of a project folder, which has the same id,
   makes Panoptic forget where the original is.
3. Changing a user that does not exist adds it. A user can have an empty id and an empty name.
4. Two projects can have the same folder. Only the application checks it.

## Outside the core, when the backend uses it

- Passwords are hashed with a plain SHA-256, without salt: too weak if the file is stolen. Use `hashlib.scrypt` with a salt.
- Importing a copy of a project whose original is known is now refused: tell the user, and let them say that the project moved.
- When the application starts, it adds the `default` user if there is none. It refuses to remove it, as today.
- `project.db` owns the name of a project. The one here is a copy, to list a project whose folder cannot be read: update it when
  the project is renamed, as today, and each time it is opened.
- The owners of settings: a user id, and `system` for the application, as in `project.db`. `legacy_scan_dismissed` becomes a setting
  of `system`.
- When each plugin runs in its own process, what it offers must be known before it starts (`opti/`, notes 00 and 09). That cache, with
  the version it belongs to, can be a setting of `plugin.<name>`: no column is needed. Remove it with the plugin: the core does not.
- The old projects (0.x) already converted or dismissed: one setting for each, of the owner `legacy_migrations`. The key is the old
  folder; the value has the status and the new folder.
- Convert the old files (versions 1 to 3). The id, the name and the description of the installation are dropped: nothing uses them.
  The data of a user become settings they own.
