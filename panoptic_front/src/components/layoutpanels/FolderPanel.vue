<script setup lang="ts">
// Folders tool-window root node — inserted into the sidebar split's #primary.
import IslandPanel from '@/layouts/IslandPanel.vue'
import FolderRow from '@/components/folder_tree/FolderRow.vue'
import SourceRow from '@/components/folder_tree/SourceRow.vue'
import NumText from '@/components/utils/NumText.vue'
import { RecycleScroller } from 'vue-virtual-scroller'
import wTT from '@/components/tooltips/withToolTip.vue'
import { computed, ref, shallowRef, watch } from 'vue'
import { useUiStore } from '@/data/stores/uiStore'
import { useDataStore } from '@/data/stores/dataStore'
import { useTabStore } from '@/data/stores/tabStore'
import { usePanopticStore } from '@/data/stores/panopticStore'
import { useProjectStore } from '@/data/stores/projectStore'
import { apiGetSourceStatus } from '@/data/api/projectApi'
import { FileSource, FileSourceStatus, Folder, Job, ModalId, SourceNode, isJobActive } from '@/data/models'
import { getFolderAndParents, getFolderChildren } from '@/utils/folders'

const uiStore = useUiStore()
const data = useDataStore()
const tabStore = useTabStore()
const panoptic = usePanopticStore()
const project = useProjectStore()

// The sources, each with its single root folder: the source header stands for both.
const sources = computed(() => (data.rootNodes.filter(n => n.type === 'file_source') as SourceNode[])
    .map(n => ({ id: n.id, root: n.children[0] as Folder | undefined })))
// Root folders that don't belong to any file source.
const looseFolders = computed(() =>
    data.rootNodes.filter(n => n.type === 'folder').map(n => data.folders[n.id]).filter(Boolean)
)
const isEmpty = computed(() => !sources.value.length && !looseFolders.value.length && !newImportIds.value)

function promptFolder() {
    panoptic.showModal(ModalId.FILESOURCE)
}

// ── Search ──────────────────────────────────────────────────────────────

const search = ref('')
const normalize = (text: string) => text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase()

// The folders to show while searching: those whose name matches, and their parents.
const found = computed(() => {
    const text = normalize(search.value.trim())
    if (!text) return null
    const res = new Set<number>()
    for (const folder of Object.values(data.folders)) {
        if (normalize(folder.name ?? '').includes(text)) getFolderAndParents(folder).forEach(id => res.add(id))
    }
    return res
})

// ── Imports and scans ───────────────────────────────────────────────────
// A job says the source it works on. Only the jobs about a source show on it: what follows an import
// (the vectors of a plugin...) works on images, of any source, and stays in the task bar.

/** The source a job works on, null when it is not made yet (or deleted since). */
function sourceOf(job: Job): FileSource | null {
    const { id, dtype, root } = job.source!
    // a new source can reach us just before the job that gives its id
    return id != null ? data.fileSources[id] ?? null
        : Object.values(data.fileSources).find(s => s.dtype === dtype && s.rootUrl === root) ?? null
}

/** The job to show among those of one source, oldest first: the running one, the next one, else the last one. */
function toShow(jobs: Job[]): Job {
    return jobs.find(j => j.status === 'running' || j.status === 'stopping')
        ?? jobs.find(j => j.status === 'queued') ?? jobs[jobs.length - 1]
}

function groupJobs<K>(jobs: Job[], key: (job: Job) => K): Map<K, Job> {
    const groups = new Map<K, Job[]>()
    for (const job of jobs) {
        const k = key(job)
        groups.set(k, [...groups.get(k) ?? [], job])
    }
    return new Map([...groups].map(([k, list]) => [k, toShow(list)]))
}

const imports = computed(() => data.isLoaded ? project.jobs.filter(j => j.source) : [])
const sourceJobs = computed(() => groupJobs(imports.value.filter(sourceOf), j => sourceOf(j)!.id))
// The first import of a source that is not there yet, or that failed before making it: it has a row of its
// own until the source comes, or until its failure is dismissed.
const newImports = computed(() => new Map(
    [...groupJobs(imports.value.filter(j => !sourceOf(j)), j => j.source!.dtype + ' ' + j.source!.root).values()]
        .filter(j => isJobActive(j) || (j.status === 'failed' && j.source!.id == null))
        .map(j => [j.id, j])))
// As a text, equal from one progress to the next: the rows are not made again at each step of a job.
const newImportIds = computed(() => [...newImports.value.keys()].join(' '))

// The last scan of each source and its missing files, by source id.
const statuses = shallowRef<Record<number, FileSourceStatus>>({})
const statusRequests = new Map<number, number>()
async function loadStatus(sourceId: number) {
    const request = (statusRequests.get(sourceId) ?? 0) + 1
    statusRequests.set(sourceId, request)
    try {
        const status = await apiGetSourceStatus(sourceId)
        if (statusRequests.get(sourceId) !== request) return
        // The source may be gone or busy again since the request started.
        if (!data.fileSources[sourceId]) return
        const job = sourceJobs.value.get(sourceId)
        if (job && isJobActive(job)) return
        statuses.value = { ...statuses.value, [sourceId]: status }
    } catch { /* source deleted or project closed */ }
}

// Forgotten while a job reads the source, read again after it. Read again too when folders are deleted:
// their missing files go with them.
const idleSources = computed(() => sources.value.map(s => s.id).filter(id => {
    const job = sourceJobs.value.get(id)
    return !job || !isJobActive(job)
}).join(' '))
const folderTotal = computed(() => Object.keys(data.folders).length)
watch([idleSources, folderTotal], ([now, total], [, totalBefore]) => {
    const ids = now.split(' ').filter(Boolean).map(Number)
    const kept = ids.filter(id => statuses.value[id])
    statuses.value = Object.fromEntries(kept.map(id => [id, statuses.value[id]]))
    ids.filter(id => total !== totalBefore || !kept.includes(id)).forEach(loadStatus)
}, { immediate: true })

// ── Rows ────────────────────────────────────────────────────────────────

// The whole tree (sources and expanded folders) is flattened into one list of rows of known
// heights so RecycleScroller only mounts what is in view: every folder row carries
// a dropdown, and mounting thousands of them made the panel slow to open.
// Keep ROW_HEIGHT in sync with .tree-node / .add-source heights, SOURCE_HEIGHT with .source-row.
const ROW_HEIGHT = 26
const SOURCE_HEIGHT = 42

type Row = { key: string, size: number } & (
    | { kind: 'source', id: number, root?: Folder }
    | { kind: 'import', jobId: string }
    | { kind: 'folder', folder: Folder, depth: number }
)

function pushFolders(rows: Row[], folders: Folder[], depth: number) {
    for (const f of folders) {
        if (found.value && !found.value.has(f.id)) continue
        rows.push({ key: 'f-' + f.id, size: ROW_HEIGHT, kind: 'folder', folder: f, depth })
        const children = data.folders[f.id]?.children
        if (children?.length && isFolderExpanded(f.id)) pushFolders(rows, children, depth + 1)
    }
}

const rows = computed(() => {
    const res: Row[] = []
    for (const { id, root } of sources.value) {
        if (found.value && !(root && found.value.has(root.id))) continue
        res.push({ key: 'src-' + id, size: SOURCE_HEIGHT, kind: 'source', id, root })
        if (root && isSourceExpanded(id)) pushFolders(res, root.children, 1)
    }
    pushFolders(res, looseFolders.value, 0)
    if (!found.value) {
        for (const jobId of newImportIds.value.split(' ').filter(Boolean)) {
            res.push({ key: 'job-' + jobId, size: SOURCE_HEIGHT, kind: 'import', jobId })
        }
    }
    return res
})

// ── Expansion: everything is open while searching ───────────────────────

function isFolderExpanded(folderId: number): boolean {
    return found.value != null || !!uiStore.panelStates.folderExpansions[folderId]
}

function toggleFolderExpansion(folderId: number) {
    if (found.value) return
    const state = uiStore.panelStates.folderExpansions
    if (state[folderId]) delete state[folderId]
    else state[folderId] = true
}

// A source is open until it is closed: its folders are what the panel is for.
function isSourceExpanded(sourceId: number): boolean {
    return found.value != null || uiStore.panelStates.sourceExpansions[sourceId] !== false
}

function toggleSourceExpansion(sourceId: number) {
    if (found.value) return
    uiStore.panelStates.sourceExpansions[sourceId] = !isSourceExpanded(sourceId)
}

// Collapsing closes the sources too, down to one row for each.
const openableSources = computed(() => sources.value.filter(s => s.root?.children.length))
const parentFolders = computed(() => Object.values(data.folders).filter(f => f.parent != null && f.children?.length))
const canExpand = computed(() => openableSources.value.length > 0 || parentFolders.value.length > 0)
const anyExpanded = computed(() => openableSources.value.some(s => isSourceExpanded(s.id))
    || parentFolders.value.some(f => uiStore.panelStates.folderExpansions[f.id]))

function toggleExpandAll() {
    const expand = !anyExpanded.value
    uiStore.panelStates.folderExpansions = expand
        ? Object.fromEntries(parentFolders.value.map(f => [f.id, true]))
        : {}
    for (const s of openableSources.value) uiStore.panelStates.sourceExpansions[s.id] = expand
}

// ── Selection: the folders the images are filtered by ───────────────────

const selectedFolders = computed(() => new Set(tabStore.getMainTab()?.collection.filterManager.state.folders ?? []))

// The selected folders and all their parents, to mark a closed folder that hides a selected one.
const selectedPaths = computed(() => {
    const res = new Set<number>()
    for (const id of selectedFolders.value) {
        if (data.folders[id]) getFolderAndParents(data.folders[id]).forEach(p => res.add(p))
    }
    return res
})

function setSelection(selected: Set<number>) {
    const tab = tabStore.getMainTab()
    if (!tab) return
    tab.collection.filterManager.setFolders(Array.from(selected))
    tab.setSelectedFolder(new Set(selected))
}

function withChildren(folderId: number): number[] {
    return [folderId, ...getFolderChildren(folderId).map(c => c.id)]
}

function toggleFolder(folder: Folder) {
    const selected = new Set(selectedFolders.value)
    if (selected.has(folder.id)) {
        withChildren(folder.id).forEach(id => selected.delete(id))
    } else {
        getFolderAndParents(folder).forEach(id => selected.delete(id))
        withChildren(folder.id).forEach(id => selected.add(id))
    }
    setSelection(selected)
}

function isSelected(folder?: Folder): boolean {
    return folder != null && selectedFolders.value.has(folder.id)
}

function rowSelected(row?: Row): boolean {
    if (!row) return false
    if (row.kind === 'source') return isSelected(row.root)
    if (row.kind === 'folder') return isSelected(row.folder)
    return false
}

function isPartial(folder?: Folder): boolean {
    return folder != null && !isSelected(folder) && selectedPaths.value.has(folder.id)
}

function selectOnly(folder: Folder) {
    setSelection(new Set(withChildren(folder.id)))
}
</script>

<template>
    <IslandPanel grow>
        <template #header>
            <div class="tw-header">
                <span class="tw-title">{{ $t('main.nav.folders.title') }}</span>
                <div class="tw-actions">
                    <wTT v-if="canExpand && !found" pos="bottom"
                        :message="anyExpanded ? 'main.nav.folders.collapse_all' : 'main.nav.folders.expand_all'">
                        <button class="tw-action" @click="toggleExpandAll">
                            <i :class="anyExpanded ? 'bi bi-arrows-collapse' : 'bi bi-arrows-expand'" />
                        </button>
                    </wTT>
                    <wTT message="main.nav.hide_panel" pos="bottom">
                        <button class="tw-action" @click="uiStore.panelStates.leftPanelOpen = false"><i class="bi bi-dash" /></button>
                    </wTT>
                </div>
            </div>
            <div v-if="!isEmpty" class="search">
                <i class="bi bi-search" />
                <input v-model="search" type="text" :placeholder="$t('main.nav.folders.search')" spellcheck="false"
                    autocomplete="off" @keydown.esc="search = ''" />
                <i v-if="search" class="bi bi-x-circle-fill search-clear" :title="$t('main.nav.folders.search_clear')"
                    @click="search = ''" />
            </div>
        </template>

        <div v-if="isEmpty" class="empty">
            <i class="bi bi-images" />
            <span>{{ $t('main.nav.folders.empty') }}</span>
            <button class="empty-add" @click="promptFolder()">
                <i class="bi bi-folder-plus" />{{ $t('modals.filesource.add_source') }}
            </button>
        </div>
        <div v-else-if="rows.length === 0" class="empty">{{ $t('main.nav.folders.no_match') }}</div>
        <!-- A new folder structure remounts the scroller: its recycled views and offset cannot outlive the old tree. -->
        <RecycleScroller v-else :key="data.foldersRevision" class="tw-body" :items="rows" key-field="key" :item-size="null" size-field="size"
            :buffer="SOURCE_HEIGHT * 10">
            <template v-slot="{ item, index }">
                <SourceRow v-if="item.kind === 'source'" :source="data.fileSources[item.id]" :root="item.root ?? null"
                    :job="sourceJobs.get(item.id) ?? null" :status="statuses[item.id] ?? null"
                    :selected="isSelected(item.root)" :partial="isPartial(item.root)" :expanded="isSourceExpanded(item.id)"
                    :class="{ 'joined-top': rowSelected(rows[index - 1]), 'joined-bottom': rowSelected(rows[index + 1]) }"
                    @toggle="item.root && toggleFolder(item.root)" @expand="toggleSourceExpansion(item.id)"
                    @only="item.root && selectOnly(item.root)" @open-menu="loadStatus(item.id)" />
                <SourceRow v-else-if="item.kind === 'import' && newImports.has(item.jobId)" :source="null" :root="null"
                    :job="newImports.get(item.jobId)" :status="null" :selected="false" :partial="false" :expanded="false" />
                <FolderRow v-else-if="item.kind === 'folder'" :folder="item.folder" :depth="item.depth"
                    :selected="isSelected(item.folder)" :partial="isPartial(item.folder)"
                    :expanded="isFolderExpanded(item.folder.id)"
                    :class="{ 'joined-top': rowSelected(rows[index - 1]), 'joined-bottom': rowSelected(rows[index + 1]) }"
                    @toggle="toggleFolder(item.folder)"
                    @expand="toggleFolderExpansion(item.folder.id)" @only="selectOnly(item.folder)" />
            </template>
        </RecycleScroller>

        <!-- Above the fixed add-source row, so the rows do not move under the pointer when it appears -->
        <div v-if="selectedFolders.size" class="selection">
            <span class="selection-text">
                <NumText keypath="main.nav.folders.selected" :values="{ count: selectedFolders.size.toLocaleString() }"
                    :plural="selectedFolders.size" />
            </span>
            <button class="selection-clear" @click="setSelection(new Set())">
                <i class="bi bi-x-lg" />{{ $t('main.nav.folders.clear_selection') }}
            </button>
        </div>

        <!-- Fixed at the bottom, always visible -->
        <div v-if="!isEmpty" class="add-source" @click="promptFolder()">
            <i class="bi bi-folder-plus" />
            <span>{{ $t('modals.filesource.add_source') }}</span>
        </div>
    </IslandPanel>
</template>

<style scoped>
/* Tool window header (shared pattern across panels) */
.tw-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    height: 30px;
    padding: 0 2px 0 var(--spacing-sm);
}

.tw-title {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
    text-transform: uppercase;
    letter-spacing: 0.02em;
}

.tw-actions {
    display: flex;
    gap: 2px;
}

.tw-action {
    width: 22px;
    height: 22px;
    background: none;
    border: none;
    border-radius: var(--radius-sm);
    color: var(--text-tertiary);
}

.tw-action:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.tw-body {
    flex: 1;
    min-height: 0;
    overflow: auto;
    padding: 2px 0 var(--spacing-xs);
}

.search {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 26px;
    margin: 2px 6px 4px;
    padding: 0 8px;
    border: 1px solid transparent;
    border-radius: 6px;
    background-color: var(--bg-secondary);
    font-size: 11px;
    color: var(--text-tertiary);
}

.search:focus-within {
    border-color: var(--primary);
    background-color: var(--island-surface);
}

.search input {
    flex: 1;
    min-width: 0;
    border: none;
    background: none;
    font-size: 13px;
    color: var(--text-primary);
}

.search input::placeholder {
    color: var(--text-tertiary);
}

.search-clear {
    cursor: pointer;
}

.search-clear:hover {
    color: var(--text-primary);
}

.add-source {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 10px;
    border-top: 1px solid var(--border-light);
    font-size: var(--font-size-xs);
    color: var(--text-tertiary);
    cursor: pointer;
}

.add-source:hover {
    background-color: var(--hover-bg);
    color: var(--text-primary);
}

.empty {
    display: flex;
    flex: 1;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 8px;
    padding: var(--spacing-sm);
    font-size: 13px;
    color: var(--text-tertiary);
}

.empty > i {
    font-size: 24px;
}

.empty-add {
    gap: 6px;
    padding: 5px 12px;
    border: none;
    border-radius: 6px !important;
    background-color: var(--primary);
    color: var(--text-inverse);
}

.empty-add:hover {
    background-color: var(--primary-dark);
}

.selection {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    height: 30px;
    padding: 0 6px 0 10px;
    border-top: 1px solid var(--border-light);
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
}

.selection-text {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.selection-clear {
    flex-shrink: 0;
    gap: 5px;
    height: 22px;
    padding: 0 7px;
    border: none;
    background: none;
    color: var(--primary);
}

.selection-clear:hover {
    background-color: var(--primary-light);
}
</style>
