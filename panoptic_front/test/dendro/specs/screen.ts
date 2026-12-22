import { test } from 'node:test'
import assert from 'node:assert/strict'
import { computeScreen, cellAt, cellRect } from '../../../src/components/dendroview/dendroScreen'

test('whole cells on 1920x1080 at 150', () => {
    const s = computeScreen(1920, 1080, 150, 4, true)
    assert.equal(s.MW, 11)
    assert.equal(s.MH, 7)
    assert.equal(s.W, 11)
    assert.equal(s.H, 7)
    assert.equal(s.cw, 1920 / 11)
    assert.equal(s.ch, 1080 / 7)
    assert.equal(s.cs, Math.max(s.cw, s.ch))
})

test('tiny box keeps 3x3', () => {
    for (const whole of [true, false]) {
        const s = computeScreen(100, 100, 150, 0, whole)
        assert.equal(s.MW, 3)
        assert.equal(s.MH, 3)
    }
})

test('without whole cells the grid is odd and covers the box', () => {
    for (const [w, h, c] of [[1920, 1080, 150], [1000, 700, 128], [801, 333, 64], [100, 100, 150]]) {
        const s = computeScreen(w, h, c, 2, false)
        assert.equal(s.W % 2, 1)
        assert.equal(s.H % 2, 1)
        assert.ok(s.W * s.cs >= w && s.H * s.cs >= h)
        assert.ok(s.offX <= 0 && s.offY <= 0)
    }
})

test('cellAt', () => {
    for (const whole of [true, false]) {
        const s = computeScreen(1920, 1080, 150, 4, whole)
        assert.deepEqual(cellAt(s, 960, 540), [0, 0])
        assert.deepEqual(cellAt(s, 960 + s.cs, 540 - s.cs), [1, -1])
    }
    const s = computeScreen(1920, 1080, 150, 4, true)
    assert.equal(cellAt(s, s.offX - 1, 540), null)
    assert.equal(cellAt(s, 960, s.offY + s.H * s.cs + 1), null)
})

test('cellRect', () => {
    const s = computeScreen(1920, 1080, 150, 4, true)
    const centre = (s.W * s.H - 1) / 2
    const r = cellRect(s, centre)
    assert.equal(r.width, s.cw - 4)
    assert.equal(r.height, s.ch - 4)
    assert.ok(Math.abs(r.left + r.width / 2 - 960) < 1e-9)
    assert.ok(Math.abs(r.top + r.height / 2 - 540) < 1e-9)
})
