// Navigation state of the dendro view, without DOM: which map is open (path), where the view is
// (cam), the highlight (sel), the flat plane, and every move between them.
// "No group" is -1 (leaf 0 is a valid group). Every move returns true when the view changed.
import { DendroTree, size, rep, start, holds, levelSize, levelRep } from './dendroTree'
import { Screen, computeScreen, fitScreen } from './dendroScreen'
import { DendroMap, MapCache, MapOpts, SplitKey, dims, mapGroupAt, cellHolding, mod } from './dendroMap'
import { FlatPlane, flatOf, flatAt, flatGroup, similarOf } from './dendroFlat'

// 'images': exactly `groups` images/groups per map, resized to fill the view (at least 2).
export type FillMode = 'screen' | 'images' | 'groups'
export interface NavPrefs { cellSize: number; gap: number; fill: FillMode; groups: number; split: SplitKey }
export interface NavBox { width: number; height: number }
// picked(v): how many images of node v are selected
export interface NavSelection { picked(v: number): number; clear(): void }
export interface CellView {
  i: number; node: number /* -1 off */; leaf: number /* image shown, -1 */; group: boolean
  center: boolean; size: number; picked: number; edges: string /* flat: ' l r t b' subset */
}
export interface HudInfo { level: number; flat: boolean; flatCount: number; similar: boolean; groupSize: number | null; groups: number; cols: number; rows: number; x: number; y: number }
export interface CrumbInfo { level: number; leaf: number; size: number; roots: number; here: boolean }

type Saved = { cam: [number, number]; sel: [number, number] }
const same = (a: [number, number], x: number, y: number) => a[0] === x && a[1] === y

export class DendroNav {
  // the roots of each level, from the top down to the current map
  path: number[][]
  // the map cell (or flat cell) at the screen centre
  cam: [number, number] = [0, 0]
  // the highlight as an offset from the screen centre (always 0, 0 when the view pans)
  sel: [number, number] = [0, 0]
  flat: FlatPlane | null = null
  screen: Screen
  lastZoom: 'in' | 'out' | null = null
  // saved[i]: cam and sel of map i when we went deeper from it
  private saved: Saved[] = []
  private maps: MapCache
  // concept score of a node; null: tree layout
  private score: ((v: number) => number) | null = null

  constructor(readonly tree: DendroTree, private prefs: NavPrefs, private box: NavBox, private selection: NavSelection) {
    this.path = [[tree.root]]
    this.maps = new MapCache(tree, () => this.mapOpts())
    this.screen = this.computeScreen()
    this.openAt(tree.posOf[rep(tree, tree.root)])
  }

  private imageTarget(): number {
    return Math.max(2, Math.floor(Number(this.prefs.groups) || 2))
  }
  private mapOpts(): MapOpts {
    return {
      fixed: this.prefs.fill === 'screen', MW: this.screen.MW, MH: this.screen.MH,
      groups: this.prefs.fill === 'images' ? this.imageTarget() : this.prefs.groups,
      split: this.prefs.split, aspect: this.box.width / this.box.height,
      score: this.score,
    }
  }
  // groups actually cut from the current level's roots: never more than the images there
  private imageCount(): number {
    const want = this.imageTarget(), roots = this.top()
    return Math.min(levelSize(this.tree, roots), Math.max(roots.length, want))
  }
  private computeScreen(): Screen {
    const w = this.box.width, h = this.box.height, gap = this.prefs.gap
    if (this.flat) return computeScreen(w, h, this.prefs.cellSize, gap, false)
    if (this.prefs.fill === 'images') {
      const n = this.imageCount()
      const aspect = w > 0 && h > 0 ? w / h : 1
      const [cols, rows] = dims(n, { fixed: false, MW: 0, MH: 0, groups: n, split: this.prefs.split, aspect, score: null })
      return fitScreen(w, h, cols, rows, gap)
    }
    return computeScreen(w, h, this.prefs.cellSize, gap, this.fixed())
  }
  private setupView(): void { this.screen = this.computeScreen() }

  // one group per screen cell: no panning, the keys move the highlight
  fixed(): boolean { return this.prefs.fill !== 'groups' }
  mouseMode(): boolean { return this.fixed() && !this.flat }
  private top(): number[] { return this.path[this.path.length - 1] }
  here(): DendroMap { return this.maps.get(this.top()) }
  groupAt(x: number, y: number): number { return mapGroupAt(this.here(), x, y) }
  hiGroup(): number { return this.groupAt(this.cam[0] + this.sel[0], this.cam[1] + this.sel[1]) }

  // ---------- moves ----------
  moveTo(x: number, y: number): boolean {
    const mp = this.here()
    if (mp.wrap) { x = mod(x, mp.cols); y = mod(y, mp.rows) }
    else { x = Math.max(0, Math.min(mp.cols - 1, x)); y = Math.max(0, Math.min(mp.rows - 1, y)) }
    if (this.groupAt(x, y) < 0) return false // the empty tail of the last row
    if (same(this.cam, x, y)) return false
    this.cam = [x, y]
    return true
  }
  // move the highlight on a screen that does not pan
  select(x: number, y: number): boolean {
    const { hx, hy, W, H } = this.screen
    x = Math.max(-hx, Math.min(W - 1 - hx, x)); y = Math.max(-hy, Math.min(H - 1 - hy, y))
    if (this.groupAt(this.cam[0] + x, this.cam[1] + y) < 0) return false
    if (same(this.sel, x, y)) return false
    this.sel = [x, y]
    return true
  }
  pan(dx: number, dy: number): boolean {
    if (this.flat) return this.flatMove(this.cam[0] + dx, this.cam[1] + dy)
    if (this.fixed()) return this.select(this.sel[0] + dx, this.sel[1] + dy)
    return this.moveTo(this.cam[0] + dx, this.cam[1] + dy)
  }
  flatMove(x: number, y: number): boolean {
    const f = this.flat
    if (!f) return false
    x = Math.max(0, Math.min(f.cols - 1, x)); y = Math.max(0, Math.min(f.rows - 1, y))
    if (flatAt(f, x, y) < 0 || same(this.cam, x, y)) return false
    this.cam = [x, y]
    return true
  }

  // the pointer over screen cell (sx, sy) moves the highlight (mouse mode only)
  hover(sx: number, sy: number): boolean {
    if (!this.mouseMode()) return false
    if (same(this.sel, sx, sy) || this.groupAt(this.cam[0] + sx, this.cam[1] + sy) < 0) return false
    this.sel = [sx, sy]
    return true
  }
  // a click on screen cell (sx, sy) outside mouse mode
  clickCell(sx: number, sy: number): boolean {
    if (this.mouseMode()) return false
    if (this.flat) return sx || sy ? this.flatMove(this.cam[0] + sx, this.cam[1] + sy) : this.leaveFlat(true)
    if (same(this.sel, sx, sy)) return this.deeper()
    if (this.fixed()) return this.select(sx, sy)
    return this.moveTo(this.cam[0] + sx, this.cam[1] + sy)
  }

  // ---------- flat plane ----------
  // flatten the current map into all its images, centred on the highlighted image
  toggleFlat(): boolean {
    if (this.flat) return this.leaveFlat(false)
    const t = this.tree, g = this.hiGroup()
    const p = g < 0 ? start(t, this.top()[0]) : t.posOf[rep(t, g)]
    const f = flatOf(t, this.here(), this.box.width / this.box.height)
    f.saved = { cam: [this.cam[0], this.cam[1]], sel: [this.sel[0], this.sel[1]], p }
    this.flat = f
    this.setupView()
    const c = f.at[p]
    this.cam = [c % f.cols, Math.floor(c / f.cols)]
    this.sel = [0, 0]
    this.lastZoom = 'out'
    return true
  }
  // show the images most like one (ranked best first, the query first) around the screen centre;
  // leaving it comes back to where the view was before
  showSimilar(ranked: number[]): boolean {
    if (!ranked.length) return false
    const t = this.tree, prev = this.flat
    let saved: FlatPlane['saved']
    if (prev) saved = prev.saved
    else {
      const g = this.hiGroup()
      saved = { cam: [this.cam[0], this.cam[1]], sel: [this.sel[0], this.sel[1]], p: g < 0 ? start(t, this.top()[0]) : t.posOf[rep(t, g)] }
    }
    const f = similarOf(t, ranked, this.box.width / this.box.height)
    f.saved = saved
    this.flat = f
    this.setupView()
    const c = f.at[t.posOf[ranked[0]]]
    this.cam = [c % f.cols, Math.floor(c / f.cols)]
    this.sel = [0, 0]
    this.lastZoom = 'out'
    return true
  }
  // the image under the highlight (the centre image on a flat plane), -1 none
  hiLeaf(): number {
    if (this.flat) return flatAt(this.flat, this.cam[0], this.cam[1])
    const g = this.hiGroup()
    return g < 0 ? -1 : rep(this.tree, g)
  }
  // order position p is inside the current map
  private inMap(p: number): boolean { return this.top().some(v => holds(this.tree, v, p)) }

  // back to the map, the group holding the centre image highlighted; open: go into that group
  leaveFlat(open: boolean): boolean {
    const f = this.flat
    if (!f) return false
    const s = f.saved!, id = flatAt(f, this.cam[0], this.cam[1])
    const p = id < 0 || !this.inMap(this.tree.posOf[id]) ? s.p : this.tree.posOf[id]
    this.flat = null
    this.setupView()
    if (p === s.p) { this.cam = s.cam; this.sel = s.sel } else this.openAt(p)
    if (open && !f.similar && this.deeper(p)) return true
    this.lastZoom = 'in'
    return true
  }

  // ---------- levels ----------
  // show the current map with the group holding order position p highlighted, centred if it can be
  private openAt(p: number): void {
    const mp = this.here(), c = cellHolding(this.tree, mp, p)
    if (!this.fixed() || mp.wrap) { this.cam = c; this.sel = [0, 0]; return }
    // a map smaller than the screen: shown whole and centred, the highlight on the group
    this.cam = [Math.floor((mp.cols - 1) / 2), Math.floor((mp.rows - 1) / 2)]
    this.sel = [c[0] - this.cam[0], c[1] - this.cam[1]]
  }
  // what going deeper opens: the fully picked groups, or the highlighted group when none is,
  // and the image position to centre on
  nextLevel(): { roots: number[]; p: number } | null {
    const t = this.tree, mp = this.here(), g = this.hiGroup()
    const picks = mp.groups.filter(u => this.selection.picked(u) === size(t, u))
    let roots: number[], p: number
    if (picks.length) {
      roots = picks
      p = g >= 0 && picks.includes(g) ? t.posOf[rep(t, g)] : t.posOf[levelRep(t, picks)]
    } else {
      if (g < t.n) return null // none, or a single image
      roots = [g]; p = t.posOf[rep(t, g)]
    }
    // nothing left to split: the new map would be this one
    const nm = this.maps.get(roots)
    if (nm.groups.length === mp.groups.length && nm.groups.every((u, i) => u === mp.groups[i])) return null
    return { roots, p }
  }
  // open the next level, centred on the subgroup holding image position p when it is inside it
  deeper(p?: number): boolean {
    const nx = this.nextLevel()
    if (!nx) return false
    this.saved[this.path.length - 1] = { cam: [this.cam[0], this.cam[1]], sel: [this.sel[0], this.sel[1]] }
    this.path.push(nx.roots)
    this.setupView()
    this.selection.clear()
    this.openAt(typeof p === 'number' && nx.roots.some(v => holds(this.tree, v, p)) ? p : nx.p)
    this.lastZoom = 'in'
    return true
  }
  // open node v (a cluster box) as the next map, centred on the highlighted image when v holds it
  openNode(v: number): boolean {
    if (this.flat || v < this.tree.n) return false
    const t = this.tree, g = this.hiGroup()
    this.saved[this.path.length - 1] = { cam: [this.cam[0], this.cam[1]], sel: [this.sel[0], this.sel[1]] }
    this.path.push([v])
    this.setupView()
    this.selection.clear()
    this.openAt(g >= 0 && holds(t, v, start(t, g)) ? t.posOf[rep(t, g)] : t.posOf[rep(t, v)])
    this.lastZoom = 'in'
    return true
  }
  // the roots of the current map
  roots(): number[] { return this.top() }
  splitKey(): SplitKey { return this.prefs.split }
  // back to map `level` (0 = top), as it was when we left it
  goTo(level: number): boolean {
    if (level < 0 || level >= this.path.length - 1) return false
    if (this.flat) this.flat = null
    const from = this.path[level + 1], s = this.saved[level]
    this.path = this.path.slice(0, level + 1)
    this.saved.length = level
    this.setupView()
    this.selection.clear()
    if (s) { this.cam = s.cam; this.sel = s.sel } else this.openAt(start(this.tree, from[0]))
    this.lastZoom = 'out'
    return true
  }
  back(): boolean { return this.goTo(this.path.length - 2) }

  // ---------- settings ----------
  setPrefs(p: NavPrefs): void { this.prefs = { ...p }; this.relayout() }
  setBox(b: NavBox): void { this.box = { width: b.width, height: b.height }; this.relayout() }
  // arrange the maps by concept score (null: back to tree order), keeping the level and the highlight
  setScore(score: ((v: number) => number) | null): void {
    if (score === this.score) return
    this.score = score
    this.relayout()
  }
  // the groups of the current map
  mapGroups(): number[] { return this.here().groups }
  // rebuild the screen and the maps, keeping the highlighted image highlighted (leaves the flat plane)
  private relayout(): void {
    const t = this.tree
    let p: number
    if (this.flat) {
      const id = flatAt(this.flat, this.cam[0], this.cam[1])
      p = id < 0 || !this.inMap(t.posOf[id]) ? this.flat.saved!.p : t.posOf[id]
      this.flat = null
    } else {
      const g = this.hiGroup()
      p = g < 0 ? start(t, this.top()[0]) : t.posOf[rep(t, g)]
    }
    this.maps.clear()
    this.saved = []
    this.setupView()
    this.openAt(p)
  }

  // ---------- what to draw ----------
  cells(): CellView[] {
    const t = this.tree, { W, H, hx, hy } = this.screen, f = this.flat, out: CellView[] = []
    for (let i = 0; i < W * H; i++) {
      const sx = (i % W) - hx, sy = Math.floor(i / W) - hy
      const x = this.cam[0] + sx, y = this.cam[1] + sy
      if (f) {
        const id = flatAt(f, x, y)
        const center = i === (W * H - 1) / 2
        if (id < 0) { out.push({ i, node: -1, leaf: -1, group: false, center, size: 0, picked: 0, edges: '' }); continue }
        // lines on the sides where the next cell belongs to another group of the map
        const g = flatGroup(f, x, y)
        const side = (dx: number, dy: number, c: string) => (flatGroup(f, x + dx, y + dy) !== g ? c : '')
        const edges = side(-1, 0, ' l') + side(1, 0, ' r') + side(0, -1, ' t') + side(0, 1, ' b')
        out.push({ i, node: id, leaf: id, group: false, center, size: 1, picked: this.selection.picked(id), edges })
      } else {
        const g = this.groupAt(x, y), center = same(this.sel, sx, sy)
        if (g < 0) { out.push({ i, node: -1, leaf: -1, group: false, center, size: 0, picked: 0, edges: '' }); continue }
        out.push({ i, node: g, leaf: rep(t, g), group: g >= t.n, center, size: size(t, g), picked: this.selection.picked(g), edges: '' })
      }
    }
    return out
  }

  hud(): HudInfo {
    const t = this.tree, mp = this.here(), level = this.path.length - 1
    if (this.flat) {
      const f = this.flat, gi = flatGroup(f, this.cam[0], this.cam[1])
      return {
        level, flat: true, flatCount: f.k, similar: !!f.similar, groupSize: gi < 0 || f.similar ? null : size(t, mp.groups[gi]),
        groups: mp.groups.length, cols: f.cols, rows: f.rows, x: this.cam[0], y: this.cam[1],
      }
    }
    const g = this.hiGroup()
    return {
      level, flat: false, flatCount: 0, similar: false, groupSize: g < 0 ? null : size(t, g),
      groups: mp.groups.length, cols: mp.cols, rows: mp.rows,
      x: mod(this.cam[0] + this.sel[0], mp.cols), y: mod(this.cam[1] + this.sel[1], mp.rows),
    }
  }

  crumbs(): CrumbInfo[] {
    const t = this.tree, last = this.path.length - 1
    return this.path.map((v, i) => ({ level: i, leaf: levelRep(t, v), size: levelSize(t, v), roots: v.length, here: i === last }))
  }

  // the groups in the screen rectangle between cells a and b (centre offsets, inclusive)
  groupsInScreenRect(a: [number, number], b: [number, number]): number[] {
    const groups: number[] = []
    for (let y = Math.min(a[1], b[1]); y <= Math.max(a[1], b[1]); y++)
      for (let x = Math.min(a[0], b[0]); x <= Math.max(a[0], b[0]); x++) {
        const g = this.groupAt(this.cam[0] + x, this.cam[1] + y)
        if (g >= 0) groups.push(g)
      }
    return groups
  }

  // the images the next move may show: the cells around the screen, and the next map near its centre
  preloadLeaves(): number[] {
    const t = this.tree, { W, H, hx, hy } = this.screen, out: number[] = []
    const x1 = W - 1 - hx, y1 = H - 1 - hy
    if (this.flat) {
      for (let y = -hy - 2; y <= y1 + 2; y++) for (let x = -hx - 2; x <= x1 + 2; x++) {
        const id = flatAt(this.flat, this.cam[0] + x, this.cam[1] + y)
        if (id >= 0) out.push(id)
      }
      return out
    }
    for (let y = -hy - 2; y <= y1 + 2; y++) for (let x = -hx - 2; x <= x1 + 2; x++) {
      const g = this.groupAt(this.cam[0] + x, this.cam[1] + y)
      if (g >= 0) out.push(rep(t, g))
    }
    const nx = this.nextLevel()
    if (nx) {
      const mp = this.maps.get(nx.roots), c = cellHolding(t, mp, nx.p)
      for (let k = 0; k < mp.grid.length; k++) {
        const u = mp.grid[k]
        if (u < 0) continue
        const x = k % mp.cols, y = Math.floor(k / mp.cols), dx = x - c[0], dy = y - c[1]
        if (dx >= -hx - 1 && dx <= x1 + 1 && dy >= -hy - 1 && dy <= y1 + 1) out.push(rep(t, u))
      }
    }
    return out
  }
}
