# vectors.db

`vectors.db` stores what plugins compute from images, and what is computed from those vectors.

It holds:

- **vector types**: who computes the vectors and with which parameters;
- **vectors**: one float32 vector per vector type and content;
- **maps**: named projections, with the plugin that made them;
- **trees**: clustering trees over the vectors of one type. They are a cache;
- **a counter** that moves when vector types, vectors or maps are written, for other processes.

Replacing vectors, or deleting their type, removes the trees of that type.

Vectors are keyed by the content ids of `data.db`. Deleting a content keeps its vectors. Erasing
it removes them. Plugins write this file directly. It uses 64 KB pages.

The code is in `panoptic_back/panoptic/core/databases/vectors/`.

## Benchmarks

Measured on 1.44M vectors of 512 floats, before `vectors.db` existed.

| Read | Time |
|---|---:|
| all, in a 102 GB `media.db`, by batches of 50k ids | ~75 s cold, ~14 s warm |
| all, in the same file, one query | 34 s cold, 10.7 s warm |
| all, in a file of their own, 4 KB pages (6.0 GB) | 2.8 s warm |
| all, in a file of their own, 64 KB pages (3.1 GB) | 0.9–1.0 s, not truly cold |
| 2K at random, 4 KB pages, then 64 KB pages | 28 ms, then 13–39 ms |
