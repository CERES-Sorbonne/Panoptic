// The flat plane: every image of a map, one per cell, in tree order along a space-filling curve,
// so each group of the map is one compact patch. "None" is -1.
import { DendroTree, size, start, levelSize } from './dendroTree'
import { DendroMap } from './dendroMap'
import { gilbert } from './gilbert'

export interface FlatPlane {
  roots: number[]; k: number; cols: number; rows: number
  img: Int32Array // cell -> leaf, -1 empty
  grp: Int32Array // cell -> index into map.groups, -1 empty
  at: Int32Array // order position -> cell, -1 outside the plane
  saved?: { cam: [number, number]; sel: [number, number]; p: number }
  // the similar plane (similarOf): images from anywhere in the tree, not this map's groups
  similar?: boolean
}

// an image of the plane drawn big enough to carry an overlay (screen px)
export interface FlatTile { leaf: number; x: number; y: number; size: number }

// aspect = width / height of the view.
export function flatOf(t: DendroTree, mp: DendroMap, aspect: number): FlatPlane {
  const k = levelSize(t, mp.roots)
  const cols = Math.min(k, Math.max(1, Math.round(Math.sqrt(k * aspect))))
  const rows = Math.ceil(k / cols)
  const curve = gilbert(cols, rows)
  const img = new Int32Array(cols * rows).fill(-1)
  const grp = new Int32Array(cols * rows).fill(-1)
  const at = new Int32Array(t.n).fill(-1)
  let i = 0
  mp.groups.forEach((g, gi) => { // the map's groups split the roots in tree order
    const s = start(t, g)
    for (let q = s; q < s + size(t, g); q++, i++) {
      const c = curve[i][1] * cols + curve[i][0]
      img[c] = t.order[q]; grp[c] = gi; at[q] = c
    }
  })
  return { roots: mp.roots, k, cols, rows, img, grp, at }
}

export const inFlat = (f: FlatPlane, x: number, y: number): boolean => x >= 0 && y >= 0 && x < f.cols && y < f.rows
export const flatAt = (f: FlatPlane, x: number, y: number): number => (inFlat(f, x, y) ? f.img[y * f.cols + x] : -1)
export const flatGroup = (f: FlatPlane, x: number, y: number): number => (inFlat(f, x, y) ? f.grp[y * f.cols + x] : -1)

// default number of images on the similar plane (the query included)
export const SIMILAR_COUNT = 200

// The similar plane: images ranked by similarity (best first) on a square spiral out from the
// centre cell, so the query sits in the middle and likeness fades with the distance. One group.
export function similarOf(t: DendroTree, ranked: number[], aspect: number): FlatPlane {
  const k = ranked.length
  // a rectangle near the view's aspect, odd sides so there is a centre cell, big enough for k
  let cols = Math.max(1, Math.round(Math.sqrt(k * aspect))) | 1
  let rows = Math.max(1, Math.ceil(k / cols)) | 1
  const img = new Int32Array(cols * rows).fill(-1)
  const grp = new Int32Array(cols * rows).fill(-1)
  const at = new Int32Array(t.n).fill(-1)
  const cx = (cols - 1) / 2, cy = (rows - 1) / 2
  // every cell, nearest the centre first (Chebyshev rings scaled to the aspect, then angle)
  const ax = cols / rows
  const cells: number[] = []
  for (let c = 0; c < cols * rows; c++) cells.push(c)
  const key = (c: number) => {
    const dx = (c % cols) - cx, dy = Math.floor(c / cols) - cy
    return [Math.max(Math.abs(dx) / ax, Math.abs(dy)), Math.atan2(dy, dx)]
  }
  const keys = cells.map(key)
  cells.sort((a, b) => keys[a][0] - keys[b][0] || keys[a][1] - keys[b][1])
  ranked.forEach((leaf, i) => {
    const c = cells[i]
    img[c] = leaf; grp[c] = 0; at[t.posOf[leaf]] = c
  })
  return { roots: [], k, cols, rows, img, grp, at, similar: true }
}
