"""Writes a project's files from outside the backend, as a plugin process does.

    python outside_writer.py <project folder> <action> <json arguments>

It uses the shared engine (`panoptic_datadb`) and the plugin SDK, never the backend. The result
is printed as JSON.
"""
import json
import sys
from pathlib import Path

from panoptic_datadb import plugin_api
from panoptic_datadb.reader import Reader
from panoptic_datadb.schema import open_data_db
from panoptic_datadb.writer import Writer
from panoptic_plugin import models as m
from panoptic_plugin.db.connection import connect_writer, write_transaction
from panoptic_plugin.db.writer import VectorWriter


def _data(folder: Path, changes):
    """Commit `changes(reader, writer)` in data.db as the source `outside`."""
    conn = open_data_db(folder / 'data.db', create=False, upgrade=False)
    try:
        writer = Writer(conn)
        commit = writer.commit('outside', None, changes(Reader(conn), writer))
        return commit.id if commit else None
    finally:
        conn.close()


def set_values(folder, property_id: int, values: dict):
    return _data(folder, lambda r, w: plugin_api.value_changes(
        r, property_id, {int(i): v for i, v in values.items()}))


def add_subimages(folder, rects: list, labels: list):
    """`rects`: `[content id, x0, y0, x1, y1]`. Returns the new ids."""
    ids = []

    def changes(_r, w):
        ids.extend(w.reserve_ids('contents', len(rects)))
        return plugin_api.subimage_rows(ids, rects, labels)
    _data(folder, changes)
    return ids


def delete_subimages(folder, ids: list):
    return _data(folder, lambda r, w: plugin_api.subcontent_deletes(ids))


def _vectors(folder: Path):
    conn = connect_writer(folder / 'vectors.db')
    return VectorWriter(lambda: write_transaction(conn))


def add_vectors(folder, content_ids: list, dim: int = 4):
    """A new vector type and one vector per content. Returns the type's id."""
    import numpy as np
    writer = _vectors(folder)
    vtype = writer.add_vector_type(m.VectorType(id=-1, source='outside', params={'dim': dim}))
    writer.upsert_vectors([m.Vector(type_id=vtype.id, content_id=c, data=np.full(dim, c, np.float32))
                           for c in content_ids])
    return vtype.id


def add_map(folder, name: str, data: list):
    return _vectors(folder).add_map(m.Map(id=-1, source='outside', name=name, key='sha1',
                                          count=len(data) // 3, data=data)).id


ACTIONS = {f.__name__: f for f in (set_values, add_subimages, delete_subimages, add_vectors, add_map)}

if __name__ == '__main__':
    folder, action, args = sys.argv[1:]
    print(json.dumps(ACTIONS[action](Path(folder), **json.loads(args))))
