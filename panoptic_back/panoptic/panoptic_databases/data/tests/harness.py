"""Shared by the tests: a scratch data.db, short edits and reads, and the replay check."""
import json
from types import SimpleNamespace

import placeholders
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.errors import ConflictError
from panoptic.panoptic_databases.data.reader import Reader, dead_rows
from panoptic.panoptic_databases.data.replay import replay, result_rows
from panoptic.panoptic_databases.data.resolver import logged_objects
from panoptic.panoptic_databases.data.schema import open_data_db
from panoptic.panoptic_databases.data.table_ids import (
    FILES, FILE_SOURCES, CONTENT_TAG_VALUES, OP_CREATE, OP_DELETE, CONTENT_VALUES, FOLDERS, INSTANCE_TAG_VALUES,
    CONTENTS, INSTANCE_VALUES, INSTANCES, LogKind, PROPERTIES, TABLES, TAGS, TAG_LISTS, visible_cells,
)
from panoptic.panoptic_databases.data.writer import Delete, Create, Update, Value, Writer

N_ROWS = 8  # instances 1..8 on contents 1..8


SHA = ['%040x' % (i + 1) for i in range(10)]


def Content(h: bytes) -> Create:
    """The create of a content named by its hash; `commit` gives it its id."""
    return Create(CONTENTS, h, {})


def add_contents(writer, items, author=None) -> dict[bytes, int]:
    """Create the contents of these hashes in one commit: `{hash: id}`."""
    items = list(items)
    c = commit(writer, 'import', author, [Content(h) for h in items])
    return {h: writer.register_contents([h])[h] for h in items} if c is None else \
        {h: c.new_ids[(CONTENTS, h)] for h in items}


def commit(writer, source, author, writes, group_id=None):
    """`writer.commit` with negative ids and hashes resolved. The commit gets `new_ids`:
    `{(table_id, negative id or hash): id}`."""
    changes, new_ids = placeholders.resolve(writer.conn, writer.reserve_ids, writes,
                                            register=writer.register_contents)
    c = writer.commit(source, author, changes, group_id=group_id)
    if c is not None:
        c.new_ids = new_ids
    return c


def ids(commits):
    """The id of the first commit an undo / redo flipped, None when it flipped nothing."""
    return commits[0].id if commits else None


class AppWriter(Writer):
    """A writer with undo and redo per author, whose lists are in memory, as an application has."""

    def __init__(self, conn):
        super().__init__(conn)
        self.undone = {}   # author -> ids of the commits a redo can switch on

    def commit(self, source, author, changes, group_id=None):
        c = super().commit(source, author, changes, group_id=group_id)
        if c is not None:
            self.undone.pop(c.author, None)
            for t, i in self.conn.execute("SELECT table_id, k1 FROM entity_log WHERE commit_id = ? AND op = ? "
                                          "AND changes IS NOT NULL", (c.id, OP_CREATE)).fetchall():
                assert self.conn.execute(f"SELECT deleted FROM {TABLES[t].table} WHERE id = ?", (i,)).fetchone() == (0,), \
                    f'commit {c.id} created {TABLES[t].table} {i}, which is hidden'
            for i, parents in self.conn.execute(
                    "SELECT k1, json_extract(changes, '$.parents') FROM entity_log WHERE commit_id = ? AND table_id = ? "
                    "AND json_type(changes, '$.parents') = 'array'", (c.id, TAGS)).fetchall():
                assert Reader(self.conn).tags()[i]['parents'] == json.loads(parents), f'commit {c.id}: a parent of tag {i} is hidden'
        return c

    def set_commit_active(self, commit_id, active):
        try:
            flipped = super().set_commit_active(commit_id, active)
        except ConflictError as e:
            raise AssertionError(f'switching commit {commit_id} was refused: {e}')   # never happens
        if not active:
            for c in flipped:
                self.undone.setdefault(c.author, set()).add(c.id)
        return flipped

    def stacks(self, author=None):
        """The commits an undo and a redo of `author` can switch, oldest first."""
        rows = self.conn.execute("SELECT id, active FROM commits WHERE author IS ? AND id > "
                                 "(SELECT horizon FROM baseline) ORDER BY id", (author,)).fetchall()
        undone = self.undone.get(author, ())
        return [i for i, on in rows if on], [i for i, on in rows if not on and i in undone]

    def undo(self, author=None):
        undo, _redo = self.stacks(author)
        return self.set_commit_active(undo[-1], False) if undo else []

    def redo(self, author=None):
        _undo, redo = self.stacks(author)
        return self.set_commit_active(redo[0], True) if redo else []


def remove(writer, author=None, instances=(), files=(), folders=(), sources=(), contents=()):
    """Delete objects in one commit. Returns the commit and the ids of everything deleted with them."""
    tables = {'instances': INSTANCES, 'files': FILES, 'folders': FOLDERS, 'sources': FILE_SOURCES,
              'contents': CONTENTS}
    given = {'instances': instances, 'files': files, 'folders': folders, 'sources': sources,
             'contents': contents}
    c = writer.commit('ui', author, [Delete(tables[k], i) for k, ids_ in given.items() for i in ids_])
    gone = {k: [] if c is None else [r[0] for r in writer.conn.execute(
        "SELECT k1 FROM entity_log WHERE commit_id = ? AND table_id = ? AND op = ? ORDER BY k1",
        (c.id, t, OP_DELETE))] for k, t in tables.items()}
    return SimpleNamespace(commit=c, **gone)


class Db:
    """A data.db with, made by one setup commit with no author:

    - instance properties NUM, TEXT, TAGS (multi_tags: A1, A2, A3) and MONO (tag: M1, M2, M3);
    - content properties DATE, IMG_TAGS (multi_tags) and IMG_MONO (tag), both on the list I1, I2;
    - contents 1..8 and instances 1..8 (instance i on content i, with no file).
    """

    def __init__(self, path):
        self.conn = open_data_db(path)
        self.writer = AppWriter(self.conn)
        c = commit(self.writer, 'system', None, [
            Create(TAG_LISTS, -1, {'name': 'A'}),
            Create(TAG_LISTS, -2, {'name': 'M'}),
            Create(TAG_LISTS, -3, {'name': 'I'}),
            Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'num'}),
            Create(PROPERTIES, -2, {'dtype': 'text', 'mode': 'instance', 'name': 'text'}),
            Create(PROPERTIES, -3, {'dtype': 'date', 'mode': 'content', 'name': 'date'}),
            Create(PROPERTIES, -4, {'dtype': 'multi_tags', 'mode': 'instance', 'name': 'tags',
                                 'tag_list_id': -1}),
            Create(PROPERTIES, -5, {'dtype': 'tag', 'mode': 'instance', 'name': 'mono',
                                 'tag_list_id': -2}),
            Create(PROPERTIES, -6, {'dtype': 'multi_tags', 'mode': 'content', 'name': 'img_tags',
                                 'tag_list_id': -3}),
            Create(PROPERTIES, -7, {'dtype': 'tag', 'mode': 'content', 'name': 'img_mono',
                                 'tag_list_id': -3}),
            *[Create(TAGS, -(i + 1), {'list_id': lst, 'value': name, 'parents': []})
              for i, (lst, name) in enumerate([(-1, 'a1'), (-1, 'a2'), (-1, 'a3'),
                                               (-2, 'm1'), (-2, 'm2'), (-2, 'm3'),
                                               (-3, 'i1'), (-3, 'i2')])],
            *[Content(codec.hash_from_hex(SHA[i])) for i in range(N_ROWS)],
            *[Create(INSTANCES, -(i + 1), {'contents': [codec.hash_from_hex(SHA[i])]})
              for i in range(N_ROWS)],
        ])
        self.setup = c.id
        n = c.new_ids
        self.LIST_A, self.LIST_M, self.LIST_I = (n[(TAG_LISTS, -i)] for i in (1, 2, 3))
        (self.NUM, self.TEXT, self.DATE, self.TAGS, self.MONO, self.IMG_TAGS,
         self.IMG_MONO) = (n[(PROPERTIES, -i)] for i in range(1, 8))
        (self.A1, self.A2, self.A3, self.M1, self.M2, self.M3, self.I1,
         self.I2) = (n[(TAGS, -i)] for i in range(1, 9))

    def close(self):
        self.conn.close()

    # edits

    def commit(self, *writes, author='u1', source='ui', group_id=None):
        return commit(self.writer, source, author, writes, group_id=group_id)

    def set(self, prop, row, value, author='u1'):
        return self.commit(Value(prop, row, value), author=author)

    def set_num(self, value, author='u1', instance=1):
        return self.set(self.NUM, instance, value, author)

    def set_tags(self, tag_ids, author='u1', instance=1, prop=None):
        return self.set(prop or self.TAGS, instance, list(tag_ids), author)

    def set_mono(self, tag_id, author='u1', instance=1):
        return self.set(self.MONO, instance, tag_id, author)

    def add_tag(self, value='t', author='u1', list_id=None):
        c = self.commit(Create(TAGS, -1, {'list_id': list_id or self.LIST_A, 'value': value,
                                       'parents': []}), author=author)
        return c, c.new_ids[(TAGS, -1)]

    def delete(self, table_id, row_id, author='u1'):
        return self.commit(Delete(table_id, row_id), author=author)

    def rename_prop(self, name, author='u1', pid=None):
        return self.commit(Update(PROPERTIES, pid or self.NUM, {'name': name}), author=author)

    def undo(self, author='u1'):
        return self.writer.undo(author)

    def redo(self, author='u1'):
        return self.writer.redo(author)

    def remove(self, author=None, **objects):
        return remove(self.writer, author, **objects)

    def flip(self, commit, active):
        return self.writer.set_commit_active(commit.id if hasattr(commit, 'id') else commit, active)

    # reads

    def value(self, prop, row):
        """A scalar cell as readers see it: a `tag` cell holding a dead tag is empty."""
        p = self.conn.execute("SELECT mode, dtype FROM properties WHERE id = ? AND deleted = 0", (prop,)).fetchone()
        if p is None:
            return None
        table_id, col = (CONTENT_VALUES, 'content_id') if p[0] == 'content' else (INSTANCE_VALUES, 'instance_id')
        r = self.conn.execute(f"SELECT value FROM {TABLES[table_id].table} WHERE property_id = ? "
                              f"AND {col} = ? AND deleted = 0" + visible_cells(table_id, p[1]), (prop, row)).fetchone()
        return r[0] if r else None

    def num(self, instance=1):
        return self.value(self.NUM, instance)

    def tags(self, instance=1, prop=None):
        return sorted(r[0] for r in self.conn.execute(
            "SELECT tag_id FROM instance_tag_values WHERE property_id = ? AND instance_id = ? AND deleted = 0"
            + visible_cells(INSTANCE_TAG_VALUES, None), (prop or self.TAGS, instance)))

    def image_tags(self, image=1, prop=None):
        return sorted(r[0] for r in self.conn.execute(
            "SELECT tag_id FROM content_tag_values WHERE property_id = ? AND content_id = ? AND deleted = 0"
            + visible_cells(CONTENT_TAG_VALUES, None), (prop or self.IMG_TAGS, image)))

    def mono(self, instance=1):
        return self.value(self.MONO, instance)

    def row(self, table, row_id):
        cols = [c[1] for c in self.conn.execute(f"PRAGMA table_info({table})")]
        live = " AND deleted = 0" if 'deleted' in cols else ""
        r = self.conn.execute(f"SELECT * FROM {table} WHERE id = ?{live}", (row_id,)).fetchone()
        if r is not None and 'deleted' in cols:
            r = tuple(v for c, v in zip(cols, r) if c != 'deleted')
        return r

    def prop_name(self, pid=None):
        r = self.conn.execute("SELECT name FROM properties WHERE id = ? AND deleted = 0",
                              (pid or self.NUM,)).fetchone()
        return r[0] if r else None

    def tag_ids(self):
        return sorted(r[0] for r in self.conn.execute("SELECT id FROM tags WHERE deleted = 0"))

    def stacks(self, author='u1'):
        return self.writer.stacks(author)

    def commit_ids(self):
        """The commits above the horizon."""
        return [r[0] for r in self.conn.execute(
            "SELECT id FROM commits WHERE id > (SELECT horizon FROM baseline) ORDER BY id")]

    def seq(self):
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    def dead_rows(self, since=0):
        """The rows that died after `since`: (table_id, k1, k2, k3, sequence)."""
        return sorted(tuple(r) for r in dead_rows(self.conn, since))

    def state(self):
        """Everything the stack tests look at, as one comparable snapshot."""
        return (self.num(1), self.num(2), self.tags(), self.mono(), self.image_tags(),
                self.prop_name(), self.tag_ids())

    # checks

    def check(self):
        """The result tables equal a from-scratch resolution of the whole log."""
        for hidden in (False, True):  # what readers see, then every row
            expected, got = replay(self.conn, hidden=hidden), result_rows(self.conn, hidden=hidden)
            for table in expected:
                assert got[table] == expected[table], (
                    f"{table} (hidden={hidden}): extra {got[table] - expected[table]}, "
                    f"missing {expected[table] - got[table]}")
        assert_hidden_links(self.conn)
        assert_ids_kept(self.conn)
        assert_one_create_per_entity(self.conn)

    def shadowed_commits(self):
        """Commits whose enabled bit changes nothing in the resolved state."""
        active = {r[0] for r in self.conn.execute("SELECT id FROM commits WHERE active = 1")}
        now = replay(self.conn, active)
        return [cid for cid in self.commit_ids()
                if replay(self.conn, active ^ {cid}) == now]

    def walk_undo(self, visible=True):
        """Undo to the bottom of the stack; with `visible`, every step must change the state."""
        steps = []
        while True:
            before = self.state()
            commit = ids(self.undo())
            if commit is None:
                return steps
            assert not visible or self.state() != before, f'undo of commit {commit} changed nothing'
            steps.append(commit)

    def walk_redo(self, visible=True):
        steps = []
        while True:
            before = self.state()
            commit = ids(self.redo())
            if commit is None:
                return steps
            assert not visible or self.state() != before, f'redo of commit {commit} changed nothing'
            steps.append(commit)


# structure

def add_structure(conn, n_instances=4, sources=(('local', 'loc', '/data/photos'),)):
    """Sources, root folder 1 and subfolder 2, and n contents, files and instances, in one commit
    with no author. An instance that exists gets its file. Returns the sequence."""
    have = {r[0] for r in conn.execute("SELECT id FROM instances WHERE deleted = 0")}
    writes = [Create(FILE_SOURCES, -(sid + 1), {'dtype': dtype, 'name': name, 'root_url': root})
              for sid, (dtype, name, root) in enumerate(sources)]
    writes += [Create(FOLDERS, -1, {'source_id': -1, 'parent': None, 'name': ''}),
               Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 'sub'})]
    for i in range(1, n_instances + 1):
        h = codec.hash_from_hex(SHA[i - 1])
        writes += [Content(h),
                   Create(FILES, -i, {'folder_id': -1 if i % 2 else -2, 'content_id': h,
                                   'name': f'f{i}.jpg', 'created_at': 0})]
        if i in have:
            writes.append(Update(INSTANCES, i, {'contents': [h]}))
        else:
            writes.append(Create(INSTANCES, -i, {'contents': [h]}))
    commit(Writer(conn), 'import', None, writes)
    return conn.execute("SELECT id FROM sequence").fetchone()[0]


def assert_hidden_links(conn):
    """The hidden links are between a deleted owner and a row alive by its own log: hidden, or an instance without
    that content."""
    for owner_table, owner_id, table_id, i in conn.execute("SELECT * FROM hidden_links").fetchall():
        link = f"hidden link of {TABLES[table_id].table} {i} to {TABLES[owner_table].table} {owner_id}"
        hidden = [(owner_table, owner_id)] + [(table_id, i)] * (table_id != INSTANCES)
        for table, row in hidden:
            assert conn.execute(f"SELECT deleted FROM {TABLES[table].table} WHERE id = ?", (row,)).fetchone() == (1,), link
        assert logged_objects(conn.cursor(), table_id, [i])[i][1], link


def assert_one_create_per_entity(conn):
    """No entity is created twice in the log."""
    entity = ', '.join(str(t) for t, info in TABLES.items() if info.fields)
    twice = conn.execute(
        f"SELECT table_id, k1, k2 FROM entity_log WHERE op = 1 AND table_id IN ({entity}) "
        "GROUP BY 1, 2, 3 HAVING COUNT(*) > 1 LIMIT 10").fetchall()
    assert twice == [], f"entities created more than once: {twice}"


# The unique keys: name -> (key columns, the rows it is about). A dead row holds its key too.
UNIQUE_KEYS = {
    'files': (('folder_id', 'name'), None),
    'folders': (('parent', 'name'), 'parent IS NOT NULL'),
    'folders_root': (('source_id',), 'parent IS NULL'),
    'contents': (('hash',), None),
}


def _ids_without_row(conn, info) -> list[int]:
    return [r[0] for r in conn.execute(
        f"SELECT DISTINCT k1 FROM entity_log WHERE table_id = ? EXCEPT SELECT id FROM {info.table}",
        (info.id,))]


def _zones_without_row(conn) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT z.content_id FROM content_zones z WHERE NOT EXISTS "
        "(SELECT 1 FROM contents c WHERE c.id = z.content_id)")]


def ids_without_row(conn) -> list[tuple[str, int]]:
    """`(table, id)` of every object known by the log or `content_zones` that has no row.

    Empty in a sound file: an erase removes the log rows with the row."""
    out = []
    for info in TABLES.values():
        if info.log is LogKind.CHANGES:
            out += [(info.table, i) for i in _ids_without_row(conn, info)]
    out += [('contents', i) for i in _zones_without_row(conn)]
    return out


def key_rule_violations(conn, limit: int = 10) -> list[str]:
    """The rows that share a unique key, dead rows included, at most `limit` lines. Empty in a sound file."""
    out = []
    for name, (cols, cond) in UNIQUE_KEYS.items():
        table = 'folders' if name == 'folders_root' else name
        where = ' AND '.join([*(f"{c} IS NOT NULL" for c in cols), *([cond] if cond else [])])
        part = ', '.join(cols)
        out += [f"{name}: rows {ids} share the key {key}" for *key, ids in conn.execute(
            f"SELECT {part}, group_concat(id) FROM {table} WHERE {where} GROUP BY {part} "
            f"HAVING COUNT(*) > 1 LIMIT ?  -- any row", (limit,))]
    return out[:limit]


def assert_ids_kept(conn):
    """Every id the log knows has a row, live or dead, and no two rows share a unique key."""
    lost = ids_without_row(conn)
    assert lost == [], f"logged ids without a base row: {lost[:10]}"
    keys = key_rule_violations(conn)
    assert keys == [], f"key rule broken: {keys}"
