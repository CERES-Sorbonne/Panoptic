# vectors.db TODO

The only place for what is open in `vectors.db`. A point leaves this list when it is solved; a decision then goes into
[CONTRACT.md](CONTRACT.md), and its `[D]` marks are removed there.

Scope: `panoptic_db/vectors/` only. The core here is new and independent: it imports only `panoptic_db/sqlite.py`, and not
numpy: vectors go in and out as bytes. The application still runs the old code, in
`panoptic_back/panoptic/core/databases/vectors/`.

## To decide

The code follows the proposed answers of D1 and D2. Nothing is written for D3.

- **D1. What is a point of a map?** Today a map is one JSON list, keyed by `sha1` or by `instance`.
  *Proposed:* one row per point, keyed by the ids of contents or of instances, so that an erased one can be removed.
  *Other:* contents only.
- **D2. Is a map tied to a vector type?** *Proposed:* no, as today: it stays when the type it was computed from is deleted.
  *Other:* yes, and it goes with the type.
- **D3. Reuse by another project.** Put aside, in [LATER.md](../LATER.md): one answer for `media.db` and
  `vectors.db`.

## Bugs of the old code

Reproduced on a new file, 2026-12-29. Each has a test here.

1. A tree stays when a vector of its type is removed. When that content gets another vector, the old tree is shown for it.
2. Vectors of several sizes can be written for one type. Reading the whole type then fails.
3. A vector with a value that is not a number is accepted.
4. A vector and a tree can be written for a type that does not exist. The vector is not listed in `content_ids()`.
5. The points of erased contents stay on the maps.
6. The id of a deleted type is given again to the next one, when it was the highest.

By reading the code: a tree computed while its vectors are replaced is stored, although it is out of date (also has a test).

## Measured

200,000 vectors of 512 floats, file in memory: written by 2,000 in 2.9 s, all read in 0.33 s, 50,000 at random in 0.25 s. The
measures of `README.md`, on 1.44M vectors, are those that gave the 64 KB pages. To do again at that size.

## When the contract is approved

- Delete `README.md` of this folder: the contract replaces it. Keep its measures.

## Outside the core, when the backend uses it

- Convert the old files (version 1). The maps keyed by `sha1` need the content ids of `data.db`.
- The plugin SDK has its own SQL to write this file (`panoptic_plugin/db/writer.py`). It must use this code instead: its writes do
  not follow the rules here.
- The key of a tree is made of the type and of the contents, not of the vectors: read the sequence before the vectors, and
  give it to `put_tree`.
- PanopticML writes its maps with the key `sha1`, and reads its vectors by `sha1`, a column that no longer exists.
