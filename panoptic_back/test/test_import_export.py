"""Folder import, CSV data import (Importer) and CSV export (Exporter) on a real project.

The CSVs in test/data describe the 10 images of test/data/images (number_1..number_10.png),
with one column per property type.
"""
import csv
from pathlib import Path

import pytest

from instance_helpers import add_instance_per_path

from panoptic.core.databases.data.models import Instance, UpsertCommit
from panoptic.core.exporter import ExportError
from panoptic.core.project.project import Project

DATA = Path(__file__).parent / 'data'
IMAGES = DATA / 'images'


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    p.import_folder(str(IMAGES)).wait()
    add_instance_per_path(p)   # a scan creates no instance
    yield p
    p.close()


def _import_csv(project: Project, csv_path: Path) -> dict:
    project.importer.parse_headers(str(csv_path))
    mapping = project.importer.verify_mapping(relative=True)
    project.importer.import_data_and_commit()
    return mapping


def _values_by_file(project: Project) -> dict[str, dict]:
    """{file name: {property name: value}}; tag values as a sorted list of tag names."""
    props = {p.id: p for p in project.get_properties() if not p.system_key}
    tags = {t.id: t.value for t in project.get_tags()}
    by_sha1 = {}
    for v in project.get_sha1_values():
        if v.property_id in props and v.value is not None:
            by_sha1.setdefault(v.sha1, {})[props[v.property_id].name] = v.value
    for v in project.get_sha1_tag_values():
        if v.property_id in props:
            by_sha1.setdefault(v.sha1, {}).setdefault(props[v.property_id].name, []).append(tags[v.tag_id])
    for values in by_sha1.values():
        for name, value in values.items():
            if isinstance(value, list):
                value.sort()
    return {f.name: by_sha1.get(f.sha1, {}) for f in project.get_files()}


def _export(project: Project, folder: Path, name: str) -> list[list[str]]:
    """Exported rows (header first), cells split, multi-tag cells sorted (their order
    in the CSV is not stable)."""
    props = [p.id for p in project.get_properties() if not p.system_key]
    out = project.exporter.export_data(path=str(folder), name=name, properties=props, key='path')
    lines = (Path(out) / 'data.csv').read_text().splitlines()
    rows = [[','.join(sorted(cell.split(','))) for cell in line.split(';')] for line in lines[1:]]
    return [lines[0].split(';')] + sorted(rows)


# ---------------------------------------------------------------------------
# Folder import
# ---------------------------------------------------------------------------

def test_import_folder_creates_no_instance(tmp_path):
    p = Project(tmp_path / 'bare')
    p.start()
    try:
        p.import_folder(str(IMAGES)).wait()
        assert p.get_instances() == []
        assert len(p.get_files()) == 10
    finally:
        p.close()


def test_import_folder(project):
    assert len(project.get_instances()) == 10
    folders = {f.id: f.name for f in project.get_folders()}
    assert sorted(folders.values()) == ['2-3', '4-6', '7-10', 'images']
    counts = {folders[fid]: n for fid, n in project.count_instances_per_folder().items() if fid in folders}
    assert counts['2-3'] == 2
    assert counts['4-6'] == 3
    assert counts['7-10'] == 4


# ---------------------------------------------------------------------------
# CSV import
# ---------------------------------------------------------------------------

def test_parse_headers_detects_property_types(project):
    headers = project.importer.parse_headers(str(DATA / 'import.csv'))
    assert headers['key'] == 'path'
    assert headers['errors'] == {}
    types = {c['name']: c['type'] for c in headers['col_to_property'].values()}
    assert types == {
        'tag': 'tag', 'multi_tags': 'multi_tags', 'string': 'text', 'number': 'number',
        'date': 'date', 'color': 'color', 'url': 'url', 'checkbox': 'checkbox',
    }


def test_import_csv_values(project):
    mapping = _import_csv(project, DATA / 'import.csv')
    assert mapping['missing_rows'] == []

    values = _values_by_file(project)
    seven = values['number_7.png']
    assert seven['tag'] == ['7']
    assert seven['multi_tags'] == ['7', 'odd']
    assert seven['string'] == 'seven'
    assert float(seven['number']) == 7
    assert str(seven['checkbox']).lower() == 'true'
    # every image got a value for every text column
    assert all(v.get('string') for v in values.values())


def test_import_csv_with_empty_cells(project):
    _import_csv(project, DATA / 'import_with_empty.csv')
    values = _values_by_file(project)
    assert 'tag' not in values['number_1.png']
    assert 'multi_tags' not in values['number_7.png']
    assert 'string' not in values['number_9.png']
    assert 'number' not in values['number_8.png']
    assert float(values['number_1.png']['number']) == 1.1


def test_import_csv_reports_missing_rows(project):
    project.importer.parse_headers(str(DATA / 'import_with_missing.csv'))
    mapping = project.importer.verify_mapping(relative=True)
    # number_200.png and number_300.png are not in the project
    assert len(mapping['missing_rows']) == 2


def test_import_csv_with_absolute_paths(project, tmp_path):
    csv_path = tmp_path / 'absolute.csv'
    csv_path.write_text(f'path;artiste[tag]\n{IMAGES / "number_1.png"};Monet\n', encoding='utf-8')
    project.importer.parse_headers(str(csv_path))
    mapping = project.importer.verify_mapping(relative=False)
    project.importer.import_data_and_commit()
    assert mapping['missing_rows'] == []
    assert _values_by_file(project)['number_1.png'] == {'artiste': ['Monet']}


def test_import_csv_as_task(project):
    """start_import writes the same values as a direct import, in a background task."""
    project.importer.parse_headers(str(DATA / 'import.csv'))
    project.importer.verify_mapping(relative=True)
    task = project.importer.start_import()
    task.wait()
    assert task.state.finished and not task.state.cancelled
    assert task.state.total == task.state.done == 10
    assert task.state.failed == 0

    values = _values_by_file(project)
    assert values['number_7.png']['multi_tags'] == ['7', 'odd']
    assert all(v.get('string') for v in values.values())


def test_import_csv_upload_is_deleted(project):
    """An uploaded CSV gets its own file, deleted once imported or replaced by another upload."""
    content = (DATA / 'import.csv').read_bytes()
    project.importer.upload('import.csv', content)
    first = Path(project.importer.file_path)
    assert first.name == 'import.csv' and first.read_bytes() == content

    project.importer.upload('import.csv', content)
    second = Path(project.importer.file_path)
    assert not first.exists() and second.exists()

    project.importer.verify_mapping(relative=True)
    project.importer.start_import().wait()
    assert not second.exists()
    assert _values_by_file(project)['number_7.png']['string'] == 'seven'


def test_import_csv_stopped_keeps_written_rows(project, monkeypatch):
    """Stopping an import between commits keeps the rows already written."""
    from panoptic.core.importer import importer
    # One CSV row per commit
    monkeypatch.setattr(importer, '_COMMIT_VALUES', 1)
    project.importer.parse_headers(str(DATA / 'import.csv'))
    project.importer.verify_mapping(relative=True)
    job = project.importer._take_import(None, None)
    progress = job.run()
    assert next(progress) == (1, 0)
    assert next(progress) == (2, 0)
    progress.close()

    with_string = [name for name, v in _values_by_file(project).items() if v.get('string')]
    assert sorted(with_string) == ['number_1.png', 'number_7.png']


def test_import_csv_counts_unparsable_cells(project, tmp_path):
    csv_path = tmp_path / 'bad.csv'
    csv_path.write_text('path;string[text];number[number]\n'
                        'images/number_1.png;one;not a number\n'
                        'images/7-10/number_7.png;seven;7\n')
    project.importer.parse_headers(str(csv_path))
    project.importer.verify_mapping(relative=True)
    task = project.importer.start_import()
    task.wait()
    assert task.state.failed == 1

    values = _values_by_file(project)
    assert values['number_1.png'] == {'string': 'one'}
    assert values['number_7.png']['number'] == 7


def test_import_csv_path_refuses_instance_property(project, tmp_path):
    """A path row is an image: an instance-mode column is refused, image columns are written
    once per image (first row wins), and no instance is created."""
    from panoptic.core.databases.data.models import Property, UpsertCommit
    pid = project.allocate_properties(1)
    pid = pid.start if isinstance(pid, range) else pid
    project.apply_upsert_commit('test', UpsertCommit(properties={pid: Property(
        id=pid, dtype='text', mode='id', name='inote', access='write', tag_list_id=None, operation=1)}))
    n_instances = len(project.get_instances())

    csv_path = tmp_path / 'twice.csv'
    csv_path.write_text('path;inote[text];note[text]\n'
                        'images/number_1.png;a;first\n'
                        'images/number_1.png;b;second\n')
    confirm = project.importer.parse_headers(str(csv_path))
    assert 1 in confirm['errors'] and 2 not in confirm['errors']
    assert confirm['col_to_property']['2']['mode'] == 'sha1'
    mapping = project.importer.verify_mapping(relative=True)
    assert mapping == {'missing_rows': []}
    # even forced to instance mode, a path import writes image values only
    project.importer.import_data_and_commit(properties={'2': {'mode': 'id'}})

    assert len(project.get_instances()) == n_instances
    assert project.get_instance_values() == []
    assert _values_by_file(project)['number_1.png'] == {'note': 'first'}


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('csv_name', ['import.csv', 'import_with_empty.csv'])
def test_export_import_round_trip(project, tmp_path, csv_name):
    """Exporting, re-importing the export into a fresh project and exporting again
    gives the same CSV."""
    _import_csv(project, DATA / csv_name)
    first = _export(project, tmp_path, 'first')
    assert len(first) == 11  # header + 10 images

    other = Project(tmp_path / 'other')
    other.start()
    try:
        other.import_folder(str(IMAGES)).wait()
        add_instance_per_path(other)
        _import_csv(other, tmp_path / 'exports' / 'first' / 'data.csv')
        assert _values_by_file(other) == _values_by_file(project)
        assert _export(other, tmp_path, 'second') == first
    finally:
        other.close()


# ---------------------------------------------------------------------------
# Key id: re-importing an edited export updates the DB exactly
# ---------------------------------------------------------------------------

def _export_by_id(project: Project, folder: Path, name: str) -> Path:
    props = [p.id for p in project.get_properties() if not p.system_key]
    out = project.exporter.export_data(path=str(folder), name=name, properties=props, key='id')
    return Path(out) / 'data.csv'


def _edit_cell(csv_path: Path, inst_id: int, column: str, value: str):
    lines = csv_path.read_text().splitlines()
    header = lines[0].split(';')
    col = next(i for i, h in enumerate(header) if h.startswith(column + '['))
    for k, line in enumerate(lines[1:], 1):
        cells = line.split(';')
        if cells[0] == str(inst_id):
            cells[col] = value
            lines[k] = ';'.join(cells)
    csv_path.write_text('\n'.join(lines) + '\n')


def _import_by_id(project: Project, csv_path: Path, **kw):
    project.importer.parse_headers(str(csv_path))
    props = kw.get('properties')
    mapping = project.importer.verify_mapping(relative=True, ignore_empty=kw.get('ignore_empty', False),
                                              properties=props)
    job = project.importer._take_import(None, props, kw.get('ignore_empty', False))
    for _ in job.run():
        pass
    return mapping, job


def _instance_of(project: Project, file_name: str) -> int:
    files = {f.id: f.name for f in project.get_files()}
    return next(i.id for i in project.get_instances() if files.get(i.file_id) == file_name)


@pytest.fixture
def filled(project, tmp_path):
    _import_csv(project, DATA / 'import.csv')
    return project, _export_by_id(project, tmp_path, 'by_id')


def test_id_reimport_unchanged_writes_nothing(filled):
    project, csv_path = filled
    before = _values_by_file(project)
    n_commits = len(project.get_commits())
    mapping, job = _import_by_id(project, csv_path)
    assert mapping['missing_rows'] == []
    assert mapping['preview']['written'] == 0 and mapping['preview']['cleared'] == 0
    assert mapping['preview']['updated'] == 0
    assert sum(len(w) for w in job.plan.writes.values()) == 0
    assert _values_by_file(project) == before
    assert len(project.get_commits()) == n_commits


def test_id_reimport_one_edit_writes_one_value(filled):
    project, csv_path = filled
    before = _values_by_file(project)
    seven = _instance_of(project, 'number_7.png')
    _edit_cell(csv_path, seven, 'string', 'SEVEN')
    mapping, job = _import_by_id(project, csv_path)
    assert mapping['preview']['written'] == 1 and mapping['preview']['updated'] == 1
    assert sum(len(w) for w in job.plan.writes.values()) == 1
    before['number_7.png']['string'] = 'SEVEN'
    assert _values_by_file(project) == before


def test_id_reimport_empty_cell_clears(filled):
    project, csv_path = filled
    seven = _instance_of(project, 'number_7.png')
    _edit_cell(csv_path, seven, 'string', '')
    _edit_cell(csv_path, seven, 'multi_tags', '')
    mapping, _job = _import_by_id(project, csv_path)
    assert mapping['preview']['cleared'] == 2 and mapping['preview']['written'] == 0
    values = _values_by_file(project)['number_7.png']
    assert 'string' not in values and 'multi_tags' not in values
    assert values['tag'] == ['7']


def test_id_reimport_ignore_empty_keeps(filled):
    project, csv_path = filled
    before = _values_by_file(project)
    seven = _instance_of(project, 'number_7.png')
    _edit_cell(csv_path, seven, 'string', '')
    mapping, _job = _import_by_id(project, csv_path, ignore_empty=True)
    assert mapping['preview']['cleared'] == 0
    assert _values_by_file(project) == before


def test_id_reimport_tags_compared_as_sets(filled):
    project, csv_path = filled
    seven = _instance_of(project, 'number_7.png')
    _edit_cell(csv_path, seven, 'multi_tags', 'odd,7')   # same set, other order
    mapping, _job = _import_by_id(project, csv_path)
    assert mapping['preview']['written'] == 0
    _edit_cell(csv_path, seven, 'multi_tags', 'odd,7,prime')   # new tag name
    mapping, _job = _import_by_id(project, csv_path)
    assert mapping['preview']['written'] == 1
    assert _values_by_file(project)['number_7.png']['multi_tags'] == ['7', 'odd', 'prime']


def test_id_reimport_is_one_undo(filled):
    project, csv_path = filled
    before = _values_by_file(project)
    seven = _instance_of(project, 'number_7.png')
    _edit_cell(csv_path, seven, 'string', 'SEVEN')
    _edit_cell(csv_path, seven, 'multi_tags', 'new')
    _import_by_id(project, csv_path)
    project.undo()
    assert _values_by_file(project) == before


def test_id_reimport_creates_instance(project, tmp_path):
    csv_path = tmp_path / 'create.csv'
    csv_path.write_text('id;path;note[text]\n5000;images/7-10/number_7.png;created\n')
    mapping, _job = _import_by_id(project, csv_path, properties={'2': {'mode': 'sha1'}})
    assert mapping['missing_rows'] == []
    assert mapping['preview']['created'] == 1
    inst = {i.id: i for i in project.get_instances()}
    assert 5000 in inst
    files = {f.id: f.name for f in project.get_files()}
    assert files[inst[5000].file_id] == 'number_7.png'
    assert _values_by_file(project)['number_7.png'] == {'note': 'created'}
    nxt = project.allocate_instances(1)
    assert (nxt.start if isinstance(nxt, range) else nxt) > 5000


def _instance_paths(project, inst_id: int) -> list[str]:
    """File names of an instance's images, in their order (instance_files)."""
    names = {f.id: f.name for f in project.get_files()}
    with project._data_reader() as reader:
        rows = reader.conn.execute("SELECT file_id FROM instance_files WHERE instance_id = ? "
                                   "ORDER BY position", (inst_id,)).fetchall()
    return [names.get(r[0]) for r in rows]


def test_id_import_repeated_new_id_gives_several_images(project, tmp_path):
    """Rows repeating a new id: one instance, one image per row in CSV order, the first is
    the cover; each row's image values go to its own file."""
    csv_path = tmp_path / 'multi.csv'
    csv_path.write_text('id;path;note[text]\n'
                        '9000;images/7-10/number_7.png;a\n'
                        '9000;images/7-10/number_8.png;b\n'
                        '9001;images/4-6/number_4.png;solo\n'
                        '9000;images/7-10/number_9.png;c\n')
    mapping, _job = _import_by_id(project, csv_path, properties={'2': {'mode': 'sha1'}})
    assert mapping['missing_rows'] == []
    assert mapping['preview']['created'] == 2
    assert mapping['preview']['attached'] == 2
    assert _instance_paths(project, 9000) == ['number_7.png', 'number_8.png', 'number_9.png']
    assert _instance_paths(project, 9001) == ['number_4.png']
    # the API still shows one image per instance: the first
    inst = {i.id: i for i in project.get_instances()}
    files = {f.id: f.name for f in project.get_files()}
    assert files[inst[9000].file_id] == 'number_7.png'
    values = _values_by_file(project)
    assert [values[n]['note'] for n in ('number_7.png', 'number_8.png', 'number_9.png')] == ['a', 'b', 'c']


def test_id_import_repeated_new_id_refused_rows(project, tmp_path):
    csv_path = tmp_path / 'multi.csv'
    csv_path.write_text('id;path;note[text]\n'
                        '9100;images/7-10/number_7.png;a\n'
                        '9100;;nofile\n'
                        '9100;images/7-10/number_7.png;again\n'
                        '9100;images/nothere.png;bad\n'
                        '9100;images/7-10/number_8.png;b\n')
    mapping, _job = _import_by_id(project, csv_path)
    reasons = {row: reason for row, _key, reason in mapping['missing_rows']}
    assert reasons == {1: 'duplicate', 2: 'file_twice', 3: 'path_not_found'}
    assert mapping['preview']['attached'] == 1
    assert _instance_paths(project, 9100) == ['number_7.png', 'number_8.png']


def test_id_import_several_images_is_one_undo(project, tmp_path):
    csv_path = tmp_path / 'multi.csv'
    csv_path.write_text('id;path\n9200;images/7-10/number_7.png\n9200;images/7-10/number_8.png\n')
    _import_by_id(project, csv_path)
    assert _instance_paths(project, 9200) == ['number_7.png', 'number_8.png']
    project.undo()
    assert 9200 not in {i.id for i in project.get_instances()}


def test_id_reimport_refuses_deleted_and_pathless_ids(project, tmp_path):
    gone = project.get_instances()[0].id
    project.delete_instances([gone])
    csv_path = tmp_path / 'create.csv'
    csv_path.write_text(f'id;path;note[text]\n'
                        f'{gone};images/number_1.png;back\n'
                        f'6000;;nopath\n'
                        f'6001;images/nothere.png;bad\n'
                        f'abc;images/number_1.png;bad\n')
    mapping, _job = _import_by_id(project, csv_path)
    reasons = {row: reason for row, _key, reason in mapping['missing_rows']}
    assert reasons == {0: 'deleted', 1: 'no_path', 2: 'path_not_found', 3: 'invalid_id'}
    ids = {i.id for i in project.get_instances()}
    assert gone not in ids and 6000 not in ids and 6001 not in ids


def _instance_with_key(project, key: str) -> int:
    """A new instance holding `key` on the first picture, written straight to data.db."""
    from panoptic_datadb.table_ids import INSTANCES
    from panoptic_datadb.writer import Create
    with project._data_writer() as w:
        cid = w.conn.execute("SELECT id FROM contents WHERE deleted = 0 AND hash IS NOT NULL "
                             "ORDER BY id LIMIT 1").fetchone()[0]
        i = w.writer.reserve_ids('instances', 1)[0]
        w.writer.commit('ui', None, [Create(INSTANCES, i, {'key': key, 'contents': [[cid, None]]})])
    return i


def test_id_import_refuses_erased_ids_and_keys_of_dead_instances(project, tmp_path):
    """A deleted instance's id is refused (`deleted`), and so is a key held by a dead instance.
    Erased, both are forgotten: the id is like one never used, the key is free. The instances the CSV
    creates name alive pictures only: the import logs no content create."""
    gone = project.get_instances()[0].id
    project.delete_instances([gone])
    held = _instance_with_key(project, '7000')
    project.delete_instances([held])
    csv_path = tmp_path / 'create.csv'
    csv_path.write_text(f'id;path;note[text]\n{gone};images/number_1.png;back\n'
                        f'7000;images/number_1.png;dead key\n')
    project.importer.parse_headers(str(csv_path))
    mapping = project.importer.verify_mapping(relative=True)
    reasons = {row: reason for row, _key, reason in mapping['missing_rows']}
    assert reasons == {0: 'deleted', 1: 'deleted'}
    assert project.erase_deleted() >= 2
    before = max(c.id for c in project.get_commits())
    mapping, _job = _import_by_id(project, csv_path)
    reasons = {row: reason for row, _key, reason in mapping['missing_rows']}
    assert reasons == {}                                     # erase forgets: id and key are free
    assert {gone, 7000} <= {i.id for i in project.get_instances()}
    with project._data_reader() as r:
        assert r.conn.execute("SELECT COUNT(*) FROM entity_log WHERE table_id = 14 AND op = 1 "
                              "AND commit_id > ?", (before,)).fetchone()[0] == 0


def test_id_import_refuses_a_key_held_by_an_alive_instance(project, tmp_path):
    _instance_with_key(project, '7100')
    csv_path = tmp_path / 'create.csv'
    csv_path.write_text('id;path;note[text]\n7100;images/number_1.png;taken\n')
    mapping, _job = _import_by_id(project, csv_path)
    assert {row: reason for row, _key, reason in mapping['missing_rows']} == {0: 'key_taken'}


def test_id_import_skips_rows_changed_since_the_check(project, tmp_path):
    """Rows mapped by verify_mapping that the project changed under before the import starts
    are skipped with verify_mapping's reason; the rest of the CSV is imported."""
    seven, eight = _instance_of(project, 'number_7.png'), _instance_of(project, 'number_8.png')
    csv_path = tmp_path / 'stale.csv'
    csv_path.write_text(f'id;path;note[text]\n'
                        f'{seven};;kept\n'
                        f'{eight};;gone\n'
                        f'9400;images/4-6/number_4.png;undone\n'
                        f'9401;images/4-6/number_5.png;new\n')
    project.importer.parse_headers(str(csv_path))
    mapping = project.importer.verify_mapping(relative=True, properties={'2': {'mode': 'sha1'}})
    assert mapping['missing_rows'] == [] and mapping['preview']['created'] == 2
    # meanwhile: instance `eight` is deleted, and 9400 is created then undone (its id is used)
    project.delete_instances([eight])
    sha1 = next(i.sha1 for i in project.get_instances() if i.id == seven)
    project.apply_upsert_commit('ui', UpsertCommit(instances={9400: Instance(id=9400, file_id=None, sha1=sha1)}))
    project.undo()
    job = project.importer._take_import(None, {'2': {'mode': 'sha1'}}, False)
    for _ in job.run():
        pass
    assert job.skipped == {1: 'deleted', 2: 'deleted'}
    ids = {i.id for i in project.get_instances()}
    assert eight not in ids and 9400 not in ids and 9401 in ids
    values = _values_by_file(project)
    assert values['number_7.png'] == {'note': 'kept'} and values['number_5.png'] == {'note': 'new'}


def test_id_reimport_sha1_conflict(project, tmp_path):
    """Two instances of one image giving different values: the one differing from the DB
    is written and the conflict reported."""
    seven = _instance_of(project, 'number_7.png')
    csv_path = tmp_path / 'conflict.csv'
    csv_path.write_text(f'id;path;note[text]\n{seven};;a\n7000;images/7-10/number_7.png;b\n')
    project.importer.parse_headers(str(csv_path))
    mapping = project.importer.verify_mapping(relative=True, properties={'2': {'mode': 'sha1'}})
    assert mapping['preview']['conflicts'] == [[1, 'note']]
    project.importer.import_data_and_commit(properties={'2': {'mode': 'sha1'}})
    assert _values_by_file(project)['number_7.png'] == {'note': 'a'}

    # now the DB holds "a": the row giving "b" is the change
    csv_path.write_text(f'id;note[text]\n{seven};a\n7000;b\n')
    project.importer.parse_headers(str(csv_path))
    mapping = project.importer.verify_mapping()
    assert mapping['preview']['conflicts'] == [[1, 'note']]
    assert mapping['preview']['written'] == 1
    project.importer.import_data_and_commit()
    assert _values_by_file(project)['number_7.png'] == {'note': 'b'}


def test_id_import_ignores_system_columns(filled, tmp_path):
    project, _csv = filled
    system = [p for p in project.get_properties() if p.system_key]
    assert system
    p = system[0]
    seven = _instance_of(project, 'number_7.png')
    csv_path = tmp_path / 'sys.csv'
    csv_path.write_text(f'id;{p.name}[{p.dtype}]\n{seven};whatever\n')
    headers = project.importer.parse_headers(str(csv_path))
    assert headers['errors'] == {} and headers['col_to_property'] == {}
    assert headers['ignored'] == {1: p.name}


def test_id_import_new_property_defaults_to_instance_mode(project, tmp_path):
    """An id key CSV holds per-instance values: a new column defaults to instance mode."""
    seven = _instance_of(project, 'number_7.png')
    csv_path = tmp_path / 'inst.csv'
    csv_path.write_text(f'id;note[text]\n{seven};x\n')
    confirm = project.importer.parse_headers(str(csv_path))
    assert confirm['col_to_property']['1']['mode'] == 'id'


# ---------------------------------------------------------------------------
# Export folder and image files
# ---------------------------------------------------------------------------

@pytest.fixture
def export_client(project, monkeypatch):
    """The /export route on the project, without opening the file manager."""
    import subprocess
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from panoptic.routes import project_routes
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: None)
    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    return TestClient(app)


def _images_csv(export_dir) -> list[dict]:
    with open(Path(export_dir) / 'images.csv', encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f, delimiter=';'))


def _same_names(project: Project, root: Path) -> dict[int, bytes]:
    """Import a/1.png, b/1.png, c/1.PNG and c/1_2.png, all different: {instance id: its bytes}."""
    known = {i.id for i in project.get_instances()}
    sources = sorted(IMAGES.rglob('*.png'))
    for name, src in zip(('a/1.png', 'b/1.png', 'c/1.PNG', 'c/1_2.png'), sources):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(src.read_bytes() + name.encode())   # other bytes, other content
    project.import_folder(str(root)).wait()
    add_instance_per_path(project)
    paths = _paths(project)
    return {i: Path(paths[i]).read_bytes() for i in paths if i not in known}


def _paths(project: Project) -> dict[int, str]:
    with project._data_reader() as reader:
        insts = reader.get_instances()
        by_file = reader.file_system_values('path', [i.file_id for i in insts])
        return {i.id: by_file[i.file_id] for i in insts}


@pytest.mark.parametrize('name', ['../x', '..', '.', 'a/b', 'a\\b', 'C:x', 'x?', 'x\ny', 'con', 'NUL.txt', 'x.',
                                  'x' * 300])
def test_export_refuses_a_name_that_is_not_a_folder_name(project, name):
    with pytest.raises(ExportError):
        project.exporter.export_data(path=str(project.folder), name=name, properties=[])
    assert not (project.folder / 'exports').exists()


def test_export_absolute_name_keeps_that_folder(project, export_client, tmp_path):
    victim = tmp_path / 'victim'
    victim.mkdir()
    (victim / 'photo.png').write_bytes(b'x')
    r = export_client.post('/projects/p/export', json={'name': str(victim)})
    assert r.status_code == 400 and 'refused' in r.json()['detail']
    assert (victim / 'photo.png').read_bytes() == b'x'


def test_export_never_replaces_a_folder(project):
    folder = project.folder / 'exports' / 'mine'
    folder.mkdir(parents=True)
    (folder / 'notes.txt').write_text('keep')
    outs = [project.exporter.export_data(path=str(project.folder), name='mine', level='file', properties=[])
            for _ in range(2)]
    assert [Path(o).name for o in outs] == ['mine_2', 'mine_3']
    assert [p.name for p in folder.iterdir()] == ['notes.txt']


@pytest.mark.parametrize('name', [None, '', '  '])
def test_export_without_name_is_the_date(project, name):
    out = Path(project.exporter.export_data(path=str(project.folder), name=name, level='file', properties=[]))
    assert out.parent == project.folder / 'exports' and out.name[:2] == '20'


def test_failed_export_leaves_no_folder(project, monkeypatch):
    def fail(*a, **kw):
        raise RuntimeError('boom')
    monkeypatch.setattr(project.exporter, '_write_file_csv', fail)
    with pytest.raises(RuntimeError):
        project.exporter.export_data(path=str(project.folder), name='x', level='file', properties=[])
    assert list((project.folder / 'exports').iterdir()) == []


def test_export_images_with_the_same_name(project, tmp_path):
    content = _same_names(project, tmp_path / 'twins')
    outs = [project.exporter.export_data(path=str(project.folder), name='x', copy_images=True,
                                         instance_ids=list(content)) for _ in range(2)]
    rows = _images_csv(outs[0])
    assert _images_csv(outs[1]) == rows   # same rows, same names
    assert {int(r['id']) for r in rows} == set(content)
    paths = _paths(project)
    for r in rows:
        assert r['error'] == '' and r['source'] == paths[int(r['id'])]
        assert (Path(outs[0]) / 'images' / r['image']).read_bytes() == content[int(r['id'])]
    names = {r['image'].lower() for r in rows}
    assert len(names) == 4 and '1.png' in names
    assert next(r['image'] for r in rows if r['source'].endswith('1_2.png')) == '1_2.png'
    assert len(list((Path(outs[0]) / 'images').iterdir())) == 4


def test_export_images_of_files(project, tmp_path):
    content = _same_names(project, tmp_path / 'twins')
    out = project.exporter.export_data(path=str(project.folder), name='x', copy_images=True, level='file')
    rows = _images_csv(out)
    assert len({r['image'].lower() for r in rows}) == len(rows) == 10 + len(content)
    for r in rows:
        assert (Path(out) / 'images' / r['image']).read_bytes() == Path(r['source']).read_bytes()


def test_export_shared_file_is_copied_once(project):
    first = project.get_instances()[0]
    path = _paths(project)[first.id]
    rows = [(1, path), (2, path), (3, None)]
    from panoptic.core.actions.progress import ProgressReporter
    from panoptic.core.exporter import _ImageCopier
    folder = project.folder / 'exports' / 'x'
    folder.mkdir(parents=True)
    assert _ImageCopier(str(folder)).run('id', rows, ProgressReporter()) == 0
    assert len(list((folder / 'images').iterdir())) == 1
    assert [(r['image'], r['error']) for r in _images_csv(folder)] == [
        (Path(path).name, ''), (Path(path).name, ''), ('', 'no file')]


def test_export_reports_missing_images(project, export_client, tmp_path):
    content = _same_names(project, tmp_path / 'twins')
    (tmp_path / 'twins' / 'b' / '1.png').unlink()
    r = export_client.post('/projects/p/export', json={'name': 'x', 'export_images': True, 'images': list(content)})
    assert r.status_code == 200 and r.json()['missing_images'] == 1
    rows = _images_csv(r.json()['path'])
    lost = [r for r in rows if r['error']]
    assert len(rows) == 4 and len(lost) == 1
    assert lost[0]['image'] == '' and lost[0]['error'] == 'file not found'
    assert lost[0]['source'].endswith('1.png')


@pytest.mark.parametrize('body', [{'level': 'nope'}, {'key': 'nope'}, {'name': '../x'}])
def test_export_route_refusals_are_400(export_client, body):
    assert export_client.post('/projects/p/export', json=body).status_code == 400


def test_export_route_folder_that_cannot_be_made_is_400(project, export_client):
    (project.folder / 'exports').write_text('a file')
    assert export_client.post('/projects/p/export', json={'name': 'x'}).status_code == 400
