"""HISTORICAL, DOES NOT RUN: it needs the v2 data layer (DataReader / DataWriter, entity_schema
logs), deleted in layout3_plan.md step 8. Kept only as the record of how the frozen fixtures
next to it were made; never regenerate them.

Build the frozen v2 ``data.db`` fixtures for the layout 3 migration (notes/layout3_plan.md,
step 1).

The fixtures are written with today's code (the generic-log ``data.db``, ``_version`` = 2)
through the entry points the app uses: the route functions for UI writes (called directly,
with a ``user_id``), ``PluginProjectInterface`` for plugin writes, ``Importer`` for CSV
imports, the ``file_source.base`` helpers and a real folder import for the structure,
``conversion.py`` for an old-layout project. That code is replaced by layout 3, so the output
is frozen as binary files and this script is only kept to show how they were made.

For each fixture ``v2/<name>/`` holds:

* ``data.db``: the v2 data DB (single file, WAL checkpointed);
* ``project.db``: the project DB of the same project (id allocators, config);
* ``expected.json``: what the routes the front reads return for it, read with today's code
  from a copy (see ``dump_expected``). Step 6 compares the migrated project with it.

Run from ``panoptic_back``::

    .venv/bin/python test/data/layout3/make_v2_fixtures.py [--work DIR] [--only NAME ...]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACK = HERE.parents[2]
sys.path.insert(0, str(BACK))

from panoptic.core.databases.data.models import (  # noqa: E402
    DataCommit, File, FileSource, Instance, InstanceValue, Sha1Value, UpsertCommit,
)
from panoptic.core.file_source.base import (  # noqa: E402
    FolderNode, import_folder_tree, update_sync_status, write_batch,
)
from panoptic.core.file_source.iiif_config import IIIFSourceConfig  # noqa: E402
from panoptic.core.project.conversion import convert_project  # noqa: E402
from panoptic.core.project.project import Project  # noqa: E402
from panoptic.routes import project_routes as R  # noqa: E402

OUT = HERE / 'v2'
TEST_DATA = BACK / 'test' / 'data'
ALICE, BOB = 'alice', 'bob'

DTYPES = ['number', 'text', 'date', 'checkbox', 'color', 'url', 'path', 'image_link',
          'tag', 'multi_tags']


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sha1_of(label: str) -> str:
    return hashlib.sha1(label.encode()).hexdigest()


def upsert(p: Project, user: str | None, **kw) -> dict:
    """POST /commit/upsert as the front sends it."""
    return R.upsert_commit_route(R.UpsertRequest(**kw), project=p, user_id=user)


def delete(p: Project, user: str | None, **kw) -> dict:
    """POST /commit/delete."""
    return R.delete_commit_route(R.DeleteRequest(**kw), project=p, user_id=user)


def undo(p: Project, user: str | None) -> int:
    return json.loads(R.undo_route(project=p, user_id=user).body)['id']


def redo(p: Project, user: str | None) -> int:
    return json.loads(R.redo_route(project=p, user_id=user).body)['id']


def set_active(p: Project, commit_id: int, active: bool) -> None:
    R.set_commit_active_route(R._CommitActiveRequest(id=commit_id, active=active), project=p)


def last_commit(p: Project) -> int:
    return p.get_commits(limit=1)[0].id


def alloc_groups(p: Project, n: int) -> list[int]:
    return list(R._to_ids(p.allocate_property_groups(n), n))


def new_props(p: Project, user: str, specs: list[dict], **extra) -> list[int]:
    """Create properties (temp ids -1, -2, ...). Returns the real ids in order."""
    props = [dict(id=-(i + 1), **s) for i, s in enumerate(specs)]
    res = upsert(p, user, properties=props, **extra)
    return [x['id'] for x in res['properties']]


def new_tags(p: Project, user: str, tags: list[dict]) -> list[int]:
    """Create tags; a tag's `parents` may hold the temp id (-index-1) of another one."""
    rows = [dict(id=-(i + 1), **t) for i, t in enumerate(tags)]
    res = upsert(p, user, tags=rows)
    return [x['id'] for x in res['tags']]


def structure(p: Project) -> dict:
    """Local source with two roots and nested folders, a file sharing a sha1, a file with no
    size, a clone instance, and a IIIF source. Same writes as ImportSourceTask."""
    fs_local = p.local_fs_id
    nodes = [
        FolderNode('/fixture/photos', 'photos', None),
        FolderNode('/fixture/photos/2024', '2024', '/fixture/photos'),
        FolderNode('/fixture/photos/2024/summer', 'summer', '/fixture/photos/2024'),
        FolderNode('/fixture/scans', 'scans', None),
    ]
    path_to_id = import_folder_tree(p, fs_local, nodes, 'import')
    files = [
        ('/fixture/photos', 'a.jpg', 'A', 640, 480, 'jpeg'),
        ('/fixture/photos/2024', 'b.png', 'B', 800, 600, 'png'),
        ('/fixture/photos/2024/summer', 'c.jpg', 'C', 1024, 768, 'jpeg'),
        ('/fixture/photos/2024/summer', 'd.jpg', 'D', 300, 200, 'jpeg'),
        ('/fixture/scans', 'a_copy.jpg', 'A', 640, 480, 'jpeg'),      # same content as a.jpg
        ('/fixture/scans', 'e.tif', 'E', None, None, None),            # PIL could not read it
        ('/fixture/scans', 'f.jpg', 'F', 100, 100, 'jpeg'),
    ]
    results = [{
        'folder_id': path_to_id[folder], 'name': name, 'sha1': sha1_of(label),
        'width': w, 'height': h, 'format': fmt,
        'created_at': datetime(2024, 5, 3, 14, i, 7, 250000), 'images': [],
    } for i, (folder, name, label, w, h, fmt) in enumerate(files)]
    write_batch(p, results, 'import')
    update_sync_status(p, fs_local, done=len(files), failed=0, total=len(files))

    # IIIF: one manifest, file.name holds the full image URL
    fs_iiif = p.allocate_file_sources(1)
    fs_iiif = fs_iiif.start if isinstance(fs_iiif, range) else fs_iiif
    root = 'https://example.org/iiif/manifest.json'
    p.apply_upsert_commit('iiif_import', UpsertCommit(file_sources={fs_iiif: FileSource(
        id=fs_iiif, dtype='iiif', name='Example manifest', root_url=root,
        metadata=IIIFSourceConfig().to_dict())}))
    iiif_paths = import_folder_tree(p, fs_iiif, [FolderNode(root, 'Example manifest', None)],
                                    'iiif_import')
    write_batch(p, [{
        'folder_id': iiif_paths[root], 'name': f'https://example.org/iiif/img{i}/full/max/0/default.jpg',
        'sha1': sha1_of(f'iiif{i}'), 'width': 2000, 'height': 1500, 'format': 'jpeg',
        'created_at': None, 'images': [],
    } for i in (1, 2)], 'iiif_import')
    update_sync_status(p, fs_iiif, done=2, failed=0, total=2)

    files_by_name = {f.name: f for f in p.get_files()}
    # A clone: a second instance of c.jpg
    c = files_by_name['c.jpg']
    clone_id = p.allocate_instances(1)
    clone_id = clone_id.start if isinstance(clone_id, range) else clone_id
    p.apply_upsert_commit('import', UpsertCommit(instances={
        clone_id: Instance(id=clone_id, file_id=c.id, sha1=c.sha1)}))
    insts = p.get_instances()
    return {
        'files': files_by_name,
        'inst_by_file': {f.name: [i.id for i in insts if i.file_id == f.id] for f in files_by_name.values()},
        'clone': clone_id,
        'sha1': {label: sha1_of(label) for label in 'ABCDEF'},
    }


def sample_value(dtype: str, n: int):
    return {
        'number': n * 1.5 if n % 2 else n,
        'text': f'text {n}',
        'date': f'2024-0{1 + n % 9}-1{n % 10}T08:30:00.000Z',
        'checkbox': n % 2 == 1,
        'color': n % 12,
        'url': f'https://example.org/{n}',
        'path': f'/some/path/{n}.txt',
        'image_link': f'https://example.org/img/{n}.jpg',
    }[dtype]


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

def build_full(folder: Path) -> None:
    random.seed(1)
    p = Project(folder)
    p.start()
    try:
        _build_full(p)
    finally:
        p.close()


def _build_full(p: Project) -> None:
    s = structure(p)
    sha1 = s['sha1']
    ib = s['inst_by_file']
    files = s['files']
    inst_a, inst_a_copy = ib['a.jpg'][0], ib['a_copy.jpg'][0]
    inst_b, inst_d, inst_f = ib['b.png'][0], ib['d.jpg'][0], ib['f.jpg'][0]
    inst_c, inst_c_clone = sorted(ib['c.jpg'])

    # -- schema: two groups, every dtype in image ('sha1') and instance ('id') mode,
    #    file-mode properties (one commit by alice)
    g_main, g_extra = alloc_groups(p, 2)
    specs = []
    for mode in ('sha1', 'id'):
        for d in DTYPES:
            specs.append({'name': f'{d}_{mode}', 'type': d, 'mode': mode,
                          'property_group_id': g_main if mode == 'sha1' else None})
    for d in ('text', 'number', 'date', 'multi_tags'):
        specs.append({'name': f'{d}_file', 'type': d, 'mode': 'file'})
    specs.append({'name': 'mistyped', 'type': 'number', 'mode': 'sha1', 'property_group_id': g_extra})
    specs.append({'name': 'to_delete', 'type': 'text', 'mode': 'sha1'})
    specs.append({'name': 'tags_to_delete', 'type': 'multi_tags', 'mode': 'id'})
    ids = new_props(p, ALICE, specs, property_groups=[
        {'id': g_main, 'name': 'Annotations'}, {'id': g_extra, 'name': 'Extra'}])
    prop = {sp['name']: pid for sp, pid in zip(specs, ids)}

    # -- tags with parents (one commit per property, alice)
    tag = {}
    for name in ('tag_sha1', 'multi_tags_sha1', 'tag_id', 'multi_tags_id', 'multi_tags_file',
                 'tags_to_delete'):
        pid = prop[name]
        labels = ['animal', 'cat', 'dog', 'kitten', 'plant']
        parents = {'cat': [-1], 'dog': [-1], 'kitten': [-2, -1]}   # kitten: two parents
        tids = new_tags(p, ALICE, [{'property_id': pid, 'value': f'{name}:{lb}', 'color': i,
                                    'parents': parents.get(lb, [])}
                                   for i, lb in enumerate(labels)])
        tag[name] = dict(zip(labels, tids))

    def cell(dtype: str, tags: dict, n: int):
        if dtype == 'tag':
            return [tags[['cat', 'dog', 'plant'][n % 3]]]
        if dtype == 'multi_tags':
            return [tags['cat'], tags['kitten']] if n % 2 else [tags['dog']]
        return sample_value(dtype, n)

    # -- values: alice fills every property on several images / instances (one commit)
    iv, sv, fv = [], [], []
    for n, s1 in enumerate([sha1['A'], sha1['B'], sha1['C']]):
        for d in DTYPES:
            sv.append({'property_id': prop[f'{d}_sha1'], 'sha1': s1,
                       'value': cell(d, tag.get(f'{d}_sha1', {}), n)})
    for n, iid in enumerate([inst_a, inst_b, inst_c, inst_c_clone]):
        for d in DTYPES:
            iv.append({'property_id': prop[f'{d}_id'], 'instance_id': iid,
                       'value': cell(d, tag.get(f'{d}_id', {}), n)})
    for n, fname in enumerate(['a.jpg', 'a_copy.jpg', 'c.jpg']):
        fid = files[fname].id
        for d in ('text', 'number', 'date'):
            fv.append({'property_id': prop[f'{d}_file'], 'file_id': fid, 'value': sample_value(d, n)})
        fv.append({'property_id': prop['multi_tags_file'], 'file_id': fid,
                   'value': cell('multi_tags', tag['multi_tags_file'], n)})
    sv.append({'property_id': prop['to_delete'], 'sha1': sha1['A'], 'value': 'gone soon'})
    iv.append({'property_id': prop['tags_to_delete'], 'instance_id': inst_a,
               'value': [tag['tags_to_delete']['cat'], tag['tags_to_delete']['plant']]})
    upsert(p, ALICE, instance_values=iv, image_values=sv, file_values=fv)

    # -- bob edits cells alice wrote, and new ones
    upsert(p, BOB, image_values=[
        {'property_id': prop['text_sha1'], 'sha1': sha1['A'], 'value': 'bob was here'},
        {'property_id': prop['number_sha1'], 'sha1': sha1['D'], 'value': 42},
        {'property_id': prop['multi_tags_sha1'], 'sha1': sha1['D'],
         'value': [tag['multi_tags_sha1']['plant']]},
    ], instance_values=[
        {'property_id': prop['text_id'], 'instance_id': inst_d, 'value': 'bob on d'},
        {'property_id': prop['date_id'], 'instance_id': inst_d, 'value': '2023-12-31T23:59:59.999Z'},
    ])

    # -- dates in the other formats found in real projects
    upsert(p, ALICE, image_values=[
        {'property_id': prop['date_sha1'], 'sha1': sha1['D'], 'value': '2024-09-01T00:00:00Z'},   # importer
        {'property_id': prop['date_sha1'], 'sha1': sha1['E'], 'value': '2024-09-01'},            # date only
    ])

    # -- mistyped values (no type check in v2)
    upsert(p, BOB, image_values=[
        {'property_id': prop['mistyped'], 'sha1': sha1['A'], 'value': '12'},
        {'property_id': prop['mistyped'], 'sha1': sha1['B'], 'value': 'not a number'},
        {'property_id': prop['mistyped'], 'sha1': sha1['C'], 'value': 7.25},
        {'property_id': prop['checkbox_sha1'], 'sha1': sha1['D'], 'value': 'yes'},
        {'property_id': prop['date_sha1'], 'sha1': sha1['F'], 'value': 'not a date'},
    ])

    # -- null and empty writes: an alive row holding null, an emptied multi_tags cell
    upsert(p, ALICE, image_values=[
        {'property_id': prop['text_sha1'], 'sha1': sha1['B'], 'value': None},
        {'property_id': prop['multi_tags_sha1'], 'sha1': sha1['B'], 'value': []},
    ], instance_values=[
        {'property_id': prop['number_id'], 'instance_id': inst_b, 'value': None},
    ])

    # -- undone, still redoable (alice)
    upsert(p, ALICE, image_values=[{'property_id': prop['text_sha1'], 'sha1': sha1['C'], 'value': 'undone, redoable'}])
    undo(p, ALICE)

    # -- bob: undone then redone (active again)
    upsert(p, BOB, instance_values=[{'property_id': prop['color_id'], 'instance_id': inst_a, 'value': 11}])
    undo(p, BOB)
    redo(p, BOB)

    # -- undone, then superseded by a new edit of the same author: redoable = 0
    upsert(p, BOB, instance_values=[{'property_id': prop['url_id'], 'instance_id': inst_b, 'value': 'https://superseded'}])
    undo(p, BOB)
    upsert(p, BOB, instance_values=[{'property_id': prop['url_id'], 'instance_id': inst_b, 'value': 'https://new-branch'}])

    # -- mono tag cell written by both authors, then the newest one disabled out of order
    upsert(p, BOB, image_values=[{'property_id': prop['tag_sha1'], 'sha1': sha1['D'],
                                  'value': [tag['tag_sha1']['cat']]}])
    upsert(p, ALICE, image_values=[{'property_id': prop['tag_sha1'], 'sha1': sha1['D'],
                                    'value': [tag['tag_sha1']['dog']]}])
    set_active(p, last_commit(p), False)

    # -- property / tag / group updates (OP_UPDATE rows)
    upsert(p, ALICE, properties=[{'id': prop['text_sha1'], 'name': 'Description'}],
           tags=[{'id': tag['tag_sha1']['plant'], 'property_id': prop['tag_sha1'],
                  'value': 'tag_sha1:tree', 'color': 9, 'parents': [tag['tag_sha1']['animal']]}],
           property_groups=[{'id': g_extra, 'name': 'Extra (renamed)'}])

    # -- dangling tag: created, assigned, then its creation disabled (assignment stays active)
    t_tmp = new_tags(p, ALICE, [{'property_id': prop['multi_tags_id'], 'value': 'multi_tags_id:temp', 'color': 3}])[0]
    created = last_commit(p)
    upsert(p, ALICE, instance_values=[{'property_id': prop['multi_tags_id'], 'instance_id': inst_f,
                                       'value': [t_tmp, tag['multi_tags_id']['dog']]}])
    set_active(p, created, False)

    # -- plugin: a read-only property, values with labels that create tags in the same commit
    pi = p.make_plugin_interface('fixture_plugin')
    score = pi.add_property('plugin_score', 'number', mode='sha1', readonly=True)
    labels = pi.add_property('plugin_labels', 'multi_tags', mode='sha1', readonly=True)
    pi.set_sha1_values(score.id, {sha1['A']: 0.91, sha1['B']: 0.12, sha1['D']: 0.5})
    pi.set_sha1_values(labels.id, {sha1['A']: ['person', 'outdoor'], sha1['C']: ['indoor']}, tag_color=4)
    pi.set_instance_values(prop['text_id'], {inst_f: 'from plugin'})
    # a commit group: two commits that share one group id
    first = pi.apply_commit(DataCommit(sha1_values=[
        Sha1Value(property_id=score.id, sha1=sha1['C'], value=0.33)]))
    pi.apply_commit(DataCommit(instance_values=[
        InstanceValue(property_id=prop['number_id'], instance_id=inst_d, value=-3)]), group_id=first.id)

    # -- deletes: a property with values, a tag with assignments, a group
    delete(p, ALICE, empty_properties=[prop['to_delete']])
    delete(p, BOB, empty_tags=[tag['tags_to_delete']['cat']])
    delete(p, ALICE, empty_property_groups=[g_extra])

    # -- structural hard deletes: the clone instance (with values) and a file
    p.delete_instances([inst_c_clone])
    p.delete_files([files['e.tif'].id])

    # -- leave both authors with an undone, redoable commit at the end (an author's earlier
    #    undone commits lost `redoable` when they wrote again)
    upsert(p, BOB, image_values=[{'property_id': prop['color_sha1'], 'sha1': sha1['F'], 'value': 5}])
    upsert(p, ALICE, instance_values=[{'property_id': prop['checkbox_id'], 'instance_id': inst_f, 'value': True}])
    undo(p, BOB)
    undo(p, ALICE)


def build_compacted(folder: Path) -> None:
    random.seed(2)
    p = Project(folder)
    p.start()
    try:
        s = structure(p)
        sha1, ib = s['sha1'], s['inst_by_file']
        specs = [{'name': 'note', 'type': 'text', 'mode': 'sha1'},
                 {'name': 'score', 'type': 'number', 'mode': 'id'},
                 {'name': 'kind', 'type': 'tag', 'mode': 'sha1'},
                 {'name': 'labels', 'type': 'multi_tags', 'mode': 'id'},
                 {'name': 'dropped', 'type': 'text', 'mode': 'id'}]
        prop = dict(zip([x['name'] for x in specs], new_props(p, ALICE, specs)))
        kind = dict(zip(['a', 'b'], new_tags(p, ALICE, [
            {'property_id': prop['kind'], 'value': 'a', 'color': 1},
            {'property_id': prop['kind'], 'value': 'b', 'color': 2}])))
        lab = dict(zip(['x', 'y', 'z'], new_tags(p, ALICE, [
            {'property_id': prop['labels'], 'value': v, 'color': i,
             'parents': [-1] if v == 'z' else []} for i, v in enumerate('xyz')])))
        upsert(p, ALICE, image_values=[
            {'property_id': prop['note'], 'sha1': sha1[k], 'value': f'note {k}'} for k in 'ABCD'
        ] + [{'property_id': prop['kind'], 'sha1': sha1['A'], 'value': [kind['a']]}],
            instance_values=[
            {'property_id': prop['score'], 'instance_id': ib['a.jpg'][0], 'value': 1},
            {'property_id': prop['labels'], 'instance_id': ib['b.png'][0], 'value': [lab['x'], lab['z']]},
            {'property_id': prop['dropped'], 'instance_id': ib['b.png'][0], 'value': 'dead'},
        ])
        # cells edited several times, an undone commit, a deleted tag and property
        upsert(p, BOB, image_values=[{'property_id': prop['note'], 'sha1': sha1['A'], 'value': 'note A v2'}])
        upsert(p, BOB, image_values=[{'property_id': prop['note'], 'sha1': sha1['A'], 'value': 'note A v3'}])
        upsert(p, ALICE, instance_values=[{'property_id': prop['score'], 'instance_id': ib['a.jpg'][0], 'value': 2}])
        undo(p, ALICE)
        upsert(p, BOB, image_values=[{'property_id': prop['kind'], 'sha1': sha1['B'], 'value': [kind['b']]}])
        delete(p, ALICE, empty_tags=[lab['y']])
        delete(p, ALICE, empty_properties=[prop['dropped']])
        horizon = last_commit(p)
        # above the horizon: active, undone (redoable) and a delete of an older value's tag
        upsert(p, ALICE, image_values=[{'property_id': prop['note'], 'sha1': sha1['C'], 'value': 'after compaction'}])
        upsert(p, BOB, instance_values=[{'property_id': prop['score'], 'instance_id': ib['d.jpg'][0], 'value': 9}])
        undo(p, BOB)
        R.compact_route(R._IdRequest(id=horizon), project=p)
        upsert(p, BOB, image_values=[{'property_id': prop['kind'], 'sha1': sha1['C'], 'value': [kind['a']]}])
        delete(p, ALICE, empty_tags=[kind['b']])
        undo(p, ALICE)   # the tag delete above
    finally:
        p.close()


def build_import(folder: Path, work: Path) -> None:
    """Real folder import of test/data/images (plus a byte copy of one image in a second
    folder), then CSV imports: instance-mode columns by id (with a clone instance of
    number_1.png for a second row) and image-mode columns by path, with a duplicate row."""
    random.seed(3)
    images = work / 'import_images'
    shutil.copytree(TEST_DATA / 'images', images / 'images')
    (images / 'images' / 'dup').mkdir()
    shutil.copy(images / 'images' / 'number_1.png', images / 'images' / 'dup' / 'number_1_copy.png')
    p = Project(folder)
    p.start()
    try:
        p.import_folder(str(images / 'images')).wait()
        files = {f.name: f for f in p.get_files()}
        inst = {i.file_id: i.id for i in p.get_instances()}
        # A clone: a second instance of number_1.png
        one = files['number_1.png']
        clone_id = p.allocate_instances(1)
        clone_id = clone_id.start if isinstance(clone_id, range) else clone_id
        p.apply_upsert_commit('import', UpsertCommit(instances={
            clone_id: Instance(id=clone_id, file_id=one.id, sha1=one.sha1)}))
        ids = [inst[one.id], clone_id, inst[files['number_2.png'].id], inst[files['number_1_copy.png'].id]]
        by_id = work / 'import_values_id.csv'
        by_id.write_text(
            'id;inote[text];iscore[number];itags[multi_tags];idate[date];icheck[checkbox]\n'
            f'{ids[0]};first;1;a,b;2024-09-01T00:00:00Z;True\n'
            f'{ids[1]};second row same image;2;b;2024-09-02T00:00:00Z;\n'
            f'{ids[2]};two;2.5;c;;True\n'
            f'{ids[3]};copy;3;a;2024-09-03T00:00:00Z;\n',
            encoding='utf-8')
        by_path = work / 'import_values_path.csv'
        by_path.write_text(
            'path;shared[text];stag[tag]\n'
            'images/number_1.png;one;red\n'
            'images/number_1.png;one again;blue\n'
            'images/2-3/number_2.png;two;red\n'
            'images/dup/number_1_copy.png;copy;\n'
            'images/7-10/number_9.png;nine;green\n',
            encoding='utf-8')
        imp = p.importer
        imp.parse_headers(str(by_id))
        imp.verify_mapping()
        imp.import_data_and_commit(properties={str(i): {'mode': 'id'} for i in range(1, 6)})
        imp.parse_headers(str(by_path))
        imp.verify_mapping(relative=True)
        imp.import_data_and_commit()
        # a UI edit on top, by alice
        props = {pr.name: pr.id for pr in p.get_properties()}
        inst = p.get_instances()[0]
        upsert(p, ALICE, instance_values=[{'property_id': props['inote'], 'instance_id': inst.id,
                                           'value': 'edited after import'}])
    finally:
        p.close()


def build_empty(folder: Path) -> None:
    p = Project(folder)
    p.start()
    p.close()


def build_converted(folder: Path) -> None:
    """The old per-entity-log SQL fixture converted by conversion.py: a genesis-only v2 DB
    (entity_log rows under commit 0, no commits rows)."""
    folder.mkdir(parents=True)
    conn = sqlite3.connect(folder / 'data.db')
    conn.executescript((TEST_DATA / 'old_layout_data_db.sql').read_text())
    conn.close()
    (folder / 'project.db').touch()
    backup = convert_project(folder)
    for f in folder.glob(backup.name + '*'):
        f.unlink()


FIXTURES = {
    'full': build_full,
    'compacted': build_compacted,
    'import': build_import,
    'empty': build_empty,
    'converted': build_converted,
}


# ---------------------------------------------------------------------------
# freeze + expected dump
# ---------------------------------------------------------------------------

def freeze(src: Path, dst: Path) -> None:
    """Copy a DB into one self-contained file (WAL content included) with the backup API."""
    if not src.exists() or src.stat().st_size == 0:
        shutil.copy(src, dst)
        return
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
        d.execute('PRAGMA journal_mode=DELETE')
    finally:
        d.close()
        s.close()


async def _collect(resp) -> bytes:
    return b''.join([c if isinstance(c, bytes) else c.encode() async for c in resp.body_iterator])


def _ndjson(resp) -> list:
    body = asyncio.run(_collect(resp))
    return [json.loads(line) for line in body.splitlines() if line.strip()]


def _json_body(resp):
    if isinstance(resp, dict) or isinstance(resp, list):
        return resp
    return json.loads(resp.body)


def dump_expected(folder: Path) -> dict:
    """What today's routes return for the project in ``folder`` (a scratch copy).

    The Project is not started: start() may write (system properties, local source).
    """
    p = Project(folder)
    try:
        props = p.get_properties()
        insts = p.get_instances()
        out: dict = {
            'init_state': _json_body(R.get_init_state(project=p)),
            'delta_since_0': _json_body(R.get_delta(since=0, project=p)),
            'property': _json_body(R.get_properties(project=p)),
            'tags': _json_body(R.get_tags(project=p)),
            'tag_counts': R.get_tag_counts(project=p),
            'folder_counts': {str(k): v for k, v in R.get_folder_counts(project=p).items()},
            'commits': _json_body(R.get_commits_route(project=p, limit=100000)),
            'history': {
                f'{scope}:{user}': _json_body(R.get_history(project=p, user_id=user, scope=scope))
                for user in (ALICE, BOB, None) for scope in ('own', 'all')
            },
            'instances_base': _ndjson(R.stream_instances_base(project=p)),
            'db_state_slim': _ndjson(R.stream_db_state_slim(project=p)),
            'db_state_stream': _ndjson(R.stream_db_state(project=p)),
            'columns': {str(pr.id): _ndjson(R.get_property_column(pr.id, project=p)) for pr in props},
            'instance_values': _json_body(R.get_instance_values_batch(
                R.InstanceValuesRequest(ids=[i.id for i in insts], prop_ids=[pr.id for pr in props]),
                project=p)) if insts and props else {},
        }
        # Columns merged into {instance_id: value}: the value a cell shows in the front
        merged = {}
        for pid, lines in out['columns'].items():
            cells = {}
            for line in lines:
                for col in line.get('instance_values') or []:
                    for iid, v in zip(col['ids'], col['values']):
                        cells[str(iid)] = json.loads(v) if isinstance(v, str) else v
            merged[pid] = cells
        out['column_cells'] = merged
        with p._data_reader() as r:
            out['raw'] = {
                'version': r.conn.execute("SELECT value FROM _version WHERE key='db_version'").fetchone()[0],
                'sequence': r.conn.execute('SELECT id FROM sequence').fetchone()[0],
                'commits': [list(row) for row in r.conn.execute(
                    'SELECT id, group_id, source, timestamp, active, author, redoable FROM commits ORDER BY id')],
                'row_counts': {t: r.conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for (t,) in r.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")},
                'entity_log_by_commit': {str(c): n for c, n in r.conn.execute(
                    'SELECT commit_id, COUNT(*) FROM entity_log GROUP BY commit_id')},
            }
        return out
    finally:
        p.close()


def git_head() -> str:
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=BACK, text=True).strip()
    except Exception:
        return 'unknown'


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--work', type=Path, help='scratch folder (default: a new temp dir)')
    ap.add_argument('--only', nargs='*', choices=sorted(FIXTURES))
    args = ap.parse_args()
    work = args.work or Path(tempfile.mkdtemp(prefix='layout3_fixtures_'))
    work.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(exist_ok=True)
    for name in args.only or FIXTURES:
        src = work / name
        if src.exists():
            shutil.rmtree(src)
        print(f'--- {name}')
        if name == 'import':
            build_import(src, work)
        else:
            FIXTURES[name](src)
        dst = OUT / name
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir(parents=True)
        for db in ('data.db', 'project.db'):
            freeze(src / db, dst / db)
        # expected from a copy, so the frozen files are never opened by the app again
        probe = work / f'{name}_probe'
        if probe.exists():
            shutil.rmtree(probe)
        shutil.copytree(dst, probe)
        expected = dump_expected(probe)
        expected['meta'] = {
            'made_by': 'test/data/layout3/make_v2_fixtures.py',
            'git_head': git_head(),
            'made_at': datetime.now().isoformat(timespec='seconds'),
            'sqlite_version': sqlite3.sqlite_version,
        }
        (dst / 'expected.json').write_text(json.dumps(expected, indent=1, sort_keys=True, default=str) + '\n')
        print(f'    {name}: data.db {(dst / "data.db").stat().st_size} B, '
              f'expected.json {(dst / "expected.json").stat().st_size} B')


if __name__ == '__main__':
    main()
