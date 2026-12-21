import { defineStore } from 'pinia'
import { computed, markRaw, nextTick, reactive, ref } from 'vue'
import { LoadResult, PropertyMode, PropertyType } from '../models'
import { RowBaseBatch, apiStreamRowsBase, apiStreamRowsColumn, projectApi } from '../api/projectApi'
import { EventEmitter } from '@/utils/utils'
import { ColumnData, DerivedColumn, buildCSR, growColumn, makeColumn, propertyKind, slotsWithTagIds, stripTagIds } from '../lib/columns'
import { RowKind, SlotChains, buildChains, buildCoverIndex, chainSlots, moveSelection, propertyApplies, readsThroughCover, selectionPath } from '../lib/rowIndex'

/**
 * What the rows of a store are. 'instance': one row per instance (`/rows/instance/*`). 'file':
 * one row per storage file (`/rows/file/*`), with or without an instance. 'subimage': one row
 * per rectangle of a file (`/rows/subimage/*`, made by plugins). Ids of the kinds all start at
 * 1, so they never share a store, a map or a selection mask.
 */
export type { RowKind }

// A file row: `instanceIds()` holds file ids, `sha1s()` the file hashes and `fileIds()` the
// file ids again. Only file properties have values there: an instance property is a loaded
// column of nulls (a file view does not read instance columns).
function createRowStore(rowKind: RowKind) {

    let _instanceIdPropId: number | null = null
    let _sha1PropId: number | null = null
    let _fileIdPropId: number | null = null

    const slotMap = markRaw(new Map<number, number>())
    let slotCount = 0
    // Slot generation. A slot number denotes the same instance for as long as this counter is
    // unchanged: the store only ever appends, and deletion is a mask. clear() re-mints the
    // numbering, so anything holding a slot-indexed map (the cluster overlay) compares this
    // and drops rather than silently renaming its members.
    let slotEpoch = 0
    let deletedMask = new Uint8Array(0)
    // Selection is keyed by namespace. 'global' is always present and behaves
    // exactly as the old single mask; custom namespaces (e.g. the reco panels)
    // hold their own independent, slot-indexed selection.
    const selectionMasks = markRaw(new Map<string, Uint8Array>())
    selectionMasks.set('global', new Uint8Array(0))

    let instanceIds = new Int32Array(0)
    let sha1s: (string | null)[] = []
    let fileIds = new Int32Array(0)
    // Instance rows: the cover's storage file id (`/rows/instance/base` `parents`), -1 unknown.
    // Subimage rows: their file's id. File rows: unused (-1).
    let parents = new Int32Array(0)
    // Subimage rows: the rectangle of slot s at [4s .. 4s+3] = x0, y0, x1, y1, fractions of the
    // EXIF-rotated frame of the file. Other rows: empty.
    let crops = new Float32Array(0)
    // Instance rows: how many images each instance has (`/rows/instance/base` `file_counts`),
    // 0 not known yet. Read by the front-only `file_count` property (dataStore). Other rows: empty.
    let fileCounts = new Int32Array(0)
    // Instance rows with several images: slot -> the hashes of all of them, cover first
    // (`image_hashes`). An instance with one image has no entry.
    const imageHashes = markRaw(new Map<number, string[]>())
    let parentChains: SlotChains<number> | null = null

    // sha1 -> slots index behind getInstancesBySha1: the first slot holding each sha1, then for
    // every slot the next slot with the same sha1 (-1 ends the chain). Built on first lookup and
    // dropped whenever a sha1 is written, so a lookup costs the size of the pile, not a scan of
    // every slot (a 500-point lasso on 500k images took seconds).
    let sha1Head: Map<string, number> | null = null
    let sha1Next = new Int32Array(0)
    // fileIds value -> slots, same chain layout. On instance rows `fileIds` are path ids (the
    // instance routes' file_id), on file rows storage file ids. Dropped when slots are added or
    // a file id is written.
    let fileChains: SlotChains<number> | null = null

    // Instance rows: a file property (mode sha1) has no column of its own here. It is read in
    // the file rows through the cover index (instance slot -> file slot):
    // a view, not a copy, so one write to a file shows on all its instances. The cover
    // file is the parent index (`parents`, storage file ids); a row whose parent is not known
    // yet (an instance added by the old delta before its level delta) falls back to its hash.
    // The three system columns are never views: every level has its own (on instance rows
    // `sha1s` is the cover's hash), filled with the base rows. Read through the cover, an
    // instance's sha1 was null until the file rows were in, and an entry built then kept it.
    const isView = (propId: number) => propId !== _instanceIdPropId && propId !== _sha1PropId
        && propId !== _fileIdPropId && readsThroughCover(rowKind, _propModes[propId])
    let cover = new Int32Array(0)
    let coverRows = -1, coverFiles = -1
    function coverIndex(): Int32Array {
        const files = useFileColumnStore()
        if (coverRows !== slotCount || coverFiles !== files.slotCount()) {
            cover = buildCoverIndex(parents, slotCount, (f: number) => f > 0 ? files.slotMap.get(f) : undefined)
            for (let s = 0; s < slotCount; s++) {
                if (cover[s] === -1 && parents[s] <= 0 && sha1s[s]) cover[s] = files.firstSlotOfSha1(sha1s[s] as string) ?? -1
            }
            coverRows = slotCount
            coverFiles = files.slotCount()
        }
        return cover
    }

    const columnData: Record<number, ColumnData> = markRaw({})
    const columnFetched: Record<number, Uint8Array> = markRaw({})
    const _propTypes: Record<number, PropertyType> = markRaw({})
    const _propModes: Record<number, PropertyMode> = markRaw({})
    const _propSystem: Record<number, string> = markRaw({})
    // Columns filled locally from their dependencies rather than streamed from the backend.
    const derivedColumns: Record<number, DerivedColumn> = markRaw({})

    const fullColumnStatus = reactive<Record<number, 'empty' | 'loading' | 'loaded'>>({})
    const _fullColumnPromise: Record<number, Promise<void>> = {}
    // A load's phase: `waiting` for the server (it reads every row before the first line),
    // `receiving` the lines, `building` the arrays after the last one. Times are performance.now().
    type LoadPhase = 'waiting' | 'receiving' | 'building'
    const columnProgress = reactive<Record<number, { counter: number; max: number; phase?: LoadPhase; startedAt?: number; receivedAt?: number }>>({})
    const baseProgress = reactive<{ loading: boolean; counter: number; max: number; phase: LoadPhase; startedAt: number; receivedAt: number }>(
        { loading: false, counter: 0, max: 0, phase: 'waiting', startedAt: 0, receivedAt: 0 })

    const tagInverted: Record<number, Int32Array> = markRaw({})
    const _tagInvertedPromise: Record<number, Promise<void>> = {}

    const onSelectionChange = new EventEmitter()
    // Reactive per-namespace tick for the (non-reactive) selection masks. Bumped
    // on every selection mutation so Vue templates can depend on
    // `selectionTick(ns)` and re-render, while the 1M-slot masks themselves stay
    // out of reactivity (note §5, step 2). Kept separate from any result/version
    // signal (Q-I).
    const selectionVersions = reactive<Record<string, number>>({ global: 0 })
    // Backward-compatible global tick: existing global consumers read
    // `col.selectionVersion` (Pinia unwraps the computed ref).
    const selectionVersion = computed(() => selectionVersions.global)
    const isReady = ref(false)
    // Bumped when the image lists of instance rows change (imagesOf is not reactive).
    const imagesVersion = ref(0)
    const instanceCount = ref(0)

    const systemProps = {
        get INSTANCE_ID() { return _instanceIdPropId },
        get SHA1() { return _sha1PropId },
        get FILE_ID() { return _fileIdPropId }
    }

    // Append the rows of the base stream (`init`): every slot array grown once.
    function appendBaseRows(batches: { ids: number[], sha1s: (string | null)[], fileIds: (number | null)[],
                                       parents: (number | null)[] | null, crops: any, fileCounts: number[] | null,
                                       imageHashes: (string[] | null)[] | null }[]) {
        let added = 0
        for (const b of batches) added += b.ids.length
        const oldSize = slotCount
        const newSize = oldSize + added
        if (added === 0) return

        const newDeletedMask = new Uint8Array(newSize)
        newDeletedMask.set(deletedMask)
        deletedMask = newDeletedMask

        for (const [ns, mask] of selectionMasks) {
            const grown = new Uint8Array(newSize)
            grown.set(mask)
            selectionMasks.set(ns, grown)
        }

        const newInstanceIds = new Int32Array(newSize)
        newInstanceIds.set(instanceIds)
        instanceIds = newInstanceIds

        const newFileIds = new Int32Array(newSize)
        newFileIds.set(fileIds)
        fileIds = newFileIds

        const newParents = new Int32Array(newSize).fill(-1)
        newParents.set(parents)
        parents = newParents

        const newCounts = new Int32Array(newSize)
        newCounts.set(fileCounts)
        fileCounts = newCounts

        if (rowKind === 'subimage') {
            const grown = new Float32Array(newSize * 4)
            grown.set(crops)
            crops = grown
        }

        const newSha1s: (string | null)[] = new Array(newSize).fill(null)
        for (let i = 0; i < oldSize; i++) newSha1s[i] = sha1s[i]
        sha1s = newSha1s

        for (const propId of Object.keys(columnData).map(Number)) {
            columnData[propId] = growColumn(columnData[propId], oldSize, newSize)
            const newFetched = new Uint8Array(newSize)
            newFetched.set(columnFetched[propId])
            columnFetched[propId] = newFetched
        }

        let s = oldSize
        for (const batch of batches) {
            for (let i = 0; i < batch.ids.length; i++, s++) {
                slotMap.set(batch.ids[i], s)
                instanceIds[s] = batch.ids[i]
                sha1s[s] = batch.sha1s[i]
                fileIds[s] = batch.fileIds[i] ?? 0
                parents[s] = batch.parents?.[i] ?? -1
                fileCounts[s] = batch.fileCounts?.[i] ?? 0
                const hashes = batch.imageHashes?.[i]
                if (hashes && hashes.length > 1) imageHashes.set(s, hashes)
                if (batch.crops) writeCrop(s, batch.crops, i)
            }
        }
        slotCount = newSize
        sha1Head = null
        fileChains = null
        parentChains = null
    }

    async function init(instanceIdPropId: number, sha1PropId: number, fileIdPropId: number,
                        after?: Promise<unknown>) {
        _instanceIdPropId = instanceIdPropId
        _sha1PropId = sha1PropId
        _fileIdPropId = fileIdPropId

        registerProperty(instanceIdPropId, PropertyType.number)
        registerProperty(sha1PropId, PropertyType.string)
        registerProperty(fileIdPropId, PropertyType.number)

        fullColumnStatus[instanceIdPropId] = 'loading'
        fullColumnStatus[sha1PropId] = 'loading'
        fullColumnStatus[fileIdPropId] = 'loading'
        baseProgress.loading = true
        baseProgress.counter = 0
        baseProgress.max = 0
        baseProgress.phase = 'waiting'
        baseProgress.startedAt = performance.now()
        baseProgress.receivedAt = 0

        // instance rows keep the cover's path id in `fileIds` (paths, folders, the old delta's
        // file values) and its storage file id in `parents`; file rows hold their own id;
        // subimage rows hold their file's id in both
        const toBatch = (b: RowBaseBatch) => ({
            ids: b.ids ?? [], sha1s: b.hashes ?? [],
            fileIds: rowKind === 'file' ? (b.ids ?? [])
                : rowKind === 'subimage' ? (b.parents ?? [])
                : ((b.pathIds ?? []) as (number | null)[]),
            parents: rowKind === 'file' ? null : (b.parents ?? []),
            crops: rowKind === 'subimage' ? b : null,
            fileCounts: rowKind === 'instance' ? (b.fileCounts ?? null) : null,
            imageHashes: rowKind === 'instance' ? (b.imageHashes ?? null) : null,
            total: b.total,
        })
        // `after`: another level's rows first (the levels would share the server and the page)
        if (after) await after.catch(() => {})
        baseProgress.startedAt = performance.now()
        // the lines are kept as they come and copied into the slot arrays once at the end:
        // growing every array at each line copied the rows already there each time
        const batches: ReturnType<typeof toBatch>[] = []
        await apiStreamRowsBase(rowKind, (raw) => {
            const batch = toBatch(raw)
            if (baseProgress.phase === 'waiting') {
                baseProgress.phase = 'receiving'
                baseProgress.receivedAt = performance.now()
            }
            if (batch.total !== undefined) baseProgress.max = batch.total
            baseProgress.counter += batch.ids.length
            batches.push(batch)
        })
        baseProgress.phase = 'building'
        await nextTick()
        await new Promise(r => setTimeout(r, 0))   // paint "preparing" before the copy
        appendBaseRows(batches)

        fullColumnStatus[instanceIdPropId] = 'loaded'
        fullColumnStatus[sha1PropId] = 'loaded'
        fullColumnStatus[fileIdPropId] = 'loaded'

        // Clamp to max so the bar visually reaches 100%, wait for the
        // transition to complete (0.2s), then hide.
        if (baseProgress.max > 0) baseProgress.counter = baseProgress.max
        await nextTick()
        await new Promise(r => setTimeout(r, 250))
        baseProgress.loading = false

        instanceCount.value = slotCount
        imagesVersion.value++
        isReady.value = true
    }

    // The slot-indexed buffer of a column. A view (file property on instance rows) has none:
    // use rawColumn.
    function getRawBuffer(propId: number | null): any {
        if (propId === null) return undefined
        if (isView(propId)) return undefined
        if (propId === _instanceIdPropId) return instanceIds
        if (propId === _sha1PropId) return sha1s
        if (propId === _fileIdPropId) return fileIds

        const col = columnData[propId]
        if (!col) return undefined
        return col.kind === 'tag' ? col.sparse : col.data
    }

    /**
     * The buffer of a column and the index to read it with: value of slot s is
     * `buf[index ? index[s] : s]`. `index` is the cover index for a view; a slot whose cover file
     * has no row reads `buf[-1]`, undefined, the same as an empty cell.
     */
    function rawColumn(propId: number): { buf: any, index: Int32Array | null } {
        if (isView(propId)) return { buf: useFileColumnStore().getRawBuffer(propId), index: coverIndex() }
        return { buf: getRawBuffer(propId), index: null }
    }

    function readSlot(propId: number, slot: number): any {
        if (isView(propId)) {
            const f = coverIndex()[slot]
            return f === undefined || f < 0 ? null : useFileColumnStore().readSlot(propId, f)
        }
        if (propId === _instanceIdPropId) return isNaN(instanceIds[slot]) ? null : instanceIds[slot]
        if (propId === _sha1PropId) return sha1s[slot]
        if (propId === _fileIdPropId) return isNaN(fileIds[slot]) ? null : fileIds[slot]

        const col = columnData[propId]
        if (!col) return undefined
        switch (col.kind) {
            case 'numeric': {
                const v = col.data[slot]
                if (isNaN(v)) return null
                if (_propTypes[propId] === PropertyType.date) return new Date(v)
                return v
            }
            case 'bool': return col.data[slot] === 255 ? null : col.data[slot] === 1
            case 'string': return col.data[slot]
            case 'tag': return col.sparse[slot]
        }
    }

    function isFetched(propId: number, slot: number): boolean {
        if (propId === _instanceIdPropId || propId === _sha1PropId || propId === _fileIdPropId) return true
        if (isView(propId)) {
            const f = coverIndex()[slot]
            return f !== undefined && f >= 0 && useFileColumnStore().isFetched(propId, f)
        }
        return columnFetched[propId]?.[slot] === 1
    }

    function ensureColumn(propId: number): ColumnData {
        if (propId === _instanceIdPropId || propId === _sha1PropId || propId === _fileIdPropId) {
            throw new Error(`ensureColumn should not be called directly for system properties.`)
        }
        if (!columnData[propId]) {
            const kind = propertyKind(_propTypes[propId] ?? PropertyType.string)
            columnData[propId] = makeColumn(kind, slotCount)
            columnFetched[propId] = new Uint8Array(slotCount)
        }
        return columnData[propId]
    }

    function writeSlot(propId: number, slot: number, value: any) {
        if (propId === _instanceIdPropId) { instanceIds[slot] = value == null ? NaN : Number(value); return }
        if (propId === _sha1PropId) { sha1s[slot] = value ?? null; sha1Head = null; coverRows = -1; return }
        if (propId === _fileIdPropId) { fileIds[slot] = value == null ? NaN : Number(value); fileChains = null; return }
        // A view has no cells here: its value is written to the file rows.
        if (isView(propId)) return

        const col = ensureColumn(propId)
        switch (col.kind) {
            case 'numeric':
                if (_propTypes[propId] === PropertyType.date && typeof value === 'string') {
                    col.data[slot] = value == null ? NaN : new Date(value).getTime()
                } else {
                    col.data[slot] = value == null ? NaN : Number(value)
                }
                break
            case 'bool':
                col.data[slot] = value == null ? 255 : (value ? 1 : 0)
                break
            case 'string':
                col.data[slot] = value ?? null
                break
            case 'tag':
                col.sparse[slot] = Array.isArray(value) ? value : null
                col.csr = undefined
                break
        }
        columnFetched[propId][slot] = 1
    }

    function registerProperty(propId: number, type: PropertyType, mode?: PropertyMode, systemKey?: string) {
        _propTypes[propId] = type
        if (mode !== undefined) _propModes[propId] = mode
        if (systemKey) _propSystem[propId] = systemKey
        if (fullColumnStatus[propId] === undefined) {
            fullColumnStatus[propId] = (propId === _instanceIdPropId || propId === _sha1PropId || propId === _fileIdPropId)
                ? 'loaded'
                : 'empty'
        }
    }

    function registerDerived(propId: number, deps: number[], build: DerivedColumn['build']) {
        derivedColumns[propId] = { deps, build }
    }

    function fillDerived(propId: number) {
        const read = derivedColumns[propId].build()
        for (let s = 0; s < slotCount; s++) writeSlot(propId, s, read(s))
    }

    // Rebuild the loaded derived columns. Without `changed`, all of them; with it, only the
    // ones that depend on a changed column.
    function refreshDerived(changed?: Set<number>) {
        for (const key of Object.keys(derivedColumns)) {
            const propId = Number(key)
            if (fullColumnStatus[propId] !== 'loaded') continue
            if (changed && !derivedColumns[propId].deps.some(d => changed.has(d))) continue
            fillDerived(propId)
        }
    }

    // Subimage rows: copy the rectangle `i` of a base batch or level delta into slot `s`.
    function writeCrop(s: number, b: { x0?: number[], y0?: number[], x1?: number[], y1?: number[] }, i: number) {
        crops[4 * s] = b.x0?.[i] ?? 0
        crops[4 * s + 1] = b.y0?.[i] ?? 0
        crops[4 * s + 2] = b.x1?.[i] ?? 1
        crops[4 * s + 3] = b.y1?.[i] ?? 1
    }

    /** Subimage rows: the rectangle of a slot (fractions of the rotated frame), or null. */
    function cropOf(slot: number): { x0: number, y0: number, x1: number, y1: number } | null {
        if (rowKind !== 'subimage' || slot < 0 || slot >= slotCount) return null
        return { x0: crops[4 * slot], y0: crops[4 * slot + 1], x1: crops[4 * slot + 2], y1: crops[4 * slot + 3] }
    }

    /** Subimage rows: set the file and rectangle of rows already there (a level delta). */
    function setCrops(ids: number[], b: { x0?: number[], y0?: number[], x1?: number[], y1?: number[] }) {
        if (rowKind !== 'subimage') return
        for (let i = 0; i < ids.length; i++) {
            const s = slotMap.get(ids[i])
            if (s !== undefined) writeCrop(s, b, i)
        }
    }

    function addInstances(newIds: number[], newSha1s: string[], newFileIds: number[], newParents?: (number | null)[],
                          newCrops?: { x0?: number[], y0?: number[], x1?: number[], y1?: number[] }) {
        if (_instanceIdPropId === null || _sha1PropId === null || _fileIdPropId === null) return

        // Skip instances already registered (deltas can re-deliver the same rows).
        if (newIds.some(id => slotMap.has(id))) {
            const fIds: number[] = [], fSha: string[] = [], fFile: number[] = [], fPar: (number | null)[] = []
            const fCrop = { x0: [] as number[], y0: [] as number[], x1: [] as number[], y1: [] as number[] }
            for (let i = 0; i < newIds.length; i++) {
                if (!slotMap.has(newIds[i])) {
                    fIds.push(newIds[i]); fSha.push(newSha1s[i]); fFile.push(newFileIds[i]); fPar.push(newParents?.[i] ?? null)
                    fCrop.x0.push(newCrops?.x0?.[i] ?? 0); fCrop.y0.push(newCrops?.y0?.[i] ?? 0)
                    fCrop.x1.push(newCrops?.x1?.[i] ?? 1); fCrop.y1.push(newCrops?.y1?.[i] ?? 1)
                }
            }
            newIds = fIds; newSha1s = fSha; newFileIds = fFile; newParents = fPar
            if (newCrops) newCrops = fCrop
        }
        if (newIds.length === 0) return

        const oldSize = slotCount
        const newSize = oldSize + newIds.length

        const newDeletedMask = new Uint8Array(newSize)
        newDeletedMask.set(deletedMask)
        deletedMask = newDeletedMask

        for (const [ns, mask] of selectionMasks) {
            const grown = new Uint8Array(newSize)
            grown.set(mask)
            selectionMasks.set(ns, grown)
        }

        const newInstanceIdArray = new Int32Array(newSize).fill(NaN)
        newInstanceIdArray.set(instanceIds)
        instanceIds = newInstanceIdArray

        const newFileIdArray = new Int32Array(newSize).fill(NaN)
        newFileIdArray.set(fileIds)
        fileIds = newFileIdArray

        const newParentArray = new Int32Array(newSize).fill(-1)
        newParentArray.set(parents)
        parents = newParentArray

        const newCountArray = new Int32Array(newSize)
        newCountArray.set(fileCounts)
        fileCounts = newCountArray

        if (rowKind === 'subimage') {
            const grown = new Float32Array(newSize * 4)
            grown.set(crops)
            crops = grown
        }

        const newSha1Array = new Array(newSize).fill(null)
        for (let i = 0; i < oldSize; i++) newSha1Array[i] = sha1s[i]
        sha1s = newSha1Array

        for (const propId of Object.keys(columnData).map(Number)) {
            columnData[propId] = growColumn(columnData[propId], oldSize, newSize)
            const newFetched = new Uint8Array(newSize)
            newFetched.set(columnFetched[propId])
            columnFetched[propId] = newFetched
        }

        for (let i = 0; i < newIds.length; i++) {
            const s = oldSize + i
            const instanceId = newIds[i]

            slotMap.set(instanceId, s)
            instanceIds[s] = instanceId
            sha1s[s] = newSha1s[i]
            fileIds[s] = newFileIds[i]
            parents[s] = newParents?.[i] ?? -1
            if (rowKind === 'subimage') writeCrop(s, newCrops ?? {}, i)
        }
        slotCount = newSize
        sha1Head = null
        fileChains = null
        parentChains = null
        instanceCount.value = newSize
    }

    /** Instance rows: set the cover file (storage id) of rows, from a level delta. */
    function setParents(ids: number[], newParents: (number | null | undefined)[]) {
        let changed = false
        for (let i = 0; i < ids.length; i++) {
            const s = slotMap.get(ids[i])
            const p = newParents[i] ?? -1
            if (s === undefined || parents[s] === p) continue
            parents[s] = p
            changed = true
        }
        if (changed) { parentChains = null; coverRows = -1 }
    }

    /** Instance rows: the image count of a slot, null when not known. */
    function fileCountOf(slot: number): number | null {
        const n = fileCounts[slot]
        return n > 0 ? n : null
    }

    /** Instance rows: the hashes of all the images of a slot, cover first. An instance with one
     *  image (or not known yet) gives its own hash alone, or an empty list. */
    function imagesOf(slot: number): string[] {
        const many = imageHashes.get(slot)
        if (many) return many
        const h = sha1s[slot]
        return h ? [h] : []
    }

    /** Instance rows: set the image count and image hashes of rows already there (a level
     *  delta). The slots whose count or images changed. */
    function setFileCounts(ids: number[], counts: number[], hashes?: (string[] | null)[]): number[] {
        const changed: number[] = []
        for (let i = 0; i < ids.length; i++) {
            const s = slotMap.get(ids[i])
            if (s === undefined) continue
            const n = counts[i] ?? 0
            let moved = fileCounts[s] !== n
            fileCounts[s] = n
            if (hashes) {
                const next = hashes[i] && hashes[i]!.length > 1 ? hashes[i]! : null
                const prev = imageHashes.get(s) ?? null
                if ((next ?? []).join() !== (prev ?? []).join()) moved = true
                if (next) imageHashes.set(s, next)
                else imageHashes.delete(s)
            }
            if (moved) changed.push(s)
        }
        if (changed.length) imagesVersion.value++
        return changed
    }

    function markSlotDeleted(instanceId: number) {
        const slot = slotMap.get(instanceId)
        if (slot !== undefined) deletedMask[slot] = 1
    }

    // Clear a single (property, instance) cell to empty. Used when a delta reports a value
    // was removed (e.g. a commit that wrote the value was disabled). Only touches loaded
    // columns — an unloaded column will fetch the correct (cleared) state on its next load.
    function clearCell(propId: number, instanceId: number) {
        const status = fullColumnStatus[propId]
        const slot = slotMap.get(instanceId)
        console.log('[delta] columnStore.clearCell', {
            propId, instanceId, columnStatus: status, slot,
            hasSlot: slot !== undefined, columnKind: columnData[propId]?.kind,
        })
        if (isView(propId)) return
        if (status !== 'loaded') { console.warn('[delta] clearCell skipped: column not loaded', { propId, status }); return }
        if (slot === undefined) { console.warn('[delta] clearCell skipped: instance not in slotMap', { propId, instanceId }); return }
        writeSlot(propId, slot, null)
        console.log('[delta] clearCell wrote null', { propId, instanceId, slot })
    }

    async function requireFullColumn(propId: number): Promise<void> {
        if (fullColumnStatus[propId] === 'loaded') return
        if (_fullColumnPromise[propId]) return _fullColumnPromise[propId]

        if (isReady.value && columnData[propId] !== undefined) {
            fullColumnStatus[propId] = 'loaded'
            return
        }

        fullColumnStatus[propId] = 'loading'
        columnProgress[propId] = { counter: 0, max: 0, phase: 'waiting', startedAt: performance.now() }
        
        _fullColumnPromise[propId] = (async () => {
            try {
                if (isView(propId)) {
                    const files = useFileColumnStore()
                    // The file rows stream their base apart from the instance rows.
                    while (!files.isReady) await new Promise(r => setTimeout(r, 50))
                    await files.requireFullColumn(propId)
                    columnProgress[propId] = { counter: slotCount, max: slotCount }
                    fullColumnStatus[propId] = 'loaded'
                    return
                }
                const derived = derivedColumns[propId]
                if (derived) {
                    await Promise.all(derived.deps.map(id => requireFullColumn(id)))
                    fillDerived(propId)
                    columnProgress[propId] = { counter: slotCount, max: slotCount }
                    fullColumnStatus[propId] = 'loaded'
                    return
                }

                await _loadLevelColumn(propId)
                fullColumnStatus[propId] = 'loaded'
            } catch (e) {
                fullColumnStatus[propId] = 'empty'
                delete columnProgress[propId]
                delete _fullColumnPromise[propId]
                throw e
            }
        })()
        return _fullColumnPromise[propId]
    }

    // An instance property has no value on a file row; a subimage row has the user
    // file properties only.
    function propertyHasRows(propId: number): boolean {
        return propertyApplies(rowKind, _propModes[propId], _propSystem[propId])
    }

    // One column from `/rows/{level}/column`: values keyed by row id, as JSON strings. An
    // instance property on file rows stays a loaded column of nulls (no request).
    async function _loadLevelColumn(propId: number) {
        ensureColumn(propId)
        if (!propertyHasRows(propId)) {
            columnProgress[propId] = { counter: slotCount, max: slotCount }
            return
        }
        const parseValue = (v: any) => typeof v === 'string' ? JSON.parse(v) : v
        let counter = 0
        await apiStreamRowsColumn(rowKind, propId, (chunk) => {
            const progress = columnProgress[propId]
            if (progress.phase === 'waiting') {
                progress.phase = 'receiving'
                progress.receivedAt = performance.now()
            }
            if (chunk.total !== undefined) progress.max = chunk.total
            const ids = chunk.ids || []
            counter += ids.length
            columnProgress[propId].counter = counter
            for (let i = 0; i < ids.length; i++) {
                const slot = slotMap.get(ids[i])
                if (slot !== undefined) writeSlot(propId, slot, parseValue(chunk.values[i]))
            }
        })
        columnProgress[propId].phase = 'building'
        const col = columnData[propId]
        if (col?.kind === 'tag') col.csr = buildCSR(col.sparse, slotCount)
    }

    /**
     * File rows only: write the values of a file delta (`values` by file id, JSON strings) and
     * its clears. Columns not loaded are skipped: they load the right state when asked. Returns
     * the file ids touched.
     */
    function applyRowValues(chunks: { propertyId: number, ids: number[], values: any[] }[] | undefined,
                            empties: { propertyId: number, fileId: number }[] | undefined): number[] {
        const touched: number[] = []
        const changed = new Set<number>()
        const parseValue = (v: any) => typeof v === 'string' ? JSON.parse(v) : v
        for (const chunk of chunks ?? []) {
            if (fullColumnStatus[chunk.propertyId] !== 'loaded') continue
            changed.add(chunk.propertyId)
            for (let i = 0; i < chunk.ids.length; i++) {
                const slot = slotMap.get(chunk.ids[i])
                if (slot === undefined) continue
                writeSlot(chunk.propertyId, slot, parseValue(chunk.values[i]))
                touched.push(chunk.ids[i])
            }
        }
        for (const e of empties ?? []) {
            if (fullColumnStatus[e.propertyId] !== 'loaded') continue
            const slot = slotMap.get(e.fileId)
            if (slot === undefined) continue
            changed.add(e.propertyId)
            writeSlot(e.propertyId, slot, null)
            touched.push(e.fileId)
        }
        for (const propId of changed) {
            const col = columnData[propId]
            if (col?.kind === 'tag') col.csr = buildCSR(col.sparse, slotCount)
        }
        if (changed.size) refreshDerived(changed)
        return touched
    }

    async function requireTagInverted(propId: number): Promise<void> {
        await requireFullColumn(propId)
        if (_tagInvertedPromise[propId]) return _tagInvertedPromise[propId]
        _tagInvertedPromise[propId] = (async () => {
            const col = columnData[propId]
            if (!col || col.kind !== 'tag') return
            const tmp: Record<number, number[]> = {}
            for (let s = 0; s < slotCount; s++) {
                const tags = col.sparse[s]
                if (!tags) continue
                for (const t of tags) {
                    if (!tmp[t]) tmp[t] = []
                    tmp[t].push(s)
                }
            }
            for (const [tagIdStr, slots] of Object.entries(tmp))
                tagInverted[Number(tagIdStr)] = new Int32Array(slots).sort()
        })()
        return _tagInvertedPromise[propId]
    }

    /**
     * Scrub deleted tag ids out of every loaded tag column. Returns the instance ids whose value
     * changed, which is the dirty set the collections recompute from — see the `emptyTags`
     * branch of dataStore.applyCommit for why a delete has to reach the columns at all.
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
            // The CSR mirrors sparse, and the inverted index is keyed by tag id: both describe
            // the column as it was before the scrub.
            col.csr = undefined
            for (const s of slots) touched.push(instanceIds[s])
        }
        for (const id of drop) delete tagInverted[id]
        return touched
    }

    /**
     * Instance ids whose value in a loaded tag column names any of `tagIds`. Scans the columns
     * instead of reading tagInverted, which is built once and not kept up to date by writes.
     * A column that is not loaded holds no value the filter / sort / group pipeline reads.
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

    function getFullyLoadedPropIds(): number[] {
        return Object.keys(fullColumnStatus).map(Number).filter(id => fullColumnStatus[id] === 'loaded')
    }

    function sha1Index(): Map<string, number> {
        if (sha1Head) return sha1Head
        const head = new Map<string, number>()
        const next = new Int32Array(slotCount)
        // Walk backwards so each chain runs in slot order.
        for (let s = slotCount - 1; s >= 0; s--) {
            const sha1 = sha1s[s]
            if (sha1 == null) { next[s] = -1; continue }
            next[s] = head.get(sha1) ?? -1
            head.set(sha1, s)
        }
        sha1Head = head
        sha1Next = next
        return head
    }

    function getInstancesBySha1(sha1: string): number[] {
        const ids: number[] = []
        for (let s = sha1Index().get(sha1) ?? -1; s !== -1; s = sha1Next[s]) {
            if (!deletedMask[s]) ids.push(instanceIds[s])
        }
        return ids
    }

    // Ids of the live rows whose `fileIds` value is `fileId` (instance rows: a path id).
    function getInstancesByFileId(fileId: number): number[] {
        if (!fileChains) fileChains = buildChains<number>(fileIds, slotCount)
        return chainSlots(fileChains, fileId, deletedMask).map(s => instanceIds[s])
    }

    function firstSlotOfSha1(sha1: string): number | undefined {
        return sha1Index().get(sha1)
    }

    /** Instance rows: the live slots covered by a storage file (file rows' id). */
    function slotsOfFile(fileId: number): number[] {
        if (!parentChains) parentChains = buildChains<number>(parents, slotCount)
        const slots = chainSlots(parentChains, fileId, deletedMask)
        // rows whose parent is not known yet: by hash
        const files = useFileColumnStore()
        const fslot = files.slotMap.get(fileId)
        const sha1 = fslot === undefined ? null : files.sha1s()[fslot]
        if (sha1) for (let s = sha1Index().get(sha1) ?? -1; s !== -1; s = sha1Next[s]) {
            if (!deletedMask[s] && parents[s] <= 0) slots.push(s)
        }
        return slots
    }

    /** Instance rows: ids of the instances covered by storage files. */
    function instancesOfFiles(fileIds: Iterable<number>): number[] {
        const ids: number[] = []
        for (const f of fileIds) for (const s of slotsOfFile(f)) ids.push(instanceIds[s])
        return ids
    }

    function getActivePropIds(): number[] {
        return Object.keys(fullColumnStatus)
            .map(Number)
            .filter(id => fullColumnStatus[id] === 'loaded' || fullColumnStatus[id] === 'loading')
    }

    async function updateFromLoadResult(result: LoadResult): Promise<void> {
        // Its ids are instance ids: file and subimage rows are updated from their level delta
        // (applyRowValues).
        if (rowKind !== 'instance') return
        const tasks: Promise<void>[] = []
        
        // Collect all distinct property IDs targeted by this payload
        const targetPropIds = new Set<number>()
        result.instanceValues?.forEach(v => targetPropIds.add(v.propertyId))
        result.imageValues?.forEach(v => targetPropIds.add(v.propertyId))
        result.fileValues?.forEach(v => targetPropIds.add(v.propertyId))

        console.log('[delta] updateFromLoadResult (upserts)', {
            targetPropIds: [...targetPropIds],
            statuses: [...targetPropIds].map(p => ({ propId: p, status: fullColumnStatus[p] })),
            instanceValues: result.instanceValues?.map(v => ({ propertyId: v.propertyId, ids: (v as any).ids, values: v.values })),
        })

        for (const propId of targetPropIds) {
            // A view reads the file rows, which the file delta updates.
            if (isView(propId)) continue
            const status = fullColumnStatus[propId]

            // DISMISS IF NOT REQUESTED: Ignore updates if column is empty or uninitialized
            if (!status || status === 'empty') {
                continue
            }

            tasks.push((async () => {
                // WAY FOR LOAD TO END IF LOADING: Await the active flight promise before writing updates
                if (status === 'loading' && _fullColumnPromise[propId]) {
                    await _fullColumnPromise[propId]
                }

                // UPDATE WHEN LOADED
                const parseValue = (v: any) => typeof v === 'string' ? JSON.parse(v) : v

                // Process Instance Values
                if (result.instanceValues) {
                    const chunks = result.instanceValues.filter(v => v.propertyId === propId)
                    for (const chunk of chunks) {
                        const ids = (chunk as any).instanceIds || (chunk as any).ids || []
                        for (let i = 0; i < ids.length; i++) {
                            const slot = slotMap.get(Number(ids[i]))
                            if (slot !== undefined) writeSlot(propId, slot, parseValue(chunk.values[i]))
                        }
                    }
                }

                // Process Image SHA1 Values
                if (result.imageValues) {
                    const chunks = result.imageValues.filter(v => v.propertyId === propId)
                    for (const chunk of chunks) {
                        for (let i = 0; i < chunk.sha1s.length; i++) {
                            const matchingIds = getInstancesBySha1(chunk.sha1s[i])
                            const parsed = parseValue(chunk.values[i])
                            for (const id of matchingIds) {
                                const slot = slotMap.get(id)
                                if (slot !== undefined) writeSlot(propId, slot, parsed)
                            }
                        }
                    }
                }

                // Process File ID Values
                if (result.fileValues) {
                    const chunks = result.fileValues.filter(v => v.propertyId === propId)
                    for (const chunk of chunks) {
                        for (let i = 0; i < chunk.fileIds.length; i++) {
                            const matchingIds = getInstancesByFileId(chunk.fileIds[i])
                            const parsed = parseValue(chunk.values[i])
                            for (const id of matchingIds) {
                                const slot = slotMap.get(id)
                                if (slot !== undefined) writeSlot(propId, slot, parsed)
                            }
                        }
                    }
                }

                // Post-update structural cleanup for compression formats
                const col = columnData[propId]
                if (col?.kind === 'tag') {
                    col.csr = buildCSR(col.sparse, slotCount)
                }
            })())
        }

        await Promise.all(tasks)
        refreshDerived(targetPropIds)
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

    // Instance-id convenience wrappers (the mask itself is slot-indexed).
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
        sha1s = []
        sha1Head = null
        sha1Next = new Int32Array(0)
        fileIds = new Int32Array(0)
        fileChains = null
        parents = new Int32Array(0)
        crops = new Float32Array(0)
        parentChains = null
        cover = new Int32Array(0)
        fileCounts = new Int32Array(0)
        imageHashes.clear()
        imagesVersion.value++
        coverRows = -1
        coverFiles = -1

        _instanceIdPropId = null
        _sha1PropId = null
        _fileIdPropId = null
        for (const k of Object.keys(columnData)) delete columnData[Number(k)]
        for (const k of Object.keys(columnFetched)) delete columnFetched[Number(k)]
        for (const k of Object.keys(_propTypes)) delete _propTypes[Number(k)]
        for (const k of Object.keys(_propModes)) delete _propModes[Number(k)]
        for (const k of Object.keys(_propSystem)) delete _propSystem[Number(k)]
        for (const k of Object.keys(derivedColumns)) delete derivedColumns[Number(k)]
        for (const k of Object.keys(fullColumnStatus)) delete fullColumnStatus[Number(k)]
        for (const k of Object.keys(columnProgress)) delete columnProgress[Number(k)]
        for (const k of Object.keys(_fullColumnPromise)) delete _fullColumnPromise[Number(k)]
        for (const k of Object.keys(tagInverted)) delete tagInverted[Number(k)]
        for (const k of Object.keys(_tagInvertedPromise)) delete _tagInvertedPromise[Number(k)]
        instanceCount.value = 0
        isReady.value = false
    }

    return {
        isReady, instanceCount,
        slotMap,
        slotCount() { return slotCount },
        slotEpoch() { return slotEpoch },
        deletedMask() { return deletedMask },
        // The raw slot-indexed mask, for callers scanning many slots (isSelected per slot is a
        // map lookup each time). Read selectionTick(ns) too to stay reactive.
        selectionMask(ns = 'global') { return selectionMasks.get(ns) },
        instanceIds() { return instanceIds },
        sha1s() { return sha1s },
        fileIds() { return fileIds },
        parents() { return parents },

        columnData, columnFetched, tagInverted,
        fullColumnStatus,
        columnProgress,
        baseProgress,
        onSelectionChange,
        selectionVersion,
        systemProps,

        init, getRawBuffer, rawColumn, coverIndex, slotsOfFile, instancesOfFiles, firstSlotOfSha1, readSlot, writeSlot, isFetched, ensureColumn,
        addInstances, setParents, setCrops, fileCountOf, setFileCounts, imagesOf, imagesVersion, cropOf, markSlotDeleted, clearCell, registerProperty,
        registerDerived, refreshDerived,
        requireFullColumn, requireTagInverted, getFullyLoadedPropIds, removeTagIds, instancesWithTagIds,
        isSelected, isSelectedId, select, deselect, selectIds, deselectIds,
        clearSelection, getSelectedIds, selectedCount,
        ensureNamespace, disposeNamespace, selectionTick,
        getInstancesBySha1, getInstancesByFileId, updateFromLoadResult, applyRowValues,
        clear,
        rowKind,
        propertyHasRows,
    }
}

export const useColumnStore = defineStore('columnStore', () => createRowStore('instance'))
export const useFileColumnStore = defineStore('fileColumnStore', () => createRowStore('file'))
export const useSubimageColumnStore = defineStore('subimageColumnStore', () => createRowStore('subimage'))
export type RowStore = ReturnType<typeof useColumnStore>

/** The store holding the rows of a kind. */
export function rowStore(kind: RowKind | undefined): RowStore {
    if (kind === 'file') return useFileColumnStore() as unknown as RowStore
    if (kind === 'subimage') return useSubimageColumnStore() as unknown as RowStore
    return useColumnStore() as unknown as RowStore
}

/**
 * The rows of one level, as the engine and the components see them.
 * The slots `0..n-1`, the columns and the selection live in `rows`; `parent` links a level to
 * the level above it (instance → file, through the cover index). Each source keeps its own id
 * space. A collection resolves its source once, from its row kind (CollectionManager.source;
 * components: useRowSource).
 */
export interface RowSource {
    kind: RowKind
    rows: RowStore
    /** Instance and subimage rows: the file rows and the parent index (slot → file slot). */
    parent: { source: RowSource, index(): Int32Array } | null
    /** Does this property have values on these rows? False: not offered, saved uses skipped. */
    applies(prop: { mode?: PropertyMode, systemKey?: string } | undefined): boolean
    /** The ids of the rows, slot order, once the base (`/rows/{level}/base`) is loaded. */
    load(): Promise<{ ids: Int32Array }>
    /**
     * What a slot shows: the hash of its image (an instance: its cover file's; a subimage: its
     * file's, with `crop` the rectangle, fractions of the EXIF-rotated frame).
     */
    media(slot: number): { sha1: string | null, crop?: { x0: number, y0: number, x1: number, y1: number } }
    /** Called with the row ids a delta touched on this level (rows or values). */
    onDelta(cb: (ids: number[]) => void): () => void
}

const deltaListeners: Record<RowKind, Set<(ids: number[]) => void>> = { instance: new Set(), file: new Set(), subimage: new Set() }

/** dataStore: tell the listeners of a level which of its rows a delta touched. */
export function emitRowDelta(kind: RowKind, ids: number[]) {
    if (!ids.length) return
    for (const cb of deltaListeners[kind]) cb(ids)
}

function makeSource(kind: RowKind): RowSource {
    const source: RowSource = {
        kind,
        get rows() { return rowStore(kind) },
        parent: kind !== 'file'
            ? { get source() { return rowSource('file') }, index: () => rowStore(kind).coverIndex() }
            : null,
        applies: prop => !!prop && propertyApplies(kind, prop.mode, prop.systemKey),
        async load() {
            const rows = rowStore(kind)
            while (!rows.isReady) await new Promise(r => setTimeout(r, 50))
            return { ids: rows.instanceIds().slice(0, rows.slotCount()) }
        },
        media(slot: number) {
            const rows = rowStore(kind)
            const crop = rows.cropOf(slot)
            return crop ? { sha1: rows.sha1s()[slot] ?? null, crop } : { sha1: rows.sha1s()[slot] ?? null }
        },
        onDelta(cb) {
            deltaListeners[kind].add(cb)
            return () => { deltaListeners[kind].delete(cb) }
        },
    }
    return source
}

const sources: Record<RowKind, RowSource> = {
    instance: makeSource('instance'), file: makeSource('file'), subimage: makeSource('subimage'),
}

export function rowSource(kind: RowKind | undefined): RowSource {
    return sources[kind ?? 'instance']
}

/**
 * Carry a selection from one level to the other through the parent index: instances → their
 * cover files, subimages → their files, files → all their instances or subimages; instance ↔
 * subimage through the files. The target selection is replaced. Returns the number of rows
 * selected on the target.
 */
export function convertSelection(from: RowKind, to: RowKind, ns = 'global'): number {
    if (from === to) return rowStore(to).selectedCount(ns)
    let n = 0
    for (const step of selectionPath(from, to)) {
        const child = rowStore(step.from === 'file' ? step.to : step.from)
        n = moveSelection(rowStore(step.from), rowStore(step.to), step.from !== 'file',
            () => child.coverIndex(), id => child.slotsOfFile(id), ns)
    }
    return n
}
