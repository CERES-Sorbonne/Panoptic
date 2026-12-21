import { test } from 'node:test'
import assert from 'node:assert/strict'
import { findPage, layoutPages, PageLeaf, PageParams, PANEL_GAP } from '@/components/scrollers/page/pageLayout'

const params: PageParams = { width: 1990, height: 1000, imageSize: 150, propertyCount: 0, pilePropertyCount: 0, pileHeader: false }

function leaves(counts: number[], header = true): PageLeaf[] {
    return counts.map((count, i) => ({ groupId: i + 1, count, piled: false, header }))
}

// A seeded random source, so a failing case can be replayed.
function rng(seed: number) {
    return () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648
}

function check(ls: PageLeaf[], p: PageParams) {
    const { pages, grid } = layoutPages(ls, p)
    // Every position of every leaf shows once, in order.
    const seen: [number, number][] = []
    for (const page of pages) for (const s of page.sections) for (let k = 0; k < s.count; k++) seen.push([s.groupId, s.start + k])
    const want: [number, number][] = []
    for (const l of ls) for (let k = 0; k < l.count; k++) want.push([l.groupId, k])
    assert.deepEqual(seen, want)
    for (const page of pages) {
        assert.ok(page.sections.length > 0)
        for (const s of page.sections) {
            assert.ok(s.x >= 0 && s.x + s.width <= p.width + 0.5, `section inside the width (${s.x}+${s.width})`)
            // A screen lower than one row still shows that row, alone on its page.
            const forced = page.sections.length === 1 && s.rows === 1
            assert.ok(forced || s.y + s.height <= p.height, `section inside the height (${s.y}+${s.height})`)
            assert.ok(s.rows * s.geo.cells >= s.count)
            assert.equal(s.geo.cardWidths.length, s.geo.cells)
            // A group spans several pages only when it has them to itself.
            if (s.parts > 1) assert.equal(page.sections.length, 1, 'a cut group shares a page')
        }
        // Panels of a band do not overlap.
        for (const a of page.sections) for (const b of page.sections) {
            if (a === b) continue
            const apart = a.x + a.width + PANEL_GAP <= b.x + 0.5 || b.x + b.width + PANEL_GAP <= a.x + 0.5
                || a.y + a.height <= b.y || b.y + b.height <= a.y
            assert.ok(apart, 'panels overlap')
        }
    }
    return { pages, grid }
}

test('page layout: small groups share a page, side by side', () => {
    const { pages, grid } = check(leaves(Array(60).fill(2)), params)
    assert.equal(grid.perLine, 12)
    // 6 groups of 2 per band (2 cells each), 5 bands of one row per 1000px page.
    assert.equal(pages[0].sections.length, 30)
    assert.equal(pages.length, 2)
})

test('page layout: a group that fills a page has its pages to itself, its rest too', () => {
    const { pages } = check(leaves([2, 500, 3, 3]), params)
    // The small group before it is not followed by the big one's first rows.
    assert.deepEqual(pages[0].sections.map(s => s.groupId), [1])
    const parts = pages.flatMap(p => p.sections).filter(s => s.groupId === 2)
    assert.ok(parts.length > 1)
    assert.ok(parts.every(s => s.parts === parts.length && s.geo.cells === 12))
    // Its last, partial page holds nothing else: the small groups after it start a new page.
    const lastPart = findPage(pages, 2, parts[parts.length - 1].start)
    assert.equal(pages[lastPart].sections.length, 1)
    assert.equal(findPage(pages, 3, 0), lastPart + 1)
    assert.equal(findPage(pages, 4, 0), lastPart + 1)
})

test('page layout: a group of exactly one page gets a page of its own', () => {
    // One page of images at full width, as the layout cuts it.
    const full = layoutPages(leaves([100000]), params).pages[0].sections[0].count
    const { pages } = check(leaves([2, full, 3]), params)
    assert.deepEqual(pages.map(p => p.sections.map(s => s.groupId)), [[1], [2], [3]])
})

test('page layout: one ungrouped leaf is cut into full pages', () => {
    const { pages } = check(leaves([1000], false), params)
    assert.ok(pages.slice(0, -1).every(p => p.sections.length === 1 && p.sections[0].count === p.sections[0].rows * 12))
})

test('page layout: random trees, sizes and screens', () => {
    const r = rng(7)
    for (let round = 0; round < 300; round++) {
        const n = 1 + Math.floor(r() * 80)
        const counts = Array.from({ length: n }, () => r() < 0.1 ? 1 + Math.floor(r() * 400) : 1 + Math.floor(r() * 12))
        const p: PageParams = {
            width: 300 + Math.floor(r() * 2500), height: 300 + Math.floor(r() * 1200), imageSize: 40 + Math.floor(r() * 300),
            propertyCount: Math.floor(r() * 3), pilePropertyCount: 0, pileHeader: false,
        }
        check(leaves(counts, r() < 0.9), p)
    }
})

test('page layout: small groups stack in a column beside a larger one', () => {
    // Rows of tall cards: two rows a page. The two single images go one under the other, so the
    // 13 images still fit beside them on the first page.
    const p: PageParams = { width: 1251, height: 790, imageSize: 100, propertyCount: 8, pilePropertyCount: 0, pileHeader: false }
    const { pages } = check(leaves([1, 1, 1, 13, 31]), p)
    const first = pages[0].sections
    assert.deepEqual(first.map(s => s.groupId), [1, 2, 3, 4])
    assert.equal(first[0].x, first[1].x)
    assert.ok(first[1].y > first[0].y)
})
