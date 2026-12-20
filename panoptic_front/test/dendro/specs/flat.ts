import { test } from 'node:test'
import assert from 'node:assert/strict'
import { synthTree, holds, levelSize } from '../../../src/components/dendroview/dendroTree'
import { buildMap, cut, MapOpts } from '../../../src/components/dendroview/dendroMap'
import { flatOf, flatAt, flatGroup, inFlat } from '../../../src/components/dendroview/dendroFlat'

const opts = (o: Partial<MapOpts> = {}): MapOpts =>
  ({ fixed: false, MW: 7, MH: 5, groups: 12, split: 'largest', aspect: 16 / 9, score: null, ...o })

for (const [n, aspect, sub] of [[300, 16 / 9, false], [97, 0.5, true], [1, 1, false], [2, 3, false]] as const) {
  test(`flatOf n=${n} aspect=${aspect.toFixed(2)} sub=${sub}`, () => {
    const t = synthTree(n, 4)
    const roots = sub ? cut(t, [t.root], 3, 'largest').slice(1) : [t.root]
    const mp = buildMap(t, roots, opts())
    const f = flatOf(t, mp, aspect)
    assert.equal(f.k, levelSize(t, roots))
    assert.ok(f.cols * f.rows >= f.k)
    assert.equal(f.at.length, t.n)
    const seen = new Set<number>()
    for (let y = 0; y < f.rows; y++) for (let x = 0; x < f.cols; x++) {
      const leaf = flatAt(f, x, y), gi = flatGroup(f, x, y), c = y * f.cols + x
      if (leaf < 0) { assert.equal(gi, -1); continue }
      assert.ok(!seen.has(leaf)); seen.add(leaf)
      assert.ok(gi >= 0 && holds(t, mp.groups[gi], t.posOf[leaf]))
      assert.equal(f.at[t.posOf[leaf]], c)
    }
    assert.equal(seen.size, f.k)
    let mapped = 0
    for (let p = 0; p < t.n; p++) if (f.at[p] >= 0) mapped++
    assert.equal(mapped, f.k)
    for (const [x, y] of [[-1, 0], [0, -1], [f.cols, 0], [0, f.rows]]) {
      assert.ok(!inFlat(f, x, y)); assert.equal(flatAt(f, x, y), -1); assert.equal(flatGroup(f, x, y), -1)
    }
  })
}
