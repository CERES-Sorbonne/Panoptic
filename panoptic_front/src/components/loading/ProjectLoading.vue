<script setup lang="ts">
// Loading screen of the project view: what the backend is doing to open the project
// (project_progress), then what the front loads, each step with its time. Shows the error
// when the open fails, and lets the user go back at any time.
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useProjectLoadStore } from '@/data/stores/projectLoadStore'
import { usePanopticStore } from '@/data/stores/panopticStore'
import { ProgressStep } from '@/data/models'
import { detailLabel, formatMs, formatPercent, stepLabel } from './progressText'

const load = useProjectLoadStore()
const panoptic = usePanopticStore()

const now = ref(performance.now())
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => { timer = setInterval(() => { now.value = performance.now() }, 100) })
onUnmounted(() => clearInterval(timer))

// the clock ticks every 100 ms: never behind a snapshot that just arrived
const totalMs = computed(() => Math.max(0, now.value - load.startedAt))
const failed = computed(() => !!load.error)
const backendSteps = computed(() => load.backend?.steps ?? [])
const backendDone = computed(() => load.backend?.status === 'done')
// steps still pending before the running one were not needed
const shownBackendSteps = computed(() => {
    const steps = backendSteps.value
    const last = steps.reduce((at, s, i) => s.status !== 'pending' ? i : at, -1)
    return steps.map((s, i) => (s.status === 'pending' && (i < last || backendDone.value)) ? { ...s, status: 'skipped' as const } : s)
})

function stepMs(step: ProgressStep & { startedAt?: number }, fromBackend: boolean): number | null {
    if (step.status !== 'running') return step.ms ?? null
    if (fromBackend) return (step.ms ?? 0) + Math.max(0, now.value - load.backendAt)
    return step.startedAt != null ? Math.max(0, now.value - step.startedAt) : null
}

// cancels an open still running (the backend closes the project once it is open)
function back() {
    if (load.projectId) panoptic.closeProject(load.projectId)
}
</script>

<template>
    <div class="loading-page">
        <div class="loading-card">
            <div class="head">
                <i v-if="failed" class="bi bi-exclamation-triangle-fill text-danger me-2"></i>
                <span v-else class="spinner-border spinner-border-sm text-primary me-2" role="status"></span>
                <span class="title">{{ $t('main.loading.opening') }} <b>{{ load.name || load.projectId }}</b></span>
                <span class="num dimmed ms-auto">{{ formatMs(totalMs) }}</span>
            </div>

            <div class="section">{{ $t('main.loading.server') }}</div>
            <div v-if="!load.backend" class="step running">
                <span class="icon"><span class="spinner-border spinner-border-sm"></span></span>
                <span class="label">{{ $t('main.loading.waiting_server') }}</span>
            </div>
            <div v-for="s in shownBackendSteps" :key="'b' + s.key" class="step" :class="s.status">
                <span class="icon">
                    <span v-if="s.status === 'running'" class="spinner-border spinner-border-sm"></span>
                    <i v-else-if="s.status === 'done' || s.status === 'skipped'" class="bi bi-check-lg"></i>
                    <i v-else-if="s.status === 'failed'" class="bi bi-x-lg"></i>
                    <i v-else class="bi bi-circle"></i>
                </span>
                <span class="label">
                    {{ stepLabel(s.key) }}
                    <span v-if="s.status === 'running' && s.detail" class="detail">· {{ detailLabel(s.detail) }}</span>
                </span>
                <span v-if="s.status === 'running' && s.fraction != null" class="num pct">{{ formatPercent(s.fraction) }}</span>
                <span class="num ms">{{ formatMs(stepMs(s, true)) }}</span>
                <div v-if="s.status === 'running' && s.fraction != null" class="bar"><div :style="{ width: (s.fraction * 100) + '%' }"></div></div>
            </div>

            <template v-if="load.front.length">
                <div class="section">{{ $t('main.loading.interface') }}</div>
                <div v-for="s in load.front" :key="'f' + s.key" class="step" :class="s.status">
                    <span class="icon">
                        <span v-if="s.status === 'running'" class="spinner-border spinner-border-sm"></span>
                        <i v-else-if="s.status === 'done'" class="bi bi-check-lg"></i>
                        <i v-else-if="s.status === 'failed'" class="bi bi-x-lg"></i>
                        <i v-else class="bi bi-circle"></i>
                    </span>
                    <span class="label">{{ stepLabel(s.key) }}</span>
                    <span class="num ms">{{ formatMs(stepMs(s, false)) }}</span>
                </div>
            </template>

            <div v-if="failed" class="error">
                <div class="fw-bold mb-1">{{ $t('main.loading.failed') }}</div>
                <div class="error-text">{{ load.error }}</div>
            </div>

            <div class="actions">
                <button class="btn btn-sm" :class="failed ? 'btn-primary' : 'btn-outline-secondary'" @click="back">
                    <i class="bi bi-arrow-left me-1"></i>{{ failed ? $t('main.loading.back') : $t('main.loading.cancel') }}
                </button>
            </div>
        </div>
    </div>
</template>

<style scoped>
.loading-page {
    position: fixed;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    background: var(--island-canvas);
    z-index: 10;
}

.loading-card {
    width: 520px;
    max-width: calc(100vw - 32px);
    max-height: calc(100vh - 32px);
    overflow-y: auto;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: var(--island-radius);
    box-shadow: var(--shadow-md);
    padding: 18px 20px;
    font-size: 13px;
}

.head {
    display: flex;
    align-items: center;
    font-size: 15px;
    margin-bottom: 10px;
}

.section {
    margin-top: 12px;
    margin-bottom: 4px;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-tertiary);
}

.step {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: 3px 0;
    color: var(--text-primary);
}

.step .icon {
    width: 18px;
    display: inline-flex;
    justify-content: center;
}

.step .icon .spinner-border {
    width: 12px;
    height: 12px;
    border-width: 2px;
    color: var(--primary);
}

.step .label {
    flex: 1;
    min-width: 0;
}

.step .detail {
    color: var(--text-secondary);
}

.step .ms,
.step .pct {
    color: var(--text-secondary);
    font-size: 12px;
}

.step.done .icon,
.step.skipped .icon {
    color: var(--success);
}

.step.failed {
    color: var(--error);
}

.step.pending {
    color: var(--text-tertiary);
}

.step .bar {
    flex-basis: 100%;
    margin-left: 24px;
    height: 4px;
    border-radius: 2px;
    background: var(--bg-tertiary);
    overflow: hidden;
}

.step .bar > div {
    height: 100%;
    background: var(--primary);
    transition: width 0.1s linear;
}

.error {
    margin-top: 12px;
    padding: 8px 10px;
    border-radius: 6px;
    background: color-mix(in srgb, var(--error) 8%, white);
    color: var(--error);
}

.error-text {
    white-space: pre-wrap;
    word-break: break-word;
    font-size: 12px;
}

.actions {
    display: flex;
    justify-content: flex-end;
    margin-top: 14px;
}

.dimmed {
    color: var(--text-tertiary);
}
</style>
