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
}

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
