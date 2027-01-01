<script setup lang="ts">
// Toolbar button that shows the progress of the running backend task.
// Clicking it opens a list of running, pending and finished tasks. Running and
// pending tasks can be stopped, finished ones dismissed.
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useProjectStore } from '@/data/stores/projectStore'
import Dropdown from '@/components/dropdowns/Dropdown.vue'
import wTT from '@/components/tooltips/withToolTip.vue'
import NumText from '@/components/utils/NumText.vue'
import { isJobActive, jobPercent, type Job } from '@/data/models'
import { jobStepLabel } from '@/utils/jobs'

const project = useProjectStore()
const { t: $t, te } = useI18n()

const tasks = computed<Job[]>(() => project.jobs)
const running = computed(() => tasks.value.filter(t => t.status === 'running' || t.status === 'stopping'))
const pending = computed(() => tasks.value.filter(t => t.status === 'queued'))
const finished = computed(() => tasks.value.filter(t => !isJobActive(t)))

const activePrimary = computed(() => running.value[0] ?? null)
const remainingCount = computed(() => tasks.value.filter(isJobActive).length - (activePrimary.value ? 1 : 0))

const primaryPct = computed(() => activePrimary.value ? taskPct(activePrimary.value) : 0)

const showAny = computed(() => tasks.value.length > 0)

function taskPct(t: Job) {
    return jobPercent(t) ?? 0
}

// The backend sends task keys in English. Show the translated label when one exists.
// Otherwise show the raw value (for example, plugin tasks have no translation).
function taskLabel(t: Job) {
    const key = `dropdown.tasks.names.${t.key}`
    return te(key) ? $t(key) : t.name
}

// Progress text from the backend: the current step, then the detail if there is one.
function taskMessage(t: Job) {
    if (!t.step) return ''
    const step = jobStepLabel(t.step)
    return t.detail ? `${step}: ${t.detail}` : step
}

// Subtitle parts, shown joined by " · ". Plain text, or a translation whose values are
// numbers (rendered by NumText so the numbers get the number font).
type SubtitlePart = string | { keypath: string, values: Record<string, string | number> }

function taskSubtitle(t: Job): SubtitlePart[] {
    if (t.status === 'stopping') return [$t('dropdown.tasks.stopping')]
    const parts: SubtitlePart[] = []
    const message = taskMessage(t)
    if (message) parts.push(message)
    if (t.workers) parts.push({ keypath: 'dropdown.tasks.workers', values: { count: t.workers } })
    if (t.etaSeconds) parts.push({ keypath: 'dropdown.tasks.eta', values: { time: formatEta(t.etaSeconds) } })
    return parts
}

function finishedMessage(t: Job) {
    if (t.status === 'cancelled') return $t('dropdown.tasks.stopped')
    if (t.error) return t.error.message
    return taskMessage(t) || $t('dropdown.tasks.done')
}

function stop(t: Job) {
    if (t.status !== 'stopping') project.stopJob(t.id)
}

function formatEta(seconds: number) {
    if (seconds < 60) return $t('dropdown.tasks.seconds', { value: Math.round(seconds) })
    const minutes = Math.round(seconds / 60)
    if (minutes < 60) return $t('dropdown.tasks.minutes', { value: minutes })
    return $t('dropdown.tasks.hours', { value: Math.round(minutes / 60) })
}
</script>

<template>
    <Dropdown v-if="showAny" placement="bottom-start" :offset="6">
        <template #button>
            <wTT message="dropdown.tasks.info">
                <div class="task-progress-btn" :class="{ 'task-progress-btn--active': activePrimary }">
                    <i class="bi bi-cpu" />
                    <span v-if="activePrimary" class="task-progress-name">{{ taskLabel(activePrimary) }}</span>
                    <span v-if="activePrimary || remainingCount > 0" class="task-progress-queue num"
                        :class="{ 'task-progress-queue--empty': remainingCount <= 0 }">+{{ remainingCount > 0 ? remainingCount : 0 }}</span>
                    <div v-if="activePrimary" class="task-progress-track">
                        <div class="task-progress-fill" :style="{ width: primaryPct + '%' }" />
                    </div>
                    <span v-if="activePrimary" class="task-progress-pct num">{{ primaryPct }}%</span>
                </div>
            </wTT>
        </template>
        <template #popup>
            <div class="task-dropdown">
                <div v-if="running.length > 0" class="task-section-label">{{ $t('dropdown.tasks.running') }}</div>
                <div v-for="t in running" :key="t.id" class="task-row">
                    <div class="task-row-header">
                        <span class="task-row-name">{{ taskLabel(t) }}</span>
                        <span class="task-row-counts num">{{ t.done }}/{{ t.total }}</span>
                        <span v-if="t.failed > 0" class="task-row-failed"><NumText keypath="dropdown.tasks.failed" :values="{ count: t.failed }" /></span>
                        <wTT v-if="t.stoppable && t.status !== 'stopping'" message="dropdown.tasks.stop">
                            <i class="bi bi-stop-circle task-row-action" @click.stop="stop(t)" />
                        </wTT>
                        <span v-else-if="t.status === 'stopping'" class="spinner-border task-row-spinner" />
                    </div>
                    <div v-if="taskSubtitle(t).length" class="task-row-subtitle">
                        <template v-for="(part, i) in taskSubtitle(t)" :key="i">
                            <template v-if="i"> · </template>
                            <template v-if="typeof part == 'string'">{{ part }}</template>
                            <NumText v-else v-bind="part" />
                        </template>
                    </div>
                    <div class="task-row-track">
                        <div class="task-row-fill" :style="{ width: taskPct(t) + '%' }" />
                        <div v-if="t.failed > 0" class="task-row-fill task-row-fill--danger"
                            :style="{ width: (t.total ? t.failed / t.total * 100 : 0) + '%' }" />
                    </div>
                </div>

                <div v-if="pending.length > 0" class="task-section-label"
                    :class="{ 'task-section-label--past': running.length > 0 }">{{ $t('dropdown.tasks.pending') }}</div>
                <div v-for="t in pending" :key="t.id" class="task-row task-row--pending">
                    <div class="task-row-header">
                        <i class="bi bi-hourglass task-pending-icon" />
                        <span class="task-row-name">{{ taskLabel(t) }}</span>
                        <span v-if="t.total" class="task-row-counts num">{{ t.done }}/{{ t.total }}</span>
                        <span v-if="t.failed > 0" class="task-row-failed"><NumText keypath="dropdown.tasks.failed" :values="{ count: t.failed }" /></span>
                        <wTT message="dropdown.tasks.cancel">
                            <i class="bi bi-x-circle task-row-action" @click.stop="stop(t)" />
                        </wTT>
                    </div>
                    <div class="task-row-subtitle">
                        <template v-for="(part, i) in taskSubtitle(t)" :key="i">
                            <template v-if="i"> · </template>
                            <template v-if="typeof part == 'string'">{{ part }}</template>
                            <NumText v-else v-bind="part" />
                        </template>
                        <template v-if="!taskSubtitle(t).length">{{ $t('dropdown.tasks.waiting') }}</template>
                    </div>
                </div>

                <div v-if="finished.length > 0" class="task-section-label task-section-label--row"
                    :class="{ 'task-section-label--past': running.length > 0 || pending.length > 0 }">
                    <span>{{ $t('dropdown.tasks.past') }}</span>
                    <span class="task-clear" @click.stop="project.dismissFinishedJobs()">{{ $t('dropdown.tasks.clear') }}</span>
                </div>
                <div v-for="t in finished" :key="t.id" class="task-row task-row--done">
                    <div class="task-row-header">
                        <i v-if="t.status === 'cancelled'" class="bi bi-stop-circle-fill task-done-icon" />
                        <i v-else-if="t.status === 'failed'" class="bi bi-exclamation-circle-fill task-done-icon text-danger" />
                        <i v-else class="bi bi-check-circle-fill task-done-icon" />
                        <span class="task-row-name">{{ taskLabel(t) }}</span>
                        <span class="task-row-counts num">{{ t.done }}/{{ t.total }}</span>
                        <span v-if="t.failed > 0" class="task-row-failed"><NumText keypath="dropdown.tasks.failed" :values="{ count: t.failed }" /></span>
                        <wTT message="dropdown.tasks.dismiss">
                            <i class="bi bi-x task-row-action" @click.stop="project.dismissJob(t.id)" />
                        </wTT>
                    </div>
                    <div class="task-row-subtitle">{{ finishedMessage(t) }}</div>
                </div>
            </div>
        </template>
    </Dropdown>
</template>

<style scoped>
.task-progress-btn {
    display: flex;
    align-items: center;
    gap: 5px;
    padding: 4px 8px;
    border-radius: 5px;
    font-size: 12px;
    color: var(--text-color, #444);
    white-space: nowrap;
    cursor: pointer;
    background: none;
}

.task-progress-btn:hover {
    background-color: var(--hover-bg);
}

/* A task is running: chip icon, name and percentage in the highlight color. */
.task-progress-btn--active,
.task-progress-btn--active .bi-cpu,
.task-progress-btn--active .task-progress-name,
.task-progress-btn--active .task-progress-pct {
    color: var(--primary);
}

.task-progress-name {
    flex: 0 0 120px;
    width: 120px;
    font-size: 11px;
    color: #666;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

/* A fixed slot: the +N badge can come and go without moving the track and percentage. */
.task-progress-queue {
    flex: 0 0 26px;
    width: 26px;
    font-size: 10px;
    font-variant-numeric: tabular-nums;
    text-align: right;
    color: #aaa;
}

.task-progress-queue--empty {
    visibility: hidden;
}

.task-progress-track {
    position: relative;
    flex-shrink: 0;
    width: 60px;
    height: 5px;
    background: #e9ecef;
    border-radius: 3px;
    overflow: hidden;
}

.task-progress-fill {
    position: absolute;
    top: 0;
    left: 0;
    height: 100%;
    width: 0;
    background: #4dabf7;
    transition: width 0.2s linear;
}

.task-progress-pct {
    flex: 0 0 30px;
    width: 30px;
    font-size: 10px;
    font-variant-numeric: tabular-nums;
    text-align: right;
    color: #888;
}

/* Popup with the task list */
.task-dropdown {
    padding: 6px;
    /* Fixed width: the popup must not resize as counts and rates change. */
    width: 360px;
    max-width: calc(100vw - 32px);
    box-sizing: border-box;
}

.task-section-label {
    font-size: 10px;
    font-weight: 600;
    text-transform: uppercase;
    color: #aaa;
    padding: 4px 4px 2px;
    letter-spacing: 0.05em;
}

.task-section-label--row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
}

.task-clear {
    text-transform: none;
    font-weight: normal;
    cursor: pointer;
    letter-spacing: 0;
}

.task-clear:hover {
    color: var(--text-color, #444);
}

.task-section-label--past {
    margin-top: 6px;
    border-top: 1px solid var(--border-color, #dee2e6);
    padding-top: 8px;
}

.task-row {
    padding: 4px 4px;
    border-radius: 4px;
}

.task-row--done {
    opacity: 0.6;
}

.task-row--pending {
    opacity: 0.75;
}

.task-pending-icon {
    color: #888;
    font-size: 11px;
    flex-shrink: 0;
}

.task-row-header {
    display: flex;
    align-items: center;
    gap: 5px;
    margin-bottom: 3px;
}

.task-row-name {
    font-size: 12px;
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.task-row-counts {
    font-size: 11px;
    color: #888;
    white-space: nowrap;
}

.task-row-subtitle {
    font-size: 10px;
    color: #999;
    margin: -2px 0 3px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.task-row-failed {
    font-size: 11px;
    color: #e03131;
    white-space: nowrap;
}

.task-row-action {
    font-size: 12px;
    color: #888;
    cursor: pointer;
    flex-shrink: 0;
}

.task-row-action:hover {
    color: #e03131;
}

.task-row-spinner {
    width: 10px;
    height: 10px;
    border-width: 1.5px;
    color: #888;
    flex-shrink: 0;
}

.task-done-icon {
    color: black;
    font-size: 11px;
    flex-shrink: 0;
}

.task-row-track {
    position: relative;
    width: 100%;
    height: 4px;
    background: #e9ecef;
    border-radius: 3px;
    overflow: hidden;
    display: flex;
}

.task-row-fill {
    height: 100%;
    background: #4dabf7;
    transition: width 0.2s linear;
}

.task-row-fill--danger {
    background: #e03131;
}
</style>
