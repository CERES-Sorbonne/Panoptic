"""Vectors, maps, image types, thumbnails, the atlas: media.db and vectors.db."""
import pytest

from live_client import RequestFailed


def test_vector_types_are_announced(alice, bob, outside):
    mark = bob.sock.mark()
    vid = outside('add_vectors', content_ids=sorted(alice.replica.files))
    bob.wait_changed('vectors', mark)
    assert [t['id'] for t in bob.get('/vector_types')['vector_types']] == [vid]
    mark = bob.sock.mark()
    alice.post('/default_vectors', {'id': vid})
    bob.wait_changed('settings', mark)   # it is the one of every user
    assert bob.get('/vector_types')['default_vector_id'] == vid
    mark = bob.sock.mark()
    alice.delete(f'/vector_types/{vid}')
    bob.wait_changed('vectors', mark)
    assert bob.get('/vector_types') == {'vector_types': [], 'default_vector_id': None}
    for refused_call in (lambda: alice.post('/default_vectors', {'id': vid}),
                         lambda: alice.delete(f'/vector_types/{vid}')):
        with pytest.raises(RequestFailed) as refused:
            refused_call()
        assert refused.value.status == 404


def test_erasing_a_file_drops_its_vectors(alice, bob, synced, outside):
    outside('add_vectors', content_ids=sorted(alice.replica.files))
    before = alice.count('vectors')
    alice.remove(folders=[next(f['id'] for f in alice.replica.folders.values() if f['name'] == 'a')])
    alice.run('data.eraseDeleted')
    synced(alice, bob)
    assert before != alice.count('vectors')


def test_maps(alice, bob, outside):
    cid = min(alice.replica.files)
    sha1 = alice.replica.files[cid]['hashes']
    mark = bob.sock.mark()
    mid = outside('add_map', name='m', data=[sha1, .5, .25, 'f' * 40, 0, 0])
    bob.wait_changed('vectors', mark)
    assert bob.get(f'/maps/{mid}')['data'] == [cid, .5, .25]   # the unknown image is left out
    assert [m['id'] for m in bob.get('/maps')] == [mid]
    mark = bob.sock.mark()
    alice.delete(f'/maps/{mid}')
    bob.wait_changed('vectors', mark)
    assert bob.get('/maps') == []
    with pytest.raises(RequestFailed) as refused:
        alice.delete(f'/maps/{mid}')
    assert refused.value.status == 404


def test_image_types_and_generated_images(alice, bob):
    mark = bob.sock.mark()
    made = alice.post('/image_types', {'name': 'tiny', 'format': 'png', 'width': 8, 'auto_gen': False})
    bob.wait_changed('media', mark)
    assert made['id'] > 0 and made in bob.get('/image_types')
    alice.follow_job('thumbnails.generate', type_ids=[made['id']])
    assert alice.count('images')
    assert alice.post('/image_types', {**made, 'name': 'tinier'}) in bob.get('/image_types')
    # another size would leave the images of the old one
    with pytest.raises(RequestFailed) as refused:
        alice.post('/image_types', {**made, 'width': 4})
    assert refused.value.status == 400
    mark = bob.sock.mark()
    alice.delete(f'/image_types/{made["id"]}')
    bob.wait_changed('media', mark)
    assert made['id'] not in {t['id'] for t in bob.get('/image_types')}
    for refused_call in (lambda: alice.post('/image_types', made),
                         lambda: alice.delete(f'/image_types/{made["id"]}')):
        with pytest.raises(RequestFailed) as refused:
            refused_call()
        assert refused.value.status == 404


def test_the_atlas_is_rebuilt_and_announced(alice, bob):
    mark = bob.sock.mark()
    alice.follow_job('atlas.generate')
    bob.wait_changed('media', mark)
    assert len(bob.get('/atlas/0')['mapping']) == 4
