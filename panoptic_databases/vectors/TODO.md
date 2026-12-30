# vectors.db TODO

The only place for what is open in `vectors.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md).

Scope: `panoptic_databases/vectors/` only. The core here is new and independent: it imports only `panoptic_databases/sqlite.py`, and not
numpy: vectors and arrays go in and out as bytes. The application still runs the old code, in
`panoptic_back/panoptic/core/databases/vectors/`.

Put aside, in [LATER.md](../LATER.md): sharing with another project.

## Bugs of the old code

Reproduced on a new file, 2026-12-29. Those of the vectors have a test here.

1. Vectors of several sizes can be written for one type. Reading the whole type then fails.
2. A vector with a value that is not a number is accepted.
3. A vector can be written for a type that does not exist. It is not listed in `content_ids()`.
4. The id of a deleted type is given again to the next one, when it was the highest.
5. A tree stays when a vector of its type is removed, and is then shown for the new vector of that content. A tree computed
   while its vectors are replaced is stored, although it is out of date.
6. A map does not say that it is out of date.

## Outside the core, when the backend uses it

- A content deleted in `data.db` keeps its vectors: it can come back. When it is erased, call
  `remove_contents`.
- `clean` is a maintenance action: offer it after a type is deleted, check the free disk space before, and stop the tasks
  that write.
- After an erase, a task already running can still write vectors of the erased contents. As `data.db` accepts the id of an
  erased content for a new one, that new content would get the old vector. Remove the vectors before the id can be used again.
- A task that writes vectors must accept a refusal: the type may have been deleted meanwhile.
- Convert the old files (version 1). Their trees are dropped. Their maps are kept: the points with the key `sha1` take
  the content ids.
- The plugin SDK has its own SQL to write this file (`panoptic_plugin/db/writer.py`). It must use this code instead: its writes do
  not follow the rules here.
- PanopticML reads its vectors by `sha1`, a column that no longer exists.

### Maps and trees

- **Map:** kind `points`, arrays `ids` (int32), `x` and `y` (float32): 12 bytes per point, that the browser uses as they are. Today
  it is JSON: 49 MB for 1M points, 0.24 s to parse. The information says whether the ids are contents or instances.
- **Tree:** kind `tree`, 16 bytes per image instead of 180. Tested on 40,000 real vectors: the groups and their images are
  rebuilt without a difference.
  - `order`: the contents, in the order of the tree;
  - for each split, a parent before its halves, the left half first: `left`, the size of the left half; `image`, the new image it
    brings (one half keeps the image of the group, the other brings a new one); `spread`, how spread out the group is.
  - The information holds the image of the whole tree, and the key of its set of images.
- **No vectors in a tree.** The A/B scores read them with `matrix`, and keep a small version in memory: 64 numbers of one byte
  give the same scores as today's 64 of two bytes; 32 numbers find 81% of the best 1%, instead of 91%.
- Keep the last 8 trees, as today. Only the user deletes a map of kind `points`: computing it again can move the points.
- An id on a map can be that of an erased content: leave it out when showing the map.
- *Idea, not planned:* find the closest images with the tree, for very large projects. Going down it and reading 5,000 vectors
  finds 90% of the 100 closest among 40,000; the tree alone finds 20%.

### The grid of the map, in the frontend

- The point cloud and the grid use the same points. The grid is computed from them, not stored: it depends on the density.
- `GridLayout.ts` takes 0.06 s for 80,716 images, 0.87 s for 1M, 5.2 s for 5M. With a radix sort: 0.02, 0.23 and 1.5 s, and at
  least 99% of the images in the same cell.
- Default density: 3 cells per image rather than 1.5. On a real map of 80,716 images, the typical move is 1.1% of the map
  instead of 6.1%, and its shape stays recognisable. At 10 it is almost the point cloud.
- Only scaling the points until the images do not touch does not work: 529 cells per image, with 5% still touching.
