"""Disk cache of dendro trees (one .npz per key in project.folder/'dendro') and the
binary response of the /dendro/tree route."""
import hashlib
import os
from pathlib import Path

import numpy as np
from fastapi import HTTPException

from panoptic.core.dendro.tree import (ALGO_VERSION, STATUS_NO_SCIPY, STATUS_NO_VECTORS, STATUS_OK,
                                       ScipyMissing, Tree, build_tree, encode_response)

MAX_FILES = 8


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


def save(folder, key, tree) -> None:
    """Write the tree atomically, then keep only the MAX_FILES newest files."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f'{key}.tmp.npz'
    np.savez(tmp, **tree._asdict())
    os.replace(tmp, folder / f'{key}.npz')
    files = sorted(folder.glob('*.npz'), key=lambda p: p.stat().st_mtime)
    for old in files[:-MAX_FILES]:
        old.unlink(missing_ok=True)


def tree_response(project, vector_type_id, sha1s, force=False) -> bytes:
    if not project.get_vector_types(id=vector_type_id):
        raise HTTPException(404, f'Unknown vector type {vector_type_id}')
    first = {}
    for i, s in enumerate(sha1s):
        first.setdefault(s, i)
    present = sorted(first.keys() & project.get_vector_sha1s(vector_type_id))
    n_requested = len(first)
    n_missing = n_requested - len(present)
    if not present:
        return encode_response(STATUS_NO_VECTORS, n_requested, n_missing)
    folder = Path(project.folder) / 'dendro'
    key = cache_key(vector_type_id, present)
    tree = None if force else load(folder, key)
    if tree is None:
        by_sha1 = {v.sha1: v.data for v in project.get_vectors(type_id=vector_type_id, sha1=present)}
        emb = np.stack([np.asarray(by_sha1[s], np.float32) for s in present])
        try:
            tree = build_tree(emb)
        except ScipyMissing:
            return encode_response(STATUS_NO_SCIPY, n_requested, n_missing)
        save(folder, key, tree)
    leaf_src = np.array([first[s] for s in present], np.int32)
    return encode_response(STATUS_OK, n_requested, n_missing, tree, leaf_src)
