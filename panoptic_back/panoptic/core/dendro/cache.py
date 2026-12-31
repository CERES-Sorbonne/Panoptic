"""The dendro trees of a project: kept in vectors.db as maps of the kind `tree`, and scored.

A tree is kept by its splits, a parent before its children, the left side first. Its arrays:

- `order`: the content ids from left to right
- `left`: for each split, how many images its left side has
- `image`: for each split, the image shown for the side that does not keep the one of the split
- `spread`: for each split, how far its images are from their mean

Its info holds the image shown for the whole tree (`image`) and the `key` of its set of images. No vector is kept with
it: the scores read them, and keep a small version in memory for the last tree."""
import hashlib
import threading
from typing import NamedTuple
from weakref import WeakKeyDictionary

import numpy as np

from panoptic.core.actions.results import ActionError
from panoptic.core.dendro.tree import (
    ALGO_VERSION, STATUS_NO_SCIPY, STATUS_NO_VECTORS, STATUS_OK, ScipyMissing, Tree, build_tree, concept_scores,
    encode_response, ordered_coords, range_index,
)
from panoptic.core.errors import NotFoundError
from panoptic.panoptic_databases.vectors.writer import Array

KIND = 'tree'
MAX_TREES = 8   # trees kept, the newest


class _Coords(NamedTuple):
    map_id: int
    values: np.ndarray   # int8, one row per image in tree order
    scale: float         # what a value is multiplied by


_last: WeakKeyDictionary = WeakKeyDictionary()   # Project -> _Coords of the last tree scored or built
_lock = threading.Lock()


def _keep(project, map_id: int, coords: np.ndarray) -> _Coords:
    scale = float(np.abs(coords).max(initial=0)) / 127 or 1.0
    kept = _Coords(map_id, np.round(coords / scale).astype(np.int8), scale)
    with _lock:
        _last[project] = kept
    return kept


def forget(project) -> None:
    """Drop what is kept in memory for `project` (it closes)."""
    with _lock:
        _last.pop(project, None)


def set_key(content_ids: np.ndarray) -> str:
    """The key of a set of contents, sorted and unique."""
    h = hashlib.sha256(f'{ALGO_VERSION}\n'.encode())
    h.update(np.ascontiguousarray(content_ids, '<i8').tobytes())
    return h.hexdigest()[:32]


# --- The kept form of a tree

def pack(tree: Tree, ids: np.ndarray) -> tuple[int, dict[str, Array]]:
    """`(image of the tree, arrays)`; `ids`: the content of each row the tree was built from."""
    n, m = tree.n, tree.n - 1
    left, image, spread = np.empty(m, '<i4'), np.empty(m, '<i4'), np.empty(m, '<f4')
    rep = lambda v: v if v < n else int(tree.rep[v - n])
    size = lambda v: 1 if v < n else int(tree.size[v - n])
    stack, k = [tree.root], 0
    while stack:
        v = stack.pop()
        if v < n:
            continue
        a, b = int(tree.left[v - n]), int(tree.right[v - n])
        left[k], spread[k] = size(a), tree.sse[v - n]
        image[k] = ids[rep(b) if rep(a) == rep(v) else rep(a)]
        k += 1
        stack += (b, a)
    return int(ids[rep(tree.root)]), {
        'order': Array('int32', ids[tree.order].astype('<i4').tobytes()), 'left': Array('int32', left.tobytes()),
        'image': Array('int32', image.tobytes()), 'spread': Array('float32', spread.tobytes())}


def unpack(root_image: int, order, left, image, spread, ids: np.ndarray) -> Tree:
    """The tree of `pack`, on the rows of `ids`, sorted. Its splits are numbered in their kept order."""
    n, m = len(order), len(order) - 1
    order, image = np.searchsorted(ids, order), np.searchsorted(ids, image).tolist()
    place = np.empty(n, np.int64)
    place[order] = np.arange(n)
    place, leaf, sizes = place.tolist(), order.tolist(), left.tolist()
    lefts, rights, size, rep, start = (np.empty(m, np.int64) for _ in range(5))
    k = 0
    stack = [(0, n, int(np.searchsorted(ids, root_image)), None, 0)]   # start, size, image, side of its parent, parent
    while stack:
        a, count, shown, side, parent = stack.pop()
        node = leaf[a] if count == 1 else n + k
        if side is not None:
            side[parent] = node
        if count == 1:
            continue
        size[k], rep[k], start[k] = count, shown, a
        cut = sizes[k]
        in_left = place[shown] < a + cut
        stack.append((a + cut, count - cut, image[k] if in_left else shown, rights, k))
        stack.append((a, cut, shown if in_left else image[k], lefts, k))
        k += 1
    return Tree(n, leaf[0] if n == 1 else n, lefts, rights, size, rep, start, spread, order)


# --- Trees

def _numbers(reader, map_id: int, name: str, dtype: str = '<i4') -> np.ndarray:
    return np.frombuffer(reader.map_array(map_id, name), dtype)


def _find(reader, type_id: int, key: str):
    """The newest kept tree of these images, None when there is none that is up to date."""
    return max((m for m in reader.maps().values() if m.kind == KIND and m.type_id == type_id
                and m.info.get('key') == key and not m.out_of_date), key=lambda m: m.id, default=None)


def _load(reader, found, ids: np.ndarray) -> Tree:
    arrays = [_numbers(reader, found.id, name) for name in ('order', 'left', 'image')]
    return unpack(found.info['image'], *arrays, _numbers(reader, found.id, 'spread', '<f4'), ids)


def _vectors_of(reader, type_id: int, content_ids: np.ndarray) -> np.ndarray | None:
    """The vectors of these contents, one row each in their order; None when one has none any more."""
    matrix = reader.matrix(type_id)
    if not len(matrix.ids):
        return None
    ids = np.frombuffer(matrix.ids, np.int64)
    rows = np.searchsorted(ids, content_ids)
    if (rows >= len(ids)).any() or (ids[rows] != content_ids).any():
        return None
    return np.frombuffer(matrix.data, '<f4').reshape(len(ids), -1)[rows]


def _save(project, type_id: int, read_at: int, key: str, tree: Tree, ids: np.ndarray) -> int:
    image, arrays = pack(tree, ids)
    map_id = project.media.add_map(KIND, 'Tree', {'key': key, 'image': image}, arrays, type_id, read_at)
    with project.media.vectors() as reader:
        trees = {m.id: m for m in reader.maps().values() if m.kind == KIND}
    old = sorted(i for i, m in trees.items() if i < map_id and m.type_id == type_id and m.info.get('key') == key)
    others = sorted(set(trees) - set(old))
    for i in old + others[:-MAX_TREES]:
        try:
            project.media.delete_map(i)
        except NotFoundError:   # by another request
            pass
    return map_id


def tree_response(project, type_id: int, content_ids, force: bool = False, report=None) -> tuple[bytes, int | None]:
    """The binary answer and the id of the kept tree, None when there is no tree. `content_ids`: one per slot group
    of the client, duplicates allowed; `leaf_src` of the answer indexes it. `report(key, fraction=, detail=)`
    (`CoreActions.dendro_tree`) is told each step; it raises to cancel."""
    report = report or (lambda key=None, fraction=None, detail=None: None)
    project.media.require_vector_type(type_id)
    report('vectors')
    uniq, first = np.unique(np.asarray(content_ids, np.int64), return_index=True)
    with project.media.vectors() as reader:
        hit = np.isin(uniq, np.array(reader.vector_ids(type_id), np.int64))
        present = uniq[hit]
        missing = len(uniq) - len(present)
        if not len(present):
            return encode_response(STATUS_NO_VECTORS, len(uniq), missing), None
        report('cache')
        key = set_key(present)
        found = None if force else _find(reader, type_id, key)
        if found is not None:
            tree, map_id = _load(reader, found, present), found.id
            report(detail='hit')
        else:
            report('load', 0.0)
            read_at = reader.sequence()
            vectors = _vectors_of(reader, type_id, present)
    if found is None:
        if vectors is None:
            raise ActionError('The vectors changed meanwhile, try again')
        try:
            tree = build_tree(vectors, report=report)
        except ScipyMissing:
            return encode_response(STATUS_NO_SCIPY, len(uniq), missing), None
        report('coords')
        coords = ordered_coords(vectors, tree.order)
        report('save')
        map_id = _save(project, type_id, read_at, key, tree, present)
        _keep(project, map_id, coords)
    return encode_response(STATUS_OK, len(uniq), missing, tree, first[hit].astype(np.int32)), map_id


def _coords_of(project, map_id: int) -> _Coords:
    kept = _last.get(project)
    if kept is not None and kept.map_id == map_id:
        return kept
    with project.media.vectors() as reader:
        found = reader.maps().get(map_id)
        if found is None or found.kind != KIND:
            raise NotFoundError('tree', [map_id])
        order = _numbers(reader, map_id, 'order').astype(np.int64)
        vectors = _vectors_of(reader, found.type_id, order)
    if vectors is None:
        raise ActionError('Some vectors of this tree were removed: build it again')
    return _keep(project, map_id, ordered_coords(vectors, np.arange(len(order))))


def score_response(project, map_id: int, pos_runs, neg_runs) -> bytes:
    """float32 little-endian, one score per position of the tree (`concept_scores`). pos_runs, neg_runs: [start, end)
    runs of positions."""
    coords = _coords_of(project, map_id)
    n = len(coords.values)
    scores = concept_scores(coords.values, range_index(pos_runs, n), range_index(neg_runs, n))
    if scores is None:
        raise ActionError('No example images')
    return (scores * coords.scale).astype('<f4').tobytes()
