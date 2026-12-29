"""media.db and vectors.db made exportable, then reused by another project (`export_keys`)."""
import shutil

import numpy as np

from panoptic.core.databases import export_keys
from panoptic.core.databases.datadb.models import Instance, UpsertCommit
from panoptic.core.databases.media.models import Image, ImageAtlas
from panoptic.core.databases.vectors.models import Map, Vector, VectorType
from panoptic.core.project.project import Project

A, B, C, D = 'a' * 40, 'b' * 40, 'c' * 40, 'd' * 40


def _project(path, sha1s, first_id):
    p = Project(path)
    p.start()
    p.apply_upsert_commit('ui', UpsertCommit(instances={
        first_id + i: Instance(id=first_id + i, file_id=None, sha1=s) for i, s in enumerate(sha1s)}))
    return p, p.content_ids(sha1s)


def _vectors(p):
    return {c: v.data.tolist() for c, v in ((v.content_id, v) for v in p._vectors.get_vectors(type_id=1))}


def test_copied_files_are_remapped_by_sha1(tmp_path):
    src, ids = _project(tmp_path / 'src', [A, B], 100)
    vt = src._vectors.add_vector_type(VectorType(id=-1, source='x', params={}))
    assert vt.id == 1
    src.upsert_vectors([Vector(1, ids[A], np.full(2, 1, np.float32)),
                        Vector(1, ids[B], np.full(2, 2, np.float32))])
    image_type = src._image_types[0].id
    src._media.upsert_images([Image(image_type, ids[A], b'imgA'), Image(image_type, ids[B], b'imgB')])
    src._media.upsert_image_atlas(ImageAtlas(1, 1, 10, 10, 5, 5, {ids[A]: (0, 0), ids[B]: (0, 1)}))
    src._vectors.upsert_map(Map(1, 'x', 'by sha1', 'sha1', 1, [A, 0.0, 1.0]))
    src._vectors.upsert_map(Map(2, 'x', 'by instance', 'instance', 1, [100, 0.0, 1.0]))
    src._vectors.conn.execute("INSERT INTO trees VALUES ('t', 1, 0, x'00')")
    done = src.actions.run('data.exportMedia').result
    assert (done.count, done.reload, done.details) == (4, False, {'media': 2, 'vectors': 2})
    src.close()

    # another project: B (under another id, held by A in the copied files), C and D, no A
    dst, dids = _project(tmp_path / 'dst', [C, D, B], 500)
    assert dids[B] != ids[B] and ids[A] in dids.values()
    dst.close()
    for f in ('media.db', 'vectors.db'):
        shutil.copy(tmp_path / 'src' / f, tmp_path / 'dst' / f)
        for side in ('-wal', '-shm'):
            (tmp_path / 'dst' / (f + side)).unlink(missing_ok=True)

    dst = Project(tmp_path / 'dst')
    dst.start()
    try:
        assert _vectors(dst) == {dids[B]: [2.0, 2.0]}
        assert [(i.content_id, i.data) for i in dst._media.get_images()] == [(dids[B], b'imgB')]
        assert dst._vectors.get_vector_stats()['count'] == {1: 1}
        assert dst._media.get_image_atlases()[0].mapping == {dids[B]: (0, 1)}
        assert [m.key for m in dst._vectors.get_maps()] == ['sha1']
        assert dst._vectors.conn.execute("SELECT COUNT(*) FROM trees").fetchone()[0] == 0
        # the keys now are this project's: a second open changes nothing
        assert export_keys.owner(dst._media.conn) == dst.config.id
        assert dst._vectors.conn.execute(
            "SELECT content_id, hex(sha1) FROM export_contents").fetchall() == [(dids[B], B.upper())]
    finally:
        dst.close()
    dst = Project(tmp_path / 'dst')
    dst.start()
    try:
        assert _vectors(dst) == {dids[B]: [2.0, 2.0]}
    finally:
        dst.close()


def test_own_files_are_not_touched(tmp_path):
    p, ids = _project(tmp_path / 'p', [A], 100)
    p._vectors.add_vector_type(VectorType(id=-1, source='x', params={}))
    p.upsert_vectors([Vector(1, ids[A], np.ones(2, np.float32))])
    p.make_media_exportable()
    p.upsert_vectors([Vector(1, ids[A] + 1000, np.ones(2, np.float32))])   # added after: no key
    p.close()
    p = Project(tmp_path / 'p')
    p.start()
    try:
        assert sorted(_vectors(p)) == [ids[A], ids[A] + 1000]
    finally:
        p.close()
