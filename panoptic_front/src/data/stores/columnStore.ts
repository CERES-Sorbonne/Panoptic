import { defineStore } from 'pinia'
import { computed, markRaw, nextTick, reactive, ref } from 'vue'
import { FieldId, Property, PropertyMode, PropertyType, isField } from '../models'
import { InstanceRows, ContentRows, SubcontentRows, apiStreamColumn, apiStreamRows } from '../api/projectApi'
import { EventEmitter } from '@/utils/utils'
import { ColumnData, DerivedColumn, buildCSR, growColumn, makeColumn, propertyKind, slotsWithTagIds, stripTagIds } from '../lib/columns'
import { FileTable } from '../lib/fileRows'
import { RowKind, SlotChains, buildChains, buildParentIndex, chainSlots, moveSelection, propertyApplies, selectionPath } from '../lib/rowIndex'

/**
 * What the rows of a store are. 'instance': one row per instance. 'content': one row per image,
 * with or without an instance. 'subcontent': one row per part of an image, made by plugins.
 * Contents and subcontents share their ids; an instance can have the id of a content, so each
 * kind has its own store, its own maps and its own selection.
 */
export type { RowKind }

export interface Box { x0: number, y0: number, x1: number, y1: number }

/** Rows as the backend gives them, whatever their kind. */
type Rows = InstanceRows | ContentRows | SubcontentRows

const systemProps = { INSTANCE_ID: FieldId.id, HASH: FieldId.hash } as const

/** Where the contents are: their name, folder, path and date come from it. */
export const fileTable = new FileTable()
let filesReady: Promise<unknown> = Promise.resolve()

function createRowStore(rowKind: RowKind) {

    const slotMap = markRaw(new Map<number, number>())
    let slotCount = 0
    // Slot generation. A slot number denotes the same row for as long as this counter is
    // unchanged: the store only ever appends, and deletion is a mask. clear() re-mints the
    // numbering, so anything holding a slot-indexed map (the cluster overlay) compares this
    // and drops rather than silently renaming its members.
    let slotEpoch = 0
    let deletedMask = new Uint8Array(0)
    // Selection is keyed by namespace. 'global' is always present; custom namespaces (e.g. the
    // reco panels) hold their own independent, slot-indexed selection.
    const selectionMasks = markRaw(new Map<string, Uint8Array>())
    selectionMasks.set('global', new Uint8Array(0))

    let instanceIds = new Int32Array(0)
    // Content rows: the hash of each. Other rows: empty, read through the parent index.
    let hashes: (string | null)[] = []
    // Instance rows: the cover, their first content. Subcontent rows: their content. -1: none.
    // Content rows: unused.
    let parents = new Int32Array(0)
    // Subcontent rows: the box of slot s at [4s .. 4s+3] = x0, y0, x1, y1, fractions of the image.
    let boxes = new Float32Array(0)
    // Instance rows with several images: slot -> all their contents, the cover first.
    const imageIds = markRaw(new Map<number, number[]>())
    // content id -> slots of its rows. Built when first read, dropped when parents change, so a
    // lookup costs the size of the pile, not a scan of every slot.
    let parentChains: SlotChains<number> | null = null

    // A view: a property of the contents on instance rows, or a field of the content on
    // subcontent rows. It has no column here: it is read in the content rows through the parent
    // index, so one write to a content shows on all its instances.
    const isView = (propId: number) => rowKind !== 'content' && propId !== FieldId.id
        && _propModes[propId] === PropertyMode.content && (rowKind === 'instance' || isField(propId))
    let parentIndex = new Int32Array(0)
    let indexedRows = -1, indexedContents = -1
    function coverIndex(): Int32Array {
        const contents = useContentColumnStore()
        if (indexedRows !== slotCount || indexedContents !== contents.slotCount()) {
            parentIndex = buildParentIndex(parents, slotCount, (c: number) => c > 0 ? contents.slotMap.get(c) : undefined)
            indexedRows = slotCount
            indexedContents = contents.slotCount()
        }
        return parentIndex
    }

    const columnData: Record<number, ColumnData> = markRaw({})
    const _propTypes: Record<number, PropertyType> = markRaw({})
    const _propModes: Record<number, PropertyMode> = markRaw({})
    const _propSystem: Record<number, string> = markRaw({})
    // Columns made here instead of streamed from the backend.
    const derivedColumns: Record<number, DerivedColumn> = markRaw({})

    const fullColumnStatus = reactive<Record<number, 'empty' | 'loading' | 'loaded'>>({})
    const _fullColumnPromise: Record<number, Promise<void>> = {}
    // A load's phase: `waiting` for the server, `receiving` the lines, `building` the arrays
    // after the last one. Times are performance.now().
    type LoadPhase = 'waiting' | 'receiving' | 'building'
    const columnProgress = reactive<Record<number, { counter: number; max: number; phase?: LoadPhase; startedAt?: number; receivedAt?: number }>>({})
    const baseProgress = reactive<{ loading: boolean; counter: number; max: number; phase: LoadPhase; startedAt: number; receivedAt: number }>(
        { loading: false, counter: 0, max: 0, phase: 'waiting', startedAt: 0, receivedAt: 0 })

    const onSelectionChange = new EventEmitter()
    // Reactive per-namespace tick for the (non-reactive) selection masks. Bumped on every
    // selection mutation so Vue templates can depend on `selectionTick(ns)` and re-render, while
    // the 1M-slot masks themselves stay out of reactivity.
    const selectionVersions = reactive<Record<string, number>>({ global: 0 })
    // the tick of the 'global' namespace
    const selectionVersion = computed(() => selectionVersions.global)
    const isReady = ref(false)
    // Bumped when the image lists of instance rows change (imagesOf is not reactive).
    const imagesVersion = ref(0)
    const instanceCount = ref(0)

    // Make room for `added` rows: every slot array grown once.
    function grow(added: number) {
        const oldSize = slotCount
        const newSize = oldSize + added
        const larger = <T extends Uint8Array | Int32Array | Float32Array>(old: T, size: number): T => {
            const next = new (old.constructor as any)(size)
            next.set(old)
            return next
        }
        deletedMask = larger(deletedMask, newSize)
        for (const [ns, mask] of selectionMasks) selectionMasks.set(ns, larger(mask, newSize))
        instanceIds = larger(instanceIds, newSize)
        if (rowKind !== 'content') parents = larger(parents, newSize).fill(-1, oldSize)
        if (rowKind === 'subcontent') boxes = larger(boxes, newSize * 4)
        for (const propId of Object.keys(columnData).map(Number)) {
            columnData[propId] = growColumn(columnData[propId], oldSize, newSize)
        }
        slotCount = newSize
    }

    /** Add rows, or replace the ones already there (a deleted row can come back). */
    function setRows(batches: Rows[]) {
        let added = 0
        for (const b of batches) for (const id of b.ids) if (!slotMap.has(id)) added++
        let next = slotCount
        if (added) grow(added)
        for (const b of batches) {
            for (let i = 0; i < b.ids.length; i++) {
                const id = b.ids[i]
                let s = slotMap.get(id)
                if (s === undefined) {
                    s = next++
                    slotMap.set(id, s)
                    instanceIds[s] = id
                }
                deletedMask[s] = 0
                if (rowKind === 'content') {
                    hashes[s] = (b as ContentRows).hashes[i]
                } else if (rowKind === 'subcontent') {
                    const { parentIds, boxes: all } = b as SubcontentRows
                    parents[s] = parentIds[i]
                    const box = all[i] ?? [0, 0, 10000, 10000]
                    for (let k = 0; k < 4; k++) boxes[4 * s + k] = box[k] / 10000
                } else {
                    const { offsets, contentIds } = b as InstanceRows
                    const from = offsets[i], to = offsets[i + 1]
                    parents[s] = to > from ? contentIds[from] : -1
                    if (to - from > 1) imageIds.set(s, contentIds.slice(from, to))
                    else imageIds.delete(s)
                }
            }
        }
        parentChains = null
        indexedRows = -1
        instanceCount.value = slotCount
        if (rowKind === 'instance') imagesVersion.value++
        for (const key of Object.keys(derivedColumns)) {
            if (fullColumnStatus[Number(key)] === 'loaded') fillDerived(Number(key), batches.flatMap(b => b.ids))
        }
    }

    /** Read every row of the kind. `ready`: what the rows need to be shown (their contents). */
    async function load(ready?: Promise<unknown>) {
        const epoch = slotEpoch
        Object.assign(baseProgress, { loading: true, counter: 0, max: 0, phase: 'waiting', startedAt: performance.now(), receivedAt: 0 })
        // the parts are kept as they come and copied into the slot arrays once at the end:
        // growing every array at each part copied the rows already there each time
        const batches: Rows[] = []
        await apiStreamRows(rowKind, count => {
            baseProgress.max = count
            baseProgress.phase = 'receiving'
            baseProgress.receivedAt = performance.now()
        }, part => {
            baseProgress.counter += part.ids.length
            batches.push(part)
        })
        baseProgress.phase = 'building'
        await nextTick()
        await new Promise(r => setTimeout(r, 0))   // paint "preparing" before the copy
        await ready
        if (epoch !== slotEpoch) return            // the project was closed meanwhile
        setRows(batches)
        baseProgress.counter = baseProgress.max
        baseProgress.loading = false
        isReady.value = true
    }

    // The slot-indexed buffer of a column. A view has none: use rawColumn.
    function getRawBuffer(propId: number | null): any {
        if (propId === null || isView(propId)) return undefined
        if (propId === FieldId.id) return instanceIds
        if (propId === FieldId.hash) return hashes
        const col = columnData[propId]
        if (!col) return undefined
        return col.kind === 'tag' ? col.sparse : col.data
    }

    /**
     * The buffer of a column and the index to read it with: the value of slot s is
     * `buf[index ? index[s] : s]`. `index` is the parent index for a view; a slot whose content
     * has no row reads `buf[-1]`, undefined, the same as an empty cell.
     */
    function rawColumn(propId: number): { buf: any, index: Int32Array | null } {
        if (isView(propId)) return { buf: useContentColumnStore().getRawBuffer(propId), index: coverIndex() }
        return { buf: getRawBuffer(propId), index: null }
    }

    function readSlot(propId: number, slot: number): any {
        if (isView(propId)) {
            const c = coverIndex()[slot]
            return c === undefined || c < 0 ? null : useContentColumnStore().readSlot(propId, c)
        }
        if (propId === FieldId.id) return instanceIds[slot]
        if (propId === FieldId.hash) return hashes[slot]

        const col = columnData[propId]
        if (!col) return undefined
        switch (col.kind) {
            case 'numeric': {
                const v = col.data[slot]
                if (isNaN(v)) return null
                return _propTypes[propId] === PropertyType.date ? new Date(v) : v
            }
            case 'bool': return col.data[slot] === 255 ? null : col.data[slot] === 1
            case 'string': return col.data[slot]
            case 'tag': return col.sparse[slot]
        }
    }

    function ensureColumn(propId: number): ColumnData {
        return columnData[propId] ??= makeColumn(propertyKind(_propTypes[propId] ?? PropertyType.string), slotCount)
    }

    /** Write one cell of a column of these rows. A single tag comes as its id. */
    function writeSlot(propId: number, slot: number, value: any) {
        const col = ensureColumn(propId)
        switch (col.kind) {
            case 'numeric':
                col.data[slot] = value == null ? NaN
                    : _propTypes[propId] === PropertyType.date ? new Date(value).getTime() : Number(value)
                break
            case 'bool':
                col.data[slot] = value == null ? 255 : (value ? 1 : 0)
                break
            case 'string':
                col.data[slot] = value ?? null
                break
            case 'tag':
                col.sparse[slot] = Array.isArray(value) ? (value.length ? value : null) : value != null ? [value] : null
                col.csr = undefined
                break
        }
    }

    function registerProperty(prop: Property) {
        _propTypes[prop.id] = prop.type
        _propModes[prop.id] = prop.mode
        if (prop.systemKey) _propSystem[prop.id] = prop.systemKey
        fullColumnStatus[prop.id] ??= prop.id === FieldId.id || prop.id === FieldId.hash ? 'loaded' : 'empty'
    }

    function registerDerived(propId: number, column: DerivedColumn) {
        derivedColumns[propId] = column
    }

    function fillDerived(propId: number, ids?: Iterable<number>) {
        const read = derivedColumns[propId].build()
        if (!ids) {
            for (let s = 0; s < slotCount; s++) writeSlot(propId, s, read(s))
            return
        }
        for (const id of ids) {
            const s = slotMap.get(id)
            if (s !== undefined) writeSlot(propId, s, read(s))
        }
    }

    /** Fill again the loaded derived columns, for every row or for some. */
    function refreshDerived(ids?: Iterable<number>) {
        for (const propId of Object.keys(derivedColumns).map(Number)) {
            if (fullColumnStatus[propId] === 'loaded') fillDerived(propId, ids)
        }
    }

    /** Subcontent rows: the box of a slot (fractions of the image), or null. */
    function boxOf(slot: number): Box | null {
        if (rowKind !== 'subcontent' || slot < 0 || slot >= slotCount) return null
        return { x0: boxes[4 * slot], y0: boxes[4 * slot + 1], x1: boxes[4 * slot + 2], y1: boxes[4 * slot + 3] }
    }

    /** The contents of a slot. An instance can have several, the cover first. */
    function imagesOf(slot: number): number[] {
        const many = imageIds.get(slot)
        if (many) return many
        const c = contentOf(slot)
        return c !== null ? [c] : []
    }

    /** Remove rows, with their values: a row that comes back comes with them. The ids removed. */
    function removeRows(ids: number[]): number[] {
        const removed: number[] = []
        for (const id of ids) {
            const slot = slotMap.get(id)
            if (slot === undefined || deletedMask[slot]) continue
            deletedMask[slot] = 1
            removed.push(id)
        }
        for (const propId of Object.keys(columnData).map(Number)) {
            for (const id of removed) writeSlot(propId, slotMap.get(id)!, null)
        }
        return removed
    }

    async function requireFullColumn(propId: number): Promise<void> {
        if (fullColumnStatus[propId] === 'loaded') return
        if (_fullColumnPromise[propId]) return _fullColumnPromise[propId]

        fullColumnStatus[propId] = 'loading'
        columnProgress[propId] = { counter: 0, max: 0, phase: 'waiting', startedAt: performance.now() }

        const promise = (async () => {
            try {
                await whenReady()
                if (isView(propId)) await useContentColumnStore().requireFullColumn(propId)
                else if (derivedColumns[propId]) {
                    await derivedColumns[propId].ready()
                    fillDerived(propId)
                } else await _streamColumn(propId)
                if (_fullColumnPromise[propId] !== promise) return   // dropped meanwhile
                fullColumnStatus[propId] = 'loaded'
            } catch (e) {
                if (_fullColumnPromise[propId] === promise) dropColumn(propId)
                throw e
            }
        })()
        _fullColumnPromise[propId] = promise
        return promise
    }

    function whenReady(): Promise<void> {
        return waitFor(() => isReady.value)
    }

    /** Forget the values of a property: they are read again when asked for. */
    function dropColumn(propId: number) {
        delete columnData[propId]
        delete columnProgress[propId]
        delete _fullColumnPromise[propId]
        fullColumnStatus[propId] = 'empty'
    }

    // The values of a property these rows do not have stay a loaded column of nulls.
    async function _streamColumn(propId: number) {
        ensureColumn(propId)
        if (!propertyApplies(rowKind, { id: propId, mode: _propModes[propId], systemKey: _propSystem[propId] })) return
        const progress = columnProgress[propId]
        await apiStreamColumn(propId, count => {
            progress.max = count
            progress.phase = 'receiving'
            progress.receivedAt = performance.now()
        }, ({ ids, values }) => {
            progress.counter += ids.length
            // the values of contents and subcontents come together: each store takes its rows
            for (let i = 0; i < ids.length; i++) {
                const slot = slotMap.get(ids[i])
                if (slot !== undefined) writeSlot(propId, slot, values[i])
            }
        })
        progress.phase = 'building'
        const col = columnData[propId]
        if (col?.kind === 'tag') col.csr = buildCSR(col.sparse, slotCount)
    }

    /**
     * Write cells confirmed by the backend; null clears. A column nobody asked for is skipped: it
     * loads the right state when asked. Returns the ids of the rows written.
     */
    async function applyValues(propId: number, ids: number[], values: any[]): Promise<number[]> {
        if (isView(propId)) return []
        await _fullColumnPromise[propId]?.catch(() => {})
        const loaded = fullColumnStatus[propId] === 'loaded'
        const touched: number[] = []
        for (let i = 0; i < ids.length; i++) {
            const slot = slotMap.get(ids[i])
            if (slot === undefined) continue
            if (loaded) writeSlot(propId, slot, values[i])
            touched.push(ids[i])
        }
        return touched
    }

    /**
     * Scrub deleted tag ids out of every loaded tag column. Returns the instance ids whose value
     * changed, which is the dirty set the collections recompute from (dataStore._removeTags).
     */
    function removeTagIds(tagIds: number[]): number[] {
        if (!tagIds?.length) return []
        const drop = new Set(tagIds)
        const touched: number[] = []
        for (const propIdStr of Object.keys(columnData)) {
            const col = columnData[Number(propIdStr)]
            if (col?.kind !== 'tag') continue
            const slots = stripTagIds(col.sparse, slotCount, drop)
            if (!slots.length) continue
            col.csr = undefined
            for (const s of slots) touched.push(instanceIds[s])
        }
        return touched
    }

    /**
     * Instance ids whose value in a loaded tag column names any of `tagIds`. A column that is not loaded holds no value the filter / sort / group pipeline reads.
     */
    function instancesWithTagIds(tagIds: Iterable<number>): number[] {
        const want = new Set(tagIds)
        if (!want.size) return []
        const ids: number[] = []
        for (const propIdStr of Object.keys(columnData)) {
            const col = columnData[Number(propIdStr)]
            if (col?.kind !== 'tag') continue
            for (const s of slotsWithTagIds(col.sparse, slotCount, want)) ids.push(instanceIds[s])
        }
        return ids
    }

    /** The content each slot shows: the cover of an instance (-1: none), else the row itself. */
    function contentIds(): Int32Array {
        return rowKind === 'instance' ? parents : instanceIds
    }

    /** The content id of a slot, null when it has none. */
    function contentOf(slot: number): number | null {
        const c = contentIds()[slot]
        return c > 0 ? c : null
    }

    /** Subcontent rows: the id of the content a slot is a part of. */
    function parentOf(slot: number): number | null {
        const c = parents[slot]
        return rowKind === 'subcontent' && c > 0 ? c : null
    }

    /** Instance and subcontent rows: the live slots whose parent (cover, content) it is. */
    function childrenOf(contentId: number): number[] {
        if (!parentChains) parentChains = buildChains<number>(parents, slotCount)
        return chainSlots(parentChains, contentId, deletedMask)
    }

    /** The live slots showing a content, or a part of it. */
    function slotsOfContent(contentId: number): number[] {
        if (rowKind === 'instance') return childrenOf(contentId)
        const s = slotMap.get(contentId)
        const own = s === undefined || deletedMask[s] ? [] : [s]
        return rowKind === 'content' ? own : [...own, ...childrenOf(contentId)]
    }

    /** The folders a slot is in: those of every file of its image. */
    function foldersOf(slot: number): number[] {
        const c = parentOf(slot) ?? contentOf(slot)
        return c === null ? [] : fileTable.foldersOf(c)
    }

    /** Ids of the live rows showing a content. */
    function getInstancesByContent(contentId: number): number[] {
        return slotsOfContent(contentId).map(s => instanceIds[s])
    }

    /** Ids of the live rows showing one of these contents. */
    function instancesOfContents(contents: Iterable<number>): number[] {
        const ids: number[] = []
        for (const c of contents) for (const s of slotsOfContent(c)) ids.push(instanceIds[s])
        return ids
    }

    // Lazily create a namespace's mask (sized to the current slot count).
    // Returns true when the mask was created by this call, false when it already existed.
    function ensureNamespace(ns: string): boolean {
        if (selectionMasks.has(ns)) return false
        selectionMasks.set(ns, new Uint8Array(slotCount))
        selectionVersions[ns] = 0
        return true
    }

    // Free a custom namespace. 'global' is permanent and never disposed.
    function disposeNamespace(ns: string): void {
        if (ns === 'global') return
        selectionMasks.delete(ns)
        delete selectionVersions[ns]
    }

    // Reactive dep for templates: reading it inside a computed tracks the ns tick.
    function selectionTick(ns = 'global'): number {
        return selectionVersions[ns] ?? 0
    }

    function bumpSelection(ns = 'global'): void {
        selectionVersions[ns] = (selectionVersions[ns] ?? 0) + 1
        onSelectionChange.emit(ns)
    }

    function isSelected(slot: number, ns = 'global'): boolean {
        return selectionMasks.get(ns)?.[slot] === 1
    }

    // The same by row id (the mask itself is slot-indexed).
    function isSelectedId(instanceId: number, ns = 'global'): boolean {
        const slot = slotMap.get(instanceId)
        return slot !== undefined && selectionMasks.get(ns)?.[slot] === 1
    }

    function select(slots: number[], ns = 'global'): void {
        const mask = selectionMasks.get(ns)
        if (!mask) return
        for (const s of slots) mask[s] = 1
        bumpSelection(ns)
    }

    function deselect(slots: number[], ns = 'global'): void {
        const mask = selectionMasks.get(ns)
        if (!mask) return
        for (const s of slots) mask[s] = 0
        bumpSelection(ns)
    }

    function selectIds(instanceIds: number[], ns = 'global'): void {
        const mask = selectionMasks.get(ns)
        if (!mask) return
        for (const id of instanceIds) { const s = slotMap.get(id); if (s !== undefined) mask[s] = 1 }
        bumpSelection(ns)
    }

    function deselectIds(instanceIds: number[], ns = 'global'): void {
        const mask = selectionMasks.get(ns)
        if (!mask) return
        for (const id of instanceIds) { const s = slotMap.get(id); if (s !== undefined) mask[s] = 0 }
        bumpSelection(ns)
    }

    function clearSelection(ns = 'global'): void {
        const mask = selectionMasks.get(ns)
        if (!mask) return
        mask.fill(0)
        bumpSelection(ns)
    }

    // Scan the mask for all currently-selected instance ids (excludes deleted).
    function getSelectedIds(ns = 'global'): number[] {
        const mask = selectionMasks.get(ns)
        if (!mask) return []
        const ids: number[] = []
        for (let s = 0; s < slotCount; s++) {
            if (mask[s] === 1 && !deletedMask[s]) ids.push(instanceIds[s])
        }
        return ids
    }

    function selectedCount(ns = 'global'): number {
        const mask = selectionMasks.get(ns)
        if (!mask) return 0
        let n = 0
        for (let s = 0; s < slotCount; s++) if (mask[s] === 1 && !deletedMask[s]) n++
        return n
    }

    function clear() {
        slotMap.clear()
        slotCount = 0
        slotEpoch++
        deletedMask = new Uint8Array(0)
        selectionMasks.clear()
        selectionMasks.set('global', new Uint8Array(0))
        for (const k of Object.keys(selectionVersions)) delete selectionVersions[k]
        selectionVersions.global = 0
        instanceIds = new Int32Array(0)
        hashes = []
        parents = new Int32Array(0)
        boxes = new Float32Array(0)
        parentChains = null
        parentIndex = new Int32Array(0)
        indexedRows = -1
        imageIds.clear()
        imagesVersion.value++
        for (const index of [columnData, _propTypes, _propModes, _propSystem, derivedColumns, fullColumnStatus,
            columnProgress, _fullColumnPromise] as Record<number, any>[]) {
            for (const k of Object.keys(index)) delete index[Number(k)]
        }
        baseProgress.loading = false
        instanceCount.value = 0
        isReady.value = false
    }

    return {
        isReady, whenReady, instanceCount,
        slotMap,
        slotCount() { return slotCount },
        slotEpoch() { return slotEpoch },
        deletedMask() { return deletedMask },
        // The raw slot-indexed mask, for callers scanning many slots (isSelected per slot is a
        // map lookup each time). Read selectionTick(ns) too to stay reactive.
        selectionMask(ns = 'global') { return selectionMasks.get(ns) },
        instanceIds() { return instanceIds },
        contentIds, contentOf, parentOf, childrenOf, foldersOf,

        columnData, fullColumnStatus, columnProgress, baseProgress,
        onSelectionChange, selectionVersion, systemProps,

        load, setRows, removeRows,
        getRawBuffer, rawColumn, coverIndex, readSlot,
        slotsOfContent, instancesOfContents, getInstancesByContent,
        imagesOf, imagesVersion, boxOf,
        registerProperty, registerDerived, refreshDerived,
        requireFullColumn, dropColumn, applyValues, removeTagIds, instancesWithTagIds,
        isSelected, isSelectedId, select, deselect, selectIds, deselectIds,
        clearSelection, getSelectedIds, selectedCount,
        ensureNamespace, disposeNamespace, selectionTick,
        clear,
        rowKind,
    }
}

function waitFor(test: () => boolean): Promise<void> {
    return new Promise(resolve => {
        const look = () => test() ? resolve() : setTimeout(look, 30)
        look()
    })
}

export const useColumnStore = defineStore('columnStore', () => createRowStore('instance'))
export const useContentColumnStore = defineStore('contentColumnStore', () => createRowStore('content'))
export const useSubcontentColumnStore = defineStore('subcontentColumnStore', () => createRowStore('subcontent'))
export type RowStore = ReturnType<typeof useColumnStore>

export const ROW_KINDS: readonly RowKind[] = ['instance', 'content', 'subcontent']

/** The store holding the rows of a kind. */
export function rowStore(kind: RowKind | undefined): RowStore {
    if (kind === 'content') return useContentColumnStore() as unknown as RowStore
    if (kind === 'subcontent') return useSubcontentColumnStore() as unknown as RowStore
    return useColumnStore()
}

/** Read every row of the project: the contents first, the other rows are read through them. */
export function loadAllRows(): Promise<unknown> {
    const contents = rowStore('content').load()
    fileTable.clear()
    filesReady = contents.then(() => apiStreamRows('file', () => {}, part => { fileTable.set(part) }))
    return Promise.all([contents, rowStore('instance').load(contents), rowStore('subcontent').load(contents), filesReady])
}

/** Resolves when the files are read. */
export function whenFilesReady(): Promise<unknown> {
    return filesReady
}

/**
 * The rows of one kind, as the engine and the components see them.
 * The slots `0..n-1`, the columns and the selection live in `rows`; `parent` links instances and
 * subcontents to their contents. A collection resolves its source once, from its row kind
 * (CollectionManager.source; components: useRowSource).
 */
export interface RowSource {
    kind: RowKind
    rows: RowStore
    /** Instance and subcontent rows: the content rows and the parent index (slot → content slot). */
    parent: { source: RowSource, index(): Int32Array } | null
    /** Does this property have values on these rows? False: not offered, saved uses skipped. */
    applies(prop: { id?: number, mode?: PropertyMode, systemKey?: string } | undefined): boolean
    /** The ids of the rows, slot order, once they are read. */
    load(): Promise<{ ids: Int32Array }>
}

function makeSource(kind: RowKind): RowSource {
    return {
        kind,
        get rows() { return rowStore(kind) },
        parent: kind !== 'content'
            ? { get source() { return rowSource('content') }, index: () => rowStore(kind).coverIndex() }
            : null,
        applies: prop => !!prop && propertyApplies(kind, prop),
        async load() {
            const rows = rowStore(kind)
            await rows.whenReady()
            return { ids: rows.instanceIds().slice(0, rows.slotCount()) }
        },
    }
}

const sources: Record<RowKind, RowSource> = {
    instance: makeSource('instance'), content: makeSource('content'), subcontent: makeSource('subcontent'),
}

export function rowSource(kind: RowKind | undefined): RowSource {
    return sources[kind ?? 'instance']
}

/**
 * Carry a selection from one kind of rows to another through the parent index: instances → their
 * covers, subcontents → their contents, contents → all their instances or subcontents; instance ↔
 * subcontent through the contents. The target selection is replaced. Returns the number of rows
 * selected on the target.
 */
export function convertSelection(from: RowKind, to: RowKind, ns = 'global'): number {
    if (from === to) return rowStore(to).selectedCount(ns)
    let n = 0
    for (const step of selectionPath(from, to)) {
        const child = rowStore(step.from === 'content' ? step.to : step.from)
        n = moveSelection(rowStore(step.from), rowStore(step.to), step.from !== 'content',
            () => child.coverIndex(), id => child.childrenOf(id), ns)
    }
    return n
}
