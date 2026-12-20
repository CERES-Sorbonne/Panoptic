// Screen geometry of the dendro view: how many cells fit the box, their size and where the grid starts.

export interface Screen { MW: number; MH: number; W: number; H: number; cs: number; offX: number; offY: number; hx: number; hy: number; gap: number }

// wholeCells: only whole cells, stretched a little to fill the box. Otherwise enough cells to cover the box (edge cells are cut).
export function computeScreen(width: number, height: number, cellSize: number, gap: number, wholeCells: boolean): Screen {
    // at least 3 × 3 cells, even in a tiny box (a 1-cell map would only hold the group itself)
    const size = Math.max(16, Math.min(cellSize, width / 3, height / 3))
    const oddDown = (k: number) => Math.max(3, k % 2 ? k : k - 1)
    const MW = oddDown(Math.floor(width / size))
    const MH = oddDown(Math.floor(height / size))
    let W: number, H: number, cs = size
    if (wholeCells) {
        W = MW
        H = MH
        cs = Math.min(width / W, height / H)
    } else {
        const odd = (k: number) => (k % 2 ? k : k + 1)
        W = odd(Math.ceil(width / size))
        H = odd(Math.ceil(height / size))
    }
    return {
        MW, MH, W, H, cs, gap,
        offX: (width - W * cs) / 2,
        offY: (height - H * cs) / 2,
        hx: (W - 1) / 2,
        hy: (H - 1) / 2,
    }
}

// The screen cell under a box point, as an offset from the centre cell, or null outside the grid.
export function cellAt(s: Screen, x: number, y: number): [number, number] | null {
    const cx = Math.floor((x - s.offX) / s.cs)
    const cy = Math.floor((y - s.offY) / s.cs)
    return cx < 0 || cy < 0 || cx >= s.W || cy >= s.H ? null : [cx - s.hx, cy - s.hy]
}

// The box position of screen cell i (row-major), inset by half the gap on each side.
export function cellRect(s: Screen, i: number): { left: number; top: number; size: number } {
    return {
        left: s.offX + (i % s.W) * s.cs + s.gap / 2,
        top: s.offY + Math.floor(i / s.W) * s.cs + s.gap / 2,
        size: s.cs - s.gap,
    }
}
