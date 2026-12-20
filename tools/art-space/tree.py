"""Bake a binary cluster tree of all images (for the dendro map viewer).

Two tiers, so it fits in memory and runs in minutes:
  1. k-means into K clusters, then a Ward tree over the K cluster centres
  2. a Ward tree over the images of each cluster
The cluster trees hang under the leaves of the top tree: one binary tree over all images.

Every node gets: its two children, its size, a representative image (the member closest
to the mean, or its parent's image when it holds that one) and its spread (sum of squared distances to the mean, the Ward criterion).
Images are ordered by a depth-first walk, so every node is one range of that order.

Output: tree.bin in the data dir, little-endian int32 header [n, root, m] then
  left, right, size, rep, start  (int32, m internal nodes each)
  sse                            (float32, m)
  order                          (int32, n: depth-first image order)
Node ids follow scipy: 0..n-1 are images, n..n+m-1 internal nodes (index id - n).

Usage: uv run --with numpy --with scipy --with scikit-learn tree.py [data_dir] [K]
"""
import sys
import time
from pathlib import Path

import numpy as np
from scipy.cluster.hierarchy import linkage
from sklearn.cluster import KMeans

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/Volumes/SSD/wikiart-3d")
K = int(sys.argv[2]) if len(sys.argv) > 2 else 1024

t0 = time.time()
emb = np.load(OUT / "emb.npy").astype(np.float32)
emb /= np.linalg.norm(emb, axis=1, keepdims=True)
n = len(emb)
print(f"{n} images, dim {emb.shape[1]}", flush=True)

km = KMeans(K, n_init=1, max_iter=60, random_state=0).fit(emb)
lab = km.labels_
print(f"k-means {K}: {time.time() - t0:.0f}s", flush=True)

left, right = [], []   # internal node i has id n + i


def add(a, b):
    left.append(a); right.append(b)
    return n + len(left) - 1


# 2. one Ward tree per cluster; root id of each cluster's subtree
croot = np.zeros(K, np.int64)
for c in range(K):
    mem = np.flatnonzero(lab == c)
    if len(mem) == 1:
        croot[c] = mem[0]
        continue
    Z = linkage(emb[mem], "ward")
    ids = list(mem)   # scipy ids: members, then one per merge row
    for a, b, _, _ in Z:
        ids.append(add(ids[int(a)], ids[int(b)]))
    croot[c] = ids[-1]

# 1. Ward tree over the cluster centres, its leaves replaced by the cluster subtrees
Z = linkage(km.cluster_centers_, "ward")
ids = list(croot)
for a, b, _, _ in Z:
    ids.append(add(ids[int(a)], ids[int(b)]))
root = ids[-1]
m = len(left)
assert m == n - 1, (m, n)
left = np.array(left, np.int64); right = np.array(right, np.int64)
print(f"tree: {m} internal nodes, {time.time() - t0:.0f}s", flush=True)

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

# representative = member closest to the mean; spread = sum ||x - mean||^2 = size - ||sum||^2 / size (unit vectors)
eo = emb[order]
sums = np.zeros((m, emb.shape[1]), np.float32)
rep = np.zeros(m, np.int64); sse = np.zeros(m, np.float32)
part = lambda v: emb[v] if v < n else sums[v - n]
for i in post:
    s = part(left[i]) + part(right[i])
    sums[i] = s
    a, k = start[i], size[i]
    rep[i] = order[a + int(np.argmax(eo[a:a + k] @ s))]
    sse[i] = max(0.0, k - float(s @ s) / k)
# a group's image is handed down: the child holding it shows it too, so opening a group
# keeps the same image in the centre (the other children keep their own closest-to-mean image)
pos = np.empty(n, np.int64); pos[order] = np.arange(n)
for i in reversed(post):   # parents before children
    p = pos[rep[i]]
    for c in (left[i], right[i]):
        if c >= n and start[c - n] <= p < start[c - n] + size[c - n]:
            rep[c - n] = rep[i]
print(f"reps: {time.time() - t0:.0f}s", flush=True)

with open(OUT / "tree.bin", "wb") as f:
    np.array([n, root, m], "<i4").tofile(f)
    for a in (left, right, size, rep, start):
        a.astype("<i4").tofile(f)
    sse.astype("<f4").tofile(f)
    order.astype("<i4").tofile(f)
print(f"wrote {OUT / 'tree.bin'}: depth-first order, root size {size[root - n]}, {time.time() - t0:.0f}s", flush=True)
