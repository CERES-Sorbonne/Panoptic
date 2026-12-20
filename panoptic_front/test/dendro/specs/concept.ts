import { test } from 'node:test'
import assert from 'node:assert/strict'
import { synthTree, size, start } from '../../../src/components/dendroview/dendroTree'
import { buildMap, MapOpts } from '../../../src/components/dendroview/dendroMap'
import { arrangeByScore, conceptScores, growPick, pickedRuns, runsCount } from '../../../src/components/dendroview/dendroConcept'
import { DendroNav } from '../../../src/components/dendroview/dendroNav'

const opts = (o: Partial<MapOpts> = {}): MapOpts =>
  ({ fixed: true, MW: 7, MH: 5, groups: 40, split: 'largest', aspect: 16 / 9, score: null, ...o })

test('pickedRuns: runs of fully picked order positions', () => {
  // picked positions 1, 2, 5
  const prefix = Int32Array.from([0, 0, 1, 2, 2, 2, 3, 3])
  assert.deepEqual(pickedRuns(prefix), [[1, 3], [5, 6]])
  assert.equal(runsCount(pickedRuns(prefix)), 3)
  assert.deepEqual(pickedRuns(new Int32Array(1)), [])
})

test('conceptScores: node score is the mean of its order range', () => {
  const t = synthTree(60, 4)
  const s = Float32Array.from({ length: 60 }, (_, p) => p)
  const c = conceptScores(t, s)
  for (let v = 0; v < t.n + t.m; v++) {
    const a = start(t, v), k = size(t, v)
    assert.ok(Math.abs(c.node(v) - (a + (k - 1) / 2)) < 1e-9)
  }
})

test('arrangeByScore: columns by descending score, tree order inside a column', () => {
  const groups = [10, 11, 12, 13, 14, 15, 16]
  const score = (g: number) => ({ 10: 1, 11: 7, 12: 3, 13: 6, 14: 2, 15: 5, 16: 4 } as Record<number, number>)[g]
  const grid = arrangeByScore(groups, score, 3, 3)
  // ranked: 11 13 15 | 16 12 14 | 10
  assert.deepEqual(Array.from(grid), [11, 12, 10, 13, 14, -1, 15, 16, -1])
})

test('score map: no wrap, every group once, left columns score higher', () => {
  const t = synthTree(500, 1)
  const c = conceptScores(t, Float32Array.from({ length: 500 }, (_, p) => Math.sin(p * 0.37)))
  for (const o of [opts(), opts({ fixed: false, groups: 23 })]) {
    const mp = buildMap(t, [t.root], { ...o, score: v => c.node(v) })
    assert.equal(mp.wrap, false)
    assert.equal(mp.cellOf.size, mp.groups.length)
    const colMin = (x: number) => Math.min(...mp.groups.filter(g => mp.cellOf.get(g)![0] === x).map(g => c.node(g)))
    const colMax = (x: number) => Math.max(...mp.groups.filter(g => mp.cellOf.get(g)![0] === x).map(g => c.node(g)))
    for (let x = 1; x < mp.cols && mp.groups.some(g => mp.cellOf.get(g)![0] === x); x++) assert.ok(colMin(x - 1) >= colMax(x))
  }
})

test('growPick: best unpicked groups first', () => {
  const score = (g: number) => -g
  assert.deepEqual(growPick([5, 1, 3, 2, 4], score, g => g === 1, 2), [2, 3])
})

test('nav.setScore: relayout keeps the level and the highlighted group', () => {
  const t = synthTree(800, 7)
  const sel = { picked: () => 0, clear: () => {} }
  const nav = new DendroNav(t, { cellSize: 100, gap: 4, fill: 'screen', groups: 40, split: 'largest' }, { width: 700, height: 500 }, sel)
  nav.pan(1, 0); nav.pan(0, 1)
  const g = nav.hiGroup()
  assert.ok(g >= 0)
  const c = conceptScores(t, Float32Array.from({ length: 800 }, (_, p) => (p * 7919) % 13))
  nav.setScore(v => c.node(v))
  assert.equal(nav.here().wrap, false)
  assert.equal(nav.hiGroup(), g)
  nav.setScore(null)
  assert.equal(nav.hiGroup(), g)
})
