import time

import numpy as np

from panoptic.core.dendro.tree import (MAGIC, STATUS_NO_VECTORS, STATUS_OK, build_tree,
                                       encode_response)


def leaves(t, v):
    out, stack = set(), [v]
    while stack:
        v = stack.pop()
        if v < t.n:
            out.add(v)
        else:
            stack += [int(t.left[v - t.n]), int(t.right[v - t.n])]
    return out


def node_size(t, v):
    return 1 if v < t.n else int(t.size[v - t.n])


def check(t, n):
    m = n - 1
    assert t.n == n and len(t.left) == m and len(t.sse) == m
    assert sorted(t.order.tolist()) == list(range(n))
    if n == 1:
        assert t.root == 0
        return
    assert t.root == n + m - 1
    rng = np.random.default_rng(0)
    check_all = n <= 300
    for i in (range(m) if check_all else rng.choice(m, 300, replace=False)):
        a, k = int(t.start[i]), int(t.size[i])
        if check_all or k < 3000:
            assert leaves(t, n + i) == set(t.order[a:a + k].tolist())
        assert k == node_size(t, int(t.left[i])) + node_size(t, int(t.right[i]))
    pos = np.empty(n, np.int64); pos[t.order] = np.arange(n)
    p = pos[t.rep]
    assert ((p >= t.start) & (p < t.start + t.size)).all()
    for i in range(m):
        for c in (int(t.left[i]), int(t.right[i])):
            if c >= n:
                j = c - n
                if t.start[j] <= p[i] < t.start[j] + t.size[j]:
                    assert t.rep[j] == t.rep[i]
    assert (t.sse >= 0).all()


def test_tiny():
    rng = np.random.default_rng(1)
    for n in (1, 2, 3):
        check(build_tree(rng.normal(size=(n, 8))), n)


def test_blobs():
    rng = np.random.default_rng(2)
    centers = rng.normal(size=(4, 16)) * 10
    x = np.concatenate([c + rng.normal(size=(50, 16)) * 0.1 for c in centers])
    t = build_tree(x)
    check(t, 200)
    sets = [set(t.order[a:a + k].tolist()) for a, k in zip(t.start, t.size)]
    for b in range(4):
        assert set(range(b * 50, b * 50 + 50)) in sets


def test_kmeans_branch():
    x = np.random.default_rng(3).normal(size=(6000, 32))
    t0 = time.time()
    t = build_tree(x)
    dt = time.time() - t0
    print(f"n=6000 build: {dt:.2f}s")
    assert dt < 30
    check(t, 6000)


def test_identical():
    t = build_tree(np.ones((2500, 8)))
    check(t, 2500)


def test_encode():
    t = build_tree(np.random.default_rng(4).normal(size=(10, 4)))
    src = np.arange(10)[::-1]
    b = encode_response(STATUS_OK, 12, 2, t, src)
    assert len(b) == 32 + 4 * (6 * 9 + 2 * 10)
    h = np.frombuffer(b[:32], "<i4")
    assert h.tolist() == [MAGIC, 0, 10, t.root, 9, 2, 12, 1]
    assert np.frombuffer(b[-40:], "<i4").tolist() == src.tolist()
    b = encode_response(STATUS_NO_VECTORS, 5, 5)
    assert len(b) == 32 and np.frombuffer(b, "<i4")[:2].tolist() == [MAGIC, 1]


def test_deterministic():
    x = np.random.default_rng(5).normal(size=(4500, 32))
    a, b = build_tree(x, seed=7), build_tree(x, seed=7)
    for u, v in zip(a, b):
        assert np.array_equal(u, v)
