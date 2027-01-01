<script setup lang="ts">
// One file source of the folder panel. A source has a single root folder, so this row stands for both:
// its count and its selection are those of the root folder, whose subfolders come right below.
// Like FolderRow, it only says what was clicked. Its height is SOURCE_HEIGHT in FolderPanel.
import { computed, ref } from 'vue'
import { FileSource, FileSourceStatus, Folder, Job, isJobActive, jobPercent } from '@/data/models'
import { useDataStore } from '@/data/stores/dataStore'
import { useProjectStore } from '@/data/stores/projectStore'
import { sourcePlace } from '@/utils/folders'
import { jobStepLabel } from '@/utils/jobs'
import FileSourceOptionDropdown from '@/components/dropdowns/FileSourceOptionDropdown.vue'
import NumText from '@/components/utils/NumText.vue'
import wTT from '@/components/tooltips/withToolTip.vue'

const data = useDataStore()
const project = useProjectStore()
const props = defineProps<{
    /** null: not made yet, `job` is importing it or could not */
    source: FileSource | null
    root: Folder | null
    /** the last job that reads it */
    job: Job | null
    /** null until it is read */
    status: FileSourceStatus | null
    selected: boolean
    /** not selected, but one of its subfolders is */
    partial: boolean
    expanded: boolean
}>()
const emit = defineEmits<{ toggle: [], expand: [], only: [], openMenu: [] }>()

const menuOpen = ref(false)

const shown = computed(() => props.source
    ?? { dtype: props.job!.source!.dtype, name: null, rootUrl: props.job!.source!.root })
const place = computed(() => sourcePlace(shown.value))

// Read through the store: the counts are derived from the rows, by folder id.
const count = computed(() => props.root ? data.folderCounts[props.root.id] ?? 0 : null)
const hasChildren = computed(() => !!data.folders[props.root?.id]?.children?.length)

const running = computed(() => props.job && isJobActive(props.job) ? props.job : null)
const deleting = computed(() => props.job?.action === 'source.delete' && running.value != null)
const percent = computed(() => running.value ? jobPercent(running.value) : null)
// Room for the longest reading of "done / total": the row does not move while the count grows.
const ratioWidth = computed(() => {
    const total = running.value?.total
    return total ? `${2 * total.toLocaleString().length + 3}ch` : undefined
})

// Why the source could not be read the last time. A first import is not a recorded scan: its job says it.
const error = computed(() => {
    if (running.value) return null
    if (props.job?.action === 'source.delete' && props.job.status === 'failed')
        return props.job.error?.message ?? props.job.status
    const last = props.status?.lastScan
    if (last) return last.error === 'stopped' ? null : last.error
    return props.job?.status === 'failed' ? props.job.error?.message ?? props.job.status : null
})
const errorKey = computed(() => props.job?.action === 'source.delete'
    ? 'main.nav.fileSources.delete_failed'
    : props.source ? 'main.nav.fileSources.sync.failed' : 'main.nav.fileSources.sync.import_failed')
const missing = computed(() => running.value ? 0 : props.status?.missing.length ?? 0)

function onMenu() {
    menuOpen.value = true
    emit('openMenu')
}
</script>

<template>
    <div class="source-row" :class="{ selected, partial, 'menu-open': menuOpen, pending: !source }"
        role="treeitem" :tabindex="source ? 0 : undefined"
        :aria-expanded="source && hasChildren ? (expanded ? 'true' : 'false') : undefined"
        @click="source && emit('expand')"
        @keydown.enter.prevent="source && emit('expand')"
        @keydown.space.prevent="source && emit('expand')">
        <!-- Explicit selection control. The rest of the row opens / closes. -->
        <button v-if="source" type="button" class="source-select" :class="{ checked: selected, mixed: partial }"
            role="checkbox" :aria-checked="partial ? 'mixed' : (selected ? 'true' : 'false')"
            :aria-label="place.name" :title="$t(selected ? 'main.nav.folders.unselect' : 'main.nav.folders.select')"
            @click.stop="emit('toggle')" @keydown.stop>
            <i class="bi" aria-hidden="true"
                :class="partial ? 'bi-dash-square-fill' : selected ? 'bi-check-square-fill' : 'bi-square'" />
        </button>
        <span v-else class="source-select-spacer" aria-hidden="true" />
        <span v-if="hasChildren" class="source-caret" aria-hidden="true">
            <i class="bi" :class="expanded ? 'bi-chevron-down' : 'bi-chevron-right'" />
        </span>
        <span v-else class="source-caret-spacer" aria-hidden="true" />
        <!-- A IIIF source shows the official IIIF logo; the others a disk -->
        <span class="source-icon" aria-hidden="true">
            <img v-if="shown.dtype === 'iiif'" src="/icons/iiif.svg" alt="IIIF" />
            <i v-else class="bi bi-hdd" />
        </span>
        <div class="source-text">
            <div class="source-line">
                <span class="source-name" :title="shown.rootUrl ?? ''">{{ place.name }}</span>
                <span v-if="count != null" class="source-count num">{{ count.toLocaleString() }}</span>
                <span v-if="source" class="source-option" @click.stop>
                    <FileSourceOptionDropdown :source="source" :root="root ?? undefined" :status="status" :busy="!!running"
                        :deleting="deleting" @only="emit('only')" @show="onMenu" @hide="menuOpen = false" />
                </span>
            </div>
            <div class="source-line">
                <!-- A path is cut at its start: its end is what tells two folders apart -->
                <span class="source-place" :class="{ 'keep-end': shown.dtype !== 'iiif' }"
                    :title="shown.rootUrl ?? ''"><bdi>{{ place.place }}</bdi></span>
                <template v-if="running">
                    <span class="source-state">
                        <template v-if="running.status === 'stopping'">{{ $t('dropdown.tasks.stopping') }}</template>
                        <template v-else-if="running.status === 'queued'">{{ $t('dropdown.tasks.pending') }}</template>
                        <span v-else-if="running.total" class="num" :style="{ minWidth: ratioWidth }">{{ running.done.toLocaleString() }} / {{ running.total.toLocaleString() }}</span>
                        <template v-else-if="running.step">{{ jobStepLabel(running.step) }}</template>
                    </span>
                    <wTT v-if="running.stoppable && running.status !== 'stopping'"
                        :message="running.status === 'queued' ? 'dropdown.tasks.cancel' : 'dropdown.tasks.stop'">
                        <i class="bi bi-stop-circle source-action" @click.stop="project.stopJob(running.id)" />
                    </wTT>
                </template>
                <template v-else-if="error">
                    <wTT :message="error">
                        <span class="source-state error">{{ $t(errorKey) }}</span>
                    </wTT>
                    <wTT v-if="job && (job.action === 'source.delete' || !source)" message="dropdown.tasks.dismiss">
                        <i class="bi bi-x-lg source-action" @click.stop="project.dismissJob(job.id)" />
                    </wTT>
                </template>
                <wTT v-else-if="missing" message="main.nav.fileSources.sync.missing_info">
                    <span class="source-state warning">
                        <NumText keypath="main.nav.fileSources.sync.missing_short"
                            :values="{ count: missing.toLocaleString() }" :plural="missing" />
                    </span>
                </wTT>
            </div>
            <div v-if="running" class="source-bar" :class="{ waiting: running.status === 'queued', indeterminate: running.status !== 'queued' && percent == null }"
                role="progressbar" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="percent ?? undefined">
                <div :style="{ width: (percent ?? 0) + '%' }" />
            </div>
        </div>
    </div>
</template>

<style scoped>
.source-row {
    display: flex;
    align-items: center;
    height: 42px;
    margin: 0;
    padding: 0 6px;
    border-radius: 0;
    background-color: var(--bg-secondary);
    cursor: pointer;
    white-space: nowrap;
    user-select: none;
    overflow: hidden;
}

.source-row.pending {
    cursor: default;
}

.source-row:hover,
.source-row.menu-open {
    background-color: var(--bg-tertiary);
}

.source-row.selected {
    background-color: var(--primary-light);
}

.source-row.selected:hover,
.source-row.selected.menu-open {
    background-color: color-mix(in srgb, var(--primary) 16%, white);
}

.source-row.selected.joined-top {
    border-top-left-radius: 0;
    border-top-right-radius: 0;
}

.source-row.selected.joined-bottom {
    border-bottom-left-radius: 0;
    border-bottom-right-radius: 0;
}

.source-select,
.source-select-spacer {
    flex-shrink: 0;
    width: 20px;
}

.source-select {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    align-self: stretch;
    padding: 0;
    border: none;
    border-radius: 0;
    background: none;
    font-size: 14px;
    color: var(--text-tertiary);
    cursor: pointer;
}

.source-select:hover {
    color: var(--text-secondary);
}

.source-select.checked,
.source-select.mixed {
    color: var(--primary);
}

.source-select:focus-visible,
.source-row:focus-visible {
    outline: 2px solid var(--primary);
    outline-offset: -2px;
}

.source-caret,
.source-caret-spacer {
    flex-shrink: 0;
    width: 14px;
}

.source-caret {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    height: 100%;
    border-radius: var(--radius-sm);
    font-size: 10px;
    color: var(--text-tertiary);
}

.source-icon {
    display: inline-flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: center;
    width: 20px;
    margin-right: 6px;
    font-size: 16px;
    color: var(--text-secondary);
}

.source-icon img {
    height: 14px;
}

.selected .source-icon,
.partial .source-icon {
    color: var(--primary);
}

/* The progress bar is laid over the bottom of the row: the text does not move when it comes */
.source-text {
    position: relative;
    display: flex;
    flex: 1;
    flex-direction: column;
    justify-content: center;
    height: 100%;
    min-width: 0;
}

.source-line {
    display: flex;
    align-items: center;
    min-width: 0;
    height: 17px;
}

.source-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 13px;
    font-weight: var(--font-weight-semibold);
    color: var(--text-primary);
}

.source-count {
    display: inline-block;
    flex-shrink: 0;
    min-width: 7ch;
    margin-left: 8px;
    font-family: var(--font-mono);
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    text-align: right;
    color: var(--text-tertiary);
}

.selected .source-count {
    color: var(--primary);
}

.source-option {
    display: none;
    flex-shrink: 0;
    margin-left: 4px;
}

.source-row:hover .source-option,
.source-row.menu-open .source-option {
    display: inline-flex;
}

.source-place {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 11px;
    color: var(--text-tertiary);
}

/* Right to left only moves the cut to the start: the bdi keeps the path itself left to right */
.source-place.keep-end {
    direction: rtl;
    text-align: left;
}

.source-state {
    flex-shrink: 0;
    margin-left: 8px;
    font-size: 11px;
    color: var(--primary);
}

.source-state .num {
    display: inline-block;
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    text-align: right;
}

.source-state.error {
    color: var(--error);
}

.source-state.warning {
    color: var(--accent-orange);
}

.source-action {
    display: inline-flex;
    margin-left: 5px;
    font-size: 11px;
    color: var(--text-tertiary);
    cursor: pointer;
}

.source-action:hover {
    color: var(--error);
}

.source-bar {
    position: absolute;
    right: 0;
    bottom: 1px;
    left: 0;
    height: 3px;
    border-radius: 2px;
    background: var(--bg-tertiary);
    overflow: hidden;
}

.source-bar > div {
    height: 100%;
    background: var(--primary);
    transition: width 0.2s linear;
}

/* It does not know yet how much there is to do: a band that crosses the track */
.source-bar.indeterminate > div {
    width: 30% !important;
    transition: none;
    animation: source-bar-slide 1.2s ease-in-out infinite;
}

@keyframes source-bar-slide {
    from { transform: translateX(-100%); }
    to { transform: translateX(340%); }
}
</style>
