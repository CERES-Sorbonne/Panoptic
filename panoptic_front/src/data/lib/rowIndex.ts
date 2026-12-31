/**
 * Indexes between two kinds of rows. Pure functions over typed arrays, so they run headless in
 * the test suite.
 *
 * - The parent index maps each instance slot to the slot of its cover (its first content) in the
 *   content rows, and each subcontent slot to the slot of its content (-1: not there). A content
 *   property on an instance row is read through it.
 * - The reverse (the children of a content) walks the chains of the child rows.
 */
import { PropertyMode, isField } from '../models'
import type { RowKind } from '../api/projectApi'

export type { RowKind }

type Applicable = { id?: number, mode?: PropertyMode, systemKey?: string }

/**
 * Does a property have values on rows of this kind? An instance has everything, the content
 * properties being those of its cover. A content or a subcontent has no instance property, and
 * the backend fills the built-in properties of the contents only.
 */
export function propertyApplies(kind: RowKind, prop: Applicable): boolean {
    if (kind === 'instance') return true
    if (prop.mode === PropertyMode.instance) return false
    return kind === 'content' || !prop.systemKey || isField(prop.id as number)
}

/**
 * A filter on a property these rows do not have (an instance property on content rows), or a group
 * of such filters only. It is skipped, not read as empty: it neither narrows an AND group nor
 * counts as a branch of an OR group.
 */
export interface FilterLike { isGroup?: boolean, filters?: FilterLike[], propertyId?: number }
export function isSkippedFilter(kind: RowKind, f: FilterLike, properties: Record<number, Applicable>): boolean {
    if (f.isGroup) {
        const children = f.filters ?? []
        return children.length > 0 && children.every(c => isSkippedFilter(kind, c, properties))
    }
    const prop = properties[f.propertyId as number]
    return !!prop && !propertyApplies(kind, prop)
}

/** Child slot → slot of its parent, by the parent's id (-1: no such row). */
export function buildParentIndex<K>(parentKeys: ArrayLike<K | null>, n: number, slotOf: (key: K) => number | undefined): Int32Array {
    const index = new Int32Array(n)
    for (let s = 0; s < n; s++) {
        const key = parentKeys[s]
        index[s] = key == null ? -1 : (slotOf(key) ?? -1)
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
export function selectionUp(mask: Uint8Array, n: number, parent: Int32Array, deleted?: Uint8Array): number[] {
    const seen = new Set<number>()
    for (let s = 0; s < n; s++) {
        if (mask[s] !== 1 || deleted?.[s]) continue
        const p = parent[s]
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
 * Carry a selection from one level to the other: a child level → its parent contents (`parent`,
 * the parent index of the child rows), contents → all their children (`childrenOf`, on the child
 * rows). The target selection is replaced and the source one cleared. Returns the number of
 * rows selected on the target.
 */
export function moveSelection(src: SelectableRows, dst: SelectableRows, up: boolean,
                              parent: () => Int32Array, childrenOf: (contentId: number) => number[],
                              ns = 'global'): number {
    const mask = src.selectionMask(ns)
    dst.ensureNamespace(ns)
    dst.clearSelection(ns)
    if (!mask) return 0
    const slots = up
        ? selectionUp(mask, src.slotCount(), parent(), src.deletedMask())
        : selectionDown(mask, src.slotCount(), src.instanceIds(), childrenOf, src.deletedMask())
    if (slots.length) dst.select(slots, ns)
    src.clearSelection(ns)
    return slots.length
}

/**
 * The moves a selection takes from one level to another, each between a child level and the
 * contents: instance ↔ subcontent goes through the contents (instances → their covers → their
 * subcontents, and back).
 */
export function selectionPath(from: RowKind, to: RowKind): { from: RowKind, to: RowKind }[] {
    if (from === to) return []
    if (from === 'content' || to === 'content') return [{ from, to }]
    return [{ from, to: 'content' }, { from: 'content', to }]
}
