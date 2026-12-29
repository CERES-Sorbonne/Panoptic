import asyncio
import io
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image as PilImage

from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.media.models import ImageType, Image, ImageAtlas
from panoptic.core.databases.vectors.models import VectorType, Vector, Map
from panoptic.core.databases.media.create import datastore_desc
from panoptic.core.databases.vectors.create import PAGE_SIZE, vectors_desc
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.databases.sqlite_db import open_helper
from panoptic_datadb.sqlite_file import CREATE, close_conn, open_conn
from panoptic.core.project.project import Project


def _open(make, desc, path, upgrade=None):
    """A helper on a new connection to `path` (closed by the test with `close_conn`)."""
    return make(open_conn(desc.file, path, CREATE, owner=upgrade))

media_db_path = Path("~/tmp/media.db").expanduser()


def _setup() -> MediaDB:
    media_db_path.parent.mkdir(parents=True, exist_ok=True)
    if media_db_path.exists():
        media_db_path.unlink()
    db = _open(MediaDB, datastore_desc, media_db_path)
    return db


def _vsetup() -> VectorDB:
    path = media_db_path.parent / 'vectors.db'
    for p in (path, Path(f'{path}-wal'), Path(f'{path}-shm')):
        p.unlink(missing_ok=True)
    db = _open(VectorDB, vectors_desc, path)
    return db


# ------------------------------------------------------------------
# ImageType
# ------------------------------------------------------------------

def test_project_seeds_default_image_types(tmp_path):
    # the defaults are created by Project.start(), not by MediaDB itself
    project = Project(tmp_path / 'proj')
    project.start()
    try:
        types = project._media.get_image_types()
        assert sorted(t.name for t in types) == ['large', 'small']
        assert len({t.id for t in types}) == 2
    finally:
        project.close()


def test_project_restart_does_not_duplicate_image_types(tmp_path):
    for _ in range(2):
        project = Project(tmp_path / 'proj')
        project.start()
        types = project._media.get_image_types()
        project.close()
    assert sorted(t.name for t in types) == ['large', 'small']


def test_upsert_image_type_adds_new():
    db = _setup()
    it = ImageType(id=10, name='preview', format='webp', width=512, height=512, auto_gen=True)
    db.upsert_image_type(it)
    result = db.get_image_types(id=10)
    assert len(result) == 1
    assert result[0].name == 'preview'
    assert result[0].format == 'webp'


def test_upsert_image_type_updates_existing():
    db = _setup()
    db.upsert_image_type(ImageType(id=5, name='thumb', format='jpeg', width=128, height=128))
    db.upsert_image_type(ImageType(id=5, name='thumb', format='webp', width=256, height=256))
    result = db.get_image_types(id=5)
    assert len(result) == 1
    assert result[0].format == 'webp'
    assert result[0].width == 256


def test_delete_image_type():
    db = _setup()
    db.upsert_image_type(ImageType(id=7, name='raw', format='png', width=None, height=None))
    assert len(db.get_image_types(id=7)) == 1
    db.delete_image_type(7)
    assert db.get_image_types(id=7) == []


def test_auto_gen_field_stored_and_retrieved():
    db = _setup()
    db.upsert_image_type(ImageType(id=1, name='small', format='jpeg', width=256,  height=256,  auto_gen=True))
    db.upsert_image_type(ImageType(id=2, name='large', format='jpeg', width=1024, height=1024, auto_gen=False))

    active   = [t for t in db.get_image_types() if t.auto_gen]
    inactive = [t for t in db.get_image_types() if not t.auto_gen]

    assert len(active) == 1 and active[0].name == 'small'
    assert len(inactive) == 1 and inactive[0].name == 'large'


def test_auto_gen_defaults_to_true():
    db = _setup()
    db.upsert_image_type(ImageType(id=3, name='mid', format='jpeg', width=512, height=512))
    assert db.get_image_types(id=3)[0].auto_gen is True


# ------------------------------------------------------------------
# Image
# ------------------------------------------------------------------

def test_upsert_and_get_images():
    db = _setup()
    img = Image(type_id=1, content_id=7, data=b'\xff\xd8\xff')
    db.upsert_images([img])
    result = db.get_images(content_id=7)
    assert len(result) == 1
    assert result[0].data == b'\xff\xd8\xff'
    assert result[0].type_id == 1


def test_upsert_images_updates_existing():
    db = _setup()
    db.upsert_images([Image(type_id=1, content_id=8, data=b'\x00')])
    db.upsert_images([Image(type_id=1, content_id=8, data=b'\x01\x02')])
    result = db.get_images(content_id=8)
    assert len(result) == 1
    assert result[0].data == b'\x01\x02'


def test_delete_image():
    db = _setup()
    db.upsert_images([Image(type_id=2, content_id=9, data=b'\xAA')])
    assert len(db.get_images(content_id=9)) == 1
    db.delete_image(type_id=2, content_id=9)
    assert db.get_images(content_id=9) == []


# ------------------------------------------------------------------
# VectorType
# ------------------------------------------------------------------

def test_upsert_and_get_vector_types():
    db = _vsetup()
    vt = VectorType(id=1, source='clip', params={'model': 'ViT-B/32'})
    db.upsert_vector_type(vt)
    result = db.get_vector_types(id=1)
    assert len(result) == 1
    assert result[0].source == 'clip'
    assert result[0].params['model'] == 'ViT-B/32'


def test_delete_vector_type():
    db = _vsetup()
    db.upsert_vector_type(VectorType(id=3, source='dino', params={}))
    db.upsert_vector_type(VectorType(id=4, source='dino', params={}))
    db.upsert_vectors([Vector(3, 1, np.ones(2, np.float32)), Vector(4, 1, np.ones(2, np.float32))])
    assert len(db.get_vector_types(id=3)) == 1
    db.delete_vector_type(3)
    assert db.get_vector_types(id=3) == []
    # its vectors go with it, the other type's stay
    assert db.get_vectors(type_id=3) == [] and len(db.get_vectors(type_id=4)) == 1


# ------------------------------------------------------------------
# Vector
# ------------------------------------------------------------------

def test_upsert_and_get_vectors():
    db = _vsetup()
    arr = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    db.upsert_vectors([Vector(type_id=1, content_id=5, data=arr)])
    result = db.get_vectors(content_id=5)
    assert len(result) == 1
    assert np.allclose(result[0].data, arr)


def test_vector_matrix_is_every_vector_of_a_type_in_id_order():
    db = _vsetup()
    db.upsert_vectors([Vector(1, c, np.full(3, c, np.float32)) for c in (9, 2, 5)]
                      + [Vector(2, 1, np.zeros(3, np.float32))])
    ids, matrix = db.get_vector_matrix(1)
    assert ids.tolist() == [2, 5, 9]
    assert matrix.dtype == np.float32 and matrix.shape == (3, 3)
    assert matrix[:, 0].tolist() == [2, 5, 9]
    ids, matrix = db.get_vector_matrix(7)
    assert len(ids) == 0 and len(matrix) == 0


def test_delete_contents_drops_images_of_the_contents():
    db = _setup()
    for t in db.get_image_types():
        db.delete_image_type(t.id)
    db.upsert_image_type(ImageType(id=1, name='small', format='jpeg', width=128, height=128))
    db.upsert_images([Image(1, c, b'j') for c in (1, 2, 3)])
    db.delete_contents([1, 3, 99])
    assert [i.content_id for i in db.get_images()] == [2]
    assert db.get_image_keys([1, 2, 3]) == {(1, 2)}


def test_delete_contents_drops_their_vectors():
    db = _vsetup()
    db.upsert_vector_type(VectorType(id=1, source='x', params={}))
    db.upsert_vectors([Vector(1, c, np.ones(2, np.float32)) for c in (1, 2, 3)])
    sig = db.change_count()
    db.delete_contents([1, 3, 99])
    assert [v.content_id for v in db.get_vectors(type_id=1)] == [2]
    assert db.change_count() != sig


def test_vectors_db_has_large_pages_and_trees():
    db = _vsetup()
    assert db.conn.execute("PRAGMA page_size").fetchone()[0] == PAGE_SIZE
    db.upsert_vector_type(VectorType(id=1, source='x', params={}))
    db.upsert_vector_type(VectorType(id=2, source='x', params={}))
    for i, key in enumerate('abc'):
        db.put_tree(key, 1 if key != 'c' else 2, key.encode() * 3, keep=2)
        db.conn.execute("UPDATE trees SET created = ? WHERE key = ?", (i, key))
    assert not db.has_tree('a') and db.get_tree('b') == b'bbb'
    db.delete_vector_type(1)   # its trees go with it
    assert not db.has_tree('b') and db.has_tree('c')


# ------------------------------------------------------------------
# ImageAtlas
# ------------------------------------------------------------------

def test_upsert_and_get_image_atlas():
    db = _setup()
    atlas = ImageAtlas(
        id=1, atlas_nb=2, width=4096, height=4096,
        cell_width=64, cell_height=64,
        mapping={4: (0, 0), 12: (0, 1)}
    )
    db.upsert_image_atlas(atlas)
    result = db.get_image_atlases(id=1)
    assert len(result) == 1
    assert result[0].atlas_nb == 2
    assert result[0].mapping == {4: (0, 0), 12: (0, 1)}   # int keys through the JSON column


# ------------------------------------------------------------------
# Map
# ------------------------------------------------------------------

def test_upsert_and_get_map():
    db = _vsetup()
    m = Map(id=1, source='umap', name='My Map', key='umap_clip', count=500, data={'points': []})
    db.upsert_map(m)
    result = db.get_maps(id=1)
    assert len(result) == 1
    assert result[0].name == 'My Map'
    assert result[0].count == 500


def test_delete_map():
    db = _vsetup()
    db.upsert_map(Map(id=2, source='pca', name='PCA', key='pca_1', count=100, data=None))
    assert len(db.get_maps(id=2)) == 1
    db.delete_map(2)
    assert db.get_maps(id=2) == []


def test_upsert_map_updates_existing():
    db = _vsetup()
    db.upsert_map(Map(id=3, source='umap', name='Old', key='k', count=10, data=None))
    db.upsert_map(Map(id=3, source='umap', name='New', key='k', count=20, data={'x': 1}))
    result = db.get_maps(id=3)
    assert len(result) == 1
    assert result[0].name == 'New'
    assert result[0].count == 20


# ------------------------------------------------------------------
# Picking a rendition for a size (/image/by_size)
# ------------------------------------------------------------------

def _jpeg(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    PilImage.new('RGB', (w, h), 'red').save(buf, 'JPEG')
    return buf.getvalue()


def _project_with_types(folder: Path, types: list[ImageType], images: list[Image]) -> Project:
    """A started project whose image types and images are exactly the given ones."""
    project = Project(folder)
    project.start()
    project.close()
    db = _open(MediaDB, datastore_desc, folder / 'media.db')
    for t in db.get_image_types():
        db.delete_image_type(t.id)
    for t in types:
        db.upsert_image_type(t)
    db.upsert_images(images)
    close_conn(db.conn)
    project = Project(folder)
    project.start()
    return project


# A 0.x project migrated without recorded sizes: small/medium have no width and height.
LEGACY_TYPES = [
    ImageType(id=1, name='small',  format='jpeg', width=None, height=None),
    ImageType(id=2, name='medium', format='jpeg', width=None, height=None),
]
LEGACY_IMAGES = [
    Image(type_id=1, content_id=1, data=_jpeg(128, 96)),
    Image(type_id=1, content_id=2, data=_jpeg(96, 128)),
    Image(type_id=1, content_id=3, data=_jpeg(50, 40)),     # original smaller than the thumbnail
    Image(type_id=2, content_id=1, data=_jpeg(256, 192)),
    Image(type_id=2, content_id=2, data=_jpeg(192, 256)),
    Image(type_id=2, content_id=3, data=_jpeg(4000, 3000)),  # stored while the type had no size
]


def test_legacy_types_without_size_get_it_from_their_images(tmp_path):
    types = LEGACY_TYPES + [
        ImageType(id=3, name='large', format='jpeg', width=None, height=None),  # no image
        ImageType(id=4, name='full',  format='jpeg', width=None, height=None),  # full size on purpose
    ]
    project = _project_with_types(tmp_path / 'proj', types, LEGACY_IMAGES)
    try:
        sizes = {t.name: (t.width, t.height) for t in project.get_image_types()}
    finally:
        project.close()
    assert sizes == {'small': (128, 128), 'medium': (256, 256),
                     'large': (1024, 1024), 'full': (None, None)}


def test_legacy_types_pick_the_fitting_size(tmp_path):
    project = _project_with_types(tmp_path / 'proj', LEGACY_TYPES, LEGACY_IMAGES)
    try:
        small, medium = LEGACY_IMAGES[0].data, LEGACY_IMAGES[3].data
        assert project.get_image_for_size(1, 100) == (small, True)
        assert project.get_image_for_size(1, 200) == (medium, True)
        assert project.get_image_for_size(1, 1500) == (medium, False)
        assert project.get_image_for_size(1, None) == (medium, True)
    finally:
        project.close()


def test_full_size_type_covers_any_size(tmp_path):
    types = [ImageType(id=1, name='small', format='jpeg', width=256, height=256),
             ImageType(id=2, name='full',  format='jpeg', width=None, height=None)]
    images = [Image(type_id=1, content_id=1, data=_jpeg(256, 192)),
              Image(type_id=2, content_id=1, data=_jpeg(2000, 1500))]
    project = _project_with_types(tmp_path / 'proj', types, images)
    try:
        assert project.get_image_for_size(1, 200) == (images[0].data, True)
        assert project.get_image_for_size(1, 1500) == (images[1].data, True)
    finally:
        project.close()


def _by_size(project: Project, content_id: int, size: int | None):
    from panoptic.routes.project_routes import get_image_by_size
    return asyncio.run(get_image_by_size(content_id, project, size))


def test_by_size_serves_the_original_when_no_thumbnail_is_big_enough(tmp_path, monkeypatch):
    original = tmp_path / 'photo.jpg'
    original.write_bytes(_jpeg(3000, 2000))
    project = _project_with_types(tmp_path / 'proj', LEGACY_TYPES, LEGACY_IMAGES)
    monkeypatch.setattr(project, 'resolve_image_ref',
                        lambda cid: {'kind': 'local', 'path': str(original)})
    try:
        assert _by_size(project, 1, 200).body == LEGACY_IMAGES[3].data
        # up to twice the largest thumbnail (256): the thumbnail, not a full file read
        assert _by_size(project, 1, 512).body == LEGACY_IMAGES[3].data
        assert Path(_by_size(project, 1, 513).path) == original
        assert Path(_by_size(project, 1, 1500).path) == original
        # no size = the largest thumbnail, as before
        assert _by_size(project, 1, None).body == LEGACY_IMAGES[3].data
    finally:
        project.close()


def test_by_size_keeps_the_thumbnail_when_the_original_cannot_be_shown(tmp_path, monkeypatch):
    original = tmp_path / 'scan.tif'
    PilImage.new('RGB', (3000, 2000)).save(original, 'TIFF')
    project = _project_with_types(tmp_path / 'proj', LEGACY_TYPES, LEGACY_IMAGES)
    try:
        monkeypatch.setattr(project, 'resolve_image_ref',
                            lambda cid: {'kind': 'local', 'path': str(original)})
        assert _by_size(project, 1, 1500).body == LEGACY_IMAGES[3].data
        monkeypatch.setattr(project, 'resolve_image_ref',
                            lambda cid: {'kind': 'local', 'path': str(tmp_path / 'gone.jpg')})
        assert _by_size(project, 1, 1500).body == LEGACY_IMAGES[3].data
    finally:
        project.close()


def test_get_vectors_by_content_id_small_and_large_lists(tmp_path, monkeypatch):
    """A small id list looks each id up on the key, a large one scans the type once: same rows."""
    db = _open(VectorDB, vectors_desc, tmp_path / 'vectors.db')
    vecs = [Vector(type_id=t, content_id=i + 1, data=np.full(4, i, np.float32))
            for t in (1, 2) for i in range(50)]
    db.upsert_vectors(vecs)
    wanted = list(range(1, 51, 3)) + [999]
    small = db.get_vectors(type_id=1, content_id=wanted)
    monkeypatch.setattr(VectorDB, '_SCAN_MIN', 1); monkeypatch.setattr(VectorDB, '_SCAN_SHARE', 0)
    calls = []
    large = db.get_vectors(type_id=1, content_id=wanted, progress=lambda d, t: calls.append((d, t)))
    key = lambda v: v.content_id
    assert [v.content_id for v in sorted(small, key=key)] == [v.content_id for v in sorted(large, key=key)]
    assert {v.type_id for v in large} == {1} and len(large) == 17
    assert calls[-1] == (50, 50)
    assert all(v.data[0] == v.content_id - 1 for v in large)
    assert len(db.get_vectors(type_id=2)) == 50


class _Upgrade:
    """A `MediaUpgrade` with no project: the content ids are given, the old rows kept here."""

    def __init__(self, ids=None):
        self.ids = ids or {}
        self.rows: dict[str, dict] = {}

    def content_ids_by_sha1(self):
        return self.ids

    def put_old_rows(self, table, columns, rows):
        kept = self.rows.setdefault(table, {})
        for row in rows:   # replace, as INSERT OR REPLACE on the key would
            r = dict(zip(columns, row))
            kept[(r.get('type_id'), r.get('content_id'), r.get('id'))] = r


def test_old_media_db_needs_an_upgrade(tmp_path):
    """media.db reads no other file: an old one opened with no `upgrade` is refused."""
    import sqlite3
    from panoptic.core.databases.media.create import UpgradeNeeded
    _v3_media(tmp_path / 'media.db', 2)
    with pytest.raises(UpgradeNeeded):
        _open(MediaDB, datastore_desc, tmp_path / 'media.db')
    conn = sqlite3.connect(tmp_path / 'media.db')
    assert conn.execute("SELECT value FROM _version").fetchone()[0] == 3
    conn.close()


def test_upgrade_v2_rekeys_media_by_content_id(tmp_path):
    """A v2 media.db (images and atlas by sha1, vectors with a sha1 column) becomes v4: every
    row keyed by the content id its opener gives for the sha1; unknown sha1s are dropped; the
    vectors are handed to the opener."""
    import json
    import sqlite3
    h = lambda i: f'{i:040x}'
    upgrade = _Upgrade({h(1): 10, h(2): 11})
    media = sqlite3.connect(tmp_path / 'media.db')
    media.executescript(f"""
        CREATE TABLE _version (key TEXT PRIMARY KEY NOT NULL, value INTEGER NOT NULL);
        INSERT INTO _version VALUES ('db_version', 2);
        CREATE TABLE images (type_id INTEGER NOT NULL, sha1 TEXT NOT NULL, data BLOB NOT NULL,
                             PRIMARY KEY (type_id, sha1));
        INSERT INTO images VALUES (1, '{h(1)}', x'01'), (1, '{h(2)}', x'02'), (1, '{h(3)}', x'03');
        CREATE TABLE vectors (type_id INTEGER NOT NULL, content_id INTEGER NOT NULL, sha1 TEXT,
                              data ARRAY NOT NULL, PRIMARY KEY (type_id, content_id));
        CREATE INDEX idx_vectors_sha1 ON vectors (sha1);
        INSERT INTO vectors VALUES (1, 10, '{h(1)}', x'0000803f'), (1, 12, NULL, x'00000040');
        CREATE TABLE image_atlas (id INTEGER PRIMARY KEY NOT NULL, atlas_nb INTEGER NOT NULL,
            width INTEGER NOT NULL, height INTEGER NOT NULL, cell_width INTEGER NOT NULL,
            cell_height INTEGER NOT NULL, sha1_mapping JSON NOT NULL);
    """)
    media.execute("INSERT INTO image_atlas VALUES (0, 1, 64, 64, 8, 8, ?)",
                  (json.dumps({h(1): [0, 0], h(2): [0, 1], h(3): [0, 2]}),))
    media.commit()
    media.close()

    db = _open(MediaDB, datastore_desc, tmp_path / 'media.db', upgrade)
    assert db.conn.execute("SELECT value FROM _version").fetchone()[0] == 4
    assert sorted((i.content_id, i.data) for i in db.get_images()) == [(10, b'\x01'), (11, b'\x02')]
    assert db.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'vectors'").fetchone() is None
    assert db.get_image_atlases()[0].mapping == {10: (0, 0), 11: (0, 1)}
    close_conn(db.conn)
    assert sorted(r['content_id'] for r in upgrade.rows['vectors'].values()) == [10, 12]


def test_upgrade_v2_interrupted_resumes_at_next_open(tmp_path, monkeypatch):
    """The images move commits batch by batch: killed midway, the file holds part of the rows
    in the new table, the rest in `images_old`, still at version 2; the next open finishes."""
    import sqlite3
    from panoptic.core.databases.media import create
    h = lambda i: f'{i:040x}'
    upgrade = _Upgrade({h(i): 100 + i for i in range(25)})
    media = sqlite3.connect(tmp_path / 'media.db')
    media.executescript("""
        CREATE TABLE _version (key TEXT PRIMARY KEY NOT NULL, value INTEGER NOT NULL);
        INSERT INTO _version VALUES ('db_version', 2);
        CREATE TABLE images (type_id INTEGER NOT NULL, sha1 TEXT NOT NULL, data BLOB NOT NULL,
                             PRIMARY KEY (type_id, sha1));""")
    media.executemany("INSERT INTO images VALUES (1, ?, ?)", [(h(i), bytes([i])) for i in range(25)])
    media.commit()
    media.close()

    monkeypatch.setattr(create, 'MOVE_BATCH', 4)
    real, calls = create._move_rows, []

    def dying_move(conn, table, *a, **k):
        # the third batch's transaction fails: two batches are committed
        orig = conn.execute
        class Conn:
            def execute(self, sql, *args):
                if sql.startswith('DELETE FROM images_old'):
                    calls.append(1)
                    if len(calls) == 3:
                        raise KeyboardInterrupt
                return orig(sql, *args)
        return real(Conn(), table, *a, **k)
    monkeypatch.setattr(create, '_move_rows', dying_move)
    try:
        _open(MediaDB, datastore_desc, tmp_path / 'media.db', upgrade)
    except KeyboardInterrupt:
        pass   # the open closes its connection
    conn = sqlite3.connect(tmp_path / 'media.db')
    assert conn.execute("SELECT value FROM _version").fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM images").fetchone()[0] == 8
    assert conn.execute("SELECT count(*) FROM images_old").fetchone()[0] == 17
    conn.close()

    monkeypatch.setattr(create, '_move_rows', real)
    db = _open(MediaDB, datastore_desc, tmp_path / 'media.db', upgrade)
    assert db.conn.execute("SELECT value FROM _version").fetchone()[0] == 4
    assert sorted((i.content_id, i.data) for i in db.get_images()) == [(100 + i, bytes([i])) for i in range(25)]
    assert db.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'images_old'").fetchone() is None
    close_conn(db.conn)


def _v3_media(path, n_vectors):
    """A v3 media.db: vector types, vectors and maps still in it."""
    import sqlite3
    media = sqlite3.connect(path)
    media.executescript("""
        CREATE TABLE _version (key TEXT PRIMARY KEY NOT NULL, value INTEGER NOT NULL);
        INSERT INTO _version VALUES ('db_version', 3);
        CREATE TABLE vector_types (id INTEGER PRIMARY KEY NOT NULL, source TEXT NOT NULL,
                                   params JSON NOT NULL);
        INSERT INTO vector_types VALUES (1, 'clip', '{"model": "m"}');
        CREATE TABLE vectors (type_id INTEGER NOT NULL, content_id INTEGER NOT NULL,
                              data ARRAY NOT NULL, PRIMARY KEY (type_id, content_id));
        CREATE TABLE maps (id INTEGER PRIMARY KEY NOT NULL, source TEXT NOT NULL,
            name TEXT NOT NULL, key TEXT NOT NULL, count INTEGER NOT NULL, data JSON);
        INSERT INTO maps VALUES (3, 'umap', 'U', 'k', 2, '[1, 2]');""")
    media.executemany("INSERT INTO vectors VALUES (1, ?, ?)",
                      [(i, np.full(4, i, np.float32).tobytes()) for i in range(n_vectors)])
    media.commit()
    media.close()


def _project_upgrade(folder):
    """The project's upgrade of a media.db in `folder`, on a started vectors.db there."""
    from panoptic.core.project.media_upgrade import ProjectMediaUpgrade
    vdb = _open(VectorDB, vectors_desc, folder / 'vectors.db')
    return vdb, ProjectMediaUpgrade(folder / 'data.db', vdb)


def test_upgrade_v3_moves_vectors_and_maps_to_vectors_db(tmp_path):
    """Through the project, the vector rows of a v3 media.db land in vectors.db (its large
    pages) and the old dendro cache goes."""
    _v3_media(tmp_path / 'media.db', 30)
    (tmp_path / 'dendro').mkdir()
    (tmp_path / 'dendro' / 'old.npz').write_bytes(b'x')
    vdb, upgrade = _project_upgrade(tmp_path)
    with open_helper(MediaDB, datastore_desc, tmp_path / 'media.db', owner=upgrade) as db:
        assert db.conn.execute("SELECT value FROM _version").fetchone()[0] == 4
        tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not tables & {'vectors', 'vector_types', 'maps'}
    close_conn(vdb.conn)
    assert not (tmp_path / 'dendro').exists()
    with open_helper(VectorDB, vectors_desc, tmp_path / 'vectors.db') as vdb:
        assert vdb.conn.execute("PRAGMA page_size").fetchone()[0] == PAGE_SIZE
        assert vdb.get_vector_types()[0].params == {'model': 'm'}
        assert vdb.get_maps(id=3)[0].data == [1, 2]
        vs = sorted(vdb.get_vectors(type_id=1), key=lambda v: v.content_id)
        assert [v.content_id for v in vs] == list(range(30)) and vs[7].data[0] == 7


def test_upgrade_v3_interrupted_resumes_at_next_open(tmp_path, monkeypatch):
    """Killed between a batch's copy and its delete, the rows are in both files; the next
    open copies them again (INSERT OR REPLACE) and finishes."""
    import sqlite3
    from panoptic.core.databases.media import create
    _v3_media(tmp_path / 'media.db', 25)
    monkeypatch.setattr(create, 'VECTOR_MOVE_BATCH', 4)
    vdb, upgrade = _project_upgrade(tmp_path)
    deletes, real = [], {}

    class Conn:
        def __getattr__(self, name):
            return getattr(real['conn'], name)

        def execute(self, sql, *args):
            if sql.startswith('DELETE FROM vectors'):
                deletes.append(1)
                if len(deletes) == 3:
                    raise KeyboardInterrupt
            return real['conn'].execute(sql, *args)

    from panoptic_datadb.sqlite_file import VersionTable
    orig_upgrade = VersionTable.upgrade

    def upgrade_steps(self, conn, path, version, owner):
        real['conn'] = conn
        orig_upgrade(self, Conn(), path, version, owner)
    monkeypatch.setattr(VersionTable, 'upgrade', upgrade_steps)
    with pytest.raises(KeyboardInterrupt):
        _open(MediaDB, datastore_desc, tmp_path / 'media.db', upgrade)   # the open closes its connection
    monkeypatch.setattr(VersionTable, 'upgrade', orig_upgrade)
    conn = sqlite3.connect(tmp_path / 'media.db')
    assert conn.execute("SELECT value FROM _version").fetchone()[0] == 3
    assert conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == 17
    conn.close()

    with open_helper(MediaDB, datastore_desc, tmp_path / 'media.db', owner=upgrade) as db:
        assert db.conn.execute("SELECT value FROM _version").fetchone()[0] == 4
    close_conn(vdb.conn)
    with open_helper(VectorDB, vectors_desc, tmp_path / 'vectors.db') as vdb:
        assert sorted(v.content_id for v in vdb.get_vectors(type_id=1)) == list(range(25))


# ------------------------------------------------------------------
# Row counts per type
# ------------------------------------------------------------------

def _counted(conn, table):
    return dict(conn.execute(f"SELECT type_id, COUNT(*) FROM {table} GROUP BY type_id"))


def test_image_counts_follow_every_write():
    db = _setup()
    db.upsert_image_type(ImageType(1, 'small', 'jpeg', 256, 256))
    db.upsert_image_type(ImageType(2, 'large', 'jpeg', 1024, 1024))
    assert db.get_image_stats() == {}
    db.upsert_images([Image(1, c, b'a') for c in range(1, 6)] + [Image(2, 1, b'a')])
    db.upsert_images([Image(1, 4, b'b'), Image(1, 5, b'b'), Image(1, 6, b'b'), Image(1, 6, b'c')])
    assert db.get_image_stats() == _counted(db.conn, 'images') == {1: 6, 2: 1}
    db.delete_image(1, 6)
    db.delete_contents([1, 2, 99])
    assert db.get_image_stats() == _counted(db.conn, 'images') == {1: 3}
    db.delete_image_type(1)
    assert db.get_image_stats() == {}
    close_conn(db.conn)


def test_counts_of_an_existing_file_are_filled_at_open_and_follow_other_writers(tmp_path):
    path = tmp_path / 'vectors.db'
    with open_helper(VectorDB, vectors_desc, path) as db:
        db.upsert_vectors([Vector(1, c, np.zeros(2, np.float32)) for c in range(4)])
        for name in ('replace', 'insert', 'delete'):
            db.conn.execute(f"DROP TRIGGER vector_counts_{name}")
        db.conn.execute("DROP TABLE vector_counts")
    with open_helper(VectorDB, vectors_desc, path) as db:
        assert db.get_vector_stats()['count'] == {1: 4}
        other = sqlite3.connect(path)   # a plugin
        other.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, x'00000000')",
                          [(1, 3), (1, 4), (7, 1)])
        other.commit()
        assert db.get_vector_stats()['count'] == {1: 5, 7: 1}
        other.execute("DELETE FROM vectors WHERE type_id = 1")
        other.commit()
        other.close()
        assert db.get_vector_stats()['count'] == {7: 1}
