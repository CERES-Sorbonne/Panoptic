"""Runs under the python reference backend (panoptic_back/.venv) for cross-implementation tests.

    python ref_helper.py create <project_dir> <images.json>
    python ref_helper.py apply <project_dir> <commits.json>
    python ref_helper.py read <project_dir> <property_id>      -> prints {instance_id: value}
"""
import json
import sys
from pathlib import Path

from panoptic.core.databases.data.models import (
    DataCommit, File, Folder, Instance, InstanceValue, Property, PropertyGroup, Sha1Value, Tag, UpsertCommit,
)
from panoptic.core.databases.layout3.adapter import Adapter
from panoptic.core.databases.layout3.adapter_writes import ApiWriter
from panoptic.core.databases.layout3.schema import open_data_db
from panoptic.core.project.project import Project


def create(path: Path, images_file: str):
    """A new project made by the backend (system properties, default source), then one folder
    per image folder, each in the source Project picks for it (D21)."""
    images = json.loads(Path(images_file).read_text())
    p = Project(path)
    p.start()
    try:
        folders = {}
        for folder_path, _name, _sha1 in images:
            if folder_path not in folders:
                source_id = p.local_source_for(folder_path)
                folders[folder_path] = Folder(id=p.allocate_folders(1), source_id=source_id,
                                              path=folder_path, name=Path(folder_path).name, parent=None)
                c = UpsertCommit()
                c.folders[folders[folder_path].id] = folders[folder_path]
                p.apply_upsert_commit('import', c)
        files, instances = [], []
        for folder_path, name, sha1 in images:
            f = File(id=p.allocate_files(1), name=name, folder_id=folders[folder_path].id, sha1=sha1,
                     width=10, height=10, format='jpeg')
            files.append(f)
            instances.append(Instance(id=p.allocate_instances(1), file_id=f.id, sha1=sha1))
        c = UpsertCommit()
        c.files = {f.id: f for f in files}
        c.instances = {i.id: i for i in instances}
        p.apply_upsert_commit('import', c)
    finally:
        p.close()
    print(json.dumps({'instances': [[i.id, i.file_id, i.sha1] for i in instances]}))


def _commit(d: dict) -> DataCommit:
    return DataCommit(
        properties=[Property(**r) for r in d.get('properties', [])],
        property_groups=[PropertyGroup(**r) for r in d.get('property_groups', [])],
        tags=[Tag(**r) for r in d.get('tags', [])],
        instance_values=[InstanceValue(**r) for r in d.get('instance_values', [])],
        sha1_values=[Sha1Value(**r) for r in d.get('sha1_values', [])],
    )


def apply(path: Path, commits_file: str):
    out = []
    conn = open_data_db(path / 'data.db', create=False)
    try:
        for c in json.loads(Path(commits_file).read_text()):
            res = ApiWriter(conn).apply_commit(c.get('source', 'plugin'), _commit(c['commit']),
                                               group_id=c.get('group_id'), author=c.get('author'))
            out.append(res.id if res else None)
    finally:
        conn.close()
    print(json.dumps(out))


def read(path: Path, prop_id: str):
    conn = open_data_db(path / 'data.db', create=False, readonly=True)
    try:
        a = Adapter(conn)
        prop = a.get_properties(id=int(prop_id))[0]
        ids, values = a.get_full_column(prop.id, prop.mode, prop.system_key)
    finally:
        conn.close()
    print(json.dumps({str(i): v for i, v in zip(ids, values)}, default=str))


if __name__ == '__main__':
    cmd, path, arg = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    {'create': create, 'apply': apply, 'read': read}[cmd](path, arg)
