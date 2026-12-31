import type { CardView } from '@/core/group/types'
import { Group } from "@/core/GroupManager"
import { Instance } from "@/data/models"

export interface ScrollerLine {
    id: string | number
    type: string
    groupId?: number
    data?: any
    index?: number
    depth?: number
    size: number
}

export interface GroupLine extends ScrollerLine {
    data: Group
    nbClusters: number
}

// An image (or image pile) line of the tree: positions [start, start + count) of leaf `groupId` —
// slot indices in a flat leaf, pile indices in a piled one. No images or iterators: the line
// component makes those for the lines on screen (see tree/treeLines.ts), so building the lines
// costs nothing per image.
export interface ImageLine extends ScrollerLine {
    groupId: number
    start: number
    count: number
    imageSize: number
    emptyCount: number
    // Per-column inner (image) widths, precomputed by the scroller so the cells add up to
    // exactly the line width. Length == cells-per-line; leading columns may be 1px wider to
    // absorb the flooring remainder. Indexed by column, so empty trailing slots reuse the
    // same entry as the column they sit under.
    cardWidths: number[]
}

export interface RowLine extends ScrollerLine {
    data: Instance,
}

// A image pile row in the grid. `data` is a lightweight handle into the leaf's pile
// overlay (no per-pile Group is materialized anymore).
export interface PileHandle {
    groupId: number
    pileIndex: number
    slots: number[]
}

export interface PileRowLine extends ScrollerLine {
    data: PileHandle
}

// Same range line, type 'piles': positions are the leaf's piles.
export type ScrollerPileLine = ImageLine

// How a group card renders its images: one representative image, or a mosaic of the first few —
// either one large image on the left half plus a grid on the right ('mosaic'), or a plain
// uniform grid over the whole card ('mosaic-large').
export type GroupViewMode = CardView

// Each mosaic mode's grid (columns × rows) and whether a large image takes the left half, hence
// how many images a card shows: (big ? 1 : 0) + cols * rows. Shared by the scroller (image
// preloading) and the card layout.
export const MOSAIC_GRID: Record<GroupViewMode, { big: boolean, cols: number, rows: number }> = {
    'single': { big: false, cols: 0, rows: 0 },
    'mosaic': { big: true, cols: 1, rows: 2 },
    'mosaic-large': { big: false, cols: 3, rows: 3 },
}

// The modes as menus offer them: icon, and label key under main.group.
export const VIEW_MODES: { mode: GroupViewMode, icon: string, label: string }[] = [
    { mode: 'single', icon: 'bi-square', label: 'mode_single' },
    { mode: 'mosaic', icon: 'bi-layout-sidebar-inset-reverse', label: 'mode_mosaic' },
    { mode: 'mosaic-large', icon: 'bi-grid-3x3-gap', label: 'mode_mosaic_large' },
]

export function mosaicSlotCount(mode: GroupViewMode): number {
    const g = MOSAIC_GRID[mode] ?? MOSAIC_GRID.single
    if (!g.cols || !g.rows) return 1
    return (g.big ? 1 : 0) + g.cols * g.rows
}

export interface ClusterLine extends ScrollerLine {
    data: { group: Group, slot: number }[]
    imageSize: number
    emptyCount: number
    // Per-column inner (image) widths, precomputed by the scroller so the cards add
    // up to exactly the line width. Length == cards-per-line; the leading columns may
    // be 1px wider to absorb the flooring remainder. Indexed by column, so empty
    // trailing slots reuse the same entry as the column they sit under.
    cardWidths: number[]
}
