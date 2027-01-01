import { test } from 'node:test'
import assert from 'node:assert/strict'
import { synthTree, rep, start, size, holds, DendroTree } from '../../../src/components/dendroview/dendroTree'
import { DendroNav, NavPrefs } from '../../../src/components/dendroview/dendroNav'

// a selection over order positions, with prefix sums, counting clear() calls
function spy(t: DendroTree) {
  const chosen = new Uint8Array(t.n)
  const prefix = new Int32Array(t.n + 1)
  const recount = () => { for (let i = 0; i < t.n; i++) prefix[i + 1] = prefix[i] + chosen[i] }
  const s = {
    clears: 0,
    picked: (v: number) => prefix[start(t, v) + size(t, v)] - prefix[start(t, v)],
    clear: () => { s.clears++; chosen.fill(0); recount() },
    pick: (groups: number[]) => { for (const g of groups) chosen.fill(1, start(t, g), start(t, g) + size(t, g)); recount() },
  }
  return s
}

const tree = synthTree(5000)
const box = { width: 1500, height: 900 }
const prefs = (p: Partial<NavPrefs> = {}): NavPrefs => ({ cellSize: 150, gap: 8, fill: 'screen', groups: 80, split: 'largest', ...p })
const make = (p: Partial<NavPrefs> = {}) => { const sel = spy(tree); return { nav: new DendroNav(tree, prefs(p), box, sel), sel } }
const hiLeaf = (nav: DendroNav) => rep(tree, nav.hiGroup())

test('initial map wraps with MW x MH groups', () => {
  const { nav } = make()
  const mp = nav.here()
  assert.ok(mp.wrap)
  assert.equal(mp.groups.length, nav.screen.MW * nav.screen.MH)
  assert.deepEqual(nav.path, [[tree.root]])
  assert.ok(holds(tree, nav.hiGroup(), tree.posOf[rep(tree, tree.root)]))
})

test('deeper pushes a level, clears, highlight holds the old rep', () => {
  const { nav, sel } = make()
  assert.ok(nav.select(1, 1))
  const g = nav.hiGroup(), leaf = rep(tree, g)
  assert.ok(nav.deeper())
  assert.equal(nav.path.length, 2)
  assert.deepEqual(nav.path[1], [g])
  assert.equal(sel.clears, 1)
  assert.equal(nav.lastZoom, 'in')
  assert.ok(holds(tree, nav.hiGroup(), tree.posOf[leaf]))
})

test('back restores cam and sel', () => {
  const { nav, sel } = make()
  nav.select(-2, 1)
  const cam = nav.cam.slice(), s = nav.sel.slice()
  assert.ok(nav.deeper())
  nav.pan(1, 0)
  assert.ok(nav.back())
  assert.deepEqual(nav.cam, cam)
  assert.deepEqual(nav.sel, s)
  assert.equal(nav.path.length, 1)
  assert.equal(sel.clears, 2)
  assert.equal(nav.lastZoom, 'out')
  assert.equal(nav.back(), false)
})

test('nextLevel roots are the picked groups', () => {
  const { nav, sel } = make()
  const groups = nav.here().groups.filter(g => g >= tree.n)
  const two = [groups[3], groups[10]]
  sel.pick(two)
  assert.deepEqual(nav.nextLevel()!.roots, two)
  assert.ok(nav.deeper())
  assert.deepEqual(nav.path[1], two)
})

test('deeper returns false when nothing is left to split', () => {
  const { nav } = make()
  let guard = 0
  while (nav.deeper()) assert.ok(++guard < 100)
  assert.equal(nav.nextLevel(), null)
  assert.equal(nav.deeper(), false)
  // every group here is an image, or the map would be the same
  assert.ok(nav.path.length > 1)
})

test('toggleFlat / leaveFlat(false) round trip', () => {
  const { nav } = make()
  nav.select(2, -1)
  const cam = nav.cam.slice(), s = nav.sel.slice(), scr = nav.screen, path = nav.path.slice()
  assert.ok(nav.toggleFlat())
  assert.ok(nav.flat)
  assert.equal(nav.mouseMode(), false)
  const centre = nav.cells().find(c => c.center)!
  assert.equal(centre.leaf, hiLeafOf(nav, cam, s))
  assert.ok(nav.leaveFlat(false))
  assert.equal(nav.flat, null)
  assert.deepEqual(nav.cam, cam)
  assert.deepEqual(nav.sel, s)
  assert.deepEqual(nav.screen, scr)
  assert.deepEqual(nav.path, path)
})
function hiLeafOf(nav: DendroNav, cam: number[], s: number[]) {
  const mp = nav.here(), W = mp.cols, H = mp.rows
  const x = ((cam[0] + s[0]) % W + W) % W, y = ((cam[1] + s[1]) % H + H) % H
  return rep(tree, mp.grid[y * W + x])
}

test('setBox keeps the rep under the highlight', () => {
  for (const fill of ['screen', 'groups'] as const) {
    const { nav } = make({ fill })
    nav.pan(1, 1)
    const leaf = hiLeaf(nav)
    nav.setBox({ width: 900, height: 700 })
    assert.ok(holds(tree, nav.hiGroup(), tree.posOf[leaf]))
    nav.setPrefs(prefs({ fill, cellSize: 100, groups: 30 }))
    assert.ok(holds(tree, nav.hiGroup(), tree.posOf[leaf]))
  }
})

test('cells: W*H with one center, map and flat', () => {
  const { nav, sel } = make()
  sel.pick([nav.hiGroup()])
  let cells = nav.cells()
  assert.equal(cells.length, nav.screen.W * nav.screen.H)
  assert.equal(cells.filter(c => c.center).length, 1)
  const c = cells.find(c => c.center)!
  assert.equal(c.node, nav.hiGroup())
  assert.equal(c.picked, c.size)
  nav.toggleFlat()
  cells = nav.cells()
  assert.equal(cells.length, nav.screen.W * nav.screen.H)
  assert.equal(cells.filter(c => c.center).length, 1)
  assert.ok(cells.some(c => c.node === -1 || c.edges !== ''))
  for (const c of cells) if (c.node >= 0) assert.equal(c.node, c.leaf)
})

test("'images' mode shows only X images, resized to the box", () => {
  for (const [count, width, height] of [[2, 1500, 900], [15, 1500, 900], [7, 900, 1200], [30, 1400, 500]]) {
    const sel = spy(tree)
    const nav = new DendroNav(tree, prefs({ fill: 'images', groups: count }), { width, height }, sel)
    const mp = nav.here()
    assert.equal(mp.groups.length, count)
    assert.ok(nav.fixed() && nav.mouseMode())
    assert.equal(nav.screen.W, mp.cols)
    assert.equal(nav.screen.H, mp.rows)
    assert.equal(nav.screen.offX, 0)
    assert.equal(nav.screen.offY, 0)
    assert.ok(Math.abs(nav.screen.cw * mp.cols - width) < 1e-9)
    assert.ok(Math.abs(nav.screen.ch * mp.rows - height) < 1e-9)
    const cells = nav.cells()
    assert.equal(cells.length, nav.screen.W * nav.screen.H)
    const shown = new Set(cells.filter(c => c.node >= 0).map(c => c.node))
    assert.equal(shown.size, count)
    // every group of the map is on screen and can be highlighted
    for (const [x, y] of mp.cellOf.values()) {
      nav.select(x - nav.cam[0], y - nav.cam[1])
      assert.equal(nav.hiGroup(), nav.groupAt(x, y))
    }
    assert.ok(nav.preloadLeaves().length >= count)
    nav.setBox({ width: height, height: width })
    assert.equal(nav.screen.W, nav.here().cols)
    assert.equal(nav.screen.H, nav.here().rows)
  }
})

test("'images' mode clamps to at least 2 and to the level's images", () => {
  const one = new DendroNav(tree, prefs({ fill: 'images', groups: 1 }), box, spy(tree))
  assert.equal(one.here().groups.length, 2)
  const small = synthTree(5, 2)
  const nav = new DendroNav(small, prefs({ fill: 'images', groups: 40 }), box, spy(small))
  assert.equal(nav.here().groups.length, 5)
  assert.equal(nav.screen.W, nav.here().cols)
  assert.equal(nav.screen.H, nav.here().rows)
})

test("'images' mode keeps fitting after going deeper", () => {
  const { nav } = make({ fill: 'images', groups: 12 })
  assert.ok(nav.deeper())
  assert.equal(nav.screen.W, nav.here().cols)
  assert.equal(nav.screen.H, nav.here().rows)
  assert.equal(new Set(nav.cells().filter(c => c.node >= 0).map(c => c.node)).size, nav.here().groups.length)
  assert.ok(nav.back())
  assert.equal(nav.screen.W, nav.here().cols)
  assert.equal(nav.screen.H, nav.here().rows)
})

test("'groups' mode: pan clamps", () => {
  const { nav } = make({ fill: 'groups' })
  const mp = nav.here()
  assert.equal(mp.wrap, false)
  let guard = 0
  while (nav.pan(-1, 0)) assert.ok(++guard < 1000)
  while (nav.pan(0, -1)) assert.ok(++guard < 1000)
  assert.deepEqual(nav.cam, [0, 0])
  assert.equal(nav.pan(-1, 0), false)
  assert.equal(nav.moveTo(-5, -5), false)
})

test('groupsInScreenRect over the whole screen returns every visible group', () => {
  const { nav } = make()
  const { hx, hy } = nav.screen
  const got = nav.groupsInScreenRect([-hx, -hy], [hx, hy])
  const want = nav.cells().filter(c => c.node >= 0).map(c => c.node)
  assert.deepEqual(got, want)
  assert.equal(new Set(got).size, nav.here().groups.length)
})

test('clickCell and hover', () => {
  const { nav } = make()
  assert.ok(nav.hover(1, 0))
  assert.deepEqual(nav.sel, [1, 0])
  assert.equal(nav.clickCell(0, 0), false) // mouse mode
  const g = make({ fill: 'groups' }).nav
  assert.equal(g.hover(1, 0), false)
  const cam = g.cam.slice()
  assert.ok(g.clickCell(1, 0))
  assert.notDeepEqual(g.cam, cam)
  assert.ok(g.clickCell(0, 0)) // deeper
  assert.equal(g.path.length, 2)
  assert.ok(g.preloadLeaves().length > 0)
})
