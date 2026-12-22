"""POST /projects/{id}/dendro/tree: binary response, disk cache, statuses."""

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from panoptic.core.databases.media.models import Vector, VectorType
from panoptic.core.dendro import cache
from panoptic.core.dendro.tree import MAGIC, STATUS_NO_SCIPY, STATUS_NO_VECTORS, STATUS_OK, ScipyMissing
from panoptic.core.project.project import Project
from panoptic.routes import project_routes

IDS = list(range(1, 31))   # content ids with a vector


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    p.upsert_vector_type(VectorType(id=1, source='test', params={}))
    p.upsert_vector_type(VectorType(id=2, source='empty', params={}))
    rng = np.random.default_rng(0)
    p.upsert_vectors([Vector(type_id=1, content_id=c, data=rng.normal(size=8).astype(np.float32)) for c in IDS])
    yield p
    p.close()


@pytest.fixture
def client(project):
    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    return TestClient(app)


def _post(client, ids, type_id=1, force=False):
    return client.post('/projects/p/dendro/tree', params={'vector_type_id': type_id, 'force': force},
                       content=np.asarray(ids, '<i4').tobytes(),
                       headers={'Content-Type': 'application/octet-stream'})


def _parse(body):
    h = np.frombuffer(body[:32], '<i4')
    if h[1] != STATUS_OK:
        return h, None
    n, m = int(h[2]), int(h[4])
    a = np.frombuffer(body[32:], '<i4')
    return h, {'order': a[6 * m:6 * m + n], 'leaf_src': a[6 * m + n:6 * m + 2 * n]}


def test_ok_response(client):
    req = [900, *IDS[:20], IDS[3], 901]
    r = _post(client, req)
    assert r.status_code == 200 and r.headers['content-type'] == 'application/octet-stream'
    h, body = _parse(r.content)
    assert h[0] == MAGIC and h[1] == STATUS_OK and h[7] == 1
    n, m = int(h[2]), int(h[4])
    assert n == 20 and m == 19 and h[3] == n + m - 1
    assert h[5] == 2 and h[6] == 22
    assert len(r.content) == 32 + 4 * (6 * m + 2 * n)
    assert sorted(req[i] for i in body['leaf_src']) == sorted(IDS[:20])


def test_cache_hit_and_force(client, monkeypatch):
    first = _post(client, IDS).content
    calls = []
    real = cache.build_tree
    monkeypatch.setattr(cache, 'build_tree', lambda emb, **k: calls.append(1) or real(emb, **k))
    assert _post(client, list(reversed(IDS))).status_code == 200
    assert _post(client, IDS).content == first and calls == []
    assert _post(client, IDS, force=True).content == first and calls == [1]


def test_unknown_type(client):
    assert _post(client, IDS, type_id=99).status_code == 404


def test_no_vectors(client):
    h, _ = _parse(_post(client, IDS, type_id=2).content)
    assert h[1] == STATUS_NO_VECTORS and h[5] == 30 and h[6] == 30


def test_scipy_missing(client, monkeypatch):
    def boom(emb, **k):
        raise ScipyMissing()
    monkeypatch.setattr(cache, 'build_tree', boom)
    r = _post(client, IDS)
    assert len(r.content) == 32 and _parse(r.content)[0][1] == STATUS_NO_SCIPY


def test_prune(client, project):
    keys = []
    for i in range(cache.MAX_TREES):
        _post(client, IDS[i:i + 5])
        keys.append(cache.cache_key(1, sorted(IDS[i:i + 5])))
        project._vectors.conn.execute("UPDATE trees SET created = ? WHERE key = ?", (1000 + i, keys[-1]))
    assert project.has_tree(keys[0])
    _post(client, IDS[20:25])
    n = project._vectors.conn.execute("SELECT COUNT(*) FROM trees").fetchone()[0]
    assert n == cache.MAX_TREES and not project.has_tree(keys[0])


def test_trees_dropped_with_vector_type(client, project):
    _post(client, IDS[:5])
    key = cache.cache_key(1, sorted(IDS[:5]))
    assert project.has_tree(key)
    project.delete_vector_type(1)
    assert not project.has_tree(key)


def _score(client, key, pos, neg=()):
    return client.post('/projects/p/dendro/score', json={'key': key, 'pos': list(pos), 'neg': list(neg)})


def test_score_route(client):
    r = _post(client, IDS[:20])
    key = r.headers[cache.KEY_HEADER]
    h, body = _parse(r.content)
    s = _score(client, key, [[0, 4]])
    assert s.status_code == 200
    a = np.frombuffer(s.content, '<f4')
    assert len(a) == 20 and a[:4].mean() > a[4:].mean()
    # A and B swap: the scores change sign
    ab = np.frombuffer(_score(client, key, [[0, 4]], [[10, 20]]).content, '<f4')
    ba = np.frombuffer(_score(client, key, [[10, 20]], [[0, 4]]).content, '<f4')
    assert np.allclose(ab, -ba, atol=1e-4) and ab[:4].mean() > 0 > ab[10:].mean()
    assert _score(client, key, []).status_code == 400
    assert _score(client, 'ffff0000ffff0000ffff0000ffff0000', [[0, 1]]).status_code == 404
    assert _score(client, '../x', [[0, 1]]).status_code == 400


def test_bad_body(client):
    r = client.post('/projects/p/dendro/tree', params={'vector_type_id': 1}, content=b'abc',
                    headers={'Content-Type': 'application/octet-stream'})
    assert r.status_code == 400


def test_new_vectors_seen(client, project):
    """The in-memory list of ids with a vector follows writes."""
    h, _ = _parse(_post(client, [40]).content)
    assert h[1] == STATUS_NO_VECTORS
    project.upsert_vectors([Vector(type_id=1, content_id=40, data=np.ones(8, np.float32))])
    h, _ = _parse(_post(client, [40, 1]).content)
    assert h[1] == STATUS_OK and h[2] == 2


def test_no_key_without_tree(client):
    assert cache.KEY_HEADER not in _post(client, IDS[:5], type_id=2).headers


def test_old_cache_gets_coords(client, project):
    _post(client, IDS[:10])
    key = cache.cache_key(1, sorted(IDS[:10]))
    tree = cache.load(project, key)
    cache.save(project, key, 1, tree)   # a tree stored before coords existed
    assert not cache.has_coords(project, key)
    _post(client, IDS[:10])
    assert cache.has_coords(project, key)
    t2 = cache.load(project, key)
    assert all(np.array_equal(getattr(tree, f), getattr(t2, f)) for f in tree._fields[2:])   # tree kept


def test_two_projects_share_nothing(client, project, tmp_path):
    """The same vector type id and the same change counter in two open projects."""
    other = Project(tmp_path / 'other')
    other.start()
    try:
        for i in (1, 2):
            other.upsert_vector_type(VectorType(id=i, source='test', params={}))
        rng = np.random.default_rng(1)
        other.upsert_vectors([Vector(type_id=1, content_id=c, data=rng.normal(size=8).astype(np.float32))
                              for c in range(1, 11)])
        assert other.get_vector_signature(1) == project.get_vector_signature(1)
        assert len(cache.vector_content_ids(project, 1)) == 30
        assert cache.vector_content_ids(other, 1).tolist() == list(range(1, 11))

        # the same ids give the same key: each project scores on its own vectors
        ids = np.arange(1, 11)
        key = cache.tree_response(project, 1, ids)[1]
        assert cache.tree_response(other, 1, ids)[1] == key
        mine, theirs = cache.load_coords(project, key), cache.load_coords(other, key)
        assert not np.array_equal(mine, theirs)
        assert cache.load_coords(project, key) is mine
    finally:
        other.close()
    assert other not in cache._mem and project in cache._mem   # dropped at close


def test_builds_of_two_projects_are_separate_jobs(client, project, tmp_path):
    from panoptic.core.dendro import jobs
    r = client.post('/projects/p/dendro/tree', params={'vector_type_id': 1, 'job': 'j'},
                    content=np.asarray(IDS, '<i4').tobytes(),
                    headers={'Content-Type': 'application/octet-stream'})
    assert r.status_code == 200
    other = Project(tmp_path / 'other')
    other.start()
    try:
        assert jobs.find(project, 'j') is not None and jobs.find(other, 'j') is None
        assert jobs.cancel(other, 'j') is False
    finally:
        other.close()


def test_a_broken_vector_does_not_fail_the_tree(client, project):
    project.upsert_vectors([Vector(type_id=1, content_id=3, data=np.full(8, np.nan, np.float32))])
    r = _post(client, IDS)
    assert r.status_code == 200 and _parse(r.content)[0][2] == len(IDS)
    s = np.frombuffer(_score(client, r.headers[cache.KEY_HEADER], [[0, 4]]).content, '<f4')
    assert np.isfinite(s).all()


def test_trees_dropped_when_their_vectors_change(client, project):
    from panoptic.core.databases.vectors.models import Vector
    ids = IDS[:5]
    _post(client, ids)
    key = cache.cache_key(1, sorted(ids))
    data = project.get_vectors(type_id=1)[0].data
    project.upsert_vectors([Vector(type_id=1, content_id=10**6, data=data)])   # a new one: the tree holds
    assert project.has_tree(key)
    project.upsert_vectors([Vector(type_id=1, content_id=ids[0], data=data)])
    assert not project.has_tree(key)
