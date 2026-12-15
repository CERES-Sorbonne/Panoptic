/**
 * Indexes between two row levels (opti/sql-changes.md §7). Pure functions over typed arrays, so
 * they run headless in the test suite.
 *
 * - The cover index maps each instance slot to the slot of its cover file in the file rows
 *   (-1: the file is not loaded). A file property on an instance row is read through it.
 * - The reverse (the instance slots of a file) walks the instance rows' sha1 chains.
 * - Subimage rows have the same parent index (subimage slot → slot of its file); their file
 *   property values are their own, not read through it.
 */
import { PropertyMode } from '../models'

export type RowKind = 'instance' | 'file' | 'subimage'

/**
 * Does a property have values on rows of this kind? File rows have no instance property.
 * Subimage rows have the user file properties only (no instance property, no system one).
 */
export function propertyApplies(kind: RowKind, mode: PropertyMode | undefined, systemKey?: string): boolean {
    if (kind === 'subimage') return mode === PropertyMode.sha1 && !systemKey
    return kind !== 'file' || mode !== PropertyMode.id
}

/**
 * A filter on a property these rows do not have (an instance property on file rows), or a group
 * of such filters only. It is skipped, not read as empty: it neither narrows an AND group nor
 * counts as a branch of an OR group.
 */
export interface FilterLike { isGroup?: boolean, filters?: FilterLike[], propertyId?: number }
export function isSkippedFilter(kind: RowKind, f: FilterLike, properties: Record<number, { mode?: PropertyMode, systemKey?: string }>): boolean {
    if (f.isGroup) {
        const children = f.filters ?? []
        return children.length > 0 && children.every(c => isSkippedFilter(kind, c, properties))
    }
    const prop = properties[f.propertyId as number]
    return !!prop && !propertyApplies(kind, prop.mode, prop.systemKey)
}

/** Is a property read on instance rows through the cover file (a view, not a copy)? */
export function readsThroughCover(kind: RowKind, mode: PropertyMode | undefined): boolean {
    return kind === 'instance' && mode === PropertyMode.sha1
}

/** Instance slot → file slot of its cover file, by a key both rows have (-1: no file row). */
export function buildCoverIndex<K>(coverKeys: ArrayLike<K | null>, n: number, fileSlotOf: (key: K) => number | undefined): Int32Array {
    const index = new Int32Array(n)
    for (let s = 0; s < n; s++) {
        const key = coverKeys[s]
        index[s] = key == null ? -1 : (fileSlotOf(key) ?? -1)
    }
    return index
}

/**
 * Chains of slots sharing a key: `head` gives the first slot of each key, `next[s]` the next
 * slot with the same key (-1 ends). Walking a chain costs its length, not a scan of every slot.
 */
export interface SlotChains<K> { head: Map<K, number>, next: Int32Array }

export function buildChains<K>(keys: ArrayLike<K | null>, n: number): SlotChains<K> {
    const head = new Map<K, number>()
    const next = new Int32Array(n)
    // Backwards, so each chain runs in slot order.
    for (let s = n - 1; s >= 0; s--) {
        const key = keys[s]
        if (key == null || (typeof key === 'number' && isNaN(key))) { next[s] = -1; continue }
        next[s] = head.get(key) ?? -1
        head.set(key, s)
    }
    return { head, next }
}

export function chainSlots<K>(chains: SlotChains<K>, key: K, skip?: Uint8Array): number[] {
    const slots: number[] = []
    for (let s = chains.head.get(key) ?? -1; s !== -1; s = chains.next[s]) if (!skip?.[s]) slots.push(s)
    return slots
}

/** Selected child slots → the parent slots they point to (each once). */
export function selectionUp(mask: Uint8Array, n: number, cover: Int32Array, deleted?: Uint8Array): number[] {
    const seen = new Set<number>()
    for (let s = 0; s < n; s++) {
        if (mask[s] !== 1 || deleted?.[s]) continue
        const p = cover[s]
        if (p >= 0) seen.add(p)
    }
    return [...seen]
}

/** Selected parent slots → the slots of their children. */
export function selectionDown(mask: Uint8Array, n: number, parentIds: Int32Array,
                              childrenOf: (parentId: number) => number[], deleted?: Uint8Array): number[] {
    const slots: number[] = []
    for (let s = 0; s < n; s++) {
        if (mask[s] !== 1 || deleted?.[s]) continue
        for (const c of childrenOf(parentIds[s])) slots.push(c)
    }
    return slots
}

/** The part of a row store a selection conversion touches. */
export interface SelectableRows {
    slotCount(): number
    instanceIds(): Int32Array
    deletedMask(): Uint8Array
    selectionMask(ns?: string): Uint8Array | undefined
    ensureNamespace(ns: string): unknown
    clearSelection(ns?: string): void
    select(slots: number[], ns?: string): void
}

/**
 * Carry a selection from one level to the other: a child level → its parent files (`cover`,
 * the child rows' parent index), files → all their children (`childrenOf`, on the child
 * rows). The target selection is replaced and the source one cleared. Returns the number of
 * rows selected on the target.
 */
export function moveSelection(src: SelectableRows, dst: SelectableRows, up: boolean,
                              cover: () => Int32Array, childrenOf: (fileId: number) => number[],
                              ns = 'global'): number {
    const mask = src.selectionMask(ns)
    dst.ensureNamespace(ns)
    dst.clearSelection(ns)
    if (!mask) return 0
    const slots = up
        ? selectionUp(mask, src.slotCount(), cover(), src.deletedMask())
        : selectionDown(mask, src.slotCount(), src.instanceIds(), childrenOf, src.deletedMask())
    if (slots.length) dst.select(slots, ns)
    src.clearSelection(ns)
    return slots.length
}

/**
 * The moves a selection takes from one level to another, each between a child level and the
 * file level: instance ↔ subimage goes through the files (instances → cover files → their
 * subimages, and back).
 */
export function selectionPath(from: RowKind, to: RowKind): { from: RowKind, to: RowKind }[] {
    if (from === to) return []
    if (from === 'file' || to === 'file') return [{ from, to }]
    return [{ from, to: 'file' }, { from: 'file', to }]
}
