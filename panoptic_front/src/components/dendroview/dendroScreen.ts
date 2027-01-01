// Screen geometry of the dendro view: how many cells fit the box, their size and where the grid starts.

export interface Screen { MW: number; MH: number; W: number; H: number; cs: number; cw: number; ch: number; offX: number; offY: number; hx: number; hy: number; gap: number }

// wholeCells: only whole cells, stretched on each axis to fill the box (cw × ch, not square). Otherwise enough cells to cover the box (edge cells are cut).
export function computeScreen(width: number, height: number, cellSize: number, gap: number, wholeCells: boolean): Screen {
    // at least 3 × 3 cells, even in a tiny box (a 1-cell map would only hold the group itself)
    const size = Math.max(16, Math.min(cellSize, width / 3, height / 3))
    const oddDown = (k: number) => Math.max(3, k % 2 ? k : k - 1)
    const MW = oddDown(Math.floor(width / size))
    const MH = oddDown(Math.floor(height / size))
    let W: number, H: number, cw = size, ch = size
    if (wholeCells) {
        W = MW
        H = MH
        cw = width / W
        ch = height / H
    } else {
        const odd = (k: number) => (k % 2 ? k : k + 1)
        W = odd(Math.ceil(width / size))
        H = odd(Math.ceil(height / size))
    }
    return {
        MW, MH, W, H, cs: Math.max(cw, ch), cw, ch, gap,
        offX: (width - W * cw) / 2,
        offY: (height - H * ch) / 2,
        hx: (W - 1) / 2,
        hy: (H - 1) / 2,
    }
}

// A whole map fitted to the box: its cols × rows cells stretch to fill the box, even sides
// allowed (the anchor cell is the top/left one of the middle pair).
export function fitScreen(width: number, height: number, cols: number, rows: number, gap: number): Screen {
    const W = Math.max(1, cols), H = Math.max(1, rows)
    const cw = width / W, ch = height / H
    return {
        MW: W, MH: H, W, H, cs: Math.max(cw, ch), cw, ch, gap,
        offX: 0, offY: 0,
        hx: Math.floor((W - 1) / 2),
        hy: Math.floor((H - 1) / 2),
    }
}

// The screen cell under a box point, as an offset from the centre cell, or null outside the grid.
export function cellAt(s: Screen, x: number, y: number): [number, number] | null {
    const cx = Math.floor((x - s.offX) / s.cw)
    const cy = Math.floor((y - s.offY) / s.ch)
    return cx < 0 || cy < 0 || cx >= s.W || cy >= s.H ? null : [cx - s.hx, cy - s.hy]
}

// The box position of screen cell i (row-major), inset by half the gap on each side.
export function cellRect(s: Screen, i: number): { left: number; top: number; width: number; height: number } {
    return {
        left: s.offX + (i % s.W) * s.cw + s.gap / 2,
        top: s.offY + Math.floor(i / s.W) * s.ch + s.gap / 2,
        width: s.cw - s.gap,
        height: s.ch - s.gap,
    }
}
