# Folder tree data-flow suite

Node tests (`node:test`) for the folder tree store and its components:

- deleting a source replaces the folder tree and removes every folder of that source;
- folders with a missing parent are not reachable from a root;
- a folder-count answer started before a deletion is discarded;
 - `SourceRow` updates its count when `folderCounts` changes, without remounting;
- `FolderPanel` remounts its virtualized list when the folder structure revision changes.

Run:

```sh
node test/folder/build.mjs
node --test test/folder/.build/suite.mjs
```

`build.mjs` bundles the real Pinia store and Vue components for node with the API and unrelated
stores stubbed in `stubs/`.
