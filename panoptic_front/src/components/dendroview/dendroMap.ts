// A map: some groups of the tree (its roots) cut into about `groups` subgroups, laid out in tree
// order along a space-filling curve, so groups close in the tree sit close on the map.
// With a concept score the groups are ranked by score instead (see arrangeByScore).
// "No group" is -1 (leaf 0 is a valid group).
import { DendroTree, size, start, holds } from './dendroTree'
import { gilbert } from './gilbert'
import { arrangeByScore } from './dendroConcept'

export type SplitKey = 'largest' | 'spread'
// fixed: one group per screen cell (a full map has MW x MH groups and wraps at its edges).
// Otherwise a map has `groups` groups and plain edges. aspect = width / height of the view.
// score: arrange by concept score (such a map never wraps: its left and right sides mean something).
export interface MapOpts {
  fixed: boolean; MW: number; MH: number; groups: number; split: SplitKey; aspect: number
  score: ((v: number) => number) | null
}
export interface DendroMap {
  roots: number[]; groups: number[]; cols: number; rows: number
  grid: Int32Array // cols*rows, index y*cols+x, -1 empty
  cellOf: Map<number, [number, number]>; wrap: boolean
}

export const mod = (a: number, b: number): number => ((a % b) + b) % b

// Split the group with the biggest key in two until there are `count` groups (leaves never split).
export function cut(t: DendroTree, roots: number[], count: number, split: SplitKey): number[] {
  const key = split === 'spread' ? (u: number) => t.SSE[u - t.n] : (u: number) => size(t, u)
  const pool = roots.slice()
  while (pool.length < count) {
    let best = -1, bk = -Infinity
    for (let i = 0; i < pool.length; i++) {
      const u = pool[i]
      if (u >= t.n && key(u) > bk) { bk = key(u); best = i }
    }
    if (best < 0) break
    const u = pool[best]
    pool[best] = t.L[u - t.n]
    pool.push(t.R[u - t.n])
  }
  return pool.sort((a, b) => start(t, a) - start(t, b))
}

// A map close to the view's shape; the tail of the last row stays empty.
export function dims(count: number, o: MapOpts): [number, number] {
  if (o.fixed) { // a small map must fit on the screen: at most MW columns and MH rows
    const c = Math.max(Math.ceil(count / o.MH), Math.min(count, o.MW, Math.round(Math.sqrt(count * o.MW / o.MH))))
    return [c, Math.ceil(count / c)]
  }
  const c = Math.min(count, Math.max(1, Math.round(Math.sqrt(count * o.aspect))))
  return [c, Math.ceil(count / c)]
}

export function buildMap(t: DendroTree, roots: number[], o: MapOpts): DendroMap {
  const groups = cut(t, roots, o.fixed ? o.MW * o.MH : o.groups, o.split)
  const full = o.fixed && groups.length === o.MW * o.MH
  const wrap = full && !o.score
  const [cols, rows] = full ? [o.MW, o.MH] : dims(groups.length, o)
  let grid: Int32Array
  if (o.score) grid = arrangeByScore(groups, o.score, cols, rows)
  else {
    const curve = gilbert(cols, rows)
    grid = new Int32Array(cols * rows).fill(-1)
    groups.forEach((g, i) => { const [x, y] = curve[i]; grid[y * cols + x] = g })
  }
  const cellOf = new Map<number, [number, number]>()
  grid.forEach((g, k) => { if (g >= 0) cellOf.set(g, [k % cols, Math.floor(k / cols)]) })
  return { roots, groups, cols, rows, grid, cellOf, wrap }
}

// The group at cell (x, y); wraps when the map does. -1 for none.
export function mapGroupAt(mp: DendroMap, x: number, y: number): number {
  if (mp.wrap) { x = mod(x, mp.cols); y = mod(y, mp.rows) }
  if (x < 0 || y < 0 || x >= mp.cols || y >= mp.rows) return -1
  return mp.grid[y * mp.cols + x]
}

// The cell of the group holding position p of the order.
export function cellHolding(t: DendroTree, mp: DendroMap, p: number): [number, number] {
  for (const g of mp.groups) if (holds(t, g, p)) return mp.cellOf.get(g)!.slice() as [number, number]
  return [0, 0]
}

// Maps by roots, until the map settings change (then call clear()).
export class MapCache {
  private maps = new Map<string, DendroMap>()
  constructor(private t: DendroTree, private opts: () => MapOpts) {}
  get(roots: number[]): DendroMap {
    const key = roots.join(',')
    let mp = this.maps.get(key)
    if (!mp) { mp = buildMap(this.t, roots, this.opts()); this.maps.set(key, mp) }
    return mp
  }
  clear(): void { this.maps.clear() }
}

// RGB 0..255 for a node: hue = 300 * start / n, saturation 55%, lightness 55%.
export function nodeColor(t: DendroTree, v: number): [number, number, number] {
  const h = (300 * start(t, v)) / Math.max(1, t.n), s = 0.55, l = 0.55
  const a = s * Math.min(l, 1 - l)
  const f = (k: number) => {
    const q = (k + h / 30) % 12
    return Math.round(255 * (l - a * Math.max(-1, Math.min(q - 3, 9 - q, 1))))
  }
  return [f(0), f(8), f(4)]
}
