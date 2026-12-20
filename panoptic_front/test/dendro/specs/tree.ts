import { test } from 'node:test'
import assert from 'node:assert/strict'
import { gilbert } from '../../../src/components/dendroview/gilbert'
import {
  DendroTree, STATUS_OK, STATUS_NO_VECTORS, STATUS_NO_SCIPY, DENDRO_MAGIC,
  encodeResponse, parseResponse, synthTree, size, rep, start, holds, levelRep, levelSize,
} from '../../../src/components/dendroview/dendroTree'

test('gilbert visits every cell once with neighbour steps', () => {
  for (const [w, h] of [[1, 1], [1, 5], [5, 1], [4, 4], [7, 5], [13, 9], [10, 3]]) {
    const cells = gilbert(w, h)
    assert.equal(cells.length, w * h)
    const seen = new Set(cells.map(([x, y]) => {
      assert.ok(x >= 0 && x < w && y >= 0 && y < h)
      return y * w + x
    }))
    assert.equal(seen.size, w * h)
    let diag = 0
    for (let i = 1; i < cells.length; i++) {
      const dx = Math.abs(cells[i][0] - cells[i - 1][0]), dy = Math.abs(cells[i][1] - cells[i - 1][1])
      assert.equal(Math.max(dx, dy), 1, `${w}x${h} step ${i}`)
      if (dx && dy) diag++
    }
    assert.ok(diag <= 1, `${w}x${h}: ${diag} diagonal steps`)
  }
})

function leaves(t: DendroTree, v: number): number[] {
  if (v < t.n) return [v]
  return [...leaves(t, t.L[v - t.n]), ...leaves(t, t.R[v - t.n])]
}

function checkTree(t: DendroTree) {
  assert.equal(t.m, t.n - 1)
  assert.deepEqual([...t.order].sort((a, b) => a - b), Array.from({ length: t.n }, (_, i) => i))
  for (let i = 0; i < t.m; i++) {
    const v = t.n + i, l = t.L[i], r = t.R[i]
    const s = start(t, v), k = size(t, v)
    assert.deepEqual(new Set(leaves(t, v)), new Set(t.order.slice(s, s + k)))
    assert.equal(k, size(t, l) + size(t, r))
    assert.ok(holds(t, v, t.posOf[rep(t, v)]))
    for (const c of [l, r]) if (holds(t, c, t.posOf[rep(t, v)])) assert.equal(rep(t, c), rep(t, v))
    assert.ok(t.SSE[i] >= 0)
  }
}

test('synthTree is valid', () => {
  checkTree(synthTree(500))
  checkTree(synthTree(2, 7))
  const one = synthTree(1)
  assert.equal(one.m, 0); assert.equal(one.root, 0)
})

test('encode/parse round-trip', () => {
  const t = synthTree(300, 3)
  const buf = encodeResponse({ status: STATUS_OK, nMissing: 4, nRequested: 304, tree: t })
  assert.equal(buf.byteLength, 32 + 4 * (6 * t.m + 2 * t.n))
  const r = parseResponse(buf)
  assert.equal(r.status, STATUS_OK); assert.equal(r.nMissing, 4); assert.equal(r.nRequested, 304)
  const p = r.tree!
  assert.equal(p.n, t.n); assert.equal(p.m, t.m); assert.equal(p.root, t.root)
  for (const k of ['L', 'R', 'SZ', 'REP', 'ST', 'SSE', 'order', 'posOf', 'leafSrc'] as const)
    assert.deepEqual([...p[k]], [...t[k]], k)
})

test('status-only buffers parse with no tree', () => {
  for (const status of [STATUS_NO_VECTORS, STATUS_NO_SCIPY]) {
    const buf = encodeResponse({ status, nMissing: 0, nRequested: 10, tree: null })
    assert.equal(buf.byteLength, 32)
    const r = parseResponse(buf)
    assert.equal(r.status, status); assert.equal(r.tree, null)
  }
  const bad = new ArrayBuffer(32)
  new Int32Array(bad)[0] = DENDRO_MAGIC + 1
  assert.throws(() => parseResponse(bad))
})

test('levelRep picks the rep of the biggest root', () => {
  const t = synthTree(200, 5)
  const roots = [t.L[t.root - t.n], t.R[t.root - t.n]]
  const big = size(t, roots[0]) >= size(t, roots[1]) ? roots[0] : roots[1]
  assert.equal(levelRep(t, roots), rep(t, big))
  assert.equal(levelSize(t, roots), 200)
})
