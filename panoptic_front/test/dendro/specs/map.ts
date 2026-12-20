import { test } from 'node:test'
import assert from 'node:assert/strict'
import { synthTree, size, start, holds } from '../../../src/components/dendroview/dendroTree'
import { cut, buildMap, mapGroupAt, cellHolding, MapCache, MapOpts, nodeColor, mod } from '../../../src/components/dendroview/dendroMap'

const opts = (o: Partial<MapOpts> = {}): MapOpts =>
  ({ fixed: true, MW: 7, MH: 5, groups: 40, split: 'largest', aspect: 16 / 9, score: null, ...o })

function checkGridCell(mp: ReturnType<typeof buildMap>) {
  assert.equal(mp.grid.length, mp.cols * mp.rows)
  let filled = 0
  for (let i = 0; i < mp.grid.length; i++) {
    const g = mp.grid[i]
    if (g < 0) continue
    filled++
    assert.deepEqual(mp.cellOf.get(g), [i % mp.cols, Math.floor(i / mp.cols)])
  }
  assert.equal(filled, mp.groups.length)
  assert.equal(mp.cellOf.size, mp.groups.length)
}

test('cut: count groups, no leaf split, sorted, partition', () => {
  const t = synthTree(300, 3)
  for (const split of ['largest', 'spread'] as const) {
    const g = cut(t, [t.root], 50, split)
    assert.equal(g.length, 50)
    for (let i = 1; i < g.length; i++) assert.equal(start(t, g[i]), start(t, g[i - 1]) + size(t, g[i - 1]))
    assert.equal(g.reduce((k, v) => k + size(t, v), 0), 300)
  }
  const small = synthTree(6, 2)
  const all = cut(small, [small.root], 20, 'largest')
  assert.equal(all.length, 6)
  assert.ok(all.every(v => v < small.n))
  assert.deepEqual(cut(small, [0], 5, 'largest'), [0])
})

test('cut: largest splits biggest, spread splits highest SSE first', () => {
  const t = synthTree(200, 5)
  const two = cut(t, [t.root], 2, 'spread')
  const three = cut(t, two, 3, 'spread')
  const internal = two.filter(v => v >= t.n)
  const top = internal.reduce((a, b) => (t.SSE[b - t.n] > t.SSE[a - t.n] ? b : a))
  assert.ok(!three.includes(top) && three.includes(t.L[top - t.n]) && three.includes(t.R[top - t.n]))
  const threeL = cut(t, two, 3, 'largest')
  const big = two.reduce((a, b) => (size(t, b) > size(t, a) ? b : a))
  assert.ok(!threeL.includes(big))
})

test('fixed full map wraps at MW x MH', () => {
  const t = synthTree(500, 1)
  const mp = buildMap(t, [t.root], opts())
  assert.ok(mp.wrap)
  assert.equal(mp.cols, 7); assert.equal(mp.rows, 5)
  checkGridCell(mp)
  for (const [x, y] of [[0, 0], [3, 4], [6, 2]]) {
    assert.equal(mapGroupAt(mp, x + 7, y), mapGroupAt(mp, x, y))
    assert.equal(mapGroupAt(mp, x - 14, y - 5), mapGroupAt(mp, x, y))
  }
  assert.equal(mod(-1, 7), 6)
})

test('small level fits, no wrap', () => {
  const t = synthTree(12, 4)
  const mp = buildMap(t, [t.root], opts())
  assert.ok(!mp.wrap)
  assert.ok(mp.cols <= 7 && mp.rows <= 5)
  assert.equal(mp.groups.length, 12)
  checkGridCell(mp)
  assert.equal(mapGroupAt(mp, -1, 0), -1)
  assert.equal(mapGroupAt(mp, mp.cols, 0), -1)
  const free = buildMap(synthTree(400, 9), [synthTree(400, 9).root], opts({ fixed: false }))
  assert.ok(!free.wrap); assert.equal(free.groups.length, 40)
  checkGridCell(free)
})

test('cellHolding finds the group of a position', () => {
  const t = synthTree(300, 7)
  const mp = buildMap(t, [t.root], opts())
  for (let p = 0; p < 300; p += 13) {
    const [x, y] = cellHolding(t, mp, p)
    assert.ok(holds(t, mapGroupAt(mp, x, y), p))
  }
})

test('MapCache memoises and clears', () => {
  const t = synthTree(100, 2)
  const c = new MapCache(t, () => opts())
  const a = c.get([t.root])
  assert.equal(c.get([t.root]), a)
  c.clear()
  assert.notEqual(c.get([t.root]), a)
  const col = nodeColor(t, t.root)
  assert.ok(col.every(v => v >= 0 && v <= 255))
})
