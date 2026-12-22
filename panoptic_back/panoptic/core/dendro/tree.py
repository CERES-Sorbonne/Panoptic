"""Binary cluster tree of image vectors, for the dendro cluster map view.

Small sets (at most DIRECT images) get one Ward tree. Larger sets are split by k-means
(on a PCA projection) into clusters, each cluster is built recursively, and a Ward tree
over the cluster means joins the cluster roots.

Node ids follow scipy: 0..n-1 are images, n..n+m-1 are internal nodes (index id - n).
Images are ordered by a depth-first walk (left before right), so every node is one
range of that order: order[start:start+size].
"""
import math
from typing import NamedTuple

import numpy as np

ALGO_VERSION = 1
DIRECT = 2000
MAGIC = 0x31444E44
STATUS_OK, STATUS_NO_VECTORS, STATUS_NO_SCIPY = 0, 1, 2
VERSION = 1


class ScipyMissing(RuntimeError):
    pass


class Tree(NamedTuple):
    n: int
    root: int
    left: np.ndarray
    right: np.ndarray
    size: np.ndarray
    rep: np.ndarray
    start: np.ndarray
    sse: np.ndarray
    order: np.ndarray


def _unit_rows(emb) -> np.ndarray:
    """The rows as float32 unit vectors. A value that is not finite counts as 0: one broken
    vector must not fail the tree of all the others."""
    emb = np.nan_to_num(np.asarray(emb, np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    return emb / np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-12)


def pca_reduce(x, dims=64, sample=20_000, seed=0) -> np.ndarray:
    """Project rows on their top `dims` principal axes, fitted on a random sample."""
    x = np.asarray(x, np.float32)
    if x.shape[1] <= dims:
        return x
    rng = np.random.default_rng(seed)
    fit = x if len(x) <= sample else x[rng.choice(len(x), sample, replace=False)]
    mean = fit.mean(axis=0)
    _, _, vt = np.linalg.svd(fit - mean, full_matrices=False)
    return ((x - mean) @ vt[:dims].T).astype(np.float32)


def _assign(x, c):
    """Index of the nearest centroid of each row, in chunks."""
    cn = (c * c).sum(axis=1)
    out = np.empty(len(x), np.int64)
    for a in range(0, len(x), 65536):
        out[a:a + 65536] = np.argmin(-2.0 * (x[a:a + 65536] @ c.T) + cn, axis=1)
    return out


def kmeans_labels(x, k, iters=25, sample=100_000, seed=0, report=None) -> np.ndarray:
    """Cluster label of each row: Lloyd k-means fitted on a sample, then applied to all rows.
    `report(fraction=, detail=)` is told each iteration."""
    x = np.asarray(x, np.float32)
    rng = np.random.default_rng(seed)
    fit = x if len(x) <= sample else x[rng.choice(len(x), sample, replace=False)]
    k = min(k, len(fit))
    c = fit[rng.choice(len(fit), k, replace=False)].copy()
    for it in range(iters):
        if report:
            report(fraction=it / iters, detail=f'{it + 1}/{iters}')
        lab = _assign(fit, c)
        srt = np.argsort(lab, kind="stable")
        ls = lab[srt]
        used, first, counts = np.unique(ls, return_index=True, return_counts=True)
        sums = np.add.reduceat(fit[srt], first, axis=0)
        new = c.copy()   # an empty cluster keeps its old centroid
        new[used] = sums / counts[:, None]
        if np.array_equal(new, c):
            break
        c = new
    return _assign(x, c)


def build_tree(emb, seed=0, report=None) -> Tree:
    """Tree over the rows of emb. Raises ScipyMissing when scipy is not installed.
    `report(key, fraction=, detail=)` (`CoreActions.dendro_tree`) is told the steps `pca`,
    `kmeans` (the first split, the long one), `tree` (images placed) and `order`; it may raise
    to stop the build."""
    report = report or (lambda key=None, fraction=None, detail=None: None)
    try:
        from scipy.cluster.hierarchy import linkage
    except ImportError as e:
        raise ScipyMissing(str(e)) from e

    emb = _unit_rows(emb)
    n, d = emb.shape
    report('pca')
    proj = pca_reduce(emb, 64, seed=seed) if d > 64 else emb
    report('kmeans')
    placed = [0]   # images in a finished Ward block
    first_split = [True]

    left, right = [], []   # internal node i has id n + i

    def add(a, b):
        left.append(a); right.append(b)
        return n + len(left) - 1

    def ward(points, ids):
        ids = list(ids)   # scipy ids: inputs, then one per merge row
        for a, b, _, _ in linkage(points, "ward"):
            ids.append(add(ids[int(a)], ids[int(b)]))
        return ids[-1]

    def build(idx):
        if len(idx) == 1:
            return int(idx[0])
        if len(idx) <= DIRECT:
            root = ward(emb[idx], idx)
            placed[0] += len(idx)
            report(fraction=placed[0] / n, detail=f'{placed[0]}/{n}')
            return root
        k = min(1024, max(2, math.ceil(len(idx) / 64)))
        if first_split[0]:   # the top split: its iterations are the kmeans step
            first_split[0] = False
            lab = kmeans_labels(proj[idx], k, seed=seed, report=report)
            report('tree', 0.0)
        else:
            lab = kmeans_labels(proj[idx], k, seed=seed)
        _, lab = np.unique(lab, return_inverse=True)
        lab = lab.ravel()
        if lab.max() == 0:
            parts = np.array_split(idx, 2)
        else:
            srt = np.argsort(lab, kind="stable")
            cuts = np.flatnonzero(np.diff(lab[srt])) + 1
            parts = np.split(idx[srt], cuts)
        roots = [build(p) for p in parts]
        means = np.stack([emb[p].mean(axis=0) for p in parts])
        return ward(means, roots)

    if n <= DIRECT:
        report('tree')
    root = build(np.arange(n))
    report('order')
    m = len(left)
    assert m == n - 1, (m, n)
    left = np.array(left, np.int64); right = np.array(right, np.int64)

    # depth-first order, node ranges, sizes
    order = np.empty(n, np.int64)
    start = np.zeros(m, np.int64); size = np.zeros(m, np.int64)
    post = []   # internal nodes, children before parents
    pos = 0
    stack = [(root, False)]
    while stack:
        v, done = stack.pop()
        if v < n:
            order[pos] = v; pos += 1
            continue
        i = v - n
        if done:
            size[i] = pos - start[i]
            post.append(i)
            continue
        start[i] = pos
        stack.append((v, True))
        stack.append((right[i], False))
        stack.append((left[i], False))

    # rep = member closest to the mean; sse = sum ||x - mean||^2 = size - ||sum||^2 / size (unit vectors)
    eo = emb[order]
    sums = np.zeros((m, d), np.float32)
    rep = np.zeros(m, np.int64); sse = np.zeros(m, np.float32)
    part = lambda v: emb[v] if v < n else sums[v - n]
    step = max(1, m // 100)
    for j, i in enumerate(post):
        if j % step == 0:
            report(fraction=j / max(1, m))
        s = part(left[i]) + part(right[i])
        sums[i] = s
        a, k = start[i], size[i]
        rep[i] = order[a + int(np.argmax(eo[a:a + k] @ s))]
        sse[i] = max(0.0, k - float(s @ s) / k)
    # a node's rep is handed down to the child that holds it, so opening a node keeps its image
    where = np.empty(n, np.int64); where[order] = np.arange(n)
    for i in reversed(post):   # parents before children
        p = where[rep[i]]
        for c in (left[i], right[i]):
            if c >= n and start[c - n] <= p < start[c - n] + size[c - n]:
                rep[c - n] = rep[i]
    return Tree(n, int(root), left, right, size, rep, start, sse, order)


COORD_DIMS = 64


def ordered_coords(emb, order, dims=COORD_DIMS, seed=0) -> np.ndarray:
    """Unit vectors on their top `dims` principal axes (centred), one row per order
    position, as float16: the compact copy the score route reads."""
    emb = _unit_rows(emb)
    x = pca_reduce(emb, dims, seed=seed)
    if x is emb:   # too few dimensions to reduce: centre only
        x = emb - emb.mean(axis=0)
    return x[np.asarray(order)].astype(np.float16)


def range_index(runs, n) -> np.ndarray:
    """Order positions of [start, end) runs, clipped to [0, n)."""
    parts = [np.arange(max(0, int(a)), min(n, int(b))) for a, b in runs]
    return np.concatenate(parts) if parts else np.empty(0, np.int64)


def concept_scores(coords, pos, neg, chunk=262_144) -> np.ndarray | None:
    """Score of each order position along the line from the mean of `neg` (the mean of
    all rows when empty) to the mean of `pos`: > 0 is nearer pos, < 0 nearer neg.
    pos and neg are arrays of order positions. None when pos is empty."""
    if len(pos) == 0:
        return None
    a = coords[pos].astype(np.float32).mean(axis=0)
    if len(neg):
        b = coords[neg].astype(np.float32).mean(axis=0)
    else:
        b = np.zeros(coords.shape[1], np.float32)
        for i in range(0, len(coords), chunk):
            b += coords[i:i + chunk].astype(np.float32).sum(axis=0)
        b /= max(1, len(coords))
    w = a - b
    nw = float(np.linalg.norm(w))
    if nw < 1e-9:
        return np.zeros(len(coords), np.float32)
    w /= nw
    mid = float((a + b) @ w) / 2
    out = np.empty(len(coords), np.float32)
    for i in range(0, len(coords), chunk):
        out[i:i + chunk] = coords[i:i + chunk].astype(np.float32) @ w - mid
    return out


def encode_response(status, n_requested, n_missing, tree=None, leaf_src=None) -> bytes:
    """Binary response: int32[8] header, then (if ok) left, right, size, rep, start,
    sse (float32), order and leaf_src, all little-endian."""
    if status != STATUS_OK or tree is None:
        return np.array([MAGIC, status, 0, 0, 0, n_missing, n_requested, VERSION], "<i4").tobytes()
    m = len(tree.left)
    parts = [np.array([MAGIC, status, tree.n, tree.root, m, n_missing, n_requested, VERSION], "<i4").tobytes()]
    for a in (tree.left, tree.right, tree.size, tree.rep, tree.start):
        parts.append(np.asarray(a).astype("<i4").tobytes())
    parts.append(np.asarray(tree.sse).astype("<f4").tobytes())
    parts.append(np.asarray(tree.order).astype("<i4").tobytes())
    parts.append(np.asarray(leaf_src).astype("<i4").tobytes())
    return b"".join(parts)
