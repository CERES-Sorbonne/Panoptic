import { defineStore } from 'pinia'
import { computed, markRaw, reactive, shallowRef } from 'vue'
import { deletedID, PropertyMode, isField } from '../models'
import { apiGetValues } from '../api/projectApi'
import { cellFromServer } from '../lib/columns'
import { propertyApplies } from '../lib/rowIndex'
import { Box, RowKind, rowStore } from './columnStore'
import { useDataStore } from './dataStore'

export type PropertyValueStatus = 'pending' | 'confirmed' | 'error'

export interface InstanceEntry {
    id: number
    /** The content shown: the cover of an instance, else the row itself. */
    contentId: number | null
    /** Add `?size=` for a size. */
    imageUrl: string
    /** By property id. A tag cell is a list of ids, a date an ISO text. */
    properties: Record<number, any>
    propertyStatus: Record<number, PropertyValueStatus>
    selected: boolean
    /** 'content' / 'subcontent' for an entry of those row stores: `id` is an id of that kind. */
    rowKind?: RowKind
    /** Subcontent entries: the content it is a part of, and where in it (fractions). */
    parentId?: number | null
    box?: Box | null

    // the built-in properties, by name, once they are read
    width?: number
    height?: number
    [systemKey: string]: any
}

// Placeholder used by components that render before an instance has streamed in.
export function emptyInstanceEntry(id: number): InstanceEntry {
    return { id, contentId: null, imageUrl: '', properties: {}, propertyStatus: {}, selected: false }
}

type Registration = { instanceIds: number[]; propIds: number[] }
type Pairs = Map<number, Set<number>>

/**
 * The display entries of one kind of rows: the values the views show, read for the visible rows
 * only. The column store holds what filters, sorts and groups need, and is never ahead of the
 * backend; an edit shows here first (`pending`).
 */
function createEntryStore(rowKind: RowKind) {
    const columnStore = rowStore(rowKind)
    const dataStore = useDataStore()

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

    // The (row, property) pairs already read, with or without a value, and those being read.
    // What is read stays right: every change of a value comes with the deltas.
    const fetched: Pairs = markRaw(new Map())
    const inFlight: Pairs = markRaw(new Map())
    let epoch = 0

    let batchTimer: ReturnType<typeof setTimeout> | null = null

    function isAvailable(id: number, pid: number): boolean {
        return !!fetched.get(id)?.has(pid) || !!inFlight.get(id)?.has(pid)
    }

    function addPair(map: Pairs, id: number, pid: number) {
        let set = map.get(id)
        if (!set) { set = new Set<number>(); map.set(id, set) }
        set.add(pid)
    }

    function delPair(map: Pairs, id: number, pid: number) {
        const set = map.get(id)
        if (!set) return
        set.delete(pid)
        if (set.size === 0) map.delete(id)
    }

    // --- entries ---

    function createEntry(id: number): InstanceEntry {
        const entry = emptyInstanceEntry(id)
        if (rowKind !== 'instance') entry.rowKind = rowKind
        placeEntry(entry)
        const slot = columnStore.slotMap.get(id)
        if (slot !== undefined) {
            entry.selected = columnStore.isSelected(slot)
            for (const prop of dataStore.propertyList) {
                if (prop.systemKey && columnStore.fullColumnStatus[prop.id] === 'loaded') {
                    entry[prop.systemKey] = columnStore.readSlot(prop.id, slot)
                }
            }
            entry.id = id
        }
        instanceData[id] = entry
        return instanceData[id]
    }

    // what the entry shows
    function placeEntry(entry: InstanceEntry) {
        const slot = columnStore.slotMap.get(entry.id)
        const contentId = slot === undefined ? null : columnStore.contentOf(slot)
        entry.contentId = contentId
        entry.imageUrl = contentId === null ? '' : dataStore.baseImgUrl + contentId
        if (rowKind === 'subcontent' && slot !== undefined) {
            entry.parentId = columnStore.parentOf(slot)
            entry.box = columnStore.boxOf(slot)
        }
    }

    function writeValue(entry: InstanceEntry, pid: number, value: any, status: PropertyValueStatus) {
        if (value === undefined || value === null) delete entry.properties[pid]
        else entry.properties[pid] = value
        entry.propertyStatus[pid] = status
        const key = dataStore.properties[pid]?.systemKey
        if (key && key !== 'id') entry[key] = value
    }

    // --- registration ---

    function sameIds(a: number[], b: number[]) {
        if (a.length !== b.length) return false
        for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false
        return true
    }

    /** Say which rows and properties a view shows: their values are read, all views together. */
    function register(key: string, instanceIds: number[], propIds: number[]) {
        // A view remounted on a level switch can name, for one frame, slots of the previous
        // level's result that this store does not have (no id): skip them.
        if (instanceIds.some(id => id == null)) instanceIds = instanceIds.filter(id => id != null)
        propIds = propIds.filter(id => id != null)
        const previous = registrations.get(key)
        if (!previous || !sameIds(previous.instanceIds, instanceIds) || !sameIds(previous.propIds, propIds)) {
            registrations.set(key, { instanceIds: [...instanceIds], propIds: [...propIds] })
            registrationsChanged.value++
            for (const id of instanceIds) if (!instanceData[id]) createEntry(id)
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
        // Registrations needing the same properties make one request; distinct sets stay apart.
        const groups = new Map<string, { propIds: number[]; ids: Set<number> }>()
        for (const reg of registrations.values()) {
            if (reg.instanceIds.length === 0 || reg.propIds.length === 0) continue
            const propIds = [...new Set(reg.propIds)].sort((a, b) => a - b)
            const sig = propIds.join(',')
            let group = groups.get(sig)
            if (!group) { group = { propIds, ids: new Set<number>() }; groups.set(sig, group) }
            for (const id of reg.instanceIds) group.ids.add(id)
        }
        await Promise.all([...groups.values()].map(g => ensureValues([...g.ids], g.propIds).catch(e => {
            console.error('[instanceStore] values not read', e)
        })))
    }

    /** Read the values of rows that are not there yet. */
    async function ensureValues(ids: number[], propIds: number[]): Promise<void> {
        const missing = ids.filter(id => propIds.some(pid => !isAvailable(id, pid)))
        if (missing.length === 0) return
        const at = epoch, since = dataStore.lastSequence
        for (const id of missing) for (const pid of propIds) addPair(inFlight, id, pid)
        try {
            await readValues(missing, propIds, () => at === epoch)
            if (at !== epoch) return
            // A delta applied meanwhile can be newer than the answer: read again.
            if (dataStore.lastSequence !== since) scheduleFetch()
            else for (const id of missing) for (const pid of propIds) addPair(fetched, id, pid)
        } finally {
            if (at === epoch) for (const id of missing) for (const pid of propIds) delPair(inFlight, id, pid)
        }
    }

    async function readValues(ids: number[], propIds: number[], alive: () => boolean) {
        const props = propIds.map(pid => dataStore.properties[pid]).filter(p => p && propertyApplies(rowKind, p))
        const own = props.filter(p => !isField(p.id) && p.mode === (rowKind === 'instance' ? PropertyMode.instance : PropertyMode.content))
        // an instance shows the values of its cover
        const ofCover = rowKind === 'instance' ? props.filter(p => !isField(p.id) && p.mode === PropertyMode.content) : []
        const fields = props.filter(p => isField(p.id))

        const rowsOfCover = new Map<number, number[]>()
        if (ofCover.length) {
            for (const id of ids) {
                const slot = columnStore.slotMap.get(id)
                const cover = slot === undefined ? null : columnStore.contentOf(slot)
                if (cover === null) continue
                if (rowsOfCover.has(cover)) rowsOfCover.get(cover)!.push(id)
                else rowsOfCover.set(cover, [id])
            }
        }
        const [ownCells, coverCells] = await Promise.all([
            own.length ? apiGetValues(ids, own.map(p => p.id)) : [],
            rowsOfCover.size ? apiGetValues([...rowsOfCover.keys()], ofCover.map(p => p.id)) : [],
            ...fields.map(p => columnStore.requireFullColumn(p.id)),
        ])
        if (!alive()) return

        const cells = new Map<number, Map<number, any>>()   // property -> row -> value
        for (const p of props) cells.set(p.id, new Map())
        for (const part of ownCells) {
            part.ids.forEach((id, i) => cells.get(part.propertyId)!.set(id, part.values[i]))
        }
        for (const part of coverCells) {
            part.ids.forEach((c, i) => rowsOfCover.get(c)?.forEach(id => cells.get(part.propertyId)!.set(id, part.values[i])))
        }
        for (const id of ids) {
            const slot = columnStore.slotMap.get(id)
            if (slot === undefined) continue
            const entry = instanceData[id] ?? createEntry(id)
            for (const p of props) {
                if (entry.propertyStatus[p.id] === 'pending') continue
                const value = isField(p.id) ? columnStore.readSlot(p.id, slot) : cells.get(p.id)!.get(id)
                writeValue(entry, p.id, value instanceof Date ? value.toISOString() : cellFromServer(p.type, value), 'confirmed')
            }
        }
    }

    // --- changes ---

    /** Values confirmed by the backend, as it gives them. */
    function applyValues(propertyId: number, ids: number[], values: any[]) {
        const type = dataStore.properties[propertyId]?.type
        for (let i = 0; i < ids.length; i++) {
            const entry = instanceData[ids[i]]
            // an edit still on its way wins
            if (!entry || entry.propertyStatus[propertyId] === 'pending') continue
            writeValue(entry, propertyId, cellFromServer(type, values[i]), 'confirmed')
        }
    }

    /** Rows whose image, files or tags changed: what they show, and read their values again. */
    function refreshRows(ids: Iterable<number>) {
        let any = false
        for (const id of ids) {
            const entry = instanceData[id]
            if (!entry) continue
            any = true
            const slot = columnStore.slotMap.get(id)
            const deleted = slot === undefined || columnStore.deletedMask()[slot] === 1
            entry.id = id
            placeEntry(entry)
            if (deleted) entry.id = deletedID
            fetched.delete(id)
        }
        if (any) scheduleFetch()
    }

    /** Write a value locally, before or without its confirmation by the backend. */
    function setLocalValue(id: number, propertyId: number, value: any, status: PropertyValueStatus) {
        const entry = instanceData[id]
        if (entry) writeValue(entry, propertyId, value, status)
    }

    function clear() {
        epoch++
        for (const k of Object.keys(instanceData)) delete instanceData[Number(k)]
        registrations.clear()
        fetched.clear()
        inFlight.clear()
        if (batchTimer !== null) { clearTimeout(batchTimer); batchTimer = null }
        registrationsChanged.value++
    }

    return {
        instanceData, registeredInstanceCount,
        register, unregister, ensureValues,
        applyValues, refreshRows, setLocalValue,
        clear,
        rowKind,
    }
}

export const useInstanceStore = defineStore('instanceStore', () => createEntryStore('instance'))
export const useContentEntryStore = defineStore('contentEntryStore', () => createEntryStore('content'))
export const useSubcontentEntryStore = defineStore('subcontentEntryStore', () => createEntryStore('subcontent'))
export type EntryStore = ReturnType<typeof useInstanceStore>

/** The entry store of a row kind. */
export function entryStore(kind: RowKind | undefined): EntryStore {
    if (kind === 'content') return useContentEntryStore() as unknown as EntryStore
    if (kind === 'subcontent') return useSubcontentEntryStore() as unknown as EntryStore
    return useInstanceStore()
}
