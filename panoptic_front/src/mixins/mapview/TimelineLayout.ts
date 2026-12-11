import type { MapGrid } from './GridLayout'

// Share of the time axis given to the image count (quantiles), the rest to elapsed time: a corpus
// where half the images fall in the last century still shows its older centuries.
export const TIME_QUANTILE_SHARE = 0.7
// Width / height of the dated part, before the stacks make some columns taller.
const TIME_ASPECT = 3
// Empty columns between the dated images and the undated block.
const UNDATED_GAP = 2
const GOLDEN = 0.6180339887498949

export interface TimelineAxis {
    // Dated values, sorted.
    sorted: Float64Array
    lo: number
    hi: number
    // Smallest gap between two distinct values (1 for whole years): a value spreads over that much
    // time, so consecutive values leave no empty strip between them.
    step: number
    // Columns taken by the dated images: [0, timeCols).
    timeCols: number
    // Columns of the undated block, [undatedCol, undatedCol + undatedCols), or -1 without one.
    undatedCol: number
    undatedCols: number
}

export interface TimelineAssignment {
    cols: number
    rows: number
    col: Int32Array
    row: Int32Array
    axis: TimelineAxis
}

function lowerBound(a: Float64Array, v: number) {
    let lo = 0, hi = a.length
    while (lo < hi) {
        const m = (lo + hi) >> 1
        if (a[m] < v) lo = m + 1
        else hi = m
    }
    return lo
}

function upperBound(a: Float64Array, v: number) {
    let lo = 0, hi = a.length
    while (lo < hi) {
        const m = (lo + hi) >> 1
        if (a[m] <= v) lo = m + 1
        else hi = m
    }
    return lo
}

// Position of a value on the axis, in columns: elapsed time and image count blended.
export function timePosition(axis: TimelineAxis, value: number, rank = lowerBound(axis.sorted, value)) {
    const n = axis.sorted.length
    if (!n) return 0
    const span = axis.hi - axis.lo + axis.step
    const linear = span > 0 ? (value - axis.lo) / span : 0.5
    const w = (1 - TIME_QUANTILE_SHARE) * linear + TIME_QUANTILE_SHARE * rank / n
    return Math.max(0, Math.min(1, w)) * axis.timeCols
}

// Least-squares fit of a non-decreasing sequence (pool adjacent violators).
function isotonic(t: Float64Array): Float64Array {
    const n = t.length
    const value = new Float64Array(n), weight = new Int32Array(n)
    let k = 0
    for (let i = 0; i < n; i++) {
        value[k] = t[i]
        weight[k] = 1
        while (k > 0 && value[k - 1] > value[k]) {
            const w = weight[k - 1] + weight[k]
            value[k - 1] = (value[k - 1] * weight[k - 1] + value[k] * weight[k]) / w
            weight[k - 1] = w
            k--
        }
        k++
    }
    const out = new Float64Array(n)
    for (let b = 0, i = 0; b < k; b++) for (let j = 0; j < weight[b]; j++) out[i++] = value[b]
    return out
}

/**
 * One cell per image, time along the columns and the projection's y along the rows.
 *
 * A column holds the images of one stretch of time, so its height is how many there are. Inside a
 * column the images keep their order along y and sit as close as they can to where y puts them.
 * Images sharing a value (a year) are spread over that value's width instead of piling into one
 * column. Images without a value go to a block after the dated ones, ordered by x then y.
 */
export function computeTimeline(times: ArrayLike<number>, xs: ArrayLike<number>, ys: ArrayLike<number>,
    density = 1.5): TimelineAssignment {
    const n = times.length
    const col = new Int32Array(n)
    const row = new Int32Array(n)
    const dated: number[] = [], undated: number[] = []
    for (let i = 0; i < n; i++) (Number.isFinite(times[i]) ? dated : undated).push(i)

    const sorted = Float64Array.from(dated, i => times[i]).sort()
    const d = dated.length
    const cells = Math.ceil(d * Math.max(1, density))
    const timeCols = d ? Math.max(1, Math.round(Math.sqrt(cells * TIME_ASPECT))) : 0
    const height = d ? Math.max(1, cells / timeCols) : 0
    let step = Infinity
    for (let i = 1; i < d; i++) if (sorted[i] > sorted[i - 1]) step = Math.min(step, sorted[i] - sorted[i - 1])
    if (!Number.isFinite(step)) step = 0
    const axis: TimelineAxis = { sorted, lo: d ? sorted[0] : 0, hi: d ? sorted[d - 1] : 0, step, timeCols, undatedCol: -1, undatedCols: 0 }

    let minY = Infinity, maxY = -Infinity
    for (const i of dated) {
        const y = ys[i]
        if (!Number.isFinite(y)) continue
        if (y < minY) minY = y
        if (y > maxY) maxY = y
    }
    const target = (i: number) => {
        const y = ys[i]
        if (!Number.isFinite(y) || !(maxY > minY)) return height / 2
        return (y - minY) / (maxY - minY) * height
    }

    // Images of a tie get evenly spread fractions of its width, in input order (deterministic).
    const byCol: number[][] = Array.from({ length: timeCols }, () => [])
    const seen = new Map<number, number>()
    for (const i of dated) {
        const t = times[i]
        const below = lowerBound(sorted, t)
        const above = upperBound(sorted, t)
        const ties = above - below
        const width = above < d ? Math.min(step, sorted[above] - t) : step
        const k = seen.get(t) ?? 0
        seen.set(t, k + 1)
        const spread = ties > 1 ? (k * GOLDEN) % 1 : 0.5
        const c = Math.floor(timePosition(axis, t + spread * width, below + spread * ties))
        byCol[Math.min(timeCols - 1, c)].push(i)
    }

    let minRow = Infinity, maxRow = -Infinity
    for (const members of byCol) {
        if (!members.length) continue
        members.sort((a, b) => (target(a) - target(b)) || (a - b))
        const m = members.length
        const shifted = new Float64Array(m)
        for (let j = 0; j < m; j++) shifted[j] = target(members[j]) - j
        const fit = isotonic(shifted)
        let prev = -Infinity
        for (let j = 0; j < m; j++) {
            const r = Math.max(Math.round(fit[j] + j), prev + 1)
            row[members[j]] = r
            prev = r
            if (r < minRow) minRow = r
            if (r > maxRow) maxRow = r
        }
    }
    byCol.forEach((members, c) => { for (const i of members) col[i] = c })
    for (const i of dated) row[i] -= minRow
    let rows = d ? maxRow - minRow + 1 : 0
    let cols = timeCols

    if (undated.length) {
        const u = undated.length
        const blockRows = Math.max(1, Math.min(rows || Math.ceil(Math.sqrt(u)), u))
        const blockCols = Math.ceil(u / blockRows)
        const perCol = Math.ceil(u / blockCols)
        const num = (v: number) => Number.isFinite(v) ? v : 0
        const byX = undated.slice().sort((a, b) => (num(xs[a]) - num(xs[b])) || (a - b))
        const start = d ? timeCols + UNDATED_GAP : 0
        const top = Math.floor((Math.max(rows, perCol) - perCol) / 2)
        for (let c = 0; c < blockCols; c++) {
            const chunk = byX.slice(c * perCol, (c + 1) * perCol).sort((a, b) => (num(ys[a]) - num(ys[b])) || (a - b))
            chunk.forEach((i, j) => {
                col[i] = start + c
                row[i] = top + j
            })
        }
        axis.undatedCol = start
        axis.undatedCols = blockCols
        cols = start + blockCols
        rows = Math.max(rows, perCol)
    }

    return { cols, rows, col, row, axis }
}

export interface MapTimeline extends MapGrid {
    axis: TimelineAxis
}

// Cell key of an image at one of its dates, when each date gets its own cell. Undated: the sha1.
export function dateKey(sha1: string, time: number) {
    return Number.isFinite(time) ? `${sha1}@${time}` : sha1
}

// Timeline over the points of a map ([sha1, x, y, ...]); `times` holds one value per entry, NaN
// for none. Without `point`, entry i is map point i and its cell is keyed by sha1. With it, entry
// j is map point point[j] and its cell is keyed by dateKey: an image can take several cells.
export function mapTimeline(data: any[], times: ArrayLike<number>, density = 1.5, point?: ArrayLike<number>): MapTimeline {
    const n = times.length
    const at = (j: number) => point ? point[j] : j
    const xs = new Float64Array(n), ys = new Float64Array(n)
    for (let j = 0; j < n; j++) {
        xs[j] = data[at(j) * 3 + 1]
        ys[j] = data[at(j) * 3 + 2]
    }
    const a = computeTimeline(times, xs, ys, density)
    const cells = new Map<string, number>()
    for (let j = 0; j < n; j++) {
        const sha1 = data[at(j) * 3]
        cells.set(point ? dateKey(sha1, times[j]) : sha1, a.row[j] * a.cols + a.col[j])
    }
    return { cols: a.cols, rows: a.rows, cells, axis: a.axis }
}

export type TimeKind = 'date' | 'number'

export interface TimeTick {
    value: number
    label: string
    // 0 for the coarsest step: an axis keeps the coarse ticks first, then fills in finer ones.
    level: number
}

const MAX_TICKS = 4000
const NICE = [5, 2.5, 2, 1]
const DAY_MS = 86400000

function yearStart(year: number, month = 0, day = 1) {
    const d = new Date(0)
    d.setUTCFullYear(year, month, day)
    d.setUTCHours(0, 0, 0, 0)
    return d.getTime()
}

// Nice steps from about the whole span down to `min`, coarsest first.
function niceSteps(span: number, min: number, whole: boolean) {
    const steps: number[] = []
    if (!(span > 0)) return steps
    for (let e = Math.ceil(Math.log10(span)); steps.length < 40; e--) {
        for (const m of NICE) {
            const s = Number((m * 10 ** e).toPrecision(12))
            if (s > span || (whole && !Number.isInteger(s))) continue
            if (s < min) return steps
            steps.push(s)
        }
    }
    return steps
}

function formatNumber(v: number, step: number) {
    const decimals = Math.max(0, Math.min(10, -Math.floor(Math.log10(step) + 1e-9)))
    return v.toFixed(decimals)
}

/**
 * Tick candidates over [lo, hi], each at the coarsest level it appears in. Dates (epoch ms) get
 * calendar ticks: years, then months, then days for short spans. Numbers get round values, no
 * finer than 1 when every value is a whole number.
 */
export function timeTicks(kind: TimeKind, lo: number, hi: number, integers = false): TimeTick[] {
    const ticks: TimeTick[] = []
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi < lo) return ticks
    const taken = new Set<number>()
    const add = (value: number, label: string, level: number) => {
        if (value < lo || value > hi || taken.has(value)) return
        taken.add(value)
        ticks.push({ value, label, level })
    }
    let level = 0

    if (kind === 'number') {
        const span = hi - lo || Math.abs(lo) || 1
        for (const step of niceSteps(span, integers ? 1 : span / 1000, integers)) {
            for (let v = Math.ceil(lo / step) * step; v <= hi && ticks.length < MAX_TICKS; v += step) {
                add(Number(v.toPrecision(12)), formatNumber(v, step), level)
            }
            level++
        }
        if (!ticks.length) add(lo, formatNumber(lo, 1), 0)
        return ticks
    }

    const y0 = new Date(lo).getUTCFullYear(), y1 = new Date(hi).getUTCFullYear()
    for (const step of niceSteps(Math.max(1, y1 - y0), 1, true)) {
        for (let y = Math.ceil(y0 / step) * step; y <= y1 && ticks.length < MAX_TICKS; y += step) add(yearStart(y), String(y), level)
        level++
    }
    if (hi - lo < 4 * 366 * DAY_MS) {
        for (const months of [6, 3, 1]) {
            for (let y = y0; y <= y1; y++) {
                for (let m = months; m < 12; m += months) add(yearStart(y, m), `${y}-${String(m + 1).padStart(2, '0')}`, level)
            }
            level++
        }
    }
    if (hi - lo < 120 * DAY_MS) {
        for (const days of [7, 1]) {
            for (let t = Math.ceil(lo / DAY_MS) * DAY_MS; t <= hi && ticks.length < MAX_TICKS; t += DAY_MS) {
                const date = new Date(t)
                if (date.getUTCDate() === 1) continue
                if (days === 7 && (date.getUTCDate() - 1) % 7) continue
                add(t, date.toISOString().slice(0, 10), level)
            }
            level++
        }
    }
    return ticks
}
