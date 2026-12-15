/**
 * Layout of a mosaic card: the first images of a group, as an optional big image on the left half
 * plus the others gridded into the space left. The shape comes from the mode (MOSAIC_GRID).
 *
 * Pure: it takes slots and a box, and gives tile sizes in px that add up to EXACTLY the box (the
 * leftover pixels of each floor go to the last column / row).
 */
import { GroupViewMode, MOSAIC_GRID, mosaicSlotCount } from '@/components/scrollers/types'

export const MOSAIC_GAP = 2

export interface MosaicTile { slot: number, width: number, height: number }

export interface MosaicLayout {
    // The mode drawn, after the fallback for small boxes.
    mode: GroupViewMode
    big: MosaicTile | null
    gridWidth: number
    tiles: MosaicTile[]
    // Images of the group the card does not show (drawn as "+N" on the last tile).
    hidden: number
}

// Densest first: a box too small for a mode tries the next one.
const FALLBACK: GroupViewMode[] = ['mosaic-large', 'mosaic', 'single']

/**
 * `slots` are the group's first images (at least as many as the mode shows), `total` its image
 * count. Returns null when there is no mosaic to draw: single mode, a group with one image, or a
 * box where every mosaic mode would have tiles smaller than `minTile` px.
 */
export function mosaicLayout(slots: number[], total: number, mode: GroupViewMode, width: number, height: number, minTile = 0): MosaicLayout | null {
    for (let i = Math.max(0, FALLBACK.indexOf(mode)); i < FALLBACK.length; i++) {
        const layout = layoutFor(slots, total, FALLBACK[i], width, height)
        if (!layout) return null
        const all = layout.big ? [layout.big, ...layout.tiles] : layout.tiles
        if (all.every(t => t.width >= minTile && t.height >= minTile)) return layout
    }
    return null
}

function layoutFor(all: number[], total: number, mode: GroupViewMode, width: number, h: number): MosaicLayout | null {
    const grid = MOSAIC_GRID[mode] ?? MOSAIC_GRID.single
    if (!grid.cols || !grid.rows) return null
    const slots = all.slice(0, mosaicSlotCount(mode))
    if (slots.length < 2) return null

    // With a large image the grid gets the right half; without one it spans the whole card.
    const leftW = grid.big ? Math.floor((width - MOSAIC_GAP) / 2) : 0
    const rightW = grid.big ? width - MOSAIC_GAP - leftW : width

    // Shrink the grid to what the group actually has, so a small group fills its space instead
    // of leaving holes: as many columns as fit its images, and only the rows it needs.
    const rest = grid.big ? slots.length - 1 : slots.length
    const cols = Math.min(grid.cols, rest)
    const rows = Math.min(grid.rows, Math.ceil(rest / cols))

    const rowBase = Math.floor((h - MOSAIC_GAP * (rows - 1)) / rows)
    const rowLast = h - MOSAIC_GAP * (rows - 1) - rowBase * (rows - 1)

    return {
        mode,
        big: grid.big ? { slot: slots[0], width: leftW, height: h } : null,
        gridWidth: rightW,
        hidden: Math.max(0, total - slots.length),
        tiles: (grid.big ? slots.slice(1) : slots).map((slot, i) => {
            const c = i % cols, r = Math.floor(i / cols)
            // A short last row shares the width between its own tiles, so it fills the width
            // instead of leaving a hole beside it.
            const inRow = r === rows - 1 ? rest - cols * r : cols
            const base = Math.floor((rightW - MOSAIC_GAP * (inRow - 1)) / inRow)
            return {
                slot,
                width: c === inRow - 1 ? rightW - MOSAIC_GAP * (inRow - 1) - base * (inRow - 1) : base,
                height: r === rows - 1 ? rowLast : rowBase,
            }
        }),
    }
}
