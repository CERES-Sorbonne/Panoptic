/**
 * CollectionManager
 * Connects FilterManager → SortManager → GroupManager.
 * All three managers operate on Int32Array of column-store slot indices.
 * Instance objects are never allocated in this pipeline.
 */

import { CollectionState } from "@/data/models";
import { FilterContext, FilterManager, FilterState } from "./FilterManager";
import { SortManager, SortState } from "./SortManager";
import { GroupManager, GroupState, Group, GroupIteratorOptions, ClusterRequest, GroupInspector } from "./GroupManager";
import { EventEmitter, afterPaint } from "@/utils/utils";
import { useDataStore } from "@/data/stores/dataStore";
import { RowKind, RowSource, RowStore, convertSelection, rowSource, rowStore } from "@/data/stores/columnStore";
import { nextTick, Reactive, reactive, toRaw, watch, WatchStopHandle } from "vue";
import { TextQuery } from "@/data/models";
import { grpLog, grpDebugOn, few } from '@/utils/debugGroup';

export interface RunCollectionState {
    isDirty: boolean
    active: boolean
}

export function createCollectionState(): CollectionState {
    return { autoReload: true }
}

// Recompute entrypoints, most → least expensive. A state change maps to one of
// these; the CollectionManager coalesces concurrent requests to the most
// expensive pending one (Pillar B).
export type ReloadKind = 'filter' | 'sort' | 'group' | 'sortGroups'
const RELOAD_PRIORITY: Record<ReloadKind, number> = { filter: 4, sort: 3, group: 2, sortGroups: 1 }
const RELOAD_DEBOUNCE_MS = 50

function maxReloadKind(a: ReloadKind | null, b: ReloadKind): ReloadKind {
    if (!a) return b
    return RELOAD_PRIORITY[a] >= RELOAD_PRIORITY[b] ? a : b
}

export class CollectionManager implements GroupInspector {
    state: CollectionState
    filterManager: FilterManager
    sortManager: SortManager
    groupManager: GroupManager

    runState: Reactive<RunCollectionState>

    onStateChange: EventEmitter

    // Pillar B orchestration state
    private runToken = 0
    private pendingKind: ReloadKind | null = null
    private reloadTimer: ReturnType<typeof setTimeout> | null = null
    // In-flight data-driven reflow (see updateInstances / settle).
    private pending: Promise<void> | null = null
    // A state-driven reload that is armed (debounced) or running, so settle() can wait for it
    // too, and the resolver that releases its waiters. Null when none is scheduled.
    private reloadDone: Promise<void> | null = null
    private releaseReload: (() => void) | null = null
    // Error thrown by the last state-driven reload (null when it succeeded), so callers awaiting
    // it (applyQuery) can report the failure instead of it only reaching the console.
    private lastReloadError: unknown = null
    private disposed = false

    // Lifecycle: stop handles for the config watches + the bound data listener,
    // so a collection can be torn down when its last view stops referencing it
    // (bind/unbind toggle in TabManager).
    private stops: WatchStopHandle[] = []
    private boundUpdateInstances = this.updateInstances.bind(this)

    // What the rows are: instances or files (opti/sql-changes.md §6 step 5). Persisted in the
    // CollectionState; missing = 'instance' (tabs saved before file rows).
    get rowKind(): RowKind { return this.state.rowKind ?? 'instance' }
    // The one place a collection resolves its rows (opti/sql-changes.md §7).
    get source(): RowSource { return rowSource(this.rowKind) }
    get col(): RowStore { return this.source.rows }

    private applyRowKind() {
        const kind = this.rowKind
        this.filterManager.rowKind = kind
        this.sortManager.rowKind = kind
        this.groupManager.rowKind = kind
    }

    // The change emitter of this collection's rows (sets of instance, file or subimage ids).
    private changeEmitter(): { addListener(f: Function): void, removeListener(f: Function): void } {
        const data = useDataStore()
        if (this.rowKind === 'file') return data.onFileChange
        if (this.rowKind === 'subimage') return data.onSubimageChange
        return data.onChange
    }

    /**
     * Switch between instance, file and subimage rows. Slots and cluster piles belong to one row
     * store, so the result is computed again on the other store. The selection is carried over
     * through the cover index (instances → cover files, files → their instances). Filters,
     * sorts and groups are kept: on file rows those on an instance property are skipped.
     */
    async setRowKind(kind: RowKind) {
        if (kind === this.rowKind) return
        this.changeEmitter().removeListener(this.boundUpdateInstances)
        convertSelection(this.rowKind, kind)
        this.groupManager.clearCustomGroups(false)
        // Cards by sha1 pile instances that share a file; they do not carry over to other rows.
        if (this.groupManager.sha1Mode) this.groupManager.delGroupOption(this.col.systemProps.SHA1 as number)
        this.state.rowKind = kind
        this.applyRowKind()
        this.changeEmitter().addListener(this.boundUpdateInstances)
        this.readyStop?.()
        this.readyStop = this.watchReady()
        this.onStateChange.emit()
    }

    private readyStop: WatchStopHandle | null = null

    // Full update whenever the row store finishes (re)loading. immediate: a tab created after
    // the store is ready updates at once.
    private watchReady(): WatchStopHandle {
        const col = this.col
        return watch(() => col.isReady, (ready) => {
            if (ready) this.update()
        }, { immediate: true })
    }

    constructor(state?: CollectionState, filterState?: FilterState, sortState?: SortState, groupState?: GroupState) {
        const data = useDataStore()
        const ctx: FilterContext = { properties: data.properties, tags: data.tags, folders: data.folders }
        this.filterManager = new FilterManager(ctx, filterState)
        this.sortManager = new SortManager(sortState)
        // A similarity text search's scores sort first and are shown on each image.
        this.sortManager.scoreSource = () => this.filterManager.scores
        this.groupManager = new GroupManager(groupState)
        this.groupManager.scoreSource = () => this.filterManager.scores
        if (state) {
            this.state = state as CollectionState
        } else {
            this.state = reactive({ autoReload: true })
        }

        this.runState = reactive({ isDirty: false, active: true })
        this.onStateChange = new EventEmitter()
        this.applyRowKind()

        // Pipeline ordering is inline in update()/runReload() (filter→sort→group);
        // the old onResultChange cascade (onFilter/onSort/onGroup) is removed
        // (note §6, P-A, step 3). filter()/sort() were only ever called with
        // emit=false, so those listeners never fired.
        this.changeEmitter().addListener(this.boundUpdateInstances)

        // Pillar B: the CollectionManager is the single orchestrator. It watches
        // each persisted state slice and maps it to the right recompute
        // entrypoint, coalesced + active/autoReload-gated + debounced. This
        // generalises the old `filterManager.onStateChange -> setDirty` wiring
        // (one slice) to all three managers. State mutations still go through the
        // managers' setters (which keep id/index bookkeeping); only the recompute
        // trigger moves here. The header levels are watched, not the raw groupBy: adding or
        // removing a card level (the sha1 toggle) leaves the tree as it is and only re-piles it,
        // inside setCards / setSha1Mode / delGroupOption.
        this.stops.push(watch(() => this.filterManager.state,        () => this.requestReload('filter'),     { deep: true }))
        this.stops.push(watch(() => this.sortManager.state,          () => this.requestReload('sort'),       { deep: true }))
        this.stops.push(watch(() => this.groupManager.groupBy.join(','), () => this.requestReload('group')))
        this.stops.push(watch(() => this.groupManager.state.options, () => this.requestReload('sortGroups'), { deep: true }))
        // stepSize/stepUnit changes require a full group rebuild (buckets change), not just a re-sort
        this.stops.push(watch(
            () => this.groupManager.state.groupBy.map(id => {
                const o = this.groupManager.state.options[id]
                return `${o?.stepSize}-${o?.stepUnit}`
            }).join(','),
            () => this.requestReload('group')
        ))

        this.readyStop = this.watchReady()

        // A collection that never chose its rows opens on files when the project has files and
        // no instance (a fresh scan creates none), so its images show at once.
        if (this.state.rowKind === undefined) {
            const inst = rowStore('instance'), files = rowStore('file')
            let stop: WatchStopHandle | null = null
            stop = watch(() => inst.isReady && files.isReady, (ready) => {
                if (!ready) return
                if (this.state.rowKind === undefined && inst.slotCount() === 0 && files.slotCount() > 0) {
                    this.setRowKind('file')
                }
                stop?.()
            }, { immediate: true })
            this.stops.push(() => stop?.())
        }
    }

    verifyState() {
        const data = useDataStore()
        this.filterManager.verifyState(data.properties, data.folders)
        this.sortManager.verifyState(data.properties)
        this.groupManager.verifyState(data.properties)
    }

    // ── Inspection API ─────────────────────────────────────────────────────────
    // CollectionManager is the object views use to inspect a collection. These delegate to the
    // GroupManager / ClusterManager so components no longer reach through `.groupManager`.
    // (`groupState` is named to avoid clashing with `this.state`, the CollectionState.)

    get result() { return this.groupManager.result }
    get clusters() { return this.groupManager.clusters }
    get version() { return this.groupManager.version }
    get groupState(): GroupState { return this.groupManager.state }
    get selectionNamespace() { return this.groupManager.selectionNamespace }

    hasResult() { return this.groupManager.hasResult() }
    // Publish view-state changes made without `emit` (batched open/close in the group lines).
    emitResult() { return this.groupManager.emitResult() }
    getRequiredColumns() { return this.groupManager.getRequiredColumns() }

    // Iteration
    getGroupIterator(groupId?: number, options?: GroupIteratorOptions) { return this.groupManager.getGroupIterator(groupId, options) }
    getImageIterator(groupId?: number, imageIdx?: number, options?: GroupIteratorOptions) { return this.groupManager.getImageIterator(groupId, imageIdx, options) }
    findImageIterator(groupId: number, imageId: number) { return this.groupManager.findImageIterator(groupId, imageId) }

    // Grouping state
    setGroupOption(...args: Parameters<GroupManager['setGroupOption']>) { return this.groupManager.setGroupOption(...args) }
    delGroupOption(...args: Parameters<GroupManager['delGroupOption']>) { return this.groupManager.delGroupOption(...args) }
    setSha1Mode(value: boolean, emit?: boolean) { return this.groupManager.setSha1Mode(value, emit) }
    setCards(...args: Parameters<GroupManager['setCards']>) { return this.groupManager.setCards(...args) }
    // Cards by sha1 (the old sha1 mode).
    get sha1Mode(): boolean { return this.groupManager.sha1Mode }
    get cardLevel() { return this.groupManager.cardLevel }
    sortGroups(emit?: boolean) { return this.groupManager.sortGroups(emit) }

    // Open / close — completes the inspection API so views never need `.groupManager`.
    toggleGroup(groupId: number, emit?: boolean) { return this.groupManager.toggleGroup(groupId, emit) }
    openGroup(groupId: number, emit?: boolean) { return this.groupManager.openGroup(groupId, emit) }
    closeGroup(groupId: number, emit?: boolean) { return this.groupManager.closeGroup(groupId, emit) }

    // Selection
    setSelectionNamespace(ns: string) { return this.groupManager.setSelectionNamespace(ns) }
    clearSelection() { return this.groupManager.clearSelection() }
    toggleAll() { return this.groupManager.toggleAll() }
    toggleGroupIterator(...args: Parameters<GroupManager['toggleGroupIterator']>) { return this.groupManager.toggleGroupIterator(...args) }
    toggleImageIterator(...args: Parameters<GroupManager['toggleImageIterator']>) { return this.groupManager.toggleImageIterator(...args) }
    selectImages(imageIds: number[]) { return this.groupManager.selectImages(imageIds) }
    unselectImages(imageIds: number[]) { return this.groupManager.unselectImages(imageIds) }
    // Reactive in a template/computed (reads the namespace's selection tick internally).
    isGroupSelected(group: Group) { return this.groupManager.isGroupSelected(group) }

    // Cluster / custom-group ops (delegate through to ClusterManager)
    addCustomGroups(targetGroupId: number, groups: Group[], emit?: boolean) { return this.groupManager.addCustomGroups(targetGroupId, groups, emit) }
    moveImagesToGroup(fromGroupId: number, toGroupId: number, instanceIds: number[], emit = true) { return this.groupManager.moveImagesToGroup(fromGroupId, toGroupId, instanceIds, emit) }
    renameGroup(groupId: number, name: string, emit = true) { return this.groupManager.renameGroup(groupId, name, emit) }
    delCustomGroups(targetGroupId: number, emit?: boolean) { return this.groupManager.delCustomGroups(targetGroupId, emit) }
    clearCustomGroups(emit?: boolean) { return this.groupManager.clearCustomGroups(emit) }
    // Cluster a group. Fire-and-forget from the caller's point of view: the ClusterManager owns
    // the run, so the result lands even if the button that started it is long unmounted.
    cluster(targetGroupId: number, req: ClusterRequest) { return this.groupManager.cluster(targetGroupId, req) }
    isClustering(groupId: number, hook?: string) { return this.groupManager.isClustering(groupId, hook) }
    clusterError(groupId: number) { return this.groupManager.clusterError(groupId) }
    get onCluster() { return this.groupManager.clusters.onCluster }

    split(groupId: number, groups: Group[], emit = true) { return this.groupManager.split(groupId, groups, emit) }
    merge(groupIds: number[], emit = true) { return this.groupManager.merge(groupIds, emit) }
    deletePile(groupId: number, emit = true) { return this.groupManager.deletePile(groupId, emit) }
    // Cluster the empty bucket (adds a real leftover group) / drain an assigned pile — O(delta).
    clusterEmptyBucket(bucketId: number, groups: Group[], emit = true) { return this.groupManager.clusters.clusterEmptyBucket(bucketId, groups, emit) }
    drainCluster(groupId: number, instanceIds: number[], emit = true) { return this.groupManager.clusters.drain(groupId, instanceIds, emit) }

    setAutoReload(value: boolean) {
        this.state.autoReload = value
        this.onStateChange.emit()
    }

    async setDirty(instanceIds?: Set<number>) {
        this.runState.isDirty = true
        if (grpDebugOn()) {
            grpLog('2 \u00b7 collection.setDirty', {
                count: instanceIds?.size ?? 'all', instances: few(instanceIds),
                active: this.runState.active, autoReload: this.state.autoReload,
            })
        }
        if (!this.runState.active) return

        // Narrow to the selection on a copy: the payload is shared with every other
        // collection listening to the same data change, so it must never be mutated here.
        let dirty = instanceIds
        // Narrowing to the selection is one-way ON PURPOSE: a deselected image keeps its place
        // instead of being filtered out mid-edit. This mode is the selection modal's, where the
        // point is fine control over what is selected without the view moving under the cursor.
        // The full path (update(), below) does filter it out, which is the intended catch-up.
        if (dirty && this.state.filterBySelection) {
            const col = this.col
            const kept = new Set<number>()
            for (const id of dirty) if (col.isSelectedId(id)) kept.add(id)
            dirty = kept
        }

        if (this.state.autoReload) {
            if (dirty) {
                const filterUpdate = await this.filterManager.updateSelection(dirty)
                if (grpDebugOn()) {
                    grpLog('3 \u00b7 filter.updateSelection', {
                        updated: few(filterUpdate.updated), updatedCount: filterUpdate.updated.size,
                        removed: few(filterUpdate.removed), removedCount: filterUpdate.removed.size,
                    })
                }
                this.sortManager.updateSelection(filterUpdate.updated, filterUpdate.removed)
                if (this.groupManager.result.root) {
                    this.groupManager.updateSelection(filterUpdate.updated, filterUpdate.removed)
                } else {
                    grpLog('3b \u00b7 no tree yet \u2014 full group()')
                    await this.groupManager.group(this.sortManager.result.slots, true)
                }
                this.runState.isDirty = false
            } else {
                await this.update()
            }
        }
    }

    async update() {
        const col = this.col
        if (!col.isReady) return

        // Latest-wins guard: if a newer recompute starts while this one is
        // awaiting (slow column load / plugin query), the stale run bails before
        // writing results.
        const token = ++this.runToken

        // An active text search keeps the search box's loader up for the whole recompute, not
        // just its column download / plugin request: the scan, sort and group build that follow
        // block the main thread too. The paint is awaited first so the loader is visible while
        // they run.
        const status = this.filterManager.queryStatus
        const searching = !!this.filterManager.state.query?.text
        if (searching) status.running++
        try {
            await afterPaint()
            if (token !== this.runToken) return
            await this.recompute(token)
        } finally {
            if (searching) status.running--
        }
    }

    private async recompute(token: number) {
        const col = this.col
        const count   = col.slotCount()
        const deleted = col.deletedMask()

        // Build Int32Array of active slots — no Instance objects created. Written straight
        // into a pre-allocated typed array (slotCount is the exact upper bound) instead of a
        // boxed number[] + copy, which doubled peak memory on large collections.
        const buf = new Int32Array(count)
        let n = 0
        for (let s = 0; s < count; s++) {
            if (!deleted[s]) buf[n++] = s
        }

        if (this.state.filterBySelection) {
            let k = 0
            for (let i = 0; i < n; i++) {
                if (col.isSelected(buf[i])) buf[k++] = buf[i]
            }
            n = k
        }
        // FilterManager retains this array (lastSlots), so hand it an exactly-sized one
        // rather than a view that pins the full-slotCount buffer alive.
        const slots = n === count ? buf : buf.slice(0, n)

        const filterRes = await this.filterManager.filter(slots)
        if (token !== this.runToken) return
        const sortRes   = await this.sortManager.sort(filterRes.slots)
        if (token !== this.runToken) return
        // Awaited: group() loads any missing columns first, so leaving it dangling cleared
        // isDirty (and resolved TabManager.update) before the tree actually existed.
        await this.groupManager.group(sortRes.slots, true)
        if (token !== this.runToken) return
        this.runState.isDirty = false
    }

    // Pillar B: single entry for state-driven recompute. Coalesces concurrent
    // requests, gates on active + autoReload, and debounces hot paths (typing,
    // slider drags). Background tabs only mark dirty and recompute on activate
    // (via TabManager.update on selectMainTab).
    requestReload(kind: ReloadKind) {
        this.runState.isDirty = true
        if (!this.runState.active || !this.state.autoReload) return
        this.pendingKind = maxReloadKind(this.pendingKind, kind)
        if (!this.reloadDone) this.reloadDone = new Promise(resolve => { this.releaseReload = resolve })
        if (this.reloadTimer) clearTimeout(this.reloadTimer)
        this.reloadTimer = setTimeout(async () => {
            const kind = this.pendingKind
            this.pendingKind = null
            this.reloadTimer = null
            this.lastReloadError = null
            try {
                if (kind) await this.runReload(kind)
            } catch (e) {
                this.lastReloadError = e
                console.error('[collection] reload failed', e)
            }
            // A request that arrived while this one ran has armed the timer again: its run is
            // the one the waiters are waiting for.
            if (!this.reloadTimer) this.finishReload()
        }, RELOAD_DEBOUNCE_MS)
    }

    private finishReload() {
        const release = this.releaseReload
        this.reloadDone = null
        this.releaseReload = null
        release?.()
    }

    private async runReload(kind: ReloadKind) {
        if (kind === 'filter') {
            await this.update()
            return
        }
        const token = ++this.runToken
        // Let any loader set by the change paint before the blocking sort / group build.
        await afterPaint()
        if (token !== this.runToken) return
        if (kind === 'sort') {
            const sortRes = await this.sortManager.sort(this.filterManager.result.slots)
            if (token !== this.runToken) return
            await this.groupManager.group(sortRes.slots, true)
            if (token !== this.runToken) return
            this.runState.isDirty = false
            return
        }
        if (kind === 'group') {
            await this.groupManager.group(this.sortManager.result.slots, true)
            if (token !== this.runToken) return
            this.runState.isDirty = false
            return
        }
        if (kind === 'sortGroups') {
            this.groupManager.sortGroups(true)
            this.runState.isDirty = false
        }
    }

    // Set the text query and resolve once the reload it triggers has finished (results applied).
    // - 'applied': this query's results are on screen.
    // - 'superseded': a newer query replaced it before it finished (the waiters of the shared
    //   debounced reload are released when the latest run is done).
    // - 'deferred': nothing ran now (tab inactive / autoReload off): the collection is only
    //   marked dirty and will recompute later.
    // - 'cancelled': the collection was disposed meanwhile.
    // Rejects with the reload's error when it failed. The caller decides whether the query is a
    // no-op (equal to the current one) before calling.
    async applyQuery(query: TextQuery): Promise<'applied' | 'superseded' | 'deferred' | 'cancelled'> {
        this.filterManager.setQuery(query)
        // The filter watch (flush 'pre') arms the debounced reload on the next tick.
        await nextTick()
        if (!this.reloadDone) return this.disposed ? 'cancelled' : 'deferred'
        while (this.reloadDone) await this.reloadDone
        if (this.disposed) return 'cancelled'
        if (toRaw(this.filterManager.state.query) !== toRaw(query)) return 'superseded'
        if (this.lastReloadError) throw this.lastReloadError
        return 'applied'
    }

    updateInstances(instanceIds: Set<number>) {
        // Keep the in-flight reflow so callers that write a value and then act on the
        // resulting tree (e.g. assign-then-drain in the group view) can await it.
        this.pending = this.setDirty(instanceIds).catch(e => { console.error('[collection] update failed', e) })
    }

    // Resolve once no reflow is in flight: neither a data-driven one nor a state-driven reload
    // (a grouping change, say) that is debounced or running. Chains rather than snapshots, so a
    // reflow started while awaiting an earlier one is covered too. A state change is picked up
    // by a watcher, so a caller that has just made one lets it run (nextTick) before settling.
    async settle(): Promise<void> {
        for (;;) {
            if (this.reloadDone) {
                await this.reloadDone
                continue
            }
            if (!this.pending) return
            const p = this.pending
            await p
            if (this.pending === p) this.pending = null
        }
    }

    // Activate / deactivate. Going inactive must also drop any debounced reload, otherwise a
    // timer armed while visible still fires (and recomputes) after the tab is hidden.
    setActive(value: boolean) {
        this.runState.active = value
        if (!value && this.reloadTimer) {
            clearTimeout(this.reloadTimer)
            this.reloadTimer = null
            this.pendingKind = null
            this.finishReload()
        }
    }

    // Tear down all reactive subscriptions. Called when the last view that
    // referenced this collection stops doing so (TabManager.pruneCollections),
    // and when the owning tab is deleted (TabManager.dispose).
    dispose() {
        this.disposed = true
        this.stops.forEach(stop => stop())
        this.stops = []
        this.readyStop?.()
        this.readyStop = null
        this.changeEmitter().removeListener(this.boundUpdateInstances)
        if (this.reloadTimer) { clearTimeout(this.reloadTimer); this.reloadTimer = null }
        this.pendingKind = null
        this.finishReload()
        this.runState.active = false
        // Bump the token so any run still awaiting a column load bails instead of writing
        // results into a collection nobody references anymore.
        this.runToken++
    }
}
