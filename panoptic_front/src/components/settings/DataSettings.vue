<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { DbCommitInfo } from '@/data/models'
import { apiGetCommits, apiSetCommitActive, apiCompact, apiDataAction, apiDataActionProgress, DataActionKind } from '@/data/api/projectApi'
import SectionDivider from '../utils/SectionDivider.vue'
import NumText from '@/components/utils/NumText.vue'
import { formatMs, formatPercent } from '@/components/loading/progressText'
import { useI18n } from 'vue-i18n'

const commits = ref<DbCommitInfo[]>([])
const loading = ref(false)
const confirmCompactId = ref<number | null>(null)
const busy = ref(false)

async function refresh() {
    loading.value = true
    try {
        commits.value = await apiGetCommits()
    } finally {
        loading.value = false
    }
}

async function toggle(commit: DbCommitInfo) {
    if (busy.value) return
    busy.value = true
    try {
        await apiSetCommitActive(commit.id, !commit.active)
        // The grid refreshes itself via the db_update socket delta; refresh our own list.
        await refresh()
    } finally {
        busy.value = false
    }
}

function askCompact(commit: DbCommitInfo) {
    confirmCompactId.value = commit.id
}

function cancelCompact() {
    confirmCompactId.value = null
}

async function doCompact(commit: DbCommitInfo) {
    if (busy.value) return
    busy.value = true
    try {
        await apiCompact(commit.id)
        confirmCompactId.value = null
        await refresh()
    } finally {
        busy.value = false
    }
}

// Data actions: the server runs one to its end while we poll its steps (/data/action_progress).
type ActionKey = DataActionKind
interface ActionStep { key: string, status: string, ms: number | null, fraction: number | null, detail?: string | null }
const { t, te } = useI18n()
const actions: { key: ActionKey, icon: string, danger: boolean }[] = [
    { key: 'deleteAll', icon: 'bi-trash', danger: true },
    { key: 'eraseDeleted', icon: 'bi-x-octagon', danger: true },
    { key: 'vacuum', icon: 'bi-wind', danger: false },
    { key: 'integrity', icon: 'bi-shield-check', danger: false },
    { key: 'exportMedia', icon: 'bi-box-arrow-up', danger: false },
]
const confirmAction = ref<ActionKey | null>(null)
// the action shown with its steps: running, done or failed
const run = ref<{
    key: ActionKey, status: 'running' | 'done' | 'failed', steps: ActionStep[],
    startedAt: number, endedAt?: number, count?: number, reload?: boolean, error?: string, problems?: string[],
} | null>(null)
const now = ref(performance.now())
let clock: ReturnType<typeof setInterval> | undefined
let poll: ReturnType<typeof setInterval> | undefined
onUnmounted(() => { clearInterval(clock); clearInterval(poll) })

const elapsed = computed(() => run.value ? ((run.value.endedAt ?? now.value) - run.value.startedAt) : 0)
const runningStep = computed(() => run.value?.steps.find(s => s.status === 'running'))
// steps finished / all, the running one counting its fraction
const overall = computed(() => {
    const steps = run.value?.steps ?? []
    if (!steps.length) return null
    if (run.value?.status === 'done') return 1
    const done = steps.filter(s => s.status === 'done' || s.status === 'skipped').length
    return (done + (runningStep.value?.fraction ?? 0)) / steps.length
})

function stepLabel(key: string) {
    const path = 'modals.settings.dataPage.actions.step.' + key
    return te(path) ? t(path) : key
}

async function pollOnce() {
    try {
        const snap = await apiDataActionProgress()
        if (snap && run.value?.status === 'running' && snap.kind === run.value.key) run.value.steps = snap.steps
    } catch { /* the next poll tries again */ }
}

async function runAction(key: ActionKey) {
    if (busy.value) return
    busy.value = true
    confirmAction.value = null
    run.value = { key, status: 'running', steps: [], startedAt: performance.now() }
    now.value = performance.now()
    clock = setInterval(() => { now.value = performance.now() }, 100)
    poll = setInterval(pollOnce, 250)
    try {
        const res = await apiDataAction(key)
        await pollOnce()
        run.value.count = res.count
        run.value.reload = res.reload
        run.value.problems = (res as any).problems
        run.value.status = 'done'
        run.value.steps = run.value.steps.map(s => s.status === 'pending' ? { ...s, status: 'skipped' } : s)
    } catch (e: any) {
        await pollOnce()
        run.value.status = 'failed'
        run.value.error = e?.response?.data?.detail ?? e?.message ?? String(e)
    } finally {
        clearInterval(poll)
        clearInterval(clock)
        run.value.endedAt = performance.now()
        busy.value = false
    }
    if (run.value.status === 'done') {
        if (run.value.reload) setTimeout(() => location.reload(), 1500)
        else await refresh()
    }
}

function formatWhen(ts: string) {
    const d = new Date(ts)
    return d.toLocaleString()
}

onMounted(refresh)
defineExpose({ refresh })
</script>

<template>
    <div class="h-100 w-100 overflow-auto p-3">
        <SectionDivider :text="$t('modals.settings.dataPage.actions.title')" />
        <div class="mb-4">
            <div v-for="a in actions" :key="a.key" class="action">
                <div class="action-row">
                    <div class="flex-grow-1">
                        <div>{{ $t(`modals.settings.dataPage.actions.${a.key}.label`) }}</div>
                        <div class="text-secondary" style="font-size: 12px;">
                            {{ $t(`modals.settings.dataPage.actions.${a.key}.info`) }}
                        </div>
                    </div>
                    <template v-if="confirmAction === a.key">
                        <span class="text-danger me-2" style="font-size: 12px;">
                            {{ $t(`modals.settings.dataPage.actions.${a.key}.confirm`) }}
                        </span>
                        <span class="bb text-danger me-2" @click="runAction(a.key)">
                            {{ $t('modals.settings.dataPage.confirm') }}
                        </span>
                        <span class="bb text-secondary" @click="confirmAction = null">
                            {{ $t('modals.settings.dataPage.cancel') }}
                        </span>
                    </template>
                    <span v-else-if="run?.key === a.key && run.status === 'running'" class="text-secondary" style="font-size: 13px;">
                        <span class="spinner-border spinner-border-sm me-1"></span>
                        <span class="num">{{ formatMs(elapsed) }}</span>
                    </span>
                    <span v-else class="bb" :class="[a.danger ? 'text-danger' : 'text-secondary', { disabled: busy }]"
                        @click="!busy && (a.danger ? (confirmAction = a.key) : runAction(a.key))">
                        <i :class="['bi', a.icon, 'me-1']" />{{ $t(`modals.settings.dataPage.actions.${a.key}.button`) }}
                    </span>
                </div>

                <div v-if="run?.key === a.key" class="run" :class="run.status">
                    <div class="bar" :class="{ indeterminate: run.status === 'running' && overall == null }">
                        <div :style="{ width: ((overall ?? 0) * 100) + '%' }"></div>
                    </div>
                    <div v-for="st in run.steps" :key="st.key" class="run-step" :class="st.status">
                        <span class="icon">
                            <span v-if="st.status === 'running'" class="spinner-border spinner-border-sm"></span>
                            <i v-else-if="st.status === 'done' || st.status === 'skipped'" class="bi bi-check-lg"></i>
                            <i v-else-if="st.status === 'failed'" class="bi bi-x-lg"></i>
                            <i v-else class="bi bi-circle"></i>
                        </span>
                        <span class="flex-grow-1">{{ stepLabel(st.key) }}</span>
                        <span v-if="st.status === 'running' && st.detail" class="text-secondary me-2">{{ st.detail }}</span>
                        <span v-if="st.status === 'running' && st.fraction != null" class="num me-2">{{ formatPercent(st.fraction) }}</span>
                        <span class="num text-secondary">{{ st.status === 'running' ? '' : formatMs(st.ms) }}</span>
                    </div>
                    <div v-if="run.status === 'done' && run.problems?.length" class="text-danger result">
                        <i class="bi bi-exclamation-triangle me-1"></i>
                        <NumText keypath="modals.settings.dataPage.actions.integrity.damaged" :values="{ count: run.problems.length, time: formatMs(elapsed) }" />
                        <div v-for="p in run.problems" :key="p" class="problem">{{ p }}</div>
                    </div>
                    <div v-else-if="run.status === 'done'" class="text-success result">
                        <i class="bi bi-check-circle me-1"></i>
                        <NumText :keypath="`modals.settings.dataPage.actions.${a.key}.done`"
                            :values="{ count: run.count ?? 0, time: formatMs(elapsed) }" />
                        <span v-if="run.reload" class="text-secondary ms-2">{{ $t('modals.settings.dataPage.actions.reloading') }}</span>
                    </div>
                    <div v-else-if="run.status === 'failed'" class="text-danger result">
                        <i class="bi bi-exclamation-triangle me-1"></i>{{ $t('modals.settings.dataPage.actions.failed') }} {{ run.error }}
                    </div>
                </div>
            </div>
        </div>

        <SectionDivider :text="$t('modals.settings.dataPage.title')" />
        <div class="text-secondary mb-2" style="font-size: 13px;">
            {{ $t('modals.settings.dataPage.info') }}
        </div>

        <div v-if="loading" class="text-secondary">…</div>
        <div v-else-if="!commits.length" class="text-secondary">
            {{ $t('modals.settings.dataPage.empty') }}
        </div>

        <table v-else class="table-sm w-100" style="border-collapse: collapse;">
            <thead>
                <tr class="text-secondary" style="border-bottom: 1px solid var(--border-color); font-size: 12px;">
                    <th class="p-1 text-center">{{ $t('modals.settings.dataPage.enabled') }}</th>
                    <th class="p-1 text-start">#</th>
                    <th class="p-1 text-start">{{ $t('modals.settings.dataPage.when') }}</th>
                    <th class="p-1 text-start">{{ $t('modals.settings.dataPage.author') }}</th>
                    <th class="p-1 text-start">{{ $t('modals.settings.dataPage.source') }}</th>
                    <th class="p-1 text-end"></th>
                </tr>
            </thead>
            <tbody>
                <tr v-for="commit in commits" :key="commit.id"
                    :class="{ 'text-secondary': !commit.active }"
                    style="border-bottom: 1px solid var(--border-color);">
                    <td class="p-1 text-center">
                        <div class="form-check form-switch d-inline-block m-0">
                            <input class="form-check-input" type="checkbox" role="switch"
                                :checked="!!commit.active" :disabled="busy" @change="toggle(commit)" />
                        </div>
                    </td>
                    <td class="p-1 num" :style="commit.active ? '' : 'text-decoration: line-through;'">{{ commit.id }}</td>
                    <td class="p-1 num">{{ formatWhen(commit.timestamp) }}</td>
                    <td class="p-1">{{ commit.author || commit.source }}</td>
                    <td class="p-1"><span class="badge bg-light text-secondary">{{ commit.source }}</span></td>
                    <td class="p-1 text-end">
                        <template v-if="confirmCompactId === commit.id">
                            <span class="text-danger me-2" style="font-size: 12px;">
                                {{ $t('modals.settings.dataPage.compactConfirm') }}
                            </span>
                            <span class="bb text-danger me-2" @click="doCompact(commit)">
                                {{ $t('modals.settings.dataPage.confirm') }}
                            </span>
                            <span class="bb text-secondary" @click="cancelCompact">
                                {{ $t('modals.settings.dataPage.cancel') }}
                            </span>
                        </template>
                        <span v-else class="bb text-secondary" @click="askCompact(commit)">
                            <i class="bi bi-archive me-1" />{{ $t('modals.settings.dataPage.compact') }}
                        </span>
                    </td>
                </tr>
            </tbody>
        </table>
    </div>
</template>

<style scoped>
.action {
    border-bottom: 1px solid var(--border-color);
}
.action-row {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 6px 0;
}
.bb.disabled {
    opacity: 0.4;
    cursor: default;
}
.run {
    padding: 0 0 8px 0;
    font-size: 13px;
}
.run .bar {
    height: 4px;
    border-radius: 2px;
    background: var(--bg-tertiary, #eee);
    overflow: hidden;
    margin-bottom: 6px;
}
.run .bar > div {
    height: 100%;
    background: var(--bs-primary, #0d6efd);
    transition: width 0.2s;
}
.run.done .bar > div {
    background: var(--bs-success, #198754);
}
.run.failed .bar > div {
    background: var(--bs-danger, #dc3545);
}
.run .bar.indeterminate > div {
    width: 30% !important;
    animation: slide 1.2s ease-in-out infinite;
}
@keyframes slide {
    from { transform: translateX(-100%); }
    to { transform: translateX(340%); }
}
.run-step {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 2px 0;
}
.run-step .icon {
    width: 16px;
    text-align: center;
}
.run-step.done .icon,
.run-step.skipped .icon {
    color: var(--bs-success, #198754);
}
.run-step.pending {
    color: var(--text-tertiary, #999);
}
.run-step.failed {
    color: var(--bs-danger, #dc3545);
}
.problem {
    font-family: 'JetBrains Mono', monospace;
    font-size: 11px;
    white-space: normal;
}
.result {
    margin-top: 4px;
}
.bb {
    cursor: pointer;
    font-size: 13px;
}
.bb:hover {
    text-decoration: underline;
}
th, td {
    white-space: nowrap;
}
</style>
