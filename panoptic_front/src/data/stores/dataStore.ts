import { defineStore } from 'pinia'
import { computed, ref, shallowRef, triggerRef } from 'vue'
import {
    Commit, CommitHistory, CommitResult, FIELDS, FieldId, FileSource, FileSourceIndex, Folder, FolderIndex, Instance,
    Property, PropertyGroupId, PropertyGroupIndex, PropertyGroupNode, PropertyGroupOrder, PropertyIndex, PropertyMode,
    PropertyType, PropertyValues, RootNode, Tag, TagIndex, UIDataKeys, deletedID, deletedName, isReadonly,
} from '../models'
import { buildPropertyGroupOrder, objValues } from '../lib/builders'
import {
    Delta, RowCounts, RowKind, StateParts, TagCount, apiCommit, apiGetDelta, apiGetFolderCounts, apiGetHistory,
    apiGetRowCounts, apiGetState, apiGetTagCounts, apiGetUIData, apiRedo, apiSetUIData, apiStartAction, apiUndo,
} from '../api/projectApi'
import { buildFolderNodes, buildTagTree, wouldCreateTagCycle } from '../lib/tree'
import { cellFromServer, cellToServer, folderPathPrefixes } from '../lib/columns'
import { EventEmitter, coalesced, getTagChildren, getTagParents, isTag, sleep } from '@/utils/utils'
import { useTabStore } from './tabStore'
import { usePanopticStore } from './panopticStore'
import { useProjectLoadStore } from './projectLoadStore'
import { SERVER_PREFIX } from '../api/panopticApi'
import { ROW_KINDS, fileTable, loadAllRows, rowStore, useColumnStore, whenFilesReady } from './columnStore'
import { entryStore, useInstanceStore } from './instanceStore'
import { few, grpDebugOn, grpLog } from '@/utils/debugGroup'

/** least time between two runs of one counts refresh */
const COUNTS_MIN_GAP_MS = 1500
const RETRY_MAX_MS = 10_000

/**
 * The data of the open project: its structure (properties, tags, folders...) and every change to
 * it. The rows and their values are in the column stores (what is computed on) and the entry
 * stores (what is shown).
 *
 * A write is always `commit`: the backend stores it, then `sync` brings every store up to date
 * with what the backend has, the same way as for a change of another user.
 */
export const useDataStore = defineStore('dataStore', () => {

    const columnStore = useColumnStore()

    const properties     = shallowRef<PropertyIndex>({})
    const tags           = shallowRef<TagIndex>({})
    const folders        = shallowRef<FolderIndex>({})
    // Bumped whenever the folder structure is replaced, so views that virtualize it can rebuild.
    const foldersRevision = ref(0)
    // Derived from the rows, by `count.folders`: kept apart so a count refresh does not rebuild the tree.
    const folderCounts   = shallowRef<Record<number, number>>({})
    // Bumped when the folders change: a count answer started before must not be kept.
    let folderCountsVersion = 0
    const fileSources    = shallowRef<FileSourceIndex>({})
    const propertyGroups = shallowRef<PropertyGroupIndex>({})
    const propertyOrder  = shallowRef<PropertyGroupOrder>(buildPropertyGroupOrder())
    const propertyTree   = ref<PropertyGroupNode[]>([])
    const history        = ref<CommitHistory>({ undo: [], redo: [] })
    // Several edits in a row each refresh the history. Only the newest answer counts:
    // an older one landing last would put the stacks back to before the last commit.
    let historyRequest   = 0
    // add a content id
    const baseImgUrl     = shallowRef('')

    // rows changed since the last emit, by kind
    const dirty: Record<RowKind, Set<number>> = { instance: new Set(), content: new Set(), subcontent: new Set() }

    const isLoaded      = ref(false)
    const lastSequence  = ref<number>(0)

    const onUndo        = ref(0)
    // bumped when the commit history changed; views showing the commits of everyone read it again
    const historyChanged = ref(0)
    // Each emits the Set of the ids of the rows whose values, tags or images changed.
    const onChange      = new EventEmitter()
    const onContentChange  = new EventEmitter()
    const onSubcontentChange = new EventEmitter()
    const emitters: Record<RowKind, EventEmitter> = { instance: onChange, content: onContentChange, subcontent: onSubcontentChange }
    const levelCounts   = ref<RowCounts | null>(null)

    const propertyList       = computed(() => Object.values(properties.value).filter(f => f.id != deletedID))
    const folderRoots        = computed(() => Object.values(folders.value).filter(f => f.parent == null) as Folder[])
    const tagList            = computed(() => objValues(tags.value).filter(t => t.id !== deletedID))
    const propertyGroupsList = computed(() => objValues(propertyGroups.value))

    const rootNodes = computed<RootNode[]>(() => {
        const result: RootNode[] = []

        // Add file sources with their top-level folders
        for (const source of Object.values(fileSources.value)) {
            const childFolders = Object.values(folders.value).filter(
                f => f.sourceId === source.id && f.parent == null
            ) as Folder[]
            result.push({
                id: source.id,
                name: source.name || `Source ${source.id}`,
                type: 'file_source',
                children: childFolders,
            })
        }

        // Add top-level folders that belong to no file source. A folder naming a source
        // that is gone belongs to a deleted source: it stays hidden, never promoted to a root.
        for (const folder of Object.values(folders.value)) {
            if (folder.parent == null && folder.sourceId == null) {
                result.push({
                    id: folder.id,
                    name: folder.name || `Folder ${folder.id}`,
                    type: 'folder',
                    children: (folder.children || []) as Folder[],
                })
            }
        }

        return result
    })

    // ── Structure ───────────────────────────────────────────────────────────

    function importFolders(list: Folder[]) {
        // Fresh objects: the rows may be sent again by another delta, and the index must not share them.
        folders.value = buildFolderNodes(list.map(f => ({ ...f })))
        folderCountsVersion++
        foldersRevision.value++
    }

    function importFileSources(list: FileSource[]) {
        fileSources.value = Object.fromEntries(list.map(s => [s.id, s]))
    }

    // What an import reads: `propertyList` and `tagList` only follow once their ref is triggered.
    function living<T extends { id: number }>(index: Record<number, T>): T[] {
        return Object.values(index).filter(x => x.id !== deletedID)
    }

    function registerProperty(property: Property) {
        properties.value[property.id] = property
        for (const kind of ROW_KINDS) rowStore(kind).registerProperty(property)
    }

    // The fields of the rows: made here from the rows and the files.
    function registerFields() {
        for (const field of FIELDS) registerProperty({ ...field })
        const contents = rowStore('content')
        const ofFile = (id: FieldId, read: () => (file: { folderId: number, name: string, createdAt: number | null }) => any) => {
            contents.registerDerived(id, {
                ready: whenFilesReady,
                build: () => {
                    const ids = contents.instanceIds(), value = read()
                    return slot => {
                        const file = fileTable.firstOf(ids[slot])
                        return file ? value(file) : null
                    }
                },
            })
        }
        ofFile(FieldId.name, () => f => f.name)
        ofFile(FieldId.folder, () => f => f.folderId)
        ofFile(FieldId.createdAt, () => f => f.createdAt)
        ofFile(FieldId.path, () => {
            const prefixes = folderPathPrefixes(folders.value, fileSources.value)
            return f => prefixes.has(f.folderId) ? prefixes.get(f.folderId) + f.name : null
        })
        columnStore.registerDerived(FieldId.imageCount, {
            ready: () => Promise.resolve(),
            build: () => slot => columnStore.imagesOf(slot).length,
        })
    }

    /** Every property of the project. The deleted ones stay, marked, for what still names them. */
    async function importProperties(list: Property[]) {
        const alive = new Set(list.map(p => p.id))
        for (const old of living(properties.value)) {
            if (old.id < 0 || alive.has(old.id)) continue
            for (const kind of ROW_KINDS) rowStore(kind).dropColumn(old.id)
            properties.value[old.id] = { ...old, id: deletedID, name: deletedName }
        }
        const reloads: Promise<void>[] = []
        for (const property of list) {
            const old = properties.value[property.id]
            property.tags = old?.tags ?? (isTag(property.type) ? {} : undefined)
            const back = old?.id === deletedID
            registerProperty(property)
            // It came back (an undo): a view can still be using it, so its values are read now.
            if (back) for (const kind of ROW_KINDS) reloads.push(rowStore(kind).requireFullColumn(property.id))
        }
        await Promise.all(reloads)
    }

    /**
     * Every tag of the project. The deleted ones stay, marked, so that a group or a badge still
     * naming one shows a label until it is computed again.
     */
    function importTags(list: NonNullable<StateParts['tags']>) {
        const propertiesOfList = new Map<number, Property[]>()
        for (const p of living(properties.value)) {
            if (p.tagListId == null) continue
            if (propertiesOfList.has(p.tagListId)) propertiesOfList.get(p.tagListId)!.push(p)
            else propertiesOfList.set(p.tagListId, [p])
        }
        const alive = new Set(list.map(t => t.id))
        const removed: number[] = []
        // Edits that can move a row without its value changing: new parents (what a filter on an
        // ancestor matches, which parent groups the row joins; for the whole subtree) and a new
        // name (the order). A new tag is on no row yet, and a color moves nothing.
        const moved = new Set<number>(), reparented: number[] = []
        for (const old of living(tags.value)) {
            if (alive.has(old.id)) continue
            removed.push(old.id)
            old.id = deletedID
            old.value = deletedName
        }
        for (const raw of list) {
            const owners = propertiesOfList.get(raw.listId)
            // of a property this front does not show
            if (!owners) continue
            const old = tags.value[raw.id]
            const tag: Tag = {
                id: raw.id, value: raw.value, parents: raw.parents, color: raw.color,
                propertyId: owners[0].id, count: old?.count ?? 0,
            }
            if (old && old.id !== deletedID) {
                if (!sameIdSet(old.parents, tag.parents)) reparented.push(tag.id)
                else if (old.value !== tag.value) moved.add(tag.id)
            }
            tags.value[tag.id] = tag
            for (const p of owners) (p.tags ??= {})[tag.id] = tag
        }
        _rebuildTagTrees(living(properties.value).map(p => p.id))

        // Read after the rebuild so allChildren is current. A move does not change the moved
        // tag's own subtree, so this is the same set before and after.
        for (const id of reparented) {
            moved.add(id)
            for (const c of tags.value[id]?.allChildren ?? []) moved.add(c)
        }
        for (const kind of ROW_KINDS) {
            const rows = rowStore(kind)
            // A value naming a deleted tag is wrong: it would keep a group for it.
            const changed = rows.removeTagIds(removed)
            for (const id of changed) dirty[kind].add(id)
            for (const id of rows.instancesWithTagIds(moved)) dirty[kind].add(id)
            if (removed.length) entryStore(kind).refreshRows(Object.keys(entryStore(kind).instanceData).map(Number))
        }
    }

    function sameIdSet(a: number[], b: number[]): boolean {
        if (a.length !== b.length) return false
        const s = new Set(a)
        return b.every(id => s.has(id))
    }

    // Rebuild the hierarchy of the given properties (cycle-breaking + children), then refresh
    // the transitive caches every consumer reads. Called on any change to the tag set, deletes
    // included: a delete drops edges, and stale `children` / `allParents` would keep pointing
    // at the removed tag.
    function _rebuildTagTrees(propIds: Iterable<number>) {
        for (const propId of propIds) {
            const propTags = properties.value[propId]?.tags
            if (propTags) buildTagTree(propTags)
        }
        for (const tag of objValues(tags.value)) {
            tag.allChildren = getTagChildren(tag, tags.value)
            tag.allChildren.splice(tag.allChildren.indexOf(tag.id), 1)
            tag.allParents = getTagParents(tag, tags.value)
        }
    }

    /** Tell the views what changed. */
    function emitChanges() {
        // Instance rows read the properties of the contents through their cover.
        for (const id of columnStore.instancesOfContents(dirty.content)) dirty.instance.add(id)
        if (grpDebugOn() && dirty.instance.size) grpLog('1 · dataStore emits dirty', { count: dirty.instance.size, instances: few(dirty.instance) })
        for (const kind of ROW_KINDS) {
            if (!dirty[kind].size) continue
            // a new set: the listeners can keep it
            const ids = dirty[kind]
            dirty[kind] = new Set()
            emitters[kind].emit(ids)
        }
    }

    // ── Following the backend ───────────────────────────────────────────────

    // A big deletion leaves the deleted mask holding mostly dead slots: reload the rows instead of
    // keeping them. Small edits keep their slots (stable scroll, selection, overlays).
    const SPARSE_DEAD_RATIO = 0.25
    const SPARSE_DEAD_MIN = 10_000
    // One reload per page: several writers may ask while it is already on its way.
    let reloadRequested = false

    function reloadPage(reason: string): boolean {
        if (reloadRequested) return false
        reloadRequested = true
        console.warn(`[dataStore] ${reason}: reloading`)
        location.reload()
        return true
    }

    function reloadIfSparse(ratio = SPARSE_DEAD_RATIO, minDead = SPARSE_DEAD_MIN): boolean {
        if (!isLoaded.value || reloadRequested) return false
        for (const kind of ROW_KINDS) {
            const store = rowStore(kind)
            const count = store.slotCount()
            if (!count) continue
            const mask = store.deletedMask()
            let dead = 0
            for (let s = 0; s < count; s++) if (mask[s]) dead++
            if (dead >= minDead && dead / count >= ratio) return reloadPage('many deleted rows')
        }
        return false
    }

    let syncing: Promise<void> | null = null
    let syncAgain = false
    let baseRows: Promise<unknown> = Promise.resolve()
    let epoch = 0

    /** Bring the stores up to what the backend has. Resolves once a read started after the call is applied. */
    function sync(): Promise<void> {
        if (syncing) {
            syncAgain = true
            return syncing
        }
        syncing = follow(epoch).finally(() => {
            syncing = null
            if (syncAgain) return sync()
        })
        return syncing
    }

    async function follow(at: number) {
        let retry = 0
        do {
            syncAgain = false
            try {
                // the rows of a delta are changes of the rows already read
                await baseRows
                if (at !== epoch) return
                const delta = await apiGetDelta(lastSequence.value)
                if (at !== epoch) return
                if (delta.reset === true) {
                    reloadPage('too far behind the backend')
                    return
                }
                await applyDelta(delta)
                retry = 0
            } catch (e) {
                if (at !== epoch) return
                console.error('[dataStore] sync failed', e)
                retry = Math.min(retry ? retry * 2 : 1000, RETRY_MAX_MS)
                await sleep(retry)
                if (at !== epoch) return
                syncAgain = true
            }
        } while (syncAgain)
    }

    async function applyDelta(delta: Exclude<Delta, { reset: true }>) {
        const contents = rowStore('content'), zones = rowStore('subcontent')

        // 1. what is gone
        const goneContents = delta.deleted.content ?? []
        for (const id of columnStore.removeRows(delta.deleted.instance ?? [])) dirty.instance.add(id)
        for (const id of zones.removeRows(goneContents)) dirty.subcontent.add(id)
        for (const id of contents.removeRows(goneContents)) dirty.content.add(id)
        const movedContents = fileTable.remove(delta.deleted.file ?? [])

        // 2. rows: contents first, the others are read through them
        const { rows } = delta
        for (const kind of ['content', 'subcontent', 'instance'] as const) {
            const part = rows[kind]
            if (!part?.ids.length) continue
            rowStore(kind).setRows([part])
            for (const id of part.ids) dirty[kind].add(id)
        }
        if (rows.file) for (const id of fileTable.set(rows.file)) movedContents.add(id)

        // 3. the structure
        if (delta.fileSources) importFileSources(delta.fileSources)
        if (delta.folders) importFolders(delta.folders)
        if (delta.propertyGroups) propertyGroups.value = Object.fromEntries(delta.propertyGroups.map(g => [g.id, g]))
        if (delta.properties) await importProperties(delta.properties)
        if (delta.tags) importTags(delta.tags)
        if (delta.folders || delta.fileSources) {
            contents.refreshDerived()
            for (const kind of ROW_KINDS) entryStore(kind).refreshRows(Object.keys(entryStore(kind).instanceData).map(Number))
        }
        else if (movedContents.size) contents.refreshDerived(movedContents)
        for (const id of movedContents) {
            if (contents.slotMap.has(id)) dirty.content.add(id)
            for (const s of zones.childrenOf(id)) dirty.subcontent.add(zones.instanceIds()[s])
        }
        for (const kind of ROW_KINDS) entryStore(kind).refreshRows(dirty[kind])
        entryStore('instance').refreshRows(columnStore.instancesOfContents(dirty.content))

        // 4. values
        let tagged = false
        for (const { propertyId, ids, values } of delta.values) {
            const prop = properties.value[propertyId]
            if (!prop || prop.id === deletedID) continue
            tagged ||= isTag(prop.type)
            for (const kind of prop.mode === PropertyMode.instance ? ['instance'] as const : ['content', 'subcontent'] as const) {
                for (const id of await rowStore(kind).applyValues(propertyId, ids, values)) dirty[kind].add(id)
                entryStore(kind).applyValues(propertyId, ids, values)
            }
            if (prop.mode === PropertyMode.content) {
                ids.forEach((c, i) => {
                    const covered = columnStore.getInstancesByContent(c)
                    if (covered.length) entryStore('instance').applyValues(propertyId, covered, covered.map(() => values[i]))
                })
            }
        }
        for (const ref of [properties, tags, folders, propertyGroups]) triggerRef(ref)
        if (delta.properties || delta.propertyGroups) buildPropertyTree()
        // Publish the sequence after every listener saw the change: if one throws, the next sync
        // reads the same delta again instead of leaving the other stores unnotified.
        emitChanges()
        lastSequence.value = delta.sequence

        const rowsChanged = !!(rows.instance || rows.content || rows.subcontent || delta.deleted.instance?.length || goneContents.length)
        if (rowsChanged) fetchLevelCounts()
        if (rowsChanged || rows.file || delta.deleted.file?.length || delta.folders || delta.fileSources) fetchFolderCounts()
        if (rowsChanged || tagged || delta.tags) fetchTagCounts()
    }

    // ── Counts ──────────────────────────────────────────────────────────────

    // coalesced: an import sends a delta per batch, and each count reads the whole project
    const fetchLevelCounts = coalesced(async () => {
        try { levelCounts.value = await apiGetRowCounts() } catch { /* project closed */ }
    }, COUNTS_MIN_GAP_MS)

    // The rows the folders are counted in: those of the active collection (set by FilterPanel).
    const countsLevel = ref<RowKind>('content')

    function setCountsLevel(level: RowKind) {
        if (countsLevel.value === level) return
        countsLevel.value = level
        if (isLoaded.value) fetchFolderCounts()
    }

    const fetchTagCounts = coalesced(async () => {
        try {
            const counts: TagCount[] = await apiGetTagCounts()
            for (const tag of Object.values(tags.value)) tag.count = 0
            // a tag is in one list, which several properties can use
            for (const c of counts) if (tags.value[c.tagId]) tags.value[c.tagId].count! += c.count
            triggerRef(tags)
        } catch { /* project closed */ }
    }, COUNTS_MIN_GAP_MS)

    const fetchFolderCounts = coalesced(async () => {
        if (!isLoaded.value) return
        const level = countsLevel.value
        const version = folderCountsVersion
        const project = epoch
        try {
            const counts = await apiGetFolderCounts(level)
            // The project closed, or the folders or level changed: this answer is stale.
            if (project !== epoch || !isLoaded.value || level !== countsLevel.value || version !== folderCountsVersion) return
            folderCounts.value = counts
        } catch { /* project closed */ }
    }, COUNTS_MIN_GAP_MS)

    // ── Opening and closing ─────────────────────────────────────────────────

    async function init() {
        const projectId = usePanopticStore().connectionState?.connectedProject
        baseImgUrl.value = `${SERVER_PREFIX}/projects/${projectId}/images/`

        const progress = useProjectLoadStore()
        const state = await progress.track('data', () => apiGetState())
        registerFields()
        folderCountsVersion++
        folderCounts.value = {}
        importFileSources(state.fileSources ?? [])
        importFolders(state.folders ?? [])
        propertyGroups.value = Object.fromEntries((state.propertyGroups ?? []).map(g => [g.id, g]))
        await importProperties(state.properties ?? [])
        importTags(state.tags ?? [])
        lastSequence.value = state.sequence

        baseRows = loadAllRows()
        baseRows.catch(e => console.error('[dataStore] rows not read', e))
        // the row totals: the view's loading overlay shows them before the rows arrive
        fetchLevelCounts()

        const tabStore = useTabStore()
        await progress.track('tabs', () => tabStore.init())
        for (const ref of [properties, tags, folders, propertyGroups]) triggerRef(ref)
        await progress.track('tree', () => computePropertyTree())
        isLoaded.value = true

        await progress.track('history', () => getHistory())

        // what changed since `/state`, then the counts, once the app is usable
        sync()
        fetchTagCounts()
        fetchFolderCounts()
    }

    function clear() {
        epoch++
        reloadRequested = false
        baseRows = Promise.resolve()
        for (const kind of ROW_KINDS) {
            rowStore(kind).clear()
            entryStore(kind).clear()
            emitters[kind].clear()
            dirty[kind] = new Set()
        }
        fileTable.clear()
        levelCounts.value = null

        properties.value     = {}
        tags.value           = {}
        folders.value        = {}
        foldersRevision.value++
        folderCountsVersion++     // drop an in-flight count answer from the closed project
        folderCounts.value   = {}
        fileSources.value    = {}
        propertyGroups.value = {}
        propertyTree.value   = []
        propertyOrder.value  = buildPropertyGroupOrder()
        history.value        = { undo: [], redo: [] }
        historyRequest++     // drop an in-flight history answer from the closed project

        isLoaded.value     = false
        lastSequence.value = 0
        onUndo.value       = 0
    }

    // ── Writing ─────────────────────────────────────────────────────────────

    /** The one write of the data. Once it resolves, the stores have the change. */
    async function commit(change: Commit): Promise<CommitResult> {
        const values = change.values?.map(v => ({
            ...v, values: v.values.map(x => cellToServer(properties.value[v.propertyId]?.type
                ?? change.properties?.find(p => p.id === v.propertyId)?.type, x)),
        }))
        const res = await apiCommit({ ...change, values })
        await sync()
        if (!reloadIfSparse()) await getHistory()
        return res
    }

    /**
     * Write cells of rows of one kind, in one change. The content properties of instances go to
     * their covers. The views show the values at once, `pending` until they are stored.
     */
    async function setValues(kind: RowKind, cells: PropertyValues[]) {
        await optimistic(kind, cells, async () => { await commit({ values: cells.map(c => onRows(kind, c)) }) })
    }

    // the same cells, by row of the mode of the property
    function onRows(kind: RowKind, cells: PropertyValues): PropertyValues {
        const prop = properties.value[cells.propertyId]
        if (!prop || isReadonly(prop)) throw new Error('This property cannot be written')
        if (prop.mode === PropertyMode.instance && kind !== 'instance') throw new Error('These rows have no instance property')
        if (kind !== 'instance' || prop.mode === PropertyMode.instance) return cells
        const byCover = new Map<number, any>()
        cells.ids.forEach((id, i) => {
            const slot = columnStore.slotMap.get(id)
            const cover = slot === undefined ? null : columnStore.contentOf(slot)
            if (cover !== null) byCover.set(cover, cells.values[i])
        })
        return { propertyId: cells.propertyId, ids: [...byCover.keys()], values: [...byCover.values()] }
    }

    async function optimistic(kind: RowKind, cells: PropertyValues[], write: () => Promise<void>) {
        type Shown = { kind: RowKind, id: number, propertyId: number, old: any, value: any }
        const shown: Shown[] = []
        const show = (k: RowKind, id: number, propertyId: number, value: any) => {
            const entry = entryStore(k).instanceData[id]
            if (!entry) return
            shown.push({ kind: k, id, propertyId, old: entry.properties[propertyId], value })
            entryStore(k).setLocalValue(id, propertyId, value, 'pending')
        }
        for (const c of cells) {
            const { ids, values } = onRows(kind, c)
            const mode = properties.value[c.propertyId].mode
            ids.forEach((id, i) => {
                if (mode === PropertyMode.instance) return show('instance', id, c.propertyId, values[i])
                show('content', id, c.propertyId, values[i])
                show('subcontent', id, c.propertyId, values[i])
                for (const inst of columnStore.getInstancesByContent(id)) show('instance', inst, c.propertyId, values[i])
            })
        }
        try {
            await write()
        } catch (e) {
            for (const s of shown.reverse()) entryStore(s.kind).setLocalValue(s.id, s.propertyId, s.old, 'error')
            throw e
        }
        for (const s of shown) {
            const entry = entryStore(s.kind).instanceData[s.id]
            // another edit made meanwhile stays pending
            if (entry && sameValue(entry.properties[s.propertyId], s.value)) {
                const type = properties.value[s.propertyId]?.type
                entryStore(s.kind).setLocalValue(s.id, s.propertyId,
                    cellFromServer(type, cellToServer(type, s.value)), 'confirmed')
            }
        }
    }

    function sameValue(a: any, b: any) {
        return a == b || JSON.stringify(a) === JSON.stringify(b)
    }

    const kindOf = (rows: Instance[]): RowKind => rows[0]?.rowKind ?? 'instance'

    /** Give the same value to rows of one kind. */
    async function setPropertyValue(propertyId: number, rows: Instance[] | Instance, value: any) {
        if (!Array.isArray(rows)) rows = [rows]
        if (!rows.length) return
        const ids = [...new Set(rows.map(i => i.id))]
        await setValues(kindOf(rows), [{ propertyId, ids, values: ids.map(() => value) }])
    }

    /** Add tags to what each row has. A `tag` property has one tag: it is replaced. */
    async function setTagPropertyValue(propertyId: number, rows: Instance[] | Instance, value: number[]) {
        if (!Array.isArray(rows)) rows = [rows]
        if (!rows.length || !value.length) return
        const kind = kindOf(rows)
        const ids = [...new Set(rows.map(i => i.id))]
        if (properties.value[propertyId].type === PropertyType.tag) return setPropertyValue(propertyId, rows, value.slice(-1))
        const target = onRows(kind, { propertyId, ids, values: ids })
        await commit({ addTags: [{ propertyId, ids: target.ids, tags: value }] })
    }

    /** One instance per content. Returns the new instance ids. */
    async function createInstances(contentIds: number[]): Promise<number[]> {
        const res = await commit({ instances: contentIds.map((c, i) => ({ id: -1 - i, contents: [c] })) })
        return Object.values(res.ids.instances ?? {})
    }

    async function addTag(propertyId: number, tagValue: string, parentIds?: number[], color = -1): Promise<Tag> {
        if (color === -1) color = Math.floor(Math.random() * 12)
        const res = await commit({ tags: [{ id: -1, propertyId, value: tagValue, parents: parentIds ?? [], color }] })
        return tags.value[res.ids.tags![-1]]
    }

    async function addTagParent(tagId: number, parentId: number) {
        // The backend refuses nothing here: do not store a loop buildTagTree would then ignore.
        if (wouldCreateTagCycle(tags.value, tagId, parentId)) return
        const { parents } = tags.value[tagId]
        if (parents.includes(parentId)) return
        await commit({ tags: [{ id: tagId, parents: [...parents, parentId] }] })
    }

    async function deleteTagParent(tagId: number, parentId: number) {
        await commit({ tags: [{ id: tagId, parents: tags.value[tagId].parents.filter(p => p !== parentId) }] })
    }

    async function deleteTag(tagId: number, dontAsk?: boolean) {
        await commit({ delete: { tags: [tagId] } })
    }

    async function updateTag(tagId: number, value?: any, color?: number) {
        await commit({ tags: [{ id: tagId, value, color }] })
    }

    /** The others become the first. */
    async function mergeTags(tagIds: number[]) {
        await commit({ mergeTags: tagIds })
    }

    async function addProperty(name: string, type: PropertyType, mode: PropertyMode, group?: number): Promise<Property> {
        const propertyGroupId = group != null && group > 0 ? group : undefined
        const res = await commit({ properties: [{ id: -1, name, type, mode, propertyGroupId }] })
        return properties.value[res.ids.properties![-1]]
    }

    async function updateProperty(propertyId: number, name?: string, group?: number) {
        // the groups the front makes itself (default, metadata) are not in the project
        const propertyGroupId = group === undefined ? undefined : group > 0 ? group : null
        await commit({ properties: [{ id: propertyId, name, propertyGroupId }] })
        await useTabStore().getMainTab()?.update()
    }

    async function deleteProperty(propertyId: number) {
        await commit({ delete: { properties: [propertyId] } })
        const tab = useTabStore().getMainTab()
        if (tab) {
            tab.verifyState()
            await tab.update()
        }
    }

    async function addPropertyGroup(name: string) {
        await commit({ propertyGroups: [{ id: -1, name }] })
    }

    async function updatePropertyGroup(id: number, name: string) {
        await commit({ propertyGroups: [{ id, name }] })
    }

    async function deletePropertyGroup(id: number) {
        await commit({ delete: { property_groups: [id] } })
    }

    // ── Folders ─────────────────────────────────────────────────────────────
    // An import is a job: its rows come with the deltas, its progress with the jobs.

    async function addFolder(path: string) {
        await apiStartAction('import.folder', { path })
    }

    async function importIiif(url: string) {
        await apiStartAction('import.iiif', { url })
    }

    async function resyncFileSource(sourceId: number) {
        await apiStartAction('import.resync', { source_id: sourceId })
    }

    async function deleteFolder(folderId: number) {
        await commit({ delete: { folders: [folderId] } })
    }

    async function deleteFileSource(sourceId: number) {
        await apiStartAction('source.delete', { source_id: sourceId })
    }

    // ── History ─────────────────────────────────────────────────────────────

    async function undo() {
        if (!history.value.undo.length) return
        await apiUndo()
        await afterHistoryMove()
    }

    async function redo() {
        if (!history.value.redo.length) return
        await apiRedo()
        await afterHistoryMove()
    }

    async function afterHistoryMove() {
        await sync()
        await getHistory()
        onUndo.value++
    }

    async function getHistory() {
        const request = ++historyRequest
        const res = await apiGetHistory()
        if (request !== historyRequest) return
        history.value = res
        historyChanged.value++
    }

    // ── Order of the properties ─────────────────────────────────────────────

    let savedOrder: PropertyGroupOrder = buildPropertyGroupOrder()

    async function computePropertyTree() {
        savedOrder = (await apiGetUIData())[UIDataKeys.PROPERTY_ORDER] ?? buildPropertyGroupOrder()
        buildPropertyTree()
    }

    function mergeOrder<T extends { id: number }>(items: T[], orderDict: Record<number, number>): Record<number, number> {
        const result: Record<number, number> = {}
        const baseOrder = Number.MAX_SAFE_INTEGER / 2
        for (const item of items) {
            result[item.id] = orderDict.hasOwnProperty(item.id)
                ? orderDict[item.id]
                : baseOrder + item.id
        }
        return result
    }

    function buildPropertyTree() {
        const props  = objValues(properties.value).filter(p => p.id !== deletedID)
        const groups = objValues(propertyGroups.value)

        const groupOrder = mergeOrder(groups, savedOrder.groups)
        const propsOrder = mergeOrder(props, savedOrder.properties)

        const tree: PropertyGroupNode[] = groups.map(g => ({ groupId: g.id, propertyIds: [] }))
        tree.sort((a, b) => groupOrder[a.groupId] - groupOrder[b.groupId])
        tree.push({ groupId: PropertyGroupId.DEFAULT,  propertyIds: [] })
        tree.push({ groupId: PropertyGroupId.METADATA, propertyIds: [] })

        const groupToProperties: { [groupId: number]: number[] } = {}
        tree.forEach(n => { groupToProperties[n.groupId] = [] })
        props.forEach(p => {
            if (p.systemKey) p.propertyGroupId = PropertyGroupId.METADATA
            if (p.propertyGroupId == undefined || !groupToProperties[p.propertyGroupId]) {
                p.propertyGroupId = PropertyGroupId.DEFAULT
            }
            if (groupToProperties[p.propertyGroupId]) groupToProperties[p.propertyGroupId].push(p.id)
        })
        tree.forEach(n => {
            n.propertyIds = groupToProperties[n.groupId]
            n.propertyIds.sort((a, b) => propsOrder[a] - propsOrder[b])
        })

        propertyTree.value = tree
        // The flat order must be derived from the finished tree, not from the merge
        // fallbacks: properties with no saved rank fall back to `baseOrder + id`, which
        // ignores group membership entirely and leaves consumers (getVisibleProperties)
        // showing id order until the user drags something.
        flattenTreeOrder()
        triggerRef(propertyOrder)
    }

    // Renumber propertyOrder from propertyTree positions — the tree is the source of
    // truth for display order, propertyOrder is its flat projection.
    function flattenTreeOrder() {
        const groupOrder: Record<number, number> = {}
        const propOrder:  Record<number, number> = {}
        for (let i = 0; i < propertyTree.value.length; i++) {
            const val = propertyTree.value[i]
            if (val.groupId >= 0) groupOrder[val.groupId] = i
        }
        let i = 0
        for (const node of propertyTree.value) {
            for (const prop of node.propertyIds) { i++; propOrder[prop] = i }
        }
        propertyOrder.value.properties = propOrder
        propertyOrder.value.groups     = groupOrder
    }

    async function triggerPropertyTreeChange() {
        flattenTreeOrder()
        savedOrder = { ...propertyOrder.value }
        await apiSetUIData({ [UIDataKeys.PROPERTY_ORDER]: propertyOrder.value })
        triggerRef(properties)
    }

    /** The id of a built-in property (width, height...). */
    function getSysId(key: string): number | undefined {
        for (const p of propertyList.value) if (p.systemKey === key) return p.id
    }

    return {
        init, clear, isLoaded, lastSequence, sync, commit,
        countsLevel, setCountsLevel, levelCounts,

        folders, foldersRevision, folderCounts, fileSources, rootNodes, instances: useInstanceStore().instanceData, properties, tags, history,
        propertyGroups, propertyGroupsList, propertyTree, propertyOrder,
        folderRoots, tagList, propertyList,

        onChange, onContentChange, onSubcontentChange,
        get onSelectionChange() { return columnStore.onSelectionChange },
        onUndo, historyChanged, getHistory, baseImgUrl,

        setValues, setPropertyValue, setTagPropertyValue, createInstances,
        addFolder, importIiif, deleteFolder, deleteFileSource, resyncFileSource, reloadIfSparse,
        addProperty, updateProperty, deleteProperty,
        addTag, addTagParent, deleteTagParent, updateTag, deleteTag, mergeTags,
        addPropertyGroup, updatePropertyGroup, deletePropertyGroup,
        undo, redo,
        triggerPropertyTreeChange, getSysId,
    }
})
