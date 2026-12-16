"""Shared harness of the layout 3 writer tests: a scratch data.db with a few properties and
tags, edits and reads in the shape the tests talk about, and the replay check."""
from types import SimpleNamespace

from panoptic.core.databases.data.models import Property, UpsertCommit
from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTIES
from panoptic.core.databases.layout3 import codec, placeholders
from panoptic.core.databases.layout3.adapter import Adapter
from panoptic.core.databases.layout3.adapter_writes import ApiWriter
from panoptic.core.databases.layout3.replay import replay, result_rows
from panoptic.core.databases.layout3.schema import open_data_db, write_transaction
from panoptic.core.databases.layout3.table_ids import (
    FILE_PATHS, FILE_SOURCES, FILE_TAG_VALUES, FILE_VALUES, FOLDERS, INSTANCE_TAG_VALUES,
    INSTANCE_VALUES, INSTANCES, PROPERTIES, TABLES, TAGS, TAG_LISTS, visible_cells,
)
from panoptic.core.databases.layout3.writer import Delete, Image, Create, Update, Value, Writer, stacks

N_ROWS = 8   # instances 1..8 on images 1..8, made by the Db setup commit


SHA = ['%040x' % (i + 1) for i in range(10)]


def commit(writer, source, author, writes, group_id=None):
    """`writer.commit` of `writes` whose negative ids are placeholders, resolved as the API
    does (`placeholders.resolve`). The commit (or None) gets `new_ids`, the map
    `{(table_id, placeholder): id}`."""
    changes, new_ids = placeholders.resolve(writer.conn, writer.reserve_ids, writes)
    c = writer.commit(source, author, changes, group_id=group_id)
    if c is not None:
        c.new_ids = new_ids
    return c


def ids(commits):
    """The id of the first commit an undo / redo flipped, None when it flipped nothing."""
    return commits[0].id if commits else None


class Db:
    """A data.db with, created by one authorless setup commit:

    - NUM (instance number), TEXT (instance text), DATE (image date);
    - TAGS (instance multi_tags) on list LIST_A with tags A1, A2, A3;
    - MONO (instance tag) on list LIST_M with tags M1, M2, M3;
    - IMG_TAGS (image multi_tags) on list LIST_I with tags I1, I2;
    - IMG_MONO (image tag) on list LIST_I too;
    - images 1..8 and instances 1..8 (instance i on image i, no file): values need their row.
    """

    def __init__(self, path):
        self.conn = open_data_db(path)
        self.writer = Writer(self.conn)
        c = commit(self.writer, 'system', None, [
            Create(TAG_LISTS, -1, {'name': 'A'}),
            Create(TAG_LISTS, -2, {'name': 'M'}),
            Create(TAG_LISTS, -3, {'name': 'I'}),
            Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'num'}),
            Create(PROPERTIES, -2, {'dtype': 'text', 'mode': 'instance', 'name': 'text'}),
            Create(PROPERTIES, -3, {'dtype': 'date', 'mode': 'file', 'name': 'date'}),
            Create(PROPERTIES, -4, {'dtype': 'multi_tags', 'mode': 'instance', 'name': 'tags',
                                 'tag_list_id': -1}),
            Create(PROPERTIES, -5, {'dtype': 'tag', 'mode': 'instance', 'name': 'mono',
                                 'tag_list_id': -2}),
            Create(PROPERTIES, -6, {'dtype': 'multi_tags', 'mode': 'file', 'name': 'img_tags',
                                 'tag_list_id': -3}),
            Create(PROPERTIES, -7, {'dtype': 'tag', 'mode': 'file', 'name': 'img_mono',
                                 'tag_list_id': -3}),
            *[Create(TAGS, -(i + 1), {'list_id': lst, 'value': name, 'parents': []})
              for i, (lst, name) in enumerate([(-1, 'a1'), (-1, 'a2'), (-1, 'a3'),
                                               (-2, 'm1'), (-2, 'm2'), (-2, 'm3'),
                                               (-3, 'i1'), (-3, 'i2')])],
            *[Image(codec.hash_from_hex(SHA[i]), 10) for i in range(N_ROWS)],
            *[Create(INSTANCES, -(i + 1), {'files': [[codec.hash_from_hex(SHA[i]), None]]})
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

    # --- edits -----------------------------------------------------------------------------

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

    def flip(self, commit, active):
        return self.writer.set_commit_active(commit.id if hasattr(commit, 'id') else commit, active)

    # --- reads -----------------------------------------------------------------------------

    def value(self, prop, row):
        """A scalar cell (instance or image, by the property's mode), as readers see it: a
        `tag` cell holding a dead tag is empty (01 §3, hidden rows)."""
        p = self.conn.execute("SELECT mode, dtype FROM properties WHERE id = ?", (prop,)).fetchone()
        table_id, col = (FILE_VALUES, 'file_id') if p and p[0] == 'file' else (INSTANCE_VALUES, 'instance_id')
        r = self.conn.execute(f"SELECT value FROM {TABLES[table_id].table} WHERE property_id = ? "
                              f"AND {col} = ?" + visible_cells(table_id, p and p[1]), (prop, row)).fetchone()
        return r[0] if r else None

    def num(self, instance=1):
        return self.value(self.NUM, instance)

    def tags(self, instance=1, prop=None):
        return sorted(r[0] for r in self.conn.execute(
            "SELECT tag_id FROM instance_tag_values WHERE property_id = ? AND instance_id = ?"
            + visible_cells(INSTANCE_TAG_VALUES, None), (prop or self.TAGS, instance)))

    def image_tags(self, image=1, prop=None):
        return sorted(r[0] for r in self.conn.execute(
            "SELECT tag_id FROM file_tag_values WHERE property_id = ? AND file_id = ?"
            + visible_cells(FILE_TAG_VALUES, None), (prop or self.IMG_TAGS, image)))

    def mono(self, instance=1):
        return self.value(self.MONO, instance)

    def row(self, table, row_id):
        r = self.conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        return r

    def prop_name(self, pid=None):
        r = self.conn.execute("SELECT name FROM properties WHERE id = ?",
                              (pid or self.NUM,)).fetchone()
        return r[0] if r else None

    def tag_ids(self):
        return sorted(r[0] for r in self.conn.execute("SELECT id FROM tags"))

    def stacks(self, author='u1'):
        return stacks(self.conn, author)

    def commit_ids(self):
        return [r[0] for r in self.conn.execute("SELECT id FROM commits WHERE id > 0 ORDER BY id")]

    def seq(self):
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    def tombstones(self, since=0):
        return sorted(tuple(r) for r in self.conn.execute(
            "SELECT table_id, k1, k2, k3, sequence FROM tombstones WHERE sequence > ?", (since,)))

    def state(self):
        """Everything the stack tests look at, as one comparable snapshot."""
        return (self.num(1), self.num(2), self.tags(), self.mono(), self.image_tags(),
                self.prop_name(), self.tag_ids())

    # --- checks ----------------------------------------------------------------------------

    def check(self):
        """The result tables equal a from-scratch resolution of the whole log."""
        for hidden in (False, True):   # what readers see, then every row (01 §3, hidden rows)
            expected, got = replay(self.conn, hidden=hidden), result_rows(self.conn, hidden=hidden)
            for table in expected:
                assert got[table] == expected[table], (
                    f"{table} (hidden={hidden}): extra {got[table] - expected[table]}, "
                    f"missing {expected[table] - got[table]}")

    def shadowed_commits(self):
        """Commits whose enabled bit changes nothing in the resolved state."""
        active = {r[0] for r in self.conn.execute("SELECT id FROM commits WHERE active = 1")}
        now = replay(self.conn, active)
        return [cid for cid in self.commit_ids()
                if replay(self.conn, active ^ {cid}) == now]

    def walk_undo(self):
        """Undo to the bottom of the stack, asserting every step changes something."""
        steps = []
        while True:
            before = self.state()
            commit = ids(self.undo())
            if commit is None:
                return steps
            assert self.state() != before, f'undo of commit {commit} changed nothing'
            steps.append(commit)

    def walk_redo(self):
        steps = []
        while True:
            before = self.state()
            commit = ids(self.redo())
            if commit is None:
                return steps
            assert self.state() != before, f'redo of commit {commit} changed nothing'
            steps.append(commit)


# ---------------------------------------------------------------------------------------------
# structure through the structural writer (step 4)

def add_structure(conn, n_instances=4, sources=(('local', 'loc', '/data/photos'),)):
    """Images 1..n, a source with root folder 1 and subfolder 2, file i in folder 1 or 2,
    instance i on image i and file i. One commit (source 'import', no author), one sequence.
    Instances that already exist (made by `Db`) get their file."""
    have = {r[0] for r in conn.execute("SELECT id FROM instances")}
    writes = [Create(FILE_SOURCES, -(sid + 1), {'dtype': dtype, 'name': name, 'root_url': root})
              for sid, (dtype, name, root) in enumerate(sources)]
    writes += [Create(FOLDERS, -1, {'source_id': -1, 'parent': None, 'name': ''}),
               Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 'sub'})]
    for i in range(1, n_instances + 1):
        h = codec.hash_from_hex(SHA[i - 1])
        writes += [Image(h, 10),
                   Create(FILE_PATHS, -i, {'folder_id': -1 if i % 2 else -2, 'file_id': h,
                                   'name': f'f{i}.jpg', 'created_at': 0})]
        if i in have:
            writes.append(Update(INSTANCES, i, {'files': [[h, -i]]}))
        else:
            writes.append(Create(INSTANCES, -i, {'files': [[h, -i]]}))
    commit(Writer(conn), 'import', None, writes)
    return conn.execute("SELECT id FROM sequence").fetchone()[0]


# --- API adapter tests (step 5) ----------------------------------------------------------

def make_api(path, n_instances=4):
    """A data.db with `add_structure`, the system properties and, through the API writer,
    num/text/cb (instance), date (image), tags (instance multi_tags: a, b child of a) and
    mono (image tag: m1, m2). Returns conn, adapter `a`, writer `w`, and the ids by name:
    `P` properties, `T` tags, `S` system properties by key."""
    conn = open_data_db(path)
    add_structure(conn, n_instances)
    w, a = ApiWriter(conn), Adapter(conn)
    # the system properties are created with the file at fixed ids (step 7)
    resp = w.upsert({
        'properties': [
            {'id': -1, 'name': 'num', 'type': 'number', 'mode': 'id'},
            {'id': -2, 'name': 'text', 'type': 'text', 'mode': 'id'},
            {'id': -3, 'name': 'date', 'type': 'date', 'mode': 'sha1'},
            {'id': -4, 'name': 'tags', 'type': 'multi_tags', 'mode': 'id'},
            {'id': -5, 'name': 'mono', 'type': 'tag', 'mode': 'sha1'},
            {'id': -6, 'name': 'cb', 'type': 'checkbox', 'mode': 'id'},
        ],
        'tags': [{'id': -1, 'property_id': -4, 'value': 'a', 'color': 1},
                 {'id': -2, 'property_id': -4, 'value': 'b', 'parents': [-1]},
                 {'id': -3, 'property_id': -5, 'value': 'm1'},
                 {'id': -4, 'property_id': -5, 'value': 'm2'}],
    }, author='setup')
    P = {p['name']: p['id'] for p in resp['properties']}
    T = {t['value']: t['id'] for t in resp['tags']}
    S = {p.system_key: p.id for p in a.get_properties() if p.system_key}
    return SimpleNamespace(conn=conn, a=a, w=w, P=P, T=T, S=S)


def set_values(api, iv=(), sv=(), author='alice'):
    return api.w.upsert({'instance_values': [{'property_id': p, 'instance_id': i, 'value': v} for p, i, v in iv],
                         'image_values': [{'property_id': p, 'sha1': s, 'value': v} for p, s, v in sv]},
                        author=author)
