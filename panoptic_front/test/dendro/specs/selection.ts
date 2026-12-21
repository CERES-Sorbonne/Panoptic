import { test } from 'node:test'
import assert from 'node:assert/strict'
import { synthTree, size } from '../../../src/components/dendroview/dendroTree'
import {
  buildRequest, requestKey, leafSlots, pickedPrefix, pickedCount, slotsOfNodes,
} from '../../../src/components/dendroview/dendroSelection'

test('buildRequest collapses duplicates and counts slots without a content', () => {
  const cid = [20, 10, -1, 20, 0, 30]
  const r = buildRequest([0, 1, 2, 3, 4, 5], s => cid[s])
  assert.deepEqual([...r.ids], [10, 20, 30])
  assert.deepEqual([...r.offsets], [0, 1, 3, 4])
  assert.deepEqual([...r.slots], [1, 0, 3, 5])
  assert.equal(r.noContent, 2)
})

test('buildRequest keeps large content ids and slots exact', () => {
  const r = buildRequest([5_000_000, 7], s => s === 7 ? 120_000_000 : 99_999_999)
  assert.deepEqual([...r.ids], [99_999_999, 120_000_000])
  assert.deepEqual([...r.slots], [5_000_000, 7])
})

test('buildRequest of nothing', () => {
  const r = buildRequest([], () => 1)
  assert.equal(r.ids.length, 0)
  assert.deepEqual([...r.offsets], [0])
})

test('requestKey does not depend on order', () => {
  const k = (vt: number, ids: number[]) => requestKey(vt, Int32Array.from(ids))
  assert.equal(k(3, [1, 2, 3]), k(3, [3, 1, 2]))
  assert.notEqual(k(3, [1, 2]), k(4, [1, 2]))
  assert.notEqual(k(3, [1, 2]), k(3, [1, 4]))
  assert.match(k(3, [1, 2]), /^3:2:[0-9a-f]+$/)
})

test('a leaf with two slots counts only when both are selected', () => {
  // content index k has slots 2k and 2k+1
  const n = 6, t = synthTree(n)
  const cid = (s: number) => 1 + Math.floor(s / 2)
  const r = buildRequest(Array.from({ length: 2 * n }, (_, i) => i), cid)
  const leaf = t.order[0], k = t.leafSrc[leaf]
  assert.deepEqual([...leafSlots(t, r, leaf)], [2 * k, 2 * k + 1])
  const mask = new Uint8Array(2 * n)
  mask[2 * k] = 1
  assert.equal(pickedPrefix(t, r, mask)[n], 0)
  mask[2 * k + 1] = 1
  const prefix = pickedPrefix(t, r, mask)
  assert.equal(prefix[1], 1)
  assert.equal(prefix[n], 1)
  assert.equal(pickedCount(t, prefix, t.root), 1)
  assert.equal(pickedCount(t, prefix, leaf), 1)
  assert.equal(pickedPrefix(t, r, undefined)[n], 0)
  mask.fill(1)
  assert.equal(pickedCount(t, pickedPrefix(t, r, mask), t.root), size(t, t.root))
})

test('slotsOfNodes(root) returns every slot', () => {
  const n = 9, t = synthTree(n)
  const r = buildRequest([5, 1, 9, 3, 7, 0, 2, 4, 6, 8, 10, 11], s => 1 + (s % n))
  const all = slotsOfNodes(t, r, [t.root]).sort((a, b) => a - b)
  assert.deepEqual(all, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
})
