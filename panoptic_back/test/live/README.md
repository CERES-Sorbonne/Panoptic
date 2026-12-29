# Live tests

A real backend in its own process, a new project per test, and clients that follow it over HTTP
and socket.io. They check that a write is right and that everyone is told about it. The front
is not involved, and the user's own projects and running Panoptic are never touched.

```sh
cd panoptic_back
python -m pytest test/live                        # all of it, about 3 minutes
python -m pytest test/live/test_values.py -k tag
PANOPTIC_LIVE_SEED=7 PANOPTIC_LIVE_STEPS=500 python -m pytest test/live/test_random_edits.py
```

The environment needs `panoptic_datadb` and `panoptic_plugin_sdk` installed (`-e`), as in CI.

## How a test reads

```python
def test_rename(alice, bob, synced):
    pid = alice.new_property('text')
    alice.commit(properties=[{'id': pid, 'name': 'new'}])
    state = synced(alice, bob)
    assert state.properties[pid]['name'] == 'new'
```

`synced(...)` is the check that matters. A client keeps a copy of the project (`Replica`) and only
moves it when a `changed` event of the store `data` arrives, by asking `/delta`. `synced` loads the project afresh and
compares every copy with it: a missing event, a delta that leaves a row out and a delta that sends
a deleted row all fail there, with the differing rows in the message.

| Fixture | What it is |
|---|---|
| `alice`, `bob` | two users with the test's project open and loaded |
| `new_client(user, name)` | another connection, on no project |
| `synced(*clients)` | the check above; returns the fresh state |
| `users(name)` | the id of a new user |
| `outside(action, ...)` | a write from another process (`outside_writer.py`), as a plugin makes |
| `images`, `project`, `project_path` | the images on disk, the project, its folder |

A client has one method per way to act: `commit(...)` (and `new_property`, `new_tags`, `set_value`,
`remove`, which build its payload), `run(action, **inputs)` for a job whose result comes in the answer,
`follow_job(action, **inputs)` for a queued one, `wait_changed(store, mark)` for an event.

A test also fails when the backend logs an error, even if every answer looked right.

## Files

| File | Covers |
|---|---|
| `test_values.py` | values of every type and level, properties, groups, tags, merges, refused writes |
| `test_structure.py` | instances, folders, sources, imports and their undo, deletes, erases |
| `test_history.py` | undo, redo, commits, compaction, maintenance |
| `test_sockets.py` | sessions, who gets which event, reconnection, idle close, other processes |
| `test_media.py` | vectors, maps, image types, atlas |
| `test_import_export.py` | CSV, tags, export, IIIF secrets |
| `test_projects_and_jobs.py` | project create, import, delete; jobs |
| `test_ui_state.py` | tabs, ui data, user data |
| `test_two_clients.py` | two clients that write at once and answer each other: same end state, no write lost |
| `test_random_edits.py` | random edits by several clients, in turn and at once; undo everything |
| `test_zz_route_coverage.py` | every write route and action is called above, or listed with a reason |

A new write route or action fails the last one until a test calls it.

`Replica.apply` in `live_client.py` is the reference for what a client must do with a delta.
