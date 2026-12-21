<script setup lang="ts">
// Shown over a view pane while the rows it draws are still arriving: the base of every row
// (ids, images), then any property column being loaded (for filters, sorts, groups, values).
// Tells what is loading, the phase (the server reads the whole list before sending its first
// line, then the lines arrive, then the view's arrays are built), how many of how many, the
// speed and the time spent. Waits a moment before showing, so that quick loads do not flash.
import { computed, onUnmounted, ref, watch } from 'vue'
import { rowStore } from '@/data/stores/columnStore'
import { useDataStore } from '@/data/stores/dataStore'
import type { RowKind } from '@/data/lib/rowIndex'
import NumText from '@/components/utils/NumText.vue'
import { formatMs, formatPercent } from './progressText'

const props = defineProps<{ rowKind: RowKind }>()

const SHOW_AFTER_MS = 250

const dataStore = useDataStore()
const store = computed(() => rowStore(props.rowKind))

// the level's row count, known before its stream starts (GET /counts)
const levelTotal = computed(() => {
    const counts = dataStore.levelCounts
    if (!counts) return 0
    if (props.rowKind === 'file') return counts.files
    if (props.rowKind === 'subimage') return counts.subimages ?? 0
    return counts.instances
})

interface Shown {
    title: string        // i18n key
    name?: string        // the property being loaded
    phase: 'waiting' | 'receiving' | 'building'
    counter: number
    max: number
    startedAt: number
    receivedAt: number
}

const c = computed<Shown | null>(() => {
    const s = store.value
    const b = s.baseProgress
    if (b.loading) {
        return {
            title: 'main.loading.rows_title.' + props.rowKind, phase: b.phase,
            counter: b.counter, max: b.max || levelTotal.value,
            startedAt: b.startedAt, receivedAt: b.receivedAt,
        }
    }
    const sys = s.systemProps
    const system = new Set([sys.INSTANCE_ID, sys.SHA1, sys.FILE_ID])
    const entry = Object.entries(s.fullColumnStatus).find(([id, st]) => st === 'loading' && !system.has(Number(id)))
    if (!entry) return null
    const id = Number(entry[0])
    const p = s.columnProgress[id]
    return {
        title: 'main.loading.column_title', name: dataStore.properties[id]?.name ?? `#${id}`,
        phase: p?.phase ?? 'waiting', counter: p?.counter ?? 0, max: p?.max ?? 0,
        startedAt: p?.startedAt ?? 0, receivedAt: p?.receivedAt ?? 0,
    }
})

// ticks while loading, for the times and the speed
const now = ref(performance.now())
let ticker: ReturnType<typeof setInterval> | undefined
const visible = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined
watch(() => !!c.value, (on) => {
    clearTimeout(timer)
    clearInterval(ticker)
    if (on) {
        timer = setTimeout(() => { visible.value = true }, SHOW_AFTER_MS)
        ticker = setInterval(() => { now.value = performance.now() }, 200)
    } else {
        visible.value = false
    }
}, { immediate: true })
onUnmounted(() => { clearTimeout(timer); clearInterval(ticker) })

// the clock ticks every 200 ms: never behind the moment the first line came
const elapsed = computed(() => c.value?.startedAt
    ? Math.max(0, Math.max(now.value, c.value.receivedAt) - c.value.startedAt) : null)
// what the server took before its first line
const serverMs = computed(() => c.value?.receivedAt ? c.value.receivedAt - c.value.startedAt : null)
const fraction = computed(() => {
    const p = c.value
    if (!p || !p.max || p.phase === 'waiting') return null
    return Math.min(1, p.counter / p.max)
})
const rate = computed(() => {
    const p = c.value
    if (!p || p.phase !== 'receiving' || !p.receivedAt) return null
    const s = (now.value - p.receivedAt) / 1000
    return s > 0.2 ? Math.round(p.counter / s) : null
})
const remainingMs = computed(() => {
    const p = c.value
    if (!p || !rate.value || !p.max) return null
    return Math.max(0, (p.max - p.counter) / rate.value * 1000)
})

const fmt = (n: number) => n.toLocaleString()
</script>

<template>
    <div v-if="visible && c" class="view-loading">
        <div class="view-loading-card">
            <div class="line head">
                <span class="spinner-border spinner-border-sm"></span>
                <span class="title">{{ $t(c.title) }}<template v-if="c.name">{{ ' ' }}<b>{{ c.name }}</b></template></span>
                <span v-if="elapsed != null" class="num dim ms-auto">{{ formatMs(elapsed) }}</span>
            </div>

            <!-- the phase with its numbers (each sentence in one span: a flex line would drop
                 the spaces between its parts) -->
            <div class="line sub">
                <span v-if="c.phase === 'waiting'">
                    <NumText v-if="c.max" keypath="main.loading.phase.waiting_total" :values="{ total: fmt(c.max) }" />
                    <template v-else>{{ $t('main.loading.phase.waiting') }}</template>
                </span>
                <span v-else-if="c.phase === 'receiving'">
                    <NumText keypath="main.loading.phase.receiving"
                        :values="{ count: fmt(c.counter), total: c.max ? fmt(c.max) : '…' }" />
                </span>
                <span v-else>{{ $t('main.loading.phase.building') }}</span>
                <span v-if="fraction != null" class="num ms-auto">{{ formatPercent(fraction) }}</span>
            </div>

            <div class="bar" :class="{ indeterminate: fraction == null }">
                <div :style="fraction != null ? { width: (fraction * 100) + '%' } : {}"></div>
            </div>

            <div class="line foot">
                <span v-if="serverMs != null">
                    <NumText keypath="main.loading.phase.server_time" :values="{ time: formatMs(serverMs) }" />
                </span>
                <span v-if="rate" class="ms-auto">
                    <NumText keypath="main.loading.phase.rate" :values="{ rate: fmt(rate) }" />
                    <template v-if="remainingMs != null"> · <NumText keypath="main.loading.phase.remaining" :values="{ time: formatMs(remainingMs) }" /></template>
                </span>
            </div>
        </div>
    </div>
</template>

<style scoped>
.view-loading {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    z-index: 6;
}

.view-loading-card {
    width: 360px;
    padding: 10px 14px;
    background: var(--island-surface);
    border: 1px solid var(--island-border);
    border-radius: 8px;
    box-shadow: var(--shadow-md);
    font-size: 13px;
    color: var(--text-primary);
}

.line {
    display: flex;
    align-items: center;
    gap: 8px;
}

.head .spinner-border {
    width: 12px;
    height: 12px;
    border-width: 2px;
    color: var(--primary);
    flex-shrink: 0;
}

.title {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.sub {
    margin-top: 4px;
    font-size: 12px;
    color: var(--text-secondary);
}

.foot {
    margin-top: 5px;
    min-height: 15px;
    font-size: 11px;
    color: var(--text-tertiary);
}

.dim {
    color: var(--text-tertiary);
    font-size: 12px;
}

.bar {
    margin-top: 6px;
    height: 4px;
    border-radius: 2px;
    background: var(--bg-tertiary);
    overflow: hidden;
}

.bar > div {
    height: 100%;
    background: var(--primary);
    transition: width 0.1s linear;
}

/* no fraction yet: a shimmer across the whole track (a still sliver would read as 2 %) */
.bar.indeterminate {
    background: linear-gradient(90deg, var(--bg-tertiary) 0%, color-mix(in srgb, var(--primary) 45%, var(--bg-tertiary)) 50%, var(--bg-tertiary) 100%);
    background-size: 200% 100%;
    animation: view-loading-shimmer 1.2s linear infinite;
}

.bar.indeterminate > div {
    display: none;
}

@keyframes view-loading-shimmer {
    from { background-position: 100% 0; }
    to { background-position: -100% 0; }
}
</style>
