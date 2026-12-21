import asyncio
import io
from pathlib import Path

import numpy as np
from PIL import Image as PilImage

from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.media.models import ImageType, Image, VectorType, Vector, ImageAtlas, Map
from panoptic.core.databases.media.create import datastore_desc
from panoptic.core.project.project import Project

media_db_path = Path("~/tmp/media.db").expanduser()


def _setup() -> MediaDB:
    media_db_path.parent.mkdir(parents=True, exist_ok=True)
    if media_db_path.exists():
        media_db_path.unlink()
    db = MediaDB(str(media_db_path), datastore_desc)
    db.start()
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
    img = Image(type_id=1, sha1='abc123', data=b'\xff\xd8\xff')
    db.upsert_images([img])
    result = db.get_images(sha1='abc123')
    assert len(result) == 1
    assert result[0].data == b'\xff\xd8\xff'
    assert result[0].type_id == 1


def test_upsert_images_updates_existing():
    db = _setup()
    db.upsert_images([Image(type_id=1, sha1='aaa', data=b'\x00')])
    db.upsert_images([Image(type_id=1, sha1='aaa', data=b'\x01\x02')])
    result = db.get_images(sha1='aaa')
    assert len(result) == 1
    assert result[0].data == b'\x01\x02'


def test_delete_image():
    db = _setup()
    db.upsert_images([Image(type_id=2, sha1='bbb', data=b'\xAA')])
    assert len(db.get_images(sha1='bbb')) == 1
    db.delete_image(type_id=2, sha1='bbb')
    assert db.get_images(sha1='bbb') == []


# ------------------------------------------------------------------
# VectorType
# ------------------------------------------------------------------

def test_upsert_and_get_vector_types():
    db = _setup()
    vt = VectorType(id=1, source='clip', params={'model': 'ViT-B/32'})
    db.upsert_vector_type(vt)
    result = db.get_vector_types(id=1)
    assert len(result) == 1
    assert result[0].source == 'clip'
    assert result[0].params['model'] == 'ViT-B/32'


def test_delete_vector_type():
    db = _setup()
    db.upsert_vector_type(VectorType(id=3, source='dino', params={}))
    assert len(db.get_vector_types(id=3)) == 1
    db.delete_vector_type(3)
    assert db.get_vector_types(id=3) == []


# ------------------------------------------------------------------
# Vector
# ------------------------------------------------------------------

def test_upsert_and_get_vectors():
    db = _setup()
    arr = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    db.upsert_vectors([Vector(type_id=1, content_id=5, sha1='sha_vec', data=arr)])
    result = db.get_vectors(sha1='sha_vec')
    assert len(result) == 1
    assert np.allclose(result[0].data, arr)


# ------------------------------------------------------------------
# ImageAtlas
# ------------------------------------------------------------------

def test_upsert_and_get_image_atlas():
    db = _setup()
    atlas = ImageAtlas(
        id=1, atlas_nb=2, width=4096, height=4096,
        cell_width=64, cell_height=64,
        sha1_mapping={'abc': (0, 0), 'def': (0, 1)}
    )
    db.upsert_image_atlas(atlas)
    result = db.get_image_atlases(id=1)
    assert len(result) == 1
    assert result[0].atlas_nb == 2
    assert result[0].sha1_mapping['def'] == (0, 1)


# ------------------------------------------------------------------
# Map
# ------------------------------------------------------------------

def test_upsert_and_get_map():
    db = _setup()
    m = Map(id=1, source='umap', name='My Map', key='umap_clip', count=500, data={'points': []})
    db.upsert_map(m)
    result = db.get_maps(id=1)
    assert len(result) == 1
    assert result[0].name == 'My Map'
    assert result[0].count == 500


def test_delete_map():
    db = _setup()
    db.upsert_map(Map(id=2, source='pca', name='PCA', key='pca_1', count=100, data=None))
    assert len(db.get_maps(id=2)) == 1
    db.delete_map(2)
    assert db.get_maps(id=2) == []


def test_upsert_map_updates_existing():
    db = _setup()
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
    db = MediaDB(str(folder / 'media.db'), datastore_desc)
    db.start()
    for t in db.get_image_types():
        db.delete_image_type(t.id)
    for t in types:
        db.upsert_image_type(t)
    db.upsert_images(images)
    db.close()
    project = Project(folder)
    project.start()
    return project


# A 0.x project migrated without recorded sizes: small/medium have no width and height.
LEGACY_TYPES = [
    ImageType(id=1, name='small',  format='jpeg', width=None, height=None),
    ImageType(id=2, name='medium', format='jpeg', width=None, height=None),
]
LEGACY_IMAGES = [
    Image(type_id=1, sha1='a', data=_jpeg(128, 96)),
    Image(type_id=1, sha1='b', data=_jpeg(96, 128)),
    Image(type_id=1, sha1='c', data=_jpeg(50, 40)),     # original smaller than the thumbnail
    Image(type_id=2, sha1='a', data=_jpeg(256, 192)),
    Image(type_id=2, sha1='b', data=_jpeg(192, 256)),
    Image(type_id=2, sha1='c', data=_jpeg(4000, 3000)),  # stored while the type had no size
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
        assert project.get_image_for_size('a', 100) == (small, True)
        assert project.get_image_for_size('a', 200) == (medium, True)
        assert project.get_image_for_size('a', 1500) == (medium, False)
        assert project.get_image_for_size('a', None) == (medium, True)
    finally:
        project.close()


def test_full_size_type_covers_any_size(tmp_path):
    types = [ImageType(id=1, name='small', format='jpeg', width=256, height=256),
             ImageType(id=2, name='full',  format='jpeg', width=None, height=None)]
    images = [Image(type_id=1, sha1='a', data=_jpeg(256, 192)),
              Image(type_id=2, sha1='a', data=_jpeg(2000, 1500))]
    project = _project_with_types(tmp_path / 'proj', types, images)
    try:
        assert project.get_image_for_size('a', 200) == (images[0].data, True)
        assert project.get_image_for_size('a', 1500) == (images[1].data, True)
    finally:
        project.close()


def _by_size(project: Project, sha1: str, size: int | None):
    from panoptic.routes.project_routes import get_image_by_size
    return asyncio.run(get_image_by_size(sha1, size, project))


def test_by_size_serves_the_original_when_no_thumbnail_is_big_enough(tmp_path, monkeypatch):
    original = tmp_path / 'photo.jpg'
    original.write_bytes(_jpeg(3000, 2000))
    project = _project_with_types(tmp_path / 'proj', LEGACY_TYPES, LEGACY_IMAGES)
    monkeypatch.setattr(project, 'resolve_image_ref',
                        lambda sha1: {'kind': 'local', 'path': str(original)})
    try:
        assert _by_size(project, 'a', 200).body == LEGACY_IMAGES[3].data
        assert Path(_by_size(project, 'a', 1500).path) == original
        # no size = the largest thumbnail, as before
        assert _by_size(project, 'a', None).body == LEGACY_IMAGES[3].data
    finally:
        project.close()


def test_by_size_keeps_the_thumbnail_when_the_original_cannot_be_shown(tmp_path, monkeypatch):
    original = tmp_path / 'scan.tif'
    PilImage.new('RGB', (3000, 2000)).save(original, 'TIFF')
    project = _project_with_types(tmp_path / 'proj', LEGACY_TYPES, LEGACY_IMAGES)
    try:
        monkeypatch.setattr(project, 'resolve_image_ref',
                            lambda sha1: {'kind': 'local', 'path': str(original)})
        assert _by_size(project, 'a', 1500).body == LEGACY_IMAGES[3].data
        monkeypatch.setattr(project, 'resolve_image_ref',
                            lambda sha1: {'kind': 'local', 'path': str(tmp_path / 'gone.jpg')})
        assert _by_size(project, 'a', 1500).body == LEGACY_IMAGES[3].data
    finally:
        project.close()


def test_get_vectors_by_sha1_small_and_large_lists(tmp_path, monkeypatch):
    """A small sha1 list uses the sha1 index, a large one scans the type once: same rows."""
    import numpy as np
    from panoptic.core.databases.media.media_db import MediaDB
    from panoptic.core.databases.media.models import Vector
    db = MediaDB(str(tmp_path / 'media.db'), datastore_desc)
    db.start()
    vecs = [Vector(type_id=t, content_id=i + 1, sha1=f'{i:040x}', data=np.full(4, i, np.float32))
            for t in (1, 2) for i in range(50)]
    db.upsert_vectors(vecs)
    wanted = [f'{i:040x}' for i in range(0, 50, 3)] + ['nope']
    small = db.get_vectors(type_id=1, sha1=wanted)
    monkeypatch.setattr(MediaDB, '_SCAN_MIN', 1)
    calls = []
    large = db.get_vectors(type_id=1, sha1=wanted, progress=lambda d, t: calls.append((d, t)))
    key = lambda v: v.content_id
    assert [v.content_id for v in sorted(small, key=key)] == [v.content_id for v in sorted(large, key=key)]
    assert {v.type_id for v in large} == {1} and len(large) == 17
    assert calls[-1] == (50, 50)

    by_id = db.get_vectors(type_id=1, content_id=[3, 4, 999])
    monkeypatch.setattr(MediaDB, '_SCAN_MIN', 10_000)
    assert sorted(v.content_id for v in by_id) == [3, 4]
    assert sorted(v.content_id for v in db.get_vectors(type_id=1, content_id=[3, 4, 999])) == [3, 4]
    assert len(db.get_vectors(type_id=2)) == 50
