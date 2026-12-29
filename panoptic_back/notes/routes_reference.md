# Panoptic API reference

Every route of the backend. The docstring of a route is its contract; `test/contract` holds an
example of each answer.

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
| `legacy_projects`, `legacy_migration_state` | Projects of Panoptic 0.x and their migration |

## A project: prefix `/projects/{project_id}`

### Data (`routes/data_routes.py`)

A level is `instance`, `file` (a picture, one per hash) or `subimage`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/state` | Sources, folders, property groups, properties, tags, and the sequence |
| GET | `/rows/{level}` | Every row of a level, NDJSON |
| POST | `/rows/{level}` | Some rows, `{ids}`. The files of the stream have ids and hashes only: their paths and sizes are here |
| GET | `/rows/{level}/column/{property_id}` | The values of a property, NDJSON |
| POST | `/rows/{level}/values` | Some cells, `{ids, property_ids}` |
| GET | `/delta?since=&level=&property_id=` | What changed since a sequence, or `{"reset": true}` |
| POST | `/commit` | The write, below |
| POST | `/undo`, `/redo` | The last change of the user, imports and plugin actions included |
| GET | `/history?scope=own\|all` | The undo and redo stacks |
| GET | `/commits?limit=` | The commits, newest first |
| POST | `/set_commit_active` | Switch any commit off or on, `{id, active}` |

`POST /commit` (every part may be left out; rules in `panoptic_datadb/user_commit.py`):

```json
{
  "property_groups": [{"id": -1, "name": "Review"}],
  "properties": [{"id": -1, "name": "kind", "dtype": "multi_tags", "mode": "id", "property_group_id": -1}],
  "tags": [{"id": -1, "property_id": -1, "value": "cat", "parents": [], "color": 2}],
  "instances": [{"id": -1, "file_ids": [12]}],
  "values": [{"property_id": -1, "level": "instance", "ids": [-1, 7], "values": [[-1], null]}],
  "delete": {"instances": [3], "properties": [], "tags": [], "property_groups": [], "folders": [], "file_sources": []}
}
```

A negative id is a new row, usable in the whole payload; a null value clears a cell. The answer is
`{commit_id, sequence, ids}`, `ids` giving the real id of each new row. `{"merge_tags": [keep, other]}`
is a commit of its own.

### Jobs (`routes/job_routes.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/panel` | Every action with its inputs. `owner`: its plugin, null for the backend |
| POST | `/jobs` | Start one: `{action, context: {instance_ids, file_ids, subimage_ids, ui_inputs}, origin, wait_ms}` |
| GET | `/jobs`, `/jobs/{id}` | The jobs, one job |
| GET | `/jobs/{id}/result` | Its result (bytes for a `binary` one) |
| POST | `/jobs/{id}/stop` | Stop it |
| DELETE | `/jobs`, `/jobs/{id}` | Forget the finished ones, one of them |
| POST | `/uploads` | Send a CSV, for the `import.*` jobs that take an `upload_id` |

The actions of the backend (`core/actions/core_actions.py`):

| Action | What it does |
|---|---|
| `import.folder`, `import.iiif`, `import.resync` | Import a source, or read it again |
| `import.check`, `import.csv`, `import.tags` | Check an uploaded CSV, write its values, add its tags |
| `iiif.test` | Try a IIIF address |
| `export.data` | Write a CSV and images in `exports` |
| `atlas.generate`, `thumbnails.generate` | Rebuild the atlas, make missing images |
| `count.levels`, `count.tags`, `count.folders`, `count.images`, `count.vectors` | Counts |
| `dendro.tree` | Build a dendrogram |
| `data.compact`, `data.eraseDeleted`, `data.vacuum`, `data.integrity`, `data.exportMedia` | Upkeep of the files |

An action refused at the start is an HTTP error. One that fails later is a job of status `failed`,
with its `error`.

### Images, vectors, plugins, interface (`routes/project_routes.py`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/image/by_size/{content_id}?size=` | The stored image that fits best |
| GET | `/image/raw/{content_id}` | The original |
| GET, POST | `/image_types` | The sizes made of each image; a new one, or its name and `auto_gen` |
| DELETE | `/image_types/{id}` | |
| GET | `/atlas/{id}`, `/atlas_sheet/{id}/{n}` | The atlas of the map view |
| GET | `/vector_types` | `{vector_types, default_vector_id}` |
| DELETE | `/vector_types/{id}` | |
| POST | `/default_vectors` | `{id}` |
| POST | `/dendro/score` | Score the images of a tree |
| GET | `/maps`, `/maps/{id}` | |
| DELETE | `/maps/{id}` | |
| GET | `/plugins_info` | The plugins of the project |
| POST | `/plugin/stop`, `/plugin/start` | `{name}` |
| POST | `/plugin_params` | `{plugin, params}` |
| GET, POST | `/ui_data` | What the user keeps, `{key: value}`; null forgets a key |
| GET | `/tabs` | The tabs of the user |
| PUT, DELETE | `/tabs/{id}` | Create or replace one, delete it |

## The application (`routes/panoptic_routes.py`)

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/users` | |
| DELETE | `/users/{id}` | |
| POST | `/connect_user`, `/disconnect_user` | Change the user of the client |
| GET | `/user_data/{key}` | What a user keeps across projects |
| POST | `/user_data` | `{key, data}`; null forgets the key |
| GET | `/projects` | |
| POST | `/create_project`, `/import_project` | Answer `{id}`, and open it for the client |
| POST | `/load`, `/close` | Put the client on a project, take it off |
| POST | `/update_project`, `/delete_project`, `/convert_project` | |
| GET, POST | `/plugins` | The installed plugins, install one |
| POST | `/plugin/update` | |
| DELETE | `/plugins/{id}` | |
| GET | `/images/{path}` | An image of the disk, for the file explorer |
| GET | `/filesystem/ls/{path}`, `/filesystem/count/{path}`, `/filesystem/info` | |
| GET | `/version`, `/packages` | |
| GET | `/legacy/projects`, `/legacy/report/{run_id}` | Projects of Panoptic 0.x |
| POST | `/legacy/migrate`, `/legacy/dismiss` | |
