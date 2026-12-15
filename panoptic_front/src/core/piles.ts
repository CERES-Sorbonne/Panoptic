/**
 * Piles: the cards of a group level drawn as cards (GroupState.cards).
 *
 * The card level is not built as Group objects: one Group per sha1 does not scale. A leaf's
 * slots stay a flat array, and the cards are a permutation (`order`) plus per-card boundaries
 * (`bounds`). A card is a run of slots that share the same key.
 *
 * Pure and store-agnostic: it takes the leaf's slots and a key per slot.
 */

export interface PileData {
    // The leaf's slots, reordered so slots with the same key are contiguous.
    order: number[]
    // First index of each pile within `order`; `bounds.length === numPiles + 1` with
    // `bounds[bounds.length - 1] === order.length`, so pile k is order[bounds[k]..bounds[k+1]].
    bounds: number[]
}

// How piles are ordered within their leaf:
// - first: by the position of their first slot, so the leaf keeps its sort order
// - size: by number of slots; ties keep the first-slot order
export type PileSort = 'first' | 'size'

export interface PileOptions {
    sort?: PileSort
    // 1 ascending, -1 descending (SortDirection values). Applies to 'size' only.
    direction?: number
}

/**
 * Build the pile layout for a leaf.
 * `keyOf(slot)` gives the slot's key. A slot whose key is null gets its own pile: it cannot be
 * known to share a value with anything. It is never dropped, so `order` stays a permutation of
 * `slots` and the display order stays aligned with the group's membership.
 * Returns undefined only for an empty leaf. A leaf where every key differs still gets a layout
 * of single-slot piles, so every leaf of a card level renders through the same pile path.
 */
export function computePiles(slots: number[], keyOf: (slot: number) => string | null, opts: PileOptions = {}): PileData | undefined {
    if (slots.length === 0) return undefined

    const bucketOf = new Map<string, number[]>()
    const piles: number[][] = []
    for (const s of slots) {
        const key = keyOf(s)
        if (key === null) {
            piles.push([s])
            continue
        }
        let bucket = bucketOf.get(key)
        if (!bucket) {
            bucket = []
            bucketOf.set(key, bucket)
            piles.push(bucket)
        }
        bucket.push(s)
    }

    if (opts.sort === 'size') {
        const dir = opts.direction ?? -1
        // Array.prototype.sort is stable, so equal sizes keep the first-slot order.
        piles.sort((a, b) => (a.length - b.length) * dir)
    }

    const order = new Array<number>(slots.length)
    const bounds = new Array<number>(piles.length + 1)
    let pos = 0
    for (let k = 0; k < piles.length; k++) {
        bounds[k] = pos
        for (const s of piles[k]) order[pos++] = s
    }
    bounds[piles.length] = pos

    return { order, bounds }
}

/**
 * Piles keyed by sha1. A slot with no sha1 is an invariant breach (sha1 is written at instance
 * creation). It is piled alone and reported once per call with console.warn, not thrown: this
 * runs inside synchronous structural edits that would otherwise be left half-applied.
 */
export function computeSha1Piles(slots: number[], sha1s: (string | null)[], instanceIds?: Int32Array, opts?: PileOptions): PileData | undefined {
    let missing = 0
    let firstMissing = -1
    const pile = computePiles(slots, s => {
        const sha1 = sha1s[s]
        if (sha1) return sha1
        missing++
        if (firstMissing < 0) firstMissing = s
        return null
    }, opts)
    if (missing > 0) {
        const who = instanceIds ? ` (instance ${instanceIds[firstMissing]})` : ''
        console.warn(`sha1 pile: ${missing}/${slots.length} slot(s) have no sha1, `
            + `e.g. slot ${firstMissing}${who}; each is piled alone`)
    }
    return pile
}

/**
 * The pile key of a property value. Empty values share one key, like the "none" group of a
 * group-by. A list (tags) keys by its sorted members, so a card holds one exact set.
 */
export function pileKey(value: any): string {
    if (value === null || value === undefined || (typeof value === 'number' && Number.isNaN(value))) return '\u0000'
    if (value instanceof Date) return 'd' + value.getTime()
    if (Array.isArray(value)) return value.length === 0 ? '\u0000' : 'l' + [...value].sort().join(',')
    return typeof value === 'number' ? 'n' + value : 's' + String(value)
}

/** Number of piles described by a PileData. */
export function pileCount(pile: PileData): number {
    return pile.bounds.length - 1
}

/** Slots of pile k (a view into order via bounds). */
export function pileSlots(pile: PileData, k: number): number[] {
    return pile.order.slice(pile.bounds[k], pile.bounds[k + 1])
}

/** Pile index that contains `slot`, or -1 if the slot is not in this pile layout. */
export function pileIndexOfSlot(pile: PileData, slot: number): number {
    const offset = pile.order.indexOf(slot)
    if (offset < 0) return -1
    const { bounds } = pile
    for (let k = 0; k < bounds.length - 1; k++) {
        if (offset < bounds[k + 1]) return k
    }
    return bounds.length - 2
}
