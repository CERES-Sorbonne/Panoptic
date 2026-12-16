import { defineStore } from 'pinia'
import { computed, markRaw, reactive, shallowRef } from 'vue'
import { deletedID, ImageValuesArray, InstanceValuesArray, FileValuesArray, LoadResult, isLocalProperty } from '../models'
import { apiGetRowValues, projectApi } from '../api/projectApi'
import { SERVER_PREFIX } from '../api/panopticApi'
import { RowKind, rowStore } from './columnStore'
import { usePanopticStore } from './panopticStore'
import { useDataStore } from './dataStore' // <-- Imported to access property definitions

export type PropertyValueStatus = 'pending' | 'confirmed' | 'error'

export interface InstanceEntry {
    id: number
    sha1: string
    imageUrl: string
    properties: Record<number, any>
    propertyStatus: Record<number, PropertyValueStatus>
    selected: boolean
    /** 'file' / 'subimage' for an entry of those row stores: `id` is then a file / subimage id. */
    rowKind?: RowKind
    /** Subimage entries: the rectangle shown, fractions of the EXIF-rotated frame of `sha1`. */
    crop?: { x0: number, y0: number, x1: number, y1: number }

    width?: number
    height?: number
    [systemKey: string]: any // <-- Index signature to allow dynamic direct keys safely
}

// Placeholder used by components that render before an instance has streamed in.
export function emptyInstanceEntry(id: number): InstanceEntry {
    return { id, sha1: '', imageUrl: '', properties: {}, propertyStatus: {}, selected: false }
}

type Registration = { instanceIds: number[]; propIds: number[] }

// The display entries of one row store (see columnStore RowKind). Instance and file entries
// live in two stores because their ids overlap.
function createEntryStore(rowKind: RowKind) {
    const columnStore = rowStore(rowKind)
    const valuesRoute = rowKind === 'file' ? '/files/values' : '/instances/values'

    // Values of (ids x propIds), `{id: {propId: value}}`, for the registered (visible) rows.
    // Subimage rows read /rows/subimage/values, so a large set is not loaded column by column.
    // A property made up by the front (file_count) is read from its column, not asked for.
    async function fetchValues(ids: number[], propIds: number[]): Promise<Record<number, Record<number, any>>> {
        const local = propIds.filter(isLocalProperty)
        const remote = propIds.filter(p => !isLocalProperty(p))
        let data: Record<number, Record<number, any>> = {}
        if (remote.length) {
            if (rowKind === 'subimage') data = await apiGetRowValues('subimage', ids, remote)
            else data = (await projectApi.post(valuesRoute, { ids, prop_ids: remote })).data
        }
        for (const pid of local) {
            if (rowKind !== 'instance') continue   // instance rows only
            await columnStore.requireFullColumn(pid)
            for (const id of ids) {
                const slot = columnStore.slotMap.get(id)
                const value = slot === undefined ? null : columnStore.readSlot(pid, slot)
                if (value == null) continue
                ;(data[id] ??= {})[pid] = value
            }
        }
        return data
    }
    const dataStore = useDataStore() // <-- Initialized dataStore

    const instanceData = reactive<Record<number, InstanceEntry>>({})
    const registrations = markRaw(new Map<string, Registration>())
    // Distinct instances over all registrations, for the column status dropdown. Counted when read,
    // not on each register: the scrollers re-register on every window change, and the count went
    // over every registration's ids each time for a number shown only while that dropdown is open.
    const registrationsChanged = shallowRef(0)
    const registeredInstanceCount = computed(() => {
        registrationsChanged.value
        const unique = new Set<number>()
        for (const { instanceIds } of registrations.values())
            for (const id of instanceIds) unique.add(id)
        return unique.size
    })

    // Per-pair load tracking. A (instanceId, propId) pair is "available" when it is
    // already loaded (fetched) or currently being requested (inFlight) — in both cases
    // fetchAll skips it. fetched also fixes the null-value gap: a pair the server
    // returns no value for is still marked fetched, so we don't re-request it forever.
    const fetched  = markRaw(new Map<number, Set<number>>())
    const inFlight  = markRaw(new Map<number, Set<number>>())
    // The dataStore.lastSequence value the `fetched` cache is consistent with. When the
    // global sequence advances past this, cached values may be stale (deltas only ship
    // active props), so we drop the whole fetched set and re-request for safety.
    let cachedSequence = 0

    let batchTimer: ReturnType<typeof setTimeout> | null = null

    // --- load-state helpers ---

    function isAvailable(id: number, pid: number): boolean {
        return !!fetched.get(id)?.has(pid) || !!inFlight.get(id)?.has(pid)
    }

    function addPair(map: Map<number, Set<number>>, id: number, pid: number) {
        let set = map.get(id)
        if (!set) { set = new Set<number>(); map.set(id, set) }
        set.add(pid)
    }

    function delPair(map: Map<number, Set<number>>, id: number, pid: number) {
        const set = map.get(id)
        if (!set) return
        set.delete(pid)
        if (set.size === 0) map.delete(id)
    }

    // --- registration ---

    // Creates (and stores) the base entry for an instance. projectId defaults to the
    // currently connected project so callers outside register() can build entries too.
    function createEntry(id: number, projectId?: string): InstanceEntry {
        const pid = projectId ?? usePanopticStore().connectionState?.connectedProject ?? ''
        const slot = columnStore.slotMap.get(id)
        const sha1 = slot !== undefined ? (columnStore.sha1s()[slot] ?? '') : ''
        // 1. Create the base entry object
        const entry: InstanceEntry = {
            id,
            sha1,
            imageUrl: `${SERVER_PREFIX}/projects/${pid}/image/by_size/${sha1}`,
            properties: {},
            propertyStatus: {},
            selected: slot !== undefined ? columnStore.isSelected(slot) : false,
        }
        if (rowKind !== 'instance') entry.rowKind = rowKind
        if (rowKind === 'subimage' && slot !== undefined) entry.crop = columnStore.cropOf(slot) ?? undefined

        // 2. Direct root key value assignment
        const propertiesList = dataStore?.properties
            ? Object.values(dataStore.properties)
            : []
        for (const prop of propertiesList) {
            if (prop && prop.systemKey) {
                entry[prop.systemKey] = slot !== undefined && columnStore.isFetched(prop.id, slot)
                    ? columnStore.readSlot(prop.id, slot)
                    : (rowKind !== 'instance' ? undefined : dataStore.getSysField(id, prop.systemKey))
            }
        }
        instanceData[id] = entry
        return entry
    }

    function sameIds(a: number[], b: number[]) {
        if (a.length !== b.length) return false
        for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false
        return true
    }

    function register(key: string, instanceIds: number[], propIds: number[], projectId: string) {
        // A view remounted on a level switch can name, for one frame, slots of the previous
        // level's result that this store does not have (no id): skip them.
        if (instanceIds.some(id => id == null)) instanceIds = instanceIds.filter(id => id != null)
        const previous = registrations.get(key)
        if (previous && sameIds(previous.instanceIds, instanceIds) && sameIds(previous.propIds, propIds)) {
            // A rebuilt window often names the same instances (a refresh, a rebuild in place): the
            // entries exist already. Still fetch: a register is also when values gone stale (see
            // fetchAll's sequence check) are asked for again.
            if (instanceIds.length && propIds.length) scheduleFetch()
            return
        }
        registrations.set(key, { instanceIds: [...instanceIds], propIds: [...propIds] })
        registrationsChanged.value++

        for (const id of instanceIds) {
            if (instanceData[id]) continue
            createEntry(id, projectId)
        }


        if (instanceIds.length && propIds.length) scheduleFetch()
    }

    function unregister(key: string) {
        registrations.delete(key)
        registrationsChanged.value++
    }

    // --- fetch ---

    function scheduleFetch() {
        if (batchTimer !== null) return
        batchTimer = setTimeout(fetchAll, 0)
    }

    async function fetchAll() {
        batchTimer = null

        // Sequence-based invalidation: if the global watermark advanced past the one our
        // cache is valid for, cached pairs may be stale (deltas only ship active props),
        // so drop the whole fetched set and re-request. instanceData is kept to avoid
        // flicker — values get overwritten when the re-fetch lands.
        const reqSeq = (dataStore.lastSequence as unknown as number) ?? 0
        if (reqSeq > cachedSequence) fetched.clear()

        // Group registrations by their prop-set signature so registrations needing the
        // same props collapse into a single rectangular request, while distinct prop sets
        // stay separate (no Cartesian overfetch across components).
        const groups = new Map<string, { propIds: number[]; ids: Set<number> }>()
        for (const reg of registrations.values()) {
            if (reg.instanceIds.length === 0 || reg.propIds.length === 0) continue
            const propIds = [...new Set(reg.propIds)].sort((a, b) => a - b)
            const sig = propIds.join(',')
            let group = groups.get(sig)
            if (!group) { group = { propIds, ids: new Set<number>() }; groups.set(sig, group) }
            for (const id of reg.instanceIds) group.ids.add(id)
        }

        const tasks: Promise<void>[] = []
        for (const group of groups.values()) {
            // Keep only instances still missing at least one prop in this set.
            const requestIds = [...group.ids].filter(id =>
                group.propIds.some(pid => !isAvailable(id, pid)))
            if (requestIds.length === 0) continue

            // Mark in-flight before awaiting so concurrent fetchAll calls skip these pairs.
            for (const id of requestIds)
                for (const pid of group.propIds) addPair(inFlight, id, pid)

            tasks.push((async () => {
                try {
                    applyFetchedValues(await fetchValues(requestIds, group.propIds))
                    // Mark every requested pair fetched — including ones absent from the
                    // response (= confirmed empty), so we never re-request them on a whim.
                    for (const id of requestIds)
                        for (const pid of group.propIds) addPair(fetched, id, pid)
                } catch (e) {
                    console.error('fetchAll group failed', e)
                } finally {
                    for (const id of requestIds)
                        for (const pid of group.propIds) delPair(inFlight, id, pid)
                }
            })())
        }

        if (tasks.length === 0) return
        await Promise.all(tasks)
        // Advance the watermark only after a successful pass over all groups.
        if (reqSeq > cachedSequence) cachedSequence = reqSeq
    }

    function applyFetchedValues(raw: Record<number, Record<number, any>>) {
        for (const [idStr, values] of Object.entries(raw)) {
            const id = Number(idStr)
            const slot = columnStore.slotMap.get(id)
            if (slot === undefined) continue

            // Values can be fetched for instances outside any registration (e.g. ensureValues
            // on a selection), so create the entry rather than dropping the values.
            const entry = instanceData[id] ?? createEntry(id)
            for (const [pidStr, value] of Object.entries(values)) {
                const pid = Number(pidStr)
                entry.properties[pid] = value
                entry.propertyStatus[pid] = 'confirmed'

                // Directly update root value if it's a system property
                const prop = dataStore.properties?.[pid]
                if (prop?.systemKey) {
                    entry[prop.systemKey] = value
                }
            }
        }
    }

    // --- mutations ---

    function markDeleted(id: number) {
        if (instanceData[id]) instanceData[id].id = deletedID
    }

    function importInstanceValuesArray(arrays: InstanceValuesArray[]) {
        for (const arr of arrays) {
            const prop = dataStore.properties?.[arr.propertyId]
            for (let i = 0; i < arr.ids.length; i++) {
                const value = JSON.parse(arr.values[i])
                if (value === undefined) continue
                const id = Number(arr.ids[i])
                if (instanceData[id]) {
                    instanceData[id].properties[arr.propertyId] = value
                    instanceData[id].propertyStatus[arr.propertyId] = 'confirmed'
                    if (prop?.systemKey) {
                        instanceData[id][prop.systemKey] = value
                    }
                }
            }
        }
    }

    function importImageValuesArray(arrays: ImageValuesArray[]) {
        for (const arr of arrays) {
            const prop = dataStore.properties?.[arr.propertyId]
            for (let i = 0; i < arr.sha1s.length; i++) {
                const value = JSON.parse(arr.values[i])
                if (value === undefined) continue
                for (const id of columnStore.getInstancesBySha1(arr.sha1s[i])) {
                    if (instanceData[id]) {
                        instanceData[id].properties[arr.propertyId] = value
                        instanceData[id].propertyStatus[arr.propertyId] = 'confirmed'
                        if (prop?.systemKey) {
                            instanceData[id][prop.systemKey] = value
                        }
                    }
                }
            }
        }
    }

    function importFileValuesArray(arrays: FileValuesArray[]) {
        for (const arr of arrays) {
            const prop = dataStore.properties?.[arr.propertyId]
            for (let i = 0; i < arr.fileIds.length; i++) {
                const value = JSON.parse(arr.values[i])
                if (value === undefined) continue
                for (const id of columnStore.getInstancesByFileId(arr.fileIds[i])) {
                    if (instanceData[id]) {
                        instanceData[id].properties[arr.propertyId] = value
                        instanceData[id].propertyStatus[arr.propertyId] = 'confirmed'
                        if (prop?.systemKey) {
                            instanceData[id][prop.systemKey] = value
                        }
                    }
                }
            }
        }
    }

    /** File entries: values of a file delta, by file id (JSON strings), and its clears. */
    function importFileRowValues(chunks: { propertyId: number, ids: number[], values: any[] }[] | undefined,
                                 empties: { propertyId: number, fileId: number }[] | undefined) {
        for (const chunk of chunks ?? []) {
            const prop = dataStore.properties?.[chunk.propertyId]
            for (let i = 0; i < chunk.ids.length; i++) {
                const entry = instanceData[chunk.ids[i]]
                if (!entry) continue
                const v = chunk.values[i]
                const value = typeof v === 'string' ? JSON.parse(v) : v
                entry.properties[chunk.propertyId] = value
                entry.propertyStatus[chunk.propertyId] = 'confirmed'
                if (prop?.systemKey) entry[prop.systemKey] = value
            }
        }
        for (const e of empties ?? []) {
            const entry = instanceData[e.fileId]
            if (!entry) continue
            delete entry.properties[e.propertyId]
            delete entry.propertyStatus[e.propertyId]
        }
    }

    // --- optimistic UI writes ---

    // Write a value locally (before/independent of backend confirmation) and tag its status.
    // This is the only place UI code should write property values for display — columnStore
    // stays backend-confirmed-only and is reserved for filter/sort/group.
    function setLocalValue(id: number, propertyId: number, value: any, status: PropertyValueStatus) {
        const entry = instanceData[id]
        if (!entry) return
        entry.properties[propertyId] = value
        entry.propertyStatus[propertyId] = status
    }

    function setStatus(id: number, propertyIds: number[], status: PropertyValueStatus) {
        const entry = instanceData[id]
        if (!entry) return
        for (const pid of propertyIds) entry.propertyStatus[pid] = status
    }

    function markConfirmed(ids: number[], propertyIds: number[]) {
        for (const id of ids) setStatus(id, propertyIds, 'confirmed')
    }

    function markError(ids: number[], propertyIds: number[]) {
        for (const id of ids) setStatus(id, propertyIds, 'error')
    }

    // Fetches values for (ids x propIds) pairs not already cached, for callers that need a
    // current value (e.g. tag-merge) outside the normal register()/InstanceData visibility flow.
    async function ensureValues(ids: number[], propIds: number[]): Promise<void> {
        const missingIds = ids.filter(id => propIds.some(pid => !isAvailable(id, pid)))
        if (missingIds.length === 0) return

        for (const id of missingIds) for (const pid of propIds) addPair(inFlight, id, pid)
        try {
            applyFetchedValues(await fetchValues(missingIds, propIds))
            for (const id of missingIds) for (const pid of propIds) addPair(fetched, id, pid)
        } finally {
            for (const id of missingIds) for (const pid of propIds) delPair(inFlight, id, pid)
        }
    }

    function updateFromLoadResult(result: LoadResult) {
        // File and subimage entries follow their level delta (importFileRowValues): the ids
        // here are instance ids.
        if (rowKind !== 'instance') return
        const activeProps = new Set<number>()
        for (const reg of registrations.values())
            for (const pid of reg.propIds) activeProps.add(pid)

        if (activeProps.size === 0) return

        const active = (arr: { propertyId: number }[]) => arr.filter(v => activeProps.has(v.propertyId))

        if (result.instanceValues?.length) importInstanceValuesArray(active(result.instanceValues) as InstanceValuesArray[])
        if (result.imageValues?.length) importImageValuesArray(active(result.imageValues) as ImageValuesArray[])
        if (result.fileValues?.length) importFileValuesArray(active(result.fileValues) as FileValuesArray[])
    }

    function clear() {
        for (const k of Object.keys(instanceData)) delete instanceData[Number(k)]
        registrations.clear()
        fetched.clear()
        inFlight.clear()
        cachedSequence = 0
        if (batchTimer !== null) { clearTimeout(batchTimer); batchTimer = null }
        registrationsChanged.value++
    }

    return {
        instanceData,
        registeredInstanceCount,
        markDeleted,
        register,
        unregister,
        updateFromLoadResult,
        importFileRowValues,
        rowKind,
        setLocalValue,
        markConfirmed,
        markError,
        ensureValues,
        clear,
    }
}

export const useInstanceStore = defineStore('instanceStore', () => createEntryStore('instance'))
export const useFileEntryStore = defineStore('fileEntryStore', () => createEntryStore('file'))
export const useSubimageEntryStore = defineStore('subimageEntryStore', () => createEntryStore('subimage'))
export type EntryStore = ReturnType<typeof useInstanceStore>

/** The entry store of a row kind. */
export function entryStore(kind: RowKind | undefined): EntryStore {
    if (kind === 'file') return useFileEntryStore() as unknown as EntryStore
    if (kind === 'subimage') return useSubimageEntryStore() as unknown as EntryStore
    return useInstanceStore() as unknown as EntryStore
}
