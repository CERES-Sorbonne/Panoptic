"""Adapter, reads: objects, values, commits, image paths and counts."""
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

from harness import SHA, AppWriter, add_structure, commit
from panoptic.core.databases.data_api.adapter import Adapter, FileModeError, commit_timestamp, local_datetime
from panoptic.core.databases.data_api.types import SYSTEM_PROPERTIES
from panoptic_databases.data import codec
from panoptic_databases.data.schema import open_data_db, write_transaction
from panoptic_databases.data.table_ids import INSTANCES, PROPERTIES, SYSTEM_PROPERTY_IDS, TAG_LISTS, TAGS
from panoptic_databases.data.writer import Create, Update, Value

TS_RE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}')


def make_api(path, n_instances=4):
    """`add_structure`, and a few properties and tags. Returns `conn`, the
    adapter `a`, the writer `w`, and ids by name: `P` properties, `T` tags, `S` system properties."""
    conn = open_data_db(path)
    add_structure(conn, n_instances)
    w, a = AppWriter(conn), Adapter(conn)
    properties = [('num', 'number', 'instance'), ('text', 'text', 'instance'), ('date', 'date', 'file'),
                  ('tags', 'multi_tags', 'instance'), ('mono', 'tag', 'file'), ('cb', 'checkbox', 'instance')]
    tags = [('a', 'tags', []), ('b', 'tags', ['a']), ('m1', 'mono', []), ('m2', 'mono', [])]
    pid = {name: -k for k, (name, *_) in enumerate(properties, 1)}
    tid = {value: -k for k, (value, *_) in enumerate(tags, 1)}
    lists = [name for name, dtype, _m in properties if dtype in ('tag', 'multi_tags')]
    made = commit(w, 'ui', 'setup', [
        *[Create(TAG_LISTS, pid[name], {'name': name}) for name in lists],
        *[Create(PROPERTIES, pid[name], {'name': name, 'dtype': dtype, 'mode': mode,
                                         'tag_list_id': pid[name] if name in lists else None})
          for name, dtype, mode in properties],
        *[Create(TAGS, tid[value], {'list_id': pid[prop], 'value': value, 'color': 1,
                                    'parents': [tid[p] for p in parents]}) for value, prop, parents in tags],
    ]).new_ids
    P = {name: made[(PROPERTIES, i)] for name, i in pid.items()}
    T = {value: made[(TAGS, i)] for value, i in tid.items()}
    S = {p.system_key: p.id for p in a.get_properties() if p.system_key}
    return SimpleNamespace(conn=conn, a=a, w=w, P=P, T=T, S=S)


def set_values(api, iv=(), sv=(), author='alice'):
    """One commit of cells: `iv` (property, instance, value), `sv` (property, sha1, value)."""
    files = api.a.reader.content_ids([s for _p, s, _v in sv])
    return api.w.commit('ui', author, [Value(p, i, v) for p, i, v in iv]
                        + [Value(p, files[s], v) for p, s, v in sv])


@pytest.fixture
def api(tmp_path):
    x = make_api(tmp_path / 'data.db')
    yield x
    x.conn.close()


def test_properties_keep_v2_modes_and_tag_list_ids(api):
    props = {p.id: p for p in api.a.get_properties()}
    assert props[api.S['name']].mode == 'file' and props[api.S['folder']].mode == 'sha1'
    assert props[api.S['width']].mode == 'sha1' and props[api.S['id']].mode == 'id'
    assert all(props[pid].tag_list_id is None for pid in api.S.values())
    assert all(props[pid].tag_list_id == pid for pid in api.P.values())  # a property shows its own id as its list
    assert props[api.P['date']].mode == 'sha1' and props[api.P['num']].mode == 'id'


def test_tags_list_id_is_the_owning_property(api):
    tags = {t.id: t for t in api.a.get_tags()}
    assert tags[api.T['a']].list_id == api.P['tags'] and tags[api.T['m1']].list_id == api.P['mono']
    assert tags[api.T['b']].parents == [api.T['a']]
    assert [t.id for t in api.a.get_tags(list_id=api.P['mono'])] == [api.T['m1'], api.T['m2']]


# values

def test_value_types_at_the_api(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 2.5), (P['cb'], 1, True), (P['cb'], 2, False),
                        (P['tags'], 1, [T['b'], T['a']]), (P['text'], 2, '')],
               sv=[(P['date'], SHA[0], '2024-09-01T00:00:00Z'), (P['mono'], SHA[1], T['m2'])])
    got = api.a.instance_values([1, 2, 3], list(P.values()))
    assert got[1] == {P['num']: 2.5, P['cb']: True, P['tags']: sorted([T['a'], T['b']]),
                      P['date']: '2024-09-01T00:00:00.000Z'}
    assert got[2] == {P['cb']: False, P['text']: '', P['mono']: [T['m2']]}
    assert 3 not in got


def test_value_rows_in_v2_structs(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 1), (P['tags'], 2, [T['a']])], sv=[(P['mono'], SHA[2], T['m1'])])
    assert [(v.property_id, v.instance_id, v.value, v.operation) for v in api.a.get_instance_values()] == \
        [(P['num'], 1, 1, 1)]
    assert [(v.instance_id, v.tag_id) for v in api.a.get_instance_tag_values(property_id=P['tags'])] == [(2, T['a'])]
    assert [(v.sha1, v.tag_id) for v in api.a.get_sha1_tag_values(operation=1)] == [(SHA[2], T['m1'])]
    assert api.a.get_sha1_tag_values(operation=-1) == []
    assert api.a.get_sha1_values() == []


def test_filters_push_down(api):
    assert [i.id for i in api.a.get_instances(file_id=[2, 3])] == [2, 3]
    assert [i.sha1 for i in api.a.get_instances(id=1)] == [SHA[0]]
    assert [f.id for f in api.a.get_files(folder_id=[2])] == [2, 4]
    assert [p.id for p in api.a.get_properties(id=[api.P['num'], 999])] == [api.P['num']]
    assert [f.id for f in api.a.get_folders(source_id=1, parent=None)] == [1]


def test_file_mode_is_refused(api):
    with pytest.raises(FileModeError):
        api.a.get_values_for_instances([1], api.P['text'], 'file', None)
    with pytest.raises(FileModeError):
        api.a.get_full_column(api.P['text'], 'file', None)
    # the system properties that describe a file are readable
    assert api.a.get_values_for_instances([1], api.S['name'], 'file', 'name') == {1: 'f1.jpg'}


# commits

def test_commit_shapes_and_timestamps(api):
    set_values(api, iv=[(api.P['num'], 1, 1)])
    commits = api.a.commits()
    assert [c['id'] for c in commits] == sorted((c['id'] for c in commits), reverse=True)
    assert 0 not in [c['id'] for c in commits]
    top = commits[0]
    assert set(top) == {'id', 'group_id', 'source', 'timestamp', 'active', 'author'}
    assert top['group_id'] == top['id'] and top['author'] == 'alice' and top['active'] == 1
    assert TS_RE.fullmatch(top['timestamp'])
    ms = api.conn.execute("SELECT timestamp FROM commits WHERE id = ?", (top['id'],)).fetchone()[0]
    assert top['timestamp'] == commit_timestamp(ms)
    assert local_datetime(ms) == datetime.fromtimestamp(ms // 1000).replace(microsecond=ms % 1000 * 1000)
    assert commit_timestamp(1_700_000_000_000).endswith('.000000')  # always 6 decimals
    assert [c.id for c in api.a.get_commits(limit=2, offset=1)] == [c['id'] for c in commits[1:3]]
    assert api.a.get_commits(group_id=top['id'])[0].id == top['id']


def test_commit_stats(api):
    P, T = api.P, api.T
    c = set_values(api, iv=[(P['num'], 1, 1), (P['tags'], 1, [T['a'], T['b']])], sv=[(P['mono'], SHA[0], T['m1'])])
    assert api.a.get_commit_stats([c.id]) == {c.id: {'tags': 3, 'values': 1}}   # a one-tag cell counts as a tag


# images, paths, counts

def test_image_refs_and_local_paths(tmp_path):
    api = make_api(tmp_path / 'data.db')
    with write_transaction(api.conn) as (cur, seq):
        cur.execute("INSERT INTO file_sources (id, dtype, name, root_url, sequence) "
                    "VALUES (2, 'iiif', 'Manifest', 'https://ex.org/m.json', ?)", (seq,))
        cur.execute("INSERT INTO folders (id, source_id, parent, name, sequence) VALUES (3, 2, NULL, '', ?)", (seq,))
        cur.execute("INSERT INTO contents (id, kind, hash, sequence) VALUES (5, 1, ?, ?)", (codec.hash_from_hex(SHA[4]), seq))
        cur.execute("INSERT INTO files (id, folder_id, content_id, name, created_at, sequence) "
                    "VALUES (5, 3, 5, 'https://ex.org/img/full/max/0/default.jpg', 0, ?)", (seq,))
    cid = api.a.reader.content_ids(SHA[:5])
    assert api.a.resolve_image_ref(cid[SHA[1]]) == {'kind': 'local', 'path': '/data/photos/sub/f2.jpg'}
    assert api.a.resolve_image_ref(cid[SHA[4]]) == {'kind': 'iiif', 'url': 'https://ex.org/img/full/max/0/default.jpg',
                                                    'source_id': 2}
    assert api.a.resolve_image_ref(999) is None
    assert api.a.get_file_path(cid[SHA[4]]) is None
    assert api.a.get_local_paths() == {cid[SHA[0]]: '/data/photos/f1.jpg', cid[SHA[1]]: '/data/photos/sub/f2.jpg',
                                       cid[SHA[2]]: '/data/photos/f3.jpg', cid[SHA[3]]: '/data/photos/sub/f4.jpg'}
    assert [f.name for f in api.a.get_folders() if f.id == 3] == ['Manifest']
    assert api.a.count_image_files() == 5  # file 5 has no instance and still counts
    api.conn.close()


def test_tag_and_folder_counts(api):
    P, T = api.P, api.T
    api.conn.execute("INSERT INTO instances (id, sequence) VALUES (9, 1)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 0, 2, 4)")
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']]), (P['tags'], 2, [T['a']])],
               sv=[(P['mono'], SHA[0], T['m1']), (P['mono'], SHA[1], T['m1'])])
    counts = {c['tag_id']: c for c in api.a.get_tag_counts()}
    assert counts[T['a']] == {'tag_id': T['a'], 'instance_count': 2, 'sha1_count': 0}
    assert counts[T['m1']] == {'tag_id': T['m1'], 'instance_count': 0, 'sha1_count': 2}
    assert [c['tag_id'] for c in api.a.get_tag_counts(property_id=P['mono'])] == [T['m1']]
    assert api.a.count_instances_per_folder() == {1: 5, 2: 3}


def test_the_api_image_of_an_instance_is_position_0(tmp_path):
    api = make_api(tmp_path / 'data.db')
    api.w.commit('t', None, [Update(INSTANCES, 1, {'contents': [[3, 3], [1, 1]]})])
    inst = {i.id: i for i in api.a.get_instances()}
    assert (inst[1].sha1, inst[1].file_id) == (SHA[2], 3)
    assert [i.id for i in api.a.get_instances(file_id=1)] == []           # file 1 is not position 0
    assert sorted(i.id for i in api.a.get_instances(file_id=3)) == [1, 3]
    api.w.commit('t', None, [Update(INSTANCES, 1, {'contents': []})])
    inst = {i.id: i for i in api.a.get_instances()}
    assert (inst[1].sha1, inst[1].file_id) == (None, None)
    api.conn.close()


def test_every_listed_system_property_exists():
    assert {p.key for p in SYSTEM_PROPERTIES} <= set(SYSTEM_PROPERTY_IDS)
