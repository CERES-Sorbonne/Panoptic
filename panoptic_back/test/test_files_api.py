"""Files without an instance: their rows, their values, the file-level export and the `file_id`
import key, on a real project (the 10 images of test/data/images).

A file without an instance is made by deleting an instance: the file stays.
"""
from pathlib import Path

import pytest

from instance_helpers import add_instance_per_path
from panoptic.core.importer.importer import Importer
from panoptic.core.project.project import Project
from route_client import ProjectClient

IMAGES = Path(__file__).parent / 'data' / 'images'


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    p.import_folder(str(IMAGES)).wait()
    add_instance_per_path(p)   # a scan creates no instance
    yield p
    p.close()


@pytest.fixture
def client(project):
    return ProjectClient(project)


def _orphan(project) -> tuple[int, str]:
    """Delete one instance; return (its file id, its sha1)."""
    inst = min(project.get_instances(), key=lambda i: i.id)
    project.commit({'delete': {'instances': [inst.id]}})
    return inst.content_id, inst.sha1


# ---------------------------------------------------------------------------
# Rows and values
# ---------------------------------------------------------------------------

def test_a_file_without_instance_is_a_file(project, client):
    fid, sha1 = _orphan(project)
    files = client.rows('file')
    assert files['total'] == 10 and files['hashes'][files['ids'].index(fid)] == sha1
    assert client.rows('instance')['total'] == 9
    assert client.count('levels') == {
        'instances': 9, 'files': 10, 'paths': 10, 'files_with_instance': 9, 'subimages': 0}
    pid = client.new_property('note', 'sha1')
    client.write('file', pid, {fid: 'hello'})
    assert client.column('file', pid) == {fid: 'hello'}
    client.ok('POST', '/undo')
    assert client.column('file', pid) == {}


def test_a_deleted_folder_takes_its_files(project, client):
    since = client.sequence()
    root = min(f['id'] for f in client.ok('GET', '/state')['folders'])
    files, instances = client.rows('file')['ids'], client.rows('instance')['ids']
    client.commit(delete={'folders': [root]})
    d = client.delta(since, 'file', 'instance')
    assert root in d['deleted']['folders']
    assert d['levels']['file']['deleted'] == files and d['levels']['instance']['deleted'] == instances
    since = client.sequence()
    client.ok('POST', '/undo')
    d = client.delta(since, 'file', 'instance')
    assert root in {f['id'] for f in d['folders']}
    assert (d['levels']['file']['ids'], d['levels']['instance']['ids']) == (files, instances)


def test_delta_behind_an_erase_resets(project):
    """A client behind the erased dead cells cannot catch up by delta: `{"reset": true}`, and
    it reloads. A client at the floor gets its delta."""
    client = ProjectClient(project, session='tab')   # only a client holds the floor
    pid = client.new_property('note', 'sha1')
    fid, _sha1 = _orphan(project)
    old = project.get_sequence()
    client.write('file', pid, {fid: 'v1'})
    client.write('file', pid, {fid: None})           # a dead cell
    now = project.get_sequence()
    assert 'reset' not in client.delta(now)
    project.erase_seen_dead_cells()   # the only client is at `now`: its dead cells go
    with project._data_reader() as r:
        assert r.conn.execute("SELECT COUNT(*) FROM content_values WHERE deleted = 1").fetchone()[0] == 0
    script = ProjectClient(project)
    assert script.delta(old) == {'reset': True}
    assert 'reset' not in script.delta(now)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _csv(path) -> list[list[str]]:
    return [line.split(';') for line in (Path(path) / 'data.csv').read_text().splitlines()]


def test_export_file_level_and_file_id_column(project, client, tmp_path):
    fid, sha1 = _orphan(project)
    pid = client.new_property('note', 'sha1')
    ipid = client.new_property('inst')
    client.write('file', pid, {fid: 'orphan'})
    rows = _csv(project.exporter.export_data(str(tmp_path), 'f', properties=[pid, ipid], level='file'))
    assert rows[0] == ['file_id', 'note[text]']
    assert len(rows) == 11
    assert [str(fid), 'orphan'] in rows
    rows = _csv(project.exporter.export_data(str(tmp_path), 'i', properties=[pid], file_id_column=True))
    assert rows[0] == ['id', 'file_id', 'note[text]']
    assert len(rows) == 10   # 9 instances
    by_hash = project.content_ids([i.sha1 for i in project.get_instances()])
    expected = {str(i.id): str(by_hash[i.sha1]) for i in project.get_instances()}
    assert {r[0]: r[1] for r in rows[1:]} == expected


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def test_import_key_file_id(project, client, tmp_path):
    importer = Importer(project)
    fid, sha1 = _orphan(project)
    pid = client.new_property('note', 'sha1')
    client.write('file', pid, {fid: 'old'})
    others = [i for i in client.rows('file')['ids'] if i != fid][:2]
    csv = tmp_path / 'f.csv'
    csv.write_text(f'file_id;note[text];score[number]\n{fid};new;1\n{others[0]};;2\n'
                   f'{others[1]};x;\n99999;y;3\nabc;z;4\n')
    head = importer.parse_headers(str(csv))
    assert head['key'] == 'file_id' and not head['errors']
    v = importer.verify_mapping()
    assert [m[2] for m in v['missing_rows']] == ['file_not_found', 'invalid_id']
    assert v['preview']['created'] == 0 and v['preview']['updated'] == 3
    importer.import_data_and_commit()
    assert client.column('file', pid) == {fid: 'new', others[1]: 'x'}
    score = next(p.id for p in project.get_properties() if p.name == 'score')
    assert next(p for p in project.get_properties() if p.id == score).mode == 'sha1'
    assert client.column('file', score) == {fid: 1, others[0]: 2}
    # instance property refused with this key
    ipid = client.new_property('inst')
    csv.write_text(f'file_id;inst[text]\n{fid};a\n')
    head = importer.parse_headers(str(csv))
    assert 'file_id' in head['errors'][1]
    assert len(project.get_instances()) == 9


def test_import_key_id_creates_instance_from_file_id(project, client, tmp_path):
    importer = Importer(project)
    fid, sha1 = _orphan(project)
    ipid = client.new_property('inst')
    csv = tmp_path / 'c.csv'
    csv.write_text(f'id;file_id;inst[text]\n500;{fid};made\n501;99999;no\n502;;none\n')
    head = importer.parse_headers(str(csv))
    assert not head['errors'] and set(head['col_to_property']) == {'2'}
    v = importer.verify_mapping()
    assert {m[0]: m[2] for m in v['missing_rows']} == {1: 'file_not_found', 2: 'no_path'}
    assert v['preview']['created'] == 1
    importer.import_data_and_commit()
    inst = next(i for i in project.get_instances() if i.id == 500)
    assert inst.sha1 == sha1 and inst.file_id is not None
    assert project.get_instance_values(property_id=ipid)[0].value == 'made'
    assert client.count('levels')['files_with_instance'] == 10
