# vectors.db contract

**Draft, not approved.** `[D1]` marks a line that depends on a decision still open in [TODO.md](TODO.md). It is written
with the proposed answer. The marks go when David decides.

What `vectors.db` is and does. If something is not here, it does not exist.
Nothing is added here or in the code without David's approval. Every rule needed is here, in as few words as possible.

## 1. What it stores

What plugins compute from the images, and what is computed from those vectors.
Never in it: images (`media.db`), and anything that describes an image (`data.db`).

| Object | What it is |
|---|---|
| vector type | who computes the vectors and how: a source (the plugin) and its parameters. Its vectors all have the same size |
| vector | the float32 vector of one content for one vector type |
| map | a named projection: a point (x, y) for each of its contents, or of its instances. Fields: source, name, level (`content` or `instance`) `[D1]` |
| tree | a clustering tree over vectors of one type, under a key chosen by the caller. It is a cache |

Contents and instances are known only by their id in `data.db`. A subcontent is a content like any other.

## 2. Rules

1. **Nothing here is history.** No commit, no undo. A write replaces what was there.
2. **A write with any invalid data is refused as a whole.** It then writes nothing. Values are checked, never converted.
   Deleting something that is already deleted is accepted.
3. **A vector type never changes.** Other parameters are a new type. **Its id is never given twice**, nor that of a map.
4. **The size of the vectors of a type is that of the first ones**, for good. Another size is refused, and so is a vector
   with a value that is not a finite number.
5. **Deleting a type deletes its vectors and its trees.** The maps stay: they are not tied to a type `[D2]`.
6. **Every write gets the next sequence number**, so that any process can ask if something changed. Trees do not count.
7. **A tree is never out of date.** The trees of a type go when one of its vectors is replaced or removed. A tree computed
   from vectors that were replaced meanwhile is not stored. A new vector changes no tree.
8. **A tree can be missing at any time.** Only the newest are kept; the caller says how many.
9. **The points of a map are written once**, with the map. Only its name can change.
10. **Deleted is not erased.** What is deleted in `data.db` keeps its vectors and points: it can come back. When it is
    erased, the application asks for them to be removed.
11. **The number of vectors of each type is stored**, and written in the same transaction as the vectors. No trigger.
12. **Only this code writes the file**, in the application and in the plugins.
13. **`vectors.db` reads no other file.**

## 3. Operations

| Operation | Does |
|---|---|
| `add_type(source, params)` | a new vector type; returns its id |
| `delete_type(id)` | deletes a type (rule 5) |
| `put_vectors(type, vectors)` | writes vectors of one type, by content |
| `remove_contents(contents)` | removes the vectors of these contents and their points |
| `remove_instances(instances)` | removes the points of these instances |
| `add_map(source, name, level, points)` | a new map; returns its id |
| `rename_map(id, name)` | changes the name of a map |
| `delete_map(id)` | deletes a map |
| `put_tree(type, key, data, sequence, keep)` | stores a tree computed from the vectors read at this sequence (rule 7), and keeps the `keep` newest. Says if it was stored |

Reads: the sequence, the types with their number of vectors, the vectors of a list of contents, every vector of a type,
the contents that have a vector of a type, every content id in the file, the maps, the points of a map, one tree.

## 4. Not in the core

Computing vectors, maps and trees, comparing vectors, what a tree contains, the default vector type (a setting of
`project.db`), and reuse by another project `[D3]`. A file of an older format is refused: converting it is a separate step.
