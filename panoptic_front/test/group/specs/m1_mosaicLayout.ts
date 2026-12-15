/**
 * M1 — the mosaic layout of a card: tiles fill the box exactly, "+N" counts what is not shown,
 * and a box too small for readable tiles falls back to a smaller mode, then to the cover.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mosaicLayout, MOSAIC_GAP } from '@/components/images/mosaicLayout'

const range = (n: number) => Array.from({ length: n }, (_, i) => i)

test('M1: a 3x3 mosaic of a big pile shows 9 tiles and counts the rest', () => {
    const l = mosaicLayout(range(20), 20, 'mosaic-large', 100, 100)!
    assert.equal(l.mode, 'mosaic-large')
    assert.equal(l.big, null)
    assert.equal(l.tiles.length, 9)
    assert.equal(l.hidden, 11)
    // each row adds up to the box width, each column to its height
    for (let r = 0; r < 3; r++) {
        const row = l.tiles.slice(r * 3, r * 3 + 3)
        assert.equal(row.reduce((s, t) => s + t.width, 0) + 2 * MOSAIC_GAP, 100)
    }
    assert.equal(l.tiles[0].height + l.tiles[3].height + l.tiles[6].height + 2 * MOSAIC_GAP, 100)
})

test('M1: a small pile fills the box without holes and hides nothing', () => {
    const l = mosaicLayout(range(2), 2, 'mosaic-large', 100, 100)!
    assert.equal(l.tiles.length, 2)
    assert.equal(l.hidden, 0)
    assert.equal(l.tiles[0].width + l.tiles[1].width + MOSAIC_GAP, 100)
    assert.equal(l.tiles[0].height, 100)
})

test('M1: the 1 + 2 mosaic puts the first image on the left half', () => {
    const l = mosaicLayout(range(5), 5, 'mosaic', 100, 80)!
    assert.equal(l.big?.slot, 0)
    assert.equal(l.big!.width + MOSAIC_GAP + l.gridWidth, 100)
    assert.deepEqual(l.tiles.map(t => t.slot), [1, 2])
    assert.equal(l.hidden, 2)
})

test('M1: a small box falls back to a smaller mode, then to the cover', () => {
    // 3x3 tiles would be ~25px, under 28: the 1 + 2 mosaic has ~39px tiles
    assert.equal(mosaicLayout(range(20), 20, 'mosaic-large', 80, 80, 28)?.mode, 'mosaic')
    // even the 1 + 2 tiles are too small: no mosaic, the cover is drawn
    assert.equal(mosaicLayout(range(20), 20, 'mosaic-large', 40, 40, 28), null)
})

test('M1: single mode and one-image piles have no mosaic', () => {
    assert.equal(mosaicLayout(range(5), 5, 'single', 100, 100), null)
    assert.equal(mosaicLayout([3], 1, 'mosaic-large', 100, 100), null)
})
