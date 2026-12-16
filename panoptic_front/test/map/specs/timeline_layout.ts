import { test } from 'node:test'
import assert from 'node:assert/strict'
import { computeTimeline, dateKey, mapTimeline, timePosition, timeTicks } from '@/mixins/mapview/TimelineLayout'
import { blobCloud, rng } from '../harness/data'
import { invalidCells } from '../harness/metrics'

// Years skewed like an art corpus: most after 1850, a long tail back to 1100, whole years only.
function years(n: number, seed = 1) {
    const rand = rng(seed)
    return Float64Array.from({ length: n }, () => {
        const r = rand()
        return Math.round(r < 0.7 ? 1850 + rand() * 160 : 1100 + rand() * 750)
    })
}

test('timeline: no points gives an empty layout', () => {
    const a = computeTimeline([], [], [])
    assert.equal(a.cols, 0)
    assert.equal(a.rows, 0)
    assert.equal(a.axis.undatedCol, -1)
})

test('timeline: one distinct cell per image, ties, gaps and NaN included', () => {
    const c = blobCloud(3000, 6)
    const t = years(3000)
    for (let i = 0; i < 3000; i += 7) t[i] = NaN
    for (let i = 3; i < 3000; i += 11) c.ys[i] = NaN
    for (const d of [1, 1.5, 4]) assert.deepEqual(invalidCells(computeTimeline(t, c.xs, c.ys, d)), [], `d=${d}`)
})

test('timeline: a later image is never in an earlier column', () => {
    const c = blobCloud(4000, 5, 2)
    const t = years(4000, 2)
    const a = computeTimeline(t, c.xs, c.ys)
    const order = Array.from(t.keys()).sort((i, j) => t[i] - t[j])
    let maxCol = -1, prevT = -Infinity, colOfPrevT = -1
    for (const i of order) {
        if (t[i] > prevT) { colOfPrevT = maxCol; prevT = t[i] }
        assert.ok(a.col[i] >= colOfPrevT, `${t[i]} sits left of an earlier year`)
        maxCol = Math.max(maxCol, a.col[i])
    }
})

test('timeline: images of one year spread over its width', () => {
    const n = 3000
    const c = blobCloud(n, 4, 3)
    const t = Float64Array.from({ length: n }, (_, i) => i < 1000 ? 1900 : 1800 + (i % 200))
    const a = computeTimeline(t, c.xs, c.ys)
    const cols = new Set<number>()
    for (let i = 0; i < 1000; i++) cols.add(a.col[i])
    assert.ok(cols.size > 3, `1000 images of 1900 in ${cols.size} column(s)`)
})

test('timeline: consecutive years leave no thin columns between them', () => {
    const n = 6000
    const t = Float64Array.from({ length: n }, (_, i) => 1900 + (i % 100))
    const ys = Float64Array.from({ length: n }, (_, i) => (i * 7919) % 101)
    const a = computeTimeline(t, new Float64Array(n), ys)
    const count = new Int32Array(a.cols)
    for (let i = 0; i < n; i++) count[a.col[i]]++
    const inner = Array.from(count.subarray(1, a.axis.timeCols - 1))
    const mean = inner.reduce((s, v) => s + v, 0) / inner.length
    assert.ok(Math.min(...inner) > mean * 0.75, `thinnest column ${Math.min(...inner)} for a mean of ${mean}`)
})

test('timeline: inside a column, images keep their order along y', () => {
    const c = blobCloud(2500, 5, 4)
    const t = years(2500, 4)
    const a = computeTimeline(t, c.xs, c.ys)
    const byCol = new Map<number, number[]>()
    for (let i = 0; i < 2500; i++) byCol.set(a.col[i], [...(byCol.get(a.col[i]) ?? []), i])
    for (const [col, members] of byCol) {
        members.sort((i, j) => a.row[i] - a.row[j])
        for (let k = 1; k < members.length; k++) {
            assert.ok(c.ys[members[k]] >= c.ys[members[k - 1]], `column ${col} breaks the y order`)
        }
    }
})

test('timeline: column heights follow the image count', () => {
    const n = 2000
    const xs = new Float64Array(n), ys = Float64Array.from({ length: n }, (_, i) => i % 97)
    // Half the images in 1990-1999, the other half spread over 1000-1989.
    const t = Float64Array.from({ length: n }, (_, i) => i % 2 ? 1990 + (i % 10) : 1000 + (i % 990))
    const a = computeTimeline(t, xs, ys)
    const height = new Int32Array(a.cols)
    const dense = new Uint8Array(a.cols)
    for (let i = 0; i < n; i++) {
        height[a.col[i]]++
        if (t[i] >= 1990) dense[a.col[i]] = 1
    }
    const mean = (keep: (c: number) => boolean) => {
        let sum = 0, count = 0
        for (let c = 0; c < a.cols; c++) if (height[c] && keep(c)) { sum += height[c]; count++ }
        return sum / count
    }
    const ratio = mean(c => !!dense[c]) / mean(c => !dense[c])
    assert.ok(ratio > 1.4, `dense columns only ${ratio}x taller`)
})

test('timeline: undated images go to a block after the dated ones', () => {
    const c = blobCloud(1200, 3, 5)
    const t = years(1200, 5)
    for (let i = 0; i < 300; i++) t[i] = NaN
    const a = computeTimeline(t, c.xs, c.ys)
    assert.deepEqual(invalidCells(a), [])
    assert.ok(a.axis.undatedCol > a.axis.timeCols, 'a gap separates the block')
    assert.equal(a.cols, a.axis.undatedCol + a.axis.undatedCols)
    for (let i = 0; i < 1200; i++) {
        if (i < 300) assert.ok(a.col[i] >= a.axis.undatedCol, `undated ${i} outside the block`)
        else assert.ok(a.col[i] < a.axis.timeCols, `dated ${i} outside the time columns`)
    }
})

test('timeline: without any date, everything is in the undated block', () => {
    const c = blobCloud(200, 2, 6)
    const a = computeTimeline(new Float64Array(200).fill(NaN), c.xs, c.ys)
    assert.deepEqual(invalidCells(a), [])
    assert.equal(a.axis.timeCols, 0)
    assert.equal(a.axis.undatedCol, 0)
})

test('timeline: deterministic', () => {
    const c = blobCloud(1500, 4, 7)
    const t = years(1500, 7)
    const a = computeTimeline(t, c.xs, c.ys), b = computeTimeline(t, c.xs, c.ys)
    assert.deepEqual(a.col, b.col)
    assert.deepEqual(a.row, b.row)
})

test('timeline: positions are monotone and give more room to dense periods', () => {
    const t = years(5000, 8)
    const a = computeTimeline(t, new Float64Array(5000), new Float64Array(5000))
    let prev = -1
    for (let y = 1100; y <= 2010; y += 5) {
        const x = timePosition(a.axis, y)
        assert.ok(x >= prev && x <= a.axis.timeCols, `${y}`)
        prev = x
    }
    // 70 % of the images after 1850: that stretch takes more than its 17 % share of the years.
    const share = (timePosition(a.axis, 2010) - timePosition(a.axis, 1850)) / a.axis.timeCols
    assert.ok(share > 0.5, `1850-2010 takes ${share}`)
})

test('timeline: mapTimeline keys the cells by sha1', () => {
    const data = ['a', 0, 1, 'b', 1, 0, 'c', 2, 2]
    const tl = mapTimeline(data, [1900, NaN, 1901])
    assert.equal(tl.cells.size, 3)
    assert.equal(new Set(tl.cells.values()).size, 3)
    assert.ok(tl.cells.get('b')! % tl.cols >= tl.axis.undatedCol)
})

test('timeline: with entries, an image takes one cell per date', () => {
    const data = ['a', 0, 1, 'b', 1, 0, 'c', 2, 2]
    const tl = mapTimeline(data, [1900, 1950, 2000, NaN, 1901], 1.5, [0, 0, 0, 1, 2])
    assert.deepEqual([...tl.cells.keys()], ['a@1900', 'a@1950', 'a@2000', 'b', 'c@1901'])
    assert.equal(new Set(tl.cells.values()).size, 5)
    const col = (k: string) => tl.cells.get(k)! % tl.cols
    assert.ok(col('a@1900') <= col('c@1901') && col('c@1901') <= col('a@1950') && col('a@1950') <= col('a@2000'))
    assert.ok(col('b') >= tl.axis.undatedCol)
    assert.equal(dateKey('x', NaN), 'x')
})

test('ticks: numbers, coarse levels first, whole values for whole data', () => {
    const ticks = timeTicks('number', 1059, 2013, true)
    assert.ok(ticks.every(t => t.value >= 1059 && t.value <= 2013))
    assert.ok(ticks.every(t => Number.isInteger(t.value) && /^\d+$/.test(t.label)))
    const level = (v: number) => ticks.find(t => t.value === v)?.level
    assert.ok(level(1500)! < level(1510)!)
    assert.ok(level(1510)! < level(1511)!)
    assert.equal(new Set(ticks.map(t => t.value)).size, ticks.length, 'each value once')
})

test('ticks: decimals for small spans', () => {
    const ticks = timeTicks('number', 0.1, 0.9)
    assert.ok(ticks.some(t => t.label === '0.5'))
})

test('ticks: dates get years, then months and days on short spans', () => {
    const y = (year: number, m = 0, d = 1) => Date.UTC(year, m, d)
    const long = timeTicks('date', y(1850), y(1990))
    assert.ok(long.some(t => t.label === '1900'))
    assert.ok(long.every(t => /^\d{4}$/.test(t.label)))

    const months = timeTicks('date', y(2020, 0, 15), y(2021, 5, 1))
    assert.ok(months.some(t => t.label === '2021'))
    assert.ok(months.some(t => t.label === '2020-07'))
    assert.ok(months.find(t => t.label === '2021')!.level < months.find(t => t.label === '2020-07')!.level)

    const days = timeTicks('date', y(2024, 2, 3), y(2024, 3, 20))
    assert.ok(days.some(t => t.label === '2024-04'))
    assert.ok(days.some(t => t.label === '2024-03-15'))
})
