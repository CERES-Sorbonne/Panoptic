"""Disk cache of dendro trees (one .npz per key in project.folder/'dendro'), the binary
response of the /dendro/tree route, and the concept scores of the /dendro/score route.

Each .npz also holds `coords`: the images' reduced vectors in tree order (see
ordered_coords), so scores never read the vectors from the database again."""
import hashlib
import os
from pathlib import Path

import numpy as np
from fastapi import HTTPException

from panoptic.core.dendro.tree import (ALGO_VERSION, STATUS_NO_SCIPY, STATUS_NO_VECTORS, STATUS_OK,
                                       ScipyMissing, Tree, build_tree, concept_scores, encode_response,
                                       ordered_coords, range_index)

MAX_FILES = 8
KEY_HEADER = 'X-Dendro-Key'

# the coords of the last scored tree: {'key': str, 'coords': ndarray}
_coords_mem: dict = {}


def cache_key(vector_type_id, sha1s_sorted) -> str:
    text = f"{ALGO_VERSION}\n{vector_type_id}\n" + "\n".join(sha1s_sorted)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def load(folder, key) -> Tree | None:
    path = Path(folder) / f'{key}.npz'
    if not path.exists():
        return None
    try:
        with np.load(path) as z:
            return Tree(int(z['n']), int(z['root']), *(z[f] for f in Tree._fields[2:]))
    except Exception:
        return None


def has_coords(folder, key) -> bool:
    try:
        with np.load(Path(folder) / f'{key}.npz') as z:
            return 'coords' in z.files
    except Exception:
        return False


def load_coords(folder, key) -> np.ndarray | None:
    if _coords_mem.get('key') == key:
        return _coords_mem['coords']
    path = Path(folder) / f'{key}.npz'
    if not path.exists():
        return None
    try:
        with np.load(path) as z:
            coords = z['coords'] if 'coords' in z.files else None
    except Exception:
        return None
    if coords is not None:
        _coords_mem.clear()
        _coords_mem.update(key=key, coords=coords)
    return coords


def save(folder, key, tree, coords=None) -> None:
    """Write the tree (and coords) atomically, then keep only the MAX_FILES newest files."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f'{key}.tmp.npz'
    extra = {} if coords is None else {'coords': coords}
    np.savez(tmp, **tree._asdict(), **extra)
    if _coords_mem.get('key') == key:
        _coords_mem.clear()
    os.replace(tmp, folder / f'{key}.npz')
    files = sorted(folder.glob('*.npz'), key=lambda p: p.stat().st_mtime)
    for old in files[:-MAX_FILES]:
        old.unlink(missing_ok=True)


def tree_response(project, vector_type_id, sha1s, force=False) -> tuple[bytes, str | None]:
    """The binary response and the tree's cache key (None when there is no tree)."""
    if not project.get_vector_types(id=vector_type_id):
        raise HTTPException(404, f'Unknown vector type {vector_type_id}')
    first = {}
    for i, s in enumerate(sha1s):
        first.setdefault(s, i)
    present = sorted(first.keys() & project.get_vector_sha1s(vector_type_id))
    n_requested = len(first)
    n_missing = n_requested - len(present)
    if not present:
        return encode_response(STATUS_NO_VECTORS, n_requested, n_missing), None
    folder = Path(project.folder) / 'dendro'
    key = cache_key(vector_type_id, present)
    tree = None if force else load(folder, key)
    if tree is None or not has_coords(folder, key):   # trees cached before coords get them once
        by_sha1 = {v.sha1: v.data for v in project.get_vectors(type_id=vector_type_id, sha1=present)}
        emb = np.stack([np.asarray(by_sha1[s], np.float32) for s in present])
        if tree is None:
            try:
                tree = build_tree(emb)
            except ScipyMissing:
                return encode_response(STATUS_NO_SCIPY, n_requested, n_missing), None
        save(folder, key, tree, ordered_coords(emb, tree.order))
    leaf_src = np.array([first[s] for s in present], np.int32)
    return encode_response(STATUS_OK, n_requested, n_missing, tree, leaf_src), key


def score_response(project, key, pos_runs, neg_runs) -> bytes:
    """float32 little-endian, one score per order position of tree `key` (see concept_scores).
    pos_runs, neg_runs: [start, end) runs of order positions."""
    if not key.isalnum():
        raise HTTPException(400, 'Bad tree key')
    coords = load_coords(Path(project.folder) / 'dendro', key)
    if coords is None:
        raise HTTPException(404, 'Unknown tree, reload the view')
    n = len(coords)
    s = concept_scores(coords, range_index(pos_runs, n), range_index(neg_runs, n))
    if s is None:
        raise HTTPException(400, 'No example images')
    return s.astype('<f4').tobytes()
