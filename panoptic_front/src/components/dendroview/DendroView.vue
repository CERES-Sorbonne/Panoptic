<!--
  Cluster map view: the collection's distinct images laid out as a dendrogram of visual
  similarity. This component fetches and caches the tree, adapts Panoptic's slot selection to
  the tree, and hosts the toolbar and the grid. Grouping and sort of the collection are ignored.
  Concept arrangement: the selection becomes examples A (left) or B (right), the server scores
  every image between them, and the maps rank their groups by that score (dendroConcept.ts).
-->
<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { CollectionManager } from '@/core/CollectionManager'
import { DendroOptions, ViewState } from '@/data/models'
import { createDendroOptions } from '@/data/lib/builders'
import { apiGetDendroScore, apiGetDendroTree } from '@/data/api/projectApi'
import { useDataStore } from '@/data/stores/dataStore'
import { useMediaStore } from '@/data/stores/mediaStore'
import NumText from '@/components/utils/NumText.vue'
import DendroGrid from './DendroGrid.vue'
import DendroToolbar from './DendroToolbar.vue'
import { DendroResponse, DendroTree, parseResponse, STATUS_NO_SCIPY, STATUS_NO_VECTORS } from './dendroTree'
import { buildRequest, DendroRequest, pickedCount, pickedPrefix, requestKey, slotsOfNodes } from './dendroSelection'
import { NavPrefs } from './dendroNav'
import { ConceptScores, conceptScores, pickedRuns, Runs, runsCount } from './dendroConcept'

const TOOLBAR_HEIGHT = 28
const DEBOUNCE_MS = 300
const CACHE_SIZE = 3

// Shared by every DendroView: the last few parsed answers (and the server key of their tree), newest last.
type Cached = { res: DendroResponse; treeKey: string | null }
const cache: ({ key: string } & Cached)[] = []
function cacheGet(key: string): Cached | null {
    const i = cache.findIndex(e => e.key === key)
    if (i < 0) return null
    const [e] = cache.splice(i, 1)
    cache.push(e)
    return e
}
function cachePut(key: string, c: Cached) {
    const i = cache.findIndex(e => e.key === key)
    if (i >= 0) cache.splice(i, 1)
    cache.push({ key, ...c })
    while (cache.length > CACHE_SIZE) cache.shift()
}

const props = defineProps<{
    collection: CollectionManager
    view: ViewState
    width: number
    height: number
}>()

const data = useDataStore()
const media = useMediaStore()

const fallbackOptions = ref<DendroOptions>(createDendroOptions())
const options = computed<DendroOptions>(() => props.view.dendroOptions ?? fallbackOptions.value)

watch(() => props.view, view => {
    if (view && !view.dendroOptions) view.dendroOptions = createDendroOptions()
}, { immediate: true })

const vectorTypeId = computed<number | null>(() => options.value.vectorTypeId ?? media.vectorTypes[0]?.id ?? null)

// ── Tree loading ─────────────────────────────────────────────────────────────
type State = 'idle' | 'empty' | 'no_vector_type' | 'no_vectors' | 'scipy_missing' | 'error' | 'computing' | 'ready'
const state = ref<State>('idle')
const request = shallowRef<DendroRequest | null>(null)
const response = shallowRef<DendroResponse | null>(null)
const tree = computed<DendroTree | null>(() => response.value?.tree ?? null)
const treeKey = ref<string | null>(null)
const computingCount = ref(0)
const loading = ref(false)

const forceTick = ref(0)
let force = false
let token = 0
let timer: ReturnType<typeof setTimeout> | null = null

async function load() {
    const my = ++token
    loading.value = false
    const vt = vectorTypeId.value
    if (vt === null) { state.value = 'no_vector_type'; return }
    const col = props.collection.col
    const sha1s = col.sha1s()
    const req = buildRequest(props.collection.result?.root?.slots ?? [], s => sha1s[s])
    if (req.sha1s.length === 0) {
        request.value = req; response.value = null; state.value = 'empty'
        return
    }
    const key = requestKey(vt, req.sha1s)
    const useForce = force
    force = false
    let got = useForce ? null : cacheGet(key)
    if (!got) {
        if (!tree.value || state.value !== 'ready') state.value = 'computing'
        computingCount.value = req.sha1s.length
        loading.value = true
        try {
            const r = await apiGetDendroTree(vt, req.sha1s, useForce)
            got = { res: parseResponse(r.data), treeKey: r.key }
        } catch (e) {
            if (my === token) { state.value = 'error'; loading.value = false }
            return
        }
        if (my === token) loading.value = false
        if (my !== token) return
        if (got.res.status === 0 && got.res.tree) cachePut(key, got)
    }
    if (my !== token) return
    const res = got.res
    request.value = req
    response.value = res
    treeKey.value = got.treeKey
    if (res.status === STATUS_NO_VECTORS) state.value = 'no_vectors'
    else if (res.status === STATUS_NO_SCIPY) state.value = 'scipy_missing'
    else if (!res.tree || res.tree.n === 0) state.value = 'no_vectors'
    else state.value = 'ready'
}

watch(
    () => [props.collection, props.collection.version.value, props.collection.result?.root?.slots.length, vectorTypeId.value, forceTick.value],
    () => {
        if (timer) clearTimeout(timer)
        timer = setTimeout(() => { timer = null; load() }, DEBOUNCE_MS)
    },
    { immediate: true },
)

function recompute() {
    force = true
    forceTick.value++
}

const busy = computed(() => loading.value || scoring.value)
const total = computed(() => tree.value?.n ?? 0)
const missing = computed(() => (response.value?.nMissing ?? 0) + (request.value?.noSha1 ?? 0))

// ── Grid inputs ──────────────────────────────────────────────────────────────
const prefs = computed<NavPrefs>(() => ({
    cellSize: props.view.imageSize,
    gap: options.value.gap,
    fill: options.value.fill,
    groups: options.value.groups,
    split: options.value.split,
}))

function thumbUrl(leaf: number, px: number): string {
    const t = tree.value, r = request.value
    if (!t || !r) return ''
    return data.baseImgUrl + 'by_size/' + r.sha1s[t.leafSrc[leaf]] + '?size=' + px
}

// ── Selection ────────────────────────────────────────────────────────────────
const ns = computed(() => props.collection.selectionNamespace)
const selVersion = computed(() => props.collection.col.selectionTick(ns.value))

const prefix = computed(() => {
    void selVersion.value
    const t = tree.value, r = request.value
    if (!t || !r) return new Int32Array(1)
    return pickedPrefix(t, r, props.collection.col.selectionMask(ns.value))
})

const selectedCount = computed(() => {
    void selVersion.value
    return props.collection.col.selectedCount(ns.value)
})

const selection = {
    picked(v: number) {
        const t = tree.value
        return t ? pickedCount(t, prefix.value, v) : 0
    },
    set(nodes: number[], on: boolean) {
        const t = tree.value, r = request.value
        if (!t || !r) return
        const slots = slotsOfNodes(t, r, nodes)
        if (on) props.collection.col.select(slots, ns.value)
        else props.collection.col.deselect(slots, ns.value)
    },
    clear() {
        if (props.collection.col.selectedCount(ns.value) > 0) props.collection.col.clearSelection(ns.value)
    },
}

function clearSelection() {
    props.collection.col.clearSelection(ns.value)
}

// ── Concept arrangement ──────────────────────────────────────────────────────
interface Concept { pos: Runs; neg: Runs; scores: ConceptScores }
const concept = shallowRef<Concept | null>(null)
const scoring = ref(false)
const conceptError = ref(false)
let conceptToken = 0
watch(tree, () => { concept.value = null; conceptToken++ })

const score = computed(() => {
    const c = concept.value
    return c ? (v: number) => c.scores.node(v) : null
})
const conceptInfo = computed(() => {
    const c = concept.value
    return c ? { a: runsCount(c.pos), b: runsCount(c.neg) } : null
})

// B examples set before any A: kept until A comes (B alone gives no direction)
const pendingNeg = shallowRef<Runs | null>(null)

// Score every image from B (neg) to A (pos) and rank the maps by it.
async function scoreWith(pos: Runs, neg: Runs): Promise<boolean> {
    const t = tree.value, key = treeKey.value
    if (!t || !key) return false
    const my = ++conceptToken
    scoring.value = true
    conceptError.value = false
    try {
        const s = await apiGetDendroScore(key, pos, neg)
        if (my !== conceptToken || tree.value !== t) return false
        if (s.length !== t.n) throw new Error('dendro: bad score length')
        concept.value = { pos, neg, scores: conceptScores(t, s) }
        return true
    } catch (e) {
        if (my === conceptToken) conceptError.value = true
        return false
    } finally {
        if (my === conceptToken) scoring.value = false
    }
}

// The selected images become examples A (pos, left side) or B (neg, right side).
async function onConcept(side: 'pos' | 'neg'): Promise<boolean> {
    const runs = pickedRuns(prefix.value)
    if (!runs.length) return false
    if (side === 'pos') {
        const neg = concept.value?.neg ?? pendingNeg.value ?? []
        pendingNeg.value = null
        return scoreWith(runs, neg)
    }
    const pos = concept.value?.pos
    if (!pos) { pendingNeg.value = runs; return false }
    return scoreWith(pos, runs)
}

function clearConcept() {
    conceptToken++
    concept.value = null
    pendingNeg.value = null
    scoring.value = false
    conceptError.value = false
}

// Add the next column of groups most like A (the selection becomes A when there is none yet).
async function grow() {
    if (!concept.value && !(await onConcept('pos'))) return
    grid.value?.grow()
}

// ── Grid actions ─────────────────────────────────────────────────────────────
const grid = ref<InstanceType<typeof DendroGrid> | null>(null)
const flat = ref(false)

const gridHeight = computed(() => Math.max(0, props.height - TOOLBAR_HEIGHT))
</script>

<template>
    <div class="dendro-view" :style="{ width: props.width + 'px', height: props.height + 'px' }">
        <DendroToolbar :options="options" :vector-types="media.vectorTypes" :total="total" :missing="missing"
            :selected="selectedCount" :busy="busy" :flat="flat"
            :concept="conceptInfo" :pending-b="pendingNeg ? runsCount(pendingNeg) : 0" :concept-error="conceptError"
            @concept="onConcept" @clear-concept="clearConcept" @grow="grow"
            @recompute="recompute" @clear-selection="clearSelection"
            @flatten="grid?.toggleFlat()" @top="grid?.goTop()" />

        <DendroGrid v-if="state === 'ready' && tree" ref="grid" :tree="tree" :prefs="prefs" :cover="options.cover"
            :show-count="options.showCount" :minimap="options.minimap" :thumb-url="thumbUrl" :selection="selection"
            :score="score" :selection-version="selVersion" :width="props.width" :height="gridHeight" @flat="flat = $event" />

        <div v-else class="message" :style="{ height: gridHeight + 'px' }">
            <template v-if="state === 'no_vector_type'">
                <div class="message-title">{{ $t('main.dendro.no_vector_type') }}</div>
                <div class="message-hint">{{ $t('main.dendro.no_vector_type_hint') }}</div>
            </template>
            <div v-else-if="state === 'no_vectors'" class="message-hint">{{ $t('main.dendro.no_vectors') }}</div>
            <div v-else-if="state === 'scipy_missing'" class="message-hint">{{ $t('main.dendro.scipy_missing') }}</div>
            <div v-else-if="state === 'empty'" class="message-title">{{ $t('main.dendro.empty') }}</div>
            <div v-else-if="state === 'error'" class="message-hint">{{ $t('main.dendro.error') }}</div>
            <div v-else-if="state === 'computing'" class="message-hint">
                <NumText keypath="main.dendro.computing" :values="{ count: computingCount }" />
            </div>
        </div>
    </div>
</template>

<style scoped>
.dendro-view {
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
}

.message {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 4px;
    color: var(--grey-text);
}

.message-title {
    font-size: 13px;
    font-weight: 600;
    color: var(--text-color);
}

.message-hint {
    font-size: 11px;
    max-width: 380px;
    text-align: center;
}
</style>
