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


#: vectors read per query while loading (one progress tick each)
LOAD_BATCH = 50_000


def cache_key(vector_type_id, content_ids) -> str:
    """Key of the tree of `content_ids` (sorted, unique)."""
    h = hashlib.sha256(f"{ALGO_VERSION}\n{vector_type_id}\n".encode())
    h.update(np.ascontiguousarray(content_ids, '<i8').tobytes())
    return h.hexdigest()[:32]


# per vector type: (signature, sorted int64 content ids that have a vector)
_vector_ids_mem: dict[int, tuple] = {}


def vector_content_ids(project, vector_type_id) -> np.ndarray:
    """Sorted content ids with a vector of this type, kept in memory while the vectors table
    does not change (plugins write it directly, so its count and last rowid are checked)."""
    sig = project.get_vector_signature(vector_type_id)
    got = _vector_ids_mem.get(vector_type_id)
    if got is not None and got[0] == sig:
        return got[1]
    ids = project.get_vector_content_ids(vector_type_id)
    _vector_ids_mem[vector_type_id] = (sig, ids)
    return ids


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


def tree_response(project, vector_type_id, content_ids, force=False, report=None) -> tuple[bytes, str | None]:
    """The binary response and the tree's cache key (None when there is no tree).
    `content_ids`: int array, one per requested slot group (duplicates allowed); `leaf_src` of
    the response indexes it. `report(key, fraction=, detail=)` (dendro.jobs.Job.report) is told
    each step; it raises to cancel."""
    report = report or (lambda key=None, fraction=None, detail=None: None)
    if not project.get_vector_types(id=vector_type_id):
        raise HTTPException(404, f'Unknown vector type {vector_type_id}')
    report('vectors')
    requested = np.asarray(content_ids, np.int64)
    uniq, first = np.unique(requested, return_index=True)   # sorted; first index of each
    have = vector_content_ids(project, vector_type_id)
    pos = np.searchsorted(have, uniq)
    hit = pos < len(have)
    hit[hit] = have[pos[hit]] == uniq[hit]
    present = uniq[hit]
    n_requested = len(uniq)
    n_missing = n_requested - len(present)
    if not len(present):
        return encode_response(STATUS_NO_VECTORS, n_requested, n_missing), None
    report('cache')
    folder = Path(project.folder) / 'dendro'
    key = cache_key(vector_type_id, present)
    tree = None if force else load(folder, key)
    if tree is None or not has_coords(folder, key):   # trees cached before coords get them once
        report('load', 0.0)
        emb = None
        for a in range(0, len(present), LOAD_BATCH):
            part = present[a:a + LOAD_BATCH].tolist()
            by_id = {v.content_id: v.data for v in project.get_vectors(type_id=vector_type_id, content_id=part)}
            rows = np.stack([np.asarray(by_id[c], np.float32) for c in part])
            if emb is None:
                emb = np.empty((len(present), rows.shape[1]), np.float32)
            emb[a:a + len(part)] = rows
            done = a + len(part)
            report(fraction=done / len(present), detail=f'{done}/{len(present)}')
        if tree is None:
            try:
                tree = build_tree(emb, report=report)
            except ScipyMissing:
                return encode_response(STATUS_NO_SCIPY, n_requested, n_missing), None
        report('coords')
        coords = ordered_coords(emb, tree.order)
        report('save')
        save(folder, key, tree, coords)
    else:
        report(detail='hit')
    leaf_src = first[hit].astype(np.int32)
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
