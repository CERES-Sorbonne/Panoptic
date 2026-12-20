import { test } from 'node:test'
import assert from 'node:assert/strict'
import { synthTree, size } from '../../../src/components/dendroview/dendroTree'
import {
  buildRequest, requestKey, leafSlots, pickedPrefix, pickedCount, slotsOfNodes,
} from '../../../src/components/dendroview/dendroSelection'

test('buildRequest collapses duplicates and counts null sha1s', () => {
  const sha = ['b', 'a', null, 'b', undefined, 'c']
  const r = buildRequest([0, 1, 2, 3, 4, 5], s => sha[s])
  assert.deepEqual(r.sha1s, ['a', 'b', 'c'])
  assert.deepEqual([...r.offsets], [0, 1, 3, 4])
  assert.deepEqual([...r.slots], [1, 0, 3, 5])
  assert.equal(r.noSha1, 2)
})

test('requestKey does not depend on order', () => {
  assert.equal(requestKey(3, ['x', 'y', 'z']), requestKey(3, ['z', 'x', 'y']))
  assert.notEqual(requestKey(3, ['x', 'y']), requestKey(4, ['x', 'y']))
  assert.notEqual(requestKey(3, ['x', 'y']), requestKey(3, ['x', 'w']))
  assert.match(requestKey(3, ['x', 'y']), /^3:2:[0-9a-f]+$/)
})

test('a leaf with two slots counts only when both are selected', () => {
  // sha1 index k has slots 2k and 2k+1
  const n = 6, t = synthTree(n)
  const sha = (s: number) => 's' + Math.floor(s / 2)
  const r = buildRequest(Array.from({ length: 2 * n }, (_, i) => i), sha)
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
  const r = buildRequest([5, 1, 9, 3, 7, 0, 2, 4, 6, 8, 10, 11], s => 'h' + (s % n))
  const all = slotsOfNodes(t, r, [t.root]).sort((a, b) => a - b)
  assert.deepEqual(all, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
})
