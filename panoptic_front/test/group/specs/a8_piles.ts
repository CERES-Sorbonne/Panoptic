/**
 * A8 — computeContentPiles with slots that have no content.
 *
 * An instance can have no image: its row gets a pile of its own. `order` must stay a permutation
 * of `slots` whatever happens, or the display order stops matching the group's membership.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { computePiles, computeContentPiles, pileKey, pileCount, pileSlots, pileIndexOfSlot, PileData } from '@/core/piles'

/** The shape contract every PileData must satisfy, whatever the input. */
function assertWellFormed(slots: number[], p: PileData, label: string) {
    assert.ok(Array.isArray(p.order) && Array.isArray(p.bounds), `${label}: shape`)
    assert.equal(p.order.length, slots.length, `${label}: order length === slots length`)
    assert.deepEqual([...p.order].sort((a, b) => a - b), [...slots].sort((a, b) => a - b),
        `${label}: order is a permutation of slots`)
    assert.equal(p.bounds[0], 0, `${label}: bounds starts at 0`)
    assert.equal(p.bounds[p.bounds.length - 1], p.order.length, `${label}: bounds ends at order.length`)
    for (let i = 1; i < p.bounds.length; i++) {
        assert.ok(p.bounds[i] >= p.bounds[i - 1], `${label}: bounds non-decreasing at ${i}`)
    }
    assert.equal(p.bounds.length - 1, pileCount(p), `${label}: bounds.length - 1 === pileCount`)
    const seen = new Set<number>()
    for (let k = 0; k < pileCount(p); k++) for (const s of pileSlots(p, k)) {
        assert.ok(!seen.has(s), `${label}: slot ${s} appears in exactly one pile`)
        seen.add(s)
    }
    for (const s of slots) {
        const k = pileIndexOfSlot(p, s)
        assert.ok(k >= 0 && k < pileCount(p), `${label}: pileIndexOfSlot in range for slot ${s}`)
        assert.ok(pileSlots(p, k).includes(s), `${label}: pileIndexOfSlot(${s}) names the pile holding it`)
    }
}

test('A8: a content-less slot does not throw, and each one is its own pile', () => {
    // slots 0..6, contents: 0=1 1=none 2=2 3=1 4=none 5=2 6=1
    const contents = [1, 0, 2, 1, 0, 2, 1]
    const slots = [0, 1, 2, 3, 4, 5, 6]
    let p: PileData
    assert.doesNotThrow(() => { p = computeContentPiles(slots, contents) })
    assertWellFormed(slots, p!, 'mixed')
    assert.deepEqual(
        Array.from({ length: pileCount(p!) }, (_, k) => pileSlots(p!, k)),
        [[0, 3, 6], [1], [2, 5], [4]],
        'duplicates group in first-seen order; the content-less slots are singletons')
    for (const s of [1, 4]) {
        assert.equal(pileSlots(p!, pileIndexOfSlot(p!, s)).length, 1, `slot ${s} is piled alone`)
    }
})

test('A8: all slots content-less — still a permutation, one pile each', () => {
    const slots = [3, 1, 2]
    let p: PileData
    assert.doesNotThrow(() => { p = computeContentPiles(slots, [0, 0, 0, 0]) })
    assertWellFormed(slots, p!, 'all-null')
    assert.equal(pileCount(p!), 3)
    assert.deepEqual(p!.order, [3, 1, 2], 'order follows the input, nothing is dropped')
    assert.deepEqual(p!.bounds, [0, 1, 2, 3])
})

test('A8: an undefined content (slot past the loaded column) does not throw either', () => {
    let p: PileData
    assert.doesNotThrow(() => { p = computeContentPiles([0, 5], [1]) })
    assertWellFormed([0, 5], p!, 'undefined-content')
    assert.equal(pileCount(p!), 2)
})

test('A8: a negative content id counts as missing while real duplicates stay one pile', () => {
    const slots = [0, 1, 2, 3]
    const p = computeContentPiles(slots, [7, 7, -1, 7])
    assertWellFormed(slots, p, 'negative')
    assert.deepEqual(pileSlots(p, 0), [0, 1, 3])
    assert.deepEqual(pileSlots(p, 1), [2])
})

test('A8: no duplicates and no nulls gives the singleton layout', () => {
    const p = computeContentPiles([0, 1, 2], [1, 2, 3])
    assertWellFormed([0, 1, 2], p, 'all-distinct')
    assert.deepEqual(p.order, [0, 1, 2])
    assert.deepEqual(p.bounds, [0, 1, 2, 3])
})

test('A8: an empty leaf yields no layout', () => {
    assert.equal(computeContentPiles([], [1, 0]), undefined)
})

test('A8: pileIndexOfSlot returns -1 for a slot outside the layout', () => {
    const p = computeContentPiles([0, 1], [1, 0])
    assert.equal(pileIndexOfSlot(p, 9), -1)
})

// ── generic keys and ordering (card levels on any property) ──────────────────

test('A8: computePiles groups by any key, a null key stays alone', () => {
    const keys = ['x', 'y', null, 'x', null, 'y', 'x']
    const slots = [0, 1, 2, 3, 4, 5, 6]
    const p = computePiles(slots, s => keys[s])!
    assertWellFormed(slots, p, 'generic')
    assert.deepEqual([0, 1, 2, 3].map(k => pileSlots(p, k)), [[0, 3, 6], [1, 5], [2], [4]])
})

test('A8: size sort puts the biggest piles first, ties keep the first-slot order', () => {
    const keys = ['a', 'b', 'c', 'b', 'c', 'c', 'd']
    const slots = [0, 1, 2, 3, 4, 5, 6]
    const desc = computePiles(slots, s => keys[s], { sort: 'size', direction: -1 })!
    assertWellFormed(slots, desc, 'size desc')
    assert.deepEqual([0, 1, 2, 3].map(k => pileSlots(desc, k)), [[2, 4, 5], [1, 3], [0], [6]])
    const asc = computePiles(slots, s => keys[s], { sort: 'size', direction: 1 })!
    assert.deepEqual([0, 1, 2, 3].map(k => pileSlots(asc, k)), [[0], [6], [1, 3], [2, 4, 5]])
})

test('A8: pileKey puts every empty value together and keys a list by its members', () => {
    assert.equal(pileKey(null), pileKey(undefined))
    assert.equal(pileKey(NaN), pileKey([]))
    assert.equal(pileKey([3, 1]), pileKey([1, 3]))
    assert.notEqual(pileKey(1), pileKey('1'))
    assert.equal(pileKey(new Date(5)), pileKey(new Date(5)))
})
