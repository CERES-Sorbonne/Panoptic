<script setup lang="ts">
// Panel of a dendro tree load: overall bar, each step with its time, the running one with its
// percentage and time left, and a cancel button.
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import NumText from '@/components/utils/NumText.vue'
import { formatMs, formatPercent } from '@/components/loading/progressText'
import { DendroJob, JobStep, remainingMs } from './dendroJob'

const props = defineProps<{ job: DendroJob }>()
const emits = defineEmits<{ cancel: [] }>()
const { t, te } = useI18n()

const now = ref(performance.now())
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => { timer = setInterval(() => { now.value = performance.now() }, 100) })
onUnmounted(() => clearInterval(timer))

const elapsed = computed(() => now.value - props.job.startedAt)
const running = computed(() => props.job.steps.find(s => s.status === 'running') ?? null)
// the steps that ran or will run: skipped ones (cache hit) leave the list
const shown = computed(() => props.job.steps.filter(s => s.status !== 'skipped'))
const overall = computed(() => {
    const steps = props.job.steps
    const done = steps.filter(s => s.status === 'done' || s.status === 'skipped').length
    return (done + (running.value?.fraction ?? 0)) / steps.length
})
const cacheHit = computed(() => props.job.steps.find(s => s.key === 'cache')?.detail === 'hit')

function label(key: string) {
    const path = 'main.dendro.progress.step.' + key
    return te(path) ? t(path) : key
}

function stepTime(s: JobStep): string {
    if (s.status === 'running') return s.startedAt != null ? formatMs(now.value - s.startedAt) : ''
    if (s.key === 'cache' && s.status === 'done') return t(cacheHit.value ? 'main.dendro.progress.hit' : 'main.dendro.progress.miss')
    return formatMs(s.ms)
}

// "123/456" details from the server are counts: shown with the mono font
function countDetail(s: JobStep): [string, string] | null {
    const m = s.detail?.match(/^(\d+)\/(\d+)$/)
    return m ? [Number(m[1]).toLocaleString(), Number(m[2]).toLocaleString()] : null
}
</script>

<template>
    <div class="dendro-progress">
        <div class="head">
            <span class="spinner-border spinner-border-sm text-primary me-2"></span>
            <span class="title">
                <NumText :keypath="cacheHit ? 'main.dendro.progress.title_cached' : 'main.dendro.computing'" :values="{ count: job.count }" />
            </span>
            <span class="num dimmed ms-auto">{{ formatMs(elapsed) }}</span>
        </div>
        <div class="bar"><div :style="{ width: (overall * 100) + '%' }"></div></div>

        <div v-for="s in shown" :key="s.key" class="step" :class="s.status">
            <span class="icon">
                <span v-if="s.status === 'running'" class="spinner-border spinner-border-sm"></span>
                <i v-else-if="s.status === 'done'" class="bi bi-check-lg"></i>
                <i v-else-if="s.status === 'failed'" class="bi bi-x-lg"></i>
                <i v-else class="bi bi-circle"></i>
            </span>
            <span class="label">{{ label(s.key) }}</span>
            <span v-if="s.status === 'running' && countDetail(s)" class="num detail">
                {{ countDetail(s)![0] }} / {{ countDetail(s)![1] }}
            </span>
            <span v-if="s.status === 'running' && s.fraction != null" class="num pct">{{ formatPercent(s.fraction) }}</span>
            <span v-if="remainingMs(s, now) != null" class="num detail">
                <NumText keypath="main.loading.phase.remaining" :values="{ time: formatMs(remainingMs(s, now)) }" />
            </span>
            <span class="num time">{{ stepTime(s) }}</span>
            <div v-if="s.status === 'running' && s.fraction != null" class="step-bar"><div :style="{ width: (s.fraction * 100) + '%' }"></div></div>
        </div>

        <div class="foot">
            <button class="btn btn-sm btn-outline-secondary" :disabled="job.status !== 'running'" @click="emits('cancel')">
                {{ $t('main.dendro.progress.cancel') }}
            </button>
        </div>
    </div>
</template>

<style scoped>
.dendro-progress {
    width: 420px;
    max-width: calc(100% - 32px);
    padding: 14px 16px;
    border: 1px solid var(--border-color);
    border-radius: 8px;
    background: var(--bg-color, #fff);
    font-size: 12px;
    color: var(--text-color);
}

.head {
    display: flex;
    align-items: center;
    margin-bottom: 8px;
}

.title {
    font-size: 13px;
    font-weight: 600;
}

.dimmed,
.time,
.detail {
    color: var(--grey-text);
}

.bar,
.step-bar {
    height: 4px;
    border-radius: 2px;
    background: var(--bg-tertiary, #eee);
    overflow: hidden;
}

.bar {
    margin-bottom: 10px;
}

.bar > div,
.step-bar > div {
    height: 100%;
    background: var(--bs-primary, #0d6efd);
    transition: width 0.2s;
}

.step {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 3px 0;
}

.step .icon {
    width: 16px;
    text-align: center;
}

.step .label {
    flex-grow: 1;
}

.step.done .icon {
    color: var(--bs-success, #198754);
}

.step.pending {
    color: var(--grey-text);
}

.step.failed {
    color: var(--bs-danger, #dc3545);
}

.step-bar {
    flex-basis: 100%;
    margin-left: 24px;
    height: 3px;
}

.foot {
    display: flex;
    justify-content: flex-end;
    margin-top: 10px;
}
</style>
