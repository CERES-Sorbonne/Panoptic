"""Random histories of every operation on a data.db: writes, undo, redo, commit flips, compaction,
erases, vacuum. After each step:

- the result tables equal a full replay of the log (`Db.check`), and hold no reference to a row that
  is not alive;
- a front that only applies deltas (`Front`) holds what a front that has just loaded does. `fast`
  asks after each step; `late` rarely, so dead rows, erases and owners that came back lie between.

`python test_datadb_stress.py LOW HIGH` runs more seeds (repo folder of the backend as cwd).
"""
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

if __name__ == '__main__':
    sys.path[:0] = [str(Path(__file__).parents[2])]

import pytest

from datadb_harness import Db
from test_datadb_structure import _random_structural_write
from test_datadb_writer import _random_write
from panoptic.core.databases.datadb import compaction, vacuum
from panoptic.core.databases.datadb.replay import result_rows
from panoptic_datadb import codec
from panoptic_datadb.codec import ValueTypeError
from panoptic_datadb.errors import WriteError
from panoptic_datadb.reader import Reader, erase_dead_cells
from panoptic_datadb.table_ids import (
    CONTENTS, FILES, FOLDERS, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES, PROPERTIES, TABLE_IDS,
    TABLES, TAG_TABLE_IDS, TAGS, VALUE_TABLE_IDS, visible_cells,
)
from panoptic_datadb.writer import Create, Delete, Update

STEPS = 40
OBJECTS = ('files', 'folders', 'file_sources', 'contents', 'instances', 'tags', 'properties', 'tag_lists')
INSTANCE_TABLES = (INSTANCE_VALUES, INSTANCE_TAG_VALUES)
ACTIONS = {'write': 12, 'undo': 2.5, 'redo': 2.5, 'flip': 1.5, 'flip_back': 1, 'delete_undo': 1.5,
           'compact': .25, 'erase_all': .2, 'erase_one': .3, 'erase_commit': .3, 'vacuum': .3,
           'erase_dead_cells': .4}


def loaded(conn) -> dict:
    """What a front that has just loaded holds: `{part: {key: value}}`."""
    r = Reader(conn)
    cells = {}
    dtypes = dict(conn.execute("SELECT id, dtype FROM properties WHERE deleted = 0"))
    for t in VALUE_TABLE_IDS:
        for pid, dtype in dtypes.items():
            for row, value in conn.execute(
                    f"SELECT {TABLES[t].keys[1]}, value FROM {TABLES[t].table} WHERE property_id = ? "
                    f"AND deleted = 0{visible_cells(t, dtype)}", (pid,)):
                cells[(t, pid, row)] = value
    for t in TAG_TABLE_IDS:
        tags = defaultdict(list)
        for pid, row, tag, weight in conn.execute(
                f"SELECT property_id, {TABLES[t].keys[1]}, tag_id, weight FROM {TABLES[t].table} "
                f"WHERE deleted = 0{visible_cells(t, None)}"):
            tags[(t, pid, row)].append((tag, weight) if dtypes.get(pid) == codec.WEIGHTED_MULTI_TAGS else tag)
        cells.update({k: tuple(sorted(v)) for k, v in tags.items()})
    schema = {'properties': r.properties(), 'property_groups': r.property_groups(), 'tags': r.tags(),
              'tag_lists': r.tag_lists(), 'file_sources': r.file_sources()}
    return {
        'cells': cells,
        'instances': {d['id']: (d['key'], json.dumps(d['contents'], default=list)) for d in r.instances()},
        'contents': dict(conn.execute("SELECT id, hash FROM contents WHERE deleted = 0")),
        'files': {i: row for i, *row in conn.execute(
            "SELECT id, folder_id, content_id, name FROM files WHERE deleted = 0")},
        'folders': {i: row for i, *row in conn.execute(
            "SELECT id, source_id, parent, name FROM folders WHERE deleted = 0")},
        'schema': {k: json.dumps(v, sort_keys=True, default=str) for k, v in schema.items()},
    }


class Front:
    """A client that loads once, then applies deltas; it loads again only when `Reader.stale`."""

    def __init__(self, conn):
        self.conn = conn
        self.reader = Reader(conn)
        self.load()

    def load(self) -> None:
        self.sequence = self.reader.sequence()
        self.parts = loaded(self.conn)

    def sync(self) -> None:
        if self.reader.stale(self.sequence):
            return self.load()
        changes, parts = self.reader.changes_since(self.sequence), self.parts
        dead = defaultdict(set)
        for t, k1, k2, _k3, _hash in changes.dead_rows:
            dead[t].add(k1)
            if t in VALUE_TABLE_IDS:
                parts['cells'].pop((t, k1, k2), None)
        for t, name in ((INSTANCES, 'instances'), (CONTENTS, 'contents'), (FILES, 'files'), (FOLDERS, 'folders')):
            for i in dead[t]:
                parts[name].pop(i, None)
        # what the dead objects owned, which the delta does not list
        one_tag = {r[0] for r in self.conn.execute("SELECT id FROM properties WHERE dtype = ?", (codec.TAG,))}
        for key, value in list(parts['cells'].items()):
            t, pid, row = key
            if pid in dead[PROPERTIES] or row in dead[INSTANCES if t in INSTANCE_TABLES else CONTENTS]:
                del parts['cells'][key]
            elif t in TAG_TABLE_IDS:
                left = tuple(x for x in value if (x[0] if isinstance(x, tuple) else x) not in dead[TAGS])
                if left:
                    parts['cells'][key] = left
                else:
                    del parts['cells'][key]
            elif pid in one_tag and value in dead[TAGS]:
                del parts['cells'][key]
        for t, rows in changes.values.items():
            for pid, row, value, _dtype in rows:
                if value is None:
                    parts['cells'].pop((t, pid, row), None)
                else:
                    parts['cells'][(t, pid, row)] = value
        for key, tags in changes.tag_cells.items():
            if tags:
                parts['cells'][key] = tuple(sorted(tags))
            else:
                parts['cells'].pop(key, None)
        for d in changes.contents:
            parts['contents'][d['id']] = d['hash']
        for d in changes.instances:
            parts['instances'][d['id']] = (d['key'], json.dumps(changes.instance_lists[d['id']], default=list))
        for d in changes.files:
            parts['files'][d['id']] = [d['folder_id'], d['content_id'], d['name']]
        for d in changes.folders:
            parts['folders'][d['id']] = [d['source_id'], d['parent'], d['name']]
        for name, rows in changes.small.items():
            parts['schema'][name] = json.dumps(rows, sort_keys=True, default=str)
        self.sequence = changes.sequence


def alive(db, table: str) -> list[int]:
    return [r[0] for r in db.conn.execute(f"SELECT id FROM {table} WHERE deleted = 0")]


def dangling(conn) -> dict:
    """The rows that name a row that is not alive; for a dead cell, one that does not exist."""
    refs = [('files', 'folder_id', 'folders'), ('files', 'content_id', 'contents'),
            ('folders', 'source_id', 'file_sources')]
    queries = {f'{t}.{col}': f"SELECT {col} FROM {t} WHERE deleted = 0 AND {col} NOT IN "
                             f"(SELECT id FROM {to} WHERE deleted = 0)" for t, col, to in refs}
    for col, to in (('content_id', 'contents'), ('instance_id', 'instances')):
        queries[f'instance_files.{col}'] = (f"SELECT {col} FROM instance_files WHERE {col} NOT IN "
                                            f"(SELECT id FROM {to} WHERE deleted = 0)")
    for t in (*VALUE_TABLE_IDS, *TAG_TABLE_IDS):
        table, row = TABLES[t].table, TABLES[t].keys[1]
        for col, to in ((row, 'instances' if t in INSTANCE_TABLES else 'contents'), ('property_id', 'properties')):
            queries[f'{table}.{col}'] = (
                f"SELECT {col} FROM {table} c WHERE NOT EXISTS (SELECT 1 FROM {to} o WHERE o.id = c.{col} "
                f"AND o.deleted <= c.deleted)")
    return {name: found for name, sql in queries.items() if (found := conn.execute(sql).fetchall())}


def random_write(db, rng, file_mode_property: int) -> list:
    kind = rng.random()
    if kind < .55:
        return _random_structural_write(db, rng, file_mode_property)
    if kind < .8 and alive(db, 'instances') and alive(db, 'contents') and alive(db, 'tags'):
        return _random_write(db, rng, None)
    table = rng.choice(('contents', 'files', 'instances'))
    ids = alive(db, table)
    if not ids:
        return []
    i = rng.choice(ids)
    if table == 'contents':
        return [Delete(CONTENTS, i)]
    if table == 'instances':
        return [Update(INSTANCES, i, {'key': f'k{rng.randrange(5)}'})]
    if rng.random() < .5:
        return [Update(FILES, i, {'name': f'f{rng.randrange(6)}.jpg'})]
    images = [r[0] for r in db.conn.execute("SELECT id FROM contents WHERE deleted = 0 AND hash IS NOT NULL")]
    return [Update(FILES, i, {'content_id': rng.choice(images)})]


def step(db, rng, action: str, author: str | None, who: int, late: Front) -> None:
    conn = db.conn
    if action in ('flip', 'flip_back', 'compact', 'erase_commit') and not db.commit_ids():
        return
    if action == 'write':
        db.commit(*random_write(db, rng, who), author=author)
    elif action in ('undo', 'redo'):
        getattr(db, action)(author)
    elif action in ('flip', 'flip_back'):
        commit = rng.choice(db.commit_ids())
        active = bool(conn.execute("SELECT active FROM commits WHERE id = ?", (commit,)).fetchone()[0])
        before = result_rows(conn)
        if db.flip(commit, not active) and action == 'flip_back':
            db.flip(commit, active)
            assert result_rows(conn) == before
    elif action == 'delete_undo':
        table = rng.choice(OBJECTS[:5])
        if ids := alive(db, table):
            i, before = rng.choice(ids), result_rows(conn)
            if db.commit(Delete(TABLE_IDS[table], i), author='deleter'):
                assert i not in alive(db, table)
                db.undo('deleter')
                assert result_rows(conn) == before
    elif action == 'compact':
        before = loaded(conn)['cells']
        done = compaction.compact(conn, rng.choice(db.commit_ids()))
        if done and not done.content_ids:
            assert loaded(conn)['cells'] == before
    elif action == 'erase_all':
        compaction.erase_deleted(conn)
    elif action == 'erase_one':
        table = rng.choice(OBJECTS)
        if ids := [r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE deleted = 1")]:
            compaction.erase_deleted(conn, [(TABLE_IDS[table], rng.choice(ids), 0, 0)])
    elif action == 'erase_commit':
        compaction.erase_commit(conn, rng.choice(db.commit_ids()))
    elif action == 'vacuum':
        vacuum.vacuum(conn)
    elif action == 'erase_dead_cells':
        erase_dead_cells(conn, below=late.sequence + 1)


def run(folder: Path, seed: int) -> None:
    rng = random.Random(seed)
    db = Db(folder / f'{seed}.db')
    try:
        who = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'file', 'name': 'who'}),
                        author=None).new_ids[(PROPERTIES, -1)]
        fast, late = Front(db.conn), Front(db.conn)
        for n in range(STEPS):
            action, = rng.choices(list(ACTIONS), list(ACTIONS.values()))
            where = f'seed {seed}, step {n}: {action}'
            try:
                step(db, rng, action, rng.choice(('u1', 'u2', None)), who, late)
            except (WriteError, ValueTypeError):
                pass   # refused: nothing is written
            db.check()
            assert dangling(db.conn) == {}, where
            for name, front in (('fast', fast), ('late', late)):
                if front is fast or rng.random() < .15:
                    front.sync()
                    expected = loaded(db.conn)
                    for part, held in front.parts.items():
                        assert held == expected[part], f'{where}: {part} of the {name} front'
        assert db.conn.execute("PRAGMA integrity_check").fetchone()[0] == 'ok'
    finally:
        db.close()


@pytest.mark.parametrize('seed', range(24))
def test_random_history(tmp_path, seed):
    run(tmp_path, seed)


if __name__ == '__main__':
    import tempfile
    import traceback
    failed = []
    for s in range(int(sys.argv[1]), int(sys.argv[2])):
        with tempfile.TemporaryDirectory() as d:
            try:
                run(Path(d), s)
            except Exception:
                failed.append(s)
                traceback.print_exc()
    print('failed seeds:', failed)
