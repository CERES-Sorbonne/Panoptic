// Nested cluster boxes: the screen is cut like the tree, one box per split holding its two halves
// side by side (cut across the longer side, in proportion to how many groups each half holds).
// Only the splits above the `count` biggest clusters of the map get a frame and an image count;
// the groups on screen are drawn as cells inside the innermost boxes.
import { DendroTree, size, start, holds } from './dendroTree'
import { cut, SplitKey } from './dendroMap'

export interface Rect { left: number; top: number; width: number; height: number }
export interface Box extends Rect { node: number; size: number; label: boolean }
export interface BoxLayout {
  boxes: Box[]          // outer boxes first
  cells: Map<number, Rect> // screen cell index -> place (cells not in the map are left out)
}

type Node = { g: number; k: number } | { v: number; kids: [Node, Node]; k: number }

const PAD = 4, HEAD = 15, MARGIN = 4

// cells: the screen cells (index, group shown; -1 none). roots: the map's roots. groups: the map's groups.
export function boxLayout(
  t: DendroTree, roots: number[], groups: number[], cells: { i: number; node: number }[],
  width: number, height: number, gap: number, count: number, split: SplitKey,
): BoxLayout {
  const at = new Map<number, number>() // group -> screen cell (first copy only)
  for (const c of cells) if (c.node >= 0 && !at.has(c.node)) at.set(c.node, c.i)
  const inMap = new Set(groups)
  // the tree under the roots, cut down to the groups on screen; a split with one half off screen passes through
  const build = (v: number): Node | null => {
    if (inMap.has(v) || v < t.n) return at.has(v) ? { g: v, k: 1 } : null
    const a = build(t.L[v - t.n]), b = build(t.R[v - t.n])
    if (!a || !b) return a || b
    return { v, kids: [a, b], k: a.k + b.k }
  }
  const tops = roots.map(build).filter((x): x is Node => !!x)
  // the framed splits: every split from the roots down to each of the `count` biggest clusters
  const boxed = new Set<number>()
  for (const c of cut(t, roots, count, split)) for (const r of roots) {
    let v = r
    while (v >= t.n && holds(t, v, start(t, c))) {
      boxed.add(v)
      if (v === c) break
      v = holds(t, t.L[v - t.n], start(t, c)) ? t.L[v - t.n] : t.R[v - t.n]
    }
  }
  const out: BoxLayout = { boxes: [], cells: new Map() }
  if (!tops.length) return out
  const root = tops.reduce((a, b) => ({ v: -1, kids: [a, b], k: a.k + b.k }))
  const g2 = gap / 2
  const place = (nd: Node, x: number, y: number, w: number, h: number): void => {
    if ('g' in nd) {
      out.cells.set(at.get(nd.g)!, { left: x + g2, top: y + g2, width: Math.max(1, w - gap), height: Math.max(1, h - gap) })
      return
    }
    if (boxed.has(nd.v)) {
      const label = w > 90 && h > 40
      out.boxes.push({ left: x, top: y, width: w, height: h, node: nd.v, size: size(t, nd.v), label })
      x += PAD; w -= 2 * PAD; h -= PAD + (label ? HEAD : PAD); y += label ? HEAD : PAD
    }
    const [a, b] = nd.kids, f = a.k / nd.k
    if (w >= h) { const c = Math.round(w * f); place(a, x, y, c, h); place(b, x + c, y, w - c, h) }
    else { const c = Math.round(h * f); place(a, x, y, w, c); place(b, x, y + c, w, h - c) }
  }
  place(root, MARGIN, MARGIN, width - 2 * MARGIN, height - 2 * MARGIN)
  return out
}

// The innermost box under a point, never one of the map's own roots (opening it would open this
// same map); -1 for none.
export function boxAt(l: BoxLayout, roots: number[], x: number, y: number): number {
  for (let i = l.boxes.length - 1; i >= 0; i--) {
    const b = l.boxes[i]
    if (!roots.includes(b.node) && x >= b.left && x < b.left + b.width && y >= b.top && y < b.top + b.height) return i
  }
  return -1
}

// The screen cell whose place, gap included, holds a point; -1 for none.
export function boxCellAt(l: BoxLayout, gap: number, x: number, y: number): number {
  const g2 = gap / 2
  for (const [i, r] of l.cells)
    if (x >= r.left - g2 && x < r.left + r.width + g2 && y >= r.top - g2 && y < r.top + r.height + g2) return i
  return -1
}
