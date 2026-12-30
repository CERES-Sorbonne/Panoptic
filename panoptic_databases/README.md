# panoptic_databases

The databases of Panoptic. A project is a folder with four SQLite files:

| Database | Holds | Folder |
|---|---|---|
| `data.db` | the data that describes the collection, and its history | [data/](data/CONTRACT.md) |
| `media.db` | small images and mean colors for the interface, and optional large images | [media/](media/CONTRACT.md) |
| `vectors.db` | vectors, and the maps and trees computed from them | [vectors/](vectors/CONTRACT.md) |
| `project.db` | the project's name, settings, tabs, access to the sources and scans | [project/](project/CONTRACT.md) |

An installation has one more, outside any project. It belongs to the application: plugins do not use it.

| Database | Holds | Folder |
|---|---|---|
| `panoptic.db` | the users, the known projects, the installed plugins and settings | [panoptic/](panoptic/CONTRACT.md) |

## Who depends on whom

- `data.db` depends on nothing. Its code knows none of the others.
- `media.db` and `vectors.db` key their rows by the content ids of `data.db`.
- `project.db` keys the access and the scans of a source, and its missing files, by their ids in `data.db`.
- `panoptic.db` keeps the id of each project, which is in its `project.db`, and a copy of its name.
- Only ids are shared, and that name. There is no foreign key between files.
- When contents are erased from `data.db`, the application removes their rows from `media.db`
  and `vectors.db`. When sources or files are, it removes them from `project.db`.

## State of the code

The five databases have their code here. Each one is independent: it imports only `sqlite.py`, which opens files.
`integrity.py` checks any SQLite file. The format sent to the front and to plugins is not here: it is in
`panoptic_back/panoptic/core/databases/data_api/`. The application does not import them yet. It still runs `panoptic_datadb/`
and `panoptic_back/panoptic/core/databases/`.

## Documents

- [data/TODO.md](data/TODO.md): everything still open in `data.db`: decisions, bugs, code to change. The other documents hold
  only what is decided and true.
- [data/CONTRACT.md](data/CONTRACT.md): what `data.db` is and does. It is the reference.
- `data/schema.py`: the only definition of its tables.
- [data/BENCHMARKS.md](data/BENCHMARKS.md): its measurements.
- `media/`, `vectors/`, `project/` and `panoptic/` have the same: [media/CONTRACT.md](media/CONTRACT.md), [vectors/CONTRACT.md](vectors/CONTRACT.md),
  [project/CONTRACT.md](project/CONTRACT.md), [panoptic/CONTRACT.md](panoptic/CONTRACT.md), each with its `TODO.md`.
- [LATER.md](LATER.md): ideas put aside.

## Tests

```sh
cd panoptic_databases/data/tests    # or media/tests, vectors/tests, project/tests, panoptic/tests
python -m pytest
```
