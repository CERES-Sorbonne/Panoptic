# Later

Ideas put aside, to finish the cores of normal projects first. Nothing here is decided or approved, and no core should be
changed to prepare for it.

## Sharing media with another project

Put aside on 2026-12-29.

**Goal:** give someone the miniatures and images already made (and later the vectors), for another project with the same images,
**without giving `data.db`** (copyright, privacy).

**The problem:** content ids only mean something in one project. The contents must be matched by hash, and only `data.db` has
the hashes.

### Preferred idea: a shared folder

An export from the project makes a folder:

| File | Holds |
|---|---|
| `hashes.db` | content id and hash, nothing else. The only new format |
| `media.db` | an ordinary one, with only the miniatures and the image types chosen |
| `vectors.db` | an ordinary one, using the same `hashes.db` |

The other project matches the hashes with its own, then writes the rows under its own ids, with the normal operations. From the
contracts, `media.db` needs nothing new for it. Not built, not tested.

- The files must stay together: without `hashes.db`, the ids mean nothing.
- The folder is imported, never put in place of the project's own files: the ids would show the wrong images.
- To save time, the new project needs it before it makes its images.
- A plain copy of the project's `media.db` is not a good export: it holds every image type, and the images of deleted contents.

### Limits of any sharing by hash

- Only identical files match, not re-saved ones.
- `media.db` holds the images themselves, up to 1024 px: the user must choose what is exported. By default, miniatures only.
- The receiver sees every image of the folder, even those they do not have, and can check if an image they have is in it. If that
  matters: they first send their hashes, and only the matches are exported.

### Other ideas

| Idea | Why not |
|---|---|
| Hashes inside an exported `media.db` | works, and it is one file, but `vectors.db` needs the same code again |
| `media.db` with its own ids and a hash table | a plain copy can be shared, but every read has one more step |
| `media.db` keyed by hash | miniatures are read 2 to 4 times slower, and there are no blocks of colours |
| Hashes only in a separate file, not in `data.db` | `data.db` needs them to refuse duplicates and to create subcontents. A crash between the two files can import an image twice |
| Permanent copy of the hashes next to `data.db` | to keep up to date all the time, for a use only at export |
| One hash file, and one `media.db`, for several projects | an erase in one project removes the images of the others, everyone sees everything, and it is not safe on a network drive |
| Copy from one project folder to the other | needs both `data.db` |

### Measured

5M synthetic contents, M2, by raw SQL, without the checks of the core.

- Hashes: 153 MB, 304 MB with an index on the hash.
- Matching two sets of 5M: about 7 s.
- Export of the miniatures and hashes: 24 s, 4.25 GB.
- Import of 1M miniatures: 17 to 21 s, so about 2 minutes for 5M (estimated).

### To decide then

- An image the receiver already has: kept or replaced?
- Are subcontents exported? They match only if the other project has the same zone.
- How the image types of the two projects are matched, and what to do when only the names are the same.
- The old code (`export_keys.py`, and its use in `project_media.py`): it adds tables to `media.db` and `vectors.db` that the new
  contracts do not have.

## Maps and trees

Put aside on 2026-12-30. They were in `vectors.db`, and are out of it: it holds only vectors. **They have no place in the new
cores yet**; the application still uses the old code.

- **map:** a named projection, a point (x, y) for each content or instance.
- **tree:** the clustering behind the cluster map.

Both are a result computed from the vectors of a set of images: a tree is a kind of map. So they are stored the same way.

### Preferred idea: one file for each, in a folder of the project

| Map of 5M points | Write | Read | Size |
|---|---|---|---|
| one file (`.npz`) | 0.04 s | 0.02 s | 80 MB |
| rows in SQLite | 7.6 s | 3.6 s | 155 MB |

A tree takes about 180 bytes per content (measured up to 200,000), so about 900 MB for 5M. SQLite refuses a value over 1 GB.

### What to keep in mind

- **One difference:** a tree can be dropped at any time and computed again. A map has a name, and computing it again can move the
  points: only the user deletes it.
- **Out of date or not:** each vector type gives `replaced`, the number of the last write that replaced or removed one of its
  vectors. Read it **before** the vectors, and keep it with the result: if it has changed, the result is out of date. The same if
  the type no longer exists. A new vector does not change it.
- If `vectors.db` is replaced by another file, the numbers can match by chance: drop the trees.

### To decide then

- Where the list of maps is kept (name, source, vector type): in each file, or in `project.db`.
- Are the points on contents, on instances, or both?
- What happens to a map when its vector type is deleted, when it is out of date, and when a content on it is erased.
- How many trees are kept.
- Plugins write maps today, with the key `sha1`: how they do it then, and how the old maps are converted.
