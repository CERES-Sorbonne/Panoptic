export interface TimeAxisGrid {
    cols: number
    cellSize: number
    // x in columns (0 = left edge of the timeline), coarsest levels first.
    ticks: { x: number, label: string, level: number }[]
    // Columns of the undated block, and its caption.
    undated: { x0: number, x1: number, label: string } | null
}

const BAND_PX = 26
// Two ticks are never closer than this on screen (px).
const MIN_TICK_PX = 70
const MAX_TICKS = 80

/**
 * Time axis of the timeline layout: a band along the bottom of the map, its ticks following the
 * camera, finer ticks filling in as the zoom makes room.
 */
export class TimeAxisLayer {
    private band: HTMLDivElement
    private ticks: HTMLDivElement[] = []
    private undated: HTMLDivElement
    private grid: TimeAxisGrid | null = null
    private viewKey = ''

    constructor(container: HTMLElement) {
        if (getComputedStyle(container).position === 'static') container.style.position = 'relative'
        this.band = document.createElement('div')
        Object.assign(this.band.style, {
            position: 'absolute', left: '0', right: '0', bottom: '0', height: BAND_PX + 'px', overflow: 'hidden',
            pointerEvents: 'none', display: 'none', background: 'rgba(255, 255, 255, 0.9)',
            borderTop: '1px solid rgba(0, 0, 0, 0.15)', font: '500 11px/1 system-ui, sans-serif', color: '#3b3f45',
        })
        this.undated = document.createElement('div')
        Object.assign(this.undated.style, {
            position: 'absolute', top: '0', height: '100%', display: 'none', alignItems: 'center', justifyContent: 'center',
            fontStyle: 'italic', color: '#6b7078', borderLeft: '1px dashed rgba(0, 0, 0, 0.25)', whiteSpace: 'nowrap',
        })
        this.band.appendChild(this.undated)
        container.appendChild(this.band)
    }

    public setGrid(grid: TimeAxisGrid | null) {
        this.grid = grid
        this.viewKey = ''
        this.band.style.display = grid ? 'block' : 'none'
    }

    public update(view: { minX: number, maxX: number }, width: number) {
        const grid = this.grid
        if (!grid || !width) return
        const key = `${view.minX},${view.maxX},${width}`
        if (key === this.viewKey) return
        this.viewKey = key

        const pxPerWorld = width / (view.maxX - view.minX)
        const toPx = (x: number) => ((x - grid.cols / 2) * grid.cellSize - view.minX) * pxPerWorld

        // Kept x positions, sorted, to test the spacing with a binary search.
        const kept: number[] = []
        const shown: { px: number, label: string }[] = []
        for (const tick of grid.ticks) {
            if (shown.length >= MAX_TICKS) break
            const px = toPx(tick.x)
            if (px < -MIN_TICK_PX || px > width + MIN_TICK_PX) continue
            let lo = 0, hi = kept.length
            while (lo < hi) {
                const m = (lo + hi) >> 1
                if (kept[m] < px) lo = m + 1
                else hi = m
            }
            if ((lo > 0 && px - kept[lo - 1] < MIN_TICK_PX) || (lo < kept.length && kept[lo] - px < MIN_TICK_PX)) continue
            kept.splice(lo, 0, px)
            shown.push({ px, label: tick.label })
        }
        shown.forEach((t, i) => this.showTick(i, t.px, t.label))
        for (let i = shown.length; i < this.ticks.length; i++) this.ticks[i].style.display = 'none'

        const u = grid.undated
        if (u) {
            const x0 = toPx(u.x0), x1 = toPx(u.x1)
            Object.assign(this.undated.style, { display: 'flex', left: Math.round(x0) + 'px', width: Math.max(0, Math.round(x1 - x0)) + 'px' })
            if (this.undated.textContent !== u.label) this.undated.textContent = u.label
        } else {
            this.undated.style.display = 'none'
        }
    }

    private showTick(i: number, px: number, label: string) {
        let el = this.ticks[i]
        if (!el) {
            el = document.createElement('div')
            Object.assign(el.style, {
                position: 'absolute', left: '0', top: '0', height: '100%', borderLeft: '1px solid rgba(0, 0, 0, 0.4)',
                paddingLeft: '4px', display: 'flex', alignItems: 'center', whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums',
            })
            this.band.appendChild(el)
            this.ticks[i] = el
        }
        if (el.textContent !== label) el.textContent = label
        el.style.transform = `translateX(${Math.round(px)}px)`
        el.style.display = 'flex'
    }

    public dispose() {
        this.band.remove()
    }
}
