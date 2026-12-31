/**
 * Headless stand-in for @/data/stores/columnStore.
 *
 * The real store is a pinia store that pulls in the router and axios, so the suite aliases this
 * module over it (see build.mjs). It keeps the surface the group engine actually touches:
 * the slot table (ids / hashes / slotMap), raw column buffers so a real group() can bucket by a
 * property value, and the namespaced selection masks GroupNavigator writes to.
 */

import { FieldId } from '@/data/models'
import { stripTagIds } from '@/data/lib/columns'
import { buildChains, buildParentIndex, chainSlots, moveSelection, propertyApplies, selectionPath } from '@/data/lib/rowIndex'

type Column = any[]

/**
 * One headless row store. The real module has two (instance rows, content rows); both start
 * their ids at 1000 here, so a test can check that the two never mix.
 */
/** Id of the hash field in every stub row store. */
export const HASH_PROP_ID = FieldId.hash

// The content id of a hash, the same in every stub store (the real stores read it from the
// rows: an instance's cover, else the row's own id).
const contentIdsByHash = new Map<string, number>()
/** The content id the stub stores give the rows of this hash. */
export function contentIdOf(hash: string): number {
    let c = contentIdsByHash.get(hash)
    if (c === undefined) { c = contentIdsByHash.size + 1; contentIdsByHash.set(hash, c) }
    return c
}

function makeRowStub(rowKind: 'instance' | 'content' | 'subcontent') {

    const state = {
        ids: new Int32Array(0),
        hashes: [] as (string | null)[],
        cols: {} as { [propId: number]: Column },
        slotMap: new Map<number, number>(),
        epoch: 1,
        masks: new Map<string, Set<number>>(),
        ticks: {} as { [ns: string]: number },
        // Instance rows: per slot the id of the content (its cover, or what it is a part of), and
        // the properties read through it from the content rows (views).
        parentIds: new Int32Array(0),
        views: new Set<number>(),
        // Subcontent rows: x0, y0, x1, y1 per slot.
        boxes: [] as number[][],
    }

    // Cover index: child slot → content slot, through the content stub's slot map.
    const coverIndex = () => {
        return buildParentIndex<number>(state.parentIds, state.ids.length, id => contentRows.columnStub.slotMap.get(id))
    }

    const maskOf = (ns: string) => {
        let m = state.masks.get(ns)
        if (!m) { m = new Set<number>(); state.masks.set(ns, m) }
        return m
    }

    const columnStub = {
        rowKind,
        // The hash field's id: a card level on it piles by content.
        systemProps: { INSTANCE_ID: null, HASH: HASH_PROP_ID },
        // ── slot table ───────────────────────────────────────────────────────────
        slotMap: state.slotMap,
        instanceIds() { return state.ids },
        contentIds() { return new Int32Array(state.hashes.map(h => h ? contentIdOf(h) : -1)) },
        contentOf(slot: number) { const h = state.hashes[slot]; return h ? contentIdOf(h) : null },
        getInstancesByContent(contentId: number) {
            const ids: number[] = []
            state.hashes.forEach((h, s) => { if (h && contentIdOf(h) === contentId) ids.push(state.ids[s]) })
            return ids
        },
        slotCount() { return state.ids.length },
        slotEpoch() { return state.epoch },

        // ── columns ──────────────────────────────────────────────────────────────
        getRawBuffer(propId: number) { return state.views.has(propId) ? undefined : state.cols[propId] },
        rawColumn(propId: number) {
            if (state.views.has(propId)) return { buf: contentRows.columnStub.getRawBuffer(propId), index: coverIndex() }
            return { buf: state.cols[propId], index: null }
        },
        coverIndex,
        parentOf(slot: number) { return rowKind === 'subcontent' ? state.parentIds[slot] || null : null },
        foldersOf(_slot: number): number[] { return [] },
        boxOf(slot: number) {
            const c = state.boxes[slot]
            return rowKind === 'subcontent' && c ? { x0: c[0], y0: c[1], x1: c[2], y1: c[3] } : null
        },
        childrenOf(contentId: number) { return chainSlots(buildChains<number>(state.parentIds, state.ids.length), contentId) },
        deletedMask() { return new Uint8Array(state.ids.length) },
        selectionMask(ns = 'global') {
            const m = new Uint8Array(state.ids.length)
            for (const s of maskOf(ns)) m[s] = 1
            return m
        },
        // Faithful to the real store, and this divergence is the whole point of A1: a numeric
        // column stores "unset" as NaN in the buffer getRawBuffer hands out, while readSlot maps
        // that same slot to null. The full rebuild reads the buffer, the incremental update reads
        // readSlot, so both spellings must key to the same group.
        readSlot(propId: number, slot: number): any {
            if (state.views.has(propId)) {
                const f = coverIndex()[slot]
                return f < 0 ? null : contentRows.columnStub.readSlot(propId, f)
            }
            const v = state.cols[propId]?.[slot]
            if (v === undefined) return null
            if (typeof v === 'number' && Number.isNaN(v)) return null
            return v
        },
        async requireFullColumn(_propId: number) { /* everything is already in memory here */ },
        async requireTagInverted(_propId: number) { },

        // ── selection ────────────────────────────────────────────────────────────
        ensureNamespace(ns: string) { maskOf(ns); if (state.ticks[ns] === undefined) state.ticks[ns] = 0 },
        clearSelection(ns = 'global') { maskOf(ns).clear() },
        select(slots: number[], ns = 'global') { const m = maskOf(ns); for (const s of slots) m.add(s) },
        deselect(slots: number[], ns = 'global') { const m = maskOf(ns); for (const s of slots) m.delete(s) },
        selectIds(ids: number[], ns = 'global') {
            const m = maskOf(ns)
            for (const id of ids) { const s = state.slotMap.get(id); if (s !== undefined) m.add(s) }
        },
        deselectIds(ids: number[], ns = 'global') {
            const m = maskOf(ns)
            for (const id of ids) { const s = state.slotMap.get(id); if (s !== undefined) m.delete(s) }
        },
        isSelected(slot: number, ns = 'global') { return maskOf(ns).has(slot) },
        isSelectedId(id: number, ns = 'global') {
            const s = state.slotMap.get(id)
            return s === undefined ? false : maskOf(ns).has(s)
        },
        selectedCount(ns = 'global') { return maskOf(ns).size },
        selectionTick(ns = 'global') { return state.ticks[ns] ?? 0 },
        selection: {},
    }

    // ── test-side controls ───────────────────────────────────────────────────────

    /** Reset the whole store: `n` slots with instance ids 1000..1000+n and hashes 'h0'..'hn'. */
    function setSlots(n: number) {
        state.ids = new Int32Array(Array.from({ length: n }, (_, i) => 1000 + i))
        state.hashes = Array.from({ length: n }, (_, i) => 'h' + i)
        state.cols = {}
        state.slotMap.clear()
        for (let i = 0; i < n; i++) state.slotMap.set(1000 + i, i)
        state.masks.clear()
        state.ticks = {}
        state.parentIds = new Int32Array(n)
        state.views.clear()
        state.epoch++
    }

    function setBoxes(boxes: number[][]) { state.boxes = boxes.map(c => c.slice()) }

    /** The content of each slot (cover, or whole image), and the properties read through it. */
    function setCover(contentIds: number[], viewProps: number[] = []) {
        state.parentIds = new Int32Array(contentIds)
        state.views = new Set(viewProps)
    }

    /** Reset the store from an explicit hash-per-slot list (duplicates and nulls welcome). */
    function setHashes(hashes: (string | null)[]) {
        setSlots(hashes.length)
        state.hashes = hashes.slice()
    }

    function setColumn(propId: number, values: any[]) { state.cols[propId] = values.slice() }
    function setValue(propId: number, slot: number, value: any) { state.cols[propId][slot] = value }
    function selectedSlots(ns = 'global') { return [...maskOf(ns)].sort((a, b) => a - b) }
    function instanceIdOf(slot: number) { return state.ids[slot] }


    /**
     * Append `n` slots, the way the real store's addInstances does: ids continue where the last
     * batch stopped, the masks and columns are grown in place, and the epoch is NOT bumped (only a
     * project reset re-mints slots, and that is what invalidates a cluster container).
     * Returns the new slot indices.
     */
    function addSlots(n: number, hashes?: (string | null)[]): number[] {
        const start = state.ids.length
        const ids = new Int32Array(start + n)
        ids.set(state.ids)
        const added: number[] = []
        for (let i = 0; i < n; i++) {
            const slot = start + i
            const id = 1000 + slot
            ids[slot] = id
            state.slotMap.set(id, slot)
            state.hashes.push(hashes?.[i] ?? ('h' + slot))
            added.push(slot)
        }
        state.ids = ids
        for (const key of Object.keys(state.cols)) state.cols[Number(key)].length = start + n
        return added
    }

    /** setValue, but it mints the column when the property has never been written to. */
    function writeValue(propId: number, slot: number, value: any) {
        if (!state.cols[propId]) state.cols[propId] = new Array(state.ids.length).fill(undefined)
        state.cols[propId][slot] = value
    }

    /**
     * The column-side half of a tag delete, through the REAL `stripTagIds` the store calls — so the
     * D2 tests exercise the production scrub rather than a copy of it. Returns the instance ids
     * whose value changed, which is what removeTagIds hands dataStore for the dirty set.
     */
    function stripTagsInStub(propId: number, tagIds: number[]): number[] {
        const col = state.cols[propId]
        if (!col) return []
        const slots = stripTagIds(col as any, state.ids.length, new Set(tagIds))
        return slots.map(s => state.ids[s])
    }

    return { columnStub, setBoxes, setCover, setSlots, setHashes, setColumn, setValue, selectedSlots, instanceIdOf, addSlots, writeValue, stripTagsInStub }
}

const instanceRows = makeRowStub('instance')
/** The content row store (RowKind 'content') with its test-side controls. */
export const contentRows = makeRowStub('content')
/** The subcontent row store (RowKind 'subcontent'): `setCover` sets each subcontent's content. */
export const subcontentRows = makeRowStub('subcontent')

export const columnStub = instanceRows.columnStub
export const { setCover, setSlots, setHashes, setColumn, setValue, selectedSlots, instanceIdOf, addSlots, writeValue, stripTagsInStub } = instanceRows

export type RowKind = 'instance' | 'content' | 'subcontent'
export type RowStore = any
export function useColumnStore() { return columnStub as any }
export function useContentColumnStore() { return contentRows.columnStub as any }
export function rowStore(kind: RowKind | undefined): any {
    if (kind === 'content') return contentRows.columnStub
    if (kind === 'subcontent') return subcontentRows.columnStub
    return columnStub
}

/** The rows of a level (see the real module): the stub store, its parent link and what applies. */
export function rowSource(kind: RowKind | undefined): any {
    const k = kind ?? 'instance'
    return {
        kind: k,
        rows: rowStore(k),
        parent: k !== 'content' ? { source: rowSource('content'), index: () => rowStore(k).coverIndex() } : null,
        applies: (prop: any) => !!prop && propertyApplies(k, prop),
    }
}
export type RowSource = any
export function whenFilesReady(): Promise<unknown> { return Promise.resolve() }

export function convertSelection(from: RowKind, to: RowKind, ns = 'global'): number {
    if (from === to) return rowStore(to).selectedCount(ns)
    let n = 0
    for (const step of selectionPath(from, to)) {
        const child = rowStore(step.from === 'content' ? step.to : step.from)
        n = moveSelection(rowStore(step.from), rowStore(step.to), step.from !== 'content',
            () => child.coverIndex(), (id: number) => child.childrenOf(id), ns)
    }
    return n
}
