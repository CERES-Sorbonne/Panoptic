# Panoptic API reference

Every route of the backend. The docstring of a route is its contract; `test/app` uses them on a real server.

## Rules

- **One write.** `POST /commit` is the only way a client changes the data. Its rules are checked in
  the transaction that writes: all of it, or nothing.
- **One identity.** A client opens its socket first, with a `connection_id` it keeps, and sends the
  same id with every request (`?connection_id=`). The server knows its user and its project from it.
  An unknown id is a 401. A script sends none and is the default user.
- **One read.** `GET /state` and `/rows` once, then `GET /delta` at each `changed` event.
- **One change event.** `changed {project_id, store}` for every store, below.
- **Everything long is a job**, started with `POST /jobs`.
- **Refusals** (`routes/errors.py`): 400 a request that cannot be done, 403 read-only or a path
  outside `data_paths`, 404 what does not exist, 409 a conflict, 422 a malformed request, 503 the
  project is busy. Nothing was written in any of them.

## Events (Socket.IO, server to client)

| Event | Payload |
|---|---|
| `changed` | `{project_id, store}`: read the store again. To the clients of the project: `data` (with `sequence`, `reset`, `rewritten`), `vectors`, `media`, `plugins`, `settings`. To everyone, `project_id` null: `projects`, `plugins`, `users` |
| `jobs` | `{project_id, jobs}`, the list of `GET /jobs`, at each step |
| `connection_state` | `{connection_id, user, connected_project, loading_project}`: who and where the client is |
| `project_progress` | The steps of a project opening or closing |
| `notifs` | Messages of a plugin for the users of the project |

## A project: prefix `/projects/{project_id}`

### Data (`routes/data_routes.py`)

The rows are of four kinds: `instance`, `content` (an image, one per hash), `subcontent` (a zone of an image) and
`file` (a place where an image is). Their shapes are in `core/project/views.py`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/state` | Sources, folders, property groups, properties, tag lists, tags, and the sequence |
| GET, POST | `/rows/{kind}` | Every row of a kind, NDJSON; some rows, `{ids}` |
| GET | `/columns/{property_id}` | The values of a property, NDJSON |
| POST | `/values` | Some cells, `{ids, property_ids}` |
| GET | `/delta?since=` | What changed since a sequence, or `{"reset": true}` |
| GET | `/deleted/{part}?before=&limit=` | What a `restore` can bring back |
| GET | `/sources/{id}` | How a source is reached, its missing files, its last scan |
| POST | `/commit` | The write, below |
| POST | `/undo`, `/redo` | The last change of the user. Imports are not in it |
| GET | `/history` | `{undo, redo}` of the user, in memory: lost when Panoptic restarts |
| GET | `/commits?before=&limit=` | The commits of everyone, newest first |
| POST | `/commits/active` | Switch any commit off or on, `{id, active}` |

`POST /commit` (every part may be left out; rules in `core/project/user_commit.py`):

```json
{
  "property_groups": [{"id": -1, "name": "Review"}],
  "properties": [{"id": -1, "name": "kind", "dtype": "multi_tags", "mode": "instance", "property_group_id": -1}],
  "tags": [{"id": -1, "property_id": -1, "value": "cat", "parents": [], "color": 2}],
  "instances": [{"id": -1, "contents": [12]}],
  "values": [{"property_id": -1, "ids": [-1, 7], "values": [[-1], null]}],
  "add_tags": [{"property_id": 4, "ids": [7], "tags": [2]}],
  "delete": {"instances": [3], "contents": [], "properties": [], "tags": [], "folders": [], "sources": []},
  "restore": {"tags": [5]}
}
```

A negative id is a new object, usable in the whole payload; a null value clears a cell. The answer is
`{commit_id, sequence, ids}`, `ids` giving the real id of each new object, by part. `{"merge_tags": [keep, other]}`
is a commit of its own.

Deleting sources also deletes the contents that have files only in the deleted sources, not in another alive source.
Deleting a folder or a file alone leaves its contents. A rescan flags missing files but deletes nothing, so their
contents stay. Undo brings a deleted source back with its contents; a `restore` of the source alone does not restore
the contents deleted with it.

### Applying a delta

1. `reset`: load everything again.
2. `deleted` first, then the rows, then the values; null clears a cell.
3. Each part of `/state` that is there replaces the whole part.
4. Not told, to remove by yourself: the values of a deleted row or property, a deleted tag inside the cells.
5. A property that is new or came back: read its column again.

### Jobs (`routes/job_routes.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/panel` | Every action with its inputs. `owner`: its plugin, null for the backend |
| POST | `/jobs` | Start one: `{action, context: {instance_ids, content_ids, subcontent_ids, ui_inputs}, origin, wait_ms}` |
| GET | `/jobs`, `/jobs/{id}` | The jobs, one job |
| GET | `/jobs/{id}/result` | Its result (bytes for a `binary` one) |
| POST | `/jobs/{id}/stop` | Stop it |
| DELETE | `/jobs`, `/jobs/{id}` | Forget the finished ones, one of them |
| POST | `/uploads` | Send a CSV, for the `import.*` jobs that take an `upload_id` |

The actions of the backend (`core/actions/core_actions.py`):

| Action | What it does |
|---|---|
| `import.folder`, `import.iiif`, `import.resync` | Import a source, or read it again |
| `source.delete` | Remove a source and the contents that have files only in it, in one undo group |
| `import.check`, `import.csv`, `import.tags` | Check an uploaded CSV, write its values, add its tags |
| `iiif.test` | Try a IIIF address |
| `export.data` | Write a CSV and images in `exports` |
| `thumbnails.generate` | Make the missing images |
| `count.rows`, `count.tags`, `count.folders`, `count.images`, `count.vectors` | Counts |
| `dendro.tree` | Build a dendrogram |
| `data.compact`, `data.eraseDeleted`, `data.clean`, `data.integrity` | Upkeep of the files |

The job of an import or source deletion says the source it works on in `source`: `{id, dtype, root}`, null for other
jobs. `id` is the source that holds `root`, null as long as an import has not made it yet.

An action refused at the start is an HTTP error. One that fails later is a job of status `failed`,
with its `error`.

### Images, vectors, plugins, interface (`routes/project_routes.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/images/{content_id}?size=` | The stored image that fits best |
| GET | `/images/{content_id}/original` | The original |
| POST | `/small_images/{16,64,256}` | Many small images in one binary answer, `{ids}` |
| GET | `/colors` | The mean color of every content |
| GET, POST | `/image_types` | The large images kept; a new type |
| PUT, DELETE | `/image_types/{id}` | |
| GET | `/vector_types` | `{vector_types, default_vector_id}` |
| DELETE | `/vector_types/{id}` | |
| POST | `/default_vectors` | `{id}` |
| POST | `/dendro/score` | Score the images of a tree, `{key, pos, neg}` |
| GET | `/maps`, `/maps/{id}/points` | The maps; the points of one, binary |
| DELETE | `/maps/{id}` | |
| GET | `/plugins_info` | The plugins of the project |
| POST | `/plugin/stop`, `/plugin/start` | `{name}` |
| POST | `/plugin_params` | `{plugin, params}` |
| GET, POST | `/ui_data` | What the user keeps, `{key: value}`; null forgets a key |
| GET | `/tabs` | The tabs of the user |
| PUT, DELETE | `/tabs/{id}` | Create or replace its state, delete it |
| PUT | `/tabs/{id}/selection` | Its selection, only when it changes |

## The application (`routes/panoptic_routes.py`)

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/users` | |
| DELETE | `/users/{id}` | |
| POST | `/connect_user`, `/disconnect_user` | Change the user of the client |
| GET | `/user_data` | What a user keeps across projects |
| POST | `/user_data` | `{key, data}`; null forgets the key |
| GET | `/projects` | |
| POST | `/create_project`, `/import_project` | Answer `{id}`, and open it for the client |
| POST | `/load`, `/close` | Put the client on a project, take it off |
| POST | `/update_project`, `/delete_project` | |
| GET, POST | `/plugins` | The installed plugins, install one |
| POST | `/plugin/update` | |
| DELETE | `/plugins/{name}` | |
| GET | `/images/{path}` | An image of the disk, for the file explorer |
| GET | `/filesystem/ls/{path}`, `/filesystem/count/{path}`, `/filesystem/info` | |
| GET | `/version`, `/packages` | |
