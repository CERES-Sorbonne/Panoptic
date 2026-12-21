# 09: Python plugins

Status 2026-11-06: proposal. Plugins stay in Python, so they stay easy to write and can use the
Python ML stack. The backend is Rust (README), so a plugin runs in its own Python process. The
backend calls its functions; while a function runs, the plugin reads and writes the project's
db files directly, through a Python plugin API. Sources: today's plugin interface
(`panoptic_back/panoptic/plugin.py`, `core/plugin/plugin_interface.py`,
`models/action_models.py`).

## 1. Principles

1. **Called, not running alongside.** A plugin works when the backend calls one of its
   functions: an action the user starts, a hook (§4), a clustering or a search the engine asks
   for (note 06 §8). Between calls it holds no lock and reads nothing.
2. **Direct file access.** The plugin API opens `data.db`, `media.db`, `vectors.db` and `project.db` itself
   (note 02 §5). No data goes through the backend's HTTP or socket API: a plugin reading 1M
   vectors or writing a 1M-row column pays only SQLite.
3. **No live updates.** A plugin reads the data as it is when it reads it. It does not follow
   the change feed. A function that needs one consistent view reads inside one read
   transaction.
4. **Same rules as the backend.** Writes to `data.db` go through the plugin API, which follows
   datadb layout §7: a call's writes are one commit, written with the backend's own writer
   (rule 10), with reserved `AUTOINCREMENT` ids. A plugin write is undoable like
   a user's.

## 2. Process model

- **One process per plugin**, in the plugin's own folder and virtual environment
  (`panoptic.db` `plugins.install_path`, note 02 §4), created with `uv` at install. Plugins
  cannot break each other's dependencies or the backend.
- **Started on the first call** for a project, kept alive while the project is open, so a model
  loaded once (CLIP, a detector) serves every call. Stopped on project close, after an idle
  time, or by `/plugin/stop`.
- **A crash ends the call, not the backend.** The backend reports the error and restarts the
  process on the next call. A call that crashes writes nothing to `data.db` (§5.3).
- **Description.** At start the process reports its functions with their parameters
  (`FunctionDescription`, `ParamDescription` as today) and their hooks. The description is
  cached in `panoptic.db` per installed version, so `/actions` and hooks work before the
  first call; a plugin starts once at install to fill it (note 00 §8.3). The backend pushes
  `plugins_info` when it changes (note 08 §4).

## 3. Calls

The backend and the plugin process exchange JSON messages over the process's stdin / stdout.

| message | direction | content |
|---|---|---|
| `call` | backend → plugin | call id, function, params, and the context: project folder (the paths of its db files), user, row kind and row ids (datadb/README.md), group name |
| `progress` | plugin → backend | call id, done / total, a message. Shown in the task panel (note 00 §7.3) |
| `notify` | plugin → backend | call id, a notification (`Notif`) |
| `cancel` | backend → plugin | call id. The plugin API raises `TaskCancelled` at the next read, write or progress call |
| `result` | plugin → backend | call id, `ActionResult`: groups (row ids, scores), scores per row, notifications, urls, a value; or an error |

- Today's `ActionContext.instance_ids` becomes the row kind and row ids, and `Group.sha1s`
  goes: groups and scores name rows of the call's row kind.
- **Before `result`** the plugin writes the call's commit and sends `db.changed` (§5.3); the store catches up (note
  05 §6.1) and publishes one version, and the clients get one batch of change events (note 08 §4).
  Media writes produce a `media.changed` event.
- One call at a time per plugin process by default. A plugin that declares itself reentrant
  gets concurrent calls.

## 4. Hooks

A function can declare hooks (today `FunctionDescription.hooks`). The backend calls it when the
event happens, as a task:

| hook | when | context |
|---|---|---|
| `on_import` | new images were added (an import or a rescan) | the new image ids |
| `on_erase` | contents were erased (datadb/README.md) | the erased content ids (subcontents included), so the plugin cleans its own stores |
| `on_project_open` | the project opened | none |

## 5. The plugin API

A Python package the plugin imports (today `panoptic.plugin`). It is the only part of a plugin
that knows the file layout.

### 5.1 Reads

- Schema: properties, property groups, tags, tag lists, folders, file sources.
- Rows: images (id, hash), files (id, image, folder, name, path, status), instances (id, key,
  image, file), subcontents (id, parent, root, label, box, polygon; datadb layout §3 notes,
  subcontents); the rows of the call's context; the
  image ids behind a set of rows; the rows holding a tag (one indexed range, datadb layout §3, members of a tag).
- Values: one property's values as a dict or numpy arrays keyed by row id, read from one range
  of its value table (datadb layout §3). For a `file` property, the caller may name the level:
  root contents (`file`) or subcontents (`subcontent`; the HTTP and plugin API also take `subimage`). `weighted_multi_tags` cells come as lists of (tag id, weight).
- Media: vectors of a type for a set of contents (numpy, float32), thumbnails, maps.
- Its own `plugin_data` (note 02 §3).

### 5.2 Writes

- `ensure_property(key, name, dtype, mode)`: finds or creates the plugin's property (today's
  `ensure_property` / `adopt_property`, keyed in `plugin_data`).
- `ensure_tags(property, labels)`, `set_values(property, {row id: value})` for an instance or
  image property (a `tag` property takes one tag id per row here), `set_tags(property,
  {row id: [tag ids]})` for `multi_tags`, `set_weighted_tags(property, {row id: [(tag id,
  weight)]})` for `weighted_multi_tags`. A subcontent is a content: its cells are written like
  a file's, by its id.
- Subcontents: `create_subcontents(parents, boxes, labels=None, polygons=None)` returns the
  new content ids; a parent is a root content or another subcontent; boxes and polygons (flat
  `[x, y, …]`) in 0..1 of the root's frame, rounded by the API (datadb layout §3, coordinates);
  `delete_subcontents(ids)` takes their own subcontents with them. `create_subimages` /
  `delete_subimages` / `subimages` stay as wrappers. Then values on the returned ids, as above.
- Media: `upsert_vectors(type, {content id: array})`, maps and their points.
- `plugin_data` get / set.

### 5.3 How writes reach the file

- A call's `data.db` writes are one commit (datadb layout §7, rule 10), with
  `commits.source = 'plugin:<name>'` and the user of the call as `author`. The API buffers
  the writes and, when the function returns, writes them with `Writer.commit` in one
  transaction, so the result appears all at once and the whole call is undone as one. A user
  edit made to the same cell during the call loses: the plugin's commit is newer.
- Within a call, the tables do not show the plugin's own writes. The API answers from its
  buffer: `ensure_property` called twice in one call returns the same reserved id.
- There is no partial undo: a call is undone and redone as one. Every delete is undoable,
  but an undo or redo that would give a row back a unique key another row now holds is
  refused whole (datadb layout §7 rule 7). Keeping that rare is the
  plugin author's job: a function writes one coherent result, and unrelated writes go in
  separate calls.
- Values are type-checked against the property before they are written (note 05 §3.2), so a
  plugin cannot store a TEXT in a number column.
- `media.db`, `vectors.db` and `plugin_data` writes are plain transactions: not undoable, no sequence
  (note 02 §1).

## 6. Open questions

- Transport: stdin / stdout JSON lines are simple and need no port. Large results (scores for
  1M rows) are better as a binary frame, or written by the plugin to a temp table the backend
  reads. Measure.
- Should a plugin also be callable outside a call (a long-running server plugin, a watcher)? It
  would break principle 1.
- Plugin dependencies that need a specific Python version: one `uv` interpreter per plugin, or
  one shared interpreter version?
