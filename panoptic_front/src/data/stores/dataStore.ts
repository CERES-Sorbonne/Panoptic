import { defineStore } from 'pinia'
import { computed, ref, shallowRef, triggerRef } from 'vue'
import {
    CommitHistory, DbCommit, FilePropertyValue, FileSource, FileSourceIndex, FileValuesArray, Folder, FolderNode, FolderIndex,
    ImagePropertyValue, ImageValuesArray, Instance, InstancePropertyValue, InstanceValuesArray,
    LoadResult, Property, PropertyGroup, PropertyGroupId, PropertyGroupIndex,
    PropertyGroupNode, PropertyGroupOrder, PropertyIndex, PropertyMode, PropertyType,
    RootNode, SourceNode, Tag, TagIndex, UIDataKeys, deletedID, deletedName,
    FILE_COUNT_KEY, FILE_COUNT_PROP_ID,
} from '../models'
import { buildPropertyGroupOrder, objValues } from '../lib/builders'
import {
    apiAddFolder, apiImportIiif, apiAllocatePropertyGroups, apiCommitDelete, apiCommitUpsert, apiDeleteFolder, apiDeleteFileSource,
    apiGetFolders, apiGetFileSources, apiGetFolderCounts, apiGetHistory, apiGetInitState, apiGetTagCounts, apiGetUIData, apiMergeTags,
    apiReImportFolder, apiResyncFileSource, apiRedo, apiSetUIData,
    apiUndo, apiGetLevelCounts, apiSetRowValues, apiCreateInstancesFromFiles, FileDelta, LevelCounts, LevelDelta, RowLevel, TagCount,
} from '../api/projectApi'
import { buildFolderNodes, buildTagTree, wouldCreateTagCycle } from '../lib/tree'
import { folderPathPrefixes } from '../lib/columns'
import {
    EventEmitter, deepCopy, getTagChildren, getTagParents,
    hasPropertyChanges, isTag,
    coalesced,
} from '@/utils/utils'
import { useTabStore } from './tabStore'
import { usePanopticStore } from './panopticStore'
import { useProjectLoadStore } from './projectLoadStore'
import { SERVER_PREFIX } from '../api/panopticApi'
import { emitRowDelta, rowStore, useColumnStore, RowStore } from './columnStore'
import { entryStore, useInstanceStore } from './instanceStore'
import { grpLog, grpDebugOn, few } from '@/utils/debugGroup';

export interface ChangePayload {
    propIds:     number[]
    instanceIds: number[]
}

/** least time between two runs of one counts refresh */
const COUNTS_MIN_GAP_MS = 1500

export const useDataStore = defineStore('dataStore', () => {

    const columnStore   = useColumnStore()
    const instanceStore = useInstanceStore()
    // File rows: one row per storage file, apart from instances.
    const fileColumnStore = rowStore('file')
    const fileEntryStore  = entryStore('file')
    // Subimage rows: rectangles of files, made by plugins.
    const subimageColumnStore = rowStore('subimage')
    const subimageEntryStore  = entryStore('subimage')

    const properties     = shallowRef<PropertyIndex>({})
    const tags           = shallowRef<TagIndex>({})
    const folders        = shallowRef<FolderIndex>({})
    const fileSources   = shallowRef<FileSourceIndex>({})
    const propertyGroups = shallowRef<PropertyGroupIndex>({})
    const propertyOrder  = shallowRef<PropertyGroupOrder>(buildPropertyGroupOrder())
    const propertyTree   = ref<PropertyGroupNode[]>([])
    const history        = ref<CommitHistory>({ undo: [], redo: [] })
    // Several edits in a row each refresh the history. Only the newest answer counts:
    // an older one landing last would put the stacks back to before the last commit.
    let historyRequest   = 0
    const baseImgUrl     = shallowRef('')
    const baseUrl        = shallowRef('')

    const dirtyInstances = new Set<number>()
    const dirtyPropIds   = new Set<number>()

    const isLoaded      = ref(false)
    const lastSequence  = ref<number>(0)

    const onUndo        = ref(0)
    const onChange      = new EventEmitter()
    // Same contract as onChange, for file rows: emits a Set of file ids.
    const onFileChange  = new EventEmitter()
    const dirtyFiles    = new Set<number>()
    // Same contract, for subimage rows: emits a Set of subimage ids.
    const onSubimageChange = new EventEmitter()
    const dirtySubimages   = new Set<number>()
    const levelCounts   = ref<LevelCounts | null>(null)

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

        // Add top-level folders not belonging to any file source
        for (const folder of Object.values(folders.value)) {
            if (folder.parent == null && !(folder.sourceId != null && fileSources.value[folder.sourceId!])) {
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

    function _systemKeyIndex(): Record<string, number> {
        const idx: Record<string, number> = {}
        for (const p of Object.values(properties.value)) {
            if (p.systemKey) idx[p.systemKey] = p.id
        }
        return idx
    }

    function importFolders(folderList: Folder[]) {
        const updatedNodes = buildFolderNodes(folderList)
        for (const f of objValues(updatedNodes)) {
            if (f.id in folders.value) f.count = folders.value[f.id].count
        }
        folders.value = updatedNodes
        columnStore.refreshDerived()
    }

    function importFileSources(sourceList: FileSource[]) {
        const index: FileSourceIndex = {}
        for (const fs of sourceList) index[fs.id] = fs
        fileSources.value = index
    }

    function importProperties(toImport: any[]) {
        for (const raw of toImport) {
            const property: Property = raw.dtype !== undefined ? { ...raw, type: raw.dtype } : raw
            if (property.id in properties.value) property.tags = properties.value[property.id].tags
            properties.value[property.id] = property
            columnStore.registerProperty(property.id, property.type, property.mode)
            fileColumnStore.registerProperty(property.id, property.type, property.mode)
            subimageColumnStore.registerProperty(property.id, property.type, property.mode, property.systemKey)
        }
        _registerPathColumn()
        _registerFileCountProperty()
    }

    // file_count: a read-only number on instance rows, how many images the instance has. Made up
    // here (no project row): the counts come with the instance rows (`file_counts`).
    function _registerFileCountProperty() {
        if (FILE_COUNT_PROP_ID in properties.value) return
        properties.value[FILE_COUNT_PROP_ID] = {
            id: FILE_COUNT_PROP_ID, name: FILE_COUNT_KEY, type: PropertyType.number,
            mode: PropertyMode.id, systemKey: FILE_COUNT_KEY, access: 'read',
            propertyGroupId: PropertyGroupId.METADATA,
        }
        columnStore.registerProperty(FILE_COUNT_PROP_ID, PropertyType.number, PropertyMode.id)
        fileColumnStore.registerProperty(FILE_COUNT_PROP_ID, PropertyType.number, PropertyMode.id)
        subimageColumnStore.registerProperty(FILE_COUNT_PROP_ID, PropertyType.number, PropertyMode.id, FILE_COUNT_KEY)
        columnStore.registerDerived(FILE_COUNT_PROP_ID, [], () => (slot: number) => columnStore.fileCountOf(slot))
    }

    // The path column is not streamed: every path is a folder path plus a file name, and both
    // are already in the browser (folder index, name column).
    function _registerPathColumn() {
        _registerPathColumnOn(columnStore)
        _registerPathColumnOn(fileColumnStore)
    }

    function _registerPathColumnOn(columnStore: RowStore) {
        const sysKeys = _systemKeyIndex()
        const pathId = sysKeys['path'], folderId = sysKeys['folder'], nameId = sysKeys['name']
        if (pathId === undefined || folderId === undefined || nameId === undefined) return
        columnStore.registerDerived(pathId, [folderId, nameId], () => {
            const folderIds = columnStore.getRawBuffer(folderId)
            const names = columnStore.getRawBuffer(nameId)
            if (!folderIds || !names) return () => null
            const prefixes = folderPathPrefixes(folders.value, fileSources.value)
            return (slot: number) => {
                const name = names[slot]
                const prefix = prefixes.get(folderIds[slot])
                return name == null || prefix === undefined ? null : prefix + name
            }
        })
    }

    function _initColumnStore() {
        const sysKeys = _systemKeyIndex()
        const instanceId = sysKeys['id']
        const sha1Id     = sysKeys['sha1']
        const fileIdId   = sysKeys['file_id']
        if (instanceId !== undefined && sha1Id !== undefined && fileIdId !== undefined) {
            // the instance rows first: the default view shows them, and the levels streamed
            // together share the server and the page (3x slower each on 1.5M rows)
            let instances: Promise<unknown> | undefined
            if (columnStore.systemProps.INSTANCE_ID === null) {
                instances = columnStore.init(instanceId, sha1Id, fileIdId)
            }
            if (fileColumnStore.systemProps.INSTANCE_ID === null) {
                fileColumnStore.init(instanceId, sha1Id, fileIdId, instances)
            }
            if (subimageColumnStore.systemProps.INSTANCE_ID === null) {
                subimageColumnStore.init(instanceId, sha1Id, fileIdId, instances)
            }
        }
    }

    function importTags(toImport: any[]) {
        const updated = new Set<number>()
        // Tag edits that can move an image without its value changing:
        //  - new parents change what a filter on an ancestor matches (allChildren) and which
        //    parent groups the image joins (tag grouping expands to parents), for the tag and
        //    its whole subtree
        //  - a new label changes the sort key of images carrying the tag
        // A new tag is carried by no image yet, and a color change moves nothing.
        const reparented: number[] = []
        const renamed: number[] = []
        for (const raw of toImport) {
            let tag: Tag = raw.listId !== undefined ? { ...raw, propertyId: raw.listId } : raw
            if (tag.id === deletedID) continue
            tag.count = tags.value[tag.id]?.count ?? 0
            tag.parents = tag.parents.filter(p => p !== 0)
            const old = tags.value[tag.id]
            if (old && old.id !== deletedID) {
                if (!sameIdSet(old.parents, tag.parents)) reparented.push(tag.id)
                else if (old.value !== tag.value) renamed.push(tag.id)
            }
            tags.value[tag.id] = tag
            if (!(tag.propertyId in properties.value)) {
                console.warn('Property ' + tag.propertyId + ' must be loaded before importing tags')
                continue
            }
            if (!properties.value[tag.propertyId].tags) properties.value[tag.propertyId].tags = {}
            properties.value[tag.propertyId].tags[tag.id] = tag
            updated.add(tag.propertyId)
        }
        _rebuildTagTrees(updated)

        if (reparented.length || renamed.length) {
            // Read after the rebuild so allChildren is current. A move does not change the
            // moved tag's own subtree, so this is the same set before and after.
            const affected = new Set<number>(renamed)
            for (const id of reparented) {
                affected.add(id)
                for (const c of tags.value[id]?.allChildren ?? []) affected.add(c)
            }
            for (const id of columnStore.instancesWithTagIds(affected)) dirtyInstances.add(id)
            for (const id of fileColumnStore.instancesWithTagIds(affected)) dirtyFiles.add(id)
            for (const id of subimageColumnStore.instancesWithTagIds(affected)) dirtySubimages.add(id)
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

    function importPropertyGroups(groups: PropertyGroup[]) {
        for (const group of groups) propertyGroups.value[group.id] = group
    }

    function triggerRefs() {
        triggerRef(properties)
        triggerRef(folders)
        triggerRef(tags)
        triggerRef(propertyGroups)

        // Instance rows read a file property through their cover file:
        // a changed file changes the instances it covers.
        if (dirtyFiles.size > 0) for (const id of columnStore.instancesOfFiles(dirtyFiles)) dirtyInstances.add(id)
        if (dirtyInstances.size > 0 || dirtyPropIds.size > 0) {
            // grpLog early-returns, but its arguments are still evaluated — and few() allocates.
            if (grpDebugOn()) grpLog('1 · dataStore emits dirty', { count: dirtyInstances.size, instances: few(dirtyInstances), props: few(dirtyPropIds) })
            // Emit a Set (the contract every listener is typed against) built as a COPY:
            // dirtyInstances is cleared right after, and listeners may hold on to / narrow
            // the payload, so they must never share this store's own set.
            onChange.emit(new Set(dirtyInstances))
            dirtyInstances.clear()
            dirtyPropIds.clear()
        }
        if (dirtyFiles.size > 0) {
            onFileChange.emit(new Set(dirtyFiles))
            dirtyFiles.clear()
        }
        if (dirtySubimages.size > 0) {
            onSubimageChange.emit(new Set(dirtySubimages))
            dirtySubimages.clear()
        }
    }

    function applyCommit(commit: DbCommit, disableTrigger?: boolean) {
        const props = properties.value

        // --- Execute Removals ---
        if (commit.emptyPropertyGroups) {
            for (const id of commit.emptyPropertyGroups) delete propertyGroups.value[id]
        }
        if (commit.emptyProperties?.length) {
            for (const id of commit.emptyProperties) {
                props[id].id = deletedID
                props[id].name = deletedName
            }
        }
        if (commit.emptyTags) {
            const touched = new Set<number>()
            for (const id of commit.emptyTags) {
                if (!tags.value[id]) continue
                touched.add(tags.value[id].propertyId)
                tags.value[id].id = deletedID
                tags.value[id].value = deletedName
            }
            _rebuildTagTrees(touched)
            // The delete is SOFT on purpose: the tag object stays under its id in
            // property.tags, so anything still holding that id — a group minted before this
            // commit, a badge mid-render — resolves to a label instead of to undefined. That
            // is what keeps the frames between here and the recompute from throwing.
            //
            // But the loaded columns still name the tag, and a value naming a tag that no
            // longer exists is wrong data: the tree keeps a group for it, drawn with a
            // "deleted" label, until something recomputes — and nothing did, because a tag
            // delta carries no value chunk (the junction rows do not change), so the dirty set
            // came back empty. Scrub the columns and mark those instances, and the collections
            // retire the group on the very next update.
            for (const id of columnStore.removeTagIds(commit.emptyTags)) dirtyInstances.add(id)
            for (const id of fileColumnStore.removeTagIds(commit.emptyTags)) dirtyFiles.add(id)
            for (const id of subimageColumnStore.removeTagIds(commit.emptyTags)) dirtySubimages.add(id)
            for (const propId of touched) dirtyPropIds.add(propId)
        }
        if (commit.emptyInstances) {
            for (const id of commit.emptyInstances) {
                if (instanceStore.markDeleted) instanceStore.markDeleted(id)
                columnStore.markSlotDeleted(id)
                dirtyInstances.add(id)
            }
        }
        // Removed property values (e.g. a commit that wrote a value was disabled): clear the
        // affected (property, instance) cells so the grid drops the stale value instead of
        // waiting for a full reload.
        const clearValueCell = (propId: number, instanceId: number) => {
            console.log('[delta] clearValueCell', { propId, instanceId, knownInstance: !!instanceStore.instanceData[instanceId] })
            columnStore.clearCell(propId, instanceId)
            const inst = instanceStore.instanceData[instanceId]
            if (inst?.properties) delete inst.properties[propId]
            if (inst?.propertyStatus) delete inst.propertyStatus[propId]
            dirtyInstances.add(instanceId)
        }
        if (commit.emptyInstanceValues?.length) {
            for (const v of commit.emptyInstanceValues) clearValueCell(v.propertyId, v.instanceId)
        }
        if (commit.emptyImageValues?.length) {
            for (const v of commit.emptyImageValues) {
                const ids = columnStore.getInstancesBySha1(v.sha1)
                console.log('[delta] emptyImageValue -> instances', { propId: v.propertyId, sha1: v.sha1, ids })
                for (const id of ids) clearValueCell(v.propertyId, id)
            }
        }
        if (commit.emptyFileValues?.length) {
            for (const v of commit.emptyFileValues) {
                const ids = columnStore.getInstancesByFileId(v.fileId)
                console.log('[delta] emptyFileValue -> instances', { propId: v.propertyId, fileId: v.fileId, ids })
                for (const id of ids) clearValueCell(v.propertyId, id)
            }
        }

        // --- Execute Imports ---
        if (commit.instances?.length) {
            const newIds: number[] = [], newSha1s: string[] = [], newFileIds: number[] = []
            for (const inst of commit.instances as any[]) {
                // Instances pushed via commit only carry id/sha1/fileId — merge onto the
                // existing entry (if any) so properties/propertyStatus survive, and give a
                // brand-new entry the full InstanceEntry shape so later property writes
                // don't hit an undefined `properties`/`propertyStatus`.
                const existing = instanceStore.instanceData[inst.id]
                if (existing) {
                    Object.assign(existing, inst)
                } else {
                    instanceStore.instanceData[inst.id] = {
                        properties: {},
                        propertyStatus: {},
                        selected: false,
                        imageUrl: `${baseImgUrl.value}by_size/${inst.sha1}`,
                        ...inst,
                    }
                }
                dirtyInstances.add(inst.id)
                newIds.push(inst.id); newSha1s.push(inst.sha1); newFileIds.push(inst.fileId)
            }
            // Register new instances as column-store slots so the grid/grouping sees them.
            columnStore.addInstances(newIds, newSha1s, newFileIds)
        }
        if (commit.propertyGroups?.length) importPropertyGroups(commit.propertyGroups)
        if (commit.properties?.length)     importProperties(commit.properties)
        if (commit.tags?.length)           importTags(commit.tags)

        if (commit.history) history.value = commit.history

        if (disableTrigger) return
        if (hasPropertyChanges(commit)) computePropertyTree()
        properties.value = props
        triggerRefs()
    }

    function applyMultipleCommits(commits: DbCommit[]) {
        let reloadGroupProp = false
        for (const commit of commits) {
            if (hasPropertyChanges(commit)) reloadGroupProp = true
            applyCommit(commit, true)
        }
        triggerRefs()
        if (reloadGroupProp) computePropertyTree()
    }

    async function applyDelta(delta: LoadResult) {
        const c = delta.chunk
        console.log('[delta] received', {
            maxSequence: delta.state?.maxSequence,
            lastSequence: lastSequence.value,
            hasChunk: !!c,
            chunk: c ? {
                properties: c.properties?.length ?? 0,
                tags: c.tags?.length ?? 0,
                instances: c.instances?.length ?? 0,
                emptyProperties: c.emptyProperties?.length ?? 0,
                emptyTags: c.emptyTags?.length ?? 0,
                emptyInstances: c.emptyInstances?.length ?? 0,
                emptyInstanceValues: c.emptyInstanceValues?.length ?? 0,
                emptyImageValues: c.emptyImageValues?.length ?? 0,
                emptyFileValues: c.emptyFileValues?.length ?? 0,
            } : null,
            instanceValueChunks: delta.instanceValues?.map(v => ({ propertyId: v.propertyId, n: (v as any).ids?.length ?? 0 })),
            imageValueChunks: delta.imageValues?.map(v => ({ propertyId: v.propertyId, n: v.sha1s?.length ?? 0 })),
            fileValueChunks: delta.fileValues?.map(v => ({ propertyId: v.propertyId, n: v.fileIds?.length ?? 0 })),
        })
        if (c?.emptyInstanceValues?.length) console.log('[delta] emptyInstanceValues', JSON.parse(JSON.stringify(c.emptyInstanceValues)))
        if (c?.emptyImageValues?.length) console.log('[delta] emptyImageValues', JSON.parse(JSON.stringify(c.emptyImageValues)))
        if (c?.emptyFileValues?.length) console.log('[delta] emptyFileValues', JSON.parse(JSON.stringify(c.emptyFileValues)))

        const needsPropertyTree = delta.chunk ? hasPropertyChanges(delta.chunk) : false
        if (delta.chunk)           applyCommit(delta.chunk, true)

        await columnStore.updateFromLoadResult(delta)
        instanceStore.updateFromLoadResult(delta)
        const levelDeltas = (delta as LoadResult & { levelDeltas?: Partial<Record<RowLevel, LevelDelta>> }).levelDeltas
        const fileDelta = (delta as LoadResult & { fileDelta?: FileDelta }).fileDelta
        if (levelDeltas?.file) applyFileDelta(fileDeltaOf(levelDeltas.file))
        else if (fileDelta) applyFileDelta(fileDelta)
        if (levelDeltas?.instance) applyInstanceLevelDelta(levelDeltas.instance)
        if (levelDeltas?.subimage) applySubimageLevelDelta(levelDeltas.subimage)
        for (const [level, ld] of Object.entries(levelDeltas ?? {}) as [RowLevel, LevelDelta][]) {
            emitRowDelta(level, [...new Set([...(ld.ids ?? []), ...(ld.removed ?? []),
                ...ld.values.flatMap(v => v.ids), ...ld.emptyValues.map(e => e.id)])])
        }
        if (delta.chunk?.instances?.length || delta.chunk?.emptyInstances?.length) fetchLevelCounts()

        // Mark affected instances dirty so onChange fires and collections re-evaluate
        delta.instanceValues?.forEach(chunk => chunk.ids?.forEach(id => dirtyInstances.add(id)))
        delta.imageValues?.forEach(chunk => chunk.sha1s?.forEach(sha1 => columnStore.getInstancesBySha1(sha1).forEach(id => dirtyInstances.add(id))))
        delta.fileValues?.forEach(chunk => chunk.fileIds?.forEach(fid => columnStore.getInstancesByFileId(fid).forEach(id => dirtyInstances.add(id))))

        if (delta.state?.maxSequence > lastSequence.value) lastSequence.value = delta.state.maxSequence
        triggerRefs()
        if (needsPropertyTree) computePropertyTree()

        // Re-fetch all tag counts if any tag property had value changes
        // (counts of the file / subimage level: the cells of that level)
        const lvl = countsLevel.value !== 'instance' ? levelDeltas?.[countsLevel.value] : undefined
        const allChunks: { propertyId: number }[] = [...(delta.instanceValues ?? []), ...(delta.imageValues ?? []),
            ...(lvl?.values ?? []), ...(lvl?.emptyValues ?? [])]
        for (let i = 0; i < allChunks.length; i++) {
            if (isTag(properties.value[allChunks[i].propertyId]?.type)) {
                fetchTagCounts()
                break
            }
        }
    }

    // `/delta?levels=file` in the shape of the older file delta
    function fileDeltaOf(ld: LevelDelta): FileDelta {
        return {
            ids: ld.ids, hashes: ld.hashes, sizes: ld.sizes, kinds: ld.kinds,
            pathIds: ld.pathIds as number[][] | undefined, paths: ld.paths as (string | null)[][] | undefined,
            emptyFiles: ld.removed,
            values: ld.values,
            emptyValues: ld.emptyValues.map(e => ({ propertyId: e.propertyId, fileId: e.id })),
        }
    }

    // The instance part of `/delta?levels=instance`: the cover file (parent index) of new or
    // changed instances. Their rows and values come through the main delta, above.
    function applyInstanceLevelDelta(ld: LevelDelta) {
        if (ld.ids?.length && ld.parents) columnStore.setParents(ld.ids, ld.parents)
        if (ld.ids?.length && ld.fileCounts) {
            const loaded = columnStore.fullColumnStatus[FILE_COUNT_PROP_ID] === 'loaded'
            const ids = columnStore.instanceIds()
            for (const s of columnStore.setFileCounts(ld.ids, ld.fileCounts, ld.imageHashes)) {
                if (loaded) columnStore.writeSlot(FILE_COUNT_PROP_ID, s, columnStore.fileCountOf(s))
                const entry = instanceStore.instanceData[ids[s]]
                if (entry) {
                    entry.properties[FILE_COUNT_PROP_ID] = columnStore.fileCountOf(s)
                    entry[FILE_COUNT_KEY] = columnStore.fileCountOf(s)
                }
                dirtyInstances.add(ids[s])
            }
        }
    }

    // The subimage part of `/delta?levels=subimage`: new rows, changed rectangles, removed rows
    // and own values.
    function applySubimageLevelDelta(ld: LevelDelta) {
        const rows = subimageColumnStore
        if (ld.ids?.length) {
            const parents = (ld.parents ?? []).map(p => p ?? -1)
            const hashes = (ld.hashes ?? []).map(h => h ?? '')
            const known = ld.ids.map(id => rows.slotMap.has(id))
            rows.setParents(ld.ids, parents)
            rows.setCrops(ld.ids, ld)
            rows.addInstances(ld.ids, hashes, parents, parents, ld)
            ld.ids.forEach((id, i) => {
                dirtySubimages.add(id)
                const entry = subimageEntryStore.instanceData[id]
                if (known[i] && entry) entry.crop = rows.cropOf(rows.slotMap.get(id)!) ?? undefined
            })
            fetchLevelCounts()
        }
        if (ld.removed?.length) {
            for (const id of ld.removed) {
                rows.markSlotDeleted(id)
                subimageEntryStore.markDeleted(id)
                dirtySubimages.add(id)
            }
            fetchLevelCounts()
            if (countsLevel.value === 'subimage') { fetchFolderCounts(); fetchTagCounts() }
        }
        const empties = ld.emptyValues.map(e => ({ propertyId: e.propertyId, fileId: e.id }))
        for (const id of rows.applyRowValues(ld.values, empties)) dirtySubimages.add(id)
        subimageEntryStore.importFileRowValues(ld.values, empties)
    }

    // The file part of a delta (`/delta?files=true` or `levels=file`): new files become rows, values land in the
    // file row store and the file entries. A removed file is marked deleted (its row leaves every
    // file view); a file whose paths changed comes again whole and is marked dirty. Paths are not
    // kept in the front: a path change only refreshes the folder and level counts.
    function applyFileDelta(fd: FileDelta) {
        let pathsChanged = !!fd.emptyPaths?.length
        if (fd.ids?.length) {
            const fresh: number[] = [], hashes: string[] = []
            for (let i = 0; i < fd.ids.length; i++) {
                if (fileColumnStore.slotMap.has(fd.ids[i])) {
                    dirtyFiles.add(fd.ids[i])
                    pathsChanged = true
                    continue
                }
                fresh.push(fd.ids[i]); hashes.push(fd.hashes?.[i] ?? '')
            }
            if (fresh.length) {
                fileColumnStore.addInstances(fresh, hashes, fresh)
                for (const id of fresh) dirtyFiles.add(id)
                pathsChanged = true
            }
            fetchLevelCounts()
        }
        if (fd.emptyFiles?.length) {
            for (const id of fd.emptyFiles) {
                if (!fileColumnStore.slotMap.has(id)) continue
                fileColumnStore.markSlotDeleted(id)
                fileEntryStore.markDeleted(id)
                dirtyFiles.add(id)
            }
            pathsChanged = true
            fetchLevelCounts()
        }
        if (pathsChanged) fetchFolderCounts()
        for (const id of fileColumnStore.applyRowValues(fd.values, fd.emptyValues)) dirtyFiles.add(id)
        fileEntryStore.importFileRowValues(fd.values, fd.emptyValues)
    }

    // the counts refreshes are coalesced: an import sends a delta per batch, and each count
    // scans the whole project (overlapping requests starved the import)
    const fetchLevelCounts = coalesced(async () => {
        try { levelCounts.value = await apiGetLevelCounts() } catch { /* project closed */ }
    }, COUNTS_MIN_GAP_MS)

    // Level the folder and tag counts are given for: the level of the active collection
    // (set by FilterPanel). Instance by default.
    const countsLevel = ref<RowLevel>('instance')

    function setCountsLevel(level: RowLevel) {
        if (countsLevel.value === level) return
        countsLevel.value = level
        fetchTagCounts()
        fetchFolderCounts()
    }

    function applyTagCounts(counts: TagCount[], all = false) {
        // a full refresh zeroes the tags absent from the answer (counts of another level)
        if (all) for (const tag of Object.values(tags.value)) tag.count = 0
        for (const c of counts) {
            if (tags.value[c.tag_id]) tags.value[c.tag_id].count = c.count ?? ((c.instance_count ?? 0) + (c.sha1_count ?? 0))
        }
        triggerRef(tags)
    }

    function applyFolderCounts(counts: Record<string, number>) {
        for (const folder of Object.values(folders.value)) folder.count = 0
        for (const [id, count] of Object.entries(counts)) {
            const folderId = Number(id)
            if (folders.value[folderId]) folders.value[folderId].count = count
        }
        triggerRef(folders)
    }

    const fetchAllTagCounts = coalesced(() => _fetchTagCounts(), COUNTS_MIN_GAP_MS)
    function fetchTagCounts(propertyId?: number) {
        return propertyId === undefined ? fetchAllTagCounts() : _fetchTagCounts(propertyId)
    }

    async function _fetchTagCounts(propertyId?: number) {
        try {
            const level = countsLevel.value
            const counts = await apiGetTagCounts(propertyId, level)
            if (level !== countsLevel.value) return
            applyTagCounts(counts, propertyId === undefined)
        } catch {}
    }

    const fetchFolderCounts = coalesced(async () => {
        try {
            const level = countsLevel.value
            const counts = await apiGetFolderCounts(level)
            if (level !== countsLevel.value) return
            applyFolderCounts(counts)
        } catch {}
    }, COUNTS_MIN_GAP_MS)

    // Re-fetch the full folder tree (to surface newly imported folders) and refresh counts.
    // Folders and file sources are structural and not delta-synced, so this is triggered
    // around imports.
    async function reloadFolders() {
        try {
            const folderList = await apiGetFolders()
            importFolders(folderList)
            await fetchFolderCounts()
        } catch {}
        try {
            const sourceList = await apiGetFileSources()
            importFileSources(sourceList)
        } catch {}
    }

    async function init() {
        const panopticStore = usePanopticStore()
        const projectId = panopticStore.connectionState?.connectedProject
        baseImgUrl.value = `${SERVER_PREFIX}/projects/${projectId}/image/`
        baseUrl.value    = `${SERVER_PREFIX}/projects/${projectId}/`

        const progress = useProjectLoadStore()
        const initData = await progress.track('data', () => apiGetInitState())
        if (initData.fileSources?.length) importFileSources(initData.fileSources)
        if (initData.folders?.length)        importFolders(initData.folders)
        if (initData.properties?.length)     importProperties(initData.properties)
        if (initData.propertyGroups?.length) importPropertyGroups(initData.propertyGroups)
        if (initData.tags?.length)           importTags(initData.tags)
        lastSequence.value = initData.sequence ?? 0

        _initColumnStore()
        // the row totals: the view's loading overlay shows them before the rows arrive
        fetchLevelCounts()

        const tabStore = useTabStore()
        await progress.track('tabs', () => tabStore.init())
        triggerRefs()
        await progress.track('tree', () => computePropertyTree())
        isLoaded.value = true

        await progress.track('history', () => getHistory())

        // Non-blocking: populate counts after the app is usable
        fetchTagCounts()
        fetchFolderCounts()
    }

    function clear() {
        columnStore.clear()
        instanceStore.clear()
        fileColumnStore.clear()
        fileEntryStore.clear()
        onFileChange.clear()
        dirtyFiles.clear()
        subimageColumnStore.clear()
        subimageEntryStore.clear()
        onSubimageChange.clear()
        dirtySubimages.clear()
        levelCounts.value = null

        properties.value     = {}
        tags.value           = {}
        folders.value        = {}
        fileSources.value    = {}
        propertyGroups.value = {}
        propertyTree.value   = []
        propertyOrder.value  = buildPropertyGroupOrder()
        history.value        = { undo: [], redo: [] }
        historyRequest++     // drop an in-flight history answer from the closed project

        onChange.clear()
        dirtyInstances.clear()
        dirtyPropIds.clear()
        isLoaded.value     = false
        lastSequence.value = 0
        onUndo.value       = 0
    }

    function applyValuesToColumnStore(
        instanceValues?: InstancePropertyValue[],
        imageValues?: ImagePropertyValue[],
        fileValues?: FilePropertyValue[],
    ) {
        const col = columnStore
        // Also write straight into instanceStore's per-instance `properties` snapshot:
        // DBInput.loadValue() reads that snapshot right after this resolves, and it's
        // otherwise only refreshed by the next websocket delta — without this, the cell
        // races the delta and can snap back to the pre-edit value.
        instanceValues?.forEach(v => {
            const slot = col.slotMap.get(v.instanceId)
            if (slot !== undefined) {
                col.writeSlot(v.propertyId, slot, v.value)
                dirtyInstances.add(v.instanceId)
            }
            if (instanceStore.instanceData[v.instanceId]) {
                instanceStore.instanceData[v.instanceId].properties[v.propertyId] = v.value
            }
        })
        // A file property (by hash) lives once, in the file rows: the instances read it through
        // their cover file, so only their display entries are written here.
        const fileProps = new Set<number>()
        imageValues?.forEach(v => {
            for (const fileId of fileColumnStore.getInstancesBySha1(v.sha1)) {
                const slot = fileColumnStore.slotMap.get(fileId)!
                if (fileColumnStore.fullColumnStatus[v.propertyId] === 'loaded') {
                    fileColumnStore.writeSlot(v.propertyId, slot, v.value)
                    fileProps.add(v.propertyId)
                }
                fileEntryStore.setLocalValue(fileId, v.propertyId, v.value, 'confirmed')
                dirtyFiles.add(fileId)
            }
            col.getInstancesBySha1(v.sha1).forEach(id => {
                dirtyInstances.add(id)
                instanceStore.setLocalValue(id, v.propertyId, v.value, 'confirmed')
            })
        })
        if (fileProps.size) {
            fileColumnStore.refreshDerived(fileProps)
            for (const propId of fileProps) {
                const fcol = fileColumnStore.columnData[propId]
                if (fcol?.kind === 'tag') fcol.csr = undefined
            }
        }
        fileValues?.forEach(v => {
            col.getInstancesByFileId(v.fileId).forEach(id => {
                const slot = col.slotMap.get(id)
                if (slot !== undefined) {
                    col.writeSlot(v.propertyId, slot, v.value)
                    dirtyInstances.add(id)
                }
                if (instanceStore.instanceData[id]) {
                    instanceStore.instanceData[id].properties[v.propertyId] = v.value
                }
            })
        })
        if (dirtyInstances.size > 0 || dirtyFiles.size > 0) triggerRefs()
    }

    async function sendCommit(commit: DbCommit): Promise<DbCommit> {
        const hasUpsert = !!(
            commit.properties?.length || commit.tags?.length ||
            commit.instanceValues?.length || commit.imageValues?.length ||
            commit.fileValues?.length || commit.propertyGroups?.length ||
            commit.instances?.length
        )
        const hasDelete = !!(
            commit.emptyInstances?.length || commit.emptyProperties?.length ||
            commit.emptyTags?.length || commit.emptyPropertyGroups?.length ||
            commit.emptyInstanceValues?.length || commit.emptyImageValues?.length ||
            commit.emptyFileValues?.length
        )
        let res: DbCommit = {}
        if (hasUpsert) {
            res = await apiCommitUpsert(commit)
            // The response carries server-assigned ids (e.g. a newly created tag's real
            // id) and full entity data. Merge it in now instead of waiting on the next
            // websocket delta, otherwise newly created tags/properties are invisible
            // (data.tags[id] undefined) until that delta happens to arrive.
            applyCommit(res)
        }
        if (hasDelete) {
            const delRes = await apiCommitDelete(commit)
            // Instance (structural) deletes are not delta-synced → full reload.
            if (delRes?.reload) location.reload()
        }
        // The write created a commit server-side. Nothing pushes the new stacks back
        // (neither the response nor the db_update delta carries them), so refresh them
        // here or undo stays disabled until the next reload.
        if (hasUpsert || hasDelete) await getHistory()
        return res
    }

    async function addTag(propertyId: number, tagValue: string, parentIds?: number[], color = -1): Promise<Tag> {
        if (color === -1) color = Math.floor(Math.random() * 12)
        const tag: Tag = { id: -1, propertyId, value: tagValue, parents: parentIds ?? [], color }
        const res = await sendCommit({ tags: [tag] })
        return res.tags[0]
    }

    async function addTagParent(tagId: number, parentId: number) {
        // Refuse an edge that would close a loop instead of storing one buildTagTree would
        // then ignore. The backend keeps `parents` verbatim and does not check this.
        if (wouldCreateTagCycle(tags.value, tagId, parentId)) return
        const tag = deepCopy(tags.value[tagId])
        if (tag.parents.includes(parentId)) return
        tag.parents.push(parentId)
        await sendCommit({ tags: [tag] })
    }

    async function deleteTagParent(tagId: number, parentId: number) {
        const tag = deepCopy(tags.value[tagId])
        tag.parents = tag.parents.filter(p => p !== parentId)
        await sendCommit({ tags: [tag] })
    }

    async function deleteTag(tagId: number, dontAsk?: boolean) {
        if (!dontAsk) {
            const tag = tags.value[tagId]
            if (!confirm('Delete tag: ' + tag.value + ' (ID: ' + tagId + ') ?')) return
        }
        await sendCommit({ emptyTags: [tagId] })
    }

    async function updateTag(tagId: number, value?: any, color?: number) {
        const tag = deepCopy(tags.value[tagId])
        if (value !== undefined) tag.value = value
        if (color !== undefined) tag.color = color
        await sendCommit({ tags: [tag] })
    }

    async function mergeTags(tagIds: number[]) {
        const commit = await apiMergeTags(tagIds)
        applyCommit(commit)
        applyValuesToColumnStore(commit.instanceValues, commit.imageValues)
        await getHistory()
    }

    async function addProperty(name: string, type: PropertyType, mode: PropertyMode, group?: number): Promise<Property> {
        const prop: Property = { id: -1, name, type, mode, propertyGroupId: group ?? null }
        const res = await sendCommit({ properties: [prop] })
        return res.properties[0]
    }

    async function updateProperty(propertyId: number, name?: string, group?: number) {
        const prop = deepCopy(properties.value[propertyId])
        if (name !== undefined) prop.name = name
        if (group !== undefined) prop.propertyGroupId = group
        await sendCommit({ properties: [prop] })
        await useTabStore().getMainTab()?.update()
    }

    async function deleteProperty(propertyId: number) {
        await sendCommit({ emptyProperties: [propertyId] })
        const tab = useTabStore().getMainTab()
        if (tab) {
            tab.verifyState()
            await tab.update()
        }
    }

    // Optimistically writes `value` to every affected instance in instanceStore (the only
    // store UI inputs/display should read from), marking it 'pending'. Returns the previous
    // values so the caller can roll back if the commit fails. columnStore is intentionally
    // left untouched here — it only ever holds backend-confirmed values (used for
    // filter/sort/group).
    function _optimisticWrite(propertyId: number, ids: number[], value: any): Map<number, any> {
        const previous = new Map(ids.map(id => [id, instanceStore.instanceData[id]?.properties[propertyId]]))
        for (const id of ids) instanceStore.setLocalValue(id, propertyId, value, 'pending')
        return previous
    }

    function _rollback(propertyId: number, previous: Map<number, any>) {
        for (const [id, value] of previous) instanceStore.setLocalValue(id, propertyId, value, 'error')
    }

    function _isFileRows(imgs: Instance[]): boolean {
        return imgs.length > 0 && (imgs[0] as any).rowKind === 'file'
    }

    function _isSubimageRows(imgs: Instance[]): boolean {
        return imgs.length > 0 && (imgs[0] as any).rowKind === 'subimage'
    }

    /**
     * Write file property values of subimage rows (their own values) through
     * `/commit/rows/subimage/values`, one undoable commit. The entries show them at once
     * (pending); the rows are written by the subimage level delta that follows.
     */
    async function setSubimageValues(propertyId: number, ids: number[], values: any[]) {
        const prop = properties.value[propertyId]
        if (!prop || prop.mode === PropertyMode.id) throw new Error('not a file property')
        const previous = new Map(ids.map(id => [id, subimageEntryStore.instanceData[id]?.properties[propertyId]]))
        ids.forEach((id, i) => subimageEntryStore.setLocalValue(id, propertyId, values[i], 'pending'))
        try {
            await apiSetRowValues('subimage', ids.map((id, i) => ({ propertyId, id, value: values[i] })))
        } catch (e) {
            for (const [id, v] of previous) subimageEntryStore.setLocalValue(id, propertyId, v, 'error')
            throw e
        }
        // Written now, not only by the delta: a column not loaded yet loads the new state.
        const encoded = values.map(v => JSON.stringify(v))
        const live = ids.map((id, i) => ({ id, v: values[i], e: encoded[i] }))
        subimageColumnStore.applyRowValues(
            [{ propertyId, ids: live.filter(x => x.v != null).map(x => x.id), values: live.filter(x => x.v != null).map(x => x.e) }],
            live.filter(x => x.v == null).map(x => ({ propertyId, fileId: x.id })))
        subimageEntryStore.markConfirmed(ids, [propertyId])
        for (const id of ids) dirtySubimages.add(id)
        triggerRefs()
        await getHistory()
    }

    /**
     * Write file property values through `/commit/file_values` (one undoable commit): from file
     * rows, or from instance rows for a file property (the cover file is written, opti/sql-
     * changes.md §7). `values[i]` goes to `fileIds[i]`; null clears. The file entries and the
     * entries of the instances of these files show the value at once (pending); the file rows
     * are written when confirmed, and the instances read them through their cover.
     */
    async function setFileValues(propertyId: number, fileIds: number[], values: any[]) {
        const prop = properties.value[propertyId]
        if (!prop || prop.mode === PropertyMode.id) throw new Error('not a file property')
        const previous = new Map(fileIds.map(id => [id, fileEntryStore.instanceData[id]?.properties[propertyId]]))
        const previousInstances = new Map<number, any>()
        const imageValues: ImagePropertyValue[] = []
        fileIds.forEach((id, i) => {
            fileEntryStore.setLocalValue(id, propertyId, values[i], 'pending')
            const slot = fileColumnStore.slotMap.get(id)
            const sha1 = slot === undefined ? null : fileColumnStore.sha1s()[slot]
            if (!sha1) return
            imageValues.push({ propertyId, sha1, value: values[i] })
            for (const inst of columnStore.getInstancesBySha1(sha1)) {
                previousInstances.set(inst, instanceStore.instanceData[inst]?.properties[propertyId])
                instanceStore.setLocalValue(inst, propertyId, values[i], 'pending')
            }
        })
        try {
            await apiSetRowValues('file', fileIds.map((id, i) => ({ propertyId, id, value: values[i] })))
        } catch (e) {
            for (const [id, v] of previous) fileEntryStore.setLocalValue(id, propertyId, v, 'error')
            _rollback(propertyId, previousInstances)
            throw e
        }
        applyValuesToColumnStore(undefined, imageValues)
        triggerRefs()
        await getHistory()
    }

    /** The storage file ids covering these instance rows (each once). */
    function _coverFileIds(imgs: Instance[]): number[] {
        const ids = new Set<number>()
        for (const i of imgs) {
            const fileId = fileColumnStore.getInstancesBySha1((i as any).sha1)[0]
            if (fileId !== undefined) ids.add(fileId)
        }
        return [...ids]
    }

    /** One instance per file, cover = that file. Returns the new instance ids. */
    async function createInstancesFromFiles(fileIds: number[]): Promise<number[]> {
        const res = await apiCreateInstancesFromFiles(fileIds)
        // The new instances arrive through the db_update delta (chunk.instances).
        await getHistory()
        fetchLevelCounts()
        return res.ids ?? []
    }

    async function setPropertyValue(propertyId: number, imgs: Instance[] | Instance, value: any) {
        if (!Array.isArray(imgs)) imgs = [imgs]
        if (_isFileRows(imgs)) {
            const ids = [...new Set(imgs.map(i => i.id))]
            return setFileValues(propertyId, ids, ids.map(() => value))
        }
        if (_isSubimageRows(imgs)) {
            const ids = [...new Set(imgs.map(i => i.id))]
            return setSubimageValues(propertyId, ids, ids.map(() => value))
        }
        const mode = properties.value[propertyId].mode
        if (mode === PropertyMode.sha1) {
            const ids = _coverFileIds(imgs)
            return setFileValues(propertyId, ids, ids.map(() => value))
        }
        const instanceValues: InstancePropertyValue[] = []
        const imageValues:    ImagePropertyValue[]    = []
        const fileValues:     FilePropertyValue[]     = []
        const affectedIds = new Set<number>()

        if (mode === PropertyMode.id) {
            for (const i of imgs) {
                instanceValues.push({ propertyId, instanceId: i.id, value })
                affectedIds.add(i.id)
            }
        }
        if (mode === PropertyMode.file) {
            const seen = new Set<number>()
            for (const img of imgs) {
                const fileId = (img as any).fileId
                if (fileId != null && !seen.has(fileId)) {
                    seen.add(fileId)
                    fileValues.push({ propertyId, fileId, value })
                    for (const id of columnStore.getInstancesByFileId(fileId)) affectedIds.add(id)
                }
            }
        }

        const ids = Array.from(affectedIds)
        const previous = _optimisticWrite(propertyId, ids, value)
        try {
            await sendCommit({ instanceValues, imageValues, fileValues })
            applyValuesToColumnStore(instanceValues, imageValues, fileValues)
            instanceStore.markConfirmed(ids, [propertyId])
        } catch (e) {
            _rollback(propertyId, previous)
            throw e
        }
    }

    async function setPropertyValues(instanceValues: InstancePropertyValue[], imageValues: ImagePropertyValue[]) {
        const previousByProp = new Map<number, Map<number, any>>()
        const idsByProp = new Map<number, Set<number>>()

        const writeOne = (propertyId: number, id: number, value: any) => {
            if (!idsByProp.has(propertyId)) idsByProp.set(propertyId, new Set())
            idsByProp.get(propertyId)!.add(id)
            if (!previousByProp.has(propertyId)) previousByProp.set(propertyId, new Map())
            const prevMap = previousByProp.get(propertyId)!
            if (!prevMap.has(id)) prevMap.set(id, instanceStore.instanceData[id]?.properties[propertyId])
            instanceStore.setLocalValue(id, propertyId, value, 'pending')
        }

        for (const v of instanceValues) writeOne(v.propertyId, v.instanceId, v.value)
        for (const v of imageValues) {
            for (const id of columnStore.getInstancesBySha1(v.sha1)) writeOne(v.propertyId, id, v.value)
        }

        try {
            await sendCommit({ instanceValues, imageValues })
            applyValuesToColumnStore(instanceValues, imageValues)
            for (const [propertyId, ids] of idsByProp) instanceStore.markConfirmed(Array.from(ids), [propertyId])
        } catch (e) {
            for (const [propertyId, previous] of previousByProp) _rollback(propertyId, previous)
            throw e
        }
    }

    async function setTagPropertyValue(propertyId: number, imgs: Instance[] | Instance, value: any) {
        if (!Array.isArray(imgs)) imgs = [imgs]
        const mode = properties.value[propertyId].mode

        if (_isFileRows(imgs)) {
            const ids = [...new Set(imgs.map(i => i.id))]
            await fileEntryStore.ensureValues(ids, [propertyId])
            const merged = ids.map(id => {
                const current: number[] = fileEntryStore.instanceData[id]?.properties[propertyId] ?? []
                return Array.from(new Set([...current, ...value]))
            })
            return setFileValues(propertyId, ids, merged)
        }
        if (_isSubimageRows(imgs)) {
            const ids = [...new Set(imgs.map(i => i.id))]
            await subimageEntryStore.ensureValues(ids, [propertyId])
            const merged = ids.map(id => {
                const current: number[] = subimageEntryStore.instanceData[id]?.properties[propertyId] ?? []
                return Array.from(new Set([...current, ...value]))
            })
            return setSubimageValues(propertyId, ids, merged)
        }

        await instanceStore.ensureValues(imgs.map(i => i.id), [propertyId])

        if (mode === PropertyMode.id) {
            const values: InstancePropertyValue[] = imgs.map(i => {
                const current: number[] = instanceStore.instanceData[i.id]?.properties[propertyId] ?? []
                return { propertyId, instanceId: i.id, value: Array.from(new Set([...current, ...value])) }
            })
            const ids = values.map(v => v.instanceId)
            const previous = new Map(ids.map(id => [id, instanceStore.instanceData[id]?.properties[propertyId]]))
            for (const v of values) instanceStore.setLocalValue(v.instanceId, propertyId, v.value, 'pending')
            try {
                await sendCommit({ instanceValues: values })
                applyValuesToColumnStore(values)
                instanceStore.markConfirmed(ids, [propertyId])
            } catch (e) {
                _rollback(propertyId, previous)
                throw e
            }
        } else {
            // A file property: merge into the value of each cover file and write the files.
            const ids = _coverFileIds(imgs)
            await fileEntryStore.ensureValues(ids, [propertyId])
            const merged = ids.map(id => {
                const current: number[] = fileEntryStore.instanceData[id]?.properties[propertyId] ?? []
                return Array.from(new Set([...current, ...value]))
            })
            await setFileValues(propertyId, ids, merged)
        }
    }

    async function addPropertyGroup(name: string) {
        const [id] = await apiAllocatePropertyGroups(1)
        importPropertyGroups([{ id, name }])
        triggerRef(propertyGroups)
        await sendCommit({ propertyGroups: [{ id, name }] })
        await computePropertyTree()
    }

    async function updatePropertyGroup(id: number, name: string) {
        if (propertyGroups.value[id]) propertyGroups.value[id] = { id, name }
        triggerRef(propertyGroups)
        await sendCommit({ propertyGroups: [{ id, name }] })
    }

    async function deletePropertyGroup(id: number) {
        delete propertyGroups.value[id]
        triggerRef(propertyGroups)
        await sendCommit({ emptyPropertyGroups: [id] })
        await computePropertyTree()
    }

    async function addFolder(folder: string) {
        await apiAddFolder(folder)
    }

    async function importIiif(url: string) {
        await apiImportIiif(url)
    }

    async function reImportFolder(folderId: number) {
        const updated = await apiReImportFolder(folderId)
        const updatedNodes = buildFolderNodes(updated)
        for (const f of objValues(updatedNodes)) {
            if (f.id in folders.value) f.count = folders.value[f.id].count
        }
        folders.value = updatedNodes
    }

    async function deleteFolder(folderId: number) {
        const res = await apiDeleteFolder(folderId)
        // Structural deletes are not delta-synced (they would corrupt the incremental
        // state); the server asks for a full reload instead.
        if (res?.reload) location.reload()
    }

    async function deleteFileSource(sourceId: number) {
        const res = await apiDeleteFileSource(sourceId)
        if (res?.reload) location.reload()
    }

    async function resyncFileSource(sourceId: number) {
        await apiResyncFileSource(sourceId)
    }

    // Undo / redo only flip the `active` bit of one of *this user's* commits server-side; the
    // resulting data change comes back through the db_update socket delta, so there is nothing
    // to apply here beyond refreshing the history stacks.
    async function undo() {
        if (!history.value.undo.length) return
        grpLog('0 \u00b7 undo requested', { undoLeft: history.value.undo.length, redoLeft: history.value.redo.length })
        await apiUndo()
        await getHistory()
        onUndo.value++
    }

    async function redo() {
        if (!history.value.redo.length) return
        grpLog('0 \u00b7 redo requested', { undoLeft: history.value.undo.length, redoLeft: history.value.redo.length })
        await apiRedo()
        await getHistory()
        onUndo.value++
    }

    async function getHistory() {
        const request = ++historyRequest
        const res = await apiGetHistory()
        if (request !== historyRequest) return
        history.value = res
    }

    async function getPropertyOrderFromStorage() {
        return (await apiGetUIData(UIDataKeys.PROPERTY_ORDER)) as PropertyGroupOrder
    }

    async function savePropertyOrderToStorage() {
        await apiSetUIData(UIDataKeys.PROPERTY_ORDER, propertyOrder.value)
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

    async function computePropertyTree() {
        let save = await getPropertyOrderFromStorage()
        if (!save) save = buildPropertyGroupOrder()

        const props  = objValues(properties.value).filter(p => p.id !== deletedID)
        const groups = objValues(propertyGroups.value)

        const groupOrder = mergeOrder(groups, save.groups)
        const propsOrder = mergeOrder(props, save.properties)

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
        await savePropertyOrderToStorage()
        triggerRef(properties)
    }

    function getSysField(instanceId: number, key: string): any {
        const propId = _systemKeyIndex()[key]
        if (propId === undefined) return undefined
        const slot = columnStore.slotMap.get(instanceId)
        if (slot === undefined) return undefined
        return columnStore.readSlot(propId, slot)
    }

    function getSysId(key: string) {
        const propId = _systemKeyIndex()[key]
        return propId
    }

    function getProperty(key: string) {
        return properties.value[getSysId(key)]
    }

    return {
        init, clear, isLoaded, lastSequence, applyDelta, applyCommit,
        applyMultipleCommits, sendCommit,
        fetchTagCounts, fetchFolderCounts, reloadFolders, countsLevel, setCountsLevel,

        folders, fileSources, rootNodes, instances: instanceStore.instanceData, properties, tags, history,
        propertyGroups, propertyGroupsList, propertyTree, propertyOrder,

        folderRoots, tagList,

        onChange, onFileChange, onSubimageChange, levelCounts, fetchLevelCounts,
        setFileValues, setSubimageValues, createInstancesFromFiles,
        get onSelectionChange() { return columnStore.onSelectionChange },

        onUndo, baseImgUrl, baseUrl,
        addFolder, importIiif, reImportFolder, deleteFolder, deleteFileSource, resyncFileSource,
        addProperty, updateProperty, deleteProperty,
        setPropertyValue, setTagPropertyValue, setPropertyValues,
        addTag, addTagParent, deleteTagParent, updateTag, deleteTag, mergeTags,
        addPropertyGroup, updatePropertyGroup, deletePropertyGroup,
        undo, redo,
        triggerPropertyTreeChange, computePropertyTree,
        importFolders, importFileSources,
        propertyList, getProperty,

        getSysField, getSysId
    }
})