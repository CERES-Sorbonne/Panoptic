# RUNNING: Panoptic on the new databases

The work under way, what is decided, and what is left. Keep it up to date; delete it when the work is over.

## Rules

- The contracts in `panoptic_back/panoptic/panoptic_databases/*/CONTRACT.md` are the truth. The databases do not change without
  David's explicit approval, neither their code nor their contracts.
- The code that is replaced is deleted, not kept nor wrapped. One way to do each thing.
- Tested on a new project only. **Migration is out of scope** until this version is complete and stable: `panoptic/migration/` and
  `core/panoptic/legacy_migration.py` stay on disk, not connected and not maintained.
- `panoptic_databases` is not a package of its own: it is imported as `panoptic.panoptic_databases`, by the plugins too.
- PanopticML is the only plugin to maintain. It comes last, when all the rest is done. The other plugins are left broken.
- Never commit: David does. Never run `vite build`: it overwrites `panoptic_back/panoptic/html`.

## Decisions

- **Names.** Those of the contracts, in the code and in the routes: `content`, `subcontent`, `instance`, `source`, `folder`, `file`.
  No `sha1` or `subimage` level. Id, hash, name, folder, path and date are fields, not properties.
- **Undo.** Each user's list is in memory, lost when Panoptic restarts. Imports are not in it. Any commit of the history can still
  be switched.
- **Atlas.** Gone from the backend. The map of the front must use the small images and the colors of `media.db`.
- **Order.** 1 open and create, 2 read, 3 write, 4 import images, 5 images and vectors, 6 maintenance, 7 CSV and plugins, 8 cleanup,
  then the front, then PanopticML.

## Progress

- [x] `panoptic_databases/` moved to `panoptic_back/panoptic/panoptic_databases/`; only imports and the paths of its tests changed.
- [x] Backend, steps 1 to 8. The old engine (`panoptic_datadb/`, `core/databases/`) and its tests are deleted.
- [x] Front: ported, tried in a browser on new projects (what was not tried is below).
- [x] PanopticML: ported, in its own repo (`~/PanopticML`, not committed). Every action was run in the app with CLIP.

## Where things are

| | |
|---|---|
| Routes, how to apply a delta | `panoptic_back/notes/routes_reference.md` |
| What the clients read | `core/project/views.py` |
| The write of a user | `core/project/user_commit.py` |
| Connections, writes, undo, maintenance | `core/project/{project_conns,write_group,undo,gate,project_erasure}.py` |
| CSV | `core/importer/importer.py`, `core/exporter.py` |
| What a plugin can call | `core/plugin/plugin_interface.py`; it imports everything from `panoptic.plugin` |

## Tests

```sh
cd panoptic_back/test && ../.venv/bin/python -m pytest . ../panoptic/core/task/tests --ignore=test_legacy_migration.py
cd panoptic_back/panoptic/panoptic_databases/data/tests && python -m pytest    # and media, vectors, project, panoptic
cd panoptic_front && npm run typecheck && npm test && npm run test:sim
cd ~/PanopticML && PYTHONPATH=<Panoptic>/panoptic_back PANOPTICML_TEST_MODELS=clip python -m pytest tests
```

`test/app` runs a real server: import, commit, undo, delta, images, plugin, CSV, projects.

## Behaviours to know

- A property with tags is deleted with its tag list, when no other property uses that list.
- Deleting a source is a queued task (`source.delete`), shown over the source with its progress; it deletes the
  contents whose files are only in that source, not in another alive source, in one undo group. Deleting a folder
  or a file alone leaves its contents. Missing files on a rescan are flagged, not deleted: their contents stay.
  Undo brings a deleted source back with its contents; restoring the source alone does not.
- A scan that fails does not mark files as missing.
- On the front, small deletions stay on the slot deletion mask; a large deletion (over 10,000 dead slots and 25% of a row store, checked when a job ends or after a commit) reloads the data to rebuild fresh slots.
- In a CSV, an empty cell clears the value, unless `ignore_empty` is set. The front must show that option.
- A plugin added while a project is open is loaded only when the project is given it (`/update_project`).
- `import_project` of a project already known elsewhere is a 409: the user says if it moved (`moved`).

- The input of an action that is a vector type is its id. The plugin receives the `VectorType`.
- An import makes images (contents), no instances: a new tab shows images. Instances are made from a selection.
- The map draws the small images of 64 px in the browser. It no longer asks before loading a large project.

## Front: known limits

- Weighted tags and zones are not shown.
- An instance whose first image is a subcontent shows no value of its images.
- `folder`, `name` and `path` of an image are those of its first file.
- A tag list shared by several properties is shown under the first one.
- Not tried in a browser: importing a project, importing tags, erasing and compacting, several users, subcontent rows, IIIF, the
  timeline layout. Their routes have tests, except the IIIF import from the network. Not measured on a large project.

## PanopticML: what to know

- The search index is kept in memory, and made again when the vectors of its type changed. No more `faiss_tree_*.pkl` files.
- Vectors are computed from the smallest stored image at least twice the size of the model's input, else the largest there is.
- After an import, the missing vectors of the images of that folder are computed, for each vector type.
- Subcontents get no vector: no action computes on them yet.
- Only CLIP was tested. The other models, CUDA and Windows were not run.
- `search_by_text2` does the same as `search_by_text`. `search_by_image` waits for a `QueryImage` type that the backend does not
  have: it is not registered.
- Before a release: its CI installs Panoptic from PyPI or from `main`, where `panoptic.plugin` does not exist yet.

## Left broken on purpose

- **Migration of old projects.** `panoptic/migration/`, `core/panoptic/legacy_migration.py` and their tests need the old engine, which
  is in git at `620512f3`. It needs a new output side, that writes with `panoptic_databases`. The notes on converting are in the
  `TODO.md` of each database. The old projects of the user are not opened nor listed meanwhile.
- **Plugin SDK** (`panoptic_plugin_sdk/`): it has its own SQL for the old files. Nothing uses it, PanopticML neither. Not tested
  any more in the CI. To decide: port it, or delete it.
- **Notes**: `notes/plugin_tutorial.md`, `technical_docs/PluginSimpleGuide.md` and `notes/inventory/` describe the old backend.
- `bench/collection/py/{column_load,datadb_bench}.py` measure the old engine.

## Later

- One backend per project folder: nothing stops two of them from opening the same one.
- The shared projects and the backend that computes the collection: `panoptic_databases/LATER.md` and the `TODO.md` files.
